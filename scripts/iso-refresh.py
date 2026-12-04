#!/usr/bin/env python3
"""Keep /mnt/data/isos stocked with the newest installer and rescue images, checksum-verified.

Each SOURCES entry resolves the upstream's current file, URL and SHA256; a changed one is downloaded,
verified and swapped in, and the file it supersedes is removed. Windows cannot be fetched by a
script (Microsoft's download API rejects it), so it is notify-and-verify: see windows().
Docs: docs/runbooks/setup-operations/iso-library.md

Usage: iso-refresh.py [--dry-run] [source ...]
"""
import bz2
import functools
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(os.environ.get("ISO_ROOT", "/mnt/data/isos"))
REPO = Path(os.environ.get("ISO_REPO", "/mnt/apps/scripts/nas"))
STATE = ROOT / ".iso-refresh.json"
UA = "Mozilla/5.0 (X11; Linux x86_64; rv:140.0) Gecko/20100101 Firefox/140.0"
# Since 2026-11 SourceForge 403s a browser UA with no browser behind it and redirects a tool UA to a mirror.
TOOL_UA = "nas-iso-refresh/1 (Python-urllib)"
MS_PAGE = "https://www.microsoft.com/en-us/software-download/windows11"
WINDOWS_LANGS = {"German": "German", "English": "English", "English International": "English"}

DRY = "--dry-run" in sys.argv
ONLY = [a for a in sys.argv[1:] if not a.startswith("-")]
problems = []


def log(msg):
    print(msg, flush=True)


def problem(msg):
    log(f"WARN: {msg}")
    problems.append(msg)


def request(url, method="GET"):
    host = urllib.parse.urlsplit(url).hostname or ""
    ua = TOOL_UA if host == "sourceforge.net" or host.endswith(".sourceforge.net") else UA
    return urllib.request.urlopen(urllib.request.Request(url, method=method, headers={"User-Agent": ua}), timeout=60)


def get(url):
    with request(url) as r:
        return r.read().decode("utf-8", "replace")


def final_url(url):
    with request(url) as r:  # GET, not HEAD: some mirrors answer HEAD differently
        return r.geturl()


def vkey(name):
    return tuple(int(n) for n in re.findall(r"\d+", name))


def sums(text, section=None):
    """{filename: sha256} from a sha256sum file; section picks '### SHA256SUMS' out of a multi-hash file."""
    out, active = {}, section is None
    for line in text.splitlines():
        if line.startswith("###"):
            active = section is None or section in line
            continue
        m = re.match(r"^([0-9a-fA-F]{64})\s+\*?(\S+)$", line.strip())
        if active and m:
            out[m.group(2)] = m.group(1).lower()
    return out


def newest(names, pattern):
    """Highest version among names matching pattern; its first group is the version (else the name)."""
    hits = {n: m for n in names if (m := re.fullmatch(pattern, n))}
    if not hits:
        raise RuntimeError(f"nothing matches {pattern}")
    return max(hits, key=lambda n: vkey(hits[n].group(1) or "") if hits[n].re.groups else vkey(n))


def image(file, url, sha256=None, check=None, unzip=None, local=False):
    """local: url is a /nix/store path Nix has already verified, copied instead of downloaded."""
    return {"file": file, "url": url, "sha256": sha256, "check": check, "unzip": unzip, "local": local}


# --- resolvers -------------------------------------------------------------------------------


@functools.cache
def ubuntu_lts():
    """(version, codename) of the newest supported LTS, e.g. ('26.04', 'resolute')."""
    best = None
    for block in get("https://changelogs.ubuntu.com/meta-release-lts").split("\n\n"):
        f = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line)
        if f.get("Supported") == "1" and "Version" in f:
            v = ".".join(f["Version"].split()[0].split(".")[:2])
            if best is None or vkey(v) > vkey(best[0]):
                best = (v, f["Dist"])
    return best


def from_sums(base, pattern, sums_name="SHA256SUMS", section=None):
    s = sums(get(base + sums_name), section)
    f = newest(s, pattern)
    return image(f, base + f, s[f])


def ubuntu(kind):
    v, _ = ubuntu_lts()
    return from_sums(f"https://releases.ubuntu.com/{v}/", rf"ubuntu-({re.escape(v)}(?:\.\d+)?)-{kind}-amd64\.iso")


