---
name: handoff
description: Write a handoff document that transfers what this session learned to a specific named recipient — another agent, a later session, or a person. Use whenever the user says handoff, hand off, write this up for, brief the next agent, or otherwise asks to package the current session's findings for someone who wasn't here. The recipient and their task are given as arguments.
argument-hint: "<who receives this, and what they'll do with it>"
disable-model-invocation: true
---

# Handoff

Package what this session learned into a document a specific recipient can act on without having been here.

The recipient and their task are in `$ARGUMENTS`.

If `$ARGUMENTS` is empty or names a recipient without a task ("for another agent"), ask one question before writing: who receives this, and what will they be doing with it. Don't guess — the audience determines what's signal. A repair agent needs the failure mechanism; a reviewer needs the decision rationale; a writer needs the shape of the argument. Guessing produces a document that serves none of them.

## Calibrate to the reader

Assume the recipient has everything you had at the start of this session — the same repo, files, docs, access — and none of what you learned during it. That single assumption sets the whole boundary:

- **Don't spend words on what they can read for themselves.** Directory layouts, function signatures, public API docs, the contents of files they'll open anyway.
- **Do spend words on what cost this session something to learn.** The behavior that contradicted the documentation. The three plausible causes eliminated. The constraint that only surfaced on the fourth attempt.

Length follows from that, not from a target. A session that established one fact produces a short document. Don't pad to look thorough.

## Do not prescribe method

Write what is known. Do not tell the recipient how to work.

No directives to explore first, plan before acting, spawn subagents, verify assumptions, or proceed in phases. No "you should begin by...". The recipient has their own instructions and their own judgment about method. Method boilerplate is the most common failure in these documents: it buries the findings under scaffolding and reads as condescension.

The exception is a genuine hazard discovered in this session — "the test suite mutates `fixtures/` and must be run against a copy" — which is a finding, not a directive.

## Structure

Use this template. Each section is a question a recipient might have, not a required field. Before filling one, check whether the question itself applies to this handoff, not just whether you can produce text for it — if answering honestly would mean inventing structure that wasn't there (dressing up "wasn't discussed" as "ruled out," or a stated preference as an evidenced claim), drop the section rather than manufacture an answer to occupy the slot. Add a section if this session produced something that doesn't fit.

```markdown
# Handoff: <subject in a few words>

**For:** <recipient and their task, from the invocation>
**From:** <date> session in <repo/branch, or other working context>

## Bottom line
<2–5 sentences. The single most useful thing this session produced. If the
recipient reads nothing else, this is what they need.>

## Established
<What is known and how it's known. One claim per bullet, each with a pointer
to the evidence. Distinguish "observed" from "confirmed by the user".>

## Uncertain
<Claims not established, each with what it rests on and what would settle it.
Mark confidence plainly: likely, plausible, guess.>

## Ruled out
<Each candidate, why it was eliminated, and how firmly. Valuable when something
was actually eliminated with a reason — don't manufacture it from options that
were simply never raised. This is often the most valuable section and the one
most often omitted — it's what stops the recipient from re-running work this
session already did.>

## Given
<Constraints, preferences, and decisions the user stated. Treat as settled;
flag any the findings now call into question rather than silently overriding.>

## Pointers
<Paths with line ranges, commands that reproduce, identifiers, URLs, PR/issue
numbers. Copy-pasteable.>

## Open for the recipient
<Questions this session couldn't answer that bear on their task.>
```

## Precision in the claims

Every factual claim carries its evidence. `src/auth/session.py:112-140`, the exact command with its flags, the URL. A claim the recipient can't trace is a claim they have to re-derive, which defeats the document.

Keep the epistemic register honest — the recipient will act on this, and false confidence is worse than an admitted gap:

| Instead of | Write |
| --- | --- |
| "The cache invalidation is broken." | "Observed: stale reads after `flush()` in `cache.py:88`, reproduced 5/5 with `pytest -k stale`. Mechanism not established." |
| "I looked into the connection pool and it seemed fine." | "Ruled out: pool exhaustion. Pool size peaked at 4/20 during the failure window (`logs/pool.log:2201`)." |
| "You may want to consider refactoring the handler." | "The handler at `api/routes.py:340` catches `Exception` and returns 200, which is why the failure was invisible in monitoring." |

## Finishing

Default output path is `~/.claude-handoffs/<repo-name>/YYYY-MM-DD-<short-slug>.md` — a dedicated user-level directory, outside both the working repo and Claude Code's own managed state under `~/.claude/`. `<repo-name>` is the current repository's directory name (basename of the git root), which keeps handoffs from different projects from blending together in one flat listing. Outside a repository, use the repository the handoff is about; failing that, the working directory's basename. A handoff is transient working material for a later session or agent, not checked-in documentation, so it does not belong in the repo. Create the directory (and the `<repo-name>` subdirectory) if needed. If the user named a path, use theirs.

Then deliver it according to who the recipient is.

**A live Claude session** — the arguments name a session ID or session name, or ask to send or hand it to a session. Run `ListAgents` and find the row whose name or `[ref]` matches; an ID like `4476bc` is the ref, and the message is addressed to the row's name. Send it with `SendMessage`, containing:

- A first line saying what this is and what to do. The recipient's human sees only that line as a preview, and a session in a different permission mode holds the message for their approval on that preview alone.
- The document's absolute path. `@path` attaches nothing in a cross-session message; the recipient reads the file with its own tool.
- The bottom line and the `Given` constraints, inline, so the recipient can triage before opening the file.

A cloud or Remote Control session on another machine cannot read the local file: send the whole document inline instead.

Report the outcome: sent to `<name> [ref]` (in its inbox, which is not the same as read), held for its user's approval, or no matching session along with the sessions that were listed. With no match, fall back to the case below.

**Anyone else** — a person, a future session, an agent not yet running. Print two things:

1. The path.
2. A one-line seed prompt for starting the recipient, e.g. `Read handoffs/2026-08-03-cache-staleness.md. Design a repair for the stale-read bug it describes.`

Either way, stop there, and don't summarize the document back in chat — the user was here for all of it.
