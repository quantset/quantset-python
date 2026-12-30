"""A reusable listing identity. No cache of prices or implicit paid retries."""

from __future__ import annotations

import calendar
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
import re
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from . import Client, CreditReceipt, Result


class ListingResolutionError(LookupError):
    """Catalog lookup failed to identify exactly one listing."""

    def __init__(self, selector: str, rows: list[dict], page: Result, *, incomplete: bool):
        self.code = (
            "incomplete_search" if incomplete else "ambiguous_instrument" if rows else "unknown_instrument"
        )
        self.candidate_details = rows
        self.candidates = [r["instrument_id"] for r in rows]
        self.receipt = page.receipt
        self.snapshot_id = page.snapshot_id
        self.hint = (
            "Choose an instrument_id or specify exchange and currency."
            if rows or incomplete
            else "Search with instruments(q=...) or check the ticker and venue."
        )
        super().__init__(f"{selector!r}: {self.code}. {self.hint} " + ", ".join(self.candidates))


def canonical_id(value: str) -> str:
    if not isinstance(value, str):
        raise TypeError("Expected a canonical ID such as us:AAPL")
    namespace, _, symbol = value.strip().partition(":")
    namespace = namespace.lower()
    if namespace not in {"us", "global", "crypto", "index"} or not re.fullmatch(
        r"[a-zA-Z0-9][a-zA-Z0-9._-]*", symbol
    ):
        raise ValueError("Expected a canonical ID such as us:AAPL or global:VWCE.DE")
    return namespace + ":" + (symbol.replace("-", ".") if namespace == "us" else symbol).upper()


def resolve(
    client: Client,
    selector: str,
    *,
    exchange: str | None = None,
    currency: str | None = None,
    namespace: str | None = None,
    asset_type: str | None = None,
) -> Listing:
    if not isinstance(selector, str) or not selector.strip():
        raise ValueError("Supply a ticker, ISIN or canonical ID")
    key = selector.strip().upper()
    venue = exchange.strip().upper() if exchange else None
    # GBp (pence) and GBP (pounds) are different units.
    unit = currency if currency == "GBp" else currency.strip().upper() if currency else None
    if ":" in key:
        cid = canonical_id(key)
        if not (venue or unit or namespace or asset_type):
            return Listing(cid, _client=client)
        page = client.instrument(cid)
        key = cid.upper()
    else:
        page = client.instruments(
            q=key, exchange=venue, namespace=namespace, asset_type=asset_type, sort_by="relevance", limit=100
        )
    matches = []
    for row in page.data:
        identifiers = {
            str(row.get(k) or "").upper() for k in ("instrument_id", "symbol", "listing_symbol", "isin")
        }
        if row.get("namespace") == "us":
            identifiers.add(str(row.get("symbol") or "").replace(".", "-").upper())
        if key not in identifiers:
            continue
        if venue and (row.get("exchange") or "").upper() != venue:
            continue
        if unit and row.get("quote_currency") != unit:
            continue
        if namespace and row.get("namespace") != namespace:
            continue
        if asset_type and row.get("asset_type") != asset_type:
            continue
        matches.append(row)
    incomplete = page.next_cursor is not None or (
        page.total_count is not None and page.total_count > len(page.data)
    )
    if incomplete or len(matches) != 1:
        raise ListingResolutionError(selector, matches, page, incomplete=incomplete)
    return Listing(matches[0]["instrument_id"], matches[0], page.receipt, page.snapshot_id, client)


def price_window(period: str | None, start: str | None, end: str | None, limit: int | None):
    """Translate relative periods into inclusive UTC calendar dates."""
    if period is None:
        return start, end, limit
    if start is not None:
        raise ValueError("Pass either period or start")
    last = date.fromisoformat(end) if end is not None else datetime.now(timezone.utc).date()
    spec = period.lower()
    match = re.fullmatch(r"([1-9][0-9]{0,4})(d|w|mo|m|y)", spec)
    if spec == "ytd":
        first = last.replace(month=1, day=1)
    elif match:
        n, unit = int(match[1]), match[2]
        if unit in ("d", "w"):
            first = last - timedelta(days=n * (7 if unit == "w" else 1) - 1)
        else:
            year, month = divmod(last.year * 12 + last.month - 1 - n * (12 if unit == "y" else 1), 12)
            first = date(year, month + 1, min(last.day, calendar.monthrange(year, month + 1)[1]))
    else:
        raise ValueError("Invalid period. Use 7d, 4w, 3mo, 1y, 5y or ytd")
    days = (last - first).days + 1
    if limit is None and days > 20000:
        raise ValueError("For a large window pass an explicit limit and use price_history with max_pages")
    return first.isoformat(), last.isoformat(), days if limit is None else limit


