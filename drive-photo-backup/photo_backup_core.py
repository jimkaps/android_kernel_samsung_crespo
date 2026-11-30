"""
Core logic for Drive Photo Backup.

Safety rules this module enforces:

  1. Nothing is removed from Google Drive unless a local copy exists whose
     MD5 checksum matches the checksum Google reports for that file.
  2. Files are only ever moved to the Drive *trash* (recoverable for 30 days).
     This program never calls the permanent-delete API and never empties the trash.
  3. Right before trashing, the local copy is re-read from disk and re-checked,
     and the Drive file is re-checked to make sure it hasn't changed since the backup.
  4. Existing local files are never overwritten.
  5. It refuses to use a backup folder that is synced by Google Drive for
     desktop, because trashing on Drive would also delete that local copy.
"""
from __future__ import annotations

import csv
import hashlib
import os
import re
import shutil
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Callable, Optional

SCOPES = ["https://www.googleapis.com/auth/drive"]
FOLDER_MIME = "application/vnd.google-apps.folder"
LEDGER_DIRNAME = ".drive-photo-backup"
DOWNLOAD_CHUNK = 8 * 1024 * 1024
DISK_SPACE_MARGIN = 1024 ** 3  # always leave at least 1 GB free
MAX_ATTEMPTS = 3

# Status values stored in the ledger
VERIFIED = "verified"   # safe local copy confirmed
TRASHED = "trashed"     # moved to Drive trash after re-verification
FAILED = "failed"       # could not download / verify (never trashed)


class BackupError(Exception):
    pass


class IntegrityError(BackupError):
    pass


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #

def md5_of_file(path: Path) -> str:
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


_BAD_CHARS = re.compile(r'[\x00-\x1f<>:"/\\|?*]')
_RESERVED = {"CON", "PRN", "AUX", "NUL",
             *(f"COM{i}" for i in range(1, 10)),
             *(f"LPT{i}" for i in range(1, 10))}


def safe_name(name: str, max_bytes: int = 180) -> str:
    """Make a Drive file/folder name safe on Windows, macOS and Linux."""
    name = _BAD_CHARS.sub("_", name or "").strip().rstrip(". ")
    if not name or name in (".", ".."):
        name = "untitled"
    if name.split(".")[0].upper() in _RESERVED:
        name = "_" + name
    if len(name.encode("utf-8")) > max_bytes:
        stem, ext = os.path.splitext(name)
        if len(ext.encode("utf-8")) > 20:
            stem, ext = name, ""
        while stem and len((stem + ext).encode("utf-8")) > max_bytes:
            stem = stem[:-1]
        name = (stem.rstrip(". ") or "untitled") + ext
    return name


def looks_like_drive_synced_folder(path: Path) -> bool:
    """True if the folder appears to be inside a Google Drive for desktop sync folder."""
    p = str(Path(path).expanduser().resolve()).replace("\\", "/").lower()
    markers = ("/google drive", "/googledrive", "/my drive", "/cloudstorage/google",
               "/drivefs/")
    if any(m in p for m in markers):
        return True
    # Drive for desktop on Windows mounts a virtual drive (often G:) whose root
    # contains "My Drive".
    parts = [x.lower() for x in Path(path).expanduser().resolve().parts]
    return "my drive" in parts or "google drive" in parts


def photo_date(item: dict) -> Optional[date]:
    """Date a photo was taken (camera EXIF data), falling back to the date it was
    added to Drive. `item` is a Drive API file resource."""
    taken = (item.get("imageMediaMetadata") or {}).get("time")  # "2019:07:14 18:22:05"
    if taken:
        try:
            return datetime.strptime(taken[:10], "%Y:%m:%d").date()
        except ValueError:
            pass
    created = item.get("createdTime")  # "2019-07-14T18:22:05.000Z"
    if created:
        try:
            return date.fromisoformat(created[:10])
        except ValueError:
            pass
    return None


