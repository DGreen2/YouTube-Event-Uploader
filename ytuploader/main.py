#!/usr/bin/env python3

import os
import sys

import pyforms_lite

from . import consts
from .forms import FRC_Uploader, YouTubeSelector
from .youtube import get_youtube_service


def main():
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
