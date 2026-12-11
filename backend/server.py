"""
Entity Language Server - LSP server over WebSocket using raw JSON-RPC.

Provides:
- Real-time diagnostics (validation errors/warnings)
- Auto-completion for class names, field names, and built-in types
- Custom request: entity/completeFields (Ctrl+I support)
"""

import asyncio
import json
import logging
import re
import sys
import os
from pathlib import Path
from urllib.parse import unquote

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import websockets

from parser import (
    parse_source, build_dag, get_missing_fields,
    get_inherited_fields, is_leaf_class,
    get_all_ancestors, get_pk_field,
    ClassDef, FieldDef, ParseResult
)
from validator import validate, validate_all
from node_store import store as node_store

logging.basicConfig(level=logging.INFO, stream=sys.stderr,
                    format='%(asctime)s [%(levelname)s] %(message)s')
logger = logging.getLogger("entity-lsp")

# ============ State ============

WORKSPACE_DIR = Path(os.environ.get("ENTITY_WORKSPACE", "./workspace")).resolve()

# Initialize node store (sync parts)
node_store.initialize(
    root_id=os.environ.get("ENTITY_ROOT_NODE", "root"),
    persist_path=WORKSPACE_DIR / "graph.json"
)

documents: dict[str, str] = {}
parse_results: dict[str, ParseResult] = {}
# URIs loaded from disk as background documents (not opened by the client)
disk_documents: set[str] = set()

BUILTIN_TYPES = [
    "union", "Union", "null", "Optional", "optional",
    "str", "int", "float", "bool", "bytes", "list", "dict", "tuple",
    "set", "frozenset", "type", "object", "None", "Any",
]

BUILTIN_KEYWORDS = [
    "class", "def", "return", "if", "else", "elif", "for", "while",
    "import", "from", "as", "pass", "break", "continue", "True", "False", "None",
]


# ============ Multi-file Support ============

def _canonical_uri(uri: str) -> str:
    """Canonicalize a file URI to Monaco's form (lowercase drive, %3A-encoded colon)."""
    if not uri.startswith("file:///"):
        return uri
    path = unquote(uri[len("file:///"):])
    if len(path) >= 2 and path[1] == ":":
        path = path[0].lower() + path[1:]
    return "file:///" + path.replace(":", "%3A")


def _uri_to_path(uri: str) -> str:
    """Convert a file URI to a plain filesystem path."""
    if uri.startswith("file:///"):
        return unquote(uri[len("file:///"):])
    return uri


def _path_to_uri(path: Path) -> str:
    """Convert an absolute path to a canonical file URI (matches Monaco)."""
    p = str(path).replace(os.sep, "/").lstrip("/")
    if len(p) >= 2 and p[1] == ":":
        p = p[0].lower() + p[1:]
    return "file:///" + p.replace(":", "%3A")


def load_workspace_documents():
    """Load all .ent files in the workspace as background documents.

    All workspace files participate in cross-file validation and completion
    even when not opened in an editor (one shared namespace, no imports).
    """
    if not WORKSPACE_DIR.exists():
        return
    count = 0
    for f in sorted(WORKSPACE_DIR.rglob("*.ent")):
        if not f.is_file():
            continue
        uri = _path_to_uri(f)
        if uri not in documents:
            try:
                documents[uri] = f.read_text(encoding="utf-8")
                disk_documents.add(uri)
                count += 1
            except OSError as e:
                logger.warning(f"Failed to read {f}: {e}")
    if count:
        logger.info(f"Loaded {count} workspace document(s) from {WORKSPACE_DIR}")


def get_all_classes():
    """Get merged classes from all documents (open buffers + workspace files)."""
    all_classes = {}
    for uri, result in parse_results.items():
        for name, cls in result.classes.items():
            if name not in all_classes:
                all_classes[name] = cls
    return all_classes


def get_global_dag():
    """Build a global DAG from all open documents."""
    all_classes = get_all_classes()
    dag = {}
    for name, cls in all_classes.items():
        dag[name] = [b for b in cls.bases if b in all_classes]
    return dag, all_classes


# ============ LSP Helpers ============

def make_response(msg_id, result):
    return json.dumps({"jsonrpc": "2.0", "id": msg_id, "result": result})


