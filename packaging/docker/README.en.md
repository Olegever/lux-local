[Українська](README.md) · **English**

# Docker: Linux, Raspberry Pi, NAS

You need a 64-bit system (amd64 or arm64) and Docker with Compose. The computer must be in the same network as the dongle.

## Install

First set your time zone: create a file `.env` beside `compose.yaml` with a line such as `TZ=Europe/Warsaw`. Without it the gateway uses Kyiv time.

From the repository:

    docker compose -f packaging/docker/compose.yaml up -d --build

From a ready archive that lies beside `compose.yaml` (the file for a Raspberry Pi ends in `arm64`, for a PC and most NAS in `amd64`):

    docker load -i lux-local-docker-arm64.tar.gz
    docker compose up -d --no-build

The commands below are for the archive. From the repository, add `-f packaging/docker/compose.yaml` to them.

## First login

1. Look up the one-time code: `docker compose exec lux-local cat /data/data/setup.code`. It is in the log too.
2. From a phone or PC in the home network open `https://<address of this computer>:48891`. The browser warns about the certificate once: the gateway makes it itself.
3. Enter the code and create a password. The page then helps to find the dongle and checks the connection. You need the serial numbers of the dongle and the inverter.

On the computer itself the dashboard opens without a code: http://127.0.0.1:48890.

Next: [what to do after installing](../../docs/guide.en.md#2-connect-to-the-inverter).

## Everyday use

| Task | Command |
|---|---|
| Log | `docker compose logs -f` |
| Stop | `docker compose stop` |
| Update | load the new archive (`docker load`) or get the new code, then `docker compose up -d` (with code, add `--build`) |
| Forgotten password | `docker compose exec lux-local rm /data/secrets/auth.json`, then `docker compose restart` and a new code, as at the first login |
| Copy all data | `docker compose stop`, then `docker compose cp lux-local:/data ./backup` and `docker compose start` |
| Remove, keep the data | `docker compose down` |

- **Do not use `docker kill` or `docker rm -f`.** The dongle accepts one connection, and after a killed gateway it may let nobody in until it is restarted. A normal stop closes the connection.
- `docker compose down -v` deletes the history too.
- To change the time zone later, edit `.env` and run `docker compose up -d`.
- Instead of a volume you can use a folder: `./data:/data`. It must belong to user 1000: `sudo chown 1000:1000 data`.
- Do not forward port 48891 to the internet on your router. For access from outside use a VPN, for example [Tailscale](../../docs/access.en.md).
- Do not replace `network_mode: host` with `ports: 48890:48890`: port 48890 has no encryption, and the whole home network would count as this computer.
- In Docker Desktop for Windows and Mac, host networking has to be turned on in the settings (Resources, Network). On Windows the [installer](../windows/README.en.md) is simpler.
