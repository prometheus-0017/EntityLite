"""
Extensible SQL Query Engine over class-derivation entities.

Parsing is delegated to sqlglot (a full SQL parser + optimizer), so the FULL
SQL grammar is accepted up-front -- every statement type parses into an AST.
Execution is dispatched through a pluggable statement-handler registry:
SELECT is handled out of the box, any other statement type (UPDATE, INSERT,
DELETE, ...) can be plugged in via `register_statement_handler`.

Design goals (all evaluation is done by US, not the framework):

1. Unlimited dotted paths.
   - FROM accepts `a.b.c. ... .Entity`: the SourceRegistry consumes the
     longest registered prefix and hands the remainder to a TableSource.
   - Columns accept `field.sub.sub. ...`: resolution walks nested dicts and
     dereferences pk-references across entities at any depth.

2. Pluggable FROM sources.
   - `TableSource` is the interface; `ClassDerivationSource` (the .ent class
     model) is the built-in implementation. Register more sources under any
     dotted prefix via `engine.sources.register(("db", "x"), source)`.

3. Injectable functions, including aggregates.
   - `engine.functions.register_scalar("rev", fn)` /
     `engine.functions.register_aggregate("median", fn)`.
   - Unknown function names parse fine (sqlglot -> Anonymous) and are looked
     up in the registry at evaluation time.

4. Self-evaluated predicates with operator overloading.
   - The WHERE/HAVING AST is walked by our own Evaluator; every operator is
     resolved through an `OperatorTable` keyed by sqlglot node class, so any
     operator can be overridden: `engine.operators.override(exp.EQ, fn)`.
   - Default implementations call the plain Python operators, so custom
     value types with `__eq__`/`__lt__`/... overloads work automatically.

5. Optimizer reuse: predicates are constant-folded/normalized through
   sqlglot's `simplify` before evaluation (e.g. `age > 10 + 5` -> `age > 15`).
"""

import os
import re
import sys
import operator
from abc import ABC, abstractmethod
from dataclasses import dataclass, field as dc_field
from functools import cmp_to_key
from typing import Any, Callable, Iterable, Optional

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError
from sqlglot.optimizer.simplify import simplify

from parser import (
    parse_source,
    get_all_ancestors,
    get_inherited_fields,
    get_pk_field,
    ClassDef,
    FieldDef,
    _parse_value,
)


class SQLQueryError(Exception):
    """Query parsing, validation, or evaluation error."""
    pass


class UnsupportedStatementError(SQLQueryError):
    """The statement parsed fine but no execution handler is registered."""
    pass


# ============ FROM sources: interface + registry ============

class TableSource(ABC):
    """Interface for anything that can appear in FROM.

    `path` is the dotted-name remainder after the registry stripped the
    prefix this source was registered under (unlimited segments).
    """

    @abstractmethod
    def rows(self, path: tuple[str, ...]) -> list[dict]:
        """Return the rows (dicts) for the table identified by `path`."""

    def dereference(self, value: Any) -> Optional[dict]:
        """Optionally resolve a field value (e.g. a pk reference) into a row.

        Used when a dotted column path continues past a scalar value.
        Return None if the value is not a reference this source understands.
        """
        return None


class SourceRegistry:
    """Maps dotted FROM prefixes to TableSource implementations.

    The longest registered prefix wins; the empty prefix is the default
    source. This is the extension point for "more kinds of FROM sources".
    """

    def __init__(self):
        self._sources: dict[tuple[str, ...], TableSource] = {}

    def register(self, prefix: tuple[str, ...] | str, source: TableSource):
        if isinstance(prefix, str):
            prefix = tuple(p for p in prefix.split(".") if p)
        self._sources[tuple(prefix)] = source

    def set_default(self, source: TableSource):
        self._sources[()] = source

    def resolve(self, path: tuple[str, ...]) -> tuple[TableSource, tuple[str, ...]]:
        """Find the source owning `path` by longest-prefix match."""
        for length in range(len(path), -1, -1):
            prefix = tuple(path[:length])
            if prefix in self._sources:
                return self._sources[prefix], tuple(path[length:])
        raise SQLQueryError(
            f"No source registered for table path '{'.'.join(path)}'. "
            f"Registered prefixes: {[('.'.join(p) or '<default>') for p in self._sources]}"
        )


