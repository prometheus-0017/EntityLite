"""
Parser for entity/class definitions using parso (error-tolerant Python parser).
Extracts class hierarchy, fields, and type annotations from Python-like source code.
Supports custom type syntax: union['f','m'], Union[A,B], Optional[T], null, etc.

Special syntax: `pk: <field>` inside a class body declares <field> as the
primary key of the class. The pk field's value uniquely identifies a
derivation of that class; the field must exist and be a simple type.

parso handles incomplete/invalid code gracefully - empty class bodies, partial
typing, etc. won't crash the parser.
"""

import parso
import re
from dataclasses import dataclass, field
from typing import Optional as Opt


@dataclass
class TypeInfo:
    """Represents a type annotation, including custom union types."""
    raw: str
    kind: str = "simple"
    members: list[str] = field(default_factory=list)

    def __str__(self):
        return self.raw

    def is_compatible_with(self, other: "TypeInfo") -> bool:
        if self.raw == other.raw:
            return True
        if self.raw == "null" and other.kind == "optional":
            return True
        if other.raw == "null" and self.kind == "optional":
            return True
        if self.kind == "literal_union" and other.kind == "literal_union":
            return set(self.members).issubset(set(other.members))
        if self.kind == "union" and other.kind == "union":
            return set(self.members).issubset(set(other.members))
        if self.kind == "optional" and other.kind == "simple":
            return other.raw in self.members
        if self.kind == "simple" and other.kind == "optional":
            return self.raw in other.members
        return False

    @staticmethod
    def narrow(a: "TypeInfo", b: "TypeInfo") -> Opt["TypeInfo"]:
        if a.raw == b.raw:
            return a
        if a.kind == "literal_union" and b.kind == "literal_union":
            intersection = sorted(set(a.members) & set(b.members))
            if not intersection:
                return None
            return TypeInfo(raw=f"union[{','.join(repr(m) for m in intersection)}]",
                            kind="literal_union", members=intersection)
        if a.kind == "union" and b.kind == "union":
            intersection = sorted(set(a.members) & set(b.members))
            if not intersection:
                return None
            return TypeInfo(raw=f"Union[{','.join(intersection)}]",
                            kind="union", members=intersection)
        if a.kind == "simple" and b.kind in ("union", "optional"):
            if a.raw in b.members:
                return a
        if b.kind == "simple" and a.kind in ("union", "optional"):
            if b.raw in a.members:
                return b
        return None


@dataclass
class FieldDef:
    name: str
    type_info: Opt[TypeInfo] = None
    has_value: bool = False
    value_repr: str = ""
    line: int = 0
    col: int = 0


@dataclass
class ClassDef:
    name: str
    bases: list[str] = field(default_factory=list)
    fields: dict[str, FieldDef] = field(default_factory=dict)
    line: int = 0
    end_line: int = 0
    body_start_line: int = 0
    body_start_col: int = 0
    # Primary key declaration: `pk: <field_name>` inside the class body
    pk_field: Opt[str] = None
    pk_line: int = 0
    pk_col: int = 0
    source_file: str = ""


@dataclass
class ParseResult:
    classes: dict[str, ClassDef] = field(default_factory=dict)
    instances: list['EntityInstance'] = field(default_factory=list)
    errors: list[dict] = field(default_factory=list)


@dataclass
class EntityInstance:
    """Represents an entity instance: name = ClassName(field1=value1, ...)"""
    name: str
    class_name: str
    fields: dict[str, any] = field(default_factory=dict)
    line: int = 0
    source_file: str = ""


