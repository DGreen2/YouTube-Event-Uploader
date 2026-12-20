#!/usr/bin/env python3

import os
import re
import shutil
import subprocess
import tempfile

from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload

from . import consts
from .youtube import upload

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
MAX_THUMB_BYTES = 2 * 1024 * 1024  # YouTube's thumbnail size limit

"""Utility Functions"""


def recycle(path):
    """Move a file to the Windows Recycle Bin (so a deleted file can be brought back). Raises OSError if that
    fails. Off Windows there is no Recycle Bin, so the file is deleted for good."""
    if os.name != "nt":
        os.remove(path)
        return
    import ctypes
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _pack_ = 1 if ctypes.sizeof(ctypes.c_void_p) == 4 else 0
        _fields_ = [
            ("hwnd", wintypes.HWND),
            ("wFunc", wintypes.UINT),
            ("pFrom", wintypes.LPCWSTR),
            ("pTo", wintypes.LPCWSTR),
            ("fFlags", ctypes.c_ushort),
            ("fAnyOperationsAborted", wintypes.BOOL),
            ("hNameMappings", ctypes.c_void_p),
            ("lpszProgressTitle", wintypes.LPCWSTR),
        ]

    FO_DELETE, FOF_SILENT, FOF_NOCONFIRMATION, FOF_ALLOWUNDO, FOF_NOERRORUI = 3, 0x4, 0x10, 0x40, 0x400
    op = SHFILEOPSTRUCTW()
    op.wFunc = FO_DELETE
    op.pFrom = os.path.abspath(path) + "\0"  # the list of paths ends with a double null
    op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI
    code = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    if code != 0 or op.fAnyOperationsAborted or os.path.exists(path):
        raise OSError(f"Windows could not move the file to the Recycle Bin (code {code}); is it still open in another program?")


def convert_bytes(num):
    for x in consts.sizes:
        if num < 1024.0:
            return "%3.1f %s" % (num, x)
        num /= 1024.0


