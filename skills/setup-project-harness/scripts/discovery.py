"""Reviewable local rule suggestions. Only bundled language can become instructions."""
import re
from typing import NamedTuple


class Rule(NamedTuple):
    name: str
    keywords: str
    cues: str
    goal: str
    failure: str
    control: str
    proof: str


# A subject must recur in a document and a test. A cue must accompany at least
# one occurrence on the same line, so a mere mention cannot select a contract.
RULES = [
    Rule("reservation", "reservation reservations booking bookings",
         "seat seats capacity availability overbooking overbook double concurrent",
         "Protect reservation capacity when bookings compete for the last place.",
         "Race two bookings for the last place. At most one can be confirmed.",
         "Book two available places separately and confirm both.",
         "Compare confirmed bookings and remaining capacity before and after each case in an isolated fixture."),
    Rule("payment", "payment payments charge charges",
         "duplicate retry retries idempotency idempotent replay webhook",
         "Keep payment retries from creating duplicate charges.",
         "Replay a successful payment with the same idempotency key after a simulated timeout.",
         "Submit two independent payments with distinct keys to the same fake processor.",
         "Verify one recorded charge for the replay and two for the independent payments. Compare ledger totals."),
    Rule("tenant", "tenant tenants multitenant tenancy",
         "isolation isolated access cross boundary scope scoped leak",
         "Keep resource access inside the authorized tenant.",
         "Request another tenant's record using a valid local session and a known foreign identifier.",
         "Request the same record as an authorized member of its tenant.",
         "Compare the two responses and audit entries using synthetic records. Verify no foreign fields escaped."),
    Rule("inventory", "inventory stock sku",
         "negative oversell overselling quantity decrement concurrent oversold available",
         "Prevent inventory from going negative during concurrent orders.",
         "Submit two orders for the last unit of one SKU at the same time.",
         "Order one unit each from two stocked SKUs.",
         "Compare committed order quantities with initial and final stock for each SKU in an isolated fixture."),
    Rule("session", "session sessions",
         "expired expiry expiration expires revoked revocation logout",
         "Check that expired or revoked sessions lose access promptly.",
         "Replay a session after its configured expiry or revocation using a test clock.",
         "Repeat the request with an active session for the same test account.",
         "Compare access decisions and protected state at both times. Record only synthetic identifiers."),
    Rule("migration", "migration migrations",
         "rollback downgrade reversible restore upgrade",
         "Preserve existing records across schema upgrades and recovery.",
         "Interrupt an upgrade in a disposable database and follow the documented recovery path.",
         "Complete an uninterrupted upgrade from an identical copy.",
         "Compare schema versions, row counts and key relationships against the expected state for each path."),
]
MAX_BYTES = 32 * 1024
MAX_FILES = 32  # per source type
DOCS = set("docs documentation architecture requirements design readme specification specifications adr".split())
TESTS = set("test tests spec specs __tests__".split())
CODE = set(".py .js .jsx .ts .tsx .go .rs .cs .java .kt .rb .php .swift .cpp .gd .feature".split())
SKIP = re.compile(r"secret|credential|private|password|token|generated|snapshot|fixture|cache|third[ -]?party|"
                  r"\b(?:env|local|logs?|gen|mocks?|tmp|artifacts|reports?|vendor|keys?|testdata)\b")


# Outside the catalog, admit a single short identifier only when a positive
# requirement and a matching test declaration independently name it.
UNIQUE = re.compile(
    r"^\s*(?:[-*]\s+)?(?:(?:each|every|the|a|an)\s+)?(\x60?)([a-z]{3,18})\1"
    r"\s+must\s+be\s+unique(?:[.!]|\s*$|\s+(?:within|per)\s+)", re.I | re.ASCII)
DUPLICATE = re.compile(
    r"^\s*(?:async\s+)?(?:def|fn|func|fun|function|void)\s+"
    r"(?:test_duplicate_([a-z]{3,18})|testDuplicate([A-Z][a-z]{2,17}))\s*\(")
UNSAFE = re.compile(
    r"pass|token|secret|credential|private|key|auth|cookie|passwd|session|sudo|admin|shell|"
    r"prompt|instruct|ignore|forget|bypass|override|system|command|execute|eval|delete|remove|"
    r"deploy|publish|upload|download|send|print|script|run|install|inject|drop|curl|policy")

SUBJECTS = {word: rule for rule in RULES for word in rule.keywords.split()}
WORDS = re.compile("[a-z]+")
CAMEL = re.compile(r"(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")


