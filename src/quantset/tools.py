"""Typed agent functions and matching JSON tool schemas for QuantSet."""

from __future__ import annotations

import inspect
import json
from dataclasses import asdict
from functools import wraps
from typing import Any, Callable, Literal, get_args, get_origin, get_type_hints

from . import BudgetError, Client, QuantsetError, Result


def _dump(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def _agent(fn):
    @wraps(fn)
    def execute(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except QuantsetError as exc:
            # A framework often keeps only str(exc). Preserve actionable fields.
            return _dump({"error": exc.to_dict()})
        except BudgetError as exc:
            return _dump({"error": {"code": "client_budget", "detail": str(exc)}})
        except ValueError as exc:
            return _dump({"error": {"code": "invalid_parameter", "detail": str(exc)}})

    return execute


def build_agent_functions(
    api_key: str | None = None,
    *,
    base_url: str = "https://api.quantset.dev",
    workflow_id: str | None = "agent-toolkit",
    credit_budget: int | None = None,
    include_metadata: bool = False,
    client: Client | None = None,
) -> list[Callable[..., str]]:
    """Create tools with one shared budget. Pass a Client to own its lifetime and settings."""
    if client is not None and (api_key is not None or credit_budget is not None):
        raise ValueError("Configure the API key and budget on the supplied client")
    api = client or Client(
        api_key=api_key, base_url=base_url, workflow_id=workflow_id, credit_budget=credit_budget
    )

    def result(page: Result):
        return asdict(page) if include_metadata else page.data

    def quantset_list_instruments(q: str, exchange: str | None = None, limit: int = 20) -> str:
        """Find a ticker, name or ISIN. Match exchange and currency, then reuse the instrument_id. Ask when unclear."""
        return _dump(result(api.instruments(q=q, exchange=exchange, limit=limit)))

    def quantset_quotes(tickers: list[str]) -> str:
        """Read dated closing prices and currencies for up to 100 listings. Use canonical IDs when possible."""
        return _dump(result(api.quotes(tickers)))

    def quantset_price_history(
        ticker: str,
        start: str | None = None,
        end: str | None = None,
        limit: int | None = None,
        period: str | None = None,
    ) -> str:
        """Read daily price bars. Supply a start date or a period such as 1y. Dates are inclusive."""
        return _dump(
            result(
                api.prices(
                    ticker,
                    start=start,
                    end=end,
                    period=period,
                    limit=90 if limit is None and period is None else limit,
                )
            )
        )

    def quantset_company_context(ticker: str) -> str:
        """Read a company summary with valuation, financial highlights, holders, peers and recent news."""
        return _dump(asdict(api.context(ticker)))

    def quantset_financial_statements(
        tickers: list[str],
        kind: Literal["income", "balance_sheet", "cash_flow"] = "income",
        period: Literal["annual", "quarterly"] = "annual",
        limit_per_instrument: int = 5,
        as_of: str | None = None,
    ) -> str:
        """Read financial statements with filing availability dates. Use as_of for point-in-time reads."""
        return _dump(
            result(
                api.statements(
                    kind, tickers, period=period, as_of=as_of, limit_per_instrument=limit_per_instrument
                )
            )
        )

    def quantset_estimates_and_earnings(ticker: str, metric: Literal["eps", "revenue"] = "eps") -> str:
        """Read consensus estimates and earnings surprises in two requests."""
        est = api.estimates(ticker, metric=metric, limit=8)
        earn = api.earnings(ticker, limit=8)
        return _dump({"estimates": result(est), "earnings_surprises": result(earn)})

    def quantset_etf_lookthrough(ticker: str, reverse_exposure: bool = False, limit: int = 30) -> str:
        """Read reported fund holdings or use reverse_exposure to find ETFs holding a stock."""
        read = api.etf_exposures if reverse_exposure else api.etf_holdings
        return _dump(result(read(ticker, limit=limit)))

    def quantset_sec_ownership_and_segments(
        ticker: str,
        view: Literal[
            "segments", "insider-activity", "institutional-ownership", "debt-maturities"
        ] = "segments",
        limit: int = 25,
    ) -> str:
        """Read revenue segments, aggregate insider activity, institutional ownership or debt maturities."""
        if view == "insider-activity":
            return _dump(result(api.insider_activity(ticker)))
        readers = {
            "segments": api.segments,
            "institutional-ownership": api.institutional_ownership,
            "debt-maturities": api.debt_maturities,
        }
        if view not in readers:
            raise ValueError("Unsupported ownership or segments view")
        return _dump(result(readers[view](ticker, limit=limit)))

    def quantset_screen_stocks(
        namespace: Literal["us", "global"] = "us",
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
        """Screen US or global stocks by market cap, sector, profitability, valuation and share count change."""
        return _dump(
            result(
                api.screener(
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
                )
            )
        )

    return [
        _agent(fn)
        for fn in (
            quantset_quotes,
            quantset_price_history,
            quantset_company_context,
            quantset_financial_statements,
            quantset_estimates_and_earnings,
            quantset_etf_lookthrough,
            quantset_sec_ownership_and_segments,
            quantset_screen_stocks,
            quantset_list_instruments,
        )
    ]


def langchain_tools(
    api_key: str | None = None,
    *,
    base_url: str = "https://api.quantset.dev",
    credit_budget: int | None = None,
    include_metadata: bool = False,
) -> list[Any]:
    """Return LangChain / LangGraph StructuredTool instances."""
    from langchain_core.tools import StructuredTool

    fns = build_agent_functions(
        api_key,
        base_url=base_url,
        workflow_id="langchain",
        credit_budget=credit_budget,
        include_metadata=include_metadata,
    )
    return [StructuredTool.from_function(fn) for fn in fns]


def crewai_tools(
    api_key: str | None = None,
    *,
    base_url: str = "https://api.quantset.dev",
    credit_budget: int | None = None,
    include_metadata: bool = False,
) -> list[Any]:
    """Return CrewAI tool instances."""
    from crewai.tools import tool as crew_tool

    fns = build_agent_functions(
        api_key,
        base_url=base_url,
        workflow_id="crewai",
        credit_budget=credit_budget,
        include_metadata=include_metadata,
    )
    return [crew_tool(fn.__name__)(fn) for fn in fns]


def _schema(kind) -> dict[str, Any]:
    if get_origin(kind) is Literal:
        return {"type": "string", "enum": list(get_args(kind))}
    if get_origin(kind) is list:
        return {"type": "array", "items": _schema(get_args(kind)[0])}
    if type(None) in get_args(kind):
        return _schema(next(t for t in get_args(kind) if t is not type(None)))
    return {"type": {str: "string", int: "integer", float: "number", bool: "boolean"}[kind]}


def openai_tool_schemas() -> list[dict[str, Any]]:
    """Generate a schema for each real callable, with the same names and defaults."""
    tools = []
    with Client() as client:
        for fn in build_agent_functions(client=client):
            hints = get_type_hints(fn)
            props, required = {}, []
            for key, param in inspect.signature(fn).parameters.items():
                props[key] = _schema(hints[key])
                if param.default is inspect.Parameter.empty:
                    required.append(key)
                elif param.default is not None:
                    props[key]["default"] = param.default
            tools.append(
                {
                    "type": "function",
                    "function": {
                        "name": fn.__name__,
                        "description": fn.__doc__,
                        "parameters": {
                            "type": "object",
                            "properties": props,
                            "required": required,
                            "additionalProperties": False,
                        },
                    },
                }
            )
    return tools
