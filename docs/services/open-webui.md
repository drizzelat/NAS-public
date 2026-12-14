# Service: open-webui

## Overview

Private AI chat in the browser. Open WebUI on the NAS holds the accounts, the chats and the web page;
the model (Gemma 4 26B A4B) runs on the gaming PC's graphics card. Nothing leaves the house. While the
PC is off, the page still opens and old chats are readable, but there is no model to pick.

The PC side (server, switch, firewall, why this model): pc-local-ai runbook.

## Stack

- **Stack folder:** `stacks/open-webui/`
- **Compose file:** `stacks/open-webui/docker-compose.yml`
- **Model entries:** `stacks/open-webui/models.json`, imported once by hand ([First start](#first-start))

## Access

| | |
|---|---|
| URL | `https://chat.example.com` through Caddy (`lan_only`: LAN and tailnet), no host port |
| Port | `8080`, container-internal |
| Auth | Open WebUI's own accounts. The first start creates the admin from the vault (`open-webui.env`); sign-up is off, so the admin adds anyone else under Admin Panel → Users. No Authentik |

## Volumes / data

| Container path | Host path | Purpose |
|---|---|---|
| `/app/backend/data` | `/mnt/apps/open-webui` | SQLite database (accounts, chats, model entries), uploaded files, caches |

`/mnt/apps/open-webui` is its own `apps` dataset, owned by `568:568`, so snapshots and restic carry it.
Create it before the first deploy:

```sh
sudo zfs create apps/open-webui && sudo chown 568:568 /mnt/apps/open-webui
```

## Environment variables

| Variable | Description |
|---|---|
| `WEBUI_SECRET_KEY` | Signs the login sessions. Changing it logs everybody out |
| `WEBUI_ADMIN_EMAIL`, `WEBUI_ADMIN_PASSWORD` | Admin account, read on the first start only. Change the password in the UI afterwards |
| `LLM_API_KEY` | Key for the model server. Must equal `C:\llm\server\api-key.txt` on the PC |

## Dependencies

- `proxy_open-webui`, defined in `stacks/caddy`.
- The PC at `192.168.1.39:18100`. Optional by design: nothing on the NAS needs it.

## Notes

- **The compose file wins over the admin panel** (`ENABLE_PERSISTENT_CONFIG=false`). Settings changed under
  Admin Panel → Settings are gone after a restart; change the environment instead. Accounts, chats and
  model entries live in the database and stay.
- **Two entries, one model.** "Gemma 4 (quick)" answers at once. "Gemma 4 (thinking)" sends
  `enable_thinking`, is clearly better at hard questions and code, and can take minutes. The PC runs one request at a time, so a second person waits.
- **Chat titles use the quick entry** (`SYSTEM_MODEL_EXTERNAL`). With the thinking one, the first answer waited
  about 12 s for its own title.
- **Built-in tools are off** for both entries (`builtin_tools` in `models.json`). They added about 5,000
  tokens to every question.
- **Do not give it tools that delete or change things on the NAS.** In simulated NAS tasks, four of the six
  tested models, this one included, deleted data without approval.
- **Attached files go into the chat as a whole**, so a file must fit the 32k-token context (roughly 60 pages).
  Long chats are summarized from 20k tokens on.
- **Log noise:** `Permission denied: '/app/backend/open_webui/static/…'` at every start. The container runs as
  568 and cannot refresh its logo files; they are in the image already.

## First start

1. Log in at `https://chat.example.com` with the admin account from the vault, then change the password.
2. With the PC's server on: Workspace → Models → **Import** → `stacks/open-webui/models.json`.
3. Both entries are private to the admin. To share them with another account, edit the entry → Access.

## Operations

> Restart/redeploy go through **Komodo** (Stack `open-webui`), which deploys from `komodo/resources.toml`.

### Restart / redeploy

Komodo → Stacks → `open-webui` → **Restart** or **Deploy**, or push to `stacks/open-webui/`
(deploy-stacks runbook).

### Upgrade

Pinned `tag@sha256:digest`, `-slim` variant; Renovate opens the bump PR. A new version migrates the database
on start, so a rollback across versions needs the snapshot from before it.

### Restore from backup

Stop the stack, restore `apps/open-webui` from a ZFS snapshot or restic
(backup runbook), start it. The database is SQLite, so there is no
separate dump.

### Common failures

- **No model to pick** → the PC is off, or Local AI is switched off there (grey tray icon). It comes back by itself
  once the server runs; reload the page.
- **Model listed, every answer fails with 401** → `LLM_API_KEY` and the PC's `api-key.txt` differ.
- **The first answer takes about 10 s** → the model was unloaded after 10 idle minutes and is loading again.
- **A message with code in it is refused with 403** → CrowdSec AppSec on the vhost; see [caddy.md](caddy.md).
