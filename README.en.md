<div align="center">

<img src="docs/images/logo.svg" width="96" height="96" alt="">

# lux-local

**Local monitoring and control for LuxPower inverters**

Reads the Wi-Fi dongle over your home network, keeps the history at home,<br>shows it all on your PC and phone, and forecasts your solar output.<br>No vendor cloud, no account.

[![Checks](https://github.com/Olegever/lux-local/actions/workflows/checks.yml/badge.svg?branch=main)](https://github.com/Olegever/lux-local/actions/workflows/checks.yml)
[![Builds](https://github.com/Olegever/lux-local/actions/workflows/packages.yml/badge.svg?branch=main)](https://github.com/Olegever/lux-local/actions/workflows/packages.yml)

[Українська](README.md) · **English**

[Solar forecast](#solar-forecast) · [Installation](#installation) · [Demo](#try-it-without-an-inverter) · [Supported inverters](#supported-inverters) · [Documentation](#documentation)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/en/hero-dark.webp">
  <img src="docs/images/en/hero-light.webp" alt="Dashboard on a PC and a phone: energy flow, grid phases, power chart, solar forecast">
</picture>

<sub>All screenshots show demo mode with invented data.</sub>

</div>

> [!NOTE]
> Early version. Tested only on a **TriP2-LB-3P 15K** with an encrypted dongle. A fresh install only reads: writing to the inverter is off until you turn it on yourself.

## Features

- **Finds the dongle by itself.** At the first setup, and when the router gives the dongle another address.
- **Fully local.** The gateway reads and controls the inverter right in your home network, with no cloud and nobody else's servers. The weather forecast and phone notifications use the internet, and only you turn them on. The dongle itself keeps sending data to the vendor's cloud [until you block its internet access](#how-it-works).
- **Everything on one screen.** Solar, battery, grid, EPS and home, split by phase R, S, T.
- **Solar forecast.** What your panels will give today and tomorrow, and how far to charge the battery overnight. [More](#solar-forecast).
- **Your own history.** Zoomable charts up to 7 days, daily energy and balance. Detailed data is kept for 120 days, events without a limit.
- **Outages.** When the grid was gone, how long the home ran on backup, where the voltage sagged.
- **Battery down to the cell.** Charge, voltage, temperature and spread for every module.
- **Phone notifications.** Outages, low battery, faults, lost connection. Needs an address with a trusted certificate.
- **Problem report.** One file for the developers without serial numbers, addresses, passwords or location; you can read it before you send it.
- **In English and Ukrainian.** The browser picks the language; change it under System → Device.
- **Control, if you allow it.** Settings and charge automation, with [limits and a change log](docs/control.en.md).

<table>
  <tr>
    <td width="50%"><img src="docs/images/en/energy.png" alt="Energy by day and the balance of a day"><br><b>Energy</b>: where it came from and where it went</td>
    <td width="50%"><img src="docs/images/en/outages.png" alt="Grid outages over a week"><br><b>Outages</b>: a week of the grid by the hour</td>
  </tr>
  <tr>
    <td><img src="docs/images/en/battery.png" alt="Battery state by module"><br><b>Battery</b>: every module on its own</td>
    <td><img src="docs/images/en/charts.png" alt="Power chart for a day"><br><b>Charts</b>: from an hour to a week</td>
  </tr>
</table>

## Solar forecast

<div align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/en/forecast-dark.webp">
  <img src="docs/images/en/forecast-light.webp" width="460" alt="Forecast card: solar energy still to come today and tomorrow by the hour, and advice for the night">
</picture>
</div>

- **By the hour, for today and tomorrow.** Bright bars are measured, pale ones are still ahead.
- **Learns from your panels.** The gateway compares the forecasts of the last 30 days with what the panels really gave. No need to describe slope, direction or shade: the location is enough.
- **Mean of three weather models**, so an error in one of them matters less.
- **Advice for the night.** How far to charge from the grid so that tomorrow's sun still fits in the battery.

The forecast is off until you turn it on. The weather comes from [Open-Meteo](https://open-meteo.com/), which only gets your location rounded to about 10 km. Without it, the night advice uses the average of the last 3 days. [How it is calculated](docs/automation.en.md).

## How it works

```mermaid
flowchart LR
    I["Inverter"] --- D["Wi-Fi dongle"]
    D -- home network --> G["lux-local gateway<br>PC, Raspberry Pi or NAS"]
    G --> P["Dashboard on a PC"]
    G --> T["Dashboard on a phone"]
    G --- B[("History on your disk")]
```

- The dongle accepts **one** local connection. Do not use the local mode of the LuxPower app while the gateway runs.
- The dongle itself keeps sending data to the LuxPower cloud. To stop that, block its internet access on your router. Whether it stays stable then has not been tested yet.
- The gateway contacts the outside only for two things you turn on yourself: the weather forecast (location rounded to 0.1°) and phone notifications.

## Installation

| Where | How | Status |
|---|---|---|
| Windows 10 or 11 | [Download the installer](https://github.com/Olegever/lux-local/releases/latest) · [how to install](packaging/windows/README.en.md), runs as a service | Tested automatically with a simulated dongle, not yet on an ordinary PC |
| Linux, Raspberry Pi, NAS | [Docker](packaging/docker/README.en.md) | Tested automatically with a simulated dongle, not yet on a real Pi or NAS |
| Anything with Python 3.13+ | [From source](docs/from-source.en.md) | Tested with a real inverter on Windows, reading only |

You need the serial numbers of the dongle and the inverter. The **[step-by-step guide](docs/guide.en.md)** leads from installing to notifications on your phone, and helps when something does not work.

## Try it without an inverter

You need Python 3.13 or newer.

```sh
cd gateway
python -m venv .venv
.venv/bin/pip install -r requirements.txt      # Windows: .venv\Scripts\pip
.venv/bin/python -m luxlocal --demo            # Windows: .venv\Scripts\python
```

Open http://127.0.0.1:48892. No password or dongle needed, and you can change settings freely: the inverter is invented.

## Supported inverters

| Inverter | Data | Writing |
|---|---|---|
| TriP2-LB-3P 15K | Yes | With your permission; tested only on a simulator so far |
| Other LuxPower models | Raw registers only, no guessed numbers | Always blocked |

Have another model? The gateway makes a file for the developers without your serial number, and a [new map](docs/from-source.en.md#a-new-inverter-model) can be built from it.

## Changing settings

> [!WARNING]
> A wrong setting can cut power to your home or damage the battery. Writing and automation have not been tested on a real inverter yet.

Permission is given only in the file `config.json` on the gateway computer. Every change is checked before and after writing and goes to a log, from which you can restore it. Automation has an "Advice only" mode, and that is the one to start with. [How to allow writing](docs/control.en.md).

## Documentation

| Topic | Where |
|---|---|
| Everything step by step, and troubleshooting | [docs/guide.en.md](docs/guide.en.md) |
| Access from a phone, and a computer without a screen | [docs/access.en.md](docs/access.en.md) |
| Android app (early version) | [docs/android.en.md](docs/android.en.md) |
| Changing inverter settings | [docs/control.en.md](docs/control.en.md) |
| Charge automation and solar forecast | [docs/automation.en.md](docs/automation.en.md) |
| Running from source, tests, project layout, translations | [docs/from-source.en.md](docs/from-source.en.md) |
| Installing on Windows | [packaging/windows](packaging/windows/README.en.md) |
| Installing with Docker | [packaging/docker](packaging/docker/README.en.md) |

## Credits and disclaimer

The register map builds on open projects listed in [NOTICE](NOTICE). This project is independent and not affiliated with LuxPowerTek; LuxPower is a trademark of its owner.

## Licence

[GNU GPL version 3](LICENSE). You may use, change and share the project freely. Whoever distributes a changed version has to publish its code on the same terms. There is no warranty. Third-party parts keep their own licences, listed in [NOTICE](NOTICE).
