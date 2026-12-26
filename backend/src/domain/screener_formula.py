"""Safe AST-based ``Decimal`` formula engine for the QUIK screener (Stage 22-2A).

Design invariants:

- Never uses ``eval``/``exec``/``compile``: a hand-written tokenizer + recursive
  descent parser builds a tiny closed AST (no calls, no attribute access, no
  subscripts, no lambdas).
- All arithmetic uses Python :class:`decimal.Decimal` — floats are rejected and
  never enter the computation.
- Unknown identifiers, function calls, attribute access and malformed syntax
  raise :class:`ScreenerFormulaError` (routers translate it to HTTP 422).
- Safety caps: expression length ``<= 512``, AST nodes ``<= 64``, nesting depth
  ``<= 10``.
- Missing/``null`` fields propagate as an *unknown* value: every comparison
  involving a missing operand evaluates to ``False`` (never raises), boolean
  logic follows three-valued Kleene rules, and any runtime ``Decimal`` error
  (including division by zero) degrades to *unknown* instead of crashing.
"""

from __future__ import annotations

import logging
import operator
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal, DecimalException
from typing import Any, Final, Literal

logger = logging.getLogger(__name__)

MAX_EXPRESSION_LENGTH: Final = 512
MAX_AST_NODES: Final = 64
MAX_NESTING_DEPTH: Final = 10
MAX_STRING_LITERAL_LENGTH: Final = 128

ScreenerTone = Literal["positive", "negative", "warning", "accent", "neutral"]
SCREENER_TONES: Final[tuple[ScreenerTone, ...]] = (
    "positive",
    "negative",
    "warning",
    "accent",
    "neutral",
)


class ScreenerFormulaError(ValueError):
    """Raised when a screener formula is malformed, unsafe, or references unknowns."""


# Allowlisted numeric fields mirroring ``ScreenerRow`` (Decimal/int -> Decimal).
SCREENER_NUMERIC_FIELDS: Final[frozenset[str]] = frozenset(
    {
        "last_price",
        "change_pct",
        "turnover_rub",
        "volume",
        "spread_bps",
        "rvol",
        "vwap_dist_pct",
        "ytm_pct",
        "price_limit_up",
        "price_limit_down",
        "open_interest",
        "open_interest_delta",
        "dlong",
        "dshort",
    }
)

# Allowlisted string fields mirroring ``ScreenerRow``.
SCREENER_STRING_FIELDS: Final[frozenset[str]] = frozenset(
    {
        "ticker",
        "name",
        "asset_class",
        "board",
        "regime",
        "orb_signal",
        "trading_status",
    }
)

SCREENER_FIELD_ALIASES: Final[dict[str, str]] = {
    "price": "last_price",
    "delta_open_interest": "open_interest_delta",
}

SCREENER_FORMULA_FIELDS: Final[frozenset[str]] = (
    SCREENER_NUMERIC_FIELDS | SCREENER_STRING_FIELDS | frozenset(SCREENER_FIELD_ALIASES)
)

SCREENER_TARGET_COLUMNS: Final[frozenset[str]] = frozenset(
    {"*"} | SCREENER_NUMERIC_FIELDS | SCREENER_STRING_FIELDS
)


def canonical_field_name(name: str) -> str:
    """Return the canonical ``ScreenerRow`` attribute name for an allowlisted field."""
    clean = name.strip()
    mapped = SCREENER_FIELD_ALIASES.get(clean, clean)
    if mapped not in SCREENER_NUMERIC_FIELDS and mapped not in SCREENER_STRING_FIELDS:
        raise ScreenerFormulaError(f"Unknown screener field: {clean}")
    return mapped


def normalize_target_column(value: str) -> str:
    """Validate a conditional-formatting target column (``*`` or allowlisted field)."""
    clean = value.strip()
    if clean == "*":
        return "*"
    try:
        return canonical_field_name(clean.lower())
    except ScreenerFormulaError:
        raise ScreenerFormulaError(
            f"Unsupported format target column: {clean!r} (use '*' or an allowlisted field)."
        ) from None


