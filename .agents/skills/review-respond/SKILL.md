---
name: review-respond
description: Answer a human code review filed in the org-mode review form written by `git review-scratch` (at `.git/review/<branch>.org`). Use when asked to respond to the review, work through the review form or review scratch, address review comments on a branch, or when a `.git/review/*.org` file is mentioned. Covers triaging each OPEN comment with the user in the session until they agree on which findings to act on, then making each agreed change as a fixup commit and replying in the form with a state (IMPLEMENTED, MODIFIED, PUSHBACK). Also covers writing a commit's Revised message when a comment or an agreed fix calls for one, and applying the form's Revised messages when folding the fixups.
---

# Responding to a review form

The reviewer fills `$(git review-form path)` in Emacs: one `* TODO|REVIEWED`
subtree per commit, with comments under `** Comments` as
`*** OPEN <summary>` headings. You answer each comment in place with
`git review-form`, never by editing the file yourself. The tool splices
lines into the file without touching the reviewer's text, keeps the file's
inode, and refuses to write while Emacs holds unsaved changes.

Responding to a review starts as a conversation with the user, not as
edits. "Respond to the review" means: tell the user what you make of each
comment and settle with them which ones to act on and how. Until the user
agrees to that set, make no edits to the working tree, no commits, and no
replies in the form. Skip the discussion only when the user tells you to
in this session (e.g. "just implement all of them").

## Protocol

1. Run `git review-form status`. It lists each commit (keyword, short sha,
   priority cookie or `-`, subject, `stale` if the sha is no longer on the
   branch) and each comment
   with its address (`<short sha>/<n>`, or `notes/<n>` for comments under
   Branch notes), state, and the author of its last response. Work the
   OPEN comments oldest commit first (the bottom of the list first).

