#!/usr/bin/env bash
# Builds android/build/lux-local.apk with the SDK tools alone, no Gradle and no libraries.
#   ANDROID_JAR  the platform to compile against (default: the newest one in $ANDROID_HOME)
#   ANDROID_RES  where aapt2 takes the framework resources from, if not from ANDROID_JAR
#   DEBUG=1      a test build, whose page a computer can drive over USB
#   KEYSTORE, KEYSTORE_PASS  the signing key; without them a throwaway key is made, and such a build
#                cannot be installed over another one
set -euo pipefail
cd "$(dirname "$0")"

if [ -n "${ANDROID_HOME:-}" ]; then
    PATH="$PATH:$(ls -d "$ANDROID_HOME"/build-tools/* | sort -V | tail -1)"
    ANDROID_JAR="${ANDROID_JAR:-$(ls "$ANDROID_HOME"/platforms/*/android.jar | sort -V | tail -1)}"
fi
: "${ANDROID_JAR:?set ANDROID_HOME or ANDROID_JAR}"

rm -rf build
mkdir -p build/gen build/classes
aapt2 compile --dir res -o build/res.zip
aapt2 link ${DEBUG:+--debug-mode} -I "${ANDROID_RES:-$ANDROID_JAR}" --manifest AndroidManifest.xml --java build/gen \
    --min-sdk-version 26 --target-sdk-version 35 --version-code 1 --version-name 0.1.0 \
    -o build/unsigned.apk build/res.zip
javac -nowarn -encoding utf-8 -source 8 -target 8 -bootclasspath "$ANDROID_JAR" -d build/classes \
    $(find src build/gen -name '*.java')
if command -v d8 >/dev/null; then
    d8 --release --min-api 26 --lib "$ANDROID_JAR" --output build $(find build/classes -name '*.class')
else
    dalvik-exchange --dex --min-sdk-version=26 --output="$PWD/build/classes.dex" build/classes
fi
(cd build && zip -q unsigned.apk classes.dex)
zipalign -f 4 build/unsigned.apk build/aligned.apk

if [ -z "${KEYSTORE:-}" ]; then
    KEYSTORE=build/throwaway.jks KEYSTORE_PASS=throwaway
    keytool -genkeypair -keystore "$KEYSTORE" -storepass "$KEYSTORE_PASS" -alias lux -keyalg RSA -keysize 3072 \
        -validity 10000 -dname CN=lux-local 2>/dev/null
fi
apksigner sign --ks "$KEYSTORE" --ks-pass "pass:$KEYSTORE_PASS" --out build/lux-local.apk build/aligned.apk
apksigner verify build/lux-local.apk
ls -l build/lux-local.apk
