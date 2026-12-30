# Project Harness

Give a new folder or an existing repository a lightweight workflow for Codex. One setup skill installs project instructions, task records, four specialist roles and an offline worker. Each project keeps its own copy. Python 3.11+ is the only runtime dependency. Git is optional for plain folders.

## Use it in Codex

Ask Codex once, on each machine, to install the skill.

> Clone https://github.com/giankyle989/project-harness into a separate folder, review the installer, and run install.py with Python 3.11 or newer to install the setup-project-harness skill for my user.

Or run these commands yourself.

```sh
git clone https://github.com/giankyle989/project-harness.git
cd project-harness
python install.py
```

The installer copies [the skill](skills/setup-project-harness/SKILL.md) into `$CODEX_HOME/skills` or `~/.codex/skills`. Use `python install.py --preview` to inspect the destination first. Start a fresh Codex chat in your project. If needed, restart Codex to refresh skill discovery.

| Goal | What to ask |
| --- | --- |
| Start a project | `$setup-project-harness Set up a new folder called garden-planner here. Preview a first task for importing a CSV.` |
| Improve an existing project | `$setup-project-harness Set up this repo. Preserve existing instructions and local work. Check the installation and run the offline pilot.` |
| Audit before adopting | `$setup-project-harness Preview the setup for this project without writing files.` |
| Refresh an installation | `$setup-project-harness Upgrade this project from the installed skill. Preserve my custom settings.` |

To refresh the skill itself, review the new version in this clone, update with `git pull --ff-only` and run `python install.py` again. Projects stay on their installed version until you choose to upgrade them.

## Try it without a global install

From this repository, preview and then apply to a separate folder. Substitute your Python 3.11+ command for `python` throughout.

```sh
python skills/setup-project-harness/scripts/setup.py ../my-project
python skills/setup-project-harness/scripts/setup.py ../my-project --apply
cd ../my-project
python .harness/harness.py check
python .harness/harness.py plan csv-import --brief "Import rows and flag invalid dates" --risk isolated
```

The plan prints to the terminal. Add `--save` to create a task record once. Fill in the success criteria, failure case and unchanged control. A targeted brief such as `python .harness/harness.py context csv-import --budget 200` helps the next session resume with less context.

## What changes in a project

| Location | Purpose |
| --- | --- |
| `AGENTS.md` | A short marked section. Existing instructions stay in place. |
| `.agents/skills/` | Two local skills for planning and evidence review. |
| `.codex/agents/ph_*.toml` | Scout, builder, verifier and reviewer roles. Use only the roles justified by the risk. |
| `.harness/` | CLI, worker, task records, example, workflow guide and installation manifest. |
| `.harness/project.json` | Editable stack hints and suggested check commands. The installer never runs them. |
| `.harness/local/` | Ignored task timings, private worker state and review bundles. Keep these local. |

A second setup with unchanged inputs makes zero changes. Setup checks the destination before writing, preserves local settings and stops on conflicts. Keep personal rules outside the marked block. Put new tasks under `.harness/tasks/` and leave the onboarding example intact. On an interrupted installation inspect the preview and local diff before continuing. The installer never resets the project, changes Git history, installs hooks or starts a service.

The default profile works in a new folder. Re-run setup after adding a stack manifest. Detection uses root markers for common stacks including Python, Node.js, Rust, Go, .NET and Unity. Review the suggested commands against the actual project, especially in monorepos. A harness check validates the installation and task structure. Run native tests separately.

## Run the offline pilot

From your installed project, review `.harness/pilot.json` and run the following.

```sh
python .harness/harness.py autonomy start .harness/pilot.json
python .harness/harness.py autonomy worker pilot --concurrency 2
python .harness/harness.py autonomy analyze pilot
```

Expect three jobs, zero model calls and a local review bundle. Reusing the same ID and inputs preserves completed jobs. A revision or relevant input change invalidates receipts. Use a new ID in a copy of the objective after reviewing changes.

See [the project workflow](skills/setup-project-harness/assets/template/.harness/workflow.md) and [worker controls](docs/automation.md) for task isolation, review, recovery and budgets.

## Verify the distribution

```sh
python -B -m unittest discover -s tests
```

The suite uses disposable projects, Git worktrees and simulated API responses. It does not need API credentials. Test only in trusted environments where temporary file links and subprocesses are allowed.
