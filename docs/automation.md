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
- `check` verifies the harness and record structure. `context` reads the named task with a default 400-word budget. `report` assembles direct dependency outputs. These adapters run no commands supplied by the objective. Verify your application's native checks independently.
- Review source changes before running the harness in a checkout. Verification covers the Git revision, harness code and relevant inputs, not every uncommitted application file. Use only trusted installations. The local database and manifests assume a trusted local owner.
- Optional limits include `min_ram_mib`, `min_disk_mib`, `min_vram_mib` and `max_cpu_percent`. Explicit thresholds require a measurement. The worker backs off under pressure and exits if the issue persists. Probe availability depends on the host. Concurrency is capped at eight. Limits apply per objective. Separate checkouts do not coordinate shared hardware or paid quotas.
- A `context` job accepts a task ID, optional `role` such as `ph_reviewer` and `budget` of 100–1,000 words. A `gate` job verifies the named task's [review stages](quality.md#require-evidence-before-handoff). A draft receives the full output of **every** direct dependency. Limit those inputs deliberately.

## Optional API drafts

The offline worker and the native assistant integrations require no API key. Use a draft only with separate approval to send the exact prompt and dependency outputs to the selected provider and incur charges. Keep keys in private environment variables.

| Job `provider` | Environment variable | API |
| --- | --- | --- |
| `openai` (default for existing jobs) | `PROJECT_HARNESS_API_KEY` | [OpenAI Responses](https://developers.openai.com/api/reference/resources/responses/methods/create) with storage disabled |
| `anthropic` | `PROJECT_HARNESS_ANTHROPIC_API_KEY` | [Anthropic Messages](https://platform.claude.com/docs/en/api/http/messages/create) |

A draft requires a model, prompt, positive `limits.max_agent_calls` and `--allow-agent` on the current worker or step invocation. The child receives only the selected harness credential. Each attempt makes at most one HTTPS request to a fixed host, with no tools, provider fallback or automatic retry. Unsupported blocks, incomplete replies and interrupted requests require review. Check the provider's own data policies before sending anything.

The following example uses a placeholder model and **invented prices** to illustrate the format. Replace the model in both places and supply your own applicable rates or omit `rates`. No credentials belong in this file.

```json
{
  "id": "draft-note",
  "goal": "Prepare an optional text draft for local review.",
  "limits": {"max_agent_calls": 1, "max_context_bytes": 4096, "max_output_tokens": 300},
  "rates": {
    "anthropic/example-model": {"input": 2, "output": 5, "cache_read": 1, "cache_write": 3}
  },
  "jobs": [
    {"id": "note", "kind": "draft", "provider": "anthropic", "model": "example-model",
     "prompt": "Explain why a reviewer checks an unchanged control.",
     "max_context_bytes": 4096, "max_output_tokens": 300}
  ]
}
```

- The per-job ceilings default to 65,536 UTF-8 bytes of prompt, separator and dependency text and 1,024 output tokens. Lower them to match the task. Oversized input is refused before transmission. Request metadata and fixed instructions are outside the byte count.
- The same fields under `limits` cap the sum of **reserved** job ceilings across attempts. Choose explicit job ceilings to fit the shared budget. A missing credential, cancellation or uncertain exit still consumes its reservation. Limits apply per objective.
- Rates use USD per million tokens for the exact `provider/model`. Input excludes separately counted cache reads and writes. [OpenAI cache details](https://developers.openai.com/api/docs/guides/prompt-caching) and Anthropic usage are normalized before applying rates. Unknown counts, missing applicable prices or incomplete attempts leave the estimate unknown. Unpriced extra fees, discounts and tier changes can affect the bill.
- Run `autonomy analyze RUN` to compare observed replies, bytes, tokens and estimated cost. Record actual billed amounts separately with [usage](quality.md#compare-time-rework-and-cost). The harness cannot enforce a dollar limit. Leave drafts disabled when you need guaranteed zero API spend.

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
