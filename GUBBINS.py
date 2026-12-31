#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = [
#   "textual>=8,<9",
#   "zstandard>=0.22",
#   "cryptography>=42",
# ]
# ///
"""
GUBBINS — Git Upload of Bot Brains, Instructions, Notes & Settings.

Backs up and restores Claude and Claude Code state with git.

Marc C. Deller, D.Phil. · marcdeller.com · mdeller.com · marc@marcdeller.com

The app and your backups live in separate git repos. This script sits in the app
folder (which can be public); backups go to a private repo of their own, by default
the folder GUBBINS-backup next to the app folder. Use --repo PATH or the environment
variable GUBBINS_REPO to put it somewhere else. GUBBINS refuses to back up into the
app folder, and refuses to back up or push when the backup repo's GitHub remote is
public or cannot be confirmed private.

    uv run GUBBINS.py                 open the dashboard
    uv run GUBBINS.py --auto          back up the saved selection, no interface
    uv run GUBBINS.py --list          show what each source contains
    uv run GUBBINS.py --restore --yes restore everything in the repo
    uv run GUBBINS.py --install-schedule / --remove-schedule

    uv run GUBBINS.py --repo PATH           use another backup repo

What it stores, under backup/ in the backup repo:
  * small files as plain copies, so git diffs stay readable
  * transcripts and any file over 50 MB as 64 MiB slices, each zstd-compressed,
    so every piece stays under GitHub's 100 MB limit and unchanged slices are
    stored once
  * logins, tokens and keys only when you switch that source on, encrypted with
    AES-256-GCM under a passphrase (scrypt). Without the passphrase they cannot
    be restored.
"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import fnmatch
import getpass
import hashlib
import hmac as hmac_mod
import json
import math
import os
import plistlib
import re
import shutil
import socket
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

import zstandard
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

# ───────────────────────────── constants ─────────────────────────────
APP_NAME = "GUBBINS"
VERSION = "1.4"               # major.minor; packaging/build_dmg.sh adds one to the minor on each build
TAGLINE = "Git Upload of Bot Brains, Instructions, Notes & Settings"
BRAND_NAME = "Marc C. Deller, D.Phil."
BRAND_SITES = ["marcdeller.com", "mdeller.com"]
BRAND_EMAIL = "marc@marcdeller.com"
BLUE, BLUE_DARK, BLUE_LIGHT = "#1e73be", "#155a9c", "#4a9fd4"
GREEN, ORANGE, PURPLE, AMBER = "#00d084", "#ff6900", "#9b51e0", "#fcb900"

HOME = Path(os.environ.get("GUBBINS_HOME") or Path.home())
ROOTS = {
    "claude": HOME / ".claude",
    "desktop": HOME / "Library" / "Application Support" / "Claude",
    "home": HOME,
}
APP_DIR = Path(__file__).resolve().parent
REPO = Path(os.environ.get("GUBBINS_REPO") or APP_DIR.parent / "GUBBINS-backup").expanduser().resolve()
# Tools GUBBINS fetches for itself (the GitHub CLI) live here. It goes last on PATH, so a copy
# you installed yourself always wins.
TOOLS_DIR = Path(os.environ.get("GUBBINS_TOOLS") or Path.home() / ".local" / "share" / "gubbins" / "bin")
os.environ["PATH"] = os.pathsep.join(filter(None, [os.environ.get("PATH", ""), str(TOOLS_DIR)]))
CHUNK = 64 * 1024 * 1024          # raw slice size before compression
BIG = 50 * 1024 * 1024            # files above this are always sliced
BATCH = 400 * 1024 * 1024         # most new data per commit (GitHub rejects pushes over 2 GB)
REPO_SOFT_LIMIT = 5 * 1024**3     # GitHub's recommended ceiling, used for the meter
ZSTD_LEVEL = 9
KEYCHAIN_PASS_SERVICE = "gubbins-backup"
LAUNCHD_LABEL = "com.marcdeller.gubbins"
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", ".trash"}
SKIP_NAMES = {".DS_Store"}
SECRET_PATTERNS = [
    (re.compile(rb"sk-ant-[A-Za-z0-9_\-]{20,}"), "Anthropic key"),
    (re.compile(rb"gh[pousr]_[A-Za-z0-9]{30,}"), "GitHub token"),
    (re.compile(rb"github_pat_[A-Za-z0-9_]{30,}"), "GitHub token"),
    (re.compile(rb"AKIA[0-9A-Z]{16}"), "AWS key"),
    (re.compile(rb"xox[baprs]-[A-Za-z0-9\-]{10,}"), "Slack token"),
    (re.compile(rb"-----BEGIN [A-Z ]*PRIVATE KEY-----"), "private key"),
]


@dataclass(frozen=True)
class Group:
    id: str
    label: str
    desc: str
    include: tuple            # of (root, glob pattern relative to that root)
    exclude: tuple = ()       # fnmatch patterns on the relative path
    pack: bool = False        # always slice and compress
    archive: bool = False     # keep in the backup after the original is deleted
    secret: bool = False      # encrypt
    default: bool = True
    keychain: tuple = ()      # macOS Keychain services (secret groups only)


GROUPS: dict[str, Group] = {g.id: g for g in [
    Group("settings", "Settings and instructions",
          "Claude Code settings, global CLAUDE.md, keybindings, agents, commands, hooks, rules.",
          (("claude", "settings.json"), ("claude", "settings.local.json"), ("claude", "CLAUDE.md"),
           ("claude", "keybindings.json"), ("claude", "agents"), ("claude", "commands"),
           ("claude", "hooks"), ("claude", "rules"), ("claude", "output-styles"), ("claude", "themes"))),
    Group("plugins", "Plugin lists and plugin data",
          "Which plugins and marketplaces are installed, synced plugins and their saved data. "
          "Marketplace clones and caches are left out; they download again.",
          (("claude", "plugins/installed_plugins.json"), ("claude", "plugins/known_marketplaces.json"),
           ("claude", "plugins/synced"), ("claude", "plugins/data"), ("claude", "plugins/store"))),
    Group("skills", "Skills", "Everything under ~/.claude/skills.", (("claude", "skills"),)),
    Group("memory", "Project memory",
          "The memory folder of every project. These live outside the project repos.",
          (("claude", "projects/*/memory"),)),
    Group("transcripts", "Transcripts",
          "Every session transcript and its tool results. Sliced and compressed.",
          (("claude", "projects"),), exclude=("projects/*/memory/*",), pack=True, archive=True),
    Group("history", "History, checkpoints and uploads",
          "Prompt history, file checkpoints, plans, pinned jobs, uploads and small state files.",
          (("claude", "history.jsonl"), ("claude", "file-history"), ("claude", "plans"),
           ("claude", "jobs"), ("claude", "uploads"), ("claude", "state"),
           ("claude", "cc-plugin-buddy"), ("claude", "stats-cache.json")), archive=True),
    Group("desktop", "Desktop app settings",
          "Claude desktop app preferences, plugin list, scheduled-task grants and worktree list.",
          (("desktop", "Preferences"), ("desktop", "plugin-list"), ("desktop", "git-worktrees.json"),
           ("desktop", "artifact-apps-installed.json"), ("desktop", "scheduled-task-grants"),
           ("desktop", "cowork-*.json"), ("desktop", "extensions-blocklist.json"),
           ("desktop", "Claude Extensions"), ("desktop", "Claude Extensions Settings"))),
    Group("desktop_sessions", "Desktop app sessions",
          "Sessions the desktop app keeps for Claude Code and Cowork.",
          (("desktop", "claude-code-sessions"), ("desktop", "local-agent-mode-sessions")), archive=True),
    Group("secrets", "Logins, tokens and keys (encrypted)",
          "~/.claude.json and its backups, desktop app config (may hold MCP keys and the login "
          "cache), and the Claude entries in the macOS Keychain. Encrypted with your passphrase. "
          "Per-session runtime keys are left out; they are useless after a restart.",
          (("home", ".claude.json"), ("claude", "backups"), ("claude", ".credentials.json"),
           ("claude", "mcp-needs-auth-cache.json"), ("desktop", "claude_desktop_config.json"),
           ("desktop", "config.json"), ("desktop", "cli-session-handles.key"),
           ("desktop", "ant-did"), ("desktop", "ant-device-registry.json")),
          secret=True, default=False,
          keychain=("Claude Code-credentials", "Claude Safe Storage")),
]}
EXTRAS = Group("extras", "Extra folders you added", "Files and folders you picked yourself.", ())


# ───────────────────────────── helpers ─────────────────────────────
def human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if abs(n) < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit in ("B", "KB") else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


def now_iso() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def run(cmd: list[str], cwd: Path | None = None, inp: bytes | None = None, timeout: float | None = None):
    return subprocess.run(cmd, cwd=cwd, input=inp, capture_output=True, timeout=timeout)


def git(*args: str, inp: bytes | None = None):
    return run(["git", "--literal-pathspecs", *args], cwd=REPO, inp=inp)


def dir_size(path: Path) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.lstat(os.path.join(root, name)).st_size
            except OSError:
                pass
    return total


def load_json(path: Path, default):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default


def save_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=1, sort_keys=True) + "\n")
    os.replace(tmp, path)


def load_config() -> dict:
    cfg = load_json(REPO / "config.json", {})
    cfg.setdefault("groups", [g.id for g in GROUPS.values() if g.default])
    cfg.setdefault("extras", [])
    return cfg


def group_for(gid: str, cfg: dict) -> Group | None:
    if gid == "extras":
        return Group("extras", EXTRAS.label, EXTRAS.desc,
                     tuple(("home", e) for e in cfg.get("extras", [])), archive=True)
    return GROUPS.get(gid)


def all_groups(cfg: dict) -> list[Group]:
    out = list(GROUPS.values())
    if cfg.get("extras"):
        out.append(group_for("extras", cfg))
    return out


def iter_files(g: Group):
    """Yield (root, rel, path) for every regular file in a group."""
    seen = set()
    for root, pattern in g.include:
        base = ROOTS[root]
        try:
            matches = sorted(base.glob(pattern))
        except (OSError, ValueError):
            continue
        for match in matches:
            if match.is_symlink():
                continue
            if match.is_file():
                cands = [match]
            elif match.is_dir():
                cands = []
                for dpath, dnames, fnames in os.walk(match):
                    dnames[:] = sorted(d for d in dnames if d not in SKIP_DIRS)
                    cands.extend(Path(dpath) / f for f in sorted(fnames))
            else:
                continue
            for f in cands:
                if f.name in SKIP_NAMES or f.is_symlink() or not f.is_file():
                    continue
                rel = f.relative_to(base).as_posix()
                if any(fnmatch.fnmatch(rel, x) for x in g.exclude) or (root, rel) in seen:
                    continue
                seen.add((root, rel))
                yield root, rel, f


@dataclass
class GroupStat:
    count: int = 0
    size: int = 0
    largest: int = 0
    largest_name: str = ""
    new: int = 0              # not in the backup yet
    changed: int = 0          # size or time differs from the backup
    pending: int = 0          # bytes in new and changed files
    removed: int = 0          # in the backup, no longer on disk
    items: list = field(default_factory=list)   # (size, key, "new" | "changed"), largest first


PLAN_KEEP = 60                # most files listed per source in the "Next backup" panel


def scan(cfg: dict, known: dict | None = None) -> dict[str, GroupStat]:
    """Count every source and, given the manifest's files, work out what the next backup will store."""
    known = known or {}
    stats = {}
    for g in all_groups(cfg):
        s = GroupStat()
        seen = set()
        for root, rel, f in iter_files(g):
            try:
                st = f.stat()
            except OSError:
                continue
            size = st.st_size
            s.count += 1
            s.size += size
            if size > s.largest:
                s.largest, s.largest_name = size, rel
            key = f"{root}/{rel}"
            seen.add(key)
            old = known.get(key)
            if old is None or old.get("gone"):
                what = "new"
                s.new += 1
            elif old.get("size") != size or old.get("mtime") != st.st_mtime_ns:
                what = "changed"
                s.changed += 1
            else:
                continue
            s.pending += size
            s.items.append((size, key, what))
        s.removed = sum(1 for k, e in known.items() if e.get("group") == g.id and k not in seen
                        and not e.get("gone") and e.get("kind") != "keychain")
        s.items.sort(reverse=True)
        del s.items[PLAN_KEEP:]
        stats[g.id] = s
    return stats


