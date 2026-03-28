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

- Python 3.10+
- VLC media player installed on the system

## Setup

```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

## Running

```bash
source venv/bin/activate
python3 multiviewer.py
```

Or double-click `run_app.command` on macOS.

## Usage

- **Left-click** a feed to toggle mute (all others will be muted)
- **Right-click** a feed title to edit its URL and display name
- **⚙** button opens global settings (layout, clocks, reset)
