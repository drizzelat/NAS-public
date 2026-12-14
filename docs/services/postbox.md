# Service: postbox

## Overview

A deliberately-vulnerable web app — the **"Postbox"** challenge from **Hack.lu CTF 2026** (web) —
hosted as a live demo for a university course poster. The flag lives in an admin's mailbox; the
attack is a cross-site search (**XS-Search / XS-Leak**) that frames the admin's logged-in inbox and
reads a `history.length` side channel to leak the flag one character at a time, with no XSS and no
server bug. The public page offers a one-click live attack, an animated explainer, and the raw
vulnerable app to browse. Everything — the app, the admin bot, and the attacker page — runs inside
this one stack; nothing it does leaves it.

## Stack

- **Stack folder:** `stacks/postbox/`
- **Compose file:** `stacks/postbox/docker-compose.yml`
- Four services, all **built from the repo clone** (a throwaway demo, not pinned-image infra):
  - `postbox-app` — the vulnerable Node/Express mail app (aliased `postbox` so the bot's default
    `APP_URL` resolves). Seeds an admin whose mail holds the flag.
  - `postbox-bot` — headless Firefox (Puppeteer) that logs in as admin and visits a fixed URL.
  - `postbox-attacker` — serves the exploit page to the bot, plus the public dashboard and the
    parameterless `/run` trigger.
  - `postbox-proxy` — internal nginx; the only service Caddy reaches. `/ → app`, `/demo/ → dashboard`,
    `/report → 403`.

## Access

| | |
|---|---|
| URL | `https://postbox.example.com` (public, orange-cloud, through Caddy — no host port) |
| Dashboard | `https://postbox.example.com/demo/` (one-click attack + status + visualizer) |
| Port | none published to the LAN; Caddy reaches `postbox-proxy:8080` over `proxy_postbox` |
| Auth | none — public, read-only-ish demo with a fake flag |

## Security model (why a public SSRF-shaped bot is safe here)

The bot's upstream `/report` takes an arbitrary URL and fetches it from inside the estate — an SSRF
primitive. It is contained on three independent layers:

1. **No egress.** `postbox-app`, `postbox-bot` and `postbox-attacker` sit only on the
   `demo_internal` network, declared `internal: true` (no gateway). The bot can reach the demo's own
   containers and **nothing else** — not the LAN, not another stack, not the internet, not
   `169.254.169.254`. Only `postbox-proxy` additionally joins `proxy_postbox`, for Caddy.
2. **No public `/report`.** `postbox-proxy` returns `403` for any `/report` path. The raw bot is
   never reachable from the public edge; the only trigger is the attacker service's parameterless
   `POST /run`, which fires a **hardcoded internal target** (`BOT_URL`/`TARGET_URL` in
   `attacker/server.py`). A visitor cannot choose the URL the bot visits.
3. **Rate + resource caps.** The bot keeps upstream's 2-requests/minute limit and has CPU/memory
   caps; only one run proceeds at a time.

## Volumes / data

None. The app's SQLite DB and the attacker's run log are ephemeral and reseeded on each deploy —
nothing is bind-mounted, so there is nothing to back up.

## Environment variables

No Komodo Variables are required. The app reads a **fake, deliberately-public** flag and a throwaway
admin credential, defaulted inline in the compose file (`POSTBOX_FLAG`, `POSTBOX_ADMIN_USER`,
`POSTBOX_ADMIN_PASSWORD`). The flag body is hex so the demo's character-by-character brute force
works. These can be moved to the vault later if ever wanted, but they are not secrets.

## Dependencies

- **Caddy** (`proxy_postbox` network, the vhost, and the VPS SNI allowlist entry) for public TLS.
- Self-contained otherwise: no database stack, no shared `media_net`.

## Notes

- Built from the repo, so the first deploy compiles the app and downloads Firefox for the bot —
  give it a few minutes. If the bot's Firefox sandbox ever misbehaves under `no-new-privileges`, the
  fix is a Firefox pref in `bot/bot.js` or an `NNP_EXEMPT` entry, not dropping the flag.
- The challenge write-up and a local reproduction live outside this repo, in the course project.

## Operations

> Restart/redeploy go through **Komodo** (Stack `postbox`), which deploys from `komodo/resources.toml`. Over SSH, `truenas_admin` is in the `docker` group (and has passwordless sudo), so `docker …` works for inspection.

### Restart / redeploy

Komodo → Stacks → `postbox` → **Restart** (bounce) or **Deploy** (rebuild and recreate). Or push to
`stacks/postbox/` → the runner deploys it through Komodo — see the
deploy-stacks runbook.

### Upgrade

Not image-pinned (built from the repo), so Renovate does not track it. To update, edit the source
under `stacks/postbox/` and redeploy. The stack's `pre_deploy` runs `docker compose build` from the
freshly-pulled source before `up`, so each deploy actually rebuilds the changed images (a plain
`compose up` would reuse the old ones). The first deploy after a change to the `[[stack]]` entry in
`komodo/resources.toml` needs a one-time `RunSync` in the Komodo UI to apply the new config.

### Restore from backup

Nothing to restore — the stack is stateless and reseeds itself on deploy.

### Common failures

- **Dashboard flag never completes:** the bot's dwell (`TIMEOUT`, 90s) must outlast the brute force;
  a longer flag needs a longer dwell or the `?prefix=` resume in `attacker/poc.html`.
- **`/run` returns 409:** a run is already in progress (one at a time) — watch it, or wait.
