#!/bin/bash
set -eu
cd "$(dirname "$0")/.."
D="$PWD/.runtime/android"
export JAVA_HOME="$D/amazon-corretto-17.jdk/Contents/Home"
export PATH="$JAVA_HOME/bin:$D/android-15:$PATH"
J="$D/android-35/android.jar"
mkdir -p "$D/res/raw" "$D/classes"
cp .runtime/webphone/vani-local-ca.crt "$D/res/raw/vani_ca.crt"
aapt package -f -A android/assets -M android/AndroidManifest.xml -S android/res -S "$D/res" -I "$J" -F "$D/base.apk"
javac --release 8 -classpath "$J:$D/zxing.jar" -d "$D/classes" android/*.java
(cd "$D"; d8 --lib "$J" --min-api 26 --output . zxing.jar classes/in/careplus/vani/*.class
aapt add base.apk classes.dex
zipalign -f 4 base.apk aligned.apk
umask 077
if [ ! -f release.jks ]; then
 openssl rand -hex 24 > password
 keytool -genkeypair -keystore release.jks -storepass:file password -alias vani -keyalg RSA -keysize 3072 -validity 10000 -dname CN=Vani
fi
apksigner sign --v4-signing-enabled false --ks release.jks --ks-pass file:password --out ../../Vani-Call.apk aligned.apk
apksigner verify --verbose ../../Vani-Call.apk
aapt dump badging ../../Vani-Call.apk | head -10)
