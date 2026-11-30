# Drive Photo Backup

A small desktop app that downloads all your photos (and optionally videos) from
**Google Drive** to your computer or an external drive. Once each file is verified,
it can move them to the Drive trash so you get your storage back.

## How it keeps your photos safe

- **Checksums.** Google stores an MD5 checksum for every file. Each download is compared
  against it twice: as it streams in, and again after reading it back from disk.
  A file only counts as "backed up" if both match exactly.
- **Removal is a separate, final step.** You have to press a different button, untick
  "Preview only", confirm, and type `TRASH`.
- **Re-checked right before removal.** Just before each file is trashed, the app re-reads
  your local copy from disk and re-checks the file on Drive. If the local copy is missing
  or edited, or the Drive file changed after the backup, it is skipped.
- **Trash only, never delete.** The app only moves files to the Google Drive trash, where
  you can restore them for 30 days. It never permanently deletes anything and never
  empties the trash. You do that yourself once you are happy.
- **Never overwrites.** If a file with the same name already exists, the new one gets a
  slightly different name instead.
- **Refuses Drive-synced folders.** If your backup folder were synced by Google Drive for
  desktop, removing photos from Drive would also delete the backup. The app refuses to use
  such a folder.
- **Resumable.** You can stop at any time and run it again. Files that are already done
  are skipped.
- **Record of everything.** `.drive-photo-backup/manifest.csv` inside your backup folder
  lists every file: where it was on Drive, where it is now, its checksum and its status.

> **Important:** once the trash is emptied, the copy on your computer is the only copy.
> Disks fail. Before emptying the trash, make a **second copy** on another drive
> (or another cloud service).

## Quick start on a Mac

1. Unzip `drive-photo-backup.zip` (double-click it), for example into your *Documents* folder.
2. Install Python from <https://www.python.org/downloads/macos/> (the official installer;
   it includes what the app needs to show its window).
3. Get your `credentials.json` from Google (step 3 below) and put it in the same folder.
4. Double-click **`run_mac.command`**. If macOS says it can't be opened because it's from
   an unidentified developer: right-click the file → **Open** → **Open**.
   (Or open Terminal, type `bash ` and drag the file into the window, then press Enter.)

The first start takes a minute while it installs the Google libraries; after that it opens straight away.

## Setup (one time, about 10 minutes)

### 1. Install Python
Download Python 3.9 or newer from <https://www.python.org/downloads/>.
On Windows, tick **"Add Python to PATH"** during installation.

### 2. Install the app's dependencies
Open a terminal (Windows: *Command Prompt*; Mac: *Terminal*), go to this folder and run:

```
pip install -r requirements.txt
```
(On a Mac you may need `pip3` instead of `pip`.)

### 3. Get a `credentials.json` from Google
Google requires every app that accesses Drive to have its own key. You create
your own, so your data goes only between your computer and Google.

1. Go to <https://console.cloud.google.com/> and sign in with the Google account that has the photos.
2. Create a new project (top bar → project picker → **New project**), e.g. "Photo backup".
3. Go to **APIs & Services → Library**, search for **Google Drive API** and click **Enable**.
4. Go to **Google Auth Platform** (or **APIs & Services → OAuth consent screen**) and click **Get started**:
   - App name: anything, e.g. "Photo backup"; support email: your email.
   - Audience: **External**.
   - Finish the steps, then under **Audience → Test users**, add **your own Gmail address**.
5. Go to **Clients** (or **Credentials → Create credentials → OAuth client ID**):
   - Application type: **Desktop app** → **Create**.
   - Click **Download JSON**, and save the file as `credentials.json`. Keep it private.

## Using it

```
python photo_backup_app.py
```

1. **Sign in.** Choose your `credentials.json` and click *Sign in to Google*. A browser opens.
   Google will say *"Google hasn't verified this app"*. That's expected, because it's your
   own app. Click **Continue** and allow access.
2. **Find photos.** Choose where to save them (ideally an external drive with enough space).
   Optionally enter a **date range** (e.g. `2015-01-01` and `2018-12-31`; leave either box
   empty for no limit). Then click *Scan Google Drive*. Your Drive folder structure is kept.
3. **Back up.** Click *Download and verify all*. This can take hours for a big library. You
   can stop and restart at any time.
4. **Free up space.** Leave *Preview only* ticked and click the trash button to see what would
   happen. Then untick it and click again to move the verified files to the Drive trash.
5. **Check your backup**: open some photos and make your second copy. Then empty the trash at
   <https://drive.google.com/drive/trash>. Your storage is only freed once the trash is emptied.

## Date ranges

- The range uses the date the photo was **taken** (from the camera's information stored in
  the photo). If a photo doesn't have that (e.g. screenshots, scans, most videos), the date
  it was **uploaded to Drive** is used instead.
- Both dates are included: `2019-01-01` to `2019-12-31` means all of 2019.
- Step 4 only moves files from your **latest scan** to the trash, so it follows the same
  date range. Photos backed up earlier from other ranges are left alone until you scan
  that range again.
- You can do your library in chunks, e.g. one year at a time. All of them go into the same
  backup folder, and anything already backed up is skipped.

## Good to know

- **Google Photos is separate.** Photos in Google *Photos* (photos.google.com) are not in
  Google Drive, so this app doesn't see them. For those, use Google Takeout
  (<https://takeout.google.com>).
- Only files **you own** are included. Files that others shared with you don't use your storage.
- Google Docs/Sheets and files in shared drives are not touched.
- Your sign-in is saved in `~/.drive-photo-backup/token.json`. Delete that file to sign out.

## Tests

`python -m unittest -v` runs safety tests against a fake Drive: corrupted downloads,
files changed after the backup, local copies deleted or edited, files you don't own,
name clashes and resuming.
