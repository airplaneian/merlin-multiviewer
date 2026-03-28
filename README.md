# MERLIN — Broadcast Multiviewer

A desktop multiviewer application for monitoring multiple video streams simultaneously.

## Features

- Grid layouts: 2×2, 3×3, 4×4, and 1+5 (one large + five small)
- Dual playback backends: VLC (RTSP/RTMP/HLS) and Chromium WebEngine (YouTube)
- Exclusive unmute — only one feed plays audio at a time
- Time zone clocks in the top bar (UTC, San Francisco, Washington D.C., and custom)
- Feed title customization and stream URL configuration
- Persistent configuration via `~/.multiviewer_config.json`

## Requirements

- [uv](https://docs.astral.sh/uv/) — handles Python and dependencies automatically
- VLC media player installed on the system

## Running

```bash
uv run multiviewer.py
```

Or double-click `run_app.command` on macOS. `uv` will install all dependencies on first run.

## Usage

- **Left-click** a feed to toggle mute (all others will be muted)
- **Right-click** a feed title to edit its URL and display name
- **⚙** button opens global settings (layout, clocks, reset)
