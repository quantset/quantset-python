# QuantSet for Python

Put the global stock market inside your agents and code.

| | |
| --- | --- |
| **90,000+** | symbols covered |
| **67** | countries in one schema |
| **36,000+** | companies with financial statements |
| **127M+** | facts from SEC filings since 2000 |
| **4,899** | ETFs you can look through |
| **175,000+** | fund holdings mapped to tickers |
| **42** | currencies with dated FX rates |

**Free to start: 250 credits on signup, no card.** Sample tickers work with no key.

## Questions it can answer

- "Which fast-growing companies are still cheap?"
- "How much of my portfolio is secretly one stock? I hold IVV, QQQ and SMH."
- "Which carmaker is cheapest once you put them in one currency?"
- "Which companies are growing revenue 20%+ with 15%+ free cash flow margins and still trade under 15x EV/FCF?"
- "Are Nvidia insiders selling into the rally, and is it on a pre-arranged 10b5-1 plan?"
- "Who is buying back the most stock while trading at the cheapest multiples?"
- "Where in the AI supply chain is free cash flow growing fastest?"

**[Live API Reference](https://quantset.dev/docs/api)** · **[Quickstart](https://quantset.dev/docs/quickstart)** · **[How We Verify Data](https://quantset.dev/docs/data-quality)** · **[Global Markets](https://quantset.dev/docs/global-markets)** · **[AI Agents & MCP](https://quantset.dev/docs/agents)**

---

## Install & Run in 15 Seconds

```sh
pip install "quantset[pandas]"   # or: pip install "quantset[polars]" / pip install quantset
```

```python
import quantset as qs

# 1. Batch quotes across New York, London, Tokyo & Crypto in one call
quotes = qs.quotes(["us:NVDA", "us:AAPL", "global:SHEL.L", "global:1301.T", "crypto:BTCUSDT"]).to_df()

# 2. Daily OHLCV with evidence-verified split & dividend adjustments
prices = qs.prices("NVDA", limit=250).to_df()

# 3. Reconciled SEC XBRL discrete quarterly statements + Wall Street consensus estimates
inc = qs.income(["NVDA", "AAPL"], period="quarterly", limit_per_instrument=8).to_df()
est = qs.estimates("NVDA", metric="eps").to_df()
```

---

## Institutional Depth, Global Breadth

- **`90,000+` symbols across `67` countries** in one schema and one set of canonical IDs (`us:NVDA`, `global:7203.T`, `global:SHEL.L`, `crypto:BTCUSDT`, `index:SPX`).
- **`36,000+` companies with financial statements** and **`127M+` facts from SEC filings since 2000** (`10-K`, discrete `10-Q`, `Form 13F` institutional holdings, `Form 4` insider trades with Rule 10b5-1 flags, product/geographic segments, debt maturity walls, and `8-K` guidance).
- **`4,899` ETFs you can look through (`175,000+` holdings mapped to tickers):** Unpack any fund to exact weights (`etf_holdings`), or flip it around and find every fund that holds a stock (`get("etf-exposures", ticker="us:NVDA")`).
- **40+ factor point-in-time screener & quant primitives:** Screen by `ROIC`, `EV/FCF`, `EV/EBITDA`, `FFO`, `SMA-200`, and net buyback share shrinkage (`as_of` point-in-time supported), plus dividend-reinvested total return, peak-to-trough drawdowns, and multi-asset USD correlation matrices.
- **Macro & 42 FX currencies:** Daily 1M–30Y U.S. Treasury and TIPS yield curves, CPI/Labor/GDP packs, 10 central bank policy rates, 82 FRED series, and dated FX rates.

```python
with qs.Client() as client:
    # One-call research context bundle: snapshot multiples, 4Y financials, top 13F holders, peers & news
    ctx = client.get("context", ticker="us:NVDA")

    # Reverse ETF look-through: every ETF holding NVDA ordered by portfolio weight
    funds = client.get("etf-exposures", ticker="us:NVDA", limit=25).to_df()

    # Cross-asset USD correlation & volatility matrix
    corr = client.get("analytics/correlations", tickers=["us:NVDA", "global:SHEL.L", "crypto:BTCUSDT"])

    # Snapshot-pinned 40-factor screen: high-ROIC compounders shrinking their share count
    for page in client.paginate("screener", max_pages=3, min_roic=20, max_share_count_change_1y=-2, limit=100):
        print(page.snapshot_id, len(page.data))
```

---

## Checked Before It Reaches Your Code

1. **Filings you can cite:** US statements reconcile to SEC XBRL filings and carry `form`, `accession`, `available_at` (public filing date), and a `citation_url` highlighting the exact line on `sec.gov`.
2. **Null means null, never zero:** Missing or unreported lines return `None` (`null`)—never a silent `0` that distorts margins or valuation averages.
3. **Adjustments with evidence:** Adjusted closes pass a three-way check against raw closes, split continuity, and verified cash dividends (`status: "evidence-verified"`).
4. **True quarters and native units:** Quarterly cash flows are separated from fiscal year-to-date figures (`period_basis: "discrete_quarter"`), and every price states its currency, pence (`GBp`) included.
5. **Snapshots that hold still:** Every response is pinned to `X-Warehouse-Snapshot-Id` so multi-page reads never shift mid-loop.

---

## Built-In Methods (`qs.*` & `client.*`)

| Dataset Group | Methods |
| --- | --- |
| **Prices, Intraday & Sessions** | `instruments`, `quotes`, `prices`, `price_history`, `intraday`, `snapshot`, `get("market-session", ticker="NVDA")` |
| **Fundamentals, Screening & Peers** | `screener`, `fundamentals`, `get("financial-metrics", ticker="NVDA")`, `get("peers", ticker="NVDA")`, `get("context", ticker="NVDA")` |
| **Returns, Risk & Correlations** | `get("returns", ticker="NVDA")`, `get("total-return", ticker="NVDA")`, `get("drawdowns", ticker="NVDA")`, `get("analytics/correlations", ...)` |
| **Estimates, Consensus & Calendars** | `estimates`, `earnings`, `get("analyst-consensus", ticker="NVDA")`, `get("analyst-ratings", ticker="NVDA")`, `get("calendar/earnings")` |
| **4,899 ETFs & Corporate Actions** | `etf_holdings`, `get("etf-profile", ticker="IVV")`, `get("etf-exposures", ticker="NVDA")`, `corporate_actions` |
| **Macro, Treasury Curves & FX** | `treasury_yields`, `macro_series`, `macro`, `fx` |
| **SEC Filings, Segments & Ownership** | `income`, `balance_sheet`, `cash_flow`, `sec_facts`, `get("segments", ticker="NVDA")`, `get("debt-maturities", ticker="NVDA")`, `get("insider-activity", ticker="NVDA")`, `get("institutional-ownership", ticker="NVDA")` |

## AI Agent Framework Toolkits (`LangChain`, `LangGraph`, `PydanticAI`, `CrewAI`, `AutoGen`)

`quantset.tools` ships 8 ready-made, typed agent tools covering quotes, prices, 1-call research context, SEC statements, consensus estimates, 4,899-ETF look-throughs, insider/13F disclosures, and 40-factor screening:

```python
from quantset.tools import build_agent_functions, langchain_tools, crewai_tools, openai_tool_schemas

# 1. PydanticAI / AutoGen / OpenAI Agents SDK (zero extra dependencies)
from pydantic_ai import Agent
agent = Agent("openai:gpt-4o", tools=build_agent_functions())

# 2. LangChain / LangGraph (`pip install "quantset[langchain]"`)
tools = langchain_tools()

# 3. CrewAI (`pip install "quantset[crewai]"`)
crew_tools = crewai_tools()
```

## Pagination & Error Handling

- `price_history("NVDA", start="2020-01-01", limit=500, max_pages=10)` assembles oldest-first ascending history pinned to a single `snapshot_id`.
- HTTP errors raise `qs.QuantsetError` (subclass of `httpx.HTTPStatusError`) with `exc.code`, `exc.detail`, `exc.field`, `exc.candidates`, and `exc.retry_after`.

## Links

- **Homepage & Pricing:** [https://quantset.dev](https://quantset.dev)
- **Quickstart:** [https://quantset.dev/docs/quickstart](https://quantset.dev/docs/quickstart)
- **All Endpoints:** [https://quantset.dev/docs/api](https://quantset.dev/docs/api)
- **How We Verify Data:** [https://quantset.dev/docs/data-quality](https://quantset.dev/docs/data-quality)
- **Global Markets:** [https://quantset.dev/docs/global-markets](https://quantset.dev/docs/global-markets)
- **AI Agents & MCP:** [https://quantset.dev/docs/agents](https://quantset.dev/docs/agents)
- **7 Research Skills (`quantset/skills`):** [https://github.com/quantset/skills](https://github.com/quantset/skills)
- **Full LLM Contract (`llms-full.txt`):** [https://api.quantset.dev/llms-full.txt](https://api.quantset.dev/llms-full.txt)
