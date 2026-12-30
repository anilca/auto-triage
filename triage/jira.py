"""Read project-scoped issues and comments through the Jira profile."""

import re

from . import atlassian


def lookup(server, jql):
    with atlassian.session(server, "jira") as process:
        exact = re.fullmatch(
            r"project = [A-Z0-9_]+ AND key in \(([A-Z0-9_,\-]+)\)", jql
        )
        if exact:
            keys = exact[1].split(",")
        else:
            results = atlassian.read(
                process,
                "jira",
                4,
                "jira_search",
                jql=jql,
                fields="summary,status",
                limit=5,
            )
            keys = [match["key"] for match in results["issues"][:3]]
        issues = []
        for n, key in enumerate(keys, 5):
            issue = atlassian.read(
                process,
                "jira",
                n,
                "jira_get_issue",
                issue_key=key,
                fields="summary,status,description,updated,resolution",
                include="comments",
                comment_limit=5,
                update_history=False,
            )
            issues.append(issue)
        return issues


def query(project, body, terms):
    if not re.fullmatch(r"[A-Z][A-Z0-9_]{1,39}", project):
        raise ValueError("Invalid Jira project")
    keys = list(dict.fromkeys(re.findall(rf"\b{project}-[0-9]+\b", body)))[:3]
    if keys:
        return f"project = {project} AND key in ({','.join(keys)})"
    # Preserve feature names as phrases. Never accept JQL from a model or a message.
    phrases = re.findall(r"\b[A-Z]{2,12} [A-Z][a-z]{2,30}\b", body)
    for term in terms:
        if (
            re.fullmatch(r"[A-Za-z][A-Za-z0-9 ]{2,55}", term)
            and term.lower() in body.lower()
            and term.lower() not in ("and", "or", "not")
        ):
            phrases.append(term)
    if not phrases:
        return None
    phrases = [p for p in phrases if " " in p] or phrases
    clauses = [f'summary ~ "{term}"' for term in list(dict.fromkeys(phrases))[:3]]
    return (
        f"project = {project} AND (" + " OR ".join(clauses) + ") ORDER BY updated DESC"
    )


def evidence(cfg, body, terms, clean, *, page_links=None):
    server = cfg.get("jira_mcp")
    if not server:
        return []
    try:
        jql = query(cfg["jira_project"], body, terms)
        if not jql:
            return ["Jira · No specific search terms available."]
        issues = lookup(server, jql)
        lines = []
        for issue in issues:
            key = issue["key"]
            if not re.fullmatch(cfg["jira_project"] + r"-\d+", key):
                continue

            if page_links is not None:
                for value in [
                    issue.get("description"),
                    *[c.get("body") for c in issue.get("comments", [])],
                ]:
                    page_links.extend(
                        re.findall(r"https://[^\s)\]]+", value or "")[:10]
                    )

            def excerpt(value, limit):
                value = re.sub(r"@\[.*?\]\(accountid:[^)]+\)", "[user]", value or "")
                value = re.sub(r"https?://\S+", "[link]", value)
                return clean(" ".join(value.split()))[:limit]

            lines.append(
                f"Jira · {key} · {issue['status']['name']} · {issue.get('updated', '')} · "
                + excerpt(issue["summary"], 160)
                + " · "
                + excerpt(issue.get("description"), 400)
            )
            for comment in issue.get("comments", [])[-3:]:
                lines.append(
                    f"Jira · {key} · Comment {comment.get('created', '')} · "
                    + excerpt(comment["body"], 550)
                )
        return lines or ["Jira · No matching tickets found in the selected results."]
    except Exception as exc:
        return [f"Jira · Search unavailable ({type(exc).__name__})."]


def linked_keys(cfg, item):
    if not cfg.get("jira_project"):
        return []
    project = cfg["jira_project"]
    allowed = {project, *cfg.get("jira_linked_projects", [])}
    body = item["body"]
    text = body + "\n" + item.get("context", "")
    return list(
        dict.fromkeys(
            key
            for key in re.findall(r"\b[A-Z][A-Z0-9_]{1,39}-[0-9]+\b", text)
            if key.split("-")[0] in allowed
        )
    )[:3]


def question_evidence(cfg, item, terms, clean, *, page_links=None):
    if not cfg.get("jira_mcp"):
        return []
    keys = linked_keys(cfg, item)
    text = item["body"] + "\n" + item.get("context", "")
    lines = []
    for key in keys:
        scoped = dict(cfg, jira_project=key.split("-")[0])
        result = evidence(scoped, key, [], clean, page_links=page_links)
        lines.extend(
            line
            if line.startswith("Jira · " + key + " ·")
            else f"Jira · {key} · lookup unavailable."
            for line in result
        )
    if not keys or not any("lookup unavailable" not in line for line in lines):
        lines.extend(evidence(cfg, text, terms, clean))
    return lines
