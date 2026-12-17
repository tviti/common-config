#!/usr/bin/env python3
"""Read and edit the org review form written by `git review-scratch`.

Installed on PATH as `git-review-form`, so it runs as `git review-form`.
`reply` answers a reviewer's comment; `priority` sets a commit heading's
org priority cookie ([#A] most attention to [#C] least) and the
"Priority: <reason>" paragraph under its orgit-rev link, filled to the
form's fill-column. `revise` writes a commit's complete new message into its
Revised message block verbatim, org-escaped, and records its author and a
digest of the block in the heading's property drawer. A block that still
matches the digest is the responder's and needs --replace to overwrite; any
other non-empty block was written or edited by hand and needs
--replace-edited. `remap` brings the form back in line with the branch
after a rewrite: a commit whose changed lines survive keeps its subtree under
the new hash; a commit with the same subject but other changes gets a fresh
heading with the old subtree under its Archive subheading, minus the comments
that are not REJECTED, which move to the fresh heading's Comments and take its
`<short sha>:<n>` addresses; anything else goes under a document-level Archive
heading, comments included. An old subtree with nothing left in it (not
REVIEWED, no comments, empty Revised message) is dropped rather than archived,
and every Archive holds its entries one level deep, oldest first. `status` and
`reply` still reach archived comments at `<old short sha>:<n>`.

Every edit is a line-range splice on the file's original text; nothing is
re-serialized, so the reviewer's formatting survives untouched. Every write
refuses while Emacs holds its lockfile (`.#<name>`, present exactly while
the buffer has unsaved changes), never removes that lockfile, and overwrites
the file in place so the inode Emacs' auto-revert watches stays the same.
"""

import argparse
import hashlib
import os
import re
import subprocess
import sys
import textwrap
import time
from pathlib import Path

DEFAULT_KEYWORDS = [
    "TODO", "REVIEWED",
    "OPEN", "PUSHBACK", "IMPLEMENTED", "MODIFIED", "REJECTED",
]
COMMIT_PENDING = {"TODO"}
COMMENT_PENDING = {"OPEN", "PUSHBACK"}
COMMENT_STATES = {"OPEN", "PUSHBACK", "IMPLEMENTED", "MODIFIED", "REJECTED"}
# States only the reviewer may set.
REVIEWER_STATES = {"OPEN", "REJECTED"}
WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
# Emacs' default, for a form without a fill-column on its -*- line.
DEFAULT_FILL_COLUMN = 70


class Refused(Exception):
    """A precondition failed; the message says which."""


# ---------------------------------------------------------------- git


def git(*args):
    r = subprocess.run(["git", *args], text=True, stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE)
    if r.returncode != 0:
        raise Refused(f"git {' '.join(args)} failed: {r.stderr.strip()}")
    return r.stdout.strip()


def git_dir():
    return Path(git("rev-parse", "--absolute-git-dir"))


def review_dir():
    return git_dir() / "review"


def current_branch():
    return git("rev-parse", "--abbrev-ref", "HEAD")


def form_path(branch=None):
    return review_dir() / f"{branch or current_branch()}.org"


def range_shas(base):
    if not base or base == "(root commit)":
        out = git("rev-list", "HEAD")
    else:
        out = git("rev-list", f"{base}..HEAD")
    return out.split()


# ---------------------------------------------------------------- files


def lockfile_for(path):
    path = Path(path)
    return path.parent / f".#{path.name}"


def is_locked(path):
    # Emacs' lockfile is a dangling symlink; exists() would miss it.
    return os.path.lexists(lockfile_for(path))


def read_text(path):
    with open(path, "r", encoding="utf-8", newline="") as f:
        return f.read()


def check_unlocked(path):
    if is_locked(path):
        raise Refused(
            f"{path} has unsaved changes in Emacs ({lockfile_for(path)} "
            "exists); save the buffer and retry")


def write_in_place(path, text, expected=None):
    """Overwrite path with text on the same inode.

    Refuses while the Emacs lockfile exists, and, when expected is given,
    if the file changed since it was read.
    """
    check_unlocked(path)
    with open(path, "r+", encoding="utf-8", newline="") as f:
        if expected is not None and f.read() != expected:
            raise Refused(f"{path} changed while being edited; retry")
        f.seek(0)
        f.truncate()
        f.write(text)


def org_timestamp(t=None):
    lt = time.localtime(t)
    return time.strftime(f"[%Y-%m-%d {WEEKDAYS[lt.tm_wday]} %H:%M]", lt)


# ---------------------------------------------------------------- parser

