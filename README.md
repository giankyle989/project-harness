# Project Harness

**Give your AI coding assistant project-specific agents, short task briefs and a way to verify its work.**

Use Project Harness to start a new project or improve an existing one. It works with **Codex** and **Claude Code** and can generate Markdown for other assistants. Setup and the offline worker need Python 3.11+ and no API key.

## What does it do?

Imagine you run a booking app. Two customers sometimes get the last seat.

1. Setup finds your React interface and Python service. It also finds a reservation rule in your architecture notes and tests. It shows you both references.
2. You approve the proposed reservation specialist. The next plan for a booking race gives that specialist the work and keeps a separate reviewer.
3. The plan suggests two checks. Race two bookings for one seat, then confirm that two bookings for available seats still work.
4. With review gates enabled, changing the reviewed code invalidates the old approval. The next session can see what needs checking again.

An **agent** describes who should handle the work. A **skill** describes how to do it and what evidence to collect. Plans recommend assignments. Your assistant and team control execution, permissions and approval.

## What you get

| Feature | Benefit |
| --- | --- |
| Project instructions and specialist skills | Keep existing rules. Choose from 16 technology profiles and review suggestions grounded in project files. |
| Short task briefs | Give each person the relevant assignment, acceptance criteria and handoff. Keep long logs out of chat. |
| Optional review gates | Require evidence in order and catch changes to the task, policy, source or proof before handoff. |
| Local dashboard | Compare time, rework, context size, tokens and spend across projects. Missing measurements stay visible. |
| Worktrees and an offline worker | Isolate edits, run independent jobs together and reuse verified results. |
| Optional API drafts | Choose OpenAI or Anthropic per job and limit calls, input bytes and output tokens. |

## Get started

### Ask your assistant

Paste this in Codex or Claude Code. Replace “both” with your preferred assistant if you only use one.

> Clone https://github.com/giankyle989/project-harness into a separate folder. Review the installer and install the setup skill for both assistants. Preview setup for my project. Preserve existing instructions and show me the proposed specialists and their evidence before applying.

In a fresh session in your project, use the prompt for your assistant.

**Codex**

```text
$setup-project-harness Set up this project and run the offline pilot.
```

**Claude Code**

```text
/setup-project-harness Set up this project and run the offline pilot.
```

For an empty project, describe the stack you intend to use. For example, “Start a React app with a Python backend. Set up roles for both.”

### Or use the terminal

```sh
git clone https://github.com/giankyle989/project-harness.git
cd project-harness
python install.py --client both
```

The user-level install is optional. To set up one project directly, replace `../my-app` with its folder. The first command previews files and suggestions. Add `--apply` after reviewing them.

```sh
python skills/setup-project-harness/scripts/setup.py ../my-app --client both
python skills/setup-project-harness/scripts/setup.py ../my-app --client both --apply
cd ../my-app
python .harness/harness.py check
python .harness/harness.py status
python .harness/harness.py plan focus-fix --brief "Keep keyboard focus in the React dialog"
```

Add `--save` to create a task record. Use `python3` or `py -3` if needed. Setup stops on conflicting edits. It never runs project scripts, installs hooks or starts paid work.

## Tailor it to your project

- [Choose clients and specialists](docs/profiles.md). Use `--client codex`, `claude`, `both` or project-only `portable`. Use `--profiles react,python` for a new folder. Setup adds four core roles and up to six specialists.
- [Review a project rule](docs/quality.md#discover-a-rule). Add `--adopt reservation` when setup suggests it, or supply a [custom specialty](skills/setup-project-harness/references/specialties.md).
- [Set up review gates](docs/quality.md#require-evidence-before-handoff). Plain `check` verifies the harness and task structure. Use `check --task TASK` to require current review evidence. Run your real tests separately.
- [Measure work](docs/quality.md#compare-time-rework-and-cost) with `dashboard`. Start with the [offline pilot](skills/setup-project-harness/assets/template/.harness/workflow.md#try-an-offline-run) before considering [provider settings and budgets](docs/automation.md).

**Upgrading?** [Update the setup skill and preview each project](docs/profiles.md#updates-and-privacy). Existing projects keep their installed version until you apply an update.