def parse_day(text: str) -> Optional[date]:
    """Parse a YYYY-MM-DD date typed by the user. Empty means 'no limit'."""
    text = (text or "").strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise BackupError(f"'{text}' is not a valid date. Use the form YYYY-MM-DD, e.g. 2019-07-14.")


class _HashingWriter:
    """File-like wrapper that hashes and counts bytes as they are written."""

    def __init__(self, fh):
        self._fh = fh
        self._md5 = hashlib.md5()
        self.size = 0

    def write(self, data: bytes) -> int:
        self._md5.update(data)
        self.size += len(data)
        return self._fh.write(data)

    @property
    def md5(self) -> str:
        return self._md5.hexdigest()


@dataclass
class DriveFile:
    id: str
    name: str
    mime_type: str
    size: int
    md5: str
    modified_time: str = ""
    drive_path: list = field(default_factory=list)  # folder names from My Drive root
    taken: Optional[date] = None  # date the photo was taken (or uploaded, if unknown)

    @property
    def display_path(self) -> str:
        return "/".join(["My Drive", *self.drive_path, self.name])


# --------------------------------------------------------------------------- #
# Ledger: a small database inside the backup folder remembering what was verified
# --------------------------------------------------------------------------- #

class Ledger:
    def __init__(self, backup_dir: Path):
        d = Path(backup_dir) / LEDGER_DIRNAME
        d.mkdir(parents=True, exist_ok=True)
        self.path = d / "ledger.sqlite3"
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA synchronous=FULL")
        self._conn.execute(
            """CREATE TABLE IF NOT EXISTS files (
                   id TEXT PRIMARY KEY,
                   name TEXT, drive_path TEXT, mime_type TEXT,
                   size INTEGER, md5 TEXT,
                   local_path TEXT,
                   status TEXT, error TEXT, updated_at TEXT, taken_date TEXT)"""
        )
        cols = {r[1] for r in self._conn.execute("PRAGMA table_info(files)")}
        if "taken_date" not in cols:
            self._conn.execute("ALTER TABLE files ADD COLUMN taken_date TEXT")
        self._conn.commit()

    def get(self, file_id: str) -> Optional[dict]:
        with self._lock:
            r = self._conn.execute("SELECT * FROM files WHERE id=?", (file_id,)).fetchone()
        return dict(r) if r else None

    def record(self, f: DriveFile, status: str, local_path: Optional[str] = None,
               error: Optional[str] = None) -> None:
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self._lock:
            self._conn.execute(
                """INSERT INTO files (id, name, drive_path, mime_type, size, md5,
                                      local_path, status, error, updated_at, taken_date)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(id) DO UPDATE SET
                     name=excluded.name, drive_path=excluded.drive_path,
                     mime_type=excluded.mime_type, size=excluded.size, md5=excluded.md5,
                     local_path=COALESCE(excluded.local_path, files.local_path),
                     status=excluded.status, error=excluded.error,
                     updated_at=excluded.updated_at, taken_date=excluded.taken_date""",
                (f.id, f.name, f.display_path, f.mime_type, f.size, f.md5,
                 local_path, status, error, now,
                 f.taken.isoformat() if f.taken else None),
            )
            self._conn.commit()

    def set_status(self, file_id: str, status: str, error: Optional[str] = None) -> None:
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self._lock:
            self._conn.execute("UPDATE files SET status=?, error=?, updated_at=? WHERE id=?",
                               (status, error, now, file_id))
            self._conn.commit()

    def by_status(self, status: str) -> list:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM files WHERE status=? ORDER BY drive_path",
                                      (status,)).fetchall()
        return [dict(r) for r in rows]

    def all(self) -> list:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM files ORDER BY drive_path").fetchall()
        return [dict(r) for r in rows]

    def counts(self) -> dict:
        with self._lock:
            rows = self._conn.execute(
                "SELECT status, COUNT(*), COALESCE(SUM(size),0) FROM files GROUP BY status"
            ).fetchall()
        return {r[0]: (r[1], r[2]) for r in rows}

    def close(self):
        with self._lock:
            self._conn.close()


