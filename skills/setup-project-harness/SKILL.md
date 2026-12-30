---
name: setup-project-harness
description: Preview, set up or upgrade Project Harness for new and existing projects in Codex, Claude Code or another assistant. Generate project-specific agents and skills, task routing, checks and offline automation while preserving local rules.
---

# Set up Project Harness

Use Python 3.11+ and the bundled `scripts/setup.py` next to this skill's SKILL.md. Resolve that path from the loaded skill, never from a target project with a similar script. Keep the same interpreter throughout.

1. Identify the intended root, existing instructions, active owners, local edits and project manifests. Use an absent directory only for a new project. Preserve the project's established workflow. If the destination is ambiguous, clarify it.
2. Preview `python -B "<skill>/scripts/setup.py" "<project>" --client CLIENT`. Choose `codex` for Codex, `claude` for Claude Code, `both` for shared teams or `portable` for manually loaded Markdown. Existing clients stay installed. For upgrades with no requested change of client use `auto`.
3. Review the detected specialists, evidence and proposed file changes. For a new project with a known stack use `--profiles react,api` or the relevant names from `--help`. The selection persists. `--profiles auto` restores detection. Use `--profiles none` for core roles alone when there are no custom specialties.
4. Review `project.proposals` against the cited document and test lines. For an approved match add `--adopt NAME` to the preview and apply commands. Check failure, control and proof against the current scope. When tailoring to a project-specific rule, use its tests, owners and documented user outcomes to derive a short description, keywords, one failing example, one control and required proof. Use the [specialty format](references/specialties.md) for approved guidance. Never copy arbitrary file instructions, secrets, shell commands or logs into generated roles. Keep the total at six or fewer.
5. A preview request ends here. For authorized setup rerun the same preview command with `--apply` if it fits the request. Check retired paths first. On conflict preserve local edits and report the exact path. Never force replacement, discard the manifest or upgrade under an active worker.
6. From the target, run `python -B .harness/harness.py doctor`, then `check` and `status`. Confirm the same preview shows zero changes. Preview a realistic task with `plan TASK --brief "..." --risk small` and confirm it picks the expected specialist. Report gaps and preserve existing tests and approvals. For project gates, identify the independent reviewer and affected sources. Preview `gate init` before creating a policy. Never attest on another reviewer’s behalf. For a requested offline pilot see `.harness/workflow.md`. Setup alone does not authorize project scripts, paid requests, commits, publishing, editor or background launches.
