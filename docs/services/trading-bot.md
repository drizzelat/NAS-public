# Service: trading-bot

## Overview

Paper-trading runs of the user's trading bot, and its dashboard at `trading.example.com` (private repo `drizzelat/trading-bot`). Each run trades a
platform's paper account (Alpaca paper, Binance spot testnet: fake money) and runs next to a twin that
trades the same strategy in the bot's local simulator, so the two can be compared to calibrate the
simulator's fees and slippage. No real money: the image cannot trade live without an unlock variable
this stack does not set, and the keys in the vault are paper/testnet keys.

## Stack

- **Stack folder:** `stacks/trading-bot/`
- **Compose file:** `stacks/trading-bot/docker-compose.yml`
- **Image:** `ghcr.io/drizzelat/trading-bot`, **private**. Built by the bot repo's `image` workflow on every
  push to its `main` (tags `sha-<commit>` and `main`). Komodo pulls it with the registry account
  `drizzelat` on `ghcr.io` (Settings → Providers), a token with only `read:packages`; the Stack names it
  in `registry_provider` / `registry_account`.

| Service | Runs |
|---|---|
| `binance-paper` | `configs/paper/binance_testnet_crypto_vt.yaml` on the Binance spot testnet |
| `binance-sim` | the same config in the local simulator (`--sim --resume`) |
| `alpaca-paper` | `configs/paper/alpaca_multi8_vt.yaml` on the Alpaca paper account |
| `alpaca-sim` | the same config in the local simulator (`--sim --resume`) |
| `dashboard` | the bot's Streamlit dashboard on `:8501`, read from the same database; holds no keys |

## Access

| | |
|---|---|
| URL | `https://trading.example.com`, LAN and tailnet only (Caddy `lan_only_authentik`) |
| Port | none on the host; Caddy reaches `trading-bot-dashboard:8501` over `proxy_trading-bot` |
| Auth | Authentik forward auth (proxy provider `trading`), only the user `user1`; the dashboard has no login of its own |

The dashboard can stop a run and close its positions (Stop / Stop & close positions buttons), so the
Authentik binding is the only gate in front of those. The bots themselves only talk outbound, over
HTTPS to Binance and Alpaca.

## Volumes / data

| Container path | Host path | Purpose |
|---|---|---|
| `/app/data` | `/mnt/apps/trading-bot` | SQLite database shared by all four services (runs, orders, fills, equity, saved simulator accounts) and the market-data cache. Dataset `apps/trading-bot`, owned by uid 1000 (the image's user) |

## Environment variables

| Variable | Description |
|---|---|
| `ALPACA_PAPER_API_KEY`, `ALPACA_PAPER_SECRET_KEY` | Alpaca **paper** account keys (also used for Alpaca market data by `alpaca-sim`) |
| `BINANCE_TESTNET_API_KEY`, `BINANCE_TESTNET_API_SECRET` | Binance **spot testnet** keys |

## Dependencies

The Komodo registry account above, for pulls. The dashboard: `caddy` (`proxy_trading-bot`) and `authentik` (the embedded outpost, `stacks/authentik/blueprints/trading.yaml`).

## Notes

- **Restarts are safe.** A paper run reads its positions back from the platform. A sim twin continues
  its saved simulated account (`--resume`). Each start is a new run id in the database. On `docker stop`
  (SIGTERM) a run finishes its step and ends as `stopped` (grace period 30 s); only a hard kill or power
  loss leaves a run marked `running` that no longer is.
- **Existing holdings.** The bot refuses to start on an account that already holds the config's symbols,
  unless the config says to keep or adopt them. The Binance config adopts (the testnet hands out free coins).
- **Healthcheck on the dashboard only** (Streamlit's `/_stcore/health`). A bot run that fails for good exits and
  Docker restarts it; transient network errors are retried inside the bot.
- **Renovate is off for this image** (private, it cannot look it up): bump the pin by hand.

## Operations

> Restart/redeploy go through **Komodo** (Stack `trading-bot`), which deploys from `komodo/resources.toml`.

### Compare paper with simulator

```sh
sudo docker exec trading-bot-binance-paper tradebot fillcheck binance-testnet-crypto-vt binance-testnet-crypto-vt-sim
sudo docker exec trading-bot-alpaca-paper tradebot fillcheck alpaca-multi8-vt alpaca-multi8-vt-sim
```

Logs: `sudo docker logs trading-bot-<service>`. Stop one run and close its positions:
`sudo docker exec trading-bot-<service> tradebot stop --all --flatten` stops **every** running run in the
shared database; stop a single one by its run id (`tradebot stop RUN_ID --flatten`).

### Restart / redeploy

Komodo → Stacks → `trading-bot` → **Restart** or **Deploy**, or push to `stacks/trading-bot/`.

### Upgrade

Push to the bot repo's `main`; its `image` workflow prints the new `sha-<commit>@sha256:…` pin in the
run summary. Put that in `stacks/trading-bot/docker-compose.yml` and merge.

### Restore from backup

Nothing irreplaceable: the database is a record of paper runs. Restore `apps/trading-bot` from a ZFS
snapshot if wanted (backup runbook).

### Common failures

- `not started: the account already holds …` in the logs, restarting in a loop: someone holds the config's
  symbols on that account. See Existing holdings above.
- Pull fails with `denied` / `unauthorized`: the registry token expired or lost `read:packages`.
