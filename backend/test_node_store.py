"""Ad-hoc tests for the node/edge graph store: RPC surface, entity registry,
audit link/unlink, table cell editing and CSV import/export."""
import json
import sys, os
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from node_store import NodeStore, EntityError, set_class_field, _format_value

OK = []
def check(name, cond, extra=""):
    OK.append((name, cond))
    print(f"{'PASS' if cond else 'FAIL'}: {name} {extra}")

PERSON = (
    "class Person:\n"
    "    pk: id\n"
    "    id: str\n"
    "    name: str\n"
    "    age: int\n"
    "    email: str\n"
)
ALICE = (
    "class Alice(Person):\n"
    "    id = 'P001'\n"
    "    name = 'Alice'\n"
    "    age = 30\n"
    "    email = 'alice@example.com'\n"
)
BOB = (
    "class Bob(Person):\n"
    "    id = 'P002'\n"
    "    name = 'Bob'\n"
    "    age = 25\n"
    "    email = 'bob@example.com'\n"
)
EMPLOYEE = (
    "class Employee(Person):\n"
    "    employee_id: str\n"
    "    department: str\n"
)


async def make_store() -> NodeStore:
    store = NodeStore()
    store.initialize(root_id="root", persist_path=None)
    store._ensure_node_shell("root")
    await store.create_node("root", {"id": "n_person", "extra": {"entity": PERSON}})
    await store.create_node("n_person", {"id": "n_alice", "extra": {"entity": ALICE}})
    await store.create_node("n_person", {"id": "n_bob", "extra": {"entity": BOB}})
    return store


# ---------- 1. RPC surface ----------
async def test_rpc():
    store = await make_store()
    node = await store.get_node("n_person")
    check("getNode returns id", node["id"] == "n_person")
    check("getNode returns entity", node["extra"]["entity"] == PERSON)

    pairs = await store.next("n_person")
    check("next returns 2 children", len(pairs) == 2)
    check("next preserves order", [n["id"] for n, _ in pairs] == ["n_alice", "n_bob"])
    check("next pairs node with edge", pairs[0][1]["to"] == "n_alice" and pairs[0][1]["from"] == "n_person")

    entity = await store.build_entity(ALICE)
    check("buildEntity parses class", entity["classes"][0]["name"] == "Alice")
    check("buildEntity keeps bases", entity["classes"][0]["bases"] == ["Person"])
    person_entity = await store.build_entity(PERSON)
    check("buildEntity keeps pk", person_entity["classes"][0]["pk"] == "id")

    dumped = await store.dump_entity(entity)
    check("dumpEntity returns raw", dumped == ALICE)
    rebuilt = await store.dump_entity({"classes": [
        {"name": "X", "bases": ["Person"], "pk": None,
         "fields": [{"name": "a", "type": "int", "hasValue": False, "value": ""},
                    {"name": "b", "type": "", "hasValue": True, "value": "1"}]},
    ]})
    check("dumpEntity rebuilds from classes", "class X(Person):" in rebuilt and "a: int" in rebuilt and "b = 1" in rebuilt)

    created = await store.create_node("root", {"extra": {"entity": None}})
    check("createNode auto-links", any(e["to"] == created["id"] for e in store._edges.values()))
    await store.update_node(created["id"], {"extra": {"entity": EMPLOYEE}})
    check("updateNode sets entity", (await store.get_node(created["id"]))["extra"]["entity"] == EMPLOYEE)
    check("createNode registers entity", store._registry.get("Employee") == created["id"])

    edge = await store.link("n_bob", created["id"])
    await store.unlink(edge["id"])
    check("unlink removes edge", edge["id"] not in store._edges)

    try:
        await store.get_node("missing")
        check("getNode raises KeyError", False)
    except KeyError:
        check("getNode raises KeyError", True)


# ---------- 2. registry ----------
async def test_registry():
    store = await make_store()
    info = await store.rebuild_index()
    check("registry collects Person", info["registry"].get("Person") == "n_person")
    check("registry collects Alice", info["registry"].get("Alice") == "n_alice")
    check("registry collects Bob", info["registry"].get("Bob") == "n_bob")
    tree = store.get_tree()
    check("tree root is root", tree["id"] == "root")
    check("tree has person child", any(c["id"] == "n_person" for c in tree["children"]))
    person = next(c for c in tree["children"] if c["id"] == "n_person")
    check("tree shows entity name", person["entityName"] == "Person")
    check("tree nested children", {c["id"] for c in person["children"]} == {"n_alice", "n_bob"})


