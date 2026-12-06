#!/usr/bin/env bash
# Builds MusicGuide.apk with the plain Android SDK tools (no Gradle), like Movie Guide's phone app.
#   ANDROID_HOME=/path/to/sdk ./build.sh 2.0.0
# Signing: music-guide.jks next to this script (made on the first build, keep it! - updates must use the same key).
set -euo pipefail
cd "$(dirname "$0")"
VER="${1:-1.0.0}"
IFS=. read -r A B C _ <<< "${VER}.0.0.0"
CODE=$(( ${A:-0} * 10000 + ${B:-0} * 100 + ${C:-0} ))
SDK="${ANDROID_HOME:-${ANDROID_SDK_ROOT:-}}"
PLAT=$(ls -d "$SDK"/platforms/android-*/ | sort -V | tail -1)android.jar
BT=$(ls -d "$SDK"/build-tools/*/ | sort -V | tail -1)
echo "version $VER (code $CODE)"
rm -rf build && mkdir -p build/gen build/classes build/dex
"$BT/aapt2" compile --dir res -o build/res.zip
"$BT/aapt2" link -o build/base.apk -I "$PLAT" --manifest AndroidManifest.xml -A assets --java build/gen \
  --min-sdk-version 26 --target-sdk-version 34 --version-code "$CODE" --version-name "$VER" build/res.zip
javac -source 8 -target 8 -bootclasspath "$PLAT" -classpath "$PLAT" -Xlint:-options -encoding UTF-8 -d build/classes \
  $(find src build/gen -name '*.java')
"$BT/d8" --release --min-api 26 --lib "$PLAT" --output build/dex $(find build/classes -name '*.class')
(cd build/dex && zip -q -X ../base.apk classes.dex)
"$BT/zipalign" -p -f 4 build/base.apk build/aligned.apk
KS=music-guide.jks
PASS="${MG_KS_PASS:-musicguide}"
if [ ! -f "$KS" ] && [ -n "${MG_KEYSTORE_B64:-}" ]; then echo "$MG_KEYSTORE_B64" | base64 -d > "$KS"; fi
if [ ! -f "$KS" ] && [ -n "${CI:-}" ]; then
  echo "::error::No signing key: add the MG_KEYSTORE_B64 and MG_KS_PASS secrets (run 'Set up phone app signing.bat')"; exit 1
fi
if [ ! -f "$KS" ]; then
  keytool -genkeypair -keystore "$KS" -storepass "$PASS" -keypass "$PASS" -alias musicguide \
    -keyalg RSA -keysize 2048 -validity 20000 -dname "CN=Music Guide" >/dev/null 2>&1
fi
"$BT/apksigner" sign --ks "$KS" --ks-pass pass:"$PASS" --key-pass pass:"$PASS" --ks-key-alias musicguide \
  --out build/MusicGuide.apk build/aligned.apk
echo "$CODE" > build/apk_version.txt
ls -la build/MusicGuide.apk
