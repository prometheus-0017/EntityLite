"""
DAG Validator for entity class hierarchy.

Rules:
1. Leaf classes (no derived classes) must implement ALL inherited fields.
2. Multiple inheritance: same-named fields must have compatible types.
3. For union/包容 types, narrowing is allowed (take the narrowest subset).
4. Non-leaf classes are not required to implement all fields.
5. pk declaration: `pk: <field>` — the field must exist (own or inherited)
   and be a simple type; pk values must be unique among derivations.
"""

from dataclasses import dataclass, field
from parser import (
    ParseResult, ClassDef, FieldDef, TypeInfo,
    build_dag, get_all_ancestors, get_inherited_fields, is_leaf_class,
    get_pk_field, _parse_value,
)

# Types allowed as pk field type (simple scalar types only)
SIMPLE_PK_TYPES = {"str", "int", "float", "bool", "bytes"}


@dataclass
class Diagnostic:
    """A diagnostic message (error/warning) for the editor."""
    line: int
    col: int
    end_line: int
    end_col: int
    message: str
    severity: int = 1   # 1=Error, 2=Warning, 3=Info, 4=Hint
    source: str = "entity-validator"
    uri: str = ""       # target document URI (set during cross-file validation)


def validate(parse_result: ParseResult) -> list[Diagnostic]:
    """Run all validation rules and return diagnostics."""
    diagnostics = []
    if parse_result.errors:
        for err in parse_result.errors:
            diagnostics.append(Diagnostic(
                line=err["line"],
                col=err["col"],
                end_line=err["line"],
                end_col=err["col"] + 1,
                message=err["message"],
                severity=err.get("severity", 1),
            ))
        return diagnostics

    classes = parse_result.classes
    dag = build_dag(parse_result)

    # Rule 1: Check for circular inheritance
    diagnostics.extend(_check_circular(classes, dag))

    # Rule 2: Check base class existence
    diagnostics.extend(_check_base_existence(classes, dag))

    # Rule 3: Check multiple inheritance field type compatibility
    diagnostics.extend(_check_field_type_compatibility(classes, dag))

    # Rule 4: Leaf classes must implement all inherited fields
    diagnostics.extend(_check_leaf_completeness(classes, dag))

    # Rule 5: pk declarations must be valid and pk values unique
    diagnostics.extend(_check_pk(classes, dag))

    return diagnostics


def validate_all(parse_results: dict[str, ParseResult]) -> dict[str, list[Diagnostic]]:
    """Cross-file validation: merge all classes and validate as one namespace.

    Returns diagnostics grouped by source URI. Each diagnostic is routed to the
    file that defines the class it refers to (via ClassDef.source_file).
    """
    # Merge all classes (first-definition-wins)
    all_classes: dict[str, ClassDef] = {}
    for uri, result in parse_results.items():
        for name, cls in result.classes.items():
            if name not in all_classes:
                all_classes[name] = cls

    # Map class name -> URI of the file that defines it
    uri_of: dict[str, str] = {}
    for name, cls in all_classes.items():
        for uri, result in parse_results.items():
            if name in result.classes and (result.classes[name] is cls or not cls.source_file or _uri_to_path(uri) == cls.source_file):
                uri_of[name] = uri
                break

    # Build global DAG
    dag: dict[str, list[str]] = {}
    for name, cls in all_classes.items():
        dag[name] = [b for b in cls.bases if b in all_classes]

    result: dict[str, list[Diagnostic]] = {uri: [] for uri in parse_results}
    for uri, parse_result in parse_results.items():
        for err in parse_result.errors:
            result[uri].append(Diagnostic(
                line=err["line"],
                col=err["col"],
                end_line=err["line"],
                end_col=err["col"] + 1,
                message=err["message"],
                severity=err.get("severity", 1),
                uri=uri,
            ))

    # Run all validation rules against the merged set
    diagnostics: list[Diagnostic] = []
    diagnostics.extend(_check_circular(all_classes, dag, uri_of))
    diagnostics.extend(_check_base_existence(all_classes, dag, uri_of))
    diagnostics.extend(_check_field_type_compatibility(all_classes, dag, uri_of))
    diagnostics.extend(_check_leaf_completeness(all_classes, dag, uri_of))
    diagnostics.extend(_check_pk(all_classes, dag, uri_of))

    for d in diagnostics:
        target = d.uri if d.uri in result else (next(iter(parse_results)) if parse_results else "")
        if target:
            result[target].append(d)

    return result


