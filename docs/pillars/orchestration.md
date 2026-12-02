# Orchestration

## Description

Orchestration is the substrate every other pillar's mutating work runs
through: a `Job` (`id`, `type`, `target_pillar`, `project_id`, `params`,
`status`, `queue_key`, `depends_on`, `created_by`, `result`, `error`) is
the one unit of work this whole system recognizes, and Orchestration is
the pillar that turns a queued Job into a real dispatched call against
whichever pillar owns it, tracks its outcome, and settles anything that
depended on it. It is Core's oldest sibling — built alongside Core in M1,
before any pillar existed with work worth dispatching — and, unlike every
other pillar, it is required: little-workshop has no meaningful "off"
switch for it.

Absorbs `little-runner`'s per-repo queue/slot logic, generalized from
one project's server-deploy queue to every job type and every pillar.

## Purpose & goal

"Every unit of work happens once, in the right order, and its outcome is
recorded — regardless of which pillar performs it" (`docs/architecture.md`'s
Components table). Two failure modes this exists to rule out: a mutation
running twice because two callers raced each other, and a mutation's
outcome being unknown because nothing recorded what happened once it was
dispatched.

## Responsibilities

- **The Job model itself** — the one shape every caller (CLI, MCP,
  Dashboard, another pillar) creates work through. `POST /v1/jobs`
  inserts a Job and immediately attempts to dispatch it; `GET /v1/jobs`
  and `GET /v1/jobs/{id}` are the read side.
- **Dispatch** (`orchestration/dispatch.py`) — `POST /v1/jobs/<type>` on
  the target pillar's own socket, resolved through Core's registry, never
  hardcoded. A `200` response with `outcome: succeeded` settles the Job
  immediately; `outcome: failed` settles it as failed; `outcome: accepted`
  leaves it `running` for a long-running pillar-side task (an agent
  session, a self-redeploy) to settle later via its own callback,
  `POST /v1/jobs/{id}/complete`. A pillar that's unreachable or disabled
  leaves the Job `queued` (unreachable) or fails it outright (disabled/
  unknown), rather than blocking the caller.
- **The `queue_key` mutex** — two Jobs sharing a `queue_key` never run
  concurrently; the second stays `queued` until the first settles
  (`succeeded`/`failed`/`cancelled`). Every pillar that needs "one
  operation at a time per project" (Version Control & Release's gitflow
  commands, Deployment & Servers' deploys, Agentic Development's
  `agent.run_task`) gets it for free by setting `queue_key=project_id` —
  nothing pillar-specific was built for this.
- **`depends_on` resolution and cascade failure** (`orchestration/queue.py`)
  — a Job with unset dependencies never dispatches; a Job whose dependency
  failed or was cancelled fails too, recursively through a multi-level
  chain, on every dispatch pump rather than only when someone asks.
- **Pipelines** (`orchestration/pipelines.py`, `POST /v1/pipelines`,
  `POST /v1/pipelines/{name}/trigger`) — a named, topologically-ordered
  set of Job templates that expands into real Jobs with `depends_on`
  wired between them on trigger. Built as general-purpose infrastructure
  in M1; no pillar has a concrete use for it yet as of M8.

- **Job history cleanup** (`GET`/`POST /v1/job-cleanup`, 2026-09-21) — the
  Dashboard's "Delete old jobs". `GET` previews how many finished jobs each
  age (in hours) would remove; `POST {"older_than_hours": N}` deletes them and
  their `job_runs`. Only **finished** jobs (`succeeded`, `failed`,
  `cancelled`, `stopped`) last updated before the cutoff are eligible; a
  running, queued or awaiting-confirmation job is never touched however old.
  Also kept, regardless of age: a job an unfinished job still `depends_on`
  (the queue reads its status), a scheduled task's `last_job_id`, and every
  job of a pipeline run that is not wholly eligible — a pipeline run is
  removed whole (its row too) or kept whole. The response says how many were
  deleted and how many eligible jobs were kept for those reasons. Direct
  endpoints rather than a Job type, so cleaning up never records a job of
  its own; deliberately no MCP tool or CLI command — it is a human action in
  the Dashboard.

## Scheduled tasks (`docs/milestones.md` M9)

