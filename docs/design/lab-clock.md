# The lab clock: one timer, one lock, one ledger (design, Loam 2026-12-01)

Ben, 2026-12-01: "build the one lab clock". Diagnosis: `~/cockpit/windowsill-machine/windowsill-machine.html`
and `facts.json`. Built ON TOP of windowsill-lab #203 (frozen hunt slice) and #204 (rest, seed, green
selftest), which fix what each lane does. This design fixes how they are driven.

## What it replaces

| Today | Problem (facts.json rank) | Clock |
|---|---|---|
| `windowsill-campaign.service`: a long-running bash loop that sleeps to 03/09/15/21 and ALSO runs a pass on every (re)start | the restart pass runs before the network is up (11); game-yield must freeze a live loop | gone; a oneshot per tick, no boot pass |
| `windowsill-hunt.timer` at :02, a separate service, a lease drop-in | the CPU job yields to the GPU lease (6); two jobs on one clone with no shared lock (8); game-yield misses it (15) | the CPU phase of the same tick |
| selftest at the tail of the 21:00 pass, GPU tests with no lease | GPU contention (6) | a step of the GPU phase, under the lease |
| groundskeeper liveness from log mtimes | a stuck hunt reads green (7/9) | freshness from receipts and the clock ledger |

## The tick (`windowsill-clock.timer`, 03,09,15,21:00 local, Persistent=false)

`windowsill-clock.service` (oneshot) → `scripts/lab-clock.sh` → `python -m lab.clock tick`.

0. **Gates, in order, each recorded on refusal:**
   - Take `flock ~/.lab/clock.lock` with no wait. If a previous tick still holds it, record `skipped: previous tick running`.
   - Check `game-yield status`. YIELDING means `skipped: game`.
   - Check the network: a GitHub reachability check, retried for 2 minutes. Failure means `skipped: offline`.
   - `git pull --rebase` with the existing safe_pull_rebase.
1. **GPU phase:** one `gpu_lease` hold around ALL GPU work in this tick, with owner `windowsill-clock`. Use `--wait 0`. A busy lease defers the whole GPU phase (`deferred: lease held by <owner>`), never a partial run.
   - The campaign experiment is `lab next` with planner v5 and #204's rest rule. It may legitimately pick nothing (`rest`).
   - The daily selftest, if due, runs once per local day in the first tick at or after 21:00, where today's campaign.sh puts it.
2. **CPU phase:** no lease. The hunt slice uses #203's frozen slice and `--minutes` budget. The budget is clipped so the tick ends at least 10 min before the next tick AND before Ember's evening hour (camgate's EMBER_HOURS; import it, don't copy it).
3. **Publish once:** commit and push the tick's receipts in ONE commit, `clock: tick <n> <date> <jobs>`, replacing the per-lane commits. Today's publish gates (verify, check_a05, CI parity) stay exactly as they are; the clock only sequences them.
4. **One ledger line:** append to `~/.lab/clock.jsonl`: `{tick, started, ended, gates, jobs:[{job, decision, reason, rc, receipt|null, seconds}]}`. `decision` is one of `ran / rest / deferred / skipped / failed`. **Done means a receipt.** A job with `ran` and no receipt is reported as `ran-no-receipt`, never as success.

## Rules

- **One lock, one clone, one commit per tick.** No two windowsill jobs ever touch the clone at once.
- **The GPU lease is the only GPU rule.** GPU work takes it, and CPU work never does.
- **No boot pass, no catch-up.** A missed tick is simply missed; the next one comes in ≤6 h. This is quieter and honest.
- **Ember first:** camgate's hours are respected by construction (step 2's clip). The 03:00 tick overlaps the climb's lease, so its GPU phase defers and its CPU phase runs. That is the intended outcome.
- **A dry run:** `python -m lab.clock tick --plan` prints every gate and job decision without running or writing anything. It is the shadow mode used before cutover.

## Cutover (Loam, after #203 + #204 + this PR merge)

1. Run `tick --plan` at the next slot and compare it with what the old lanes do.
2. Between ticks:
   - `systemctl --user disable --now windowsill-campaign.service windowsill-hunt.timer`, plus removing the hunt's lease drop-in;
   - install and enable `windowsill-clock.timer`;
   - record both in departures (redirect/retire) with undo.
