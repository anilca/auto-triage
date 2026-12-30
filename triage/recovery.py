"""Pair a monitor recovery with the preceding open alert in the same channel."""

import re
from datetime import datetime


def is_recovered(item):
    """Recognize a recovery even when the card lacks pairing metadata."""
    title = item.get("body", "").partition("\n")[0]
    return item.get("kind") == "alert" and bool(
        re.search(r"\[Recovered\]|^\s*Recovered\s*:", title, re.IGNORECASE)
    )


def monitor(item):
    if item.get("kind") != "alert" or not item.get("sender"):
        return None
    body = item["body"]
    title = body.partition("\n")[0]
    state = re.search(r"\[(Triggered|Warn|Recovered)\]", title)
    query = re.search(r"(?m)^Monitor query:\s*([^\n]+)", body)
    channel, sep, _ = item["source"].partition("/messages/")
    if not (state and query and sep):
        return None
    return (
        channel,
        item["sender"],
        title[: state.start()] + title[state.end() :],
        query[1].strip(),
    ), state[1]


def previous(item, candidates):
    key = monitor(item)
    if not key or key[1] != "Recovered":
        return None
    end = datetime.fromisoformat(item["created"])
    nearest = None
    for candidate in candidates:
        other = monitor(candidate)
        if not other or other[0] != key[0]:
            continue
        stamp = datetime.fromisoformat(candidate["created"])
        if stamp < end and (nearest is None or stamp > nearest[0]):
            nearest = stamp, other[1], candidate
    if nearest and nearest[1] != "Recovered":
        return nearest[2]


def comparison(item, prior):
    lines = [
        f"Recovery · Alert #{prior['id']} at {prior['created']} · same channel, sender, monitor title and query."
    ]
    for name, event in (("Trigger", prior), ("Recovery", item)):
        value = re.search(r"(?m)^Metric value: (-?\d+(?:\.\d+)?)\s*$", event["body"])
        if value:
            lines.append(f"{name} · reported metric value {value[1]}")
    for line in prior["logs"]:
        if line.startswith(
            ("Azure ·", "Datadog ·", "APM ·", "Kubernetes ·", "Gateway ·")
        ):
            lines.append(f"Earlier evidence (#{prior['id']}) · {line}")
    return lines
