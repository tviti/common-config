#!/usr/bin/env python3
"""
tsv_preview.py - Inspect a TSV file without counting tab characters.

Every row is printed as a JSON object keyed by column name, so nothing needs
to be counted or aligned by eye. Row numbers are 1-indexed and refer to DATA
rows only (row 1 = the first row after the header; the header is never row 1),
and they are the same numbers tsv_edit.py's "row" field expects.

Usage:
  python tsv_preview.py file.tsv                      # summary: columns, row count, first/last row
  python tsv_preview.py file.tsv --row 5              # show data row 5 as a JSON object
  python tsv_preview.py file.tsv --rows 5-12          # show a range of data rows
  python tsv_preview.py file.tsv --rows 5             # a range of one is fine
  python tsv_preview.py file.tsv --rows 5-            # row 5 to the end
  python tsv_preview.py file.tsv --grep "text"        # rows containing "text" in any field
  python tsv_preview.py file.tsv --grep "x" --in id   # ...restricted to the 'id' column
  python tsv_preview.py file.tsv --col status         # show one column's value for every row
  python tsv_preview.py file.tsv --ragged             # only rows whose field count is wrong
"""
import csv
import json
import argparse


def load(path):
    with open(path, newline="", encoding="utf-8") as f:
        reader = csv.reader(f, delimiter="\t", quoting=csv.QUOTE_NONE)
        rows = list(reader)
    if not rows:
        raise SystemExit("Input file is empty")
    header, data = rows[0], [list(r) for r in rows[1:]]
    return header, data


def duplicate_columns(header):
    return sorted({c for c in header if header.count(c) > 1})


def warn_duplicates(header):
    dupes = duplicate_columns(header)
    if dupes:
        print(
            f"WARNING: duplicate column name(s) {', '.join(repr(d) for d in dupes)}. "
            f"Each row below shows only the LAST value for such a name, and tsv_edit.py "
            f"refuses to edit this file by name until they are renamed.",
        )


def row_to_obj(header, row):
    obj = {}
    for i, colname in enumerate(header):
        obj[colname] = row[i] if i < len(row) else ""
    if len(row) != len(header):
        obj["_WARNING"] = (
            f"row has {len(row)} fields but header has {len(header)}"
            + (" (tsv_edit.py needs --pad-ragged to edit this file)" if len(row) < len(header) else "")
        )
    return obj


def parse_range(spec, total):
    """Parse 'N', 'N-M' or 'N-' into an inclusive (start, end) row range."""
    s = spec.strip()
    if "-" not in s:
        if not s.isdigit():
            raise SystemExit(f"--rows: expected N, N-M or N-, got {spec!r}")
        return int(s), int(s)
    start_s, end_s = s.split("-", 1)
    if not start_s.strip().isdigit():
        raise SystemExit(f"--rows: expected N, N-M or N-, got {spec!r}")
    start = int(start_s)
    end_s = end_s.strip()
    if not end_s:
        return start, total
    if not end_s.isdigit():
        raise SystemExit(f"--rows: expected N, N-M or N-, got {spec!r}")
    return start, int(end_s)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("file")
    ap.add_argument("--row", type=int, help="show a single data row (1-indexed)")
    ap.add_argument("--rows", help="show a range of data rows, e.g. 5-12, 5, or 5-")
    ap.add_argument("--grep", help="show rows where a field contains this text (case-insensitive)")
    ap.add_argument("--in", dest="grep_col", metavar="COL",
                    help="restrict --grep to this column instead of searching every field")
    ap.add_argument("--col", help="show this column's value across all rows")
    ap.add_argument("--ragged", action="store_true",
                    help="show only rows whose field count does not match the header")
    args = ap.parse_args()

    header, data = load(args.file)
    warn_duplicates(header)

    def emit(i, row):
        print(json.dumps({"row": i, **row_to_obj(header, row)}, ensure_ascii=False))

    if args.row is not None:
        idx = args.row - 1
        if not (0 <= idx < len(data)):
            raise SystemExit(f"Row {args.row} out of range (file has {len(data)} data rows)")
        print(json.dumps({"row": args.row, **row_to_obj(header, data[idx])}, ensure_ascii=False, indent=2))
        return

    if args.rows:
        start, end = parse_range(args.rows, len(data))
        start, end = max(start, 1), min(end, len(data))
        shown = 0
        for i in range(start, end + 1):
            emit(i, data[i - 1])
            shown += 1
        if not shown:
            print(f"(no rows in range {args.rows!r}; file has {len(data)} data rows)")
        return

    if args.grep is not None:
        needle = args.grep.lower()
        ci = None
        if args.grep_col:
            if args.grep_col not in header:
                raise SystemExit(f"Column {args.grep_col!r} not found. Header columns: {header}")
            ci = header.index(args.grep_col)
        found = 0
        for i, row in enumerate(data, start=1):
            if ci is None:
                hit = any(needle in cell.lower() for cell in row)
            else:
                hit = needle in (row[ci] if ci < len(row) else "").lower()
            if hit:
                emit(i, row)
                found += 1
        if not found:
            where = f" in column {args.grep_col!r}" if args.grep_col else ""
            print(f"(no rows matched {args.grep!r}{where})")
        else:
            print(f"({found} row(s) matched)")
        return

    if args.col:
        if args.col not in header:
            raise SystemExit(f"Column {args.col!r} not found. Header columns: {header}")
        ci = header.index(args.col)
        for i, row in enumerate(data, start=1):
            val = row[ci] if ci < len(row) else ""
            print(json.dumps({"row": i, args.col: val}, ensure_ascii=False))
        return

    if args.ragged:
        bad = [(i, r) for i, r in enumerate(data, start=1) if len(r) != len(header)]
        for i, row in bad:
            emit(i, row)
        if not bad:
            print(f"(every row has {len(header)} fields)")
        return

    ragged = sum(1 for r in data if len(r) != len(header))
    summary = {
        "columns": header,
        "num_columns": len(header),
        "num_data_rows": len(data),
        "first_row": row_to_obj(header, data[0]) if data else None,
        "last_row": row_to_obj(header, data[-1]) if data else None,
    }
    if duplicate_columns(header):
        summary["duplicate_columns"] = duplicate_columns(header)
    if ragged:
        summary["ragged_rows"] = f"{ragged} row(s) do not have {len(header)} fields; see --ragged"
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
