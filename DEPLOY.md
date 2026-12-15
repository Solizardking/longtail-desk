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
