"""Read market data from Quantset."""

import json
import os
from collections.abc import Callable, Iterator, Sequence
from contextlib import nullcontext
from dataclasses import dataclass, replace
from threading import Lock
from typing import Any, Concatenate, Literal, ParamSpec, TypedDict, TypeVar
from urllib.parse import quote as urlquote, unquote, urlsplit

import httpx

from .listing import (
    Listing as Listing,
    ListingResolutionError as ListingResolutionError,
    price_window,
    resolve as _resolve,
)

try:
    from importlib.metadata import version as _installed

    __version__ = _installed("quantset")
except Exception:  # running from a source tree that was never installed
    __version__ = "0"
# Sent with every request so QuantSet can tell which client and version made it.
USER_AGENT = f"quantset-python/{__version__}"


@dataclass(frozen=True)
class CreditReceipt:
    credit_cost: int | None
    credits_remaining: int | None
    rate_card_version: str | None
    request_id: str | None

    @classmethod
    def from_response(cls, response):
        def number(header):
            value = response.headers.get(header)
            return int(value) if value is not None and value.isdecimal() else None

        return cls(
            number("X-Credit-Cost"),
            number("X-Credits-Remaining"),
            response.headers.get("X-Rate-Card-Version"),
            response.headers.get("X-Request-Id"),
        )


@dataclass(frozen=True)
class BilledResponse:
    data: Any
    receipt: CreditReceipt


def _credit_limit(value):
    if value is not None and (type(value) is not int or not 0 <= value < 10**12):
        raise ValueError("Credit limits must be integers between 0 and 999999999999")
    return value


@dataclass
class Result:
    data: list[dict[str, Any]]
    snapshot_id: str | None
    provenance: dict[str, Any]
    next_cursor: str | None
    total_count: int | None
    schema_version: str
    receipt: CreditReceipt | None = None
    page_receipts: tuple[CreditReceipt, ...] = ()

    def __len__(self) -> int:
        return len(self.data)

    def __iter__(self) -> Iterator[dict[str, Any]]:
        return iter(self.data)

    @property
    def empty(self) -> bool:
        return not self.data

    def first(self) -> dict[str, Any] | None:
        return self.data[0] if self.data else None

    def one(self) -> dict[str, Any]:
        """Require one result, without discarding an ambiguous second page."""
        if len(self.data) != 1 or self.next_cursor is not None:
            raise ValueError("Expected exactly one row without a continuation")
        return self.data[0]

    @property
    def credit_cost(self) -> int | None:
        receipts = self.page_receipts or ((self.receipt,) if self.receipt else ())
        if not receipts or any(r.credit_cost is None for r in receipts):
            return None
        return sum(r.credit_cost for r in receipts if r.credit_cost is not None)

    @property
    def warnings(self) -> list[str]:
        """Server-reported limitations, including stale and missing prices."""
        return list(self.provenance.get("limitations") or [])

    def to_df(self):
        """Return a pandas DataFrame with nested statement values as dotted columns."""
        import pandas as pd

        return pd.json_normalize(self.data)

    def to_polars(self):
        """Return a Polars DataFrame. Nested statement values are Struct columns."""
        import polars as pl

        return pl.from_dicts(self.data, infer_schema_length=None) if self.data else pl.DataFrame()


def _ticker_list(tickers: str | Sequence[str]) -> list[str]:
    values = [tickers] if isinstance(tickers, str) else list(tickers)
    if not values or any(not isinstance(t, str) or not t.strip() or "," in t for t in values):
        raise ValueError("Pass one ticker or a nonempty list of individual tickers")
    return values


def _query_params(params):
    return {
        key: ",".join(value) if isinstance(value, (list, tuple)) else value
        for key, value in params.items()
        if value is not None
    }


