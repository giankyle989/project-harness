## Project Harness

Keep existing project rules, ownership and approval boundaries. Use [ph-plan](.agents/skills/ph-plan/SKILL.md) to scope or resume tracked work. Start with `python .harness/harness.py status` and the relevant task in `.harness/tasks/`. Keep read-only plans in chat.

Follow the [workflow](.harness/workflow.md) when splitting work. Give each file one writer and delegate only when authorized. Use [ph-evidence](.agents/skills/ph-evidence/SKILL.md) to compare the integrated result with the request. Run the project's own checks alongside `python .harness/harness.py check`. Report what remains unverified.
