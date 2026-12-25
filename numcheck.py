"""
numcheck.py -- does the evidence actually contain this number?

A verbatim quote proves the quote is real. It does not prove the sentence written
next to it is. This module closes that gap for every numeral in a claim:

  - stated numbers must appear in the claim's quotes, allowing rounding
    ("$1.67B" matches 1,673,269 in a table declared "in thousands")
  - units have to match: a year, a 36-month term, 20 votes or a $25.00 share price
    is not money in millions, a percentage or a multiple
  - derived numbers (growth, share, multiples) must come with an expression whose
    operands appear in the quotes. The code recomputes it in full units, and the
    arithmetic has to produce that kind of number (a ratio is not dollars)
  - years must appear in the section the claim cites

Known limits, by design: numbers written as words ("tripled", "two banks"), the
direction of a claim ("rising"), and whether a table figure came from the right
row or column are judgment, and are not checked here. Numbers are read with
patterns, so an unusual phrasing ("hired 2024 engineers") can be misread.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

K, M, B, T = Decimal(10**3), Decimal(10**6), Decimal(10**9), Decimal(10**12)
_UNITS = {"thousand": K, "k": K, "million": M, "m": M, "mm": M, "billion": B,
          "b": B, "bn": B, "mn": M, "trillion": T, "t": T}
_WORDS = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve".split())}

_NUM = re.compile(
    r"(?P<approx>~\s?|\b(?:about|roughly|approximately|nearly|around)\s+)?"
    r"(?P<cur>[$€£]\s?)?(?P<paren>\(\s?)?(?:[$€£]\s?)?"
    r"(?P<num>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?|(?<!\d)\.\d+)(?P<close>\s?\))?"
    r"[\s-]?(?P<unit>%|percent\b|percentage points?\b|(?:thousand|million|billion|trillion)\b"
    r"|(?:bn|mm|mn|[kKmMbBtT])\b|x\b|times\b)?", re.IGNORECASE)
# "Note 90%" and "March 31%" are quantities, not a label and a date.
_NO_UNIT = r"(?![\w%]|[\s-]?(?:%|percent|thousand|million|billion|trillion|x\b|times\b))"

# Numerals that name a thing instead of measuring one.
_LABELS = re.compile(
    r"\b[A-Z]-?\d{1,3}" + _NO_UNIT + r"(?:['’]\d{2}\b)?"      # S-1, Q1, Q1'25, B-1
    r"|\bFY['’]?\d{2}\b|\b\d{1,2}-[KQ]\b|\b401\(k\)|\bCOVID-19\b|\b24/7\b"
    r"|\b(?:Section|Rule|Note|Item|Form|ASC|Topic|Part|Reg)\s+\d+(?:[.(-][\w.()-]*|[a-z]?)" + _NO_UNIT)
_FY = re.compile(r"\bFY(?=(?:19|20)\d{2}\b)")
_COUNTED = (r"(?:employees|people|members|users|customers|subscribers|shares|stores|votes"
            r"|engineers|lawsuits|launches|satellites|vehicles|units)\b")
_YEAR = re.compile(r"(?<![\d$€£,.])(?:19|20)\d{2}(?!\d|,\d|\.\d|[\s-]?(?:%|percent|x\b|million"
                   r"|billion|thousand))(?:(?<=\b[Ii]n \d{4})|(?!\s" + _COUNTED + "))")
_DATE = re.compile(r"\b(?:January|February|March|April|May|June|July|August|September|October"
                   r"|November|December)\s+\d{1,2}" + _NO_UNIT)
_FOOTNOTED = re.compile(r"(?<=\d, )(?:19|20)\d{2}\.\d{1,2}(?=\s|$)")  # "March 31, 2025.1 Being"
_PRICE_ROW = re.compile(r"\b(?:per|each)\b", re.IGNORECASE)
_COUNT_ROW = re.compile(r"\b" + _COUNTED, re.IGNORECASE)
_LABEL_TEXT = re.compile(r"[^\d$€£%]*[A-Za-z][^\d$€£%]*")
_DECLARED = re.compile(r"\bin (thousands|millions|billions)\b", re.IGNORECASE)


@dataclass(frozen=True)
class Figure:
    raw: str
    value: Decimal        # digits as written, no unit applied
    places: int           # decimals written
    scale: Decimal | None  # explicit unit; None if the number carries none
    kind: str             # "plain" | "percent" | "multiple"
    currency: str = ""    # "$", "€", "£" or none
    approx: bool = False
    declared: Decimal | None = None  # table unit in force where it was quoted
    counts: bool = False  # counts things, not money: "36-month", "20 votes", a shares row
    printed: bool = False  # never takes a table's unit: a number in a sentence, a price
    negative: bool = False  # printed in parentheses

    @property
    def unit(self) -> Decimal:
        """What one of this figure is worth in full units."""
        if self.scale:
            return self.scale
        # Only a bare table cell takes the table's unit. Prices ($25.00), numbers in
        # a sentence, and figures that would be absurd (over $5T) are as printed.
        if self.declared and self.kind == "plain" and not self.printed and self.places != 2 \
                and self.value * self.declared <= 5 * T:
            return self.declared
        return Decimal(1)


def declared_scale(text: str) -> Decimal | None:
    """Nearest preceding '(in thousands)' style unit, if any."""
    hits = _DECLARED.findall(text)
    return _UNITS[hits[-1].lower().rstrip("s")] if hits else None


def figures(text: str, declared: Decimal | None = None, evidence: bool = False,
            after: str = "") -> list[Figure]:
    """Numbers in `text`. `after` is what follows a quote in the filing, so a quote
    that ends at "365" still reads as "365 days"."""
    if evidence:  # a year, a date or "Note 10" in a quote is not a quantity
        for p in (_FY, _FOOTNOTED, _DATE, _LABELS, _YEAR):
            text = p.sub(" ", text)
    out = []
    for m in _NUM.finditer(text):
        digits = m["num"].replace(",", "")
        unit = (m["unit"] or "").lower()
        kind = ("percent" if unit == "%" or unit.startswith("percent")
                else "multiple" if unit in ("x", "times") else "plain")
        rest = (text + after)[m.end():]
        worded = bool(re.match(r"\s?-?[a-z]|[.,;:](\s|$)", rest))
        row = (_LABEL_TEXT.findall(text[:m.start()]) or [""])[-1] if evidence else ""
        cur = re.search("[$€£]", m.group(0))
        out.append(Figure(
            raw=m.group(0).strip(" ("), value=Decimal(digits),
            places=len(digits.partition(".")[2]),
            scale=_UNITS.get(unit), kind=kind, currency=cur.group(0) if cur else "",
            approx=bool(m["approx"]), declared=declared,
            counts=not cur and (worded or bool(_COUNT_ROW.search(row))),
            printed=worded or bool(_PRICE_ROW.search(row)),
            negative=bool(m["paren"] and m["close"])))
    if evidence:  # "six or more products" supports "6+ products"
        for w in re.findall(r"[a-z]+", text.lower()):
            if w in _WORDS:
                out.append(Figure(w, Decimal(_WORDS[w]), 0, None, "plain",
                                  counts=True, printed=True))
    return out


def claim_figures(text: str) -> tuple[list[Figure], list[str], list[str]]:
    """(numbers to verify, years, calendar dates) stated in a claim."""
    text = _FY.sub("", text)
    dates = _DATE.findall(text)
    text = _LABELS.sub(" ", _DATE.sub(" ", text))
    years = _YEAR.findall(text)
    return figures(_YEAR.sub(" ", text)), years, dates


def _rounds_to(actual: Decimal, claim: Figure) -> bool:
    """Does `actual` (in the claim's unit) round to what the claim prints?"""
    if abs(actual) > 1000 * T:
        return False  # past any real figure, and past what Decimal can round
    if actual.quantize(Decimal(1).scaleb(-claim.places), ROUND_HALF_UP) == claim.value:
        # "$1B" is a rounding of $599.7 million, but not an honest one.
        return not claim.scale or abs(actual - claim.value) <= abs(actual) * Decimal("0.05")
    return claim.approx and claim.value != 0 and \
        abs(actual - claim.value) <= abs(claim.value) * Decimal("0.03")


def match(claim: Figure, evidence: list[Figure]) -> Decimal | None:
    """The evidence's own value (full units) that `claim` is a rounding of, negative
    if the filing prints it in parentheses. None if nothing supports the claim."""
    for e in evidence:
        if e.kind != claim.kind:
            continue
        if claim.kind == "plain":
            if claim.currency and not e.currency and (e.counts or e.scale):
                continue  # "196 million Americans" is not $196 million
            if e.currency and e.currency != claim.currency:
                continue  # "$8.6 million" is not 8.6 million members, or 8.6 million euros
        # A figure in a table can also be a plain count or price, but a claim that
        # names a dollar scale has to go through the table's unit.
        units = {e.unit} if claim.currency and claim.scale else {e.unit, e.scale or Decimal(1)}
        size = claim.scale or Decimal(1)
        for u in sorted(units, reverse=True):
            if _rounds_to(e.value * u / size, claim):
                return -e.value * u if e.negative else e.value * u
    return None


def supported(claim: Figure, evidence: list[Figure]) -> bool:
    return match(claim, evidence) is not None


# ---- arithmetic -----------------------------------------------------------

_CONSTANTS = {Decimal(n) for n in (1, 2, 3, 4, 12, 100, 365)}  # ratios, averages, periods
_PERIODS = {Decimal(n) for n in (2, 3, 4, 12, 365)}
_HUNDRED = Decimal(100)
MAX_EXPR = 200  # chars
_NUDGE = Decimal("1.01")
_OPS = {ast.Add: lambda a, b: a + b, ast.Sub: lambda a, b: a - b,
        ast.Mult: lambda a, b: a * b, ast.Div: lambda a, b: a / b,
        ast.Pow: lambda a, b: a ** b}


class ExprError(ValueError):
    pass


def _parse(expr: str) -> tuple[str, ast.expr]:
    src = re.sub(r"(?<=\d),(?=\d{3})", "", str(expr)).strip()
    if len(src) > MAX_EXPR:
        raise ExprError(f"expression is longer than {MAX_EXPR} characters")
    try:
        return src, ast.parse(src, mode="eval").body
    except (SyntaxError, ValueError) as e:
        raise ExprError(f"cannot evaluate {expr!r} ({type(e).__name__})") from None


def _literal(n: ast.AST, src: str) -> Decimal | None:
    if isinstance(n, ast.Constant) and type(n.value) in (int, float):
        return Decimal(ast.get_source_segment(src, n).replace("_", ""))
    return None


def evaluate(expr: str, names: dict[str, Decimal] | None = None,
             values: dict[Decimal, Decimal] | None = None) -> tuple[Decimal, list[Decimal]]:
    """Evaluate + - * / ** over numbers and known names. Returns (result, literals).
    `values` swaps a literal for another number, such as its value in full units."""
    names, values = names or {}, values or {}
    literals: list[Decimal] = []
    src, tree = _parse(expr)

    def walk(n: ast.AST) -> Decimal:
        v = _literal(n, src)
        if v is not None:
            literals.append(v)
            return values.get(v, v)
        if isinstance(n, ast.Name):
            if n.id not in names:
                raise ExprError(f"unknown name {n.id!r} (have {sorted(names)})")
            return names[n.id]
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.USub):
            return -walk(n.operand)
        if isinstance(n, ast.BinOp) and type(n.op) in _OPS:
            a, b = walk(n.left), walk(n.right)
            if isinstance(n.op, ast.Pow) and abs(b) > 10:
                raise ExprError("exponent too large")
            return _OPS[type(n.op)](a, b)
        raise ExprError("only numbers, names, parentheses and + - * / ** are allowed")

    try:
        result = walk(tree)
    except ExprError:
        raise
    except (ArithmeticError, InvalidOperation, ValueError) as e:
        raise ExprError(f"cannot evaluate {expr!r} ({type(e).__name__})") from None
    if not result.is_finite():
        raise ExprError(f"{expr!r} is not finite")
    return result, literals


