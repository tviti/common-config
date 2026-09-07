"""Self-contained regression suite for the tsv-cell-edit scripts.

Run it after changing tsv_edit.py or tsv_preview.py:

    python3 scripts/selftest.py

It works in a temp directory and leaves nothing behind. No dependencies.
"""
import json, os, shutil, stat, subprocess, sys, tempfile

D = os.path.dirname(os.path.abspath(__file__))
EDIT, PREV = os.path.join(D, "tsv_edit.py"), os.path.join(D, "tsv_preview.py")
tmp = tempfile.mkdtemp()
fails = []

def tsv(name, text):
    p = os.path.join(tmp, name)
    open(p, "w", newline="").write(text)
    return p

def ops(name, *o):
    p = os.path.join(tmp, name)
    json.dump({"operations": list(o)}, open(p, "w"))
    return p

def run(script, *args):
    r = subprocess.run([sys.executable, script, *args], capture_output=True, text=True)
    return r.returncode, r.stdout + r.stderr

def check(label, cond, detail=""):
    if cond:
        print(f"  ok   {label}")
    else:
        print(f"  FAIL {label} {detail}")
        fails.append(label)

def out(p):
    return open(p, newline="").read()

base = "id\tname\tnote\n1\ta\tx\n2\tb\ty\n3\tc\tz\n4\td\tw\n"

print("row numbers refer to the input file, not the running state")
f = tsv("t.tsv", base)
e = ops("a.json", {"op": "delete_row", "row": 2},
        {"op": "set", "row": 3, "col": "note", "value": "HIT"},
        {"op": "insert_row", "row": 1, "values": {"id": "0"}},
        {"op": "append_row", "values": {"id": "5"}})
rc, o = run(EDIT, f, e, os.path.join(tmp, "a.tsv"))
check("batch applies", rc == 0, o)
check("delete+set hit the right rows",
      out(os.path.join(tmp, "a.tsv")) == "id\tname\tnote\n0\t\t\n1\ta\tx\n3\tc\tHIT\n4\td\tw\n5\t\t\n",
      repr(out(os.path.join(tmp, "a.tsv"))))

print("errors accumulate and nothing is written")
e = ops("b.json", {"op": "delete_row", "row": 2}, {"op": "set", "row": 2, "col": "note", "value": "x"},
        {"op": "set", "row": 99, "col": "note", "value": "x"}, {"op": "set", "row": 1, "col": "nope", "value": "x"},
        {"op": "bogus"}, {"op": "set", "row": 1, "col": "note"})
rc, o = run(EDIT, f, e, os.path.join(tmp, "b.tsv"))
check("exit 1", rc == 1)
check("all 5 errors reported", o.count("  - ") == 5, o)
check("no file written", not os.path.exists(os.path.join(tmp, "b.tsv")))

print("where selector")
d = tsv("d.tsv", "id\tname\n1\tdup\n2\tdup\n3\tuniq\n")
rc, o = run(EDIT, d, ops("c.json", {"op": "set", "where": {"name": "dup"}, "col": "id", "value": "9"},
                         {"op": "delete_row", "where": {"name": "nope"}}), os.path.join(tmp, "c.tsv"))
check("ambiguous where rejected", "matched 2 rows" in o, o)
check("empty where rejected", "matched no rows" in o, o)
rc, o = run(EDIT, d, ops("c2.json", {"op": "delete_row", "where": {"name": "uniq"}}), os.path.join(tmp, "c2.tsv"))
check("unique where deletes", rc == 0 and out(os.path.join(tmp, "c2.tsv")) == "id\tname\n1\tdup\n2\tdup\n")

print("column ops")
e = ops("e.json", {"op": "add_column", "name": "flag", "default": "-"},
        {"op": "set", "row": 1, "col": "flag", "value": "yes"},
        {"op": "rename_column", "name": "flag", "to": "flagged"},
        {"op": "delete_column", "name": "note"})