# ───────────────────────────── encryption ─────────────────────────────
class WrongPassphrase(Exception):
    pass


class Vault:
    """AES-256-GCM with a key derived from a passphrase by scrypt. One salt per repo."""

    def __init__(self, passphrase: str):
        meta_path = REPO / "backup" / "vault.json"
        meta = load_json(meta_path, None)
        salt = base64.b64decode(meta["salt"]) if meta else os.urandom(16)
        self.key = Scrypt(salt=salt, length=32, n=2**15, r=8, p=1).derive(passphrase.encode())
        check = self.mac(b"gubbins-check")
        if meta:
            if not hmac_mod.compare_digest(check, meta["check"]):
                raise WrongPassphrase()
        else:
            save_json(meta_path, {"salt": base64.b64encode(salt).decode(), "check": check,
                                  "kdf": "scrypt n=32768 r=8 p=1", "cipher": "AES-256-GCM"})

    @staticmethod
    def exists() -> bool:
        return (REPO / "backup" / "vault.json").exists()

    def mac(self, data: bytes) -> str:
        return hmac_mod.new(self.key, data, hashlib.sha256).hexdigest()

    def encrypt(self, data: bytes, aad: str) -> bytes:
        nonce = os.urandom(12)
        return b"GUBBN1" + nonce + AESGCM(self.key).encrypt(nonce, data, aad.encode())

    def decrypt(self, blob: bytes, aad: str) -> bytes:
        if blob[:6] != b"GUBBN1":
            raise ValueError("not an encrypted backup file")
        try:
            return AESGCM(self.key).decrypt(blob[6:18], blob[18:], aad.encode())
        except InvalidTag as ex:
            raise ValueError("file is damaged or was encrypted with another passphrase") from ex


def keychain_get(service: str, account: str | None = None, timeout: float = 60):
    """Return (account, secret) for a generic password, or None."""
    cmd = ["security", "find-generic-password", "-s", service]
    if account:
        cmd += ["-a", account]
    try:
        meta = run(cmd, timeout=10)
        if meta.returncode != 0:
            return None
        m = re.search(rb'"acct"<blob>="([^"]*)"', meta.stdout)
        acct = m.group(1).decode() if m else (account or getpass.getuser())
        sec = run(cmd + ["-w"], timeout=timeout)
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return None
    if sec.returncode != 0:
        return None
    return acct, sec.stdout.decode(errors="replace").rstrip("\n")


def keychain_set(service: str, account: str, secret: str) -> bool:
    try:
        r = run(["security", "add-generic-password", "-U", "-s", service, "-a", account, "-w", secret], timeout=30)
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return False
    return r.returncode == 0


def saved_passphrase() -> str | None:
    if os.environ.get("GUBBINS_PASSPHRASE"):
        return os.environ["GUBBINS_PASSPHRASE"]
    got = keychain_get(KEYCHAIN_PASS_SERVICE, getpass.getuser(), timeout=10)
    return got[1] if got else None


# ───────────────────────────── reporter ─────────────────────────────
class Reporter:
    """Plain-text progress, used for scheduled runs and pipes."""

    def log(self, msg: str, level: str = "info") -> None:
        mark = {"ok": "ok  ", "warn": "WARN", "err": "ERR ", "info": "    "}[level]
        print(f"{dt.datetime.now():%H:%M:%S} {mark} {msg}", flush=True)

    def start(self, total: int, label: str) -> None:
        self.log(f"{label}: {human(total)}")

    def advance(self, n: int) -> None:
        pass

    def status(self, text: str) -> None:
        pass

    def done(self) -> None:
        pass


class RichReporter(Reporter):
    """Colored bars for a manual run in a terminal without the dashboard."""

    def __init__(self):
        from rich.console import Console
        from rich.progress import (BarColumn, DownloadColumn, Progress, TextColumn,
                                   TimeRemainingColumn, TransferSpeedColumn)
        self.console = Console()
        self.progress = Progress(TextColumn("[bold]{task.description}"), BarColumn(complete_style=BLUE),
                                 DownloadColumn(), TransferSpeedColumn(), TimeRemainingColumn(),
                                 console=self.console, transient=True)
        self.task = None

    def log(self, msg, level="info"):
        style = {"ok": GREEN, "warn": AMBER, "err": "red", "info": "none"}[level]
        mark = {"ok": "✓", "warn": "!", "err": "✗", "info": "·"}[level]
        self.console.print(f"[{style}]{mark}[/] {msg}", highlight=False)

    def start(self, total, label):
        self.done()
        self.progress.start()
        self.task = self.progress.add_task(label, total=max(total, 1))

    def advance(self, n):
        if self.task is not None:
            self.progress.advance(self.task, n)

    def done(self):
        if self.task is not None:
            self.progress.stop()
            self.progress.remove_task(self.task)
            self.task = None


# ───────────────────────────── engine ─────────────────────────────
@dataclass
class Result:
    changed: int = 0
    removed: int = 0
    skipped: int = 0
    failed: int = 0
    added_bytes: int = 0
    warnings: list = field(default_factory=list)
    pushed: str = "not pushed"
    seconds: float = 0.0


