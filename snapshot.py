"""Persist funding snapshots (CoinGecko /derivatives CEX + Phoenix live) so the
CEX side gains real history going forward. CoinGecko has no funding history.

  python3 snapshot.py            # one snapshot (skips if one was taken < 10 min ago)
  python3 snapshot.py --every 900  # loop every 15 min
"""
import sys
import time

import server  # noqa: F401  (loads .env)
from longtail import funding

if __name__ == "__main__":
    every = int(sys.argv[sys.argv.index("--every") + 1]) if "--every" in sys.argv else 0
    while True:
        print(funding.record_snapshot(force="--force" in sys.argv), flush=True)
        if not every:
            break
        time.sleep(every)
