"""
Node/Edge graph store backing the EntityLite table editor.

Implements the RPC surface required by the table editor workbench:

    getNode(nodeId)                -> Node
    next(nodeId)                   -> [(Node, Edge), ...]
    buildEntity(entity: str)       -> Entity  (raises on invalid input)
    dumpEntity(entity: Entity)     -> str     (raises on invalid input)
    createNode(prevNodeId, data)   -> Node    (links prev -> new automatically)
    updateNode(nodeId, data)       -> Node
    link(idFrom, idTo)             -> Edge
    unlink(edgeId)                 -> None

On top of the raw graph it provides:

* entity registry - built at startup from a rootId by walking every successor
  that carries an entity, mapping "class name -> node id" so the audit step
  can locate the node that defines a base class;
* table semantics - the current node's entity defines the columns (its own
  plus inherited fields), each child node holding a derived entity becomes a
  row, and editing a cell rewrites that child's entity source;
* audit - after editing a node's entity, its base classes are resolved to
  nodes through the registry and link/unlink is used to attach the node under
  the correct parent(s);
* CSV import/export - export the table as CSV, and compare an uploaded CSV
  against the current rows (update changed cells, add new rows, and report
  rows that are missing from the file).

The graph is persisted to a JSON file (workspace/graph.json by default).
"""

from __future__ import annotations

import csv
import io
import json
import re
import uuid
from pathlib import Path
from typing import Any, Optional

from parser import (
    FieldDef,
    build_dag,
    get_inherited_fields,
    get_pk_field,
    parse_source,
)


class EntityError(ValueError):
    """Raised for invalid entity sources or table operations (HTTP 400)."""


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def _first_class_name(entity: str) -> Optional[str]:
    """Return the name of the first class defined in an entity source."""
    if not entity or not entity.strip():
        return None
    result = parse_source(entity)
    if not result.classes:
        return None
    return next(iter(result.classes))


def build_entity_model(source: str) -> dict:
    """Parse an entity source string into the JSON-able Entity structure."""
    result = parse_source(source)
    classes = []
    for cls in result.classes.values():
        classes.append({
            "name": cls.name,
            "bases": list(cls.bases),
            "pk": cls.pk_field,
            "fields": [
                {
                    "name": f.name,
                    "type": f.type_info.raw if f.type_info else "",
                    "hasValue": f.has_value,
                    "value": f.value_repr,
                }
                for f in cls.fields.values()
            ],
        })
    return {"raw": source, "classes": classes, "errors": result.errors}


def _display_value(value_repr: str) -> str:
    """Render a stored value repr as plain cell text ('P001' -> P001)."""
    v = (value_repr or "").strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
        return v[1:-1]
    return v


def _looks_like_expr(text: str) -> bool:
    """Heuristic: does the cell text already look like a literal expression?"""
    if not text:
        return False
    if text[0] in "'\"([{":
        return True
    if text[0].isdigit():
        return True
    if text in ("True", "False", "None"):
        return True
    return False


def _format_value(text: str, type_raw: str) -> str:
    """Convert user cell input into the value repr written to the entity.

    The column's declared type decides quoting: str-like columns (and
    reference/union columns) get quoted values, numeric columns are kept
    bare. Values that already look like expressions are kept as-is.
    """
    text = text.strip()
    t = (type_raw or "").strip()
    tl = t.lower()
    if tl == "int":
        try:
            return str(int(text))
        except ValueError:
            return text
    if tl == "float":
        try:
            return str(float(text))
        except ValueError:
            return text
    if tl == "bool":
        if text.lower() in ("true", "1"):
            return "True"
        if text.lower() in ("false", "0"):
            return "False"
        return text
    # str, references (Person), lists, unions, optionals: quote plain words
    if _looks_like_expr(text):
        return text
    return repr(text)


def _line_indent(text: str) -> str:
    stripped = text.lstrip(" \t")
    return text[: len(text) - len(stripped)] if stripped else text


def _line_is_annotated_assign(text: str, field_name: str) -> bool:
    """Does the line look like `field: type = value` (annotation with value)?"""
    return re.match(rf"^\s*{re.escape(field_name)}\s*:", text) is not None


