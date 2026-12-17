#!/usr/bin/env python3
"""End-to-end test of git-review-scratch and git-review-form.

Builds a throwaway repo under $TMPDIR with its own HOME and git config,
puts both tools on PATH, and walks the whole review flow: generate the
form, set priorities, file a comment, reply, answer with a fixup commit,
check that an amend mid-review shows up as a stale commit, and remap the
form across a rewrite.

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

    # -- revise -----------------------------------------------------------
    revise = ("git", "review-form", "revise")
    msg = ("Add beta, renamed\n\n* starts with a star\n#+not a keyword\n"
           ", comma\n\nTrailer: kept\n\n\n")
    (e.root / "msg.txt").write_text(msg)
    r = e.run(*revise, short_b, "--author", "claude", "-F",
              str(e.root / "msg.txt"))
    check("wrote Revised message" in r.stdout and "Add beta" in r.stdout,
          "revise prints what it wrote and the subject")
    check(form.stat().st_ino == ino, "revise writes on the same inode")
    new = form.read_text()
    m = re.search(r"\*\* Revised message\n:PROPERTIES:\n:AUTHOR: claude\n"
                  r":DIGEST: [0-9a-f]{40}\n:END:\n", new)
    check(m is not None, "revise records author and digest in a drawer")
    body = ("#+begin_example\nAdd beta, renamed\n\n"
            ",* starts with a star\n,#+not a keyword\n,, comma\n\n"
            "Trailer: kept\n#+end_example\n")
    check(new[m.end():].startswith(body)
          and new.replace(m.group(0)[len("** Revised message\n"):] + body,
                          "#+begin_example\n#+end_example\n") == text,
          "revise fills only drawer and block, org-escaped, trailing blank "
          "lines dropped")
    r = e.run("git", "review-form", "status")
    check(re.search(rf"^TODO\s+{short_b} .*Add beta  \[revised: claude\]$",
                    r.stdout, re.M), "status names who wrote the message")

    r = e.run(*revise, short_b, "--author", "claude", "-m", "Other", ok=False)
    check(r.returncode != 0 and "--replace" in r.stderr
          and form.read_text() == new,
          "revise refuses its own message without --replace")
    r = e.run(*revise, short_b, "--author", "claude", "--replace", "-m",
              "Other\n\nBody.")
    new = form.read_text()
    check("replaced Revised message" in r.stdout
          and "#+begin_example\nOther\n\nBody.\n#+end_example\n" in new
          and new.count(":DIGEST:") == 1,
          "revise --replace overwrites its own message, one digest")
    emacs_save(form, new.replace("Body.\n#+end", "Body.   \n#+end"))
    r = e.run(*revise, short_b, "--author", "claude", "--replace", "-m",
              "Third")
    check(r.returncode == 0, "trailing whitespace from a save is not an edit")

    hand = form.read_text().replace("#+begin_example\nThird\n",
                                    "#+begin_example\nMine now\n")
    emacs_save(form, hand)
    r = e.run("git", "review-form", "status")
    check(re.search(rf"^TODO\s+{short_b} .*\[revised: by hand\]$",
                    r.stdout, re.M), "status flags a hand-edited message")
    r = e.run(*revise, short_b, "--author", "claude", "--replace", "-m", "x",
              ok=False)
    check(r.returncode != 0 and "--replace-edited" in r.stderr
          and form.read_text() == hand,
          "revise --replace refuses a hand-edited message")
    scratch = re.sub(r"(Add alpha\n(?:.*\n)*?\*\* Revised message\n"
                     r"#\+begin_example\n)", r"\1Alpha, by hand\n", hand,
                     count=1)
    check(scratch != hand, "test setup: a hand-written block on alpha")
    emacs_save(form, scratch)
    r = e.run(*revise, short_a, "--author", "claude", "--replace", "-m", "x",
              ok=False)
    check(r.returncode != 0 and form.read_text() == scratch,
          "revise --replace refuses a message written by hand")
    r = e.run(*revise, short_b, "--author", "claude", "--replace-edited",
              "-m", "Told to")
    check("replaced hand-edited" in r.stdout
          and "#+begin_example\nTold to\n#+end_example\n" in form.read_text(),
          "revise --replace-edited overwrites a hand-edited message")

    for args, what in [(["-m", ""], "an empty message"),
                       (["-m", "\nSubject"], "a leading blank line")]:
        r = e.run(*revise, short_c, "--author", "claude", *args, ok=False)
        check(r.returncode != 0, f"revise refuses {what}")
    lf = lock(form)
    r = e.run(*revise, short_c, "--author", "claude", "-m", "x", ok=False)
    check(r.returncode != 0 and "unsaved changes" in r.stderr,
          "revise refuses while the Emacs lockfile exists")
    lf.unlink()
    emacs_save(form, text)

    # -- reviewer comment and reply -------------------------------------
    comment = (f"*** OPEN Rename beta\n"
               f"[[orgit-blob:~/repo::{B}/beta#1][beta:1]]\n"
               "Call it something clearer.\n")
    text = insert_after(text, "** Comments\n", comment,
                        subtree_start(text, B))
    emacs_save(form, text)
    r = e.run("git", "review-form", "status")
    check(re.search(rf"^\s+{short_b}:1\s+OPEN\s+Rename beta$", r.stdout, re.M)
          and "comments: 1 (1 OPEN)" in r.stdout, "status shows the comment")

    ino = form.stat().st_ino
    r = e.run("git", "review-form", "reply", f"{short_b}:1", "--author",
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
    # The pre-colon `<sha>/<n>` spelling still resolves.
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
    r = e.run("git", "review-form", "reply", f"{short_b}:1", "--author",
              "claude", "--state", "REJECTED", "-m", "x", ok=False)
    check(r.returncode != 0 and form.read_text() == text,
          "REJECTED is refused without --as-reviewer")
    r = e.run("git", "review-form", "reply", f"{short_b}:1", "--author",
              "claude", "--state", "IMPLEMENTED", "-m", "* list", ok=False)
    check(r.returncode != 0 and form.read_text() == text,
          "a reply line that would read as a heading is refused")

    lf = lock(form)
    before = form.read_bytes()
    r = e.run("git", "review-form", "reply", f"{short_b}:1", "--author",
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
    check(re.search(rf"^\s+{short_a}:1\s+OPEN\s+\[#A\] Check alpha$",
                    r.stdout, re.M), "status shows a comment's cookie")
    r = e.run("git", "review-form", "reply", f"{short_a}:1", "--author",
              "claude", "--state", "IMPLEMENTED", "-m", "Fixed.")
    check("*** IMPLEMENTED [#A] Check alpha\n" in form.read_text(),
          "reply keeps a comment's cookie")

    # -- status from a subdirectory ----------------------------------------
    (repo / "sub").mkdir()
    r = e.run("git", "review-form", "status", cwd=repo / "sub")
    check("commits: 3 TODO" in r.stdout
          and re.search(rf"^\s+{short_b}:1\s+PUSHBACK\s+Rename beta",
                        r.stdout, re.M), "status works from a subdirectory")

    # -- fixup commit -----------------------------------------------------
    (repo / "beta").write_text("beta_mirror\n")
    e.git("commit", "-q", "-a", f"--fixup={B}")
    r = e.run("git", "review-form", "status")
    check("stale" not in r.stdout, "a fixup commit leaves no commit stale")
    r = e.run("git", "review-form", "reply", f"{short_b}:1", "--author",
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
    e.run("git", "review-form", "reply", f"{short_b}:1", "--author", "tv",
          "--state", "REJECTED", "--as-reviewer", "-m", "Fine as is.")
    r = e.run("git", "review-form", "status", "--gate", ok=False)
    check(r.returncode == 0, "status --gate exits 0 once everything settles")

    test_remap(e)


def rebase(e, script):
    """Run a non-interactive `git rebase -i master` with a sed todo edit."""
    env = dict(e.env, GIT_SEQUENCE_EDITOR=f"sed -i.bak -e '{script}'")
    r = subprocess.run(["git", "rebase", "-i", "master"], cwd=e.repo, env=env,
                       text=True, stdout=subprocess.PIPE,
                       stderr=subprocess.STDOUT)
    if r.returncode != 0:
        raise AssertionError(f"rebase failed:\n{r.stdout}")


def test_remap(e):
    repo = e.repo
    e.git("checkout", "-q", "master")
    e.git("checkout", "-q", "-b", "remap")
    lines = [f"{n}\n" for n in range(1, 61)]

    def edit(n, value, message):
        lines[n - 1] = f"{value}\n"
        return e.commit("data", "".join(lines), message)

    c1 = edit(5, "five", "One")
    c2 = edit(7, "seven", "Two")
    c3 = edit(30, "thirty", "Three")
    c4 = edit(40, "forty", "Four")
    c5 = edit(50, "fifty", "Five")
    form = repo / ".git" / "review" / "remap.org"
    e.run("git", "review-scratch")
    e.run("git", "review-form", "priority", c3[:7], "A", "-m", "risky")
    e.run("git", "review-form", "priority", c4[:7], "B", "-m", "middling")

    text = form.read_text()
    for sha, title in ((c1, "On one"), (c2, "On two"), (c3, "On three"),
                       (c4, "On four")):
        text = insert_after(text, "** Comments\n",
                            f"*** OPEN {title}\nBody of {title}.\n",
                            subtree_start(text, sha))
    # Listed first under Four, so On four's number changes when it moves.
    text = insert_after(text, "** Comments\n",
                        "*** REJECTED Not four\nBody of Not four.\n",
                        subtree_start(text, c4))
    text = text.replace("Body of On four.\n", "Body of On four.\n"
                        "**** Response tv\nA reply on four.\n")
    text = insert_after(text, "** Revised message\n#+begin_example\n",
                        "Four, better.\n", subtree_start(text, c4))
    text = text.replace("* TODO [#A] Three", "* REVIEWED [#A] Three")
    emacs_save(form, text)
    inode = form.stat().st_ino

    r = e.run("git", "review-form", "remap")
    check("nothing to remap" in r.stdout and form.read_text() == text,
          "remap with nothing stale leaves the form alone")

    # Fold Two into One, reword Five, and change Four's content; Three
    # only gets a new hash.
    rebase(e, "2s/^pick/fixup/;4s/^pick/edit/")
    lines[39] = "forty!\n"
    (repo / "data").write_text("".join(lines).replace("fifty\n", "50\n"))
    e.git("commit", "-q", "-a", "--amend", "--no-edit")
    e.git("rebase", "--continue")
    e.git("commit", "-q", "--amend", "-m", "Five, reworded")
    new_five, new_four, new_three, new_one = (
        e.git("rev-list", "master..HEAD").split())
    (repo / "data").write_text("".join(lines).replace("1\n", "one\n", 1))
    e.git("commit", "-q", "-a", f"--fixup={new_one}")

    before = form.read_text()
    r = e.run("git", "review-form", "remap", "-n")
    check(f"dropped  {c1[:7]} under {new_one[:7]}, nothing to archive"
          in r.stdout
          and f"archived {c2[:7]} at document level" in r.stdout
          and f"archived {c4[:7]} under {new_four[:7]}" in r.stdout
          and f"rehashed {c3[:7]} -> {new_three[:7]}" in r.stdout
          and f"rehashed {c5[:7]} -> {new_five[:7]}" in r.stdout
          and f"moved    {c4[:7]}:2 -> {new_four[:7]}:1  On four" in r.stdout
          and f"moved    {c1[:7]}:1 -> {new_one[:7]}:1  On one" in r.stdout
          and f"moved    {c4[:7]}:1" not in r.stdout,
          "remap -n reports each commit's outcome")
    check(f"warning  {c4[:7]} has a Revised message" in r.stdout
          and f"warning  {c1[:7]}" not in r.stdout,
          "remap -n warns of a non-empty archived Revised message")
    check(form.read_text() == before, "remap -n writes nothing")

    lf = lock(form)
    r = e.run("git", "review-form", "remap", ok=False)
    check(r.returncode != 0 and "unsaved changes" in r.stderr
          and form.read_text() == before,
          "remap refuses while the Emacs lockfile exists")
    lf.unlink()

    e.run("git", "review-form", "remap")
    new = form.read_text()
    check(form.stat().st_ino == inode, "remap keeps the inode")
    heads = re.findall(r"^\* (.*)$", new, re.M)
    check(heads == ["Branch notes", "TODO Five, reworded",
                    "TODO Four", "REVIEWED [#A] Three", "TODO One", "Archive"],
          "top-level headings follow the branch, Archive last")
    check("fixup!" not in new, "a pending fixup gets no heading")
    head = e.git("rev-parse", "HEAD")
    check(f":HEAD: {head}\n" in new, "remap updates :HEAD:")

    i = new.index(f":COMMIT: {new_three}\n")
    check(f"::{new_three}][" in new[i:i + 200]
          and "*** OPEN On three\n" in new[i:new.index("* TODO One")]
          and c3 not in new, "a rehashed commit keeps its subtree")
    check(f":COMMIT: {new_five}\n" in new, "a reword rehashes the commit")

    i = new.index(f":COMMIT: {new_four}\n")
    sub_ = new[i:new.index("* REVIEWED [#A] Three")]
    live_, archived_ = sub_.split("\n** Archive\n")
    check("*** TODO [#B] Four\n" in archived_
          and f":COMMIT: {c4}\n" in archived_ and ":ARCHIVED: [" in archived_
          and "Priority: middling" in archived_,
          "a changed commit's old subtree is archived under the new heading")
    check("** Comments\n\n*** OPEN On four\nBody of On four.\n"
          "**** Response tv\nA reply on four.\n" in live_
          and "On four" not in archived_,
          "a live comment moves to the new heading's Comments, responses too")
    check("***** REJECTED Not four\n" in archived_ and "Not four" not in live_,
          "a REJECTED comment stays in the Archive")
    check("Four, better." in archived_ and "Four, better." not in live_,
          "a Revised message stays in the Archive")
    check("* TODO Four\n" in new, "the replacement heading has no cookie")
    i = new.index(f":COMMIT: {new_one}\n")
    check("** Archive" not in new[i:new.index("\n* Archive\n")]
          and c1 not in new,
          "a replaced commit with nothing reviewed is dropped, not archived")

    i = new.index("\n* Archive\n")
    check("** TODO Two\n" in new[i:] and "**** OPEN On two\n" in new[i:],
          "a commit with no replacement goes to the document-level Archive")

    r = e.run("git", "review-form", "status")
    check("stale" not in r.stdout, "remap clears stale")
    check(re.search(rf"^\s+{new_four[:7]}:1\s+OPEN\s+On four", r.stdout, re.M),
          "status lists a moved comment under the new commit")
    check(re.search(rf"^\s+{c4[:7]}:1\s+REJECTED\s+Not four$", r.stdout, re.M)
          and re.search(rf"^\s+{c2[:7]}:1\s+OPEN\s+On two$", r.stdout, re.M),
          "status lists archived comments under their old addresses")
    check("comments: 5 (4 OPEN, 1 REJECTED)" in r.stdout,
          "status counts archived comments")
    check("commits: 1 REVIEWED, 3 TODO" in r.stdout,
          "archived commits are not counted as commits under review")

    text = re.sub(r"^\* TODO ", "* REVIEWED ", new, flags=re.M)
    emacs_save(form, text)
    e.run("git", "review-form", "reply", f"{new_three[:7]}:1", "--author",
          "tv", "--state", "REJECTED", "--as-reviewer", "-m", "x")
    r = e.run("git", "review-form", "reply", f"{new_four[:7]}:1", "--author",
              "claude", "--state", "IMPLEMENTED", "-m", "Done.")
    check("On four" in r.stdout, "reply resolves a moved comment's new address")
    live_ = form.read_text().split("\n** Archive\n")[0]
    check("**** Response claude" in live_,
          "a reply lands under the moved comment, outside the Archive")
    e.run("git", "review-form", "reply", f"{new_one[:7]}:1", "--author",
          "claude", "--state", "IMPLEMENTED", "-m", "Done.")
    r = e.run("git", "review-form", "reply", f"{c2[:7]}:1", "--author", "tv",
              "--state", "OPEN", "--as-reviewer", "-m", "Still.")
    check("On two" in r.stdout, "reply resolves an archived address")
    check("***** Response tv" in form.read_text().split("\n* Archive\n")[1],
          "a reply nests under the archived comment")
    r = e.run("git", "review-form", "status", "--gate", ok=False)
    check(r.returncode == 1, "--gate holds on an archived OPEN comment")
    r = e.run("git", "review-form", "priority", c4[:7], "A", "-m", "x", ok=False)
    check(r.returncode != 0, "priority refuses an archived commit")

    # A second rewrite keeps the first round's archive.
    e.git("reset", "-q", "--hard", new_five)
    rebase(e, "1s/^pick/edit/")
    text = (repo / "data").read_text().replace("10\n", "ten\n", 1)
    (repo / "data").write_text(text)
    e.git("commit", "-q", "-a", "--amend", "-m", "One, renamed")
    e.git("rebase", "--continue")
    r = e.run("git", "review-form", "remap")
    check("added" in r.stdout and "One, renamed" in r.stdout,
          "a commit with no predecessor gets a fresh heading")
    new = form.read_text()
    check(new.count("\n* Archive\n") == 1 and "** REVIEWED One\n" in new
          and "** TODO Two\n" in new,
          "a later remap appends to the existing Archive")
    r = e.run("git", "review-form", "status")
    check(re.search(rf"^\s+{new_one[:7]}:1\s+IMPLEMENTED\s+On one",
                    r.stdout, re.M),
          "a comment on a commit with no successor stays archived")

    # A form archived before comments moved is repaired with nothing stale.
    four = e.git("log", "-1", "--format=%H", "--grep=^Four$")
    text = form.read_text()
    text = insert_after(text, "**** Comments\n",
                        "***** OPEN Late\nBody of Late.\n",
                        subtree_start(text, c4))
    emacs_save(form, text)
    r = e.run("git", "review-form", "remap", "-n")
    check(f"moved    {c4[:7]}:1 -> {four[:7]}:2  Late" in r.stdout
          and form.read_text() == text,
          "remap -n plans a repair and writes nothing")
    e.run("git", "review-form", "remap")
    live_, archived_ = form.read_text().split(f":COMMIT: {four}\n")[1].split(
        "\n** Archive\n", 1)
    check("*** OPEN Late\n" in live_
          and live_.index("On four") < live_.index("Late")
          and "***** OPEN Late" not in archived_,
          "remap lifts a live comment from an existing nested Archive")
    r = e.run("git", "review-form", "remap")
    check("nothing to remap" in r.stdout, "a repaired form needs no second pass")

    # Rewriting Four again keeps its Archive one level deep, oldest first.
    def change_four(value):
        rebase(e, "/ Four$/s/^pick/edit/")
        data = (repo / "data").read_text()
        (repo / "data").write_text(re.sub(r"(?m)^forty!*$", value, data))
        e.git("commit", "-q", "-a", "--amend", "--no-edit")
        e.git("rebase", "--continue")
        return e.git("log", "-1", "--format=%H", "--grep=^Four$")

    def archive_of(text, sha):
        i = text.index(f":COMMIT: {sha}\n")
        a = text.index("\n** Archive\n", i) + len("\n** Archive\n")
        return text[a:text.index("\n* ", a) + 1]

    four2 = change_four("forty!!")
    r = e.run("git", "review-form", "remap")
    check(f"archived {four[:7]} under {four2[:7]}" in r.stdout,
          "a REVIEWED commit with comments is archived")
    arch = archive_of(form.read_text(), four2)
    heads = re.findall(r"^(\*+ .*Four)$", arch, re.M)
    check(heads == ["*** TODO [#B] Four", "*** REVIEWED Four"]
          and "**** Archive" not in arch,
          "a second archive of one heading sits beside the first, oldest first")

    flat = form.read_text()
    four3 = change_four("forty!!!")
    r = e.run("git", "review-form", "remap")
    check(f"dropped  {four2[:7]} under {four3[:7]}, nothing to archive"
          in r.stdout, "a rewrite with nothing new under the heading adds "
          "no archive entry")
    flat = form.read_text()
    check(archive_of(flat, four3) == arch,
          "the Archive carries over unchanged when nothing new is archived")

    # A form archived under the nesting rule is flattened with nothing stale.
    a = flat.index(arch)
    j = arch.index("*** REVIEWED Four")
    older = re.sub(r"(?m)^(\*+ )", r"**\1", arch[:j])
    legacy = (flat[:a] + arch[j:].rstrip("\n") + "\n\n**** Archive\n\n"
              + older + flat[a + len(arch):])
    emacs_save(form, legacy)
    r = e.run("git", "review-form", "remap")
    check(f"flattened {c4[:7]} under {four3[:7]}" in r.stdout
          and form.read_text() == flat,
          "remap flattens a nested Archive left by an earlier remap")
    r = e.run("git", "review-form", "remap")
    check("nothing to remap" in r.stdout, "a flattened form needs no second pass")


if __name__ == "__main__":
    sys.exit(main())
