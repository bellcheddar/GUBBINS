#!/bin/bash
# GUBBINS installer: sets up what GUBBINS needs, downloads it and starts it.
#
#   curl -fsSL https://raw.githubusercontent.com/bellcheddar/GUBBINS/main/install.sh | bash
#
# Safe to run again: it updates an existing copy and starts it.
#
# What it does, and nothing else:
#   1. Makes sure git is there (on a new Mac, Apple's command line tools).
#   2. Installs uv, which runs GUBBINS, if it is missing. No password needed.
#   3. Downloads GUBBINS to ~/GUBBINS, or updates the copy already there.
#   4. Adds a "gubbins" command in ~/.local/bin.
#   5. Starts the dashboard.
#
# Settings (environment variables), mostly for testing:
#   GUBBINS_DIR        where the app goes            (default ~/GUBBINS)
#   GUBBINS_BIN_DIR    where the gubbins command goes (default ~/.local/bin)
#   GUBBINS_NO_LAUNCH  set to 1 to install without starting the dashboard
set -euo pipefail

REPO_URL="https://github.com/bellcheddar/GUBBINS.git"
DIR="${GUBBINS_DIR:-$HOME/GUBBINS}"
DEFAULT_BIN="$HOME/.local/bin"
BIN="${GUBBINS_BIN_DIR:-$DEFAULT_BIN}"

say()  { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
fail() { printf '\033[1;31mStopped:\033[0m %s\n' "$*" >&2; exit 1; }

[ "$(uname -s)" = "Darwin" ] || fail "GUBBINS runs on macOS only."

# 1. git. /usr/bin/git on a new Mac is a placeholder until Apple's tools are installed.
git_ready() {
  local g; g="$(command -v git || true)"
  [ -n "$g" ] || return 1
  [ "$g" != "/usr/bin/git" ] || xcode-select -p >/dev/null 2>&1
}
if ! git_ready; then
  say "Installing Apple's command line tools (they include git)."
  say "A window will open: click Install and wait. This can take several minutes."
  xcode-select --install >/dev/null 2>&1 || true
  until git_ready; do sleep 5; done
fi

# 2. uv
UV="$(command -v uv || true)"
if [ -z "$UV" ] && [ -x "$HOME/.local/bin/uv" ]; then UV="$HOME/.local/bin/uv"; fi
if [ -z "$UV" ]; then
  say "Installing uv, which runs GUBBINS."
  curl -LsSf https://astral.sh/uv/install.sh | sh >/dev/null
  UV="$HOME/.local/bin/uv"
  [ -x "$UV" ] || fail "uv did not install. See https://docs.astral.sh/uv/ and try again."
fi

# 3. GUBBINS itself
if [ -d "$DIR/.git" ]; then
  say "Updating GUBBINS in $DIR"
  git -C "$DIR" pull --ff-only -q || say "Could not update just now; using the copy already installed."
elif [ -e "$DIR" ]; then
  fail "$DIR already exists and is not a GUBBINS download. Move it, or set GUBBINS_DIR to another folder."
else
  say "Downloading GUBBINS to $DIR"
  git clone -q "$REPO_URL" "$DIR"
fi
[ -f "$DIR/GUBBINS.py" ] || fail "GUBBINS.py is missing from $DIR."

# 4. the gubbins command
mkdir -p "$BIN"
cat > "$BIN/gubbins" <<LAUNCHER
#!/bin/bash
# Starts GUBBINS. Written by install.sh; safe to delete.
UV="\$(command -v uv || true)"
[ -n "\$UV" ] || UV="$UV"
exec "\$UV" run --script "$DIR/GUBBINS.py" "\$@"
LAUNCHER
chmod +x "$BIN/gubbins"

if [ "$BIN" = "$DEFAULT_BIN" ]; then
  case ":$PATH:" in
    *":$BIN:"*) ;;
    *) if ! grep -qs '\.local/bin' "$HOME/.zshrc"; then
         printf '\n# Added by the GUBBINS installer, so the "gubbins" command is found\nexport PATH="$HOME/.local/bin:$PATH"\n' >> "$HOME/.zshrc"
       fi ;;
  esac
fi

say "GUBBINS is installed. To open it again later, open Terminal and type: gubbins"

# 5. start it. When piped from curl, the keyboard has to be reconnected by hand.
if [ "${GUBBINS_NO_LAUNCH:-}" = "1" ]; then exit 0; fi
if [ -t 0 ]; then
  exec "$BIN/gubbins"
elif { : </dev/tty; } 2>/dev/null; then
  exec "$BIN/gubbins" </dev/tty
else
  say "No terminal to show the dashboard in. Open Terminal and type: gubbins"
fi