class ClassDerivationSource(TableSource):
    """Built-in source backed by the .ent class-derivation model.

    A row is the merged field values of a class plus reserved keys:
    - 'entity': the class name
    - 'bases' : direct base class names
    """

    def __init__(self):
        self.classes: dict[str, ClassDef] = {}
        self.dag: dict[str, list[str]] = {}

    # ---- loading ----

    def load_folder(self, folder_path: str):
        if not os.path.isdir(folder_path):
            raise FileNotFoundError(f"Folder not found: {folder_path}")
        for filename in sorted(os.listdir(folder_path)):
            if filename.endswith('.ent'):
                filepath = os.path.join(folder_path, filename)
                with open(filepath, 'r', encoding='utf-8') as f:
                    self.load_source(f.read(), source_file=filepath)

    def load_source(self, source: str, source_file: str = ""):
        result = parse_source(source, source_file=source_file)
        for name, cls in result.classes.items():
            if name not in self.classes:
                self.classes[name] = cls
        self.dag = {
            name: [b for b in cls.bases if b in self.classes]
            for name, cls in self.classes.items()
        }

    # ---- TableSource interface ----

    def rows(self, path: tuple[str, ...]) -> list[dict]:
        if len(path) != 1:
            raise SQLQueryError(
                f"ClassDerivationSource expects a single class name, "
                f"got '{'.'.join(path)}'"
            )
        class_name = path[0]
        if class_name not in self.classes:
            raise SQLQueryError(f"Class '{class_name}' not found")
        return [self._row_of(name) for name in self._class_and_derivatives(class_name)]

    def dereference(self, value: Any) -> Optional[dict]:
        """Resolve a pk value (e.g. 'P001') into the row of the derivation
        that declares it, enabling unlimited dotted field paths."""
        if not isinstance(value, (str, int, float)):
            return None
        for name in self.classes:
            pk = get_pk_field(name, self.classes, self.dag)
            if not pk:
                continue
            fdef = self.classes[name].fields.get(pk)
            if fdef and fdef.has_value and _parse_value(fdef.value_repr) == value:
                return self._row_of(name)
        return None

    # ---- helpers ----

    def _class_and_derivatives(self, class_name: str) -> list[str]:
        result = [class_name]
        for name in self.classes:
            if name != class_name and class_name in get_all_ancestors(name, self.dag):
                result.append(name)
        return result

    def _all_fields_of(self, class_name: str) -> dict[str, FieldDef]:
        merged: dict[str, FieldDef] = {}
        merged.update(get_inherited_fields(class_name, self.classes, self.dag))
        merged.update(self.classes[class_name].fields)
        return merged

    def _row_of(self, class_name: str) -> dict:
        row = {
            'entity': class_name,
            'bases': list(self.classes[class_name].bases),
        }
        for fname, fdef in self._all_fields_of(class_name).items():
            row[fname] = _parse_value(fdef.value_repr) if fdef.has_value else None
        return row


# ============ Function registry (scalar + aggregate injection) ============

