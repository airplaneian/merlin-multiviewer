# /// script
# requires-python = ">=3.11"
# dependencies = [
#     "PyQt6>=6.10",
#     "yt-dlp[default]",
# ]
# ///

import concurrent.futures
import copy
import errno
import json
import math
import os
import socket
import struct
import sys
import threading
import time
import urllib.error
import urllib.request
import zlib
from datetime import datetime
from urllib.parse import urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones

import yt_dlp
from PyQt6 import sip
from PyQt6.QtCore import QByteArray, QMimeData, QObject, QPoint, QRect, Qt, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import (QAction, QActionGroup, QColor, QDrag, QFont, QKeySequence, QPainter, QPalette,
                         QPixmap, QShortcut)
from PyQt6.QtMultimedia import (QAudioBufferOutput, QAudioFormat, QAudioOutput, QMediaMetaData, QMediaPlayer,
                                QPlaybackOptions)
from PyQt6.QtMultimediaWidgets import QVideoWidget
from PyQt6.QtWidgets import (QAbstractItemView, QApplication, QButtonGroup, QColorDialog, QComboBox, QCompleter,
                             QDialog, QDialogButtonBox, QFormLayout, QFrame, QGridLayout, QHBoxLayout, QHeaderView,
                             QInputDialog, QLabel, QLineEdit, QMainWindow, QMenu, QMessageBox, QPushButton,
                             QSlider, QStackedWidget, QTableWidget, QTableWidgetItem, QTabWidget, QToolButton,
                             QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

APP_NAME = "MERLIN"
CONFIG_FILE = os.path.expanduser("~/.multiviewer_config.json")
MAX_FEEDS = 16
MAX_STREAM_HEIGHT = 1080
MONO = "Menlo"

GREEN = "#30d158"
AMBER = "#ffd60a"
RED = "#ff453a"
DEFAULT_CLOCK_COLOR = RED


def _grid(n):
    return (n, n, [(r, c, 1, 1) for r in range(n) for c in range(n)])


# name -> (rows, cols, [(row, col, row_span, col_span), ...]); cell index == feed slot
LAYOUTS = {
    "1x1": (1, 1, [(0, 0, 1, 1)]),
    "2x2": _grid(2),
    "3x3": _grid(3),
    "4x4": _grid(4),
    "1+5": (3, 3, [(0, 0, 2, 2), (0, 2, 1, 1), (1, 2, 1, 1), (2, 0, 1, 1), (2, 1, 1, 1), (2, 2, 1, 1)]),
    "1+7": (4, 4, [(0, 0, 3, 3), (0, 3, 1, 1), (1, 3, 1, 1), (2, 3, 1, 1),
                   (3, 0, 1, 1), (3, 1, 1, 1), (3, 2, 1, 1), (3, 3, 1, 1)]),
}

DEFAULT_CLOCKS = [
    {"label": "UTC", "timezone": "UTC", "color": DEFAULT_CLOCK_COLOR},
    {"label": "SAN FRANCISCO", "timezone": "America/Los_Angeles", "color": DEFAULT_CLOCK_COLOR},
    {"label": "WASHINGTON D.C.", "timezone": "America/New_York", "color": DEFAULT_CLOCK_COLOR},
]


# --- Configuration ---

def empty_feed():
    return {"title": "", "url": ""}


def load_config():
    """Returns (config, warning). Migrates the v1 format written by the original VLC version."""
    cfg = {
        "layout": "2x2",
        "feeds": [],
        "audio_slot": None,
        "volume": 0.8,
        "clocks": copy.deepcopy(DEFAULT_CLOCKS),
        "presets": {},
        "hdhomerun_hosts": [],
        "window": "",
    }
    saved, warning = {}, None
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE) as f:
                saved = json.load(f)
        except (OSError, ValueError) as e:
            backup = CONFIG_FILE + ".bak"
            try:
                os.replace(CONFIG_FILE, backup)
                warning = f"Your settings file couldn't be read ({e}).\nIt was moved to {backup} and defaults are in use."
            except OSError:
                warning = f"Your settings file couldn't be read ({e}). Defaults are in use."
            saved = {}
    if not isinstance(saved, dict):
        saved = {}

    for key in cfg:
        if key in saved and key != "feeds":
            cfg[key] = saved[key]

    for i, f in enumerate(saved.get("feeds", [])[:MAX_FEEDS]):
        cfg["feeds"].append({"title": str(f.get("title", "")), "url": str(f.get("url", ""))})
        if "audio_slot" not in saved and f.get("muted") is False:
            cfg["audio_slot"] = i
    while len(cfg["feeds"]) < MAX_FEEDS:
        cfg["feeds"].append(empty_feed())

    if cfg["layout"] not in LAYOUTS:
        cfg["layout"] = "2x2"
    for clock in cfg["clocks"]:
        # v1 stored black for every clock but always drew red
        if clock.get("color", "#000000").lower() == "#000000":
            clock["color"] = DEFAULT_CLOCK_COLOR
    return cfg, warning


def save_config(cfg):
    tmp = CONFIG_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(cfg, f, indent=2)
    os.replace(tmp, CONFIG_FILE)


# --- Stream URLs ---

DIRECT_SCHEMES = {"rtsp", "rtsps", "rtmp", "rtmps", "udp", "rtp", "srt", "file"}
ALLOWED_SCHEMES = DIRECT_SCHEMES | {"http", "https"}
LOW_LATENCY_SCHEMES = {"rtsp", "rtsps", "udp", "rtp", "srt"}
MEDIA_EXTS = (".m3u8", ".m3u", ".ts", ".mts", ".mp4", ".m4v", ".mov", ".mkv", ".webm", ".flv", ".mpd",
              ".mp3", ".aac", ".m4a")


def is_hdhomerun_url(url):
    try:
        p = urlparse(url)
        return p.scheme == "http" and p.port == 5004 and p.path.startswith("/auto/")
    except ValueError:
        return False


def needs_resolver(url):
    """Web pages (YouTube, Twitch, ...) go through yt-dlp; direct media URLs are played as-is."""
    p = urlparse(url)
    if p.scheme not in ("http", "https") or is_hdhomerun_url(url):
        return False
    return not p.path.lower().endswith(MEDIA_EXTS)


def validate_url(url):
    """Returns an error message, or None if the URL is acceptable (empty is acceptable)."""
    if not url:
        return None
    try:
        p = urlparse(url)
    except ValueError as e:
        return f"Couldn't parse URL: {e}"
    if p.scheme not in ALLOWED_SCHEMES:
        return ("URL must start with one of: " + ", ".join(f"{s}://" for s in sorted(ALLOWED_SCHEMES))
                + "\n\nFor YouTube or Twitch, paste the full page link.")
    if p.scheme != "file" and not p.netloc:
        return "URL is missing a host name."
    return None


class _QuietLogger:
    def debug(self, msg):
        pass

    def info(self, msg):
        pass

    def warning(self, msg):
        pass

    def error(self, msg):
        pass


class ResolveError(Exception):
    pass


