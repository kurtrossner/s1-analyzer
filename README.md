# S-1 Analyzer

Feed it a pre-IPO company's S-1 filing, get back a one-page investment brief
where **every claim is mechanically verified against the filing before it is
allowed to render**.

Built for the SDSU IPO Investing team's pre-IPO research workflow.

## Why this exists

The standard objection to AI in equity research is hallucination: a model
states a figure, the figure is wrong, and nobody catches it until it's in
front of an investment committee. This tool makes that failure mode
structurally impossible instead of hopefully unlikely:

- The LLM analyst never writes the report. It writes **findings JSON**, and
  every finding must cite a filing section plus a **verbatim quote** (20+
  characters) from that section.
- A provenance gate (`analyzer.load_llm_findings`) checks each quote
  word-for-word against the actual filing text. One paraphrased or invented
  quote and the entire brief is rejected (exit 1).
- Valuation ranges follow the same rule: no filing-anchored source, no range.
  The report says "no range stated" rather than printing an unsourced number.

The rendered brief prints a source tag `[accession:section]` next to every
claim, so it audits itself.

## Example output

Real briefs generated from real EDGAR filings, in [`examples/`](examples/):

- **SpaceX** ([S-1 brief](examples/s1-brief-space-exploration-technologies-corp.md)) —
  12 findings incl. the $6.4B AI-segment operating loss, the $135.00 vs $6.48
  new-vs-existing investor cost basis, and X/xAI related-party debt inside the
  company's own debt stack; sourced valuation range $752B–$1.77T with the
  method printed.
- **Chime** ([S-1 brief](examples/s1-brief-chime-financial-inc.md)) — 14 findings;
  the profitability inflection (net margin -47% → -16% → -2% → positive in
  Q1'25), the ~76%-of-revenue interchange concentration under the Durbin
  small-issuer exemption, and MyPay risk losses tripling +203% YoY; sourced
  valuation range $9.8B–$15.9B against a live consumer-fintech peer set.

The matching `findings-*.json` files show exactly what the analyst produced
and what the gate verified.

## How it works

```
EDGAR S-1 ──▶ filings.py      fetch + slice into canonical sections (raw text retained)
              run.py dump     write sections JSON for the analyst
LLM analyst ─▶ findings JSON  judgment + verbatim quote anchors (untrusted input)
              run.py brief ──▶ analyzer.load_llm_findings()   THE GATE
                               ├─ quote must appear verbatim in the cited section
                               ├─ kind/severity must be controlled enums
                               ├─ valuation must carry a filing-anchored source
                               └─ any violation → whole brief rejected
              report.py       render one-pager, source tag on every line
```

A deterministic keyword scan (`run.py brief --merge-deterministic`) can run
alongside as a cross-check; it proved the pipeline before any model was
trusted to write.

## Quickstart

```bash
python3 -m venv venv && ./venv/bin/pip install -r requirements.txt
cp .env.example .env          # SEC requires "Name email@domain" on requests
./venv/bin/python3 test_analyzer.py            # offline gate: 23 checks
./venv/bin/python3 run.py dump RBLX            # fetch + slice a real S-1
# ... LLM (or you) writes findings.json against the dumped sections ...
./venv/bin/python3 run.py brief \
  --dump outputs/sections-roblox-corp.json --findings findings.json
```

Keyless by design: SEC EDGAR (via edgartools) and yfinance need no API key.

## Design decisions

1. **Provenance is structural, not optional.** Findings carry a
   `SourceRef(accession, section, quote)`; raw section text is retained so
   every figure is re-verifiable. The gate fails the build on any sourceless
   claim.
2. **The model is outside the trust boundary.** Deterministic pipeline was
   built and verified first; the LLM pass is validated input, not trusted
   code. Tested adversarially: a tampered (paraphrased) quote is rejected.
3. **Money is `Decimal`.** No floats in money-bearing fields. Display-only
   peer multiples may be float.
4. **Honest degradation.** Missing sections are reported, not hidden. An
   undefensible valuation renders as "no range stated," never as a made-up
   number.
5. **File-based, single-user, no DB.** Right-sized for a research tool; JSON
   artifacts carry `schema_version` so the format can evolve loudly.

## Verification

`test_analyzer.py` runs 23 checks: section extraction, the deterministic
pipeline, JSON serialization, report rendering, and 8 adversarial cases
proving the gate rejects fabricated quotes, unknown sections, short anchors,
invalid enums, unsourced valuations, and empty payloads. A live EDGAR smoke
test runs when network is available and skips cleanly when not.

## Known limits

- Section slicing is heading-based over flat text; on real filings some
  headers mislabel (S-1 HTML is messy). The quote anchor is the real
  provenance; the section tag is best-effort.
- Peer multiples are trailing/current (yfinance), so comps-based ranges on
  older filings are anachronistic; the method string states this.
- One S-1 per run; no batch mode yet.

## License

MIT. See [LICENSE](LICENSE).
