"""A small evaluator for the Excel formulas IdeaStress writes into its model workbook.

It understands the subset the exporter uses: numbers, "strings", A1 references and ranges (also
on other sheets), defined names, + - * / ^ &, comparisons, and the functions IF, AND, OR, NOT,
MIN, MAX, SUM, ROUND, ROUNDUP, ISNUMBER and ABS. IF is lazy, like Excel's.

The exporter uses it to store cached values next to each formula, so viewers that do not
recalculate (previews, pandas) still show numbers, and the tests use it to check that the
workbook's formulas reproduce the Python engine to the cent.
"""

from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Dict, List, Optional, Tuple

_TOKEN_RE = re.compile(
    r"""
    (?P<ws>\s+)
  | (?P<string>"(?:[^"]|"")*")
  | (?P<number>\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)
  | (?P<sheetref>(?:'[^']+'|[A-Za-z_][A-Za-z0-9_]*)!\$?[A-Z]{1,3}\$?\d+(?::\$?[A-Z]{1,3}\$?\d+)?)
  | (?P<ref>\$?[A-Z]{1,3}\$?\d+(?::\$?[A-Z]{1,3}\$?\d+)?(?![A-Za-z0-9_(]))
  | (?P<name>[A-Za-z_][A-Za-z0-9_.]*)
  | (?P<op><=|>=|<>|[-+*/^&=<>(),])
    """,
    re.VERBOSE,
)


class FormulaError(Exception):
    """The formula uses syntax or a function this evaluator does not support."""


class XlError(str):
    """An Excel error value such as #DIV/0!; it propagates through arithmetic."""


DIV0 = XlError("#DIV/0!")
VALUE = XlError("#VALUE!")


def tokenize(formula: str) -> List[Tuple[str, str]]:
    text = formula[1:] if formula.startswith("=") else formula
    pos, out = 0, []
    while pos < len(text):
        m = _TOKEN_RE.match(text, pos)
        if not m:
            raise FormulaError(f"Cannot parse {text[pos:pos + 20]!r} in {formula!r}")
        pos = m.end()
        kind = m.lastgroup
        if kind != "ws":
            out.append((kind, m.group(kind)))
    return out


class _Parser:
    def __init__(self, tokens: List[Tuple[str, str]]):
        self.t = tokens
        self.i = 0

    def peek(self) -> Optional[Tuple[str, str]]:
        return self.t[self.i] if self.i < len(self.t) else None

    def take(self, value: Optional[str] = None) -> Tuple[str, str]:
        tok = self.peek()
        if tok is None or (value is not None and tok[1] != value):
            raise FormulaError(f"Expected {value or 'a token'}, got {tok}")
        self.i += 1
        return tok

    def parse(self):
        node = self.comparison()
        if self.peek() is not None:
            raise FormulaError(f"Unexpected {self.peek()}")
        return node

    def _binary(self, ops, sub):
        node = sub()
        while self.peek() and self.peek()[0] == "op" and self.peek()[1] in ops:
            op = self.take()[1]
            node = ("bin", op, node, sub())
        return node

    def comparison(self):
        return self._binary({"=", "<>", "<", ">", "<=", ">="}, self.concat)

    def concat(self):
        return self._binary({"&"}, self.additive)

    def additive(self):
        return self._binary({"+", "-"}, self.term)

    def term(self):
        return self._binary({"*", "/"}, self.power)

    def power(self):
        return self._binary({"^"}, self.unary)

    def unary(self):
        tok = self.peek()
        if tok and tok[0] == "op" and tok[1] in "+-":
            self.take()
            return ("neg", self.unary()) if tok[1] == "-" else self.unary()
        return self.primary()

    def primary(self):
        tok = self.take()
        kind, val = tok
        if kind == "number":
            return ("num", float(val))
        if kind == "string":
            return ("str", val[1:-1].replace('""', '"'))
        if kind in ("ref", "sheetref"):
            return ("ref", val)
        if kind == "name":
            nxt = self.peek()
            if nxt == ("op", "("):
                self.take("(")
                args = []
                if self.peek() != ("op", ")"):
                    args.append(self.comparison())
                    while self.peek() == ("op", ","):
                        self.take(",")
                        args.append(self.comparison())
                self.take(")")
                return ("call", val.upper(), args)
            if val.upper() in ("TRUE", "FALSE"):
                return ("bool", val.upper() == "TRUE")
            return ("name", val)
        if tok == ("op", "("):
            node = self.comparison()
            self.take(")")
            return node
        raise FormulaError(f"Unexpected token {tok}")


def col_to_index(col: str) -> int:
    n = 0
    for ch in col:
        n = n * 26 + (ord(ch) - 64)
    return n


def index_to_col(n: int) -> str:
    s = ""
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def split_ref(ref: str) -> Tuple[str, int]:
    m = re.fullmatch(r"\$?([A-Z]{1,3})\$?(\d+)", ref)
    if not m:
        raise FormulaError(f"Bad cell reference {ref!r}")
    return m.group(1), int(m.group(2))


def excel_round(x: float, digits: int, up: bool = False) -> float:
    d = Decimal(repr(float(x)))
    q = Decimal(1).scaleb(-int(digits))
    if up:
        mag = abs(d)
        r = mag.quantize(q, rounding="ROUND_UP")
        return float(r if d >= 0 else -r)
    return float(d.quantize(q, rounding=ROUND_HALF_UP))


def _num(v: Any) -> Any:
    if isinstance(v, XlError):
        return v
    if v is None:
        return 0.0
    if isinstance(v, bool):
        return 1.0 if v else 0.0
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return float(v)
    except (TypeError, ValueError):
        return VALUE


def _rank(v: Any) -> int:
    if isinstance(v, bool):
        return 2
    if isinstance(v, str):
        return 1
    return 0


