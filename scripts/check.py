"""Check list entries. Usage: check.py prs | check.py audit

Pull request content is only ever read as text through the API, never executed.
"""
import datetime
import json
import os
import re
import sys
import urllib.error
import urllib.request

API = "https://api.github.com"
REPO = os.environ.get("GITHUB_REPOSITORY", "")
README = "readme.md"
MARKER = "<!-- entry-check -->"
AUDIT_TITLE = "Monthly list audit"
MIN_AGE_DAYS = 183
MAX_IDLE_DAYS = 365
OWN_APP_STARS = 50
MAX_DESCRIPTION = 100

ENTRY = re.compile(
    r"- \[(?P<name>[^\[\]]+)\]\((?P<url>https://[^\s()]+)\)"
    r" - (?P<what>[A-Z0-9`].*?\.) (?P<why>Pick it when .+?\.)(?P<stable> Stable\.)?"
)
LOOSE = re.compile(r"\s*[-*+]\s*\[(?P<name>.+?)\]\((?P<url>https?://[^\s)]+)\)\s*[-–—:]*\s*(?P<rest>.*)")
GITHUB = re.compile(r"https://(?:www\.)?github\.com/([\w.-]+)/([\w.-]+?)(?:\.git)?/?(?:[#?].*)?$", re.I)


def api(path, method="GET", body=None, raw=False):
    """Return parsed JSON (or text), or None on 404. Any other error stops the run."""
    request = urllib.request.Request(
        API + path,
        method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={
            "Accept": "application/vnd.github.raw+json" if raw else "application/vnd.github+json",
            "User-Agent": "entry-check",
        },
    )
    if os.environ.get("GITHUB_TOKEN"):
        # Unredirected: the token must not follow a redirect to another host.
        request.add_unredirected_header("Authorization", "Bearer " + os.environ["GITHUB_TOKEN"])
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            text = response.read().decode("utf-8")
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return None
        raise
    return text if raw else json.loads(text)


def link_status(url):
    """Return 'ok', 'dead' or 'unknown'. Sites that block bots are 'unknown', not dead."""
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (link check)"})
    try:
        with urllib.request.urlopen(request, timeout=20):
            return "ok"
    except urllib.error.HTTPError as error:
        return "dead" if error.code in (404, 410) else "unknown"
    except (OSError, ValueError):
        return "unknown"


def key(url):
    return re.sub(r"(\.git)?/?(#readme)?$", "", url.lower().replace("://www.", "://"))


def entries(text):
    """Yield (section, line, name, url) for every list line with an external link."""
    section = ""
    for line in text.splitlines():
        if line.startswith("#"):
            section = line.strip("# ")
        elif match := LOOSE.match(line):
            yield section, line, match["name"], match["url"]


def suggest(line):
    match = LOOSE.match(line)
    rest = match["rest"].strip()
    if rest and not rest.endswith("."):
        rest += "."
    rest = rest[:1].upper() + rest[1:] or "What it does."
    if "Pick it when " not in rest:
        rest += " Pick it when you need X."
    return f"- [{match['name']}]({match['url'].replace('http://', 'https://')}) - {rest}"


def app_health(url, stable, today):
    """Return (problems, notes, repo) for the linked app."""
    match = GITHUB.match(url)
    if not match:
        status = link_status(url)
        if status == "dead":
            return ["The link does not work."], [], None
        note = "Not a GitHub repository, so age, activity and licence need a check by the maintainer."
        if status == "unknown":
            note = "The site did not answer the automatic check. " + note
        return [], [note], None

    repo = api(f"/repos/{match[1]}/{match[2]}")
    if repo is None:
        return ["The GitHub repository does not exist or is private."], [], None
    problems, notes = [], []
    if repo["full_name"].lower() != f"{match[1]}/{match[2]}".lower():
        problems.append(f"The repository has moved. Use `{repo['html_url']}`.")
    if repo["archived"]:
        problems.append("The repository is archived.")
    created = datetime.date.fromisoformat(repo["created_at"][:10])
    if (today - created).days < MIN_AGE_DAYS:
        ready = created + datetime.timedelta(days=MIN_AGE_DAYS)
        problems.append(
            f"The repository was created on {created}, and apps must be 6 months old. "
            f"Please come back on {ready}. If the project is older than its repository, tell us."
        )
    if not repo["license"]:
        problems.append("GitHub does not detect a licence. If there is one, reply with a link to it.")
    if stable:
        notes.append("Marked as stable, so recent activity was not checked. The maintainer will confirm.")
    else:
        commits = api(f"/repos/{repo['full_name']}/commits?per_page=1")
        last = datetime.date.fromisoformat(commits[0]["commit"]["committer"]["date"][:10])
        if (today - last).days > MAX_IDLE_DAYS:
            problems.append(
                f"The last commit was on {last}, more than 12 months ago. "
                "If the app is finished, add `Stable.` at the end of the line."
            )
    return problems, notes, repo