A `ScheduledTask` is a durable definition, distinct from a `Job`, that
produces a real Job on its own timing — the identical creation shape any
caller uses today, with `created_by: "scheduler"`, the placeholder
caller role `docs/design.md`'s dispatch diagram already named. No pillar
needs its own scheduling mechanism for a periodic version of what it
already does (periodic tests, periodic builds, periodic policy audits,
periodic `dev`→`master` releases) — it's just a `ScheduledTask` naming
that pillar's existing Job type.

- **Schedule kinds**: `once` (a specific date/time) or `recurring` (a
  set of weekdays plus one time-of-day) — deliberately not full cron.
  A `once` task is deleted as soon as it is spent — fired on time, or
  its missed firing triggered or dismissed — so the scheduled-task
  lists only ever show tasks that can still fire or still need an
  answer; its Job stays in history. Orchestration also deletes, at
  startup, any spent `once` task an older version left behind
  (2026-09-24).
- **Eight operations**: `add`, `edit`, `remove` (hard-delete the
  definition; cancels a pending firing or stops a running one first;
  Jobs it already spawned stay in Orchestration's history, untouched),
  `trigger` (create a Job from the template right now, out of band — the
  schedule's own `next_run_at` is unaffected), `cancel` (skip one
  specific pending, not-yet-triggered firing — for `recurring`, only
  that one occurrence; for `once`, equivalent to `remove`), `stop`
  (interrupt a Job that is currently *running*, scheduled-originated or
  not), `postpone` (retarget one pending firing to a different
  date/time, without moving the recurring baseline), and `queue` (bound
  concurrency — see below).
- **`stop`: declared, with a probing fallback.** A pillar's own code is
  the primary source of truth for which of its Job types support a
  `stop` hook — the fast path: Orchestration can reject a `stop` call
  against an undeclared-as-stoppable type immediately, no network round
  trip, and report a task's stoppability in listings without asking
  anyone. A Job type that was never declared either way is *not*
  therefore assumed unstoppable, though — Orchestration still attempts
  the real `POST /v1/jobs/{id}/stop` call, and the target pillar's own
  response (stopped, or "not stoppable") is authoritative. Declaration
  is the fast, common path; probing is the correctness fallback for
  anything a pillar's author didn't get around to declaring.
  (2026-09-28) Stopping a Job that is still `queued` — never dispatched —
  cancels it outright, no call to its pillar, the same way stopping one
  awaiting policy confirmation declines it; documentation review's
  queued update-doc jobs rely on this for their Cancel button.
- **Stuck-Job timeout per type** (2026-09-28): a Job `running` for
  longer than 6 hours is still presumed lost, except for the types in
  `dispatch.py`'s `RUNNING_JOB_TIMEOUTS` — today only `agent.update_docs`
  (30 hours), whose Claude session may work for hours and is then given
  5 idle hours before it is wrapped up.
- **`queue` generalizes `queue_key`**, rather than adding a second,
  parallel concurrency mechanism: `queue_key` gains a configurable
  *capacity* (default 1, so every existing caller's behavior — and M1's
  original mutex semantics — is unchanged), instead of a strict
  one-at-a-time mutex only. Managing a schedule's concurrency is then
  just: set the capacity on the `queue_key` its Jobs use.
- **The tick**: one in-process background thread inside Orchestration,
  waking every 10 minutes to dispatch anything due — not a per-task
  `systemd` timer. `recurring` schedules are interpreted in the host's
  own local time; little-workshop runs on one household's machine, not
  across timezones, so there's no per-task timezone field to get wrong.
- **A held Job does not stall its queue** (2026-11-09, REQ-000000538): a Job in `pending_confirmation` has
  not touched the checkout, so it no longer holds its `queue_key`; confirmed while another Job holds the key,
  it queues again marked `policy_confirmed` and the gate lets it through. Before, one held finish stopped every
  branch Job of the project until the user answered.
- **A settled policy-gated Job frees its queue** (2026-09-24): a Job in
  `pending_confirmation` held its `queue_key` like a running one. When it
  is settled (confirmed, cancelled, superseded or, if configured, timed out), the queue is pumped right away (before,
  a Job queued behind it waited, every dependency green, for the next
  unrelated Job to arrive). `stop` on a `pending_confirmation` Job now
  declines it (`cancelled`, dependents failed) instead of answering "not
  running" and leaving it to hold the queue.
  REQ-000000268.
- **A Job that has to wait is answered at once** (2026-09-24): `POST
  /v1/jobs` used to pump the queue inline and answer only once the new Job
  had been dispatched, so a gated Job's request lasted as long as its policy
  checks (minutes, for a test-suite one) and every caller's 30 s timeout
  fired first, reported as "orchestration daemon unreachable" while the Job
  went on to run. A Job that is not ready when created (behind a
  dependency or a busy `queue_key`) is now answered right away, `queued`,
  with its id, and the queue is pumped in the background. The MCP server and
  `lws` report a request a pillar took but has not answered in time as
  still working ("check the job list before retrying"), never as
  unreachable; `lws version …` exits 0 for a queued or running Job.
  REQ-000000271.

### Missed firings — little-workshop is locally hosted, and can be down

A live tick always fires a due task within 10 minutes, so a
`next_run_at` still in the past is only possible right at Orchestration's
own **startup** — proof the process was down through the moment it
should have fired, not a bug in the tick itself. This check happens
once, at startup, never on the routine 10-minute tick.

A `recurring` task can have missed several occurrences during a longer
outage (three days down is three missed nightly runs) — only the most
recent one is worth anything; running all three back to back is never
useful. On startup, a task found overdue has its `next_run_at` advanced
to the correct next *future* occurrence per its own recurrence rule, and
the single most recent missed timestamp is recorded as
`missed_run_at` — a pending decision, not an automatic action either
way.

Resolving it reuses the same two verbs already defined above, rather
than inventing new ones: `trigger` fires the missed run's Job right now
and clears `missed_run_at`; `cancel` dismisses it without firing.
Whichever pillar/UI surfaces this (`lws schedule list` for now; Dashboard
once M14 exists) shows `missed_run_at` as a pending question, not a
silent gap.

If neither happens before the task's own next *regular* occurrence
fires for real, that firing clears `missed_run_at` on its way — a stale
question about a run from days ago is moot the moment this cycle's own
run actually happens, exactly as if the question had been answered "no."
A `once` task has no next occurrence to supersede it this way, so a
missed `once` task's `missed_run_at` stays pending indefinitely until a
human actually answers it — there is no automatic path that ever clears
it on its own. Either answer spends it, and it is deleted.

## Job steps: what a job does, and where it is (2026-10-03)

REQ-000000310, REQ-000000311.

Every Job carries a checklist. A Job type's steps are declared in
`src/common/step_specs/<pillar>.py` (`STEPS`: job type -> ordered `StepSpec`s: `key`,
user-facing `title`, `needs_attention`); a type nobody declared has one step, "Run <type>", which
Orchestration itself runs and finishes with the Job. Steps are stored in `job_steps` (inserted with
the Job; a Job that predates them gets its steps on first read) and returned with the Job
(`GET /v1/jobs/{id}`, and the answer of `POST /v1/jobs`); `GET /v1/jobs` returns only a `progress`
summary (`total`, `done`, `current`, `attention`).

- **States**: `pending`, `running`, `succeeded`, `failed`, `attention` (waiting for the user).
  A step reports its own state through `POST /v1/jobs/{id}/steps/{key}` (`state`, `detail`, and a
  `prompt` for `attention`); the pillar side is `common/job_steps.py` (`step()`, `done()`, `ask()`,
  a `StepReporter` installed with `reporting()`), which does nothing without a reporter, so a
  handler called directly (unit tests) runs unchanged. Reports are best effort. When a Job ends,
  Orchestration settles what is left (`steps.on_job_updated`, called from `db.update_job`): the step
  in progress fails with a failed Job, and on success steps never reported count as done ("not needed
  this time").
- **Runtime and expected runtime**: each step returns `runtime_seconds` (never counting the time it
  waited for the user) and `expected_seconds`, the average of the last 50 successful runs of that
  (job type, step), kept in `step_durations` (not removed with old jobs).
- **Asking the user**: a step that needs a decision puts itself in `attention` with
  `{question, options: [{id, label}]}` and waits (`ask`). With no option available the step and the
  Job fail at once. The answer is `POST /v1/jobs/{id}/steps/{key}/answer {choice}` (`lws job
  answer`, the Dashboard buttons, the `workshop_job_answer` MCP tool); the step then runs on. After
  `ATTENTION_TIMEOUT_SECONDS` (12 hours) without an answer the step and the Job fail
  (`dispatch.expire_attention_steps`, on the scheduler tick, and the waiting pillar's own deadline).
  A Job waiting for the user is exempt from the six-hour stuck-Job sweep.
- **Choosing the id**: `POST /v1/jobs` accepts an optional `id`, so a caller can follow the steps
  while the creation call (which lasts as long as the Job, for most types) is still running.
- **Waiting** (2026-10-04, REQ-000000322): `GET /v1/jobs/{id}/wait?timeout=` answers with the Job, as
  `GET /v1/jobs/{id}` does, as soon as there is something to act on (the Job settled, it is held in
  `pending_confirmation`, or a step is in `attention`), and otherwise when the timeout passes (120 seconds
  by default, 300 at most), with the Job still queued or running. It is one call (`workshop_job_wait`,
  `lws job wait`) where a Claude session used to poll the status, each poll re-reading its whole context.
  (2026-10-05, REQ-000000404) A wait answers at once when Orchestration is asked to stop: an open wait
  held its stop until systemd killed it 90 seconds later.
- **A pillar that took a Job and never answered** (2026-10-05):
  - A dispatch the pillar took but did not answer within the Job type's ceiling is still requeued, with
    an error saying it may run twice, and is an incident (`DispatchTimeout`, kind unexpected), at the
    Job's first timeout only and at most once an hour per Job type and pillar (REQ-000000402). Its third
    timed-out dispatch fails the Job and its dependants instead (`DispatchTimeoutFailed`, REQ-000000733;
    2026-12-02: one usage.mine_automation Job was requeued for 3.5 days and filed 74 incidents). A dispatch the pillar never took (refused,
    socket missing) is requeued as before, no incident.
  - A dispatch the pillar took and then dropped, closing the connection unanswered because it stopped
    (a stop cuts the requests still running after a minute) or crashed mid-way, fails its Job at once
    with a reason saying whether the pillar did it is unknown, and is an incident (`DispatchDropped`).
    The error used to escape the dispatch and leave the Job `running` for six hours (REQ-000000407).
  - `deployment.redeploy_pillar` has an 1800-second ceiling (REQ-000000406). A redeploy batch's Jobs are
    dispatched side by side, but Deployment & Servers runs them one at a time under its lock: with the
    20-second default the ones waiting their turn were requeued while still being redeployed and ran
    again, up to three times each (2026-10-05).
  - At its start, before serving, Orchestration fails each `running` Job whose dispatch its previous
    process never finished, one with no `running` run row, which an accepted Job has; whether its pillar
    did it is unknown, so it is not run again. What depends on it fails too, and one incident
    (`InterruptedDispatch`) lists them (REQ-000000403). An accepted Job is left to its pillar.
    The exception is an idempotent type (`dispatch.IDEMPOTENT_JOB_TYPES`: `policy.check_project`,
    `policy.check_all`, `requirements.analyze_conflicts`, `usage.analyze`, which only record a verdict or an
    analysis): it is requeued with a run row saying so and runs again, so a gated Job waiting on its policy
    check is not failed with it (REQ-000000525).


## Interfacing

Orchestration is the one pillar every mutating caller goes through — it
has no domain data of its own to protect, only the Jobs table recording
what every *other* pillar was asked to do.

- **Called by**: `lws` (`cli.client.create_job`), the MCP Server
  (`mcp_server.client.create_job`), and — eventually — Dashboard, for
  every mutation. Also called directly by a pillar's own dispatched
  worker reporting completion (M5's self-redeploy worker, M6's
  `agent.run_task` background thread) via `POST /v1/jobs/{id}/complete`.
- **Calls**: whichever pillar a Job's `target_pillar` names — Registry &
  Portfolio, Version Control & Release, Deployment & Servers, Agentic
  Development so far — resolving that pillar's socket through Core's
  registry (`common.pillar_socket`) each time, never caching or
  hardcoding a path.
- **Discovered through**: Core, the same as every pillar-to-pillar call
  in this system — Orchestration's own socket is just another entry in
  Core's registry, which is how `mcp_server.client` and M5's dispatched
  workers find it.
- **Never calls**: Registry & Portfolio to resolve a project's path —
  that's each *target* pillar's own job (`common.registry_client`),
  not something Orchestration does on a caller's behalf. Orchestration
  only ever forwards `project_id` as an opaque field in the Job payload.
- **Calls, once M9 lands**: whichever pillar owns a `ScheduledTask`'s
  `target_pillar`, on `stop`, if that pillar declares a `stop` hook for
  the Job type in question — the same discovery-through-Core, no-shared-
  import discipline as every other pillar-to-pillar call.

## Triggers (2026-10-04)

M21 (REQ-000000343, REQ-000000344). A git hook runs code at fixed points in
git and a Claude Code hook at fixed points in a session; a **trigger** is the same idea one level up: when an
event happens in little-workshop, create a Job. A schedule fires on time; a trigger fires on an event.

```
Trigger { id, name, on: { event, filter }, job_template, enabled }
```

`orchestration/triggers.py`; the `job_template` has the shape a scheduled task's has.

- **Events.** There is no event bus. `db.update_job` queues `job.settled` once for each Job that settles
  (data: `type`, `project_id`, `status`, `job_id`, `created_by`, `target_pillar`), and only while a trigger
  exists. The same event also answers to `job.succeeded` or `job.failed`, to `version.branch_finished` (a
  succeeded `version.<type>_finish`) and to `version.release_finished`. Other pillars report theirs with
  `POST /v1/events {name, project_id, data}` (`common/events.py`, best effort): `claude.session_ended` and
  `usage.finding_opened` from Usage & Efficiency, `registry.project_registered` from the Registry. That route
  refuses `job.*` and `version.*`, which only Orchestration raises.
- **Matching.** A trigger fires when its event name is one of the names the event answers to and every
  `filter` key equals the event's value.
- **Firing.** The dispatch pump turns queued events into Jobs (`triggers.fire_pending`, under the dispatch
  lock), so a triggered Job is created like any other: `created_by` is `trigger:<id>`, the policy gate is
  attached, and a gated type whose policy fails stops in `pending_confirmation` (decision 7). A template
  without a project takes the event's, and one whose project is `*` gets none (a Job about every project); a parameter value `$event.<key>` takes that value of the event.
- **Safety.** Checked when the trigger is created, never left to firing time: a template whose type merges,
  finishes, releases, removes or deletes is refused (`FORBIDDEN_TARGET`: `*_finish`, `version.release`,
  `version.stabilize`, `*.remove`, `*_delete`, `agent.finish_task`, `agent.skip_task`, confirmations,
  `*.purge_project`), which keeps "automation never merges, deletes or finishes on its own initiative". A
  Job a trigger created never fires that same trigger, and a chain of triggers stops at depth 3
  (`trigger_jobs` records each triggered Job's depth).
- **Interface.** `POST|GET /v1/triggers`, `PATCH|DELETE /v1/triggers/{id}`, `POST /v1/triggers/install-defaults`;
  `lws trigger …`; `workshop_trigger_list`, `workshop_trigger_add`, `workshop_trigger_remove` (the last two
  always ask); the Dashboard's Triggers page.
- **little-workshop's own triggers** (`triggers.DEFAULTS`, added by `install-defaults`, each once): after a
  branch finishes on little-workshop, `deployment.redeploy_changed_pillars` and a `registry.sync_claude_files`
  report (it does not write); after a Claude session ends, `usage.ingest_transcripts`.
- **Redeploys wait for quiet** (`orchestration/queue.py`). `deployment.redeploy_changed_pillars` stays queued
  while any other Job, a redeploy aside, is running or queued; a Job waiting behind one held in
  `pending_confirmation` does not count, since a held Job waits for the user (REQ-000000476). Orchestration's
  own `deployment.redeploy_pillar` comes last in the redeploy order and stays queued while any other Job is
  being dispatched (claimed and not yet answered), so its restart never interrupts a dispatch such as a gated
  finish (REQ-000000477).

## Plan pressure (2026-10-04)

M22 (REQ-000000349, decision 6 of the proposal). A Claude plan has a 5-hour usage window, and the Usage &
Efficiency pillar knows how full it is (`GET /v1/plan_pressure`: the latest statusline reading, the owner's
limit, and `hold`). While `hold` is true, the pump leaves queued every Job that **uses Claude**
(`plan_pressure.CLAUDE_JOB_TYPES`: `agent.run_task`, `agent.update_docs`, `agent.query`, `agent.ci_check`,
`usage.optimize`, `usage.automate`) and that **nobody is waiting for** (`created_by` is `scheduler` or
`trigger:<id>`). A Job a person started from the Dashboard, the CLI or a Claude session is dispatched as
usual, and so is every Job that runs only code.

- The limit is `plan_pressure_hold_percent` in the usage pillar's `config.json` (80 by default). A reading
  older than five hours describes a window that has passed and holds nothing.
- The reading is asked for at most once a minute, before the dispatch lock is taken.
- With the usage pillar switched off, unreachable, or without a reading, nothing is held.
- The scheduler thread now pumps the queue on every tick (ten minutes), so a held Job starts once the window
  has room again without waiting for another request, and so does a Job a trigger queued.

## Force stop, and completions after a Job settled (2026-10-04)

REQ-000000366. `POST /v1/jobs/{id}/stop` takes `{"force": true}`, sent only by the Dashboard after it
warned the user. The target pillar is still asked (it is now told the Job's `type` and `force`, so a
pillar can clean up what it can — Agentic Development stops a task's Claude), and then, whatever it
answered (refused, unreachable, or declared unstoppable, which is not even asked), the Job is settled
`stopped` with the error "force-stopped by user (the pillar said: …)". Every stop — forced or not —
fails the queued Jobs that wait on a stopped Job (`cascade_dependency_failures` now counts `stopped`,
which used to leave them waiting forever) and dispatches what its queue key held. A completion reported
for a Job that has already settled (succeeded, failed, cancelled, stopped) is answered `ignored` and
changes nothing: the user's stop, a timeout or a cancel stands. A Job failed for running past its time
limit is also recorded as an incident of kind "unexpected behaviour" (`StuckJob`).

## Change feed (2026-10-04)

REQ-000000378. Every change of a Job, a Job step or a scheduled task (and a cleanup of old Jobs) is
numbered as it is written (`orchestration/changes.py`), with the Job's type, project and status.
`GET /v1/changes?after=<n>&boot=<id>&timeout=<s>` answers with the changes numbered after `n` as soon as
there is one, or with none once `timeout` seconds (at most 30) passed: `{boot, seq, changes, reset}`.
Without `after` it answers at once with where the numbering stands. The feed lives in memory, the last
5000 changes: a restart starts a new count under a new `boot`, and a caller from another boot, or too
far behind, is told to `reset` (read again what it shows). It says that something changed, never what
it now is: the Jobs are read as before. The Dashboard's live pages follow it.

## Job summaries and filtered lists (2026-10-05)

REQ-000000382. Each Job keeps a brief of its params and result (`orchestration/brief.py`), written with
the Job into its `brief` column (and computed once, when the store opens, for Jobs written before): every
value that is a number, a boolean, a string of up to 1000 characters, or a list or map of up to 20 short
scalars is kept as it is; every other one (a test run's per-test results, a JUnit file posted as a param)
is only named, under `_omitted`. On 2026-10-05 this made the list of the 1,792 Jobs held 1.7 MB instead
of 29 MB.

`GET /v1/jobs` selects and orders in the store itself. Filters: `status` and `type` (one or several,
comma-separated), `project_id`, `created_by`, `since` / `until` (creation time, inclusive / exclusive),
`updated_since` (last change), `ids` (comma-separated) and `q` (looked for in the type, project, pillar,
creator and id). `order=newest` turns the order, `limit` pages it, and `view=summary` gives each Job's
brief in place of its full params and result (with `"summary": true`, and an error cut at 2000
characters). Without `view` a Job is whole, as before. `GET /v1/jobs/counts` answers `{status: count}`
for the same filters: the Jobs page's status chips and totals. A list reads summaries of the Jobs it
shows; a page that shows one Job reads it whole with `GET /v1/jobs/{id}`. `lws job list` and
`workshop_job_list` give the 50 newest as summaries by default (`--limit 0` / `limit: 0` for every Job,
`--full` / `full: true` for whole ones).

A cleanup preview (`GET /v1/job-cleanup`) reads only each Job's id, status, last change and
dependencies, once for all the ages it is asked about (REQ-000000389): with 1,792 Jobs it took 1.1 s,
holding the lock (every Job read whole, once per age), and now takes 0.01 s.


## A Job's origin (2026-10-05)

A Job carries `origin` (`common/origin.py`: `user_cli`, `claude`, `scheduled_job`, `ui_job`, `automation`,
`unknown`), stamped by whoever creates it and stored with it. `attach_policy_gate` passes it to the Policy pillar,
which decides from it whether the user's policy bypass lifts the gating of the Job's checks; each check Job
carries the `origin` and `bypassed` it was created with. A Job created by another Job (a release's children, a
check fan-out) has origin `unknown` and is never bypassed. See `policy_compliance.md`, "Policy bypass".
