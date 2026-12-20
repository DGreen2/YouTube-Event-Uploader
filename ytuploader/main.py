#!/usr/bin/env python3

import os
import sys

import pyforms_lite

from . import consts
from .forms import FRC_Uploader, YouTubeSelector
from .youtube import get_youtube_service


def set_taskbar_identity():
    """Without this Windows files the window under python.exe and shows the Python icon on the taskbar."""
    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(consts.APP_ID)
        except Exception:
            pass


def main():
    set_taskbar_identity()
    try:
        if os.path.isfile(consts.youtube_oauth_file) or not len(
            os.listdir(consts.yt_accounts_folder)
        ):
            consts.youtube = get_youtube_service()
        elif len(os.listdir(consts.yt_accounts_folder)):
            pyforms_lite.start_app(YouTubeSelector, geometry=(200, 200, 330, 100))
            consts.youtube = get_youtube_service()
    except Exception as e:
        print(e)
        print("There was an issue with getting Google Credentials")
        sys.exit(1)
    try:
        pyforms_lite.start_app(FRC_Uploader, geometry=(100, 100, 720, 650))
    except Exception as e:
        print(e)


if __name__ == "__main__":
    main()