def answer(body, question):
    """Return the text under a bold question in the pull request form."""
    body = re.sub(r"<!--.*?-->", "", body or "", flags=re.S)
    match = re.search(rf"\*\*{question}[^*]*\*\*(.*?)(?=\n\s*\*\*|\Z)", body, re.S | re.I)
    return match[1].strip() if match else ""


def order_problem(head, line):
    rows = list(entries(head))
    index = next((i for i, row in enumerate(rows) if row[1] == line), None)
    if index is None:
        return None
    section, _, name, _ = rows[index]
    others = [r[2] for i, r in enumerate(rows) if r[0] == section and i != index]
    before = [r[2] for r in rows[:index] if r[0] == section]
    smaller = [o for o in others if o.lower() < name.lower()]
    if sorted(before, key=str.lower) == sorted(smaller, key=str.lower):
        return None
    if not smaller:
        return "Entries are alphabetical. Yours goes first in its category."
    return f"Entries are alphabetical. Yours goes after `{max(smaller, key=str.lower)}`."


def check_pr(pull, files, base, head, today):
    """Return (problems, notes, suggested line), or None when no app is added."""
    patch = next((f.get("patch", "") for f in files if f["filename"] == README), "")
    lines = patch.splitlines()
    added = [l[1:] for l in lines if l.startswith("+") and LOOSE.match(l[1:])]
    removed = [LOOSE.match(l[1:]) for l in lines if l.startswith("-") and LOOSE.match(l[1:])]
    known = {key(m["url"]) for m in removed} | {m["name"].lower() for m in removed}
    new = [l for l in added
           if key(LOOSE.match(l)["url"]) not in known and LOOSE.match(l)["name"].lower() not in known]
    if not new:
        return None
    if len(new) > 1:
        return [f"This adds {len(new)} apps. Please open one pull request per app."], [], None

    line, loose = new[0], LOOSE.match(new[0])
    problems, notes, suggestion = [], [], None
    if len(files) > 1:
        problems.append("Please change only `readme.md` when adding an app.")
    strict = ENTRY.fullmatch(line)
    if not strict:
        problems.append("The line does not match the format. Try the one below, and complete it if needed.")
        suggestion = suggest(line)
    elif len(strict["what"]) > MAX_DESCRIPTION:
        problems.append(f"The description has {len(strict['what'])} characters. The limit is {MAX_DESCRIPTION}.")
    if strict and strict["why"] == "Pick it when you need X.":
        problems.append("Please replace `X` with the reason to choose this app.")
    if problem := order_problem(head, line):
        problems.append(problem)
    url = key(loose["url"])
    if any(key(e[3]) == url for e in entries(base)) or sum(key(e[3]) == url for e in entries(head)) > 1:
        problems.append("This app is already on the list.")

    stable = line.rstrip().endswith(" Stable.")
    app_problems, app_notes, repo = app_health(loose["url"], stable, today)
    problems += app_problems
    notes += app_notes

    said = re.match(r"\W*(yes|no)\b", answer(pull["body"], "Are you the author"), re.I)
    own = bool(said and said[1].lower() == "yes")
    if not said:
        problems.append("Please answer yes or no: are you the author, or on its team?")
    if repo and repo["owner"]["login"].lower() == (pull["user"] or {}).get("login", "").lower():
        if said and not own:
            notes.append("You answered no, but the repository is on your account. We treated it as your app.")
        own = True
    if own and repo and repo["stargazers_count"] < OWN_APP_STARS:
        problems.append(
            f"Your own app needs {OWN_APP_STARS} stars, and it has {repo['stargazers_count']}. "
            "You are welcome back when it gets there."
        )
    if not answer(pull["body"], "Why do you recommend it"):
        problems.append("Please say why you recommend it, in your own words.")
    return problems, notes, suggestion