def make_error_response(msg_id, code, message):
    return json.dumps({"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}})


def make_notification(method, params):
    return json.dumps({"jsonrpc": "2.0", "method": method, "params": params})


def _uri_to_source(uri: str) -> str:
    """Convert a file URI to a source file path for tracking."""
    return _uri_to_path(uri)


def publish_all_diagnostics() -> list[str]:
    """Parse, validate across all files, and send diagnostics for every document."""
    # Re-parse all documents with source_file tracking
    for uri, source in documents.items():
        source_file = _uri_to_source(uri)
        result = parse_source(source, source_file=source_file)
        parse_results[uri] = result

    # Cross-file validation
    all_diags = validate_all(parse_results)

    msgs = []
    for uri in list(documents.keys()):
        diags = all_diags.get(uri, [])
        lsp_diagnostics = []
        for d in diags:
            lsp_diagnostics.append({
                "range": {
                    "start": {"line": max(0, d.line - 1), "character": d.col},
                    "end": {"line": max(0, d.end_line - 1), "character": max(d.end_col, d.col + 1)},
                },
                "message": d.message,
                "severity": d.severity,
                "source": d.source,
            })
        msgs.append(make_notification("textDocument/publishDiagnostics", {
            "uri": uri,
            "diagnostics": lsp_diagnostics,
        }))
    return msgs


def is_inside_class_body(source, line_0based):
    """Check if a line is inside a class body."""
    lines = source.split("\n")
    for i in range(line_0based, -1, -1):
        if i < len(lines):
            stripped = lines[i].strip()
            if stripped.startswith("class "):
                return True
            if stripped and not stripped.startswith("#") and not stripped.startswith("class "):
                if lines[i] and not lines[i][0].isspace():
                    return False
    return False


def get_class_at_cursor(source, line_0based, result):
    """Get the class name at or above the cursor line."""
    lines = source.split("\n")
    for i in range(line_0based, -1, -1):
        if i < len(lines):
            stripped = lines[i].strip()
            if stripped.startswith("class "):
                parts = stripped.split("(")[0].split(":")[0].split()
                if len(parts) >= 2:
                    return parts[1]
    return None


# ============ Request Handlers ============

def _find_ref_class(type_raw: str, classes: dict) -> str | None:
    """Find the first entity class referenced in a type string.

    e.g. 'Person' -> Person, 'list[Person]' -> Person, 'Optional[Person]' -> Person.
    """
    import re as _re
    # Value-inferred literals (e.g. "'Alice'") are not type references
    if "'" in type_raw or '"' in type_raw:
        return None
    for token in _re.findall(r"[A-Za-z_]\w*", type_raw):
        if token in classes:
            return token
    return None


def _collect_pk_values(ref_class: str, pk_name: str, classes: dict, dag: dict) -> list[tuple[str, str]]:
    """Collect (derivation_name, pk_value_repr) from all derivations of ref_class
    (including itself) that assign a value to the pk field."""
    candidates = []
    for name, cls in classes.items():
        if name != ref_class and ref_class not in get_all_ancestors(name, dag):
            continue
        fdef = cls.fields.get(pk_name)
        if fdef and fdef.has_value and fdef.value_repr:
            candidates.append((name, fdef.value_repr))
    return candidates


async def handle_initialize(msg_id, params):
    # Load all workspace files into the shared namespace on startup
    load_workspace_documents()
    # Initialize node store (async: load or seed graph data)
    await node_store.load_or_seed()
    logger.info(f"Node store initialized: root={node_store.root_id}, registry={len(node_store._registry)} entries")
    return make_response(msg_id, {
        "capabilities": {
            "textDocumentSync": 1,  # Full sync
            "completionProvider": {
                "triggerCharacters": [".", ":", "[", "(", "=", "'", '"', ","],
                "resolveProvider": False,
            },
        },
        "serverInfo": {
            "name": "entity-language-server",
            "version": "0.1.0",
        },
    })


def handle_completion(msg_id, params):
    uri = params.get("textDocument", {}).get("uri", "")
    pos = params.get("position", {})
    line_0 = pos.get("line", 0)
    char_0 = pos.get("character")
    source = documents.get(uri, "")
    # Always re-parse to get fresh results
    result = parse_source(source, source_file=_uri_to_source(uri))
    parse_results[uri] = result

    items = []
    lines = source.split("\n")
    line_text = lines[line_0] if line_0 < len(lines) else ""
    # Only consider text BEFORE the cursor: auto-closing pairs (e.g. `['']`)
    # put closing quotes/brackets after the cursor and must not affect matching
    if isinstance(char_0, int) and 0 <= char_0 <= len(line_text):
        line_text = line_text[:char_0]
    stripped = line_text.strip()

    # Get global classes for cross-file support
    global_dag, global_classes = get_global_dag()

    # --- Context: class declaration line like `class Foo(` ---
    is_class_decl = stripped.startswith("class ") and "(" in stripped
    if is_class_decl:
        # Only suggest class names as base class candidates
        for name in global_classes:
            items.append({
                "label": name,
                "kind": 7,  # Class
                "detail": "class (base candidate)",
            })
        return make_response(msg_id, {"isIncomplete": False, "items": items})

    # --- Context: class declaration without parens like `class Foo:` ---
    if stripped.startswith("class ") and not is_class_decl:
        # Don't suggest anything for `class Foo:` - user is just declaring
        return make_response(msg_id, {"isIncomplete": False, "items": []})

    # --- Context: value assignment to a union-typed field inside class body ---
    # e.g. "gender = " or "gender = 'f" -> suggest union members
    # Also matches inline-annotated assignments like "a: A = " / "a:A="
    import re as _re
    _val_match = _re.match(r'^(\w+)\s*(?::\s*(.+?))?\s*=\s*(.*)$', stripped)
    if _val_match and is_inside_class_body(source, line_0):
        _field_name = _val_match.group(1)
        _ann_text = _val_match.group(2)
        _partial_val = _val_match.group(3)
        _class_name = get_class_at_cursor(source, line_0, result)
        if _class_name and _class_name in global_classes:
            _inherited = get_inherited_fields(_class_name, global_classes, global_dag)
            _own_cls = result.classes.get(_class_name)
            _own_fields = _own_cls.fields if _own_cls else {}
            _all_fields = {**_inherited, **_own_fields}
            _fdef = _all_fields.get(_field_name)
            # Fallback: search all classes for a matching field with literal_union type
            if not _fdef or not _fdef.type_info or _fdef.type_info.kind != "literal_union":
                for _cls in global_classes.values():
                    _candidate = _cls.fields.get(_field_name)
                    if _candidate and _candidate.type_info and _candidate.type_info.kind == "literal_union":
                        _fdef = _candidate
                        break
            if _fdef and _fdef.type_info and _fdef.type_info.kind == "literal_union":
                # Determine if user already typed an opening quote
                _has_open_quote = _partial_val.startswith("'") or _partial_val.startswith('"')
                _quote_char = _partial_val[0] if _has_open_quote else "'"
                # Extract partial text after the quote for filtering
                _typed = _partial_val[1:] if _has_open_quote else _partial_val
                for member in _fdef.type_info.members:
                    # Filter by partial text
                    if _typed and not member.startswith(_typed):
                        continue
                    if _has_open_quote:
                        _label = f"{_quote_char}{member}{_quote_char}"
                        _insert = f"{member}{_quote_char}"
                    else:
                        _label = f"{_quote_char}{member}{_quote_char}"
                        _insert = f"{_quote_char}{member}{_quote_char}"
                    items.append({
                        "label": _label,
                        "kind": 12,  # Value
                        "detail": f"union member of {_field_name}",
                        "insertText": _insert,
                        "data": "union_value",
                    })
                return make_response(msg_id, {"isIncomplete": False, "items": items})

            # --- pk-based reference completion ---
            # Field type references a class with a pk (e.g. `advisor: Person`,
            # `students: list[Person]`): suggest pk values of all derivations.
            # Type source priority: inline annotation on this line (`a: A = `),
            # then declared field types (own value assignments shadow the
            # inherited annotation with an inferred type), then any class
            # declaring a field with this name.
            _ref_class = _find_ref_class(_ann_text, global_classes) if _ann_text else None
            if not _ref_class:
                _decl_candidates = [_fdef, _inherited.get(_field_name)]
                _decl_candidates += [_cls.fields.get(_field_name) for _cls in global_classes.values()]
                for _cand in _decl_candidates:
                    if _cand and _cand.type_info:
                        _ref_class = _find_ref_class(_cand.type_info.raw, global_classes)
                        if _ref_class:
                            break
            _pk_name = get_pk_field(_ref_class, global_classes, global_dag) if _ref_class else None
            if _pk_name:
                # For list values, only complete the segment after the last '[' or ','
                _seg = _re.split(r'[\[,]', _partial_val)[-1].lstrip()
                _has_open_quote = _seg.startswith(("'", '"'))
                _quote_char = _seg[0] if _has_open_quote else None
                _typed = _seg[1:] if _has_open_quote else _seg
                for _owner, _value_repr in _collect_pk_values(_ref_class, _pk_name, global_classes, global_dag):
                    _plain = _value_repr.strip("'\"")
                    if _typed and not _plain.startswith(_typed):
                        continue
                    if _has_open_quote and _value_repr[0] in "'\"":
                        _insert = f"{_plain}{_quote_char}"
                    else:
                        _insert = _value_repr
                    items.append({
                        "label": _value_repr,
                        "kind": 12,  # Value
                        "detail": f"{_ref_class}.{_pk_name} (pk) → {_owner}",
                        "insertText": _insert,
                        "data": "pk_value",
                    })
                return make_response(msg_id, {"isIncomplete": False, "items": items})

            # Value assignment context but neither union nor pk matched:
            # return empty to avoid falling through to generic class body completion
            return make_response(msg_id, {"isIncomplete": False, "items": items})

    # --- Context: inside class body ---
    if is_inside_class_body(source, line_0):
        class_name = get_class_at_cursor(source, line_0, result)
        if class_name and class_name in global_classes:
            inherited = get_inherited_fields(class_name, global_classes, global_dag)
            existing = result.classes.get(class_name, ClassDef(name=class_name)).fields
            # `pk: ` declaration: suggest existing field names as pk candidates
            if _re.match(r'^pk\s*:', stripped, _re.IGNORECASE):
                for fname, fdef in {**inherited, **existing}.items():
                    type_str = str(fdef.type_info) if fdef.type_info else "Any"
                    items.append({
                        "label": fname,
                        "kind": 5,  # Field
                        "detail": f"pk candidate: {type_str}",
                    })
                return make_response(msg_id, {"isIncomplete": False, "items": items})
            for fname, fdef in inherited.items():
                if fname not in existing:
                    type_str = str(fdef.type_info) if fdef.type_info else "Any"
                    items.append({
                        "label": fname,
                        "kind": 5,  # Field
                        "detail": f"inherited: {type_str}",
                        "insertText": f"{fname}: {type_str}",
                    })
            # Suggest the pk declaration itself
            if "pk" not in stripped.lower():
                items.append({
                    "label": "pk",
                    "kind": 14,  # Keyword
                    "detail": "primary key declaration: pk: <field>",
                    "insertText": "pk: ",
                })
            # Also suggest types for annotations inside class body
            if ":" in stripped and "=" not in stripped.split(":")[-1]:
                for t in BUILTIN_TYPES:
                    items.append({
                        "label": t,
                        "kind": 25,
                        "detail": "built-in type",
                    })
                for name in global_classes:
                    items.append({
                        "label": name,
                        "kind": 7,
                        "detail": "entity class",
                    })
            return make_response(msg_id, {"isIncomplete": False, "items": items})

    # --- Context: type annotation (after `:`) at module level ---
    if ":" in stripped and not stripped.startswith("class ") and not stripped.startswith("#"):
        # Only if it looks like a type annotation (e.g., `name: str`)
        if stripped.startswith("#") or stripped.startswith("class "):
            return make_response(msg_id, {"isIncomplete": False, "items": []})
        for t in BUILTIN_TYPES:
            items.append({
                "label": t,
                "kind": 25,
                "detail": "built-in type",
            })
        for name in global_classes:
            items.append({
                "label": name,
                "kind": 7,
                "detail": "entity class",
            })
        return make_response(msg_id, {"isIncomplete": False, "items": items})

    # --- Default: minimal suggestions ---
    for kw in ["class", "def", "pass"]:
        items.append({"label": kw, "kind": 14})
    for name in global_classes:
        items.append({"label": name, "kind": 7, "detail": "entity class"})

    return make_response(msg_id, {"isIncomplete": False, "items": items})


def handle_complete_fields(msg_id, params):
    """Handle custom entity/completeFields request."""
    uri = params.get("textDocument", {}).get("uri", "")
    pos = params.get("position", {})
    line_0 = pos.get("line", 0)

    source = documents.get(uri, "")

    logger.info(f"completeFields: uri={uri}, line_0={line_0}")
    logger.info(f"completeFields: source preview={source[:200]!r}")

    # Always re-parse the current source to avoid stale cache issues
    result = parse_source(source, source_file=_uri_to_source(uri))
    parse_results[uri] = result

    logger.info(f"completeFields: source full={source!r}")
    logger.info(f"completeFields: parse errors={result.errors}")
    logger.info(f"completeFields: classes found={list(result.classes.keys())}")

    class_name = None
    for name, cls in result.classes.items():
        if cls.line - 1 == line_0:
            class_name = name
            break

    logger.info(f"completeFields: matched class_name={class_name}")

    if not class_name:
        return make_response(msg_id, {"fields": []})

    # Use global classes for cross-file inheritance support
    global_dag, global_classes = get_global_dag()
    logger.info(f"completeFields: global_classes={list(global_classes.keys())}")
    logger.info(f"completeFields: global_dag={global_dag}")
    missing = get_missing_fields(class_name, global_classes, global_dag)
    logger.info(f"completeFields: missing fields={[(f.name, str(f.type_info)) for f in missing]}")

    fields = []
    for fdef in missing:
        type_str = str(fdef.type_info) if fdef.type_info else "Any"
        fields.append({
            "name": fdef.name,
            "type": type_str,
            "line": fdef.line,
            "has_value": fdef.has_value,
            "value_repr": fdef.value_repr,
        })

    return make_response(msg_id, {"fields": fields})


# ============ Rename ============

def _collect_rename_positions(source, class_name, field_name, classes, dag):
    """Collect all (line_0based, col, length) for a field name in a specific class."""
    positions = []
    lines = source.split('\n')
    cls = classes.get(class_name)
    if not cls:
        return positions

    class_line_0 = cls.line - 1
    end_line_0 = cls.end_line - 1
    class_indent = len(lines[class_line_0]) - len(lines[class_line_0].lstrip()) if class_line_0 < len(lines) else 0
    body_indent = class_indent + 4
    pattern = re.compile(r'\b' + re.escape(field_name) + r'\b')

    for line_idx in range(class_line_0 + 1, min(end_line_0 + 1, len(lines))):
        line = lines[line_idx]
        stripped = line.lstrip()
        if not stripped or stripped.startswith('#'):
            continue
        indent = len(line) - len(stripped)
        if indent <= class_indent:
            break
        if indent >= body_indent:
            for m in pattern.finditer(line):
                positions.append((line_idx, m.start(), len(field_name)))

    return positions


def handle_rename(msg_id, params):
    """Handle entity/rename request."""
    uri = params.get("textDocument", {}).get("uri", "")
    symbol_type = params.get("symbolType", "")
    old_name = params.get("oldName", "")
    new_name = params.get("newName", "")
    class_name = params.get("className", "")
    rename_bases = params.get("renameBases", False)
    rename_derived = params.get("renameDerived", False)

    source = documents.get(uri, "")
    result = parse_source(source, source_file=_uri_to_source(uri))
    parse_results[uri] = result

    global_dag, global_classes = get_global_dag()

    edits = []  # list of {line, col, length}

    if symbol_type == "class":
        cls = global_classes.get(old_name)
        if not cls:
            return make_response(msg_id, {"edits": []})

        # Class declaration
        lines = source.split('\n')
        line = lines[cls.line - 1]
        col = line.index(old_name)
        edits.append({"line": cls.line - 1, "col": col, "length": len(old_name)})

        # Base class references in other classes
        for name, other_cls in global_classes.items():
            if name == old_name:
                continue
            if old_name in other_cls.bases:
                line_text = lines[other_cls.line - 1]
                for m in re.finditer(r'\b' + re.escape(old_name) + r'\b', line_text):
                    edits.append({"line": other_cls.line - 1, "col": m.start(), "length": len(old_name)})

    elif symbol_type == "field":
        # Current class
        edits.extend(_collect_rename_positions(source, class_name, old_name, global_classes, global_dag))

        # Base classes
        if rename_bases:
            ancestors = get_all_ancestors(class_name, global_dag)
            for anc_name in ancestors:
                anc_cls = global_classes.get(anc_name)
                if anc_cls and old_name in anc_cls.fields:
                    edits.extend(_collect_rename_positions(source, anc_name, old_name, global_classes, global_dag))

        # Derived classes
        if rename_derived:
            for name, cls in global_classes.items():
                if name == class_name:
                    continue
                if class_name in get_all_ancestors(name, global_dag):
                    if old_name in cls.fields:
                        edits.extend(_collect_rename_positions(source, name, old_name, global_classes, global_dag))

    logger.info(f"rename: {symbol_type} '{old_name}' -> '{new_name}', {len(edits)} edits")
    return make_response(msg_id, {"edits": edits})


def handle_rename_info(msg_id, params):
    """Return whether base/derived classes exist for rename scope selection."""
    uri = params.get("textDocument", {}).get("uri", "")
    class_name = params.get("className", "")
    symbol_type = params.get("symbolType", "")
    symbol_name = params.get("symbolName", "")

    source = documents.get(uri, "")
    result = parse_source(source, source_file=_uri_to_source(uri))
    parse_results[uri] = result
    global_dag, global_classes = get_global_dag()

    has_bases = False
    has_derived = False

    if symbol_type == "field" and class_name in global_classes:
        ancestors = get_all_ancestors(class_name, global_dag)
        has_bases = any(
            symbol_name in global_classes[a].fields
            for a in ancestors if a in global_classes
        )
        has_derived = any(
            name != class_name
            and class_name in get_all_ancestors(name, global_dag)
            and symbol_name in cls.fields
            for name, cls in global_classes.items()
        )

    return make_response(msg_id, {"hasBases": has_bases, "hasDerived": has_derived})


# ============ Graph RPC Methods ============

# Methods that belong to the graph RPC API (exposed via the same WebSocket)
GRAPH_RPC_METHODS = {
    "getNode", "next", "buildEntity", "dumpEntity",
    "createNode", "updateNode", "link", "unlink",
    "getTable", "updateCell", "createRow", "saveTable",
    "exportCsv", "importCsv", "audit", "getTree",
    "getRegistry", "setRoot",
}


async def handle_graph_rpc(method: str, msg_id, params: dict) -> str:
    """Handle graph RPC methods (getNode, next, buildEntity, etc.).

    These are the RPC methods the user specified, exposed via the same
    WebSocket JSON-RPC channel as the LSP methods.
    """
    try:
        if method == "getNode":
            result = await node_store.get_node(params["nodeId"])
        elif method == "next":
            pairs = await node_store.next(params["nodeId"])
            result = [{"node": n, "edge": e} for n, e in pairs]
        elif method == "buildEntity":
            result = await node_store.build_entity(params["entity"])
        elif method == "dumpEntity":
            result = {"source": await node_store.dump_entity(params["entity"])}
        elif method == "createNode":
            result = await node_store.create_node(
                params["prevNodeId"],
                params.get("node") or params.get("data") or {}
            )
        elif method == "updateNode":
            result = await node_store.update_node(
                params["nodeId"],
                params.get("node") or params.get("data") or {}
            )
        elif method == "link":
            await node_store.link(params["idFrom"], params["idTo"])
            result = {"ok": True}
        elif method == "unlink":
            await node_store.unlink(params["edgeId"])
            result = {"ok": True}
        # --- Extended methods (table, audit, CSV, etc.) ---
        elif method == "getTable":
            result = await node_store.get_table(params["nodeId"])
        elif method == "updateCell":
            res = await node_store.update_cell(
                params["nodeId"],
                params["rowNodeId"],
                params["column"],
                params["value"]
            )
            result = {"ok": True, **res}
        elif method == "createRow":
            result = await node_store.create_row(
                params["nodeId"],
                params.get("initial")
            )
        elif method == "saveTable":
            await node_store.get_table(params["nodeId"])  # validate
            await node_store.persist()
            result = {"ok": True}
        elif method == "exportCsv":
            result = {"csv": await node_store.export_csv(params["nodeId"])}
        elif method == "importCsv":
            result = await node_store.import_csv(
                params["nodeId"],
                params["content"]
            )
            await node_store.persist()
        elif method == "audit":
            result = await node_store.audit_node(params["nodeId"])
            await node_store.persist()
        elif method == "getTree":
            result = node_store.get_tree()
        elif method == "getRegistry":
            result = node_store.registry_snapshot()
        elif method == "setRoot":
            info = await node_store.rebuild_index(params["rootId"])
            await node_store.persist()
            result = info
        else:
            return make_error_response(msg_id, -32601, f"Method not found: {method}")

        return make_response(msg_id, result)

    except KeyError as e:
        logger.warning(f"Graph RPC {method} error: not found {e}")
        return make_error_response(msg_id, -32602, f"Not found: {e}")
    except Exception as e:
        logger.warning(f"Graph RPC {method} error: {e}")
        return make_error_response(msg_id, -32603, str(e))


# ============ Message Router ============

async def handle_jsonrpc_message(message_str: str) -> list[str]:
    """Route incoming JSON-RPC messages and return response strings.

    The caller is responsible for sending the returned messages via WebSocket.
    Returns an empty list when no response is needed (e.g. unknown notification).
    """
    try:
        msg = json.loads(message_str)
    except json.JSONDecodeError:
        return []

    method = msg.get("method", "")
    msg_id = msg.get("id")
    params = msg.get("params", {})

    # Canonicalize document URIs (Monaco form) so all handlers share dict keys
    td = params.get("textDocument")
    if isinstance(td, dict) and "uri" in td:
        td["uri"] = _canonical_uri(td["uri"])

    logger.info(f"Received: method={method}, id={msg_id}")

    # --- Requests ---
    if msg_id is not None:
        # Graph RPC methods (getNode, next, buildEntity, etc.)
        if method in GRAPH_RPC_METHODS:
            return [await handle_graph_rpc(method, msg_id, params)]

        elif method == "initialize":
            return [await handle_initialize(msg_id, params)]

        elif method == "textDocument/completion":
            return [handle_completion(msg_id, params)]

        elif method == "entity/completeFields":
            return [handle_complete_fields(msg_id, params)]

        elif method == "entity/rename":
            return [handle_rename(msg_id, params)]

        elif method == "entity/renameInfo":
            return [handle_rename_info(msg_id, params)]

        elif method == "shutdown":
            return [make_response(msg_id, None)]

        else:
            print('unknown method', method)
            return [make_response(msg_id, None)]

    # --- Notifications ---
    else:
        if method == "initialized":
            logger.info("Client initialized")
            return []

        elif method == "textDocument/didOpen":
            td = params.get("textDocument", {})
            uri = td.get("uri", "")
            documents[uri] = td.get("text", "")
            disk_documents.discard(uri)
            return publish_all_diagnostics()

        elif method == "textDocument/didChange":
            uri = params.get("textDocument", {}).get("uri", "")
            changes = params.get("contentChanges", [])
            if changes:
                documents[uri] = changes[-1].get("text", "")
            logger.info(f"didChange: uri={uri}, source_len={len(documents.get(uri, ''))}")
            return publish_all_diagnostics()

        elif method == "textDocument/didClose":
            uri = params.get("textDocument", {}).get("uri", "")
            documents.pop(uri, None)
            parse_results.pop(uri, None)
            # Restore the disk version as a background document if it exists
            disk_path = Path(str(WORKSPACE_DIR) + uri[len("file:///"):].replace("/", os.sep))
            if disk_path.is_file():
                try:
                    documents[uri] = disk_path.read_text(encoding="utf-8")
                    disk_documents.add(uri)
                except OSError:
                    pass
            msgs = publish_all_diagnostics()
            # Also clear diagnostics for the closed file
            msgs.append(make_notification("textDocument/publishDiagnostics", {
                "uri": uri,
                "diagnostics": [],
            }))
            return msgs

        elif method == "exit":
            logger.info("Exit notification received")
            return []
        else:
            print('unknown method', method)
            return []



# ============ WebSocket Server ============

async def handler(websocket):
    """Handle a single WebSocket connection."""
    logger.info(f"Client connected: {websocket.remote_address}")
    try:
        async for message in websocket:
            responses = await handle_jsonrpc_message(message)
            for resp in responses:
                await websocket.send(resp)
    except websockets.exceptions.ConnectionClosed:
        logger.info("Client disconnected")
    except Exception as e:
        logger.error(f"Error: {e}", exc_info=True)


async def main():
    host = "127.0.0.1"
    port = 3000
    logger.info(f"Starting Entity Language Server on ws://{host}:{port}")
    async with websockets.serve(handler, host, port):
        await asyncio.Future()  # Run forever


if __name__ == "__main__":
    asyncio.run(main())
