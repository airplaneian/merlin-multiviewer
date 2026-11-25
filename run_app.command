#!/bin/bash
# Runs MERLIN from source (for development). The packaged app is built with build_app.sh.
cd "$( dirname "${BASH_SOURCE[0]}" )"
uv run multiviewer.py
