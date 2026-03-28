# /// script
# requires-python = ">=3.11"
# dependencies = [
#     "PyQt6",
#     "PyQt6-WebEngine",
#     "python-vlc",
#     "pytz",
#     "yt-dlp",
# ]
# ///

import sys
import os
import json
import threading
from datetime import datetime
from urllib.parse import urlparse
import pytz
import yt_dlp
import vlc
from PyQt6.QtWidgets import (QApplication, QMainWindow, QWidget, QGridLayout,
                            QVBoxLayout, QHBoxLayout, QLabel, QFrame, QMenu,
                            QPushButton, QDialog, QLineEdit, QComboBox,
                            QMessageBox, QInputDialog, QStackedLayout, QLayout)
from PyQt6.QtCore import Qt, QTimer, pyqtSignal, QSize, QPoint
from PyQt6.QtGui import QAction, QColor, QPalette
from PyQt6.QtWebEngineWidgets import QWebEngineView
from PyQt6.QtWebEngineCore import QWebEngineSettings, QWebEngineProfile, QWebEnginePage

# --- Configuration Management ---
CONFIG_FILE = os.path.expanduser("~/.multiviewer_config.json")

def load_config():
    default_config = {
        "layout": "2x2",
        "feeds": [{"id": i, "title": "", "url": "", "muted": True} for i in range(16)],
        "clocks": [
            {"label": "UTC", "timezone": "UTC", "color": "#000000"},
            {"label": "SAN FRANCISCO", "timezone": "America/Los_Angeles", "color": "#000000"},
            {"label": "WASHINGTON D.C.", "timezone": "America/New_York", "color": "#000000"}
        ]
    }
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, 'r') as f:
                saved = json.load(f)
                # Merge with default to ensure all keys exist
                for k, v in default_config.items():
                    if k not in saved:
                        saved[k] = v
                # Ensure feed list always has 16 entries
                while len(saved["feeds"]) < 16:
                    i = len(saved["feeds"])
                    saved["feeds"].append({"id": i, "title": "", "url": "", "muted": True})
                return saved
        except (OSError, json.JSONDecodeError, ValueError):
            pass
    return default_config

def save_config(config):
    try:
        with open(CONFIG_FILE, 'w') as f:
            json.dump(config, f, indent=4)
    except OSError as e:
        QMessageBox.warning(None, "Save Error", f"Could not save configuration:\n{e}")

def is_youtube_url(url):
    try:
        host = urlparse(url).netloc.lower().lstrip("www.")
        return host in ("youtube.com", "m.youtube.com", "youtu.be")
    except ValueError:
        return False


class ClickableLabel(QLabel):
    rightClicked = pyqtSignal(QPoint)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.RightButton:
            self.rightClicked.emit(event.pos())
        super().mousePressEvent(event)

# --- Aspect Ratio Layout ---
class AspectRatioLayout(QLayout):
    def __init__(self, parent=None, ratio=16/9.0):
        super().__init__(parent)
        self.item = None
        self.ratio = ratio

    def addItem(self, item):
        self.item = item

    def count(self):
        return 1 if self.item else 0

    def itemAt(self, index):
        if index == 0:
            return self.item
        return None

    def takeAt(self, index):
        if index == 0:
            item = self.item
            self.item = None
            return item
        return None

    def setGeometry(self, rect):
        super().setGeometry(rect)
        if not self.item:
            return

        w = rect.width()
        h = rect.height()

        if w <= 0 or h <= 0:
            return

        if h * self.ratio > w:
            new_w = w
            new_h = int(w / self.ratio)
        else:
            new_h = h
            new_w = int(h * self.ratio)

        x = rect.x() + (w - new_w) // 2
        y = rect.y() + (h - new_h) // 2

        self.item.widget().setGeometry(x, y, new_w, new_h)

    def sizeHint(self):
        return QSize(160, 90)

    def minimumSize(self):
        return QSize(16, 9)

