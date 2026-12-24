"""
filings.py -- SEC S-1 / F-1 fetch + section extraction (the data-access boundary).

Keyless. Uses EdgarTools to find the filing, then parses the filing HTML here.
SEC requires an identity (User-Agent) string on every request, read from .env.

This module RETAINS raw section text (source events), not just derived findings,
so every claim downstream is traceable to accession + section + quote.

How sections are found, in order of trust:
  1. "toc-anchors": the filing's own table of contents links to each section.
     We follow those links, so a section is exactly what the filer says it is.
  2. "headings": no usable links (older filings, plain text, the text fixture).
     A heading must be alone on its own line. A mention of "our business" inside
     a sentence is never a heading.

Why the HTML is parsed here and not with EdgarTools' .text(): on the SpaceX S-1/A
.text() returned 455K of 1.49M characters and dropped the narrative.
"""

from __future__ import annotations

import os
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
CACHE = HERE / ".cache"  # filings are immutable per accession, so caching is safe
SCHEMA_VERSION = 2  # v2: anchors, method, total_chars; real sections

# key -> pattern the WHOLE heading must match (case-insensitive, after _label()).
# Keys starting with "_" are boundaries only: they end the previous section and
# are not returned to the analyst.
_HEADINGS: list[tuple[str, str]] = [
    ("prospectus_summary", r"(prospectus )?summary|summary of the prospectus"),
    ("risk_factors", r"risk factors"),
    ("use_of_proceeds", r"use of proceeds"),
    ("dividend_policy", r"dividends?( policy)?|dividends? and dividend policy"),
    ("capitalization", r"capitali[sz]ation( and indebtedness)?"),
    ("dilution", r"dilution"),
    ("mdna", r"(management|operating and financial review)(['’]?s discussion and analysis)?"
             r"( and prospects| of financial condition.*| of our financial condition.*)"
             r"|management['’]?s discussion and analysis"),
    ("business", r"(our |description of (our )?)?business"),
    ("management", r"(our )?management|directors and executive officers"),
    ("executive_compensation", r"(executive|director|executive and director)( officer)? compensation.*"),
    ("related_party", r"certain relationships.*|related (party|person) transactions"
                      r"|transactions with related.*"),
    ("principal_stockholders", r"(principal|security ownership|beneficial ownership).*"
                               r"(holders|owners|ownership|management).*"),
    ("capital_stock", r"description of (our )?(capital stock|share capital|securities).*"),
    ("underwriting", r"underwrit(ing|ers).*|plan of distribution.*"),
    ("financial_statements", r"index to .*financial statements.*"),
    ("_boundary", r"letter from.*|(special note|cautionary).*forward.looking.*"
                  r"|(industry|market)( and|,).*data|trademarks.*|about this prospectus"
                  r"|selected .*data|unaudited pro forma.*|sale price history.*"
                  r"|shares eligible.*|(certain |material )?.*tax cons(equences|iderations).*"
                  r"|description of (certain |our )?(material )?indebtedness.*"
                  r"|legal matters|experts|where you can find.*|regulation"
                  r"|(changes? in|change of) .*(accountants?|auditors?).*"
                  r"|information not required in (the )?prospectus.*|part ii"),
]
_COMPILED = [(k, re.compile(p, re.IGNORECASE)) for k, p in _HEADINGS]

# Sections every brief depends on. Missing or stub-sized ones are reported.
# Floors are far below real sizes (a real S-1's risk factors run 150K+ chars):
# they exist to catch a table-of-contents stub, not to judge the filing.
CORE_MIN_CHARS: dict[str, int] = {
    "prospectus_summary": 5_000,
    "risk_factors": 30_000,
    "use_of_proceeds": 250,
    "capitalization": 800,
    "mdna": 15_000,
    "business": 15_000,
    "financial_statements": 15_000,
}


@dataclass
class FilingRef:
    """Provenance handle for one filing. Everything downstream cites this."""

    company: str
    cik: str | None
    accession: str | None
    form: str
    filing_date: str | None  # ISO 8601 date string
    source_url: str | None
    schema_version: int = SCHEMA_VERSION


