#!/bin/bash
# Run by GUBBINS.app. GUBBINS is a terminal dashboard, so this opens Terminal and runs the
# installer there: it installs GUBBINS the first time, and updates and starts it after that.
# The two files are written fresh into the user's cache folder so Terminal opens ordinary
# local files rather than ones inside a downloaded app.
set -euo pipefail
RES="$(cd "$(dirname "$0")" && pwd)"
WORK="$HOME/Library/Caches/GUBBINS"
mkdir -p "$WORK"
cat "$RES/install.sh" > "$WORK/install.sh"
cat > "$WORK/GUBBINS.command" <<COMMAND
#!/bin/bash
clear
exec /bin/bash "$WORK/install.sh"
COMMAND
chmod +x "$WORK/GUBBINS.command"
exec /usr/bin/open -a Terminal "$WORK/GUBBINS.command"