rc, o = run(EDIT, f, e, os.path.join(tmp, "e.tsv"))
check("add/rename/delete column", rc == 0 and out(os.path.join(tmp, "e.tsv")) ==
      "id\tname\tflagged\n1\ta\tyes\n2\tb\t-\n3\tc\t-\n4\td\t-\n", o + repr(out(os.path.join(tmp, "e.tsv"))))
rc, o = run(EDIT, f, ops("e2.json", {"op": "add_column", "name": ""},
                         {"op": "add_column", "name": "a\tb"},
                         {"op": "rename_column", "name": "note", "to": 42}), os.path.join(tmp, "e2.tsv"))
check("bad column names rejected", rc == 1 and o.count("  - ") == 3, o)

print("values")
rc, o = run(EDIT, f, ops("v.json", {"op": "set", "row": 1, "col": "note", "value": "a\tb"},
                         {"op": "set", "row": 2, "col": "note", "value": "a\nb"}), os.path.join(tmp, "v.tsv"))
check("tab/newline in value rejected before writing", rc == 1 and not os.path.exists(os.path.join(tmp, "v.tsv")), o)
rc, o = run(EDIT, f, ops("v2.json", {"op": "set", "row": 1, "col": "note", "value": 'say "hi"'},
                         {"op": "set", "row": 2, "col": "note", "value": None},
                         {"op": "set", "row": 3, "col": "note", "value": 42},
                         {"op": "set", "row": 4, "col": "note", "value": True}), os.path.join(tmp, "v2.tsv"))
check("quotes/null/number/bool", rc == 0 and out(os.path.join(tmp, "v2.tsv")) ==
      'id\tname\tnote\n1\ta\tsay "hi"\n2\tb\t\n3\tc\t42\n4\td\ttrue\n', o + repr(out(os.path.join(tmp, "v2.tsv"))))
q = tsv("q.tsv", 'id\tv\n1\tsay "hi"\n2\tb\n')
rc, o = run(EDIT, q, ops("q.json", {"op": "set", "row": 2, "col": "v", "value": "z"}), os.path.join(tmp, "q.out.tsv"))
check("pre-existing quote in untouched row survives", rc == 0 and 'say "hi"' in out(os.path.join(tmp, "q.out.tsv")), o)

print("ragged input")
r = tsv("r.tsv", "id\tname\tnote\n1\ta\tx\n2\tb\n")
s1 = ops("s.json", {"op": "set", "row": 1, "col": "note", "value": "y"})
rc, o = run(EDIT, r, s1, os.path.join(tmp, "s.tsv"))
check("short row blocks without flag", rc == 1, o)
rc, o = run(EDIT, r, ops("s2.json", {"op": "add_column", "name": "f"}), os.path.join(tmp, "s2.tsv"))
check("add_column does not bypass the gate", rc == 1, o)
rc, o = run(EDIT, r, s1, os.path.join(tmp, "s3.tsv"), "--pad-ragged")
check("--pad-ragged pads", rc == 0 and out(os.path.join(tmp, "s3.tsv")) == "id\tname\tnote\n1\ta\ty\n2\tb\t\n", o)
lo = tsv("long.tsv", "id\tname\n1\ta\tEXTRA\n")
rc, o = run(EDIT, lo, ops("l.json", {"op": "set", "row": 1, "col": "name", "value": "q"}),
            os.path.join(tmp, "l.tsv"), "--pad-ragged")
check("over-long row always fails", rc == 1 and "never dropped" in o, o)

print("duplicate headers")
dup = tsv("dup.tsv", "id\tval\tval\n1\ta\tb\n")
rc, o = run(EDIT, dup, s1, os.path.join(tmp, "dup.out.tsv"))
check("edit refuses duplicate header", rc == 1 and "duplicate column name" in o, o)
rc, o = run(PREV, dup, "--row", "1")
check("preview warns on duplicate header", "WARNING: duplicate column name" in o, o)

