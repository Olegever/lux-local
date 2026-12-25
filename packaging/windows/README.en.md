[Українська](README.md) · **English**

# Windows installer

You need 64-bit Windows 10 or 11. Python does not have to be installed, it is inside.

## Install

1. Download `LuxLocal-Setup-….exe` from the [latest release](https://github.com/Olegever/lux-local/releases/latest), run it and allow administrator rights. The file is not signed yet, so Windows may show a blue warning: **More info**, then **Run anyway**.
2. The gateway runs as the **LuxLocal** service: it starts with Windows even if nobody has signed in.
3. Open **LuxLocal** in the Start menu and create a password. The page then helps to find the dongle and checks the connection. You need the serial numbers of the dongle and the inverter.
4. To open the dashboard on a phone, allow **Access from the home network** there. The address is `https://<computer address>:48891`. The network must be marked as private in Windows.

The computer must not go to sleep: while it sleeps, no history is stored.

Next: [what to do after installing](../../docs/guide.en.md#2-connect-to-the-inverter).

## Everyday use

| Task | How |
|---|---|
| Update | run the new installer; it stops the service itself and keeps the data |
| Stop | the LuxLocal service, **Stop**, or `net stop LuxLocal` as administrator |
| Log | `C:\ProgramData\LuxLocal\data\luxlocal.log` |
| Forgotten password | stop the service, delete `C:\ProgramData\LuxLocal\secrets\auth.json`, start it and create a new password in the dashboard |
| Remove | **Installed apps**, LuxLocal. The data stays in `C:\ProgramData\LuxLocal` |

- **Do not end `python.exe` in Task Manager.** The dongle accepts one connection, and after a killed gateway it may let nobody in until it is restarted.
- Only administrators and the service itself can see the data folder.
- The service runs under its own account without extra rights. Port 48890 is open on this computer only. For port 48891 (https for the home network) the installer adds a firewall rule that works only in networks marked as private in Windows.

## Build

    packaging\windows\build.ps1      # Inno Setup 6 and Python 3.14; the result is in dist\
    packaging\windows\smoke.ps1      # full check, only on a clean Windows you do not mind losing

GitHub does this for every change; the file is in the results of the **Packages** run. When `main` gets a new version (`__version__` in `gateway/luxlocal/__init__.py`), the same run puts the installer into the [releases](https://github.com/Olegever/lux-local/releases/latest). Inside: Python for Windows, [WinSW](https://github.com/winsw/winsw) (runs the gateway as a service) and the libraries from `requirements.txt`.