@dataclass
class S1Filing:
    """A parsed S-1: its provenance handle plus raw text per section."""

    ref: FilingRef
    sections: dict[str, str] = field(default_factory=dict)
    full_text: str = ""
    anchors: dict[str, str] = field(default_factory=dict)  # section -> HTML id
    method: str = "headings"  # "toc-anchors" | "headings"
    total_chars: int = 0
    schema_version: int = SCHEMA_VERSION

    def section(self, key: str) -> str:
        return self.sections.get(key, "")

    def missing_sections(self) -> list[str]:
        return [k for k in CORE_MIN_CHARS if not self.section(k).strip()]

    def thin_sections(self) -> dict[str, int]:
        """Core sections present but too short to be real."""
        return {k: len(self.section(k)) for k, floor in CORE_MIN_CHARS.items()
                if self.section(k).strip() and len(self.section(k)) < floor}

    def coverage(self) -> float:
        """Share of the filing's text the analyst can actually see."""
        total = self.total_chars or len(self.full_text)
        return sum(map(len, self.sections.values())) / total if total else 0.0

    def section_url(self, key: str) -> str | None:
        """Deep link into the SEC filing, straight to this section."""
        if not self.ref.source_url:
            return None
        frag = self.anchors.get(key)
        return f"{self.ref.source_url}#{frag}" if frag else self.ref.source_url


def set_sec_identity(identity: str | None = None) -> str:
    """Set the SEC User-Agent identity. Reads .env SEC_IDENTITY if not passed.

    Raises if none is available. SEC rejects anonymous requests, so we fail loud
    rather than get silently throttled.
    """
    if not identity and not os.environ.get("SEC_IDENTITY"):
        try:
            from dotenv import load_dotenv

            load_dotenv(HERE / ".env")
        except ImportError:
            pass
    ident = identity or os.environ.get("SEC_IDENTITY", "").strip().strip('"')
    if not ident:
        raise RuntimeError(
            "No SEC identity. Set SEC_IDENTITY in .env (\"Name email@domain\") "
            "or pass identity=. SEC requires it on every request."
        )
    try:
        from edgar import set_identity  # type: ignore

        set_identity(ident)
    except ImportError:
        pass  # edgartools not installed: fine for the offline paths
    return ident


# ---- HTML -> text ---------------------------------------------------------

_BLOCK = {"p", "div", "br", "hr", "li", "ul", "ol", "table", "tr", "center",
          "h1", "h2", "h3", "h4", "h5", "h6", "body", "section"}
_SKIP = {"script", "style", "head", "title", "ix:header"}
_PAGE_FURNITURE = re.compile(r"(table of contents|(F-|II-)?\d{1,3}|[ivxl]{1,6})", re.IGNORECASE)


def html_to_text(html: str) -> tuple[str, dict[str, int], list[tuple[str, str]]]:
    """Flatten filing HTML to text.

    Returns (text, offsets, links): offsets maps every element id/name to its
    position in the text, links lists internal (label, target id) pairs in order.
    Table rows become one line with cells split by " | ", so columns survive.
    """
    from lxml import etree

    parser = etree.HTMLParser(encoding="utf-8", huge_tree=True, recover=True)
    root = etree.fromstring(html.encode("utf-8", "replace"), parser)
    if root is None:
        return "", {}, []

    lines: list[str] = []
    ids: dict[str, int] = {}
    links: list[tuple[str, str]] = []
    buf: list[str] = []          # text of the current block or table cell
    cells: list[str] | None = None
    row_line = 0
    depth = 0                    # table nesting; only the outer table makes rows
    link: list[str] | None = None

    def flush() -> None:
        s = " ".join("".join(buf).split())
        buf.clear()
        if s and not _PAGE_FURNITURE.fullmatch(s):
            lines.append(s)

    def add(s: str | None) -> None:
        if s:
            buf.append(s)
            if link is not None:
                link.append(s)

    def end_row() -> None:
        nonlocal cells
        row = _join_cells(cells or [])
        cells = None
        if row and not _PAGE_FURNITURE.fullmatch(row):
            lines.append(row)

    walker = etree.iterwalk(root, events=("start", "end", "comment", "pi"))
    for event, el in walker:
        if event in ("comment", "pi"):
            add(el.tail)
            continue
        tag = el.tag.lower()
        if event == "start":
            style = (el.get("style") or "").replace(" ", "").lower()
            if tag in _SKIP or "display:none" in style:
                walker.skip_subtree()  # the "end" event still fires for the tail
                continue
            if tag == "tr" and depth == 1:
                flush()
                cells, row_line = [], len(lines)
            elif tag in ("td", "th") and depth == 1:
                buf.clear()
            elif tag in _BLOCK:
                buf.append(" ") if cells is not None else flush()
            if tag == "table":
                depth += 1
            for name in {el.get("id"), el.get("name") if tag == "a" else None}:
                if name:
                    ids.setdefault(name, row_line if cells is not None else len(lines))
            if tag == "a" and (el.get("href") or "").startswith("#"):
                link = []
            add(el.text)
        else:
            style = (el.get("style") or "").replace(" ", "").lower()
            if not (tag in _SKIP or "display:none" in style):
                if tag == "a" and link is not None:
                    links.append(("".join(link), el.get("href")[1:]))
                    link = None
                if tag == "table":
                    depth -= 1
                if tag in ("td", "th") and depth == 1 and cells is not None:
                    cells.append(" ".join("".join(buf).split()))
                    buf.clear()
                elif tag == "tr" and depth == 1:
                    end_row()
                elif tag in _BLOCK:
                    buf.append(" ") if cells is not None else flush()
            add(el.tail)
    flush()

    # A linked line repeated on dozens of pages is a running header, not content.
    counts = Counter(lines)
    headers = {" ".join(label.split()) for label, _ in links}
    kept, starts, pos = [], [], 0
    for ln in lines:
        starts.append(pos)
        if counts[ln] >= 25 and ln in headers:
            continue
        kept.append(ln)
        pos += len(ln) + 1
    starts.append(pos)
    return "\n".join(kept), {k: starts[i] for k, i in ids.items()}, links


