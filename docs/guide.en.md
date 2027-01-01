[Українська](guide.md) · **English**

# lux-local step by step

From an empty computer to a working dashboard on your phone. Set aside about half an hour.

[What you need](#what-you-need) · [Install](#1-install-the-gateway) · [Connect](#2-connect-to-the-inverter) · [Phone](#3-open-it-on-your-phone) · [Notifications](#4-turn-on-notifications) · [Pages](#what-each-page-shows) · [Forecast](#solar-forecast-and-night-advice) · [Upkeep](#update-back-up-stop) · [Problems](#when-something-does-not-work)

> [!NOTE]
> Early version. The register map was checked only on a **TriP2-LB-3P 15K** with an encrypted dongle. Older dongles without encryption are not supported yet. Any other LuxPower model shows raw registers instead of readings.

Want to look around first? The [demo](from-source.en.md#demo-without-an-inverter) runs without an inverter.

## What you need

- **A LuxPower inverter with a Wi-Fi dongle** that is already connected to your home Wi-Fi. If the LuxPower app shows your inverter, it is.
- **A computer that is always on**, in the same home network: Windows 10 or 11, Linux, a 64-bit Raspberry Pi or a NAS. While it is off or asleep, no history is stored.
- **Two serial numbers, 10 letters and digits each:** of the dongle and of the inverter. They are usually on the labels of the devices themselves.
- **The dongle's address in your network**, such as `192.168.1.50`. The setup page can look for it; otherwise it is in your router's list of devices. It may change after a restart of the router. The gateway then looks for the dongle itself, but it is safer to reserve the address for the dongle in the router.

The dongle accepts **one** local connection. Close every other program that reads the inverter at home, and do not use the local mode of the LuxPower app while the gateway runs.

## 1. Install the gateway

| Your computer | Instructions |
|---|---|
| Windows 10 or 11 | [Download the installer](https://github.com/Olegever/lux-local/releases/latest) · [how to install](../packaging/windows/README.en.md), runs as a service |
| Linux, Raspberry Pi, NAS | [Docker](../packaging/docker/README.en.md) |
| Anything with Python 3.13 or newer | [From source](from-source.en.md) |

A fresh install only reads the inverter. It cannot change anything until you [allow it yourself](control.en.md).

## 2. Connect to the inverter

<img src="images/en/setup.png" width="380" align="right" alt="Setup page: dongle address, two serial numbers, access from the home network">

1. On the computer with the gateway, open http://127.0.0.1:48890. A computer without a screen is opened from another device with a [one-time code](access.en.md#a-computer-without-a-screen).
2. Create a password of at least 12 characters. A few random words work best. The same password is used on every device.
3. The page looks for the dongle in the home network by itself; press **Find** to search again. If the dongle is not found, enter its address from the router.
4. Enter both serial numbers and press **Check and save**. The check takes a few seconds.
5. Press **Open the dashboard**. The first numbers appear within a minute. Charts fill up from this moment: older history cannot be read from the dongle.

If the check fails only because the inverter is switched off now, press **Save without checking**, which appears after it: the gateway will connect as soon as the dongle answers.

<br clear="right">

**Language.** The dashboard opens in the language of your browser, English or Ukrainian. To change it, use the button at the bottom of the login and setup pages, or **System → Device → Language**. Each browser remembers its own choice, and its notifications come in that language.

## 3. Open it on your phone

1. On the computer with the gateway, open **System → Device → Access** and allow **Access from the home network**.
2. On the phone, in the same Wi-Fi, open the address shown there: `https://<computer address>:48891`.
3. The browser warns once that it does not know the certificate, because the gateway made it itself. Choose **Advanced** and continue to the site.
4. Log in with the password and add the page to the home screen from the browser menu.

On Android you can install [the app](android.en.md) instead. It does not receive notifications yet, those still need the browser.

This works at home only. To open the dashboard from anywhere, and to get notifications, use [Tailscale](access.en.md#from-anywhere-and-for-notifications).

> [!CAUTION]
> Do not forward the ports of the gateway to the internet on your router.

## 4. Turn on notifications

The phone must open the dashboard at an address with a trusted certificate, for example [through Tailscale](access.en.md#from-anywhere-and-for-notifications). Browsers do not allow notifications at the home address with the gateway's own certificate.

Open **System → Notifications**, press **Turn on notifications** and send a test one. Choose what to be told about: outages, low battery, overload, faults, lost connection. Both the phone and the gateway computer need internet.

Enter the rating of your main breaker on **System → Settings**. The overload warning is based on it. Nothing is written to the inverter.

## What each page shows

| Page | What is there |
|---|---|
| **Now** | Energy flow with the CT on the grid input and the power of every phase, today's energy, grid phases, power chart, solar forecast. Tap a part of the diagram for details |
| **Battery** | Charge, limits, every module and its cells |
| **History → Charts** | From one hour to 7 days. Zoom with the wheel or two fingers |
| **History → Energy** | Energy by day and the balance of a chosen day |
| **History → Outages** | When the grid was gone, when the home ran on backup, low voltage |
| **History → Events, Alarms** | Journal, and inverter and battery codes with explanations |
| **System → Device** | Inverter, connection, language, access |
| **System → Notifications** | What this phone is told about |
| **System → Settings** | Inverter settings, view only, and the breaker rating |
| **System → Control** | Changing settings and charge automation, once you allow it |
| **System → All data** | Every value the gateway reads |

**EPS** is the backup output: its loads keep running when the grid goes down. **GRID** is the loads without backup. **R, S, T** are the three phases.

Detailed data is kept for 120 days, events without a limit.

## Solar forecast and night advice

<img src="images/en/control.png" width="760" alt="Control page: charging by grid voltage and night charging, both set to advice only">

1. Open **System → Control**, find **Night charging** and choose **Advice only**. In this mode nothing is written to the inverter.
2. Under **Solar tomorrow** choose **weather forecast** and enter the latitude and longitude of your home. Only a location rounded to about 10 km goes to the weather service.
3. If you know them, enter the panel power and tilt. This makes the first days more accurate; after that the gateway learns from your own panels.

The forecast appears on **Now**, and the advice how far to charge comes half an hour before the night charging window. [How it is calculated](automation.en.md).

Look at the advice for at least a week before you think about automatic mode. Writing to a real inverter has not been tested yet.

## Update, back up, stop

| Task | Windows | Docker | From source |
|---|---|---|---|
| Update | [run the new installer](../packaging/windows/README.en.md#everyday-use) | [new image, then `up -d`](../packaging/docker/README.en.md#everyday-use) | stop, `git pull`, install `requirements.txt` again, start |
| Your data is in | `C:\ProgramData\LuxLocal` | the `data` volume | `config.json`, `data` and `secrets` in the `gateway` folder |
| Stop | `net stop LuxLocal` as administrator | `docker compose stop` | Ctrl+C |

- **Back up** by stopping the gateway, copying the data and starting it again. The copy holds serial numbers, the password hash and notification keys, so keep it private.
- **A damaged file does not stop the gateway.** After a sudden loss of power it takes the last good copy of `config.json`, or the daily copy of the database from `data/backup`, and leaves the damaged file next to it with `.damaged-` in its name. The event journal says what happened. Writing to the inverter is off after `config.json` was restored, and after the database was restored the automation only advises, until you allow it again.
- **The disk is full:** live readings go on, but history is not recorded, and the page says so. Free some space and recording resumes by itself.
- **Always stop the gateway the normal way.** If its process is killed, the dongle may keep the dead connection and let nobody in until it is restarted.
- **Forgotten password:** stop the gateway, delete `secrets/auth.json`, start it and create a new password. History and settings stay.

To remove the gateway altogether: on Windows uninstall LuxLocal under "Installed apps" and, if you do not need the data, delete `C:\ProgramData\LuxLocal`; with Docker `docker compose down` (with `-v` the data goes too); from source just delete the folder. If you have written nothing to the inverter, there is nothing to undo in it.

## What has not been tested yet

- The installer on an ordinary Windows PC, Docker on a real Raspberry Pi or NAS: only automatically, with a simulated dongle.
- Long runs with a real inverter.
- Writing settings and automation on a real inverter.
- The dongle with its internet access blocked.
- Models other than the TriP2-LB-3P 15K.

## When something does not work

| What you see | What to do |
|---|---|
| **Dongle not found** | Check that the computer and the dongle are in the same network, not in a guest one. Enter the address from the router by hand |
| **The dongle did not answer** | Check the address and both numbers. Close the local mode of the LuxPower app and any other program that reads the inverter |
| **The dongle did not accept the encrypted connection** | Check the dongle's serial number. Old dongles without encryption are not supported yet |
| Everything is right, but there is still no answer | Unplug the dongle, wait half a minute and plug it back in |
| Data stopped after it had worked | The gateway reconnects by itself and, if the router gave the dongle another address, finds it (the search repeats every 10 minutes, later once an hour). If that does not help, check the address in the router. |
| **The dongle hangs** | The dongle is in the network but closes every local connection; data may still go to the LuxPower cloud. Pull the dongle out of the inverter for 10 seconds and plug it back in |
| Raw registers instead of readings | Your model has no checked map yet. Download the file for the developers on that page and [send it to us](from-source.en.md#a-new-inverter-model): it has no serial number |
| The phone does not open the home address | Use `https`, not `http`, and port 48891. On Windows, mark the network as private |
| No notifications | See what the Notifications page says. The address must have a trusted certificate |
| No forecast | It needs a location, internet on the gateway computer and night charging in advice or automatic mode |
| Wrong time on Docker | Set your [time zone](../packaging/docker/README.en.md#everyday-use) |

If this does not help, open **System → Device → Problem report** and open an issue with that report. Say which inverter you have, how you installed the gateway and what the page shows. Read the report before you send it. **Do not post** serial numbers, `config.json`, the `secrets` folder or the whole log.

## What leaves your home

- **The gateway** contacts the outside only for two things you turn on yourself: the weather forecast (rounded location) and phone notifications (encrypted, through your browser's push service).
- **The dongle** keeps sending data to the LuxPower cloud, whether the gateway runs or not. To stop that, block its internet access in the router. Whether it stays stable then has not been tested yet.
