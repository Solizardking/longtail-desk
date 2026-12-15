# Deploy (Fly.io)

Not deployed yet. Steps (run by the owner):

```bash
fly auth login
fly launch --no-deploy --copy-config        # keeps fly.toml; rename `app` if "longtail-desk" is taken
fly volumes create longtail_data --size 1 --region ewr   # snapshot history survives deploys
fly secrets set COINGECKO_API_KEY=<your key>             # the key lives only in Fly secrets
fly deploy
fly logs                                     # check "Long Tail Desk on http://localhost:8080"
```

Then open `https://<app>.fly.dev/` and `/graveyard.html`, and paste the URL into the submission as [Live demo URL].

- The container runs `start.sh`: the funding snapshot loop (every 15 min), the Graveyard loop (hourly, ~110 CoinGecko calls per run) and the server.
- `auto_stop_machines = "off"` keeps one machine up so the loops keep collecting history. Drop the `[mounts]` block if you skip the volume (history then resets on each deploy).
- Local Docker: `docker build -t longtail . && docker run -p 8080:8080 --env-file .env longtail`.
- Key hygiene: no key in the image, fly.toml or git. The server never logs or returns it.

# Deploy (Vercel)

Not deployed yet. The repo is Vercel-ready (`api/index.py`, `vercel.json`, `requirements.txt`, `.python-version`, `.vercelignore`).

1. vercel.com → Add New → Project → import `Solizardking/longtail-desk`. Framework preset: **Other**. Leave build/output settings alone (`vercel.json` sets them: static from `web/`, no build).
2. Settings → Environment Variables: add `COINGECKO_API_KEY` (Production and Preview). Optionally `CRON_SECRET` (any long random string).
3. Deploy, then open `https://<project>.vercel.app/` and `/graveyard.html`.

CLI alternative: `npx vercel link`, `npx vercel env add COINGECKO_API_KEY`, `npx vercel --prod`.

How it maps:
- `/api/*` is rewritten to the single function `api/index.py`, which calls `server.dispatch` (same routes as `python3 server.py`). `maxDuration` is 60 s.
- `web/` is served as static files. `longtail/`, `data/*.jsonl` and `data/graveyard_latest.json` are bundled into the function (`includeFiles`).
- `/api/graveyard` returns the committed `data/graveyard_latest.json` instantly when the thresholds match the defaults; `?fresh=1` (or custom thresholds) recomputes live (9–30 s, ~110 CoinGecko calls).

Limitations on Vercel:
- **No snapshot loops.** `start.sh`, `snapshot.py` and `graveyard_snapshot.py` do not run. History and the Graveyard snapshot are whatever was committed in `data/`; refresh them by running the loops locally and committing `data/`.
- **Read-only filesystem except `/tmp`.** Snapshot writes during requests (e.g. `/api/funding-history` records one) go to `/tmp/longtail-data` and are lost when the instance is recycled. Reads merge the committed file with the `/tmp` copy.
- Hobby plan caps functions at 60 s; a cold `?fresh=1` Graveyard run usually fits but is not guaranteed.

Optional Vercel Cron: `/api/cron/snapshot` takes one funding snapshot and one Graveyard run (skip the Graveyard part with `?graveyard=0`), writes them to `/tmp`, and returns the summary. It requires `CRON_SECRET` (Vercel Cron sends `Authorization: Bearer $CRON_SECRET` automatically; without the env var the endpoint returns 401). Because `/tmp` does not persist, this only keeps a warm instance's `graveyard_latest.json` fresh; it does **not** build durable history. For durable history use Fly (with the volume) or write to external storage. To enable, add to `vercel.json`:

```json
"crons": [{ "path": "/api/cron/snapshot", "schedule": "0 * * * *" }]
```

(Hobby plans allow daily crons only, e.g. `"0 6 * * *"`.)