class Engine:
    def __init__(self, rep: Reporter):
        self.rep = rep
        self.bdir = REPO / "backup"
        self.touched: list[tuple[str, int]] = []   # repo-relative path, bytes written
        self.deleted: list[str] = []

    # ── paths ──
    def manifest(self) -> dict:
        return load_json(self.bdir / "manifest.json", {"version": 1, "files": {}})

    def stored_paths(self, key: str, e: dict) -> list[Path]:
        kind = e.get("kind")
        if kind == "plain":
            return [self.bdir / key]
        if kind in ("enc", "keychain"):
            return [self.bdir / (key + ".enc")]
        return [self.bdir / f"{key}.part{i:04d}.zst" for i in range(len(e.get("chunks", [])))]

    def _wrote(self, path: Path) -> None:
        self.touched.append((path.relative_to(REPO).as_posix(), path.stat().st_size))

    def _remove(self, key: str, e: dict) -> None:
        for p in self.stored_paths(key, e):
            if p.exists():
                p.unlink()
                self.deleted.append(p.relative_to(REPO).as_posix())

    # ── storing one file ──
    def store(self, g: Group, key: str, src: Path, st: os.stat_result, old: dict | None,
              vault: Vault | None, res: Result) -> dict:
        size, mtime = st.st_size, st.st_mtime_ns
        kind = "enc" if g.secret else ("chunks" if (g.pack or size > BIG) else "plain")
        e = {"group": g.id, "kind": kind, "size": size, "mtime": mtime, "mode": st.st_mode & 0o777}
        same = bool(old) and old.get("kind") == kind and old.get("size") == size \
            and old.get("mtime") == mtime and not old.get("gone")
        if old and old.get("kind") != kind:
            self._remove(key, old)

        if kind == "plain":
            dest = self.bdir / key
            if same and dest.exists() and dest.stat().st_size == size:
                res.skipped += 1
            else:
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, dest)
                self._wrote(dest)
                res.changed += 1
                self._scan_secret(dest, key, res)
            self.rep.advance(size)

        elif kind == "enc":
            data = src.read_bytes()
            e["sha"] = vault.mac(data)
            dest = self.bdir / (key + ".enc")
            if old and old.get("sha") == e["sha"] and dest.exists():
                res.skipped += 1
            else:
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(vault.encrypt(data, key))
                self._wrote(dest)
                res.changed += 1
            self.rep.advance(size)

        else:
            old_chunks = (old or {}).get("chunks", []) if (old or {}).get("kind") == "chunks" else []
            parts_ok = all((self.bdir / f"{key}.part{i:04d}.zst").exists() for i in range(len(old_chunks)))
            if same and old_chunks and parts_ok:
                e["chunks"] = old_chunks
                res.skipped += 1
                self.rep.advance(size)
            else:
                chunks, wrote, total = [], False, 0
                cctx = zstandard.ZstdCompressor(level=ZSTD_LEVEL, threads=-1)
                with open(src, "rb") as fh:
                    i = 0
                    while True:
                        data = fh.read(CHUNK)
                        if not data and i > 0:
                            break
                        sha = hashlib.sha256(data).hexdigest()
                        part = self.bdir / f"{key}.part{i:04d}.zst"
                        if not (i < len(old_chunks) and old_chunks[i] == sha and part.exists()):
                            part.parent.mkdir(parents=True, exist_ok=True)
                            part.write_bytes(cctx.compress(data))
                            self._wrote(part)
                            wrote = True
                        chunks.append(sha)
                        total += len(data)
                        self.rep.advance(len(data))
                        i += 1
                        if len(data) < CHUNK:
                            break
                for j in range(len(chunks), len(old_chunks)):       # file shrank
                    stale = self.bdir / f"{key}.part{j:04d}.zst"
                    if stale.exists():
                        stale.unlink()
                        self.deleted.append(stale.relative_to(REPO).as_posix())
                e["chunks"], e["size"] = chunks, total
                res.changed += 1 if wrote else 0
                res.skipped += 0 if wrote else 1
        return e

    def _scan_secret(self, dest: Path, key: str, res: Result) -> None:
        try:
            if dest.stat().st_size > 2 * 1024 * 1024:
                return
            data = dest.read_bytes()
        except OSError:
            return
        for rx, name in SECRET_PATTERNS:
            if rx.search(data):
                res.warnings.append(f"{key} may contain a secret ({name}); it is stored unencrypted")
                return

    # ── backup ──
    def backup(self, cfg: dict, vault: Vault | None, push: bool = True) -> Result:
        t0 = time.monotonic()
        res = Result()
        ensure_repo(self.rep)
        if remote_visibility() == "PUBLIC":
            raise UnsafeRepo(f"The backup repo's GitHub remote ({remote_url()}) is public. Nothing was backed up. "
                             "Make that repo private, or point GUBBINS at a private repo with --repo.")
        man = self.manifest()
        old_files: dict = man.get("files", {})
        new_files: dict = {}
        selected = [g for g in all_groups(cfg) if g.id in cfg["groups"]]
        if vault is None and any(g.secret for g in selected):
            self.rep.log("Logins, tokens and keys skipped: no passphrase available.", "warn")
            selected = [g for g in selected if not g.secret]
        sel_ids = {g.id for g in selected}

        self.rep.status("Scanning")
        plan, total = [], 0
        for g in selected:
            for root, rel, f in iter_files(g):
                try:
                    st = f.stat()
                except OSError:
                    continue
                plan.append((g, f"{root}/{rel}", f, st))
                total += st.st_size
        self.rep.start(total, "Backing up")

        for g, key, f, st in plan:
            self.rep.status(key)
            try:
                new_files[key] = self.store(g, key, f, st, old_files.get(key), vault, res)
            except (OSError, zstandard.ZstdError) as ex:
                res.failed += 1
                self.rep.log(f"Could not back up {key}: {ex}", "warn")
                if key in old_files:
                    new_files[key] = old_files[key]

        for g in selected:                                   # Keychain entries
            for service in (g.keychain if not os.environ.get("GUBBINS_HOME") else ()):
                key = f"keychain/{service}"
                got = keychain_get(service, timeout=60 if sys.stdin.isatty() else 15)
                if not got:
                    self.rep.log(f"Keychain entry '{service}' was not read (missing, or access was not allowed).", "warn")
                    if key in old_files:
                        new_files[key] = old_files[key]
                    continue
                data = json.dumps({"service": service, "account": got[0], "secret": got[1]}).encode()
                e = {"group": g.id, "kind": "keychain", "size": len(data), "sha": vault.mac(data)}
                dest = self.bdir / (key + ".enc")
                if (old_files.get(key) or {}).get("sha") != e["sha"] or not dest.exists():
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(vault.encrypt(data, key))
                    self._wrote(dest)
                    res.changed += 1
                new_files[key] = e

        for key, e in old_files.items():                     # originals that no longer exist
            if key in new_files:
                continue
            g = group_for(e.get("group", ""), cfg)
            if e.get("group") not in sel_ids or g is None:
                new_files[key] = e
            elif g.archive:
                new_files[key] = {**e, "gone": True}
            else:
                self._remove(key, e)
                res.removed += 1

        res.added_bytes = sum(n for _p, n in self.touched)
        res.seconds = time.monotonic() - t0
        if not self.touched and not self.deleted and new_files == old_files:
            self.rep.done()
            res.pushed = push_all(self.rep) if push else res.pushed
            self.rep.log(f"Nothing has changed since the last backup ({res.skipped} files checked). "
                         f"Git: {res.pushed}.", "ok")
            return res
        save_json(self.bdir / "manifest.json", {
            "version": 1, "updated": now_iso(), "machine": socket.gethostname().split(".")[0],
            "home": str(HOME), "files": new_files})
        hist = load_json(self.bdir / "history.json", [])
        hist.append({"when": now_iso(), "changed": res.changed, "removed": res.removed,
                     "added_bytes": res.added_bytes, "stored_bytes": dir_size(self.bdir),
                     "seconds": round(res.seconds, 1), "files": len(new_files)})
        save_json(self.bdir / "history.json", hist[-400:])
        save_json(REPO / "config.json", cfg)

        self.rep.status("Committing")
        self.commit(res)
        if push:
            self.rep.status("Pushing")
            res.pushed = push_all(self.rep)
        res.seconds = time.monotonic() - t0
        self.rep.done()
        for w in res.warnings[:20]:
            self.rep.log(w, "warn")
        if len(res.warnings) > 20:
            self.rep.log(f"…and {len(res.warnings) - 20} more files with possible secrets.", "warn")
        self.rep.log(f"Backup finished in {res.seconds:.0f} s: {res.changed} changed, {res.removed} removed, "
                     f"{res.skipped} unchanged, {res.failed} failed, {human(res.added_bytes)} written. "
                     f"Git: {res.pushed}.", "ok" if not res.failed else "warn")
        return res

    def commit(self, res: Result) -> None:
        host = socket.gethostname().split(".")[0]
        stamp = f"{dt.datetime.now():%Y-%m-%d %H:%M}"
        batches, cur, cur_size = [], [], 0
        for path, size in self.touched:
            if cur and cur_size + size > BATCH:
                batches.append(cur)
                cur, cur_size = [], 0
            cur.append(path)
            cur_size += size
        if cur:
            batches.append(cur)
        for n, batch in enumerate(batches[:-1], 1):          # all but the last batch
            git("add", "-f", "--pathspec-from-file=-", "--pathspec-file-nul", inp="\0".join(batch).encode())
            r = git("commit", "-q", "-m", f"Backup {stamp} from {host} (part {n} of {len(batches)})")
            if r.returncode != 0:
                self.rep.log("git commit failed: " + r.stderr.decode(errors="replace").strip()[:300], "err")
        git("add", "-A", "-f", "--", "backup", "config.json")  # the rest, plus anything a crashed run left
        git("add", "--", ".gitignore", ".gitattributes", "README.md")
        if git("diff", "--cached", "--quiet").returncode != 0:
            r = git("commit", "-q", "-m",
                    f"Backup {stamp} from {host}: {res.changed} changed, {res.removed} removed")
            if r.returncode != 0:
                self.rep.log("git commit failed: " + r.stderr.decode(errors="replace").strip()[:300], "err")

    # ── restore ──
    def restore(self, gids: list[str], vault: Vault | None) -> Result:
        t0 = time.monotonic()
        res = Result()
        files = self.manifest().get("files", {})
        todo = [(k, e) for k, e in sorted(files.items()) if e.get("group") in gids]
        safety = HOME / ".gubbins-restore-safety" / f"{dt.datetime.now():%Y%m%d-%H%M%S}"
        if vault is None and any(e.get("kind") in ("enc", "keychain") for _k, e in todo):
            self.rep.log("Encrypted logins, tokens and keys were skipped: no valid passphrase.", "warn")
        self.rep.start(sum(e.get("size", 0) for _k, e in todo), "Restoring")
        dctx = zstandard.ZstdDecompressor()
        for key, e in todo:
            self.rep.status(key)
            kind = e.get("kind")
            try:
                if kind in ("enc", "keychain") and vault is None:
                    res.failed += 1
                    continue
                if kind == "keychain":
                    item = json.loads(vault.decrypt((self.bdir / (key + ".enc")).read_bytes(), key))
                    ok = keychain_set(item["service"], item["account"], item["secret"])
                    res.changed += 1 if ok else 0
                    res.failed += 0 if ok else 1
                    continue
                root, rel = key.split("/", 1)
                target = ROOTS[root] / rel
                tmp = target.with_name(target.name + ".cc-restore")
                target.parent.mkdir(parents=True, exist_ok=True)
                if kind == "plain":
                    src = self.bdir / key
                    if target.exists() and target.stat().st_size == src.stat().st_size \
                            and target.read_bytes() == src.read_bytes():
                        res.skipped += 1
                        self.rep.advance(e.get("size", 0))
                        continue
                    shutil.copyfile(src, tmp)
                elif kind == "enc":
                    data = vault.decrypt((self.bdir / (key + ".enc")).read_bytes(), key)
                    if target.exists() and target.read_bytes() == data:
                        res.skipped += 1
                        self.rep.advance(e.get("size", 0))
                        continue
                    tmp.write_bytes(data)
                else:
                    if target.exists() and target.stat().st_size == e.get("size") \
                            and target.stat().st_mtime_ns == e.get("mtime"):
                        res.skipped += 1
                        self.rep.advance(e.get("size", 0))
                        continue
                    with open(tmp, "wb") as out:
                        for i, sha in enumerate(e.get("chunks", [])):
                            data = dctx.decompress((self.bdir / f"{key}.part{i:04d}.zst").read_bytes(),
                                                   max_output_size=CHUNK)
                            if hashlib.sha256(data).hexdigest() != sha:
                                raise ValueError(f"slice {i} does not match its checksum")
                            out.write(data)
                if target.exists():                           # keep what is being replaced
                    keep = safety / key
                    keep.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(target, keep)
                os.replace(tmp, target)
                if "mode" in e:
                    os.chmod(target, e["mode"])
                if "mtime" in e:
                    os.utime(target, ns=(e["mtime"], e["mtime"]))
                res.changed += 1
                self.rep.advance(e.get("size", 0))
            except (OSError, ValueError, zstandard.ZstdError) as ex:
                res.failed += 1
                self.rep.log(f"Could not restore {key}: {ex}", "warn")
        res.seconds = time.monotonic() - t0
        self.rep.done()
        if safety.exists():
            self.rep.log(f"Files that were replaced are kept in {safety}", "info")
        self.rep.log(f"Restore finished in {res.seconds:.0f} s: {res.changed} written, "
                     f"{res.skipped} already identical, {res.failed} failed.",
                     "ok" if not res.failed else "warn")
        return res


