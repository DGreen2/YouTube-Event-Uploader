#!/usr/bin/env python3
"""Preview panels under the file lists: a picture for thumbnails, a still frame with a scrub slider for .mp4 videos."""

import os
import shutil
import subprocess
import threading

from PyQt5 import QtCore, QtGui, QtWidgets
from pyforms_lite.gui.controls.ControlBase import ControlBase

from . import utils

PREVIEW_HEIGHT = 276  # default height of a preview panel (the divider above it can be dragged); was 230
FRAME_HEIGHT = 480  # ffmpeg scales the extracted frame to this height (plenty for the panel, quick to decode)
DEFAULT_POSITION = 100  # slider starts at 10.0% of the video (the first frame is often black)
SLIDER_MAX = 1000
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class AspectLabel(QtWidgets.QLabel):
    """Shows a picture scaled to fit the label (keeping its shape), or a grey message."""

    def __init__(self):
        super().__init__()
        self._pixmap = None
        self.setAlignment(QtCore.Qt.AlignCenter)
        self.setMinimumSize(1, 1)
        self.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Ignored)  # never forces the layout bigger
        self.setStyleSheet("background-color: #f4f4f4; color: #777777; border: 1px solid #cccccc;")

    def set_picture(self, pixmap):
        self._pixmap = pixmap
        self._fit()

    def set_message(self, text):
        self._pixmap = None
        self.setPixmap(QtGui.QPixmap())
        self.setText(text)

    def _fit(self):
        if self._pixmap is not None and not self._pixmap.isNull():
            self.setText("")
            self.setPixmap(self._pixmap.scaled(self.size(), QtCore.Qt.KeepAspectRatio, QtCore.Qt.SmoothTransformation))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit()


class PreviewWidget(QtWidgets.QWidget):
    """Preview of the selected file. `video=True` adds the scrub slider and only previews .mp4 files."""

    frame_ready = QtCore.pyqtSignal(int, float, bytes)  # request number, video length, JPEG of the frame

    def __init__(self, video):
        super().__init__()
        self.video = video
        self._key = None  # (path, mtime, size) of what is showing, so a refresh of the list doesn't reload it
        self._path = None
        self._duration = None
        self._token = 0  # numbers the frame requests so only the newest answer is shown

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(3)
        self.picture = AspectLabel()
        layout.addWidget(self.picture, 1)
        if video:
            row = QtWidgets.QHBoxLayout()
            self.slider = QtWidgets.QSlider(QtCore.Qt.Horizontal)
            self.slider.setRange(0, SLIDER_MAX)
            self.slider.setValue(DEFAULT_POSITION)
            self.time_label = QtWidgets.QLabel("")
            self.time_label.setMinimumWidth(95)
            self.time_label.setAlignment(QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter)
            row.addWidget(self.slider, 1)
            row.addWidget(self.time_label)
            layout.addLayout(row)
            self._debounce = QtCore.QTimer(self)  # wait for the slider to pause before asking ffmpeg for a frame
            self._debounce.setSingleShot(True)
            self._debounce.setInterval(120)
            self._debounce.timeout.connect(self._request_frame)
            self.slider.valueChanged.connect(self._slider_moved)
            self.frame_ready.connect(self._show_frame)
        self.setMinimumHeight(90)
        self.setSizePolicy(QtWidgets.QSizePolicy.Preferred, QtWidgets.QSizePolicy.Preferred)
        self.clear()

    def sizeHint(self):
        return QtCore.QSize(200, PREVIEW_HEIGHT)

    # ------------------------------------------------------------------ API
    def clear(self, message="Select a file to preview"):
        self._token += 1  # drop any frame still being fetched
        self._key = None
        self._path = None
        self._duration = None
        self.picture.set_message(message)
        if self.video:
            self.slider.setEnabled(False)
            self.time_label.setText("")

    def show_file(self, path, key):
        """Preview `path` (does nothing if it is already showing)."""
        if key == self._key:
            return
        self.clear()
        self._key = key
        if self.video:
            self._show_video(path)
        else:
            pixmap = QtGui.QPixmap(path)
            if pixmap.isNull():
                self.picture.set_message("This image can't be previewed")
            else:
                self.picture.set_picture(pixmap)

    # ---------------------------------------------------------------- video
    def _show_video(self, path):
        if not path.lower().endswith(".mp4"):
            self.picture.set_message("Preview is only available for .mp4 files\n(not the raw recordings)")
            return
        if not shutil.which("ffmpeg"):
            self.picture.set_message("ffmpeg was not found, so videos can't be previewed")
            return
        self._path = path
        self.slider.blockSignals(True)
        self.slider.setValue(DEFAULT_POSITION)
        self.slider.blockSignals(False)
        self.slider.setEnabled(True)
        self.picture.set_message("Loading preview...")
        self._request_frame()

    def _slider_moved(self, _):
        if self._duration:
            self._update_time()
        self._debounce.start()

    def _update_time(self):
        seconds = self._duration * self.slider.value() / SLIDER_MAX
        self.time_label.setText(f"{utils.format_length(seconds)} / {utils.format_length(self._duration)}")

    def _request_frame(self):
        if not self._path:
            return
        self._token += 1
        threading.Thread(
            target=self._fetch_frame,
            args=(self._token, self._path, self._duration, self.slider.value() / SLIDER_MAX),
            daemon=True,
        ).start()

    def _fetch_frame(self, token, path, duration, fraction):
        """Runs in a background thread: find the video length once, then have ffmpeg cut out one frame."""
        data = b""
        try:
            if duration is None:
                duration = utils.video_length(path) or 0.0
            seconds = max(0.0, min(duration * fraction, duration - 0.2)) if duration else 0.0
            data = subprocess.run(
                ["ffmpeg", "-v", "error", "-nostdin", "-ss", f"{seconds:.2f}", "-i", path, "-frames:v", "1",
                 "-vf", f"scale=-2:{FRAME_HEIGHT}", "-f", "image2pipe", "-c:v", "mjpeg", "-q:v", "3", "-"],
                capture_output=True, timeout=60, creationflags=NO_WINDOW,
            ).stdout
        except Exception:
            pass
        self.frame_ready.emit(token, float(duration or 0.0), data)

    def _show_frame(self, token, duration, data):
        if token != self._token:
            return  # an older request that was overtaken by a newer one
        self._duration = duration or None
        if self._duration:
            self._update_time()
        pixmap = QtGui.QPixmap()
        if data and pixmap.loadFromData(data):
            self.picture.set_picture(pixmap)
        else:
            self.picture.set_message("No preview available for this video")


class ControlPreview(ControlBase):
    """pyforms wrapper so a PreviewWidget can be placed in a form layout by name."""

    def __init__(self, video):
        self.video = video
        super().__init__("")

    def init_form(self):
        self._form = PreviewWidget(self.video)
        super().init_form()

    @property
    def widget(self):
        return self._form
