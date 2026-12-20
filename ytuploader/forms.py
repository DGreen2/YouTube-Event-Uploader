#!/usr/bin/env python3

import os
import shutil
import sys
import json
import threading
from time import sleep, time
from queue import Queue
from datetime import datetime
from argparse import Namespace

from . import consts
from . import utils

from pyforms_lite import BaseWidget
from PyQt5 import QtCore, QtGui, QtWidgets
from pyforms_lite.controls import ControlNumber
from pyforms_lite.controls import ControlText, ControlDir
from pyforms_lite.controls import ControlTextArea, ControlList
from pyforms_lite.controls import ControlCombo
from pyforms_lite.controls import ControlButton, ControlCheckBox
from .preview import ControlPreview, PREVIEW_HEIGHT
from pyforms_lite.gui.controls.ControlBase import ControlBase

REFRESH_MS = 2000  # how often the file lists look for new/changed files
WINDOW_MIN_HEIGHT = 650  # the window opens half as tall as the screen, but at least this tall
STILL_WRITING_SECONDS = 10  # a video changed this recently is probably still being recorded


def apply_icon():
    """Use assets/icon.ico for every window of this program (title bar and taskbar)."""
    if os.path.isfile(consts.icon_file):
        QtWidgets.QApplication.setWindowIcon(QtGui.QIcon(consts.icon_file))


class EmittingStream(QtCore.QObject):
    """
    Capture any uses of print so it can be printed to a custom text box
    """

    textWritten = QtCore.pyqtSignal(str)

    def write(self, text):
        self.textWritten.emit(str(text))

    def flush(self):
        pass


class SortItem(QtWidgets.QTableWidgetItem):
    """Table cell that shows `text` but sorts by `key` (so times and lengths sort as numbers, not text)."""

    def __init__(self, text, key):
        super().__init__(text)
        self.setData(QtCore.Qt.UserRole, key)

    def __lt__(self, other):
        return self.data(QtCore.Qt.UserRole) < other.data(QtCore.Qt.UserRole)


MIN_COLUMN = 40  # narrowest a file-list column can be dragged, in pixels
FRACTIONS = {3: (0.45, 0.33, 0.22), 2: (0.55, 0.45)}  # default share of the box width per column


class ResizeWatcher(QtCore.QObject):
    """Calls `callback` whenever the watched widget changes size."""

    def __init__(self, callback):
        super().__init__()
        self.callback = callback

    def eventFilter(self, obj, event):
        if event.type() == QtCore.QEvent.Resize:
            self.callback()
        return False


class EmptyClickWatcher(QtCore.QObject):
    """Clicking the empty part of a table (below the last row) clears its selection, like in Windows Explorer."""

    def __init__(self, table, callback):
        super().__init__()
        self.table = table
        self.callback = callback

    def eventFilter(self, obj, event):
        if event.type() == QtCore.QEvent.MouseButtonPress and not self.table.indexAt(event.pos()).isValid():
            self.callback()
        return False


