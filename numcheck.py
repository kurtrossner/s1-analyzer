"""
numcheck.py -- does the evidence actually contain this number?

A verbatim quote proves the quote is real. It does not prove the sentence written
next to it is. This module closes that gap for every numeral in a claim:

  - stated numbers must appear in the claim's quotes, allowing rounding
    ("$1.67B" matches 1,673,269 in a table declared "in thousands")
  - derived numbers (growth, share, multiples) must come with an expression whose
    operands appear in the quotes, and the code recomputes it
  - years must appear in the section the claim cites

Known limit, by design: numbers written as words ("tripled", "two banks") and the
direction of a claim ("rising") are judgment, and are not checked here.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

K, M, B, T = Decimal(10**3), Decimal(10**6), Decimal(10**9), Decimal(10**12)
_UNITS = {"thousand": K, "k": K, "million": M, "m": M, "mm": M, "billion": B,
          "b": B, "bn": B, "trillion": T, "t": T}
_WORDS = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve".split())}

_NUM = re.compile(
    r"(?P<approx>~\s?|\b(?:about|roughly|approximately|nearly|around)\s+)?"
    r"(?P<cur>[$€£]\s?)?(?P<paren>\(\s?)?(?:[$€£]\s?)?"
    r"(?P<num>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?|(?<!\d)\.\d+)"
    r"\s?(?P<unit>%|percent\b|percentage points?\b|(?:thousand|million|billion|trillion)\b"
    r"|(?:bn|mm|[kKmMbBtT])\b|x\b)?", re.IGNORECASE)

# Numerals that name a thing instead of measuring one.
_LABELS = re.compile(
    r"\b[A-Z]-?\d{1,3}\b(?!%)(?:['’]\d{2}\b)?"              # S-1, Q1, Q1'25, B-1
    r"|\bFY['’]?\d{2}\b|\b\d{1,2}-[KQ]\b|\b401\(k\)|\bCOVID-19\b|\b24/7\b"
    r"|\b(?:Section|Rule|Note|Item|Form|ASC|Topic|Part|Reg)\s+\d+[\w.()-]*")
_FY = re.compile(r"\bFY(?=(?:19|20)\d{2}\b)")
_YEAR = re.compile(r"(?<![\d$€£,.])(?:19|20)\d{2}(?!\d|,\d|%|\.\d|\s?(?:x|million|billion|thousand)\b)")
_DATE = re.compile(r"\b(?:January|February|March|April|May|June|July|August|September|October"
                   r"|November|December)\s+\d{1,2}\b")
_DECLARED = re.compile(r"\bin (thousands|millions|billions)\b", re.IGNORECASE)


@dataclass(frozen=True)
class Figure:
    raw: str
    value: Decimal        # digits as written, no unit applied
    places: int           # decimals written
    scale: Decimal | None  # explicit unit; None if the number carries none
    kind: str             # "plain" | "percent" | "multiple"
    currency: bool = False
    approx: bool = False
    declared: Decimal | None = None  # table unit in force where it was quoted


def declared_scale(text: str) -> Decimal | None:
    """Nearest preceding '(in thousands)' style unit, if any."""
    hits = _DECLARED.findall(text)
    return _UNITS[hits[-1].lower().rstrip("s")] if hits else None


def figures(text: str, declared: Decimal | None = None, words: bool = False) -> list[Figure]:
    out = []
    for m in _NUM.finditer(text):
        digits = m["num"].replace(",", "")
        unit = (m["unit"] or "").lower()
        kind = ("percent" if unit == "%" or unit.startswith("percent")
                else "multiple" if unit == "x" else "plain")
        out.append(Figure(
            raw=m.group(0).strip(" ("), value=Decimal(digits),
            places=len(digits.partition(".")[2]),
            scale=_UNITS.get(unit), kind=kind, currency=bool(m["cur"]) or "$" in m.group(0),
            approx=bool(m["approx"]), declared=declared))
    if words:  # "six or more products" supports "6+ products"
        for w in re.findall(r"[a-z]+", text.lower()):
            if w in _WORDS:
                out.append(Figure(w, Decimal(_WORDS[w]), 0, None, "plain"))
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
    if actual.quantize(Decimal(1).scaleb(-claim.places), ROUND_HALF_UP) == claim.value:
        return True
    return claim.approx and claim.value != 0 and \
        abs(actual - claim.value) <= abs(claim.value) * Decimal("0.03")


def _scales(e: Figure, claim: Figure) -> list[Decimal]:
    """Units the evidence number could be in."""
    if e.scale:
        return [e.scale]
    one = Decimal(1)
    if e.declared:
        # A dollar claim in millions must use the table's declared unit, unless
        # that would make the number absurd (a full-dollar figure in the table).
        if claim.currency and claim.scale and e.value * e.declared <= 5 * T:
            return [e.declared]
        return [one, e.declared]
    return [one, K, M] if claim.scale else [one]


def match(claim: Figure, evidence: list[Figure]) -> Decimal | None:
    """The evidence's own value (full units) that `claim` is a rounding of."""
    for e in evidence:
        hit: Decimal | None = None
        if claim.kind == "percent":
            if (e.kind == "percent" or (e.kind == "plain" and not e.currency and not e.scale)) \
                    and _rounds_to(e.value, claim):
                hit = e.value
        elif claim.kind == "multiple":
            if e.kind == "multiple" and _rounds_to(e.value, claim):
                hit = e.value
        elif e.kind != "multiple":
            unit = claim.scale or Decimal(1)
            hit = next((e.value * s for s in _scales(e, claim)
                        if _rounds_to(e.value * s / unit, claim)), None)
        if hit is not None:
            return hit
    return None