def _join_cells(cells: list[str]) -> str:
    """'$','4,694',')' -> '$4,694)'. Empty spacer cells drop out."""
    out: list[str] = []
    for c in cells:
        if not c:
            continue
        if out and (c in (")", "%", ")%", "x") or out[-1] in ("$", "(", "$(", "€", "£")):
            out[-1] += c
        else:
            out.append(c)
    if len(out) > 1 and out[0] in ("•", "●", "·", "–", "-", "o", "▪"):
        return " ".join(out)
    return " | ".join(out)


# ---- section slicing ------------------------------------------------------

def _label(s: str) -> str:
    """Heading text with dot leaders, page numbers and quotes normalized away."""
    s = re.sub(r"[.\s_…|]*\b(F-)?\d{0,3}\s*$", "", " ".join(s.split()))
    return s.strip(" .:|*").replace("’", "'")


def _heading_key(label: str) -> str | None:
    if not label or len(label) > 160:
        return None
    for key, pat in _COMPILED:
        if pat.fullmatch(label):
            return key
    return None


def _slice(text: str, marks: list[tuple[int, str]]) -> dict[str, tuple[int, int]]:
    """Cut between consecutive marks. Per key the LARGEST slice wins, because a
    heading also appears in the table of contents, where its slice is tiny."""
    marks = sorted(set(marks))
    spans: dict[str, tuple[int, int]] = {}
    for i, (pos, key) in enumerate(marks):
        end = marks[i + 1][0] if i + 1 < len(marks) else len(text)
        if key.startswith("_"):
            continue
        if key not in spans or end - pos > spans[key][1] - spans[key][0]:
            spans[key] = (pos, end)
    return spans


def _part_two(text: str) -> int | None:
    """Start of Part II (exhibits, signatures), which follows the financials."""
    hits = [m.start() for m in re.finditer(
        r"^(part ii[\s.:-]*)?information not required in (the )?prospectus\s*$", text,
        re.IGNORECASE | re.MULTILINE)]
    return hits[-1] if hits else None


def sections_from_toc(text: str, offsets: dict[str, int],
                      links: list[tuple[str, str]]) -> tuple[dict[str, str], dict[str, str]]:
    """Slice using the filing's own table-of-contents links.

    A label can be split over several adjacent links ('INDUSTRY, MARKET' ',' 'AND
    OTHER DATA'), so consecutive links to one target are joined first. The first
    ALL-CAPS label for a key wins, since that is the table of contents and not a
    cross-reference in the body.
    """
    joined: list[list[str]] = []
    for label, target in links:
        if joined and joined[-1][1] == target:
            joined[-1][0] += " " + label
        else:
            joined.append([label, target])

    chosen: dict[str, tuple[bool, str]] = {}
    boundaries: set[str] = set()
    for raw, target in joined:
        if target not in offsets:
            continue
        label = _label(raw)
        key = _heading_key(label)
        if key is None:
            continue
        if key == "_boundary":
            boundaries.add(target)
        elif key not in chosen or (label.isupper() and not chosen[key][0]):
            chosen[key] = (label.isupper(), target)

    marks = [(offsets[t], k) for k, (_, t) in chosen.items()]
    marks += [(offsets[t], "_boundary") for t in boundaries]
    p2 = _part_two(text)
    if p2 is not None:
        marks.append((p2, "_boundary"))
    spans = _slice(text, marks)
    sections = {k: text[a:b].strip() for k, (a, b) in spans.items()}
    return sections, {k: chosen[k][1] for k in spans}