# --- Video Feed Widget ---
class VideoFeed(QFrame):
    clicked = pyqtSignal(int)
    _stream_ready = pyqtSignal(str)   # emitted from yt-dlp thread with resolved stream URL
    _stream_error = pyqtSignal(str)   # emitted from yt-dlp thread on failure

    def __init__(self, feed_data, parent=None):
        super().__init__(parent)
        self.feed_data = feed_data
        self.id = feed_data["id"]
        self.vlc_attached = False
        self.active_backend = 'none'  # 'vlc' or 'web'

        self.main_layout = QVBoxLayout(self)
        self.main_layout.setContentsMargins(0, 0, 0, 0)
        self.main_layout.setSpacing(4)

        # --- Aspect Ratio Container ---
        self.ar_container = QWidget()
        self.ar_layout = AspectRatioLayout(self.ar_container)

        self.video_container = QFrame()
        self.video_container.setObjectName("video_container")

        self.ar_layout.addWidget(self.video_container)
        self.main_layout.addWidget(self.ar_container, 1)

        # Stacked layout for VLC vs Web backends
        self.stack_layout = QStackedLayout(self.video_container)
        self.stack_layout.setContentsMargins(2, 2, 2, 2)

        # --- Backend 1: VLC ---
        self.vlc_frame = QFrame()
        self.vlc_frame.setAutoFillBackground(True)
        pal = self.vlc_frame.palette()
        pal.setColor(self.vlc_frame.backgroundRole(), QColor("black"))
        self.vlc_frame.setPalette(pal)
        self.vlc_frame.setAttribute(Qt.WidgetAttribute.WA_NativeWindow, True)

        self.stack_layout.addWidget(self.vlc_frame)

        # VLC Instance
        self.instance = vlc.Instance("--no-xlib", "--quiet")
        self.player = self.instance.media_player_new()

        # --- Backend 2: WebEngine ---
        self.web_view = QWebEngineView()
        self.web_view.setStyleSheet("background-color: black;")

        profile = QWebEngineProfile.defaultProfile()
        storage_path = os.path.expanduser("~/.multiviewer_web_cache")
        if profile.persistentStoragePath() != storage_path:
            os.makedirs(storage_path, exist_ok=True)
            profile.setPersistentStoragePath(storage_path)
            profile.setCachePath(storage_path)
            profile.setHttpUserAgent(
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/121.0.0.0 Safari/537.36"
            )
            profile.setPersistentCookiesPolicy(
                QWebEngineProfile.PersistentCookiesPolicy.ForcePersistentCookies
            )

        settings = self.web_view.page().settings()
        settings.setAttribute(QWebEngineSettings.WebAttribute.PlaybackRequiresUserGesture, False)
        settings.setAttribute(QWebEngineSettings.WebAttribute.PluginsEnabled, True)
        settings.setAttribute(QWebEngineSettings.WebAttribute.JavascriptCanOpenWindows, False)
        settings.setAttribute(QWebEngineSettings.WebAttribute.LocalStorageEnabled, True)

        self.stack_layout.addWidget(self.web_view)
        self.stack_layout.setCurrentWidget(self.vlc_frame)

        # --- Title Label ---
        label_layout = QHBoxLayout()
        label_layout.setContentsMargins(4, 0, 4, 4)

        display_title = self.feed_data.get("title") or self.feed_data.get("url") or f"FEED {self.id + 1}"

        self.title_label = ClickableLabel(display_title)
        self.title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.title_label.setStyleSheet(
            "color: white; font-family: Menlo, monospace; font-size: 24px; font-weight: bold;"
        )
        self.title_label.setCursor(Qt.CursorShape.PointingHandCursor)
        self.title_label.rightClicked.connect(self.show_context_menu)

        label_layout.addWidget(self.title_label, 1)
        self.main_layout.addLayout(label_layout)

        self.update_styles()

        # Cross-thread signals for yt-dlp URL resolution
        self._stream_ready.connect(self._on_stream_ready)
        self._stream_error.connect(self._on_stream_error)

        # Debounced timer so VLC rescales after resize events settle
        self._vlc_fit_timer = QTimer(self)
        self._vlc_fit_timer.setSingleShot(True)
        self._vlc_fit_timer.timeout.connect(self._fit_vlc)

        QTimer.singleShot(200, self.attach_vlc)
        QTimer.singleShot(500, self.play_media)

    def attach_vlc(self):
        if not self.vlc_attached:
            try:
                win_id = int(self.vlc_frame.winId())

                if sys.platform == "darwin":
                    self.player.set_nsobject(win_id)
                elif sys.platform == "win32":
                    self.player.set_hwnd(win_id)
                else:
                    self.player.set_xwindow(win_id)

                self.vlc_attached = True
            except Exception as e:
                QMessageBox.warning(
                    self,
                    "VLC Error",
                    f"Could not attach VLC to feed {self.id + 1}:\n{e}"
                )

    def play_media(self):
        url = self.feed_data.get("url", "")
        if not url:
            self._stop_all()
            return

        if is_youtube_url(url):
            self.play_youtube(url)
        else:
            self.play_vlc(url)

    def _stop_all(self):
        self.player.stop()
        self.web_view.stop()
        self.web_view.setHtml("<html><body style='background:black;'></body></html>")
        self.active_backend = 'none'

    def play_youtube(self, url):
        # Show black VLC frame while yt-dlp resolves the stream URL in the background
        self.player.stop()
        self.active_backend = 'vlc'
        self.stack_layout.setCurrentWidget(self.vlc_frame)

        def extract():
            ydl_opts = {
                'format': 'best[protocol=m3u8_native]/best[protocol=https]/best',
                'quiet': True,
                'no_warnings': True,
            }
            try:
                with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                    info = ydl.extract_info(url, download=False)
                stream_url = info.get('url') or info.get('manifest_url', '')
                if stream_url:
                    self._stream_ready.emit(stream_url)
                else:
                    self._stream_error.emit("yt-dlp returned no playable URL.")
            except Exception as e:
                self._stream_error.emit(str(e))

        threading.Thread(target=extract, daemon=True).start()

    def _on_stream_ready(self, stream_url):
        self.play_vlc(stream_url)

    def _on_stream_error(self, message):
        QMessageBox.warning(self, "YouTube Error", f"Could not load stream:\n{message}")

    def play_vlc(self, url):
        self.web_view.stop()
        self.web_view.setHtml("")
        self.active_backend = 'vlc'
        self.stack_layout.setCurrentWidget(self.vlc_frame)

        media = self.instance.media_new(url)
        media.add_option(":network-caching=1000")
        media.add_option(":clock-jitter=0")
        media.add_option(":clock-synchro=0")

        self.player.set_media(media)
        self.player.play()
        self.set_mute(self.feed_data.get("muted", True))

        # VLC won't auto-fit until told to; defer until it has started rendering
        QTimer.singleShot(300, self._fit_vlc)

    def _fit_vlc(self):
        if self.active_backend == 'vlc' and self.vlc_attached:
            self.player.video_set_scale(0)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # Debounce: only call _fit_vlc once the resize has settled (50 ms)
        if self.active_backend == 'vlc' and self.vlc_attached:
            self._vlc_fit_timer.start(50)

    def set_mute(self, muted):
        self.feed_data["muted"] = muted
        self.update_styles()

        if self.active_backend == 'vlc':
            self.player.audio_set_mute(muted)
        elif self.active_backend == 'web':
            command = "mute" if muted else "unMute"
            script = f"""
            (function() {{
                var iframe = document.querySelector('iframe');
                if (iframe) {{
                    iframe.contentWindow.postMessage(JSON.stringify({{
                        'event': 'command',
                        'func': '{command}',
                        'args': ''
                    }}), '*');
                }}
            }})();
            """
            self.web_view.page().runJavaScript(script)

    def update_styles(self):
        muted = self.feed_data.get("muted", True)

        if muted:
            self.video_container.setStyleSheet(
                "QFrame#video_container { border: 2px solid #ffffff; }"
            )
        else:
            self.video_container.setStyleSheet(
                "QFrame#video_container { border: 2px solid #00ff00; }"
            )

        display_title = (
            self.feed_data.get("title")
            or self.feed_data.get("url")
            or f"FEED {self.id + 1}"
        )
        self.title_label.setText(display_title)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.id)
        super().mousePressEvent(event)

    def show_context_menu(self, pos):
        menu = QMenu(self)
        action_text = "Edit Feed Settings" if self.feed_data.get("url") else "Add Feed"
        edit_action = QAction(action_text, self)
        edit_action.triggered.connect(self.edit_feed_dialog)
        menu.addAction(edit_action)
        menu.exec(self.title_label.mapToGlobal(pos))

    def edit_feed_dialog(self):
        dialog = QDialog(self)
        dialog.setWindowTitle(f"Edit Feed {self.id + 1}")
        dialog.setFixedWidth(400)
        layout = QVBoxLayout(dialog)

        layout.addWidget(QLabel("Title:"))
        title_edit = QLineEdit(self.feed_data.get("title", ""))
        layout.addWidget(title_edit)

        layout.addWidget(QLabel("Stream URL:"))
        url_edit = QLineEdit(self.feed_data.get("url", ""))
        layout.addWidget(url_edit)

        btn_layout = QHBoxLayout()
        save_btn = QPushButton("Save")
        cancel_btn = QPushButton("Cancel")
        btn_layout.addWidget(save_btn)
        btn_layout.addWidget(cancel_btn)
        layout.addLayout(btn_layout)

        save_btn.clicked.connect(dialog.accept)
        cancel_btn.clicked.connect(dialog.reject)

        if dialog.exec():
            new_url = url_edit.text().strip()

            # Validate URL scheme if provided
            if new_url:
                try:
                    parsed = urlparse(new_url)
                    if parsed.scheme not in ("rtsp", "rtmp", "http", "https", "udp", "rtp", ""):
                        QMessageBox.warning(
                            self,
                            "Invalid URL",
                            f"Unsupported URL scheme '{parsed.scheme}'.\n"
                            "Use rtsp://, rtmp://, http://, https://, udp://, or rtp://"
                        )
                        return
                except ValueError as e:
                    QMessageBox.warning(self, "Invalid URL", f"Could not parse URL:\n{e}")
                    return

            old_url = self.feed_data.get("url", "")
            self.feed_data["title"] = title_edit.text().strip()
            self.feed_data["url"] = new_url

            self.update_styles()

            if self.window():
                self.window().save_current_state()

            if new_url != old_url:
                self.play_media()

    def cleanup(self):
        if self.player:
            self.player.stop()
            self.player.release()
        if self.instance:
            self.instance.release()
        self.web_view.stop()
        self.web_view.setHtml("")
        self.web_view.page().deleteLater()
        self.web_view.deleteLater()
        self.instance = None
        self.vlc_attached = False

    def closeEvent(self, event):
        self.cleanup()
        super().closeEvent(event)