def _uri_to_path(uri: str) -> str:
    """Convert a file URI to a plain path for comparison with source_file."""
    if uri.startswith("file:///"):
        from urllib.parse import unquote
        return unquote(uri[8:])
    return uri


def _check_circular(classes: dict[str, ClassDef], dag: dict[str, list[str]], uri_of: dict[str, str] = None) -> list[Diagnostic]:
    """Detect circular inheritance."""
    diagnostics = []
    uri_of = uri_of or {}
    WHITE, GRAY, BLACK = 0, 1, 2
    color = {name: WHITE for name in classes}

    def dfs(node: str, path: list[str]) -> bool:
        color[node] = GRAY
        path.append(node)
        for base in dag.get(node, []):
            if base not in color:
                continue
            if color[base] == GRAY:
                # Found cycle
                cycle_start = path.index(base)
                cycle = path[cycle_start:] + [base]
                cls = classes[node]
                diagnostics.append(Diagnostic(
                    line=cls.line,
                    col=0,
                    end_line=cls.line,
                    end_col=len(cls.name) + 6,
                    message=f"Circular inheritance detected: {' -> '.join(cycle)}",
                    severity=1,
                    uri=uri_of.get(node, ""),
                ))
                return True
            if color[base] == WHITE:
                if dfs(base, path):
                    return True
        path.pop()
        color[node] = BLACK
        return False

    for name in classes:
        if color[name] == WHITE:
            dfs(name, [])

    return diagnostics


def _check_base_existence(classes: dict[str, ClassDef], dag: dict[str, list[str]], uri_of: dict[str, str] = None) -> list[Diagnostic]:
    """Check that all base classes are defined."""
    diagnostics = []
    uri_of = uri_of or {}
    for name, cls in classes.items():
        for base in cls.bases:
            if base not in classes:
                diagnostics.append(Diagnostic(
                    line=cls.line,
                    col=0,
                    end_line=cls.line,
                    end_col=len(f"class {name}({base}):"),
                    message=f"Base class '{base}' is not defined",
                    severity=1,
                    uri=uri_of.get(name, ""),
                ))
    return diagnostics


def _check_field_type_compatibility(classes: dict[str, ClassDef], dag: dict[str, list[str]], uri_of: dict[str, str] = None) -> list[Diagnostic]:
    """Check that same-named fields from multiple bases have compatible types."""
    diagnostics = []
    uri_of = uri_of or {}

    for name, cls in classes.items():
        if len(cls.bases) < 2:
            continue

        # Collect fields from all direct bases
        base_fields: dict[str, list[tuple[str, TypeInfo]]] = {}
        for base_name in cls.bases:
            if base_name not in classes:
                continue
            inherited = get_inherited_fields(base_name, classes, dag)
            # Also include the base's own fields
            all_base_fields = {**inherited, **classes[base_name].fields}
            for fname, fdef in all_base_fields.items():
                if fdef.type_info:
                    if fname not in base_fields:
                        base_fields[fname] = []
                    base_fields[fname].append((base_name, fdef.type_info))

        # Check for conflicts
        for fname, sources in base_fields.items():
            if len(sources) < 2:
                continue
            # All types must be pairwise compatible
            types = [t for _, t in sources]
            for i in range(len(types)):
                for j in range(i + 1, len(types)):
                    if not types[i].is_compatible_with(types[j]) and not types[j].is_compatible_with(types[i]):
                        # Check if the class itself overrides this field with a compatible type
                        if fname in cls.fields and cls.fields[fname].type_info:
                            override_type = cls.fields[fname].type_info
                            if override_type.is_compatible_with(types[i]) and override_type.is_compatible_with(types[j]):
                                continue
                        diagnostics.append(Diagnostic(
                            line=cls.line,
                            col=0,
                            end_line=cls.end_line,
                            end_col=0,
                            message=(
                                f"Field '{fname}' has incompatible types from "
                                f"multiple bases: {types[i]} (from {sources[i][0]}) "
                                f"vs {types[j]} (from {sources[j][0]})"
                            ),
                            severity=1,
                            uri=uri_of.get(name, ""),
                        ))
    return diagnostics