print("file handling")
crlf = tsv("crlf.tsv", "id\tname\r\n1\ta\r\n")
rc, o = run(EDIT, crlf, ops("cr.json", {"op": "set", "row": 1, "col": "name", "value": "z"}),
            os.path.join(tmp, "crlf.out.tsv"))
check("CRLF preserved", rc == 0 and out(os.path.join(tmp, "crlf.out.tsv")) == "id\tname\r\n1\tz\r\n", repr(o))
perm = tsv("perm.tsv", "id\tv\n1\ta\n"); os.chmod(perm, 0o664)
rc, o = run(EDIT, perm, ops("p.json", {"op": "set", "row": 1, "col": "v", "value": "z"}), perm, "--force")
check("in-place keeps mode 664", rc == 0 and stat.S_IMODE(os.stat(perm).st_mode) == 0o664,
      oct(stat.S_IMODE(os.stat(perm).st_mode)))
link = os.path.join(tmp, "link.tsv"); os.symlink(perm, link)
rc, o = run(EDIT, q, os.path.join(tmp, "p.json"), link)
check("symlink output followed, not replaced", os.path.islink(link), o)
rc, o = run(EDIT, f, os.path.join(tmp, "p.json"), f)
check("refuses in-place without --force", rc == 1 and "--force" in o, o)
rc, o = run(EDIT, os.path.join(tmp, "missing.tsv"), s1, os.path.join(tmp, "z.tsv"))
check("missing input: clean error", rc == 1 and "Traceback" not in o, o)
rc, o = run(EDIT, f, os.path.join(tmp, "missing.json"), os.path.join(tmp, "z.tsv"))
check("missing edits: clean error", rc == 1 and "Traceback" not in o, o)
open(os.path.join(tmp, "bad.json"), "w").write("{nope")
rc, o = run(EDIT, f, os.path.join(tmp, "bad.json"), os.path.join(tmp, "z.tsv"))
check("bad JSON: clean error", rc == 1 and "Traceback" not in o, o)

print("dry run")
rc, o = run(EDIT, f, os.path.join(tmp, "a.json"), "--dry-run")
check("dry-run logs and writes nothing", rc == 0 and "DRY RUN" in o and "deleted row 2" in o, o)
rc, o = run(EDIT, f, os.path.join(tmp, "a.json"), os.path.join(tmp, "dr.tsv"), "--dry-run")
check("dry-run rejects an output path", rc == 1, o)
rc, o = run(EDIT, f, os.path.join(tmp, "a.json"))
check("missing output path: clean error", rc == 1 and "Traceback" not in o, o)
rc, o = run(EDIT, f, ops("bad2.json", {"op": "set", "row": 99, "col": "note", "value": "x"}), "--dry-run")
check("dry-run still reports errors", rc == 1, o)

print("preview")
rc, o = run(PREV, f, "--rows", "2")
check("--rows N", o.strip().startswith('{"row": 2'), o)
rc, o = run(PREV, f, "--rows", "3-")
check("--rows N-", o.count('{"row"') == 2, o)
rc, o = run(PREV, f, "--rows", "1-99999999999")
check("huge range clamped", rc == 0 and o.count('{"row"') == 4, o[:200])
rc, o = run(PREV, f, "--rows", "bad")
check("bad range: clean error", rc == 1 and "Traceback" not in o, o)
rc, o = run(PREV, f, "--grep", "a", "--in", "name")
check("--grep --in scopes", o.count('{"row"') == 1, o)
rc, o = run(PREV, f, "--grep", "a", "--in", "nope")
check("--grep unknown column errors", rc == 1 and "not found" in o, o)
rc, o = run(PREV, r, "--ragged")
check("--ragged lists short rows", '"row": 2' in o and "_WARNING" in o, o)
rc, o = run(PREV, f)
check("summary", '"num_data_rows": 4' in o, o)

shutil.rmtree(tmp)
print()
print(f"{len(fails)} failure(s)" + (": " + ", ".join(fails) if fails else " -- all green"))
sys.exit(1 if fails else 0)
