"""Tests for pulsewatch. Run: python3 -m unittest discover -s tests -v"""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import pulsewatch as pw  # noqa: E402

ROOT = os.path.join(os.path.dirname(__file__), "..")
CLI = os.path.join(ROOT, "pulsewatch.py")


def iso(minutes_ago=0):
    t = datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)
    return t.isoformat(timespec="seconds")


def rec(job, event, minutes_ago=0, **kw):
    r = {"ts": iso(minutes_ago), "job": job, "event": event}
    r.update(kw)
    return r


class TestDuration(unittest.TestCase):
    def test_units(self):
        self.assertEqual(pw.parse_duration("90"), 90)
        self.assertEqual(pw.parse_duration("90s"), 90)
        self.assertEqual(pw.parse_duration("40m"), 2400)
        self.assertEqual(pw.parse_duration("2h"), 7200)
        self.assertEqual(pw.parse_duration("1d"), 86400)


class TestClassify(unittest.TestCase):
    def test_never_started(self):
        self.assertEqual(pw.classify([], 2400)["status"], "NEVER_STARTED")

    def test_alive(self):
        recs = [rec("j", "start", 5), rec("j", "beat", 0)]
        self.assertEqual(pw.classify(recs, 2400)["status"], "ALIVE")

    def test_stale(self):
        recs = [rec("j", "start", 90), rec("j", "beat", 50)]
        self.assertEqual(pw.classify(recs, 2400)["status"], "STALE")

    def test_exited_ok_and_fail(self):
        self.assertEqual(
            pw.classify([rec("j", "exit", 0, code=0)], 2400)["status"],
            "EXITED_OK")
        self.assertEqual(
            pw.classify([rec("j", "exit", 0, code=1)], 2400)["status"],
            "EXITED_FAIL")

    def test_stalled_by_rate(self):
        recs = [rec("j", "beat", 10, metrics={"earned": 1.0}),
                rec("j", "beat", 0, metrics={"earned": 1.1})]
        expect = {"metric": "earned", "rate_per_min": 0.06, "tolerance": 0.4}
        self.assertEqual(pw.classify(recs, 2400, expect)["status"], "STALLED")

    def test_rate_ok(self):
        recs = [rec("j", "beat", 10, metrics={"earned": 1.0}),
                rec("j", "beat", 0, metrics={"earned": 1.7})]
        expect = {"metric": "earned", "rate_per_min": 0.06, "tolerance": 0.4}
        self.assertEqual(pw.classify(recs, 2400, expect)["status"], "ALIVE")


class TestCliEndToEnd(unittest.TestCase):
    def test_run_records_start_beat_exit(self):
        with tempfile.TemporaryDirectory() as d:
            ledger = os.path.join(d, "ledger.jsonl")
            proc = subprocess.run(
                [sys.executable, CLI, "run", "--ledger", ledger,
                 "--name", "demo", "--interval", "0.2", "--",
                 sys.executable, "-c", "import time; time.sleep(0.7)"],
                capture_output=True, text=True, timeout=30)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            events = [json.loads(x)["event"]
                      for x in open(ledger).read().splitlines()]
            self.assertEqual(events[0], "start")
            self.assertIn("beat", events)
            self.assertEqual(events[-1], "exit")

    def test_run_instant_failure_is_recorded(self):
        with tempfile.TemporaryDirectory() as d:
            ledger = os.path.join(d, "ledger.jsonl")
            proc = subprocess.run(
                [sys.executable, CLI, "run", "--ledger", ledger,
                 "--name", "bad", "--", sys.executable, "-c",
                 "import sys; sys.exit(7)"],
                capture_output=True, text=True, timeout=30)
            self.assertEqual(proc.returncode, 7)
            last = json.loads(open(ledger).read().splitlines()[-1])
            self.assertEqual(last["event"], "exit")
            self.assertEqual(last["code"], 7)

    def test_check_exit_codes(self):
        with tempfile.TemporaryDirectory() as d:
            ledger = os.path.join(d, "ledger.jsonl")
            with open(ledger, "w") as fh:
                fh.write(json.dumps(rec("fresh", "beat", 0)) + "\n")
                fh.write(json.dumps(rec("old", "beat", 90)) + "\n")
            proc = subprocess.run(
                [sys.executable, CLI, "check", "--ledger", ledger,
                 "--stale-after", "40m"],
                capture_output=True, text=True, timeout=30)
            self.assertEqual(proc.returncode, 2)  # 'old' is STALE -> blocked
            self.assertIn("STALE", proc.stdout)
            self.assertIn("ALIVE", proc.stdout)


if __name__ == "__main__":
    unittest.main()
