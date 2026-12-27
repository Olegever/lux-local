[Українська](from-source.md) · **English**

# Running from source

You need Python 3.13 or newer.

    cd gateway
    python -m venv .venv
    .venv/bin/pip install -r requirements.txt      # Windows: .venv\Scripts\pip
    .venv/bin/python -m luxlocal                   # Windows: .venv\Scripts\python

Open http://127.0.0.1:48890 on the same computer. The page asks you to create a password, helps to find the dongle and checks the connection. You need the serial numbers of the dongle and the inverter. Settings are stored in `gateway/config.json`; [`config.example.json`](../gateway/config.example.json) is an example.

- The dongle accepts **one** local connection. Do not use the local mode of the LuxPower app while the gateway runs.
- Do not kill the gateway process: the dongle may hang with the old session. To stop it, press Ctrl+C or create the file `gateway/data/stop.request`. On Linux a plain `kill` (SIGTERM) is fine too.
- `LUXLOCAL_HOME` sets another folder for `config.json`, `data` and `secrets`.
- Reading locally does not stop the data going to the LuxPower cloud. For that, block the dongle's internet access in the router.

## Demo without an inverter

    cd gateway
    .venv/bin/python -m luxlocal --demo

The dashboard opens at http://127.0.0.1:48892 without a password. No dongle or `config.json` is needed. The home, sun, battery and outages are invented: each time, [`demo.py`](../gateway/luxlocal/demo.py) prepares a week of history and continues it live. The demo has its own database in `gateway/data/demo` and can run beside the real gateway.

Writing is on in the demo, because it changes only a model in memory. The registers it reacts to (charging power and limits, grid charging windows, discharge limits) are listed in `EFFECTIVE`. A restart brings everything back.

## Checks

    cd gateway && python -m unittest discover -s tests
    python tools/check_private.py --history

## What is where

| Path | What it is |
|---|---|
| `gateway/luxlocal` | the gateway: dongle link, database, events, notifications, web server |
| `gateway/luxlocal/maps` | register map: `catalog.csv` is edited by people, `trip2.json` is built by `tools/build_map.py` |
| `gateway/web` | the dashboard |
| `gateway/web/lang` | translations |
| `gateway/tests` | tests |
| `packaging` | [Docker](../packaging/docker/README.en.md) and the [Windows installer](../packaging/windows/README.en.md) |
| `tools/check_private.py` | looks for serial numbers, home addresses and other personal data |

## Translations

Texts in the code are Ukrainian. The English ones are in [`web/lang/en.json`](../gateway/web/lang/en.json), where the Ukrainian text is the key: `text` holds the pages, `gateway` holds what the Python code says (events, errors, notifications). `{0}`, `{1}` stand for values and must stay in the translation. A part after `|` in a key only explains the context.

- **New text on a page:** write it in Ukrainian inside `T("…")`, or ``T`… ${value}` `` with values, and add the translation. `test_i18n` fails while one is missing.
- **Another language:** the page offers a switch between two languages, Ukrainian and English. A third one needs its own file beside `en.json` and changes in [`i18n.py`](../gateway/luxlocal/i18n.py) and [`i18n.js`](../gateway/web/i18n.js).

## A new inverter model

The register map was checked only on a TriP2-LB-3P 15K. The gateway recognises another inverter by itself, stores its data and shows raw registers, not guessed numbers. Writing to such an inverter is always blocked.

One database keeps the history of one inverter. For another inverter make a new empty folder and name it in `LUXLOCAL_HOME`; a new dongle address does not need this.

To get a model added, download the file for the developers on the raw registers page and attach it to an issue; it has no serial number. A new model is added as a map in `gateway/luxlocal/maps` and a line in [`models.py`](../gateway/luxlocal/models.py).