def render(result):
    rules = f"https://github.com/{REPO}/blob/main/contributing.md"
    if result is None:
        return f"{MARKER}\nThank you. This does not add an app, so it will be reviewed within 7 days."
    problems, notes, suggestion = result
    if problems:
        text = "Thank you for the suggestion. Before it is reviewed, please look at this:\n\n"
        text += "\n".join(f"- {p}" for p in problems)
    else:
        text = "Thank you. All automatic checks pass. You will get a decision within 7 days."
    if suggestion:
        text += f"\n\n~~~~markdown\n{suggestion}\n~~~~"
    if notes:
        text += "\n\nNotes:\n\n" + "\n".join(f"- {n}" for n in notes)
    if problems:
        text += f"\n\nThis comment updates within about an hour of a change. If the check is wrong, just say so. [Rules]({rules})"
    return f"{MARKER}\n{text}"


def run_pr(number):
    pull = api(f"/repos/{REPO}/pulls/{number}")
    # shortcut: first 100 files only; an app pull request changes one.
    files = api(f"/repos/{REPO}/pulls/{number}/files?per_page=100")
    head = api(f"/repos/{REPO}/contents/{README}?ref=refs/pull/{number}/head", raw=True) or ""
    with open(README, encoding="utf-8") as file:
        base = file.read()
    comment = render(check_pr(pull, files, base, head, datetime.date.today()))
    # Naming the commit makes the comment update after every push, so a pass is never out of date.
    comment += f"\n\nChecked commit {pull['head']['sha'][:7]}."
    # shortcut: looks at the first 100 comments; the check comments first, so ours is among them.
    existing = next((c for c in api(f"/repos/{REPO}/issues/{number}/comments?per_page=100")
                     if c["user"]["login"] == "github-actions[bot]" and c["body"].startswith(MARKER)), None)
    if existing:
        if existing["body"] != comment:
            api(f"/repos/{REPO}/issues/comments/{existing['id']}", "PATCH", {"body": comment})
    else:
        api(f"/repos/{REPO}/issues/{number}/comments", "POST", {"body": comment})


def run_prs():
    """Check every open pull request. One failure must not stop the others."""
    failed = []
    # shortcut: about 7 requests each, and Actions allows 1,000 an hour; skip unchanged ones above 100 open.
    for pull in api(f"/repos/{REPO}/pulls?state=open&per_page=100"):
        try:
            run_pr(pull["number"])
        except Exception as error:
            failed.append(f"#{pull['number']}: {error!r}")
    if failed:
        sys.exit("Could not check " + ", ".join(failed))


def audit(text, today):
    """Return report lines for every entry that needs attention."""
    report = []
    # shortcut: 2 requests per app, and Actions allows 1,000 an hour; use GraphQL above 450 entries.
    for section, line, name, url in entries(text):
        if section == "Footnotes":
            continue
        problems, notes, _ = app_health(url, line.rstrip().endswith(" Stable."), today)
        problems += [n for n in notes if n.startswith("The site did not answer")]
        report += [f"- [ ] [{name}]({url}) ({section}): {p}" for p in problems]
    return report


def run_audit():
    with open(README, encoding="utf-8") as file:
        report = audit(file.read(), datetime.date.today())
    issues = api(f"/repos/{REPO}/issues?state=open&creator=github-actions%5Bbot%5D&per_page=100")
    existing = next((i for i in issues if i["title"] == AUDIT_TITLE), None)
    if not report and not existing:
        return
    body = "\n".join(report) or "No problems found. This issue can be closed."
    if existing:
        api(f"/repos/{REPO}/issues/{existing['number']}", "PATCH", {"body": body})
    else:
        api(f"/repos/{REPO}/issues", "POST", {"title": AUDIT_TITLE, "body": body})


if __name__ == "__main__":
    if sys.argv[1:] == ["audit"]:
        run_audit()
    elif sys.argv[1:] == ["prs"]:
        run_prs()
    else:
        sys.exit(__doc__)
