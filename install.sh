#!/bin/bash
# Instalace a aktualizace Diktování. Spouští se jedním příkazem:
#   curl -fsSL https://raw.githubusercontent.com/Mildotron386/diktovani/main/install.sh | bash
# Opakované spuštění = aktualizace na nejnovější verzi (nastavení a klíč zůstávají).
set -euo pipefail

REPO="Mildotron386/diktovani"
BRANCH="${DIKTOVANI_BRANCH:-main}"
APP="$HOME/Library/Application Support/Diktovani"
LOGS="$HOME/Library/Logs/Diktovani"
AGENTS="$HOME/Library/LaunchAgents"
OLD_DIR="$HOME/Chatgpt/gemini-macos-dictation"
OLD_LABEL="com.example.gemini-dictation"
APP_LABEL="cz.diktovani.app"
WHISPER_LABEL="cz.diktovani.whisper"
UID_NUM="$(id -u)"

say() { printf '\n\033[1m%s\033[0m\n' "$1"; }
fail() { printf '\n\033[31mChyba: %s\033[0m\n' "$1"; exit 1; }

[ "$(uname -s)" = "Darwin" ] || fail "Tohle je jen pro macOS."
[ "$(uname -m)" = "arm64" ] || fail "Lokální přepis potřebuje Mac s čipem Apple (M1 a novější)."

mkdir -p "$APP" "$LOGS" "$AGENTS"

# ---------- 1. Python ----------
say "1/6 Hledám Python"
py_ok() { "$1" -c 'import sys,platform; sys.exit(0 if sys.version_info>=(3,10) and platform.machine()=="arm64" else 1)' 2>/dev/null; }
PY=""
# Nejdřív stejný Python jako stará aplikace: macOS mu už dal oprávnění (klávesy, mikrofon).
if [ -x "$OLD_DIR/.venv/bin/python" ]; then
  cand="$("$OLD_DIR/.venv/bin/python" -c 'import sys; print(getattr(sys, "_base_executable", sys.executable))' 2>/dev/null || true)"
  if [ -n "$cand" ] && py_ok "$cand"; then PY="$cand"; fi
fi
if [ -z "$PY" ]; then
  for cand in /opt/homebrew/bin/python3.13 /opt/homebrew/bin/python3.12 /opt/homebrew/bin/python3.11 \
              /Library/Frameworks/Python.framework/Versions/3.13/bin/python3 \
              /Library/Frameworks/Python.framework/Versions/3.12/bin/python3; do
    if [ -x "$cand" ] && py_ok "$cand"; then PY="$cand"; break; fi
  done
fi
if [ -z "$PY" ]; then
  echo "Python nenalezen, instaluji ho (uv, zdarma)."
  if [ ! -x "$HOME/.local/bin/uv" ]; then curl -LsSf https://astral.sh/uv/install.sh | sh >/dev/null; fi
  "$HOME/.local/bin/uv" python install 3.12 >/dev/null
  PY="$("$HOME/.local/bin/uv" python find 3.12)"
fi
echo "Python: $PY"

# ---------- 2. Kód ----------
say "2/6 Stahuji aplikaci"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
curl -fsSL "https://github.com/$REPO/archive/refs/heads/$BRANCH.tar.gz" -o "$TMP/app.tar.gz"
mkdir -p "$TMP/src"
tar -xzf "$TMP/app.tar.gz" -C "$TMP/src" --strip-components=1
rm -rf "$APP/app.new"
mkdir -p "$APP/app.new"
cp -R "$TMP/src/diktovani" "$TMP/src/requirements.txt" "$TMP/src/requirements-whisper.txt" "$TMP/src/uninstall.sh" "$APP/app.new/"
rm -rf "$APP/app.old"
if [ -d "$APP/app" ]; then mv "$APP/app" "$APP/app.old"; fi
mv "$APP/app.new" "$APP/app"

# ---------- 3. Knihovny ----------
say "3/6 Instaluji knihovny (poprvé pár minut)"
VENV="$APP/venv"
if [ -x "$VENV/bin/python" ]; then
  cur="$("$VENV/bin/python" -c 'import sys; print(getattr(sys, "_base_executable", sys.executable))' 2>/dev/null || true)"
  if [ "$cur" != "$PY" ]; then rm -rf "$VENV"; fi
fi
if [ ! -x "$VENV/bin/python" ]; then "$PY" -m venv "$VENV"; fi
"$VENV/bin/python" -m pip install -q --upgrade pip
"$VENV/bin/python" -m pip install -q -r "$APP/app/requirements.txt"
"$VENV/bin/python" -m pip install -q -r "$APP/app/requirements-whisper.txt"
"$VENV/bin/python" -m pip install -q --no-deps "mlx-whisper==0.4.3"