# ───────────────────────────── git and schedule ─────────────────────────────
README = f"""# GUBBINS backup

Private backup of Claude and Claude Code state for {BRAND_NAME}
[{BRAND_SITES[0]}](https://{BRAND_SITES[0]}) · [{BRAND_SITES[1]}](https://{BRAND_SITES[1]}) · {BRAND_EMAIL}

Everything here is written by GUBBINS (https://github.com/bellcheddar/GUBBINS). Keep this repo
private: only the logins source is encrypted, everything else is stored as it is on disk.

## Restore on a new Mac

1. Install git, uv and Claude Code.
2. Clone the GUBBINS app repo, and clone this repo next to it as `GUBBINS-backup`.
3. Quit Claude and Claude Code; they rewrite some of these files while running.
4. In the app folder run `uv run GUBBINS.py`, open the Restore tab and pick what to bring back.
5. Encrypted logins need the passphrase you chose. It is not stored in this repo.

Transcript folders are named after the project's full path, so they line up again only if the
projects sit at the same paths (same user name and folders) on the new machine.

Files larger than 50 MB and all transcripts are stored as `*.partNNNN.zst` slices. Encrypted
files end in `.enc`. `backup/manifest.json` records where every file belongs.
"""


class UnsafeRepo(Exception):
    pass


def check_location() -> str | None:
    """Return a reason the backup repo location is unacceptable, or None."""
    if REPO == APP_DIR or APP_DIR in REPO.parents or REPO in APP_DIR.parents:
        return (f"The backup repo ({REPO}) must be separate from the app folder ({APP_DIR}). "
                "Backups never go into the app's own repo.")
    if REPO == HOME or ROOTS["claude"] in (REPO, *REPO.parents):
        return "The backup repo cannot be your home folder or inside ~/.claude."
    return None


def remote_visibility() -> str:
    """NONE (no remote), LOCAL (not GitHub), PRIVATE, PUBLIC, INTERNAL or UNKNOWN."""
    url = remote_url() if (REPO / ".git").exists() else None
    if not url:
        return "NONE"
    m = re.search(r"github\.com[:/]([^/]+/[^/]+?)(?:\.git)?/?$", url)
    if not m:
        return "LOCAL"
    try:
        r = run(["gh", "repo", "view", m.group(1), "--json", "visibility", "-q", ".visibility"], timeout=30)
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return "UNKNOWN"
    vis = r.stdout.decode().strip().upper()
    return vis if r.returncode == 0 and vis else "UNKNOWN"


def ensure_repo(rep: Reporter) -> None:
    bad = check_location()
    if bad:
        raise UnsafeRepo(bad)
    REPO.mkdir(parents=True, exist_ok=True)
    if not (REPO / ".git").exists():
        r = git("init", "-q", "-b", "main")
        if r.returncode != 0:
            raise RuntimeError("git init failed: " + r.stderr.decode(errors="replace"))
        rep.log(f"Created a git repo in {REPO}", "ok")
    for name, text in ((".gitignore", "logs/\n.DS_Store\n__pycache__/\n*.tmp\n*.cc-restore\n.venv/\n"),
                       (".gitattributes", "* -text\n*.zst binary\n*.enc binary\n"),
                       ("README.md", README)):
        if not (REPO / name).exists():
            (REPO / name).write_text(text)
    (REPO / "backup").mkdir(parents=True, exist_ok=True)


def remote_url_safe() -> str | None:
    return remote_url() if (REPO / ".git").exists() else None


def remote_url() -> str | None:
    r = git("remote", "get-url", "origin")
    return r.stdout.decode().strip() if r.returncode == 0 else None


def push_all(rep: Reporter) -> str:
    """Push commit by commit, oldest first, so no single push exceeds GitHub's 2 GB limit."""
    vis = remote_visibility()
    if vis == "NONE":
        return "committed locally (no GitHub remote yet)"
    if vis not in ("PRIVATE", "LOCAL"):
        rep.log(f"Not pushed: the backup repo's GitHub remote is {vis.lower()}, and GUBBINS only pushes "
                "to a repo it can confirm is private.", "err")
        return "committed locally, push refused"
    branch = git("rev-parse", "--abbrev-ref", "HEAD").stdout.decode().strip() or "main"
    has_up = git("rev-parse", "--verify", "-q", f"refs/remotes/origin/{branch}").returncode == 0
    rng = f"origin/{branch}..HEAD" if has_up else "HEAD"
    shas = git("rev-list", "--reverse", rng).stdout.decode().split()
    if not shas:
        return "already up to date on GitHub"
    if len(shas) > 25:
        shas = shas[-1:]
    for i, sha in enumerate(shas, 1):
        rep.status(f"Pushing commit {i} of {len(shas)}")
        r = git("push", "-q", "origin", f"{sha}:refs/heads/{branch}")
        if r.returncode != 0:
            rep.log("git push failed: " + r.stderr.decode(errors="replace").strip()[:400], "err")
            return "committed locally, push failed"
    git("branch", "-q", f"--set-upstream-to=origin/{branch}")
    return f"pushed {len(shas)} commit{'s' if len(shas) != 1 else ''}"


GH_INSTALL_HINT = "The GitHub CLI (gh) is not installed."
GH_RELEASE_API = "https://api.github.com/repos/cli/cli/releases/latest"


def _fetch(url: str, timeout: float = 300) -> bytes:
    r = run(["curl", "-fsSL", "--retry", "2", url], timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.decode(errors="replace").strip()[:200] or "download failed")
    return r.stdout


def install_gh(rep: Reporter) -> bool:
    """Get the GitHub CLI: with Homebrew if it is there, otherwise GitHub's own release, checked
    against its published SHA-256 and kept in GUBBINS's own tools folder."""
    if shutil.which("gh"):
        return True
    if shutil.which("brew"):
        rep.status("Installing the GitHub CLI with Homebrew")
        try:
            ok = run(["brew", "install", "gh"], timeout=900).returncode == 0
        except subprocess.TimeoutExpired:
            ok = False
        if ok and shutil.which("gh"):
            rep.log("Installed the GitHub CLI with Homebrew.", "ok")
            return True
    import io
    import platform
    import zipfile
    rep.status("Downloading the GitHub CLI")
    try:
        arch = "arm64" if platform.machine() == "arm64" else "amd64"
        assets = {a["name"]: a["browser_download_url"] for a in json.loads(_fetch(GH_RELEASE_API, 60))["assets"]}
        name = next(n for n in assets if n.endswith(f"_macOS_{arch}.zip"))
        sums = _fetch(next(u for n, u in assets.items() if n.endswith("_checksums.txt")), 60).decode()
        want = next(line.split()[0] for line in sums.splitlines() if line.strip().endswith(name))
        blob = _fetch(assets[name])
        if hashlib.sha256(blob).hexdigest() != want:
            rep.log("The GitHub CLI download did not match its published checksum, so it was thrown away.", "err")
            return False
        with zipfile.ZipFile(io.BytesIO(blob)) as z:
            data = z.read(next(m for m in z.namelist() if m.endswith("/bin/gh")))
        TOOLS_DIR.mkdir(parents=True, exist_ok=True)
        dest = TOOLS_DIR / "gh"
        dest.write_bytes(data)
        dest.chmod(0o755)
        if run([str(dest), "--version"], timeout=30).returncode != 0:
            dest.unlink()
            raise RuntimeError("the downloaded program would not start")
    except (RuntimeError, StopIteration, KeyError, ValueError, OSError, subprocess.TimeoutExpired) as ex:
        rep.log(f"Could not install the GitHub CLI ({ex}). Install it yourself from https://cli.github.com, "
                "then try again.", "err")
        return False
    rep.log(f"Installed the GitHub CLI ({name}) in {TOOLS_DIR}", "ok")
    return True


def github_state() -> str:
    """NO_GH, SIGNED_OUT or READY. Checked on this Mac only; nothing is sent to GitHub."""
    if not shutil.which("gh"):
        return "NO_GH"
    try:
        r = run(["gh", "auth", "token", "--hostname", "github.com"], timeout=15)
    except subprocess.TimeoutExpired:
        return "SIGNED_OUT"
    return "READY" if r.returncode == 0 and r.stdout.strip() else "SIGNED_OUT"


def github_login() -> bool:
    """Run gh's own sign-in in this terminal (it opens the browser), then let git use that login."""
    r = subprocess.run(["gh", "auth", "login", "--hostname", "github.com", "--git-protocol", "https", "--web"])
    if r.returncode != 0 or github_state() != "READY":
        return False
    run(["gh", "auth", "setup-git", "--hostname", "github.com"], timeout=30)
    return True


REPO_NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}$")


def repo_name_problem(name: str) -> str | None:
    """Why GitHub would not take this repo name, or None if it is fine."""
    if not REPO_NAME_RE.match(name) or name in (".", "..") or name.endswith(".git"):
        return "Use letters, numbers, dots, hyphens and underscores only (no spaces), 100 characters at most."
    return None


def suggested_repo_name() -> str:
    """The backup folder's name; this Mac's name is offered as a suffix in the dialog's hint."""
    return REPO.name if not repo_name_problem(REPO.name) else "GUBBINS-backup"


def machine_slug() -> str:
    host = re.sub(r"[^A-Za-z0-9]+", "-", socket.gethostname().split(".")[0]).strip("-").lower()
    return host or "mac"


