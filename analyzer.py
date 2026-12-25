"""
analyzer.py -- the findings schema and the provenance gate.

The analyst (an LLM session) writes findings JSON. Nothing it writes reaches
the brief until load_llm_findings() has checked it against the filing:

  quotes      every claim cites 1+ verbatim quotes from the section it names
  numbers     every numeral in the claim is in those quotes, or is recomputed
              here from numbers that are (see numcheck.py)
  valuation   the analyst supplies inputs and formulas, the code supplies every
              dollar figure. Filing inputs are quote-anchored, peer multiples
              come from a dated snapshot file

What the gate cannot check is judgment: whether a claim is a fair reading of its
quote. The brief prints each quote under its claim so a human can.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from decimal import Decimal
from enum import Enum
from pathlib import Path

import filings as flg
import market_data as md
import numcheck as nc

HERE = Path(__file__).resolve().parent
SCHEMA_VERSION = 3  # v3: multi-quote evidence, derived numbers, computed valuation
MIN_QUOTE_ANCHOR = 20  # chars; a quote must be a real anchor, not a stopword
MAX_QUOTE = 300        # chars; a quote the brief can print whole
MAX_QUOTES = 6         # per claim
MAX_FINDINGS = 15      # a brief, not a book


class Kind(str, Enum):
    RED_FLAG = "red_flag"
    RISK = "risk"
    STRENGTH = "strength"


class Severity(str, Enum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


@dataclass
class SourceRef:
    """Provenance for a claim: a verbatim quote and the section it came from."""

    accession: str | None
    section: str
    quote: str = ""
    url: str | None = None


@dataclass
class Derived:
    """A number the filing does not print, with the arithmetic that produced it."""

    value: str
    expr: str


@dataclass
class Finding:
    kind: Kind
    severity: Severity
    text: str
    evidence: list[SourceRef]
    derived: list[Derived] = field(default_factory=list)


@dataclass
class KeywordHit:
    """A deterministic keyword match. A pointer for the reader, not a finding."""

    label: str
    section: str
    snippet: str
    url: str | None = None


@dataclass
class ValuationInput:
    name: str
    value: Decimal
    origin: str                      # how the brief describes where it came from
    source: SourceRef | None = None  # set for filing inputs


@dataclass
class Valuation:
    """All money in USD, computed here. `formulas` keeps the analyst's math."""

    low: Decimal
    mid: Decimal
    high: Decimal
    method: str
    formulas: dict[str, str]
    inputs: list[ValuationInput]
    references: dict[str, Decimal] = field(default_factory=dict)
    cautions: list[str] = field(default_factory=list)
    basis: str = "equity value"


@dataclass
class S1Findings:
    ref: flg.FilingRef
    findings: list[Finding]
    valuation: Valuation | None = None
    valuation_omitted: str = ""      # why no range, in the analyst's words
    keyword_hits: list[KeywordHit] = field(default_factory=list)
    sections_present: list[str] = field(default_factory=list)
    sections_missing: list[str] = field(default_factory=list)
    sections_thin: dict[str, int] = field(default_factory=dict)
    coverage: float = 0.0
    numbers_checked: int = 0
    synthesis: str = "deterministic"  # "deterministic" | "llm"
    schema_version: int = SCHEMA_VERSION

    @property
    def company(self) -> str:
        return self.ref.company


def _shell(filing: flg.S1Filing, **kw) -> S1Findings:
    return S1Findings(
        ref=filing.ref, coverage=filing.coverage(),
        sections_present=[k for k, v in filing.sections.items() if v.strip()],
        sections_missing=filing.missing_sections(),
        sections_thin=filing.thin_sections(), **kw)


# ---- deterministic keyword scan -------------------------------------------

