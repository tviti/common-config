---
name: review-respond
description: Answer a human code review filed in the org-mode review form written by `git review-scratch` (at `.git/review/<branch>.org`). Use when asked to respond to the review, work through the review form or review scratch, address review comments on a branch, or when a `.git/review/*.org` file is mentioned. Covers reading each OPEN comment, making the change as a fixup commit, and replying in the form with a state (IMPLEMENTED, MODIFIED, PUSHBACK).
---

# Responding to a review form

The reviewer fills `$(git review-form path)` in Emacs: one `* TODO|REVIEWED`
subtree per commit, with comments under `** Comments` as
`*** OPEN <summary>` headings. You answer each comment in place with
`git review-form`, never by editing the file yourself. The tool splices
lines into the file without touching the reviewer's text, keeps the file's
inode, and refuses to write while Emacs holds unsaved changes.

## Protocol

1. Run `git review-form status`. It lists each commit (keyword, short sha,
   subject, `stale` if the sha is no longer on the branch) and each comment
   with its address (`<short sha>/<n>`, or `notes/<n>` for comments under
   Branch notes), state, and the author of its last response. Work the
   OPEN comments oldest commit first (the bottom of the list first).

2. For each OPEN comment:
   - Read the comment's text in the form. Its
     `[[orgit-blob:<repo>::<sha>/<path>#<line>][...]]` link points at the
     code as reviewed; read it with `git show <sha>:<path>` and go to
     `<line>`.
   - Make the change and commit it as `git commit --fixup=<COMMIT>`, where
     `<COMMIT>` is the `:COMMIT:` of the commit subtree the comment is
     under. One fixup commit per comment, so the reviewer can diff each
     response on its own.
   - Reply:

     ```
     git review-form reply <addr> --author claude --state IMPLEMENTED -F reply.txt
     ```

     Use `IMPLEMENTED` when you did what was asked, `MODIFIED` when you
     addressed the point differently (say how and why). `reply` prints the
     comment title it resolved the address to; check that it is the one you
     meant.

3. When you disagree, reply with `--state PUSHBACK` and the reason, and
   make no commit for it. The reviewer then reopens it (`OPEN`) or
   withdraws it (`REJECTED`).

4. Finish with `git review-form status` and report the counts: how many
   comments you moved to each state, and which remain OPEN.

## Rules

- Never set `REJECTED` or `OPEN`; those belong to the reviewer (the tool
  refuses them without `--as-reviewer`, which is not yours to pass).
- Never change a commit's `TODO`/`REVIEWED` keyword, never edit the
  reviewer's text, and never write the Revised message blocks.
- Wrap reply text at 70 columns, matching the reviewer's auto-fill. Do not
  start a reply line with `*` (org reads it as a heading; `reply` refuses);
  use `-` for lists.
- If `reply` refuses because `.#<form>.org` exists, the form has unsaved
  changes in the reviewer's Emacs. Tell the user and wait for them to save.
  Never delete a `.#*` file.
- Never amend, rebase, or otherwise rewrite commits while the review is
  open; answer only with `--fixup` commits. The form's `:COMMIT:` values
  and orgit-blob links assume the reviewed commits stay on the branch.
  The user folds the fixups with `git rebase -i --autosquash` once the
  review is settled.
- If `status` flags a commit `stale`, history was rewritten mid-review
  and the form no longer matches the branch. Stop and tell the user.