HEADING_RE = re.compile(r"^(\*+) (.*?)[ \t]*$")
PRIORITY_RE = re.compile(r"\[#([A-Z0-9]+)\](?:[ \t]+|$)")
PLANNING_RE = re.compile(r"^\s*(SCHEDULED|DEADLINE|CLOSED):")
PROP_RE = re.compile(r"^\s*:([^:\s]+):[ \t]*(.*?)[ \t]*$")
FILL_COLUMN_RE = re.compile(r"-\*-.*?\bfill-column:[ \t]*(\d+)")
# Lines that end an org paragraph besides a blank line.
PARA_END_RE = re.compile(r"^\s*(:|#\+|\*+ )")
PRIORITY_TIERS = ("A", "B", "C")
REASON_PREFIX = "Priority: "
ARCHIVE = "Archive"
# Fixups await folding, so they are not commits under review.
FIXUP_RE = re.compile(r"(fixup|squash|amend)! ")
ORGIT_REV_RE = re.compile(r"^(\[\[orgit-rev:.*::)[0-9a-fA-F]+(\]\[)"
                          r"[0-9a-fA-F]+(\]\].*)$", re.S)


class Node:
    def __init__(self, level, keyword, title, start, priority=None):
        self.level = level
        self.keyword = keyword
        self.priority = priority    # cookie letter, e.g. "A", or None
        self.title = title          # without keyword or cookie
        self.start = start          # index of the heading line
        self.end = None             # exclusive end of the whole subtree
        self.section_end = None     # exclusive end before the first child
        self.children = []
        self.parent = None
        self.props = {}             # name -> (value, line index)
        self.props_end = None       # index just past :END:, or None
        self.planning_end = start + 1

    def prop(self, name, default=None):
        v = self.props.get(name.upper())
        return v[0] if v else default

    def child(self, title):
        for c in self.children:
            if c.title == title and c.keyword is None:
                return c
        return None

    def walk(self):
        """This node and every heading below it."""
        yield self
        for c in self.children:
            yield from c.walk()

    def heading(self, keyword=None, priority=None, nl="\n"):
        """The heading line, with keyword and cookie overridden if given."""
        parts = ["*" * self.level, keyword or self.keyword,
                 f"[#{priority or self.priority}]"
                 if priority or self.priority else None, self.title]
        return " ".join(p for p in parts if p).rstrip() + nl


class Form:
    def __init__(self, path, text=None):
        self.path = Path(path)
        self.text = read_text(path) if text is None else text
        self.lines = self.text.splitlines(keepends=True)
        self.keywords = self._keywords()
        self.root = Node(0, None, "", -1)
        self._parse()

    def fill_column(self):
        """fill-column from the -*- line, which Emacs reads only on line 1."""
        m = FILL_COLUMN_RE.search(self.lines[0]) if self.lines else None
        return int(m.group(1)) if m else DEFAULT_FILL_COLUMN

    def _keywords(self):
        found = []
        for ln in self.lines:
            m = re.match(r"^#\+(?:SEQ_|TYP_)?TODO:(.*)$", ln.rstrip("\n"),
                         re.IGNORECASE)
            if m:
                for tok in m.group(1).split():
                    if tok != "|":
                        found.append(re.sub(r"\(.*\)$", "", tok))
        return set(found or DEFAULT_KEYWORDS)

    def _parse(self):
        stack = [self.root]
        n = len(self.lines)
        for i, raw in enumerate(self.lines):
            m = HEADING_RE.match(raw.rstrip("\r\n"))
            if not m:
                continue
            level = len(m.group(1))
            rest = m.group(2)
            parts = rest.split(None, 1)
            keyword = None
            if parts and parts[0] in self.keywords:
                keyword = parts[0]
                rest = parts[1] if len(parts) > 1 else ""
            priority = None
            pm = PRIORITY_RE.match(rest)
            if pm:
                priority = pm.group(1)
                rest = rest[pm.end():]
            node = Node(level, keyword, rest, i, priority)
            while stack[-1].level >= level:
                done = stack.pop()
                done.end = i
            parent = stack[-1]
            if parent.section_end is None:
                parent.section_end = i
            node.parent = parent
            parent.children.append(node)
            stack.append(node)
        for node in stack:
            node.end = n
        self._finish(self.root, n)

    def _finish(self, node, n):
        if node.section_end is None:
            node.section_end = node.end if node.level else n
        if node.level:
            self._read_props(node)
        for c in node.children:
            self._finish(c, n)

    def _read_props(self, node):
        i = node.start + 1
        if i < node.section_end and PLANNING_RE.match(self.lines[i]):
            i += 1
        node.planning_end = i
        if i < node.section_end and self.lines[i].strip() == ":PROPERTIES:":
            j = i + 1
            while j < node.section_end:
                s = self.lines[j].strip()
                if s == ":END:":
                    node.props_end = j + 1
                    break
                m = PROP_RE.match(self.lines[j].rstrip("\r\n"))
                if m:
                    node.props[m.group(1).upper()] = (m.group(2), j)
                j += 1

    # -- structure ------------------------------------------------------

    def branch_notes(self):
        for c in self.root.children:
            if c.title == "Branch notes":
                return c
        return None

    def commits(self):
        return [c for c in self.root.children if c.prop("COMMIT")]

    def archive(self):
        """The document-level Archive heading, if there is one."""
        for c in self.root.children:
            if c.title == ARCHIVE and c.keyword is None:
                return c
        return None

    def archived(self, under=None):
        """Commit subtrees below an Archive heading, at any depth."""
        found = []

        def visit(node, inside):
            for c in node.children:
                if inside and c.prop("COMMIT"):
                    found.append(c)
                visit(c, inside or (c.title == ARCHIVE and c.keyword is None))

        visit(under or self.root, False)
        return found

    def comments(self, commit):
        box = commit.child("Comments")
        return box.children if box else []

    def note_comments(self):
        notes = self.branch_notes()
        if not notes:
            return []
        return [c for c in notes.children if c.keyword in COMMENT_STATES]

    def last_response_author(self, comment):
        author = None
        for c in comment.children:
            words = c.title.split()
            if words and words[0] == "Response":
                author = c.prop("AUTHOR") or (words[1] if len(words) > 1
                                              else None)
        return author

    def find_commit(self, key, archived=False):
        """The commit subtree whose :COMMIT: starts with key."""
        if not re.fullmatch(r"[0-9a-fA-F]{4,40}", key):
            raise Refused(f"bad commit {key!r}; want a (short) sha")
        key = key.lower()
        pool = self.commits() + (self.archived() if archived else [])
        hits = [c for c in pool if c.prop("COMMIT").lower().startswith(key)]
        if not hits:
            raise Refused(f"no commit {key} in {self.path}")
        if len(hits) > 1:
            raise Refused(f"{key} is ambiguous in {self.path}")
        return hits[0]

    def resolve(self, addr):
        """Map `<short sha>:<n>` or `notes:<n>` to (commit, comment).

        The colon keeps an address from reading as a slash command when it
        is quoted in a Claude Code prompt; the older `/` is still accepted.
        """
        m = re.fullmatch(r"([0-9a-fA-F]{4,40}|notes)[:/](\d+)", addr)
        if not m:
            raise Refused(f"bad address {addr!r}; want <short sha>:<n>")
        key, n = m.group(1).lower(), int(m.group(2))
        if key == "notes":
            commit, comments = self.branch_notes(), self.note_comments()
        else:
            commit = self.find_commit(key, archived=True)
            comments = self.comments(commit)
        if not 1 <= n <= len(comments):
            raise Refused(f"{addr}: {len(comments)} comment(s) there")
        return commit, comments[n - 1]


