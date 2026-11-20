#!/bin/bash
# Odinstalace Diktování. S parametrem --stara zapne zpět starou aplikaci od ChatGPT.
#   bash "$HOME/Library/Application Support/Diktovani/app/uninstall.sh" --stara
set -uo pipefail

UID_NUM="$(id -u)"
AGENTS="$HOME/Library/LaunchAgents"
APP="$HOME/Library/Application Support/Diktovani"
OLD_LABEL="com.example.gemini-dictation"

for label in cz.diktovani.app cz.diktovani.whisper; do
  launchctl bootout "gui/$UID_NUM/$label" 2>/dev/null || true
  rm -f "$AGENTS/$label.plist"
done
rm -rf "$APP"
echo "Diktování odinstalováno. (Model zůstal v ~/.cache/huggingface, smazat jde ručně.)"

if [ "${1:-}" = "--stara" ] && [ -f "$AGENTS/$OLD_LABEL.plist.vypnuto" ]; then
  mv "$AGENTS/$OLD_LABEL.plist.vypnuto" "$AGENTS/$OLD_LABEL.plist"
  launchctl bootstrap "gui/$UID_NUM" "$AGENTS/$OLD_LABEL.plist"
  echo "Stará aplikace je zase zapnutá."
fi
