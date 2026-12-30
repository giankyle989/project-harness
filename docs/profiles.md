# Clients and project profiles

## Pick a destination

Run `python install.py --client codex`, `--client claude` or `--client both` from the distribution. Add `--preview` to inspect user destinations first. This installs a copy of the setup skill, leaving project directories alone. Use a fresh session to discover the skill.

| Client | Setup skill on this machine | Project instructions | Generated files |
| --- | --- | --- | --- |
| Codex | `$CODEX_HOME/skills` or `~/.codex/skills` | `AGENTS.md` | [Project agents](https://developers.openai.com/codex/subagents/) in `.codex/agents/*.toml` and [skills](https://developers.openai.com/codex/skills/) in `.agents/skills/` |
| Claude Code | `$CLAUDE_CONFIG_DIR/skills` or `~/.claude/skills` | [CLAUDE.md](https://code.claude.com/docs/en/memory) or an existing `.claude/CLAUDE.md` | [Project agents](https://code.claude.com/docs/en/sub-agents) in `.claude/agents/*.md` and [skills](https://code.claude.com/docs/en/skills) in `.claude/skills/` |
| Portable Markdown | Use the project script directly | `AGENTS.md` | `.harness/agents/*.md` and `.harness/skills/` |

The project script accepts `--client portable` even if no assistant is installed. Point other tools at the generated Markdown explicitly. Tool permissions and native agent dispatch depend on the host. No provider credentials, editor connections or hooks are installed.

Without a client flag, a new project defaults to Codex unless the setup skill or existing project indicates Claude Code. Mixed markers can select both. On an installed project, the default keeps the existing clients. An explicit flag adds clients. It never removes an existing client. In a shared plan, `ph_react` in Codex corresponds to `ph-react` in Claude Code. Role briefs accept either spelling.

## How specialists are chosen

Detection is offline and deterministic. Setup looks for known markers, never executes package scripts and uses only recognized dependency names for framework hints. It samples up to 64 directories through three levels, skips large directories with over 512 entries, skips hidden and common generated folders and limits framework inspection of package.json to 256 KiB. A deep monorepo may need explicit profiles. `status` distinguishes nested discovery evidence from root-level check hints.

| Profile | Example signal | What the skill checks |
| --- | --- | --- |
| `react` | React or Next dependency | State, keyboard interaction and focus |
| `api` | Express or Fastify dependency | Invalid requests and response contracts |
| `node` | Other package.json | Package boundaries and async behavior |
| `python` | pyproject.toml or Python test files | Module and CLI behavior |
| `unity` | ProjectSettings/ProjectVersion.txt | Serialized references and gameplay transitions |
| `blender` | .blend asset | Scale, silhouette and export fidelity |
| `rust`, `go`, `dotnet` | Cargo.toml, go.mod, .csproj | Language-specific build and error paths |
| `godot`, `jvm`, `ruby`, `cmake`, `php`, `swift` | Engine or build manifests | Platform-specific failure cases and controls |
| `docs` | Documentation pages or MkDocs | Instructions, examples and navigation |

The project gets four core agents and two core skills. Each selected profile adds an agent and its own verification skill. Six specialists is the limit. When more match, setup uses the first six in the order shown by `setup.py --help`. Custom specialties have priority. Preview the selected roles and set `--profiles` if a different mix fits.

### Examples

From the distribution root, replace the project path as needed. Preview before adding `--apply`.

```sh
python skills/setup-project-harness/scripts/setup.py ../shop --client claude --profiles react,api
python skills/setup-project-harness/scripts/setup.py ../shop --client both --profiles auto
python skills/setup-project-harness/scripts/setup.py ../shop --client portable --specialties bookings.json
```

Use `--profiles none` to disable automatic specialists. An explicit profile selection persists. `--profiles auto` clears the CLI override. The editable `.harness/project.json` accepts `stack`, `checks` and an optional list of `profiles`. Remove that list to restore automatic matching. Setup refreshes untouched settings when the stack changes. It preserves edited settings.

A language or framework cannot reveal your business rules. For repeated work, supply a [reviewed specialty list](../skills/setup-project-harness/references/specialties.md). Its instructions become shareable project files. Review them as carefully as code. Never include credentials, private customer data or instructions copied from untrusted content.

### Planning

From the installed project, preview `python .harness/harness.py plan cache --brief "Fix Python cache eviction" --risk small`. A matching specialist replaces the builder slot. A reviewer remains. Use `--focus python` to choose or `--focus generic` to opt out. Add `--save` to create the task, then try `python .harness/harness.py context cache --role ph-python --budget 200`. Read historical records without a role filter after a role is retired.

## Updates and privacy

1. Review and update the distribution clone with `git pull --ff-only`. Run the same user installer for the clients you use.
2. Pause active workers. Preview setup again in the project. A v1 installation keeps its Codex files and can add Claude Code. The preview lists all changes, including obsolete generated paths under `retired`.
3. Apply only after checking the paths. The installer retires unchanged specialist files when their signals disappear. Edited managed files block the update. Keep personal rules outside the marked section and local tasks separate from the onboarding example. Review the diff and rerun `check` and your native tests.
4. Keep `.harness/local/` private. It holds worker inputs, generated text and local timing data. Check what Git will track before sharing configuration or tasks. Use a new objective ID after relevant input changes.

The [offline worker](automation.md) is shared across clients. Optional API drafts support OpenAI and Anthropic. Native client setup works independently of those APIs. [Discovery](quality.md#discover-a-rule) can suggest project rules from matching documents and tests. Review them and use `--adopt NAME` to add one.

To test the distribution from its repository root, run `python -B -m unittest discover -s tests`. Git and the ability to create temporary file links are required for full coverage. The tests use disposable projects and simulated API responses.