def depends_on(expr: str, name: str, names: dict[str, Decimal]) -> bool:
    """Does changing this input change the result? False for `x - x` or `x / x`."""
    try:
        return evaluate(expr, names)[0] != evaluate(expr, {**names, name: names[name] * _NUDGE})[0]
    except ExprError:
        return True


def _filler(expr: str, quoted: set[Decimal], percents: set[Decimal]) -> str | None:
    """Constants may turn a ratio into a percent or a quarter into a year. They may
    not be used to steer the answer."""
    src, tree = _parse(expr)

    def own(n: ast.AST) -> list[Decimal]:
        return [v for x in ast.walk(n) if (v := _literal(x, src)) is not None]

    added = [v for v in own(tree) if v not in quoted]
    if sum(v in _PERIODS for v in added) > 1 or added.count(_HUNDRED) > 1:
        return "uses more than one constant of the same kind"
    minus_ones = 0
    for n in ast.walk(tree):
        if not (isinstance(n, ast.BinOp) and isinstance(n.op, (ast.Add, ast.Sub))):
            continue
        for side, other in ((n.left, n.right), (n.right, n.left)):
            if any(v in quoted for v in own(side)):
                continue
            ratio = any(isinstance(x, ast.BinOp) and isinstance(x.op, ast.Div)
                        for x in ast.walk(other))
            if side is n.left and own(side) == [_HUNDRED] and set(own(other)) <= percents:
                continue  # 100 - 82.4, the rest of a whole
            if not (isinstance(n.op, ast.Sub) and own(side) == [Decimal(1)] and ratio):
                return "adds or subtracts a constant"
            minus_ones += 1
            if minus_ones > 1:
                return "subtracts 1 more than once"
    return None


