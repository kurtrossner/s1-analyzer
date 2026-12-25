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
import re
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path

import analyzer as az
import filings as flg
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
    pool = nc.figures(evidence, nc.declared_scale(declared), evidence=True)
    return all(nc.supported(n, pool) for n in nums)


for want, claim, evidence, declared in [
    (True, "revenue of $1.67B", "Total revenue $1,673,269", "in thousands"),
    (True, "revenue of $18.7B", "Revenue 18,674", "in millions"),
    (True, "raised $75.0B", "New investors 74,999,999,925", "in millions"),
    (True, "grew 31%", "increased $394.8 million, or 31%", ""),
    (True, "margin of -47%", "Net margin (47)% (16)% (2)%", ""),
    (False, "margin of 47%", "Net income (loss) (47) (16) (2)", ""),
    (True, "8.6M members", "our 8.6 million Active Members", ""),
    (True, "6+ products", "six or more products", ""),
    (True, "ARPU of ~$66", "ARPU $65.70", ""),
    (True, "S-1 shows Q1'25 Class B and a 10-K", "nothing numeric here", ""),
    (False, "revenue of $1.67M", "Total revenue $1,673,269", "in thousands"),
    (False, "revenue of $1.76B", "Total revenue $1,673,269", "in thousands"),
    (False, "grew 412%", "increased $394.8 million, or 31%", ""),
    (False, "loss of $900M", "We have a history of net losses", ""),
    (False, "3.6x growth", "Net loss 71,114 257,691", ""),
    # Units never cross: a year, a term, a vote or a price is not money or a share.
    (False, "fined $2 billion", "in May 2024, we entered into a Consent Order", ""),
    (False, "36% of revenue", "initial 36-month terms ending in November 2025", ""),
    (False, "rose $33.2M", "increased by $4,659 million, or 33.2%", ""),
    (False, "nets $25 million", "offering price of $25.00 per share", ""),
    (False, "nets $25 thousand", "offering price of $25.00 per share", "in thousands"),
    (False, "20x revenue", "Class B stock carries 20 votes per share", ""),
    (False, "20 times revenue", "Class B stock carries 20 votes per share", ""),
    (False, "a $196 million fine", "covering 196 million Americans", ""),
    (False, "8.6M members", "costs of $8.6 million", ""),
    (False, "a $2 fee", "two manufacturing partners", ""),
    (False, "2024 employees", "in May 2024, we entered into a Consent Order", ""),
    (False, "faces 2024 lawsuits", "in May 2024, we entered into a Consent Order", ""),
    (True, "In 2024 members lifted revenue 31%", "increased $394.8 million, or 31%", ""),
    (False, "a $25-million raise", "offering price of $25.00 per share", ""),
    (False, "raises $25 mn", "offering price of $25.00 per share", ""),
    (False, "a 36-percent cut", "initial 36-month terms ending in November 2025", ""),
    (True, "a $20-billion loan", "bridge loan credit agreement for $20,000 million", ""),
    (False, "$2,025 a year", "relationship as of March 31, 2025.1 Being the primary account", ""),
    (False, "Note 90% of revenue is from one bank", "Total revenue $1,673,269", "in thousands"),
    (False, "In March 31% of members left", "Total revenue $1,673,269", "in thousands"),
    (False, "made just $66M", "ARPU (dollars per month) (1) $66 $86 $81", "in millions"),
    (False, "made $10.3M", "Starlink Subscribers (in millions) (1) 10.3 5.0 8.9", "in millions"),
    (False, "seeks $2,500", "a monetary award in the range of € 250 to € 2,500 per person", ""),
    (False, "nets $1B", "net proceeds of $599.7 million", ""),
    (False, "revenue of $2B", "Total revenue $1,673,269", "in thousands"),
    (True, "a $4.66B increase", "increased by $4,659 million, or 33.2%", ""),
    (True, "a price of $25", "offering price of $25.00 per share", "in thousands"),
    (True, "8.9M subscribers", "Starlink Subscribers (in millions) 10.3 5.0 8.9", "in millions"),
    (True, "lost $1.94B", "Income (loss) from operations (1,943) 27", "in millions"),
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
check("quoted number that cancels out rejected",
      nc.check_derived("57%", "1673269 - 1673269 + 12*4 + 3*3", ev))
check("quoted number divided away rejected", nc.check_derived("48%", "1673269 / 1673269 * 12 * 4", ev))
check("stacked constants rejected", nc.check_derived("6,023,768,400", "1673269 * 12 * 3 * 100", ev))
check("a decline cannot pass as growth", nc.check_derived("24%", "(1278455 / 1673269 - 1) * 100", ev))
check("a decline written as a decline passes",
      nc.check_derived("-24%", "(1278455 / 1673269 - 1) * 100", ev) is None
      and nc.check_derived("24%", "(1 - 1278455 / 1673269) * 100", ev) is None)
mixed = nc.figures("Total revenue $1,673,269 $1,278,455 Has a 36-month term, 82.4% of votes, 20 votes, "
                   "a price of $25.00 per share", Decimal(1000), evidence=True)
for value, expr in (("36%", "36"), ("25%", "25.00"), ("20x", "20"), ("0.31%", "1673269 / 1278455 - 1"),
                    ("131x", "1673269 / 1278455 * 100"), ("$131", "1673269 / 1278455 * 100"),
                    ("$1.31", "1673269 / 1278455"), ("394,814,000", "1673269 - 1278455"),
                    ("36%", "36 / 25.00 * 25.00"), ("29%", "(1673269 / 1278455 - 1 - 1 + 1) * 100")):
    check(f"{value} from {expr!r} rejected", bool(nc.check_derived(value, expr, mixed)))
for value, expr in (("17.6%", "100 - 82.4"), ("1.31x", "1673269 / 1278455"),
                    ("14%", "((1673269 / 1278455) ** (1/2) - 1) * 100")):
    check(f"{value} from {expr!r} passes", nc.check_derived(value, expr, mixed) is None,
          nc.check_derived(value, expr, mixed))
check("a runaway product is refused, not a crash",
      nc.check_derived("5", "1673269 * 1278455 * 1673269 * 1278455", ev))
check("a deeply nested expression is refused, not a crash", nc.check_derived("5%", "-" * 3000 + "31", ev))
for bad in ("__import__('os')", "1/0", "2**9999", "a+1"):
    check(f"expression {bad!r} rejected", bool(nc.check_derived("1%", bad, ev)))

# ---- 3. the gate -----------------------------------------------------------
print("\n== 3. Provenance gate (offline) ==")
REV = "Total revenue | $1,673,269 | $1,278,455"
LOSS = "Net loss | $(25,341) | $(203,202)"
UNIT_CUT = re.search(r".{20,40}\$240\.0(?= million)", " ".join(doc.sections["use_of_proceeds"].split())).group(0)
LONG = (" ".join(doc.sections["risk_factors"].split()) * 2)[:az.MAX_QUOTE + 40]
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
    ev = copy.deepcopy(good)
    ev["valuation"]["inputs"]["ps_low"]["comps"]["metric"] = "ev_to_revenue"
    ev["valuation"]["inputs"]["cash_tax"] = ev["valuation"]["inputs"].pop("price")
    ev["valuation"]["references"] = {"offering_implied": "shares * cash_tax"}
    ev_comps = {**comps, "peers": {k: {**p, "ev_to_revenue": "2"} for k, p in comps["peers"].items()}}
    check("an EV multiple is labelled enterprise value whatever the inputs are called",
          az.load_llm_findings(doc, ev, ev_comps).valuation.basis == "enterprise value")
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
rejects("a loss quoted without its closing parenthesis", "cuts a word or figure short",
        f0(text="Net loss.", evidence=[{"section": "mdna", "quote": "Net loss | $(25,341) | $(203,202"}]))
rejects("a quote cut before its unit", "cuts a word or figure short", f0(
    text="Raises $240.", evidence=[{"section": "use_of_proceeds", "quote": UNIT_CUT}]))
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
rejects("a range built from constants", "Every number must be a named input",
        val(low="revenue - revenue + 100 * 1000 * 1000000", high="2 * revenue"))
rejects("a typed-in multiple", "Every number must be a named input", val(low="revenue * 4"))
rejects("a range that ignores the filing", "does not depend on",
        val(low="revenue / revenue * ps_low"))
rejects("a range stated in the method", "without figures", val(method="Fair value is $50B to $80B."))
rejects("a range stated in a label", "lower_snake_case", val(references={"worth_50b": "shares * price"}))
rejects("a loss used as a positive input", "is not in its quote", lambda p: p["valuation"]["inputs"].update(
    revenue={"value": "$25.341 million", "section": "mdna", "quote": LOSS}))
rejects("a quote too long to print", "split it", f0(evidence=[{"section": "risk_factors", "quote": LONG}]))
rejects("too many quotes on one claim", "quotes, the limit is",
        lambda p: p["findings"][0].update(evidence=p["findings"][0]["evidence"] * (az.MAX_QUOTES + 1)))
rejects("a derived field that is not a list", "derived must be a list", f0(derived="x"))
rejects("a derived entry that is not an object", "derived must be a list", f0(derived=["x"]))
rejects("valuation inputs that are not an object", "inputs must be an object", val(inputs=["x"]))
rejects("an input that cancels out", "has no effect", val(low="revenue * ps_low * ps_high / ps_high"))
rejects("a per-share value shown as a company total", "company total",
        val(low="revenue * ps_low / shares", high="revenue * ps_high / shares"))
rejects("a peer file with a made-up date", "is not a date", lambda p: None, {**comps, "as_of": "banana"})
rejects("a peer file with no source", "needs a source", lambda p: None, {**comps, "source": ""})
rejects("a peer multiple that is not a number", "is not a number", lambda p: None,
        {**comps, "peers": {**comps["peers"], "FFF": {"price_to_sales": "n/a"}}})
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

with_loss = copy.deepcopy(good)
with_loss["valuation"]["inputs"]["loss"] = {"value": "-$25.341 million", "section": "mdna", "quote": LOSS}
with_loss["valuation"]["high"] = "revenue * ps_high + loss"
check("a loss can be used as a negative input",
      az.load_llm_findings(doc, with_loss, comps).valuation.high == Decimal("6667735000"))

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
