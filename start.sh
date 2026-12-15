#!/bin/sh
# Starts the history loops in the background, then the web server in the foreground.
mkdir -p data
python3 snapshot.py --every 900 >> data/funding_snapshot.log 2>&1 &
python3 graveyard_snapshot.py --every 3600 >> data/graveyard_snapshot.log 2>&1 &
exec python3 server.py