# ---------------------------------------------------------------------------
# Tokens
# ---------------------------------------------------------------------------

_NUMBER = "NUMBER"
_STRING = "STRING"
_IDENT = "IDENT"
_OP = "OP"
_LPAREN = "LPAREN"
_RPAREN = "RPAREN"
_EOF = "EOF"

_KEYWORDS: Final[frozenset[str]] = frozenset({"AND", "OR", "NOT"})
_TWO_CHAR_OPS: Final[frozenset[str]] = frozenset({"==", "!=", "<=", ">="})
_ONE_CHAR_OPS: Final[frozenset[str]] = frozenset({"+", "-", "*", "/", "<", ">"})


@dataclass(frozen=True)
class _Token:
    kind: str
    value: str
    pos: int


def _tokenize(expr: str) -> list[_Token]:
    tokens: list[_Token] = []
    index = 0
    length = len(expr)
    while index < length:
        char = expr[index]
        if char.isspace():
            index += 1
            continue
        if "0" <= char <= "9":
            start = index
            while index < length and "0" <= expr[index] <= "9":
                index += 1
            if index < length and expr[index] == ".":
                index += 1
                if index >= length or not ("0" <= expr[index] <= "9"):
                    raise ScreenerFormulaError(f"Malformed numeric literal at position {start}.")
                while index < length and "0" <= expr[index] <= "9":
                    index += 1
            tokens.append(_Token(_NUMBER, expr[start:index], start))
            continue
        if char in ("'", '"'):
            quote = char
            start = index
            index += 1
            buffer: list[str] = []
            while index < length and expr[index] != quote:
                current = expr[index]
                if current == "\\":
                    index += 1
                    if index >= length:
                        raise ScreenerFormulaError(
                            f"Unterminated string literal at position {start}."
                        )
                    buffer.append(expr[index])
                else:
                    buffer.append(current)
                index += 1
            if index >= length:
                raise ScreenerFormulaError(f"Unterminated string literal at position {start}.")
            index += 1
            literal = "".join(buffer)
            if len(literal) > MAX_STRING_LITERAL_LENGTH:
                raise ScreenerFormulaError("String literal exceeds the allowed length.")
            tokens.append(_Token(_STRING, literal, start))
            continue
        if char.isalpha() or char == "_":
            start = index
            while index < length and (expr[index].isalnum() or expr[index] == "_"):
                index += 1
            word = expr[start:index]
            upper = word.upper()
            if upper in _KEYWORDS:
                tokens.append(_Token(_OP, upper, start))
            else:
                tokens.append(_Token(_IDENT, word, start))
            continue
        if char == "(":
            tokens.append(_Token(_LPAREN, char, index))
            index += 1
            continue
        if char == ")":
            tokens.append(_Token(_RPAREN, char, index))
            index += 1
            continue
        if char == ".":
            raise ScreenerFormulaError(
                f"Attribute access is not allowed in screener formulas (position {index})."
            )
        if char == ",":
            raise ScreenerFormulaError("Function calls and argument lists are not allowed.")
        two = expr[index : index + 2]
        if two in _TWO_CHAR_OPS:
            tokens.append(_Token(_OP, two, index))
            index += 2
            continue
        if char in _ONE_CHAR_OPS:
            tokens.append(_Token(_OP, char, index))
            index += 1
            continue
        if char == "=":
            raise ScreenerFormulaError(
                f"Invalid operator '=' at position {index}; use '==' for equality."
            )
        if char in ("!", "&", "|"):
            raise ScreenerFormulaError(
                f"Unsupported operator {char!r} at position {index}; use AND / OR / NOT."
            )
        raise ScreenerFormulaError(f"Unsupported character {char!r} at position {index}.")
    tokens.append(_Token(_EOF, "", length))
    return tokens


