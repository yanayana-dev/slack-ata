#!/usr/bin/env python3
"""Tests for listener.record_listener_start (added 2026-12-27).

The daily summary's stop count/total had no reliable source:
restarts revived by the watchdog timer, systemd, or a VM
replacement never reached the recovery cron's daily note, so the
aggregate was reported uncomputable three days running. The
listener now appends one start record per startup, with the gap
since the previous heartbeat, to events/listener_starts.jsonl.

Plain stdlib script, no pytest (same style as the other suites).
Run: python3 tests/test_listener_starts.py
"""
import json
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
import listener

CHECKS = [0, 0]


def check(name, cond):
    CHECKS[0 if cond else 1] += 1
    print(f"{'PASS' if cond else 'FAIL'}: {name}")


now = datetime(2026, 12, 27, 0, 30, tzinfo=timezone.utc)

with tempfile.TemporaryDirectory() as d:
    hb = os.path.join(d, "heartbeat.json")
    starts = os.path.join(d, "listener_starts.jsonl")

    # No previous heartbeat: record still lands, gap unknown.
    rec = listener.record_listener_start(now, hb, starts)
    check("first start recorded without prev heartbeat",
          rec is not None and rec["gap_s"] is None
          and rec["prev_heartbeat_at"] is None)

    # Previous heartbeat 14 minutes ago: gap measured from it.
    prev = now - timedelta(minutes=14)
    with open(hb, "w", encoding="utf-8") as f:
        json.dump({"at": prev.isoformat(), "connected": True,
                   "pid": 111}, f)
    rec = listener.record_listener_start(now, hb, starts)
    check("gap measured from prev heartbeat",
          rec["gap_s"] == 840.0 and rec["prev_pid"] == 111)

    # Corrupt heartbeat: no crash, gap unknown.
    with open(hb, "w", encoding="utf-8") as f:
        f.write("not json")
    rec = listener.record_listener_start(now, hb, starts)
    check("corrupt heartbeat tolerated", rec["gap_s"] is None)

    lines = open(starts, encoding="utf-8").read().strip().splitlines()
    check("one JSON line appended per start",
          len(lines) == 3
          and all(json.loads(x)["pid"] == os.getpid() for x in lines))

print(f"{CHECKS[0]} passed, {CHECKS[1]} failed")
sys.exit(1 if CHECKS[1] else 0)
