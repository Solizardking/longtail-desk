"""Persist Launchpad Graveyard runs to data/graveyard_snapshots.jsonl.

Each snapshot stores per-launchpad survival and registers the newest launches,
so later runs can re-check those exact tokens at 7d and 30d (follow-from-launch
cohorts, free of the index's survivorship bias). Also refreshes
data/graveyard_latest.json.

  python3 graveyard_snapshot.py               # one run (skips if < 10 min since the last)
  python3 graveyard_snapshot.py --every 3600  # loop hourly (~110 API calls per run)
  python3 graveyard_snapshot.py --force
"""
import json
import sys
import time

import server  # noqa: F401  (loads .env)
from longtail import graveyard, storage

if __name__ == "__main__":
    every = int(sys.argv[sys.argv.index("--every") + 1]) if "--every" in sys.argv else 0
    while True:
        r = graveyard.survival(persist=False, use_cache=False)
        storage.write_text(graveyard.LATEST_FILE.name, json.dumps(r, indent=1, default=str))
        res = graveyard.record_snapshot(r, force="--force" in sys.argv)
        print({**res, "api_calls": r["api"]["calls"],
               "alive": {lp["key"]: (lp["alive_7d_pct"], lp["alive_30d_pct"]) for lp in r["launchpads"]}}, flush=True)
        if not every:
            break
        time.sleep(every)
