"""Tests for the extensible SQL engine (sql_engine.py).

Covers:
- full-grammar parsing via sqlglot + statement handler dispatch/injection
- unlimited dotted paths in FROM (source registry) and columns (pk deref)
- scalar/aggregate function injection
- self-evaluated predicates + operator overriding (operator overloading)
- group by / having / order by / limit / distinct / in / between / like / case
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from sqlglot import exp
from sql_engine import (
    SQLEngine, SQLQueryError, UnsupportedStatementError,
    ClassDerivationSource, TableSource, create_engine,
)

OK = []
def check(name, cond, extra=""):
    OK.append((name, cond))
    print(f"{'PASS' if cond else 'FAIL'}: {name} {extra}")


SRC = """
class Person:
    pk: id
    id: str
    name: str
    age: int
    email: str

class Employee(Person):
    employee_id: str
    department: str
    salary: float

class Alice(Person):
    id = 'P001'
    name = 'Alice'
    age = 30
    email = 'alice@example.com'

class Bob(Person):
    id = 'P002'
    name = 'Bob'
    age = 25
    email = 'bob@example.com'

class Charlie(Employee):
    id = 'P003'
    name = 'Charlie'
    age = 35
    email = 'charlie@example.com'
    employee_id = 'E001'
    department = 'Engineering'
    salary = 80000.0

class Diana(Employee):
    id = 'P004'
    name = 'Diana'
    age = 28
    email = 'diana@example.com'
    employee_id = 'E002'
    department = 'Engineering'
    salary = 65000.0

class Teacher:
    pk: tid
    tid: str
    subject: str
    advisor: Person

class MrSmith(Teacher):
    tid = 'T001'
    subject = 'Math'
    advisor = 'P001'