# ---------------------------------------------------------------------------
# AST nodes
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _NumberNode:
    value: Decimal


@dataclass(frozen=True)
class _StringNode:
    value: str


@dataclass(frozen=True)
class _FieldNode:
    name: str


@dataclass(frozen=True)
class _UnaryNode:
    op: str
    operand: _Node


@dataclass(frozen=True)
class _BinaryNode:
    op: str
    left: _Node
    right: _Node


@dataclass(frozen=True)
class _CompareNode:
    op: str
    left: _Node
    right: _Node


@dataclass(frozen=True)
class _AndNode:
    left: _Node
    right: _Node


@dataclass(frozen=True)
class _OrNode:
    left: _Node
    right: _Node


@dataclass(frozen=True)
class _NotNode:
    operand: _Node


_Node = (
    _NumberNode
    | _StringNode
    | _FieldNode
    | _UnaryNode
    | _BinaryNode
    | _CompareNode
    | _AndNode
    | _OrNode
    | _NotNode
)

_COMPARISON_OPS: Final[frozenset[str]] = frozenset({"==", "!=", "<", "<=", ">", ">="})


class _Parser:
    """Recursive-descent parser producing a tiny closed AST with hard caps."""

    def __init__(self, tokens: list[_Token]) -> None:
        self._tokens = tokens
        self._index = 0
        self._nodes = 0
        self._depth = 0
        self._max_depth = 0
        self._fields: set[str] = set()

    @property
    def node_count(self) -> int:
        return self._nodes

    @property
    def max_depth(self) -> int:
        return self._max_depth

    @property
    def fields_used(self) -> tuple[str, ...]:
        return tuple(sorted(self._fields))

    def _peek(self) -> _Token:
        return self._tokens[self._index]

    def _advance(self) -> _Token:
        token = self._tokens[self._index]
        self._index += 1
        return token

    def _count_node(self) -> None:
        self._nodes += 1
        if self._nodes > MAX_AST_NODES:
            raise ScreenerFormulaError(
                f"Expression exceeds the maximum of {MAX_AST_NODES} AST nodes."
            )

    def _enter(self) -> None:
        self._depth += 1
        if self._depth > MAX_NESTING_DEPTH:
            raise ScreenerFormulaError(
                f"Expression nesting depth exceeds the maximum of {MAX_NESTING_DEPTH}."
            )
        self._max_depth = max(self._max_depth, self._depth)

    def _leave(self) -> None:
        self._depth -= 1

    def parse(self) -> _Node:
        node = self._parse_or()
        trailing = self._peek()
        if trailing.kind != _EOF:
            raise ScreenerFormulaError(
                f"Unexpected token {trailing.value!r} at position {trailing.pos}."
            )
        return node

    def _parse_or(self) -> _Node:
        node = self._parse_and()
        while self._is_keyword("OR"):
            self._advance()
            self._enter()
            right = self._parse_and()
            self._leave()
            self._count_node()
            node = _OrNode(node, right)
        return node

    def _parse_and(self) -> _Node:
        node = self._parse_not()
        while self._is_keyword("AND"):
            self._advance()
            self._enter()
            right = self._parse_not()
            self._leave()
            self._count_node()
            node = _AndNode(node, right)
        return node

    def _parse_not(self) -> _Node:
        if self._is_keyword("NOT"):
            self._advance()
            self._enter()
            operand = self._parse_not()
            self._leave()
            self._count_node()
            return _NotNode(operand)
        return self._parse_comparison()

    def _parse_comparison(self) -> _Node:
        left = self._parse_additive()
        token = self._peek()
        if token.kind == _OP and token.value in _COMPARISON_OPS:
            self._advance()
            self._enter()
            right = self._parse_additive()
            self._leave()
            self._count_node()
            return _CompareNode(token.value, left, right)
        return left

    def _is_keyword(self, keyword: str) -> bool:
        token = self._peek()
        return token.kind == _OP and token.value == keyword

    def _parse_additive(self) -> _Node:
        node = self._parse_multiplicative()
        while True:
            token = self._peek()
            if token.kind == _OP and token.value in ("+", "-"):
                self._advance()
                self._enter()
                right = self._parse_multiplicative()
                self._leave()
                self._count_node()
                node = _BinaryNode(token.value, node, right)
                continue
            return node

    def _parse_multiplicative(self) -> _Node:
        node = self._parse_unary()
        while True:
            token = self._peek()
            if token.kind == _OP and token.value in ("*", "/"):
                self._advance()
                self._enter()
                right = self._parse_unary()
                self._leave()
                self._count_node()
                node = _BinaryNode(token.value, node, right)
                continue
            return node

    def _parse_unary(self) -> _Node:
        token = self._peek()
        if token.kind == _OP and token.value in ("+", "-"):
            self._advance()
            self._enter()
            operand = self._parse_unary()
            self._leave()
            self._count_node()
            return _UnaryNode(token.value, operand)
        return self._parse_primary()

    def _parse_primary(self) -> _Node:
        token = self._peek()
        if token.kind == _NUMBER:
            self._advance()
            self._count_node()
            try:
                number = Decimal(token.value)
            except DecimalException:
                raise ScreenerFormulaError(
                    f"Malformed numeric literal {token.value!r} at position {token.pos}."
                ) from None
            return _NumberNode(number)
        if token.kind == _STRING:
            self._advance()
            self._count_node()
            return _StringNode(token.value)
        if token.kind == _IDENT:
            self._advance()
            if self._peek().kind == _LPAREN:
                raise ScreenerFormulaError(
                    f"Function calls are not allowed (identifier {token.value!r})."
                )
            if token.value not in SCREENER_FORMULA_FIELDS:
                raise ScreenerFormulaError(
                    f"Unknown screener field: {token.value!r}. "
                    f"Allowed fields: {', '.join(sorted(SCREENER_FORMULA_FIELDS))}."
                )
            resolved = canonical_field_name(token.value)
            self._fields.add(resolved)
            self._count_node()
            return _FieldNode(resolved)
        if token.kind == _LPAREN:
            self._advance()
            self._enter()
            node = self._parse_or()
            self._leave()
            closing = self._peek()
            if closing.kind != _RPAREN:
                raise ScreenerFormulaError(
                    f"Expected ')' at position {closing.pos} but found {closing.value!r}."
                )
            self._advance()
            return node
        if token.kind == _EOF:
            raise ScreenerFormulaError("Unexpected end of expression.")
        raise ScreenerFormulaError(f"Unexpected token {token.value!r} at position {token.pos}.")


