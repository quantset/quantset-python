"""Read market data from Quantset."""

import json
import os
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from typing import Any, Concatenate, Literal, ParamSpec, TypedDict, TypeVar
from urllib.parse import quote, unquote, urlsplit

import httpx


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

        return cls(number("X-Credit-Cost"), number("X-Credits-Remaining"),
                   response.headers.get("X-Rate-Card-Version"), response.headers.get("X-Request-Id"))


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

    def to_df(self):
        """Return a pandas DataFrame with nested statement values as dotted columns."""
        import pandas as pd

        return pd.json_normalize(self.data)

    def to_polars(self):
        """Return a Polars DataFrame. Nested statement values are Struct columns."""
        import polars as pl

        return pl.from_dicts(self.data, infer_schema_length=None) if self.data else pl.DataFrame()


def _ticker_list(tickers: Sequence[str]) -> list[str]:
    if isinstance(tickers, str):
        raise TypeError("Pass tickers as a sequence of listing selectors")
    return list(tickers)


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
        self.candidates = self.error.get("candidates")
        self.snapshot_id = self.error.get("snapshot_id")
        self.receipt = CreditReceipt.from_response(response)
        self.retry_after = response.headers.get("Retry-After")
        detail = self.detail if isinstance(self.detail, str) else json.dumps(self.detail)
        message = f"Quantset HTTP {response.status_code}: {detail}"
        if self.retry_after is not None:
            message += f" (Retry-After: {self.retry_after})"
        super().__init__(message, request=response.request, response=response)


StatementKind = Literal["income", "balance_sheet", "cash_flow"]


class ScreenerFilter(TypedDict):
    field: str
    operator: Literal["gt", "lt", "gte", "lte", "eq", "in"]
    value: Any


class ScreenerOrderBy(TypedDict, total=False):
    field: str
    direction: Literal["asc", "desc", "ASC", "DESC"]