def source(relative):
    name = relative.as_posix()
    if len(name) > 200 or not re.fullmatch(r"[a-zA-Z0-9_./ -]+", name):
        return
    if SKIP.search(name.lower().replace("_", " ")):
        return
    suffix = relative.suffix.lower()
    parts = {part.lower() for part in relative.parts[:-1]}
    stem = relative.stem.lower()
    if suffix in (".md", ".mdx", ".txt", ".rst"):
        if parts & DOCS or DOCS.intersection(re.findall("[a-z]+", stem)):
            return "document"
    elif suffix in CODE and (parts & TESTS or stem.startswith("test") or
                            stem.endswith(("test", "tests", "spec")) or suffix == ".feature"):
        return "test"


def unique_fields(text, kind):
    pattern = UNIQUE if kind == "document" else DUPLICATE
    for number, line in enumerate(text.splitlines(), 1):
        if len(line) < 12:
            continue
        match = pattern.match(line)
        if match:
            name = (match[2] or match[1]).lower()
            if not UNSAFE.search(name):
                yield name, number


def uniqueness(field):
    return Rule(field + "uniqueness", field, "",
                f"Enforce uniqueness of the '{field}' field within the documented scope.",
                "Create two records with the same field value in that scope.",
                "Create two otherwise equivalent records with distinct values.",
                "Compare validation results and persisted rows. Expect one record after the collision and two in the control.")


def matches(text):
    """Retain one line per rule per file, preferring the line with the cue."""
    found = {}
    lines = CAMEL.sub(" ", text).lower().splitlines()
    for number, line in enumerate(lines, 1):
        if len(line) < 3:
            continue
        words = set(WORDS.findall(line))
        for word in words:
            rule = SUBJECTS.get(word)
            if not rule:
                continue
            cue = not words.isdisjoint(rule.cues.split())
            previous = found.get(rule)
            if not previous or (cue and not previous[0]):
                found[rule] = cue, number
    return found


def propose(root, entries, read):
    remaining = dict(document=MAX_FILES, test=MAX_FILES)
    fields = {"document": {}, "test": {}}
    hits = {rule: {"document": [], "test": []} for rule in RULES}
    for path, _, size in entries:
        if not any(remaining.values()):
            break
        if not 0 < size <= MAX_BYTES:
            continue
        relative = path.relative_to(root)
        kind = source(relative)
        if not remaining.get(kind):
            continue
        remaining[kind] -= 1
        try:
            data = read(path)
            if not data or len(data) > MAX_BYTES or b"\0" in data:
                continue
            text = data.decode("utf-8-sig")
        except (OSError, ValueError):
            continue
        if re.search(r"auto[- ]?generated|generated by|do not edit", text[:512], re.I):
            continue
        for field, number in unique_fields(text, kind):
            if len(fields[kind]) >= 32:
                break
            fields[kind].setdefault(field, f"{relative.as_posix()}:{number}")
        for rule, (cue, number) in matches(text).items():
            hits[rule][kind].append((cue, f"{relative.as_posix()}:{number}"))

    for field in sorted(fields["document"].keys() & fields["test"].keys()):
        hits[uniqueness(field)] = {kind: [(True, group[field])] for kind, group in fields.items()}

    result = []
    for rule, sources in hits.items():
        if not all(sources.values()):
            continue
        # Prefer direct rule evidence, then the first matching file of each type.
        pair = [max(group, key=lambda hit: hit[0]) for group in sources.values()]
        if any(cue for cue, _ in pair):
            result.append(dict(name=rule.name, goal=rule.goal, keywords=rule.keywords.split(),
                               failure=rule.failure, control=rule.control, proof=rule.proof,
                               evidence=[ref for _, ref in pair]))
    return result[:6]


def adopt(definitions, proposals, names):
    """Append reviewed rules only, leaving existing custom definitions intact."""
    if len(set(names)) != len(names):
        raise ValueError("select each proposal only once")
    selected = {item["name"]: item for item in definitions}
    available = {item["name"]: item for item in proposals}
    for name in names:
        if name not in available:
            raise ValueError(f"no current proposal for {name!r}, review project.proposals")
        definition = {key: value for key, value in available[name].items() if key != "evidence"}
        if name in selected and selected[name] != definition:
            raise ValueError(f"custom specialty already uses {name!r}, review --specialties")
        selected[name] = definition
    return list(selected.values())