# ---------------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------------


class _Missing:
    """Sentinel for missing/unknown screener field values."""

    __slots__ = ()

    def __repr__(self) -> str:
        return "<missing>"


_MISSING = _Missing()
_Value = Decimal | str | bool | _Missing
_MISSING_RESULT: _Missing = _MISSING

_COMPARE_FUNCS: Final[dict[str, Callable[[Any, Any], bool]]] = {
    "==": operator.eq,
    "!=": operator.ne,
    "<": operator.lt,
    "<=": operator.le,
    ">": operator.gt,
    ">=": operator.ge,
}


def _extract_field(row: object, name: str) -> _Value:
    raw: object = row.get(name) if isinstance(row, Mapping) else getattr(row, name, None)
    if raw is None or isinstance(raw, bool):
        return _MISSING
    if name in SCREENER_STRING_FIELDS:
        return raw if isinstance(raw, str) else _MISSING
    if isinstance(raw, Decimal):
        return raw if raw.is_finite() else _MISSING
    if isinstance(raw, int):
        return Decimal(raw)
    return _MISSING


def _compare(op: str, left: Any, right: Any) -> bool:
    func = _COMPARE_FUNCS.get(op)
    if func is None:
        return False
    try:
        return bool(func(left, right))
    except TypeError:
        return False


