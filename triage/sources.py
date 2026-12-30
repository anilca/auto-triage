"""Inspect pinned Git snapshots without checking out or running repository code."""

import os
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from threading import Lock
from urllib.parse import urlsplit

LOCK = Lock()
FILES = ["*." + ext for ext in "cs ts tsx js jsx py go java kt rb rs".split()]


def git(root, *args, timeout=15):
    result = subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", *args],
        cwd=root,
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"},
        timeout=timeout,
        capture_output=True,
    )
    if result.returncode and not (args[0] == "grep" and result.returncode == 1):
        raise RuntimeError("Git read failed")
    return result.stdout.decode(errors="replace").strip()


@dataclass(frozen=True)
class Snapshot:
    root: Path
    name: str
    revision: str
    branch: str

    @property
    def label(self):
        return f"{self.name} @ {self.branch} {self.revision[:10]}"


def snapshot(source):
    root = Path(source["path"]).expanduser().resolve(strict=True)
    branch = source.get("branch")
    if not branch:
        return Snapshot(root, root.name, git(root, "rev-parse", "HEAD"), "HEAD")
    git(root, "check-ref-format", "refs/heads/" + branch)
    url = git(root, "remote", "get-url", "origin")
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("Expected a trusted HTTPS origin")
    cache = Path(".local/question-sources") / sha256(url.encode()).hexdigest()
    with LOCK:
        cache.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not (cache / "HEAD").exists():
            git(cache, "init", "--bare", "--quiet")
    ref = "refs/heads/" + branch
    remote = git(cache, "ls-remote", "--refs", url, ref).split()
    if (
        len(remote) != 2
        or remote[1] != ref
        or not re.fullmatch("[a-f0-9]{40,64}", remote[0])
    ):
        raise ValueError("Branch missing")
    revision = remote[0]
    try:
        git(cache, "cat-file", "-e", revision + "^{commit}")
    except RuntimeError:
        with LOCK:
            git(
                cache,
                "fetch",
                "--no-tags",
                "--no-recurse-submodules",
                "--depth=1",
                url,
                "+" + ref + ":" + ref,
                timeout=60,
            )
        revision = git(cache, "rev-parse", ref)
    return Snapshot(cache, root.name, revision, branch)


def select(cfg, text, evidence):
    entries = [
        s
        for s in cfg.get("question_sources", [])
        if not s.get("keywords")
        or any(k.casefold() in text.casefold() for k in s["keywords"])
    ][:6]

    def load(entry):
        try:
            return snapshot(entry)
        except (ValueError, OSError, RuntimeError, subprocess.TimeoutExpired):
            return None

    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(load, entries))
    pairs = []
    for entry, repo in zip(entries, results, strict=True):
        if repo:
            pairs.append((entry, repo))
        else:
            evidence.append(
                f"{Path(entry['path']).name} · configured revision unavailable."
            )
    return pairs


def hosts(entry, repo, terms):
    # Only explicitly configured public URL settings. Never return the raw line.
    for setting in entry.get("public_urls", [])[:8]:
        key = setting["key"]
        path = setting["file"]
        if not re.fullmatch(r"[A-Z][A-Z0-9_]{2,80}", key) or not re.fullmatch(
            r"[\w./-]+", path
        ):
            continue
        if not any(t.lower() in terms.lower() for t in setting["keywords"]):
            continue
        output = git(
            repo.root,
            "grep",
            "-nI",
            "--no-textconv",
            "-e",
            "^" + key + "=",
            repo.revision,
            "--",
            path,
        )
        for line in output.splitlines()[:1]:
            _, _, number, value = line.split(":", 3)
            url = urlsplit(value.partition("=")[2].strip().strip("\"'"))
            if url.scheme in ("https", "http") and re.fullmatch(
                r"[a-z0-9.-]+", url.hostname or ""
            ):
                yield f"{repo.label} · {path}:{number} · {key} hostname {url.hostname} (configuration only)"


