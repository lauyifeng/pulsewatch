# pulsewatch

**Never trust a launch echo again.** A tiny, stdlib-only supervisor and
heartbeat-ledger checker for long-running jobs — scanners, keepers, patrols,
backtests, cron-driven workers, and the background tasks AI agents launch
and then *claim* are running.

## Why this exists

pulsewatch was distilled from three real failures in an agent-run
monitoring setup:

1. **Silent failure read as health.** A watcher made zero successful checks
   for weeks. Every round was swallowed as "nothing to report", and the
   human believed work was progressing.
2. **The launch that never happened.** A long job was started chained
   behind a failing command with `&&`. It never ran — but status reports
   said "running", because they trusted the launch command, not evidence.
3. **Liveness judged from the wrong surface.** A patrol checked its own
   process list, couldn't see a keeper running in another context, and
   declared it dead 11 times in one day — while the keeper was earning at
   full rate the whole time.

The fix is a pattern, not a patch: **jobs prove liveness by writing
heartbeats to a ledger; supervisors verify the process exists before the
first heartbeat; patrols judge the ledger, never their own process list.**

## What it does

| Command | Purpose |
|---|---|
| `pulsewatch run` | Supervise a command: writes `start` only after the PID is verified alive, heartbeats while it runs, records the true `exit` event + code. An instantly-failing command is recorded as a failure, not a success. |
| `pulsewatch beat` | Append one heartbeat (with optional metrics) from inside any job or script. |
| `pulsewatch check` | Classify every job in a ledger and exit non-zero when anything needs attention. |

Statuses: `ALIVE`, `EXITED_OK`, `EXITED_FAIL`, `STALE` (heartbeat too old),
`STALLED` (heartbeating, but a metric advances slower than the expected
rate), `NEVER_STARTED` (expected, but no events at all).

### The reporting contract

`check` exit code is the contract:

- **exit 0** — everything alive or finished cleanly. *Stay silent.*
- **exit 2** — something is in the blocked class (`STALE`, `STALLED`,
  `EXITED_FAIL`, `NEVER_STARTED`). *Report it the same round, once per
  distinct blocker.*

That one rule — "couldn't check / isn't running" is reported immediately,
"checked, nothing changed" stays silent — is what was missing in failure #1.

## Quickstart

```bash
# Supervise a long job (detached, the way you'd launch it from cron/agent):
setsid nohup python3 pulsewatch.py run \
  --ledger ~/jobs.jsonl --name scanner --interval 60 \
  -- python3 scanner.py < /dev/null &

# A job can also heartbeat itself, with metrics:
python3 pulsewatch.py beat --ledger ~/jobs.jsonl --name keeper \
  --metric earned=12.40

# Patrol: is everything actually alive and progressing?
python3 pulsewatch.py check --ledger ~/jobs.jsonl \
  --stale-after 40m --expect keeper:earned:0.06:0.4
echo $?   # 0 = silent, 2 = report now
```

`--expect name:metric:rate_per_min[:tolerance]` enables stall detection:
if `earned` grows slower than 0.06/min (±40%), the job is `STALLED` even
though its heartbeats are fresh.

## Ledger format

One JSON object per line (JSONL), append-only, human-greppable:

```json
{"ts": "2026-12-06T09:00:00+00:00", "job": "scanner", "event": "start", "pid": 1234}
{"ts": "2026-12-06T09:05:00+00:00", "job": "keeper", "event": "beat", "metrics": {"earned": 3.6}}
{"ts": "2026-12-06T17:22:00+00:00", "job": "scanner", "event": "exit", "code": 0}
```

## Design rules (the distilled lessons)

1. A launch is not evidence. Only a ledger with a verified `start` and
   fresh heartbeats is.
2. Judge liveness from the job's own ledger — never from the checker's
   process list, window list, or session state.
3. Separate "blocked" from "unchanged" and give them opposite reporting
   behavior: blocked reports immediately; unchanged stays silent.
4. A finished job must leave an `exit` event with its real code. Absence
   of an exit event plus an old heartbeat means *unknown*, not *fine*.

## For AI agents

`SKILL.md` in this repo teaches an agent (Claude, Grok, Hermes, …) how to
launch long jobs under pulsewatch and how a patrol should consume
`check` results. Point your agent at it.

## Requirements

Python 3.9+, standard library only. No install:

```bash
python3 pulsewatch.py --help
python3 -m unittest discover -s tests -v
```

## License

MIT
