#!/bin/bash
DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"
cd "$DIR"

# Ensure venv exists (it should be fine from cleanup, but just in case)
if [ ! -d "venv" ]; then
    echo "Creating virtual environment..."
    python3 -m venv venv
    source venv/bin/activate
    pip install -r requirements.txt
else
    source venv/bin/activate
fi

# Cleanup old processes
pkill -f 'QtWebEngineProcess'
pkill -f 'python multiviewer.py'

# Run
python multiviewer.py