def search(repo, terms, clean, *, context=2):
    args = ["grep", "-nIiF", "--no-textconv", f"-C{context}"]
    for term in terms:
        args.extend(["-e", term])
    raw = git(
        repo.root,
        *args,
        repo.revision,
        "--",
        *FILES,
        ":!**/node_modules/**",
        ":!**/dist/**",
    )
    blocks = []
    matches = 0
    for block in (
        raw.replace(repo.revision + ":", "")
        .replace(repo.revision + "-", "")
        .split("\n--\n")
    ):
        lines = block.splitlines()
        hits = [i for i, line in enumerate(lines) if re.search(r":\d+:", line)]
        if not hits:
            continue
        path = lines[hits[0]].split(":", 1)[0]
        if re.search(r"(?i)(tests?[/_.]|\.spec\.|fixtures/|/generated/)", path):
            continue
        matches += len(hits)
        score = sum(1 for term in terms if term.lower() in block.lower())
        if any(term.lower() in Path(path).stem.lower() for term in terms):
            score += 2
        if re.search(r"(?i)(controller|mapper|repository|adapter|service)\.", path):
            score += 1
        if re.search(r"(?i)(mapper|syncservice|apirepository)\.", path):
            score += 3
        if re.search(
            r"(?i)\bcase \w+\.|apiPath:|\[Route\(|\[HttpGet|\basync \w+\(", block
        ):
            score += 2

        def relevance(index, lines=lines):
            sample = "\n".join(lines[max(0, index - 2) : index + 3]).lower()
            return sum(term.lower() in sample for term in terms)

        focus = max(hits, key=relevance)
        start = max(0, focus - context)
        excerpt = "\n".join(
            line[:240] for line in lines[start : start + 2 * context + 4]
        )
        blocks.append((score, clean(excerpt)))
    if not blocks:
        return []
    blocks.sort(key=lambda pair: -pair[0])
    header = f"{repo.label} · {', '.join(terms)} · {matches} matching source lines across {len(blocks)} blocks"
    return [header] + [excerpt for _, excerpt in blocks[:4]]


def companions(repo, hits, clean):
    # Follow definitions to callers and inherited HTTP routes, even when the
    # original question contains no implementation identifiers.
    text = "\n".join(hits[1:])
    methods = re.findall(r"\b(?:async|function|def)\s+([A-Za-z_]\w{3,60})\s*\(", text)
    bases = re.findall(r"\bclass\s+\w+Controller\s*:\s*(\w+Controller)\b", text)
    extra = []
    for symbol in list(dict.fromkeys([*bases, *methods]))[:2]:
        literal = "class " + symbol if symbol in bases else symbol
        extra.extend(search(repo, [literal], clean, context=5)[:3])
    return extra


def inspect(pairs, terms, clean, *, initial=False, question=""):
    terms = list(
        dict.fromkeys(
            t for t in terms if re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_. ?/-]{2,60}", t)
        )
    )[:7]
    if not terms and not question:
        return []
    evidence = []
    for entry, repo in pairs:
        try:
            if initial:
                evidence.extend(routes(repo, question, clean))
                evidence.extend(hosts(entry, repo, question + " " + " ".join(terms)))
                if not terms:
                    continue
                hits = search(repo, terms, clean, context=4)
                evidence.extend(hits)
                evidence.extend(companions(repo, hits, clean))
            else:
                for term in terms:
                    hits = search(repo, [term], clean, context=5)
                    evidence.extend(
                        hits[:3]
                        or [f"{repo.label} · no literal source match for {term}"]
                    )
        except (ValueError, RuntimeError, OSError, subprocess.TimeoutExpired):
            evidence.append(f"{repo.label} · source search incomplete.")
    return evidence


def routes(repo, question, clean):
    """Read route metadata for explicitly mentioned resources and their base controllers."""
    if not re.search(r"\b(api|endpoint|route|http|request|url)s?\b", question, re.I):
        return []
    paths = git(repo.root, "ls-tree", "-r", "--name-only", repo.revision).splitlines()
    controllers = [
        p
        for p in paths
        if p.endswith("Controller.cs") and not re.search(r"(?i)tests?[/_.]", p)
    ]
    matched = []
    for path in controllers:
        name = Path(path).stem.removesuffix("Controller")
        phrase = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", name).lower().removesuffix("s")
        if phrase and re.search(r"\b" + re.escape(phrase) + r"s?\b", question, re.I):
            matched.append(path)
    evidence = []
    seen = set()
    for path in matched[:2]:
        for _ in range(2):
            if path in seen:
                break
            seen.add(path)
            lines = git(
                repo.root, "show", "--no-textconv", repo.revision + ":" + path
            ).splitlines()
            metadata = [
                f"{n} {line.strip()[:190]}"
                for n, line in enumerate(lines, 1)
                if re.search(
                    r"\[(?:Route|Authorize|Http[A-Z]|AllowAnonymous|ApiVersion)|class \w+Controller\b|public .*ActionResult",
                    line,
                )
            ]
            evidence.append(
                clean(
                    f"{repo.label} · {path} · route excerpts\n"
                    + "\n".join(metadata[:32])
                )
            )
            parent = re.search(
                r"class \w+Controller\s*:\s*(\w+Controller)\b", " ".join(metadata)
            )
            candidates = [
                p for p in controllers if parent and Path(p).stem == parent[1]
            ]
            if len(candidates) != 1:
                break
            path = candidates[0]
    return evidence
