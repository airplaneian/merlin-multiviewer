# MERLIN — Broadcast Multiviewer

A macOS multiviewer for watching many live streams at once: YouTube, Twitch, HDHomeRun TV tuners, IP cameras, and any HLS, RTSP, RTMP or SRT feed.

![MERLIN showing a 3×3 wall of Bay Area TV channels, live web streams and cameras, with clocks along the top](docs/demo_image.jpeg)

## Features

- Layouts: 1×1, 2×2, 3×3, 4×4, 1+5 and 1+7 (one large tile with smaller ones around it)
- One audio source at a time, with a volume control and audio level meters on every tile
- Dropped streams reconnect automatically; a tile that isn't playing says why (connecting, tuner busy, private video…)
- HDHomeRun channel picker that finds tuners on the network
- Drag tiles to swap them, double-click to fill the window, save setups as presets
- Clocks for any time zone in the top bar

## Install

Requires [uv](https://docs.astral.sh/uv/). Video decoding uses the FFmpeg that ships with Qt, so VLC isn't needed.

```bash
./build_app.sh --install   # builds MERLIN.app and copies it to /Applications
```

On first launch, macOS asks whether MERLIN may find devices on your local network. Allow it, or HDHomeRun and camera feeds can't connect. You can change this later in System Settings › Privacy & Security › Local Network.

When YouTube playback stops working, YouTube has usually changed something on its side. Re-run `./build_app.sh --install` to pick up the latest yt-dlp.

To run from source without building: `uv run multiviewer.py` (or double-click `run_app.command`).

## Sources

Right-click a tile and choose **Add Feed…**, or edit all feeds at once in Settings (⌘,).

| Source | Example |
| --- | --- |
| YouTube, Twitch and other video sites | `https://www.youtube.com/watch?v=…`, `https://www.twitch.tv/channel` |
| HDHomeRun | right-click a tile → **Choose HDHomeRun Channel…** |
| HLS | `https://example.com/live/index.m3u8` |
| RTSP, RTMP, SRT, UDP | `rtsp://192.168.1.50/stream` |

### HDHomeRun notes

- Each tuner plays one channel, so a 4-tuner device plays at most 4 channels at once. Extra tiles show **ALL TUNERS IN USE** until a tuner frees up.
- ATSC 3.0 channels (usually numbered 100 and up):
  - Copy-protected ones can't be played by any third-party app. The picker greys them out.
  - The rest play video without sound. Their Dolby AC-4 audio has no open-source decoder, and the tuner doesn't convert it.
  - Use the station's regular channel (for example 2.1 instead of 102.1) to get sound.

## Controls

| Action | |
| --- | --- |
| Click a tile | Listen to it (click again to mute) |
| Double-click a tile | Fill the window with it (again to restore) |
| Drag a tile onto another | Swap them |
| Right-click a tile | Edit, choose an HDHomeRun channel, reload, clear |
| `1`–`9`, `0` | Listen to feed 1–10 |
| `M` | Mute all |
| `↑` / `↓` | Volume |
| `Esc` | Restore from zoom / leave full screen |
| `⌘1`–`⌘6` | Switch layout |
| `⌘R` | Reload all feeds |
| `⌘S` | Save current setup as a preset |
| `⌃⌘F` | Full screen |
| `⌘,` | Settings (all feeds and clocks) |

The same list is under Help › Controls and Shortcuts in the app.

## Files

| Path | |
| --- | --- |
| `multiviewer.py` | The app (dependencies declared inline for uv) |
| `build_app.sh` | Builds `MERLIN.app` with PyInstaller; build output goes to `~/Library/Caches/merlin-build` |
| `packaging/make_icon.py` | Draws the app icon |
| `run_app.command` | Runs the app from source |
| `~/.multiviewer_config.json` | Your feeds, layout, clocks and presets |