class QuantsetError(httpx.HTTPStatusError):
    """API status error with the server detail and original response."""

    def __init__(self, response: httpx.Response):
        try:
            payload = response.json()
        except ValueError:
            payload = None
        self.error = payload if isinstance(payload, dict) else {}
        self.code = self.error.get("code")
        self.detail = self.error.get("detail") or response.text or response.reason_phrase
        self.field = self.error.get("field")
        self.hint = self.error.get("hint")
        self.docs_url = self.error.get("docs_url")
        self.signup_endpoint = self.error.get("signup_endpoint")
        self.checkout_url = self.error.get("checkout_url")
        self.owner_message = self.error.get("owner_message")
        self.agent_directive = self.error.get("agent_directive")
        self.candidates = self.error.get("candidates")
        self.candidate_details = self.error.get("candidate_details")
        self.snapshot_id = self.error.get("snapshot_id")
        self.receipt = CreditReceipt.from_response(response)
        self.retry_after = response.headers.get("Retry-After")
        detail = self.detail if isinstance(self.detail, str) else json.dumps(self.detail)
        message = f"Quantset HTTP {response.status_code}: {detail}"
        if (
            isinstance(self.candidates, list)
            and self.candidates
            and all(isinstance(t, str) for t in self.candidates)
        ):
            message += " Choose an instrument_id: " + ", ".join(self.candidates)
        if self.retry_after is not None:
            message += f" (Retry-After: {self.retry_after})"
        if isinstance(self.owner_message, str) and self.owner_message:
            message += f" | {self.owner_message}"
        if response.status_code == 403 and self.code == "insufficient_access":
            message += " (For standalone scripts, run `npx quantset init` or set QUANTSET_API_KEY.)"
        super().__init__(message, request=response.request, response=response)

    def to_dict(self) -> dict[str, Any]:
        """Error data for agent tools, without the original request or key."""
        return {
            "detail": self.detail,
            **self.error,
            "status": self.response.status_code,
            "credit_cost": self.receipt.credit_cost,
            "retry_after": self.retry_after,
        }


class AmbiguousInstrumentError(QuantsetError):
    """Choose an instrument_id from candidate_details and retry explicitly."""


class RateLimitError(QuantsetError):
    """The service asked the caller to wait. See retry_after."""


class CreditLimitError(QuantsetError):
    """The wallet or per-request credit ceiling did not cover this call."""


class BudgetError(RuntimeError):
    """A client budget was exhausted or a request could not be reconciled."""


StatementKind = Literal["income", "balance_sheet", "cash_flow"]


class ScreenerFilter(TypedDict):
    field: str
    operator: Literal["gt", "lt", "gte", "lte", "eq", "in"]
    value: Any


class ScreenerOrderBy(TypedDict, total=False):
    field: str
    direction: Literal["asc", "desc", "ASC", "DESC"]