class FunctionRegistry:
    """Case-insensitive registry of scalar and aggregate functions.

    Scalar:    fn(*args) -> value
    Aggregate: fn(values: list) -> value  (values already collected per group)
    """

    def __init__(self):
        self._scalars: dict[str, Callable] = {}
        self._aggregates: dict[str, Callable] = {}
        self._install_builtins()

    def register_scalar(self, name: str, fn: Callable):
        self._scalars[name.lower()] = fn

    def register_aggregate(self, name: str, fn: Callable):
        self._aggregates[name.lower()] = fn

    def is_aggregate(self, name: str) -> bool:
        return name.lower() in self._aggregates

    def scalar(self, name: str) -> Optional[Callable]:
        return self._scalars.get(name.lower())

    def aggregate(self, name: str) -> Optional[Callable]:
        return self._aggregates.get(name.lower())

    def _install_builtins(self):
        s = self.register_scalar
        s("upper", lambda v: v.upper() if isinstance(v, str) else v)
        s("lower", lambda v: v.lower() if isinstance(v, str) else v)
        s("length", lambda v: len(v) if v is not None else None)
        s("abs", lambda v: abs(v) if v is not None else None)
        s("round", lambda v, n=0: round(v, int(n)) if v is not None else None)
        s("coalesce", lambda *a: next((x for x in a if x is not None), None))
        s("ifnull", lambda v, d: d if v is None else v)
        s("nullif", lambda a, b: None if a == b else a)
        s("concat", lambda *a: "".join("" if x is None else str(x) for x in a))
        s("substr", lambda v, start, ln=None:
            None if v is None else
            (str(v)[int(start) - 1:] if ln is None else str(v)[int(start) - 1:int(start) - 1 + int(ln)]))
        s("substring", self._scalars["substr"])

        a = self.register_aggregate
        a("count", lambda vs: sum(1 for v in vs if v is not None))
        a("sum", lambda vs: sum(_non_null(vs)) if _non_null(vs) else None)
        a("avg", lambda vs: (sum(_non_null(vs)) / len(_non_null(vs))) if _non_null(vs) else None)
        a("min", lambda vs: min(_non_null(vs)) if _non_null(vs) else None)
        a("max", lambda vs: max(_non_null(vs)) if _non_null(vs) else None)


def _non_null(values: list) -> list:
    return [v for v in values if v is not None]


# ============ Operator table (overridable => operator overloading) ============

def _guarded(op: Callable) -> Callable:
    """SQL-style comparison: any NULL operand -> no match."""
    def apply(a, b):
        if a is None or b is None:
            return False
        return op(a, b)
    return apply


def _arith(op: Callable) -> Callable:
    """NULL-propagating arithmetic."""
    def apply(a, b):
        if a is None or b is None:
            return None
        return op(a, b)
    return apply


def _like(value, pattern, flags=0) -> bool:
    if value is None or pattern is None:
        return False
    regex = re.escape(str(pattern)).replace(r"%", ".*").replace(r"_", ".")
    return re.fullmatch(regex, str(value), flags) is not None


class OperatorTable:
    """Maps sqlglot operator node classes to Python callables.

    Defaults delegate to the plain Python operators, so custom value types
    with overloaded `__eq__`/`__lt__`/`__add__`/... just work. Any entry can
    be replaced via `override(exp.GT, fn)` to change operator semantics.
    """

    def __init__(self):
        self._table: dict[type, Callable] = {
            # comparisons (guarded against NULL, SQL-style)
            exp.EQ: _guarded(operator.eq),
            exp.NEQ: _guarded(operator.ne),
            exp.GT: _guarded(operator.gt),
            exp.GTE: _guarded(operator.ge),
            exp.LT: _guarded(operator.lt),
            exp.LTE: _guarded(operator.le),
            # arithmetic (NULL-propagating)
            exp.Add: _arith(operator.add),
            exp.Sub: _arith(operator.sub),
            exp.Mul: _arith(operator.mul),
            exp.Div: _arith(operator.truediv),
            exp.Mod: _arith(operator.mod),
            # string / set predicates
            exp.Like: _like,
            exp.ILike: lambda v, p: _like(v, p, re.IGNORECASE),
            exp.In: lambda v, items: v is not None and v in items,
            exp.Between: lambda v, lo, hi: v is not None and lo <= v <= hi,
            exp.Is: lambda a, b: a is b if b is None else a == b,
            # unary
            exp.Not: lambda v: not v,
            exp.Neg: lambda v: None if v is None else -v,
        }

    def override(self, node_cls: type, fn: Callable):
        self._table[node_cls] = fn

    def get(self, node_cls: type) -> Optional[Callable]:
        return self._table.get(node_cls)

    def apply(self, node_cls: type, *args):
        fn = self._table.get(node_cls)
        if fn is None:
            raise SQLQueryError(f"No operator implementation for {node_cls.__name__}")
        return fn(*args)


# ============ Expression evaluation (ours, not the framework's) ============