def resolve_stream(url):
    """Turns a web page URL into something QMediaPlayer can open. Returns (media_url, is_hls_master)."""
    opts = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "logger": _QuietLogger(),
        "socket_timeout": 15,
        # HLS first: its master playlist carries audio and video together (YouTube has no muxed HD formats)
        "format": (f"bv*[protocol^=m3u8][height<={MAX_STREAM_HEIGHT}]+ba[protocol^=m3u8]/bv*[protocol^=m3u8]+ba[protocol^=m3u8]"
                   f"/b[height<={MAX_STREAM_HEIGHT}]/b/bv*+ba"),
    }
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
    except yt_dlp.utils.DownloadError as e:
        if isinstance(e.exc_info[1], yt_dlp.utils.UnsupportedError):
            return url, False
        msg = str(e).removeprefix("ERROR: ")
        if msg.startswith("[") and ": " in msg:
            msg = msg.split(": ", 1)[1]
        raise ResolveError(msg[:160]) from e

    if info.get("_type") == "playlist":
        entries = [e for e in info.get("entries") or [] if e]
        if not entries:
            raise ResolveError("Playlist is empty")
        info = entries[0]

    split = info.get("requested_formats")
    if split:
        # The HLS master playlist carries every rendition, so FFmpeg can play audio and video together.
        master = split[0].get("manifest_url")
        if master and str(split[0].get("protocol", "")).startswith("m3u8"):
            return master, True
        raise ResolveError("This source only offers separate audio and video files")
    if not info.get("url"):
        raise ResolveError("No playable stream found")
    return info["url"], False


# --- Background work ---

class _Dispatcher(QObject):
    done = pyqtSignal(object, object)

    def __init__(self):
        super().__init__()
        self.done.connect(lambda callback, result: callback(result))


_dispatcher = None


def run_async(fn, callback):
    """Runs fn() on a worker thread; callback((value, error)) runs on the GUI thread."""
    def work():
        try:
            result = (fn(), None)
        except Exception as e:  # handed to the callback, which decides how to report it
            result = (None, e)
        try:
            _dispatcher.done.emit(callback, result)
        except RuntimeError:
            pass  # app is shutting down and the dispatcher is gone
    threading.Thread(target=work, daemon=True).start()


# --- HDHomeRun ---

HDHR_DISCOVER_PORT = 65001
HDHR_TYPE_TUNER = 1


def _http_json(url, timeout):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.load(r)


def _hdhr_udp_discover(wait=1.0):
    """Broadcasts the SiliconDust discovery packet. Returns base URLs of tuners that answer."""
    payload = struct.pack(">BBI", 0x01, 4, 0xFFFFFFFF) + struct.pack(">BBI", 0x02, 4, 0xFFFFFFFF)
    pkt = struct.pack(">HH", 0x0002, len(payload)) + payload
    pkt += struct.pack("<I", zlib.crc32(pkt))
    found = []
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        s.settimeout(0.2)
        s.sendto(pkt, ("255.255.255.255", HDHR_DISCOVER_PORT))
        end = time.monotonic() + wait
        while time.monotonic() < end:
            try:
                data, (ip, _) = s.recvfrom(2048)
            except TimeoutError:
                continue
            tags, i = {}, 4
            length = struct.unpack(">H", data[2:4])[0] if len(data) >= 4 else 0
            while i + 2 <= min(len(data), 4 + length):
                tag, n = data[i], data[i + 1]
                i += 2
                if n & 0x80:
                    n = (n & 0x7F) | (data[i] << 7)
                    i += 1
                tags[tag] = data[i:i + n]
                i += n
            if tags.get(0x01) != struct.pack(">I", HDHR_TYPE_TUNER):
                continue
            candidates = []
            if len(tags.get(0x02, b"")) == 4:
                # mDNS name survives DHCP address changes
                candidates.append(f"http://hdhr-{tags[0x02].hex()}.local")
            candidates.append(tags[0x2A].decode(errors="ignore") if 0x2A in tags else f"http://{ip}")
            if candidates not in found:
                found.append(candidates)
    return found


def hdhr_discover(extra_hosts):
    """Returns a list of discover.json dicts, one per tuner."""
    candidate_lists = []
    try:
        candidate_lists = _hdhr_udp_discover()
    except OSError:
        pass
    candidate_lists += [[h if "://" in h else f"http://{h}"] for h in extra_hosts]
    candidate_lists.append(["http://hdhomerun.local"])

    def probe(bases):
        for base in bases:
            try:
                d = _http_json(base.rstrip("/") + "/discover.json", 3)
            except (OSError, ValueError):
                continue
            if isinstance(d, dict) and d.get("DeviceID") and d.get("LineupURL"):
                return d
        return None

    devices = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        for d in pool.map(probe, candidate_lists):
            if d and d["DeviceID"] not in devices:
                devices[d["DeviceID"]] = d
    return list(devices.values())


LAN_BLOCKED_HINT = ("If macOS asked whether MERLIN may find devices on your local network, allow it. "
                    "You can change this in System Settings › Privacy & Security › Local Network.")


def _is_lan_blocked(err):
    """macOS reports a denied Local Network permission as 'No route to host'."""
    err = getattr(err, "reason", err)
    return isinstance(err, OSError) and err.errno == errno.EHOSTUNREACH


HDHR_ERRORS = {"805": "ALL TUNERS IN USE", "806": "TUNER LOCKED", "807": "NO SIGNAL", "811": "COPY-PROTECTED"}


def hdhr_error_reason(url):
    """After a failed HDHomeRun stream, asks the tuner why (it explains in a response header)."""
    try:
        with urllib.request.urlopen(url, timeout=5):
            return None  # the channel is available now; closing frees the tuner again
    except urllib.error.HTTPError as e:
        header = e.headers.get("X-HDHomeRun-Error", "")
        code = header.split(" ", 1)[0]
        return HDHR_ERRORS.get(code, f"TUNER: {header.split(' ', 1)[-1].upper()}" if header else None)
    except OSError as e:
        return "LOCAL NETWORK BLOCKED" if _is_lan_blocked(e) else None


def hdhr_lineup(device):
    lineup = _http_json(device["LineupURL"], 8)
    if not isinstance(lineup, list):
        raise ValueError("Unexpected lineup format")

    def key(ch):
        try:
            return tuple(int(p) for p in str(ch.get("GuideNumber", "0")).split("."))
        except ValueError:
            return (9999,)
    return sorted((c for c in lineup if c.get("URL")), key=key)


# --- Widgets ---

