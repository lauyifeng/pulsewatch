#!/usr/bin/env python3
"""pulsewatch — never trust a launch echo again.

A tiny, stdlib-only supervisor + heartbeat-ledger checker for long-running
jobs (scanners, keepers, patrols, backtests). It exists because of three
failures that really happened while an AI agent ran background work:

1. A watcher stayed silent for weeks while making zero progress, and the
   silence was mistaken for health.
2. A long job was "launched" chained behind a failing command with `&&`,
   so it never started — while status reports claimed it was running.
3. A patrol judged a keeper dead 11 times in one day because it looked at
   the wrong surface (its own process list) instead of the job's ledger.

pulsewatch fixes the pattern, not the instances:

- `run`   supervises a command: it writes a `start` event only after the
          process is verified alive, heartbeats while it runs, and records
          the real `exit` event and code. A launch that never happened
          cannot produce a healthy ledger.
- `beat`  lets a job append its own heartbeat (with metrics) to a ledger.
- `check` classifies every job in a ledger as ALIVE / EXITED_OK /
          EXITED_FAIL / STALE / STALLED / NEVER_STARTED and exits 2 when
          anything is in the "blocked" class, 0 when all is well — so a
          patrol can follow the reporting contract: report blocked work
          the same round, stay silent when things are merely unchanged.

Ledger format: one JSON object per line (JSONL):
  {"ts": "2026-12-06T09:00:00+00:00", "job": "scanner", "event": "start",
   "pid": 1234}
  {"ts": ..., "job": "scanner", "event": "beat", "metrics": {"earned": 3.6}}
  {"ts": ..., "job": "scanner", "event": "exit", "code": 0}
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import time
from datetime import datetime, timezone

BLOCKED = {"EXITED_FAIL", "STALE", "STALLED", "NEVER_STARTED"}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def parse_duration(text: str) -> float:
    """Parse '90', '90s', '40m', '2h', '1d' into seconds."""
    text = str(text).strip().lower()
    if not text:
        raise ValueError("empty duration")
    mult = {"s": 1, "m": 60, "h": 3600, "d": 86400}
    if text[-1] in mult:
        return float(text[:-1]) * mult[text[-1]]
    return float(text)


def append_event(ledger: str, job: str, event: str, **fields) -> dict:
    rec = {"ts": now_iso(), "job": job, "event": event}
    rec.update({k: v for k, v in fields.items() if v is not None})
    directory = os.path.dirname(os.path.abspath(ledger))
    os.makedirs(directory, exist_ok=True)
    with open(ledger, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return rec


def read_ledger(ledger: str) -> list[dict]:
    if not os.path.exists(ledger):
        return []
    out = []
    with open(ledger, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(rec, dict) and "job" in rec and "ts" in rec:
                out.append(rec)
    return out


def _ts(rec: dict) -> float:
    try:
        return datetime.fromisoformat(rec["ts"]).timestamp()
    except Exception:
        return 0.0


def classify(records: list[dict], stale_after: float,
             expect: dict | None = None, now: float | None = None) -> dict:
    """Classify one job from its ledger records (oldest first).

    expect: {"metric": str, "rate_per_min": float, "tolerance": float}
    Returns {"status": ..., "age_s": ..., "detail": ...}.
    """
    now = time.time() if now is None else now
    if not records:
        return {"status": "NEVER_STARTED", "age_s": None,
                "detail": "no events in ledger"}
    last = records[-1]
    age = now - _ts(last)
    if last.get("event") == "exit":
        code = last.get("code", 0)
        status = "EXITED_OK" if code == 0 else "EXITED_FAIL"
        return {"status": status, "age_s": age,
                "detail": f"exit code {code}"}
    if age > stale_after:
        return {"status": "STALE", "age_s": age,
                "detail": f"last event {age:.0f}s ago (> {stale_after:.0f}s)"}
    if expect:
        metric = expect["metric"]
        beats = [r for r in records
                 if r.get("event") in ("start", "beat")
                 and isinstance(r.get("metrics", {}).get(metric), (int, float))]
        if len(beats) >= 2:
            dt_min = (_ts(beats[-1]) - _ts(beats[0])) / 60.0
            if dt_min > 0:
                dv = beats[-1]["metrics"][metric] - beats[0]["metrics"][metric]
                rate = dv / dt_min
                floor = expect["rate_per_min"] * (1 - expect["tolerance"])
                if rate < floor:
                    return {"status": "STALLED", "age_s": age,
                            "detail": (f"{metric} rate {rate:.4g}/min "
                                       f"< expected {floor:.4g}/min")}
    return {"status": "ALIVE", "age_s": age, "detail": "heartbeating"}


# ---------------------------------------------------------------- run

def cmd_run(args) -> int:
    if not args.command:
        print("pulsewatch run: missing command after --", file=sys.stderr)
        return 64
    log_path = args.log or f"{args.ledger}.{args.name}.log"
    log_fh = open(log_path, "ab")
    proc = subprocess.Popen(args.command, stdout=log_fh,
                            stderr=subprocess.STDOUT,
                            start_new_session=True)
    time.sleep(0.3)
    if proc.poll() is not None:
        code = proc.returncode
        append_event(args.ledger, args.name, "exit", pid=proc.pid, code=code)
        print(f"pulsewatch: '{args.name}' exited immediately (code {code}); "
              f"see {log_path}", file=sys.stderr)
        return code if code != 0 else 3
    append_event(args.ledger, args.name, "start", pid=proc.pid)

    def _term(signum, _frame):
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass

    signal.signal(signal.SIGTERM, _term)
    signal.signal(signal.SIGINT, _term)
    try:
        while True:
            code = proc.poll()
            if code is not None:
                append_event(args.ledger, args.name, "exit",
                             pid=proc.pid, code=code)
                return code
            append_event(args.ledger, args.name, "beat", pid=proc.pid)
            time.sleep(args.interval)
    except KeyboardInterrupt:
        _term(signal.SIGTERM, None)
        append_event(args.ledger, args.name, "exit", pid=proc.pid, code=-15)
        return 130


# ---------------------------------------------------------------- beat

def cmd_beat(args) -> int:
    metrics = {}
    for item in args.metric or []:
        key, _, value = item.partition("=")
        try:
            metrics[key] = float(value)
        except ValueError:
            metrics[key] = value
    append_event(args.ledger, args.name, "beat",
                 metrics=metrics or None, note=args.note)
    return 0


# ---------------------------------------------------------------- check

def cmd_check(args) -> int:
    records = read_ledger(args.ledger)
    by_job: dict[str, list[dict]] = {}
    for rec in records:
        by_job.setdefault(rec["job"], []).append(rec)
    expects = {}
    for spec in args.expect or []:
        # name:metric:rate_per_min[:tolerance]
        parts = spec.split(":")
        if len(parts) not in (3, 4):
            print(f"pulsewatch check: bad --expect '{spec}' "
                  "(want name:metric:rate_per_min[:tolerance])",
                  file=sys.stderr)
            return 64
        expects[parts[0]] = {
            "metric": parts[1],
            "rate_per_min": float(parts[2]),
            "tolerance": float(parts[3]) if len(parts) == 4 else 0.4,
        }
    for name in expects:
        by_job.setdefault(name, [])
    results = {}
    for name in sorted(by_job):
        results[name] = classify(by_job[name], args.stale_after,
                                 expects.get(name))
    blocked = [n for n, r in results.items() if r["status"] in BLOCKED]
    if args.json:
        print(json.dumps({"jobs": results,
                          "blocked": blocked}, indent=2))
    else:
        for name, r in results.items():
            age = "-" if r["age_s"] is None else f"{r['age_s']:.0f}s"
            mark = "BLOCKED" if r["status"] in BLOCKED else "ok"
            print(f"{name:<20} {r['status']:<14} last={age:<8} "
                  f"[{mark}] {r['detail']}")
        if not results:
            print("pulsewatch: ledger is empty or missing")
    return 2 if blocked else 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="pulsewatch",
        description="Verified launcher + heartbeat-ledger liveness checker "
                    "for long-running jobs.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_run = sub.add_parser("run", help="supervise a command, heartbeat it")
    p_run.add_argument("--ledger", required=True)
    p_run.add_argument("--name", required=True)
    p_run.add_argument("--interval", type=parse_duration, default=60.0,
                       help="heartbeat interval (default 60s)")
    p_run.add_argument("--log", help="child stdout/stderr file "
                                     "(default <ledger>.<name>.log)")
    p_run.add_argument("command", nargs=argparse.REMAINDER)
    p_run.set_defaults(fn=cmd_run)

    p_beat = sub.add_parser("beat", help="append one heartbeat")
    p_beat.add_argument("--ledger", required=True)
    p_beat.add_argument("--name", required=True)
    p_beat.add_argument("--metric", action="append",
                        help="key=value, repeatable")
    p_beat.add_argument("--note")
    p_beat.set_defaults(fn=cmd_beat)

    p_check = sub.add_parser("check", help="classify jobs from a ledger")
    p_check.add_argument("--ledger", required=True)
    p_check.add_argument("--stale-after", type=parse_duration, default=2400.0,
                         help="max heartbeat age before STALE (default 40m)")
    p_check.add_argument("--expect", action="append",
                         help="name:metric:rate_per_min[:tolerance]")
    p_check.add_argument("--json", action="store_true")
    p_check.set_defaults(fn=cmd_check)

    args = parser.parse_args(argv)
    if args.cmd == "run" and args.command and args.command[0] == "--":
        args.command = args.command[1:]
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
