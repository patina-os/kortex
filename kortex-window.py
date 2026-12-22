#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""kortex's window: the conversation with the AI agent, in a window that stays open.

It draws and nothing else. kortex (kortex.py) talks to the agent and decides what is said
and offered; it sends the conversation as JSON (its D-Bus signal `Conversation`), and the
window sends back what the user typed (`Say`) or the id of what they pressed (`Press`).
D-Bus activation starts it, for kortex's `Show`; closed, it keeps what was typed for a
while and then ends. Qt's widgets, from Debian's python3-pyqt6, take their colours, font
and icons from the desktop.
"""

import configparser
import contextlib
import hashlib
import html
import io
import json
import os
import re
import signal
import sys
import time
from pathlib import Path

import dbus
import dbus.service
from dbus.mainloop.glib import DBusGMainLoop
from PyQt6.QtCore import QEvent, QPointF, QRectF, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import (
    QColor,
    QDesktopServices,
    QFont,
    QFontDatabase,
    QFontMetricsF,
    QIcon,
    QImage,
    QKeySequence,
    QPainter,
    QPalette,
    QPen,
    QPixmap,
    QShortcut,
    QTextCharFormat,
    QTextCursor,
    QTextDocument,
    QTextFormat,
    QTextFrameFormat,
    QTextLength,
    QTextOption,
    QTextTable,
)
from PyQt6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QTextBrowser,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

SERVICE = "io.github.patina_os.kortex"
WINDOW = SERVICE + ".window"
COLUMN = 720  # the widest the conversation gets, in pixels: a line stays readable
MENU = 420  # the width of the list of conversations
BAR = 10  # the scroll bar's width; the column's margin gives it the room, so no line moves
SIZE = QSize(620, 640)  # a new window's
KEEP = 10 * 60  # seconds a closed window keeps what was typed before its program ends
BAR_COLORS = "KDE_COLOR_SCHEME_PATH"  # where Plasma's Qt plugin finds a colour scheme for the title bar
LONG_WORD = 30  # characters of a word a narrow window may have no room for, a path say
HOLD = 600  # ms before a card that appears takes a click, which was meant for what was there

# Plasma lets no program place or raise its own window on Wayland; a script of KWin's may.
# Docked: the right edge, full height, above other windows, as kortex docks its panel.
PLACE = """
const pid = %(pid)d, place = %(place)s, docked = %(docked)s, size = [%(width)d, %(height)d];
function front(w) {
    if (!w || w.pid !== pid || !w.normalWindow) {
        return false;
    }
    if (place) {
        const area = workspace.clientArea(KWin.MaximizeArea, w);
        const width = Math.min(area.width, docked ? Math.round(Math.min(720, Math.max(480, area.width * 0.25))) : size[0]);
        const height = Math.min(area.height, docked ? area.height : size[1]);
        w.keepAbove = docked;
        w.frameGeometry = {x: docked ? area.x + area.width - width : area.x + Math.round((area.width - width) / 2),
                           y: docked ? area.y : area.y + Math.round((area.height - height) / 2),
                           width: width, height: height};
    }
    w.minimized = false;
    workspace.activeWindow = w;
    return true;
}
if (!workspace.windowList().some(front)) {
    workspace.windowAdded.connect(front);
}
"""


def log(*words):
    print("kortex-window:", *words, file=sys.stderr, flush=True)


def state_file():
    return Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "kortex" / "window.json"


def kdeglobals():
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "kdeglobals"


# ---- the desktop's look ----------------------------------------------------------------


def mix(a, b, share):
    """`a` with `share` of `b` in it."""
    return QColor(*(round(x + (y - x) * share) for x, y in zip(a.getRgb()[:3], b.getRgb()[:3], strict=True)))


def contrast(a, b):
    def light(c):
        parts = [x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4 for x in c.getRgbF()[:3]]
        return 0.2126 * parts[0] + 0.7152 * parts[1] + 0.0722 * parts[2]
    high, low = sorted((light(a), light(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


class Look:
    """The colours the window draws with, from the desktop's palette, and Plasma's colour
    scheme for the three a palette lacks (what went wrong, what asks, what went well)."""

    def __init__(self):
        palette = QApplication.palette()
        self.ground = palette.color(QPalette.ColorRole.Base)
        self.text = palette.color(QPalette.ColorRole.Text)
        self.accent = palette.color(QPalette.ColorRole.Highlight)
        self.on_accent = palette.color(QPalette.ColorRole.HighlightedText)
        self.link = palette.color(QPalette.ColorRole.Link)
        scheme = self.scheme()
        dark = self.ground.lightness() < 128
        self.muted = self.readable(scheme.get("foregroundinactive") or mix(self.text, self.ground, 0.35))
        self.asks = self.readable(scheme.get("foregroundneutral") or QColor("#f67400" if dark else "#a04a00"))
        self.wrong = self.readable(scheme.get("foregroundnegative") or QColor("#ff5c6c" if dark else "#b3202c"))
        self.good = self.readable(scheme.get("foregroundpositive") or QColor("#27ae60" if dark else "#1a7a42"))
        self.ink = self.readable(self.accent)  # the accent as text
        self.line = mix(self.ground, self.text, 0.16)
        self.raised = mix(self.ground, self.text, 0.06)  # cards, code, the text field
        self.bubble = mix(self.ground, self.text, 0.12)
        self.hover = mix(self.ground, self.text, 0.18)
        self.mono = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        size = QApplication.font().pointSizeF()
        self.size = size if size > 0 else 10.0
        self.mono.setPointSizeF(self.size * 0.93)

    def readable(self, color):
        """`color`, moved towards the text's until it reads on the ground (4.5:1)."""
        for step in range(11):
            found = mix(color, self.text, step / 10)
            if contrast(found, self.ground) >= 4.5:
                return found
        return self.text

    def title_bar(self):
        """The colour scheme with the title bar in the ground's colour, for KWin, which
        draws the bar: the window is one surface, black where the theme is. Returns the
        file; each scheme has its own name, since KWin reads a file it knows once."""
        config = configparser.ConfigParser(strict=False, interpolation=None)
        config.optionxform = str
        with contextlib.suppress(OSError, configparser.Error):
            config.read_string(kdeglobals().read_text(errors="replace"))
        ground = ",".join(map(str, self.ground.getRgb()[:3]))
        text, muted = (",".join(map(str, c.getRgb()[:3])) for c in (self.text, self.muted))
        for group, given in (("Colors:Header", {"BackgroundNormal": ground, "ForegroundNormal": text}),
                             ("Colors:Header][Inactive", {"BackgroundNormal": ground, "ForegroundNormal": muted}),
                             ("WM", {"activeBackground": ground, "activeForeground": text,
                                     "inactiveBackground": ground, "inactiveForeground": muted})):
            if not config.has_section(group):
                config.add_section(group)
            for key, value in given.items():
                config.set(group, key, value)
        written = io.StringIO()
        config.write(written, space_around_delimiters=False)
        folder = state_file().parent
        path = folder / f"window-{hashlib.sha256(written.getvalue().encode()).hexdigest()[:12]}.colors"
        try:
            folder.mkdir(parents=True, exist_ok=True)
            for old in folder.glob("window-*.colors"):
                if old != path:
                    old.unlink()
            path.write_text(written.getvalue())
        except OSError as e:
            log(f"the title bar keeps the desktop's colour: {e}")
            return ""
        return str(path)

    @staticmethod
    def scheme():
        config = configparser.ConfigParser(strict=False, interpolation=None)
        found = {}
        try:
            config.read_string(kdeglobals().read_text(errors="replace"))
            for key, value in config.items("Colors:View"):
                rgb = value.split(",")
                if len(rgb) >= 3 and all(c.strip().isdigit() for c in rgb[:3]):
                    found[key] = QColor(*(min(int(c), 255) for c in rgb[:3]))
        except (OSError, configparser.Error):
            pass
        return found

    def sheet(self):
        c = {k: v.name() for k, v in vars(self).items() if isinstance(v, QColor)}
        return f"""
        #window, #log, #column {{ background: {c['ground']}; }}
        #header {{ background: {c['ground']}; border-bottom: 1px solid {c['line']}; }}
        #title {{ font-weight: 600; color: {c['text']}; }}
        #detail, #muted {{ color: {c['muted']}; }}
        #bubble {{ background: {c['bubble']}; border-radius: 12px; }}
        #ask {{ background: {c['raised']}; border: 1px solid {c['asks']}; border-radius: 10px; }}
        #question {{ background: {c['raised']}; border: 1px solid {c['accent']}; border-radius: 10px; }}
        #risk {{ color: {c['asks']}; font-weight: 600; }}
        #asked {{ font-weight: 600; }}
        #code {{ background: {c['raised']}; border: 1px solid {c['line']}; border-radius: 8px; }}
        #ask #code {{ background: {c['ground']}; }}
        #output {{ color: {c['muted']}; }}
        #steps {{ border: 0; border-left: 2px solid {c['line']}; }}
        #error {{ color: {c['wrong']}; }}
        #warning {{ color: {c['asks']}; }}
        #failed {{ color: {c['wrong']}; }}
        #field {{ background: {c['raised']}; border: 1px solid {c['line']}; border-radius: 12px; }}
        #field[focus="true"] {{ border-color: {c['accent']}; }}
        #field QPlainTextEdit {{ background: transparent; border: 0; color: {c['text']}; }}
        QPushButton {{ background: {c['bubble']}; color: {c['text']}; border: 1px solid {c['line']}; border-radius: 7px;
                       padding: 6px 14px; }}
        QPushButton:hover {{ background: {c['hover']}; }}
        QPushButton:focus {{ border: 2px solid {c['accent']}; padding: 5px 13px; }}
        QPushButton:disabled {{ color: {c['muted']}; }}
        QPushButton#go {{ background: {c['accent']}; color: {c['on_accent']}; border-color: {c['accent']};
                          font-weight: 600; }}
        QPushButton#go:hover {{ background: {mix(self.accent, self.text, 0.2).name()}; }}
        QPushButton#go:focus {{ border: 2px solid {c['text']}; text-decoration: underline; }}
        QPushButton#careful {{ background: transparent; color: {c['asks']}; border-color: {c['asks']}; font-weight: 600; }}
        QPushButton#careful:hover {{ background: {c['hover']}; }}
        QPushButton#careful:focus {{ background: {c['hover']}; border: 2px solid {c['text']}; }}
        QPushButton#careful:disabled {{ color: {c['muted']}; border-color: {c['line']}; }}
        QPushButton#go:disabled {{ background: {mix(self.accent, self.ground, 0.5).name()}; border-color: transparent; }}
        QPushButton#chip {{ background: transparent; border-radius: 15px; text-align: left; padding: 6px 14px; }}
        QPushButton#chip:hover {{ background: {c['raised']}; border-color: {c['accent']}; }}
        QPushButton#fold {{ background: transparent; border: 1px solid transparent; color: {c['muted']}; padding: 2px 4px 2px 0;
                            text-align: left; }}
        QPushButton#fold:hover {{ color: {c['text']}; }}
        QPushButton#fold:focus {{ border-color: {c['accent']}; }}
        QToolButton {{ background: transparent; border: 1px solid transparent; border-radius: 6px; padding: 5px; }}
        QToolButton:hover, QToolButton:checked {{ background: {c['hover']}; }}
        QToolButton:focus {{ border-color: {c['accent']}; }}
        QScrollBar:vertical {{ background: transparent; width: {BAR}px; margin: 0; border: 0; }}
        QScrollBar::handle:vertical {{ background: {c['line']}; min-height: 32px; border-radius: 3px; margin: 2px; }}
        QScrollBar::handle:vertical:hover {{ background: {c['muted']}; }}
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
        QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
        QScrollBar:horizontal {{ background: transparent; height: {BAR}px; margin: 0; border: 0; }}
        QScrollBar::handle:horizontal {{ background: {c['line']}; min-width: 32px; border-radius: 3px; margin: 2px; }}
        QScrollBar::handle:horizontal:hover {{ background: {c['muted']}; }}
        QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0; }}
        QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{ background: transparent; }}
        QToolButton::menu-indicator {{ image: none; }}
        """