def ubuntu_cloud():
    v, _ = ubuntu_lts()
    base = f"https://cloud-images.ubuntu.com/releases/{v}/release/"
    f = f"ubuntu-{v}-server-cloudimg-amd64.img"
    return image(f, base + f, sums(get(base + "SHA256SUMS"))[f])


def nixos():
    m = re.search(r"nixos-(\d+\.\d+)", (REPO / "flake.nix").read_text())  # the release the NAS runs
    url = final_url(f"https://channels.nixos.org/nixos-{m.group(1)}/latest-nixos-minimal-x86_64-linux.iso")
    sha, name = get(url + ".sha256").split()
    return image(name, url, sha.lower())


def raspios():
    url = final_url("https://downloads.raspberrypi.com/raspios_lite_arm64_latest")
    sha, name = get("https://downloads.raspberrypi.com/raspios_lite_arm64_latest.sha256").split()
    if name != url.rsplit("/", 1)[1]:
        raise RuntimeError(f"checksum is for {name}, latest is {url}")
    return image(name, url, sha.lower())


def steamos():
    url = final_url("https://steamdeck-images.steamos.cloud/recovery/steamdeck-repair-latest.img.bz2")
    return image(url.rsplit("/", 1)[1], url, check="bz2")  # Valve publishes no checksum


def systemrescue():
    v = newest(re.findall(r"systemrescue-([\d.]+)-amd64\.iso", get("https://www.system-rescue.org/Download/")), r"[\d.]+")
    url = f"https://fastly-cdn.system-rescue.org/releases/{v}/systemrescue-{v}-amd64.iso"
    return image(url.rsplit("/", 1)[1], url, get(url + ".sha256").split()[0].lower())


def sourceforge_live(checksums, project, folder, stem):
    s = sums(get(checksums), "SHA256SUMS")
    f = newest(s, rf"{stem}-(.+)-amd64\.iso")
    v = re.fullmatch(rf"{stem}-(.+)-amd64\.iso", f).group(1)
    return image(f, f"https://downloads.sourceforge.net/project/{project}/{folder}/{v}/{f}", s[f])


def memtest():
    v = newest(re.findall(r"/download/v([\d.]+)/", get("https://memtest.org/")), r"[\d.]+")
    base = f"https://memtest.org/download/v{v}/"
    z = f"mt86plus_{v}_x86_64.iso.zip"
    return image(z[: -len(".zip")], base + z, sums(get(base + "sha256sum.txt"))[f"v{v}/{z}"], unzip=True)


def github(repo, pattern):
    """Newest asset of the latest release matching pattern; GitHub's own digest is the checksum."""
    with request(f"https://api.github.com/repos/{repo}/releases/latest") as r:
        assets = {a["name"]: a for a in json.load(r)["assets"]}
    f = newest(assets, pattern)
    return image(f, assets[f]["browser_download_url"], assets[f]["digest"].removeprefix("sha256:"))


def hirens():
    page = get("https://www.hirensbootcd.org/download/")
    url = re.search(r'href="(https://[^"]+/HBCD_PE_x64\.iso)"', page).group(1)
    shas = set(re.findall(r"\b[0-9a-fA-F]{64}\b", page))
    if len(shas) != 1:
        raise RuntimeError(f"expected one SHA256 on the download page, found {len(shas)}")
    return image("HBCD_PE_x64.iso", url, shas.pop().lower())


def mint():
    base = "https://mirrors.edge.kernel.org/linuxmint/stable/"
    v = newest(re.findall(r'href="(\d+(?:\.\d+)?)/"', get(base)), r"([\d.]+)")
    return from_sums(f"{base}{v}/", rf"linuxmint-({re.escape(v)})-cinnamon-64bit\.iso", "sha256sum.txt")


def bazzite():
    url = "https://download.bazzite.gg/bazzite-stable-amd64.iso"  # AMD/Intel GPUs; the PC has an RX 7800 XT
    return image("bazzite-stable-amd64.iso", url, get(url + "-CHECKSUM").split()[0].lower())