# --------------------------------------------------------------------------- #
# Google Drive client
# --------------------------------------------------------------------------- #

class GoogleDriveClient:
    """Thin wrapper around the Drive v3 API. One API connection per thread."""

    def __init__(self, creds):
        self._creds = creds
        self._local = threading.local()

    @classmethod
    def sign_in(cls, credentials_file: Path, token_file: Path) -> "GoogleDriveClient":
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow

        creds = None
        token_file = Path(token_file)
        if token_file.exists():
            try:
                creds = Credentials.from_authorized_user_file(str(token_file), SCOPES)
            except Exception:
                creds = None
        if creds and not creds.valid and creds.expired and creds.refresh_token:
            try:
                creds.refresh(Request())
            except Exception:
                creds = None
        if not creds or not creds.valid:
            flow = InstalledAppFlow.from_client_secrets_file(str(credentials_file), SCOPES)
            creds = flow.run_local_server(port=0)
        token_file.parent.mkdir(parents=True, exist_ok=True)
        token_file.write_text(creds.to_json())
        try:
            os.chmod(token_file, 0o600)
        except OSError:
            pass
        return cls(creds)

    def _svc(self):
        svc = getattr(self._local, "svc", None)
        if svc is None:
            from googleapiclient.discovery import build
            svc = build("drive", "v3", credentials=self._creds, cache_discovery=False)
            self._local.svc = svc
        return svc

    def account_email(self) -> str:
        about = self._svc().about().get(fields="user(emailAddress)").execute(num_retries=5)
        return about.get("user", {}).get("emailAddress", "?")

    def root_id(self) -> str:
        return self._svc().files().get(fileId="root", fields="id").execute(num_retries=5)["id"]

    def _list(self, q: str, fields: str):
        token = None
        while True:
            resp = self._svc().files().list(
                q=q, spaces="drive", corpora="user", pageSize=1000, pageToken=token,
                fields=f"nextPageToken, files({fields})",
            ).execute(num_retries=5)
            yield from resp.get("files", [])
            token = resp.get("nextPageToken")
            if not token:
                return

    def list_folders(self) -> list:
        return list(self._list(f"mimeType = '{FOLDER_MIME}' and trashed = false",
                               "id, name, parents"))

    def list_media(self, include_videos: bool) -> list:
        types = "mimeType contains 'image/'"
        if include_videos:
            types += " or mimeType contains 'video/'"
        q = f"trashed = false and 'me' in owners and ({types})"
        return list(self._list(q, "id, name, mimeType, size, md5Checksum, parents, modifiedTime, createdTime, "
                               "imageMediaMetadata(time)"))

    def download(self, file_id: str, fh) -> None:
        from googleapiclient.http import MediaIoBaseDownload
        request = self._svc().files().get_media(fileId=file_id)
        dl = MediaIoBaseDownload(fh, request, chunksize=DOWNLOAD_CHUNK)
        done = False
        while not done:
            _, done = dl.next_chunk(num_retries=5)

    def get_metadata(self, file_id: str) -> dict:
        return self._svc().files().get(
            fileId=file_id, fields="id, name, size, md5Checksum, trashed, ownedByMe"
        ).execute(num_retries=5)

    def trash(self, file_id: str) -> bool:
        # Moves to trash only. Permanent deletion is deliberately never used.
        resp = self._svc().files().update(
            fileId=file_id, body={"trashed": True}, fields="id, trashed"
        ).execute(num_retries=5)
        return bool(resp.get("trashed"))


# --------------------------------------------------------------------------- #
# Engine
# --------------------------------------------------------------------------- #

def _noop(*_a, **_k):
    pass


def human_size(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n} B"