@dataclass
class EvalContext:
    """Evaluation context for one row (or one group of rows)."""
    row: dict
    rows: Optional[list[dict]] = None          # group rows, for aggregates
    names: set = dc_field(default_factory=set)  # table name/alias prefixes
    source: Optional[TableSource] = None


def _column_path(node: exp.Expression) -> list[str]:
    """Flatten a Column / Dot chain into its full dotted path (unlimited)."""
    if isinstance(node, exp.Dot):
        parts: list[str] = []
        for sub in node.flatten():
            parts.extend(_column_path(sub))
        return parts
    if isinstance(node, exp.Column):
        return [p.name for p in node.parts]
    if isinstance(node, exp.Identifier):
        return [node.name]
    raise SQLQueryError(f"Cannot use {node.sql()!r} as a column reference")


def _table_path(table: exp.Table) -> tuple[str, ...]:
    """Flatten a (possibly unlimited-dotted) table name into path segments."""
    parts: list[str] = []
    for p in table.parts:
        if isinstance(p, exp.Identifier):
            parts.append(p.name)
        else:
            parts.extend(_column_path(p))
    return tuple(parts)


def _func_call_args(node: exp.Func) -> list[exp.Expression]:
    """Collect the argument expressions of a function node in order."""
    if isinstance(node, exp.Anonymous):
        return list(node.expressions)
    args: list[exp.Expression] = []
    for key in node.arg_types:
        value = node.args.get(key)
        if isinstance(value, exp.Expression):
            args.append(value)
        elif isinstance(value, list):
            args.extend(v for v in value if isinstance(v, exp.Expression))
    return args


def _func_name(node: exp.Func) -> str:
    if isinstance(node, exp.Anonymous):
        return node.name.lower()
    return node.sql_name().lower()