def _parse_type_string(s: str) -> TypeInfo:
    s = s.strip()
    if s.startswith("union["):
        inner = s[6:-1]
        members = [m.strip().strip("'\"") for m in inner.split(",")]
        return TypeInfo(raw=s, kind="literal_union", members=members)
    if s.startswith("Union["):
        inner = s[6:-1]
        members = [m.strip() for m in inner.split(",")]
        return TypeInfo(raw=s, kind="union", members=members)
    if s.startswith("Optional[") or s.startswith("optional["):
        bracket = s.index("[")
        inner = s[bracket+1:-1].strip()
        return TypeInfo(raw=s, kind="optional", members=["null", inner])
    if s == "null":
        return TypeInfo(raw="null", kind="simple")
    return TypeInfo(raw=s, kind="simple")


def _extract_type_from_annassign(annassign_text: str) -> TypeInfo:
    """Extract type info from an annassign token text like ': int' or \": str = 'hello'\"."""
    # Remove leading ':'
    text = annassign_text.strip()
    if text.startswith(":"):
        text = text[1:].strip()

    # Remove value part if present (e.g., ": str = 'hello'" -> "str")
    # Find '=' that's not inside brackets
    depth = 0
    eq_pos = -1
    for i, ch in enumerate(text):
        if ch in "([":
            depth += 1
        elif ch in ")]":
            depth -= 1
        elif ch == "=" and depth == 0:
            eq_pos = i
            break
    if eq_pos >= 0:
        text = text[:eq_pos].strip()

    return _parse_type_string(text)


def _extract_bases(supers_node) -> list[str]:
    """Extract base class names from parso's get_super_arglist() result."""
    if supers_node is None:
        return []
    # Single base: just a Name node
    if supers_node.type == "name":
        return [supers_node.value]
    # Multiple bases: arglist node with name children separated by commas
    if supers_node.type == "arglist":
        return [ch.value for ch in supers_node.children if ch.type == "name"]
    # Fallback: try to get any name nodes
    bases = []
    for ch in supers_node.children:
        if ch.type == "name":
            bases.append(ch.value)
    return bases


def parse_source(source: str, source_file: str = "") -> ParseResult:
    """Parse Python-like source code using parso (error-tolerant)."""
    result = ParseResult()

    try:
        tree = parso.parse(source)
    except Exception as e:
        result.errors.append({
            "line": 1,
            "col": 0,
            "message": f"Parse error: {e}",
            "severity": 1,
        })
        return result

    for node in tree.children:
        if node.type == "classdef":
            _extract_class(node, result, source_file)
        # Also handle error_node that might contain partial class defs
        elif node.type == "error_node":
            _try_extract_partial_class(node, source, result, source_file)
        # Parse entity instances at module level (expr_stmt)
        elif node.type == "expr_stmt":
            _try_extract_instance(node, result, source_file)
        # Also handle simple_stmt that might contain expr_stmt
        elif node.type == "simple_stmt":
            if node.children and node.children[0].type == "expr_stmt":
                _try_extract_instance(node.children[0], result, source_file)

    return result


def _extract_class(node, result: ParseResult, source_file: str = ""):
    """Extract class definition from a parso classdef node."""
    class_name = node.name.value
    start_line = node.start_pos[0]
    end_line = node.end_pos[0]

    # Extract bases
    supers = node.get_super_arglist()
    bases = _extract_bases(supers)

    class_def = ClassDef(
        name=class_name,
        bases=bases,
        line=start_line,
        end_line=end_line,
        source_file=source_file,
    )

    # Extract fields from suite (body)
    suite = node.get_suite()
    if suite:
        body_indent = None
        first_body_line = None
        for stmt_wrapper in suite.children:
            if stmt_wrapper.type == "simple_stmt":
                stmt = stmt_wrapper.children[0]
                if stmt.type == "expr_stmt":
                    _extract_field_from_expr(stmt, class_def)
                    # Track body indent
                    if body_indent is None:
                        body_indent = stmt.start_pos[1]
                        first_body_line = stmt.start_pos[0]

        if body_indent is not None:
            class_def.body_start_line = first_body_line
            class_def.body_start_col = body_indent
        else:
            class_def.body_start_line = start_line + 1
            class_def.body_start_col = 4
    else:
        class_def.body_start_line = start_line + 1
        class_def.body_start_col = 4

    result.classes[class_name] = class_def