def scan_keywords(filing: flg.S1Filing) -> list[KeywordHit]:
    """One hit per red-flag pattern, at its first un-negated match."""
    cfg = json.loads((HERE / "config.json").read_text())
    flat = {k: " ".join(v.split()) for k, v in filing.sections.items()}  # undo line wraps
    hits = []
    for rule in cfg["red_flag_patterns"]:
        skip = re.compile(rule["unless"], re.IGNORECASE) if rule.get("unless") else None
        hit = None
        for section, text in flat.items():
            for m in re.finditer(rule["pattern"], text, re.IGNORECASE):
                a = max(text.rfind(". ", 0, m.start()) + 2, text.rfind("•", 0, m.start()) + 1,
                        m.start() - 200)
                stop = text.find(". ", m.end())
                context = text[a:min(stop + 1 if stop > 0 else len(text), m.end() + 200)].strip()
                if skip and skip.search(context):
                    continue
                hit = KeywordHit(rule["label"], section, context, filing.section_url(section))
                break
            if hit:
                break
        if hit:
            hits.append(hit)
    return hits


def extract_findings(filing: flg.S1Filing) -> S1Findings:
    """No-LLM pass: keyword hits only, no claims."""
    return _shell(filing, findings=[], keyword_hits=scan_keywords(filing))


# ---- the gate -------------------------------------------------------------

_TYPOGRAPHY = str.maketrans({"’": "'", "‘": "'", "“": '"', "”": '"', "–": "-",
                             "—": "-", "‑": "-", "|": " "})


def _norm(s: str) -> str:
    """Forgive typography and layout (curly quotes, dot leaders, cell bars, line
    wraps), never wording."""
    return " ".join(re.sub(r"\.{3,}", " ", s.translate(_TYPOGRAPHY)).split())


_MID_FIGURE = re.compile(r"\s?\)|-[a-z]|[\s-]?(?:%|percent|thousand|million|billion|trillion|[KMBT]\b)")


def _find_whole(needle: str, hay: str) -> int:
    """Position of needle in hay, not starting or ending inside a word or figure.
    "$54.2 million" cut at "$54.2" or "(25,341)" cut at "(25,341" reads differently."""
    pos = hay.find(needle)
    while pos != -1:
        if (needle[-1].isdigit() and _MID_FIGURE.match(hay, pos + len(needle))
                or needle[0].isdigit() and re.search(r"[$€£(]\s?$", hay[max(0, pos - 2):pos])):
            pos = hay.find(needle, pos + 1)
            continue
        before, after = hay[pos - 1:pos], hay[pos + len(needle):pos + len(needle) + 2]
        cut_left = needle[0].isalnum() and (before.isalnum() or before in (",", ".")
                                            and hay[pos - 2:pos - 1].isdigit()
                                            and needle[0].isdigit())
        cut_right = needle[-1].isalnum() and (after[:1].isalnum() or needle[-1].isdigit()
                                              and after[:1] in (",", ".") and after[1:].isdigit())
        if not (cut_left or cut_right):
            return pos
        pos = hay.find(needle, pos + 1)
    return -1


class LLMFindingsError(ValueError):
    """Raised when a payload fails the gate. Carries every violation, not just the
    first, so the analyst can fix the payload in one pass."""

    def __init__(self, problems: list[str]):
        self.problems = problems
        super().__init__(f"{len(problems)} provenance-gate violation(s):\n  - "
                         + "\n  - ".join(problems))


