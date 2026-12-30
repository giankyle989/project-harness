# Working with Project Harness

Use the project's established build, test and review procedures. Treat stack hints in `.harness/project.json` as leads to verify against local instructions and manifests. Run these commands from the installed project root with your Python interpreter.

## Choose a scope

Use `ph-plan` for a new assignment or a handoff. Pick the least coordination that covers the risk.

| Risk | Example | Suggested coverage |
| --- | --- | --- |
| trivial | Fix a typo | The lead checks the result. |
| isolated | Correct one boundary condition | The lead reproduces it and seeks independent review from `ph_reviewer`. |
| small | Add a feature with known callers | `ph_builder` owns the change and `ph_reviewer` checks the integrated result. |
| broad | Change a contract across components | `ph_scout` maps dependencies, `ph_builder` implements, `ph_verifier` exercises edge cases and `ph_reviewer` checks the result. |

These are suggested roles. Use existing maintainers and specialist skills where they fit. Only the lead delegates, within the user's authorization and available capacity. When working solo, run a separate verification pass and identify any missing independent review.

## Pick a specialist

Run `python .harness/harness.py status` to see the installed roles and their detection evidence. A matching specialist replaces the builder on small or broad tasks. The reviewer stays independent. For an isolated task the lead can use the matching skill. A trivial task stays with the lead.

Preview a plan using a short concrete brief. The most distinct matching keywords win, with ties sorted by role ID. Use `--focus python` to choose an installed profile or `--focus generic` for the default builder. In Claude Code use hyphens where a shared plan prints underscores. Role briefs accept either spelling. Rerun setup after the project changes, then replan tasks whose specialist was retired.

## Choose a checkout

Reuse the assigned checkout after checking its owner, branch, base and local changes. A plain folder or a new repository without a commit can use the project root. For Git isolation with a clean, committed primary checkout containing the harness, run `python .harness/harness.py worktree prepare TASK` once. In the returned directory run `python .harness/harness.py worktree verify TASK` before saving a plan. Replace TASK with a short unique key. Leave conflicting or unrelated work intact.

## Assign and resume

Keep one record per tracked change in `.harness/tasks/`. Preserve its four headings. In Plan, list the actual owners and dependencies. Give each file one writer. For example, a role assignment can fit on one line.

```text
- ph_verifier | ph-evidence | Test empty input in tests/test_parser.py after the parser contract settles. Start with the existing valid input. Stop if the contract changes.
```

Use `python .harness/harness.py context TASK --role ph_verifier --budget 400` for a short brief. Supply the assigned directory, input revision and expected result. Share only the relevant sections and file references. Run independent jobs together when useful. Serialize access to shared files and exclusive tools. Check each dependency before handing it on.

Use `ph-evidence` on the integrated change. Update Evidence with commands, outcomes and gaps. In Handoff, leave the current state, owner and next action. Record elapsed time when useful with `python .harness/harness.py usage TASK --seconds 90` using the measured duration. Inspect trends with `python .harness/harness.py dashboard`.

## Review and measure

For an approved project policy, preview `python .harness/harness.py gate init --owner dev --reviewer peer --source src/app.py` using the actual owner, independent reviewer and source paths. Repeat `--source` as needed. Add `--apply` to create the file once. Adapt `.harness/gates.json` to the project's checks. The starter expects real test evidence with separate lines `FAILURE CASE PASS` and `CONTROL PASS`, then an independent review with an `APPROVED` line. Run `gate status TASK` for file paths.

Finish the task record first. Only the assigned reviewer should use `gate pass TASK STAGE --reviewer ID` after inspecting actual evidence. Verify with `check --task TASK`. Changes to the task, sources, policy or proof require fresh review. These local attestations depend on honest reviewers. Keep existing protected checks.

Add measured `--tokens`, `--context-bytes`, `--usd` or `--rework` to a usage entry when known. Compare trusted projects with `dashboard --project ../other --json`. Avoid double counting task and worker measurements. A truncated context needs a targeted follow-up before acting on an omitted detail.

## Try an offline run

```sh
python .harness/harness.py autonomy start .harness/pilot.json
python .harness/harness.py autonomy worker pilot
python .harness/harness.py autonomy status pilot
python .harness/harness.py autonomy analyze pilot
```

Expect three succeeded jobs. Inspect the report and manifest in the worker's local review bundle. The report combines the installation check and the [onboarding task](tasks/onboarding.md). It covers harness behavior only. Keep local evidence private and review it before sharing.

To adapt [the pilot](pilot.json), copy it to a new file with a new run ID. Use `deps` to order jobs and `requires` to check exact text fragments. Keep sensitive material out of the objective. For interrupted runs, inspect status and `python .harness/harness.py autonomy events pilot` with the relevant ID. Reconcile uncertain work before retrying. If inputs changed, preserve prior evidence and start a new run. External calls and publication require separate authorization.