def _wrong_kind(claim: Figure, expr: str, by_value: dict[Decimal, list[Figure]]) -> str | None:
    """A percent has to be a ratio times 100 or come from percents, a multiple has to
    be a ratio, and dollars divided by dollars are not dollars."""
    src, tree = _parse(expr)

    def quoted(n: ast.AST) -> list[Decimal]:
        return [v for x in ast.walk(n) if (v := _literal(x, src)) in by_value and v != _HUNDRED]

    def dollars(n: ast.AST) -> int | None:
        """Power of money in the result: 1 for dollars, 0 for a ratio, None if unclear."""
        v = _literal(n, src)
        if v is not None:
            known = {1 if f.currency else 0 if f.counts or f.kind != "plain" else None
                     for f in by_value.get(v, [])} or {0}
            return known.pop() if len(known) == 1 else None
        if isinstance(n, ast.UnaryOp):
            return dollars(n.operand)
        a, b = dollars(n.left), dollars(n.right)
        if isinstance(n.op, (ast.Add, ast.Sub)):
            return b if a is None else a
        if a is None or b is None or isinstance(n.op, ast.Pow):
            return None
        return a + b if isinstance(n.op, ast.Mult) else a - b

    def is_kind(kind: str) -> bool:
        return all(any(f.kind == kind for f in by_value[v]) for v in quoted(tree))

    ratio = any(isinstance(n, ast.BinOp) and isinstance(n.op, ast.Div)
                and quoted(n.left) and quoted(n.right) for n in ast.walk(tree))
    times_100 = isinstance(tree, ast.BinOp) and isinstance(tree.op, ast.Mult) \
        and _HUNDRED in (_literal(tree.left, src), _literal(tree.right, src))
    if not isinstance(tree, ast.BinOp):
        return "is not a calculation. Quote the number instead"
    if claim.kind == "percent" and not (ratio and times_100 or not times_100 and is_kind("percent")):
        return "does not give a percent. Use a ratio * 100, or add and subtract percents"
    if claim.kind == "multiple" and (times_100 or not (ratio or is_kind("multiple"))):
        return "does not give a multiple. Divide one quoted number by another"
    if claim.kind == "plain" and times_100:
        return "gives a percent"
    power = dollars(tree)
    if power is not None and power != (1 if claim.currency else 0):
        return "gives dollars" if power == 1 else "does not give dollars"
    return None