class AudioMeter(QWidget):
    """Stereo peak meter, -60..0 dBFS."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.pending = [0.0, 0.0]
        self.shown = [0.0, 0.0]
        self.setFixedWidth(10)

    def push(self, left, right):
        self.pending[0] = max(self.pending[0], left)
        self.pending[1] = max(self.pending[1], right)

    def reset(self):
        self.pending = [0.0, 0.0]
        self.shown = [0.0, 0.0]
        self.update()

    def step(self):
        changed = False
        for i in range(2):
            value = max(self.pending[i], self.shown[i] * 0.82)
            if value < 0.001:
                value = 0.0
            if value != self.shown[i]:
                self.shown[i] = value
                changed = True
            self.pending[i] = 0.0
        if changed and self.isVisible():
            self.update()

    @staticmethod
    def _frac(level):
        if level <= 0:
            return 0.0
        return max(0.0, min(1.0, (20 * math.log10(level) + 60) / 60))

    def paintEvent(self, event):
        p = QPainter(self)
        h, w = self.height(), self.width()
        p.fillRect(self.rect(), QColor("#0d0d0d"))
        bar_w = max(1, (w - 3) // 2)
        for i, level in enumerate(self.shown):
            x = 1 + i * (bar_w + 1)
            top = h - int(self._frac(level) * h)
            # green below -18 dBFS, amber to -6, red above
            for lo, hi, color in ((0.0, 0.7, GREEN), (0.7, 0.9, AMBER), (0.9, 1.0, RED)):
                seg_top = max(top, h - int(hi * h))
                seg_bottom = h - int(lo * h)
                if seg_top < seg_bottom:
                    p.fillRect(x, seg_top, bar_w, seg_bottom - seg_top, QColor(color))
        p.end()


EMPTY, IDLE, RESOLVING, CONNECTING, LIVE, RETRY = "empty", "idle", "resolving", "connecting", "live", "retry"


def friendly_error(err, text, url):
    t = text.lower()
    if is_hdhomerun_url(url) and ("5xx" in t or "503" in t):
        return "TUNER UNAVAILABLE"
    if "404" in t or "not found" in t:
        return "NOT FOUND"
    if "401" in t or "403" in t:
        return "ACCESS DENIED"
    if "refused" in t:
        return "CONNECTION REFUSED"
    if "no route to host" in t:
        return "LOCAL NETWORK BLOCKED"
    if err == QMediaPlayer.Error.FormatError:
        return "UNSUPPORTED FORMAT"
    if err == QMediaPlayer.Error.NetworkError:
        return "NETWORK ERROR"
    return "CAN'T CONNECT"


class FeedTile(QFrame):
    clicked = pyqtSignal(object)
    double_clicked = pyqtSignal(object)
    swap_requested = pyqtSignal(int, int)
    menu_requested = pyqtSignal(object, QPoint)
    MIME = "application/x-merlin-slot"

    def __init__(self, slot, feed, parent=None):
        super().__init__(parent)
        self.slot = slot
        self.feed = feed
        self.active = False
        self.audible = False
        self.drop_target = False
        self.state = EMPTY
        self.message = ""
        self.format_error = ""
        self.gen = 0
        self.retries = 0
        self.retry_at = 0.0
        self.deadline = 0.0
        self.last_frame = 0.0
        self.first_audio = 0.0
        self.last_audio = 0.0
        self.got_frame = False
        self.is_master = False
        self.picked_track = False
        self._press_pos = None
        self.setAcceptDrops(True)

        self.video = QVideoWidget()
        self.video.setAspectRatioMode(Qt.AspectRatioMode.KeepAspectRatio)
        self.card = QLabel()
        self.card.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.card.setWordWrap(True)
        self.stack = QStackedWidget()
        self.stack.addWidget(self.video)
        self.stack.addWidget(self.card)
        self.stack.setCurrentWidget(self.card)
        self.meter = AudioMeter()

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        body.addWidget(self.stack, 1)
        body.addWidget(self.meter)

        self.title_lbl = QLabel()
        self.title_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.umd = QWidget()
        umd_layout = QHBoxLayout(self.umd)
        umd_layout.setContentsMargins(6, 0, 6, 0)
        umd_layout.addWidget(self.title_lbl)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(2, 2, 2, 2)
        outer.setSpacing(0)
        outer.addLayout(body, 1)
        outer.addWidget(self.umd)

        self.player = QMediaPlayer(self)
        self.audio_out = QAudioOutput(self)
        self.audio_out.setMuted(True)
        self.player.setAudioOutput(self.audio_out)
        self.player.setVideoOutput(self.video)
        fmt = QAudioFormat()
        fmt.setSampleRate(48000)
        fmt.setChannelCount(2)
        fmt.setSampleFormat(QAudioFormat.SampleFormat.Float)
        self.buffer_out = QAudioBufferOutput(fmt, self)
        self.player.setAudioBufferOutput(self.buffer_out)

        self.buffer_out.audioBufferReceived.connect(self._on_audio)
        self.video.videoSink().videoFrameChanged.connect(self._on_frame)
        self.player.errorOccurred.connect(self._on_error)
        self.player.mediaStatusChanged.connect(self._on_media_status)
        self.player.tracksChanged.connect(self._on_tracks)

        self._apply_fonts()
        self._refresh()

    # --- public API ---

    def set_slot(self, slot):
        self.slot = slot
        self._elide_title()

    def set_active(self, active):
        if active == self.active:
            return
        self.active = active
        self.reload()

    def set_feed(self, feed):
        self.feed = feed
        self.reload()

    def set_audible(self, audible):
        self.audible = audible
        self.audio_out.setMuted(not audible)
        self._refresh()

    def set_volume(self, volume):
        self.audio_out.setVolume(volume)

    def reload(self):
        self.gen += 1
        self.retries = 0
        self.state = IDLE  # so signals emitted while stopping aren't treated as failures
        self._stop_player()
        if self.active and self.feed["url"]:
            self._start()
        else:
            self._set_state(EMPTY if not self.feed["url"] else IDLE)

    def shutdown(self):
        self.gen += 1
        self.state = IDLE
        self._stop_player()

    def tick(self, now):
        """Called once a second: connection timeouts, stall detection, retry countdown."""
        if self.state in (RESOLVING, CONNECTING):
            if (self.state == CONNECTING and not self.got_frame and self.first_audio
                    and now - self.first_audio > 4 and now - self.last_audio < 2):
                self._set_state(LIVE)  # audio-only source
            elif now > self.deadline:
                self._fail("UNSUPPORTED FORMAT" if self.format_error else "TIMED OUT", self.format_error)
        elif self.state == LIVE:
            last = max(self.last_frame, self.last_audio)
            if now - last > 10:
                self._fail("SIGNAL LOST")
        elif self.state == RETRY:
            if now >= self.retry_at:
                self._start()
            else:
                self._refresh()

    # --- playback ---

    def _start(self):
        self.gen += 1
        url = self.feed["url"]
        gen = self.gen
        self.got_frame = False
        self.first_audio = self.last_audio = self.last_frame = 0.0
        self.format_error = ""
        self.meter.reset()
        if needs_resolver(url):
            self.deadline = time.monotonic() + 45
            self._set_state(RESOLVING)
            run_async(lambda: resolve_stream(url), lambda result: self._on_resolved(gen, result))
        else:
            self._open(url, False)

    def _on_resolved(self, gen, result):
        if gen != self.gen or self.state != RESOLVING:
            return
        value, err = result
        if err is not None:
            if isinstance(err, ResolveError):
                self._fail(str(err).split(". ")[0].rstrip(".").upper()[:60], str(err))
            else:
                self._fail("CAN'T LOAD PAGE", f"{type(err).__name__}: {err}")
            return
        self._open(*value)

    def _open(self, src, is_master):
        self.is_master = is_master
        self.picked_track = False
        opts = QPlaybackOptions()
        opts.setNetworkTimeout(10000)
        if is_hdhomerun_url(src):
            # A small probe starts low-bitrate ATSC 3.0 channels in seconds instead of ~15s; FFmpeg
            # still picks up the HEVC parameters from the stream once playback starts.
            opts.setProbeSize(1_500_000)
        if urlparse(src).scheme in LOW_LATENCY_SCHEMES:
            opts.setPlaybackIntent(QPlaybackOptions.PlaybackIntent.LowLatencyStreaming)
        self.player.setPlaybackOptions(opts)
        self.player.setSource(QUrl(src))
        self.player.play()
        self.deadline = time.monotonic() + 25
        self._set_state(CONNECTING)

    def _stop_player(self):
        self.player.stop()
        self.player.setSource(QUrl())  # closes the connection, which frees HDHomeRun tuners

    def _fail(self, message, detail=""):
        self.retries += 1
        delay = min(30, 2 ** min(self.retries, 5))
        self.retry_at = time.monotonic() + delay
        self.message = message
        self.setToolTip(detail or message)
        self._set_state(RETRY)
        gen = self.gen
        # Defer: tearing down the player inside its own signal handler isn't safe
        QTimer.singleShot(0, lambda: self._stop_player() if self.gen == gen else None)

    def _on_frame(self, frame):
        if not frame.isValid():
            return
        self.last_frame = time.monotonic()
        if not self.got_frame:
            self.got_frame = True
            self.retries = 0
            self.setToolTip("")
            self._set_state(LIVE)

    def _on_audio(self, buf):
        now = time.monotonic()
        if not self.first_audio:
            self.first_audio = now
        self.last_audio = now
        fmt = buf.format()
        channels = fmt.channelCount()
        if channels <= 0 or fmt.sampleFormat() != QAudioFormat.SampleFormat.Float or buf.byteCount() == 0:
            return
        ptr = buf.constData()
        ptr.setsize(buf.byteCount())
        samples = memoryview(ptr).cast("B").cast("f")
        stride = channels * 4  # every 4th frame is plenty for a meter
        left = samples[0::stride]
        right = samples[1::stride] if channels > 1 else left
        self.meter.push(max(max(left), -min(left)), max(max(right), -min(right)))

    def _on_error(self, err, text):
        if self.state not in (CONNECTING, LIVE):
            return
        if err == QMediaPlayer.Error.FormatError and self.player.hasVideo():
            # Typically an undecodable audio track (ATSC 3.0 AC-4); the video keeps playing.
            # If the video can't be decoded either, the connect deadline reports it.
            self.format_error = text
            self.setToolTip(f"No audio: {text}")
            return
        self._fail(friendly_error(err, text, self.feed["url"]), text)
        url, gen = self.feed["url"], self.gen
        if is_hdhomerun_url(url):
            run_async(lambda: hdhr_error_reason(url), lambda result: self._on_hdhr_reason(gen, result))

    def _on_hdhr_reason(self, gen, result):
        reason, _ = result
        if reason and gen == self.gen and self.state == RETRY:
            self.message = reason
            if reason == "LOCAL NETWORK BLOCKED":
                self.setToolTip(LAN_BLOCKED_HINT)
            self._refresh()

    def _on_media_status(self, status):
        if status == QMediaPlayer.MediaStatus.EndOfMedia and self.state in (CONNECTING, LIVE):
            self._fail("STREAM ENDED")

    def _on_tracks(self):
        if not self.is_master or self.picked_track:
            return
        heights = []
        for t in self.player.videoTracks():
            res = t.value(QMediaMetaData.Key.Resolution)
            heights.append(res.height() if res is not None else 0)
        if not any(heights):
            return
        self.picked_track = True
        fitting = [i for i, h in enumerate(heights) if h <= MAX_STREAM_HEIGHT]
        best = max(fitting, key=lambda i: heights[i]) if fitting else min(range(len(heights)), key=lambda i: heights[i])
        if best != self.player.activeVideoTrack():
            self.player.setActiveVideoTrack(best)

    # --- presentation ---

    def _set_state(self, state):
        self.state = state
        self._refresh()

    def _refresh(self):
        state = self.state
        if state == LIVE and self.got_frame:
            self.stack.setCurrentWidget(self.video)
        else:
            self.stack.setCurrentWidget(self.card)
            if state == EMPTY:
                card, color = "NO SOURCE\nright-click to add a feed", "#555"
            elif state == RESOLVING:
                card, color = "LOADING PAGE…", "#999"
            elif state == CONNECTING:
                card, color = "CONNECTING…", "#999"
            elif state == LIVE:
                card, color = "AUDIO ONLY", "#999"
            elif state == RETRY:
                secs = max(0, math.ceil(self.retry_at - time.monotonic()))
                card, color = f"{self.message}\nretrying in {secs}s", RED
            else:
                card, color = "", "#555"
            self.card.setText(card)
            self.card.setStyleSheet(f"color: {color}; background: black;")
        self._elide_title()

        if self.drop_target:
            border = "#ffffff"
        elif self.audible:
            border = GREEN
        elif state == RETRY:
            border = "#5a1a17"
        else:
            border = "#262626"
        self.setStyleSheet(
            f"FeedTile {{ background: black; border: 2px solid {border}; }}"
        )

    def _elide_title(self):
        title = self.feed["title"] or self.feed["url"] or f"FEED {self.slot + 1}"
        fm = self.title_lbl.fontMetrics()
        self.title_lbl.setText(fm.elidedText(title, Qt.TextElideMode.ElideRight, max(20, self.title_lbl.width())))

    def _apply_fonts(self):
        size = max(10, min(20, int(self.height() * 0.045)))
        bold = QFont(MONO, size, QFont.Weight.Bold)
        self.title_lbl.setFont(bold)
        self.title_lbl.setStyleSheet("color: white; background: transparent; border: none;")
        self.card.setFont(QFont(MONO, max(10, size - 1), QFont.Weight.Bold))
        self.umd.setFixedHeight(int(size * 2))
        self.meter.setFixedWidth(max(6, min(14, self.width() // 70)))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._apply_fonts()
        self._elide_title()

    # --- mouse / drag and drop ---

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._press_pos = event.position().toPoint()
        event.accept()

    def mouseMoveEvent(self, event):
        if self._press_pos is None or not (event.buttons() & Qt.MouseButton.LeftButton):
            return
        if (event.position().toPoint() - self._press_pos).manhattanLength() < QApplication.startDragDistance():
            return
        self._press_pos = None
        mime = QMimeData()
        mime.setData(self.MIME, QByteArray(str(self.slot).encode()))
        drag = QDrag(self)
        drag.setMimeData(mime)
        text = self.feed["title"] or self.feed["url"] or f"FEED {self.slot + 1}"
        pm = QPixmap(260, 36)
        pm.fill(QColor("#222"))
        p = QPainter(pm)
        p.setPen(QColor("white"))
        p.setFont(QFont(MONO, 12, QFont.Weight.Bold))
        p.drawText(QRect(10, 0, 240, 36), Qt.AlignmentFlag.AlignVCenter,
                   p.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, 240))
        p.end()
        drag.setPixmap(pm)
        drag.exec(Qt.DropAction.MoveAction)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._press_pos is not None:
            self._press_pos = None
            self.clicked.emit(self)
        event.accept()

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._press_pos = None
            self.double_clicked.emit(self)
        event.accept()

    def contextMenuEvent(self, event):
        self.menu_requested.emit(self, event.globalPos())

    def _source_slot(self, event):
        if not event.mimeData().hasFormat(self.MIME):
            return None
        try:
            return int(bytes(event.mimeData().data(self.MIME)).decode())
        except ValueError:
            return None

    def dragEnterEvent(self, event):
        src = self._source_slot(event)
        if src is not None and src != self.slot:
            event.acceptProposedAction()
            self.drop_target = True
            self._refresh()

    def dragLeaveEvent(self, event):
        self.drop_target = False
        self._refresh()

    def dropEvent(self, event):
        self.drop_target = False
        self._refresh()
        src = self._source_slot(event)
        if src is not None and src != self.slot:
            event.acceptProposedAction()
            self.swap_requested.emit(src, self.slot)


class ClockWidget(QWidget):
    def __init__(self, conf, parent=None):
        super().__init__(parent)
        try:
            self.tz = ZoneInfo(conf["timezone"])
        except (ZoneInfoNotFoundError, ValueError):
            self.tz = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.time_lbl = QLabel("--:--:--")
        self.time_lbl.setFont(QFont(MONO, 26, QFont.Weight.Bold))
        self.time_lbl.setStyleSheet(f"color: {conf.get('color', DEFAULT_CLOCK_COLOR)};")
        self.time_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        city = QLabel(conf.get("label", ""))
        city.setFont(QFont(MONO, 11, QFont.Weight.Bold))
        city.setStyleSheet("color: white;")
        city.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.time_lbl)
        layout.addWidget(city)

    def update_time(self):
        text = datetime.now(self.tz).strftime("%H:%M:%S") if self.tz else "--:--:--"
        if text != self.time_lbl.text():
            self.time_lbl.setText(text)


# --- Dialogs ---

class ChannelPicker(QDialog):
    """Lists channels from HDHomeRun tuners on the network."""

    def __init__(self, parent, cfg, multi):
        super().__init__(parent)
        self.cfg = cfg
        self.devices = []
        self.selected = []
        self.setWindowTitle("HDHomeRun Channels")
        self.resize(680, 600)

        self.device_combo = QComboBox()
        self.device_combo.currentIndexChanged.connect(self._load_lineup)
        rescan = QPushButton("Rescan")
        rescan.clicked.connect(self._discover)
        add_ip = QPushButton("Add by IP…")
        add_ip.clicked.connect(self._add_host)
        top = QHBoxLayout()
        top.addWidget(QLabel("Tuner:"))
        top.addWidget(self.device_combo, 1)
        top.addWidget(rescan)
        top.addWidget(add_ip)

        self.filter = QLineEdit()
        self.filter.setPlaceholderText("Filter by number or name")
        self.filter.textChanged.connect(self._apply_filter)

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Ch", "Name", "Video", "Audio", "Notes"])
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection if multi
                                   else QAbstractItemView.SelectionMode.SingleSelection)
        self.tree.itemDoubleClicked.connect(lambda *_: self.accept())
        self.tree.header().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)

        self.info = QLabel()
        self.info.setWordWrap(True)
        self.info.setStyleSheet("color: #999;")

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Assign")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addLayout(top)
        layout.addWidget(self.filter)
        layout.addWidget(self.tree, 1)
        if multi:
            hint = QLabel("Select several channels (⇧/⌘-click) to fill this tile and the ones after it.")
            hint.setStyleSheet("color: #999;")
            layout.addWidget(hint)
        layout.addWidget(self.info)
        layout.addWidget(buttons)
        self._discover()

    def _discover(self):
        self.info.setText("Searching the network for HDHomeRun tuners…")
        hosts = list(self.cfg.get("hdhomerun_hosts", []))
        run_async(lambda: hdhr_discover(hosts), self._on_devices)

    def _on_devices(self, result):
        if sip.isdeleted(self):
            return
        devices, err = result
        self.devices = devices or []
        self.device_combo.blockSignals(True)
        self.device_combo.clear()
        for d in self.devices:
            self.device_combo.addItem(f"{d.get('FriendlyName', 'HDHomeRun')} ({d['DeviceID']})")
        self.device_combo.blockSignals(False)
        if self.devices:
            self._load_lineup(0)
        else:
            self.tree.clear()
            self.info.setText(f"No HDHomeRun tuners found{f' ({err})' if err else ''}. "
                              "Check it's on the same network, or use “Add by IP…”.\n\n" + LAN_BLOCKED_HINT)

    def _add_host(self):
        host, ok = QInputDialog.getText(self, "Add HDHomeRun", "IP address or host name:")
        host = host.strip()
        if ok and host:
            hosts = self.cfg.setdefault("hdhomerun_hosts", [])
            if host not in hosts:
                hosts.append(host)
            self._discover()

    def _load_lineup(self, index):
        if not 0 <= index < len(self.devices):
            return
        device = self.devices[index]
        self.tree.clear()
        self.info.setText("Loading channel lineup…")
        run_async(lambda: hdhr_lineup(device), lambda result: self._on_lineup(device, result))

    def _on_lineup(self, device, result):
        if sip.isdeleted(self):
            return
        channels, err = result
        if err is not None:
            self.info.setText(f"Couldn't load the lineup: {err}"
                              + ("\n\n" + LAN_BLOCKED_HINT if _is_lan_blocked(err) else ""))
            return
        self.tree.clear()
        dim = QColor("#666")
        for ch in channels:
            notes = []
            if ch.get("HD"):
                notes.append("HD")
            if ch.get("DRM"):
                notes.append("copy-protected")
            elif ch.get("AudioCodec") == "AC4":
                notes.append("ATSC 3.0 — video only")
            item = QTreeWidgetItem([str(ch.get("GuideNumber", "")), ch.get("GuideName", ""),
                                    ch.get("VideoCodec", ""), ch.get("AudioCodec", ""), ", ".join(notes)])
            item.setData(0, Qt.ItemDataRole.UserRole,
                         {"title": f"{ch.get('GuideNumber', '')} {ch.get('GuideName', '')}".strip(), "url": ch["URL"]})
            if ch.get("DRM"):
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsSelectable & ~Qt.ItemFlag.ItemIsEnabled)
                for col in range(5):
                    item.setForeground(col, dim)
            self.tree.addTopLevelItem(item)
        for col in (0, 2, 3):
            self.tree.resizeColumnToContents(col)
        tuners = device.get("TunerCount")
        self.info.setText(f"{len(channels)} channels. "
                          + (f"This tuner can play {tuners} channels at once." if tuners else ""))
        self._apply_filter(self.filter.text())

    def _apply_filter(self, text):
        text = text.strip().lower()
        for i in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(i)
            item.setHidden(bool(text) and text not in item.text(0).lower() and text not in item.text(1).lower())

    def accept(self):
        items = sorted(self.tree.selectedItems(), key=self.tree.indexOfTopLevelItem)
        self.selected = [item.data(0, Qt.ItemDataRole.UserRole) for item in items]
        if not self.selected:
            return
        super().accept()


def pick_channels(parent, cfg, multi):
    dlg = ChannelPicker(parent, cfg, multi)
    try:
        return dlg.selected if dlg.exec() else []
    finally:
        dlg.deleteLater()


class EditFeedDialog(QDialog):
    def __init__(self, parent, cfg, feed, slot):
        super().__init__(parent)
        self.cfg = cfg
        self.setWindowTitle(f"Feed {slot + 1}")
        self.setMinimumWidth(560)
        self.title_edit = QLineEdit(feed["title"])
        self.title_edit.setPlaceholderText("Optional — shown under the video")
        self.url_edit = QLineEdit(feed["url"])
        self.url_edit.setPlaceholderText("https://www.youtube.com/watch?v=…")
        hdhr = QPushButton("HDHomeRun…")
        hdhr.clicked.connect(self._pick)
        url_row = QHBoxLayout()
        url_row.addWidget(self.url_edit, 1)
        url_row.addWidget(hdhr)
        help_lbl = QLabel("Paste a YouTube, Twitch or other video page link, or a direct stream: "
                          "HLS (.m3u8), RTSP, RTMP, SRT, UDP or HTTP.")
        help_lbl.setWordWrap(True)
        help_lbl.setStyleSheet("color: #999;")
        form = QFormLayout()
        form.addRow("Title", self.title_edit)
        form.addRow("Source", url_row)
        form.addRow("", help_lbl)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(buttons)

    def _pick(self):
        chosen = pick_channels(self, self.cfg, multi=False)
        if chosen:
            self.url_edit.setText(chosen[0]["url"])
            self.title_edit.setText(chosen[0]["title"])

    def accept(self):
        err = validate_url(self.url_edit.text().strip())
        if err:
            QMessageBox.warning(self, "Invalid Source", err)
            return
        super().accept()

    def values(self):
        return self.title_edit.text().strip(), self.url_edit.text().strip()


class SettingsDialog(QDialog):
    def __init__(self, parent, cfg):
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self.resize(820, 600)
        self.timezones = sorted(available_timezones())

        tabs = QTabWidget()
        tabs.addTab(self._feeds_tab(cfg), "Feeds")
        tabs.addTab(self._clocks_tab(cfg), "Clocks")

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(tabs)
        layout.addWidget(buttons)

    def _feeds_tab(self, cfg):
        self.feeds_table = QTableWidget(MAX_FEEDS, 2)
        self.feeds_table.setHorizontalHeaderLabels(["Title", "Source URL"])
        self.feeds_table.setVerticalHeaderLabels([str(i + 1) for i in range(MAX_FEEDS)])
        self.feeds_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.feeds_table.setColumnWidth(0, 220)
        for row, feed in enumerate(cfg["feeds"]):
            self.feeds_table.setItem(row, 0, QTableWidgetItem(feed["title"]))
            self.feeds_table.setItem(row, 1, QTableWidgetItem(feed["url"]))
        w = QWidget()
        layout = QVBoxLayout(w)
        note = QLabel(f"Feeds are numbered in layout order; the {cfg['layout']} layout shows "
                      f"{len(LAYOUTS[cfg['layout']][2])} of them. Double-click a cell to edit.")
        note.setStyleSheet("color: #999;")
        layout.addWidget(note)
        layout.addWidget(self.feeds_table)
        return w

    def _clocks_tab(self, cfg):
        self.clocks_table = QTableWidget(0, 3)
        self.clocks_table.setHorizontalHeaderLabels(["Label", "Time Zone", "Color"])
        self.clocks_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.clocks_table.setColumnWidth(0, 200)
        self.clocks_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        for clock in cfg["clocks"]:
            self._add_clock_row(clock)

        buttons = QHBoxLayout()
        for text, handler in (("Add", lambda: self._add_clock_row({"label": "", "timezone": "UTC",
                                                                    "color": DEFAULT_CLOCK_COLOR})),
                              ("Remove", self._remove_clock), ("Move Up", lambda: self._move_clock(-1)),
                              ("Move Down", lambda: self._move_clock(1)), ("Reset to Defaults", self._reset_clocks)):
            b = QPushButton(text)
            b.clicked.connect(handler)
            buttons.addWidget(b)
        buttons.addStretch()
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.addWidget(self.clocks_table)
        layout.addLayout(buttons)
        return w

    def _add_clock_row(self, clock, row=None):
        t = self.clocks_table
        row = t.rowCount() if row is None else row
        t.insertRow(row)
        t.setItem(row, 0, QTableWidgetItem(clock.get("label", "")))
        tz = QComboBox()
        tz.setEditable(True)
        tz.addItems(self.timezones)
        tz.setCurrentText(clock.get("timezone", "UTC"))
        completer = QCompleter(self.timezones, tz)
        completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        completer.setFilterMode(Qt.MatchFlag.MatchContains)
        tz.setCompleter(completer)
        t.setCellWidget(row, 1, tz)
        color_btn = QPushButton()
        self._set_color(color_btn, clock.get("color", DEFAULT_CLOCK_COLOR))
        color_btn.clicked.connect(lambda: self._choose_color(color_btn))
        t.setCellWidget(row, 2, color_btn)

    def _row_values(self, row):
        t = self.clocks_table
        label = t.item(row, 0).text().strip() if t.item(row, 0) else ""
        return {"label": label, "timezone": t.cellWidget(row, 1).currentText().strip(),
                "color": t.cellWidget(row, 2).property("color")}

    @staticmethod
    def _set_color(btn, color):
        btn.setProperty("color", color)
        btn.setText(color)
        btn.setStyleSheet(f"color: {color}; font-weight: bold;")

    def _choose_color(self, btn):
        c = QColorDialog.getColor(QColor(btn.property("color")), self, "Clock Color")
        if c.isValid():
            self._set_color(btn, c.name())

    def _remove_clock(self):
        row = self.clocks_table.currentRow()
        if row >= 0:
            self.clocks_table.removeRow(row)

    def _move_clock(self, delta):
        row = self.clocks_table.currentRow()
        dest = row + delta
        if row < 0 or not 0 <= dest < self.clocks_table.rowCount():
            return
        values = self._row_values(row)
        self.clocks_table.removeRow(row)
        self._add_clock_row(values, dest)
        self.clocks_table.selectRow(dest)

    def _reset_clocks(self):
        self.clocks_table.setRowCount(0)
        for clock in DEFAULT_CLOCKS:
            self._add_clock_row(clock)

    def accept(self):
        for row in range(MAX_FEEDS):
            item = self.feeds_table.item(row, 1)
            err = validate_url(item.text().strip() if item else "")
            if err:
                QMessageBox.warning(self, "Invalid Source", f"Feed {row + 1}: {err}")
                return
        tz_set = set(self.timezones)
        for row in range(self.clocks_table.rowCount()):
            tz = self._row_values(row)["timezone"]
            if tz not in tz_set:
                QMessageBox.warning(self, "Invalid Time Zone",
                                    f"Clock {row + 1}: “{tz}” isn't a known time zone.\n"
                                    "Use a name like UTC, America/New_York or Europe/London.")
                return
        super().accept()

    def feeds(self):
        out = []
        for row in range(MAX_FEEDS):
            title, url = self.feeds_table.item(row, 0), self.feeds_table.item(row, 1)
            out.append({"title": title.text().strip() if title else "", "url": url.text().strip() if url else ""})
        return out

    def clocks(self):
        return [self._row_values(row) for row in range(self.clocks_table.rowCount())]


SHORTCUTS_HELP = """\
Click a tile — listen to it (click again to mute)
Double-click a tile — fill the window with it (again to restore)
Drag a tile onto another — swap them
Right-click a tile — edit, pick an HDHomeRun channel, reload, clear

