"""Ad-hoc tests for the pk feature: parsing, validation, and completion."""
import json
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from parser import parse_source, build_dag, get_pk_field
from validator import validate
import server

OK = []
def check(name, cond, extra=""):
    OK.append((name, cond))
    print(f"{'PASS' if cond else 'FAIL'}: {name} {extra}")

# ---------- 1. parsing ----------
src_ok = """
class Person:
    pk: id
    id: str
    name: str

class Alice(Person):
    id = 'P001'
    name = 'Alice'

class Bob(Person):
    id = 'P002'
    name = 'Bob'

class Teacher:
    subject: str
    students: list[Person]
    advisor: Person
"""
r = parse_source(src_ok)
dag = build_dag(r)
check("pk parsed on Person", r.classes["Person"].pk_field == "id")
check("pk not a normal field", "pk" not in r.classes["Person"].fields)
check("pk inherited by Alice", get_pk_field("Alice", r.classes, dag) == "id")
check("no diagnostics for valid pk", validate(r) == [], str([d.message for d in validate(r)]))

# ---------- 2. validation: pk field missing ----------
src_missing = """
class A:
    pk: id
    name: str
"""
r2 = parse_source(src_missing)
d2 = validate(r2)
check("missing pk field reported", any("does not exist" in d.message for d in d2), str([d.message for d in d2]))

# ---------- 3. validation: pk field not simple type ----------
src_bad_type = """
class A:
    pk: id
    id: list
"""
r3 = parse_source(src_bad_type)
d3 = validate(r3)
check("non-simple pk type reported", any("must be a simple type" in d.message for d in d3), str([d.message for d in d3]))

# ---------- 4. validation: duplicate pk values ----------
src_dup = """
class Person:
    pk: id
    id: str
    name: str

class X(Person):
    id = 'P001'
    name = 'X'

class Y(Person):
    id = 'P001'
    name = 'Y'
"""
r4 = parse_source(src_dup)
d4 = validate(r4)
check("duplicate pk value reported", any("Duplicate pk value" in d.message for d in d4), str([d.message for d in d4]))

# ---------- 5. completion: pk value candidates ----------
def complete(source, line_0, char_0=None):
    uri = "test://doc"
    server.documents[uri] = source
    lines_ = source.split("\n")
    if char_0 is None:
        char_0 = len(lines_[line_0]) if line_0 < len(lines_) else 0
    resp = server.handle_completion(1, {
        "textDocument": {"uri": uri},
        "position": {"line": line_0, "character": char_0},
    })
    return json.loads(resp)["result"]["items"]

src_teacher = src_ok + """
class Math(Teacher):
    subject = 'math'
    students = ['P0
"""
lines = src_teacher.rstrip("\n").split("\n")
items = complete(src_teacher, len(lines) - 1)
labels = [i["label"] for i in items]
check("list[Person] pk completion", "'P001'" in labels and "'P002'" in labels, str(labels))
check("pk_value data tag", all(i.get("data") == "pk_value" for i in items), str(items[:1]))
check("insertText closes quote", any(i["insertText"] == "P001'" for i in items), str([i["insertText"] for i in items]))

src_advisor = src_ok + """
class Math(Teacher):
    subject = 'math'
    students = ['P001']
    advisor = 
"""
lines = src_advisor.rstrip("\n").split("\n")
items = complete(src_advisor, len(lines) - 1)
labels = [i["label"] for i in items]
check("Person field pk completion (no quote yet)", "'P001'" in labels, str(labels))

# ---------- 6. completion: pk: declaration suggests field names ----------
src_pk_decl = """
class Person:
    name: str
    code: int
    pk: 
"""
lines = src_pk_decl.rstrip("\n").split("\n")
items = complete(src_pk_decl, len(lines) - 1)
labels = [i["label"] for i in items]
check("pk: suggests field names", "name" in labels and "code" in labels, str(labels))

# ---------- 8. regression: annotation + assignment in the SAME class ----------
# (user scenario: `student: list[Person]` then typing `student = ['` in Teacher itself)
src_same_class = """
class Person:
    pk: id
    id: str
    name: str

class Alice(Person):
    id = 'P001'
    name = 'Alice'

class Teacher:
    student: list[Person]
    student = ['
"""
lines = src_same_class.rstrip("\n").split("\n")
items = complete(src_same_class, len(lines) - 1)
labels = [i["label"] for i in items]
check("same-class annotation kept, pk completion works", "'P001'" in labels, str(labels))

# ---------- 9. regression: monaco auto-closed pairs, cursor mid-line ----------
# real editor line is `students = ['']` with the cursor between the quotes
src_autoclose = src_ok + """
class Math(Teacher):
    subject = 'math'
    students = ['']
"""
lines = src_autoclose.rstrip("\n").split("\n")
cursor_col = len("    students = ['")  # inside the quotes
items = complete(src_autoclose, len(lines) - 1, cursor_col)
labels = [i["label"] for i in items]
check("auto-closed quote ignored (cursor-aware)", "'P001'" in labels and "'P002'" in labels, str(labels))

# ---------- 10. uppercase PK declaration ----------
src_upper = """
class Person:
    PK: id
    id: str
"""
r10 = parse_source(src_upper)
check("uppercase PK parsed", r10.classes["Person"].pk_field == "id")
check("uppercase PK not a field", "PK" not in r10.classes["Person"].fields)

# ---------- 11. regression: inline-annotated assignment `a:A=` ----------
# (user scenario: annotation and assignment on the SAME line, compact spacing)
src_inline = """
class A:
    pk:id
    id:str
class AA(A):
    id='aaa'
class B:
    a:A=
"""
lines = src_inline.rstrip("\n").split("\n")
items = complete(src_inline, len(lines) - 1)
labels = [i["label"] for i in items]
check("inline `a:A=` pk completion", "'aaa'" in labels, str(labels))

# with spaces and a partial value: `a: A = 'a`
src_inline2 = src_inline.rstrip("\n").rsplit("\n", 1)[0] + "\n    a: A = 'a\n"
lines = src_inline2.rstrip("\n").split("\n")
items = complete(src_inline2, len(lines) - 1)
check("inline `a: A = 'a` filtered completion",
      [i["label"] for i in items] == ["'aaa'"] and items[0]["insertText"] == "aaa'",
      str(items))

# ---------- 7. real example file ----------
with open(os.path.join(os.path.dirname(__file__), "examples", "class_model", "entities.ent"), encoding="utf-8") as f:
    r7 = parse_source(f.read())
d7 = validate(r7)
check("example file validates clean", d7 == [], str([d.message for d in d7]))

print()
failed = [n for n, c in OK if not c]
print(f"{len(OK) - len(failed)}/{len(OK)} passed" + (f", FAILED: {failed}" if failed else ""))
sys.exit(1 if failed else 0)