class Client:
    def __init__(self, api_key: str | None = None, *, base_url: str = "https://api.quantset.dev",
                 max_credits_per_request: int | None = None, workflow_id: str | None = None):
        self.max_credits_per_request = _credit_limit(max_credits_per_request)
        self.workflow_id = workflow_id
        self._http = httpx.Client(
            base_url=base_url.rstrip("/") + "/api/v1/",
            headers={"X-API-Key": api_key or os.getenv("QUANTSET_API_KEY") or "mw_demo"},
            timeout=30,
        )

    def close(self):
        self._http.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def get(self, path: str, **params) -> Any:
        """Return one decoded API response. Paths are relative to /api/v1."""
        return self.get_with_receipt(path, **params).data

    def post(self, path: str, body: dict[str, Any]) -> Any:
        """Submit a JSON body to an operation under /api/v1."""
        return self.post_with_receipt(path, body).data

    def get_with_receipt(self, path: str, *, max_credits: int | None = None, workflow_id: str | None = None, **params) -> BilledResponse:
        return self._request("GET", path, params=params, max_credits=max_credits, workflow_id=workflow_id)

    def post_with_receipt(self, path: str, body: dict[str, Any], *, max_credits: int | None = None, workflow_id: str | None = None) -> BilledResponse:
        return self._request("POST", path, body=body, max_credits=max_credits, workflow_id=workflow_id)

    def rate_card(self) -> dict[str, Any]:
        """Read the immutable version and billing rules effective now."""
        return self.get("billing/rate-card")

    def estimate_credit_cost(self, method: str, path: str, *, params=None, body=None) -> dict[str, Any]:
        request = {"method": method, "path": "/" + path.removeprefix("/api/v1/").lstrip("/")}
        if params is not None:
            request["params"] = params
        if body is not None:
            request["body"] = body
        return self.post("billing/estimate", request)

    def _request(self, method: str, path: str, *, params=None, body=None, max_credits=None, workflow_id=None) -> BilledResponse:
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
        limits = [n for n in (self.max_credits_per_request, _credit_limit(max_credits)) if n is not None]
        headers = {"X-Max-Credits": str(min(limits))} if limits else {}
        workflow = self.workflow_id if workflow_id is None else workflow_id
        if workflow is not None:
            headers["X-Workflow-Id"] = workflow
        response = self._http.request(method, "./" + path, params=_query_params(params or {}), json=body, headers=headers)
        if not response.is_success:
            raise QuantsetError(response)
        data = response.text if params and params.get("format") == "csv" else response.json()
        return BilledResponse(data, CreditReceipt.from_response(response))

    def _page(self, path: str, **params) -> Result:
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

    def paginate(self, path: str, *, max_pages: int | None = None, credit_budget: int | None = None, **params) -> Iterator[Result]:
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
            page = self._page(path, **call_params)
            if credits is not None:
                cost = page.receipt.credit_cost
                if cost is None or cost > credits:
                    raise RuntimeError("Missing or inconsistent credit receipt on a budgeted read")
                credits -= cost
            if snapshot is not None and page.snapshot_id != snapshot:
                raise RuntimeError("Quantset changed snapshots during pagination")
            snapshot = page.snapshot_id
            cursor = page.next_cursor
            if cursor is not None and cursor in seen:
                raise RuntimeError("Quantset returned a repeated cursor")
            yield page
            if cursor is None or credits == 0:
                return
            if snapshot is None:
                raise RuntimeError("Quantset returned a continuation without a snapshot")
            if remaining is not None:
                remaining -= 1
            seen.add(cursor)
            params.update(cursor=cursor, snapshot_id=snapshot)

    def prices(
        self,
        ticker: str,
        *,
        start: str | None = None,
        end: str | None = None,
        limit: int | None = None,
        basis: Literal["raw", "comparable"] = "raw",
        cursor: str | None = None,
        snapshot_id: str | None = None,
    ) -> Result:
        """Read one daily price page, oldest first within the page."""
        return self._page(
            "prices", ticker=ticker, start=start, end=end, limit=limit, basis=basis,
            cursor=cursor, snapshot_id=snapshot_id,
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
        basis: Literal["raw", "comparable"] = "raw",
        cursor: str | None = None,
        snapshot_id: str | None = None,
    ) -> Result:
        """Read up to max_pages daily price pages and combine rows in ascending date order."""
        if type(max_pages) is not int or max_pages < 1:
            raise ValueError("max_pages must be a positive integer")
        pages = list(self.paginate(
            "prices", ticker=ticker, max_pages=max_pages, credit_budget=credit_budget, start=start, end=end,
            limit=limit, basis=basis, cursor=cursor, snapshot_id=snapshot_id,
        ))
        newest = pages[0]
        newest.page_receipts = tuple(page.receipt for page in pages if page.receipt is not None)
        if len(pages) > 1:
            newest.receipt = None
        newest.data = [row for page in reversed(pages) for row in page.data]
        newest.next_cursor = pages[-1].next_cursor
        return newest

    def statements(
        self,
        kind: StatementKind,
        tickers: Sequence[str],
        *,
        limit_per_instrument: int = 8,
        period: str = "annual",
        **params,
    ) -> Result:
        if kind not in ("income", "balance_sheet", "cash_flow"):
            raise ValueError("Expected income, balance_sheet, or cash_flow")
        return self._page(
            "financial-statements/" + kind,
            tickers=_ticker_list(tickers),
            limit_per_instrument=limit_per_instrument,
            period=period,
            **params,
        )

    def income(self, tickers: Sequence[str], **params) -> Result:
        return self.statements("income", tickers, **params)

    def balance_sheet(self, tickers: Sequence[str], **params) -> Result:
        return self.statements("balance_sheet", tickers, **params)

    def cash_flow(self, tickers: Sequence[str], **params) -> Result:
        return self.statements("cash_flow", tickers, **params)

    def quotes(self, tickers: Sequence[str], **params) -> Result:
        return self._page("quotes", tickers=_ticker_list(tickers), **params)

    def instruments(self, **params) -> Result:
        return self._page("instruments", **params)

    def intraday(self, ticker: str, **params) -> Result:
        return self._page("intraday", ticker=ticker, **params)

    def snapshot(self, ticker: str, **params) -> Result:
        return self._page("snapshots", ticker=ticker, **params)

    def fundamentals(self, **params) -> Result:
        return self._page("fundamentals", **params)

    def screener(self, **params) -> Result:
        return self._page("screener", **params)

    def analyst_consensus(self, ticker: str, **params) -> Result:
        return self._page("analyst-consensus", ticker=ticker, **params)

    def estimates(self, ticker: str, **params) -> Result:
        return self._page("estimates", ticker=ticker, **params)

    def earnings(self, ticker: str, **params) -> Result:
        return self._page("earnings", ticker=ticker, **params)

    def corporate_actions(self, ticker: str, **params) -> Result:
        return self._page("calendar/corporate-actions", ticker=ticker, **params)

    def etf_holdings(self, ticker: str, **params) -> Result:
        return self._page("etf-holdings", ticker=ticker, **params)

    def instrument(self, instrument_id: str, **params) -> Result:
        return self._page("instruments/" + quote(instrument_id, safe=":"), **params)

    def sec_facts(self, *, ticker: str | None = None, issuer_cik: str | None = None, **params) -> Result:
        if (ticker is None) == (issuer_cik is None):
            raise ValueError("Provide exactly one of ticker or issuer_cik")
        return self._page("sec/company-facts", ticker=ticker, issuer_cik=issuer_cik, **params)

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
        body = dict(filters=list(filters), namespace=namespace, as_of=as_of, currency=currency,
                    percent_format=percent_format, order_by=order_by, limit=limit)
        result = self.post_with_receipt("screener/search", body)
        return self._parse_page(result.data, result.receipt)

    def line_items(
        self,
        tickers: Sequence[str],
        line_items: Sequence[str],
        *,
        period: Literal["annual", "quarterly", "ttm"] = "annual",
        start: str | None = None,
        end: str | None = None,
        limit_per_instrument: int = 4,
    ) -> Result:
        body = dict(tickers=_ticker_list(tickers), line_items=list(line_items), period=period, start=start, end=end,
                    limit_per_instrument=limit_per_instrument)
        result = self.post_with_receipt("financial-statements/line-items", body)
        return self._parse_page(result.data, result.receipt)

    def macro(self, series_ids: str | None = None, **params) -> Result:
        return self._page("macro/indicators", series_ids=series_ids, **params)

    def macro_series(self, **params) -> Result:
        return self._page("macro/series", **params)

    def treasury_yields(self, **params) -> Result:
        return self._page("macro/treasury-yields", **params)

    def fx(self, base_currency: str | None = None, **params) -> Result:
        return self._page("fx/rates", base_currency=base_currency, **params)


P = ParamSpec("P")
T = TypeVar("T")


def _shortcut(method: Callable[Concatenate[Client, P], T]) -> Callable[P, T]:
    def call(*args: P.args, **kwargs: P.kwargs) -> T:
        with Client() as client:
            return method(client, *args, **kwargs)

    call.__name__ = method.__name__
    call.__doc__ = method.__doc__
    return call


get = _shortcut(Client.get)
get_with_receipt = _shortcut(Client.get_with_receipt)
post_with_receipt = _shortcut(Client.post_with_receipt)
rate_card = _shortcut(Client.rate_card)
estimate_credit_cost = _shortcut(Client.estimate_credit_cost)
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