class FileList:
    """One of the two file boxes: a ControlList (table) plus its 'hide date' checkbox."""

    def __init__(self, title, rest, headers, extensions, show_length, preview_label):
        self.extensions = extensions
        self.show_length = show_length
        self.control = ControlList(title + rest, select_entire_row=True, resizecolumns=False)
        # the title word opens the folder; 'unselect' clears this list's selection (also: click empty space in the list)
        self.control.labelWidget.setTextFormat(QtCore.Qt.RichText)
        self.control.labelWidget.setText(
            f'<a href="folder">{title}</a>{rest} &nbsp;&nbsp;<a href="unselect" style="font-size:small">unselect</a>'
        )
        self.control.horizontal_headers = headers
        self.control.readonly = True
        self.hide_date = ControlCheckBox("Hide date", default=True)  # dates start hidden (time only)
        self.show_preview = ControlCheckBox(preview_label, default=True)  # previews start switched on
        self.preview = ControlPreview(video=show_length)
        self.preview_height = PREVIEW_HEIGHT  # where the divider above the preview sits (until the user drags it)
        self.user_sized = False
        self.splitter = None  # vertical divider between the list and its preview (made by FileColumns)
        self.rebuilding = False  # True while the table is being redrawn (selection changes are then not real ones)
        self.signature = None
        self.table = self.control.tableWidget
        self.on_delete = None  # set by the window: called with this FileList to delete the selected file
        self.table.setContextMenuPolicy(QtCore.Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._context_menu)
        self._delete_shortcut = QtWidgets.QShortcut(QtGui.QKeySequence(QtCore.Qt.Key_Delete), self.table)
        self._delete_shortcut.setContext(QtCore.Qt.WidgetShortcut)
        self._delete_shortcut.activated.connect(self._delete_key)
        self.table.setSelectionMode(QtWidgets.QAbstractItemView.SingleSelection)
        self.table.verticalHeader().setVisible(False)
        self.table.setWordWrap(False)
        header = self.table.horizontalHeader()
        # The columns always add up to exactly the width of the box (no horizontal scroll bar): dragging a border
        # squeezes/expands the columns to its right, and making the window narrower scales every column down.
        header.setSectionResizeMode(QtWidgets.QHeaderView.Interactive)
        header.setStretchLastSection(False)
        header.setMinimumSectionSize(MIN_COLUMN)
        self.table.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        self.fractions = list(FRACTIONS[len(headers)])  # each column's share of the box width
        self._adjusting = False
        self._last = [MIN_COLUMN] * len(headers)
        header.sectionResized.connect(self._section_resized)
        self._watcher = ResizeWatcher(self.apply_fractions)  # kept alive here
        self.table.viewport().installEventFilter(self._watcher)
        self._empty_click = EmptyClickWatcher(self.table, self.clear_selection)
        self.table.viewport().installEventFilter(self._empty_click)
        # newest first until the user clicks a column header; remembered across list redraws
        self.sort = (1, QtCore.Qt.DescendingOrder)
        header.setSortIndicator(*self.sort)
        self.table.setSortingEnabled(True)
        header.sortIndicatorChanged.connect(lambda col, order: setattr(self, "sort", (col, order)))

    def _set_widths(self, widths):
        header = self.table.horizontalHeader()
        self._adjusting = True
        try:
            for c, w in enumerate(widths):
                header.resizeSection(c, w)
        finally:
            self._adjusting = False
        self._last = list(widths)  # the layout before the user's next drag

    def apply_fractions(self):
        """Lay the columns out to fill the box exactly, using their remembered shares."""
        total = self.table.viewport().width()
        if total <= MIN_COLUMN * len(self.fractions):
            return
        self._set_widths(self._split(total, self.fractions))

    @staticmethod
    def _split(total, weights):
        """Split `total` pixels in proportion to `weights`, no column under MIN_COLUMN, summing to exactly `total`."""
        n = len(weights)
        plain = [total * w / sum(weights) for w in weights]
        if min(plain) < MIN_COLUMN:  # too cramped: every column gets the minimum, the rest is shared by weight
            extra = total - MIN_COLUMN * n
            plain = [MIN_COLUMN + extra * w / sum(weights) for w in weights]
        widths = [int(round(p)) for p in plain]
        widths[-1] = total - sum(widths[:-1])
        return widths

    def _section_resized(self, index, old, new):
        """The user dragged the border of column `index`: the columns to its right take up the difference."""
        if self._adjusting:
            return
        total = self.table.viewport().width()
        n = len(self._last)
        if total <= MIN_COLUMN * n or index >= n - 1:
            self.apply_fractions()
            return
        widths = list(self._last)
        left = sum(widths[:index])
        widths[index] = max(MIN_COLUMN, min(new, total - left - MIN_COLUMN * (n - 1 - index)))
        remaining = total - left - widths[index]
        before = [max(1, w) for w in self._last[index + 1:]]  # the right-hand columns keep their relative sizes
        widths[index + 1:] = self._split(remaining, before)
        self._set_widths(widths)
        self.fractions = [w / total for w in widths]

    def selected_name(self):
        row = self.control.selected_row_index
        return self.table.item(row, 0).text() if row is not None else None

    def clear_selection(self):
        self.table.clearSelection()
        self.table.setCurrentCell(-1, -1)

    # ---- delete (right-click menu / Delete key); the window supplies on_delete
    def _context_menu(self, pos):
        row = self.table.rowAt(pos.y())
        if row < 0:
            return
        self.table.selectRow(row)
        menu = QtWidgets.QMenu(self.table)
        action = menu.addAction("Delete file...")
        if menu.exec_(self.table.viewport().mapToGlobal(pos)) is action and self.on_delete:
            self.on_delete(self)

    def _delete_key(self):
        if self.on_delete:
            self.on_delete(self)

    # ---- the draggable divider between the list and its preview
    def set_splitter(self, splitter):
        self.splitter = splitter
        splitter.splitterMoved.connect(self._divider_moved)
        self._split_watcher = ResizeWatcher(self.apply_preview_height)
        splitter.installEventFilter(self._split_watcher)

    def _divider_moved(self, *_):
        sizes = self.splitter.sizes()
        if sizes[1] > 0:
            self.user_sized = True
            self.preview_height = sizes[1]  # remembered while the program runs

    def apply_preview_height(self):
        """Keep the preview at its height (default or where the user dragged the divider); the list gets the rest."""
        vs = self.splitter
        if vs is None or self.preview.form.isHidden():
            return
        total = vs.height()
        if total < 200:
            return
        handle = vs.handleWidth()
        height = max(90, min(self.preview_height, total - 90 - handle))
        vs.setSizes([total - height - handle, height])


