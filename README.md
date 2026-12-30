# Project Harness

**Give your AI coding assistant a project-specific team and a way to check its work.**

Project Harness looks at your project, creates specialist agents and skills, and gives you a short plan for each change. Use it to start a new project or improve an existing one without replacing your team’s instructions.

Works with **Codex** and **Claude Code**. Other assistants can use the same workflow as Markdown. Setup runs locally with Python 3.11+ and needs no API key.

## What does that look like?

Imagine your app has a React interface and a Python service. You ask to fix a dialog that loses keyboard focus.

1. Setup finds both stacks and creates a React specialist and a Python specialist.
2. The plan picks the React specialist and keeps a separate reviewer. The Python specialist stays out of this task.
3. The React skill gives you a concrete test. Interrupt an update, check where focus lands, then repeat a successful interaction using only the keyboard.
4. Record what passed and what still needs work. The next session can read that short handoff.

**An agent describes who should handle a task. A skill describes how to do it and what to verify.** The plan recommends people and checks. You control execution and approval.

## What you get

| Feature | How it helps |
| --- | --- |
| Project instructions | Keep existing rules and add a short section that points to the right workflow. |
| Four core roles and up to six specialists | Route work to a scout, builder, verifier or reviewer. Match the builder to the project without adding a team to every task. |
| Short task briefs | Resume work from the current assignment, decisions and evidence instead of rereading a long chat. |
| Local checks and review bundles | Catch edited setup files and stale results. Keep the evidence you need for review. |
| Optional worktrees and automation | Isolate changes, cap parallel jobs and avoid repeating completed work. |

## Get started

### Ask your assistant

Paste this once in Codex or Claude Code. Replace “both” with “Codex” or “Claude Code” if you only use one.

> Clone https://github.com/giankyle989/project-harness into a separate folder. Review the installer, install the setup skill for both assistants, then preview setup for my project. Preserve local instructions and show me the proposed specialists before applying.

In a new session inside your project, use one of these prompts.

**Codex**

```text
$setup-project-harness Set up this project and run the offline pilot.
```

**Claude Code**

```text
/setup-project-harness Set up this project and run the offline pilot.
```

For a **new project**, tell the assistant your intended stack. For example, “Start a React app with a Python backend. Set up roles for both.” You can generate the workflow before the app exists.

### Or use the terminal

```sh
git clone https://github.com/giankyle989/project-harness.git
cd project-harness
python install.py --client both
```

This installs the setup skill for your user. You can skip the global install and set up an individual project directly. Replace `../my-app` with your project folder.

```sh
python skills/setup-project-harness/scripts/setup.py ../my-app --client both
python skills/setup-project-harness/scripts/setup.py ../my-app --client both --apply
cd ../my-app
python .harness/harness.py check
python .harness/harness.py status
python .harness/harness.py plan focus-fix --brief "Keep keyboard focus in the React dialog"
```

The first setup command previews the changes. The second applies them. The plan prints to the terminal. Add `--save` to create a task record. Use `python3` or `py -3` if needed.

## Make it yours

- **Choose a client.** Use `--client codex`, `claude` or `both`. The project setup script also accepts `portable` for assistants that read Markdown.
- **Choose a stack.** Setup detects [16 built-in profiles](docs/profiles.md). Use `--profiles react,python` for a new folder or `--profiles auto` to return to discovery.
- **Teach it a business rule.** Supply a [short specialty definition](skills/setup-project-harness/references/specialties.md) to generate a project-specific agent and skill. For example, teach a booking reviewer how to check that the last seat cannot be sold twice.
- **Keep control.** Setup preserves rules outside its marked section and stops on modified managed files. Review the preview, especially retired roles. Setup never runs your project scripts, changes permissions, or starts paid work.

A harness check verifies the installation and task records. Your project’s tests and human review still decide whether a change is ready.

[Client setup, profiles and updates](docs/profiles.md) · [Planning and handoffs](skills/setup-project-harness/assets/template/.harness/workflow.md) · [Offline pilot and automation](docs/automation.md)