# ---------- 4. Nastavení a klíč ----------
say "4/6 Nastavení"
CFG="$APP/config.env"
if [ ! -f "$CFG" ]; then
  KEYLINE=""
  if [ -f "$OLD_DIR/.env" ]; then
    KEYLINE="$(grep -E '^[[:space:]]*GEMINI_API_KEY=' "$OLD_DIR/.env" | head -n 1 | sed 's/^[[:space:]]*//' || true)"
  fi
  if [ -z "$KEYLINE" ] && [ -r /dev/tty ]; then
    printf 'Vložte Gemini API klíč (nebo jen Enter = bez Gemini, jen lokální přepis): '
    KEY=""
    read -rs KEY < /dev/tty || KEY=""
    echo
    if [ -n "$KEY" ]; then KEYLINE="GEMINI_API_KEY=$KEY"; fi
  fi
  umask 077
  echo "# Nastavení Diktování. Klíč nikomu neposílejte." > "$CFG"
  if [ -n "$KEYLINE" ]; then echo "$KEYLINE" >> "$CFG"; fi
  chmod 600 "$CFG"
  if [ -n "$KEYLINE" ]; then echo "API klíč převzat (nevypisuji ho)."; else echo "Bez Gemini klíče: poběží jen lokální přepis."; fi
else
  echo "Nastavení zůstává beze změny."
fi

# ---------- 5. Lokální model ----------
say "5/6 Připravuji lokální přepis (poprvé stahuje model zhruba 1,6 GB)"
PYTHONPATH="$APP/app" "$VENV/bin/python" -m diktovani.whisper_server --download

# ---------- 6. Spuštění ----------
say "6/6 Spouštím"
# Stará aplikace od ChatGPT: vypnout, ale nemazat (zůstává jako záloha).
if launchctl print "gui/$UID_NUM/$OLD_LABEL" >/dev/null 2>&1; then
  launchctl bootout "gui/$UID_NUM/$OLD_LABEL" 2>/dev/null || true
  echo "Stará aplikace vypnuta (složka zůstává jako záloha)."
fi
if [ -f "$AGENTS/$OLD_LABEL.plist" ]; then
  mv "$AGENTS/$OLD_LABEL.plist" "$AGENTS/$OLD_LABEL.plist.vypnuto"
fi

write_plist() {
  label="$1"; module="$2"; logname="$3"
  cat > "$AGENTS/$label.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$label</string>
  <key>ProgramArguments</key>
  <array>
    <string>$VENV/bin/python</string>
    <string>-m</string>
    <string>$module</string>
  </array>
  <key>WorkingDirectory</key><string>$APP/app</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PYTHONPATH</key><string>$APP/app</string>
    <key>PYTHONUNBUFFERED</key><string>1</string>
  </dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ProcessType</key><string>Interactive</string>
  <key>ThrottleInterval</key><integer>5</integer>
  <key>StandardOutPath</key><string>$LOGS/$logname.out.log</string>
  <key>StandardErrorPath</key><string>$LOGS/$logname.err.log</string>
</dict>
</plist>
PLIST
}

write_plist "$WHISPER_LABEL" "diktovani.whisper_server" "whisper"
write_plist "$APP_LABEL" "diktovani" "diktovani"

for label in "$WHISPER_LABEL" "$APP_LABEL"; do
  launchctl bootout "gui/$UID_NUM/$label" 2>/dev/null || true
done
sleep 1
launchctl bootstrap "gui/$UID_NUM" "$AGENTS/$WHISPER_LABEL.plist"
launchctl bootstrap "gui/$UID_NUM" "$AGENTS/$APP_LABEL.plist"
rm -rf "$APP/app.old"

sleep 3
if launchctl print "gui/$UID_NUM/$APP_LABEL" 2>/dev/null | grep -q "state = running"; then
  say "Hotovo. Diktování běží."
  echo "Nahoře v liště je ikona mikrofonu. Klepněte na Fn, mluvte, klepněte znovu."
  echo "Nebo Fn podržte, mluvte a pusťte."
  echo
  echo "Pokud macOS ukáže okno s oprávněním (Sledování vstupu, Zpřístupnění, Mikrofon),"
  echo "klikněte na Povolit nebo Otevřít Nastavení a zapněte tam Python."
else
  fail "Aplikace se nespustila. Pošlete výstup: tail -n 40 \"$LOGS/diktovani.err.log\""
fi