3. groundskeeper freshness reads `clock.jsonl` and the newest receipt per job. A hunt enabled with no receipt in 3 days is red. This is a separate personal-infra PR.
4. game-yield's unit list swaps `windowsill-campaign.service` for `windowsill-clock.service`.
5. Docs: README / campaign.sh header now say ONE machine, 4 ticks a day. The Windows half is dark since 09-09, and the docs say so.

## Out of scope (named, not forgotten)

- The local `~/.lab/<date>-<mid>.html` day reports nobody reads (fault 8). Stop writing them in a follow-up.
- A planner that trades the hunt against experiments inside one budget. Not needed while the phases don't compete for the same resource.

## As built (PR: clock/one-lab-clock, stacked on #203 + #204)

Files: `src/lab/clock.py`, `scripts/lab-clock.sh`, `scripts/windowsill-clock.{service,timer}`,
tests in `tests/test_lab_clock.py` and `tests/test_hunt_slot_clock_mode.py`. Nothing is
installed or enabled by the PR; cutover above is unchanged.

Where the build differs from the design above, and why:

- **Unit files live in `scripts/`**, beside `windowsill-campaign.service` and
  `windowsill-hunt.{service,timer}`, because that is where this repo already ships units
  (there is no `systemd/` directory).
- **Reuse, not copies.** `safe_pull_rebase`, `withhold_pass` and push-with-recovery are
  campaign.sh's own, called through its documented library mode
  (`LAB_CAMPAIGN_LIB=1 . scripts/campaign.sh && <fn>`). The push loop was inline in the
  loop body, so it was lifted into a `push_retry` function that the loop now calls too
  (campaign.sh keeps working until cutover). The hunt runs through
  `scripts/a05-hunt-slot.sh` in a new clock mode (`LAB_HUNT_CLOCK=1`), so the lane rule,
  orphan rule, flock and the rc + receipt + `check_a05: True` gate stay in one place; in
  that mode the slot does not pull, stage, commit, push or restore pot.json, and reports
  `clock-result:` / `clock-receipt:` lines instead. `LAB_HUNT_MINUTES` carries the clipped
  budget; `LAB_HUNT_PLAN=1` is the read-only probe `--plan` uses. `gpu_lease` and
  `camgate` are imported from the paths in `LAB_CLOCK_GPU_LEASE` / `LAB_CLOCK_CAMGATE`
  (the hunt drop-in's convention). Unset or unimportable means the guard cannot see and
  refuses: the GPU phase defers, or the hunt is skipped.
- **The sync gate also refuses a dirty clone** (not on main, staged changes, tracked
  changes), as campaign.sh does before it pulls. It is recorded as `skipped: sync`. A
  tick killed by `TimeoutStartSec` writes no ledger line, and its debris makes the next
  tick refuse the same way until a human looks. This is the campaign's existing policy,
  kept on purpose.
- **The CPU budget** ends 10 min before the next tick and 10 min before *any* Ember
  window (camgate's `in_ember_hours(t, lead_min=10)`, so the 07:00 hour counts as well as
  20:00). It also subtracts a 10-min allowance for what the hunt does after its soft wall
  (5-min sky-lookup grace, plus receipt, grade and pot refresh). The cap stays 100 min,
  and a budget under 15 min skips the hunt with a reason.
- **Tick numbers continue the campaign's pass numbers.** `n = max(campaign pass, clock
  tick, campaign.iter) + 1`. The seed is `1000 + n`, so no seed is reused across the
  cutover. Commits read `clock: tick <n> <date> <jobs that ran>`.
- **Selftest due** means the first tick at or after 21:00 local with no selftest on the
  ledger for that local date, AND `lab selftest --if-due` agreeing (its UTC window
  contains 21:00 EST and EDT alike). If they disagree, the job is `skipped`, with lab's
  reason. A red suite with a receipt is `ran`, because the verdict is in the receipt and
  the selftest is never a gate. No receipt is `failed` or `ran-no-receipt`.
- **One commit per tick, with one existing exception:** if a previous tick's push failed
  and the next sync conflicts only on derived feeds, `safe_pull_rebase` writes its own
  `campaign: reconcile` commit. This behavior is campaign.sh's, and it is unchanged.
- **The ledger line** also carries `outcome` and `publish`
  (`pushed / committed-not-pushed / nothing / failed`, plus the commit sha). Until
  cutover step 3, a pushed tick whose campaign ran or rested still touches
  `~/.lab/campaign.published`, the heartbeat groundskeeper reads today.