def virtio_win():
    """fedorapeople.org blocks scripts (Anubis); nixpkgs pins the ISO's hash and cache.nixos.org serves it."""
    def nix(*args):  # the flake's pinned nixpkgs, so the version moves with flake.lock
        cmd = ["nix", "--extra-experimental-features", "nix-command flakes", *args, "--inputs-from", str(REPO)]
        return subprocess.run(cmd, capture_output=True, text=True, check=True).stdout.strip()

    version = nix("eval", "--raw", "nixpkgs#virtio-win.version")
    if DRY:
        return image(f"virtio-win-{version}.iso", f"nixpkgs#virtio-win.src {version}")
    path = nix("build", "--no-link", "--print-out-paths", "nixpkgs#virtio-win.src")
    return image(f"virtio-win-{version}.iso", path, local=True)


# name: (folder, what it is for, resolver)
SOURCES = {
    "ubuntu-desktop": ("linux", "Ubuntu LTS desktop installer (laptop)", lambda: ubuntu("desktop")),
    "ubuntu-server": ("linux", "Ubuntu LTS server installer", lambda: ubuntu("live-server")),
    "nixos-minimal": ("linux", "NixOS minimal installer, the NAS's release", nixos),
    "debian-netinst": ("linux", "Debian stable network installer", lambda: from_sums(
        "https://cdimage.debian.org/debian-cd/current/amd64/iso-cd/", r"debian-([\d.]+)-amd64-netinst\.iso")),
    "linuxmint": ("linux", "Linux Mint Cinnamon: the easiest Linux for non-technical users", mint),
    "bazzite": ("linux", "Bazzite (AMD/Intel GPU): SteamOS-like gaming Linux for the PC", bazzite),
    "netboot-xyz": ("linux", "netboot.xyz: boot menu that installs almost any OS over the internet", lambda: github(
        "netbootxyz/netboot.xyz", r"netboot\.xyz\.iso")),
    "proxmox-ve": ("vm", "Proxmox VE installer", lambda: from_sums(
        "https://enterprise.proxmox.com/iso/", r"proxmox-ve_([\d.]+-\d+)\.iso")),
    "proxmox-backup-server": ("vm", "Proxmox Backup Server installer", lambda: from_sums(
        "https://enterprise.proxmox.com/iso/", r"proxmox-backup-server_([\d.]+-\d+)\.iso")),
    "virtio-win": ("vm", "VirtIO drivers for Windows VMs (attach as 2nd CD during setup)", virtio_win),
    "ubuntu-cloud": ("vm", "Ubuntu LTS cloud image (qcow2) for VMs", ubuntu_cloud),
    "raspios-lite": ("devices", "Raspberry Pi OS Lite 64-bit (flash with Raspberry Pi Imager)", raspios),
    "steamos-recovery": ("devices", "Steam Deck recovery image (flash with Rufus/balenaEtcher)", steamos),
    "systemrescue": ("rescue", "SystemRescue: all-round Linux rescue system", systemrescue),
    "clonezilla": ("rescue", "Clonezilla: whole-disk image and restore", lambda: sourceforge_live(
        "https://clonezilla.org/downloads/stable/data/CHECKSUMS.TXT", "clonezilla", "clonezilla_live_stable", "clonezilla-live")),
    "gparted": ("rescue", "GParted Live: partition editor", lambda: sourceforge_live(
        "https://gparted.org/gparted-live/stable/CHECKSUMS.TXT", "gparted", "gparted-live-stable", "gparted-live")),
    "rescuezilla": ("rescue", "Rescuezilla: Clonezilla with a graphical interface", lambda: github(
        "rescuezilla/rescuezilla", rf"rescuezilla-([\d.]+)-64bit\.{ubuntu_lts()[1]}\.iso")),
    "hirens": ("rescue", "Hiren's BootCD PE: Windows rescue (passwords, boot repair, data recovery)", hirens),
    "memtest86plus": ("rescue", "Memtest86+: RAM test", memtest),
    "shredos": ("rescue", "ShredOS: securely wipe disks before selling them (USB image)", lambda: github(
        "PartialVolume/shredos.x86_64", r"shredos-.+_x86-64_v[\d.]+_\d{8}\.img")),
}

# --- download --------------------------------------------------------------------------------


def load_state():
    try:
        return json.loads(STATE.read_text())
    except FileNotFoundError:
        return {}