class Evaluator:
    """Walks sqlglot expression ASTs and evaluates them against rows."""

    def __init__(self, engine: "SQLEngine"):
        self.engine = engine

    # ---- entry point ----

    def eval(self, node: exp.Expression, ctx: EvalContext) -> Any:
        # literals
        if isinstance(node, exp.Literal):
            if node.is_string:
                return node.this
            text = node.this
            return float(text) if "." in text or "e" in text.lower() else int(text)
        if isinstance(node, exp.Boolean):
            return node.this
        if isinstance(node, exp.Null):
            return None
        if isinstance(node, exp.Paren):
            return self.eval(node.this, ctx)
        if isinstance(node, exp.Alias):
            return self.eval(node.this, ctx)

        # columns: unlimited dotted paths
        if isinstance(node, (exp.Column, exp.Dot)):
            return self.resolve_column(_column_path(node), ctx)

        # logical connectors (short-circuit; kept out of OperatorTable on purpose)
        if isinstance(node, exp.And):
            return bool(self.eval(node.this, ctx)) and bool(self.eval(node.expression, ctx))
        if isinstance(node, exp.Or):
            return bool(self.eval(node.this, ctx)) or bool(self.eval(node.expression, ctx))
        if isinstance(node, exp.Not):
            return self.engine.operators.apply(exp.Not, self.eval(node.this, ctx))
        if isinstance(node, exp.Neg):
            return self.engine.operators.apply(exp.Neg, self.eval(node.this, ctx))

        # special predicates
        if isinstance(node, exp.In):
            return self._eval_in(node, ctx)
        if isinstance(node, exp.Between):
            return self.engine.operators.apply(
                exp.Between,
                self.eval(node.this, ctx),
                self.eval(node.args["low"], ctx),
                self.eval(node.args["high"], ctx),
            )
        if isinstance(node, exp.Is):
            return self.engine.operators.apply(
                exp.Is, self.eval(node.this, ctx), self.eval(node.expression, ctx))
        if isinstance(node, exp.Case):
            return self._eval_case(node, ctx)
        if isinstance(node, exp.Cast):
            return self._eval_cast(node, ctx)

        # scalar subquery
        if isinstance(node, exp.Subquery):
            values = self._subquery_values(node.this)
            return values[0] if values else None

        # functions (scalar + aggregate), including injected ones
        if isinstance(node, exp.Func):
            return self._eval_func(node, ctx)

        # generic binary operators through the (overridable) operator table
        if isinstance(node, exp.Binary):
            op = self.engine.operators.get(type(node))
            if op is not None:
                return op(self.eval(node.this, ctx), self.eval(node.expression, ctx))

        raise SQLQueryError(f"Unsupported expression: {node.sql()!r} ({type(node).__name__})")

    # ---- column resolution with pk dereferencing ----

    def resolve_column(self, path: list[str], ctx: EvalContext) -> Any:
        # Strip a leading table qualifier (possibly multi-segment) if present
        for k in range(len(path) - 1, 0, -1):
            if ".".join(path[:k]) in ctx.names:
                path = path[k:]
                break

        row = ctx.row
        if path[0] not in row:
            raise SQLQueryError(
                f"Unknown column '{'.'.join(path)}'. "
                f"Available columns: {sorted(row.keys())}"
            )

        current: Any = row
        for i, seg in enumerate(path):
            if isinstance(current, dict):
                if seg not in current:
                    return None
                current = current[seg]
                continue
            # scalar mid-path: try dereferencing (pk reference -> entity row)
            deref = ctx.source.dereference(current) if ctx.source else None
            if deref is None or seg not in deref:
                return None
            current = deref[seg]
        return current

    # ---- helpers ----

    def _eval_in(self, node: exp.In, ctx: EvalContext) -> Any:
        value = self.eval(node.this, ctx)
        query = node.args.get("query")
        if query is not None:
            inner = query.this if isinstance(query, exp.Subquery) else query
            items = self._subquery_values(inner)
        else:
            items = [self.eval(e, ctx) for e in node.expressions]
        return self.engine.operators.apply(exp.In, value, items)

    def _eval_case(self, node: exp.Case, ctx: EvalContext) -> Any:
        operand = node.this
        for cond in node.args.get("ifs", []):
            test = cond.this
            if operand is not None:
                matched = self.eval(operand, ctx) == self.eval(test, ctx)
            else:
                matched = bool(self.eval(test, ctx))
            if matched:
                return self.eval(cond.args["true"], ctx)
        default = node.args.get("default")
        return self.eval(default, ctx) if default is not None else None

    def _eval_cast(self, node: exp.Cast, ctx: EvalContext) -> Any:
        value = self.eval(node.this, ctx)
        if value is None:
            return None
        target = node.to.this
        if target in (exp.DataType.Type.INT, exp.DataType.Type.BIGINT):
            return int(value)
        if target in (exp.DataType.Type.FLOAT, exp.DataType.Type.DOUBLE, exp.DataType.Type.DECIMAL):
            return float(value)
        if target in (exp.DataType.Type.TEXT, exp.DataType.Type.VARCHAR, exp.DataType.Type.CHAR):
            return str(value)
        if target == exp.DataType.Type.BOOLEAN:
            return bool(value)
        return value

    def _subquery_values(self, select: exp.Expression) -> list:
        results = self.engine._dispatch(select)
        return [next(iter(r.values())) for r in results] if results else []

    def _eval_func(self, node: exp.Func, ctx: EvalContext) -> Any:
        name = _func_name(node)
        arg_nodes = _func_call_args(node)

        if self.engine.functions.is_aggregate(name):
            if ctx.rows is None:
                raise SQLQueryError(
                    f"Aggregate function '{name}' used outside an aggregation context")
            fn = self.engine.functions.aggregate(name)
            # count(*) counts rows; otherwise collect the arg per group row
            if arg_nodes and isinstance(arg_nodes[0], exp.Star):
                values = [1] * len(ctx.rows)
            elif arg_nodes:
                values = [
                    self.eval(arg_nodes[0], EvalContext(row=r, names=ctx.names, source=ctx.source))
                    for r in ctx.rows
                ]
            else:
                values = [1] * len(ctx.rows)
            return fn(values)

        fn = self.engine.functions.scalar(name)
        if fn is None:
            raise SQLQueryError(
                f"Unknown function '{name}'. Register it via "
                f"engine.functions.register_scalar/register_aggregate.")
        args = [self.eval(a, ctx) for a in arg_nodes]
        return fn(*args)


# ============ The engine ============

