#!/bin/zsh
# Builds Muse Gadget Relay without Gradle (the same steps as the SDK's
# android/musegadgetstest/build.sh): javac, d8, aapt2, zipalign, apksigner,
# signed with the local debug key.
#   MAC_HOST=<this Mac's LAN address> zsh build.sh [install]
# MAC_HOST only fills the app's default text field (editable on the tablet); it goes into
# a generated Config.java under the build directory, never into the source.
set -euo pipefail
HERE=${0:A:h}
SDK=${ANDROID_HOME:-/opt/homebrew/share/android-commandlinetools}
JAVA_HOME=${JAVA_HOME:-/opt/homebrew/opt/openjdk@17/libexec/openjdk.jdk/Contents/Home}
export PATH=$JAVA_HOME/bin:$PATH
BT=$(ls -d $SDK/build-tools/* | sort -V | tail -1)
JAR=$(ls -d $SDK/platforms/android-* | sort -V | tail -1)/android.jar
OUT=${OUT:-$HERE/.build}
rm -rf $OUT && mkdir -p $OUT/classes $OUT/dex $OUT/gen/local/museling/gadgetrelay
HOST=${MAC_HOST:-}
cat > $OUT/gen/local/museling/gadgetrelay/Config.java <<EOF
package local.museling.gadgetrelay;
final class Config { static final String MAC_HOST = "$HOST"; }
EOF
SRCS=($(find $HERE/src $OUT/gen -name '*.java'))
javac -source 11 -target 11 -nowarn -Xlint:-options -encoding UTF-8 -classpath $JAR -d $OUT/classes $SRCS
(cd $OUT/classes && $BT/d8 --min-api 23 --lib $JAR --output $OUT/dex $(find . -name '*.class'))
$BT/aapt2 link -o $OUT/base.apk -I $JAR --manifest $HERE/AndroidManifest.xml \
    --min-sdk-version 23 --target-sdk-version 34 --version-code 1 --version-name 0.1 --debug-mode
(cd $OUT/dex && zip -q $OUT/base.apk classes.dex)
$BT/zipalign -f -p 4 $OUT/base.apk $OUT/aligned.apk
KS=$HOME/.android/debug.keystore
if [[ ! -f $KS ]]; then
  mkdir -p ${KS:h}
  keytool -genkeypair -keystore $KS -storepass android -keypass android -alias androiddebugkey \
    -keyalg RSA -keysize 2048 -validity 10000 -dname "CN=Android Debug,O=Android,C=US" >/dev/null 2>&1
fi
$BT/apksigner sign --ks $KS --ks-pass pass:android --out $OUT/MuseGadgetRelay.apk $OUT/aligned.apk
echo "built $OUT/MuseGadgetRelay.apk ($(stat -f %z $OUT/MuseGadgetRelay.apk) bytes)"
if [[ "${1:-}" == install ]]; then
  adb install -r $OUT/MuseGadgetRelay.apk
  if [[ $(adb shell getprop ro.build.version.sdk | tr -d '\r') -ge 31 ]]; then
    for p in BLUETOOTH_ADVERTISE BLUETOOTH_CONNECT; do
      adb shell pm grant local.museling.gadgetrelay android.permission.$p || true
    done
  fi
fi
