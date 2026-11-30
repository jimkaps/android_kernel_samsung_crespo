"""Safety tests using a fake Google Drive.  Run:  python -m unittest -v"""
import hashlib
import tempfile
import unittest
from pathlib import Path

from datetime import date

from photo_backup_core import (FAILED, TRASHED, VERIFIED, BackupEngine, BackupError,
                               looks_like_drive_synced_folder, parse_day, photo_date,
                               safe_name)


class FakeDrive:
    def __init__(self):
        self.files = {}      # id -> dict
        self.folders = {"f1": {"id": "f1", "name": "Holidays", "parents": ["root"]},
                        "f2": {"id": "f2", "name": "2019", "parents": ["f1"]}}
        self.corrupt = set()  # ids whose downloads return wrong bytes
        self.trashed_calls = []

    def add(self, fid, name, data, parent="root", mime="image/jpeg", taken=None,
            created="2020-01-02T03:04:05.000Z"):
        self.files[fid] = {"id": fid, "name": name, "mimeType": mime, "data": data,
                           "parents": [parent], "trashed": False, "ownedByMe": True,
                           "taken": taken, "created": created}

    def root_id(self):
        return "root"

    def list_folders(self):
        return list(self.folders.values())

    def list_media(self, include_videos):
        out = []
        for f in self.files.values():
            if f["trashed"] or (f["mimeType"].startswith("video/") and not include_videos):
                continue
            out.append({"id": f["id"], "name": f["name"], "mimeType": f["mimeType"],
                        "size": str(len(f["data"])),
                        "md5Checksum": hashlib.md5(f["data"]).hexdigest(),
                        "parents": f["parents"], "modifiedTime": "2020-01-02T03:04:05.000Z",
                        "createdTime": f["created"],
                        **({"imageMediaMetadata": {"time": f["taken"]}} if f["taken"] else {})})
        return out

    def download(self, fid, fh):
        data = self.files[fid]["data"]
        if fid in self.corrupt:
            data = data[:-1] + b"X"
        fh.write(data[: len(data) // 2])
        fh.write(data[len(data) // 2:])

    def get_metadata(self, fid):
        f = self.files[fid]
        return {"id": fid, "size": str(len(f["data"])),
                "md5Checksum": hashlib.md5(f["data"]).hexdigest(),
                "trashed": f["trashed"], "ownedByMe": f["ownedByMe"]}

    def trash(self, fid):
        self.trashed_calls.append(fid)
        self.files[fid]["trashed"] = True
        return True


class SafetyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name) / "backup"
        self.drive = FakeDrive()
        self.logs = []

    def tearDown(self):
        self.tmp.cleanup()

    def engine(self):
        return BackupEngine(self.drive, self.dir, log=self.logs.append, workers=3)

    def test_full_flow_keeps_folders_and_trashes_only_after_verify(self):
        self.drive.add("a", "beach.jpg", b"beach" * 1000, parent="f2")
        self.drive.add("b", "cat.png", b"cat" * 500)
        self.drive.add("v", "clip.mp4", b"video" * 100, mime="video/mp4")
        e = self.engine()
        files = e.scan(include_videos=True)
        self.assertEqual(len(files), 3)
        r = e.backup(files)
        self.assertEqual(r["downloaded"], 3)
        self.assertEqual((self.dir / "Holidays/2019/beach.jpg").read_bytes(), b"beach" * 1000)
        self.assertTrue((self.dir / "cat.png").is_file())

        preview = e.trash_verified(dry_run=True)
        self.assertEqual(preview, {"would move to trash": 3})
        self.assertEqual(self.drive.trashed_calls, [])  # preview changed nothing

        e.trash_verified(dry_run=False)
        self.assertEqual(sorted(self.drive.trashed_calls), ["a", "b", "v"])
        self.assertEqual(len(e.ledger.by_status(TRASHED)), 3)

    def test_corrupt_download_is_never_saved_or_trashed(self):
        self.drive.add("a", "x.jpg", b"good data" * 100)
        self.drive.corrupt.add("a")
        e = self.engine()
        r = e.backup(e.scan())
        self.assertEqual(r["failed"], 1)
        self.assertFalse((self.dir / "x.jpg").exists())
        self.assertEqual(list(self.dir.glob("*.part")), [])
        self.assertEqual(e.ledger.get("a")["status"], FAILED)
        e.trash_verified(dry_run=False)
        self.assertEqual(self.drive.trashed_calls, [])

    def test_not_trashed_if_local_copy_deleted_or_modified(self):
        self.drive.add("a", "one.jpg", b"1" * 100)
        self.drive.add("b", "two.jpg", b"2" * 100)
        e = self.engine()
        e.backup(e.scan())
        (self.dir / "one.jpg").unlink()
        (self.dir / "two.jpg").write_bytes(b"2" * 99 + b"!")
        e.trash_verified(dry_run=False)
        self.assertEqual(self.drive.trashed_calls, [])

    def test_not_trashed_if_drive_file_changed_after_backup(self):
        self.drive.add("a", "one.jpg", b"old")
        e = self.engine()
        e.backup(e.scan())
        self.drive.files["a"]["data"] = b"new edited version"
        e.trash_verified(dry_run=False)
        self.assertEqual(self.drive.trashed_calls, [])

    def test_not_trashed_if_not_owned(self):
        self.drive.add("a", "one.jpg", b"abc")
        e = self.engine()
        e.backup(e.scan())
        self.drive.files["a"]["ownedByMe"] = False
        e.trash_verified(dry_run=False)
        self.assertEqual(self.drive.trashed_calls, [])

    def test_never_overwrites_existing_local_files(self):
        self.dir.mkdir(parents=True)
        (self.dir / "img.jpg").write_bytes(b"my precious local file")
        self.drive.add("abcdefghij", "img.jpg", b"drive photo")
        self.drive.add("zzzzzzzzzz", "img.jpg", b"another photo, same name")
        e = self.engine()
        e.backup(e.scan())
        self.assertEqual((self.dir / "img.jpg").read_bytes(), b"my precious local file")
        contents = sorted(p.read_bytes() for p in self.dir.glob("img*.jpg"))
        self.assertEqual(contents, sorted([b"my precious local file", b"drive photo",
                                           b"another photo, same name"]))

    def test_rerun_is_resumable_and_does_not_redownload(self):
        self.drive.add("a", "one.jpg", b"abc")
        e = self.engine()
        files = e.scan()
        e.backup(files)
        r = self.engine().backup(files)
        self.assertEqual(r["already"], 1)
        self.assertEqual(r["downloaded"], 0)

    def test_redownloads_if_backup_file_went_missing(self):
        self.drive.add("a", "one.jpg", b"abc")
        e = self.engine()
        files = e.scan()
        e.backup(files)
        (self.dir / "one.jpg").unlink()
        r = e.backup(files)
        self.assertEqual(r["downloaded"], 1)
        self.assertEqual(e.ledger.get("a")["status"], VERIFIED)

    def test_refuses_drive_synced_folder(self):
        self.assertTrue(looks_like_drive_synced_folder(Path("/Users/me/Google Drive/backup")))
        self.assertTrue(looks_like_drive_synced_folder(
            Path("/Users/me/Library/CloudStorage/GoogleDrive-x@gmail.com/My Drive/b")))
        self.assertFalse(looks_like_drive_synced_folder(Path("/Volumes/USB/photos")))
        with self.assertRaises(BackupError):
            BackupEngine(self.drive, Path(self.tmp.name) / "My Drive" / "photos")

    def test_date_range_filters_by_taken_date_and_limits_trash(self):
        self.drive.add("old", "old.jpg", b"o", taken="2015:06:01 10:00:00")
        self.drive.add("mid", "mid.jpg", b"m", taken="2019:07:14 18:22:05")
        self.drive.add("edge", "edge.jpg", b"e", taken="2019:12:31 23:59:59")
        self.drive.add("noexif", "scan.jpg", b"n", created="2019-03-03T00:00:00.000Z")
        self.drive.add("new", "new.jpg", b"w", taken="2023:01:01 00:00:00")
        e = self.engine()
        everything = e.scan()
        e.backup(everything)  # all five backed up
        picked = e.scan(date_from=date(2019, 1, 1), date_to=date(2019, 12, 31))
        self.assertEqual(sorted(f.id for f in picked), ["edge", "mid", "noexif"])
        e.trash_verified(dry_run=False, only_ids=[f.id for f in picked])
        self.assertEqual(sorted(self.drive.trashed_calls), ["edge", "mid", "noexif"])
        self.assertEqual(e.ledger.get("old")["status"], VERIFIED)  # outside range: untouched
        only_to = e.scan(date_to=date(2016, 1, 1))
        self.assertEqual([f.id for f in only_to], ["old"])

    def test_date_helpers(self):
        self.assertEqual(photo_date({"imageMediaMetadata": {"time": "2019:07:14 18:22:05"},
                                     "createdTime": "2021-01-01T00:00:00Z"}), date(2019, 7, 14))
        self.assertEqual(photo_date({"createdTime": "2021-01-01T00:00:00Z"}), date(2021, 1, 1))
        self.assertEqual(photo_date({"imageMediaMetadata": {"time": "0000:00:00 00:00:00"},
                                     "createdTime": "2021-01-01T00:00:00Z"}), date(2021, 1, 1))
        self.assertIsNone(parse_day("  "))
        with self.assertRaises(BackupError):
            parse_day("14/07/2019")
        with self.assertRaises(BackupError):
            self.engine().scan(date_from=date(2020, 1, 1), date_to=date(2019, 1, 1))

    def test_safe_name(self):
        self.assertEqual(safe_name('a/b:c?.jpg'), "a_b_c_.jpg")
        self.assertEqual(safe_name("CON.jpg"), "_CON.jpg")
        self.assertEqual(safe_name(""), "untitled")
        long = safe_name("x" * 400 + ".jpeg")
        self.assertTrue(long.endswith(".jpeg") and len(long.encode()) <= 180)


if __name__ == "__main__":
    unittest.main()
