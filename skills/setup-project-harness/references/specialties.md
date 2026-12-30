# Add a project rule

Use a custom specialty when a repeated decision has consequences a language profile cannot infer. Favor a concrete contract over a job title. Ask for the missing rule if the project provides no evidence.

Supply a trusted UTF-8 JSON list to `--specialties FILE`. It replaces the custom list, so include existing entries from `.harness/manifest.json` that should remain. The reviewed definitions are saved there for later upgrades. Keep private data out. The file itself can live outside the project.

```json
[
  {
    "name": "reservation",
    "goal": "Protect the one-seat-per-booking rule during checkout.",
    "keywords": ["reservation", "booking", "seat"],
    "failure": "Two customers choose the last seat. Only one booking succeeds.",
    "control": "Two customers book distinct seats and both succeed.",
    "proof": "Compare the confirmed bookings and availability count in an isolated fixture."
  }
]
```

Use a unique name of 2–32 lowercase letters or digits starting with a letter. Choose up to twelve short lowercase keywords. Use single-line plain prose, no executable directives. Custom roles count toward the six-specialist cap and take precedence over auto-detected profiles. Pass a file containing `[]` to retire all custom specialties.

For this example, preview `plan seat-race --brief "Fix the reservation race" --risk small`. Expect `ph_local_reservation` in Codex or `ph-local-reservation` in Claude Code and the `ph-local-reservation` skill. Verify both examples independently before reporting success.
