# QuantSet for Python

[![Open Point-in-Time Backtest in Colab](https://colab.research.google.com/assets/colab-badge.svg)](https://colab.research.google.com/github/quantset/quantset-python/blob/main/examples/point_in_time_sec_xbrl_backtest.ipynb)
[![Stooq Migration Colab](https://img.shields.io/badge/Colab-Stooq%20Migration-F9AB00?logo=googlecolab&logoColor=white)](https://colab.research.google.com/github/quantset/quantset-python/blob/main/examples/stooq_to_quantset_pandas_migration.ipynb)
[![Install MCP in VS Code](https://img.shields.io/badge/VS%20Code-Install%20MCP-0098FF?logo=visualstudiocode&logoColor=white)](https://vscode.dev/redirect?url=vscode%3Amcp%2Finstall%3F%257B%2522name%2522%253A%2522quantset%2522%252C%2522type%2522%253A%2522http%2522%252C%2522url%2522%253A%2522https%253A%252F%252Fapi.quantset.dev%252Fmcp%2522%257D)

Python 3.10+ SDK for survivorship-bias-free US & 67-country daily stock prices (1962–present, including [delisted US tickers](https://quantset.dev/datasets/delisted-us-stocks) and [European UCITS ETF ISINs](https://quantset.dev/datasets/global-equities-isin)), [point-in-time `as_of` SEC EDGAR XBRL financial statements](https://quantset.dev/datasets/point-in-time-sec-xbrl), [Form 13F & Form 4 ownership](https://quantset.dev/datasets/sec-13f-form-4), [4,899 Form N-PORT & physical gold/crypto trust ETF holdings (`SGOV`, `GLD`, `IBIT`)](https://quantset.dev/datasets/etf-holdings-nport), Form 8-K Item 2.02 earnings timestamps, consensus estimates, `x402` Base USDC machine payments, and agent toolkits (`langchain_tools`, `crewai_tools`, PydanticAI, Hermes Agent, plus the MCP server listed in **Anthropic's Claude & Claude Code Connectors Directory** at `https://api.quantset.dev/mcp`).

[API reference](https://quantset.dev/docs/api) · [Datasets](https://quantset.dev/datasets) · [MCP server (26 tools)](https://quantset.dev/docs/mcp) · [Empirical data benchmark](https://quantset.dev/docs/data-benchmark) · [Point-in-time comparison](https://quantset.dev/compare/point-in-time-stock-apis) · [Stooq migration](https://quantset.dev/docs/switch/stooq)

## Runnable Google Colab notebooks (zero signup, runs on `mw_demo`)

| Notebook | What it demonstrates | Run in browser |
| --- | --- | --- |
| **Point-in-Time SEC XBRL (`as_of`)** | Querying quarterly income statements known as of a historical backtest date without look-ahead restatement leakage | [Open in Colab](https://colab.research.google.com/github/quantset/quantset-python/blob/main/examples/point_in_time_sec_xbrl_backtest.ipynb) |
| **Stooq & `pandas-datareader` Migration** | Replacing broken `stooq.com` CSV downloads across US, Tokyo, London (`GBp` vs `GBP`), Mumbai, and `index:SPX` | [Open in Colab](https://colab.research.google.com/github/quantset/quantset-python/blob/main/examples/stooq_to_quantset_pandas_migration.ipynb) |
| **SEC Form N-PORT ETF Look-Through** | Unpacking constituent weights across 4,899 US ETFs (`19.1M` N-PORT rows) | [Open in Colab](https://colab.research.google.com/github/quantset/quantset-python/blob/main/examples/etf_lookthrough_overlap_nport.ipynb) |

## Empirical warehouse hygiene guarantees

Audited across **127,822,655 SEC XBRL facts** and **10,111,543 Form 4 insider rows** ([full methodology & SQL methodology](https://quantset.dev/docs/data-benchmark)):

- **True point-in-time (`as_of`) filing history:** `34.86%` of US 10-Q filers and `32.12%` of 10-K filers submit amended `10-Q/A` or `10-K/A` restatements. Passing `as_of="YYYY-MM-DD"` filters strictly by public SEC `available_at` date and returns exact `form` and `accession` provenance.
- **Nulls stay `None`, never fake `0.0`:** Unreported XBRL concepts stay `None` in Python / `NaN` in pandas so ratios and screens never divide by fabricated zeros.
- **Clean Form 4 insider signals:** `64.53%` of raw SEC Form 4 rows are grants (`Code A`), option exercises (`Code M`), or tax withholding (`Code F`), and only `8.95%` are open-market buys (`Code P`). Filter directly by `transaction_code` and Rule 10b5-1 flags.
- **Explicit UK pence (`GBp`) vs pounds (`GBP`):** `63.64%` of London sterling listings quote in pence (`GBp`); every price bar and quote states `quote_currency` explicitly to prevent 100x valuation errors.

## First analysis

```sh
pip install quantset
```

```python
import quantset as qs

apple = qs.stock("AAPL")
quote = apple.quote().one()
print(apple.instrument_id, quote["date"], quote["close"], quote["quote_currency"])

bars = apple.prices(period="1mo")
print(len(bars), bars.credit_cost, bars.warnings)

quarter = apple.income(period="quarterly", limit_per_instrument=1).first()
if quarter:
    print(quarter["period_end"], quarter["values"]["revenue"])
```

Without a key the client uses the public sample listings. Set `QUANTSET_API_KEY` in your environment to use your account. Keep keys out of source code and model inputs.

## Choose the right trading line

`stock()` and `etf()` perform one catalog lookup and require an exact ticker, listing symbol or ISIN match of the specified asset type. Multiple venues can share an ISIN. The client never picks the first match or substitutes a different currency. Use `search()` for company names and partial text.

```python
import quantset as qs

with qs.Client(credit_budget=30, workflow_id="fund-review") as client:
    # A known canonical ID needs no lookup.
    ivv = client.listing("us:IVV")
    for row in ivv.holdings(limit=5):
        print(row)
    print(client.budget_remaining)
```

For a European fund with an account key, try `fund = client.etf("IE00BK5BQT80", exchange="XETR", currency="EUR")`. Use `fund.details` for the catalog row, `fund.receipt` for the lookup cost and `fund.prices(period="1y")` for price history. A null `latest_price_date` means the catalog has no verified daily price. A fund may have prices without published holdings.

If the lookup raises `qs.ListingResolutionError`, inspect `exc.candidate_details` and `exc.code`. A partial page raises `incomplete_search`. Narrow the request by venue or namespace. Bind a selected ID with `client.listing(chosen_id)` and reuse it in the same client context. A listing retains its identity across reads. Each read uses the latest snapshot unless you supply a compatible `snapshot_id`.

## Research shortcuts

| Task | Listing methods |
| --- | --- |
| Price and performance | `quote()`, `prices(period="5y")`, `intraday()`, `returns()`, `total_return()`, `drawdowns(start="2025-01-01")` |
| Company research | `snapshot()`, `context()`, `peers()`, `valuation()`, `financial_metrics(period="ttm")`, `shares_outstanding()` |
| Statements | `income()`, `balance_sheet()`, `cash_flow()`, `line_items(["revenue", "free_cash_flow"], period="ttm")` |
| Estimates and events | `estimates(metric="revenue", history=True)`, `analyst_consensus()`, `analyst_ratings()`, `earnings()`, `corporate_actions()`, `dividends()` |
| Disclosures | `filings()`, `sec_facts()`, `insiders(transaction_code="S")`, `insider_activity()`, `institutional_ownership()`, `segments()`, `debt_maturities()` |
| Funds | `profile()`, `holdings()`, `exposures()` for funds holding a stock |
| Other market data | `news()`, `options()`, `short_volume()` |

Coverage varies by listing and plan. Several SEC and valuation methods require US listings. For benchmarks, check `qs.capabilities()["coverage"]["index_history"]` and read `qs.listing("index:TOPIX").prices(limit=10)`. Check dates and warnings before treating a close as current.

The existing client and module functions still work. Pass a single ID or a sequence for quotes and statements.

```python
import quantset as qs

prices = qs.quotes(["us:NVDA", "us:AAPL", "crypto:BTCUSDT"])
income = qs.income("us:AAPL", period="quarterly", limit_per_instrument=4)
for row in prices:
    print(row["instrument_id"], row["date"], row["close"])
```

Use `client.screener()`, `search_screener()`, `line_items()`, `macro()`, `treasury_yields()` and `fx()` for wider research. Use `client.page("etf-exposures", ticker="us:NVDA")` for arbitrary paginated routes. `client.get()` and `post()` return decoded JSON or CSV text. Their `*_with_receipt` variants also return the credit receipt.

## Results, date windows and cost

- Iterate the result or use `.data`, `.empty`, `.first()` and `.one()`. An empty result has no first row. `.one()` requires exactly one row with no continuation. Missing values remain `None`.
- Install `quantset[pandas]` for `.to_df()` or `quantset[polars]` for `.to_polars()`. Pandas flattens nested fields into columns such as `values.revenue`.
- `prices()` accepts `7d`, `2w`, `3mo`, `5y` and `ytd`. The inclusive end defaults to the current UTC date. Days and weeks count calendar days. Months and years use the matching calendar date clamped to month-end. Supply `start` or `period` separately. The default limit for a relative window covers its calendar days and determines the maximum cost the service may reserve.
- Listing prices fetch one page by default. Use `apple.prices(period="5y", limit=250, max_pages=8, credit_budget=12)` for bounded multi-page reads. The SDK pins the snapshot, orders the bars oldest first and keeps `next_cursor` when the budget or page limit stops the read. Use `client.paginate()` for lazy pages on other routes.
- `.credit_cost` sums known receipts. Inspect `.receipt`, `.page_receipts`, `.snapshot_id`, `.provenance` and `.warnings`. A missing receipt gives an unknown cost. Never infer a zero charge from missing metadata.
- `Client(credit_budget=30, max_credits_per_request=10)` applies a shared client limit and a per-request ceiling to GETs and POSTs, including resolution. The smallest active cap wins. Shared-budget calls serialize to prevent double spending. Exhaustion, missing receipts, or uncertain transport outcomes block further budgeted calls. Reconcile your account before creating another budget. No automatic paid retries occur.
- HTTP failures remain catchable as `qs.QuantsetError`. `qs.AmbiguousInstrumentError`, `qs.CreditLimitError` and `qs.RateLimitError` expose `.code`, `.hint`, `.candidate_details`, `.receipt`, `.retry_after` and `.to_dict()`. A local spending stop raises `qs.BudgetError`.

## Agent tools

```python
from quantset.tools import build_agent_functions, openai_tool_schemas

tools = {fn.__name__: fn for fn in build_agent_functions(credit_budget=20, include_metadata=True)}
print(tools["quantset_quotes"](["us:AAPL"]))
schemas = openai_tool_schemas()
```

The nine tool functions return JSON strings. The schemas are generated from their signatures. The quotes, prices, statements, estimates, ownership, fund, discovery and screening tools support full pages with `include_metadata=True`. Company context always returns a page. Estimates plus earnings uses two requests. Tool errors return an `error` object with recovery details. Let the agent select only a confirmed listing or ask the user to choose.

Use `langchain_tools()` or `crewai_tools()` with the matching optional dependency. For custom orchestration, pass an existing `client` to `build_agent_functions` so the tools share its budget and connection pool.
