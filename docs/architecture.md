# Architecture

How the NAS, the two Oracle hosts and the outside services fit together, drawn as diagrams. They
are a map, not the reference: exact ports, addresses, schedules and policy live in the docs linked
under each diagram, and those win if the two ever disagree.

GitHub renders the diagrams (Mermaid). Locally, any Markdown preview with Mermaid support does.

**Reading them:** a solid arrow is traffic or data, a dotted arrow is authentication, monitoring or a
control signal, and a thick arrow is a tunnel (Tailscale, or the ProtonVPN WireGuard).

1. [The big picture](#1-the-big-picture) — the three hosts and the outside services
2. [The edge](#2-the-edge) — who reaches which hostname
3. [Inside the NAS](#3-inside-the-nas) — stacks, shared networks, SSO
4. [The media pipeline](#4-the-media-pipeline) — from a request to a playable file
5. [From commit to running container](#5-from-commit-to-running-container)
6. [Backups and watchdogs](#6-backups-and-watchdogs)

## 1. The big picture

The NAS sits at home behind the FritzBox and, by design, accepts no inbound connection from the
internet: the home line has a public IPv4 and an IPv6 prefix, but both are dynamic and no port is
forwarded (network.md). Two Oracle
Cloud hosts share its tailnet: the AMD micro holds the public IP the NAS's web traffic arrives on,
and the Ampere A1 runs what has to keep working while the NAS is down: the external watchdog, the Tor bridges and the NTP Pool server.

```mermaid
flowchart LR
  visitor(["Internet visitor"])
  remote(["Phone or laptop<br>on the tailnet"])
  cf["Cloudflare<br>DNS + proxy"]
  github["GitHub<br>repo · Actions · ghcr.io"]
  hetzner[("Hetzner Storage Box")]

  subgraph micro["Oracle AMD micro — public front door"]
    nginx["nginx stream<br>SNI allowlist"]
    microperiph["Komodo periphery"]
  end

  subgraph a1["Oracle Ampere A1 — keeps running while the NAS is down"]
    kumaext["Uptime Kuma<br>external watchdog"]
    tor["Tor obfs4 bridge"]
    a1periph["Komodo periphery"]
  end

  subgraph home["Home — FritzBox, dynamic IP, no port forwards"]
    lan(["LAN devices"])
    subgraph nas["NAS — NixOS on an Intel N100"]
      adguard["AdGuard<br>LAN DNS"]
      caddy["Caddy<br>edge proxy + CrowdSec"]
      authentik["Authentik<br>SSO"]
      services["service stacks<br>media · photos · documents · ops"]
      tailscale["Tailscale<br>subnet router"]
      komodo["Komodo Core<br>+ NAS periphery"]
      subgraph vm["runner VM"]
        runner["GitHub runner"]
      end
    end
  end

  visitor -->|"auth · files · immich · mealie"| cf
  cf --> nginx
  visitor -->|"jellyfin"| nginx
  nginx ==>|"Tailscale"| caddy
  lan -.->|"DNS"| adguard
  lan --> caddy
  remote ==>|"Tailscale"| tailscale
  tailscale --> caddy
  caddy --> services
  caddy --> authentik
  services -.->|"OIDC"| authentik
  github -.->|"jobs, pulled outbound"| runner
  runner -.->|"deploy"| komodo
  komodo -.-> services
  komodo -.->|"tailnet"| microperiph
  komodo -.->|"tailnet"| a1periph
  komodo -.->|"between jobs"| runner
  services -->|"nightly, encrypted"| hetzner
  kumaext -.->|"probes public URLs"| cf
```

- **Public web traffic never touches the home router.** It lands on the micro VPS, which forwards
  raw TCP to Caddy on the NAS over Tailscale — micro-vps-ingress.
- **LAN and tailnet clients skip the VPS entirely.** AdGuard resolves `*.example.com` to the NAS,
  so they talk to Caddy directly — network.md.
- **The A1 serves no web app.** Its Caddy only fronts the secret WebTunnel path and redirects the NTP Pool's
  names — [a1-vps-webtunnel](services/a1-vps-webtunnel.md).
- **Komodo Core on the NAS is the single control plane.** It deploys through a periphery agent on
  each host, reached on the LAN for the NAS and its runner VM and only on the tailnet for the VPSes —
  [komodo](services/komodo.md).
- **The GitHub runner runs in a VM on the NAS**, not on the host it deploys to. No job deploys it:
  Komodo recreates it between jobs — [github-runner](services/github-runner.md).

## 2. The edge

Two independent layers decide who reaches which hostname: the SNI allowlist on the VPS, and a
client-IP matcher in the Caddyfile. The probe checks each layer on its own, because a failure in one
is masked by the other.

```mermaid
flowchart TB
  inet(["Internet client"])
  lanc(["LAN client"])
  tsc(["Tailnet device"])
  cf["Cloudflare<br>terminates TLS, pulls from the VPS"]

  subgraph vps["AMD micro VPS — nginx stream, no TLS termination"]
    sni{"Which name?<br>(TLS SNI)"}
    cfpeer{"Peer is a<br>Cloudflare edge?"}
    vdrop["connection closed"]
  end

  subgraph nascaddy["NAS — Caddy"]
    l8443[":8443<br>PROXY protocol, from the VPS only"]
    l443[":443<br>plain TLS"]
    sec["CrowdSec bouncer + AppSec"]
    site{"Site block<br>for this name?"}
    public{"Public name?"}
    lanm{"@lan: LAN, Docker gateway<br>or tailnet, and not the VPS?"}
    abort["abort<br>no HTTP response"]
    up["upstream app<br>over its proxy_* network"]
  end

  inet -->|"orange-cloud names"| cf
  cf --> sni
  inet -->|"jellyfin, or the VPS IP directly"| sni
  sni -->|"auth · files · immich · mealie"| cfpeer
  sni ==>|"jellyfin"| l8443
  sni -->|"anything else"| vdrop
  cfpeer ==>|"yes"| l8443
  cfpeer -->|"no"| vdrop
  lanc -->|"AdGuard answers the NAS IP"| l443
  tsc -->|"subnet router, real IP kept"| l443
  l8443 --> sec
  l443 --> sec
  sec --> site
  site -->|"no"| abort
  site -->|"yes"| public
  public -->|"yes"| up
  public -->|"no"| lanm
  lanm -->|"yes"| up
  lanm -->|"no"| abort
```

- **Five names are public** — `auth`, `files`, `immich`, `jellyfin`, `mealie` — and every other name
  is LAN-only. The authoritative list is
  network.md → Access control, asserted
  every 6 h by `edge-access-policy.yml`.
- **Why `:8443`:** the VPS prepends a PROXY-protocol header so Caddy sees the real client address,
  and only the `:8443` listener accepts one, only from the VPS. LAN clients use plain `:443`, where a
  forged header just fails the TLS handshake —
  [caddy](services/caddy.md#the-8443-proxy-protocol-listener).
- **The VPS's own tailnet address is excluded from `@lan`.** It sits inside the tailnet range the
  matcher otherwise allows, so without that exclusion every forwarded public request would count as
  a LAN client.
- **Behind the public names:** `auth` goes to the Authentik outpost; `files`, `immich` and `mealie`
  go straight to the app, which runs its own OIDC login against Authentik; `immich` and `jellyfin`
  additionally answer `403` on their password endpoints at the public edge, so internet logins go
  through SSO — jellyfin-authentik-sso.
  **No public name is behind an Authentik forward-auth proxy**, and none can be: it breaks the
  mobile/native clients and the anonymous share links. Who may log in is enforced by the
  `nas-users` application binding instead —
  [authentik.md → Application access](services/authentik.md#application-access-the-login-allowlist).
- **CrowdSec bans the visitor, not Cloudflare.** For the orange-cloud names Caddy takes the client
  IP from `CF-Connecting-IP`; access control deliberately ignores that header —
  [caddy](services/caddy.md#real-client-ip-behind-cloudflare).

## 3. Inside the NAS

Hub and spoke: `stacks/caddy` defines one `proxy_<stack>` network per web-facing stack, and every
other stack joins only its own, so a compromised app can reach Caddy but not its neighbours. An
orange outline marks a stack with a public name (Seerr, inside `jellyfin`, stays LAN-only).

```mermaid
flowchart LR
  subgraph core["Edge and identity"]
    caddy["caddy<br>Caddy + CrowdSec"]
    authentik["authentik<br>SSO, OIDC provider"]
    adguard["adguard<br>LAN DNS + ad blocking"]
  end

  subgraph personal["Personal data"]
    immich["immich<br>photos"]
    files["files<br>the SMB share in a browser"]
    syncthing["syncthing<br>the SMB share, synced to devices<br>:22000 on the LAN"]
    mealie["mealie<br>recipes"]
  end

  subgraph media["Media — joined by media_net"]
    jellyfin["jellyfin<br>+ Seerr"]
    arr["arr<br>Sonarr · Radarr · Prowlarr<br>Bazarr · Unpackerr · Questarr"]
    downloads["downloads<br>gluetun: qBittorrent · SABnzbd"]
    books["books<br>Shelfmark"]
    games["games<br>GameVault"]
  end

  subgraph ops["Operations"]
    komodo["komodo<br>Core + Mongo"]
    kuma["kuma<br>internal uptime checks"]
    obs["observability<br>Vector · VictoriaLogs<br>VictoriaMetrics · Grafana"]
  end

  romm["romm<br>retro games + SMB share"]
  craft["infinite-craft<br>recipe crawler + graph page"]
  tradebot["trading-bot<br>paper trading + dashboard"]
  openwebui["open-webui<br>private AI chat"]
  gamingpc(["Gaming PC<br>Gemma 4 on the GPU, often off"])
  truenas["NAS host<br>not a stack, no vhost"]
  runner["github-runner<br>no web UI"]
  snowflake["snowflake<br>Tor proxy, host network"]
  conduit["conduit<br>Psiphon station, no web UI"]
  ha["homeassistant<br>smart home, host network"]
  pbs["pbs<br>Proxmox Backup Server<br>+ outbound SSH tunnel"]
  pvehost(["Remote Proxmox VE host<br>via its jumphost VM"])
  proton(["ProtonVPN"])
  a1tor(["Tor bridge on the A1"])
  oraclehosts(["node-exporter on the<br>A1 and the micro VPS"])
  nealfun(["neal.fun"])
  brokers(["Alpaca paper ·<br>Binance testnet"])

  pbs ==>|"reverse SSH tunnel, via the jumphost"| pvehost
  adguard -.->|"names resolve to the NAS"| caddy
  caddy --> authentik
  caddy --> personal
  caddy --> media
  caddy --> ops
  caddy --> romm
  caddy --> craft
  caddy -->|"Authentik forward auth"| tradebot
  caddy --> openwebui
  openwebui -.->|":18100, PC firewall admits only the NAS"| gamingpc
  craft -.->|"crawl, off by default"| nealfun
  tradebot -.->|"market data, paper orders"| brokers
  caddy -->|"host :8123"| ha
  caddy -->|"pbs., pve., hedgedoc. and task1-/task2-wildcam./traefik."| pbs
  immich -.->|"OIDC"| authentik
  files -.->|"OIDC"| authentik
  mealie -.->|"OIDC"| authentik
  jellyfin -.->|"SSO plugin"| authentik
  jellyfin -->|"Seerr: sonarr · radarr"| arr
  arr -->|"gluetun:8082"| downloads
  downloads ==>|"WireGuard"| proton
  downloads -->|"ROM grabs"| romm
  runner -.->|"deploys through"| komodo
  obs -.->|"access log · CrowdSec metrics"| caddy
  obs -.->|"metrics"| authentik
  obs -.->|"metrics"| snowflake
  obs -.->|"host metrics"| truenas
  obs -.->|"exporter metrics"| media
  obs -.->|"metrics over the tailnet"| a1tor
  obs -.->|"host metrics over the tailnet"| oraclehosts
  kuma -.->|"checks through Caddy"| caddy

  classDef public stroke:#e8590c,stroke-width:3px
  class authentik,files,immich,mealie,jellyfin public
```

- **`media_net` is the one deliberate cross-stack network.** The *arr apps keep hostnames like
  `gluetun:8082` and `sonarr:8989` in their own config databases, so the stacks split out of the
  old `mediaserver` still have to resolve each other. `books` and `games` join it for consistency;
  nothing depends on that — network.md → Docker networks.
- **Authentik down means no SSO login** for `files`, `immich`, `mealie` and public Jellyfin,
  and `files` cannot even start, because its OIDC discovery is fatal at boot —
  [authentik](services/authentik.md).
- **VictoriaMetrics joins a scraped stack's `proxy_*` network, never its internal one**, so the
  metrics store never shares a network with a database — [observability](services/observability.md).
- `snowflake`, `node-exporter` and `homeassistant` run on the host network, outside the `proxy_*` model. Caddy reaches Home Assistant at the host's `:8123` — [homeassistant](services/homeassistant.md).
- `pbs` runs PBS plus an `autossh` container that dials out to the PVE host through its jumphost: nothing connects in, and the PVE host sees PBS on its own loopback. The same session brings the PVE UI and the lecture HedgeDoc VM back for Caddy — [pbs](services/pbs.md).

## 4. The media pipeline

```mermaid
flowchart LR
  person(["Someone at home"])
  seerr["Seerr<br>request a film or show"]
  sonarr["Sonarr · Radarr<br>decide what to fetch"]
  prowlarr["Prowlarr<br>indexers"]
  unpackerr["Unpackerr<br>extracts archives"]
  bazarr["Bazarr<br>subtitles"]
  jellyfin["Jellyfin<br>QuickSync transcoding"]
  indexers(["indexer sites"])
  vpnout(["ProtonVPN<br>peers · Usenet · protected sites"])

  subgraph downloads["downloads stack — one network namespace"]
    gluetun["gluetun<br>VPN kill-switch"]
    clients["qBittorrent · SABnzbd"]
  end

  library[("/mnt/data/mediaserver/data<br>downloads + media, one dataset")]

  person --> seerr
  seerr -->|"media_net"| sonarr
  sonarr --> prowlarr
  prowlarr -->|"search"| indexers
  sonarr -->|"gluetun:8082"| clients
  clients --> gluetun
  gluetun ==> vpnout
  clients -->|"completed download"| library
  unpackerr -->|"extract, then notify"| sonarr
  sonarr -->|"import as a hardlink"| library
  bazarr -->|"subtitle files"| library
  library --> jellyfin
  jellyfin --> person
  seerr -.->|"sign-in + library status"| jellyfin
```

- **Downloads and the library share one dataset**, so an import is a hardlink, not a copy —
  [arr](services/arr.md#notes).
- **The download clients have no network of their own.** They live in gluetun's network namespace:
  if the tunnel drops their traffic stops, and they do not start until gluetun is healthy —
  [downloads](services/downloads.md).
- **ROMs take a side path.** qBittorrent also mounts RomM's library, which RomM plays in the browser
  and shares over SMB as `roms`. Books (Shelfmark) and games (GameVault) read their own folders
  under `media/`.
- **None of the media is backed up** — it is re-acquirable. The apps' configuration, under
  `apps/mediaserver/config`, is — storage.md.

## 5. From commit to running container

Every stack runs from `main`, and nothing is edited on a host by hand: a merge is the deploy.

```mermaid
flowchart TB
  author(["You, or an AI session"])
  renovate["Renovate<br>self-hosted, opens image-bump PRs"]
  vault[("secrets.enc/<br>age-encrypted env")]
  workstation["workstation<br>scripts/secrets.sh push"]

  subgraph github["GitHub"]
    pr["pull request"]
    gates["required checks, GitHub-hosted runners<br>validate (compose · policy · Caddyfile · shellcheck · docs-drift · gitleaks) · renovate-review"]
    sweep["merge sweep, 05:20 local time<br>green renovate-review only"]
    byhand["merge by hand<br>your own PRs · a red verdict you approved"]
    mainb[("main")]
  end

  subgraph nashost["NAS"]
    subgraph vm["runner VM"]
      runner["github-runner<br>deploy-stacks"]
    end
    komodo["Komodo Core<br>Stacks from komodo/resources.toml"]
    clone[("repo clone<br>/mnt/apps/scripts/nas")]
    cron["NAS systemd timers"]
    nasstacks["NAS stacks<br>via nas-periphery"]
    nasos["NAS NixOS config<br>nas-host-deploy, :40"]
  end

  microstacks["micro VPS stacks<br>via micro-vps-periphery"]
  a1stacks["A1 stacks<br>via a1-vps-periphery"]
  a1os["A1 NixOS config<br>a1-host-deploy, :45"]

  author --> pr
  renovate --> pr
  pr --> gates
  gates -->|"Renovate bump, green:<br>stack image, flake.lock"| sweep
  gates -->|"everything else"| byhand
  sweep --> mainb
  byhand --> mainb
  mainb -.->|"push touching stacks/**"| runner
  runner -.->|"DeployStack per changed stack,<br>a filtered sync for a new one"| komodo
  mainb -->|"git pull on each deploy"| komodo
  komodo --> nasstacks
  komodo -->|"periphery over the tailnet"| microstacks
  komodo -->|"periphery over the tailnet"| a1stacks
  runner -.->|"unhealthy: rollback commit"| mainb
  runner -.->|"green deploy of a sweep merge:<br>next sweep run"| sweep
  komodo -.->|"deploy-runner, between jobs"| runner
  mainb -->|"git pull every 15 min"| clone
  clone -->|"timer scripts"| cron
  clone -->|"nixos-rebuild switch"| nasos
  mainb -->|"own clone, fetched hourly"| a1os
  cron -.->|"dispatch: Renovate, sweep,<br>health check, probes"| github
  author --> workstation
  vault --> workstation
  workstation -->|"stack env as Variables"| komodo
```

- **Renovate raises every image bump; nothing merges one blind.** Each stack PR gets an image-delta
  check and a Claude risk verdict (`renovate-review`), and the morning sweep merges a PR when
  it is green (a no-op or `RISK: LOW`) and leaves a red one alone — scheduled-tasks.md → Renovate.
- **The two NixOS hosts deploy themselves from `main`.** The weekly Renovate `flake.lock` PR is how
  their packages move; a new NixOS release is red and done by hand
  (os-updates).
- **Self-built images** (`nas-caddy`, `nas-jellyfin`, the A1's Tor bridges) are built from their
  `stacks/<name>/Dockerfile` by GitHub-hosted workflows and pushed to ghcr.io. Only `main` pushes;
  a new build reaches a host when its compose pin moves in a pull request.
- **`deploy-stacks` deploys only the stacks whose folder changed**, through Komodo. It creates a new
  owned stack first, checks the containers, and rolls a stack back if it comes up unhealthy. It never
  tears one down — deploy-stacks. Komodo's hourly
  `reconcile-owned` Procedure deploys anything a lost run left behind.
- **`komodo/resources.toml` picks the host**, one `server` per Stack.
- **Some folders sit outside this path**:
  - The four peripheries, applied by the hourly NAS timer `nas-periphery-update` over SSH (periphery-auto-apply), because a control plane cannot redeploy the transport it deploys through.
  - `komodo`, which Komodo's `deploy-komodo` Procedure deploys hourly, because Core cannot be
    deployed by a CI job that talks to Core.
  - `github-runner`, which Komodo's `deploy-runner` Procedure deploys between jobs, because no job
    may recreate the runner it runs on.
- **Config that is not compose reaches the host by `git pull`.**
  - Container config comes from Komodo's clone, which each deploy pulls: the Caddyfile, the
    Authentik blueprints, the observability config and `files`' `config.yaml`. The `caddy` Stack's
    `post_deploy` reloads Caddy ([caddy.md](services/caddy.md)).
  - The host timers' scripts alone come from the NAS clone at `/mnt/apps/scripts/nas`, which fast-forwards
    every 15 minutes (nas-repo-autopull).
- **Secrets never pass through CI.** Per-stack env lives age-encrypted in `secrets.enc/` and reaches
  Komodo's Variables from a workstation — secret-sync.
- **Pull-request jobs run on GitHub-hosted runners only.** The self-hosted runner in the NAS's VM takes
  just the jobs that need the LAN — deploys, the health check, the deploy-state probe — so a pull
  request never executes on the host.

## 6. Backups and watchdogs

```mermaid
flowchart LR
  subgraph nashost["NAS"]
    apps[("apps pool<br>1 NVMe, no redundancy<br>config + databases")]
    data[("data pool<br>2 × 4 TB HDD mirror<br>photos · documents · SMB · media")]
    snaps["sanoid snapshots<br>apps every 4 h, data daily"]
    replica[("replica pool<br>1 × 128 GB SATA SSD<br>copy of apps")]
    dumps["DB dumps 02:30<br>containers labelled nas.backup.dump"]
    a1sync["A1 file sync 02:00<br>rsync, read-only keys"]
    chain["restic 03:00<br>from a ZFS snapshot, encrypted"]
    health["health check 06:30<br>on the self-hosted runner"]
  end

  subgraph a1host["Oracle A1"]
    kumaext["Uptime Kuma<br>external watchdog"]
  end

  microhost["Oracle AMD micro"]
  hetzner[("Hetzner Storage Box")]
  mail(["email"])
  hc["healthchecks.io"]
  publicurls(["public URLs"])

  apps --> snaps
  data --> snaps
  snaps -->|"syncoid every 4 h<br>apps snapshots, not docker"| replica
  dumps -->|"into apps datasets"| apps
  kumaext -->|"monitor database"| a1sync
  a1sync -->|"apps/a1-matrix"| apps
  apps -->|"every dataset but docker"| chain
  data -->|"immich · smb_share · backups<br>(not media, not ROMs)"| chain
  chain --> hetzner
  chain -.->|"on failure"| mail
  dumps -.->|"on failure"| mail
  health -.->|"red run"| mail
  dumps -.->|"success heartbeat"| kumaext
  a1sync -.->|"success heartbeat"| kumaext
  kumaext -.->|"probes"| publicurls
  nashost -.->|"ping every minute"| hc
  a1host -.->|"ping every minute"| hc
  microhost -.->|"ping every minute"| hc
```

- **Three layers of backup:** local ZFS snapshots for a quick restore, a copy of `apps` on a
  second SSD every 4 hours for losing the NVMe, and a nightly encrypted push to a Hetzner Storage
  Box (restic) for losing the machine. The `apps` pool is a single NVMe with no redundancy, which is
  why all of it is snapshotted, copied locally and backed up offsite — storage.md,
  local replica, backup.
- **Databases are dumped, not just snapshotted.** Every container labelled `nas.backup.dump=true` is
  discovered and dumped, on the NAS and on the A1, into a dataset restic then carries offsite —
  postgres-dump.
- **The nightly order is deliberate:** snapshots 00:00 UTC, A1 file sync 02:00,
  dumps 02:30, restic 03:00 — scheduled-tasks.md.
- **Something outside the house notices when everything inside it is down.** Each host pings
  healthchecks.io every minute, the A1's Uptime Kuma probes the public URLs and receives the backup
  jobs' heartbeats, and a failed backup or health check sends an email —
  external-heartbeat.

## Keeping this current

Update the matching diagram in the same change when you add or remove a stack, change how traffic
reaches a service, or change the deploy or backup path. The diagrams name stacks and hosts, never
image versions, and carry only the ports and addresses that identify a path — so a Renovate bump
never touches this file.