"""

engine = create_engine(source_text=SRC)

# ---------- 1. basic select / where (self-evaluated predicates) ----------
rows = engine.execute("select * from Person where age > 25")
check("where age > 25", sorted(r['entity'] for r in rows) == ['Alice', 'Charlie', 'Diana'])

rows = engine.execute("select name from Person where name like 'A%'")
check("like predicate", [r['name'] for r in rows] == ['Alice'])

rows = engine.execute("select name from Person where age between 25 and 30 and email is not null order by name")
check("between + is not null", [r['name'] for r in rows] == ['Alice', 'Bob', 'Diana'])

rows = engine.execute("select name from Person where name in ('Bob', 'Diana') order by name")
check("in list", [r['name'] for r in rows] == ['Bob', 'Diana'])

# constant folding by sqlglot's optimizer: 10 + 15 folds to 25
rows = engine.execute("select name from Person where age > 10 + 15 order by age")
check("constant-folded arithmetic in where", [r['name'] for r in rows] == ['Diana', 'Alice', 'Charlie'])

# ---------- 2. projections, functions, aliases ----------
rows = engine.execute("select upper(name) as n, salary * 2 as double_pay from Employee where salary > 70000")
check("scalar fn + arithmetic + alias", rows == [{'n': 'CHARLIE', 'double_pay': 160000.0}])

rows = engine.execute("select concat(name, '-', department) as tag from Employee where entity = 'Diana'")
check("variadic concat", rows == [{'tag': 'Diana-Engineering'}])

# ---------- 3. aggregates / group by / having / distinct ----------
rows = engine.execute("select count(*) as c, avg(age) as a from Person where age >= 25")
check("aggregate no group", rows == [{'c': 4, 'a': 29.5}])

rows = engine.execute(
    "select department, count(*) as c, max(salary) as mx from Employee "
    "where salary is not null group by department having count(*) >= 2")
check("group by + having", rows == [{'department': 'Engineering', 'c': 2, 'mx': 80000.0}])

rows = engine.execute("select distinct department from Employee where department is not null")
check("distinct", rows == [{'department': 'Engineering'}])

# ---------- 4. order by / limit / offset ----------
rows = engine.execute("select name from Person where age is not null order by age desc limit 2 offset 1")
check("order desc + limit/offset", [r['name'] for r in rows] == ['Alice', 'Diana'])

# ---------- 5. unlimited dotted column paths (pk dereference) ----------
rows = engine.execute("select subject from Teacher where advisor.name = 'Alice'")
check("1-hop deref in where", [r['subject'] for r in rows] == ['Math'])

rows = engine.execute("select advisor.email as e from Teacher where tid = 'T001'")
check("deref in select", rows == [{'e': 'alice@example.com'}])

# table-qualified dotted path: Teacher.advisor.name
rows = engine.execute("select tid from Teacher where Teacher.advisor.name = 'Alice'")
check("qualified deref path", [r['tid'] for r in rows] == ['T001'])

# ---------- 6. FROM source registry (unlimited dotted prefixes) ----------
class MemorySource(TableSource):
    """A second kind of FROM source, registered under a dotted prefix."""
    def __init__(self, tables):
        self.tables = tables
    def rows(self, path):
        return [dict(r) for r in self.tables['.'.join(path)]]

engine.sources.register(("mem", "db"), MemorySource({
    'logs.access': [{'user': 'alice', 'hits': 3}, {'user': 'bob', 'hits': 7}],
}))
rows = engine.execute("select user from mem.db.logs.access where hits > 5")
check("multi-dot FROM via registered source", rows == [{'user': 'bob'}])

# ---------- 7. function injection (scalar + aggregate) ----------
engine.functions.register_scalar("rev", lambda s: s[::-1] if isinstance(s, str) else s)
rows = engine.execute("select rev(name) as r from Person where name = 'Bob'")
check("injected scalar fn", rows == [{'r': 'boB'}])

def median(values):
    vs = sorted(v for v in values if v is not None)
    n = len(vs)
    return None if n == 0 else (vs[n // 2] if n % 2 else (vs[n // 2 - 1] + vs[n // 2]) / 2)

engine.functions.register_aggregate("median", median)
rows = engine.execute("select median(age) as m from Person where age is not null")
check("injected aggregate fn", rows == [{'m': 29.0}])

# unknown function -> clear error, not a parse failure
try:
    engine.execute("select nosuchfn(name) from Person")
    check("unknown fn raises", False)
except SQLQueryError as e:
    check("unknown fn raises", "register" in str(e).lower())

# ---------- 8. operator overriding (运算符重载) ----------
eng2 = create_engine(source_text=SRC)
# Redefine '=' as case-insensitive string equality
eng2.operators.override(
    exp.EQ,
    lambda a, b: (str(a).lower() == str(b).lower()) if isinstance(a, str) and isinstance(b, str)
    else (a is not None and b is not None and a == b))
rows = eng2.execute("select name from Person where name = 'ALICE'")
check("overridden = (case-insensitive)", [r['name'] for r in rows] == ['Alice'])

# Python-level operator overloading flows through the default table
class CaseInsensitive(str):
    def __eq__(self, other): return self.lower() == str(other).lower()
    def __hash__(self): return hash(self.lower())

class RowsWithOverload(TableSource):
    def rows(self, path):
        return [{'code': CaseInsensitive('AbC')}]

eng2.sources.register("odd", RowsWithOverload())
rows = eng2.execute("select code from odd.t where code = 'abc'")
check("value-type __eq__ overload honored", len(rows) == 1)

# ---------- 9. full grammar + statement handler injection ----------
try:
    engine.execute("update Person set age = 1 where name = 'Bob'")
    check("unhandled stmt raises UnsupportedStatementError", False)
except UnsupportedStatementError:
    check("unhandled stmt raises UnsupportedStatementError", True)

seen = {}
engine.register_statement_handler(exp.Update, lambda stmt: [{'handled': stmt.this.name}])
rows = engine.execute("update Person set age = 1 where name = 'Bob'")
check("injected statement handler", rows == [{'handled': 'Person'}])

# syntax error is still reported cleanly
try:
    engine.execute("selectt * frm x")
    check("syntax error raises", False)
except SQLQueryError:
    check("syntax error raises", True)

# ---------- 10. subquery + case ----------
rows = engine.execute(
    "select name from Person where id in (select advisor from Teacher) ")
check("in (subquery)", [r['name'] for r in rows] == ['Alice'])

rows = engine.execute(
    "select name, case when age >= 30 then 'senior' else 'junior' end as level "
    "from Person where age is not null order by name")
check("case when", [(r['name'], r['level']) for r in rows] == [
    ('Alice', 'senior'), ('Bob', 'junior'), ('Charlie', 'senior'), ('Diana', 'junior')])

# ---------- summary ----------
failed = [n for n, c in OK if not c]
print(f"\n{len(OK) - len(failed)}/{len(OK)} passed")
if failed:
    print("FAILED:", failed)
    sys.exit(1)