def _compare(op: str, a: Any, b: Any) -> bool:
    a = 0.0 if a is None else a
    b = 0.0 if b is None else b
    if _rank(a) != _rank(b):
        ka, kb = _rank(a), _rank(b)
    else:
        ka, kb = (a.lower(), b.lower()) if isinstance(a, str) else (a, b)
    return {"=": ka == kb, "<>": ka != kb, "<": ka < kb, ">": ka > kb, "<=": ka <= kb, ">=": ka >= kb}[op]


class Workbook:
    """Cells per sheet ({"A1": value or "=formula"}) plus defined names ({"Price": ("Assumptions", "B5")})."""

    def __init__(self, sheets: Dict[str, Dict[str, Any]], names: Optional[Dict[str, Tuple[str, str]]] = None):
        self.sheets = sheets
        self.names = names or {}
        self._cache: Dict[Tuple[str, str], Any] = {}
        self._ast: Dict[str, Any] = {}

    def value(self, sheet: str, ref: str) -> Any:
        key = (sheet, ref.replace("$", ""))
        if key in self._cache:
            return self._cache[key]
        raw = self.sheets.get(sheet, {}).get(key[1])
        if isinstance(raw, str) and raw.startswith("="):
            ast = self._ast.get(raw)
            if ast is None:
                ast = self._ast[raw] = _Parser(tokenize(raw)).parse()
            result = self._eval(ast, sheet)
            if isinstance(result, list):
                result = VALUE
        else:
            result = raw
        self._cache[key] = result
        return result

    def _resolve(self, ref: str, sheet: str) -> Tuple[str, str]:
        if "!" in ref:
            sh, cell = ref.rsplit("!", 1)
            return sh.strip("'"), cell
        return sheet, ref

    def _ref(self, ref: str, sheet: str) -> Any:
        sh, cell = self._resolve(ref, sheet)
        if ":" in cell:
            a, b = cell.split(":")
            ca, ra = split_ref(a)
            cb, rb = split_ref(b)
            return [
                self.value(sh, f"{index_to_col(c)}{r}")
                for r in range(min(ra, rb), max(ra, rb) + 1)
                for c in range(min(col_to_index(ca), col_to_index(cb)), max(col_to_index(ca), col_to_index(cb)) + 1)
            ]
        return self.value(sh, cell)

    def _eval(self, node, sheet: str) -> Any:
        kind = node[0]
        if kind in ("num", "str", "bool"):
            return node[1]
        if kind == "ref":
            return self._ref(node[1], sheet)
        if kind == "name":
            if node[1] not in self.names:
                raise FormulaError(f"Unknown name {node[1]!r}")
            sh, cell = self.names[node[1]]
            return self.value(sh, cell)
        if kind == "neg":
            v = _num(self._eval(node[1], sheet))
            return v if isinstance(v, XlError) else -v
        if kind == "bin":
            _, op, left, right = node
            a, b = self._eval(left, sheet), self._eval(right, sheet)
            for v in (a, b):
                if isinstance(v, XlError):
                    return v
            if op in ("=", "<>", "<", ">", "<=", ">="):
                return _compare(op, a, b)
            if op == "&":
                return f"{'' if a is None else a}{'' if b is None else b}"
            a, b = _num(a), _num(b)
            for v in (a, b):
                if isinstance(v, XlError):
                    return v
            if op == "+":
                return a + b
            if op == "-":
                return a - b
            if op == "*":
                return a * b
            if op == "/":
                return DIV0 if b == 0 else a / b
            if op == "^":
                return a ** b
        if kind == "call":
            return self._call(node[1], node[2], sheet)
        raise FormulaError(f"Cannot evaluate {node!r}")

    def _flat(self, args, sheet) -> List[Any]:
        out: List[Any] = []
        for a in args:
            v = self._eval(a, sheet)
            out.extend(v if isinstance(v, list) else [v])
        return out

    def _call(self, fn: str, args, sheet: str) -> Any:
        if fn == "IF":
            cond = self._eval(args[0], sheet)
            if isinstance(cond, XlError):
                return cond
            truthy = bool(_num(cond)) if not isinstance(cond, str) else bool(cond)
            if truthy:
                return self._eval(args[1], sheet) if len(args) > 1 else True
            return self._eval(args[2], sheet) if len(args) > 2 else False
        if fn == "ISNUMBER":
            v = self._eval(args[0], sheet)
            return isinstance(v, (int, float)) and not isinstance(v, bool)
        if fn in ("AND", "OR", "NOT"):
            vals = [self._eval(a, sheet) for a in args]
            for v in vals:
                if isinstance(v, XlError):
                    return v
            bools = [bool(_num(v)) for v in vals]
            return all(bools) if fn == "AND" else any(bools) if fn == "OR" else not bools[0]
        values = self._flat(args, sheet)
        for v in values:
            if isinstance(v, XlError):
                return v
        if fn in ("MIN", "MAX", "SUM"):
            nums = [float(v) for v in values if isinstance(v, (int, float)) and not isinstance(v, bool)]
            if fn == "SUM":
                return sum(nums)
            return (min(nums) if fn == "MIN" else max(nums)) if nums else 0.0
        if fn in ("ROUND", "ROUNDUP"):
            x, d = _num(values[0]), _num(values[1]) if len(values) > 1 else 0.0
            if isinstance(x, XlError) or isinstance(d, XlError):
                return VALUE
            return excel_round(x, int(d), up=(fn == "ROUNDUP"))
        if fn == "ABS":
            x = _num(values[0])
            return x if isinstance(x, XlError) else abs(x)
        raise FormulaError(f"Unsupported function {fn}")


__all__ = ["Workbook", "FormulaError", "XlError", "tokenize", "index_to_col", "col_to_index", "excel_round"]