class BackupEngine:
    def __init__(self, client, backup_dir, log: Callable = print,
                 progress: Callable = _noop, workers: int = 4,
                 stop_event: Optional[threading.Event] = None):
        self.client = client
        self.backup_dir = Path(backup_dir).expanduser().resolve()
        if looks_like_drive_synced_folder(self.backup_dir):
            raise BackupError(
                "This backup folder looks like it is synced by Google Drive. If photos were "
                "backed up there, removing them from Drive would delete them here too. "
                "Please choose a normal folder or an external drive."
            )
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        self.ledger = Ledger(self.backup_dir)
        self.log = log
        self.progress = progress
        self.workers = max(1, workers)
        self.stop_event = stop_event or threading.Event()
        self._path_lock = threading.Lock()
        self._reserved: set = set()

    # ----- scan -------------------------------------------------------------

    def scan(self, include_videos: bool = True, date_from: Optional[date] = None,
             date_to: Optional[date] = None) -> list:
        """List photos/videos. date_from/date_to (inclusive) filter by the date each
        photo was taken; files with no known date are left out when a range is set."""
        if date_from and date_to and date_from > date_to:
            raise BackupError("The 'From' date is after the 'To' date.")
        self.log("Reading your Drive folder structure...")
        root = self.client.root_id()
        folders = {f["id"]: f for f in self.client.list_folders()}
        cache: dict = {}

        def path_of(folder_id: str) -> list:
            if folder_id in cache:
                return cache[folder_id]
            chain, cur, seen = [], folder_id, set()
            while cur and cur != root and cur in folders and cur not in seen:
                seen.add(cur)
                chain.append(folders[cur]["name"])
                parents = folders[cur].get("parents") or []
                cur = parents[0] if parents else None
            result = list(reversed(chain))
            cache[folder_id] = result
            return result

        self.log("Looking for photos" + (" and videos" if include_videos else "") + "...")
        files, skipped, out_of_range = [], 0, 0
        for item in self.client.list_media(include_videos):
            taken = photo_date(item)
            if date_from or date_to:
                if taken is None or (date_from and taken < date_from) or \
                        (date_to and taken > date_to):
                    out_of_range += 1
                    continue
            md5, size = item.get("md5Checksum"), item.get("size")
            if not md5 or size is None:
                skipped += 1
                self.log(f"  Skipping (Drive gives no checksum, can't verify): {item.get('name')}")
                continue
            parents = item.get("parents") or []
            files.append(DriveFile(
                id=item["id"], name=item.get("name", "untitled"),
                mime_type=item.get("mimeType", ""), size=int(size), md5=md5.lower(),
                modified_time=item.get("modifiedTime", ""),
                drive_path=path_of(parents[0]) if parents else [],
                taken=taken,
            ))
        total = sum(f.size for f in files)
        rng = ""
        if date_from or date_to:
            rng = (f" taken {'from ' + date_from.isoformat() if date_from else ''}"
                   f"{' ' if date_from and date_to else ''}"
                   f"{'up to ' + date_to.isoformat() if date_to else ''}")
        self.log(f"Found {len(files)} files{rng} ({human_size(total)})."
                 + (f" {out_of_range} outside the date range." if out_of_range else "")
                 + (f" {skipped} skipped." if skipped else ""))
        return files

    # ----- backup -----------------------------------------------------------

    def _already_safe(self, f: DriveFile) -> bool:
        row = self.ledger.get(f.id)
        if not row or row["status"] not in (VERIFIED, TRASHED) or row["md5"] != f.md5:
            return False
        p = self.backup_dir / row["local_path"]
        return p.is_file() and p.stat().st_size == f.size

    def _target_dir(self, f: DriveFile) -> Path:
        d = self.backup_dir
        for part in f.drive_path:
            d = d / safe_name(part)
        return d

    def _choose_path(self, target_dir: Path, f: DriveFile):
        """Pick a local filename that never overwrites anything.
        Returns (path, already_present_with_same_content)."""
        name = safe_name(f.name)
        stem, ext = os.path.splitext(name)
        candidates = [name, f"{stem} ({f.id[:8]}){ext}", f"{stem} ({f.id}){ext}"]
        with self._path_lock:
            for c in candidates:
                p = target_dir / c
                key = str(p).lower()
                if key in self._reserved:
                    continue
                if p.exists():
                    if p.is_file() and p.stat().st_size == f.size and md5_of_file(p) == f.md5:
                        return p, True
                    continue
                self._reserved.add(key)
                return p, False
        raise BackupError(f"Could not find a free filename for {f.display_path}")

    def _place(self, part: Path, final: Path) -> None:
        """Move the verified temp file into place without ever overwriting."""
        try:
            os.link(part, final)  # fails if `final` exists
            part.unlink()
            return
        except FileExistsError:
            raise BackupError(f"Refusing to overwrite existing file {final}")
        except (OSError, NotImplementedError, AttributeError):
            pass  # filesystem without hard links (e.g. exFAT USB drive)
        if final.exists():
            raise BackupError(f"Refusing to overwrite existing file {final}")
        os.rename(part, final)

    def _download_verified(self, f: DriveFile, final: Path) -> None:
        part = final.with_name(final.name + f".{f.id}.part")
        last_err = None
        for attempt in range(1, MAX_ATTEMPTS + 1):
            if self.stop_event.is_set():
                raise BackupError("stopped")
            try:
                with open(part, "wb") as fh:
                    w = _HashingWriter(fh)
                    self.client.download(f.id, w)
                    fh.flush()
                    os.fsync(fh.fileno())
                if w.size != f.size or w.md5 != f.md5:
                    raise IntegrityError(
                        f"download mismatch (got {w.size} bytes / {w.md5}, "
                        f"expected {f.size} / {f.md5})")
                # Re-read what actually landed on disk.
                if md5_of_file(part) != f.md5:
                    raise IntegrityError("file on disk does not match after writing")
                self._place(part, final)
                if f.modified_time:
                    try:
                        ts = datetime.fromisoformat(f.modified_time.replace("Z", "+00:00")).timestamp()
                        os.utime(final, (ts, ts))
                    except (ValueError, OSError):
                        pass
                return
            except Exception as e:  # noqa: BLE001 - retry anything, report the last error
                last_err = e
                if attempt < MAX_ATTEMPTS:
                    self.log(f"  Retry {attempt}/{MAX_ATTEMPTS - 1} for {f.name}: {e}")
            finally:
                if part.exists():
                    try:
                        part.unlink()
                    except OSError:
                        pass
        raise BackupError(str(last_err))

    def _backup_one(self, f: DriveFile) -> str:
        if self._already_safe(f):
            return "already"
        target_dir = self._target_dir(f)
        target_dir.mkdir(parents=True, exist_ok=True)
        final, present = self._choose_path(target_dir, f)
        if not present:
            self._download_verified(f, final)
        rel = final.relative_to(self.backup_dir).as_posix()
        self.ledger.record(f, VERIFIED, local_path=rel)
        return "existing" if present else "downloaded"

    def backup(self, files: list) -> dict:
        todo = [f for f in files if not self._already_safe(f)]
        need = sum(f.size for f in todo)
        free = shutil.disk_usage(self.backup_dir).free
        if need > free - DISK_SPACE_MARGIN:
            raise BackupError(
                f"Not enough free space in the backup folder: need {human_size(need)}, "
                f"only {human_size(free)} free (and 1 GB is kept spare). "
                f"Free up space or choose a bigger drive.")
        self.log(f"Backing up {len(todo)} files ({human_size(need)}); "
                 f"{len(files) - len(todo)} already backed up.")
        result = {"downloaded": 0, "existing": 0, "already": len(files) - len(todo),
                  "failed": 0}
        done = 0
        self.progress(done, len(todo))
        with ThreadPoolExecutor(max_workers=self.workers) as pool:
            futures = {pool.submit(self._backup_one, f): f for f in todo}
            for fut in as_completed(futures):
                f = futures[fut]
                try:
                    outcome = fut.result()
                    result[outcome] += 1
                    self.log(f"  OK  {f.display_path}")
                except Exception as e:  # noqa: BLE001
                    if self.stop_event.is_set():
                        pass  # stopped by user; nothing was marked as backed up
                    else:
                        result["failed"] += 1
                        self.ledger.record(f, FAILED, error=str(e))
                        self.log(f"  FAILED  {f.display_path}: {e}")
                done += 1
                self.progress(done, len(todo))
                if self.stop_event.is_set():
                    for other in futures:
                        other.cancel()
        self.log(f"Backup finished: {result['downloaded']} downloaded, "
                 f"{result['existing']} were already in the folder, "
                 f"{result['already']} done earlier, {result['failed']} failed.")
        self.export_manifest()
        return result

    # ----- move to trash ------------------------------------------------------

    def _trash_one(self, row: dict, dry_run: bool) -> str:
        local = self.backup_dir / row["local_path"]
        if not local.is_file():
            return f"skip: local copy is missing ({row['local_path']})"
        if local.stat().st_size != row["size"] or md5_of_file(local) != row["md5"]:
            return "skip: local copy no longer matches - run Back up again"
        try:
            meta = self.client.get_metadata(row["id"])
        except Exception as e:  # noqa: BLE001
            return f"skip: could not check Drive file ({e})"
        if meta.get("trashed"):
            self.ledger.set_status(row["id"], TRASHED)
            return "already in trash"
        if not meta.get("ownedByMe", False):
            return "skip: not owned by you"
        if (meta.get("md5Checksum") or "").lower() != row["md5"] or \
                int(meta.get("size") or -1) != row["size"]:
            return "skip: file changed on Drive since backup - run Back up again"
        if dry_run:
            return "would move to trash"
        if not self.client.trash(row["id"]):
            return "skip: Drive did not confirm the move to trash"
        self.ledger.set_status(row["id"], TRASHED)
        return "moved to trash"

    def trash_verified(self, dry_run: bool = True, only_ids=None) -> dict:
        """Move verified files to the Drive trash. If only_ids is given (e.g. the files
        from the current date-range scan), files outside that set are left alone."""
        rows = self.ledger.by_status(VERIFIED)
        if only_ids is not None:
            only_ids = set(only_ids)
            rows = [r for r in rows if r["id"] in only_ids]
        self.log(("PREVIEW (nothing will be changed): " if dry_run else "")
                 + f"Re-checking {len(rows)} backed-up files before moving them to Drive trash...")
        summary: dict = {}
        done = 0
        self.progress(done, len(rows))
        with ThreadPoolExecutor(max_workers=self.workers) as pool:
            futures = {pool.submit(self._trash_one, r, dry_run): r for r in rows}
            for fut in as_completed(futures):
                r = futures[fut]
                try:
                    outcome = fut.result()
                except Exception as e:  # noqa: BLE001
                    outcome = f"skip: error ({e})"
                key = outcome.split(" (")[0] if outcome.startswith("skip") else outcome
                summary[key] = summary.get(key, 0) + 1
                self.log(f"  {outcome}: {r['drive_path']}")
                done += 1
                self.progress(done, len(rows))
                if self.stop_event.is_set():
                    for other in futures:
                        other.cancel()
        self.log("Summary: " + ", ".join(f"{v} {k}" for k, v in summary.items()) if summary
                 else "Nothing to do - back up some files first.")
        self.export_manifest()
        return summary

    # ----- manifest -------------------------------------------------------------

    def export_manifest(self) -> Path:
        out = self.backup_dir / LEDGER_DIRNAME / "manifest.csv"
        with open(out, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["status", "drive_path", "local_path", "taken_date", "size_bytes", "md5",
                        "updated_at",
                        "error", "drive_file_id"])
            for r in self.ledger.all():
                w.writerow([r["status"], r["drive_path"], r["local_path"], r["taken_date"],
                            r["size"], r["md5"],
                            r["updated_at"], r["error"], r["id"]])
        return out
