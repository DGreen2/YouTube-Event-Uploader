# DJGreen Event Uploader (simple video + thumbnail uploader)

A simple video + thumbnail uploader for FRC and FTC events. Licensed under the GPL (see LICENSE.md).

## Use

1. **Event Values** tab: set the *Video / Thumbnail Folder* (where the recordings and images are), optionally
   *Move Videos To* (finished videos are moved there), production team, website link, event name/code, playlist ID,
   privacy and the description. Placeholders: `{ename}` `{team}` `{ecode}` `{weblink}` (a line whose value is empty is left out).
2. **Video Info** tab: event name (same box as on Event Values), video type, and match number
   (only used for *Qualification Match* and *Playoff Match*). The YouTube title is built as
   `<event name> - <video type> [<match number>]`, e.g. `2026 Test Event - Qualification Match 5`, and shown above the lists.
3. Pick one video on the left, one thumbnail on the right (both lists refresh by themselves; click a header to sort;
   tick *Hide date* to show only the time; video length is shown if ffprobe is installed), then **Submit**.
   The match number goes up by one after a Qualification/Playoff submit.
   Previews are on and dates hidden by default. Drag the dividers to resize: the bar above a preview changes its
   height, the bar between the two boxes changes their widths (maximize the window for a big video preview).
   Files already in the upload queue show greyed out and struck through. Right-click a file (or press Delete) to
   delete it; you are asked first and it goes to the Recycle Bin.
4. **Status Output** tab: what is happening, plus the upload queue (double-click a queued row to cancel it).

Thumbnails: JPG/PNG/GIF go up as they are; BMP/WebP/TIFF or anything over YouTube's 2 MB limit is converted to a JPEG first.

## Dashboard

Starts with the uploader: http://localhost:8765 (the launcher also shows a LAN address). Same as the FRC uploader's
dashboard: current upload and progress, history, waiting videos (length/sound via ffmpeg), alerts, and the upload queue.

## Setup (once per PC)

1. Run `setup_uploader.bat` (creates `.venv`, installs packages).
2. Google login: on first start the program **copies** the sign-in and `client_secrets.json` from the FRC uploader's
   `%USERPROFILE%\.frcuploader` folder if it exists. Otherwise run `.venv\Scripts\python.exe sign_in.py`.
   (This program keeps its own settings and login in `%USERPROFILE%\.ytuploader`; the FRC uploader is not touched.)
3. Start with `Start Uploader.bat`.
4. Optional: run `Create Desktop Shortcut.bat` for a Desktop shortcut with the program's icon (`assets/icon.ico`).
