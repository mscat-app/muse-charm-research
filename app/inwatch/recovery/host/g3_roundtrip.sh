#!/usr/bin/env bash
# G3 runbook: ADFU round trip (a private note section 2, step G3; revised 2026-12-11).
#
#   1. start adfu_wait.py in the background (passive ioreg poller)
#   2. wait until its heartbeat says "armed"
#   3. send AT+WRX=adfu through at_safe.py (the only AT sender)
#   4. end ADFU explicitly with adfu_ro roundtrip: loader into RAM, handshake,
#      'af' sub=1 (watchdog reset). No storage command can be sent (guard).
#      Why: once macOS configures the device the ROM never times out
#      (SET_CONFIGURATION writes 0x2ff60aa8, ROM 0x5a90; check at 0x1814).
#   5. wait for the waiter (normal boot back) and print its summary
#
# Default: --dry-run, which only prints the steps.
# Real run needs --real, --i-have-user-approval-for-G3 and --loader=PATH (the
# leopard adfus_u.bin, sha256-checked by adfu_ro), plus typing G3 at the prompt.
# Python: $G3_PYTHON (default python3) for the host tools, $G3_ADFU_PYTHON
# (default ../../.venv/bin/python, needs pyusb) for adfu_ro.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PY="${G3_PYTHON:-python3}"
RUN_DIR="${G3_STATE_DIR:-$HERE/run}"
LOG_DIR="${G3_LOG_DIR:-$HERE/logs}"
WAIT_TIMEOUT="${G3_WAIT_TIMEOUT:-90}"
ADFU_PY="${G3_ADFU_PYTHON:-$HERE/../../.venv/bin/python}"
LOADER=""

REAL=0
APPROVED=0
for a in "$@"; do
  case "$a" in
    --dry-run) REAL=0 ;;
    --real) REAL=1 ;;
    --i-have-user-approval-for-G3) APPROVED=1 ;;
    --loader=*) LOADER="${a#--loader=}" ;;
    -h|--help) sed -n '2,18p' "$0"; exit 0 ;;
    *) echo "unknown argument: $a" >&2; exit 2 ;;
  esac
done

banner() {
  cat <<'EOF'
################################################################################
##                                                                            ##
##   G3  -  ADFU ROUND TRIP (loader in RAM, then reboot)                      ##
##                                                                            ##
##   This reboots the watch into ROM ADFU (10d6:10d6) with AT+WRX=adfu,       ##
##   loads the leopard loader into RAM and ends with 'af' sub=1 (watchdog     ##
##   reset). No storage command is sent. The ROM does NOT time out on a Mac   ##
##   (host configures the device), so this explicit exit is required.         ##
##                                                                            ##
##   Known side effect: RTC_REMAIN2 bit0 stays set -> debug pin group 0 is    ##
##   enabled on every later boot until RTC power loss (pins unknown).         ##
##                                                                            ##
##   Before you go on: battery > 60 %, on the charger, watch in charging      ##
##   (CDC) mode, phone nearby, no sync running. Stop at the first surprise.   ##
##                                                                            ##
##   If it hangs: PMU long-press (UNPROVEN) or let the battery drain.         ##
##                                                                            ##
################################################################################
EOF
}

TS="$(date +%Y%m%d_%H%M%S)"
LOG="$LOG_DIR/g3_$TS.json"

STEP_PREFLIGHT=("$PY" "$HERE/adfu_wait.py" --status)
STEP_WAITER=("$PY" "$HERE/adfu_wait.py" --timeout "$WAIT_TIMEOUT" --state-dir "$RUN_DIR" --log "$LOG" --quiet)
STEP_CHECK=("$PY" "$HERE/at_safe.py" --check-waiter --real --state-dir "$RUN_DIR")
STEP_SEND=("$PY" "$HERE/at_safe.py" --real --i-have-user-approval-for-G3 --state-dir "$RUN_DIR" "AT+WRX=adfu")
STEP_EXIT=("$ADFU_PY" -m adfu_ro roundtrip --loader "$LOADER" --real --i-have-user-approval-for-G3 --wait 25)
STEP_SUMMARY=("$PY" "$HERE/adfu_wait.py" --summarize "$LOG")

banner

if [[ "$REAL" -eq 1 && "$APPROVED" -ne 1 ]]; then
  echo "REFUSED: --real requires --i-have-user-approval-for-G3 (owner go-ahead for G3)." >&2
  exit 2
fi
if [[ "$REAL" -eq 1 && ( -z "$LOADER" || ! -f "$LOADER" ) ]]; then
  echo "REFUSED: --real requires --loader=PATH to the leopard adfus_u.bin." >&2
  exit 2
fi