def save_state(state):
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True))
    tmp.replace(STATE)


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def write_sidecar(path, sha):
    path.with_name(path.name + ".sha256").write_text(f"{sha}  {path.name}\n")


def remove(path):
    for p in (path, path.with_name(path.name + ".sha256")):
        p.unlink(missing_ok=True)


def download(url, dest):
    """Stream url to dest, return its sha256. Three attempts."""
    for attempt in range(1, 4):
        try:
            h = hashlib.sha256()
            with request(url) as r, open(dest, "wb") as f:
                size = int(r.headers.get("Content-Length") or 0)
                if size and shutil.disk_usage(dest.parent).free < size:
                    raise RuntimeError(f"needs {size >> 20} MiB, quota/pool has less free")
                got = 0
                while chunk := r.read(1 << 20):
                    f.write(chunk)
                    h.update(chunk)
                    got += len(chunk)
            if size and got != size:
                raise RuntimeError(f"short read: {got} of {size} bytes")
            return h.hexdigest()
        except Exception as e:
            dest.unlink(missing_ok=True)
            if attempt == 3:
                raise
            log(f"  attempt {attempt} failed ({e}), retrying")
            time.sleep(30 * attempt)


def check_bz2(path):
    """Decompress to nowhere: bz2's block CRCs stand in for the checksum Valve does not publish."""
    with bz2.open(path, "rb") as f:  # bz2.open handles multi-stream files, a bare decompressor does not
        while f.read(1 << 24):
            pass


def refresh(name, folder, state):
    img = SOURCES[name][2]()
    ident = img["sha256"] or img["url"]  # no checksum upstream: a new URL is a new release
    folder_path = ROOT / folder
    dest = folder_path / img["file"]
    cur = state.get(name, {})
    if cur.get("ident") == ident and dest.exists():
        log(f"{name}: current ({img['file']})")
        return
    log(f"{name}: {cur.get('file', 'none')} -> {img['file']}")
    if DRY:
        return
    folder_path.mkdir(exist_ok=True)
    part = folder_path / f".{name}.part"
    if img["local"]:
        shutil.copyfile(img["url"], part)  # plain copy: the store path's mode is read-only
        got = sha256_file(part)
    else:
        got = download(img["url"], part)
    if img["sha256"] and got != img["sha256"]:
        part.unlink()
        raise RuntimeError(f"sha256 mismatch: got {got}, upstream says {img['sha256']}")
    if img["check"] == "bz2":
        check_bz2(part)
    if img["unzip"]:
        with zipfile.ZipFile(part) as z:
            member = [n for n in z.namelist() if n.endswith(".iso")]
            if len(member) != 1:
                raise RuntimeError(f"expected one .iso in the zip, found {member}")
            with z.open(member[0]) as src, open(dest, "wb") as out:
                shutil.copyfileobj(src, out, 1 << 20)
        part.unlink()
        got = sha256_file(dest)
    else:
        part.replace(dest)
    write_sidecar(dest, got)
    old = cur.get("file") and folder_path / cur["file"]
    if old and old != dest:
        remove(old)
    state[name] = {"file": img["file"], "ident": ident, "sha256": got, "updated": time.strftime("%Y-%m-%d")}
    save_state(state)
    log(f"{name}: installed {img['file']}")


# --- windows ---------------------------------------------------------------------------------


def notify(subject, body):
    log(f"NOTIFY: {subject}\n{body}")
    if not DRY:
        subprocess.run(["nas-notify", "-s", subject], input=body, text=True, check=False)


