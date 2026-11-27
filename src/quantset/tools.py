"""Framework-ready AI agent toolkits for LangChain / LangGraph, PydanticAI, CrewAI, AutoGen, and OpenAI / Anthropic tool-calling."""

from __future__ import annotations

import json
from typing import Any, Callable

from . import Client


def _dump(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def build_agent_functions(
    api_key: str | None = None,
    *,
    base_url: str = "https://api.quantset.dev",
    workflow_id: str | None = "agent-toolkit",
) -> list[Callable[..., str]]:
    """Return 8 typed, docstring-documented Python tool functions compatible with PydanticAI, AutoGen, OpenAI Agents SDK, LangChain, and CrewAI."""
    client = Client(api_key=api_key, base_url=base_url, workflow_id=workflow_id)

    def quantset_quotes(tickers: list[str]) -> str:
        """Fetch latest prices, 1-day change %, market cap (USD billions), trailing P/E, and native currency for up to 100 US, 67-country global, or crypto symbols (e.g. ['us:NVDA', 'global:SHEL.L', 'crypto:BTCUSDT'])."""
        return _dump(client.quotes(tickers).data)

    def quantset_price_history(ticker: str, start: str | None = None, end: str | None = None, limit: int = 90) -> str:
        """Fetch daily OHLCV bars plus 3-way evidence-verified split and cash-dividend adjusted closes (`adj_close`) for any US, global, index, or crypto listing."""
        return _dump(client.prices(ticker, start=start, end=end, limit=limit).data)

    def quantset_company_context(ticker: str) -> str:
        """Fetch a token-budgeted 1-call research bundle for a company: identity, valuation multiples, 4-year financial highlights, top Form 13F institutional holders, peers, and recent news."""
        return _dump(client.get("context", ticker=ticker))

    def quantset_financial_statements(
        tickers: list[str],
        kind: str = "income",
        period: str = "annual",
        limit_per_instrument: int = 5,
        as_of: str | None = None,
    ) -> str:
        """Fetch standardized `income`, `balance_sheet`, or discrete quarterly `cash_flow` statements across 36,000+ companies (with SEC XBRL filing `form`, `accession`, and point-in-time `available_at` dates)."""
        if kind == "balance_sheet":
            res = client.balance_sheet(tickers, period=period, limit_per_instrument=limit_per_instrument, as_of=as_of)  # type: ignore[arg-type]
        elif kind == "cash_flow":
            res = client.cash_flow(tickers, period=period, limit_per_instrument=limit_per_instrument, as_of=as_of)  # type: ignore[arg-type]
        else:
            res = client.income(tickers, period=period, limit_per_instrument=limit_per_instrument, as_of=as_of)  # type: ignore[arg-type]
        return _dump(res.data)

    def quantset_estimates_and_earnings(ticker: str, metric: str = "eps") -> str:
        """Fetch forward Wall Street consensus `eps` or `revenue` estimates (mean, high, low, analyst count) and historical earnings surprises for a stock."""
        est = client.estimates(ticker, metric=metric).data  # type: ignore[arg-type]
        earn = client.earnings(ticker, limit=8).data
        return _dump({"estimates": est[:8], "earnings_surprises": earn})

    def quantset_etf_lookthrough(ticker: str, reverse_exposure: bool = False, limit: int = 30) -> str:
        """Unpack an ETF's Form N-PORT constituent holdings (`reverse_exposure=False`, e.g. 'us:IVV') OR find every ETF holding a stock ordered by portfolio weight (`reverse_exposure=True`, e.g. 'us:NVDA') across 4,899 funds."""
        if reverse_exposure:
            return _dump(client.get("etf-exposures", ticker=ticker, limit=limit).data)
        return _dump(client.etf_holdings(ticker, limit=limit).data)

    def quantset_sec_ownership_and_segments(ticker: str, view: str = "segments", limit: int = 25) -> str:
        """Read SEC footnote `segments` (product/geographic revenue), `insider-activity` (Form 4 buys/sells), `institutional-ownership` (Form 13F whales), or `debt-maturities` for an issuer."""
        allowed = {"segments", "insider-activity", "institutional-ownership", "debt-maturities"}
        route = view if view in allowed else "segments"
        return _dump(client.get(route, ticker=ticker, limit=limit).data)

    def quantset_screen_stocks(
        namespace: str = "us",
        country: str | None = None,
        sector: str | None = None,
        min_market_cap_b: float | None = None,
        min_roic: float | None = None,
        max_ev_to_fcf: float | None = None,
        max_pe_ttm: float | None = None,
        max_share_count_change_1y: float | None = None,
        as_of: str | None = None,
        limit: int = 25,
    ) -> str:
        """Screen 52,000+ US or 67-country global stocks by market cap, ROIC %, EV/FCF, P/E, net buyback share shrinkage (`max_share_count_change_1y`), sector, and optional point-in-time `as_of` date."""
        return _dump(
            client.screener(
                namespace=namespace,
                country=country,
                sector=sector,
                min_market_cap_b=min_market_cap_b,
                min_roic=min_roic,
                max_ev_to_fcf=max_ev_to_fcf,
                max_pe_ttm=max_pe_ttm,
                max_share_count_change_1y=max_share_count_change_1y,
                as_of=as_of,
                limit=limit,
            ).data
        )

    return [
        quantset_quotes,
        quantset_price_history,
        quantset_company_context,
        quantset_financial_statements,
        quantset_estimates_and_earnings,
        quantset_etf_lookthrough,
        quantset_sec_ownership_and_segments,
        quantset_screen_stocks,
    ]


def langchain_tools(
    api_key: str | None = None,
    *,
    base_url: str = "https://api.quantset.dev",
) -> list[Any]:
    """Return LangChain / LangGraph `StructuredTool` instances (`pip install 'quantset[langchain]'`)."""
    from langchain_core.tools import StructuredTool

    fns = build_agent_functions(api_key=api_key, base_url=base_url, workflow_id="langchain")
    return [StructuredTool.from_function(fn) for fn in fns]


def crewai_tools(
    api_key: str | None = None,
    *,
    base_url: str = "https://api.quantset.dev",
) -> list[Any]:
    """Return CrewAI `Tool` instances (`pip install 'quantset[crewai]'`)."""
    from crewai.tools import tool as crew_tool

    fns = build_agent_functions(api_key=api_key, base_url=base_url, workflow_id="crewai")
    return [crew_tool(fn.__name__)(fn) for fn in fns]


def openai_tool_schemas() -> list[dict[str, Any]]:
    """Zero-dependency OpenAI Chat Completions / Responses API JSON tool definitions."""
    return [
        {
            "type": "function",
            "function": {
                "name": "quantset_quotes",
                "description": "Fetch latest prices, 1-day change %, USD market cap, P/E, and native currency for up to 100 US, 67-country global, or crypto symbols.",
                "parameters": {
                    "type": "object",
                    "properties": {"tickers": {"type": "array", "items": {"type": "string"}}},
                    "required": ["tickers"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "quantset_financial_statements",
                "description": "Fetch standardized income, balance_sheet, or discrete quarterly cash_flow statements across 36,000+ companies.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "tickers": {"type": "array", "items": {"type": "string"}},
                        "kind": {"type": "string", "enum": ["income", "balance_sheet", "cash_flow"]},
                        "period": {"type": "string", "enum": ["annual", "quarterly"]},
                        "limit_per_instrument": {"type": "integer", "default": 5},
                        "as_of": {"type": "string", "description": "Optional YYYY-MM-DD point-in-time date"},
                    },
                    "required": ["tickers"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "quantset_screen_stocks",
                "description": "Screen 52,000+ US or 67-country global stocks by market cap, ROIC %, EV/FCF, P/E, and net share buybacks.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "namespace": {"type": "string", "enum": ["us", "global"], "default": "us"},
                        "country": {"type": "string"},
                        "sector": {"type": "string"},
                        "min_market_cap_b": {"type": "number"},
                        "min_roic": {"type": "number"},
                        "max_ev_to_fcf": {"type": "number"},
                        "max_pe_ttm": {"type": "number"},
                        "max_share_count_change_1y": {"type": "number"},
                        "limit": {"type": "integer", "default": 25},
                    },
                },
            },
        },
    ]