# ---------- 3. table model ----------
async def test_table():
    store = await make_store()
    table = await store.get_table("n_person")
    cols = [c["name"] for c in table["columns"]]
    check("table entity name", table["entityName"] == "Person")
    check("columns inherited order", cols == ["id", "name", "age", "email"], str(cols))
    check("pk column flagged", next(c for c in table["columns"] if c["name"] == "id")["isPk"])
    check("two rows", len(table["rows"]) == 2)
    alice = table["rows"][0]
    check("row className", alice["className"] == "Alice")
    check("cell display unquoted", alice["cells"]["name"]["value"] == "Alice")
    check("cell overridden", alice["cells"]["name"]["overridden"] is True)
    check("int cell raw", alice["cells"]["age"]["value"] == "30")
    bob = table["rows"][1]
    check("pk value", bob["pkValue"] == "P002")


# ---------- 4. cell editing ----------
async def test_cells():
    store = await make_store()
    result = await store.update_cell("n_person", "n_bob", "name", "Bobby")
    check("update_cell rewrites entity", "name = 'Bobby'" in result["entity"])
    table = await store.get_table("n_person")
    check("update_cell visible in table", table["rows"][1]["cells"]["name"]["value"] == "Bobby")

    result = await store.update_cell("n_person", "n_bob", "age", "26")
    check("update_cell int stays bare", "age = 26" in result["entity"])

    result = await store.update_cell("n_person", "n_bob", "age", "")
    check("empty value removes assignment", "age" not in result["entity"], result["entity"])

    # annotation-only field upgraded in place
    src = "class Carol(Person):\n    id = 'P003'\n    age: int\n"
    await store.create_node("n_person", {"id": "n_carol", "extra": {"entity": src}})
    result = await store.update_cell("n_person", "n_carol", "age", "40")
    check("annotated field upgraded", "age: int = 40" in result["entity"], result["entity"])
    result = await store.update_cell("n_person", "n_carol", "age", "")
    check("annotated field reverts", "age: int\n" in result["entity"] and "age: int =" not in result["entity"], result["entity"])

    # first field on a `pass` body
    await store.create_node("n_person", {"id": "n_dave", "extra": {"entity": "class Dave(Person):\n    pass\n"}})
    result = await store.update_cell("n_person", "n_dave", "id", "P004")
    check("pass body replaced", "pass" not in result["entity"] and "id = 'P004'" in result["entity"], result["entity"])

    try:
        await store.update_cell("n_person", "n_bob", "nope", "x")
        check("unknown column rejected", False)
    except EntityError:
        check("unknown column rejected", True)


# ---------- 5. create row ----------
async def test_create_row():
    store = await make_store()
    created = await store.create_row("n_person")
    check("row class derives from base", f"class Person1(Person):" in created["entity"], created["entity"])
    check("row auto-linked under table node", any(
        e["from"] == "n_person" and e["to"] == created["nodeId"] for e in store._edges.values()))
    check("row registered", store._registry.get("Person1") == created["nodeId"])
    table = await store.get_table("n_person")
    check("row appended", len(table["rows"]) == 3 and table["rows"][2]["className"] == "Person1")
    created2 = await store.create_row("n_person", initial={"id": "P100", "name": "Eve", "age": "44"})
    check("row template fills initial values", "id = 'P100'" in created2["entity"] and "age = 44" in created2["entity"])
    check("row names unique", created2["className"] == "Person2")


# ---------- 6. audit ----------
async def test_audit():
    store = await make_store()
    # Employee node wrongly attached under alice; audit must re-link to Person.
    node = await store.create_node("n_alice", {"id": "n_emp", "extra": {"entity": EMPLOYEE}})
    report = await store.audit_node("n_emp")
    check("audit resolved base", report["ok"] and report["className"] == "Employee")
    actions = {a["action"] for a in report["actions"]}
    check("audit unlinked wrong parent", "unlink" in actions, str(report["actions"]))
    check("audit linked correct parent", "link" in actions)
    children = [n["id"] for n, _ in await store.next("n_person")]
    check("employee now under Person", "n_emp" in children, str(children))
    children_alice = [n["id"] for n, _ in await store.next("n_alice")]
    check("employee detached from alice", "n_emp" not in children_alice)

    # audit is idempotent (keep instead of relink)
    report2 = await store.audit_node("n_emp")
    check("audit idempotent", all(a["action"] == "keep" for a in report2["actions"]), str(report2["actions"]))

    # no entity -> graceful report
    empty = await store.create_node("root", {"extra": {"entity": None}})
    report3 = await store.audit_node(empty["id"])
    check("audit reports missing entity", not report3["ok"])


