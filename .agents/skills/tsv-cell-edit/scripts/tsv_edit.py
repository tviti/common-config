#!/usr/bin/env python3
"""
tsv_edit.py - Apply structured edits to a TSV file without hand-editing
tab-delimited text.

Usage:
  python tsv_edit.py input.tsv edits.json output.tsv [--force] [--pad-ragged]
  python tsv_edit.py input.tsv edits.json --dry-run

edits.json format:
{
  "operations": [
    {"op": "set",           "row": 5, "col": "status", "value": "done"},
    {"op": "set",           "where": {"id": "101"}, "col": "status", "value": "done"},
    {"op": "set_row",       "row": 5, "values": {"status": "done", "notes": "checked"}},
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

Row addressing:
- "row" is 1-indexed and refers to DATA rows (row 1 = the first row after
  the header). The header itself is never row 1.
- Row numbers ALWAYS refer to the input file, not to the running state of
  the edit. Inserting or deleting a row does not renumber the rows that
  later operations refer to, so a batch written from a single
  tsv_preview.py pass stays correct no matter what order the ops are in.
- Deleting a row and then referring to it again is an error, not a silent
  no-op. Rows created by append_row/insert_row cannot be addressed by
  number within the same batch -- edit them in a second batch, or give
  their values up front.
- Instead of "row", any of set / set_row / delete_row can take
  "where": {"col": "value", ...}, which selects the single row whose cells
  match all the given columns exactly. Matching zero rows or more than one
  row is an error.

Column addressing:
- "col" / "name" / the keys inside "values" must match header column names
  exactly (case-sensitive). Referencing an unknown column aborts with the
  list of valid names -- columns are never silently created by
  "set"/"set_row". Column names are resolved against the header as it
  stands at that point in the batch, so add_column/rename_column/
  delete_column affect the ops that follow them.
- For "set_row" and "insert_row"/"append_row", any column not mentioned in
  "values" is left as-is (set_row) or defaulted to "" (append_row/insert_row
  on a brand new row). This is the safe way to handle rows that are mostly
  null columns: you only ever specify the columns you actually care about.
- "add_column" puts the new column last unless given exactly one of
  "before": <column>, "after": <column> or "position": <1-indexed>.
  "move_column" takes the same three keys and requires one of them.
  "reorder_columns" takes "columns", the whole header in its new order; it
  must name every existing column exactly once, so a forgotten, unknown or
  duplicated name is an error rather than a silently dropped column.
  Neither op changes any column's name, so column-name resolution in the
  ops after them is unaffected.

Values:
- Values are written verbatim. A value containing a tab, newline or
  carriage return is rejected during validation (plain TSV has no standard
  escaping for these).
- null becomes the empty string. Numbers and booleans are stringified.

Safety:
- Every operation is checked before anything is written, and ALL problems
  in the batch are reported at once. If any operation is invalid, the
  script writes nothing -- it never partially applies a batch of edits.
- After applying all edits, every row is checked to have exactly the same
  number of fields as the header. If that check fails, nothing is written.
- Output is written to a temp file and moved into place, so an error part
  way through writing cannot leave a truncated file behind.
- --dry-run validates the batch and prints the same log, but writes nothing
  and takes no output path. Use it to see which rows a delete_row/'where'
  batch actually selects, and what they contain, before committing to it.
- A short row anywhere in the input fails validation even if you did not
  touch it. Pass --pad-ragged to pad short rows out to the header width
  with empty fields. Over-long rows are always an error: dropping fields
  would lose data.
"""
import argparse
import copy
import csv
import json
import os
import tempfile

BAD_CHARS = {"\t": "tab", "\n": "newline", "\r": "carriage return"}


def current_umask():
    m = os.umask(0)
    os.umask(m)
    return m


def sniff_terminator(path):
    """Return the line terminator the input file uses."""
    with open(path, "rb") as f:
        chunk = f.read(65536)
    i = chunk.find(b"\n")
    if i > 0 and chunk[i - 1:i] == b"\r":
        return "\r\n"
    return "\n"


