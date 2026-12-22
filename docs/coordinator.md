# Piya Workbench · Coordinator

A local queue and evidence ledger for **one trusted dispatcher**. Python 3.9+ and SQLite; no install, network, keys, or background daemon. It proposes the next useful batch. It does **not** start an agent or claim to know a provider's quota. It does not read live projects, client logs, chat history, or private platform interfaces.

## Quick start

Copy these sources anywhere; keep operational files in a separate private directory. From the repository root:

```
python -B -m unittest discover -s tests -v
python coordinator.py --db private.sqlite add examples/tasks.json
python coordinator.py --db private.sqlite plan
python coordinator.py --db private.sqlite history
```

The example is synthetic. The initial plan deliberately displays **unknown runtime**, not six available workers. Use different DBs for demo and production. An empty manifest `[]` initializes a real queue without inventing work. Re-adding an identical task is a no-op; changed scope uses a new revision ID. Dependencies must already exist or appear in the same import. Unknown references and cycles are errors. Lower priority number goes first (0 is most urgent), then ID. Named resource tokens are exact, case-sensitive logical identifiers, not paths; all writers to the same artifact must declare the same canonical token. If a reader needs a stable version, either pin its input or claim its token. Independent tasks need not reserve each other's copies.

## Host integration

1. On a work/worker-completion notification, apply the actual receipt of the previous step. An exit is not a pass. Use `deliver` for handed-off work and `verify` only after checking its acceptance evidence. Recheck durable history after a restart; don't dispatch again on a duplicate notification.
2. Refresh a **complete, actual** worker census and allowed model/effort pairs from your supported host. Include external workers occupying this pool; exclude the coordinator itself. Normalize the census to JSON, not dashboard table rows. The following is a schematic, **not** a valid live observation:

```json
{"source":"runtime","complete":true,"at":"<current timezone-aware observation time>","capacity":6,"workers":[{"id":"<observed worker>","task":null,"locks":["<claimed resource token>"]}],"models":{"worker-A":["balanced"]}}
```

   Set capacity to the host-confirmed available **total worker limit**, 0–6. Set `locks:[]` only if no shared resource is held. If the census is partial, a worker's resource ownership is unknown, or the underlying host cannot confirm available models, withhold that capability; never relabel old observations as new. Capabilities just list supported choices: they do not prove which model an existing worker used.
3. `python coordinator.py --db private.sqlite plan --live runtime.json --out private-plan.json`. Atomic export by same-directory replace; errors exit 2. Optional `--dashboard <snapshot.json>` only copies its display timestamp, never its worker claims. Plans never start work and do not change the queue. The UI can import the pure function once per input change instead of spawning a process every repaint.
4. The single dispatcher selects from `batch`, rechecks current slot/permission, **uses its real authorized worker integration**, and only after actual launch success records `start` with the returned worker reference. If scheduling races with host capacity, retain ready state and replan. If launch succeeded but receipt writing failed, reconcile with live identity before retrying launch. A fresh census declaring a task already running suppresses redispatch. Two independent dispatchers must not race to launch from the same plan: SQLite serializes **records**, not an external launch; there is no transactional cross-system submit.
5. After every completion, block or verification, repeat steps 1–4. No eligible work → wait for a real event; no busy loop. Waiting for permission, equipment or human acceptance is valid. A stale census, incomplete model inventory or missing worker is not a reason to manufacture work. The host is responsible for event delivery/wakes; the CLI alone does not stay active.

## Receipts and gates

`python coordinator.py --db private.sqlite record event.json` accepts one JSON object. Use `-` for UTF-8 stdin. All events require unique **id**, **task**, **kind** and nonempty **evidence** (opaque durable reference or concise result; references are not opened). Replaying the same ID and payload is idempotent; changing it is rejected. Repeated attempts need distinct event IDs. Queue transitions and receipts are one SQLite transaction.

| Kind | From → to | What must be true |
| --- | --- | --- |
| authorize | permission → ready | User really approved the exact scope. Include the approval reference. |
| start | ready → running | Real host confirmed dispatch; include worker ID. Optionally actual_model/actual_effort from the receipt, not the desired values. Dependencies must be verified and resources available. |
| progress | running → running | Assigned worker + short action, optional summary and redacted evidence. This is a real receipt, not an inferred action. |
| deliver | running → review | Evidence identifies a result. Does **not** certify correctness. |
| verify | review → verified | Checked evidence meets `accept`; `gate` must equal declared `standard`, `manual` or `device`. |
| block | ready/running/review → blocked | Record why. When blocking running work, stop/reconcile the actual worker before releasing its reservation. |
| retry | blocked/review → ready | New evidence warrants another attempt without extending prior authorization. |

For example, a **synthetic** start event: `{"id":"attempt-1-start","task":"layout","kind":"start","worker":"example-1","evidence":"fixture:dispatch-1"}`. A following `deliver` may link a report; a distinct `verify` needs the declared gate and inspected evidence. Only mark a task verified for its own narrow acceptance criterion, not the entire feature. `history` returns recorded events in insertion order. Use new task revisions for new inputs or changed acceptance; never mutate an accepted receipt as a shortcut. The tool is local to a trusted operator; it cannot authenticate a typed receipt or inspect a device.

## Native dashboard contract

`schema: "piya-workbench/plan-v1"`; `runtime` contains observation time, validity window (90 s), known flag, reason, worker limit, observed active count, and slots before recommendations. Where unavailable, display **unknown**, not 0. A disconnected UI must independently age the timestamp on its own clock; reading an old export must not make it look current. `batch` is a list of task IDs, not started agents. `last_dispatch_at` is the last time this ledger recorded a real start; a delayed receipt may postdate the original launch. `dashboard_at` is optional and is never a live signal.

Each task has `id, name, priority, state, recorded_state, reason, model, effort, actual_model, actual_effort, worker, evidence, accept, gate`. A null `actual_model` or `actual_effort` is unknown. States:
- recommended / capacity / resource_busy / dependency / model_unavailable / unknown_runtime / live_unrecorded;
- running / running_unconfirmed; permission / blocked;
- awaiting_verification / awaiting_user / awaiting_device / verified.

`counts` aggregates these per-task display states; absent keys mean zero. Never add a task count to worker count. Never expose raw private receipts in a public UI. An unverifiable worker keeps its queue reservation until the dispatcher reconciles it. Receipt timestamps use UTC.

## Distribution

Publish only a clean allowlist of source, tests, synthetic sample and documentation. Do not copy real SQLite files (including sidecars), snapshots, evidence paths, reports, device names, credentials, configuration or project history. Released under the MIT license (see LICENSE in the repository root). An OS-level user/process with permission to edit the local DB can modify the ledger; this is a coordination aid, not an access-control or attestation service.

## Execution log (optional)

The snapshot includes `recent_events` (newest first, at most 20), each with `at, task, worker, kind, action, summary, evidence`. Optional values can be null. For a live worker, use a receipt such as `{"id":"fixture-check-1","task":"layout","kind":"progress","worker":"example-1","action":"unit tests","summary":"4/4 fixture checks passed","evidence":"fixture-report:unit-1"}`. It records an actual step without completing the task. Display 'recorded' time, not guessed effective time. A new receipt does not extend runtime observation freshness. For a transition without a step description, show the transition label, not a fabricated command.

Submit only intentionally shareable compact summaries and opaque report IDs. Do not copy commands with arguments, input/output bodies, user paths, credentials, private URLs, prompts or journal content. Basic format and common sensitive patterns are rejected, but filtering cannot prove arbitrary prose contains no sensitive information; the trusted producer must redact it first. Do not publish local snapshots or database/history.