class Client:
    def __init__(
        self,
        api_key: str | None = None,
        *,
        base_url: str = "https://api.quantset.dev",
        max_credits_per_request: int | None = None,
        workflow_id: str | None = None,
        credit_budget: int | None = None,
    ):
        self._remaining = _credit_limit(credit_budget)
        self._budget_lock = Lock() if credit_budget is not None else nullcontext()
        self.max_credits_per_request = _credit_limit(max_credits_per_request)
        self.workflow_id = workflow_id
        self._origin = base_url.rstrip("/")
        self._http = httpx.Client(
            base_url=self._origin + "/api/v1/",
            headers={
                "X-API-Key": api_key or os.getenv("QUANTSET_API_KEY") or "mw_demo",
                "User-Agent": USER_AGENT,
            },
            timeout=30,
        )

    @property
    def budget_remaining(self) -> int | None:
        """Unspent client budget, separate from the account balance."""
        return self._remaining

    def close(self):
        self._http.close()

    def __enter__(self) -> "Client":
        return self

    def __exit__(self, *_) -> None:
        self.close()

    def get(self, path: str, **params) -> Any:
        """Return one decoded API response. Paths are relative to /api/v1."""
        return self.get_with_receipt(path, **params).data

    def post(self, path: str, body: dict[str, Any]) -> Any:
        """Submit a JSON body to an operation under /api/v1."""
        return self.post_with_receipt(path, body).data

    def get_with_receipt(
        self, path: str, *, max_credits: int | None = None, workflow_id: str | None = None, **params
    ) -> BilledResponse:
        return self._request("GET", path, params=params, max_credits=max_credits, workflow_id=workflow_id)

    def post_with_receipt(
        self,
        path: str,
        body: dict[str, Any],
        *,
        max_credits: int | None = None,
        workflow_id: str | None = None,
    ) -> BilledResponse:
        return self._request("POST", path, body=body, max_credits=max_credits, workflow_id=workflow_id)

    def rate_card(self) -> dict[str, Any]:
        """Read the immutable version and billing rules effective now."""
        return self.get("billing/rate-card")

    def search_docs(self, q: str, *, limit: int = 3) -> dict[str, Any]:
        """Search endpoints, SDK examples, FMP/yfinance migrations and methodology (0 credits)."""
        response = self._http.get(
            f"{self._origin}/docs/search",
            params={"q": q, "limit": limit},
            headers={"Accept": "application/json"},
        )
        if not response.is_success:
            raise QuantsetError(response)
        return response.json()

    def _request(
        self, method: str, path: str, *, params=None, body=None, max_credits=None, workflow_id=None
    ) -> BilledResponse:
        if (
            not path
            or path.startswith("//")
            or urlsplit(path).scheme
            or any(c in path for c in "?#")
            or "\\" in unquote(path)
            or ".." in unquote(path).split("/")
        ):
            raise ValueError("Expected a relative API path with query parameters passed separately")
        path = path.removeprefix("/api/v1/").removeprefix("/")
        # Only budgeted clients serialize calls. Two workers must never both
        # authorize a charge against the same unspent credits.
        with self._budget_lock:
            return self._send(method, path, params, body, max_credits, workflow_id)

    def _send(self, method, path, params, body, max_credits, workflow_id) -> BilledResponse:
        if self._remaining == 0:
            raise BudgetError("Client credit budget exhausted")
        limits = [
            n
            for n in (self._remaining, self.max_credits_per_request, _credit_limit(max_credits))
            if n is not None
        ]
        headers = {"X-Max-Credits": str(min(limits))} if limits else {}
        workflow = self.workflow_id if workflow_id is None else workflow_id
        if workflow is not None:
            headers["X-Workflow-Id"] = workflow
        try:
            response = self._http.request(
                method, "./" + path, params=_query_params(params or {}), json=body, headers=headers
            )
        except httpx.TransportError:
            if self._remaining is not None:
                self._remaining = 0  # The server may have already settled the request.
            raise
        if not response.is_success:
            error = QuantsetError(response)
            if error.code == "ambiguous_instrument":
                raise AmbiguousInstrumentError(response)
            if response.status_code == 429:
                raise RateLimitError(response)
            if response.status_code == 402 or error.code in (
                "insufficient_credits",
                "credit_budget_exceeded",
            ):
                raise CreditLimitError(response)
            raise error
        receipt = CreditReceipt.from_response(response)
        if self._remaining is not None:
            if receipt.credit_cost is None or receipt.credit_cost > min(limits):
                self._remaining = 0
                raise BudgetError(
                    "Missing or inconsistent credit receipt. Further budgeted calls are blocked."
                )
            self._remaining -= receipt.credit_cost
        data = response.text if params and params.get("format") == "csv" else response.json()
        return BilledResponse(data, receipt)

    def page(self, path: str, **params) -> Result:
        """Read any paginated endpoint as a Result, including its receipt and provenance."""
        result = self.get_with_receipt(path, **params)
        return self._parse_page(result.data, result.receipt)

    @staticmethod
    def _parse_page(raw, receipt=None) -> Result:
        wire_fields = Result.__dataclass_fields__.keys() - {"receipt", "page_receipts"}
        if (
            not isinstance(raw, dict)
            or not isinstance(raw.get("data"), list)
            or not wire_fields <= raw.keys()
        ):
            raise ValueError("Expected a Quantset JSON page. Use get() for other response formats")
        return Result(**{key: raw[key] for key in wire_fields}, receipt=receipt)

    def paginate(
        self, path: str, *, max_pages: int | None = None, credit_budget: int | None = None, **params
    ) -> Iterator[Result]:
        """Yield pages in API order and pin subsequent reads to the initial snapshot."""
        seen = {params.get("cursor")}
        snapshot = params.get("snapshot_id")
        if max_pages is not None and (type(max_pages) is not int or max_pages < 1):
            raise ValueError("max_pages must be a positive integer")
        remaining = max_pages
        credits = _credit_limit(credit_budget)
        while remaining is None or remaining > 0:
            call_params = dict(params)
            if credits is not None:
                cap = _credit_limit(call_params.get("max_credits"))
                call_params["max_credits"] = credits if cap is None else min(credits, cap)
            page = self.page(path, **call_params)
            if credits is not None:
                cost = page.receipt.credit_cost if page.receipt is not None else None
                if cost is None or cost > credits:
                    raise BudgetError("Missing or inconsistent credit receipt on a budgeted read")
                credits -= cost
            if snapshot is not None and page.snapshot_id != snapshot:
                raise RuntimeError("Quantset changed snapshots during pagination")
            snapshot = page.snapshot_id
            cursor = page.next_cursor
            if cursor is not None and cursor in seen:
                raise RuntimeError("Quantset returned a repeated cursor")
            yield page
            if cursor is None or credits == 0 or self._remaining == 0:
                return
            if snapshot is None:
                raise RuntimeError("Quantset returned a continuation without a snapshot")
            if remaining is not None:
                remaining -= 1
            seen.add(cursor)
            params.update(cursor=cursor, snapshot_id=snapshot)

    def listing(self, instrument_id: str) -> Listing:
        """Bind a canonical ID without a request."""
        return Listing(instrument_id, _client=self)

    def resolve(
        self,
        selector: str,
        *,
        exchange: str | None = None,
        currency: str | None = None,
        namespace: str | None = None,
        asset_type: str | None = None,
    ) -> Listing:
        """Resolve an exact ticker or ISIN in one lookup. Never guess a listing."""
        return _resolve(
            self, selector, exchange=exchange, currency=currency, namespace=namespace, asset_type=asset_type
        )

    def stock(
        self,
        selector: str,
        *,
        exchange: str | None = None,
        currency: str | None = None,
        namespace: str | None = None,
    ) -> Listing:
        return self.resolve(
            selector, exchange=exchange, currency=currency, namespace=namespace, asset_type="stock"
        )

    def etf(
        self,
        selector: str,
        *,
        exchange: str | None = None,
        currency: str | None = None,
        namespace: str | None = None,
    ) -> Listing:
        return self.resolve(
            selector, exchange=exchange, currency=currency, namespace=namespace, asset_type="etf"
        )

    def search(self, q: str, **params) -> Result:
        """Search for matching symbols, names, sectors or ISINs."""
        return self.instruments(q=q, **params)

    def quote(self, ticker: str, **params) -> Result:
        return self.quotes([ticker], **params)

    def capabilities(self) -> dict[str, Any]:
        return self.get("capabilities")

    def market_status(self, *, at: str | None = None) -> dict[str, Any]:
        return self.get("market-status", at=at)

    def prices(
        self,
        ticker: str,
        *,
        start: str | None = None,
        end: str | None = None,
        limit: int | None = None,
        period: str | None = None,
        basis: Literal["raw", "comparable"] = "raw",
        cursor: str | None = None,
        snapshot_id: str | None = None,
        max_credits: int | None = None,
    ) -> Result:
        """Read one daily price page, oldest first within the page."""
        start, end, limit = price_window(period, start, end, limit)
        return self.page(
            "prices",
            ticker=ticker,
            start=start,
            end=end,
            limit=limit,
            basis=basis,
            cursor=cursor,
            snapshot_id=snapshot_id,
            max_credits=max_credits,
        )

    def price_history(
        self,
        ticker: str,
        *,
        max_pages: int,
        credit_budget: int | None = None,
        start: str | None = None,
        end: str | None = None,
        limit: int | None = None,
        period: str | None = None,
        basis: Literal["raw", "comparable"] = "raw",
        cursor: str | None = None,
        snapshot_id: str | None = None,
        max_credits: int | None = None,
    ) -> Result:
        """Read up to max_pages daily price pages and combine rows in ascending date order."""
        if type(max_pages) is not int or max_pages < 1:
            raise ValueError("max_pages must be a positive integer")
        start, end, limit = price_window(period, start, end, limit)
        pages = list(
            self.paginate(
                "prices",
                ticker=ticker,
                max_pages=max_pages,
                credit_budget=credit_budget,
                start=start,
                end=end,
                limit=limit,
                basis=basis,
                cursor=cursor,
                snapshot_id=snapshot_id,
                max_credits=max_credits,
            )
        )
        newest = pages[0]
        warnings = list(dict.fromkeys(w for p in pages for w in p.warnings))
        if warnings:
            newest.provenance = {**newest.provenance, "limitations": warnings}
        newest.page_receipts = tuple(page.receipt for page in pages if page.receipt is not None)
        if len(pages) > 1:
            newest.receipt = None
        newest.data = [row for page in reversed(pages) for row in page.data]
        newest.next_cursor = pages[-1].next_cursor
        return newest

    def statements(
        self,
        kind: StatementKind,
        tickers: str | Sequence[str],
        *,
        limit_per_instrument: int = 8,
        period: str = "annual",
        **params,
    ) -> Result:
        if kind not in ("income", "balance_sheet", "cash_flow"):
            raise ValueError("Expected income, balance_sheet, or cash_flow")
        return self.page(
            "financial-statements/" + kind,
            tickers=_ticker_list(tickers),
            limit_per_instrument=limit_per_instrument,
            period=period,
            **params,
        )

    def income(self, tickers: str | Sequence[str], **params) -> Result:
        return self.statements("income", tickers, **params)

    def balance_sheet(self, tickers: str | Sequence[str], **params) -> Result:
        return self.statements("balance_sheet", tickers, **params)

    def cash_flow(self, tickers: str | Sequence[str], **params) -> Result:
        return self.statements("cash_flow", tickers, **params)

    def quotes(self, tickers: str | Sequence[str], **params) -> Result:
        return self.page("quotes", tickers=_ticker_list(tickers), **params)

    def instruments(self, **params) -> Result:
        return self.page("instruments", **params)

    def intraday(self, ticker: str, **params) -> Result:
        return self.page("intraday", ticker=ticker, **params)

    def snapshot(self, ticker: str, **params) -> Result:
        return self.page("snapshots", ticker=ticker, **params)

    def fundamentals(self, **params) -> Result:
        return self.page("fundamentals", **params)

    def screener(self, **params) -> Result:
        return self.page("screener", **params)

    def analyst_consensus(self, ticker: str, **params) -> Result:
        return self.page("analyst-consensus", ticker=ticker, **params)

    def estimates(self, ticker: str, **params) -> Result:
        return self.page("estimates", ticker=ticker, **params)

    def earnings(self, ticker: str, **params) -> Result:
        return self.page("earnings", ticker=ticker, **params)

    def corporate_actions(self, ticker: str, **params) -> Result:
        return self.page("calendar/corporate-actions", ticker=ticker, **params)

    def etf_holdings(self, ticker: str, **params) -> Result:
        return self.page("etf-holdings", ticker=ticker, **params)

    def etf_exposures(self, ticker: str, **params) -> Result:
        return self.page("etf-exposures", ticker=ticker, **params)

    def etf_profile(self, ticker: str, **params) -> Result:
        return self.page("etf-profile", ticker=ticker, **params)

    def insider_activity(self, ticker: str, **params) -> Result:
        return self.page("insider-activity", ticker=ticker, **params)

    def insiders(self, ticker: str, **params) -> Result:
        return self.page("sec/insider-transactions", ticker=ticker, **params)

    def valuation(self, ticker: str, **params) -> Result:
        return self.page("historical-valuations", ticker=ticker, **params)

    def shares_outstanding(self, ticker: str, **params) -> Result:
        return self.page("shares-outstanding", ticker=ticker, **params)

    def financial_metrics(self, ticker: str, **params) -> Result:
        return self.page("financial-metrics", ticker=ticker, **params)

    def segments(self, ticker: str, **params) -> Result:
        return self.page("segments", ticker=ticker, **params)

    def institutional_ownership(self, ticker: str, **params) -> Result:
        return self.page("institutional-ownership", ticker=ticker, **params)

    def debt_maturities(self, ticker: str, **params) -> Result:
        return self.page("debt-maturities", ticker=ticker, **params)

    def peers(self, ticker: str, **params) -> Result:
        return self.page("peers", ticker=ticker, **params)

    def news(self, ticker: str, **params) -> Result:
        return self.page("news", ticker=ticker, **params)

    def returns(self, ticker: str, **params) -> Result:
        return self.page("returns", ticker=ticker, **params)

    def total_return(self, ticker: str, **params) -> Result:
        return self.page("total-return", ticker=ticker, **params)

    def context(self, ticker: str, **params) -> Result:
        return self.page("context", ticker=ticker, **params)

    def options(self, ticker: str, **params) -> Result:
        return self.page("options", ticker=ticker, **params)

    def short_volume(self, ticker: str, **params) -> Result:
        return self.page("short-volume", ticker=ticker, **params)

    def settled_short_interest(self, ticker: str, **params) -> Result:
        return self.page("settled-short-interest", ticker=ticker, **params)

    def delistings(self, **params) -> Result:
        return self.page("delistings", **params)

    def analyst_ratings(self, ticker: str, **params) -> Result:
        return self.page("analyst-ratings", ticker=ticker, **params)

    def filings(self, ticker: str, **params) -> Result:
        return self.page("sec/filings", ticker=ticker, **params)

    def drawdowns(self, ticker: str, **params) -> Result:
        return self.page("drawdowns", ticker=ticker, **params)

    def instrument(self, instrument_id: str, **params) -> Result:
        return self.page("instruments/" + urlquote(instrument_id, safe=":"), **params)

    def sec_facts(self, *, ticker: str | None = None, issuer_cik: str | None = None, **params) -> Result:
        if (ticker is None) == (issuer_cik is None):
            raise ValueError("Provide exactly one of ticker or issuer_cik")
        return self.page("sec/company-facts", ticker=ticker, issuer_cik=issuer_cik, **params)

    def search_screener(
        self,
        filters: Sequence[ScreenerFilter],
        *,
        namespace: Literal["us", "global"] = "us",
        as_of: str | None = None,
        currency: str = "USD",
        percent_format: Literal["percent", "decimal"] = "percent",
        order_by: ScreenerOrderBy | None = None,
        limit: int = 25,
    ) -> Result:
        body = dict(
            filters=list(filters),
            namespace=namespace,
            as_of=as_of,
            currency=currency,
            percent_format=percent_format,
            order_by=order_by,
            limit=limit,
        )
        result = self.post_with_receipt("screener/search", body)
        return self._parse_page(result.data, result.receipt)

    def line_items(
        self,
        tickers: str | Sequence[str],
        line_items: Sequence[str],
        *,
        period: Literal["annual", "quarterly", "ttm"] = "annual",
        start: str | None = None,
        end: str | None = None,
        limit_per_instrument: int = 4,
    ) -> Result:
        if isinstance(line_items, str):
            line_items = [line_items]
        body = dict(
            tickers=_ticker_list(tickers),
            line_items=list(line_items),
            period=period,
            start=start,
            end=end,
            limit_per_instrument=limit_per_instrument,
        )
        result = self.post_with_receipt("financial-statements/line-items", body)
        return self._parse_page(result.data, result.receipt)

    def macro(self, series_ids: str | None = None, **params) -> Result:
        return self.page("macro/indicators", series_ids=series_ids, **params)

    def macro_series(self, **params) -> Result:
        return self.page("macro/series", **params)

    def treasury_yields(self, **params) -> Result:
        return self.page("macro/treasury-yields", **params)

    def fx(self, base_currency: str | None = None, **params) -> Result:
        return self.page("fx/rates", base_currency=base_currency, **params)


