# Diktování

České diktování do libovolné aplikace na Macu (Apple čip). Inspirace Wispr Flow.

## Instalace a aktualizace

Jeden příkaz do Terminálu. Stejným příkazem se později aktualizuje.

```bash
curl -fsSL https://raw.githubusercontent.com/Mildotron386/diktovani/main/install.sh | bash
```

## Ovládání

- **Fn klepnout**: start, další klepnutí stop a vložení.
- **Fn podržet**: mluvte, dokud držíte, po puštění se text vloží.
- **Esc** během nahrávání: zrušit.
- **Ctrl + Option + Shift + D**: záložní start/stop.
- Dole na obrazovce je pilulka se stavem (nahrávám s vlnkou hlasu, přepisuji, vloženo, chyba), nahoře v liště ikona s menu.

V Nastavení systému musí být klávesa Globe/Fn nastavená na **Nedělat nic**.

## Jak to funguje

1. Při nahrávání se zvuk zároveň posílá do Gemini Live (pokud je klíč).
2. Po skončení přepíše nahrávku i lokální Whisper (`mlx-community/whisper-large-v3-turbo`, běží na GPU Macu, bez internetu a zdarma).
3. Vloží se první hotový přepis. Gemini Live má přednost, když je hotový nejpozději 0,4 s po Whisperu.
4. Když selžou oba, zkusí se Gemini Flash. Každý krok má tvrdý limit, aplikace se vždy vrátí do stavu Připraveno.
5. Text se vloží přes schránku a Cmd+V, původní schránka se po 1,5 s vrátí. Když se mezitím přepne aplikace, text zůstane ve schránce.

Stabilita dlouhého běhu: dva LaunchAgenty (`cz.diktovani.app`, `cz.diktovani.whisper`) s KeepAlive a ProcessType Interactive, vypnutý App Nap, nový Gemini klient pro každý diktát, obnova mikrofonu po probuzení, automatické znovuzapnutí sledování kláves, hlídač zaseknutí a čistý restart jednou denně v klidu.

## Soubory

| Co | Kde |
| --- | --- |
| Aplikace | `~/Library/Application Support/Diktovani/app` |
| Nastavení a klíč | `~/Library/Application Support/Diktovani/config.env` (nikdy necommitovat) |
| Logy (bez textu diktátu) | `~/Library/Logs/Diktovani/` |
| Model Whisper | `~/.cache/huggingface/hub` |

Volitelné proměnné v `config.env`: `DIKTOVANI_LIVE=false` (jen lokálně), `DIKTOVANI_FLASH_FALLBACK=false`, `DIKTOVANI_TRAILING_SPACE=false`, `DIKTOVANI_SOUNDS=false`, `DIKTOVANI_INPUT_DEVICE=<název mikrofonu>`, `DIKTOVANI_MAX_SECONDS=300`.

## Odinstalace

```bash
bash "$HOME/Library/Application Support/Diktovani/app/uninstall.sh"
```

S parametrem `--stara` se zapne zpět původní aplikace.

## Vývoj

```bash
python -m pytest tests
```

Testy pokrývají logiku bez macOS (stavy, závod přepisů, gesto Fn, Live přepis proti falešnému serveru, úpravu textu).