# --- Main Application ---
class MultiviewerApp(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Broadcast Multiviewer")
        self.setStyleSheet("QMainWindow { background-color: black; }")

        self.config = load_config()
        self.feeds = {}  # id -> widget

        central_widget = QWidget()
        central_widget.setStyleSheet("background-color: black;")
        self.setCentralWidget(central_widget)
        self.main_layout = QVBoxLayout(central_widget)
        self.main_layout.setContentsMargins(0, 0, 0, 0)
        self.main_layout.setSpacing(0)

        # Top Bar
        self.top_bar = QFrame()
        self.top_bar.setFixedHeight(60)
        self.top_bar.setStyleSheet("background-color: #111; border-bottom: none;")
        top_layout = QHBoxLayout(self.top_bar)
        top_layout.setContentsMargins(20, 0, 20, 0)

        title = QLabel("MERLIN")
        title.setStyleSheet(
            "color: white; font-weight: bold; font-size: 32px; font-family: Menlo, monospace;"
        )
        top_layout.addWidget(title)

        top_layout.addStretch()

        self.clock_container = QHBoxLayout()
        self.clock_container.setSpacing(60)
        top_layout.addLayout(self.clock_container)

        top_layout.addStretch()

        settings_btn = QPushButton("⚙")
        settings_btn.setStyleSheet(
            "color: white; background: transparent; font-size: 24px; border: none; font-family: Menlo, monospace;"
        )
        settings_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        settings_btn.clicked.connect(self.open_settings)
        top_layout.addWidget(settings_btn)

        self.main_layout.addWidget(self.top_bar)

        # Grid Area
        self.grid_frame = QFrame()
        self.grid_layout = QGridLayout(self.grid_frame)
        self.grid_layout.setContentsMargins(2, 2, 2, 2)
        self.grid_layout.setSpacing(2)
        self.main_layout.addWidget(self.grid_frame, 1)

        self.setup_grid()
        self.setup_clocks()

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.update_clocks)
        self.timer.start(1000)

    def setup_grid(self):
        self.setUpdatesEnabled(False)

        while self.grid_layout.count():
            item = self.grid_layout.takeAt(0)
            widget = item.widget()
            if widget:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()

        self.feeds = {}

        layout_type = self.config.get("layout", "2x2")
        feed_list = self.config.get("feeds", [])

        if layout_type == "3x3":
            rows, cols = 3, 3
        elif layout_type == "4x4":
            rows, cols = 4, 4
        else:
            rows, cols = 2, 2

        for r in range(self.grid_layout.rowCount()):
            self.grid_layout.setRowStretch(r, 0)
        for c in range(self.grid_layout.columnCount()):
            self.grid_layout.setColumnStretch(c, 0)

        if layout_type == "1+5":
            for r in range(5):
                self.grid_layout.setRowStretch(r, 1)
            for c in range(3):
                self.grid_layout.setColumnStretch(c, 1)

            self.add_feed_to_grid(feed_list[0], 0, 0, 5, 2)

            for i in range(1, 6):
                if i < len(feed_list):
                    self.add_feed_to_grid(feed_list[i], i - 1, 2, 1, 1)
        else:
            for r in range(rows):
                self.grid_layout.setRowStretch(r, 1)
            for c in range(cols):
                self.grid_layout.setColumnStretch(c, 1)

            count = 0
            for r in range(rows):
                for c in range(cols):
                    if count < len(feed_list):
                        self.add_feed_to_grid(feed_list[count], r, c)
                        count += 1

        self.grid_layout.update()
        self.setUpdatesEnabled(True)
        self.grid_layout.activate()

    def add_feed_to_grid(self, feed_data, r, c, r_span=1, c_span=1):
        feed = VideoFeed(feed_data)
        feed.clicked.connect(self.handle_mute_toggle)
        self.feeds[feed.id] = feed
        self.grid_layout.addWidget(feed, r, c, r_span, c_span)

    def setup_clocks(self):
        while self.clock_container.count():
            item = self.clock_container.takeAt(0)
            widget = item.widget()
            if widget:
                widget.deleteLater()

        for clock_conf in self.config.get("clocks", []):
            container = QWidget()
            layout = QVBoxLayout(container)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(0)

            time_lbl = QLabel()
            time_lbl.setProperty("timezone", clock_conf["timezone"])
            time_lbl.setProperty("role", "time")
            time_lbl.setStyleSheet(
                "color: #ff0000; font-family: 'Menlo', monospace; font-weight: bold; font-size: 32px;"
            )
            time_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            layout.addWidget(time_lbl)

            city_lbl = QLabel(clock_conf["label"])
            city_lbl.setStyleSheet(
                "color: white; font-family: 'Menlo', monospace; font-weight: bold; font-size: 14px;"
            )
            city_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            layout.addWidget(city_lbl)

            self.clock_container.addWidget(container)

        self.update_clocks()

    def update_clocks(self):
        for i in range(self.clock_container.count()):
            item = self.clock_container.itemAt(i)
            if not item:
                continue

            container = item.widget()
            if not container:
                continue

            layout = container.layout()
            if not layout:
                continue

            time_lbl = layout.itemAt(0).widget()
            if not time_lbl:
                continue

            tz_name = time_lbl.property("timezone")
            try:
                tz = pytz.timezone(tz_name)
                t = datetime.now(tz)
                time_lbl.setText(t.strftime("%H:%M:%S"))
            except pytz.exceptions.UnknownTimeZoneError:
                time_lbl.setText("ERR")

    def handle_mute_toggle(self, clicked_id):
        for fid, widget in self.feeds.items():
            if fid == clicked_id:
                is_muted = widget.feed_data.get("muted", True)
                widget.set_mute(not is_muted)
            else:
                widget.set_mute(True)
        self.save_current_state()

    def save_current_state(self):
        save_config(self.config)

    def open_settings(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("Global Settings")
        dialog.setFixedWidth(400)
        layout = QVBoxLayout(dialog)

        # Layout selector
        layout.addWidget(QLabel("Layout Mode:"))
        layout_combo = QComboBox()
        layout_combo.addItems(["2x2", "3x3", "4x4", "1+5"])
        layout_combo.setCurrentText(self.config.get("layout", "2x2"))
        layout.addWidget(layout_combo)

        # Clock management
        layout.addWidget(QLabel("Manage Clocks (edit ~/.multiviewer_config.json for colors)"))
        clock_layout = QHBoxLayout()
        add_clock_btn = QPushButton("Add Clock")

        def add_clock():
            tz, ok = QInputDialog.getText(
                dialog, "Add Clock", "Timezone (e.g. UTC, America/New_York):"
            )
            if not (ok and tz):
                return

            # Validate timezone before accepting
            try:
                pytz.timezone(tz)
            except pytz.exceptions.UnknownTimeZoneError:
                QMessageBox.warning(
                    dialog,
                    "Invalid Timezone",
                    f"'{tz}' is not a recognised timezone.\n"
                    "Use a tz database name, e.g. UTC, America/New_York, Europe/London."
                )
                return

            lbl, ok2 = QInputDialog.getText(dialog, "Add Clock", "Label (e.g. NY, LON):")
            if ok2:
                self.config["clocks"].append({"label": lbl.strip(), "timezone": tz.strip(), "color": "#ffffff"})
                save_config(self.config)
                self.setup_clocks()

        clear_clocks_btn = QPushButton("Clear Clocks")

        def clear_clocks():
            self.config["clocks"] = []
            save_config(self.config)
            self.setup_clocks()

        add_clock_btn.clicked.connect(add_clock)
        clear_clocks_btn.clicked.connect(clear_clocks)

        clock_layout.addWidget(add_clock_btn)
        clock_layout.addWidget(clear_clocks_btn)
        layout.addLayout(clock_layout)

        # Reset defaults
        reset_btn = QPushButton("Reset Titles & Clocks")
        reset_btn.setStyleSheet("color: red; background: transparent; font-family: Menlo, monospace;")

        def reset_defaults():
            for feed in self.config["feeds"]:
                feed["title"] = ""
                if feed["id"] in self.feeds:
                    self.feeds[feed["id"]].update_styles()

            self.config["clocks"] = [
                {"label": "UTC", "timezone": "UTC", "color": "#000000"},
                {"label": "SAN FRANCISCO", "timezone": "America/Los_Angeles", "color": "#000000"},
                {"label": "WASHINGTON D.C.", "timezone": "America/New_York", "color": "#000000"}
            ]

            save_config(self.config)
            self.setup_clocks()
            QMessageBox.information(
                dialog, "Reset Complete", "Feed titles and clocks have been reset to defaults."
            )

        reset_btn.clicked.connect(reset_defaults)
        layout.addWidget(reset_btn)

        save_btn = QPushButton("Apply Layout Change")

        def apply():
            new_layout = layout_combo.currentText()
            if new_layout != self.config.get("layout"):
                self.config["layout"] = new_layout
                save_config(self.config)
                self.setup_grid()
            dialog.accept()

        save_btn.clicked.connect(apply)
        layout.addWidget(save_btn)

        dialog.exec()


if __name__ == "__main__":
    app = QApplication(sys.argv)
    window = MultiviewerApp()
    window.showMaximized()
    sys.exit(app.exec())