P = ParamSpec("P")
T = TypeVar("T")


def _shortcut(method: Callable[Concatenate[Client, P], T]) -> Callable[P, T]:
    def call(*args: P.args, **kwargs: P.kwargs) -> T:
        with Client() as client:
            return method(client, *args, **kwargs)

    call.__name__ = method.__name__
    call.__doc__ = method.__doc__
    return call


def listing(instrument_id: str) -> Listing:
    """Bind a canonical ID locally, using the environment key for each read."""
    return Listing(instrument_id)


def resolve(
    selector: str,
    *,
    exchange: str | None = None,
    currency: str | None = None,
    namespace: str | None = None,
    asset_type: str | None = None,
) -> Listing:
    with Client() as client:
        found = client.resolve(
            selector, exchange=exchange, currency=currency, namespace=namespace, asset_type=asset_type
        )
        return replace(found, _client=None)


def stock(
    selector: str, *, exchange: str | None = None, currency: str | None = None, namespace: str | None = None
) -> Listing:
    return resolve(selector, exchange=exchange, currency=currency, namespace=namespace, asset_type="stock")


def etf(
    selector: str, *, exchange: str | None = None, currency: str | None = None, namespace: str | None = None
) -> Listing:
    return resolve(selector, exchange=exchange, currency=currency, namespace=namespace, asset_type="etf")


