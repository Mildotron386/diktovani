# Handover: Diktování (stav 2026-11-30, verze 1.4.0)

Pro dalšího vývojáře nebo AI. Uživatel (Miloš) není programátor: chce co nejméně ruční práce, česky a stručně, pokyny jako očíslované kroky s příkazy do Terminálu. Nic placeného. Nikdy nevypisovat API klíč ani diktovaný text.

## Kde co je

- **Kód (jediná platná verze):** https://github.com/Mildotron386/diktovani, větev `main`. Popis funkcí a ovládání je v `README.md`.
- **Na Macu uživatele** (MacBook Air M4, jeden monitor):
  - aplikace: `~/Library/Application Support/Diktovani/app`, venv vedle v `venv`
  - nastavení a Gemini klíč: `~/Library/Application Support/Diktovani/config.env`
  - logy (bez textu diktátu): `~/Library/Logs/Diktovani/diktovani.log` a `whisper.log`
  - LaunchAgenty: `~/Library/LaunchAgents/cz.diktovani.app.plist` a `cz.diktovani.whisper.plist`
  - model Whisper: `~/.cache/huggingface/hub`
  - Python: Homebrew 3.13 (stejný jako u staré aplikace, kvůli oprávněním v macOS)
- **Instalace i aktualizace** jedním příkazem (stáhne `main` z GitHubu, zachová nastavení):
  `curl -fsSL https://raw.githubusercontent.com/Mildotron386/diktovani/main/install.sh | bash`
- **Stará aplikace od ChatGPT:** `~/Chatgpt/gemini-macos-dictation`, vypnutá (plist přejmenovaný na `.vypnuto`), zatím nesmazaná. Vrácení zpět: `uninstall.sh --stara`.

## Architektura v kostce

- `cz.diktovani.app`: Python + PyObjC aplikace v liště. Fn přes CGEventTap (klepnutí = start/stop, podržení = mluv), mikrofon `sounddevice`, plovoucí pilulka se stavem (`mac/ui.py`), vložení přes schránku + Cmd+V s obnovou schránky (`mac/paste.py`). Stavový automat s tvrdými limity: `coordinator.py`, závod přepisů `race.py`.
- `cz.diktovani.whisper`: lokální server MLX Whisper `large-v3-turbo` na `127.0.0.1:47321` (`whisper_server.py`), model se zahřívá při stisku Fn a po probuzení, paměť zamčená přes `mx.set_wired_limit`.
- Gemini: Live (`gemini-3.5-transcribe-live`) běží souběžně s Whisperem, Flash-Lite je poslední záloha (`engines/gemini.py`). Nový klient pro každý diktát.
- Testy: `python -m pytest tests` (logika bez macOS, 39 testů). Kód pro macOS jde ověřit jen na Macu uživatele.

## Historie problémů a oprav

1. Stará aplikace: Gemini Live často bez výsledku, Flash 9 až 12 s, po chybě 503 se zasekla. Proto nová aplikace s lokálním Whisperem.
2. 1.1: první přepis po nečinnosti trval 6 až 14 s (macOS odložil model z paměti). Opraveno zahříváním a zamčením paměti. **Zatím neověřeno daty z logu.**
3. 1.0.1 až 1.4: pilulka se někdy neukazovala, hlavně u aplikací přes celou obrazovku a po dnech běhu. Restart vždy pomohl. 1.4 vytváří okénko znovu pro každý diktát, 1.3 ověřuje viditelnost a zapisuje `Pilulka ověřena: vidět=…` do logu. **Zatím neověřeno po několika dnech běhu.**

## Otevřené body

1. Gemini Live od začátku vrací `InvalidStatus` při připojení (od 1.1 se loguje HTTP kód). Zjistit příčinu (název modelu, verze API, kvóta), nebo Live natrvalo vypnout (`DIKTOVANI_LIVE=false`). Vše teď přepisuje Whisper za 1 až 2 s.
2. Po pár dnech zkontrolovat log: `grep -E "Hotovo:|Zahřátí|Pilulka ověřena|selhal" ~/Library/Logs/Diktovani/*.log | tail -n 60`.
3. Whisper u 68s nahrávky vrátil jen 74 znaků (2026-11-26). Mohlo jít o ticho, ale pokud se to opakuje, zkontrolovat `no_speech_threshold`.
4. Až bude vše týden stabilní, smazat starou aplikaci.