def splice(lines, edits):
    """Apply (index, delete_count, new_lines) edits, bottom-up.

    Edits at the same index are applied in reverse order of listing, so
    the first-listed edit's lines end up first in the file.
    """
    out = list(lines)
    order = sorted(range(len(edits)), key=lambda k: (edits[k][0], k),
                   reverse=True)
    for k in order:
        idx, count, new = edits[k]
        if idx == len(out) and out and not out[-1].endswith("\n"):
            out[-1] += "\n"
        out[idx:idx + count] = new
    return "".join(out)


def line_end(line):
    return line[len(line.rstrip("\r\n")):] or "\n"


def read_body(a):
    """The -m / -F text as lines, trailing blank lines dropped."""
    if a.file is not None:
        text = sys.stdin.read() if a.file == "-" else read_text(a.file)
    else:
        text = a.message
    body = text.splitlines()
    while body and not body[-1].strip():
        body.pop()
    return body


def default_form(arg):
    p = Path(arg) if arg else form_path()
    if not p.is_file():
        raise Refused(f"no review form at {p}; run `git review-scratch`")
    return p


# ---------------------------------------------------------------- commands


def cmd_path(a):
    print(form_path(a.branch))


def short(sha):
    return sha[:7]


def cmd_status(a):
    form = Form(default_form(a.form))
    notes = form.branch_notes()
    base = notes.prop("BASE") if notes else None
    in_range = set(range_shas(base))
    commit_counts, comment_counts, priority_counts = {}, {}, {}
    pending = False

    def show_comments(prefix, comments):
        nonlocal pending
        for n, c in enumerate(comments, 1):
            kw = c.keyword or "-"
            comment_counts[kw] = comment_counts.get(kw, 0) + 1
            pending |= kw in COMMENT_PENDING
            who = form.last_response_author(c)
            tail = f"  (last response: {who})" if who else ""
            cookie = f"[#{c.priority}] " if c.priority else ""
            print(f"    {prefix}:{n:<3} {kw:<11} {cookie}{c.title}{tail}")

    def show_archived(commits):
        for c in commits:
            sha = c.prop("COMMIT")
            cookie = f"[#{c.priority}] " if c.priority else ""
            print(f"  archived {short(sha)} {cookie}{c.title}")
            show_comments(short(sha), form.comments(c))

    if form.note_comments():
        print("Branch notes")
        show_comments("notes", form.note_comments())
    for c in form.commits():
        sha = c.prop("COMMIT")
        kw = c.keyword or "-"
        commit_counts[kw] = commit_counts.get(kw, 0) + 1
        pending |= kw in COMMIT_PENDING
        flags = []
        if sha not in in_range:
            flags.append("stale")
        rev = revision_state(form, c)
        if rev:
            flags.append(f"revised: {'by hand' if rev == 'hand' else rev}")
        suffix = f"  [{', '.join(flags)}]" if flags else ""
        pri = c.priority or "unset"
        priority_counts[pri] = priority_counts.get(pri, 0) + 1
        cookie = f"[#{c.priority}]" if c.priority else "-"
        print(f"{kw:<9} {short(sha)} {cookie:<4} {c.title}{suffix}")
        show_comments(short(sha), form.comments(c))
        show_archived(form.archived(c))
    if form.archive() and form.archived():
        print("Archive")
        show_archived([c for c in form.archived()
                       if c in set(form.archive().walk())])

    def fmt(counts):
        return ", ".join(f"{v} {k}" for k, v in sorted(counts.items())) or "0"

    ncomments = sum(comment_counts.values())
    print(f"\ncommits: {fmt(commit_counts)}")
    print(f"priorities: {fmt(priority_counts)}")
    print(f"comments: {ncomments}" +
          (f" ({fmt(comment_counts)})" if ncomments else ""))
    if a.gate and pending:
        return 1
    return 0