def load(path):
    try:
        with open(path, newline="", encoding="utf-8") as f:
            reader = csv.reader(f, delimiter="\t", quoting=csv.QUOTE_NONE)
            rows = list(reader)
    except FileNotFoundError:
        raise SystemExit(f"Input file not found: {path}")
    if not rows:
        raise SystemExit("Input file is empty")
    header, data = rows[0], [list(r) for r in rows[1:]]
    dupes = sorted({c for c in header if header.count(c) > 1})
    if dupes:
        raise SystemExit(
            f"Header has duplicate column name(s): {', '.join(repr(d) for d in dupes)}. "
            f"A name would be ambiguous, so this file cannot be edited by name -- "
            f"rename the duplicates in the input file first."
        )
    return header, data


def coerce(value):
    """Normalize a JSON value to the string that will be written."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    raise ValueError(f"value must be a string, number, boolean or null, got {type(value).__name__}")


class Batch:
    """Applies operations to a copy of the file, collecting every error."""

    def __init__(self, header, data):
        self.header = list(header)
        # Each row carries the input-file row number it came from ("rid"),
        # so later ops can address rows by their original position even
        # after earlier ops have inserted or deleted rows. Rows created in
        # this batch have rid None.
        self.rows = [{"rid": i, "cells": list(r)} for i, r in enumerate(copy.deepcopy(data), start=1)]
        self.orig_count = len(self.rows)
        self.deleted = {}  # rid -> op number that deleted it
        self.padded = set()  # rids of short input rows an op had to pad
        self.log = []
        self.errors = []

    # -- error helpers ---------------------------------------------------

    def fail(self, n, msg):
        self.errors.append(f"Op {n}: {msg}")
        return None

    def need(self, n, op, *keys):
        missing = [k for k in keys if k not in op]
        if missing:
            self.fail(n, f"{op.get('op')!r} requires {', '.join(repr(k) for k in missing)}")
            return False
        return True

    # -- resolution ------------------------------------------------------

    def col_index(self, n, name):
        if not isinstance(name, str):
            return self.fail(n, f"column name must be a string, got {name!r}")
        if name not in self.header:
            return self.fail(n, f"unknown column {name!r}. Valid columns: {self.header}")
        return self.header.index(name)

    def row_index(self, n, op):
        """Resolve op's 'row' or 'where' to an index into self.rows."""
        has_row, has_where = "row" in op, "where" in op
        if has_row == has_where:
            return self.fail(n, "needs exactly one of 'row' or 'where'")
        if has_where:
            return self.where_index(n, op["where"])

        rid = op["row"]
        if not isinstance(rid, int) or isinstance(rid, bool):
            return self.fail(n, f"'row' must be an integer, got {rid!r}")
        for i, r in enumerate(self.rows):
            if r["rid"] == rid:
                return i
        if rid in self.deleted:
            return self.fail(n, f"row {rid} was deleted by op {self.deleted[rid]}")
        if 1 <= rid <= self.orig_count:
            return self.fail(n, f"row {rid} is not addressable (rows added in this batch have no number)")
        return self.fail(n, f"row {rid} out of range (input file has {self.orig_count} data rows)")

    def where_index(self, n, where):
        if not isinstance(where, dict) or not where:
            return self.fail(n, f"'where' must be a non-empty object, got {where!r}")
        indices = []
        for k in where:
            if self.col_index(n, k) is None:
                return None
        for i, r in enumerate(self.rows):
            if all(self.cell(r, k) == coerce(v) for k, v in where.items()):
                indices.append(i)
        if not indices:
            return self.fail(n, f"'where' {where} matched no rows")
        if len(indices) > 1:
            labels = [self.label(self.rows[i]) for i in indices]
            return self.fail(n, f"'where' {where} matched {len(indices)} rows ({', '.join(labels)}); it must match exactly one")
        return indices[0]

    def cell(self, row, name):
        ci = self.header.index(name)
        return row["cells"][ci] if ci < len(row["cells"]) else ""

    def label(self, row):
        return f"row {row['rid']}" if row["rid"] is not None else "a row added in this batch"

    def pad(self, row):
        """Square a row up to the header width, remembering that we had to."""
        if len(row["cells"]) < len(self.header):
            if row["rid"] is not None:
                self.padded.add(row["rid"])
            row["cells"] += [""] * (len(self.header) - len(row["cells"]))

    def column_name(self, n, name, field):
        """Validate a column name this batch is creating."""
        if not isinstance(name, str) or not name.strip():
            return self.fail(n, f"{field!r} must be a non-empty column name, got {name!r}")
        for ch, label in BAD_CHARS.items():
            if ch in name:
                return self.fail(n, f"{field!r}: column name contains a {label}, which plain TSV cannot represent")
        return name

    def placement(self, n, op, header):
        """Resolve 'before'/'after'/'position' to the index at which to insert
        a column into `header` (which, for move_column, no longer contains
        the moving column). With none of them the column goes last."""
        keys = [k for k in ("before", "after", "position") if k in op]
        if len(keys) > 1:
            return self.fail(n, f"give at most one of 'before', 'after', 'position', not {keys}")
        if not keys:
            return len(header)
        key, v = keys[0], op[keys[0]]
        if key == "position":
            if not isinstance(v, int) or isinstance(v, bool) or not 1 <= v <= len(header) + 1:
                return self.fail(n, f"'position' must be an integer from 1 to {len(header) + 1}, got {v!r}")
            return v - 1
        if not isinstance(v, str):
            return self.fail(n, f"{key!r} must be a column name, got {v!r}")
        if v == op.get("name"):
            return self.fail(n, f"cannot place column {v!r} {key} itself")
        if v not in header:
            return self.fail(n, f"unknown column {v!r} in {key!r}. Valid columns: {header}")
        return header.index(v) + (1 if key == "after" else 0)

    def value(self, n, v, ctx):
        try:
            s = coerce(v)
        except ValueError as e:
            return self.fail(n, f"{ctx}: {e}")
        for ch, name in BAD_CHARS.items():
            if ch in s:
                return self.fail(n, f"{ctx}: value contains a {name}, which plain TSV cannot represent")
        return s

    def new_row(self, n, values, default=""):
        if not isinstance(values, dict):
            return self.fail(n, f"'values' must be an object, got {values!r}")
        cells = [default] * len(self.header)
        ok = True
        for k, v in values.items():
            ci = self.col_index(n, k)
            s = self.value(n, v, f"column {k!r}")
            if ci is None or s is None:
                ok = False
                continue
            cells[ci] = s
        return cells if ok else None

    # -- operations ------------------------------------------------------

    def run(self, operations):
        if not isinstance(operations, list):
            raise SystemExit("edits JSON: 'operations' must be a list")
        for n, op in enumerate(operations, start=1):
            if not isinstance(op, dict):
                self.fail(n, f"each operation must be an object, got {op!r}")
                continue
            handler = getattr(self, f"op_{op.get('op')}", None)
            if handler is None:
                self.fail(n, f"unknown op {op.get('op')!r}")
                continue
            handler(n, op)
        return self

    def op_set(self, n, op):
        if not self.need(n, op, "col", "value"):
            return
        i = self.row_index(n, op)
        ci = self.col_index(n, op["col"])
        val = self.value(n, op["value"], f"column {op['col']!r}")
        if i is None or ci is None or val is None:
            return
        row = self.rows[i]
        self.pad(row)
        old = row["cells"][ci]
        row["cells"][ci] = val
        self.log.append(f"set {self.label(row)}, col {op['col']!r}: {old!r} -> {val!r}")

    def op_set_row(self, n, op):
        if not self.need(n, op, "values"):
            return
        if not isinstance(op["values"], dict):
            self.fail(n, f"'values' must be an object, got {op['values']!r}")
            return
        i = self.row_index(n, op)
        if i is None:
            return
        row = self.rows[i]
        self.pad(row)
        for k, v in op["values"].items():
            ci = self.col_index(n, k)
            val = self.value(n, v, f"column {k!r}")
            if ci is None or val is None:
                continue
            old = row["cells"][ci]
            row["cells"][ci] = val
            self.log.append(f"set {self.label(row)}, col {k!r}: {old!r} -> {val!r}")

    def op_append_row(self, n, op):
        if not self.need(n, op, "values"):
            return
        cells = self.new_row(n, op["values"])
        if cells is None:
            return
        self.rows.append({"rid": None, "cells": cells})
        self.log.append(f"appended a row at the end: {op['values']}")

    def op_insert_row(self, n, op):
        if not self.need(n, op, "values"):
            return
        cells = self.new_row(n, op["values"])
        rid = op.get("row")
        if "row" not in op:
            self.fail(n, "'insert_row' requires 'row' (insert before this input row; use append_row for the end)")
            return
        if rid == self.orig_count + 1:
            at = len(self.rows)
        else:
            at = self.row_index(n, {"row": rid})
        if cells is None or at is None:
            return
        self.rows.insert(at, {"rid": None, "cells": cells})
        self.log.append(f"inserted a new row before input row {rid}: {op['values']}")

    def op_delete_row(self, n, op):
        i = self.row_index(n, op)
        if i is None:
            return
        row = self.rows.pop(i)
        if row["rid"] is not None:
            self.deleted[row["rid"]] = n
        preview = dict(zip(self.header, row["cells"]))
        self.log.append(f"deleted {self.label(row)}: {preview}")

    def op_add_column(self, n, op):
        if not self.need(n, op, "name"):
            return
        name = op["name"]
        if not isinstance(name, str):
            self.fail(n, f"column name must be a string, got {name!r}")
            return
        if name in self.header:
            self.fail(n, f"column {name!r} already exists")
            return
        if self.column_name(n, name, "name") is None:
            return
        default = self.value(n, op.get("default", ""), "default")
        at = self.placement(n, op, self.header)
        if default is None or at is None:
            return
        for r in self.rows:
            self.pad(r)  # square rows up at the OLD width before widening
        self.header.insert(at, name)
        for r in self.rows:
            r["cells"].insert(at, default)
        self.log.append(f"added column {name!r} at position {at + 1} with default {default!r}")

    def op_delete_column(self, n, op):
        if not self.need(n, op, "name"):
            return
        ci = self.col_index(n, op["name"])
        if ci is None:
            return
        if len(self.header) == 1:
            self.fail(n, "cannot delete the only column")
            return
        self.header.pop(ci)
        for r in self.rows:
            if ci < len(r["cells"]):
                r["cells"].pop(ci)
        self.log.append(f"deleted column {op['name']!r} from {len(self.rows)} row(s)")

    def op_rename_column(self, n, op):
        if not self.need(n, op, "name", "to"):
            return
        ci = self.col_index(n, op["name"])
        to = op["to"]
        if ci is None:
            return
        if self.column_name(n, to, "to") is None:
            return
        if to in self.header:
            self.fail(n, f"cannot rename {op['name']!r} to {to!r}: that column already exists")
            return
        self.header[ci] = to
        self.log.append(f"renamed column {op['name']!r} -> {to!r}")

    def op_move_column(self, n, op):
        if not self.need(n, op, "name"):
            return
        ci = self.col_index(n, op["name"])
        if ci is None:
            return
        keys = [k for k in ("before", "after", "position") if k in op]
        if not keys:
            self.fail(n, "'move_column' requires one of 'before', 'after', 'position'")
            return
        # Place it relative to the header with the moving column taken out.
        at = self.placement(n, op, self.header[:ci] + self.header[ci + 1:])
        if at is None:
            return
        for r in self.rows:
            self.pad(r)  # so every row has a cell at ci to move
        self.header.insert(at, self.header.pop(ci))
        for r in self.rows:
            r["cells"].insert(at, r["cells"].pop(ci))
        where = {"before": "before", "after": "after", "position": "to position"}[keys[0]]
        self.log.append(f"moved column {op['name']!r} {where} {op[keys[0]]!r}; header is now {self.header}")

    def op_reorder_columns(self, n, op):
        if not self.need(n, op, "columns"):
            return
        cols = op["columns"]
        if not isinstance(cols, list) or not all(isinstance(c, str) for c in cols):
            self.fail(n, f"'columns' must be a list of column names, got {cols!r}")
            return
        problems = []
        missing = [c for c in self.header if c not in cols]
        unknown = sorted({c for c in cols if c not in self.header})
        dupes = sorted({c for c in cols if cols.count(c) > 1})
        if missing:
            problems.append(f"missing {missing}")
        if unknown:
            problems.append(f"unknown {unknown}")
        if dupes:
            problems.append(f"duplicated {dupes}")
        if problems:
            self.fail(n, f"'columns' must list every existing column exactly once: "
                         f"{'; '.join(problems)}. Current header: {self.header}")
            return
        order = [self.header.index(c) for c in cols]
        for r in self.rows:
            self.pad(r)
            # Keep cells past the header so the width check still sees them.
            r["cells"] = [r["cells"][i] for i in order] + r["cells"][len(order):]
        old, self.header = self.header, list(cols)
        self.log.append(f"reordered columns {old} -> {self.header}")