class _Gate:
    def __init__(self, filing: flg.S1Filing):
        self.filing = filing
        self.problems: list[str] = []
        self.normed = {k: _norm(v) for k, v in filing.sections.items() if v.strip()}

    def anchor(self, where: str, item: object) -> tuple[SourceRef, list[nc.Figure]] | None:
        """Check one {section, quote}. Returns the source and the numbers in it."""
        if not isinstance(item, dict):
            self.problems.append(f"{where}: must be an object with section and quote")
            return None
        section, quote = str(item.get("section") or ""), str(item.get("quote") or "")
        if section not in self.normed:
            self.problems.append(f"{where}: section {section!r} not in filing "
                                 f"(have: {sorted(self.normed)})")
            return None
        q = _norm(quote)
        if len(q) < MIN_QUOTE_ANCHOR:
            self.problems.append(f"{where}: quote anchor too short "
                                 f"({len(q)} < {MIN_QUOTE_ANCHOR} chars): {quote!r}")
            return None
        if len(q) > MAX_QUOTE:
            self.problems.append(f"{where}: quote is {len(q)} chars, the limit is {MAX_QUOTE}. "
                                 f"Trim it or split it")
            return None
        pos = _find_whole(q, self.normed[section])
        if pos < 0:
            cut = " (it cuts a word or figure short)" if q in self.normed[section] else ""
            self.problems.append(f"{where}: quote not found verbatim in {section!r}{cut}: {quote[:80]!r}")
            return None
        end = pos + len(q)
        declared = nc.declared_scale(self.normed[section][:end])
        src = SourceRef(self.filing.ref.accession, section, " ".join(quote.split()),
                        self.filing.section_url(section))
        return src, nc.figures(q, declared, evidence=True, after=self.normed[section][end:end + 20])

    def finding(self, where: str, rf: object) -> tuple[Finding, int] | None:
        if not isinstance(rf, dict):
            self.problems.append(f"{where}: must be an object")
            return None
        try:
            kind, severity = Kind(rf.get("kind")), Severity(rf.get("severity"))
        except ValueError:
            self.problems.append(f"{where}: kind/severity not in enums "
                                 f"(got {rf.get('kind')!r}/{rf.get('severity')!r})")
            return None
        # One line only, so a claim can never forge report structure.
        text = " ".join(str(rf.get("text") or "").split())
        if not text:
            self.problems.append(f"{where}: empty claim text")
            return None

        raw = rf.get("evidence") or [{"section": rf.get("section"), "quote": rf.get("quote")}]
        if not isinstance(raw, list):
            self.problems.append(f"{where}: evidence must be a list")
            return None
        if len(raw) > MAX_QUOTES:
            self.problems.append(f"{where}: {len(raw)} quotes, the limit is {MAX_QUOTES}")
            return None
        rows = rf.get("derived") or []
        if not isinstance(rows, list) or not all(isinstance(d, dict) for d in rows):
            self.problems.append(f"{where}: derived must be a list of value and expr objects")
            return None
        sources, pool = [], []
        for j, item in enumerate(raw):
            got = self.anchor(f"{where}.evidence[{j}]", item)
            if got:
                sources.append(got[0])
                pool += got[1]
        if len(sources) != len(raw):
            return None  # already reported; number checks would only add noise

        derived, derived_figs = [], []
        for d in rows:
            value, expr = str(d.get("value", "")), str(d.get("expr", ""))
            problem = nc.check_derived(value, expr, pool)
            if problem:
                self.problems.append(f"{where}: {problem}")
            else:
                derived.append(Derived(value, expr))
                derived_figs += nc.figures(value)

        nums, years, dates = nc.claim_figures(text)
        for n in nums:
            if nc.supported(n, pool):
                continue
            if any((n.value, n.scale, n.kind) == (d.value, d.scale, d.kind) for d in derived_figs):
                continue
            self.problems.append(
                f"{where}: number {n.raw!r} is not in the quoted evidence. Quote the line that "
                f"has it, or add a derived entry with the arithmetic")
        cited = " ".join(self.normed[s.section] for s in sources)
        for y in years + dates:
            if y not in cited:
                self.problems.append(f"{where}: {y!r} never appears in the cited section(s)")
        return Finding(kind, severity, text, sources, derived), len(nums)

    def valuation(self, val: dict, comps: dict | None) -> Valuation | None:
        bad = len(self.problems)
        say = self.problems.append
        method = " ".join(str(val.get("method") or "").split())
        if not method:
            say("valuation: needs a one-line method")
        if nc.claim_figures(re.sub(r"\b\d+(st|nd|rd|th)\b", " ", method))[0]:
            say("valuation.method: describe the method without figures. The code prints the range")
        given, refs_in = val.get("inputs") or {}, val.get("references") or {}
        if not isinstance(given, dict) or not isinstance(refs_in, dict):
            say("valuation: inputs must be an object, and so must references")
            return None
        for name in refs_in:
            if not re.fullmatch(r"[a-z_]+", str(name)):
                say(f"valuation.references.{name}: need a lower_snake_case name with no digits")
        inputs: list[ValuationInput] = []
        for name, spec in given.items():
            where = f"valuation.inputs.{name}"
            if not re.fullmatch(r"[a-z_][a-z0-9_]*", name) or not isinstance(spec, dict):
                say(f"{where}: need a lower_snake_case name and an object")
            elif "comps" in spec:
                if comps is None:
                    say(f"{where}: uses comps, but no snapshot was passed (brief --comps FILE)")
                    continue
                c = spec["comps"]
                try:
                    v = md.comps_stat(comps, str(c.get("metric")), str(c.get("stat")))
                except (ValueError, AttributeError) as e:
                    say(f"{where}: {e}")
                    continue
                inputs.append(ValuationInput(
                    name, v, f"peer {c['stat']} {c['metric']}, {comps['source']}, "
                             f"as of {comps['as_of'][:10]}"))
            else:
                got = self.anchor(where, spec)
                figs = nc.figures(str(spec.get("value", "")))
                if got and len(figs) != 1:
                    say(f"{where}: value must be one number, as money or a count, in full units "
                        f"(like \"$18.674 billion\")")
                elif got:
                    # Use the filing's own digits, not the analyst's rounding of them.
                    exact = nc.match(figs[0], got[1])
                    typed = figs[0].value * (figs[0].scale or 1)
                    if re.match(r"\s*[$€£]?\s?[-(]", str(spec["value"])):
                        typed = -typed  # a loss, typed as one
                    if exact is None or abs(exact - typed) > abs(exact) * Decimal("0.005"):
                        say(f"{where}: value {spec['value']!r} is not in its quote"
                            + (f" (the filing says {exact:,.2f})" if exact else ""))
                    else:
                        inputs.append(ValuationInput(name, exact, "filing", got[0]))
        if not any(i.source for i in inputs):
            say("valuation: needs at least one input quoted from the filing")

        names = {i.name: i.value for i in inputs}
        used: set[str] = set()

        def compute(label: str, expr: object) -> Decimal | None:
            try:
                v, literals = nc.evaluate(str(expr), names)
            except nc.ExprError as e:
                say(f"valuation.{label}: {e}")
                return None
            if literals:
                say(f"valuation.{label}: {', '.join(map(str, literals))} typed into the formula. "
                    f"Every number must be a named input")
            here = [n for n in names if re.search(rf"\b{n}\b", str(expr))]
            for n in here:
                if not nc.depends_on(str(expr), n, names):
                    say(f"valuation.{label}: {n} has no effect on the result")
            used.update(here)
            return v

        if len(self.problems) == bad:
            low, high = compute("low", val.get("low")), compute("high", val.get("high"))
            refs = {str(k): compute(f"references.{k}", e) for k, e in refs_in.items()}
            quoted = [i.name for i in inputs if i.source]
            for label, v in (("low", low), ("high", high)):
                if v is not None and not any(nc.depends_on(str(val[label]), n, names) for n in quoted):
                    say(f"valuation.{label}: does not depend on any number from the filing")
            if low is not None and high is not None and not 0 < low <= high:
                say(f"valuation: need 0 < low <= high, got {low:.0f} and {high:.0f}")
            elif high is not None and high < 1_000_000:
                say("valuation: the range has to be a company total, not a per-share value")
            unused = set(names) - used
            if unused:
                say(f"valuation: inputs never used in a formula: {sorted(unused)}")
        if len(self.problems) > bad:
            return None
        # An EV multiple gives enterprise value unless the formula bridges to equity.
        on_ev = any(s.get("comps", {}).get("metric") == "ev_to_revenue"
                    for s in val["inputs"].values())
        bridged = any(w in i.source.quote.lower() for i in inputs if i.source
                      for w in ("cash", "debt"))
        basis = "enterprise value" if on_ev and not bridged else "equity value"
        return Valuation(low, (low + high) / 2, high, method,
                         {"low": str(val["low"]), "high": str(val["high"]),
                          **{k: str(e) for k, e in refs_in.items()}},
                         inputs, refs, self._cautions(val, comps, low, high), basis)

    def _cautions(self, val: dict, comps: dict | None, low: Decimal, high: Decimal) -> list[str]:
        """Weaknesses the reader must see, whether or not the analyst says so."""
        out = []
        if high > low * 3:
            out.append(f"The range is {high / low:.1f}x wide, so treat it as weak.")
        if comps:
            metrics = {s["comps"]["metric"] for s in val["inputs"].values() if "comps" in s}
            for metric in sorted(metrics):
                peers = md.peer_values(comps, metric)
                lo, hi = min(peers.values()), max(peers.values())
                if hi > lo * 5:
                    out.append(f"Peer {metric.replace('_', ' ')} runs from {lo:.1f}x to {hi:.1f}x. "
                               f"The peer set is not tight.")
            filed = self.filing.ref.filing_date
            if metrics and filed and comps["as_of"][:10] > filed:
                out.append(f"Peer multiples are from {comps['as_of'][:10]}, "
                           f"the filing is from {filed}.")
        return out