LOOK = None  # set once there is an application, and again when the desktop's colours change


# ---- what a block is drawn with ---------------------------------------------------------


def later(widget, ms, does):
    """Call `does` in a moment, unless `widget` is gone by then: a block is drawn anew at
    any time, and what belongs to it with it."""
    timer = QTimer(widget, singleShot=True, interval=ms)
    timer.timeout.connect(does)
    timer.timeout.connect(timer.deleteLater)
    timer.start()


def tip(widget, text):
    """Plain words as a tooltip: Qt reads one that looks like markup as such, and loads the
    files its pictures name."""
    widget.setToolTip(f"<qt>{html.escape(text)}</qt>" if text else "")


def words(text, name="", wrap=True):
    """Plain words, selectable; never read as markup."""
    if wrap and any(len(word) > LONG_WORD for word in text.split()):
        # a label breaks no word: a long path made the whole conversation wider than the
        # window, and a card's buttons were cut off with it
        label = Prose(text, plain=True)
    else:
        label = QLabel(text)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(wrap)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    if name:
        label.setObjectName(name)
    return label


class Sealed(QTextDocument):
    """A document that loads nothing. Where its view has no answer Qt reads the file a
    picture names itself, any file, so every picture is an empty one."""

    def loadResource(self, _kind, _url):
        empty = QImage(1, 1, QImage.Format.Format_ARGB32)
        empty.fill(0)
        return empty