def extract_sections(text: str) -> dict[str, str]:
    """Slice plain text by headings that stand alone on their own line."""
    upper: list[tuple[int, str]] = []
    title: list[tuple[int, str]] = []
    pos = 0
    for line in text.splitlines(keepends=True):
        label = _label(line)
        key = _heading_key(label)
        if key:
            (upper if label.isupper() else title).append((pos, key))
        pos += len(line)
    # Real section headings are upper case in nearly every S-1. Title-case lines
    # are usually sub-headings, so they only count for keys never seen upper case.
    seen = {k for _, k in upper}
    marks = upper + [(p, k) for p, k in title if k not in seen and k != "_boundary"]
    return {k: text[a:b].strip() for k, (a, b) in _slice(text, marks).items()}


# ---- building an S1Filing -------------------------------------------------

def from_text(text: str, *, company: str, accession: str | None = None,
              filing_date: str | None = None, source_url: str | None = None,
              cik: str | None = None, form: str = "S-1") -> S1Filing:
    """Build an S1Filing from plain text (offline fixture path)."""
    ref = FilingRef(company=company, cik=cik, accession=accession, form=form,
                    filing_date=filing_date, source_url=source_url)
    return S1Filing(ref=ref, sections=extract_sections(text), full_text=text,
                    total_chars=len(text))


def from_html(html: str, ref: FilingRef) -> S1Filing:
    """Build an S1Filing from filing HTML: contents links first, headings second."""
    text, offsets, links = html_to_text(html)
    sections, anchors = sections_from_toc(text, offsets, links)
    method = "toc-anchors"
    if not all(k in sections for k in ("risk_factors", "business", "mdna")):
        by_heading = extract_sections(text)
        if sum(map(len, by_heading.values())) > sum(map(len, sections.values())):
            sections, anchors, method = by_heading, {}, "headings"
    return S1Filing(ref=ref, sections=sections, full_text=text, anchors=anchors,
                    method=method, total_chars=len(text))


def list_filings(ticker_or_cik: str, *, identity: str | None = None) -> tuple[object, list]:
    """(company, registration filings newest first). S-1 first, then F-1, which
    is what a foreign issuer files instead."""
    set_sec_identity(identity)
    from edgar import Company  # type: ignore

    company = Company(ticker_or_cik)
    for form in ("S-1", "F-1"):
        found = company.get_filings(form=form)  # includes amendments (/A)
        if found is not None and len(found):
            return company, list(found)
    raise LookupError(f"No S-1 or F-1 on file for {ticker_or_cik!r}")


def fetch_latest_s1(ticker_or_cik: str, *, accession: str | None = None,
                    identity: str | None = None) -> S1Filing:
    """Fetch the newest S-1/F-1 (amendments included) from EDGAR, or a given one.

    A company that has not listed yet has no ticker, so pass its CIK.
    """
    company, found = list_filings(ticker_or_cik, identity=identity)
    if accession:
        found = [f for f in found if f.accession_no == accession]
        if not found:
            raise LookupError(f"{accession} is not an S-1/F-1 of {ticker_or_cik!r}")
    filing = found[0]
    ref = FilingRef(
        company=getattr(company, "name", str(ticker_or_cik)),
        cik=str(getattr(company, "cik", "") or "") or None,
        accession=filing.accession_no,
        form=filing.form,
        filing_date=str(filing.filing_date or "") or None,
        source_url=filing.filing_url,
    )
    cached = CACHE / f"{filing.accession_no}.html"
    if cached.exists():
        html = cached.read_text()
    else:
        html = filing.html()
        if not html:
            raise LookupError(f"{filing.accession_no} has no HTML document")
        CACHE.mkdir(exist_ok=True)
        cached.write_text(html)
    return from_html(html, ref)
