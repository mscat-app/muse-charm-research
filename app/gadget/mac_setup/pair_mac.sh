#!/bin/zsh
# One-time pairing of this Mac with the real Muse (Muse Gadget SDK), so the
# pairing can then be handed to the watch (inwatch/tools/hand_identity_to_watch.py).
#
# Run it yourself in macOS Terminal.app (not inside another app's terminal: macOS lets only
# Terminal ask for the Bluetooth permission the helper needs):
#   zsh <project>/gadget/mac_setup/pair_mac.sh
#
# It asks for your SDK token without showing it, keeps it only in this process's
# environment (never on a command line, never in a file), and prints no token.
# State: ~/.musegadget (mode 0700): identity.json, pairing.json, ca.pem.
set -e
HERE=${0:A:h}
DT=${HERE:h:h:h}
PY=$DT/venv-gadget/bin/python
SDK=$DT/third_party/muse-gadget-sdk/linux/src
export MUSEGADGET_STATE_DIR=$HOME/.musegadget
mkdir -p $MUSEGADGET_STATE_DIR; chmod 700 $MUSEGADGET_STATE_DIR

if [[ -f $MUSEGADGET_STATE_DIR/pairing.json ]]; then
  echo "このMacはもうペアリング済みです（$MUSEGADGET_STATE_DIR/pairing.json）。"; exit 0
fi
[[ -x $HERE/muse-setup-peripheral ]] || { echo "muse-setup-peripheral がありません（ビルドが必要）"; exit 1; }

PYTHONPATH=$SDK $PY $HERE/make_ca_bundle.py $MUSEGADGET_STATE_DIR/ca.pem
export SSL_CERT_FILE=$MUSEGADGET_STATE_DIR/ca.pem

print -n "SDK トークンを貼り付けて Enter（画面には表示されません）: "
read -rs TOKEN; echo
[[ -n $TOKEN ]] || { echo "トークンが空です。やめます。"; exit 1; }

echo "Bluetooth の許可を求められたら「許可」を押してください。"
echo "このあと表示される MuseGadgetXXXXXX を、iPhone の Muse アプリで選んでください。"
cd $HERE
MUSEGADGET_SDK_TOKEN=$TOKEN PYTHONPATH=$SDK $PY mac_pair.py ./muse-setup-peripheral
rc=$?
unset TOKEN
exit $rc
