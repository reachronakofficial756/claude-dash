"""A pull request's checks and comments, read with the Mac's own `gh` login. Read only."""
import json
import re
import subprocess
import time

from dash import system

URL = re.compile(r"https://github\.com/([\w-]+)/([\w.-]+)/pull/(\d+)")
CACHE = 30      # seconds
LIMIT = 1800    # characters of one comment

QUERY = """query($owner: String!, $name: String!, $number: Int!) {
 repository(owner: $owner, name: $name) { pullRequest(number: $number) {
  number title url state isDraft mergeable reviewDecision headRefName baseRefName additions deletions changedFiles
  commits(last: 1) { nodes { commit { statusCheckRollup { contexts(first: 100) { totalCount nodes {
   __typename
   ... on CheckRun { name status conclusion detailsUrl checkSuite { workflowRun { workflow { name } } } }
   ... on StatusContext { context state targetUrl description } } } } } } }
  reviewThreads(last: 100) { totalCount nodes { isResolved isOutdated path line
   comments(first: 6) { totalCount nodes { author { login } body url } } } }
  reviews(last: 30) { nodes { author { login } state body url submittedAt } }
  comments(last: 30) { nodes { author { login } body url createdAt } }
 } } }"""

_cache = {}
_titles = {}    # url -> (read at, title); a name rarely changes
TITLE_CACHE, TITLES = 600, 50


class PullError(Exception):
    pass


def clean(body):
    """Comment text without the hidden notes, folded sections and HTML that bots add."""
    text = re.sub(r"<!--.*?-->", "", str(body or ""), flags=re.S)
    inner = re.compile(r"<details[^>]*>(?:(?!<details).)*?</details>", re.S | re.I)
    while inner.search(text):  # innermost first, as they nest
        text = inner.sub("", text)
    text = re.sub(r"</?[a-zA-Z][^>\n]*>", "", text)
    text = re.sub(r"\n\s*\n\s*(\n\s*)+", "\n\n", text).strip()
    return text if len(text) <= LIMIT else text[:LIMIT].rstrip() + "…"


def _check(node):
    """One check as {name, state, url}; state is failed, running, passed or skipped."""
    if node.get("__typename") == "StatusContext":
        state = {"SUCCESS": "passed", "PENDING": "running", "EXPECTED": "running"}.get(node.get("state"), "failed")
        return {"name": node.get("context"), "state": state, "url": node.get("targetUrl"),
                "note": node.get("description") or ""}
    done = node.get("status") == "COMPLETED"
    state = "running" if not done else {"SUCCESS": "passed", "NEUTRAL": "skipped",
                                        "SKIPPED": "skipped"}.get(node.get("conclusion"), "failed")
    run = ((node.get("checkSuite") or {}).get("workflowRun") or {}).get("workflow") or {}
    return {"name": node.get("name"), "state": state, "url": node.get("detailsUrl"), "note": run.get("name") or ""}


def _who(node):
    return (node.get("author") or {}).get("login") or "unknown"


def _bot(login):
    return login.lower().startswith("coderabbit")


def shape(pr):
    """GitHub's answer, cut down to what the phone shows."""
    commits = pr["commits"]["nodes"]
    rollup = (commits[0]["commit"].get("statusCheckRollup") if commits else None) or {}
    order = {"failed": 0, "running": 1, "passed": 2, "skipped": 3}
    checks = sorted((_check(n) for n in (rollup.get("contexts") or {}).get("nodes", [])),
                    key=lambda c: order[c["state"]])
    threads = []
    for t in pr["reviewThreads"]["nodes"]:
        said = [{"who": _who(c), "text": clean(c["body"]), "url": c["url"]} for c in t["comments"]["nodes"]]
        if said:
            threads.append({"path": t["path"], "line": t["line"], "resolved": t["isResolved"],
                            "outdated": t["isOutdated"], "bot": _bot(said[0]["who"]), "comments": said,
                            "more": t["comments"]["totalCount"] - len(said)})
    notes = []
    for c in pr["reviews"]["nodes"] + pr["comments"]["nodes"]:
        text = clean(c.get("body"))
        if text:
            notes.append({"who": _who(c), "bot": _bot(_who(c)), "text": text, "url": c["url"],
                          "at": c.get("submittedAt") or c.get("createdAt") or ""})
    keys = ("number", "title", "url", "state", "isDraft", "mergeable", "reviewDecision",
            "headRefName", "baseRefName", "additions", "deletions", "changedFiles")
    return dict({k: pr.get(k) for k in keys}, checks=checks, threads=threads,
                notes=sorted(notes, key=lambda n: n["at"], reverse=True),
                hidden=max(0, pr["reviewThreads"]["totalCount"] - len(pr["reviewThreads"]["nodes"])))


def _gh(*args):
    """One GraphQL call with the Mac's gh login; returns the answer's "data"."""
    gh = system.find_tool("gh")
    if not gh:
        raise PullError("The GitHub tool (gh) is not installed on this computer.")
    try:
        out = subprocess.run([gh, "api", "graphql", *args], env=system.clean_env(), capture_output=True,
                             text=True, encoding="utf-8", errors="replace", timeout=30, **system.QUIET)
        return json.loads(out.stdout)["data"]
    except subprocess.TimeoutExpired:
        raise PullError("GitHub took too long. Try again.")
    except (ValueError, KeyError, TypeError):
        raise PullError("GitHub did not answer. Run `gh auth status` on the computer.")


def titles(urls):
    """{url: name} for these pull requests, newest listed last, asked for in one call."""
    now = time.time()
    wanted = [u for u in urls if URL.fullmatch(str(u))][-TITLES:]
    ask = [u for u in wanted if now - _titles.get(u, (0,))[0] >= TITLE_CACHE]
    if ask:
        parts = []
        for i, url in enumerate(ask):  # URL only lets through names that are safe to quote
            owner, name, number = URL.fullmatch(url).groups()
            parts.append('p%d: repository(owner: "%s", name: "%s") { pullRequest(number: %d) { title } }'
                         % (i, owner, name, int(number)))
        data = _gh("-f", "query={ %s }" % " ".join(parts))
        for i, url in enumerate(ask):
            pr = (data.get("p%d" % i) or {}).get("pullRequest") or {}
            _titles[url] = (now, pr.get("title") or "")
    return {u: _titles[u][1] for u in wanted if _titles.get(u, (0, ""))[1]}


def fetch(url):
    found = URL.fullmatch(str(url))
    if not found:
        raise PullError("Only GitHub pull requests can be shown.")
    cached = _cache.get(url)
    if cached and time.time() - cached[0] < CACHE:
        return cached[1]
    owner, name, number = found.groups()
    data = _gh("-f", "query=" + QUERY, "-f", "owner=" + owner, "-f", "name=" + name, "-F", "number=" + number)
    try:
        result = shape(data["repository"]["pullRequest"])
    except (ValueError, KeyError, TypeError):
        raise PullError("GitHub did not return this pull request. Run `gh auth status` on the computer.")
    _cache[url] = (time.time(), result)
    return result
