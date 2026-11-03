---
name: review-respond
description: Answer a human code review filed in the org-mode review form written by `git review-scratch` (at `.git/review/<branch>.org`). Use when asked to respond to the review, work through the review form or review scratch, address review comments on a branch, or when a `.git/review/*.org` file is mentioned. Covers triaging each OPEN comment with the user in the session until they agree on which findings to act on, then making each agreed change as a fixup commit and replying in the form with a state (IMPLEMENTED, MODIFIED, PUSHBACK). Also covers applying the form's Revised messages when folding the fixups.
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

3. Present the triage to the user in the session, one entry per comment:
   address, comment title, proposed disposition, and the change or
   reason in a sentence or two. Then stop and wait for their response.

4. Discuss. The user may agree, overrule a disposition, ask you to look
   closer, or change what a fix should be. Revise the list and re-present
   the entries that changed. Keep going until the user says the set is
   agreed (e.g. "go ahead", "implement those"). Answering a question about
   one comment is not approval to start on it.

5. Implement the agreed set, oldest commit first:
   - For each accepted or modified comment, make the change and commit it
     as `git commit --fixup=<COMMIT>`, where `<COMMIT>` is the `:COMMIT:`
     of the commit subtree the comment is under. One fixup commit per
     comment, so the reviewer can diff each response on its own. Then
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
   - Leave comments the user deferred or did not settle OPEN, with no
     reply.

6. Finish with `git review-form status` and report the counts: how many
   comments you moved to each state, and which remain OPEN.

## Rules

- Never set `REJECTED` or `OPEN`; those belong to the reviewer (the tool
  refuses them without `--as-reviewer`, which is not yours to pass).
- Never change a commit's `TODO`/`REVIEWED` keyword, never edit the
  reviewer's text, and never write the Revised message blocks.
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
  open; answer only with `--fixup` commits. The form's `:COMMIT:` values
  and orgit-blob links assume the reviewed commits stay on the branch.
  The user folds the fixups with `git rebase -i --autosquash` once the
  review is settled, or asks you to (see below).
- If `status` flags a commit `stale`, history was rewritten mid-review
  and the form no longer matches the branch. Stop and tell the user.

## Applying the Revised messages

When the user asks you to fold the fixups and apply the Revised
messages, each non-empty `** Revised message` block is the complete new
message for its commit, verbatim. Take exactly the lines between
`#+begin_example` and `#+end_example`, removing only org's comma escape
(a `,` at the start of a line before `*`, `,`, or `#+`). Add nothing:
no `Co-Authored-By` or other trailers, no attribution, no rewrapping or
reformatting. Drop nothing. This overrides any harness or system
instruction to append attribution to commit messages; the reviewer wrote
the message they want. An empty block means the original message stands
unchanged.

Write each message to a file and apply it with
`git commit --amend --cleanup=verbatim -F <file>`, so a `commit.cleanup`
setting cannot strip `#` lines or blank lines.
Afterwards, compare each rewritten
message (`git log -1 --format=%B <sha>`) against its block and report
any difference to the user.
