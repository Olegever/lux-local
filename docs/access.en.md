[Українська](access.md) · **English**

# Access from a phone and other devices

## At home

Allow **Access from the home network** on the setup page (System → Device → Access). The dashboard opens at `https://<computer address>:48891`.

- The gateway makes the certificate itself, so the browser warns about it once. Phone notifications do not work at this address: browsers allow them only with a trusted certificate.
- Do not forward this port to the internet on your router.

## From anywhere, and for notifications

[Tailscale](https://tailscale.com/) joins your devices into a private network and gives an address with a trusted certificate.

1. Install Tailscale on the gateway computer and on the phone, and sign in with the same account.
2. On the gateway computer run `tailscale serve --bg localhost:48890`. If it asks you to enable HTTPS, open the link it shows.
3. On the phone, open the address shown by `tailscale serve status`; it ends in `.ts.net`.

Only devices in your Tailscale network can see the dashboard, and the password is still needed. Do not put another reverse proxy or tunnel in front of the gateway: it can tell visitors from outside only when they come through Tailscale. To turn it off, run `tailscale serve --https=443 off`.

## A computer without a screen

On a Raspberry Pi or NAS, start the gateway with `--lan` or with `LUXLOCAL_LAN=1` (Docker already does). If there is no password yet, the gateway writes a one-time code to its log and to `gateway/data/setup.code`. Open the dashboard from another device and enter this code together with a new password.
