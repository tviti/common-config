#!/usr/bin/env python3
"""End-to-end test of git-review-scratch and git-review-form.

Builds a throwaway repo under $TMPDIR with its own HOME and git config,
puts both tools on PATH, and walks the whole review flow: generate the
form, set priorities, file a comment, reply, answer with a fixup commit,
and check that an amend mid-review shows up as a stale commit.

    python3 .agents/skills/review-respond/scripts/selftest.py [--keep]
"""

import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
FORM_TOOL = HERE / "review_form.py"
SCRATCH_TOOL = HERE.parents[3] / ".local" / "bin" / "git-review-scratch"

STATE_RE = r'- State %s from %s \[\d{4}-\d\d-\d\d (Mon|Tue|Wed|Thu|Fri|Sat|Sun) \d\d:\d\d\]'


class Env:
    def __init__(self, root):
        self.root = root
        self.repo = root / "repo"
        bin_ = root / "bin"
        bin_.mkdir()
        (bin_ / "git-review-form").symlink_to(FORM_TOOL)
        (bin_ / "git-review-scratch").symlink_to(SCRATCH_TOOL)
        gitconfig = root / "gitconfig"
        gitconfig.write_text("[user]\n\tname = Self Test\n\temail = t@example.com\n"
                             "[init]\n\tdefaultBranch = master\n"
                             "[commit]\n\tgpgsign = false\n")
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(HOME=str(root), PATH=f"{bin_}:{os.environ['PATH']}",
                   GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=str(gitconfig))
        self.env = env

    def run(self, *cmd, input=None, cwd=None, ok=True):
        r = subprocess.run(list(cmd), cwd=cwd or self.repo, env=self.env,
                           input=input, text=True, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE)
        if ok and r.returncode != 0:
            raise AssertionError(f"{' '.join(cmd)} exited {r.returncode}:\n"
                                 f"{r.stdout}{r.stderr}")
        return r

    def git(self, *args, **kw):
        return self.run("git", *args, **kw).stdout.strip()

    def commit(self, name, content, message):
        (self.repo / name).write_text(content)
        self.git("add", name)
        self.git("commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD")


passed = 0


def check(cond, what):
    global passed
    if not cond:
        raise AssertionError(what)
    passed += 1
    print(f"ok {passed} - {what}")


def insert_after(text, anchor, new, start=0):
    i = text.index(anchor, start) + len(anchor)
    return text[:i] + new + text[i:]


def subtree_start(text, sha):
    return text.index(f":COMMIT: {sha}\n")


def emacs_save(path, text):
    # Emacs saves by writing the same file; in place keeps it simple here.
    with open(path, "r+") as f:
        f.seek(0)
        f.truncate()
        f.write(text)


def lock(path):
    lf = path.parent / f".#{path.name}"
    lf.symlink_to("selftest@host.12345:1700000000")
    return lf


def main():
    keep = "--keep" in sys.argv
    root = Path(tempfile.mkdtemp(prefix="review-respond-selftest.")).resolve()
    try:
        run_tests(Env(root))
    except AssertionError as e:
        print(f"FAIL after {passed} checks: {e}", file=sys.stderr)
        print(f"scratch left at {root}", file=sys.stderr)
        return 1
    if keep:
        print(f"scratch kept at {root}")
    else:
        shutil.rmtree(root)
    print(f"all {passed} checks passed")
    return 0


