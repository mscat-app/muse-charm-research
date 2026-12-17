#!/usr/bin/env python3
"""Muse VM awake/asleep events from the watch Wi-Fi log, for checking a keep-awake trial.

Usage: python3 -I tools/vm_sleep_report.py <watch_wifi.log> [since HH:MM]
Prints one line per event: log time, awake/asleep, and minutes since the last session close.
No ids or tokens are printed (vm ids are never copied out of the log)."""
import re, sys
path = sys.argv[1]; since = sys.argv[2] if len(sys.argv) > 2 else None
AWAKE = re.compile(r'registered with the Muse|Muse session open|noise session established')
ASLEEP = re.compile(r'error 13|Permission denied|answers 502|HTTP 502|HTTP 503|no Muse VM available')
CLOSE = re.compile(r'closing idle Muse session|keepawake: .*closing|session closed')
def mins(a, b):
    ha, ma, sa = map(int, a.split(':')); hb, mb, sb = map(int, b.split(':'))
    d = (hb * 3600 + mb * 60 + sb) - (ha * 3600 + ma * 60 + sa)
    return (d % 86400) / 60
last_close = None; last_state = None; started = since is None
for line in open(path, errors='replace'):
    t = line[:8]
    if not re.match(r'\d\d:\d\d:\d\d', t): continue
    if not started:
        started = t[:5] >= since
        if not started: continue
    if CLOSE.search(line): last_close = t; continue
    st = 'awake' if AWAKE.search(line) else ('asleep' if ASLEEP.search(line) else None)
    if not st or st == last_state: continue
    last_state = st
    gap = '' if not last_close else '  (%.0f min after the last close)' % mins(last_close, t)
    print(t, st + gap)
