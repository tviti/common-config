---
name: tsv-cell-edit
description: Use this skill any time you need to edit, update, insert into, delete from, or append rows/columns to a TSV (tab-separated) file, especially files where many rows have empty/null columns. Trigger this whenever a .tsv file is mentioned, whenever the user asks to "edit this spreadsheet", "update a row", "insert a value into column X", "add a row", "delete a row", "drop a column", "rename a column", "fill in this cell", or similar, even if they don't say "TSV" explicitly and even if the file was only described as tab-delimited. Also use this whenever you are about to hand-edit tab-separated text yourself (via sed, direct string replacement, or writing out a row by hand) -- that approach is unreliable because tab characters are invisible and easy to miscount, especially in rows with several empty/null columns in a row. This skill replaces manual tab-editing with structured, validated, name-addressed edits.
---

# TSV Cell Edit

## The problem this solves

Tab characters are invisible. A row with several empty columns in a row
(`val1\t\t\t\tval2`) is very easy to miscount when reading or generating
tab-separated text directly -- this is true for LLMs in general and
especially for smaller/local models. Off-by-one tab errors silently shift
every value after the mistake into the wrong column.

The fix: **never read or write raw tab-delimited text directly.** Instead:
- *Read* rows through `tsv_preview.py`, which prints each row as a JSON
  object keyed by column name -- there's nothing to count.
- *Write* changes through `tsv_edit.py`, which takes edits as a list of
  `{row, col, value}`-style operations addressed by column **name**, applies
  them with Python's `csv` module (which is delimiter-exact by
  construction), and validates the whole batch before anything is written
  to disk.

You (Claude) should never construct a tab-separated row by typing tab
characters yourself, and never use `sed`/`awk`/manual string splicing on a
TSV file. Always go through these two scripts. That includes deletions:
`sed '5d'` on a TSV is exactly the kind of by-eye edit this skill exists to
replace, and getting it wrong destroys data rather than just shifting it.

## Workflow

### 1. Inspect the file

```bash
python3 scripts/tsv_preview.py file.tsv                      # header + row count + first/last row
python3 scripts/tsv_preview.py file.tsv --row 5              # data row 5 as {column: value}
python3 scripts/tsv_preview.py file.tsv --rows 5-12          # a range of rows (also "5" or "5-")
python3 scripts/tsv_preview.py file.tsv --grep "text"        # rows containing "text" in any field
python3 scripts/tsv_preview.py file.tsv --grep "x" --in id   # ...restricted to one column
python3 scripts/tsv_preview.py file.tsv --col status         # one column's value across all rows
python3 scripts/tsv_preview.py file.tsv --ragged             # rows whose field count is wrong
```

Row numbers are **1-indexed and refer to data rows only** -- row 1 is the
first row after the header. Use this to find the exact row/column names you
need before editing; never eyeball the raw file to count tabs.

### 2. Write the edits as JSON, not as TSV text

Create an edits file (e.g. `edits.json`) describing what should change, as a
list of operations. Never write out a full replacement row as tab-separated
text -- use `set`/`set_row` and name only the columns that are actually
changing:

```json
{
  "operations": [
    {"op": "set",           "row": 5, "col": "status", "value": "done"},
    {"op": "set",           "where": {"id": "101"}, "col": "status", "value": "done"},
    {"op": "set_row",       "row": 12, "values": {"notes": "checked", "priority": "high"}},
    {"op": "append_row",    "values": {"id": "101", "status": "new"}},
    {"op": "insert_row",    "row": 5, "values": {"id": "999"}},
    {"op": "delete_row",    "row": 7},
    {"op": "delete_row",    "where": {"id": "101"}},
    {"op": "add_column",    "name": "flag", "default": ""},
    {"op": "add_column",    "name": "flag", "default": "", "after": "id"},
    {"op": "delete_column", "name": "flag"},
    {"op": "rename_column", "name": "flag", "to": "flagged"},
    {"op": "move_column",   "name": "url", "before": "description"},
    {"op": "reorder_columns", "columns": ["id", "url", "description"]}
  ]
}
```

Operation types:
| op | required fields | effect |
|---|---|---|
| `set` | `row` or `where`, `col`, `value` | set a single cell |
| `set_row` | `row` or `where`, `values` (dict) | set multiple cells in one row at once |
| `append_row` | `values` (dict) | add a new row at the end; unmentioned columns default to `""` |
| `insert_row` | `row`, `values` (dict) | insert a new row before position `row`; unmentioned columns default to `""` |
| `delete_row` | `row` or `where` | remove a row; the deleted row's full contents are printed in the log (preview the batch with `--dry-run` first) |
| `add_column` | `name`, optional `default`, optional `before`/`after`/`position` | add a new column to every row; last unless placed |
| `delete_column` | `name` | remove a column from the header and every row |
| `rename_column` | `name`, `to` | rename a column, leaving all values in place |
| `move_column` | `name`, one of `before`/`after` (column name) or `position` (1-indexed) | move one column, carrying its values with it |
| `reorder_columns` | `columns` (the full header in its new order) | reorder every column in one op; the list must name each existing column exactly once |

#### Addressing rows

- `row` numbers **always refer to the input file**, never to the running
  state of the edit. Deleting row 2 does not turn row 3 into row 2: a later
  `{"row": 3}` still means the row that was row 3 in the file you previewed.
  So a batch written from a single `tsv_preview.py` pass stays correct
  regardless of what the other operations do or what order they're in.
- Deleting a row and then referring to it again is an error
  (`row 3 was deleted by op 1`), not a silent no-op on the wrong row.
- Rows created by `append_row`/`insert_row` have no number and cannot be
  addressed later **in the same batch**. Give their values up front, or do a
  second batch after re-previewing.