def format_length(seconds):
    if seconds is None:
        return ""
    seconds = int(round(seconds))
    h, rest = divmod(seconds, 3600)
    m, s = divmod(rest, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def video_length(path):
    """Length of a video in seconds using ffprobe (None if ffprobe is missing or the file can't be read)."""
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return None
    try:
        out = subprocess.run(
            [ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
            capture_output=True, text=True, errors="replace", timeout=60, creationflags=NO_WINDOW,
        ).stdout.strip()
        return float(out) if re.fullmatch(r"[\d.]+", out or "") else None
    except Exception:
        return None


"""YouTube Title Generator"""


def make_title(ename, vtype, mnum):
    """'<event> - Qualification Match 5'. The match number is only used for qualification and playoff matches."""
    ename = (ename or "").strip()
    label = f"{vtype} {int(mnum)}" if vtype in consts.NUMBERED_TYPES else vtype
    return f"{ename} - {label}" if ename else label


"""Matching a video to its thumbnail"""

MATCH_NAME = re.compile(
    r"(?<![a-z])(qualifications?|quals?|qm|playoffs?|po)(?![a-z])[\s_\-#.]*(?:match[\s_\-#.]*)?0*(\d+)(?!\d)"
)


def match_id(name):
    """('qual' or 'playoff', match number) found in a file name like 'Qualification 12.mp4' or
    'Playoff Match 3 - Preview.jpg'; None if the name doesn't contain one."""
    m = MATCH_NAME.search(os.path.splitext(name)[0].lower())
    if not m:
        return None
    return ("playoff" if m.group(1).startswith(("playoff", "po")) else "qual"), int(m.group(2))


def matching_images(video_name, images):
    """All images that belong to a video. `images` is a list of (file name, modified time).
    1. names that start with the video's name ('Qualification 1 - Preview.jpg' for 'Qualification 1.mp4'; not
       'Qualification 10 - ...'), or else
    2. names with the same match type and number ('Qual 1 thumb.png').
    Returns a list of (file name, modified time)."""
    stem = os.path.splitext(video_name)[0].lower()
    prefixed = []
    for name, mtime in images:
        base = os.path.splitext(name)[0].lower()
        if base.startswith(stem) and (len(base) == len(stem) or not base[len(stem)].isalnum()):
            prefixed.append((name, mtime))
    if prefixed:
        return prefixed
    wanted = match_id(video_name)
    return [(n, t) for n, t in images if match_id(n) == wanted] if wanted else []


def find_matching_image(video_name, images):
    """The one image to select for a video: one with 'preview' in its name first, then the newest. None if no match."""
    candidates = matching_images(video_name, images)
    if not candidates:
        return None
    return max(candidates, key=lambda c: ("preview" in c[0].lower(), c[1]))[0]


"""Description"""


def create_description(options):
    """Fill in the Video Description box ({ename}, {team}, {ecode}, {weblink}).
    A line that uses a value which is empty (e.g. no website link) is left out."""
    values = dict(
        ename=options.ename,
        team=options.prodteam,
        ecode=options.ecode,
        weblink=options.weblink,
        title=options.title,
    )
    kept = []
    for line in options.description.split("\n"):
        names = re.findall(r"\{(\w+)\}", line)
        if any(n in values and not str(values[n]).strip() for n in names):
            continue
        kept.append(line)
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip()
    try:
        return text.format(**values)
    except (TypeError, KeyError, IndexError, ValueError) as e:
        print(f"Could not fill in the description ({type(e).__name__}: {e}); check the curly braces. Using it as written.")
        return options.description


"""Thumbnails"""


def prepare_thumbnail(path):
    """Return (file to send, mime type, temp file to delete or None).
    YouTube takes JPG/PNG/GIF up to 2 MB; anything else (bmp, webp, tiff...) or anything bigger is converted to a JPEG."""
    ext = os.path.splitext(path)[1].lower()
    mimes = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".gif": "image/gif"}
    if ext in mimes and os.path.getsize(path) <= MAX_THUMB_BYTES:
        return path, mimes[ext], None
    from PIL import Image

    img = Image.open(path).convert("RGB")
    fd, tmp = tempfile.mkstemp(suffix=".jpg")
    os.close(fd)
    quality = 92
    while True:
        img.save(tmp, "JPEG", quality=quality)
        if os.path.getsize(tmp) <= MAX_THUMB_BYTES or quality <= 40:
            break
        quality -= 10
    print(f"Converted {os.path.basename(path)} to a JPEG for YouTube")
    return tmp, "image/jpeg", tmp


def update_thumbnail(video_id, thumbnail):
    path, mime, tmp = prepare_thumbnail(thumbnail)
    try:
        media = MediaFileUpload(path, mimetype=mime)
        consts.youtube.thumbnails().set(videoId=video_id, media_body=media).execute()
        print(f"Thumbnail added to video {video_id}")
    finally:
        if tmp:
            try:
                os.remove(tmp)
            except OSError:
                pass


"""Additional YouTube Functions"""


def add_to_playlist(videoID, playlistID):
    consts.youtube.playlistItems().insert(
        part="snippet",
        body={
            "snippet": {
                "playlistId": playlistID,
                "resourceId": {"kind": "youtube#video", "videoId": videoID},
            }
        },
    ).execute()
    print("Added to playlist")


def init(options):
    """Run one upload job. Any error is reported and the job dropped, so the upload queue keeps working."""
    try:
        _init(options)
    except Exception as e:
        print(f"Upload failed: {type(e).__name__}: {e}")


def _init(options):
    """options is a Namespace() with: video, thumb, title, where, sendto, ename, ecode, prodteam, weblink,
    pID, privacy, description"""
    if not os.path.isfile(options.video):
        print(f"No file found: {options.video}")
        return
    options.filebasename = os.path.basename(options.video)
    print(f"Found {options.filebasename} to upload")
    # the dashboard reads this line to show which thumbnail goes with the video
    print(f"Thumbnail file is {os.path.basename(options.thumb)}" if options.thumb else "Thumbnail file is (none)")
    try:
        print(pre_upload(options))
    except HttpError as e:
        print(f"An HTTP error {e.resp.status} occurred:\n{e.content}")


def pre_upload(options):
    print(f"Initializing upload for: {options.title}")
    print(f"YouTube title is {options.title}")
    if len(options.title) > 100:
        print(f"Title Length: {len(options.title)} characters")
        return "Title cannot exceed 100 characters, please adjust your settings to reduce the title length"

    # the Video Tags box (comma separated), then the event code and the words of the event name
    tags = [t.strip() for t in getattr(options, "tags", consts.DEFAULT_TAGS_TEXT).split(",") if t.strip()]
    if options.ecode.strip():
        tags.append(options.ecode.strip())
    tags.extend(w for w in options.ename.split() if len(w) > 2)
    seen = set()
    tags = [t for t in tags if not (t.lower() in seen or seen.add(t.lower()))]  # no repeats

    description = create_description(options)

    body = dict(
        snippet=dict(
            title=options.title,
            description=description,
            tags=tags,
            categoryId=str(getattr(options, "category", consts.DEFAULT_CATEGORY)),
        ),
        status=dict(privacyStatus=options.privacy),
    )
    ret, options.vid = upload(consts.youtube, body, options.video)
    return post_upload(options) if ret else "Failed to Upload\n"


def move_unique(src, folder):
    """Move a file into `folder` without replacing a file that is already there ('name (2).jpg')."""
    base, ext = os.path.splitext(os.path.basename(src))
    dest, n = os.path.join(folder, base + ext), 1
    while os.path.exists(dest):
        n += 1
        dest = os.path.join(folder, f"{base} ({n}){ext}")
    shutil.move(src, dest)


def move_images(options, thumb_done):
    """After a successful upload, move the thumbnail that was used (only if YouTube took it) and the other images
    that go with the video ('Qualification 1 - Score.jpg') to the uploaded folder."""
    folder = os.path.dirname(os.path.abspath(options.video))
    chosen = os.path.abspath(options.thumb) if options.thumb else None
    try:
        images = [(f.name, f.stat().st_mtime) for f in os.scandir(folder)
                  if f.is_file() and f.name.lower().endswith(consts.IMAGE_FORMATS)]
    except OSError:
        images = []
    paths = {os.path.join(folder, n) for n, _ in matching_images(options.filebasename, images)}
    if chosen:
        paths.discard(chosen)
        if thumb_done:
            paths.add(chosen)
    for path in sorted(paths):
        try:
            move_unique(path, options.sendto)
            print(f"Moved image {os.path.basename(path)}")
        except Exception as e:
            print(f"Could not move image {os.path.basename(path)}: {e}")


def post_upload(options):
    thumb_done = False
    if options.thumb:
        try:
            update_thumbnail(options.vid, options.thumb)
            thumb_done = True
        except HttpError as e:
            print(f"Thumbnail failed: HTTP {e.resp.status}: {e.content}")
        except Exception as e:
            print(f"Thumbnail failed: {e}")
    else:
        print("No thumbnail selected")

    if options.pID:
        try:
            add_to_playlist(options.vid, options.pID)
        except Exception as e:
            print(e)
            print("Failed to post to playlist")
    else:
        print("No playlist ID set, skipping playlist")

    if options.sendto:
        try:
            print(f"Moving file {options.filebasename}")
            shutil.move(options.video, os.path.join(options.sendto, options.filebasename))
        except Exception as e:
            print(f"Could not move to {options.sendto}")
            print(e)
        else:
            move_images(options, thumb_done)
    return f"DONE UPLOADING {options.filebasename}\n"
