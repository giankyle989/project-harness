# From a project rule to a verified handoff

## Discover a rule

From the distribution folder, preview setup for an existing project.

```sh
python skills/setup-project-harness/scripts/setup.py ../shop --client both
```

Look at `project.proposals` in the JSON. For example, an architecture note saying “Only one booking may reserve the last seat” alongside a test named `test_last_seat_reservation` can suggest `reservation`. Check the two file and line references. A test name can describe a bug or an obsolete rule. Review the suggested failure, control and proof with the team.

```sh
python skills/setup-project-harness/scripts/setup.py ../shop --client both --adopt reservation
python skills/setup-project-harness/scripts/setup.py ../shop --client both --adopt reservation --apply
cd ../shop
python .harness/harness.py plan race --brief "Fix the reservation race" --save
python .harness/harness.py context race --role ph-local-reservation --budget 200
```

Repeat `--adopt NAME` to add another current proposal. Names absent from the preview are rejected. An adopted rule persists across upgrades. Confirm its assumptions after a requirements change. Use [a reviewed specialty list](../skills/setup-project-harness/references/specialties.md) to revise or retire it.

The scan reuses the [profile search](profiles.md#how-specialists-are-chosen) and samples up to 32 documents and 32 tests of at most 32 KiB each. It recognizes reservation capacity, payment replay, tenant isolation, inventory underflow, session expiry and migration recovery. It can also pair “Each callsign must be unique” with a declaration like `def test_duplicate_callsign():`. Short eligible field names can appear in proposals. Source paragraphs and matching file locations stay out of generated instructions.

These are limited English patterns. Review both the match and its scope. Empty, large, deeply nested or differently phrased projects may need explicit guidance. Preview output can include private paths. Keep it local.

## Require evidence before handoff

From an installed project, preview a starting policy. Replace the identities and source path with real ones. Repeat `--source` for every file whose changes should invalidate review.

```sh
python .harness/harness.py gate init --owner dev --reviewer peer --source reservation.py
python .harness/harness.py gate init --owner dev --reviewer peer --source reservation.py --apply
python .harness/harness.py gate status race
```

The second command creates `.harness/gates.json` only if absent. The policy applies to every task you explicitly verify. Edit it to match your project before review. For a task named `race`, the starter policy expects these UTF-8 files under `.harness/local/proof/race/`.

| File | What to collect |
| --- | --- |
| `tests.txt` | Real test commands, observations and results. Include exact lines `FAILURE CASE PASS` and `CONTROL PASS` only after verifying both. A `FAIL:` fragment blocks the stage. |
| `review.txt` | The independent reviewer's findings and decision. Include the exact line `APPROVED` only after approval. Negative markers such as `REJECTED` block review. |

Finish the task record and collect results first. The assigned reviewer inspects the evidence, then attests to each stage in order. Substitute the actual reviewer ID.

```sh
python .harness/harness.py gate pass race test --reviewer peer
python .harness/harness.py gate pass race review --reviewer peer
python .harness/harness.py check --task race
```

Reviewer IDs are local attestations. The CLI cannot authenticate a reviewer, establish that a test actually ran or interpret a decision in prose. Retain the project's protected review and CI checks. Never manufacture evidence to satisfy a marker.

The policy allows 1–64 source files and 1–32 ordered stages. Give each stage an `id`, `reviewer` distinct from the owner and 1–32 distinct `evidence` paths. Use project-relative paths with forward slashes. The placeholder `{task}` expands to the task ID. Use `requires_lines` for exact lines, `requires` for required substrings and `forbids` for forbidden substrings. Matching is case-sensitive across a stage's files. Limit each evidence file to 1 MiB. Keep combined source, task, evidence and receipt reads within 32 MiB per verification.

Changes to a declared source, task or policy invalidate earlier proof. Changed evidence invalidates its stage and later stages. Repeating an earlier approval also reopens later stages. Changes to files outside the declared scope may go undetected. Run `gate status TASK` to locate the first pending stage.

To make a worker objective depend on the review, include a gate job and reference its ID in the dependent jobs. Use a new run ID after re-review.

```json
{
  "id": "release-review",
  "goal": "Verify current review evidence before preparing the handoff.",
  "jobs": [
    {"id": "proof", "kind": "gate", "task": "race", "requires": ["PASS gates"]},
    {"id": "brief", "kind": "context", "task": "race", "budget": 200, "deps": ["proof"]}
  ]
}
```

Use the [worker commands](automation.md#run-a-small-objective) with this file and ID. The worker checks the proof when submitted and during replay. Missing proof stops submission. Stale proof blocks reuse. Ordinary planning, drafts and the installation pilot remain available before final review.

## Compare time, rework and cost

From an installed project, record an increment only when you have a measurement. These numbers are illustrative.

```sh
python .harness/harness.py usage race --seconds 180 --tokens 900 --context-bytes 3200 --usd 0.02
python .harness/harness.py usage race --seconds 45 --tokens 200 --context-bytes 800 --usd 0.01 --rework
python .harness/harness.py dashboard
python .harness/harness.py dashboard --project ../another-app --json
python .harness/harness.py autonomy analyze release-review
```

- **Task measurements** come from your own timers, tools and billing data. Enter actual USD only when known. Omit unavailable fields. An incomplete total stays unknown. Rework seconds are part of elapsed task time.
- **Worker measurements** come from local attempts and provider replies. The dashboard sums elapsed time from first claim through last outcome per timed run, including waits. Overlapping runs can overlap in the total. It reports retries, failed and uncertain jobs, brief bytes, truncations, reserved calls, observed replies, draft input bytes, reported tokens and [estimated USD](automation.md#optional-api-drafts). Analyze a single run for failure categories and scheduling projections.
- **Avoid double counting.** Task time can include worker time. Actual bills and modeled costs are separate. The harness cannot see the assistant's entire chat, subscription or invoice. Missing replies or rate details can leave totals unknown.
- **Privacy.** Compare up to 32 trusted local project roots including the current one. The dashboard reads their local records without running their scripts. JSON includes absolute paths. Keep measurements, private proof and worker inputs under ignored `.harness/local/`.

Compare similar tasks with the same acceptance criteria. Check failures, rework and truncations alongside time and cost before changing concurrency or shrinking briefs.