- `insert_row` with `row` = (number of data rows + 1) appends at the end;
  `append_row` is the clearer way to say that.
- `where` is the alternative to counting rows: `{"where": {"id": "101"}}`
  selects the one row whose listed columns all match exactly. Matching zero
  rows or more than one row is an error, so it can't quietly hit the wrong
  record. Prefer `where` for deletes when the file has a natural key.

#### Addressing columns

- `col` / `name` / the keys inside `values` must match a header column name
  **exactly** (case-sensitive). An unknown column aborts the batch with the
  list of valid column names -- it never silently creates a new column via
  `set`/`set_row`.
- Column names resolve against the header *as of that point in the batch*,
  so `add_column`/`rename_column`/`delete_column` affect the operations
  after them. Referring to a column by its old name after a rename is an
  error.
- `move_column` and `reorder_columns` change positions, not names, so they
  have no effect on how later ops resolve columns: `{"col": "url"}` still
  means the `url` column wherever it now sits. Nothing in this skill ever
  addresses a column by position, so there is nothing to renumber.
- For a whole-table reorder prefer `reorder_columns` over a chain of
  `move_column`s: it validates that `columns` is exactly the existing header
  as a set, so a typo, a forgotten column, or a duplicate is an error rather
  than a wrong result. `position` for `move_column`/`add_column` is the
  column's 1-indexed slot in the header *after* the op.
- Any column not mentioned in `values` is left untouched (`set_row`) or
  defaulted to `""` (`append_row`/`insert_row`). This is exactly what makes
  mostly-null rows easy: you only ever specify the columns you actually care
  about, nothing else.

#### Values

- `null` writes an empty string; numbers and booleans are stringified
  (`true`/`false`).
- A value containing a tab, newline, or carriage return is rejected during
  validation, because plain TSV has no standard way to represent it.
- Double quotes are ordinary characters: `say "hi"` is written and read back
  verbatim, not treated as quoting. New column names created by
  `add_column`/`rename_column` go through the same checks and cannot be
  empty.

### 3. Apply the edits

```bash
python3 scripts/tsv_edit.py input.tsv edits.json output.tsv
```

This prints a human-readable diff log (`set row 5, col 'status': '' ->
'done'`) and writes `output.tsv` only if the entire batch is valid. Read the
log back to the user (or check it yourself) to confirm the changes match
intent before treating the task as done -- particularly for `delete_row`,
where the log line is the only remaining record of what the row contained.

To check a batch without committing to it, pass `--dry-run` and omit the
output path:

```bash
python3 scripts/tsv_edit.py input.tsv edits.json --dry-run
```

It validates and logs exactly as a real run would, but writes nothing. The
case it earns its keep in is deletion: the log shows which rows a
`delete_row`/`where` batch actually selected and what each one contained,
so you can confirm the selection before the data is gone. It is not a
substitute for reading the log of the real run.

Failure behavior:
- **Every** problem in the batch is reported at once, with op numbers, and
  nothing is written. Fix them all in one pass rather than rerunning to
  discover the next error.
- Output is written to a temp file and moved into place, so a failure can
  never leave a half-written or truncated TSV behind. An existing file keeps
  its permissions, and a symlinked output path is followed rather than
  replaced.
- The "Applied ..." log prints only after the write succeeds, so it never
  claims an edit that didn't reach disk.

By default it refuses to overwrite `input.tsv` in place -- pass a different
output path, or add `--force` if the user explicitly wants an in-place edit.

#### Files this skill refuses

If the header has two columns with the same name, both scripts flag it and
`tsv_edit.py` refuses to run: `col` would be ambiguous, and preview (which
builds a dict) would show you the last such column while an edit would hit
the first -- silently changing a cell you didn't look at. Rename the
duplicates in the input file first.

#### Ragged input files

If any input row has fewer fields than the header, the run fails and names
the rows, even if your edit didn't touch them. Pass `--pad-ragged` to fill
those rows out with empty fields as part of the edit. Rows with *more*
fields than the header are always an error: silently dropping the extras
would lose data, so the input file has to be fixed first. Use
`tsv_preview.py --ragged` to see exactly which rows are involved.

### 4. Verify

Re-run `tsv_preview.py` on the output file (or the specific rows you
changed) to confirm the edit landed correctly, and show that to the user.
After any `insert_row`/`delete_row`, remember that the output file's row
numbers differ from the input's -- preview the output before writing a
follow-up batch against it.

## When *not* to use this skill

- **Bulk transforms across every row** (e.g. "uppercase the status column
  everywhere", "recompute a derived column for all 10,000 rows", "delete
  every row where status is closed") are better done with a real columnar
  tool if one is available in the environment -- `mlr` (Miller), `csvkit`,
  or `xsv`/`qsv` all handle whole-column and predicate-based operations more
  naturally than a row-by-row edit list. This skill is for targeted,
  LLM-driven inserts/updates/deletes, not mass reformatting.
- **Files where a field legitimately contains an embedded tab or newline**
  (rare in TSV, more common if the file was exported from something that
  didn't sanitize its data). Plain TSV has no standard escaping for this.
  Such values are rejected on the way in; if the *existing* file already
  contains them, the parse will already have split them into the wrong
  columns, so flag it to the user rather than working around it with
  quoting guesses.

## Notes

- Both scripts are pure Python 3 standard library (`csv`, `json`,
  `argparse`) -- no extra dependencies required.
- `scripts/selftest.py` is a dependency-free regression suite covering the
  behavior described above. Run it after changing either script.
- Column/row references are always by name, by 1-indexed data-row number, or
  by a `where` key match -- never by raw character/byte position, so nothing
  about the edit depends on correctly counting delimiters.
- The output keeps the input's line terminator (LF or CRLF).