class SQLEngine:
    """Extensible SQL engine: full grammar via sqlglot, execution via plugins.

    Extension points:
    - engine.sources    : SourceRegistry  (FROM sources, dotted prefixes)
    - engine.functions  : FunctionRegistry (scalar + aggregate injection)
    - engine.operators  : OperatorTable    (operator overriding/overloading)
    - engine.register_statement_handler(exp.Update, fn) : other statements
    """

    def __init__(self, dialect: str | None = None):
        self.dialect = dialect
        self.sources = SourceRegistry()
        self.functions = FunctionRegistry()
        self.operators = OperatorTable()
        self.evaluator = Evaluator(self)
        # Every statement type parses; execution is dispatched here.
        self._statement_handlers: dict[type, Callable[[exp.Expression], list[dict]]] = {
            exp.Select: self._execute_select,
        }

    # ---- statement handler injection ----

    def register_statement_handler(self, node_cls: type, handler: Callable):
        """Plug in execution for any statement type (UPDATE/INSERT/...)."""
        self._statement_handlers[node_cls] = handler

    # ---- entry point ----

    def execute(self, sql: str) -> list[dict]:
        try:
            statement = sqlglot.parse_one(sql, read=self.dialect)
        except ParseError as e:
            raise SQLQueryError(f"SQL syntax error: {e}") from e
        return self._dispatch(statement)

    def _dispatch(self, statement: exp.Expression) -> list[dict]:
        for cls in type(statement).__mro__:
            handler = self._statement_handlers.get(cls)
            if handler is not None:
                return handler(statement)
        raise UnsupportedStatementError(
            f"Statement '{type(statement).__name__}' parsed successfully but has "
            f"no execution handler. Register one via "
            f"engine.register_statement_handler(exp.{type(statement).__name__}, fn)."
        )

    # ---- SELECT execution ----

    def _execute_select(self, select: exp.Select) -> list[dict]:
        # FROM: resolve rows through the source registry (unlimited dots)
        from_clause = select.args.get("from") or select.args.get("from_")
        names: set[str] = set()
        source: Optional[TableSource] = None
        if from_clause is None:
            rows = [{}]
        else:
            table = from_clause.this
            if not isinstance(table, exp.Table):
                raise SQLQueryError(
                    f"Unsupported FROM source: {table.sql()!r}. "
                    f"Implement a TableSource and register it in engine.sources.")
            if select.args.get("joins"):
                raise UnsupportedStatementError(
                    "JOIN is not implemented yet; register additional sources "
                    "or a custom Select handler instead.")
            path = _table_path(table)
            source, remainder = self.sources.resolve(path)
            rows = source.rows(remainder)
            names.update({".".join(path), path[-1]})
            if table.alias:
                names.add(table.alias)

        # WHERE: constant-fold via sqlglot's optimizer, then evaluate ourselves
        where = select.args.get("where")
        if where is not None:
            condition = simplify(where.this.copy())
            rows = [
                r for r in rows
                if self.evaluator.eval(
                    condition, EvalContext(row=r, names=names, source=source))
            ]

        group = select.args.get("group")
        having = select.args.get("having")
        projections = list(select.expressions)
        aggregated = (
            group is not None
            or having is not None
            or any(self._contains_aggregate(p) for p in projections)
        )

        # Build (projected_row, order_ctx) pairs
        results: list[tuple[dict, EvalContext]] = []
        if aggregated:
            groups = self._group_rows(rows, group, names, source)
            for group_rows in groups:
                ctx = EvalContext(
                    row=group_rows[0] if group_rows else {},
                    rows=group_rows, names=names, source=source)
                if having is not None and not self.evaluator.eval(
                        simplify(having.this.copy()), ctx):
                    continue
                results.append((self._project(projections, ctx), ctx))
        else:
            for r in rows:
                ctx = EvalContext(row=r, names=names, source=source)
                results.append((self._project(projections, ctx), ctx))

        # DISTINCT
        if select.args.get("distinct"):
            seen, unique = set(), []
            for projected, ctx in results:
                key = tuple((k, repr(v)) for k, v in projected.items())
                if key not in seen:
                    seen.add(key)
                    unique.append((projected, ctx))
            results = unique

        # ORDER BY
        order = select.args.get("order")
        if order is not None:
            results = self._order(results, order.expressions)

        # LIMIT / OFFSET
        offset_node = select.args.get("offset")
        limit_node = select.args.get("limit")
        output = [projected for projected, _ in results]
        if offset_node is not None:
            output = output[int(offset_node.expression.this):]
        if limit_node is not None:
            output = output[:int(limit_node.expression.this)]
        return output

    # ---- SELECT helpers ----

    def _contains_aggregate(self, node: exp.Expression) -> bool:
        for sub in node.walk():
            if isinstance(sub, exp.Func) and self.functions.is_aggregate(_func_name(sub)):
                return True
        return False

    def _group_rows(self, rows, group, names, source) -> list[list[dict]]:
        if group is None:
            return [rows]
        buckets: dict[tuple, list[dict]] = {}
        for r in rows:
            ctx = EvalContext(row=r, names=names, source=source)
            key = tuple(repr(self.evaluator.eval(e, ctx)) for e in group.expressions)
            buckets.setdefault(key, []).append(r)
        return list(buckets.values())

    def _project(self, projections, ctx: EvalContext) -> dict:
        projected: dict[str, Any] = {}
        for p in projections:
            if isinstance(p, exp.Star):
                for k, v in ctx.row.items():
                    projected[k] = v
                continue
            if isinstance(p, exp.Column) and isinstance(p.this, exp.Star):
                for k, v in ctx.row.items():  # qualified star: t.*
                    projected[k] = v
                continue
            name = p.alias if isinstance(p, exp.Alias) else p.sql()
            projected[name] = self.evaluator.eval(p, ctx)
        return projected

    def _order(self, results, ordered_exprs):
        def value_of(item, ordered: exp.Ordered):
            projected, ctx = item
            expr = ordered.this
            # prefer projected output (supports ordering by alias)
            if isinstance(expr, exp.Column) and expr.name in projected:
                return projected[expr.name]
            if expr.sql() in projected:
                return projected[expr.sql()]
            return self.evaluator.eval(expr, ctx)

        def compare(a, b):
            for ordered in ordered_exprs:
                va, vb = value_of(a, ordered), value_of(b, ordered)
                if va == vb:
                    continue
                # NULLs sort last (ascending)
                if va is None:
                    result = 1
                elif vb is None:
                    result = -1
                else:
                    try:
                        result = -1 if va < vb else 1
                    except TypeError:
                        result = -1 if str(va) < str(vb) else 1
                if ordered.args.get("desc"):
                    result = -result
                return result
            return 0

        return sorted(results, key=cmp_to_key(compare))