def supported(claim: Figure, evidence: list[Figure]) -> bool:
    return match(claim, evidence) is not None


# ---- arithmetic -----------------------------------------------------------

_CONSTANTS = {Decimal(n) for n in (1, 2, 3, 4, 12, 100, 1000, 1_000_000)}
_OPS = {ast.Add: lambda a, b: a + b, ast.Sub: lambda a, b: a - b,
        ast.Mult: lambda a, b: a * b, ast.Div: lambda a, b: a / b,
        ast.Pow: lambda a, b: a ** b}


class ExprError(ValueError):
    pass


def evaluate(expr: str, names: dict[str, Decimal] | None = None) -> tuple[Decimal, list[Decimal]]:
    """Evaluate + - * / ** over numbers and known names. Returns (result, literals)."""
    names = names or {}
    literals: list[Decimal] = []

    def walk(n: ast.AST, exponent: bool = False) -> Decimal:
        if isinstance(n, ast.Constant) and type(n.value) in (int, float):
            v = Decimal(ast.get_source_segment(src, n).replace("_", ""))
            literals.append(v)
            return v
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

    src = re.sub(r"(?<=\d),(?=\d{3})", "", str(expr)).strip()
    try:
        result = walk(ast.parse(src, mode="eval").body)
    except ExprError:
        raise
    except (SyntaxError, ArithmeticError, InvalidOperation, ValueError) as e:
        raise ExprError(f"cannot evaluate {expr!r} ({type(e).__name__})") from None
    if not result.is_finite():
        raise ExprError(f"{expr!r} is not finite")
    return result, literals


def check_derived(value: str, expr: str, evidence: list[Figure]) -> str | None:
    """None if `expr` is built from quoted numbers and rounds to `value`."""
    figs = figures(value)
    if len(figs) != 1:
        return f"derived value {value!r} must be exactly one number"
    claim = figs[0]
    try:
        result, literals = evaluate(expr)
    except ExprError as e:
        return f"derived {value!r}: {e}"
    shown = {abs(e.value) for e in evidence}
    foreign = [str(x) for x in literals if x not in shown and x not in _CONSTANTS]
    if foreign:
        return f"derived {value!r}: {', '.join(foreign)} not in the quoted evidence"
    used = [e for e in evidence if e.value in literals]
    if not used:
        return f"derived {value!r}: expression uses no number from the evidence"
    if claim.kind in ("percent", "multiple"):
        ok = _rounds_to(abs(result), claim)
    else:
        scale = next((e.scale for e in used if e.scale), None)
        pseudo = Figure(expr, abs(result), 0, scale, "plain", claim.currency, False,
                        next((e.declared for e in used if e.declared), None))
        ok = supported(claim, [pseudo])
    return None if ok else f"derived {value!r}: {expr} = {result:.4f}, which does not round to it"