def _eval(node: _Node, row: object) -> _Value:
    if isinstance(node, _NumberNode):
        return node.value
    if isinstance(node, _StringNode):
        return node.value
    if isinstance(node, _FieldNode):
        return _extract_field(row, node.name)
    if isinstance(node, _UnaryNode):
        operand = _eval(node.operand, row)
        if not isinstance(operand, Decimal):
            return _MISSING
        return -operand if node.op == "-" else operand
    if isinstance(node, _BinaryNode):
        left = _eval(node.left, row)
        right = _eval(node.right, row)
        if not isinstance(left, Decimal) or not isinstance(right, Decimal):
            return _MISSING
        try:
            if node.op == "+":
                return left + right
            if node.op == "-":
                return left - right
            if node.op == "*":
                return left * right
            return left / right
        except DecimalException as exc:
            logger.debug("Screener formula arithmetic degraded to unknown (%s)", type(exc).__name__)
            return _MISSING_RESULT
    if isinstance(node, _CompareNode):
        left = _eval(node.left, row)
        right = _eval(node.right, row)
        if isinstance(left, _Missing) or isinstance(right, _Missing):
            return _MISSING
        if isinstance(left, Decimal) and isinstance(right, Decimal):
            return _compare(node.op, left, right)
        if isinstance(left, str) and isinstance(right, str):
            return _compare(node.op, left, right)
        return _MISSING
    if isinstance(node, _AndNode):
        left = _eval_bool_raw(node.left, row)
        if left is False:
            return False
        right = _eval_bool_raw(node.right, row)
        if right is False:
            return False
        if isinstance(left, _Missing) or isinstance(right, _Missing):
            return _MISSING
        return True
    if isinstance(node, _OrNode):
        left = _eval_bool_raw(node.left, row)
        if left is True:
            return True
        right = _eval_bool_raw(node.right, row)
        if right is True:
            return True
        if isinstance(left, _Missing) or isinstance(right, _Missing):
            return _MISSING
        return False
    if isinstance(node, _NotNode):
        operand = _eval_bool_raw(node.operand, row)
        if isinstance(operand, _Missing):
            return _MISSING
        return not operand
    return _MISSING


def _eval_bool_raw(node: _Node, row: object) -> bool | _Missing:
    value = _eval(node, row)
    if isinstance(value, _Missing):
        return _MISSING
    if isinstance(value, bool):
        return value
    return _MISSING


@dataclass(frozen=True)
class CompiledFormula:
    """Validated, immutable screener formula ready for repeated row evaluation."""

    expr: str
    fields_used: tuple[str, ...]
    node_count: int
    max_depth: int
    _root: _Node = field(repr=False)

    def evaluate(self, row: object) -> bool:
        """Return ``True`` only when the formula evaluates to a definite truth."""
        return _eval_bool_raw(self._root, row) is True


def parse_screener_formula(expr: str) -> CompiledFormula:
    """Parse and validate a screener formula string into a :class:`CompiledFormula`."""
    if not isinstance(expr, str):
        raise ScreenerFormulaError("Formula must be a string.")
    if len(expr) > MAX_EXPRESSION_LENGTH:
        raise ScreenerFormulaError(
            f"Expression exceeds the maximum length of {MAX_EXPRESSION_LENGTH} characters."
        )
    cleaned = expr.strip()
    if not cleaned:
        raise ScreenerFormulaError("Expression must not be empty.")
    tokens = _tokenize(cleaned)
    parser = _Parser(tokens)
    root = parser.parse()
    return CompiledFormula(
        expr=cleaned,
        fields_used=parser.fields_used,
        node_count=parser.node_count,
        max_depth=parser.max_depth,
        _root=root,
    )


def evaluate_screener_formula(expr: str, row: object) -> bool:
    """Compile and evaluate ``expr`` against a single screener row."""
    return parse_screener_formula(expr).evaluate(row)