def connect_github(rep: Reporter, name: str | None = None) -> bool:
    """Create the private backup repo on GitHub (or connect to an existing private one) and push.
    name is the repo's name on GitHub; it defaults to the backup folder's name."""
    name = name or suggested_repo_name()
    bad = repo_name_problem(name)
    if bad:
        rep.log(f"'{name}' cannot be used as a GitHub repo name. {bad}", "err")
        return False
    ensure_repo(rep)
    if remote_url():
        vis = remote_visibility()
        rep.log(f"Already connected to {remote_url()} ({vis.lower()})", "info" if vis in ("PRIVATE", "LOCAL") else "err")
        return vis in ("PRIVATE", "LOCAL")
    if not shutil.which("gh"):
        rep.log(GH_INSTALL_HINT, "err")
        return False
    try:
        who = run(["gh", "api", "user", "-q", ".login"], timeout=30)
    except subprocess.TimeoutExpired:
        who = None
    owner = who.stdout.decode().strip() if who and who.returncode == 0 else ""
    if not owner:
        rep.log("The GitHub CLI is not signed in, or GitHub cannot be reached. Run 'gh auth login' "
                "and try again.", "err")
        return False
    slug = f"{owner}/{name}"
    rep.status(f"Checking github.com/{slug}")
    seen = run(["gh", "repo", "view", slug, "--json", "visibility,url", "-q", '.visibility + " " + .url'], timeout=30)
    if seen.returncode == 0 and seen.stdout.strip():
        vis, _, url = seen.stdout.decode().strip().partition(" ")
        if vis.upper() != "PRIVATE":
            rep.log(f"github.com/{slug} already exists and is {vis.lower()}. GUBBINS only backs up to a "
                    "private repo: make it private, or choose another repo name.", "err")
            return False
        r = git("remote", "add", "origin", url.rstrip("/") + ".git")
        if r.returncode != 0:
            rep.log("Could not add the remote: " + r.stderr.decode(errors="replace").strip()[:400], "err")
            return False
        rep.log(f"github.com/{slug} already exists and is private; connected to it.", "ok")
    else:
        rep.status(f"Creating github.com/{slug}")
        r = run(["gh", "repo", "create", slug, "--private", "--source", ".", "--remote", "origin",
                 "--description", "Backup of Claude and Claude Code state"], cwd=REPO, timeout=120)
        if r.returncode != 0:
            rep.log("Could not create the GitHub repo: " + r.stderr.decode(errors="replace").strip()[:400], "err")
            return False
        if remote_visibility() != "PRIVATE":
            git("remote", "remove", "origin")
            rep.log(f"Created github.com/{slug} but could not confirm it is private, so it was "
                    "disconnected again. Check it on GitHub.", "err")
            return False
        rep.log(f"Created private GitHub repo and connected it: {remote_url()}", "ok")
    if git("rev-parse", "--verify", "-q", "HEAD").returncode == 0:
        rep.log("GitHub: " + push_all(rep), "info")
    else:
        rep.log("Nothing to push yet; the first backup will push.", "info")
    return True


def plist_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{LAUNCHD_LABEL}.plist"


def install_schedule(rep: Reporter, hour: int = 9) -> bool:
    uv = shutil.which("uv")
    if not uv:
        rep.log("uv was not found on PATH, so the schedule was not installed.", "err")
        return False
    ensure_repo(rep)
    (REPO / "logs").mkdir(exist_ok=True)
    plist = {
        "Label": LAUNCHD_LABEL,
        "ProgramArguments": [uv, "run", "--script", str(Path(__file__).resolve()), "--auto", "--repo", str(REPO)],
        "WorkingDirectory": str(APP_DIR),
        "StartCalendarInterval": {"Hour": hour, "Minute": 0},
        "StandardOutPath": str(REPO / "logs" / "auto.log"),
        "StandardErrorPath": str(REPO / "logs" / "auto.log"),
        "EnvironmentVariables": {"PATH": os.environ.get("PATH", "/usr/bin:/bin:/opt/homebrew/bin")},
    }
    path = plist_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(plistlib.dumps(plist))
    target = f"gui/{os.getuid()}"
    run(["launchctl", "bootout", f"{target}/{LAUNCHD_LABEL}"])
    r = run(["launchctl", "bootstrap", target, str(path)])
    if r.returncode != 0:
        rep.log("launchctl could not load the schedule: " + r.stderr.decode(errors="replace").strip(), "err")
        return False
    rep.log(f"Daily backup scheduled for {hour:02d}:00. Log: {REPO / 'logs' / 'auto.log'}", "ok")
    return True


def remove_schedule(rep: Reporter) -> None:
    run(["launchctl", "bootout", f"gui/{os.getuid()}/{LAUNCHD_LABEL}"])
    if plist_path().exists():
        plist_path().unlink()
    rep.log("Daily backup schedule removed.", "ok")


# ───────────────────────────── dashboard ─────────────────────────────
BANNER = [
    "█▀▀ █ █ █▄▄ █▄▄ █ █▄ █ █▀",
    "█▄█ █▄█ █▄█ █▄█ █ █ ▀█ ▄█",
]