def _extract_field_from_expr(stmt, class_def: ClassDef):
    """Extract a field definition from an expr_stmt node."""
    children = stmt.children
    if not children:
        return

    # Pattern 1: name: type (annotation only)
    # children: [Name('x'), annassign(': int')]
    if len(children) >= 2 and children[1].type == "annassign":
        field_name = children[0].value if hasattr(children[0], 'value') else str(children[0])
        ann_text = children[1].get_code() if hasattr(children[1], 'get_code') else str(children[1])
        type_info = _extract_type_from_annassign(ann_text)

        # Special syntax: `pk: <field>` declares the class's primary key
        # (accepted case-insensitively: pk / PK)
        if field_name.lower() == "pk":
            class_def.pk_field = type_info.raw
            class_def.pk_line = stmt.start_pos[0]
            class_def.pk_col = stmt.start_pos[1]
            return

        # Check if there's a value (annassign contains '=')
        has_value = "=" in ann_text
        value_repr = ""
        if has_value:
            # Extract value after '='
            eq_pos = ann_text.find("=")
            value_repr = ann_text[eq_pos+1:].strip()

        class_def.fields[field_name] = FieldDef(
            name=field_name,
            type_info=type_info,
            has_value=has_value,
            value_repr=value_repr,
            line=stmt.start_pos[0],
            col=stmt.start_pos[1],
        )
        return

    # Pattern 2: name = value (assignment)
    # children: [Name('y'), Operator('='), ...]
    if len(children) >= 3:
        op_idx = None
        for i, ch in enumerate(children):
            if hasattr(ch, 'value') and ch.value == "=":
                op_idx = i
                break
            if ch.type == "operator" and hasattr(ch, 'value') and ch.value == "=":
                op_idx = i
                break

        if op_idx is not None and op_idx >= 1:
            target = children[0]
            if hasattr(target, 'value') and target.type == "name":
                field_name = target.value
                # Infer type from value
                value_parts = children[op_idx + 1:]
                value_text = "".join(
                    v.value if hasattr(v, 'value') else v.get_code()
                    for v in value_parts
                ).strip()
                # Keep the declared annotation type if the field was already
                # annotated in this class (e.g. `x: list[Person]` then `x = [...]`),
                # instead of degrading it to an inferred type
                existing = class_def.fields.get(field_name)
                if existing and existing.type_info:
                    type_info = existing.type_info
                else:
                    type_info = _infer_type_from_value_text(value_text)

                class_def.fields[field_name] = FieldDef(
                    name=field_name,
                    type_info=type_info,
                    has_value=True,
                    value_repr=value_text,
                    line=stmt.start_pos[0],
                    col=stmt.start_pos[1],
                )


def _infer_type_from_value_text(value_text: str) -> TypeInfo:
    """Infer type from a value text representation."""
    value_text = value_text.strip()
    if not value_text:
        return TypeInfo(raw="Any", kind="simple")
    if value_text.startswith(("'", '"')):
        return TypeInfo(raw=value_text, kind="simple")
    if value_text in ("True", "False"):
        return TypeInfo(raw="bool", kind="simple")
    if value_text == "None":
        return TypeInfo(raw="null", kind="simple")
    try:
        int(value_text)
        return TypeInfo(raw="int", kind="simple")
    except ValueError:
        pass
    try:
        float(value_text)
        return TypeInfo(raw="float", kind="simple")
    except ValueError:
        pass
    # Could be a reference to another entity or type
    if value_text.startswith("union[") or value_text.startswith("Union["):
        return _parse_type_string(value_text)
    if value_text.startswith("Optional[") or value_text.startswith("optional["):
        return _parse_type_string(value_text)
    return TypeInfo(raw="Any", kind="simple")