def run_tests(e):
    repo = e.repo
    repo.mkdir()
    e.git("init", "-q")
    e.commit("base", "base\n", "Base")
    e.git("checkout", "-q", "-b", "feat/x")
    A = e.commit("alpha", "alpha\n", "Add alpha")
    B = e.commit("beta", "beta\n",
                 "Add beta\n\n* not a heading\n#+keyword line\n, comma\n")
    C = e.commit("gamma", "gamma\n", "Add gamma")
    base = e.git("rev-parse", "master")
    gitdir = repo / ".git"
    form = gitdir / "review" / "feat" / "x.org"

    # -- generator ----------------------------------------------------
    r = e.run("git", "review-scratch")
    check(r.stdout.strip() == str(form), "generator prints the form path")
    check(e.git("review-form", "path") == str(form),
          "review-form path agrees, nested for a / in the branch")
    text = form.read_text()
    check(text.startswith("# -*- fill-column: 70 -*-\n#+TITLE: "),
          "first line sets fill-column for Emacs and review-form")
    check("#+STARTUP: logdrawer\n" in text, "header has STARTUP logdrawer")
    check("fold them with `git rebase -i --autosquash` and" in text,
          "header prints the rebase command literally (not run by the heredoc)")
    check("#+TODO: TODO(t) | REVIEWED(v)\n" in text, "commit keywords")
    check("#+TODO: OPEN(o!) PUSHBACK(p!) | IMPLEMENTED(i!) MODIFIED(m!) "
          "REJECTED(r!)\n" in text, "comment keywords log with !")
    check((gitdir / "review" / ".dir-locals.el").read_text()
          == "((org-mode . ((mode . auto-revert))))\n",
          ".dir-locals.el uses the mode local")
    shas = re.findall(r"^:COMMIT: (\S+)$", text, re.M)
    check(shas == [C, B, A], "full :COMMIT: shas, newest first")
    check(":REPO: ~/repo\n" in text, ":REPO: shortens $HOME to ~")
    check(f":BASE: {base}\n" in text and f":HEAD: {C}\n" in text,
          ":BASE: and :HEAD: are full shas")
    short_c = e.git("rev-parse", "--short", C)
    check(f"[[orgit-rev:~/repo::{C}][{short_c}]]\n" in text,
          "orgit-rev link under the commit heading")
    check("#+begin_example\nAdd beta\n\n,* not a heading\n,#+keyword line\n"
          ",, comma\n#+end_example\n" in text, "Original message is escaped")
    check("orgit-blob:~/repo::" in text, "header template uses orgit-blob")
    check("#+begin_src diff" not in text, "no diff without --diff")

    r = e.run("git", "review-scratch", "--stdout")
    check(r.stdout.startswith("# -*- fill-column: 70 -*-\n"
                              "#+TITLE: Review scratch: feat/x\n")
          and ":COMMIT: " + C in r.stdout, "--stdout emits the form")
    check(form.read_text() == text, "--stdout leaves the file alone")

    r = e.run("git", "review-scratch", ok=False)
    check(r.returncode != 0 and form.read_text() == text,
          "second run without --force refuses and keeps the file")

    ino = form.stat().st_ino
    e.run("git", "review-scratch", "--force", "--diff")
    text = form.read_text()
    check("** Diff\n:PROPERTIES:\n:VISIBILITY: folded\n:END:\n"
          "#+begin_src diff\n" in text and "+gamma\n" in text,
          "--diff inlines a folded diff block")
    check(form.stat().st_ino == ino, "--force rewrites on the same inode")

    # -- status -------------------------------------------------------
    r = e.run("git", "review-form", "status")
    check(len(re.findall(r"^TODO ", r.stdout, re.M)) == 3
          and "commits: 3 TODO" in r.stdout and "comments: 0" in r.stdout,
          "status lists 3 TODO commits and 0 comments")
    check("stale" not in r.stdout, "no commit is stale")
    r = e.run("git", "review-form", "status", "--gate", ok=False)
    check(r.returncode == 1, "status --gate exits 1 with TODO commits")
    check("priorities: 3 unset" in r.stdout, "status counts unset priorities")
    check("A preannotator sets them before you start" in text,
          "header says who owns priority cookies")

    # -- priority ---------------------------------------------------------
    short_a = e.git("rev-parse", "--short", A)
    short_b = e.git("rev-parse", "--short", B)
    link_c = f"[[orgit-rev:~/repo::{C}][{short_c}]]\n"
    ino = form.stat().st_ino
    r = e.run("git", "review-form", "priority", short_c, "a", "-m",
              "Changes what the sync writes.")
    new = form.read_text()
    check("Add gamma" in r.stdout and "- -> A" in r.stdout,
          "priority prints the old and new tier and the subject")
    check(form.stat().st_ino == ino, "priority writes on the same inode")
    check(f"* TODO [#A] Add gamma\n:PROPERTIES:\n:COMMIT: {C}\n:END:\n"
          f"{link_c}\nPriority: Changes what the sync writes.\n\n" in new,
          "cookie after the keyword, reason a paragraph of its own under "
          "the link")
    check(new.replace("* TODO [#A] Add gamma\n", "* TODO Add gamma\n")
          .replace(f"{link_c}\nPriority: Changes what the sync writes.\n",
                   link_c) == text,
          "the rest of the file is byte-identical")

    e.run("git", "review-form", "priority", short_c, "B", "-m",
          "Priority: Logic, covered by test_gamma.")
    new = form.read_text()
    check("* TODO [#B] Add gamma\n" in new
          and f"{link_c}\nPriority: Logic, covered by test_gamma.\n\n" in new
          and new.count("Priority: ") == 1,
          "a second priority replaces cookie and reason; prefix not doubled")

    long_reason = ("Rewrites the retry loop in sync.py fetch_granules, so a "
                   "timeout now drops the partial batch instead of resuming "
                   "it on the next pass.")
    e.run("git", "review-form", "priority", short_c, "A", "-m", long_reason)
    new = form.read_text()
    para = new[new.index("Priority: "):].split("\n\n")[0].split("\n")
    check(len(para) > 1 and all(len(ln) <= 70 for ln in para)
          and " ".join(para) == "Priority: " + long_reason,
          "a long reason is filled to the form's fill-column of 70")
    check(f"{link_c}\nPriority: " in new, "the filled reason keeps its blank "
          "line under the link")
    e.run("git", "review-form", "priority", short_c, "B", "-m",
          "Logic, covered by test_gamma.")
    new = form.read_text()
    check(f"{link_c}\nPriority: Logic, covered by test_gamma.\n\n** Original"
          in new and "fetch_granules" not in new,
          "replacing a filled reason removes its continuation lines")

    first = new.split("\n", 1)
    emacs_save(form, "# -*- fill-column: 40 -*-\n" + first[1])
    e.run("git", "review-form", "priority", short_c, "A", "-m", long_reason)
    new = form.read_text()
    para = new[new.index("Priority: "):].split("\n\n")[0].split("\n")
    check(all(len(ln) <= 40 for ln in para) and len(para) > 3,
          "the fill-column on the -*- line sets the width")

    old_layout = new.replace(f"{link_c}\nPriority: ", f"{link_c}Priority: ")
    emacs_save(form, first[0] + "\n" + old_layout.split("\n", 1)[1])
    e.run("git", "review-form", "priority", short_c, "B", "-m",
          "Logic, covered by test_gamma.")
    new = form.read_text()
    check(f"{link_c}Priority: Logic, covered by test_gamma.\n\n** Original"
          in new, "a reason directly under the link (older forms) is "
          "replaced in place")
    emacs_save(form, text)
    e.run("git", "review-form", "priority", short_c, "B", "-m",
          "Logic, covered by test_gamma.")

    (e.root / "reason.txt").write_text("Rename only.\n\n")
    e.run("git", "review-form", "priority", short_b, "C", "-F",
          str(e.root / "reason.txt"))
    text = form.read_text()
    check("* TODO [#C] Add beta\n" in text and "Priority: Rename only.\n"
          in text, "priority -F reads the reason from a file")

    for args, what in [(["D", "-m", "x"], "an unknown tier"),
                       (["A", "-m", ""], "an empty reason"),
                       (["A", "-m", "one\ntwo"], "a two-line reason"),
                       (["A", "-m", "Priority: "], "a bare prefix"),
                       (["A", "-m", "x " * 30 + "* y"],
                        "a reason that wraps to a heading line")]:
        r = e.run("git", "review-form", "priority", short_a, *args, ok=False)
        check(r.returncode != 0 and form.read_text() == text,
              f"priority refuses {what}")
    r = e.run("git", "review-form", "priority", "zzzz", "A", "-m", "x",
              ok=False)
    check(r.returncode != 0 and form.read_text() == text,
          "priority refuses a bad sha")
    lf = lock(form)
    r = e.run("git", "review-form", "priority", short_a, "A", "-m", "x",
              ok=False)
    check(r.returncode != 0 and "unsaved changes" in r.stderr
          and form.read_text() == text,
          "priority refuses while the Emacs lockfile exists")
    lf.unlink()

    r = e.run("git", "review-form", "status")
    check(re.search(rf"^TODO\s+{short_c} \[#B\] Add gamma$", r.stdout, re.M)
          and re.search(rf"^TODO\s+{short_a} -\s+Add alpha$", r.stdout, re.M),
          "status prints the cookie in its own column, title without it")
    check("priorities: 1 B, 1 C, 1 unset" in r.stdout,
          "status counts tiers")

    # -- reviewer comment and reply -------------------------------------
    comment = (f"*** OPEN Rename beta\n"
               f"[[orgit-blob:~/repo::{B}/beta#1][beta:1]]\n"
               "Call it something clearer.\n")
    text = insert_after(text, "** Comments\n", comment,
                        subtree_start(text, B))
    emacs_save(form, text)
    r = e.run("git", "review-form", "status")
    check(re.search(rf"^\s+{short_b}/1\s+OPEN\s+Rename beta$", r.stdout, re.M)
          and "comments: 1 (1 OPEN)" in r.stdout, "status shows the comment")

    ino = form.stat().st_ino
    r = e.run("git", "review-form", "reply", f"{short_b}/1", "--author",
              "claude", "--state", "IMPLEMENTED", "-m",
              "Renamed to beta_mirror.\nSecond line.", str(form))
    check("Rename beta" in r.stdout, "reply prints the resolved title")
    new = form.read_text()
    check(form.stat().st_ino == ino, "reply writes on the same inode")
    m = re.search(
        r"^\*\*\* IMPLEMENTED Rename beta\n:LOGBOOK:\n(.*)\n:END:\n"
        rf"\[\[orgit-blob:~/repo::{B}/beta#1\]\[beta:1\]\]\n"
        r"Call it something clearer.\n"
        r"\*\*\*\* Response claude (\[[^\]]+\])\n:PROPERTIES:\n:AUTHOR: claude\n"
        r":END:\nRenamed to beta_mirror.\nSecond line.\n", new, re.M)
    check(m is not None, "reply flips the keyword, adds LOGBOOK and Response")
    check(re.fullmatch(STATE_RE % ('"IMPLEMENTED"', '"OPEN"      '),
                       m.group(1)) is not None,
          "LOGBOOK line has org's format with a weekday")
    check(m.group(1).endswith(m.group(2)), "log and Response share the stamp")
    rest = new.replace(m.group(0), "")
    check(rest == text.replace(comment, ""),
          "the rest of the file is byte-identical")

    text = new
    e.run("git", "review-form", "reply", f"{short_b}/1", "--author", "claude",
          "--state", "PUSHBACK", "-m", "On reflection, no.")
    new = form.read_text()
    log = re.search(r"Rename beta\n:LOGBOOK:\n(.*?):END:\n", new, re.S).group(1)
    check(re.match(STATE_RE % ('"PUSHBACK"  ', '"IMPLEMENTED"'), log)
          and len(log.splitlines()) == 2,
          "a second state change is prepended to LOGBOOK")
    check(new.count("**** Response claude") == 2
          and new.index("Second line.\n**** Response claude")
          < new.index("On reflection, no.\n"),
          "second Response follows the first")
    r = e.run("git", "review-form", "status")
    check("(last response: claude)" in r.stdout, "status names the responder")

    text = new
    r = e.run("git", "review-form", "reply", f"{short_b}/1", "--author",
              "claude", "--state", "REJECTED", "-m", "x", ok=False)
    check(r.returncode != 0 and form.read_text() == text,
          "REJECTED is refused without --as-reviewer")
    r = e.run("git", "review-form", "reply", f"{short_b}/1", "--author",
              "claude", "--state", "IMPLEMENTED", "-m", "* list", ok=False)
    check(r.returncode != 0 and form.read_text() == text,
          "a reply line that would read as a heading is refused")

    lf = lock(form)
    before = form.read_bytes()
    r = e.run("git", "review-form", "reply", f"{short_b}/1", "--author",
              "claude", "--state", "IMPLEMENTED", "-m", "x", ok=False)
    check(r.returncode != 0 and "unsaved changes" in r.stderr,
          "reply refuses while the Emacs lockfile exists")
    check(form.read_bytes() == before, "the refused form is byte-identical")
    check(os.path.lexists(lf), "the lockfile is left in place")
    lf.unlink()

    # -- cookie on a comment ------------------------------------------------
    text = form.read_text()
    text = insert_after(text, "** Comments\n",
                        "*** OPEN [#A] Check alpha\nIt drops data.\n",
                        subtree_start(text, A))
    emacs_save(form, text)
    r = e.run("git", "review-form", "status")
    check(re.search(rf"^\s+{short_a}/1\s+OPEN\s+\[#A\] Check alpha$",
                    r.stdout, re.M), "status shows a comment's cookie")
    r = e.run("git", "review-form", "reply", f"{short_a}/1", "--author",
              "claude", "--state", "IMPLEMENTED", "-m", "Fixed.")
    check("*** IMPLEMENTED [#A] Check alpha\n" in form.read_text(),
          "reply keeps a comment's cookie")

    # -- status from a subdirectory ----------------------------------------
    (repo / "sub").mkdir()
    r = e.run("git", "review-form", "status", cwd=repo / "sub")
    check("commits: 3 TODO" in r.stdout
          and re.search(rf"^\s+{short_b}/1\s+PUSHBACK\s+Rename beta",
                        r.stdout, re.M), "status works from a subdirectory")

    # -- fixup commit -----------------------------------------------------
    (repo / "beta").write_text("beta_mirror\n")
    e.git("commit", "-q", "-a", f"--fixup={B}")
    r = e.run("git", "review-form", "status")
    check("stale" not in r.stdout, "a fixup commit leaves no commit stale")
    r = e.run("git", "review-form", "reply", f"{short_b}/1", "--author",
              "claude", "--state", "IMPLEMENTED", "-m", "Done in a fixup.")
    check("Rename beta" in r.stdout, "reply still resolves after the fixup")

    # -- amend mid-review -------------------------------------------------
    e.git("reset", "-q", "--hard", "HEAD~1")
    e.git("commit", "-q", "--amend", "-m", "Add gamma, amended")
    r = e.run("git", "review-form", "status")
    stale = re.findall(r"^\S+\s+(\w+) .*\[stale\]$", r.stdout, re.M)
    check(stale == [short_c], "status flags the amended commit stale")

    # -- gate -------------------------------------------------------------
    text = form.read_text()
    emacs_save(form, re.sub(r"^\* TODO ", "* REVIEWED ", text, flags=re.M))
    e.run("git", "review-form", "reply", f"{short_b}/1", "--author", "tv",
          "--state", "REJECTED", "--as-reviewer", "-m", "Fine as is.")
    r = e.run("git", "review-form", "status", "--gate", ok=False)
    check(r.returncode == 0, "status --gate exits 0 once everything settles")


if __name__ == "__main__":
    sys.exit(main())
