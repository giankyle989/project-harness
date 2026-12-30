"""Translate one set of role and skill contracts into client-native files."""
import json
import re
import tomllib

CLIENTS = ("codex", "claude", "portable")
SKILLS = {"codex": ".agents/skills", "claude": ".claude/skills", "portable": ".harness/skills"}
AGENTS = {"codex": ".codex/agents", "claude": ".claude/agents", "portable": ".harness/agents"}


def choose(root, old, request, home):
    installed = old.get("clients", ["codex"] if old else [])
    if not isinstance(installed, list) or any(name not in CLIENTS for name in installed):
        raise ValueError("invalid installed client list")
    selected = set(installed)
    if request == "both":
        selected.update(("codex", "claude"))
    elif request != "auto":
        selected.add(request)
    elif not installed:
        if home == "claude" or (root / "CLAUDE.md").is_file() or (root / ".claude").is_dir():
            selected.add("claude")
        if not selected or (root / ".codex").is_dir() or (root / "AGENTS.md").is_file():
            selected.add("codex")
    return [c for c in CLIENTS if c in selected]


def native(name, client):
    return name.replace("_", "-") if client == "claude" else name


def paths(client, name):
    filename = native(name, client) + (".toml" if client == "codex" else ".md")
    return (f"{AGENTS[client]}/{filename}",
            f"{SKILLS[client]}/{name.replace('_', '-')}/SKILL.md")


def adapt(text, client):
    text = text.replace(".agents/skills/", SKILLS[client] + "/")
    if client == "claude":
        return re.sub(r"\bph_[a-z0-9_]+\b", lambda m: native(m[0], client), text)
    return text


def markdown(name, description, body, tools=""):
    return (f"---\nname: {name}\ndescription: {json.dumps(description, ensure_ascii=False)}\n"
            f"{tools}---\n\n{body.strip()}\n").encode()


def role(client, name, description, instructions, readonly=False):
    if client == "codex":
        fields = dict(name=name, description=description, developer_instructions=instructions)
        return "".join(f"{key} = {json.dumps(value, ensure_ascii=False)}\n"
                       for key, value in fields.items()).encode()
    tools = "tools: Read, Glob, Grep\n" if readonly and client == "claude" else ""
    return markdown(native(name, client), description, adapt(instructions, client), tools)


def render(template, clients, specialists):
    shared = {p: data for p, data in template.items() if p.startswith(".harness/")}
    primary = clients[0]
    guide = ".harness/workflow.md"
    shared[guide] = adapt(shared[guide].decode(), primary).encode()
    for client in clients:
        for path, data in template.items():
            if path.startswith(".codex/agents/"):
                agent = tomllib.loads(data.decode())
                dest, _ = paths(client, agent["name"])
                shared[dest] = data if client == "codex" else role(
                    client, agent["name"], agent["description"], agent["developer_instructions"],
                    agent.get("sandbox_mode") == "read-only")
            elif path.startswith(".agents/skills/"):
                shared[adapt(path, client)] = adapt(data.decode(), client).encode()
        for item in specialists:
            name = item["id"]
            agent, skill = paths(client, name)
            if agent in shared or skill in shared:
                raise ValueError(f"duplicate specialist {name}")
            label = name.replace("_", "-")
            instructions = f"Use the {label} skill for the assigned scope.\n\n{item['instructions']}"
            shared[agent] = role(client, name, item["description"], instructions)
            shared[skill] = markdown(label, item["description"], adapt(item["skill"], client))
    return shared


def blocks(root, previous, clients, text):
    """Respect existing Claude instructions and avoid masking preexisting AGENTS.md rules."""
    result = {}
    if "codex" in clients or "portable" in clients:
        client = "codex" if "codex" in clients else "portable"
        result["AGENTS.md"] = adapt(text, client)
    if "claude" in clients:
        nested = ".claude/CLAUDE.md"
        path = "CLAUDE.md"
        if nested in previous or (path not in previous and not (root / path).exists()
                                  and (root / nested).is_file()):
            path = nested
        body = adapt(text, "claude")
        if path == nested:
            body = body.replace("](.claude/", "](../.claude/").replace("](.harness/", "](../.harness/")
        result[path] = body + "\n\nIf AGENTS.md exists, retain its project rules. Use the Claude Code roles and skills in .claude/."
    return result

def custom_roles(definitions):
    """Render only deliberately supplied, short project guidance."""
    if not isinstance(definitions, list) or len(definitions) > 6:
        raise ValueError("expected a JSON list of up to six specialties")
    roles = {}
    for entry in definitions:
        fields = {"name", "goal", "keywords", "failure", "control", "proof"}
        if not isinstance(entry, dict) or set(entry) != fields:
            raise ValueError("each specialty needs " + ", ".join(sorted(fields)))
        for key in fields - {"keywords"}:
            value = entry[key]
            if not isinstance(value, str) or not value.strip() or not value.isprintable() or len(value) > 256:
                raise ValueError(f"invalid specialty {key}")
            if any(symbol in value for symbol in ("|", "<", ">", "@", "!"+chr(96), "$"+"{")):
                raise ValueError("use plain prose in specialties")
        name, words = entry["name"], entry["keywords"]
        if not re.fullmatch("[a-z][a-z0-9]{1,31}", name) or name in roles:
            raise ValueError("use distinct lowercase alphanumeric specialty names")
        if (not isinstance(words, list) or not 1 <= len(words) <= 12 or any(
                not isinstance(w, str) or not re.fullmatch(r"[a-z0-9][a-z0-9 .-]{0,40}", w) for w in words)):
            raise ValueError("provide up to twelve short lowercase keywords")
        title = name.capitalize()
        body = (f"1. {entry['goal']} Confirm the scope and existing owner.\n"
                f"2. Failure case — {entry['failure']}\n"
                f"3. Control — {entry['control']}\n"
                f"4. Evidence — {entry['proof']} Record gaps and stop on conflicting ownership.")
        roles[name] = dict(id="ph_local_" + name, title=title, description=entry["goal"],
                           evidence=["project specialty"], keywords=words, instructions=body,
                           skill=f"# {title}\n\n{body}")
    return list(roles.values())