def run_dashboard(build_only: bool = False):
    from rich.text import Text
    from textual import on
    from textual.app import App, ComposeResult
    from textual.containers import Horizontal, Vertical
    from textual.screen import ModalScreen
    from textual.widgets import (Button, Checkbox, DataTable, DirectoryTree, Footer, Input, Label,
                                 ProgressBar, RichLog, SelectionList, Sparkline, Static,
                                 TabbedContent, TabPane)
    from textual.widgets.selection_list import Selection

    stops = [(0x4a, 0x9f, 0xd4), (0x1e, 0x73, 0xbe), (0x9b, 0x51, 0xe0), (0x00, 0xd0, 0x84), (0x4a, 0x9f, 0xd4)]

    def shade(pos: float, phase: float) -> str:
        """The banner gradient's colour at pos (0 to 1 across the banner), moved along by phase."""
        t = (pos * 0.8 + phase) % 1.0 * (len(stops) - 1)
        i, f = int(t), t - int(t)
        a, b = stops[i], stops[min(i + 1, len(stops) - 1)]
        rgb = tuple(int(a[k] + (b[k] - a[k]) * f) for k in range(3))
        return f"#{rgb[0]:02x}{rgb[1]:02x}{rgb[2]:02x}"

    def gradient(phase: float) -> Text:
        out = Text(justify="center")
        width = len(BANNER[0])
        for line in BANNER:
            for x, ch in enumerate(line):
                out.append(ch, style=f"bold {shade(x / width, phase)}")
            out.append("\n")
        # The capitals of the tagline spell GUBBINS: each takes the colour of its letter in the
        # banner above, so the two move together.
        caps = sum(ch.isupper() for ch in TAGLINE)
        seen = 0
        for ch in TAGLINE:
            if ch.isupper():
                out.append(ch, style=f"bold {shade((seen + 0.5) / caps, phase)}")
                seen += 1
            else:
                out.append(ch, style="#98a4ba")
        return out

    def meter(frac: float, width: int = 24, color: str = BLUE_LIGHT) -> Text:
        frac = max(0.0, min(1.0, frac))
        full = int(round(frac * width))
        t = Text()
        t.append("━" * full, style=color)
        t.append("━" * (width - full), style="#27324a")
        return t

    class Confirm(ModalScreen[bool]):
        def __init__(self, title: str, body: str, yes: str):
            super().__init__()
            self.t, self.b, self.y = title, body, yes

        def compose(self) -> ComposeResult:
            with Vertical(classes="dialog"):
                yield Label(self.t, classes="dialog-title")
                yield Static(self.b)
                with Horizontal(classes="row"):
                    yield Button(self.y, variant="primary", id="dlg-yes")
                    yield Button("Cancel", id="dlg-no")

        @on(Button.Pressed)
        def pressed(self, event: Button.Pressed) -> None:
            event.stop()
            self.dismiss(event.button.id == "dlg-yes")

    class Passphrase(ModalScreen[tuple | None]):
        def __init__(self, creating: bool):
            super().__init__()
            self.creating = creating

        def compose(self) -> ComposeResult:
            with Vertical(classes="dialog"):
                yield Label("Choose a passphrase" if self.creating else "Enter your passphrase",
                            classes="dialog-title")
                yield Static("Logins, tokens and keys are encrypted with this passphrase before they go "
                             "into the repo. It is not stored in the repo. If you lose it, those files "
                             "cannot be restored; keep a copy in your password manager."
                             if self.creating else
                             "This unlocks the encrypted logins, tokens and keys in this repo.")
                yield Input(password=True, placeholder="Passphrase", id="pp1")
                if self.creating:
                    yield Input(password=True, placeholder="Repeat passphrase", id="pp2")
                yield Checkbox("Remember it in the macOS Keychain, so scheduled backups can use it",
                               value=True, id="pp-remember")
                yield Static("", id="pp-error")
                with Horizontal(classes="row"):
                    yield Button("Unlock" if not self.creating else "Set passphrase", variant="primary", id="pp-ok")
                    yield Button("Cancel", id="pp-cancel")

        @on(Button.Pressed)
        def pressed(self, event: Button.Pressed) -> None:
            event.stop()
            if event.button.id == "pp-cancel":
                self.dismiss(None)
                return
            p1 = self.query_one("#pp1", Input).value
            if len(p1) < 8:
                self.query_one("#pp-error", Static).update("[red]Use at least 8 characters.[/]")
                return
            if self.creating and p1 != self.query_one("#pp2", Input).value:
                self.query_one("#pp-error", Static).update("[red]The two entries do not match.[/]")
                return
            self.dismiss((p1, self.query_one("#pp-remember", Checkbox).value))

    class RepoName(ModalScreen[str | None]):
        """Connect GitHub: choose the backup repo's name, then create it."""

        def compose(self) -> ComposeResult:
            with Vertical(classes="dialog"):
                yield Label("Connect GitHub", classes="dialog-title")
                yield Static("GUBBINS will create a private GitHub repo with this name under your account "
                             "(or connect to it, if it already exists and is private) and push any backups "
                             "already made.")
                yield Input(value=suggested_repo_name(), placeholder="Repo name", id="rn-name")
                yield Static(f"Backing up more than one Mac? Give each its own repo, for example "
                             f"{suggested_repo_name()}-{machine_slug()}.", id="rn-hint")
                yield Static("", id="rn-error")
                with Horizontal(classes="row"):
                    yield Button("Create private repo", variant="primary", id="rn-ok")
                    yield Button("Cancel", id="rn-cancel")

        def finish(self) -> None:
            name = self.query_one("#rn-name", Input).value.strip()
            bad = repo_name_problem(name)
            if bad:
                self.query_one("#rn-error", Static).update(f"[red]{bad}[/]")
                return
            self.dismiss(name)

        @on(Input.Submitted)
        def submitted(self, event: Input.Submitted) -> None:
            event.stop()
            self.finish()

        @on(Button.Pressed)
        def pressed(self, event: Button.Pressed) -> None:
            event.stop()
            if event.button.id == "rn-cancel":
                self.dismiss(None)
            else:
                self.finish()

    class PickPath(ModalScreen[Path | None]):
        def compose(self) -> ComposeResult:
            with Vertical(classes="dialog tall"):
                yield Label("Add a file or folder to the backup", classes="dialog-title")
                yield Static("Move with the arrow keys, open folders with Enter, then choose Add. "
                             "Only items inside your home folder can be added.")
                yield DirectoryTree(str(HOME), id="pick-tree")
                with Horizontal(classes="row"):
                    yield Button("Add highlighted item", variant="primary", id="pick-ok")
                    yield Button("Cancel", id="pick-cancel")

        @on(Button.Pressed)
        def pressed(self, event: Button.Pressed) -> None:
            event.stop()
            node = self.query_one("#pick-tree", DirectoryTree).cursor_node
            if event.button.id == "pick-ok" and node is not None and node.data is not None:
                self.dismiss(Path(node.data.path))
            else:
                self.dismiss(None)

    class TuiReporter(Reporter):
        def __init__(self, app):
            self.app, self.pending, self.last, self.text = app, 0, 0.0, ""

        def log(self, msg, level="info"):
            self.app.call_from_thread(self.app.write_log, msg, level)

        def start(self, total, label):
            self.pending = 0
            self.app.call_from_thread(self.app.progress_start, total, label)

        def _flush(self, force=False):
            now = time.monotonic()
            if force or now - self.last > 0.08:
                n, self.pending, self.last = self.pending, 0, now
                self.app.call_from_thread(self.app.progress_tick, n, self.text)

        def advance(self, n):
            self.pending += n
            self._flush()

        def status(self, text):
            self.text = text
            self._flush()

        def done(self):
            self._flush(force=True)

    class Dashboard(App):
        TITLE = APP_NAME
        CSS = f"""
        Screen {{ background: #0f1420; color: #cdd6e4; }}
        #banner {{ height: 5; padding: 1 0 0 0; content-align: center middle; text-align: center; }}
        #brand {{ height: 1; background: {BLUE_DARK}; color: #ffffff; padding: 0 2; }}
        #brand-name {{ width: auto; text-style: bold; }}
        #brand-links {{ width: 1fr; text-align: right; }}
        TabbedContent {{ height: 1fr; }}
        TabPane {{ padding: 1 1 0 1; }}
        #bk {{ height: 1fr; }}
        #left {{ width: 46%; min-width: 40; margin-right: 1; }}
        #right {{ width: 1fr; }}
        SelectionList {{ height: 1fr; border: round {BLUE}; background: #0f1420; }}
        #sources {{ border-title-color: {BLUE_LIGHT}; }}
        #detail {{ height: auto; max-height: 9; border: round #33405c; padding: 0 1; margin-bottom: 1; }}
        #stats {{ height: auto; border: round #33405c; padding: 0 1; margin-bottom: 1; }}
        #phase {{ height: 1; color: #98a4ba; }}
        #bar {{ height: 1; margin-bottom: 1; }}
        #bar Bar {{ width: 1fr; }}
        #bar Bar > .bar--bar {{ color: {BLUE_LIGHT}; }}
        #bar Bar > .bar--complete {{ color: {GREEN}; }}
        .row {{ height: auto; margin-top: 1; }}
        .row Button {{ margin-right: 1; }}
        #bottom {{ height: 10; }}
        #log {{ width: 1fr; height: 100%; border: round {BLUE}; padding: 0 1; background: #0b0f18;
                border-title-color: {BLUE_LIGHT}; overflow-x: hidden; }}
        #plan {{ width: 50%; height: 100%; border: round {BLUE}; padding: 0 1; background: #0b0f18;
                 border-title-color: {BLUE_LIGHT}; overflow-x: hidden; }}
        #right {{ overflow-y: auto; }}
        #restore-info {{ height: auto; margin: 1 0; }}
        #spark {{ height: 3; margin-bottom: 1; }}
        Sparkline > .sparkline--max-color {{ color: {BLUE_LIGHT}; }}
        Sparkline > .sparkline--min-color {{ color: {BLUE_DARK}; }}
        #hist {{ height: 1fr; background: #0f1420; }}
        .dialog {{ width: 78; height: auto; padding: 1 2; border: round {BLUE}; background: #141a27; }}
        .dialog.tall {{ height: 80%; }}
        .dialog Input {{ margin-top: 1; }}
        .dialog-title {{ text-style: bold; color: {BLUE_LIGHT}; margin-bottom: 1; }}
        Confirm, Passphrase, PickPath, RepoName {{ align: center middle; }}
        #rn-hint {{ color: #98a4ba; margin-top: 1; }}
        #actions {{ height: 3; margin-top: 1; }}
        #actions Button {{ width: auto; min-width: 0; margin-right: 1; }}
        #actions-gap {{ width: 1fr; }}
        #pick-tree {{ height: 1fr; margin-top: 1; border: round #33405c; }}
        """
        BINDINGS = [("b", "backup", "Back up"), ("r", "rescan", "Rescan"), ("a", "add_extra", "Add folder"),
                    ("q", "quit", "Quit")]

        def __init__(self):
            super().__init__()
            self.cfg = load_config()
            self.stats: dict[str, GroupStat] = {}
            self.vault: Vault | None = None
            self.busy = False
            self.building = False
            self.phase = 0.0
            self.done_bytes = 0
            self.total_bytes = 0

        def compose(self) -> ComposeResult:
            yield Static(gradient(0.0), id="banner")
            with Horizontal(id="brand"):
                yield Static(Text(f"● {BRAND_NAME}"), id="brand-name")
                links = Text()
                for site in BRAND_SITES:
                    links.append(site, style=f"link https://{site}")
                    links.append("  ·  ")
                links.append(BRAND_EMAIL, style=f"link mailto:{BRAND_EMAIL}")
                yield Static(links, id="brand-links")
            with TabbedContent(id="tabs"):
                with TabPane("Back up", id="tab-backup"):
                    with Horizontal(id="bk"):
                        with Vertical(id="left"):
                            yield SelectionList(id="sources")
                        with Vertical(id="right"):
                            yield Static("Scanning your Claude folders…", id="detail")
                            yield Static("", id="stats")
                            yield Static("Ready", id="phase")
                            yield ProgressBar(id="bar", show_eta=True)
                    # One row for every action, outside the two panels so nothing can scroll over it.
                    with Horizontal(id="actions"):
                        yield Button("Add folder…", id="add-extra")
                        yield Button("Rescan", id="rescan")
                        yield Static("", id="actions-gap")
                        yield Button("Back up now", variant="primary", id="go")
                        yield Button("Connect GitHub", id="github")
                        yield Button("Schedule daily", id="schedule")
                with TabPane("Restore", id="tab-restore"):
                    yield SelectionList(id="restore-list")
                    yield Static("", id="restore-info")
                    with Horizontal(classes="row"):
                        yield Button("Restore selected", variant="warning", id="restore-go")
                with TabPane("History", id="tab-history"):
                    yield Static("Size of the backup after each run", id="spark-label")
                    yield Sparkline([0], id="spark", summary_function=max)
                    yield DataTable(id="hist")
            with Horizontal(id="bottom"):
                yield RichLog(id="log", markup=True, max_lines=500, wrap=True, min_width=20)
                yield RichLog(id="plan", max_lines=400, wrap=False, min_width=20, auto_scroll=False)
            yield Footer()

        # ── start-up ──
        def on_mount(self) -> None:
            self.query_one("#sources", SelectionList).border_title = "Sources"
            self.query_one("#restore-list", SelectionList).border_title = "In this repo"
            self.query_one("#log", RichLog).border_title = "Activity"
            self.query_one("#plan", RichLog).border_title = "Next backup"
            self.query_one("#hist", DataTable).add_columns("When", "Changed", "Removed", "Written", "Backup size", "Took")
            self.set_interval(0.12, self.tick_banner)
            self.write_log(f"Backup repo: {REPO}")
            self.fill_sources()
            self.refresh_side()
            self.action_rescan()

        def tick_banner(self) -> None:
            self.phase = (self.phase + 0.012) % 1.0
            self.query_one("#banner", Static).update(gradient(self.phase))

        # ── log and progress (called on the UI thread) ──
        def write_log(self, msg: str, level: str = "info") -> None:
            mark = {"ok": f"[{GREEN}]✓[/]", "warn": f"[{AMBER}]![/]", "err": "[red]✗[/]", "info": "[#6f7d94]·[/]"}[level]
            safe = msg.replace("[", r"\[")
            self.query_one("#log", RichLog).write(f"[#6f7d94]{dt.datetime.now():%H:%M:%S}[/] {mark} {safe}")

        def progress_start(self, total: int, label: str) -> None:
            self.done_bytes, self.total_bytes = 0, max(total, 1)
            self.query_one("#bar", ProgressBar).update(total=self.total_bytes, progress=0)
            self.query_one("#phase", Static).update(f"{label} · {human(total)}")

        def progress_tick(self, n: int, text: str) -> None:
            self.done_bytes += n
            self.query_one("#bar", ProgressBar).update(progress=min(self.done_bytes, self.total_bytes))
            shown = text if len(text) < 70 else "…" + text[-68:]
            self.query_one("#phase", Static).update(
                Text(f"{human(self.done_bytes)} of {human(self.total_bytes)} · {shown}", no_wrap=True, overflow="ellipsis"))

        # ── lists and side panels ──
        def fill_sources(self) -> None:
            self.building = True
            sl = self.query_one("#sources", SelectionList)
            sl.clear_options()
            for g in all_groups(self.cfg):
                s = self.stats.get(g.id)
                # Size first, so it is never pushed under the scroll bar by a long name.
                label = Text(f"{human(s.size) if s is not None else '…':>9}  ", style="bold #e6ebf5")
                label.append(g.label, style=AMBER if g.secret else "not bold #cdd6e4")
                sl.add_option(Selection(label, g.id, g.id in self.cfg["groups"]))
            self.building = False

        def fill_restore(self) -> None:
            files = Engine(Reporter()).manifest().get("files", {})
            agg: dict[str, list] = {}
            for e in files.values():
                a = agg.setdefault(e.get("group", "?"), [0, 0])
                a[0] += 1
                a[1] += e.get("size", 0)
            rl = self.query_one("#restore-list", SelectionList)
            rl.clear_options()
            for gid, (count, size) in agg.items():
                g = group_for(gid, self.cfg)
                label = Text(g.label if g else gid)
                label.append(f"  {count} files · {human(size)}", style="#6f7d94")
                rl.add_option(Selection(label, gid, False))
            man = Engine(Reporter()).manifest()
            info = (f"Last backup {man.get('updated', 'never')} from {man.get('machine', '?')}.\n"
                    "Restoring overwrites files in your Claude folders. Each file that gets replaced is first "
                    "copied to ~/.gubbins-restore-safety. Quit Claude and Claude Code before restoring."
                    if files else "Nothing has been backed up into this repo yet.")
            self.query_one("#restore-info", Static).update(info)

        def fill_history(self) -> None:
            hist = load_json(REPO / "backup" / "history.json", [])
            table = self.query_one("#hist", DataTable)
            table.clear()
            for h in reversed(hist[-200:]):
                table.add_row(h["when"][:16].replace("T", " "), str(h["changed"]), str(h["removed"]),
                              human(h["added_bytes"]), human(h["stored_bytes"]), f"{h['seconds']:.0f} s")
            self.query_one("#spark", Sparkline).data = [h["stored_bytes"] for h in hist[-60:]] or [0]

        def refresh_side(self) -> None:
            sel = [g for g in all_groups(self.cfg) if g.id in self.cfg["groups"]]
            size = sum(self.stats[g.id].size for g in sel if g.id in self.stats)
            count = sum(self.stats[g.id].count for g in sel if g.id in self.stats)
            gitdir = dir_size(REPO / ".git") if (REPO / ".git").exists() else 0
            man = Engine(Reporter()).manifest()
            t = Text()
            t.append("Selected   ", style="#98a4ba"); t.append(f"{human(size)}", style="bold"); t.append(f" · {count} files\n")
            t.append("Repo size  ", style="#98a4ba"); t.append_text(meter(gitdir / REPO_SOFT_LIMIT))
            t.append(f" {human(gitdir)} of 5 GB\n")
            t.append("Last run   ", style="#98a4ba"); t.append(f"{man.get('updated', 'never')[:16].replace('T', ' ')}\n")
            t.append("GitHub     ", style="#98a4ba")
            url = remote_url() if (REPO / ".git").exists() else None
            t.append(f"{url}\n" if url else "not connected (press Connect GitHub)\n", style="none" if url else AMBER)
            t.append("Schedule   ", style="#98a4ba")
            t.append("daily at 09:00\n" if plist_path().exists() else "off\n")
            t.append("Encryption ", style="#98a4ba")
            if "secrets" not in self.cfg["groups"]:
                t.append("off (logins, tokens and keys are not backed up)")
            elif self.vault:
                t.append("unlocked", style=GREEN)
            else:
                t.append("locked: passphrase needed", style=AMBER)
            self.query_one("#stats", Static).update(t)
            self.query_one("#schedule", Button).label = "Remove schedule" if plist_path().exists() else "Schedule daily"
            self.fill_restore()
            self.fill_history()
            self.fill_plan()

        def plan_totals(self) -> tuple[list, int, int, int, int]:
            """Selected sources that have been scanned, then files to store, their bytes, unchanged, to remove."""
            sel = [g for g in all_groups(self.cfg) if g.id in self.cfg["groups"] and g.id in self.stats]
            todo = sum(self.stats[g.id].new + self.stats[g.id].changed for g in sel)
            size = sum(self.stats[g.id].pending for g in sel)
            same = sum(self.stats[g.id].count for g in sel) - todo
            gone = sum(self.stats[g.id].removed for g in sel)
            return sel, todo, size, same, gone

        def fill_plan(self) -> None:
            """The "Next backup" panel: what the selected sources will add, source by source, then file by file."""
            plan = self.query_one("#plan", RichLog)
            plan.clear()
            if not self.stats:
                plan.write(Text("Scanning…", style="#98a4ba"))
                return
            sel, todo, size, same, gone = self.plan_totals()
            if not sel:
                plan.write(Text("No sources are ticked.", style=AMBER))
                return
            if not todo and not gone:
                plan.write(Text("Everything ticked is already backed up.", style=f"bold {GREEN}"))
                plan.write(Text(f"{same} files unchanged.", style="#98a4ba"))
                return
            head = Text(no_wrap=True)
            head.append(f"{todo} file{'s' if todo != 1 else ''} to back up · {human(size)}", style="bold #e6ebf5")
            head.append(f" · {same} unchanged", style="#98a4ba")
            plan.write(head)
            for g in sel:
                s = self.stats[g.id]
                if not (s.new or s.changed or s.removed):
                    continue
                parts = [f"{s.new} new"] if s.new else []
                parts += [f"{s.changed} changed"] if s.changed else []
                if s.removed:
                    parts.append(f"{s.removed} deleted" + (" (kept)" if g.archive else ""))
                line = Text(no_wrap=True)
                line.append(f"{human(s.pending):>9}  ", style="bold #e6ebf5")
                line.append(g.label, style=AMBER if g.secret else BLUE_LIGHT)
                line.append("  " + ", ".join(parts), style="#98a4ba")
                plan.write(line)
            files = sorted((it for g in sel for it in self.stats[g.id].items), reverse=True)
            if files:
                plan.write(Text("Largest files in this backup", style="#98a4ba"))
            room = max(16, (plan.size.width or 60) - 23)        # what is left for the path
            for fsize, key, what in files[:PLAN_KEEP]:
                line = Text(no_wrap=True)
                line.append(f"{human(fsize):>9}  ", style="#e6ebf5")
                line.append(f"{what:<8}", style=GREEN if what == "new" else AMBER)
                line.append(key if len(key) <= room else "…" + key[-(room - 1):], style="#cdd6e4")
                plan.write(line)
            if todo > len(files[:PLAN_KEEP]):
                plan.write(Text(f"…and {todo - len(files[:PLAN_KEEP])} smaller files", style="#98a4ba"))
            plan.scroll_home(animate=False)

        def show_detail(self, gid: str) -> None:
            g = group_for(gid, self.cfg)
            if g is None:
                return
            s = self.stats.get(gid)
            t = Text()
            t.append(g.label + "\n", style=f"bold {BLUE_LIGHT}")
            t.append(g.desc + "\n")
            if s:
                t.append(f"{s.count} files · {human(s.size)}", style="bold")
                if s.largest:
                    t.append(f" · largest {human(s.largest)}", style=AMBER if s.largest > BIG else "none")
                    if s.largest > BIG:
                        t.append(f" → {math.ceil(s.largest / CHUNK)} slices", style=AMBER)
                t.append("\n")
            t.append("Stored: ", style="#98a4ba")
            t.append("encrypted" if g.secret else ("sliced and compressed" if g.pack else "plain copies, big files sliced"))
            t.append(" · kept after the original is deleted" if g.archive else " · mirrors the original")
            self.query_one("#detail", Static).update(t)

        @on(SelectionList.SelectionHighlighted, "#sources")
        def highlighted(self, event: SelectionList.SelectionHighlighted) -> None:
            self.show_detail(event.selection.value)

        @on(SelectionList.SelectedChanged, "#sources")
        def selection_changed(self, event: SelectionList.SelectedChanged) -> None:
            if self.building:
                return
            chosen = list(event.selection_list.selected)
            adding_secrets = "secrets" in chosen and "secrets" not in self.cfg["groups"]
            self.cfg["groups"] = chosen
            if adding_secrets and self.vault is None:
                self.ask_passphrase(on_fail=self.drop_secrets)
            self.refresh_side()

        def drop_secrets(self) -> None:
            self.cfg["groups"] = [g for g in self.cfg["groups"] if g != "secrets"]
            self.fill_sources()
            self.refresh_side()

        # ── passphrase ──
        def ask_passphrase(self, on_ok=None, on_fail=None) -> None:
            saved = saved_passphrase() if Vault.exists() else None
            if saved:
                try:
                    self.vault = Vault(saved)
                    self.write_log("Encryption unlocked with your saved passphrase.", "ok")
                    self.refresh_side()
                    if on_ok:
                        on_ok()
                    return
                except WrongPassphrase:
                    self.write_log("The passphrase saved in your Keychain does not match this repo.", "warn")

            def got(result) -> None:
                if not result:
                    if on_fail:
                        on_fail()
                    return
                phrase, remember = result
                try:
                    (REPO / "backup").mkdir(parents=True, exist_ok=True)
                    self.vault = Vault(phrase)
                except WrongPassphrase:
                    self.write_log("That passphrase does not match the one this repo was encrypted with.", "err")
                    if on_fail:
                        on_fail()
                    return
                if remember and not keychain_set(KEYCHAIN_PASS_SERVICE, getpass.getuser(), phrase):
                    self.write_log("The passphrase could not be saved to the Keychain; scheduled runs will skip logins.", "warn")
                self.write_log("Encryption unlocked.", "ok")
                self.refresh_side()
                if on_ok:
                    on_ok()

            self.push_screen(Passphrase(creating=not Vault.exists()), got)

        # ── actions ──
        def action_rescan(self, quiet: bool = False) -> None:
            if self.busy:
                return
            if not quiet:
                self.query_one("#phase", Static).update("Scanning…")
                self.query_one("#bar", ProgressBar).update(total=None)

            def work():
                stats = scan(self.cfg, Engine(Reporter()).manifest().get("files", {}))
                self.call_from_thread(self.scan_done, stats, quiet)
            self.run_worker(work, thread=True, group="scan", exclusive=True)

        def scan_done(self, stats, quiet: bool = False) -> None:
            self.stats = stats
            self.fill_sources()
            self.refresh_side()
            if quiet:
                return
            self.query_one("#bar", ProgressBar).update(total=100, progress=0)
            self.query_one("#phase", Static).update("Ready")
            over = sum(1 for s in stats.values() if s.largest > 95 * 1024 * 1024)
            self.write_log(f"Scan complete: {sum(s.count for s in stats.values())} files, "
                           f"{human(sum(s.size for s in stats.values()))} across {len(stats)} sources.", "ok")
            _sel, todo, size, same, gone = self.plan_totals()
            if todo or gone:
                self.write_log(f"Next backup: {todo} file{'s' if todo != 1 else ''} to store ({human(size)}), "
                               f"{same} unchanged" + (f", {gone} deleted on this Mac." if gone else "."))
            else:
                self.write_log(f"Next backup: nothing new. All {same} ticked files are already backed up.")
            if over:
                self.write_log("Some files are over GitHub's 100 MB limit; they will be sliced and compressed.")
            hl = self.query_one("#sources", SelectionList).highlighted
            self.show_detail(all_groups(self.cfg)[hl or 0].id)

        def action_add_extra(self) -> None:
            def got(path) -> None:
                if not path:
                    return
                try:
                    rel = Path(path).resolve().relative_to(HOME.resolve()).as_posix()
                except ValueError:
                    self.write_log("Only items inside your home folder can be added.", "err")
                    return
                if rel in (".", "") or rel in self.cfg["extras"]:
                    self.write_log("That item is your whole home folder or is already in the list.", "warn")
                    return
                self.cfg["extras"].append(rel)
                if "extras" not in self.cfg["groups"]:
                    self.cfg["groups"].append("extras")
                self.write_log(f"Added ~/{rel} to the backup.", "ok")
                self.action_rescan()
            self.push_screen(PickPath(), got)

        def action_backup(self) -> None:
            if self.busy:
                return
            if not self.cfg["groups"]:
                self.write_log("Nothing is selected.", "warn")
                return
            if "secrets" in self.cfg["groups"] and self.vault is None:
                self.ask_passphrase(on_ok=self.action_backup)
                return
            self.start_job(lambda eng: eng.backup(dict(self.cfg), self.vault))

        def github_sign_in(self) -> None:
            with self.suspend():
                ok = github_login()
            if ok:
                self.write_log("Signed in to GitHub.", "ok")
                self.ask_create_repo()
            else:
                self.write_log("GitHub sign-in did not finish. Press Connect GitHub to try again.", "err")

        def ask_create_repo(self) -> None:
            self.push_screen(
                RepoName(),
                lambda name: name and self.start_job(lambda eng: connect_github(eng.rep, name)))

        def start_job(self, job) -> None:
            self.busy = True
            for bid in ("#go", "#restore-go", "#github", "#schedule", "#rescan", "#add-extra"):
                self.query_one(bid, Button).disabled = True

            def work():
                rep = TuiReporter(self)
                try:
                    job(Engine(rep))
                except Exception as ex:                       # keep the dashboard alive
                    rep.log(f"Stopped: {ex}", "err")
                self.call_from_thread(self.job_done)
            self.run_worker(work, thread=True, group="job", exclusive=True)

        def job_done(self) -> None:
            self.busy = False
            for bid in ("#go", "#restore-go", "#github", "#schedule", "#rescan", "#add-extra"):
                self.query_one(bid, Button).disabled = False
            self.query_one("#phase", Static).update("Ready")
            self.refresh_side()
            self.action_rescan(quiet=True)          # the "Next backup" panel is out of date after any job

        @on(Button.Pressed)
        def pressed(self, event: Button.Pressed) -> None:
            bid = event.button.id
            if bid == "go":
                self.action_backup()
            elif bid == "rescan":
                self.action_rescan()
            elif bid == "add-extra":
                self.action_add_extra()
            elif bid == "github":
                if remote_url_safe():
                    self.write_log(f"Already connected to {remote_url()}")
                    return
                state = github_state()
                if state == "NO_GH":
                    def install(eng):
                        if install_gh(eng.rep):
                            eng.rep.log("Press Connect GitHub again to carry on.", "info")
                    self.push_screen(
                        Confirm("Install the GitHub CLI", "Connecting to GitHub needs GitHub's own command "
                                "line tool, which is not on this Mac yet. GUBBINS can download it now "
                                "(about 15 MB) and keep it in its own folder.", "Install"),
                        lambda ok: ok and self.start_job(install))
                elif state == "SIGNED_OUT":
                    self.push_screen(
                        Confirm("Sign in to GitHub", "You are not signed in to GitHub on this Mac yet. GUBBINS "
                                "will step aside while the GitHub CLI signs you in: it shows a one-time code "
                                "and opens your browser. The dashboard comes back when it is done.",
                                "Sign in"),
                        lambda ok: ok and self.github_sign_in())
                else:
                    self.ask_create_repo()
            elif bid == "schedule":
                if plist_path().exists():
                    remove_schedule(_AppReporter(self))
                    self.refresh_side()
                else:
                    self.push_screen(
                        Confirm("Schedule a daily backup", "Run this backup every day at 09:00 with the current "
                                "selection? macOS may ask once to let uv read this folder.", "Schedule"),
                        lambda ok: ok and (ensure_repo(_AppReporter(self)), save_json(REPO / "config.json", self.cfg),
                                           install_schedule(_AppReporter(self)), self.refresh_side()))
            elif bid == "restore-go":
                gids = list(self.query_one("#restore-list", SelectionList).selected)
                if not gids:
                    self.write_log("Select what to restore first.", "warn")
                    return

                def go(ok) -> None:
                    if not ok:
                        return
                    if "secrets" in gids and self.vault is None:
                        self.ask_passphrase(on_ok=lambda: self.start_job(lambda eng: eng.restore(gids, self.vault)))
                    else:
                        self.start_job(lambda eng: eng.restore(gids, self.vault))
                self.push_screen(
                    Confirm("Restore onto this Mac", f"Overwrite local files from {len(gids)} source(s)? Replaced "
                            "files are first copied to ~/.gubbins-restore-safety. Quit Claude and Claude Code first.",
                            "Restore"), go)

    class _AppReporter(Reporter):
        """Reporter for short jobs that run on the UI thread."""

        def __init__(self, app):
            self.app = app

        def log(self, msg, level="info"):
            self.app.write_log(msg, level)

    if build_only:
        return Dashboard
    Dashboard().run()