1 – 9, 0 — listen to feed 1–10
M — mute all
↑ / ↓ — volume
Esc — restore from zoom / leave full screen
⌘1 – ⌘6 — switch layout
⌘R — reload all feeds
⌘S — save current setup as a preset
⌃⌘F — full screen
⌘, — settings"""


# --- Main window ---

class MainWindow(QMainWindow):
    def __init__(self, cfg):
        super().__init__()
        self.cfg = cfg
        self.zoomed = None
        self._save_error_shown = False
        self.setWindowTitle(APP_NAME)

        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(500)
        self._save_timer.timeout.connect(self.save)

        central = QWidget()
        central.setStyleSheet("background: black;")
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self._build_top_bar())

        self.grid_host = QWidget()
        self.grid = QGridLayout(self.grid_host)
        self.grid.setContentsMargins(4, 4, 4, 4)
        self.grid.setSpacing(4)
        root.addWidget(self.grid_host, 1)

        self.tiles = []
        for slot in range(MAX_FEEDS):
            tile = FeedTile(slot, cfg["feeds"][slot], self.grid_host)
            tile.hide()
            tile.set_volume(cfg["volume"])
            tile.clicked.connect(lambda t: self.toggle_audio(t.slot))
            tile.double_clicked.connect(self._on_double_click)
            tile.swap_requested.connect(self.swap)
            tile.menu_requested.connect(self._tile_menu)
            self.tiles.append(tile)

        self._build_menus()
        self._build_shortcuts()
        self.rebuild_clocks()
        self.apply_layout()
        self.apply_audio()

        self._tick_timer = QTimer(self)
        self._tick_timer.timeout.connect(self._tick)
        self._tick_timer.start(1000)
        self._meter_timer = QTimer(self)
        self._meter_timer.timeout.connect(lambda: [t.meter.step() for t in self.tiles if t.active])
        self._meter_timer.start(33)
        self._clock_timer = QTimer(self)
        self._clock_timer.timeout.connect(self._update_clocks)
        self._clock_timer.start(200)

    # --- construction ---

    def _build_top_bar(self):
        bar = QFrame()
        bar.setFixedHeight(84)
        bar.setStyleSheet("QFrame { background: #111; }")
        grid = QGridLayout(bar)
        grid.setContentsMargins(18, 12, 18, 6)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(2, 1)
        left, right = QHBoxLayout(), QHBoxLayout()
        left.setSpacing(16)
        right.setSpacing(16)
        layout = left

        title = QLabel(APP_NAME)
        title.setFont(QFont(MONO, 28, QFont.Weight.Bold))
        title.setStyleSheet("color: white;")
        layout.addWidget(title)

        self.layout_group = QButtonGroup(self)
        self.layout_group.setExclusive(True)
        buttons = QHBoxLayout()
        buttons.setSpacing(2)
        for name in LAYOUTS:
            b = QToolButton()
            b.setText(name)
            b.setCheckable(True)
            b.setFont(QFont(MONO, 11, QFont.Weight.Bold))
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setStyleSheet("QToolButton { color: #888; background: #1c1c1c; border: none; padding: 5px 8px; }"
                            "QToolButton:checked { color: black; background: #e5e5e5; }"
                            "QToolButton:hover:!checked { color: white; }")
            b.clicked.connect(lambda _, n=name: self.set_layout(n))
            self.layout_group.addButton(b)
            buttons.addWidget(b)
        layout.addLayout(buttons)

        left.addStretch(1)
        self.clock_row = QHBoxLayout()
        self.clock_row.setSpacing(48)
        layout = right
        layout.addStretch(1)

        vol_lbl = QLabel("VOL")
        vol_lbl.setFont(QFont(MONO, 11, QFont.Weight.Bold))
        vol_lbl.setStyleSheet("color: #888;")
        self.volume_slider = QSlider(Qt.Orientation.Horizontal)
        self.volume_slider.setRange(0, 100)
        self.volume_slider.setFixedWidth(120)
        self.volume_slider.setValue(int(self.cfg["volume"] * 100))
        self.volume_slider.valueChanged.connect(self._on_volume)
        self.volume_slider.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        layout.addWidget(vol_lbl)
        layout.addWidget(self.volume_slider)

        gear = QToolButton()
        gear.setText("⚙")
        gear.setToolTip("Settings (⌘,)")
        gear.setCursor(Qt.CursorShape.PointingHandCursor)
        gear.setStyleSheet("QToolButton { color: white; background: transparent; border: none; font-size: 24px; }")
        gear.clicked.connect(self.open_settings)
        layout.addWidget(gear)
        grid.addLayout(left, 0, 0)
        grid.addLayout(self.clock_row, 0, 1)
        grid.addLayout(right, 0, 2)
        return bar

    def _build_menus(self):
        mb = self.menuBar()

        settings = QAction("Settings…", self)
        settings.setMenuRole(QAction.MenuRole.PreferencesRole)
        settings.setShortcut(QKeySequence.StandardKey.Preferences)
        settings.triggered.connect(self.open_settings)

        # Not called "View": macOS adds its own full-screen item to a menu with that name
        view = mb.addMenu("Layout")
        view.addAction(settings)  # moved to the app menu on macOS
        self.layout_actions = QActionGroup(self)
        for i, name in enumerate(LAYOUTS):
            a = QAction(f"Layout {name}", self, checkable=True)
            a.setShortcut(QKeySequence(f"Ctrl+{i + 1}"))
            a.triggered.connect(lambda _, n=name: self.set_layout(n))
            self.layout_actions.addAction(a)
            view.addAction(a)
        view.addSeparator()
        fullscreen = QAction("Toggle Full Screen", self)
        fullscreen.setShortcut(QKeySequence.StandardKey.FullScreen)
        fullscreen.triggered.connect(self.toggle_fullscreen)
        view.addAction(fullscreen)

        feeds = mb.addMenu("Feeds")
        mute = QAction("Mute All", self)
        mute.setShortcut(QKeySequence("M"))
        mute.triggered.connect(lambda: self.set_audio(None))
        feeds.addAction(mute)
        reload_all = QAction("Reload All", self)
        reload_all.setShortcut(QKeySequence("Ctrl+R"))
        reload_all.triggered.connect(lambda: [t.reload() for t in self.tiles if t.active])
        feeds.addAction(reload_all)
        feeds.addSeparator()
        hdhr = QAction("Add HDHomeRun Channels…", self)
        hdhr.triggered.connect(self._add_hdhr_channels)
        feeds.addAction(hdhr)

        self.presets_menu = mb.addMenu("Presets")
        self._rebuild_presets_menu()

        help_menu = mb.addMenu("Help")
        keys = QAction("Controls and Shortcuts", self)
        keys.triggered.connect(lambda: QMessageBox.information(self, "Controls and Shortcuts", SHORTCUTS_HELP))
        help_menu.addAction(keys)

    def _build_shortcuts(self):
        for i, key in enumerate("1234567890"):
            QShortcut(QKeySequence(key), self, activated=lambda s=i: self.toggle_audio(s))
        QShortcut(QKeySequence(Qt.Key.Key_Escape), self, activated=self._escape)
        QShortcut(QKeySequence(Qt.Key.Key_Up), self,
                  activated=lambda: self.volume_slider.setValue(self.volume_slider.value() + 5))
        QShortcut(QKeySequence(Qt.Key.Key_Down), self,
                  activated=lambda: self.volume_slider.setValue(self.volume_slider.value() - 5))

    def _rebuild_presets_menu(self):
        m = self.presets_menu
        m.clear()
        save = QAction("Save Current as Preset…", self)
        save.setShortcut(QKeySequence("Ctrl+S"))
        save.triggered.connect(self._save_preset)
        m.addAction(save)
        presets = self.cfg["presets"]
        if presets:
            m.addSeparator()
            for name in sorted(presets, key=str.lower):
                a = QAction(name, self)
                a.triggered.connect(lambda _, n=name: self.load_preset(n))
                m.addAction(a)
            m.addSeparator()
            delete = m.addMenu("Delete Preset")
            for name in sorted(presets, key=str.lower):
                a = QAction(name, self)
                a.triggered.connect(lambda _, n=name: self._delete_preset(n))
                delete.addAction(a)

    # --- layout ---

    def visible_count(self):
        return len(LAYOUTS[self.cfg["layout"]][2])

    def apply_layout(self):
        rows, cols, cells = LAYOUTS[self.cfg["layout"]]
        while self.grid.count():
            self.grid.takeAt(0)
        for i in range(4):
            self.grid.setRowStretch(i, 1 if i < rows else 0)
            self.grid.setColumnStretch(i, 1 if i < cols else 0)
        if self.zoomed is not None and self.zoomed >= len(cells):
            self.zoomed = None

        for slot, tile in enumerate(self.tiles):
            if slot >= len(cells):
                tile.hide()
                tile.set_active(False)
                continue
            tile.set_active(True)
            if self.zoomed is None:
                self.grid.addWidget(tile, *cells[slot])
                tile.show()
            elif slot == self.zoomed:
                self.grid.addWidget(tile, 0, 0, rows, cols)
                tile.show()
            else:
                tile.hide()  # keeps playing so un-zooming is instant

        for b in self.layout_group.buttons():
            b.setChecked(b.text() == self.cfg["layout"])
        for a in self.layout_actions.actions():
            a.setChecked(a.text() == f"Layout {self.cfg['layout']}")

    def set_layout(self, name):
        self.zoomed = None
        if name != self.cfg["layout"]:
            self.cfg["layout"] = name
            self.save_soon()
        self.apply_layout()
        self.apply_audio()

    def toggle_zoom(self, slot):
        self.zoomed = None if self.zoomed == slot else slot
        self.apply_layout()

    def _on_double_click(self, tile):
        # The first click of the double-click already toggled audio; double-click always means "listen".
        self.set_audio(tile.slot)
        self.toggle_zoom(tile.slot)

    def _escape(self):
        if self.zoomed is not None:
            self.toggle_zoom(self.zoomed)
        elif self.isFullScreen():
            self.toggle_fullscreen()

    def toggle_fullscreen(self):
        if self.isFullScreen():
            self.showNormal()
        else:
            self.showFullScreen()

    def swap(self, a, b):
        feeds = self.cfg["feeds"]
        feeds[a], feeds[b] = feeds[b], feeds[a]
        self.tiles[a], self.tiles[b] = self.tiles[b], self.tiles[a]
        self.tiles[a].set_slot(a)
        self.tiles[b].set_slot(b)
        audio = self.cfg["audio_slot"]
        if audio in (a, b):
            self.cfg["audio_slot"] = b if audio == a else a
        self.apply_layout()
        self.apply_audio()
        self.save_soon()

    # --- audio ---

    def set_audio(self, slot):
        self.cfg["audio_slot"] = slot
        self.apply_audio()
        self.save_soon()

    def toggle_audio(self, slot):
        if slot >= self.visible_count():
            return
        self.set_audio(None if self.cfg["audio_slot"] == slot else slot)

    def apply_audio(self):
        audio = self.cfg["audio_slot"]
        for tile in self.tiles:
            tile.set_audible(tile.slot == audio and tile.active)

    def _on_volume(self, value):
        self.cfg["volume"] = value / 100
        for tile in self.tiles:
            tile.set_volume(self.cfg["volume"])
        self.save_soon()

    # --- feeds ---

    def set_feed(self, slot, title, url):
        old = self.cfg["feeds"][slot]
        new = {"title": title, "url": url}
        self.cfg["feeds"][slot] = new
        tile = self.tiles[slot]
        if url != old["url"]:
            tile.set_feed(new)
        else:
            tile.feed = new
            tile._refresh()
        self.save_soon()

    def _tile_menu(self, tile, pos):
        slot = tile.slot
        has_url = bool(tile.feed["url"])
        menu = QMenu(self)
        menu.addAction("Edit Feed…" if has_url else "Add Feed…", lambda: self.edit_feed(slot))
        menu.addAction("Choose HDHomeRun Channel…", lambda: self._assign_hdhr(slot, multi=True))
        menu.addSeparator()
        menu.addAction("Mute" if tile.audible else "Listen", lambda: self.toggle_audio(slot))
        menu.addAction("Restore" if self.zoomed == slot else "Zoom", lambda: self.toggle_zoom(slot))
        menu.addSeparator()
        menu.addAction("Reload", tile.reload).setEnabled(has_url)
        menu.addAction("Copy Source URL", lambda: QApplication.clipboard().setText(tile.feed["url"])).setEnabled(has_url)
        menu.addAction("Clear", lambda: self.set_feed(slot, "", "")).setEnabled(has_url)
        menu.exec(pos)

    def edit_feed(self, slot):
        dlg = EditFeedDialog(self, self.cfg, self.cfg["feeds"][slot], slot)
        try:
            if dlg.exec():
                self.set_feed(slot, *dlg.values())
        finally:
            dlg.deleteLater()

    def _assign_hdhr(self, start, multi):
        chosen = pick_channels(self, self.cfg, multi)
        self.save_soon()  # the picker may have remembered a manually added tuner address
        for offset, ch in enumerate(chosen):
            if start + offset >= MAX_FEEDS:
                break
            self.set_feed(start + offset, ch["title"], ch["url"])
        last = start + len(chosen)
        if chosen and last > self.visible_count():
            QMessageBox.information(self, "Some Feeds Are Hidden",
                                    f"Channels were assigned to feeds {start + 1}–{min(last, MAX_FEEDS)}, but the "
                                    f"{self.cfg['layout']} layout only shows {self.visible_count()}. "
                                    "Pick a bigger layout to see them all.")

    def _add_hdhr_channels(self):
        feeds = self.cfg["feeds"]
        start = next((i for i in range(self.visible_count()) if not feeds[i]["url"]), None)
        if start is None:
            start = next((i for i in range(MAX_FEEDS) if not feeds[i]["url"]), 0)
        self._assign_hdhr(start, multi=True)

    # --- presets ---

    def _save_preset(self):
        name, ok = QInputDialog.getText(self, "Save Preset", "Preset name:")
        name = name.strip()
        if not (ok and name):
            return
        if name in self.cfg["presets"] and QMessageBox.question(
                self, "Replace Preset", f"Replace the preset “{name}”?") != QMessageBox.StandardButton.Yes:
            return
        self.cfg["presets"][name] = {"layout": self.cfg["layout"], "feeds": copy.deepcopy(self.cfg["feeds"])}
        self._rebuild_presets_menu()
        self.save_soon()

    def load_preset(self, name):
        preset = self.cfg["presets"].get(name)
        if not preset:
            return
        feeds = (preset.get("feeds") or [])[:MAX_FEEDS]
        for slot in range(MAX_FEEDS):
            f = feeds[slot] if slot < len(feeds) else empty_feed()
            self.set_feed(slot, f.get("title", ""), f.get("url", ""))
        self.set_layout(preset.get("layout") if preset.get("layout") in LAYOUTS else self.cfg["layout"])

    def _delete_preset(self, name):
        if QMessageBox.question(self, "Delete Preset", f"Delete the preset “{name}”?") == QMessageBox.StandardButton.Yes:
            self.cfg["presets"].pop(name, None)
            self._rebuild_presets_menu()
            self.save_soon()

    # --- settings / clocks ---

    def open_settings(self):
        dlg = SettingsDialog(self, self.cfg)
        try:
            if not dlg.exec():
                return
            for slot, feed in enumerate(dlg.feeds()):
                current = self.cfg["feeds"][slot]
                if feed != current:
                    self.set_feed(slot, feed["title"], feed["url"])
            self.cfg["clocks"] = dlg.clocks()
            self.rebuild_clocks()
            self.save_soon()
        finally:
            dlg.deleteLater()

    def rebuild_clocks(self):
        while self.clock_row.count():
            w = self.clock_row.takeAt(0).widget()
            if w:
                w.deleteLater()
        self.clocks = [ClockWidget(c) for c in self.cfg["clocks"]]
        for c in self.clocks:
            self.clock_row.addWidget(c)
        self._update_clocks()

    def _update_clocks(self):
        for c in self.clocks:
            c.update_time()

    def _tick(self):
        now = time.monotonic()
        for tile in self.tiles:
            if tile.active:
                tile.tick(now)

    # --- persistence ---

    def save_soon(self):
        self._save_timer.start()

    def save(self):
        self._save_timer.stop()
        self.cfg["window"] = bytes(self.saveGeometry().toBase64()).decode()
        try:
            save_config(self.cfg)
        except OSError as e:
            if not self._save_error_shown:
                self._save_error_shown = True
                QMessageBox.warning(self, "Couldn't Save Settings", f"{CONFIG_FILE}\n\n{e}")

    def restore_window(self):
        geometry = self.cfg.get("window")
        if geometry and self.restoreGeometry(QByteArray.fromBase64(geometry.encode())):
            self.show()
        else:
            self.showMaximized()

    def closeEvent(self, event):
        self.save()
        for tile in self.tiles:
            tile.shutdown()
        super().closeEvent(event)


def dark_palette():
    p = QPalette()
    for role, color in ((QPalette.ColorRole.Window, "#1e1e1e"), (QPalette.ColorRole.WindowText, "#e5e5e5"),
                        (QPalette.ColorRole.Base, "#141414"), (QPalette.ColorRole.AlternateBase, "#1e1e1e"),
                        (QPalette.ColorRole.Text, "#e5e5e5"), (QPalette.ColorRole.Button, "#2a2a2a"),
                        (QPalette.ColorRole.ButtonText, "#e5e5e5"), (QPalette.ColorRole.Highlight, "#0a84ff"),
                        (QPalette.ColorRole.HighlightedText, "#ffffff"), (QPalette.ColorRole.ToolTipBase, "#2a2a2a"),
                        (QPalette.ColorRole.ToolTipText, "#e5e5e5"), (QPalette.ColorRole.PlaceholderText, "#777")):
        p.setColor(role, QColor(color))
    p.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text, QColor("#666"))
    p.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText, QColor("#666"))
    return p


def main():
    global _dispatcher
    # Apps launched from Finder get a minimal PATH; yt-dlp looks for a JS runtime (deno/node) there.
    os.environ["PATH"] = os.pathsep.join([os.environ.get("PATH", ""), "/opt/homebrew/bin", "/usr/local/bin"])
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setStyle("Fusion")
    app.setPalette(dark_palette())
    _dispatcher = _Dispatcher()

    cfg, warning = load_config()
    window = MainWindow(cfg)
    window.restore_window()
    if warning:
        QMessageBox.warning(window, "Settings Reset", warning)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
