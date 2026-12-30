# Worker controls

An objective is a UTF-8 JSON document with a stable run ID, goal, jobs and optional limits. Review the exact data, outputs and permission to use each adapter before submission. A local receipt records what was submitted. It does not authenticate the reviewer.

## Run a small objective

Save this example as `brief-review.json` in an installed project. Start it from that project's root. The onboarding task comes with the setup skill.

```json
{
  "id": "brief-review",
  "goal": "Check the harness and prepare a brief for review.",
  "limits": {
    "concurrency": 2, "timeout": 30, "max_attempts": 4,
    "max_seconds": 120, "max_agent_calls": 0
  },
  "jobs": [
    {"id": "integrity", "kind": "check", "requires": ["PASS"]},
    {"id": "brief", "kind": "context", "task": "onboarding", "requires": ["Task onboarding"]},
    {"id": "review", "kind": "report", "deps": ["integrity", "brief"], "requires": ["## brief"]}
  ]
}
```

```sh
python .harness/harness.py autonomy start brief-review.json
python .harness/harness.py autonomy worker brief-review --concurrency 2
python .harness/harness.py autonomy bundle brief-review
python .harness/harness.py autonomy analyze brief-review
```

`start` validates and enqueues. A worker runs finite batches and writes a verified review bundle on success. Use `step` for a single batch. Explicitly adding `--detach` to `worker` launches a background process. A launch acknowledgment only confirms startup. Check `events` for the worker exit and `status` for job results. A second `bundle` verifies the saved files.

## Six capabilities

| Stage | Behavior |
| --- | --- |
| A1 · Durable state | SQLite records attempts, claims, lease expiry and events under `.harness/local/autonomy/`. Keep this directory private. |
| A2 · Scheduling | Independent jobs can run together. Dependencies must succeed before their consumers. Matching resource names serialize work in this checkout. |
| A3 · Verification | Literal acceptance rules, source fingerprints, claims, attempts, dependencies and output digests bind the results. Review meaning and application quality separately. |
| A4 · Capacity and cost | Each claim reserves one attempt and a full timeout, including cancellation before dispatch. Concurrency defaults to one on the CLI. Set an objective cap as well. |
| A5 · Recovery | One driver per run. Pause, restart and review uncertain attempts. Local publication creates a report, numbered text files and a manifest. No automatic Git integration. |
| A6 · Learning | Analyze recurring failure categories, measured time and retries. Simulate different widths on verified outcomes. Suggestions never change rules, permissions or project files. |

## Inputs and limits

- Use 1–128 jobs and a document up to 256 KiB. IDs start with a letter or digit and use up to 64 ASCII letters, digits, underscores or hyphens. Use a fresh ID for changed objectives or inputs.
- Jobs support `deps`, `resources`, `requires` and `forbids` as lists of strings. Acceptance uses exact, case-sensitive text. A job must return nonempty UTF-8 text within 64 KiB.
- `check` verifies the harness and record structure. `context` reads the named task with a 400-word budget. `report` assembles direct dependency outputs. These adapters run no commands supplied by the objective. Verify your application's native checks independently.
- Review source changes before running the harness in a checkout. Verification covers the Git revision, harness code and relevant inputs, not every uncommitted application file. Use only trusted installations. The local database and manifests assume a trusted local owner.
- Optional limits include `min_ram_mib`, `min_disk_mib`, `min_vram_mib` and `max_cpu_percent`. Explicit thresholds require a measurement. The worker backs off under pressure and exits if the issue persists. Probe availability depends on the host. Concurrency is capped at eight. Limits apply per objective. Separate checkouts do not coordinate shared hardware or paid quotas.
- Optional `draft` jobs require an explicit model and prompt, a positive `max_agent_calls`, `--allow-agent` on that invocation and a private `PROJECT_HARNESS_API_KEY` environment variable. Only use them with separate approval to transmit the prompt and dependency text and incur API charges. Never commit the key. The child sends one HTTPS request to the OpenAI Responses API with tools disabled, `store: false` and a 1,024-output-token cap. No automatic retry. The call budget counts reservations even if a key is missing. Dollar cost and total tokens are unknown. Leave drafts disabled when those must be guaranteed.

## Recover a run

Prefix each command with `python .harness/harness.py autonomy`. Replace RUN, JOB and N with the actual identifiers and attempt number.

| Situation | Action |
| --- | --- |
| Hold work | `pause RUN` prevents new dispatch. Let work in flight settle. Inspect `status RUN` and `events RUN` before `resume RUN` and another worker. |
| Permanent stop | `stop RUN` prevents future work on that ID. Existing calls may finish. Keep the evidence. |
| Interrupted attempt | Check that the worker, adapter and descendants exited. Verify provider effects separately. If proven, use `reconcile RUN --job JOB --attempt N --confirm-exit --evidence "observed exit details"`. This requeues only that attempt and retains its charge. If uncertain leave it held. |
| Failed acceptance | Reproduce the error, check input identity and truncation, correct the cause and retest with a passing control. Only eligible local execution errors get one automatic retry within budget. |
| Stale evidence | Keep the old evidence. Review the changes and submit a new ID. Incomplete or stale outcomes cannot support a schedule comparison. |

## Check build artifacts

Use `build-manifest LABEL --build dist` for an existing project-relative directory. Keep the returned SHA-256 digest separately with the review. Replay with `build-verify LABEL --build dist --digest SHA256`. This inventories filenames and file contents at the available Git revision. Verify provenance, runtime behavior and release readiness separately.
