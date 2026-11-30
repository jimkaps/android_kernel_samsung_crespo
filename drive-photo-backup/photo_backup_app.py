"""
Drive Photo Backup - a simple window for downloading your photos from Google Drive
and then (only after they are verified) moving them to the Drive trash.

Run:  python photo_backup_app.py
"""
from __future__ import annotations

import json
import queue
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk
from tkinter.scrolledtext import ScrolledText

from photo_backup_core import (TRASHED, VERIFIED, BackupEngine, BackupError,
                               GoogleDriveClient, human_size, parse_day)

APP_DIR = Path.home() / ".drive-photo-backup"
SETTINGS_FILE = APP_DIR / "settings.json"
TOKEN_FILE = APP_DIR / "token.json"


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Drive Photo Backup")
        self.geometry("820x640")
        self.minsize(640, 480)

        self.client = None
        self.files = []
        self.busy = False
        self.stop_event = threading.Event()
        self.msgs: "queue.Queue" = queue.Queue()

        s = self._load_settings()
        self.cred_var = tk.StringVar(value=s.get("credentials", ""))
        self.dir_var = tk.StringVar(value=s.get("backup_dir", ""))
        self.videos_var = tk.BooleanVar(value=s.get("include_videos", True))
        self.from_var = tk.StringVar(value=s.get("date_from", ""))
        self.to_var = tk.StringVar(value=s.get("date_to", ""))
        self.dry_var = tk.BooleanVar(value=True)
        self.status_var = tk.StringVar(value="Step 1: sign in to Google.")
        self.account_var = tk.StringVar(value="Not signed in")

        self._build()
        self.after(100, self._pump)
        self._refresh_buttons()

    # ----- layout ---------------------------------------------------------------

    def _build(self):
        pad = {"padx": 8, "pady": 4}
        frm = ttk.Frame(self, padding=10)
        frm.pack(fill="both", expand=True)
        frm.columnconfigure(1, weight=1)

        ttk.Label(frm, text="1. Sign in", font=("", 11, "bold")).grid(row=0, column=0, sticky="w", **pad)
        ttk.Label(frm, text="credentials.json:").grid(row=1, column=0, sticky="e", **pad)
        ttk.Entry(frm, textvariable=self.cred_var).grid(row=1, column=1, sticky="ew", **pad)
        ttk.Button(frm, text="Browse…", command=self._pick_cred).grid(row=1, column=2, **pad)
        self.btn_signin = ttk.Button(frm, text="Sign in to Google", command=self._signin)
        self.btn_signin.grid(row=2, column=1, sticky="w", **pad)
        ttk.Label(frm, textvariable=self.account_var, foreground="gray").grid(row=2, column=1, sticky="e", **pad)

        ttk.Label(frm, text="2. Find photos", font=("", 11, "bold")).grid(row=3, column=0, sticky="w", **pad)
        ttk.Label(frm, text="Save backups to:").grid(row=4, column=0, sticky="e", **pad)
        ttk.Entry(frm, textvariable=self.dir_var).grid(row=4, column=1, sticky="ew", **pad)
        ttk.Button(frm, text="Browse…", command=self._pick_dir).grid(row=4, column=2, **pad)
        ttk.Label(frm, text="Taken between:").grid(row=5, column=0, sticky="e", **pad)
        dates = ttk.Frame(frm)
        dates.grid(row=5, column=1, columnspan=2, sticky="w", **pad)
        ttk.Entry(dates, textvariable=self.from_var, width=12).pack(side="left")
        ttk.Label(dates, text=" and ").pack(side="left")
        ttk.Entry(dates, textvariable=self.to_var, width=12).pack(side="left")
        ttk.Label(dates, text="  (YYYY-MM-DD, leave empty for no limit)",
                  foreground="gray").pack(side="left")
        opts = ttk.Frame(frm)
        opts.grid(row=6, column=1, columnspan=2, sticky="ew", **pad)
        ttk.Checkbutton(opts, text="Include videos", variable=self.videos_var).pack(side="left")
        self.btn_scan = ttk.Button(opts, text="Scan Google Drive", command=self._scan)
        self.btn_scan.pack(side="right")

        ttk.Label(frm, text="3. Back up", font=("", 11, "bold")).grid(row=7, column=0, sticky="w", **pad)
        self.btn_backup = ttk.Button(frm, text="Download and verify all", command=self._backup)
        self.btn_backup.grid(row=7, column=1, sticky="w", **pad)

        ttk.Label(frm, text="4. Free up space", font=("", 11, "bold")).grid(row=8, column=0, sticky="w", **pad)
        row7 = ttk.Frame(frm)
        row7.grid(row=8, column=1, columnspan=2, sticky="ew", **pad)
        ttk.Checkbutton(row7, text="Preview only (change nothing)", variable=self.dry_var).pack(side="left")
        self.btn_trash = ttk.Button(row7, text="Move backed-up photos to Drive trash", command=self._trash)
        self.btn_trash.pack(side="right")

        bar = ttk.Frame(frm)
        bar.grid(row=9, column=0, columnspan=3, sticky="ew", **pad)
        bar.columnconfigure(0, weight=1)
        self.progress = ttk.Progressbar(bar, mode="determinate")
        self.progress.grid(row=0, column=0, sticky="ew")
        self.btn_stop = ttk.Button(bar, text="Stop", command=self._stop)
        self.btn_stop.grid(row=0, column=1, padx=(8, 0))
        ttk.Label(frm, textvariable=self.status_var).grid(row=10, column=0, columnspan=3, sticky="w", **pad)

        self.logbox = ScrolledText(frm, height=14, state="disabled", wrap="word")
        self.logbox.grid(row=11, column=0, columnspan=3, sticky="nsew", **pad)
        frm.rowconfigure(11, weight=1)

    # ----- settings ---------------------------------------------------------------

    def _load_settings(self) -> dict:
        try:
            return json.loads(SETTINGS_FILE.read_text())
        except Exception:
            return {}

    def _save_settings(self):
        APP_DIR.mkdir(parents=True, exist_ok=True)
        SETTINGS_FILE.write_text(json.dumps({
            "credentials": self.cred_var.get(), "backup_dir": self.dir_var.get(),
            "include_videos": self.videos_var.get(),
            "date_from": self.from_var.get(), "date_to": self.to_var.get()}, indent=2))

    def _pick_cred(self):
        p = filedialog.askopenfilename(title="Choose credentials.json",
                                       filetypes=[("JSON", "*.json"), ("All files", "*")])
        if p:
            self.cred_var.set(p)

    def _pick_dir(self):
        p = filedialog.askdirectory(title="Choose where to save your photos")
        if p:
            self.dir_var.set(p)
            self.files = []
            self._refresh_buttons()

    # ----- background work plumbing ---------------------------------------------------

    def log(self, text: str):
        self.msgs.put(("log", text))

    def _progress(self, done: int, total: int):
        self.msgs.put(("progress", (done, total)))

    def _pump(self):
        try:
            while True:
                kind, val = self.msgs.get_nowait()
                if kind == "log":
                    self.logbox.configure(state="normal")
                    self.logbox.insert("end", val + "\n")
                    self.logbox.see("end")
                    self.logbox.configure(state="disabled")
                elif kind == "progress":
                    done, total = val
                    self.progress["maximum"] = max(total, 1)
                    self.progress["value"] = done
                    self.status_var.set(f"{done} / {total}")
                elif kind == "status":
                    self.status_var.set(val)
                elif kind == "account":
                    self.account_var.set(val)
                elif kind == "error":
                    messagebox.showerror("Drive Photo Backup", val)
                elif kind == "info":
                    messagebox.showinfo("Drive Photo Backup", val)
                elif kind == "done":
                    self.busy = False
                    self._refresh_buttons()
        except queue.Empty:
            pass
        self.after(100, self._pump)

    def _run(self, fn):
        if self.busy:
            return
        self.busy = True
        self.stop_event.clear()
        self._refresh_buttons()

        def worker():
            try:
                fn()
            except BackupError as e:
                self.log(f"ERROR: {e}")
                self.msgs.put(("error", str(e)))
            except Exception as e:  # noqa: BLE001
                self.log(f"ERROR: {type(e).__name__}: {e}")
                self.msgs.put(("error", f"{type(e).__name__}: {e}"))
            finally:
                self.msgs.put(("done", None))

        threading.Thread(target=worker, daemon=True).start()

    def _refresh_buttons(self):
        idle = not self.busy
        signed = self.client is not None
        self.btn_signin["state"] = "normal" if idle else "disabled"
        self.btn_scan["state"] = "normal" if idle and signed else "disabled"
        self.btn_backup["state"] = "normal" if idle and signed and self.files else "disabled"
        self.btn_trash["state"] = "normal" if idle and signed and self.files else "disabled"
        self.btn_stop["state"] = "normal" if self.busy else "disabled"

    def _engine(self) -> BackupEngine:
        d = self.dir_var.get().strip()
        if not d:
            raise BackupError("Choose a folder to save your backups in (step 2).")
        return BackupEngine(self.client, d, log=self.log, progress=self._progress,
                            stop_event=self.stop_event)

    def _stop(self):
        self.stop_event.set()
        self.log("Stopping after the current files finish…")

    # ----- actions ------------------------------------------------------------------

    def _signin(self):
        cred = self.cred_var.get().strip()
        if not cred or not Path(cred).is_file():
            messagebox.showerror("Drive Photo Backup",
                                 "Choose your credentials.json file first (see README).")
            return
        self._save_settings()

        def work():
            self.msgs.put(("status", "A browser window will open - sign in and allow access."))
            self.client = GoogleDriveClient.sign_in(Path(cred), TOKEN_FILE)
            email = self.client.account_email()
            self.msgs.put(("account", f"Signed in as {email}"))
            self.msgs.put(("status", "Step 2: choose a backup folder and scan."))
            self.log(f"Signed in as {email}")
        self._run(work)

    def _scan(self):
        self._save_settings()

        def work():
            d_from, d_to = parse_day(self.from_var.get()), parse_day(self.to_var.get())
            eng = self._engine()
            self.files = []
            self.files = eng.scan(include_videos=self.videos_var.get(),
                                  date_from=d_from, date_to=d_to)
            total = sum(f.size for f in self.files)
            self.msgs.put(("status", f"Found {len(self.files)} files ({human_size(total)}). "
                                     f"Step 3: back them up."))
        self._run(work)

    def _backup(self):
        self._save_settings()

        def work():
            eng = self._engine()
            r = eng.backup(self.files)
            c = eng.ledger.counts()
            safe = c.get(VERIFIED, (0, 0))[0]
            msg = (f"Backup finished.\n\n{r['downloaded']} downloaded and verified\n"
                   f"{r['existing'] + r['already']} were already backed up\n"
                   f"{r['failed']} failed\n\n"
                   f"{safe} files are now safely backed up and ready for step 4.")
            if r["failed"]:
                msg += "\n\nFailed files stay on Drive. You can run step 3 again to retry them."
            self.msgs.put(("status", "Step 4: preview, then move backed-up files to the Drive trash."))
            self.msgs.put(("info", msg))
        self._run(work)

    def _trash(self):
        dry = self.dry_var.get()
        if not dry:
            if not messagebox.askyesno(
                    "Move to Drive trash?",
                    f"This applies only to the {len(self.files)} files found by your last scan "
                    "(your selected date range).\n\n"
                    "Each file will be re-checked against your local copy first, and only "
                    "files that match exactly will be moved to the Google Drive trash.\n\n"
                    "Files in the trash can be restored for 30 days.\n"
                    "Your storage is only freed once the trash is emptied - this app never "
                    "does that, you do it yourself when you're happy.\n\nContinue?"):
                return
            typed = simpledialog.askstring("Confirm", 'Type TRASH to confirm:', parent=self)
            if (typed or "").strip().upper() != "TRASH":
                self.log("Cancelled - nothing was moved.")
                return

        def work():
            eng = self._engine()
            summary = eng.trash_verified(dry_run=dry, only_ids=[f.id for f in self.files])
            if dry:
                n = summary.get("would move to trash", 0)
                self.msgs.put(("info", f"Preview: {n} files would be moved to the Drive trash.\n\n"
                                       "Nothing has been changed. Untick 'Preview only' and press "
                                       "the button again to do it for real."))
            else:
                c = eng.ledger.counts()
                n, size = c.get(TRASHED, (0, 0))
                self.msgs.put(("info", f"Done. {n} files ({human_size(size)}) are in the Drive "
                                       "trash in total.\n\nCheck your backup folder, keep a second "
                                       "copy, then empty the trash at drive.google.com/drive/trash "
                                       "to free the space."))
        self._run(work)


if __name__ == "__main__":
    App().mainloop()