def windows(state):
    """Match ISOs dropped into windows/ against Microsoft's published hashes; ask for missing ones."""
    page = get(MS_PAGE)
    published = {}  # sha256 -> language we keep, for the languages in WINDOWS_LANGS
    for label, sha in re.findall(r"<td>\s*([^<]+?)\s+64-bit\s*</td>\s*<td>\s*([0-9A-Fa-f]{64})", page):
        if label in WINDOWS_LANGS:
            published[sha.lower()] = WINDOWS_LANGS[label]
    if not published:
        raise RuntimeError("no German/English hashes found on the download page (layout changed?)")
    m = re.search(r"Version\s+(\d{2}H\d)", page)
    release = m.group(1) if m else "current"
    folder = ROOT / "windows"
    win = state.setdefault("windows", {"hashes": {}, "files": {}})
    hashes = win["hashes"]  # "name|size|mtime" -> sha256, so a 7 GB ISO is hashed once

    have = {}
    for p in sorted(folder.glob("*.iso")) if folder.exists() else []:
        st = p.stat()
        key = f"{p.name}|{st.st_size}|{st.st_mtime_ns}"
        if key not in hashes:
            log(f"windows: hashing {p.name}")
            hashes[key] = sha256_file(p)
        sha = hashes[key]
        lang = published.get(sha)
        if lang is None:
            if p.name not in win["files"].values():
                problem(f"windows/{p.name} matches no German/English hash Microsoft publishes for {release}")
            continue
        want = f"Win11_{release}_{lang}_x64.iso"
        if not DRY:
            if p.name != want:
                p = p.replace(folder / want)  # rename keeps size and mtime, so the cache key carries over
                hashes[f"{want}|{st.st_size}|{st.st_mtime_ns}"] = sha
            write_sidecar(p, sha)
        have[lang] = p.name

    for lang, name in have.items():  # a verified newer copy supersedes the old one
        old = win["files"].get(lang)
        if old and old != name and not DRY:
            remove(folder / old)
            log(f"windows: removed superseded {old}")
        win["files"][lang] = name
    win["hashes"] = {k: v for k, v in hashes.items() if (folder / k.split("|")[0]).exists()}

    missing = sorted({*published.values()} - set(have))
    sig = ",".join(sorted(published))
    if missing and win.get("notified") != sig:
        notify(
            f"Windows 11 {release}: download needed ({', '.join(missing)})",
            f"Microsoft has a Windows 11 {release} ISO the NAS does not hold yet: {', '.join(missing)}.\n"
            f"1. Open {MS_PAGE}\n"
            f"2. 'Download Windows 11 Disk Image (ISO) for x64 devices' -> Windows 11 (multi-edition ISO)\n"
            f"3. Pick the language, download, copy into \\\\truenas\\isos\\windows\\ (any file name).\n"
            f"The next weekly run (or: sudo systemctl start nas-iso-refresh) verifies it against "
            f"Microsoft's SHA256, renames it and deletes the old build.",
        )
        win["notified"] = sig
    elif not missing:
        log(f"windows: current ({', '.join(sorted(have.values()))})")
    if not DRY:
        save_state(state)
    return release, missing


# --- index -----------------------------------------------------------------------------------


def write_readme(state, win_status):
    lines = [
        "ISO library - kept current automatically by the NAS (weekly, nas-iso-refresh).",
        "Every file has a .sha256 next to it. Do not rename or move the files: the next run would",
        "download them again. Your own files in other folders are left alone.",
        "",
    ]
    for name, (folder, what, _) in SOURCES.items():
        s = state.get(name)
        where = f"{folder}/{s['file']}  ({s['updated']})" if s else f"{folder}/  (not downloaded yet)"
        lines.append(f"{what}\n    {where}")
    release, missing = win_status
    files = state.get("windows", {}).get("files", {})
    lines.append("Windows 11 Home/Pro (multi-edition, the key decides the edition)")
    for lang in sorted(set(WINDOWS_LANGS.values())):
        lines.append(f"    windows/{files[lang]}" if lang in files and lang not in missing
                     else f"    {lang}: {release} missing - download from Microsoft into windows/")
    text = "\n".join(lines) + "\n"
    readme = ROOT / "README.txt"
    if not readme.exists() or readme.read_text() != text:
        readme.write_text(text, newline="\r\n")  # read on Windows, through the share


def main():
    state = load_state()
    for name, (folder, _, _) in SOURCES.items():
        if ONLY and name not in ONLY:
            continue
        try:
            refresh(name, folder, state)
        except Exception as e:
            problem(f"{name}: {e}")
    win_status = ("current", [])
    if not ONLY or "windows" in ONLY:
        try:
            win_status = windows(state)
        except Exception as e:
            problem(f"windows: {e}")
    if not DRY and not ONLY:
        write_readme(state, win_status)
    if problems:
        log("FAILED:\n  " + "\n  ".join(problems))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
