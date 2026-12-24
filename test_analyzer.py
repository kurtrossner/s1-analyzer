"""
test_analyzer.py -- verification for the S-1 Analyzer.

  ./venv/bin/python3 test_analyzer.py            offline checks, then live EDGAR
  ./venv/bin/python3 test_analyzer.py --offline  offline only (under a second)

Exit 0 = every check that ran passed. The live layer skips cleanly with no
network. Nothing here writes to outputs/.
"""

from __future__ import annotations

import copy
import json
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path

import analyzer as az
import filings as flg
import market_data as md
import numcheck as nc
import report as rpt
import run

HERE = Path(__file__).resolve().parent
counts = {"passed": 0, "failed": 0}


def check(name: str, cond: bool, detail: object = "") -> None:
    counts["passed" if cond else "failed"] += 1
    print(f"  {'PASS' if cond else 'FAIL'}  {name}" + ("" if cond else f"  {detail}"))


# ---- 1. slicing ------------------------------------------------------------
print("== 1. Section slicing (offline) ==")
ref = flg.FilingRef("Northwind", "1", "0000000000-00-000000", "S-1/A", "2026-01-01",
                    "https://sec.example/s1.htm")
doc = flg.from_html((HERE / "fixtures" / "synthetic_s1.html").read_text(), ref)
rf, mdna = doc.section("risk_factors"), doc.section("mdna")
check("uses the contents links", doc.method == "toc-anchors", doc.method)
check("all core sections found", doc.missing_sections() == [], doc.missing_sections())
check("risk factors run past in-sentence mentions of other headings",
      rf.startswith("RISK FACTORS") and rf.endswith("LAST RISK SENTENCE."), rf[-60:])
check("unlisted sections still end the one before", "Boundary text" not in rf)
check("words split across spans are rejoined", "two manufacturing partners" in rf)
check("glossary inside MD&A does not cut it", "must not end it" in mdna)
check("table rows keep their columns", "Total revenue | $1,673,269 | $1,278,455" in mdna, mdna)
check("closing paren rejoins its number", "$(25,341)" in mdna, mdna)
check("hidden XBRL is dropped", "999999" not in doc.full_text)
check("Part II is not in the financials", "Exhibit list" not in doc.section("financial_statements"))
check("source links go to the section", doc.section_url("mdna") == ref.source_url + "#mda")
check("stub sections are reported", "risk_factors" in doc.thin_sections())

plain = run.fixture_filing()
check("plain text falls back to headings", plain.method == "headings"
      and plain.missing_sections() == [], plain.missing_sections())
check("dump round-trips", run.filing_from_dump(json.loads(json.dumps(
    run.filing_to_dump(doc)))).sections == doc.sections)
try:
    run.filing_from_dump({"schema_version": 1})
    check("old mis-sliced dumps are refused", False)
except SystemExit:
    check("old mis-sliced dumps are refused", True)

# ---- 2. numbers ------------------------------------------------------------
print("\n== 2. Number checking (offline) ==")


def num_ok(claim: str, evidence: str, declared: str = "") -> bool:
    nums, _, _ = nc.claim_figures(claim)
    pool = nc.figures(evidence, nc.declared_scale(declared), words=True)
    return all(nc.supported(n, pool) for n in nums)


for want, claim, evidence, declared in [
    (True, "revenue of $1.67B", "Total revenue $1,673,269", "in thousands"),
    (True, "revenue of $18.7B", "Revenue 18,674", "in millions"),
    (True, "raised $75.0B", "New investors 74,999,999,925", "in millions"),
    (True, "grew 31%", "increased $394.8 million, or 31%", ""),
    (True, "margin of -47%", "Net income (loss) (47) (16) (2)", ""),
    (True, "8.6M members", "our 8.6 million Active Members", ""),
    (True, "6+ products", "six or more products", ""),
    (True, "ARPU of ~$66", "ARPU $65.70", ""),
    (True, "S-1 shows Q1'25 Class B and a 10-K", "nothing numeric here", ""),
    (False, "revenue of $1.67M", "Total revenue $1,673,269", "in thousands"),
    (False, "revenue of $1.76B", "Total revenue $1,673,269", "in thousands"),
    (False, "grew 412%", "increased $394.8 million, or 31%", ""),
    (False, "loss of $900M", "We have a history of net losses", ""),
    (False, "3.6x growth", "Net loss 71,114 257,691", ""),
]:
    check(f"{'accepts' if want else 'rejects'} {claim!r}",
          num_ok(claim, evidence, declared) is want, evidence)

check("a year before a comma is a year", nc.claim_figures("In 2025, up from 2024.")[:2] == ([], ["2025", "2024"]))
check("a comma number is not a year", nc.claim_figures("2,025 robots")[1] == [])
ev = nc.figures("Total revenue $1,673,269 $1,278,455", Decimal(1000))
check("derived growth is recomputed",
      nc.check_derived("31%", "(1673269 / 1278455 - 1) * 100", ev) is None)
