# 🗄️ GUBBINS

> **Git Upload of Bot Brains, Instructions, Notes & Settings: every bit of Claude that your project repos miss, backed up to one private repo.**

![python](https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white) ![textual](https://img.shields.io/badge/interface-Textual%20dashboard-467FF7) ![single file](https://img.shields.io/badge/single%20file-uv%20run-00897B) ![encryption](https://img.shields.io/badge/logins-AES--256--GCM-9b51e0) ![platform](https://img.shields.io/badge/platform-macOS-467FF7?logo=apple&logoColor=white) ![author](https://img.shields.io/badge/author-Marc%20C.%20Deller%2C%20D.Phil.-1C244B)

<table>
<tr>
<td>🌐 <b>Website</b></td><td><a href="https://marcdeller.com" target="_blank" rel="noopener noreferrer">marcdeller.com</a> · <a href="https://mdeller.com" target="_blank" rel="noopener noreferrer">mdeller.com</a></td>
<td>✉️ <b>Contact</b></td><td><a href="mailto:marc@marcdeller.com">marc@marcdeller.com</a></td>
<td>🐙 <b>GitHub</b></td><td><a href="https://github.com/bellcheddar" target="_blank" rel="noopener noreferrer">@bellcheddar</a></td>
</tr>
</table>

---

GUBBINS is a single Python script that backs up and restores Claude and Claude Code state with git. Project code lives in each project's own repo; this repo holds what those repos do not: global settings, skills, plugin lists, project memory, transcripts, desktop app settings and, if switched on, encrypted logins.

Why it matters: a working Claude setup is months of accumulated settings, skills, memory and conversation history, almost none of which sits inside a project folder, so a lost or replaced Mac takes all of it with it. GUBBINS puts the lot under version control in a form GitHub will accept, with large transcripts sliced and compressed and anything sensitive encrypted before it leaves the machine. It is useful for: moving to a new Mac, recovering from a wiped `~/.claude`, keeping transcripts after Claude clears them out, and seeing what changed in your setup over time.

## ✨ Features

| Feature | What it does |
|---|---|
| Full-screen dashboard | Back up, Restore and History tabs, with a source checklist, live meters, a progress bar and an activity log |
| File selector | Add any extra file or folder inside your home folder to the backup |
| Sliced transcripts | Transcripts and any file over 50 MB are cut into 64 MiB slices and zstd-compressed, so every piece stays under GitHub's 100 MB limit |
| Incremental | Unchanged files and unchanged slices are skipped, so a daily run only stores what is new |
| Encrypted logins | Logins, tokens and keys are opt-in and encrypted with AES-256-GCM under a passphrase (scrypt) |
| Safe restore | Every file a restore replaces is first copied to `~/.gubbins-restore-safety` |
| Push-friendly | New data is committed in batches of at most 400 MB and pushed one commit at a time, to stay under GitHub's 2 GB push limit |
| Scheduled runs | A daily 09:00 launchd job runs the saved selection with no interface |
| Secret warning | Newly copied plain files are checked for things that look like API keys or tokens |

## 📋 Requirements

| Requirement | Notes |
|---|---|
| macOS | Uses the macOS Keychain and launchd |
| [uv](https://docs.astral.sh/uv/) | Runs the script and fetches its dependencies on first run |
| git | The backup is an ordinary git repo |
| GitHub CLI (`gh`) | Only needed for the Connect GitHub button |
| Python 3.11 or later | Supplied by uv if missing |

Dependencies (installed automatically by uv): `textual`, `zstandard`, `cryptography`.

## 🚀 Usage

Run everything from this folder.

```bash
uv run GUBBINS.py                  # open the dashboard
uv run GUBBINS.py --auto           # back up the saved selection, no interface
uv run GUBBINS.py --list           # show every source with its size
uv run GUBBINS.py --restore --yes  # restore everything in the repo onto this Mac
```

| Option | What it does |
|---|---|
| (none) | Opens the dashboard |
| `--auto` | Backs up the saved selection without the dashboard |
| `--restore` | Restores from this repo without the dashboard |
| `--groups a,b` | Limits `--auto` or `--restore` to the listed source ids |
| `--yes` | Does not ask before restoring |
| `--no-push` | Commits but does not push |
| `--list` | Shows every source with its file count and size |
| `--install-schedule` | Runs `--auto` every day at 09:00 |
| `--remove-schedule` | Removes the daily schedule |

Dashboard keys: `b` back up, `r` rescan, `a` add a folder, `q` quit.

## 🗂️ Sources

| Id | Source | Stored as | On by default |
|---|---|---|---|
| `settings` | Claude Code settings, global `CLAUDE.md`, keybindings, agents, commands, hooks, rules | Plain copies | Yes |
| `plugins` | Installed plugin and marketplace lists, synced plugins, plugin data | Plain copies | Yes |
| `skills` | Everything under `~/.claude/skills` | Plain copies | Yes |
| `memory` | The memory folder of every project | Plain copies | Yes |
| `transcripts` | Every session transcript and its tool results | Sliced and compressed | Yes |
| `history` | Prompt history, file checkpoints, plans, pinned jobs, uploads | Plain copies | Yes |
| `desktop` | Claude desktop app preferences, plugin list, scheduled-task grants | Plain copies | Yes |
| `desktop_sessions` | Sessions the desktop app keeps for Claude Code and Cowork | Plain copies | Yes |
| `secrets` | `~/.claude.json` and its backups, desktop app config, Claude entries in the macOS Keychain | Encrypted | No |
| `extras` | Files and folders you added yourself | Plain copies | When added |

Transcripts, history, desktop sessions and extras stay in the backup after the original is deleted. The other sources mirror what is on disk. Marketplace clones, caches, the Claude binary and per-session runtime keys are left out.

## 📊 Output

| Path | Contents |
|---|---|
| `backup/claude/` | Files from `~/.claude` |
| `backup/desktop/` | Files from `~/Library/Application Support/Claude` |
| `backup/home/` | Files from your home folder, including extras |
| `backup/keychain/` | Encrypted Keychain entries |
| `backup/manifest.json` | Where every stored file belongs, with sizes and checksums |
| `backup/history.json` | One record per backup run |
| `backup/vault.json` | Salt and check value for the passphrase (not the passphrase) |
| `config.json` | The saved selection used by `--auto` |
| `logs/` | Log of scheduled runs (not committed) |

Files stored as slices end in `.partNNNN.zst`. Encrypted files end in `.enc`.

## 🔐 Encrypted logins

Ticking "Logins, tokens and keys" asks for a passphrase. Files in that source are encrypted with AES-256-GCM, using a key derived from the passphrase by scrypt.

- The passphrase is not stored in this repo. If you lose it, those files cannot be restored; keep a copy in your password manager.
- Scheduled runs can include logins only if the passphrase is remembered in the macOS Keychain.
- Everything outside this source is stored unencrypted, so keep the GitHub repo private.

## ♻️ Restore on a new Mac

1. Install git, uv and Claude Code, then clone this repo.
2. Quit Claude and Claude Code; they rewrite some of these files while running.
3. Run `uv run GUBBINS.py`, open the Restore tab and pick what to bring back.
4. Enter your passphrase if you are restoring logins.

Transcript folders are named after each project's full path, so they line up again only if the projects sit at the same paths (same user name and folders) on the new machine.

## 🔧 Tech stack

| Part | Tool |
|---|---|
| Interface | Textual (dashboard), Rich (plain terminal runs) |
| Compression | Zstandard, level 9 |
| Encryption | `cryptography`: AES-256-GCM, scrypt |
| Storage | git, GitHub |
| Scheduling | launchd |

---

## 👤 Author

**Marc C. Deller, D.Phil.**  
Structural biologist & drug discovery scientist  

<table>
<tr>
<td>🌐</td><td><a href="https://marcdeller.com" target="_blank" rel="noopener noreferrer">marcdeller.com</a></td>
<td>✉️</td><td><a href="mailto:marc@marcdeller.com">marc@marcdeller.com</a></td>
<td>🐙</td><td><a href="https://github.com/bellcheddar" target="_blank" rel="noopener noreferrer">github.com/bellcheddar</a></td>
</tr>
</table>