def load_llm_findings(filing: flg.S1Filing, payload: dict | str,
                      comps: dict | None = None) -> S1Findings:
    """Validate an analyst payload against the filing. Raises LLMFindingsError.

    Quoted numbers in a derived expr are used in full units, so write them as the
    filing prints them. A valuation formula may contain input names only.

    Payload shape:
      {"findings": [
         {"kind": "red_flag|risk|strength", "severity": "high|medium|low",
          "text": "the claim, one line",
          "evidence": [{"section": "mdna", "quote": "verbatim, 20+ chars"}],
          "derived": [{"value": "31%", "expr": "(1673.3 / 1278.5 - 1) * 100"}]}],
       "valuation": {                                  # optional, omit if weak
          "method": "one line",
          "inputs": {
            "revenue": {"value": "$1,673.3 million", "section": "...", "quote": "..."},
            "ps_low":  {"comps": {"metric": "price_to_sales", "stat": "p25"}}},
          "low": "revenue * ps_low", "high": "revenue * ps_high",
          "references": {"offering_implied": "shares * price"}}}
    No defensible range: "valuation": {"omitted": "one-line reason, no numbers"}.
    `section` + `quote` directly on a finding still works for a single quote.
    """
    if isinstance(payload, str):
        payload = json.loads(payload)
    if not isinstance(payload, dict):
        raise LLMFindingsError(["payload must be an object with a findings list"])
    gate = _Gate(filing)
    if comps is not None:
        try:
            md.check_comps(comps)
        except ValueError as e:
            raise LLMFindingsError([str(e)]) from None
    raw = payload.get("findings")
    if not isinstance(raw, list) or not raw:
        gate.problems.append("payload has no findings")
        raw = []
    if len(raw) > MAX_FINDINGS:
        gate.problems.append(f"{len(raw)} findings, the limit is {MAX_FINDINGS}. Keep the ones that matter")

    findings, checked, seen = [], 0, set()
    for i, rf in enumerate(raw):
        got = gate.finding(f"findings[{i}]", rf)
        if not got:
            continue
        if got[0].text.lower() in seen:
            gate.problems.append(f"findings[{i}]: duplicate claim")
        seen.add(got[0].text.lower())
        findings.append(got[0])
        checked += got[1]

    valuation, omitted = None, ""
    val = payload.get("valuation")
    if val is not None and not isinstance(val, dict):
        gate.problems.append("valuation: must be an object")
    elif val and val.get("omitted"):
        omitted = " ".join(str(val["omitted"]).split())
        if nc.claim_figures(omitted)[0]:
            gate.problems.append("valuation.omitted: give the reason without numbers")
    elif val:
        valuation = gate.valuation(val, comps)
    if gate.problems:
        raise LLMFindingsError(gate.problems)
    return _shell(filing, findings=findings, valuation=valuation,
                  valuation_omitted=omitted, numbers_checked=checked, synthesis="llm")


def to_json(findings: S1Findings) -> str:
    """Serialize findings. Decimals become strings, never floats."""

    def _default(o):
        if isinstance(o, Decimal):
            return str(o)
        raise TypeError(type(o))

    return json.dumps(asdict(findings), indent=2, default=_default)