def check_widths(header, rows, padded, pad_ragged):
    """Return (fixed_rows, errors) after enforcing header width on every row."""
    errors, out = [], []
    if padded and not pad_ragged:
        rids = ", ".join(str(i) for i in sorted(padded))
        errors.append(
            f"input row(s) {rids} were shorter than the header and had to be padded "
            f"to be edited. Re-run with --pad-ragged to accept that."
        )
    for r in rows:
        cells = r["cells"]
        label = f"input row {r['rid']}" if r["rid"] is not None else "a row added in this batch"
        if len(cells) < len(header):
            if pad_ragged:
                cells = cells + [""] * (len(header) - len(cells))
            else:
                errors.append(
                    f"{label} has {len(cells)} fields, header has {len(header)}. "
                    f"Re-run with --pad-ragged to fill it out with empty fields."
                )
        elif len(cells) > len(header):
            errors.append(
                f"{label} has {len(cells)} fields, header has {len(header)}. "
                f"Extra fields are never dropped automatically; fix the input file."
            )
        out.append(cells)
    return out, errors


def write_atomic(path, header, rows, terminator):
    # Follow a symlinked output path rather than replacing the link itself.
    path = os.path.realpath(path)
    d = os.path.dirname(path)
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".tsv_edit.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", newline="", encoding="utf-8") as f:
            # quotechar=None: plain TSV has no quoting, so a '"' is an ordinary
            # character. Without this the writer raises "need to escape" on any
            # field containing a double quote, which the reader passes through fine.
            writer = csv.writer(f, delimiter="\t", quoting=csv.QUOTE_NONE,
                                quotechar=None, lineterminator=terminator)
            writer.writerow(header)
            writer.writerows(rows)
        # mkstemp creates 0600; keep the mode the file already had.
        if os.path.exists(path):
            os.chmod(tmp, os.stat(path).st_mode & 0o7777)
        else:
            os.chmod(tmp, 0o666 & ~current_umask())
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("input")
    ap.add_argument("edits_json")
    ap.add_argument("output", nargs="?", help="output path; omit it only with --dry-run")
    ap.add_argument("--dry-run", action="store_true",
                    help="validate and log the edits without writing any file")
    ap.add_argument("--force", action="store_true", help="allow output to overwrite input")
    ap.add_argument("--pad-ragged", action="store_true",
                    help="pad short input rows out to the header width instead of failing")
    args = ap.parse_args()

    if args.dry_run:
        if args.output:
            raise SystemExit("--dry-run writes nothing; drop the output path")
    elif not args.output:
        raise SystemExit("Missing output path (or pass --dry-run to write nothing)")
    elif os.path.abspath(args.output) == os.path.abspath(args.input) and not args.force:
        raise SystemExit("Refusing to overwrite the input file without --force")

    header, data = load(args.input)
    try:
        with open(args.edits_json, encoding="utf-8") as f:
            spec = json.load(f)
    except FileNotFoundError:
        raise SystemExit(f"Edits file not found: {args.edits_json}")
    except json.JSONDecodeError as e:
        raise SystemExit(f"{args.edits_json} is not valid JSON: {e}")
    if not isinstance(spec, dict) or "operations" not in spec:
        raise SystemExit("edits JSON must be an object with an 'operations' key")

    batch = Batch(header, data).run(spec["operations"])
    rows, width_errors = check_widths(batch.header, batch.rows, batch.padded, args.pad_ragged)
    errors = batch.errors + width_errors

    if errors:
        print(f"{len(errors)} problem(s) found. Nothing was written.")
        for e in errors:
            print(f"  - {e}")
        raise SystemExit(1)

    def report(verb):
        print(f"{verb} {len(spec['operations'])} operation(s):")
        for line in batch.log:
            print(f"  - {line}")

    if args.dry_run:
        report("Would apply")
        print(f"DRY RUN: nothing written. Result would be {len(rows)} data rows, "
              f"{len(batch.header)} columns.")
        return

    # Write first, report second: never tell the user an edit was applied
    # before it actually reached disk.
    write_atomic(args.output, batch.header, rows, sniff_terminator(args.input))
    report("Applied")
    print(f"Wrote {len(rows)} data rows, {len(batch.header)} columns to {args.output}")


if __name__ == "__main__":
    main()