@dataclass(frozen=True)
class Listing:
    """One canonical listing. Each read uses this ID and the same client budget."""

    instrument_id: str
    details: dict[str, Any] | None = field(default=None, repr=False, compare=False)
    receipt: CreditReceipt | None = field(default=None, repr=False, compare=False)
    snapshot_id: str | None = field(default=None, repr=False, compare=False)
    _client: Client | None = field(default=None, repr=False, compare=False)

    def __post_init__(self):
        object.__setattr__(self, "instrument_id", canonical_id(self.instrument_id))

    def _read(self, method: str, **params) -> Result:
        from . import Client

        kw_only_ticker = method in {"sec_facts", "delistings"}
        args = () if kw_only_ticker else (self.instrument_id,)
        if kw_only_ticker:
            params["ticker"] = self.instrument_id
        if self._client is not None:
            return getattr(self._client, method)(*args, **params)
        with Client() as client:
            return getattr(client, method)(*args, **params)

    def quote(self, **params) -> Result:
        return self._read("quote", **params)

    def prices(
        self,
        *,
        period: str | None = None,
        start: str | None = None,
        end: str | None = None,
        limit: int | None = None,
        max_pages: int | None = None,
        credit_budget: int | None = None,
        basis: Literal["raw", "comparable"] = "raw",
        **params,
    ) -> Result:
        """Fetch a calendar window. Opt into more pages with max_pages."""
        return self._read(
            "price_history",
            period=period,
            start=start,
            end=end,
            limit=limit,
            basis=basis,
            max_pages=1 if max_pages is None else max_pages,
            credit_budget=credit_budget,
            **params,
        )

    def snapshot(self, **params) -> Result:
        return self._read("snapshot", **params)

    def income(self, *, period: Literal["annual", "quarterly"] = "annual", **params) -> Result:
        return self._read("income", period=period, **params)

    def balance_sheet(self, *, period: Literal["annual", "quarterly"] = "annual", **params) -> Result:
        return self._read("balance_sheet", period=period, **params)

    def cash_flow(self, *, period: Literal["annual", "quarterly"] = "annual", **params) -> Result:
        return self._read("cash_flow", period=period, **params)

    def insiders(
        self,
        *,
        transaction_code: str | None = None,
        min_value: float | None = None,
        exclude_10b5_1: bool | None = None,
        start: str | None = None,
        end: str | None = None,
        limit: int | None = None,
        **params,
    ) -> Result:
        """Individual SEC insider transactions, including reporting dates."""
        return self._read(
            "insiders",
            transaction_code=transaction_code,
            min_value=min_value,
            exclude_10b5_1=exclude_10b5_1,
            start=start,
            end=end,
            limit=limit,
            **params,
        )

    def insider_activity(self, **params) -> Result:
        return self._read("insider_activity", **params)

    def estimates(self, *, metric: Literal["eps", "revenue"] = "eps", **params) -> Result:
        return self._read("estimates", metric=metric, **params)

    def earnings(self, **params) -> Result:
        return self._read("earnings", **params)

    def valuation(self, **params) -> Result:
        """Published historical valuation multiples for US listings."""
        return self._read("valuation", **params)

    def holdings(self, *, as_of: str | None = None, limit: int | None = None, **params) -> Result:
        """Reported fund holdings where available. Listing coverage and holdings coverage differ."""
        return self._read("etf_holdings", as_of=as_of, limit=limit, **params)

    def exposures(self, **params) -> Result:
        return self._read("etf_exposures", **params)

    def profile(self, **params) -> Result:
        return self._read("etf_profile", **params)

    def shares_outstanding(self, **params) -> Result:
        return self._read("shares_outstanding", **params)

    def financial_metrics(
        self, *, period: Literal["annual", "quarterly", "ttm"] = "annual", **params
    ) -> Result:
        return self._read("financial_metrics", period=period, **params)

    def segments(self, **params) -> Result:
        return self._read("segments", **params)

    def institutional_ownership(self, **params) -> Result:
        return self._read("institutional_ownership", **params)

    def analyst_consensus(self, **params) -> Result:
        return self._read("analyst_consensus", **params)

    def peers(self, **params) -> Result:
        return self._read("peers", **params)

    def news(self, **params) -> Result:
        return self._read("news", **params)

    def returns(self, **params) -> Result:
        return self._read("returns", **params)

    def total_return(self, **params) -> Result:
        return self._read("total_return", **params)

    def dividends(self, **params) -> Result:
        return self._read("corporate_actions", kind="dividends", **params)

    def intraday(self, **params) -> Result:
        return self._read("intraday", **params)

    def filings(self, **params) -> Result:
        return self._read("filings", **params)

    def options(self, **params) -> Result:
        return self._read("options", **params)

    def drawdowns(self, *, start: str, **params) -> Result:
        return self._read("drawdowns", start=start, **params)

    def debt_maturities(self, **params) -> Result:
        return self._read("debt_maturities", **params)

    def short_volume(self, **params) -> Result:
        return self._read("short_volume", **params)

    def settled_short_interest(self, **params) -> Result:
        return self._read("settled_short_interest", **params)

    def delistings(self, **params) -> Result:
        return self._read("delistings", **params)

    def analyst_ratings(self, **params) -> Result:
        return self._read("analyst_ratings", **params)

    def line_items(
        self, fields: str | list[str], *, period: Literal["annual", "quarterly", "ttm"] = "annual", **params
    ) -> Result:
        """Select individual fields such as revenue and free_cash_flow."""
        return self._read("line_items", line_items=fields, period=period, **params)

    def corporate_actions(self, **params) -> Result:
        return self._read("corporate_actions", **params)

    def sec_facts(self, **params) -> Result:
        return self._read("sec_facts", **params)

    def context(self, **params) -> Result:
        return self._read("context", **params)