def _try_extract_partial_class(error_node, source: str, result: ParseResult, source_file: str = ""):
    """Try to extract a partial class definition from an error_node."""
    # Look for class keyword pattern in the error node's text
    code = error_node.get_code()
    match = re.match(r'class\s+(\w+)\s*(?:\(([^)]*)\))?\s*:?', code.strip())
    if match:
        class_name = match.group(1)
        bases_str = match.group(2) or ""
        bases = [b.strip() for b in bases_str.split(",") if b.strip()] if bases_str else []

        start_line = error_node.start_pos[0]
        end_line = error_node.end_pos[0]

        class_def = ClassDef(
            name=class_name,
            bases=bases,
            line=start_line,
            end_line=end_line,
            body_start_line=start_line + 1,
            body_start_col=4,
            source_file=source_file,
        )
        result.classes[class_name] = class_def


def build_dag(result: ParseResult) -> dict[str, list[str]]:
    dag = {}
    for name, cls in result.classes.items():
        dag[name] = [b for b in cls.bases if b in result.classes]
    return dag


def get_all_ancestors(class_name: str, dag: dict[str, list[str]], visited: set = None) -> list[str]:
    if visited is None:
        visited = set()
    result = []
    queue = list(dag.get(class_name, []))
    while queue:
        base = queue.pop(0)
        if base in visited:
            continue
        visited.add(base)
        result.append(base)
        queue.extend(dag.get(base, []))
    return result


def get_inherited_fields(class_name: str, classes: dict[str, ClassDef], dag: dict[str, list[str]]) -> dict[str, FieldDef]:
    ancestors = get_all_ancestors(class_name, dag)
    fields = {}
    for ancestor_name in reversed(ancestors):
        if ancestor_name in classes:
            for fname, fdef in classes[ancestor_name].fields.items():
                fields[fname] = fdef
    return fields


def get_pk_field(class_name: str, classes: dict[str, ClassDef], dag: dict[str, list[str]]) -> Opt[str]:
    """Resolve the effective pk field of a class: own declaration first,
    otherwise the nearest ancestor's (BFS order)."""
    cls = classes.get(class_name)
    if cls and cls.pk_field:
        return cls.pk_field
    for ancestor_name in get_all_ancestors(class_name, dag):
        ancestor = classes.get(ancestor_name)
        if ancestor and ancestor.pk_field:
            return ancestor.pk_field
    return None


def get_missing_fields(class_name: str, classes: dict[str, ClassDef], dag: dict[str, list[str]]) -> list[FieldDef]:
    cls = classes.get(class_name)
    if not cls:
        return []
    inherited = get_inherited_fields(class_name, classes, dag)
    missing = []
    for fname, fdef in inherited.items():
        if fname not in cls.fields:
            missing.append(fdef)
    return missing


def is_leaf_class(class_name: str, dag: dict[str, list[str]]) -> bool:
    for name, bases in dag.items():
        if name != class_name and class_name in bases:
            return False
    return True


