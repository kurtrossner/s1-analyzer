"""
run.py -- CLI for the S-1 Analyzer.

The analyst is an LLM session driving this CLI. Its JSON must pass
analyzer.load_llm_findings() before anything renders.

  filings <ticker|CIK>     List the S-1 / F-1 filings on EDGAR.
  dump <ticker|CIK>        Fetch the newest one, slice it, and write
                           outputs/sections-<company>.json plus one readable
                           text file per section. --accession picks another
                           filing, --fixture uses the offline sample.
  comps T1 T2 T3 ...       Save a dated peer-multiple snapshot.
  brief --dump F --findings F [--comps F] [--keywords]
                           Run the gate and render the brief. Exit 1 on failure.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path

import analyzer as az
import filings as flg
import market_data as md
import report as rpt

HERE = Path(__file__).resolve().parent
OUTPUTS = rpt.OUTPUTS


def fixture_filing() -> flg.S1Filing:
    return flg.from_text((HERE / "fixtures" / "synthetic_s1.txt").read_text(),
                         company="Northwind Robotics (SYNTHETIC)",
                         accession="0000000000-00-000000", filing_date="2026-01-01")


def filing_to_dump(f: flg.S1Filing) -> dict:
    return {"schema_version": flg.SCHEMA_VERSION, "ref": asdict(f.ref),
            "method": f.method, "total_chars": f.total_chars,
            "anchors": f.anchors, "sections": f.sections}


def filing_from_dump(d: dict) -> flg.S1Filing:
    if d.get("schema_version") != flg.SCHEMA_VERSION:
        raise SystemExit(f"This dump is schema v{d.get('schema_version')}, need "
                         f"v{flg.SCHEMA_VERSION}. Older dumps hold mis-sliced sections. "
                         f"Run dump again.")
    return flg.S1Filing(ref=flg.FilingRef(**d["ref"]), sections=d["sections"],
                        anchors=d["anchors"], method=d["method"],
                        total_chars=d["total_chars"])


def cmd_filings(args) -> int:
    company, found = flg.list_filings(args.company)
    print(f"{company.name} (CIK {company.cik})")
    for f in found:
        print(f"  {f.form:6s} {f.filing_date}  {f.accession_no}")
    return 0


def cmd_dump(args) -> int:
    f = fixture_filing() if args.fixture else \
        flg.fetch_latest_s1(args.company, accession=args.accession)
    OUTPUTS.mkdir(exist_ok=True)
    name = rpt.slug(f.ref.company)
    out = OUTPUTS / f"sections-{name}.json"
    out.write_text(json.dumps(filing_to_dump(f), indent=2))
    text_dir = OUTPUTS / f"sections-{name}"
    text_dir.mkdir(exist_ok=True)
    for old in text_dir.glob("*.txt"):
        old.unlink()
    for key, text in f.sections.items():
        (text_dir / f"{key}.txt").write_text(text)

    print(f"{f.ref.company} | {f.ref.form} filed {f.ref.filing_date} | {f.ref.accession}")
    print(f"WROTE {out}")
    print(f"READ  {text_dir}/<section>.txt")
    for key, text in f.sections.items():
        print(f"  {key:24s} {len(text):>9,} chars")
    print(f"coverage {f.coverage():.0%} of the filing, sliced by {f.method}")
    if f.missing_sections():
        print(f"WARNING missing core sections: {f.missing_sections()}")
    if f.thin_sections() and not args.fixture:
        print(f"WARNING too short to be real, read the filing by hand: {f.thin_sections()}")
    return 0


def cmd_comps(args) -> int:
    comps = md.fetch_comps(args.tickers)
    OUTPUTS.mkdir(exist_ok=True)
    out = OUTPUTS / f"comps-{comps['as_of'][:10]}-{'-'.join(comps['peers']).lower()[:60]}.json"
    out.write_text(json.dumps(comps, indent=2))
    cols = list(md.METRICS)
    print(f"{'':7s}" + "".join(f"{c:>16s}" for c in cols))
    for sym, row in comps["peers"].items():
        if "error" in row:
            print(f"{sym:7s} FAILED {row['error']}")
            continue
        print(f"{sym:7s}" + "".join(
            f"{float(row[c]):>16.2f}" if row[c] is not None else f"{'n/a':>16s}" for c in cols))
    for stat in ("p25", "median", "p75"):
        cells = []
        for c in cols:
            try:
                cells.append(f"{md.comps_stat(comps, c, stat):>16.2f}")
            except ValueError:
                cells.append(f"{'-':>16s}")
        print(f"{stat:7s}" + "".join(cells))
    print(f"WROTE {out}")
    return 0


def cmd_brief(args) -> int:
    filing = filing_from_dump(json.loads(Path(args.dump).read_text()))
    try:
        payload = json.loads(Path(args.findings).read_text())
        comps = md.load_comps(args.comps) if args.comps else None
        findings = az.load_llm_findings(filing, payload, comps)
    except (az.LLMFindingsError, ValueError) as e:
        print("PROVENANCE GATE: FAIL")
        print(e)
        return 1
    if args.keywords:
        findings.keyword_hits = az.scan_keywords(filing)
    path = rpt.write(findings)
    print(f"PROVENANCE GATE: PASS ({len(findings.findings)} findings, "
          f"{findings.numbers_checked} numbers checked)")
    print(f"WROTE {path}")
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    f = sub.add_parser("filings", help="list S-1 / F-1 filings")
    f.add_argument("company")
    f.set_defaults(fn=cmd_filings)

    d = sub.add_parser("dump", help="fetch and slice a filing")
    d.add_argument("company", nargs="?", help="ticker, or CIK if not listed yet")
    d.add_argument("--accession", help="a specific filing instead of the newest")
    d.add_argument("--fixture", action="store_true")
    d.set_defaults(fn=cmd_dump)

    c = sub.add_parser("comps", help="save a peer-multiple snapshot")
    c.add_argument("tickers", nargs="+")
    c.set_defaults(fn=cmd_comps)

    b = sub.add_parser("brief", help="run the gate and render the brief")
    b.add_argument("--dump", required=True)
    b.add_argument("--findings", required=True)
    b.add_argument("--comps", help="snapshot file from the comps command")
    b.add_argument("--keywords", action="store_true", help="append the keyword cross-check")
    b.set_defaults(fn=cmd_brief)

    args = p.parse_args()
    if args.cmd == "dump" and not args.fixture and not args.company:
        p.error("dump needs a ticker, a CIK, or --fixture")
    try:
        return args.fn(args)
    except (LookupError, FileNotFoundError, RuntimeError) as e:
        print(f"ERROR {e}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