def set_class_field(
    source: str,
    field_name: str,
    value_repr: Optional[str],
    class_name: Optional[str] = None,
) -> str:
    """Set or remove a field assignment inside a class body of the source.

    The edit operates on the raw text using line positions reported by the
    parser, so unrelated formatting and comments are preserved.

    * value_repr is None  -> remove the assignment (field falls back to its
      inherited definition); an annotated assignment reverts to the bare
      annotation instead of deleting the type information.
    * annotation-only line exists -> upgraded in place to `name: type = value`.
    * otherwise the assignment line is replaced, or appended at the end of
      the class body (a bare `pass` placeholder is replaced on first use).
    """
    result = parse_source(source)
    if not result.classes:
        raise EntityError("entity source contains no class definition")
    if class_name and class_name in result.classes:
        cls = result.classes[class_name]
    else:
        cls = next(iter(result.classes.values()))
    lines = source.split("\n")

    assign_line: Optional[int] = None  # 1-based line of `field = value`
    annot_line: Optional[int] = None   # 1-based line of `field: type`
    annot_type = ""
    for f in cls.fields.values():
        if f.name != field_name:
            continue
        if f.has_value:
            assign_line = f.line
        else:
            annot_line = f.line
        if f.type_info:
            annot_type = f.type_info.raw

    if value_repr is None:
        if assign_line is None:
            return source
        text = lines[assign_line - 1]
        if annot_type and _line_is_annotated_assign(text, field_name):
            lines[assign_line - 1] = f"{_line_indent(text)}{field_name}: {annot_type}"
        else:
            del lines[assign_line - 1]
        return "\n".join(lines)

    if assign_line is not None:
        text = lines[assign_line - 1]
        lines[assign_line - 1] = f"{_line_indent(text)}{field_name} = {value_repr}"
        return "\n".join(lines)
    if annot_line is not None:
        text = lines[annot_line - 1]
        indent = _line_indent(text)
        if annot_type:
            lines[annot_line - 1] = f"{indent}{field_name}: {annot_type} = {value_repr}"
        else:
            lines[annot_line - 1] = f"{indent}{field_name} = {value_repr}"
        return "\n".join(lines)

    # Insert a brand-new assignment at the end of the class body.
    indent = " " * (cls.body_start_col or 4)
    new_text = f"{indent}{field_name} = {value_repr}"
    body_lines = {f.line for f in cls.fields.values()}
    if cls.pk_line:
        body_lines.add(cls.pk_line)
    if not body_lines:
        # Empty body: replace a bare `pass` if present, otherwise append.
        for i in range(cls.body_start_line, cls.end_line + 1):
            if 1 <= i <= len(lines) and lines[i - 1].strip() == "pass":
                lines[i - 1] = new_text
                return "\n".join(lines)
        insert_at = min(cls.end_line, len(lines))
        lines.insert(insert_at, new_text)
        return "\n".join(lines)
    lines.insert(max(body_lines), new_text)
    return "\n".join(lines)