def _check_leaf_completeness(classes: dict[str, ClassDef], dag: dict[str, list[str]], uri_of: dict[str, str] = None) -> list[Diagnostic]:
    """Leaf classes must implement all inherited fields (no undefined fields)."""
    diagnostics = []
    uri_of = uri_of or {}

    for name, cls in classes.items():
        if not is_leaf_class(name, dag):
            continue

        inherited = get_inherited_fields(name, classes, dag)
        for fname, fdef in inherited.items():
            if fname not in cls.fields:
                diagnostics.append(Diagnostic(
                    line=cls.line,
                    col=0,
                    end_line=cls.end_line,
                    end_col=0,
                    message=(
                        f"Leaf class '{name}' is missing field '{fname}' "
                        f"(inherited from ancestor, type: {fdef.type_info})"
                    ),
                    severity=1,
                    uri=uri_of.get(name, ""),
                ))
    return diagnostics


def _is_simple_pk_type(type_info: TypeInfo | None) -> bool:
    """pk field must be a simple scalar type (declared or inferred)."""
    if type_info is None or type_info.kind != "simple":
        return False
    # Declared type (str/int/...) or inferred string literal (raw keeps quotes)
    return type_info.raw in SIMPLE_PK_TYPES or type_info.raw.startswith(("'", '"'))


def _check_pk(classes: dict[str, ClassDef], dag: dict[str, list[str]], uri_of: dict[str, str] = None) -> list[Diagnostic]:
    """Validate pk declarations: target field must exist and be a simple type;
    pk values must be unique among derivations of the declaring class."""
    diagnostics = []
    uri_of = uri_of or {}

    for name, cls in classes.items():
        if not cls.pk_field:
            continue

        pk_name = cls.pk_field
        merged = {**get_inherited_fields(name, classes, dag), **cls.fields}
        fdef = merged.get(pk_name)

        if fdef is None:
            diagnostics.append(Diagnostic(
                line=cls.pk_line,
                col=cls.pk_col,
                end_line=cls.pk_line,
                end_col=cls.pk_col + len(f"pk: {pk_name}"),
                message=f"pk field '{pk_name}' does not exist in class '{name}' (own or inherited)",
                severity=1,
                uri=uri_of.get(name, ""),
            ))
            continue

        if not _is_simple_pk_type(fdef.type_info):
            diagnostics.append(Diagnostic(
                line=cls.pk_line,
                col=cls.pk_col,
                end_line=cls.pk_line,
                end_col=cls.pk_col + len(f"pk: {pk_name}"),
                message=(
                    f"pk field '{pk_name}' of class '{name}' must be a simple type "
                    f"({', '.join(sorted(SIMPLE_PK_TYPES))}), got: {fdef.type_info}"
                ),
                severity=1,
                uri=uri_of.get(name, ""),
            ))
            continue

        # Uniqueness: derivations that assign a value to the pk field
        seen: dict = {}
        for other_name, other_cls in classes.items():
            if other_name != name and name not in get_all_ancestors(other_name, dag):
                continue
            pk_def = other_cls.fields.get(pk_name)
            if not pk_def or not pk_def.has_value:
                continue
            value = _parse_value(pk_def.value_repr)
            if value in seen:
                diagnostics.append(Diagnostic(
                    line=pk_def.line,
                    col=pk_def.col,
                    end_line=pk_def.line,
                    end_col=pk_def.col + len(pk_name),
                    message=(
                        f"Duplicate pk value {pk_def.value_repr} for '{pk_name}': "
                        f"'{other_name}' conflicts with '{seen[value]}' (pk of {name})"
                    ),
                    severity=1,
                    uri=uri_of.get(other_name, ""),
                ))
            else:
                seen[value] = other_name

    return diagnostics
