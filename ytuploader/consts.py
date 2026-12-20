#!/usr/bin/env python3
import os
import shutil

__version__ = "1.0.0"

# Default Variables
DEFAULT_TAGS = ("FIRST", "FIRST Robotics", "robots", "Robotics")

DEFAULT_DESCRIPTION = """Footage of the {ename} is courtesy of {team}.

For more information and future event schedules, visit our website: {weblink}

Thanks for watching!"""

DEFAULT_TAGS_TEXT = ", ".join(DEFAULT_TAGS)  # what the Video Tags box starts with

# YouTube's standard video categories: (name shown, id). Default is Science & Technology.
CATEGORIES = (
    ("Film & Animation", "1"),
    ("Autos & Vehicles", "2"),
    ("Music", "10"),
    ("Pets & Animals", "15"),
    ("Sports", "17"),
    ("Travel & Events", "19"),
    ("Gaming", "20"),
    ("People & Blogs", "22"),
    ("Comedy", "23"),
    ("Entertainment", "24"),
    ("News & Politics", "25"),
    ("Howto & Style", "26"),
    ("Education", "27"),
    ("Science & Technology", "28"),
    ("Nonprofits & Activism", "29"),
)
DEFAULT_CATEGORY = "28"

VALID_PRIVACY_STATUSES = ("public", "unlisted", "private")

CUSTOM_TYPE = "Custom (manually specify YouTube title)"
VIDEO_TYPES = (
    "Qualification Match",
    "Playoff Match",
    "Opening Ceremony",
    "Closing Ceremony",
    "Alliance Selection",
    "Awards",
    CUSTOM_TYPE,
)
NUMBERED_TYPES = ("Qualification Match", "Playoff Match")  # the only types that use the match number

# Extra Stuff
abbrv = "yt"
short_name = "ytuploader"
long_name = "DJGreen Event Uploader"
uploads_enabled = True  # the Queue menu's "Uploads Enabled" check mark
youtube = None
sizes = ("bytes", "KB", "MB", "GB", "TB")

VIDEO_FORMATS = (".mp4", ".mkv", ".mov", ".avi", ".flv", ".ts", ".m4v", ".webm", ".wmv")
IMAGE_FORMATS = (".jpg", ".jpeg", ".png", ".bmp", ".gif", ".webp", ".tif", ".tiff")

project_folder = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
icon_file = os.path.join(project_folder, "assets", "icon.ico")  # window / taskbar icon (replace the file to change it)
APP_ID = "DJGreen.EventUploader"  # Windows groups the taskbar button by this, so it shows our icon and not Python's
app_folder = os.path.join(os.path.expanduser("~"), ".ytuploader")
yt_accounts_folder = os.path.join(app_folder, "accounts")
youtube_oauth_file = os.path.join(app_folder, "yt-oauth2-youtube.json")
form_values = os.path.join(app_folder, "yt_form_values.json")
log_file = os.path.join(app_folder, "yt_log.txt")
os.makedirs(yt_accounts_folder, exist_ok=True)


def import_old_login():
    """First run only: copy (never move) the Google sign-in and client file the FRC uploader saved in
    ~/.frcuploader, so this program starts out signed in to the same YouTube channel(s)."""
    old = os.path.join(os.path.expanduser("~"), ".frcuploader")
    if not os.path.isdir(old):
        return
    pairs = [
        (os.path.join(old, "frc-oauth2-youtube.json"), youtube_oauth_file),
        (os.path.join(old, "client_secrets.json"), os.path.join(app_folder, "client_secrets.json")),
    ]
    old_accounts = os.path.join(old, "accounts")
    if os.path.isdir(old_accounts):
        pairs += [
            (os.path.join(old_accounts, f), os.path.join(yt_accounts_folder, f))
            for f in os.listdir(old_accounts)
        ]
    for a, b in pairs:
        if os.path.isfile(a) and not os.path.exists(b):
            try:
                shutil.copyfile(a, b)
            except OSError:
                pass


import_old_login()