# ───────────────────────────── command line ─────────────────────────────
def headless_vault(cfg: dict, rep: Reporter, need: bool) -> Vault | None:
    if not need:
        return None
    phrase = saved_passphrase()
    if not phrase and sys.stdin.isatty():
        phrase = getpass.getpass("Passphrase for logins, tokens and keys: ")
    if not phrase:
        return None
    try:
        (REPO / "backup").mkdir(parents=True, exist_ok=True)
        return Vault(phrase)
    except WrongPassphrase:
        rep.log("The passphrase does not match this repo.", "err")
        return None


def main() -> int:
    ap = argparse.ArgumentParser(prog="GUBBINS", description="Back up and restore Claude and Claude Code state with git.")
    ap.add_argument("--version", action="version", version=f"GUBBINS {VERSION}")
    ap.add_argument("--auto", action="store_true", help="back up the saved selection without the dashboard")
    ap.add_argument("--restore", action="store_true", help="restore from this repo without the dashboard")
    ap.add_argument("--groups", help="comma-separated source ids for --auto or --restore")
    ap.add_argument("--yes", action="store_true", help="do not ask before restoring")
    ap.add_argument("--no-push", action="store_true", help="commit but do not push")
    ap.add_argument("--list", action="store_true", help="show every source with its size")
    ap.add_argument("--install-schedule", action="store_true", help="run --auto every day at 09:00")
    ap.add_argument("--remove-schedule", action="store_true")
    ap.add_argument("--create-repo", action="store_true",
                    help="create the private backup repo on GitHub and connect the backup folder to it")
    ap.add_argument("--repo-name", metavar="NAME",
                    help="with --create-repo: the repo's name on GitHub (default: the backup folder's name)")
    ap.add_argument("--repo", help="backup repo folder (default: GUBBINS-backup next to the app folder)")
    args = ap.parse_args()

    global REPO
    if args.repo:
        REPO = Path(args.repo).expanduser().resolve()
    bad = check_location()
    if bad:
        print(bad)
        return 2

    rep: Reporter = RichReporter() if sys.stdout.isatty() else Reporter()
    cfg = load_config()
    if args.groups:
        cfg["groups"] = [g.strip() for g in args.groups.split(",") if g.strip()]

    if args.list:
        stats = scan(cfg)
        for g in all_groups(cfg):
            s = stats[g.id]
            on = "x" if g.id in cfg["groups"] else " "
            print(f"[{on}] {g.id:<17} {s.count:>6} files {human(s.size):>10}   {g.label}")
        return 0
    if args.create_repo:
        if github_state() == "NO_GH" and not remote_url_safe() and not install_gh(rep):
            return 1
        if github_state() == "SIGNED_OUT" and sys.stdin.isatty() and not remote_url_safe():
            print("You are not signed in to GitHub yet. Starting the GitHub sign-in; follow the prompts.")
            if not github_login():
                print("GitHub sign-in did not finish. Run 'gh auth login' yourself, then try again.")
                return 1
        try:
            return 0 if connect_github(rep, args.repo_name) else 1
        except UnsafeRepo as ex:
            rep.log(str(ex), "err")
            return 2
    if args.install_schedule:
        return 0 if install_schedule(rep) else 1
    if args.remove_schedule:
        remove_schedule(rep)
        return 0
    if args.auto:
        vault = headless_vault(cfg, rep, "secrets" in cfg["groups"])
        try:
            res = Engine(rep).backup(cfg, vault, push=not args.no_push)
        except UnsafeRepo as ex:
            rep.log(str(ex), "err")
            return 2
        return 1 if res.failed else 0
    if args.restore:
        files = Engine(rep).manifest().get("files", {})
        gids = cfg["groups"] if args.groups else sorted({e.get("group") for e in files.values()})
        if not args.yes:
            if not sys.stdin.isatty() or input(f"Restore {', '.join(gids)} onto this Mac? [y/N] ").lower() != "y":
                print("Nothing restored.")
                return 1
        vault = headless_vault(cfg, rep, "secrets" in gids)
        res = Engine(rep).restore(gids, vault)
        return 1 if res.failed else 0

    run_dashboard()
    return 0


if __name__ == "__main__":
    sys.exit(main())