class NodeStore:
    """In-memory node/edge graph with entity indexing, table semantics and
    JSON persistence. All public methods mirror the RPC surface and are
    async so they can be awaited directly from the API layer."""

    def __init__(self) -> None:
        self._nodes: dict[str, dict] = {}                 # id -> Node
        self._edges: dict[str, dict] = {}                 # id -> Edge
        self._order: dict[str, list[str]] = {}            # parent -> ordered child ids
        self._child_edge: dict[str, dict[str, str]] = {}  # parent -> {child: edge id}
        self._incoming: dict[str, list[str]] = {}         # node -> incoming edge ids
        self._registry: dict[str, str] = {}               # class name -> node id
        self._node_names: dict[str, Optional[str]] = {}   # node id -> class name
        self._registry_conflicts: dict[str, list[str]] = {}
        self.root_id: str = "root"
        self.persist_path: Optional[Path] = None

    # ------------------------------------------------------------------
    # RPC surface
    # ------------------------------------------------------------------
    async def get_node(self, node_id: str) -> dict:
        node = self._nodes.get(node_id)
        if node is None:
            raise KeyError(node_id)
        return {"id": node["id"], "extra": dict(node["extra"])}

    async def next(self, node_id: str) -> list[tuple[dict, dict]]:
        if node_id not in self._nodes:
            raise KeyError(node_id)
        pairs: list[tuple[dict, dict]] = []
        for child_id in self._order.get(node_id, []):
            child = self._nodes.get(child_id)
            edge_id = self._child_edge.get(node_id, {}).get(child_id)
            if child is None or edge_id is None or edge_id not in self._edges:
                continue
            pairs.append((
                {"id": child["id"], "extra": dict(child["extra"])},
                dict(self._edges[edge_id]),
            ))
        return pairs

    async def build_entity(self, entity: str) -> dict:
        if not entity or not entity.strip():
            raise EntityError("entity source is empty")
        return build_entity_model(entity)

    async def dump_entity(self, entity: dict) -> str:
        if not isinstance(entity, dict):
            raise EntityError("entity must be an object")
        raw = entity.get("raw")
        if isinstance(raw, str) and raw.strip():
            return raw
        classes = entity.get("classes") or []
        if not classes:
            raise EntityError("entity carries neither raw source nor classes")
        out: list[str] = []
        for c in classes:
            header = f"class {c.get('name', 'Anonymous')}"
            bases = [b for b in (c.get("bases") or []) if b]
            if bases:
                header += f"({', '.join(bases)})"
            out.append(header + ":")
            if c.get("pk"):
                out.append(f"    pk: {c['pk']}")
            for f in c.get("fields") or []:
                if f.get("hasValue"):
                    out.append(f"    {f.get('name')} = {f.get('value', '')}")
                elif f.get("type"):
                    out.append(f"    {f.get('name')}: {f.get('type')}")
                else:
                    out.append(f"    {f.get('name')}")
            out.append("")
        return "\n".join(out).rstrip("\n") + "\n"

    async def create_node(self, prev_node_id: str, data: Optional[dict] = None) -> dict:
        """Create a node below prev_node_id; the edge prev -> new is created
        automatically (matching the createNode(prevNodeId, data) RPC)."""
        if prev_node_id not in self._nodes:
            raise KeyError(prev_node_id)
        data = data or {}
        node_id = data.get("id") or _new_id("n")
        if node_id in self._nodes:
            raise EntityError(f"node id already exists: {node_id}")
        extra = data.get("extra") or {}
        node = {"id": node_id, "extra": {"entity": extra.get("entity")}}
        self._nodes[node_id] = node
        self._order.setdefault(node_id, [])
        self._child_edge.setdefault(node_id, {})
        self._incoming.setdefault(node_id, [])
        self._node_names.setdefault(node_id, None)
        await self.link(prev_node_id, node_id)
        self._reindex_node(node_id)
        return {"id": node["id"], "extra": dict(node["extra"])}

    async def update_node(self, node_id: str, data: dict) -> dict:
        node = self._nodes.get(node_id)
        if node is None:
            raise KeyError(node_id)
        extra = data.get("extra")
        if extra is not None:
            node["extra"] = {"entity": extra.get("entity")}
        self._reindex_node(node_id)
        return {"id": node["id"], "extra": dict(node["extra"])}

    async def link(self, id_from: str, id_to: str) -> dict:
        if id_from not in self._nodes:
            raise KeyError(id_from)
        if id_to not in self._nodes:
            raise KeyError(id_to)
        existing = self._child_edge.get(id_from, {}).get(id_to)
        if existing:
            return dict(self._edges[existing])
        edge_id = _new_id("e")
        edge = {"id": edge_id, "from": id_from, "to": id_to}
        self._edges[edge_id] = edge
        self._order.setdefault(id_from, []).append(id_to)
        self._child_edge.setdefault(id_from, {})[id_to] = edge_id
        self._incoming.setdefault(id_to, []).append(edge_id)
        return dict(edge)

    async def unlink(self, edge_id: str) -> None:
        edge = self._edges.pop(edge_id, None)
        if edge is None:
            raise KeyError(edge_id)
        self._child_edge.get(edge["from"], {}).pop(edge["to"], None)
        order = self._order.get(edge["from"], [])
        if edge["to"] in order:
            order.remove(edge["to"])
        incoming = self._incoming.get(edge["to"], [])
        if edge_id in incoming:
            incoming.remove(edge_id)

    # ------------------------------------------------------------------
    # Entity registry (class name -> node id)
    # ------------------------------------------------------------------
    def _reindex_node(self, node_id: str) -> None:
        """Refresh the registry entry for a single node after its entity
        changed (only the name this node itself registered is released)."""
        node = self._nodes.get(node_id)
        if node is None:
            return
        old = self._node_names.get(node_id)
        if old and self._registry.get(old) == node_id:
            self._registry.pop(old, None)
        entity = (node.get("extra") or {}).get("entity")
        name = _first_class_name(entity) if entity else None
        self._node_names[node_id] = name
        if not name:
            return
        holder = self._registry.get(name)
        if holder and holder != node_id:
            conflicts = self._registry_conflicts.setdefault(name, [])
            for n in (holder, node_id):
                if n not in conflicts:
                    conflicts.append(n)
        else:
            self._registry[name] = node_id

    async def rebuild_index(self, root_id: Optional[str] = None) -> dict:
        """(Re)build the registry by walking every successor of rootId and
        collecting the nodes that carry an entity definition."""
        if root_id:
            self.root_id = root_id
        self._registry = {}
        self._node_names = {}
        self._registry_conflicts = {}
        if self.root_id not in self._nodes:
            return {"indexed": 0, "registry": {}, "conflicts": {}}
        seen: set[str] = set()
        queue = [self.root_id]
        while queue:
            nid = queue.pop(0)
            if nid in seen:
                continue
            seen.add(nid)
            node = self._nodes.get(nid)
            if node is not None:
                entity = (node.get("extra") or {}).get("entity")
                name = _first_class_name(entity) if entity else None
                self._node_names[nid] = name
                if name and name not in self._registry:
                    self._registry[name] = nid
                elif name:
                    conflicts = self._registry_conflicts.setdefault(name, [])
                    if nid not in conflicts:
                        conflicts.append(nid)
            queue.extend(self._order.get(nid, []))
        return {
            "indexed": len(seen),
            "registry": dict(self._registry),
            "conflicts": self._registry_conflicts,
        }

    def registry_snapshot(self) -> dict:
        return {
            "rootId": self.root_id,
            "registry": dict(self._registry),
            "conflicts": self._registry_conflicts,
        }

    def _entity_display_name(self, node_id: str) -> Optional[str]:
        node = self._nodes.get(node_id)
        if node is None:
            return None
        name = self._node_names.get(node_id)
        if name:
            return name
        entity = (node.get("extra") or {}).get("entity")
        return _first_class_name(entity) if entity else None

    def get_tree(self, root_id: Optional[str] = None, max_depth: int = 12) -> dict:
        """Full node tree below rootId for the explorer sidebar."""
        rid = root_id or self.root_id

        def build(nid: str, depth: int) -> dict:
            node = self._nodes.get(nid)
            if node is None:
                return {"id": nid, "missing": True, "entityName": None,
                        "hasEntity": False, "children": []}
            children = self._order.get(nid, []) if depth < max_depth else []
            return {
                "id": nid,
                "missing": False,
                "entityName": self._entity_display_name(nid),
                "hasEntity": bool((node.get("extra") or {}).get("entity")),
                "children": [build(c, depth + 1) for c in children],
            }

        return build(rid, 0)

    # ------------------------------------------------------------------
    # Audit: attach a node under the node(s) defining its base classes
    # ------------------------------------------------------------------
    async def audit_node(self, node_id: str) -> dict:
        node = self._nodes.get(node_id)
        if node is None:
            raise KeyError(node_id)
        entity = (node.get("extra") or {}).get("entity")
        if not entity or not entity.strip():
            return {"ok": False, "nodeId": node_id,
                    "reason": "node has no entity definition", "actions": [], "notes": []}
        model = build_entity_model(entity)
        if not model["classes"]:
            return {"ok": False, "nodeId": node_id,
                    "reason": "entity has no parsable class",
                    "errors": model["errors"], "actions": [], "notes": []}

        main = model["classes"][0]
        notes: list[str] = []
        expected: list[tuple[str, str]] = []
        for base in main["bases"]:
            target = self._registry.get(base)
            if target == node_id:
                notes.append(f"base class '{base}' resolved to the node itself, ignored")
                continue
            if target:
                expected.append((base, target))
        if not expected and node_id != self.root_id:
            # Top-level class: default parent is the root node.
            expected.append(("", self.root_id))
            notes.append("no base class resolved, defaulting parent to the root node")

        expected_from = {t for _, t in expected}
        actions: list[dict] = []
        # Detach from parents that do not define one of the base classes.
        for edge_id in list(self._incoming.get(node_id, [])):
            edge = self._edges.get(edge_id)
            if edge is None:
                continue
            if edge["from"] not in expected_from:
                await self.unlink(edge_id)
                actions.append({"action": "unlink", "edgeId": edge_id, "from": edge["from"]})
        # Ensure an edge exists from every base-class node.
        for base, target in expected:
            existing = self._child_edge.get(target, {}).get(node_id)
            if existing:
                actions.append({"action": "keep", "edgeId": existing, "from": target, "base": base})
                continue
            edge = await self.link(target, node_id)
            actions.append({"action": "link", "edgeId": edge["id"], "from": target, "base": base})
        return {
            "ok": True,
            "nodeId": node_id,
            "className": main["name"],
            "bases": main["bases"],
            "actions": actions,
            "notes": notes,
        }

    # ------------------------------------------------------------------
    # Table semantics
    # ------------------------------------------------------------------
    def _table_meta(self, node_id: str) -> dict:
        """Columns of the table: the node's entity fields (inherited first),
        plus the parsed field defs used for value formatting."""
        node = self._nodes.get(node_id)
        if node is None:
            raise KeyError(node_id)
        entity = (node.get("extra") or {}).get("entity")
        if not entity or not entity.strip():
            raise EntityError(f"node {node_id} has no entity definition")
        pr = parse_source(entity)
        if not pr.classes:
            raise EntityError(f"node {node_id} entity has no class definition")
        main_name = next(iter(pr.classes))
        cls = pr.classes[main_name]
        dag = build_dag(pr)
        merged: dict[str, FieldDef] = {}
        for fname, fdef in get_inherited_fields(main_name, pr.classes, dag).items():
            merged[fname] = fdef
        merged.update(cls.fields)
        pk = get_pk_field(main_name, pr.classes, dag)
        columns = []
        for fname, fdef in merged.items():
            columns.append({
                "name": fname,
                "type": fdef.type_info.raw if fdef.type_info else "",
                "isPk": fname == pk,
                "hasValue": fdef.has_value,
            })
        return {"entityName": main_name, "columns": columns, "merged": merged}

    def _row_from_node(self, node: dict, edge: dict, meta: dict) -> dict:
        entity = (node.get("extra") or {}).get("entity") or ""
        cls = None
        if entity.strip():
            pr = parse_source(entity)
            for c in pr.classes.values():
                if meta["entityName"] in c.bases:
                    cls = c
                    break
            if cls is None and pr.classes:
                cls = next(iter(pr.classes.values()))
        cells: dict[str, dict] = {}
        pk_value = ""
        for col in meta["columns"]:
            name = col["name"]
            value = ""
            overridden = False
            own = cls.fields.get(name) if cls else None
            if own is not None and own.has_value:
                value = _display_value(own.value_repr)
                overridden = True
            else:
                base_f = meta["merged"].get(name)
                if base_f is not None and base_f.has_value:
                    value = _display_value(base_f.value_repr)
            if col["isPk"]:
                pk_value = value
            cells[name] = {"value": value, "overridden": overridden}
        return {
            "nodeId": node["id"],
            "edgeId": edge["id"],
            "className": cls.name if cls else "",
            "pkValue": pk_value,
            "cells": cells,
        }

    async def get_table(self, node_id: str) -> dict:
        meta = self._table_meta(node_id)
        rows = []
        for child_node, edge in await self.next(node_id):
            rows.append(self._row_from_node(child_node, edge, meta))
        return {
            "nodeId": node_id,
            "entityName": meta["entityName"],
            "columns": meta["columns"],
            "rows": rows,
        }

    def _unique_row_name(self, base: str) -> str:
        i = 1
        while f"{base}{i}" in self._registry:
            i += 1
        return f"{base}{i}"

    def _row_template(self, meta: dict, initial: Optional[dict[str, str]] = None) -> tuple[str, str]:
        base = meta["entityName"]
        name = self._unique_row_name(base)
        lines = [f"class {name}({base}):"]
        if initial:
            for col in meta["columns"]:
                v = (initial.get(col["name"]) or "").strip()
                if v:
                    lines.append(f"    {col['name']} = {_format_value(v, col['type'])}")
        if len(lines) == 1:
            lines.append("    pass")
        return name, "\n".join(lines) + "\n"

    async def create_row(self, node_id: str, initial: Optional[dict[str, str]] = None) -> dict:
        """Append a new row: a child node whose entity derives from the
        table's entity class (automatically linked by createNode)."""
        meta = self._table_meta(node_id)
        name, src = self._row_template(meta, initial)
        node = await self.create_node(node_id, {"extra": {"entity": src}})
        return {"nodeId": node["id"], "className": name, "entity": src}

    async def update_cell(self, node_id: str, row_node_id: str, column: str, value: str) -> dict:
        """Rewrite one field of a row's entity (empty value removes the
        assignment so the field falls back to its inherited definition)."""
        meta = self._table_meta(node_id)
        if column not in {c["name"] for c in meta["columns"]}:
            raise EntityError(f"unknown column: {column}")
        row_node = self._nodes.get(row_node_id)
        if row_node is None:
            raise KeyError(row_node_id)
        entity = (row_node.get("extra") or {}).get("entity") or ""
        pr = parse_source(entity) if entity.strip() else None
        if pr is None or not pr.classes:
            # The row has no usable entity yet: wrap it in a derived class.
            name, entity = self._row_template(meta)
            await self.update_node(row_node_id, {"extra": {"entity": entity}})
        col_type = next((c["type"] for c in meta["columns"] if c["name"] == column), "")
        stripped = (value or "").strip()
        value_repr = _format_value(stripped, col_type) if stripped else None
        new_src = set_class_field(entity, column, value_repr)
        await self.update_node(row_node_id, {"extra": {"entity": new_src}})
        row_name = _first_class_name(new_src) or ""
        return {"rowNodeId": row_node_id, "className": row_name, "entity": new_src}

    # ------------------------------------------------------------------
    # CSV export / import (compare & update)
    # ------------------------------------------------------------------
    async def export_csv(self, node_id: str) -> str:
        table = await self.get_table(node_id)
        buf = io.StringIO()
        writer = csv.writer(buf, lineterminator="\r\n")
        writer.writerow([c["name"] for c in table["columns"]])
        for row in table["rows"]:
            writer.writerow([row["cells"][c["name"]]["value"] for c in table["columns"]])
        return buf.getvalue()

    async def import_csv(self, node_id: str, content: str) -> dict:
        """Compare an uploaded CSV against the current table and apply the
        differences: update changed cells, create rows for unknown keys and
        report rows that exist in the table but not in the file."""
        table = await self.get_table(node_id)
        columns = table["columns"]
        col_names = {c["name"] for c in columns}
        records = [r for r in csv.reader(io.StringIO(content))
                   if any((c or "").strip() for c in r)]
        report: dict[str, Any] = {
            "added": [], "updated": [], "unchanged": 0,
            "missing": [], "unknownColumns": [], "skipped": 0,
        }
        if not records:
            return report

        header = [h.strip() for h in records[0]]
        report["unknownColumns"] = [h for h in header if h and h not in col_names]
        known = [(i, h) for i, h in enumerate(header) if h in col_names]
        if not known:
            raise EntityError("CSV header does not match any table column")
        pk_names = [c["name"] for c in columns if c["isPk"]]
        if pk_names and pk_names[0] in header:
            key_col = pk_names[0]
        else:
            key_col = known[0][1]

        existing: dict[str, dict] = {}
        for row in table["rows"]:
            existing[row["cells"].get(key_col, {}).get("value", "")] = row

        seen_keys: set[str] = set()
        for rec in records[1:]:
            mapping = {h: (rec[i] if i < len(rec) else "").strip() for i, h in known}
            key = mapping.get(key_col, "")
            if not key:
                report["skipped"] += 1
                continue
            seen_keys.add(key)
            row = existing.get(key)
            if row is None:
                created = await self.create_row(node_id, initial=mapping)
                report["added"].append({
                    "nodeId": created["nodeId"],
                    "className": created["className"],
                    "key": key,
                })
                continue
            changes = {}
            for h, v in mapping.items():
                cur = row["cells"][h]["value"]
                if cur != v:
                    changes[h] = {"old": cur, "new": v}
            if changes:
                for h, ch in changes.items():
                    await self.update_cell(node_id, row["nodeId"], h, ch["new"])
                report["updated"].append({
                    "nodeId": row["nodeId"], "key": key, "changes": changes,
                })
            else:
                report["unchanged"] += 1
        report["missing"] = [k for k in existing if k not in seen_keys]
        return report

    # ------------------------------------------------------------------
    # Lifecycle: init / seed / load / persist
    # ------------------------------------------------------------------
    def initialize(self, root_id: str = "root", persist_path: Optional[str | Path] = None) -> None:
        self.root_id = root_id
        self.persist_path = Path(persist_path) if persist_path else None

    async def load_or_seed(self) -> str:
        """Load the persisted graph, or seed a demo graph on first run, then
        rebuild the entity registry from the configured rootId."""
        if self.persist_path and self.persist_path.exists():
            try:
                self._load()
            except (json.JSONDecodeError, OSError, KeyError):
                await self._seed()
        else:
            await self._seed()
        if self.root_id not in self._nodes:
            self._ensure_node_shell(self.root_id)
        await self.rebuild_index()
        await self.persist()
        return self.root_id

    def _ensure_node_shell(self, node_id: str) -> None:
        self._nodes.setdefault(node_id, {"id": node_id, "extra": {"entity": None}})
        self._order.setdefault(node_id, [])
        self._child_edge.setdefault(node_id, {})
        self._incoming.setdefault(node_id, [])
        self._node_names.setdefault(node_id, None)

    async def _seed(self) -> None:
        """Demo graph mirroring examples/class_model/entities.ent."""
        self._nodes = {}
        self._edges = {}
        self._order = {}
        self._child_edge = {}
        self._incoming = {}
        self._node_names = {}
        self._registry = {}
        self._registry_conflicts = {}
        self._ensure_node_shell(self.root_id)
        person_src = (
            "class Person:\n"
            "    pk: id\n"
            "    id: str\n"
            "    name: str\n"
            "    age: int\n"
            "    email: str\n"
        )
        alice_src = (
            "class Alice(Person):\n"
            "    id = 'P001'\n"
            "    name = 'Alice'\n"
            "    age = 30\n"
            "    email = 'alice@example.com'\n"
        )
        bob_src = (
            "class Bob(Person):\n"
            "    id = 'P002'\n"
            "    name = 'Bob'\n"
            "    age = 25\n"
            "    email = 'bob@example.com'\n"
        )
        await self.create_node(self.root_id, {"id": "node_person", "extra": {"entity": person_src}})
        await self.create_node("node_person", {"id": "node_alice", "extra": {"entity": alice_src}})
        await self.create_node("node_person", {"id": "node_bob", "extra": {"entity": bob_src}})

    async def persist(self) -> None:
        if self.persist_path is None:
            return
        data = {
            "rootId": self.root_id,
            "nodes": self._nodes,
            "edges": list(self._edges.values()),
            "order": {k: list(v) for k, v in self._order.items()},
        }
        self.persist_path.parent.mkdir(parents=True, exist_ok=True)
        self.persist_path.write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8",
        )

    def _load(self) -> None:
        assert self.persist_path is not None
        data = json.loads(self.persist_path.read_text(encoding="utf-8"))
        self._nodes = {}
        self._edges = {}
        self._order = {}
        self._child_edge = {}
        self._incoming = {}
        self._node_names = {}
        self._registry = {}
        self._registry_conflicts = {}
        for nid, n in (data.get("nodes") or {}).items():
            self._ensure_node_shell(nid)
            self._nodes[nid]["extra"]["entity"] = (n.get("extra") or {}).get("entity")
        self.root_id = data.get("rootId") or self.root_id

        edge_by_pair: dict[tuple[str, str], str] = {}
        for e in data.get("edges") or []:
            a, b, eid = e.get("from"), e.get("to"), e.get("id")
            if a in self._nodes and b in self._nodes and eid:
                self._edges[eid] = {"id": eid, "from": a, "to": b}
                edge_by_pair[(a, b)] = eid
        # Restore child ordering as saved, then append any edge not covered.
        for parent, children in (data.get("order") or {}).items():
            for child in children or []:
                eid = edge_by_pair.get((parent, child))
                if eid and child not in self._order.get(parent, []):
                    self._order[parent].append(child)
                    self._child_edge[parent][child] = eid
                    self._incoming[child].append(eid)
        for (a, b), eid in edge_by_pair.items():
            if b not in self._child_edge.get(a, {}):
                self._order[a].append(b)
                self._child_edge[a][b] = eid
                self._incoming[b].append(eid)


# Module-level singleton shared by the API layer.
store = NodeStore()