class Prose(QTextBrowser):
    """A stretch of the agent's Markdown, or of `plain` words, as high as it is. It loads
    nothing: no picture and no file a model may name; a link opens in the browser, and
    only a web or mail one."""

    def __init__(self, text, plain=False):
        super().__init__()
        self.plain = plain
        self.setDocument(Sealed(self))
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setOpenLinks(False)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.viewport().setAutoFillBackground(False)
        self.setStyleSheet("background: transparent;")
        self.document().setDocumentMargin(0)
        self.anchorClicked.connect(self.follow)
        self.highlighted.connect(lambda url: tip(self, url.toString()))
        self.set(text)

    def loadResource(self, _kind, _url):
        return None

    def follow(self, url):
        if url.scheme() in ("http", "https", "mailto"):
            QDesktopServices.openUrl(url)

    def wheelEvent(self, event):
        event.ignore()  # the conversation scrolls, not a part of it

    def set(self, text):
        doc = self.document()
        doc.setDefaultFont(QApplication.font())
        if self.plain:
            doc.setPlainText(text)
            self.fit()
            return
        doc.setIndentWidth(26)  # of a list
        doc.setMarkdown(text, QTextDocument.MarkdownFeature.MarkdownDialectGitHub
                        | QTextDocument.MarkdownFeature.MarkdownNoHTML)
        self.dress(doc)
        self.fit()

    @staticmethod
    def dress(doc):
        """Qt's Markdown as it should look: headings near the text's size, room between
        paragraphs, inline code in the fixed font and the accent, tables with thin lines."""
        cursor = QTextCursor(doc)
        cursor.beginEditBlock()
        block = doc.begin()
        while block.isValid():
            style = block.blockFormat()
            level = style.headingLevel()
            style.setLineHeight(118, 1)  # ProportionalHeight
            in_list = block.textList() is not None
            quote = style.intProperty(QTextFormat.Property.BlockQuoteLevel)
            if quote:
                style.setLeftMargin(16 * quote)
                style.setRightMargin(0)
            style.setTopMargin(0 if block.position() == 0 else 12 if level else 2 if in_list else 0)
            style.setBottomMargin(4 if level or in_list else 9 if block.next().isValid() else 0)
            cursor.setPosition(block.position())
            cursor.setBlockFormat(style)
            spans = []
            it = block.begin()
            while not it.atEnd():
                fragment = it.fragment()
                spans.append((fragment.position(), fragment.length(), fragment.charFormat()))
                it += 1
            for start, length, was in spans:
                form = QTextCharFormat()
                if level:
                    form.setProperty(QTextFormat.Property.FontSizeAdjustment, 0)
                    form.setFontPointSize(LOOK.size * (1.2 if level == 1 else 1.1 if level == 2 else 1.0))
                    form.setFontWeight(QFont.Weight.DemiBold)
                if was.fontFixedPitch():
                    form.setFont(LOOK.mono)
                    form.setForeground(LOOK.ink)
                elif quote:
                    form.setForeground(LOOK.muted)
                if was.isAnchor():
                    form.setForeground(LOOK.link)
                    form.setFontUnderline(True)
                if not form.isEmpty():
                    cursor.setPosition(start)
                    cursor.setPosition(start + length, QTextCursor.MoveMode.KeepAnchor)
                    cursor.mergeCharFormat(form)
            block = block.next()
        for frame in doc.rootFrame().childFrames():
            if isinstance(frame, QTextTable):
                form = frame.format()
                form.setBorder(0)
                form.setCellPadding(5)
                form.setCellSpacing(0)
                form.setTopMargin(4)
                form.setBottomMargin(10)
                form.setWidth(QTextLength())
                frame.setFormat(form)
                for row in range(frame.rows()):
                    for column in range(frame.columns()):
                        cell = frame.cellAt(row, column)
                        style = cell.format().toTableCellFormat()
                        style.setBottomBorder(1)
                        style.setBottomBorderStyle(QTextFrameFormat.BorderStyle.BorderStyle_Solid)
                        style.setBottomBorderBrush(LOOK.line)
                        style.setLeftPadding(0 if column == 0 else 8)
                        style.setRightPadding(16)
                        style.setTopPadding(5)
                        style.setBottomPadding(5)
                        cell.setFormat(style)
        cursor.endEditBlock()

    def fit(self):
        self.document().setTextWidth(max(self.viewport().width(), 40))
        self.setFixedHeight(int(self.document().size().height()) + 2)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit()


class Code(QFrame):
    """Lines in the fixed font, as they are written, with a button that copies them. Long
    lines wrap in a step that asks, which must be read whole; elsewhere they scroll."""

    def __init__(self, text, wrap=False, diff=False, most=0):
        super().__init__()
        self.setObjectName("code")
        row = QHBoxLayout(self)
        row.setContentsMargins(10, 7, 6, 7)
        row.setSpacing(4)
        view = self.view = QPlainTextEdit()
        view.setReadOnly(True)
        view.setFrameShape(QFrame.Shape.NoFrame)
        view.setStyleSheet("background: transparent;")
        view.setFont(LOOK.mono)
        view.document().setDocumentMargin(0)
        view.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        view.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth if wrap else QPlainTextEdit.LineWrapMode.NoWrap)
        view.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded if most
                                        else Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.most = most
        row.addWidget(view, 1)
        copy = icon_button("edit-copy", "Copy", lambda: self.copy(copy))
        row.addWidget(copy, 0, Qt.AlignmentFlag.AlignTop)
        view.viewport().installEventFilter(self)
        self.set(text)
        if diff:
            self.color_changes()

    def set(self, text):
        self.text = text
        self.view.setPlainText(text)
        self.fit()

    def color_changes(self):
        """The lines a change adds and takes away, as kortex says them (`changed_lines`)."""
        block = self.view.document().begin().next()  # the file's path is the first line
        while block.isValid():
            color = {"adds:": LOOK.good, "removes:": LOOK.wrong}.get(block.text().partition(" ")[0])
            if color:
                form = QTextCharFormat()
                form.setForeground(color)
                cursor = QTextCursor(block)
                cursor.select(QTextCursor.SelectionType.BlockUnderCursor)
                cursor.mergeCharFormat(form)
            block = block.next()

    def copy(self, button):
        QApplication.clipboard().setText(self.text)
        button.setIcon(QIcon.fromTheme("dialog-ok-apply"))
        later(button, 1200, lambda: button.setIcon(QIcon.fromTheme("edit-copy")))

    def eventFilter(self, _watched, event):
        if event.type() == QEvent.Type.Resize:
            later(self, 0, self.fit)
        elif event.type() == QEvent.Type.Wheel and not self.most:
            event.ignore()
            return True
        return False

    def fit(self):
        lines = 0
        block = self.view.document().begin()
        while block.isValid():
            lines += max(1, block.lineCount())
            block = block.next()
        if self.most:
            lines = min(lines, self.most)
        bar = self.view.horizontalScrollBar()
        extra = bar.sizeHint().height() if bar.maximum() > 0 else 0
        self.view.setFixedHeight(int(lines * QFontMetricsF(LOOK.mono).lineSpacing()) + 4 + extra)


def icon_button(icon, says, does, checkable=False):
    button = QToolButton()
    button.setIcon(QIcon.fromTheme(icon))
    button.setToolTip(says)
    button.setAccessibleName(says)
    button.setCheckable(checkable)
    button.setAutoRaise(True)
    button.setFocusPolicy(Qt.FocusPolicy.TabFocus)
    button.clicked.connect(lambda _=False: does())
    return button


def chevron(down):
    """The mark of what folds, drawn: icon themes have an arrow of travel in its place."""
    picture = QPixmap(24, 24)
    picture.setDevicePixelRatio(2)
    picture.fill(Qt.GlobalColor.transparent)
    painter = QPainter(picture)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QPen(LOOK.muted, 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    points = ((3, 4.5), (6, 7.5), (9, 4.5)) if down else ((4.5, 3), (7.5, 6), (4.5, 9))
    painter.drawPolyline([QPointF(*p) for p in points])
    painter.end()
    return QIcon(picture)


class Flow(QLayout):
    """Buttons side by side, on a next line where they do not fit."""

    def __init__(self, parent=None, gap=8):
        super().__init__(parent)
        self.items, self.gap = [], gap
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item):
        self.items.append(item)

    def count(self):
        return len(self.items)

    def itemAt(self, i):
        return self.items[i] if 0 <= i < len(self.items) else None

    def takeAt(self, i):
        return self.items.pop(i) if 0 <= i < len(self.items) else None

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self.place(QRectF(0, 0, width, 0).toRect(), False)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self.place(rect, True)

    def sizeHint(self):
        return self.minimumSize()

    def minimumSize(self):
        size = QSize()
        for item in self.items:
            size = size.expandedTo(item.minimumSize())
        return QSize(0, size.height())  # `place` narrows a button wider than the window

    def place(self, rect, move):
        x, y, high = rect.x(), rect.y(), 0
        for item in self.items:
            size = item.sizeHint()
            wide = min(size.width(), rect.width())
            if x > rect.x() and x + wide > rect.x() + rect.width():
                x, y, high = rect.x(), y + high + self.gap, 0
            if move:
                item.setGeometry(QRectF(x, y, wide, size.height()).toRect())
            x += wide + self.gap
            high = max(high, size.height())
        return y + high - rect.y()


