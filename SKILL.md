# pulsewatch — agent skill

Use pulsewatch whenever you launch, supervise, or patrol a job that
outlives the current turn: scanners, keepers, backtests, downloads,
patrols, any process whose failure would be silent.

## Launching long jobs

Never launch a long job bare and report it as "running". Launch it under
the supervisor, detached, and then verify from the ledger:

```bash
setsid nohup python3 pulsewatch.py run \
  --ledger <ledger.jsonl> --name <job> --interval 60 \
  -- <command...> < /dev/null &
```

Then read the ledger: a `start` event with a live pid is the only
acceptable evidence that the job is running. If the first event is
`exit`, the launch failed — report the code, do not retry blindly.

## Jobs that self-report

If the job itself can write, have it append heartbeats with the metric
that proves progress (not just aliveness):

```bash
python3 pulsewatch.py beat --ledger <ledger.jsonl> --name <job> \
  --metric <progress_metric>=<value>
```

## Patrolling

Run `check` and obey the exit code:

```bash
python3 pulsewatch.py check --ledger <ledger.jsonl> \
  --stale-after <max_heartbeat_age> \
  --expect <job>:<metric>:<rate_per_min>:<tolerance>
```

- Exit 0 → everything is alive or finished cleanly. Stay silent; log a
  ledger line if your system keeps one.
- Exit 2 → at least one job is STALE / STALLED / EXITED_FAIL /
  NEVER_STARTED. Report it **this round**, once per distinct blocker,
  with the status and detail line. Do not batch it into a later summary.

## Rules

1. Judge liveness only from the ledger — never from your own process
   list, browser windows, or session state. A job you cannot see may be
   running in another context.
2. Never claim a job is "running" without a fresh heartbeat or a
   verified live pid from a `start` event.
3. Never open a second instance of a job just because you cannot see
   the first one; check the ledger first.
4. When a supervised job exits non-zero, surface the exit code and the
   tail of its `<ledger>.<name>.log` file.