def state_line(new, old, ts):
    return "- State %-12s from %-12s %s\n" % (
        f'"{new}"', f'"{old}"' if old else '""', ts)


def cmd_reply(a):
    path = default_form(a.form)
    state = a.state.upper()
    if state not in COMMENT_STATES:
        raise Refused(f"unknown state {a.state}; one of "
                      f"{', '.join(sorted(COMMENT_STATES))}")
    if state in REVIEWER_STATES and not a.as_reviewer:
        raise Refused(f"{state} is the reviewer's to set; pass --as-reviewer "
                      "if you are the reviewer")
    body = read_body(a)
    if not body:
        raise Refused("empty reply")
    for n, ln in enumerate(body, 1):
        if HEADING_RE.match(ln):
            raise Refused(f"reply line {n} starts with '*', which org reads "
                          "as a heading; use '-' for list items")

    check_unlocked(path)
    form = Form(path)
    _, c = form.resolve(a.addr)
    ts = org_timestamp()
    old = c.keyword
    stars = "*" * (c.level + 1)

    # Response goes after the last non-blank line of the comment subtree.
    at = c.end
    while at > c.start + 1 and not form.lines[at - 1].strip():
        at -= 1
    response = [f"{stars} Response {a.author} {ts}\n", ":PROPERTIES:\n",
                f":AUTHOR: {a.author}\n", ":END:\n"]
    response += [ln + "\n" for ln in body]

    edits = []
    if state != old:
        log = state_line(state, old, ts)
        drawer = None
        for i in range(c.start + 1, c.section_end):
            if form.lines[i].strip() == ":LOGBOOK:":
                drawer = i
                break
        if drawer is not None:
            edits.append((drawer + 1, 0, [log]))
        else:
            where = c.props_end or c.planning_end
            edits.append((where, 0, [":LOGBOOK:\n", log, ":END:\n"]))
        edits.append((c.start, 1, [c.heading(keyword=state,
                                             nl=line_end(form.lines[c.start]))]))
    # Listed last so, at a shared index, it lands after the LOGBOOK.
    edits.append((at, 0, response))
    write_in_place(path, splice(form.lines, edits), expected=form.text)
    print(f"{a.addr}: {old or '-'} -> {state}  {c.title}")
    return 0


