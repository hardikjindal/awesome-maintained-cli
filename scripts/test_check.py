"""Offline tests. Run: python scripts/test_check.py"""
import datetime
import unittest
from unittest import mock

import check

TODAY = datetime.date(2026, 12, 29)
GOOD = "- [beta](https://github.com/o/beta) - Copies files. Pick it when you need speed."
BASE = """# List
## Files
- [alpha](https://github.com/o/alpha) - Moves files. Pick it when you need safety.
- [gamma](https://github.com/o/gamma) - Lists files. Pick it when you need colour.
## Footnotes
"""
BODY = """**Link to the app:** x

**Are you the author, or on its team? (yes or no)**
{own}

**Why do you recommend it, in your own words?**
{why}
"""


def repo(**changes):
    data = dict(full_name="o/beta", html_url="https://github.com/o/beta", archived=False,
                created_at="2020-01-01T00:00:00Z", license={"spdx_id": "MIT"},
                stargazers_count=60, owner={"login": "o"})
    return data | changes


def run(line=GOOD, own="no", why="I use it daily.", user="someone", data=None, commit="2026-12-01",
        base=BASE, head=None, patch=None, files=1, body=None):
    head = head or BASE.replace("- [gamma]", line + "\n- [gamma]")
    changed = [{"filename": "readme.md", "patch": patch or "@@\n+" + line}]
    changed += [{"filename": f"extra{i}"} for i in range(files - 1)]
    pull = {"body": BODY.format(own=own, why=why) if body is None else body, "user": {"login": user}}

    def api(path, *_, **__):
        if "/commits" in path:
            return [{"commit": {"committer": {"date": commit + "T00:00:00Z"}}}]
        return data if data is not None else repo()

    with mock.patch.object(check, "api", api):
        return check.check_pr(pull, changed, base, head, TODAY)


class PullRequest(unittest.TestCase):
    def assertProblem(self, text, result):
        self.assertEqual(len(result[0]), 1, result[0])
        self.assertIn(text, result[0][0])

    def test_good_entry_passes(self):
        self.assertEqual(run(), ([], [], None))
        self.assertIn("All automatic checks pass", check.render(run()))

    def test_format_gets_a_valid_suggestion(self):
        result = run("* [beta](http://github.com/o/beta) – copies files")
        self.assertIn("format", result[0][0])
        self.assertTrue(check.ENTRY.fullmatch(result[2]), result[2])

    def test_long_description(self):
        self.assertProblem("limit is 100", run(GOOD.replace("Copies files", "C" * 101)))

    def test_unfilled_placeholder(self):
        self.assertProblem("replace `X`", run(GOOD.replace("speed", "X")))

    def test_order(self):
        self.assertProblem("after `alpha`", run(head=BASE.replace("## Footnotes", GOOD + "\n## Footnotes")))
        first = GOOD.replace("[beta]", "[aaa]")
        self.assertProblem("goes first", run(first))

    def test_duplicate_on_main_or_in_branch(self):
        self.assertProblem("already", run(base=BASE + GOOD))
        twice = BASE.replace("- [gamma]", GOOD + "\n- [gamma]") + "## Other\n" + GOOD.replace("[beta]", "[b2]")
        self.assertProblem("already", run(head=twice))

    def test_one_app_and_one_file(self):
        two = "@@\n+" + GOOD + "\n+" + GOOD.replace("beta", "delta")
        self.assertProblem("adds 2 apps", run(patch=two))
        self.assertProblem("only `readme.md`", run(files=2))

    def test_edits_and_removals_are_not_new_apps(self):
        self.assertIsNone(run(patch="@@\n-" + GOOD + "\n+" + GOOD.replace("speed", "calm")))
        self.assertIsNone(run(patch="@@\n-" + GOOD))
        self.assertIsNone(run(patch="@@\n-" + GOOD + "\n+" + GOOD.replace("/o/", "/new/")))

    def test_age_boundary(self):
        self.assertProblem("2026-12-30", run(data=repo(created_at="2026-06-30T00:00:00Z")))
        self.assertEqual(run(data=repo(created_at="2026-06-29T00:00:00Z"))[0], [])

    def test_idle_unless_stable(self):
        self.assertProblem("last commit", run(commit="2025-12-01"))
        self.assertEqual(run(GOOD + " Stable.", commit="2015-01-01")[0], [])

    def test_archived_moved_unlicensed(self):
        self.assertProblem("archived", run(data=repo(archived=True)))
        self.assertProblem("moved", run(data=repo(full_name="n/beta")))
        self.assertProblem("licence", run(data=repo(license=None)))

    def test_stars_only_matter_for_own_app(self):
        few = repo(stargazers_count=49)
        self.assertEqual(run(data=few)[0], [])
        self.assertProblem("needs 50 stars", run(data=few, own="Yes"))
        self.assertEqual(run(data=repo(stargazers_count=50), own="yes")[0], [])
        hidden = run(data=few, user="O")
        self.assertProblem("needs 50 stars", hidden)
        self.assertIn("answered no", hidden[1][0])

    def test_form_answers(self):
        self.assertProblem("yes or no", run(own=""))
        self.assertProblem("why you recommend", run(why=""))
        self.assertEqual(len(run(body=None or "")[0]), 2)

    def test_shipped_form_matches_the_parser(self):
        with open(".github/pull_request_template.md", encoding="utf-8") as file:
            form = file.read()
        self.assertEqual(len(run(body=form)[0]), 2)
        filled = form.replace("(yes or no)**", "(yes or no)** no").replace("own words?**", "own words?** Fast.")
        self.assertEqual(run(body=filled)[0], [])


class AllPullRequests(unittest.TestCase):
    def test_one_failure_does_not_stop_the_rest(self):
        seen = []

        def run_pr(number):
            seen.append(number)
            if number == 1:
                raise OSError("down")

        with mock.patch.object(check, "api", lambda _: [{"number": 1}, {"number": 2}]), \
                mock.patch.object(check, "run_pr", run_pr), self.assertRaises(SystemExit) as stop:
            check.run_prs()
        self.assertEqual(seen, [1, 2])
        self.assertIn("#1", str(stop.exception))


class Comment(unittest.TestCase):
    def comment_after(self, old_sha, new_sha):
        """Return the write calls made when the bot already commented on old_sha."""
        comments, writes = [], []

        def api(path, method="GET", body=None, raw=False):
            if method != "GET":
                writes.append(method)
                comments[:] = [{"id": 1, "user": {"login": "github-actions[bot]"}, **body}]
            elif "/comments" in path:
                return list(comments)
            elif "/files" in path:
                return []
            elif "/contents/" in path:
                return ""
            else:
                return {"head": {"sha": sha}}

        with mock.patch.object(check, "api", api):
            for sha in (old_sha, new_sha):
                check.run_pr(1)
        return writes

    def test_updates_only_after_a_push(self):
        self.assertEqual(self.comment_after("a" * 40, "a" * 40), ["POST"])
        self.assertEqual(self.comment_after("a" * 40, "b" * 40), ["POST", "PATCH"])


class Audit(unittest.TestCase):
    def test_reports_only_unhealthy_entries(self):
        def health(url, *_):
            return (["The repository is archived."] if "gamma" in url else [], [], None)

        with mock.patch.object(check, "app_health", health):
            report = check.audit(BASE + "- [x](https://github.com/o/gamma) credit", TODAY)
        self.assertEqual(report, ["- [ ] [gamma](https://github.com/o/gamma) (Files): The repository is archived."])


if __name__ == "__main__":
    unittest.main()
