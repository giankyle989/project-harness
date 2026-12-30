## Project Harness

Keep existing rules, approvals, owners and task records. Use [ph-plan](.agents/skills/ph-plan/SKILL.md) to plan or resume work. Run `python .harness/harness.py status` to see installed specialists. Use a short task brief and only the relevant skill. Keep read-only plans in chat.

Follow the [workflow](.harness/workflow.md) when splitting work. Delegate only when authorized, with one writer per file. Use [ph-evidence](.agents/skills/ph-evidence/SKILL.md) for the integrated result. Check the harness with `python .harness/harness.py check`, run appropriate project tests separately and report gaps. When a review policy exists, require `check --task TASK` before declaring a tracked change complete.
