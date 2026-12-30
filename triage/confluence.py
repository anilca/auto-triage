"""Find relevant documentation inside explicitly configured Confluence spaces."""

import re
from urllib.parse import parse_qs, urlsplit

from . import atlassian, questions

PAGE_ID = re.compile(r"[1-9][0-9]{0,18}")
SPACE = re.compile(r"[A-Za-z0-9_]{1,64}")


def scope(cfg):
    spaces = cfg.get("confluence_spaces", [])
    base = cfg.get("confluence_base_url", "").rstrip("/")
    if (
        not isinstance(spaces, list)
        or not spaces
        or not all(SPACE.fullmatch(s) for s in spaces)
    ):
        raise ValueError("Configure Confluence spaces")
    if not re.fullmatch(r"https://[A-Za-z0-9.-]+(?:/wiki)?", base):
        raise ValueError("Invalid Confluence base URL")
    return base, spaces


def page_url(cfg, line):
    match = re.match(r"Confluence · ([A-Za-z0-9_]{1,64})/([1-9][0-9]{0,18}) · ", line)
    if not match or not cfg.get("confluence_mcp"):
        return None
    try:
        base, spaces = scope(cfg)
    except ValueError:
        return None
    if match[1] in spaces:
        return f"{base}/spaces/{match[1]}/pages/{match[2]}"


def linked_ids(base, spaces, text):
    ids = []
    for link in re.findall(re.escape(base) + r"/[^\s)\]]+", text):
        url = urlsplit(link[len(base) :])
        match = re.match(r"/spaces/([A-Za-z0-9_]+)/pages/(\d+)\b", url.path)
        if match and match[1] in spaces:
            ids.append(match[2])
        elif url.path == "/pages/viewpage.action":
            ids.extend(parse_qs(url.query).get("pageId", [])[:1])
    return list(dict.fromkeys(i for i in ids if PAGE_ID.fullmatch(i)))[:3]


def search_terms(item, terms):
    text = item["body"] + " " + item.get("context", "")
    candidates = re.findall(r"\b[A-Z]{2,12} [A-Z][a-z]{2,30}\b", text)
    candidates.extend(terms)
    candidates.extend(re.findall(r"\b[A-Z][A-Z0-9_]{1,39}-\d+\b", text))
    result = []
    for term in candidates:
        if not re.fullmatch(
            r"[a-zA-Z][a-zA-Z0-9 -]{2,55}", term
        ) or questions.REFERENCE.search(term):
            continue
        if term.casefold() not in text.casefold() or term.lower() in (
            "the",
            "and",
            "not",
            "api",
            "how",
            "what",
            "url",
        ):
            continue
        if term.casefold() not in {t.casefold() for t in result}:
            result.append(term)
    return result[:5]


def excerpt(value, terms, clean):
    value = re.sub(
        r"@\[.*?\]\(accountid:[^)]+\)|https?://\S+|\[~[^\]]+\]", "[link]", value
    )
    value = questions.REFERENCE.sub("[reference]", clean(" ".join(value.split())))
    positions = [value.casefold().find(t.casefold()) for t in terms]
    start = max(0, next((p for p in positions if p >= 0), 0) - 160)
    return ("…" if start else "") + value[start : start + 750]


def lookup(server, spaces, ids, terms, clean):
    scope_clause = (
        "type = page AND space in (" + ",".join(f'"{s}"' for s in spaces) + ") AND "
    )
    with atlassian.session(server, "confluence") as process:
        pages = {}
        errors = []

        def search(number, clause, allowed=None):
            try:
                rows = atlassian.read(
                    process,
                    "confluence",
                    number,
                    "confluence_search",
                    query=scope_clause + clause,
                    limit=12,
                )
                for row in rows:
                    key = str(row["id"])
                    if (
                        PAGE_ID.fullmatch(key)
                        and row["space"]["key"] in spaces
                        and row["type"] == "page"
                        and (allowed is None or key in allowed)
                    ):
                        pages[key] = row
            except Exception as exc:
                errors.append(
                    f"Confluence · Search unavailable ({type(exc).__name__})."
                )

        if ids:
            search(3, "id in (" + ",".join(ids) + ")", ids)
        if terms and not pages:
            search(
                4,
                "("
                + " OR ".join(f'text ~ "{t}"' for t in terms)
                + ") ORDER BY lastmodified DESC",
            )

        def rank(key):
            title = pages[key]["title"].casefold()
            return (
                key in ids,
                sum(len(t) for t in terms if t.casefold() in title),
                pages[key].get("updated", ""),
            )

        lines = []
        for n, key in enumerate(sorted(pages, key=rank, reverse=True)[:3], 5):
            try:
                data = atlassian.read(
                    process,
                    "confluence",
                    n,
                    "confluence_get_page",
                    page_id=key,
                    include_metadata=True,
                    convert_to_markdown=True,
                )["metadata"]
                space = data["space"]["key"]
                if (
                    str(data["id"]) != key
                    or space not in spaces
                    or data["type"] != "page"
                ):
                    raise ValueError("Unexpected page")
                value = data["content"]["value"]
                normalized = " ".join((data["title"] + " " + value).casefold().split())
                if key not in ids and not any(
                    t.casefold() in normalized for t in terms
                ):
                    continue
                content = excerpt(value, terms, clean)
                title = excerpt(data["title"], [], clean)[:150]
                updated = clean(str(data.get("updated", "unknown")))[:48]
                if content:
                    lines.append(
                        f"Confluence · {space}/{key} · {title} · Updated {updated} · {content}"
                    )
            except Exception as exc:
                errors.append(
                    f"Confluence · Page {key} unavailable ({type(exc).__name__})."
                )
        return lines + errors or [
            "Confluence · No matching pages in the configured spaces."
        ]


def evidence(cfg, item, terms, links, clean):
    if not cfg.get("confluence_mcp"):
        return []
    try:
        base, spaces = scope(cfg)
        ids = linked_ids(
            base, spaces, " ".join([item["body"], item.get("context", ""), *links])
        )
        keywords = search_terms(item, terms)
        if not ids and not keywords:
            return ["Confluence · No specific search terms or supported page links."]
        return lookup(cfg["confluence_mcp"], spaces, ids, keywords, clean)
    except Exception as exc:
        return [f"Confluence · Search unavailable ({type(exc).__name__})."]
