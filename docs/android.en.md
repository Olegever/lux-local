[Українська](android.md) · **English**

# Android app

The app opens your gateway's dashboard in a window of its own, with its own icon. It does not read the inverter itself: the gateway has to be running. The app talks to nothing but the gateway. Android 8 or newer.

## Installing

1. Open this link on the phone and download the file: [lux-local-0.1.0.apk](https://github.com/Olegever/lux-local/releases/download/v0.1.0/lux-local-0.1.0.apk).
2. Open the downloaded file. Android asks you to allow installing from this source: allow it.

The app is not on Google Play, so the phone may warn about an unknown file. New versions do not arrive by themselves yet: download the new file and install it over the old one.

## Connecting

Enter the address you open the dashboard with in a browser ([how to get one](access.en.md)).

- **Tailscale** (`https://name.ts.net`): just sign in with the password.
- **Home network** (`https://192.168.1.50:48891`): the app shows the fingerprint of the gateway's key. On the computer with the gateway open System → Device → Access, then "Key fingerprint", and compare. The app remembers the key and refuses to connect if it changes.

To change the address, hold the app's icon and choose "Gateway address".

## Not there yet

- Notifications. They still come from the dashboard opened in Chrome ([how to turn them on](guide.en.md#4-turn-on-notifications)).
- Working without the gateway, straight with the dongle.

## Building it yourself

You need the Android SDK (`ANDROID_HOME`), JDK 17 or newer and `bash`:

```sh
android/build.sh        # android/build/lux-local.apk
```

Without `KEYSTORE` and `KEYSTORE_PASS` the file is signed with a throwaway key: to install a newer build made that way you have to remove the old one.

Checks: `android/test/AddressTest.java` (the rules for the address) and `android/test/e2e.py` (the app on an emulator against a test gateway). GitHub Actions runs both.
