# 🗄️ GUBBINS

> **Git Upload of Bot Brains, Instructions, Notes & Settings: every bit of Claude that your project repos miss, backed up to one private repo of its own.**

![python](https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white) ![textual](https://img.shields.io/badge/interface-Textual%20dashboard-467FF7) ![single file](https://img.shields.io/badge/single%20file-uv%20run-00897B) ![encryption](https://img.shields.io/badge/logins-AES--256--GCM-9b51e0) ![platform](https://img.shields.io/badge/platform-macOS-467FF7?logo=apple&logoColor=white) ![author](https://img.shields.io/badge/author-Marc%20C.%20Deller%2C%20D.Phil.-1C244B)

<table>
<tr>
<td>🌐 <b>Website</b></td><td><a href="https://marcdeller.com" target="_blank" rel="noopener noreferrer">marcdeller.com</a> · <a href="https://mdeller.com" target="_blank" rel="noopener noreferrer">mdeller.com</a></td>
<td>✉️ <b>Contact</b></td><td><a href="mailto:marc@marcdeller.com">marc@marcdeller.com</a></td>
<td>🐙 <b>GitHub</b></td><td><a href="https://github.com/bellcheddar/GUBBINS" target="_blank" rel="noopener noreferrer">github.com/bellcheddar/GUBBINS</a></td>
</tr>
</table>

---

GUBBINS: **G**it **U**pload of **B**ot **B**rains, **I**nstructions, **N**otes & **S**ettings. It is a single Python script that backs up and restores Claude and Claude Code state with git. Project code lives in each project's own repo; GUBBINS backs up what those repos do not: global settings, skills, plugin lists, project memory, transcripts, desktop app settings and, if switched on, encrypted logins.

Why it matters: a working Claude setup is months of accumulated settings, skills, memory and conversation history, almost none of which sits inside a project folder, so a lost or replaced Mac takes all of it with it. GUBBINS puts the lot under version control in a form GitHub will accept, with large transcripts sliced and compressed and anything sensitive encrypted before it leaves the machine. It is useful for: moving to a new Mac, recovering from a wiped `~/.claude`, keeping transcripts after Claude clears them out, and seeing what changed in your setup over time.

<p align="center">
<img src="docs/screenshot.png" alt="The GUBBINS dashboard in a terminal window, after a backup of demo data" width="900">
</p>

<p align="center"><sub>The dashboard after a first backup, before GitHub is connected. The sizes and paths shown are demo data.</sub></p>

## 🏗️ Architecture

How a backup and a restore flow through the app:

<p align="center">
<img src="docs/architecture.svg" alt="Backup flow: sources on this Mac are scanned, stored as plain copies, compressed slices or encrypted files, committed to the separate backup repo and pushed to a private GitHub repo. Restore flow: the manifest is read, files are rebuilt, a safety copy is made and files are written back." width="900">
</p>

The whole app is one file, `GUBBINS.py`, laid out in this order:

```text
GUBBINS.py
│
├── constants ............ brand colours, paths, slice and batch sizes
│   └── GROUPS             the nine built-in sources, plus extras
│
├── helpers
│   ├── iter_files()       walk one source, skipping caches and .git
│   └── scan()             file count and size of every source
│
├── encryption
│   ├── Vault              scrypt key, AES-256-GCM encrypt and decrypt
│   └── keychain_get/set   read and remember secrets in the macOS Keychain
│
├── reporter
│   ├── Reporter           progress and log interface
│   └── RichReporter       plain terminal output for --auto and --restore
│
├── engine
│   └── Engine
│       ├── store()        plain copy, slice + zstd, or encrypt
│       ├── backup()       scan, store, update the manifest
│       ├── commit()       commit in batches of 400 MB or less
│       └── restore()      rebuild files, safety copy, write back
│
├── git and schedule
│   ├── check_location()   backup repo must be separate from the app
│   ├── remote_visibility()  private, public or unknown
│   ├── push_all()         push one commit at a time, private remotes only
│   ├── github_state()     is gh installed and signed in
│   ├── github_login()     run the GitHub CLI sign-in
│   ├── connect_github()   create or connect the private backup repo
│   └── install_schedule() daily launchd job
│
├── dashboard
│   └── run_dashboard()
│       ├── Dashboard      Back up, Restore and History tabs
│       └── Confirm, Passphrase, PickPath   dialogs
│
└── command line
    └── main()             flags, then dashboard or a run with no interface
```

## 🔒 Where backups go

This repo holds the app only. Your backups go to a separate git repo, which must stay private.

| Setting | Value |
|---|---|
| Default backup repo | A folder named `GUBBINS-backup` next to the app folder |
| Change it | `--repo PATH`, or the environment variable `GUBBINS_REPO` |
| GitHub remote | The Connect GitHub button, or `--create-repo`, creates a private repo named after the backup folder under your GitHub account and connects the backup folder to it. If a private repo of that name already exists, it connects to that instead |

GUBBINS enforces the separation:

- It refuses to run if the backup repo is the app folder, or sits inside it.
- It refuses to back up if the backup repo's GitHub remote is public.
- It refuses to connect to an existing GitHub repo that is not private.
- It only pushes to a GitHub remote it can confirm is private. If it cannot check (for example, when offline), it commits locally and does not push.

## 🐙 Create the backup repo on GitHub

GUBBINS can create the private GitHub repo for your backups and connect the backup folder to it. You do this once.

1. Install the GitHub CLI: `brew install gh` (or see [cli.github.com](https://cli.github.com)).
2. Sign in to GitHub. Either run `gh auth login` yourself (choose GitHub.com, HTTPS and "Login with a web browser"), or skip this step: if you are not signed in, GUBBINS starts the same sign-in for you. The GitHub CLI shows a one-time code and opens your browser; paste the code there and approve.
3. Create the repo, in either of two ways:
   - In the dashboard, press **Connect GitHub** and confirm.
   - From the command line, run `uv run GUBBINS.py --create-repo`.

<table>
<tr>
<td><img src="docs/github-sign-in.png" alt="The Sign in to GitHub dialog" width="440"></td>
<td><img src="docs/github-connect.png" alt="The Connect GitHub dialog" width="440"></td>
</tr>
</table>

| Situation | What GUBBINS does |
|---|---|
| No repo of that name on your account | Creates it as private, connects the backup folder and pushes any backups already made |
| A private repo of that name already exists | Connects to it instead |
| A repo of that name exists but is not private | Refuses, and tells you to make it private or pick another folder name with `--repo` |
| The GitHub CLI is missing | Tells you how to install it |
| You are not signed in | Starts the GitHub sign-in, then carries on |

The repo is named after the backup folder, so the default is `GUBBINS-backup` under your own account. GUBBINS never sees your GitHub password: the sign-in is handled by the GitHub CLI, which also sets git up to push with that login. Scheduled runs do not start a sign-in; they commit locally until you have connected.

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
| GitHub CLI (`gh`) | Only needed to create the backup repo on GitHub; see the section above |
| Python 3.11 or later | Supplied by uv if missing |

Dependencies (installed automatically by uv): `textual`, `zstandard`, `cryptography`.

## 🚀 Usage

### Step by step, if this is all new to you

You do not need to know git or the command line. You will copy a few lines into the Terminal app, one at a time, and press Return after each.

1. **Open Terminal.** Press Command and Space together, type `Terminal` and press Return. A window with a text prompt opens.
2. **Install Homebrew**, a free tool that installs other tools. Paste this line and press Return. It asks for your Mac password (nothing shows as you type; that is normal) and takes a few minutes.
   ```bash
   /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
   ```
   When it finishes it may print two or three lines under "Next steps". If it does, copy and run those too.
3. **Install the three tools GUBBINS needs.**
   ```bash
   brew install uv git gh
   ```
4. **Download GUBBINS** into your Documents folder.
   ```bash
   cd ~/Documents
   git clone https://github.com/bellcheddar/GUBBINS.git
   ```
5. **Start it.** The first start takes a little longer while it fetches what it needs.
   ```bash
   cd ~/Documents/GUBBINS
   uv run GUBBINS.py
   ```
6. **Make your first backup.** A full-screen dashboard opens, and you can use the mouse in it. Leave the ticked sources as they are and click **Back up now**. The bar fills as it works and the Activity box says when it has finished. Your backup is now in a new folder, `GUBBINS-backup`, next to the GUBBINS folder.
7. **Send the backup to GitHub**, so it survives if the Mac is lost. You need a free account from [github.com](https://github.com). Click **Connect GitHub** and follow the prompts: a short code appears, your browser opens, and you paste the code and approve. GUBBINS then creates a private storage space (a "repo") that only you can see, and uploads the backup.
8. **Keep it up to date.** Click **Schedule daily** to back up every morning at 09:00 without doing anything.
9. **Quit** by pressing `q`.

To open GUBBINS again later, open Terminal and repeat step 5. To get everything back on a new Mac, see the "Restore on a new Mac" section below.

### Commands

Run everything from the app folder.

```bash
uv run GUBBINS.py                  # open the dashboard
uv run GUBBINS.py --auto           # back up the saved selection, no interface
uv run GUBBINS.py --list           # show every source with its size
uv run GUBBINS.py --create-repo    # create the private backup repo on GitHub
uv run GUBBINS.py --restore --yes  # restore everything in the backup repo onto this Mac
uv run GUBBINS.py --repo PATH      # use another backup repo
```

| Option | What it does |
|---|---|
| (none) | Opens the dashboard |
| `--auto` | Backs up the saved selection without the dashboard |
| `--restore` | Restores from the backup repo without the dashboard |
| `--repo PATH` | Uses another backup repo folder |
| `--groups a,b` | Limits `--auto` or `--restore` to the listed source ids |
| `--yes` | Does not ask before restoring |
| `--no-push` | Commits but does not push |
| `--list` | Shows every source with its file count and size |
| `--create-repo` | Creates the private backup repo on GitHub, connects the backup folder to it and pushes any backups already made |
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

All paths are inside the backup repo.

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

- The passphrase is not stored in either repo. If you lose it, those files cannot be restored; keep a copy in your password manager.
- Scheduled runs can include logins only if the passphrase is remembered in the macOS Keychain.
- Everything outside this source is stored unencrypted, which is why the backup repo must stay private.

## ♻️ Restore on a new Mac

1. Install git, uv and Claude Code, then clone this repo and clone your backup repo next to it as `GUBBINS-backup`.
2. Quit Claude and Claude Code; they rewrite some of these files while running.
3. In the app folder run `uv run GUBBINS.py`, open the Restore tab and pick what to bring back.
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

## ✅ To do

Done:

- [x] Full-screen dashboard with Back up, Restore and History tabs
- [x] Transcripts and large files sliced and compressed to fit GitHub's limits
- [x] Incremental runs that skip unchanged files and slices
- [x] Opt-in encrypted backup of logins, tokens and keys
- [x] Backups kept in a separate repo, with a check that its GitHub remote is private
- [x] Daily scheduled run with launchd
- [x] Create the private backup repo on GitHub from the dashboard or with `--create-repo`
- [x] Guided GitHub sign-in for new users

Still to add:

- [ ] Restore a single file, or the state from an earlier backup, rather than the latest of everything
- [ ] A verify command that checks every stored file against the manifest
- [ ] A preview of what a restore would change before it runs
- [ ] Change the passphrase without starting a new backup repo
- [ ] Trim old transcript history when the backup repo nears GitHub's 5 GB guideline
- [ ] Linux and Windows support (the Keychain and launchd parts are macOS only)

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