quote = _shortcut(Client.quote)
search = _shortcut(Client.search)
page = _shortcut(Client.page)
capabilities = _shortcut(Client.capabilities)
market_status = _shortcut(Client.market_status)
etf_exposures = _shortcut(Client.etf_exposures)
etf_profile = _shortcut(Client.etf_profile)
insider_activity = _shortcut(Client.insider_activity)
insiders = _shortcut(Client.insiders)
valuation = _shortcut(Client.valuation)
shares_outstanding = _shortcut(Client.shares_outstanding)
financial_metrics = _shortcut(Client.financial_metrics)
segments = _shortcut(Client.segments)
institutional_ownership = _shortcut(Client.institutional_ownership)
debt_maturities = _shortcut(Client.debt_maturities)
peers = _shortcut(Client.peers)
news = _shortcut(Client.news)
returns = _shortcut(Client.returns)
total_return = _shortcut(Client.total_return)
context = _shortcut(Client.context)
options = _shortcut(Client.options)
short_volume = _shortcut(Client.short_volume)
settled_short_interest = _shortcut(Client.settled_short_interest)
delistings = _shortcut(Client.delistings)
analyst_ratings = _shortcut(Client.analyst_ratings)
filings = _shortcut(Client.filings)
drawdowns = _shortcut(Client.drawdowns)
get = _shortcut(Client.get)
get_with_receipt = _shortcut(Client.get_with_receipt)
post_with_receipt = _shortcut(Client.post_with_receipt)
rate_card = _shortcut(Client.rate_card)
search_docs = _shortcut(Client.search_docs)
post = _shortcut(Client.post)
prices = _shortcut(Client.prices)
price_history = _shortcut(Client.price_history)
instrument = _shortcut(Client.instrument)
instruments = _shortcut(Client.instruments)
quotes = _shortcut(Client.quotes)
intraday = _shortcut(Client.intraday)
snapshot = _shortcut(Client.snapshot)
fundamentals = _shortcut(Client.fundamentals)
statements = _shortcut(Client.statements)
income = _shortcut(Client.income)
balance_sheet = _shortcut(Client.balance_sheet)
cash_flow = _shortcut(Client.cash_flow)
analyst_consensus = _shortcut(Client.analyst_consensus)
estimates = _shortcut(Client.estimates)
earnings = _shortcut(Client.earnings)
corporate_actions = _shortcut(Client.corporate_actions)
etf_holdings = _shortcut(Client.etf_holdings)
sec_facts = _shortcut(Client.sec_facts)
macro = _shortcut(Client.macro)
macro_series = _shortcut(Client.macro_series)
treasury_yields = _shortcut(Client.treasury_yields)
fx = _shortcut(Client.fx)
screener = _shortcut(Client.screener)
search_screener = _shortcut(Client.search_screener)
line_items = _shortcut(Client.line_items)


def paginate(path: str, **params) -> Iterator[Result]:
    with Client() as client:
        yield from client.paginate(path, **params)