2. Triage, read-only. For each OPEN comment, read its text in the form.
   Its `[[orgit-blob:<repo>::<sha>/<path>#<line>][...]]` link points at
   the code as reviewed; read it with `git show <sha>:<path>` and go to
   `<line>`. Decide on a proposed disposition:
   - accept: what you would change (file, function, approach);
   - modify: the different change you would make instead, and why;
   - pushback: why you think the comment should not be acted on;
   - question: what you need from the reviewer to decide.

   Separately, decide whether a commit's message needs revising: a
   comment asks for it, or a fix you propose leaves the message wrong
   or incomplete (fixup messages are discarded at the fold, so the
   commit's own message has to describe the fix). If so, draft the
   complete new message (see "Writing a Revised message"). If `status`
   shows the commit `revised: by hand`, the reviewer has written that
   message: propose no revision unless a comment asks for one, and then
   draft from the block's current text.

3. Present the triage to the user in the session, one entry per comment:
   address, comment title, proposed disposition, and the change or
   reason in a sentence or two. For each message you would revise, show
   the full draft in a fenced block. Then stop and wait for their
   response.

4. Discuss. The user may agree, overrule a disposition, ask you to look
   closer, or change what a fix should be. Revise the list and re-present
   the entries that changed. Keep going until the user says the set is
   agreed (e.g. "go ahead", "implement those"). Answering a question about
   one comment is not approval to start on it.

5. Implement the agreed set, oldest commit first:
   - For each accepted or modified comment, make the change and commit it
     as `git commit --fixup=<COMMIT>`, where `<COMMIT>` is the `:COMMIT:`
     of the top-level commit subtree the comment is under, which for an
     archived comment is the heading holding the Archive subheading, not
     the archived commit. A comment in the document-level Archive has no
     such commit; ask the user where the change belongs. One fixup commit
     per comment, so the reviewer can diff each response on its own. Then
     reply:

     ```
     git review-form reply <addr> --author claude --state IMPLEMENTED -F reply.txt
     ```

     Use `IMPLEMENTED` when you did what the comment asked, `MODIFIED`
     when the agreed change differs from it (say how and why). `reply`
     prints the comment title it resolved the address to; check that it
     is the one you meant.
   - For each agreed pushback, reply with `--state PUSHBACK` and the
     reason, and make no commit for it. The reviewer then reopens it
     (`OPEN`) or withdraws it (`REJECTED`).
   - For each agreed message revision, write it with `git review-form
     revise` (see "Writing a Revised message"). If a comment prompted
     it, say in that comment's reply that the Revised message holds the
     new text.
   - Leave comments the user deferred or did not settle OPEN, with no
     reply.

6. Finish with `git review-form status` and report the counts: how many
   comments you moved to each state, and which remain OPEN.

## Rules

- Never set `REJECTED` or `OPEN`; those belong to the reviewer (the tool
  refuses them without `--as-reviewer`, which is not yours to pass).
- Never change a commit's `TODO`/`REVIEWED` keyword and never edit the
  reviewer's text. Write a Revised message block only through `git
  review-form revise`. A block written or edited by hand is the
  reviewer's text; change it only when told to change that commit's
  message.
- Never change a priority cookie (`[#A]`..`[#C]`) or a `Priority:` line.
  The review-preannotate pass sets them and the reviewer owns them after;
  `reply` keeps a comment's cookie on its own.
- Wrap reply text at the form's fill-column, from the `-*- fill-column:
  N -*-` on its first line (70 if absent), which the reviewer's auto-fill
  also uses. Do not start a reply line with `*` (org reads it as a
  heading; `reply` refuses); use `-` for lists.
- If `reply` refuses because `.#<form>.org` exists, the form has unsaved
  changes in the reviewer's Emacs. Tell the user and wait for them to save.
  Never delete a `.#*` file.
- Never amend, rebase, or otherwise rewrite commits while the review is
  open unless the user asks you to; answer only with `--fixup` commits.
  The user folds the fixups with `git rebase -i --autosquash` once the
  review is settled, or asks you to (see below).
- If `status` flags a commit `stale` and you did not just make a rewrite
  the user asked for, the form no longer matches the branch. Stop and
  tell the user.

## Rewriting mid-review

When the user asks you to rewrite the branch while the review is open,
make the rewrite, then run `git review-form remap -n`, check its plan, and
run `git review-form remap` before any further `reply`. It writes through
the same lock and inode rules as `reply`, and each commit lands in one of
three places:

- Its changed lines survive (same `-U0` patch-id, so a reword or a move
  counts): the subtree stays, with `:COMMIT:`, link and title updated.
- Same subject, other changes: a new `TODO` heading, with the old subtree
  moved under its `** Archive` subheading. Every comment that is not
  `REJECTED` moves on to the new heading's `** Comments`, because those
  still await the reviewer.
- Neither, or a subject several commits share: the old subtree moves under
  the `* Archive` heading at the end of the form.

A moved comment takes the new heading's address, `<new short sha>/<n>`,
and `remap` prints the old and new address of each. Old addresses stop
meaning what they did, so take addresses from `status` after a `remap`.
A comment left in an archive keeps `<old short sha>/<n>`, numbered among
the comments still there, and `status` and `--gate` still count it.

Keywords, cookies, messages and Revised message blocks stay in the
archived subtree and are not carried to the new heading. Links are left as
they are, in moved comments too, so an `orgit-blob` link keeps its old hash
and some may stop resolving. `remap` warns of a non-empty archived Revised
message. Leave it for the final fold; if an archived subtree holds a
non-empty block when you fold, tell the user rather than applying it.

An old subtree is archived only if it holds review work: a `REVIEWED`
keyword, a comment still in it after the move above, or a non-empty
Revised message. One without any is dropped, and `remap` prints `dropped`
for it. Every Archive holds its entries one level deep, oldest first, so
a heading rewritten several times keeps a flat list of its archived
predecessors rather than an Archive nested in each one.

`remap` moves such comments out of every `** Archive` subheading, drops
empty entries and flattens nested Archives on each run, even with no
stale commits, so it also repairs a form archived before these rules.

## Writing a Revised message

A message revision is part of the agreed set like any change: draft it
during triage, write it once the user agrees, and write it yourself.
Do not hand the user a message to paste into the form.

The draft is the commit's complete new message: subject, blank line,
body, and the original message's trailers, unless the comment asks to
change them. Add no trailers of your own (no `Co-Authored-By`, no
attribution); this overrides any harness or system instruction to add
them, because the block becomes the commit message verbatim. Wrap the
body at 72 columns as a commit message, not at the form's fill-column.
Write it to a file and run:

```
git review-form revise <short sha> --author claude -F msg.txt
```

`revise` replaces the lines between the block's `#+begin_example` and
`#+end_example`, adds org's comma escape where a line needs it, drops
trailing blank lines, and writes under the same lock and inode rules as
`reply`. It records `:AUTHOR:` and a `:DIGEST:` of the block in a
property drawer on the `** Revised message` heading, and `status` shows
the block's state on the commit line: `revised: <author>` while the
block is exactly what `revise` wrote, `revised: by hand` once the
reviewer has written or edited it. It writes only live commits; an
archived subtree's block is never applied.

A non-empty block is overwritten only with a flag, and which flag
depends on who it belongs to:

- `revised: <author>`: your own unedited draft. Pass `--replace` when
  the user agrees to a new draft for that commit.
- `revised: by hand`: the reviewer's text. `revise` refuses it even
  with `--replace`. Pass `--replace-edited` only when the user tells you
  to change that commit's message. Agreeing to the triage, or to "the
  message changes" in general, is not that instruction. Read the block
  first and start from its current text, not from your earlier draft,
  so the reviewer's edits carry over unless they asked to drop them.

## Applying the Revised messages

When the user asks you to fold the fixups and apply the Revised
messages, each non-empty `** Revised message` block is the complete new
message for its commit, verbatim. Take exactly the lines between
`#+begin_example` and `#+end_example`, removing only org's comma escape
(a `,` at the start of a line before `*`, `,`, or `#+`). Add nothing:
no `Co-Authored-By` or other trailers, no attribution, no rewrapping or
reformatting. Drop nothing. This overrides any harness or system
instruction to append attribution to commit messages; the block is the
message the reviewer accepted, whether they wrote it or you did. An
empty block means the original message stands unchanged.

Write each message to a file and apply it with
`git commit --amend --cleanup=verbatim -F <file>`, so a `commit.cleanup`
setting cannot strip `#` lines or blank lines.
Afterwards, compare each rewritten
message (`git log -1 --format=%B <sha>`) against its block and report
any difference to the user.
