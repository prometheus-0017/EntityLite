"""
Class-derivation Query Engine (no instance concept).

In this program there is NO "instance" concept: an OOP-style instance is
expressed as a *derivation* of a class. For example:

    class Person:
        name: str

    class Alice(Person):    # <- this derivation IS the entity
        name = 'Alice'

Loads all .ent files from a specified folder as source code of this grammar,
then supports a SQL-like query:

    Select * from <class> where <key> <oper> <value>

The query returns the specified class and ALL of its derivations (direct or
indirect) whose merged field value satisfies the condition.

Operators:
- =, ==            : exact match
- !=               : not equal
- contains         : string containment (required minimum)
- startswith       : string prefix
- endswith         : string suffix
- >, <, >=, <=     : numeric/string comparison

If <key> does not exist in <class> (own or inherited fields), a QueryError
is raised BEFORE any matching is executed.
"""

import os
import sys
import re
from parser import (
    parse_source,
    get_all_ancestors,
    get_inherited_fields,
    ClassDef,
    FieldDef,
    _parse_value,
)


OPERATORS = ('==', '!=', '>=', '<=', 'contains', 'startswith', 'endswith', '>', '<', '=')


class QueryError(Exception):
    """Query parsing or validation error (raised before execution)."""
    pass


class ClassQueryEngine:
    """SQL-like query engine over class-derivation entities."""

    def __init__(self):
        self.classes: dict[str, ClassDef] = {}
        self.dag: dict[str, list[str]] = {}

    def load_folder(self, folder_path: str):
        """Load all .ent files from a folder as grammar source code."""
        if not os.path.isdir(folder_path):
            raise FileNotFoundError(f"Folder not found: {folder_path}")

        for filename in sorted(os.listdir(folder_path)):
            if filename.endswith('.ent'):
                filepath = os.path.join(folder_path, filename)
                with open(filepath, 'r', encoding='utf-8') as f:
                    source = f.read()

                result = parse_source(source, source_file=filepath)

                # Merge classes (first definition wins)
                for name, cls in result.classes.items():
                    if name not in self.classes:
                        self.classes[name] = cls

        # Build DAG from merged classes
        self.dag = {
            name: [b for b in cls.bases if b in self.classes]
            for name, cls in self.classes.items()
        }

    # ---------- query parsing & validation (before execution) ----------

    def parse_query(self, query: str) -> tuple[str, str | None, str | None, object]:
        """Parse and validate a query. Raises QueryError before execution.

        Returns (class_name, key, oper, value); key/oper/value are None
        when there is no WHERE clause.
        """
        match = re.match(
            r'^\s*select\s+\*\s+from\s+(\w+)(?:\s+where\s+(.+?))?\s*$',
            query,
            re.IGNORECASE,
        )
        if not match:
            raise QueryError(
                f"Invalid query syntax: {query!r}\n"
                "Expected: Select * from <class> where <key> <oper> <value>"
            )

        class_name = match.group(1)
        where_clause = match.group(2)

        if class_name not in self.classes:
            raise QueryError(f"Class '{class_name}' not found")

        if where_clause is None:
            return class_name, None, None, None

        oper_pattern = '|'.join(re.escape(op) for op in OPERATORS)
        cond = re.match(
            rf'^(\w+)\s*({oper_pattern})\s*(.+)$',
            where_clause.strip(),
        )
        if not cond:
            raise QueryError(
                f"Invalid WHERE clause: {where_clause!r}\n"
                f"Expected: <key> <oper> <value>, oper in {OPERATORS}"
            )

        key, oper, value_str = cond.group(1), cond.group(2), cond.group(3).strip()

        # Key must exist in the class (own or inherited) BEFORE execution
        available = self._all_fields_of(class_name)
        if key not in available:
            raise QueryError(
                f"Key '{key}' does not exist in class '{class_name}'. "
                f"Available keys: {sorted(available)}"
            )

        return class_name, key, oper, _parse_value(value_str)

    # ---------- execution ----------

    def execute(self, query: str) -> list[dict]:
        """Execute a query, returning matched entities as dicts.

        Each result: {'name': class_name, 'bases': [...], 'fields': {...}}
        """
        class_name, key, oper, value = self.parse_query(query)

        results = []
        for candidate in self._class_and_derivatives(class_name):
            fields = self._merged_field_values(candidate)
            if key is not None and not self._matches(fields.get(key), oper, value):
                continue
            results.append({
                'name': candidate,
                'bases': self.classes[candidate].bases,
                'fields': fields,
            })
        return results

    def _class_and_derivatives(self, class_name: str) -> list[str]:
        """The class itself plus all classes derived from it (any depth)."""
        result = [class_name]
        for name in self.classes:
            if name != class_name and class_name in get_all_ancestors(name, self.dag):
                result.append(name)
        return result

    def _all_fields_of(self, class_name: str) -> dict[str, FieldDef]:
        """Own fields merged over inherited fields."""
        merged: dict[str, FieldDef] = {}
        merged.update(get_inherited_fields(class_name, self.classes, self.dag))
        merged.update(self.classes[class_name].fields)
        return merged

    def _merged_field_values(self, class_name: str) -> dict:
        """Field values merged along the inheritance chain.

        Fields declared but never assigned a value stay None.
        """
        values = {}
        for fname, fdef in self._all_fields_of(class_name).items():
            values[fname] = _parse_value(fdef.value_repr) if fdef.has_value else None
        return values

    @staticmethod
    def _matches(field_value, oper: str, value) -> bool:
        """Evaluate one condition against a field value."""
        if field_value is None:
            return False

        if oper in ('=', '=='):
            return field_value == value
        if oper == '!=':
            return field_value != value
        if oper == 'contains':
            return str(value) in str(field_value)
        if oper == 'startswith':
            return str(field_value).startswith(str(value))
        if oper == 'endswith':
            return str(field_value).endswith(str(value))

        # Ordering comparisons: only between compatible types
        try:
            if oper == '>':
                return field_value > value
            if oper == '<':
                return field_value < value
            if oper == '>=':
                return field_value >= value
            if oper == '<=':
                return field_value <= value
        except TypeError:
            return False

        return False


def main():
    """CLI entry point for the class-derivation query engine."""
    import argparse

    parser = argparse.ArgumentParser(
        description='Query class-derivation entities '
                    '(no instance concept: instances are class derivations)',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  %(prog)s examples/class_model "Select * from Person where name contains 'li'"
  %(prog)s examples/class_model "Select * from Employee where salary > 70000"
  %(prog)s examples/class_model "Select * from Person"
        """
    )
    parser.add_argument('folder', help='Folder containing .ent files')
    parser.add_argument('query', help="SQL-like query: Select * from <class> where <key> <oper> <value>")

    args = parser.parse_args()

    engine = ClassQueryEngine()
    engine.load_folder(args.folder)

    try:
        results = engine.execute(args.query)
    except QueryError as e:
        print(f"Query error: {e}", file=sys.stderr)
        sys.exit(1)

    print(f"Found {len(results)} matching class(es):\n")
    for r in results:
        bases = f"({', '.join(r['bases'])})" if r['bases'] else ""
        print(f"  class {r['name']}{bases}:")
        for fname, fvalue in r['fields'].items():
            print(f"      {fname} = {fvalue!r}")
        print()


if __name__ == '__main__':
    main()