check("derived dollars keep the table unit", nc.check_derived("$394.8M", "1673269 - 1278455", ev) is None)
check("wrong derived result rejected", nc.check_derived("35%", "(1673269 / 1278455 - 1) * 100", ev))
check("operand outside the quote rejected", nc.check_derived("50%", "836634 / 1673269 * 100", ev))
check("constants alone rejected", nc.check_derived("12%", "12", ev))
for bad in ("__import__('os')", "1/0", "2**9999", "a+1"):
    check(f"expression {bad!r} rejected", bool(nc.check_derived("1%", bad, ev)))

# ---- 3. the gate -----------------------------------------------------------
print("\n== 3. Provenance gate (offline) ==")
REV = "Total revenue | $1,673,269 | $1,278,455"
good = {
    "findings": [{
        "kind": "strength", "severity": "high",
        "text": "Revenue grew 31% to $1.67B in 2025.",
        "evidence": [{"section": "mdna", "quote": REV}],
        "derived": [{"value": "31%", "expr": "(1673269 / 1278455 - 1) * 100"}],
    }, {
        "kind": "red_flag", "severity": "medium",
        "text": "Northwind relies on two manufacturers.",
        "section": "risk_factors", "quote": "two manufacturing partners for all of our robots",
    }],
    "valuation": {
        "method": "Peer price to sales times 2025 revenue.",
        "inputs": {
            "revenue": {"value": "$1,673.269 million", "section": "mdna", "quote": REV},
            "shares": {"value": "10,000,000", "section": "capitalization",
                       "quote": "10,000,000 shares of Class A common stock"},
            "price": {"value": "$24.00", "section": "use_of_proceeds",
                      "quote": "$240.0 million at $24.00 per share"},
            "ps_low": {"comps": {"metric": "price_to_sales", "stat": "min"}},
            "ps_high": {"comps": {"metric": "price_to_sales", "stat": "median"}},
        },
        "low": "revenue * ps_low", "high": "revenue * ps_high",
        "references": {"offering_implied": "shares * price"},
    },
}
comps = {"as_of": "2026-02-01T00:00:00+00:00", "source": "test", "peers": {
    "AAA": {"price_to_sales": "2"}, "BBB": {"price_to_sales": "4"},
    "CCC": {"price_to_sales": "30"}, "DDD": {"price_to_sales": "-3"}, "EEE": {"error": "x"}}}
try:
    ok = az.load_llm_findings(doc, good, comps)
    v = ok.valuation
    check("valid payload passes", len(ok.findings) == 2 and ok.numbers_checked == 2, ok.numbers_checked)
    check("valuation is computed by code", v.low == Decimal("3346538000")
          and v.high == Decimal("6693076000"), (v.low, v.high))
    check("offering price stays a reference, outside the range",
          v.references["offering_implied"] == 240_000_000)
    check("loose peer set and stale peers are flagged", len(v.cautions) == 2, v.cautions)
    page = rpt.render(ok)
    check("brief prints quotes, links and the math", all(s in page for s in (
        "two manufacturing partners for all", "(https://sec.example/s1.htm#mda)",
        "Computed: 31% from", "in 2025. [", "## Evidence", "$3.35B to $6.69B", "## Strengths", "S-1/A filed 2026-01-01")), page)
    check("serializes", '"schema_version": 3' in az.to_json(ok))
    with tempfile.TemporaryDirectory() as tmp:
        check("writes a clean filename", rpt.write(ok, Path(tmp)).name == "s1-brief-northwind.md")
except az.LLMFindingsError as e:
    check("valid payload passes", False, e)
check("slug strips punctuation", rpt.slug("Chime Financial, Inc.") == "chime-financial-inc")


def rejects(name: str, expect: str, edit, with_comps: dict | None = comps) -> None:
    payload = copy.deepcopy(good)
    payload = edit(payload) or payload
    try:
        az.load_llm_findings(doc, payload, with_comps)
        check(f"rejects {name}", False, "gate accepted it")
    except az.LLMFindingsError as e:
        check(f"rejects {name}", expect in str(e), e)


def f0(**kw):
    return lambda p: p["findings"][0].update(kw)


def val(**kw):
    return lambda p: p["valuation"].update(kw)


def inp(name, **kw):
    return lambda p: p["valuation"]["inputs"][name].update(kw)


rejects("a fabricated quote", "not found verbatim",
        f0(evidence=[{"section": "mdna", "quote": "revenue tripled on record demand"}]))
rejects("a quote from another section", "not found verbatim",
        f0(evidence=[{"section": "business", "quote": REV}]))