def _try_extract_instance(node, result: ParseResult, source_file: str = ""):
    """Try to extract entity instance from an expr_stmt node.
    
    Pattern: name = ClassName(field1=value1, field2=value2, ...)
    """
    if not node.children or len(node.children) < 3:
        return
    
    # Look for: Name = ClassName(...)
    target = node.children[0]
    if not hasattr(target, 'value') or target.type != "name":
        return
    
    instance_name = target.value
    
    # Find '=' operator
    op_idx = None
    for i, ch in enumerate(node.children):
        if hasattr(ch, 'value') and ch.value == "=":
            op_idx = i
            break
        if ch.type == "operator" and hasattr(ch, 'value') and ch.value == "=":
            op_idx = i
            break
    
    if op_idx is None or op_idx >= len(node.children) - 1:
        return
    
    # Get the right-hand side (should be atom_expr: ClassName(...))
    rhs = node.children[op_idx + 1]
    
    # Check if it's an atom_expr (function call pattern)
    if rhs.type != "atom_expr" or not rhs.children:
        return
    
    # atom_expr structure: [Name('ClassName'), trailer('(...)')]
    if len(rhs.children) < 2:
        return
    
    class_name_node = rhs.children[0]
    trailer_node = rhs.children[1]
    
    if class_name_node.type != "name" or not hasattr(class_name_node, 'value'):
        return
    
    class_name = class_name_node.value
    
    # trailer structure: [operator('('), arglist/args, operator(')')]
    if trailer_node.type != "trailer" or not trailer_node.children:
        return
    
    # Find arglist (arguments)
    args = []
    for child in trailer_node.children:
        if child.type == "arglist":
            # Multiple arguments
            args = _extract_args_from_arglist(child)
            break
        elif child.type == "name" or (hasattr(child, 'value') and child.value not in ('(', ')')):
            # Single argument
            args = [_extract_single_arg(child)]
            break
    
    # Parse arguments into fields
    fields = {}
    for arg_text, arg_value in args:
        if arg_text:  # keyword argument
            fields[arg_text] = arg_value
        else:  # positional argument
            fields[f"_positional_{len(fields)}"] = arg_value
    
    instance = EntityInstance(
        name=instance_name,
        class_name=class_name,
        fields=fields,
        line=node.start_pos[0],
        source_file=source_file,
    )
    result.instances.append(instance)


def _extract_args_from_arglist(arglist_node) -> list[tuple[str, any]]:
    """Extract arguments from an arglist node.
    
    Returns list of (key, value) tuples. key is None for positional args.
    """
    args = []
    
    for child in arglist_node.children:
        if child.type == "argument":
            # keyword argument: key=value
            if hasattr(child, 'children') and len(child.children) >= 3:
                key_node = child.children[0]
                value_node = child.children[2]
                
                if key_node.type == "name" and hasattr(key_node, 'value'):
                    key = key_node.value
                    value = _parse_value_node(value_node)
                    args.append((key, value))
            else:
                # Single expression
                value = _parse_value_node(child)
                args.append((None, value))
        elif child.type not in ("operator",) or (hasattr(child, 'value') and child.value not in (',', '(', ')')):
            # Positional argument
            value = _parse_value_node(child)
            args.append((None, value))
    
    return args


def _extract_single_arg(node) -> tuple[str, any]:
    """Extract a single argument."""
    value = _parse_value_node(node)
    return (None, value)


def _parse_value_node(node) -> any:
    """Parse a value node into a Python value."""
    if not hasattr(node, 'value'):
        # Try to get code text
        if hasattr(node, 'get_code'):
            text = node.get_code().strip()
            return _parse_value(text)
        return str(node)
    
    text = node.value.strip()
    return _parse_value(text)


def _split_args(text: str) -> list[str]:
    """Split argument list by comma, respecting quotes and parentheses."""
    args = []
    current = []
    depth = 0
    in_string = False
    string_char = None
    
    for ch in text:
        if in_string:
            current.append(ch)
            if ch == string_char:
                in_string = False
        elif ch in "'\"":
            in_string = True
            string_char = ch
            current.append(ch)
        elif ch in "([{":
            depth += 1
            current.append(ch)
        elif ch in ")]}":
            depth -= 1
            current.append(ch)
        elif ch == "," and depth == 0:
            args.append("".join(current))
            current = []
        else:
            current.append(ch)
    
    if current:
        args.append("".join(current))
    
    return args


def _parse_value(text: str) -> any:
    """Parse a value string into a Python value."""
    text = text.strip()
    
    # String literals
    if (text.startswith("'") and text.endswith("'")) or \
       (text.startswith('"') and text.endswith('"')):
        return text[1:-1]
    
    # Boolean
    if text == "True":
        return True
    if text == "False":
        return False
    
    # None
    if text == "None":
        return None
    
    # Numbers
    try:
        if '.' in text:
            return float(text)
        return int(text)
    except ValueError:
        pass
    
    # Return as string if nothing else matches
    return text