if [[ "$REAL" -ne 1 ]]; then
  echo "DRY RUN (nothing is executed). Steps of a real run:"
  echo "  0. confirm: type G3 at the prompt"
  echo "  1. preflight : ${STEP_PREFLIGHT[*]}"
  echo "  2. waiter    : ${STEP_WAITER[*]} &"
  echo "  3. armed?    : ${STEP_CHECK[*]}   (retried for up to 5 s)"
  echo "  4. send      : ${STEP_SEND[*]}"
  echo "  5. exit ADFU : (cd .. && ${STEP_EXIT[*]})"
  echo "  6. wait      : wait for the waiter (max ${WAIT_TIMEOUT} s)"
  echo "  7. summary   : ${STEP_SUMMARY[*]}"
  if [[ "$APPROVED" -eq 1 ]]; then
    echo "(approval flag given, but --real is also needed for a real run)"
  fi
  exit 0
fi

# Test seams must never go unnoticed on a real run.
if [[ -n "${G3_PYTHON:-}" || -n "${G3_ALLOW_NONTTY_CONFIRM:-}" || -n "${G3_STATE_DIR:-}" || -n "${G3_ADFU_PYTHON:-}" ]]; then
  echo "WARNING: test overrides are set (G3_PYTHON='${G3_PYTHON:-}', G3_ADFU_PYTHON='${G3_ADFU_PYTHON:-}'," \
       "G3_ALLOW_NONTTY_CONFIRM='${G3_ALLOW_NONTTY_CONFIRM:-}', G3_STATE_DIR='${G3_STATE_DIR:-}')." >&2
  echo "WARNING: unset them unless you are running the test suite." >&2
fi

if [[ ! -t 0 && -z "${G3_ALLOW_NONTTY_CONFIRM:-}" ]]; then
  echo "REFUSED: real run needs an interactive terminal for the confirmation." >&2
  exit 2
fi
printf 'Type G3 to start the real round trip: '
IFS= read -r CONFIRM || CONFIRM=""
if [[ "$CONFIRM" != "G3" ]]; then
  echo "aborted (confirmation was not G3); nothing was sent." >&2
  exit 2
fi

echo "== 1. preflight"
if ! "${STEP_PREFLIGHT[@]}"; then
  echo "aborted: watch not in the expected state (exactly one 10d6:b00a); nothing was sent." >&2
  exit 3
fi

echo "== 2. starting waiter (log: $LOG)"
mkdir -p "$LOG_DIR" "$RUN_DIR"
"${STEP_WAITER[@]}" &
WPID=$!
cleanup() {
  if kill -0 "$WPID" 2>/dev/null; then
    kill -TERM "$WPID" 2>/dev/null || true
    wait "$WPID" 2>/dev/null || true
  fi
}
trap cleanup INT TERM EXIT

echo "== 3. waiting for an armed waiter"
ARMED=0
for _ in $(seq 1 50); do
  if "${STEP_CHECK[@]}" >/dev/null 2>&1; then ARMED=1; break; fi
  if ! kill -0 "$WPID" 2>/dev/null; then break; fi
  sleep 0.1
done
if [[ "$ARMED" -ne 1 ]]; then
  "${STEP_CHECK[@]}" || true
  echo "aborted: waiter did not become armed; nothing was sent." >&2
  cleanup
  exit 3
fi

echo "== 4. sending AT+WRX=adfu"
if ! "${STEP_SEND[@]}"; then
  echo "send refused or failed; stopping the waiter." >&2
  cleanup
  exit 3
fi

echo "== 5. ending ADFU: loader into RAM, handshake, 'af' sub=1 (no storage command)"
set +e
(cd "$HERE/.." && "${STEP_EXIT[@]}")
XRC=$?
echo "== 6. waiting for the waiter (do not touch the watch)"
wait "$WPID"
WRC=$?
set -e
trap - INT TERM EXIT

echo "== 7. summary"
echo "adfu_ro roundtrip exit code: $XRC (0 = 'af' acknowledged)"
if [[ "$XRC" -ne 0 ]]; then
  echo "NOTE: ADFU was not ended cleanly. Do NOT unplug USB. Retry from recovery/:"
  echo "      ${STEP_EXIT[*]}   (if still 10d6:10d6 in ROM)"
fi
"${STEP_SUMMARY[@]}" || true
case "$WRC" in
  0) echo "RESULT: entered ADFU, ADFU exit seen, normal boot back." ;;
  2) echo "RESULT: ADFU never appeared." ;;
  3) echo "RESULT: ADFU still present at the timeout (hang). See the banner for the exits." ;;
  4) echo "RESULT: ADFU appeared and went away, but the app device did not come back." ;;
  *) echo "RESULT: waiter exit code $WRC." ;;
esac
exit "$WRC"