def cmd_priority(a):
    path = default_form(a.form)
    tier = a.tier.upper()
    if tier not in PRIORITY_TIERS:
        raise Refused(f"unknown tier {a.tier}; one of "
                      f"{', '.join(PRIORITY_TIERS)}")
    body = read_body(a)
    if not body:
        raise Refused("empty reason")
    if len(body) > 1:
        raise Refused("the reason must be one line")
    reason = re.sub(r"^priority:\s*", "", body[0].strip(), flags=re.I)
    if not reason:
        raise Refused("empty reason")

    check_unlocked(path)
    form = Form(path)
    c = form.find_commit(a.sha)
    nl = line_end(form.lines[c.start])
    para = textwrap.wrap(REASON_PREFIX + reason, form.fill_column(),
                         break_long_words=False, break_on_hyphens=False)
    for ln in para[1:]:
        if HEADING_RE.match(ln):
            raise Refused(f"the reason wraps to a line starting with '*', "
                          f"which org reads as a heading: {ln!r}; reword it")
    para = [ln + nl for ln in para]
    edits = [(c.start, 1, [c.heading(priority=tier, nl=nl)])]
    body_start = c.props_end or c.planning_end
    old_reason = link = None
    for i in range(body_start, c.section_end):
        if old_reason is None and form.lines[i].startswith(REASON_PREFIX):
            old_reason = i
        if link is None and form.lines[i].startswith("[[orgit-rev:"):
            link = i
    if old_reason is not None:
        # Replace the whole paragraph, continuation lines included.
        end = old_reason + 1
        while (end < c.section_end and form.lines[end].strip()
               and not PARA_END_RE.match(form.lines[end])):
            end += 1
        edits.append((old_reason, end - old_reason, para))
    elif link is not None:
        # Its own paragraph, so M-q on it leaves the link line alone.
        edits.append((link + 1, 0, [nl] + para))
    else:
        edits.append((body_start, 0, para))
    write_in_place(path, splice(form.lines, edits), expected=form.text)
    print(f"{short(c.prop('COMMIT'))}: {c.priority or '-'} -> {tier}  {c.title}")
    return 0


ORG_ESCAPE_RE = re.compile(r"^(\*|,|#\+)")


def example_block(form, box):
    """(begin, end) indices of box's #+begin_example/#+end_example lines,
    or None unless box holds exactly one such pair."""
    marks = [i for i in range(box.start + 1, box.section_end)
             if form.lines[i].strip().lower() in ("#+begin_example",
                                                  "#+end_example")]
    if (len(marks) != 2
            or form.lines[marks[0]].strip().lower() != "#+begin_example"):
        return None
    return tuple(marks)


def block_digest(lines):
    """Digest of a block's lines; trailing whitespace and line endings
    do not count, so a whitespace cleanup on save is not an edit."""
    text = "".join(ln.rstrip() + "\n" for ln in lines)
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


def revision_state(form, c):
    """How c's Revised message stands: None when empty, the author's name
    when it is exactly what `revise` last wrote, or "hand" otherwise."""
    if not revised_body(form, c):
        return None
    box = c.child("Revised message")
    marks = example_block(form, box)
    if marks and box.prop("DIGEST") == block_digest(
            form.lines[marks[0] + 1:marks[1]]):
        return box.prop("AUTHOR") or "revise"
    return "hand"


def cmd_revise(a):
    path = default_form(a.form)
    body = read_body(a)
    if not body:
        raise Refused("empty message")
    if not body[0].strip():
        raise Refused("the message starts with a blank line; the first line "
                      "is the subject")

    check_unlocked(path)
    form = Form(path)
    c = form.find_commit(a.sha)
    sha = short(c.prop("COMMIT"))
    box = c.child("Revised message")
    if box is None:
        raise Refused(f"{sha} has no Revised message heading")
    marks = example_block(form, box)
    if marks is None:
        raise Refused(f"{sha}'s Revised message is not one "
                      "#+begin_example/#+end_example block")
    begin, end = marks
    state = revision_state(form, c)
    if state == "hand" and not a.replace_edited:
        raise Refused(
            f"{sha}'s Revised message was written or changed by hand since "
            "`revise` last wrote it; it is the reviewer's. Pass "
            "--replace-edited only when told to change this message")
    if state and state != "hand" and not (a.replace or a.replace_edited):
        raise Refused(f"{sha}'s Revised message holds the message {state} "
                      "wrote; pass --replace to overwrite it")

    nl = line_end(form.lines[begin])
    new = [ORG_ESCAPE_RE.sub(r",\1", ln) + nl for ln in body]
    props = {"AUTHOR": a.author, "DIGEST": block_digest(new)}
    edits = []
    if box.props_end:
        for name, value in props.items():
            if name in box.props:
                i = box.props[name][1]
                edits.append((i, 1, [f":{name}: {value}{nl}"]))
            else:
                edits.append((box.props_end - 1, 0, [f":{name}: {value}{nl}"]))
    else:
        edits.append((box.planning_end, 0, [f":PROPERTIES:{nl}"] +
                      [f":{k}: {v}{nl}" for k, v in props.items()] +
                      [f":END:{nl}"]))
    edits.append((begin + 1, end - begin - 1, new))
    write_in_place(path, splice(form.lines, edits), expected=form.text)
    verb = {None: "wrote", "hand": "replaced hand-edited"}.get(state,
                                                               "replaced")
    print(f"{sha}: {verb} Revised message ({len(body)} lines)  {c.title}")
    return 0


def is_ancestor(rev, of):
    return subprocess.run(["git", "merge-base", "--is-ancestor", rev, of],
                          stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL).returncode == 0