class Spinner(QWidget):
    """A ring that turns while the agent works."""

    def __init__(self):
        super().__init__()
        self.setFixedSize(14, 14)
        self.angle = 0
        self.timer = QTimer(self, interval=50)
        self.timer.timeout.connect(self.turn)

    def turn(self):
        self.angle = (self.angle - 18) % 360
        self.update()

    def showEvent(self, _event):
        if self.style().styleHint(self.style().StyleHint.SH_Widget_Animation_Duration, None, self) > 0:
            self.timer.start()

    def hideEvent(self, _event):
        self.timer.stop()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        ring = QRectF(1.5, 1.5, 11, 11)
        painter.setPen(QPen(LOOK.line, 2))
        painter.drawEllipse(ring)
        painter.setPen(QPen(LOOK.accent, 2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawArc(ring, self.angle * 16, 100 * 16)


class Elided(QLabel):
    """One line, cut with … where it does not fit; all of it as its tooltip."""

    def __init__(self, name=""):
        super().__init__()
        self.setObjectName(name)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.whole = ""

    def setText(self, text):
        self.whole = text
        self.setAccessibleName(text)
        self.cut()

    def cut(self):
        shown = self.fontMetrics().elidedText(self.whole, Qt.TextElideMode.ElideRight, self.width())
        super().setText(shown)
        tip(self, self.whole if shown != self.whole else "")

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.cut()


# ---- the blocks of the conversation ------------------------------------------------------


class Block(QWidget):
    """One block of the conversation. `update(data)` shows its newer data in place and is
    False where it has to be drawn anew."""

    def __init__(self, data, press):
        super().__init__()
        self.data, self.press = data, press
        self.box = QVBoxLayout(self)
        self.box.setContentsMargins(0, 0, 0, 0)
        self.box.setSpacing(6)
        self.draw()

    def update(self, data):
        return data == self.data

    def buttons(self, choices):
        """The things to press, in a row: [(id, words, what it covers)]."""
        holder = QWidget()
        flow = Flow(holder)
        for i, (match_id, text, covers) in enumerate(choices):
            button = QPushButton(text.replace("&", "&&"))
            button.setObjectName(self.main if i == 0 else "")
            tip(button, covers or text)
            button.setAutoDefault(True)  # Enter presses the one that has the keyboard
            button.setFocusPolicy(Qt.FocusPolicy.TabFocus)
            button.clicked.connect(lambda _=False, m=match_id: self.pressed(m))
            flow.addWidget(button)
        self.box.addWidget(holder)
        return holder

    main = ""  # how its first button looks: "go", what it is there for, or "careful"

    def pressed(self, match_id):
        self.setEnabled(False)  # for a moment: a double click would ask twice
        later(self, HOLD, lambda: self.setEnabled(True))
        self.press(match_id)


class You(Block):
    def draw(self):
        row = QHBoxLayout()
        row.addStretch(1)
        bubble = QFrame()
        bubble.setObjectName("bubble")
        inside = QVBoxLayout(bubble)
        inside.setContentsMargins(13, 8, 13, 9)
        inside.setSpacing(2)
        label = words(self.data["text"])
        label.setAccessibleName("You: " + self.data["text"])
        # as wide as its longest line, at most the column's five sixths
        metrics = label.fontMetrics()
        self.wide = max(metrics.horizontalAdvance(line) for line in self.data["text"].split("\n")) + 4
        self.label = label
        inside.addWidget(label)
        row.addWidget(bubble)
        self.box.addLayout(row)
        if self.data.get("waits"):
            waits = words(self.data["waits"], "muted")
            waits.setAlignment(Qt.AlignmentFlag.AlignRight)
            self.box.addWidget(waits)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.label.setFixedWidth(max(20, min(self.wide, self.width() * 5 // 6 - 26)))


# What follows a fence of backticks on its line holds none ("```ls``` lists" is no block);
# possessive, since a line of many thousand backticks took minutes otherwise
FENCE = re.compile(r"^( {0,3})(`{3,}+(?=[^`\n]*+\n)|~{3,}+)[^\n]*+\n(.*?)(?:^ {0,3}\2[`~]*[ \t]*$\n?|\Z)", re.MULTILINE | re.DOTALL)


def pieces(text):
    """Markdown cut at its code blocks: ("prose", text) and ("code", text), in order."""
    found, at = [], 0
    for m in FENCE.finditer(text):
        found.append(("prose", text[at:m.start()]))
        found.append(("code", m.group(3).rstrip("\n")))
        at = m.end()
    found.append(("prose", text[at:]))
    return [(kind, part.strip("\n") if kind == "prose" else part) for kind, part in found if part.strip()]


class Say(Block):
    def draw(self):
        self.box.setSpacing(10)
        self.parts = []
        self.update(self.data)

    def update(self, data):
        """The answer as it grows: only the pieces that changed are drawn."""
        if self.parts and data == self.data:
            return True
        self.data = data
        now = pieces(data["text"])
        for i, (kind, text) in enumerate(now):
            if i < len(self.parts):
                was, before, widget = self.parts[i]
                if (was, before) == (kind, text):
                    continue
                if was == kind:
                    widget.set(text)
                    self.parts[i] = (kind, text, widget)
                    continue
                for _kind, _text, old in self.parts[i:]:
                    self.box.removeWidget(old)
                    old.deleteLater()
                del self.parts[i:]
            widget = Prose(text) if kind == "prose" else Code(text)
            self.box.addWidget(widget)
            self.parts.append((kind, text, widget))
        for _kind, _text, old in self.parts[len(now):]:
            self.box.removeWidget(old)
            old.deleteLater()
        del self.parts[len(now):]
        return True


class Steps(Block):
    """What the agent did, on one line; a click shows each step with its output."""

    def draw(self):
        self.fold = QPushButton()
        self.fold.setObjectName("fold")
        self.fold.setAutoDefault(True)
        self.fold.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.fold.setIconSize(QSize(12, 12))
        self.fold.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.fold.setMinimumWidth(40)  # narrower than its words: cut, not the window widened
        self.fold.clicked.connect(self.unfold)
        self.box.addWidget(self.fold)
        self.list = None
        self.say()

    def say(self):
        steps = self.data["steps"]
        names = list(dict.fromkeys(s["name"] for s in steps if s["name"]))
        n = len(steps)
        line = f"{n} step{'s' if n > 1 else ''}: " + ", ".join(names[:4]) + ("…" if len(names) > 4 else "")
        wrong = [s["how"] for s in steps if s["how"] not in ("", "running")]
        for how in dict.fromkeys(wrong):
            line += f" · {wrong.count(how)} {how}"
        self.fold.setText(line.replace("&", "&&"))
        self.fold.setIcon(chevron(bool(self.list)))
        self.fold.setToolTip("Hide the steps" if self.list else "Show each step and what came of it")

    def unfold(self):
        self.window().follows = False  # the line that was clicked stays where it is
        self.toggle()

    def toggle(self):
        if self.list:
            self.box.removeWidget(self.list)
            self.list.deleteLater()
            self.list = None
        else:
            self.list = QFrame()
            self.list.setObjectName("steps")
            inside = QVBoxLayout(self.list)
            inside.setContentsMargins(12, 2, 0, 2)
            inside.setSpacing(8)
            for step in self.data["steps"]:
                title = step["name"] + (f" · {step['how']}" if step["how"] else "")
                inside.addWidget(words(title, "failed" if step["how"] in ("failed", "denied") else "muted"))
                if step["detail"]:
                    inside.addWidget(Code(step["detail"], wrap=True))
                if step["output"]:
                    output = Code(step["output"], most=10)
                    output.view.setObjectName("output")
                    inside.addWidget(output)
            self.box.addWidget(self.list)
        self.say()

    def update(self, data):
        if data != self.data:
            self.data = data
            if self.list:  # open: drawn again with what is new
                self.toggle()
                self.toggle()
            self.say()
        return True


class Note(Block):
    def draw(self):
        text = words(self.data["text"], {"error": "error", "warning": "warning"}.get(self.data["tone"], "muted"))
        self.box.addWidget(text)
        if self.data["actions"]:
            self.buttons([(i, w, "") for i, w in self.data["actions"]])


class Card(Block):
    """A step that asks, or a question. It takes no click in its first moment: one meant
    for the card before it, in the same place, would answer what was not read."""

    main = "go"

    def frame(self, name):
        self.card = QFrame()
        self.card.setObjectName(name)
        self.outer, self.box = self.box, QVBoxLayout(self.card)
        self.box.setContentsMargins(14, 12, 14, 14)
        self.box.setSpacing(9)
        self.outer.addWidget(self.card)

    def answers(self, choices):
        holder = self.buttons(choices)
        holder.setEnabled(False)
        self.hold = QTimer(holder, singleShot=True, interval=HOLD)
        self.hold.timeout.connect(lambda: holder.setEnabled(True))
        self.hold.start()

    def pressed_early(self):
        """A press anywhere before the card takes one: it waits for a quiet moment from
        then on, so clicks that go on from the card before never reach an answer."""
        if self.hold.isActive():
            self.hold.start()

    def update(self, data):
        # one that was answered and comes back asks again (kortex or the agent did not take it)
        return data == self.data and self.card.isEnabled()

    def pressed(self, match_id):
        self.card.setEnabled(False)  # answered once
        self.press(match_id)


class Ask(Card):
    def draw(self):
        d = self.data
        self.main = "careful" if d["held"] else "go"
        self.frame("ask")
        head = QHBoxLayout()
        head.addWidget(words(d["label"], "risk"), 1)
        if d["more"]:
            head.addWidget(words(f"{d['more']} more after this", "muted", wrap=False))
        self.box.addLayout(head)
        if d["told"]:
            self.box.addWidget(words(d["told"]))
        if d["step"]:
            self.box.addWidget(Code(d["step"], wrap=True, diff=d["diff"], most=14))
        if d["note"]:
            self.box.addWidget(words(d["note"], "warning"))
        self.answers([(c["id"], c["text"], c["covers"]) for c in d["choices"]])
        for c in d["choices"]:
            if c["covers"]:
                self.box.addWidget(words(f"{c['text']}: {c['covers']}", "muted"))
        if d["hint"]:
            self.box.addWidget(words(d["hint"], "muted"))


class Question(Card):
    main = ""

    def draw(self):
        self.frame("question")
        self.box.addWidget(words(self.data["text"], "asked"))
        for c in self.data["choices"]:
            if c["covers"] or len(c["text"]) > 2 * LONG_WORD:  # its button may be too narrow for it
                self.box.addWidget(words(f"{c['text']}: {c['covers']}" if c["covers"] else c["text"], "muted"))
        self.answers([(c["id"], c["text"], c["covers"]) for c in self.data["choices"]])
        self.box.addWidget(words("Or type your answer below.", "muted"))


LOST = "kortex did not answer in time. It may still take what you sent: look here again before you send it twice."
KINDS = {"you": You, "say": Say, "steps": Steps, "note": Note, "ask": Ask, "question": Question}


class Live(QWidget):
    """What the agent does now, on one line, with the seconds since the request."""

    def __init__(self):
        super().__init__()
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 2, 0, 2)
        row.setSpacing(9)
        row.addWidget(Spinner())
        self.took = words("", "muted", wrap=False)
        self.line = Elided("muted")
        row.addWidget(self.line, 1)
        row.addWidget(self.took)
        self.since = 0
        self.timer = QTimer(self, interval=1000)
        self.timer.timeout.connect(self.count)
        self.timer.start()

    def show_line(self, live):
        self.line.setText(live["line"])
        self.since = live["since"]
        self.count()

    def count(self):
        s = max(0, int(time.time() - self.since)) if self.since else 0
        self.took.setText("" if s < 1 else f"{s} s" if s < 60 else f"{s // 60} min {s % 60:02} s")


# ---- the text field ----------------------------------------------------------------------


class Send(QAbstractButton):
    """The round button in the text field: send, or stop while the agent works and nothing
    is typed."""

    def __init__(self):
        super().__init__()
        self.setFixedSize(32, 32)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.become(False)

    def become(self, stops):
        self.stops = stops
        says = "Stop (Esc)" if stops else "Send"
        self.setToolTip(says)
        self.setAccessibleName(says)
        self.update()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        on = self.isEnabled()
        back = LOOK.text if self.stops else LOOK.accent
        ink = LOOK.ground if self.stops else LOOK.on_accent
        if not on:
            back, ink = LOOK.hover, LOOK.muted
        elif self.underMouse():
            back = mix(back, LOOK.text if not self.stops else LOOK.ground, 0.15)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(back)
        painter.drawEllipse(QRectF(1, 1, 30, 30))
        if self.hasFocus():
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(LOOK.text, 2))
            painter.drawEllipse(QRectF(2, 2, 28, 28))
        if self.stops:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(ink)
            painter.drawRoundedRect(QRectF(11, 11, 10, 10), 2, 2)
        else:
            painter.setPen(QPen(ink, 2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            painter.drawPolyline([QPointF(11, 15), QPointF(16, 10), QPointF(21, 15)])
            painter.drawLine(QPointF(16, 10.5), QPointF(16, 22))


class Field(QFrame):
    """Where the user types: Enter sends, Shift+Enter begins a line; it grows to six."""

    sent = pyqtSignal(str)
    stopped = pyqtSignal()

    def __init__(self):
        super().__init__()
        self.setObjectName("field")
        row = QHBoxLayout(self)
        row.setContentsMargins(13, 6, 6, 6)
        row.setSpacing(6)
        self.edit = QPlainTextEdit()
        self.edit.setAccessibleName("Your message")
        self.edit.setTabChangesFocus(True)
        self.edit.document().setDocumentMargin(0)
        self.edit.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.edit.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.edit.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.edit.installEventFilter(self)
        self.edit.textChanged.connect(self.changed)
        self.button = Send()
        self.button.clicked.connect(self.act)
        row.addWidget(self.edit, 1, Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(self.button, 0, Qt.AlignmentFlag.AlignBottom)
        self.setFocusProxy(self.edit)
        self.working = self.sending = False
        self.changed()

    def changed(self):
        lines = 0
        block = self.edit.document().begin()
        while block.isValid():
            lines += max(1, block.lineCount())
            block = block.next()
        self.edit.setFixedHeight(int(min(max(lines, 1), 6) * self.edit.fontMetrics().lineSpacing()) + 3)
        typed = bool(self.edit.toPlainText().strip())
        self.button.become(self.working and not typed)
        useful = typed and not self.sending or self.working and not typed
        if self.button.hasFocus() and not useful:
            self.edit.setFocus()  # not to the next button, as `Window.drop` says
        self.button.setEnabled(useful)

    def busy(self, working, sending):
        self.working, self.sending = working, sending
        self.changed()

    def act(self):
        if self.button.stops:
            self.stopped.emit()
            return
        text = self.edit.toPlainText().strip()
        if text and not self.sending:
            self.edit.clear()
            self.sent.emit(text)

    def eventFilter(self, _watched, event):
        if event.type() == QEvent.Type.KeyPress and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                return False
            if self.edit.toPlainText().strip():  # never Stop: Enter on an empty field does nothing
                self.act()
            return True
        if event.type() in (QEvent.Type.FocusIn, QEvent.Type.FocusOut):
            self.setProperty("focus", event.type() == QEvent.Type.FocusIn)
            self.style().unpolish(self)
            self.style().polish(self)
        elif event.type() == QEvent.Type.Resize:
            later(self, 0, self.changed)
        return False


# ---- the window --------------------------------------------------------------------------


class Window(QWidget):
    """The conversation, the text field under it and a bar over it. `kortex(method, *args)`
    calls kortex over D-Bus; `kwin(script)` runs a script in the window manager."""

    def __init__(self, kortex, kwin):
        super().__init__()
        self.kortex, self.kwin = kortex, kwin
        self.setObjectName("window")
        self.setWindowTitle("kortex")
        self.talk, self.blocks, self.said, self.placing = {}, [], None, 0.0
        self.docked, self.size_kept = self.remembered()
        self.asks = self.news = False  # what waits at the end while the user reads further up
        self.coloring = False  # a palette change of the window's own making
        self.follows = True  # the view stays at the conversation's end as it grows
        self.resize(self.size_kept)
        self.setMinimumSize(360, 320)
        page = QVBoxLayout(self)
        page.setContentsMargins(0, 0, 0, 0)
        page.setSpacing(0)
        page.addWidget(self.make_header())
        page.addWidget(self.make_log(), 1)
        self.field = Field()
        self.field.sent.connect(self.say)
        self.field.stopped.connect(lambda: self.kortex("Stop"))
        below = QHBoxLayout()
        below.setContentsMargins(16, 6, 16, 14)
        below.addWidget(self.field)
        self.field.setMaximumWidth(COLUMN)
        self.rest = QWidget()  # a yes that covers later steps is in force: said while it is
        row = QHBoxLayout(self.rest)
        row.setContentsMargins(16, 4, 16, 0)
        row.addWidget(words("The rest of this task is allowed.", "warning"), 1)
        back = QPushButton("Ask me again")
        back.clicked.connect(lambda: self.press("ask-again"))
        row.addWidget(back)
        page.addWidget(self.rest)
        page.addLayout(below)
        for keys, does in (("Ctrl+N", self.new), ("Ctrl+W", self.close), ("Ctrl+Shift+D", self.toggle_dock),
                           ("Ctrl+H", self.show_recent), ("Esc", self.stop)):
            QShortcut(QKeySequence(keys), self, activated=does)
        self.end = QTimer(self, singleShot=True, interval=KEEP * 1000)
        self.end.timeout.connect(QApplication.quit)
        self.show_talk({"title": "", "agent": "", "blocks": [], "live": None, "examples": [], "sending": False,
                        "handover": None, "recent": None, "session": "", "loading": False, "rest": False})

    # -- its parts

    def make_header(self):
        header = QFrame()
        header.setObjectName("header")
        row = QHBoxLayout(header)
        row.setContentsMargins(16, 7, 8, 7)
        row.setSpacing(2)
        text = QVBoxLayout()
        text.setSpacing(0)
        self.title, self.detail = Elided("title"), Elided("detail")
        small = self.detail.font()
        small.setPointSizeF(LOOK.size * 0.88)
        self.detail.setFont(small)
        text.addWidget(self.title)
        text.addWidget(self.detail)
        row.addLayout(text, 1)
        self.new_button = icon_button("list-add", "New conversation (Ctrl+N)", self.new)
        self.recent_button = icon_button("view-history", "Your conversations (Ctrl+H)", self.show_recent)
        self.dock_button = icon_button("view-right-new", "Dock to the right edge (Ctrl+Shift+D)", self.toggle_dock, True)
        self.more_button = icon_button("application-menu", "More", self.show_more)
        for button in (self.new_button, self.recent_button, self.dock_button, self.more_button):
            row.addWidget(button)
        self.recent_menu = QMenu(self)
        self.recent_menu.setMinimumWidth(MENU)  # as wide before its list is here as with it
        return header

    def make_log(self):
        self.log = QScrollArea()
        self.log.setObjectName("log")
        self.log.setFrameShape(QFrame.Shape.NoFrame)
        self.log.setWidgetResizable(True)
        self.log.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.log.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        inside = QWidget()
        inside.setObjectName("column")
        middle = QHBoxLayout(inside)
        middle.setContentsMargins(16, 18, 16, 10)
        column = QWidget()
        column.setMaximumWidth(COLUMN)
        middle.addWidget(column)  # centred where the window is wider than it
        self.column = QVBoxLayout(column)
        self.column.setContentsMargins(0, 0, 0, 0)
        self.column.setSpacing(14)
        self.live = Live()
        self.live.hide()
        self.column.addWidget(self.live)
        self.column.addStretch(1)
        self.log.setWidget(inside)
        bar = self.log.verticalScrollBar()
        bar.rangeChanged.connect(lambda _low, high: (
            middle.setContentsMargins(16, 18, 16 - (BAR if high else 0), 10), self.follows and bar.setValue(high)))
        bar.valueChanged.connect(self.scrolled)
        self.down = QPushButton("New below", self.log)
        self.down.setIcon(QIcon.fromTheme("go-down"))
        self.down.clicked.connect(self.to_end)
        self.down.hide()
        return self.log

    # -- what kortex says

    def failed(self, method, args, error):
        """kortex did not take a call: what was typed comes back to the field."""
        log(f"{method}: {error}")
        if method == "Say":  # before what was typed since
            self.field.edit.setPlainText("\n".join(filter(None, (args[0], self.field.edit.toPlainText()))))
            self.field.edit.moveCursor(QTextCursor.MoveOperation.End)
        self.show_talk(dict(self.talk, sending=False, live=None, examples=[], blocks=[
            b for b in self.talk["blocks"] if b.get("text") != LOST] + [
            {"kind": "note", "text": LOST, "tone": "error", "actions": []}]))

    def show_talk(self, talk):
        """Draw the conversation: a block that only grew is changed in place, the first
        that is another one and all after it are drawn anew."""
        moved = talk["session"] != self.talk.get("session") and self.talk.get("session")
        listed = talk["recent"] != self.talk.get("recent")
        self.talk = talk
        self.title.setText(talk["title"] or "New conversation")
        self.detail.setText(talk["agent"])
        wanted = list(talk["blocks"])
        if talk["examples"]:
            wanted.insert(0, {"kind": "examples", "examples": talk["examples"]})
        elif talk["loading"]:
            wanted = [{"kind": "note", "text": "Loading the conversation…", "tone": "info", "actions": []}]
        for i, data in enumerate(wanted):
            if i < len(self.blocks):
                block = self.blocks[i]
                if block.data["kind"] == data["kind"] and block.update(data):
                    continue
                self.drop(i)
            make = {"examples": Examples, **KINDS}[data["kind"]]
            block = make(data, self.press)
            self.column.insertWidget(len(self.blocks), block)
            self.blocks.append(block)
            if isinstance(block, Card):  # Tab from the text field comes to its answers first
                before = self.field.button
                for button in block.findChildren(QPushButton):
                    self.setTabOrder(before, button)
                    before = button
        self.drop(len(wanted))
        live = talk["live"]
        self.live.setVisible(bool(live))
        if live:
            self.live.show_line(live)
        self.field.busy(bool(live and live["stop"]), talk["sending"])
        asks = next((b["kind"] for b in wanted if b["kind"] in ("ask", "question")), "")
        self.field.edit.setPlaceholderText(
            "Type your answer" if asks == "question" else "Or say what to do instead" if asks == "ask"
            else "Ask, or say what to do" if not talk["blocks"] else "Reply")
        self.field.edit.viewport().update()  # Qt repaints the cursor's place alone
        self.rest.setVisible(talk["rest"])
        if listed and self.recent_menu.isVisible():  # not with each word: it would lose what is picked in it
            self.fill_recent()
        self.new_button.setEnabled(not talk["sending"])
        self.recent_button.setEnabled(not talk["sending"])
        if moved:
            self.to_end()
        self.asks = asks in ("ask", "question")
        self.news = not self.follows and bool(self.blocks)
        self.offer_end()

    def drop(self, start):
        # What goes hands the keyboard to the text field, before Qt does to the next
        # button: that may be a card's Allow, and a key typed on would press it.
        has = self.focusWidget()
        if has and any(b.isAncestorOf(has) for b in self.blocks[start:]):
            self.field.setFocus()
        for block in self.blocks[start:]:
            self.column.removeWidget(block)
            block.hide()
            block.deleteLater()
        del self.blocks[start:]

    def scrolled(self, value):
        self.follows = value >= self.log.verticalScrollBar().maximum() - 40
        self.news = self.news and not self.follows
        self.offer_end()

    def offer_end(self):
        """The button that leads to the end, while the user reads further up and something
        came since or waits for an answer there."""
        self.down.setText("Answer needed below" if self.asks else "New below")
        size = self.down.sizeHint()
        self.down.setGeometry((self.log.width() - size.width()) // 2, self.log.height() - size.height() - 8,
                              size.width(), size.height())
        self.down.setVisible(not self.follows and (self.asks or self.news))

    def to_end(self):
        self.follows = True
        bar = self.log.verticalScrollBar()
        bar.setValue(bar.maximum())

    # -- what the user does

    def say(self, text):
        self.to_end()
        self.kortex("Say", text)

    def press(self, match_id):
        self.field.setFocus()  # never on the next card
        self.kortex("Press", match_id, "")

    def new(self):
        if self.new_button.isEnabled():
            self.kortex("New")
        self.field.setFocus()

    def show_recent(self):
        if not self.recent_button.isEnabled():
            return
        self.kortex("Recent")
        self.fill_recent()
        self.pop(self.recent_menu, self.recent_button)

    def fill_recent(self):
        """The conversations in the menu: the ones known, and again once kortex has them."""
        menu = self.recent_menu
        menu.clear()
        found = self.talk["recent"]
        if not found:
            menu.addAction("Loading…" if found is None else "No conversations yet").setEnabled(False)
            return
        for s in found:
            title = self.fontMetrics().elidedText(" ".join(s["title"].split()), Qt.TextElideMode.ElideRight, MENU - 120).replace("&", "&&")
            action = menu.addAction(f"{title}\t{'working' if s['working'] else ago(s['at'])}")
            if s["id"] == self.talk["session"]:
                bold = action.font()
                bold.setBold(True)
                action.setFont(bold)
            action.triggered.connect(lambda _=False, i=s["id"]: self.press("session\x1f" + i))

    def show_more(self):
        menu = QMenu(self)
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        menu.setToolTipsVisible(True)
        menu.addAction("Edit the agent's instructions…",
                       lambda: self.kortex("Press", "hint", "instructions"))
        menu.addAction("Open in a terminal", lambda: self.kortex("Press", "steps", ""))
        if self.talk["handover"] is not None:
            menu.addSeparator()
            offer = menu.addAction("Offer “Allow the rest of this task”", lambda: self.kortex("Press", "handover", ""))
            offer.setCheckable(True)
            offer.setChecked(self.talk["handover"])
            offer.setToolTip("One yes then covers the later steps of a request, but never deleting, running as root, "
                             "installing or changing a service")
        self.pop(menu, self.more_button)

    @staticmethod
    def pop(menu, button):
        """A menu under its button, its right edge at the button's."""
        at = button.mapToGlobal(button.rect().bottomRight())
        at.setX(at.x() - max(menu.sizeHint().width(), menu.minimumWidth()))
        menu.popup(at)

    def toggle_dock(self):
        self.docked = not self.docked
        self.dock_button.setChecked(self.docked)
        self.place(True)
        self.keep()
        self.field.setFocus()

    # -- how it stands

    def remembered(self):
        """(docked, size) as the window was left."""
        try:
            kept = json.loads(state_file().read_text())
            return bool(kept["docked"]), QSize(int(kept["width"]), int(kept["height"]))
        except (OSError, ValueError, LookupError, TypeError):
            return False, SIZE

    def keep(self):
        try:
            state_file().parent.mkdir(parents=True, exist_ok=True)
            state_file().write_text(json.dumps({"docked": self.docked, "width": self.size_kept.width(),
                                                "height": self.size_kept.height()}))
        except OSError as e:
            log(f"the window's size is not kept: {e}")

    def place(self, moves):
        """Bring the window to the front and, where it `moves`, to its place."""
        self.placing = time.monotonic()
        self.kwin(PLACE % {"pid": os.getpid(), "place": str(moves).lower(), "docked": str(self.docked).lower(),
                           "width": self.size_kept.width(), "height": self.size_kept.height()})

    def come(self, token):
        """kortex's Show: open, or to the front, with the keyboard in the text field."""
        self.end.stop()
        opens = not self.isVisible()
        if token:
            os.environ["XDG_ACTIVATION_TOKEN"] = token  # Qt hands it to the window manager
        self.show()
        if opens:
            self.color_bar()
        self.raise_()
        self.activateWindow()
        self.field.setFocus()
        if opens:
            self.to_end()
            self.place(True)
        else:
            QTimer.singleShot(150, lambda: self.isActiveWindow() or self.place(False))
        self.stand()

    def stand(self):
        """Tell kortex how the window stands, when that changed: whether the user sees the
        conversation decides whether a notification tells of it."""
        handle = self.windowHandle()
        if not self.isVisible():
            said = "closed"
        elif self.isMinimized() or handle and not handle.isExposed():
            said = "hidden"
        else:
            said = "front" if self.isActiveWindow() or self.docked else "open"
        if said != self.said:
            self.said = said
            self.kortex("Window", said)

    def again(self):
        """A new kortex runs, or is to be started: it knows nothing of the window."""
        self.said = None
        if self.isVisible():
            self.stand()

    def closeEvent(self, event):
        event.ignore()
        self.keep()
        self.hide()
        self.stand()
        self.end.start()

    def typed(self, watched, event):
        """What is typed goes to the text field, wherever a click or Tab left the keyboard:
        a sentence begun on a card's button would press it with its first space. True when
        the key was dealt with; Space and Enter keep pressing the button that has them."""
        edit = self.field.edit
        if watched is edit or not isinstance(watched, QWidget) or watched.window() is not self:
            return False
        button = isinstance(watched, QAbstractButton)
        enter = event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
        if button and enter:
            watched.click()
            return True
        if button and event.key() == Qt.Key.Key_Space:
            return False
        held = event.modifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier
                                    | Qt.KeyboardModifier.MetaModifier)
        if not enter and not event.matches(QKeySequence.StandardKey.Paste) and (held or not event.text().isprintable()
                                                                                or not event.text()):
            return False
        edit.setFocus()
        QApplication.sendEvent(edit, event)
        return True

    def stop(self):
        if self.field.working:
            self.kortex("Stop")

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() in (QEvent.Type.ActivationChange, QEvent.Type.WindowStateChange) and self.talk:
            QTimer.singleShot(0, self.stand)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not self.docked and time.monotonic() - self.placing > 1 and not self.isMaximized():
            self.size_kept = self.size()

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.KeyPress:
            return self.typed(watched, event)
        if watched is self.log and event.type() == QEvent.Type.Resize:
            self.offer_end()
        elif watched is self.windowHandle() and event.type() in (QEvent.Type.MouseButtonPress,
                                                                 QEvent.Type.MouseButtonDblClick):
            for block in self.blocks:  # here, since a disabled button keeps a press to itself
                if isinstance(block, Card):
                    block.pressed_early()
        elif watched is self.windowHandle() and event.type() == QEvent.Type.Expose:
            QTimer.singleShot(0, self.stand)
        return False

    def color_bar(self):
        """Hand KWin the title bar's colours, through Plasma's Qt plugin: it looks for them
        as a window opens and when the palette changes. Only for a moment, since it reads
        the program's own colours from there as well while they are set, and would miss the
        desktop's next change."""
        app = QApplication.instance()
        app.setProperty(BAR_COLORS, LOOK.title_bar())
        self.coloring = True
        QApplication.sendEvent(app, QEvent(QEvent.Type.ApplicationPaletteChange))
        self.coloring = False
        later(self, 500, lambda: app.setProperty(BAR_COLORS, None))

    def dress(self):
        """The desktop's colours or font changed: everything is drawn again with them."""
        global LOOK
        LOOK = Look()
        if self.isVisible():
            self.color_bar()
        self.setStyleSheet(LOOK.sheet())
        self.drop(0)
        self.show_talk(self.talk)


def ago(ms):
    minutes = int((time.time() - ms / 1000) // 60)
    if minutes < 1:
        return "now"
    if minutes < 60:
        return f"{minutes} min"
    return f"{minutes // 60} h" if minutes < 48 * 60 else f"{minutes // (24 * 60)} days"


class Examples(Block):
    def draw(self):
        self.box.setSpacing(10)
        self.box.addSpacing(8)
        title = words("What should I look at?", "asked")
        self.box.addWidget(title)
        self.box.addWidget(words("Ask about this computer, or have something done. Nothing changes without your yes.",
                                 "muted"))
        for example in self.data["examples"]:
            chip = QPushButton(example[:1].upper() + example[1:])
            chip.setObjectName("chip")
            chip.setAutoDefault(True)
            chip.setFocusPolicy(Qt.FocusPolicy.TabFocus)
            chip.clicked.connect(lambda _=False, e=example: self.pressed("ask\x1f" + e))
            self.box.addWidget(chip, 0, Qt.AlignmentFlag.AlignLeft)


# ---- D-Bus -------------------------------------------------------------------------------


def main():
    global LOOK
    DBusGMainLoop(set_as_default=True)
    bus = dbus.SessionBus()
    try:
        name = dbus.service.BusName(WINDOW, bus, do_not_queue=True)
    except dbus.exceptions.NameExistsException:
        log("runs already")
        return 0
    os.environ.pop("XDG_ACTIVATION_TOKEN", None)  # each Show brings its own
    app = QApplication(sys.argv[:1])
    app.setApplicationName("kortex")
    app.setDesktopFileName(WINDOW)  # its name and icon in the taskbar
    app.setWindowIcon(QIcon.fromTheme("kortex"))
    app.setQuitOnLastWindowClosed(False)
    LOOK = Look()

    def kortex(method, *args):
        bus.call_async(SERVICE, "/runner", SERVICE, method, "s" * len(args), args, lambda *_: None,
                       lambda e: window.failed(method, args, e), timeout=20)

    def kwin(script):
        """Run a script in KWin, the only one that may place a window or raise it."""
        path = state_file().with_name("window.js")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(script)
            scripting = dbus.Interface(bus.get_object("org.kde.KWin", "/Scripting"), "org.kde.kwin.Scripting")
            scripting.unloadScript("kortex-window")
            number = scripting.loadScript(str(path), "kortex-window", signature="ss")
            bus.get_object("org.kde.KWin", f"/Scripting/Script{int(number)}").run(dbus_interface="org.kde.kwin.Script")
        except (OSError, dbus.DBusException) as e:  # no KWin: the window stays where it opened
            log(f"not placed: {e}")
            return
        QTimer.singleShot(3000, lambda: bus.call_async("org.kde.KWin", "/Scripting", "org.kde.kwin.Scripting",
                                                       "unloadScript", "s", ("kortex-window",), None, None))

    window = Window(kortex, kwin)
    window.setStyleSheet(LOOK.sheet())
    window.dock_button.setChecked(window.docked)
    window.create()
    app.installEventFilter(window)  # its window's exposure, and what is typed

    class Service(dbus.service.Object):
        @dbus.service.method(WINDOW, in_signature="s")
        def Show(self, token):
            window.come(str(token))

    Service(name, "/window")
    bus.add_signal_receiver(lambda talk: window.show_talk(json.loads(str(talk))), signal_name="Conversation",
                            dbus_interface=SERVICE, bus_name=SERVICE, path="/runner")

    def owner(new):
        # a new kortex is told of the window; one that went while it worked is started again
        if new:
            window.again()
        elif window.talk["live"]:
            QTimer.singleShot(1000, window.again)

    bus.watch_name_owner(SERVICE, owner)

    class Changes(QWidget):
        """Hears the desktop change its colours or its font."""

        def eventFilter(self, watched, event):
            if watched is app and not window.coloring and event.type() in (QEvent.Type.ApplicationPaletteChange,
                                                   QEvent.Type.ApplicationFontChange):
                again.start()
            return False

    again = QTimer(singleShot=True, interval=100)
    again.timeout.connect(window.dress)
    changes = Changes()
    app.installEventFilter(changes)
    # PyQt ends the program on an error in a slot: it is logged, and the window stays.
    sys.excepthook = lambda kind, error, _trace: log(f"{kind.__name__}: {error}")
    signal.signal(signal.SIGTERM, lambda *_: app.quit())
    beat = QTimer(interval=1000)  # lets Python see a signal
    beat.timeout.connect(lambda: None)
    beat.start()
    window.end.start()  # started without a Show, it ends as a closed one does
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