class ControlFileColumns(ControlBase):
    """The two file boxes side by side. A divider between them can be dragged left/right, and in each box a divider
    between the list and its preview can be dragged up/down (so the video preview can be made big enough to read)."""

    def __init__(self, left, right):
        self.columns = (left, right)
        super().__init__("")

    def init_form(self):
        self._form = QtWidgets.QSplitter(QtCore.Qt.Horizontal)
        self._form.setChildrenCollapsible(False)
        self._form.setHandleWidth(8)
        for flist in self.columns:
            self._form.addWidget(self._column(flist))
        self._form.setSizes([1, 1])
        super().init_form()

    @staticmethod
    def _column(flist):
        column = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(column)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        divider = QtWidgets.QSplitter(QtCore.Qt.Vertical)
        divider.setChildrenCollapsible(False)
        divider.setHandleWidth(8)
        divider.addWidget(flist.control.form)
        divider.addWidget(flist.preview.form)
        divider.setStretchFactor(0, 1)
        divider.setStretchFactor(1, 0)
        flist.set_splitter(divider)
        layout.addWidget(divider, 1)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(flist.show_preview.form)
        row.addWidget(flist.hide_date.form)
        layout.addLayout(row)
        return column


class FRC_Uploader(BaseWidget):
    """
    GUI constructor.
    Create the GUI using pyforms_lite.start_app(FRC_Uploader)
    """

    def __init__(self):
        super(FRC_Uploader, self).__init__(f"DJGreen Event Uploader - {consts.__version__}")
        apply_icon()

        # Redirct print output
        sys.stdout = EmittingStream(textWritten=self.write_print)

        # Redirect error output to window, console, and file
        sys.stderr = EmittingStream(textWritten=self.write_err)

        # Queue
        self._queue = Queue()
        self._queueref = []

        # Event Values
        self._where = ControlDir(" Video / Thumbnail Folder")
        self._sendto = ControlDir(" Move Videos To (after upload)")
        self._prodteam = ControlText(" Production Team")
        self._weblink = ControlText(" Website Link")
        self._ename_ev = ControlText("Event Name")
        self._ecode = ControlText("Event Code")
        self._pID = ControlText(" Playlist ID")
        self._privacy = ControlCombo("Video Privacy Status")
        self._category = ControlCombo("Video Category")
        self._tags = ControlText(" Video Tags (separate with commas)")
        self._description = ControlTextArea(" Video Description")
        self._description.add_popup_menu_option("Reset", self.__reset_descrip_event)

        # Video Info
        self._ename = ControlText("Event Name")  # same text as the one on the Event Values tab
        self._vtype = ControlCombo("Video Type")
        self._mnum = ControlNumber("Match Number", minimum=1, maximum=999)
        self._title = ControlText("YouTube title")
        self._videos = FileList(
            "Videos", " (mp4, mkv...)", ["File name", "Date modified", "Video length"], consts.VIDEO_FORMATS, True,
            "Show Video Preview",
        )
        self._thumbs = FileList(
            "Thumbnails", " (jpg, png...)", ["File name", "Date modified"], consts.IMAGE_FORMATS, False,
            "Show Image Preview",
        )
        # pyforms finds the controls of the layout by attribute name
        self._videos_list = self._videos.control
        self._videos_preview = self._videos.preview
        self._videos_showprev = self._videos.show_preview
        self._videos_hide = self._videos.hide_date
        self._thumbs_list = self._thumbs.control
        self._thumbs_preview = self._thumbs.preview
        self._thumbs_showprev = self._thumbs.show_preview
        self._thumbs_hide = self._thumbs.hide_date

        self._filecols = ControlFileColumns(self._videos, self._thumbs)
        # Extra window height goes to the file boxes only: the event name / type / title rows stay one line high
        for control in (self._ename, self._vtype, self._mnum, self._title):
            policy = control.form.sizePolicy()
            policy.setVerticalPolicy(QtWidgets.QSizePolicy.Fixed)
            control.form.setSizePolicy(policy)
        self._filecols.form.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Expanding)
        self._videos.on_delete = self.__delete_file
        self._thumbs.on_delete = self.__delete_file

        # Output Box
        self._output = ControlTextArea()
        self._output.readonly = True
        self._qview = ControlList("Queue", select_entire_row=True)
        self._qview.cell_double_clicked_event = self.__ignore_job
        self._qview.readonly = True
        self._qview.horizontal_headers = ["Title", "Video", "Thumbnail"]

        # Button
        self._button = ControlButton("Submit")
        self._ascrollbutton = ControlButton("Toggle Scroll")
        self._autoscroll = True

        # Form Layout
        self.formset = [
            {
                "1:Video Info": [
                    ("_ename", "_vtype", "_mnum"),
                    "_title",
                    "_filecols",
                ],
                "2:Status Output": [
                    "_output",
                    (" ", "_ascrollbutton", " "),
                    "=",
                    "_qview",
                ],
                "3:Event Values": [
                    "_where",
                    "_sendto",
                    ("_prodteam", "_weblink"),
                    ("_ename_ev", "_ecode", "_pID"),
                    ("_privacy", "_category"),
                    "_tags",
                    "_description",
                ],
            },
            (" ", "_button", " "),
        ]
        # Main Menu Layout
        self.mainmenu = [
            {
                "Settings": [
                    {"Youtube Log Out": self.__reset_yt_cred},
                    {"Clear Dashboard History": self.__clear_history},
                    {"Restore Dashboard History": self.__restore_history},
                ],
                "Save/Clear": [
                    {"Save Form": self.__save_form},
                    {"Clear Form": self.__reset_form},
                ],
                "Queue": [
                    {"Uploads Enabled": self.__toggle_worker},
                ],
            }
        ]

        # Defaults
        self._description.value = consts.DEFAULT_DESCRIPTION
        self._mnum.value = 1
        for t in consts.VALID_PRIVACY_STATUSES:
            self._privacy += t
        for name, cid in consts.CATEGORIES:
            self._category += (name, cid)
        self._category.value = consts.DEFAULT_CATEGORY
        self._tags.value = consts.DEFAULT_TAGS_TEXT
        for t in consts.VIDEO_TYPES:
            self._vtype += (t, t)

        # Define the button action
        self._button.value = self.__button_action
        self._ascrollbutton.value = self.__togglescroll

        self._form_fields = {
            "where": self._where,
            "sendto": self._sendto,
            "prodteam": self._prodteam,
            "weblink": self._weblink,
            "ename": self._ename_ev,
            "ecode": self._ecode,
            "pID": self._pID,
            "privacy": self._privacy,
            "category": self._category,
            "tags": self._tags,
            "description": self._description,
            "vtype": self._vtype,
            "mnum": self._mnum,
        }
        self.__load_form()
        self._ename.value = self._ename_ev.value

        # Keep the two Event Name boxes identical, and the title preview current
        self._ename.form.lineEdit.textChanged.connect(self.__ename_top_changed)
        self._ename_ev.form.lineEdit.textChanged.connect(self.__ename_events_changed)
        self._vtype._combo.currentIndexChanged.connect(self.__update_title)
        self._mnum.form.spinBox.valueChanged.connect(self.__update_title)
        self._videos.hide_date.form.checkBox.stateChanged.connect(lambda _: self.__refresh_lists(force=True))
        self._thumbs.hide_date.form.checkBox.stateChanged.connect(lambda _: self.__refresh_lists(force=True))
        for flist in (self._videos, self._thumbs):
            flist.show_preview.form.checkBox.stateChanged.connect(lambda _, f=flist: self.__toggle_preview(f))
            flist.table.itemSelectionChanged.connect(lambda f=flist: self.__update_preview(f))
            flist.control.labelWidget.linkActivated.connect(lambda link, f=flist: self.__list_link(f, link))
        self._videos.table.itemSelectionChanged.connect(self.__video_selected)
        self.__update_title()

        # File lists: length lookups run in a background thread (ffprobe), the timer redraws the lists
        self._lengths = {}  # path -> ((mtime, size), seconds or None)
        self._probe_queue = Queue()
        self._probing = set()  # (path, key) already handed to the probe thread
        threading.Thread(target=self.__probe_worker, daemon=True).start()
        threading.Thread(target=self.__worker, daemon=True).start()
        QtCore.QTimer.singleShot(0, self.__setup_uploads_menu_item)
        QtCore.QTimer.singleShot(0, self.__fit_window)
        self._timer = QtCore.QTimer(self)
        self._timer.timeout.connect(self.__refresh_lists)
        self._timer.start(REFRESH_MS)
        self.__refresh_lists(force=True)

    # --------------------------------------------------------------- window
    def __fit_window(self):
        """Open half as tall as the screen (never under 650 pixels) so big, dense screens get more file rows."""
        window = self.window()
        if window is self or window.isMaximized() or window.isFullScreen():
            return
        screen = window.screen() or QtWidgets.QApplication.primaryScreen()
        if screen is None:
            return
        full, free = screen.geometry(), screen.availableGeometry()
        height = min(max(WINDOW_MIN_HEIGHT, full.height() // 2), free.height())
        if height != window.height():
            window.resize(window.width(), height)
        if window.y() + window.frameGeometry().height() > free.bottom():  # keep the bottom edge on the screen
            window.move(window.x(), max(free.top(), free.bottom() - window.frameGeometry().height()))

    # ---------------------------------------------------------------- title
    def __ename_top_changed(self, text):
        if self._ename_ev.value != text:
            self._ename_ev.value = text
        self.__update_title()

    def __ename_events_changed(self, text):
        if self._ename.value != text:
            self._ename.value = text
        self.__update_title()

    _was_custom = False  # was the "Custom" video type selected at the last title update?
    _custom_prefill = ""  # the text the title box was last pre-filled with for "Custom"

    def __current_title(self):
        if self._vtype.value == consts.CUSTOM_TYPE:
            return self._title.value.strip()  # whatever was typed into the YouTube title box
        return utils.make_title(self._ename.value, self._vtype.value, self._mnum.value)

    def __update_title(self, *_):
        custom = self._vtype.value == consts.CUSTOM_TYPE
        self._mnum.form.setEnabled(self._vtype.value in consts.NUMBERED_TYPES)
        edit = self._title.form.lineEdit
        edit.setReadOnly(not custom)
        edit.setStyleSheet("" if custom else "background-color: #eeeeee;")  # grey = can't be edited
        if not custom:
            self._title.value = self.__current_title()
        else:
            prefill = f"{self._ename.value} - "
            # pre-fill when "Custom" is first chosen; afterwards only follow the event name while still untouched
            if not self._was_custom or self._title.value == self._custom_prefill:
                self._title.value = prefill
                if not self._was_custom:
                    edit.setFocus()
                    edit.setCursorPosition(len(prefill))
            self._custom_prefill = prefill
        self._was_custom = custom

    # ---------------------------------------------------------- file lists
    def __probe_worker(self):
        while True:
            path, key = self._probe_queue.get()
            self._lengths[path] = (key, utils.video_length(path))

    def __scan(self, flist):
        folder = self._where.value
        files = []
        if folder and os.path.isdir(folder):
            for entry in os.scandir(folder):
                if (
                    entry.is_file()
                    and not entry.name.startswith(".")
                    and entry.name.lower().endswith(flist.extensions)
                ):
                    st = entry.stat()
                    files.append((entry.name, entry.path, st.st_mtime, st.st_size))
        return files

    def __length_state(self, path, mtime, size):
        """(text, sort key) for the Length column"""
        if time() - mtime < STILL_WRITING_SECONDS:
            return "recording...", -1
        cached = self._lengths.get(path)
        if cached is None or cached[0] != (mtime, size):
            if (path, (mtime, size)) not in self._probing:
                self._probing.add((path, (mtime, size)))
                self._probe_queue.put((path, (mtime, size)))
            return "...", -1
        seconds = cached[1]
        return (utils.format_length(seconds), seconds) if seconds is not None else ("?", -1)

    def __queued_names(self):
        """(video file names, thumbnail file names) that are in the upload queue (including the one uploading now)"""
        jobs = list(self._queueref)
        return (
            {os.path.basename(o.video) for o in jobs},
            {os.path.basename(o.thumb) for o in jobs if o.thumb},
        )

    def __publish_queue(self):
        """Tell the dashboard what is queued (it runs in this same program; skipped if it isn't there)."""
        try:
            import uploader_dashboard

            uploader_dashboard.set_queue(
                [
                    {"video": os.path.basename(o.video), "thumb": os.path.basename(o.thumb) if o.thumb else "", "title": o.title}
                    for o in list(self._queueref)
                ],
                consts.uploads_enabled,
            )
        except Exception:
            pass

    def __refresh_lists(self, force=False):
        for flist in (self._videos, self._thumbs):
            try:
                self.__refresh_list(flist, force)
            except Exception as e:  # a bad file or vanished folder must never break the window
                print(f"Could not list files: {e}")

    def __refresh_list(self, flist, force):
        files = self.__scan(flist)
        hide = flist.hide_date.value
        queued = self.__queued_names()[0 if flist.show_length else 1]
        rows = []
        for name, path, mtime, size in files:
            when = datetime.fromtimestamp(mtime)
            date_item = SortItem(when.strftime("%H:%M:%S") if hide else when.strftime("%Y-%m-%d %H:%M:%S"), mtime)
            date_item.setTextAlignment(QtCore.Qt.AlignCenter)
            row = [SortItem(name, name.lower()), date_item]
            if flist.show_length:
                text, key = self.__length_state(path, mtime, size)
                length_item = SortItem(text, key)
                length_item.setTextAlignment(QtCore.Qt.AlignCenter)
                row.append(length_item)
            if name in queued:  # greyed, struck through and tinted: already in the upload queue
                for item in row:
                    font = item.font()
                    font.setStrikeOut(True)
                    font.setItalic(True)
                    item.setFont(font)
                    item.setForeground(QtGui.QBrush(QtGui.QColor("#808080")))
                    item.setBackground(QtGui.QBrush(QtGui.QColor("#fff0b8")))
                    item.setToolTip("Queued for upload")
            rows.append(row)
        signature = (hide, tuple(sorted(queued)), tuple(tuple(item.text() for item in row) for row in rows))
        if signature == flist.signature and not force:
            return
        flist.signature = signature

        table = flist.table
        keep = flist.selected_name()
        scroll = table.verticalScrollBar().value()
        flist.rebuilding = True
        try:
            table.setSortingEnabled(False)
            table.setRowCount(0)
            table.setRowCount(len(rows))
            for r, items in enumerate(rows):
                for c, item in enumerate(items):
                    table.setItem(r, c, item)
            table.setSortingEnabled(True)
            table.sortItems(*flist.sort)
            if keep:
                for r in range(table.rowCount()):
                    if table.item(r, 0).text() == keep:
                        table.selectRow(r)
                        break
            table.verticalScrollBar().setValue(scroll)
        finally:
            flist.rebuilding = False
        self.__update_preview(flist)  # does nothing if the same file is still selected

    # ----------------------------------------------- links and auto-select
    def __list_link(self, flist, link):
        if link == "unselect":
            flist.clear_selection()
            return
        folder = self._where.value
        if folder and os.path.isdir(folder):
            os.startfile(folder)
        else:
            self.message("Set the Video / Thumbnail Folder on the Event Values tab first.", title="DJGreen Event Uploader")

    def __video_selected(self):
        """When a video is picked, select the thumbnail that goes with it (if there is one; otherwise leave the
        thumbnail selection as it is)."""
        if self._videos.rebuilding:
            return
        video = self._videos.selected_name()
        if not video:
            return
        images = [(name, mtime) for name, _path, mtime, _size in self.__scan(self._thumbs)]
        match = utils.find_matching_image(video, images)
        if not match:
            return
        table = self._thumbs.table
        for r in range(table.rowCount()):
            if table.item(r, 0).text() == match:
                table.selectRow(r)
                table.scrollToItem(table.item(r, 0))
                break

    # ------------------------------------------------------------- previews
    def __update_preview(self, flist):
        """Show the selected file in the list's preview panel (only while its 'Show ... Preview' box is ticked)."""
        if flist.rebuilding or not flist.show_preview.value:
            return
        name = flist.selected_name()
        path = os.path.join(self._where.value, name) if name else None
        try:
            st = os.stat(path) if path else None
        except OSError:
            st = None
        if st is None:
            flist.preview.widget.clear()
        else:
            flist.preview.widget.show_file(path, (path, st.st_mtime, st.st_size))

    def __toggle_preview(self, flist):
        if flist.show_preview.value:
            flist.preview.show()
            flist.apply_preview_height()
            self.__update_preview(flist)
        else:
            flist.preview.hide()
            flist.preview.widget.clear()

    # --------------------------------------------------------------- submit
    def __togglescroll(self):
        self._autoscroll = False if self._autoscroll else True

    def __button_action(self):
        """Take the selected video + thumbnail and the title from the Video Info tab and queue the upload"""
        where = self._where.value
        video = self._videos.selected_name()
        thumb = self._thumbs.selected_name()
        if not self._ename.value.strip():
            self.message("Please enter the event name first.", title="DJGreen Event Uploader")
            return
        if self._vtype.value == consts.CUSTOM_TYPE and self.__current_title().strip(" -") in ("", self._ename.value.strip()):
            self.message("Finish typing the YouTube title first (it is still just the event name).", title="DJGreen Event Uploader")
            return
        if not where or not os.path.isdir(where):
            self.message("Set the Video / Thumbnail Folder on the Event Values tab first.", title="DJGreen Event Uploader")
            return
        if not video:
            self.message("Select a video from the Videos list first.", title="DJGreen Event Uploader")
            return
        video_path = os.path.join(where, video)
        if any(o.video == video_path for o in self._queueref):
            self.message(f"{video} is already in the upload queue.", title="DJGreen Event Uploader")
            return
        if not thumb:
            if self.question("No thumbnail is selected.\nUpload the video without a thumbnail?", title="DJGreen Event Uploader") != "yes":
                return

        options = Namespace()
        options.where = where
        options.video = video_path
        options.thumb = os.path.join(where, thumb) if thumb else ""
        options.title = self.__current_title()
        options.prodteam = self._prodteam.value
        options.weblink = self._weblink.value
        options.ename = self._ename.value.strip()
        options.ecode = self._ecode.value
        f = self._pID.value.find("PL")
        if f >= 0:
            self._pID.value = self._pID.value[f : f + 34]
        options.pID = self._pID.value.strip()
        options.description = self._description.value
        options.privacy = self._privacy.value
        options.category = self._category.value or consts.DEFAULT_CATEGORY
        options.tags = self._tags.value
        options.sendto = self._sendto.value
        options.ignore = False

        self._qview += (options.title, video, thumb or "(none)")
        self._queue.put(options)
        self._queueref.append(options)
        self._qview.resize_rows_contents()
        self.__publish_queue()
        if not consts.uploads_enabled:
            print("Uploads are turned OFF: this video waits in the queue until uploads are turned on")

        if self._vtype.value in consts.NUMBERED_TYPES:
            self._mnum.value = self._mnum.value + 1
        self._videos.clear_selection()
        self._thumbs.clear_selection()
        self.__refresh_lists(force=True)  # shows the new queue marks right away
        self.__save_form()

    def write_print(self, text):
        self._output._form.plainTextEdit.insertPlainText(text)
        if self._autoscroll:
            self._output._form.plainTextEdit.moveCursor(QtGui.QTextCursor.End)
        if sys.__stdout__:
            print(text, file=sys.__stdout__, end="")

    def write_err(self, text):
        self._output._form.plainTextEdit.insertPlainText(text)
        if self._autoscroll:
            self._output._form.plainTextEdit.moveCursor(QtGui.QTextCursor.End)
        if sys.__stdout__:
            print(text, file=sys.__stdout__, end="")
        with open(consts.log_file, "a") as f:
            f.write(text)

    def __worker(self):
        while True:
            options = self._queue.get()
            while not consts.uploads_enabled:  # uploads turned off: hold the job until they are turned on again
                sleep(0.5)
            if not options.ignore:
                options.then = datetime.now()
                utils.init(options)
                self._qview -= 0
                self._queueref.pop(0)
                self.__publish_queue()
            self._queue.task_done()

    def __setup_uploads_menu_item(self):
        """The Queue menu's 'Uploads Enabled' item is a check mark item (pyforms makes the QAction after __init__)."""
        try:
            self._uploads_action = self.mainmenu[0]["Queue"][0]["Uploads Enabled"]
            self._uploads_action.setCheckable(True)
            self._uploads_action.setChecked(consts.uploads_enabled)
        except AttributeError:  # no real menu bar (not started through pyforms)
            self._uploads_action = QtWidgets.QAction(self)

    def __toggle_worker(self, *_):
        action = self._uploads_action
        box = QtWidgets.QMessageBox(self)
        box.setWindowTitle("Uploads")
        box.setIcon(QtWidgets.QMessageBox.Warning)
        if consts.uploads_enabled:
            box.setText("Videos will be uploaded\n\nAre you sure you want to turn uploads OFF?")
        else:
            box.setText("Videos are not being uploaded\n\nAre you sure you want to turn uploads ON?")
        box.setStandardButtons(QtWidgets.QMessageBox.Ok | QtWidgets.QMessageBox.Cancel)
        box.setDefaultButton(QtWidgets.QMessageBox.Cancel)
        if box.exec_() == QtWidgets.QMessageBox.Ok:
            consts.uploads_enabled = not consts.uploads_enabled
            self.__publish_queue()
            print("Uploads are turned ON" if consts.uploads_enabled else "Uploads are turned OFF")
        action.setChecked(consts.uploads_enabled)  # undo the automatic check/uncheck if cancelled

    # ----------------------------------------------------------- save/load
    def __save_form(self):
        f = self._pID.value.find("PL")
        if f >= 0:
            self._pID.value = self._pID.value[f : f + 34]
        row = {name: control.value for name, control in self._form_fields.items()}
        row["column_fractions"] = {
            key: [round(f, 4) for f in flist.fractions]
            for key, flist in (("videos", self._videos), ("thumbs", self._thumbs))
        }
        with open(consts.form_values, "w") as f:
            f.write(json.dumps(row))
        return row

    def __load_form(self):
        try:
            with open(consts.form_values, "r") as f:
                values = json.loads(f.read())
            for name, control in self._form_fields.items():
                val = values.get(name)
                if val not in (None, "") or (name == "tags" and val == ""):  # an emptied tags box stays empty
                    control.value = val
            for key, flist in (("videos", self._videos), ("thumbs", self._thumbs)):
                saved = values.get("column_fractions", {}).get(key)
                if (
                    isinstance(saved, list)
                    and len(saved) == len(flist.fractions)
                    and all(isinstance(f, (int, float)) and f > 0 for f in saved)
                    and 0.95 < sum(saved) < 1.05
                ):
                    flist.fractions = [f / sum(saved) for f in saved]
                    flist.apply_fractions()
        except (IOError, OSError, AttributeError, json.decoder.JSONDecodeError):
            print(
                f"No {os.path.basename(consts.form_values)} to read from, continuing with default values"
            )

    def before_close_event(self):
        try:
            self.__save_form()
        except Exception:
            pass

    def __reset_form(self):
        with open(consts.form_values, "w+") as f:
            f.write(json.dumps({}))
        self._description.value = consts.DEFAULT_DESCRIPTION
        self._mnum.value = 1
        self._vtype.value = consts.VIDEO_TYPES[0]
        self._where.value = ""
        self._sendto.value = ""
        self._prodteam.value = ""
        self._weblink.value = ""
        self._ename_ev.value = ""
        self._ecode.value = ""
        self._pID.value = ""
        self._category.value = consts.DEFAULT_CATEGORY
        self._tags.value = consts.DEFAULT_TAGS_TEXT

    # ------------------------------------------------- dashboard history
    def __clear_history(self, *_):
        import uploader_dashboard

        box = QtWidgets.QMessageBox(self)
        box.setWindowTitle("Clear Dashboard History")
        box.setIcon(QtWidgets.QMessageBox.Warning)
        box.setText(
            "Clear the dashboard's upload history?\n\n"
            "The current history is kept as a backup file (you can bring it back with Restore Dashboard History) "
            "and the dashboard starts with an empty list."
        )
        box.setStandardButtons(QtWidgets.QMessageBox.Ok | QtWidgets.QMessageBox.Cancel)
        box.setDefaultButton(QtWidgets.QMessageBox.Cancel)
        if box.exec_() != QtWidgets.QMessageBox.Ok:
            return
        try:
            backup = uploader_dashboard.clear_history(self._ename_ev.value)
        except Exception as e:
            self.alert(f"Could not clear the history:\n{e}", title="Clear Dashboard History")
            return
        if backup:
            print(f"Dashboard history cleared. Backup: {backup}")
            self.message(f"History cleared.\n\nBackup saved as:\n{backup}", title="Clear Dashboard History")
        else:
            print("Dashboard history cleared (there was no history file)")
            self.message("History cleared.", title="Clear Dashboard History")

    def __restore_history(self, *_):
        import uploader_dashboard

        path, _filter = QtWidgets.QFileDialog.getOpenFileName(
            self, "Choose a dashboard history backup", uploader_dashboard.HOME, "History files (*.json);;All files (*)"
        )
        if not path:
            return
        try:
            count, backup = uploader_dashboard.restore_history(path)
        except ValueError as e:
            self.alert(str(e), title="Restore Dashboard History")
            return
        except Exception as e:
            self.alert(f"Could not restore the history:\n{e}", title="Restore Dashboard History")
            return
        print(f"Dashboard history restored from {path} ({count} uploads)")
        note = f"\n\nThe history that was replaced was saved as:\n{backup}" if backup else ""
        self.message(f"Restored {count} upload(s) to the dashboard.{note}", title="Restore Dashboard History")

    def __reset_yt_cred(self):
        channel_name = (
            consts.youtube.channels()
            .list(part="snippet", mine=True)
            .execute()
            .get("items", [{}])[0]
            .get("snippet", {})
            .get("title")
        )
        resp = self.question(
            f"You are currently logged into {channel_name}\nWould you like to log out?",
            title="DJGreen Event Uploader",
        )
        if resp == "yes":
            shutil.copyfile(
                consts.youtube_oauth_file,
                os.path.join(consts.yt_accounts_folder, f"{channel_name}.json"),
            )
            if consts.youtube:
                os.remove(consts.youtube_oauth_file)
            sys.exit(0)

    def __reset_descrip_event(self):
        self._description.value = consts.DEFAULT_DESCRIPTION

    def __ignore_job(self, row, column):
        self._qview -= row
        self._queueref[row].ignore = True
        self._queueref.pop(row)
        self.__publish_queue()
        self.__refresh_lists(force=True)

    # --------------------------------------------------------------- delete
    def __delete_file(self, flist):
        """Delete the file selected in a list (after asking). It goes to the Recycle Bin."""
        name = flist.selected_name()
        if not name:
            return
        queued = self.__queued_names()[0 if flist.show_length else 1]
        if name in queued:
            self.message(
                f"{name} is in the upload queue, so it can't be deleted.\n"
                "Wait for it to finish uploading, or cancel it first (double-click it in the queue on the Status Output tab).",
                title="DJGreen Event Uploader",
            )
            return
        path = os.path.join(self._where.value, name)
        recycle_bin = os.name == "nt"
        box = QtWidgets.QMessageBox(self)
        box.setWindowTitle("Delete file")
        box.setIcon(QtWidgets.QMessageBox.Warning)
        box.setText(
            f"Delete this file?\n\n{name}\n\n"
            + ("It will be moved to the Recycle Bin." if recycle_bin else "It will be deleted permanently.")
        )
        box.setStandardButtons(QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No)
        box.setDefaultButton(QtWidgets.QMessageBox.No)
        if box.exec_() != QtWidgets.QMessageBox.Yes:
            return
        flist.preview.widget.clear()  # let go of the file
        try:
            utils.recycle(path)
        except Exception as e:
            self.alert(f"Could not delete {name}:\n{e}", title="Delete file")
            return
        print(f"Deleted {name}" + (" (moved to the Recycle Bin)" if recycle_bin else ""))
        flist.clear_selection()
        self.__refresh_lists(force=True)


class YouTubeSelector(BaseWidget):
    def __init__(self):
        super(YouTubeSelector, self).__init__("YouTube Account Selector")
        apply_icon()
        self._youtubes = ControlCombo("Accounts")
        self._ok = ControlButton("Load")
        self._new = ControlButton("New Account")

        self.formset = ["_youtubes", ("_ok", "_new")]

        accounts = os.listdir(consts.yt_accounts_folder)
        for account in accounts:
            self._youtubes += (account.split(".")[0], account)

        self._ok.value = self._ok_action
        self._new.value = self._new_action

    def _ok_action(self):
        account = self._youtubes.value
        shutil.copyfile(
            os.path.join(consts.yt_accounts_folder, account), consts.youtube_oauth_file
        )
        QtCore.QCoreApplication.instance().quit()

    def _new_action(self):
        QtCore.QCoreApplication.instance().quit()