# ---------- 7. CSV export / import ----------
async def test_csv():
    store = await make_store()
    csv_text = await store.export_csv("n_person")
    lines = csv_text.strip().splitlines()
    check("csv header", lines[0] == "id,name,age,email", lines[0])
    check("csv row quoted output", "P001" in lines[1] and "Alice" in lines[1])

    changed = (
        "id,name,age,email\r\n"
        "P001,Alicia,31,alice@example.com\r\n"
        "P002,Bob,25,bob@example.com\r\n"
        "P009,Zed,50,zed@example.com\r\n"
    )
    report = await store.import_csv("n_person", changed)
    check("import updates existing", len(report["updated"]) == 1
          and report["updated"][0]["key"] == "P001"
          and report["updated"][0]["changes"]["name"] == {"old": "Alice", "new": "Alicia"}, str(report))
    check("import unchanged counted", report["unchanged"] == 1)
    check("import added new row", len(report["added"]) == 1 and report["added"][0]["key"] == "P009")
    check("import no missing", report["missing"] == [])
    table = await store.get_table("n_person")
    check("import applied update", table["rows"][0]["cells"]["name"]["value"] == "Alicia")
    check("import created row node", store._registry.get("Person1") is not None)
    person1 = next(r for r in table["rows"] if r["className"] == "Person1")
    check("imported row cells", person1["cells"]["id"]["value"] == "P009"
          and person1["cells"]["name"]["value"] == "Zed" and person1["cells"]["age"]["value"] == "50")

    # exporting again round-trips the new state
    again = await store.export_csv("n_person")
    check("csv round trip", "Zed" in again and "Alicia" in again)

    # a file missing some rows reports them
    partial = "id,name,age,email\r\nP001,Alicia,31,alice@example.com\r\n"
    report2 = await store.import_csv("n_person", partial)
    check("import reports missing keys", set(report2["missing"]) == {"P002", "P009"}, str(report2["missing"]))

    # header mismatch
    try:
        await store.import_csv("n_person", "a,b\r\n1,2\r\n")
        check("import rejects bad header", False)
    except EntityError:
        check("import rejects bad header", True)


# ---------- 8. persistence ----------
async def test_persist():
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "graph.json"
        store = await make_store()
        store.persist_path = path
        await store.update_cell("n_person", "n_bob", "name", "Bobby")
        await store.persist()
        check("persist writes file", path.exists())
        data = json.loads(path.read_text(encoding="utf-8"))
        check("persist stores nodes+edges", "n_bob" in data["nodes"] and len(data["edges"]) >= 3)

        store2 = NodeStore()
        store2.initialize(root_id="root", persist_path=path)
        await store2.load_or_seed()
        table = await store2.get_table("n_person")
        check("reload restores graph", [r["className"] for r in table["rows"]] == ["Alice", "Bob"])
        check("reload restores edits", table["rows"][1]["cells"]["name"]["value"] == "Bobby")
        check("reload preserves order", [n["id"] for n, _ in await store2.next("n_person")] == ["n_alice", "n_bob"])


# ---------- 9. value formatting helpers ----------
def test_format_value():
    check("str quoted", _format_value("hello", "str") == "'hello'")
    check("str keeps existing quotes", _format_value("'hi'", "str") == "'hi'")
    check("int bare", _format_value("42", "int") == "42")
    check("float bare", _format_value("4.5", "float") == "4.5")
    check("bool normalized", _format_value("true", "bool") == "True")
    check("union member quoted", _format_value("m", "union['f','m']") == "'m'")
    check("list literal kept", _format_value("['a']", "list[str]") == "['a']")


async def _run_all():
    test_format_value()
    await test_rpc()
    await test_registry()
    await test_table()
    await test_cells()
    await test_create_row()
    await test_audit()
    await test_csv()
    await test_persist()


if __name__ == "__main__":
    import asyncio
    asyncio.run(_run_all())
    failed = [n for n, c in OK if not c]
    print(f"\n{len(OK) - len(failed)}/{len(OK)} passed")
    if failed:
        print("FAILED:", failed)
        sys.exit(1)
