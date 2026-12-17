#!/bin/zsh
# One-time pairing with the real Muse (Muse Gadget SDK) through the Android tablet relay
# (gadget/android_relay), so the pairing can then be handed to the watch
# (inwatch/tools/hand_identity_to_watch.py). The Mac needs no Bluetooth here.
#   zsh <project>/gadget/mac_setup/pair_android.sh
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

PYTHONPATH=$SDK $PY $HERE/make_ca_bundle.py $MUSEGADGET_STATE_DIR/ca.pem
export SSL_CERT_FILE=$MUSEGADGET_STATE_DIR/ca.pem

# Ask up to 3 times. Check the shape locally (the SDK's own pattern: mgst_ + 43 characters,
# 48 in all) and say what is wrong without showing any of it.
for try in 1 2 3; do
  print -n "SDK トークンを貼り付けて Enter（画面には表示されません）: "
  read -rs TOKEN; echo
  TOKEN=${TOKEN//[[:space:]]/}
  if [[ $TOKEN =~ '^mgst_[A-Za-z0-9_-]{42}[AEIMQUYcgkosw048]$' ]]; then
    echo "トークンの形は正しいです（48 文字）。"; break
  fi
  if [[ -z $TOKEN ]]; then echo "→ 何も貼り付けられていません（コピーができていない可能性）。"
  elif [[ $TOKEN != mgst_* ]]; then echo "→ 「mgst_」で始まっていません（${#TOKEN} 文字。トークン以外の文字がコピーされています）。"
  else echo "→ 「mgst_」で始まりますが ${#TOKEN} 文字です（正しくは 48 文字。途中で切れているか、余分な文字があります）。"
  fi
  TOKEN=""
  [[ $try == 3 ]] && { echo "やめます。もう一度この 1 行を実行してください。"; exit 1; }
done

cd $HERE
MUSEGADGET_SDK_TOKEN=$TOKEN PYTHONPATH=$SDK:$HERE $PY relay_pair.py
rc=$?
unset TOKEN
exit $rc
