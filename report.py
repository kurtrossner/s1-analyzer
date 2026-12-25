"""
report.py -- render gated findings into a one-page brief plus its evidence.

Page one is the claims and the valuation. Every claim carries a number, and the
Evidence section lists the verbatim quotes behind that number with a link into
the SEC filing at that section, so a reader can check any line without trusting
this tool.
"""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal
from pathlib import Path

from analyzer import Kind, S1Findings, SourceRef

HERE = Path(__file__).resolve().parent
OUTPUTS = HERE / "outputs"
_ORDER = {"high": 0, "medium": 1, "low": 2}
_GROUPS = [("Red flags", Kind.RED_FLAG), ("Risks", Kind.RISK), ("Strengths", Kind.STRENGTH)]


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (name or "s1").lower()).strip("-") or "s1"


def money(v: Decimal) -> str:
    for size, unit in ((10**12, "T"), (10**9, "B"), (10**6, "M")):
        if abs(v) >= size:
            return f"${v / size:,.2f}{unit}"
    return f"${v:,.2f}"


def _cite(s: SourceRef) -> str:
    quote = s.quote.replace("|", " ").replace("*", "")
    quote = " ".join(re.sub(r"\.{3,}", " ", quote).split())
    tag = f"[{s.section}]({s.url})" if s.url else s.section
    return f"\"{quote}\" ({tag})"


def render(f: S1Findings, as_of: str | None = None) -> str:
    lines: list[str] = []
    a = lines.append
    r = f.ref

    a(f"# S-1 Brief: {r.company}")
    a("")
    filing = f"{r.form} filed {r.filing_date or 'n/a'}, accession {r.accession or 'n/a'}"
    a(f"*{f'[{filing}]({r.source_url})' if r.source_url else filing}. "
      f"Brief generated {as_of or date.today().isoformat()}.*")
    a("")
    if f.sections_missing:
        a(f"> **Not found in the filing:** {', '.join(f.sections_missing)}.")
        a("")
    if f.sections_thin:
        thin = ", ".join(f"{k} ({n:,} characters)" for k, n in f.sections_thin.items())
        a(f"> **Suspiciously short, check by hand:** {thin}.")
        a("")

    if f.synthesis != "llm":
        a("No analysis yet. This is the keyword scan only.")
        a("")
    numbered = []
    for title, kind in _GROUPS:
        group = sorted((x for x in f.findings if x.kind is kind),
                       key=lambda x: _ORDER[x.severity.value])
        if group:
            a(f"## {title}")
            a("")
            for item in group:
                numbered.append(item)
                a(f"- **{item.severity.value.upper()}.** {item.text} [{len(numbered)}]")
            a("")

    a("## Valuation")
    a("")
    v = f.valuation
    if v is None:
        a("No range stated. " + (f.valuation_omitted or "A range only prints when its inputs "
                                 "come from the filing and a saved peer snapshot."))
    else:
        a(f"**{money(v.low)} to {money(v.high)}** {v.basis}, midpoint {money(v.mid)}. {v.method}")
        a("")
        for c in v.cautions:
            a(f"- **Caution.** {c}")
        for name, value in v.references.items():
            a(f"- {name.replace('_', ' ').capitalize()}: {money(value)}. "
              f"Shown for comparison, not part of the range.")
    a("")

    if numbered or v:
        a("## Evidence")
        a("")
        a("Word-for-word quotes from the filing. Each link opens the filing at that section. "
          "Computed lines use each number in the unit its table states, such as millions.")
        a("")
    for n, item in enumerate(numbered, 1):
        a(f"**[{n}]**")
        for s in item.evidence:
            a(f"- {_cite(s)}")
        for d in item.derived:
            a(f"- Computed: {d.value} from `{d.expr}`")
        a("")
    if v:
        a("**Valuation inputs**")
        a("")
        a("| Input | Value | From |")
        a("|---|---|---|")
        for i in v.inputs:
            shown = (f"{i.value:,.0f}" if abs(i.value) >= 1000 else f"{i.value:,.2f}" if i.source
                     else f"{i.value:,.3f}")  # a multiple, precise enough to redo the math
            a(f"| {i.name} | {shown} | {_cite(i.source) if i.source else i.origin} |")
        a("")
        for k, e in v.formulas.items():
            a(f"- {k.replace('_', ' ')} = `{e}`")
        a("")

    if f.keyword_hits:
        a("## Keyword cross-check")
        a("")
        a("Matches from a fixed word list, not reviewed by the analyst.")
        a("")
        for h in f.keyword_hits:
            tag = f"[{h.section}]({h.url})" if h.url else h.section
            a(f"- {h.label} ({tag}): \"{h.snippet.replace('|', ' ')}\"")
        a("")

    a("## How this was checked")
    a("")
    if f.synthesis == "llm":
        quotes = sum(len(x.evidence) for x in f.findings)
        derived = sum(len(x.derived) for x in f.findings)
        a(f"- {quotes} quotes matched word for word against the filing.")
        a(f"- {f.numbers_checked} numbers in the claims matched to those quotes. "
          f"{derived} of them were recomputed from quoted numbers.")
        a("- Not machine-checked: the interpretation, numbers written as words, whether a table "
          "figure came from the right row or column, and whether another part of the filing "
          "changes the picture. Read the quote under each claim.")
    a(f"- The analyst could read {f.coverage:.0%} of the filing's text, across "
      f"{len(f.sections_present)} sections.")
    return "\n".join(lines) + "\n"


def write(findings: S1Findings, out_dir: Path | None = None) -> Path:
    out_dir = out_dir or OUTPUTS
    out_dir.mkdir(exist_ok=True, parents=True)
    path = out_dir / f"s1-brief-{slug(findings.company)}.md"
    path.write_text(render(findings))
    return path