def check_derived(value: str, expr: str, evidence: list[Figure]) -> str | None:
    """None if `expr` is built from quoted numbers and rounds to `value`. Quoted
    numbers are used in full units, so a table in millions needs no conversion."""
    figs = figures(value)
    if len(figs) != 1:
        return f"derived value {value!r} must be exactly one number"
    claim = figs[0]
    full: dict[Decimal, Decimal] = {}
    by_value: dict[Decimal, list[Figure]] = {}
    for e in evidence:
        if not e.raw.isalpha():  # digits only, so "two banks" does not make 2 a quoted number
            full.setdefault(e.value, e.value * e.unit)
            by_value.setdefault(e.value, []).append(e)
    try:
        result, literals = evaluate(expr, values=full)
        foreign = [str(x) for x in literals if x not in full and x not in _CONSTANTS]
        if foreign:
            return f"derived {value!r}: {', '.join(foreign)} not in the quoted evidence"
        used = [x for x in dict.fromkeys(literals) if x in full]
        if not used:
            return f"derived {value!r}: expression uses no number from the evidence"
        percents = {v for v, fs in by_value.items() if any(f.kind == "percent" for f in fs)}
        problem = _filler(expr, set(full), percents) or _wrong_kind(claim, expr, by_value)
        if problem:
            return f"derived {value!r}: {expr} {problem}"
        for x in used:
            if evaluate(expr, values={**full, x: full[x] * _NUDGE})[0] == result:
                return f"derived {value!r}: {x} has no effect on {expr}"
    except ExprError as e:
        return f"derived {value!r}: {e}"
    if (result < 0) != value.strip().startswith(("-", "(")):
        return (f"derived {value!r}: {expr} is {'negative' if result < 0 else 'positive'}. "
                f"Give the value the same sign")
    size = claim.scale if claim.kind == "plain" and claim.scale else Decimal(1)
    if _rounds_to(abs(result) / size, claim):
        return None
    return f"derived {value!r}: {expr} = {result:,.4f}, which does not round to it"