# ============ Convenience constructor ============

def create_engine(folder: str | None = None, source_text: str | None = None) -> SQLEngine:
    """Create an engine with a ClassDerivationSource as the default source."""
    entity_source = ClassDerivationSource()
    if folder:
        entity_source.load_folder(folder)
    if source_text:
        entity_source.load_source(source_text)
    engine = SQLEngine()
    engine.sources.set_default(entity_source)
    return engine


# ============ CLI ============

def main():
    import argparse
    import json

    arg_parser = argparse.ArgumentParser(
        description='Extensible SQL engine over class-derivation entities',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  %(prog)s examples/class_model "select * from Person where age > 25"
  %(prog)s examples/class_model "select upper(name) as n, salary from Employee order by salary desc"
  %(prog)s examples/class_model "select department, count(*) as c, avg(salary) from Employee where salary is not null group by department"
        """
    )
    arg_parser.add_argument('folder', help='Folder containing .ent files')
    arg_parser.add_argument('query', help='SQL query')
    args = arg_parser.parse_args()

    engine = create_engine(folder=args.folder)
    try:
        results = engine.execute(args.query)
    except SQLQueryError as e:
        print(f"Query error: {e}", file=sys.stderr)
        sys.exit(1)

    print(f"{len(results)} row(s):\n")
    for row in results:
        print(" ", json.dumps(row, ensure_ascii=False, default=str))


if __name__ == '__main__':
    main()