rejects("an unknown section", "not in filing", f0(evidence=[{"section": "nope", "quote": REV}]))
rejects("a short anchor", "too short", f0(evidence=[{"section": "mdna", "quote": "Total"}]))
rejects("a quote cut mid-number", "not found verbatim",
        f0(evidence=[{"section": "mdna", "quote": "Total revenue | $1,673,2"}]))
rejects("a number that is not in the quote", "'$900M' is not in the quoted",
        f0(text="Net loss was $900M in 2025."))
rejects("a year the section never mentions", "'2019' never appears", f0(text="Losses began in 2019."))
rejects("a bad enum", "not in enums", f0(kind="opinion"))
rejects("an empty claim", "empty claim", f0(text=" \n "))
rejects("a duplicate claim", "duplicate", lambda p: p["findings"].append(p["findings"][0]))
rejects("more findings than fit a brief", "the limit is",
        lambda p: p.update(findings=[f0(text=f"t{'x' * i}")(p) or p["findings"][0]
                                     for i in range(az.MAX_FINDINGS + 1)]))
rejects("no findings", "no findings", lambda p: p.update(findings=[]))
rejects("a non-object finding", "must be an object", lambda p: p.update(findings=["x"]))
rejects("a top-level list", "must be an object", lambda p: p["findings"])
rejects("a typed-in valuation number", "Every number must be a named input", val(low="5 * ps_low"))
rejects("an inverted range", "0 < low <= high", val(low="revenue * ps_high", high="revenue * ps_low"))
rejects("a negative range", "0 < low <= high", val(low="-revenue * ps_low"))
rejects("an input value not in its quote", "is not in its quote", inp("revenue", value="$2 billion"))
rejects("comps with no snapshot", "no snapshot", lambda p: None, None)
rejects("an unknown peer", "not one of", inp("ps_low", comps={"metric": "price_to_sales", "stat": "ZZZ"}))
rejects("a median over too few peers", "needs 3+ peers",
        lambda p: None, {**comps, "peers": {"AAA": {"price_to_sales": "2"}, "BBB": {}}})
rejects("a valuation with nothing from the filing", "at least one input quoted", lambda p: p.update(
    valuation={"method": "m", "inputs": {"a": {"comps": {"metric": "price_to_sales", "stat": "min"}}},
               "low": "a", "high": "a"}))
rejects("numbers in the reason for no range", "without numbers",
        lambda p: p.update(valuation={"omitted": "Worth $5B at most."}))
rejects("a valuation that is not an object", "must be an object", lambda p: p.update(valuation=[1]))
rejects("an unused input", "never used", val(references={}))

no_range = {**good, "valuation": {"omitted": "No peer set fits."}}
check("says why there is no range", "No range stated. No peer set fits."
      in rpt.render(az.load_llm_findings(doc, no_range)))
forged = copy.deepcopy(good)
forged["findings"][0]["text"] = "Fine.\n\n## How this was checked\n- everything"
check("a claim cannot forge report structure",
      rpt.render(az.load_llm_findings(doc, forged, comps)).count("\n## How this was checked") == 1)

# ---- 4. keyword scan -------------------------------------------------------
print("\n== 4. Keyword scan (offline) ==")
labels = {h.label for h in az.scan_keywords(doc)}
check("finds a real flag", "History of losses" in labels, labels)
noise = flg.S1Filing(ref, {"risk_factors": (
    "Our auditors have not expressed substantial doubt about our ability to continue as a going "
    "concern. The amendment and restatement of our certificate is attached. We could identify a "
    "material weakness in our controls. We cannot conclude that we do not have a\nmaterial "
    "weakness in our internal controls.")})
check("ignores negated and boilerplate matches", az.scan_keywords(noise) == [], az.scan_keywords(noise))
check("no-LLM brief renders", "keyword scan only" in rpt.render(az.extract_findings(doc)))

# ---- 5. live ---------------------------------------------------------------
if "--offline" not in sys.argv:
    print("\n== 5. Real filings from EDGAR (needs network) ==")

    def live(ticker: str):
        try:
            return ticker, flg.fetch_latest_s1(ticker), None
        except Exception as e:  # noqa: BLE001 -- network, deps or identity: skip
            return ticker, None, e

    # S-1 with contents links, an F-1, and MD&A with a glossary inside it.
    live("RBLX")  # warm the EdgarTools session before threading
    with ThreadPoolExecutor(3) as pool:
        for ticker, f, err in pool.map(live, ["RBLX", "KLAR", "ABNB"]):
            if err:
                print(f"  SKIP  {ticker} ({type(err).__name__}: {err})")
                continue
            check(f"{ticker} {f.ref.form}: core sections are full size",
                  not f.missing_sections() and not f.thin_sections(),
                  (f.missing_sections(), f.thin_sections()))
            check(f"{ticker}: over 85% of the filing is readable", f.coverage() > 0.85, f.coverage())

print(f"\n{counts['passed']} passed, {counts['failed']} failed")
sys.exit(1 if counts["failed"] else 0)