def patch_id(sha):
    """Patch-id of the changed lines alone.

    -U0 keeps context out of the hash, so an edit to a neighbouring line
    does not read as a change to this commit. None for an empty commit or
    one git no longer has.
    """
    show = subprocess.run(["git", "show", "-U0", "--format=", sha],
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    if show.returncode != 0:
        return None
    out = subprocess.run(["git", "patch-id", "--stable"], input=show.stdout,
                         stdout=subprocess.PIPE).stdout.split()
    return out[0].decode() if out else None


def pair(olds, news, old_key, new_key):
    """Pair items whose key is held by exactly one item on each side."""
    left, right = {}, {}
    for o in olds:
        left.setdefault(old_key(o), []).append(o)
    for n in news:
        right.setdefault(new_key(n), []).append(n)
    return {os_[0]: right[k][0] for k, os_ in left.items()
            if k is not None and len(os_) == 1 and len(right.get(k, [])) == 1}


def remap_base(notes, given):
    """The base of the rewritten range."""
    if given:
        return git("rev-parse", "--verify", f"{given}^{{commit}}")
    base = notes.prop("BASE")
    if base == "(root commit)":
        return base
    if not is_ancestor(base, "HEAD"):
        raise Refused(f"the form's base {short(base)} is not an ancestor of "
                      "HEAD; pass --base")
    for branch in ("master", "main"):
        if subprocess.run(["git", "rev-parse", "--verify", "--quiet",
                           f"refs/heads/{branch}"],
                          stdout=subprocess.DEVNULL).returncode == 0:
            fork = git("merge-base", branch, "HEAD")
            # A rebase onto a newer master moves the fork point forward.
            return fork if is_ancestor(base, fork) else base
    return base


def spaced(lines):
    """A copy of lines ending in a newline and a blank line."""
    lines = list(lines)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    if lines and lines[-1].strip():
        lines.append("\n")
    return lines


def rehashed(form, c, sha, subject):
    """c's subtree, verbatim except for the hash, its link and the title."""
    old = c.prop("COMMIT")
    lines = form.lines[c.start:c.end]
    i = c.props["COMMIT"][1] - c.start
    lines[i] = lines[i].replace(old, sha)
    if subject != c.title:
        c.title = subject
        lines[0] = c.heading(nl=line_end(lines[0]))
    for i in range((c.props_end or c.planning_end) - c.start,
                   c.section_end - c.start):
        m = ORGIT_REV_RE.match(lines[i])
        if m and old in lines[i]:
            lines[i] = (f"{m.group(1)}{sha}{m.group(2)}"
                        f"{git('rev-parse', '--short', sha)}{m.group(3)}")
            break
    return spaced(lines)


def archived_lines(form, c, depth, ts):
    """c's subtree, demoted by depth and stamped with when it was archived."""
    lines = form.lines[c.start:c.end]
    for node in c.walk():
        lines[node.start - c.start] = "*" * depth + lines[node.start - c.start]
    end = c.props_end - 1 - c.start
    lines.insert(end, f":ARCHIVED: {ts}{line_end(lines[end])}")
    return spaced(lines)


def promoted(form, c, level):
    """c's subtree with its heading moved up to level."""
    lines = form.lines[c.start:c.end]
    for node in c.walk():
        i = node.start - c.start
        lines[i] = lines[i][c.level - level:]
    return spaced(lines)


def lift_comments(form):
    """Move comments that are not REJECTED out of each nested Archive.

    They still await the reviewer, so they belong in the Comments of the
    heading that replaced their commit. Returns the new text and a report.
    """
    edits, report = [], []
    for commit in form.commits():
        box = commit.child("Comments")
        n = len(form.comments(commit))
        for old in form.archived(commit):
            for k, c in enumerate(form.comments(old), 1):
                if c.keyword == "REJECTED":
                    continue
                to = short(commit.prop("COMMIT"))
                if box is None:
                    raise Refused(f"{to} has no Comments heading")
                n += 1
                report.append(f"moved    {short(old.prop('COMMIT'))}:{k} -> "
                              f"{to}:{n}  {c.title}")
                edits.append((box.end, 0, promoted(form, c, box.level + 1)))
                edits.append((c.start, c.end - c.start, []))
    return splice(form.lines, edits), report


def revised_body(form, c):
    """The non-blank lines inside c's Revised message block.

    Without a well-formed block, every non-blank line under the heading
    past its property drawer, so a mangled block still counts as written.
    """
    box = c.child("Revised message")
    if box is None:
        return []
    marks = example_block(form, box)
    lines = (form.lines[marks[0] + 1:marks[1]] if marks
             else form.lines[box.props_end or box.planning_end:box.end])
    return [ln for ln in lines if ln.strip()
            and ln.strip().lower() not in ("#+begin_example",
                                           "#+end_example")]


def worth_archiving(form, c):
    """Whether c holds review work: REVIEWED, a comment, or a Revised message.

    Run after lift_comments, so a comment still awaiting the reviewer has
    already left a nested Archive and does not count there.
    """
    return bool(c.keyword == "REVIEWED" or form.comments(c)
                or revised_body(form, c))


def releveled(form, e, level, skip=None):
    """e's subtree with its heading at level, minus the subtree skip."""
    heads = {n.start: n.level for n in e.walk()}
    out = []
    for i in range(e.start, e.end):
        if skip and skip.start <= i < skip.end:
            continue
        ln = form.lines[i]
        if i in heads:
            ln = "*" * (heads[i] - e.level + level) + ln[heads[i]:]
        out.append(ln)
    return spaced(out)


def flat_entries(form, box, level):
    """(entry, lines or None) for box's entries and their nested Archives.

    Oldest first: an entry's own Archive holds its predecessors, so they
    come before it. Each entry is moved to level with its Archive cut out;
    lines is None for an entry with nothing worth archiving.
    """
    out = []
    for e in box.children:
        inner = e.child(ARCHIVE) if e.prop("COMMIT") else None
        if inner:
            out += flat_entries(form, inner, level)
        keep = not e.prop("COMMIT") or worth_archiving(form, e)
        out.append((e, releveled(form, e, level, inner) if keep else None))
    return out


def settle_archives(form, stale):
    """Flatten every Archive to one level and drop entries with nothing in
    them, removing an Archive left empty.

    stale holds the shas this remap archived; they are reported as archived
    or dropped, and older entries only when they move or go. Returns the
    new text and a report.
    """
    edits, report = [], []
    boxes = [c.child(ARCHIVE) for c in form.commits()] + [form.archive()]
    for box in filter(None, boxes):
        top = box.parent
        where = (f"under {short(top.prop('COMMIT'))}" if top.prop("COMMIT")
                 else "at document level")
        level = box.level + 1
        kept = []
        for e, lines in flat_entries(form, box, level):
            sha = e.prop("COMMIT")
            if lines is not None:
                kept += lines
            if not sha:
                continue
            tag = f"{short(sha)} {where}"
            if lines is None:
                report.append(f"dropped  {tag}, nothing to archive  {e.title}")
            elif sha in stale:
                report.append(f"archived {tag}  {e.title}")
                if revised_body(form, e):
                    report.append(f"warning  {short(sha)} has a Revised "
                                  "message; it stays archived")
            elif e.level != level:
                report.append(f"flattened {tag}  {e.title}")
        new = spaced(form.lines[box.start:box.section_end]) + kept if kept else []
        if new != form.lines[box.start:box.end]:
            edits.append((box.start, box.end - box.start, new))
    return splice(form.lines, edits), report


def fresh_subtree(sha, with_diff):
    """The subtree `git review-scratch` writes for sha."""
    args = ["review-scratch", "--stdout"]
    args += ["--diff"] if with_diff else []
    out = git(*args, f"{sha}^!").splitlines(keepends=True)
    start = next(i for i, ln in enumerate(out) if ln.startswith("* TODO "))
    return spaced(out[start:])


def cmd_remap(a):
    path = default_form(a.form)
    check_unlocked(path)
    form = Form(path)
    notes = form.branch_notes()
    if notes is None:
        raise Refused(f"{path} has no Branch notes heading")
    base = remap_base(notes, a.base)
    shas = range_shas(base)
    commits = form.commits()
    live = {c.prop("COMMIT"): c for c in commits}
    stale = [c for c in commits if c.prop("COMMIT") not in set(shas)]
    report = []
    text = (remapped(form, notes, base, shas, live, stale, report) if stale
            else form.text)
    text, moved = lift_comments(Form(path, text))
    report += moved
    text, settled = settle_archives(Form(path, text),
                                    {c.prop("COMMIT") for c in stale})
    report += settled
    if not report:
        print("no stale commits; nothing to remap")
        return 0
    print("\n".join(report))
    if not a.dry_run:
        write_in_place(path, text, expected=form.text)
    return 0


def remapped(form, notes, base, shas, live, stale, report):
    """The form's text with stale commits replaced, reporting each outcome."""
    subjects = {s: git("log", "-1", "--format=%s", s)
                for s in shas if s not in live}
    unclaimed = [s for s in subjects if not FIXUP_RE.match(subjects[s])]
    same = pair(stale, unclaimed, lambda c: patch_id(c.prop("COMMIT")),
                patch_id)
    rest = [c for c in stale if c not in same]
    left = [s for s in unclaimed if s not in same.values()]
    replaced = pair(rest, left, lambda c: c.title, subjects.get)
    orphans = [c for c in rest if c not in replaced]
    same_by_new = {s: c for c, s in same.items()}
    replaced_by_new = {s: c for c, s in replaced.items()}

    ts = org_timestamp()
    with_diff = any(c.child("Diff") for c in form.commits())
    chunks = []
    for s in shas:
        if s in live:
            c = live[s]
            chunks += spaced(form.lines[c.start:c.end])
        elif s in same_by_new:
            c = same_by_new[s]
            report.append(f"rehashed {short(c.prop('COMMIT'))} -> {short(s)}"
                          f"  {subjects[s]}")
            chunks += rehashed(form, c, s, subjects[s])
        elif s in replaced_by_new:
            c = replaced_by_new[s]
            chunks += fresh_subtree(s, with_diff)
            chunks += [f"** {ARCHIVE}\n", "\n"]
            chunks += archived_lines(form, c, 2, ts)
        elif s in unclaimed:
            report.append(f"added    {short(s)}  {subjects[s]}")
            chunks += fresh_subtree(s, with_diff)

    tail = []
    if orphans:
        box = form.archive()
        tail = (spaced(form.lines[box.start:box.end]) if box
                else [f"* {ARCHIVE}\n", "\n"])
        for c in orphans:
            tail += archived_lines(form, c, 1, ts)

    lines = list(form.lines)

    def set_prop(name, value):
        i = notes.props[name.upper()][1]
        lines[i] = f":{name}: {value}{line_end(lines[i])}"

    if "HEAD" in notes.props:
        set_prop("HEAD", git("rev-parse", "HEAD"))
    if base != notes.prop("BASE"):
        set_prop("BASE", base)
        if "RANGE" in notes.props:
            set_prop("RANGE", f"{git('rev-parse', '--short', base)}..HEAD")

    out = lines[:form.root.section_end]
    placed = False
    for top in form.root.children:
        if top.prop("COMMIT"):
            if not placed:
                out += chunks
                placed = True
        elif top is form.archive() and orphans:
            continue
        else:
            out += spaced(lines[top.start:top.end])
    return "".join(out + tail)


# ---------------------------------------------------------------- main


def main(argv=None):
    p = argparse.ArgumentParser(prog="git review-form", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("path", help="print the form path")
    s.add_argument("--branch")
    s.set_defaults(fn=cmd_path)

    s = sub.add_parser("status", help="list commits and comments")
    s.add_argument("form", nargs="?")
    s.add_argument("--gate", action="store_true",
                   help="exit 1 if any commit is TODO or comment OPEN/PUSHBACK")
    s.set_defaults(fn=cmd_status)

    s = sub.add_parser("reply", help="answer a comment and set its state")
    s.add_argument("addr", help="<short sha>:<n> or notes:<n>, as status prints")
    s.add_argument("--author", required=True)
    s.add_argument("--state", required=True)
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("-m", dest="message")
    g.add_argument("-F", dest="file", help="file with the reply, - for stdin")
    s.add_argument("--as-reviewer", action="store_true",
                   help="allow the reviewer-owned states OPEN and REJECTED")
    s.add_argument("form", nargs="?")
    s.set_defaults(fn=cmd_reply)

    s = sub.add_parser("priority",
                       help="set a commit's priority cookie and reason line")
    s.add_argument("sha", help="the commit, as status prints it")
    s.add_argument("tier", help=f"one of {', '.join(PRIORITY_TIERS)}")
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("-m", dest="message",
                   help="the reason, one line; written filled")
    g.add_argument("-F", dest="file", help="file with the reason, - for stdin")
    s.add_argument("form", nargs="?")
    s.set_defaults(fn=cmd_priority)

    s = sub.add_parser("revise",
                       help="write a commit's Revised message block")
    s.add_argument("sha", help="the commit, as status prints it")
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("-m", dest="message", help="the complete new message")
    g.add_argument("-F", dest="file",
                   help="file with the complete new message, - for stdin")
    s.add_argument("--author", required=True)
    s.add_argument("--replace", action="store_true",
                   help="overwrite a message revise wrote and nobody "
                        "has edited since")
    s.add_argument("--replace-edited", action="store_true",
                   help="overwrite a message written or edited by hand")
    s.add_argument("form", nargs="?")
    s.set_defaults(fn=cmd_revise)

    s = sub.add_parser("remap",
                       help="bring the form in line with a rewritten branch")
    s.add_argument("--base", help="the rewritten range's base, when the "
                                  "form's own no longer applies")
    s.add_argument("-n", "--dry-run", action="store_true",
                   help="print what would change and write nothing")
    s.add_argument("form", nargs="?")
    s.set_defaults(fn=cmd_remap)

    if argv is None:
        argv = sys.argv[1:]
    # argparse cannot take the optional FORM positional after options, so
    # a lone leftover word becomes FORM.
    a, extra = p.parse_known_args(argv)
    if extra:
        if (len(extra) == 1 and not extra[0].startswith("-")
                and hasattr(a, "form") and a.form is None):
            a.form = extra[0]
        else:
            p.error(f"unrecognized arguments: {' '.join(extra)}")
    try:
        return a.fn(a) or 0
    except Refused as e:
        print(f"git review-form {a.cmd}: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
