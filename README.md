# S-1 Analyzer

S-1 Analyzer turns a company's IPO filing into an investment brief. Page one lists the red flags, risks, strengths and valuation. The evidence follows, with a word-for-word quote from the filing for every claim and a link to the section it came from.

An LLM reads the filing and writes its findings as JSON. Code then checks the JSON against the filing text, and if any check fails, no brief is written.

Built for the SDSU IPO Investing team's pre-IPO research.

## Example briefs

**[SpaceX](examples/s1-brief-space-exploration-technologies-corp.md)**, from the S-1/A filed June 3, 2026

- The $135 offering price values the company at about $1.77T, or 94.5x its 2025 revenue.
- Musk will hold 82.4% of the votes, and the bylaws bar class actions.
- SpaceX has to repay a $20B bridge loan with IPO money within six months, unless it refinances first. The use of proceeds section leaves that out.
- The brief gives no valuation range because no peer set fits a mix of launch, broadband and AI compute.

**[Chime](examples/s1-brief-chime-financial-inc.md)**, from the S-1/A filed June 2, 2025

- Transaction and risk losses rose 203% in Q1 2025, mostly from the new MyPay pay advance.
- Debit card fees were 55% of 2024 revenue, at rates that depend on partner banks staying under a $10 billion size limit.
- Going public triggers about $797M of noncash stock expense, so the IPO quarter should show a big loss.
- About 49% of the net proceeds go to taxes on employee stock.
- Peer multiples from December 2026 put the equity at $6.94B to $11.79B. The offering price implied $9.11B.

The JSON behind each brief is in [`examples/`](examples/).

## What the code checks

- Each quote has to appear word for word in the section it cites, and the brief prints it whole. Only typography and layout differences are forgiven.
- Each number in a claim has to be in one of its quotes, allowing for rounding and for tables stated in thousands or millions. If the number is a calculation, the LLM supplies the formula and the code recomputes it from quoted figures.
- Units have to match, so a 36-month contract can't back up "36%" and a $25.00 share price can't back up "$25 million".
- Each year in a claim has to appear in a section the claim cites.
- The LLM can't type a number into a valuation formula. It names the inputs, and each one has to come from a quote in the filing or a dated file of peer multiples. The code does the math.

## What it doesn't check

- Whether a claim is a fair reading of its quote. A claim can call a loss a profit, or use the wrong column or quarter, and still pass.
- Whether another part of the filing changes the picture. An earlier Chime brief said 76% of revenue depended on that $10 billion limit. The 76% was right, but the limit only covers debit cards, which were 55%. Reading the filing again caught it, and the code didn't.
- Numbers written as words, such as "tripled" or "two banks". The code finds numbers by pattern, so odd phrasing can still get past it.
- Whether a formula or a peer group makes sense. Peer multiples are also current when you save them, so on an older filing they come from a different market. The Chime brief uses December 2026 multiples on a June 2025 filing and says so.

So read the quotes before you rely on a claim.

Every brief ends with how much of the filing's text the LLM was given. For both examples it was 93%.

## Run it

It needs Python 3.10 or newer and no API key. The SEC does ask for a name and email with each request, which go in `.env`.

```bash
git clone https://github.com/kurtrossner/s1-analyzer.git && cd s1-analyzer
python3 -m venv venv && ./venv/bin/pip install -r requirements.txt
cp .env.example .env        # then add your name and email
./venv/bin/python3 test_analyzer.py --offline
```

These two commands rebuild the Chime brief from the SEC's copy of the filing.

```bash
./venv/bin/python3 run.py dump 1795586 --accession 0001628280-25-028733
./venv/bin/python3 run.py brief \
  --dump outputs/sections-chime-financial-inc.json \
  --findings examples/findings-chime-financial-inc.json \
  --comps examples/comps-2026-12-23-sofi-hood-nu-afrm-xyz-dave.json \
  --keywords
```

To analyze another company, run `dump` with its ticker, or its CIK if it hasn't listed yet. Have an LLM write findings from the section files it saves, then run `brief` on them. The findings format is in the `load_llm_findings` docstring in `analyzer.py`.

## How it's put together

| File | What it does |
|---|---|
| `filings.py` | Finds the S-1 or F-1 on EDGAR and cuts it into sections using the filing's own table of contents links |
| `numcheck.py` | Decides whether a quote contains a number, and does the arithmetic |
| `analyzer.py` | Holds the findings format and runs the checks |
| `market_data.py` | Saves peer multiples from Yahoo Finance with the date |
| `report.py` | Writes the brief |
| `run.py` | Command line |

## Tests

`test_analyzer.py` runs 154 checks. Of those, 148 run offline and include invented quotes, altered numbers and bad formulas that the code has to reject. The other 6 pull Roblox, Klarna and Airbnb filings from EDGAR.

This is a student research tool, and nothing here is investment advice.

## License

MIT. See [LICENSE](LICENSE).
