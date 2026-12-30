"""Record numeric adapter measurements separately from acceptance and model text."""
from collections import Counter
import math


CATEGORIES = ("input", "output", "cache_read", "cache_write")


def model_key(job):
    return job.get("provider", "openai") + "/" + job["model"]


def validate_rates(objective):
    rates = objective.get("rates", {})
    models = {model_key(job) for job in objective["jobs"] if job["kind"] == "draft"}
    if not isinstance(rates, dict) or rates.keys() - models:
        raise ValueError("rates must identify a draft provider/model in this objective")
    for entry in rates.values():
        if (not isinstance(entry, dict) or not {"input", "output"} <= entry.keys() <= set(CATEGORIES)
                or any(type(n) not in (int, float) or not 0 <= n <= 1_000_000 for n in entry.values())):
            raise ValueError("expected finite USD rates per million tokens for input, output and optional cache")


def _count(value):
    return value if type(value) is int and 0 <= value <= 10**12 else None


def observe(objective, job, text):
    """Only allow bounded counters and approved model IDs into analytics."""
    if job["kind"] == "context" and isinstance(text, str):
        return {"brief_bytes": len(text.encode()), "truncated": text.rstrip().endswith("[truncated]")}
    usage = getattr(text, "usage", None)
    if job["kind"] != "draft" or not isinstance(usage, dict):
        return None
    name = model_key(job)
    rates = objective.get("rates", {}).get(name, {})
    counts = {k: _count(usage.get(k + "_tokens")) for k in CATEGORIES}
    total = _count(usage.get("total_tokens"))
    estimate = None
    if None not in counts.values():
        if total is not None and total != sum(counts.values()):
            return None
        total = sum(counts.values())
        if rates and all(n == 0 or k in rates for k, n in counts.items()):
            estimate = math.fsum(n * rates.get(k, 0) for k, n in counts.items()) / 1_000_000
    return {"model": name, "tokens": total, "breakdown": counts,
            "context_bytes": _count(usage.get("context_bytes")), "estimated_usd": estimate}


def summarize(reserved, readings):
    """Do not treat unobserved calls or missing pricing as free."""
    models = Counter()
    brief_bytes = truncated = replies = 0
    totals = dict(context_bytes=0, tokens=0, estimated_usd=0)
    for reading in readings:
        if "brief_bytes" in reading:
            brief_bytes += reading["brief_bytes"]
            truncated += int(reading["truncated"])
            continue
        replies += 1
        models[reading["model"]] += 1
        for field, value in totals.items():
            amount = reading[field]
            totals[field] = None if value is None or amount is None else value + amount
    complete = replies == reserved
    return dict(agent_calls=replies if complete else None, observed_replies=replies,
                replies_by_model=dict(models), brief_bytes=brief_bytes, truncated_briefs=truncated,
                usd=None if reserved else 0, **{k: v if complete else None for k, v in totals.items()})
