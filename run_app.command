#!/bin/bash
DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"
cd "$DIR"

# Cleanup old processes
pkill -f 'QtWebEngineProcess'
pkill -f 'python multiviewer.py'

# Run
uv run multiviewer.py
