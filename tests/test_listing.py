"""SDK exercises with no network or paid credentials."""

import json

import httpx
import pytest

import test_python_sdk
from test_python_sdk import envelope

qs = test_python_sdk.qs
wire = test_python_sdk.wire


def listing_row(identifier, venue="NYSE", currency="USD", kind="stock", **extra):
    market, code = identifier.split(":")
    return {
        "instrument_id": identifier,
        "namespace": market,
        "symbol": code.split(".")[0],
        "listing_symbol": code,
        "exchange": venue,
        "quote_currency": currency,
        "asset_type": kind,
        "name": "Example",
        "latest_price_date": "2026-11-13",
        **extra,
    }


def paid(data, cost=1, *, cursor=None, warnings=()):
    page = envelope(data, cursor)
    page["provenance"]["limitations"] = list(warnings)
    return httpx.Response(200, json=page, headers={"X-Credit-Cost": str(cost), "X-Request-Id": "anon"})


def test_listing_reuses_exact_selection_and_respects_budget(qs, wire):
    row = listing_row("us:TEST")
    calls = wire(
        paid([row, listing_row("us:TEST2")]),
        paid([{"close": 1}]),
        paid([{"date": "2026-11-13"}], 2, warnings=["Stale close"]),
        paid([{"values": {"revenue": 42}}]),
    )
    with qs.Client("private-key", workflow_id="review", max_credits_per_request=4, credit_budget=5) as client:
        stock = client.stock("test", exchange="nyse")
        assert stock.instrument_id == "us:TEST" and stock.snapshot_id == "s1"
        assert stock.details == row and stock.receipt.credit_cost == 1
        assert stock.quote().one() == {"close": 1}
        bars = stock.prices(period="5y", end="2026-11-13")
        assert len(bars) == 1 and list(bars) == bars.data and not bars.empty
        assert bars.warnings == ["Stale close"] and bars.credit_cost == 2
        assert stock.income(period="quarterly").one()["values"]["revenue"] == 42
        assert client.budget_remaining == 0
        with pytest.raises(qs.BudgetError):
            stock.snapshot()
    assert len(calls) == 4
    assert [req.headers["X-Max-Credits"] for req in calls] == ["4", "4", "3", "1"]
    assert all(req.headers["X-Workflow-Id"] == "review" for req in calls)
    assert calls[0].url.params["q"] == "TEST" and calls[0].url.params["asset_type"] == "stock"
    assert (
        calls[1].url.params["tickers"]
        == calls[2].url.params["ticker"]
        == calls[3].url.params["tickers"]
        == "us:TEST"
    )
    assert calls[2].url.params["start"] == "2021-11-13"
    assert calls[2].url.params["limit"] == "1827"
    assert "private-key" not in repr(stock)


def test_isin_never_guesses_across_listings_or_price_coverage(qs, wire):
    isin = "IE00BK5BQT80"
    eur = listing_row("global:VWCE.DE", "XETR", "EUR", "etf", isin=isin)
    usd = listing_row("global:VWRA.L", "LSE", "USD", "etf", isin=isin, latest_price_date=None)
    calls = wire(paid([eur, usd]), paid([eur, usd]), paid([{"weight": 0.2}]), paid([eur, usd]))
    with pytest.raises(qs.ListingResolutionError) as failure:
        qs.etf(isin)
    assert failure.value.code == "ambiguous_instrument"
    assert failure.value.candidates == ["global:VWCE.DE", "global:VWRA.L"]
    assert failure.value.candidate_details[1]["latest_price_date"] is None
    assert failure.value.receipt.credit_cost == 1
    selected = qs.etf(isin, exchange="XETR", currency="EUR")
    assert selected.holdings().first()["weight"] == 0.2
    assert calls[2].url.params["ticker"] == "global:VWCE.DE"
    assert calls[1].url.params["exchange"] == "XETR"
    with pytest.raises(qs.ListingResolutionError, match="unknown_instrument"):
        qs.etf(isin, exchange="LSE", currency="EUR")


def test_listing_delistings_and_settled_short_interest_pass_expected_params(qs, wire):
    calls = wire(
        paid([{"instrument_id": "us:AAPL", "reason": "merger_or_acquisition"}]),
        paid([{"instrument_id": "us:AAPL", "short_interest": 125000000}]),
    )
    with qs.Client("private-key") as client:
        listing = client.listing("us:AAPL")
        delist = listing.delistings(limit=5)
        si = listing.settled_short_interest(limit=3)
    assert delist.first()["reason"] == "merger_or_acquisition"
    assert si.first()["short_interest"] == 125000000
    assert calls[0].url.path == "/api/v1/delistings"
    assert calls[0].url.params["ticker"] == "us:AAPL" and calls[0].url.params["limit"] == "5"
    assert calls[1].url.path == "/api/v1/settled-short-interest"
    assert calls[1].url.params["ticker"] == "us:AAPL" and calls[1].url.params["limit"] == "3"


def test_never_select_partial_or_fuzzy_matches(qs, wire):
    calls = wire(paid([listing_row("us:ABC")], cursor="more"), paid([listing_row("us:ABCD")]), paid([]))
    with qs.Client() as c:
        with pytest.raises(qs.ListingResolutionError, match="incomplete_search"):
            c.resolve("ABC")
        with pytest.raises(qs.ListingResolutionError, match="unknown_instrument"):
            c.stock("ABC")
        bound = c.listing("US:brk-b")
        assert bound.instrument_id == "us:BRK.B"
        assert len(calls) == 2
        page = bound.quote()
        assert page.empty and page.first() is None
        with pytest.raises(ValueError):
            page.one()
        with pytest.raises(ValueError):
            c.listing("ABC")


@pytest.mark.parametrize(
    ("period", "end", "start"),
    [
        ("1y", "2024-02-29", "2023-02-28"),
        ("1mo", "2024-03-31", "2024-02-29"),
        ("YTD", "2025-02-02", "2025-01-01"),
        ("1d", "2025-06-03", "2025-06-03"),
        ("2w", "2026-01-01", "2025-12-19"),
    ],
)
def test_price_windows(qs, wire, period, end, start):
    requests = wire(paid([]))
    qs.prices("us:TEST", period=period, end=end)
    assert requests[0].url.params["start"] == start
    assert requests[0].url.params["end"] == end
    assert "period" not in requests[0].url.params
    with pytest.raises(ValueError):
        qs.prices("us:TEST", period=period, start=start)
    with pytest.raises(ValueError):
        qs.prices("us:TEST", period="last decade")
    assert len(requests) == 1


def test_shared_budget_pagination_and_fail_closed(qs, wire):
    calls = wire(
        paid([{"date": "2026-01-03"}], 2, cursor="p2", warnings=["first"]),
        paid([{"date": "2026-01-02"}], 1, cursor="p3", warnings=["second", "first"]),
    )
    with qs.Client(credit_budget=3) as c:
        p = c.listing("us:TEST").prices(period="1mo", end="2026-01-03", max_pages=5, limit=1)
        assert p.next_cursor == "p3" and p.credit_cost == 3 and p.receipt is None
        assert p.warnings == ["first", "second"]
        assert p.first()["date"] == "2026-01-02"
    assert calls[1].headers["X-Max-Credits"] == "1"
    assert calls[1].url.params["snapshot_id"] == "s1"


def test_missing_receipt_stops_subsequent_calls(qs, wire):
    calls = wire(httpx.Response(200, json=envelope()))
    with qs.Client(credit_budget=5) as c:
        with pytest.raises(qs.BudgetError, match="receipt"):
            c.quote("TEST")
        with pytest.raises(qs.BudgetError):
            c.quote("TEST")
        assert len(calls) == 1


def test_parallel_workers_share_one_client_budget(qs, wire):
    from concurrent.futures import ThreadPoolExecutor

    calls = wire(paid([]), paid([]))
    with qs.Client(credit_budget=2) as c, ThreadPoolExecutor(max_workers=3) as pool:
        jobs = [pool.submit(c.quote, "us:TEST") for _ in range(3)]
        assert sum(isinstance(task.exception(), qs.BudgetError) for task in jobs) == 1
        assert c.budget_remaining == 0
    assert [r.headers["X-Max-Credits"] for r in calls] == ["2", "1"]


def test_agent_tools_share_schema_and_return_recovery_info(qs, wire):
    from quantset.tools import build_agent_functions, openai_tool_schemas

    detail = listing_row("us:TEST")
    body = {
        "code": "ambiguous_instrument",
        "detail": "Several listings.",
        "candidates": ["us:TEST"],
        "candidate_details": [detail],
        "hint": "Choose a listing.",
    }
    calls = wire(
        httpx.Response(422, json=body, headers={"X-Credit-Cost": "0"}),
        *(paid([{"answer": True}]) for _ in range(5)),
    )
    with qs.Client("private-key", credit_budget=6) as client:
        tools = {f.__name__: f for f in build_agent_functions(client=client)}
        assert len(tools) == 9
        assert {s["function"]["name"] for s in openai_tool_schemas()} == set(tools)
        first = tools["quantset_quotes"](["TEST"])
        assert json.loads(first)["error"]["candidate_details"] == [detail] and "private-key" not in first
        assert json.loads(tools["quantset_etf_lookthrough"]("us:TEST", reverse_exposure=True)) == [
            {"answer": True}
        ]
        for view in ("segments", "institutional-ownership", "insider-activity", "debt-maturities"):
            assert json.loads(tools["quantset_sec_ownership_and_segments"]("us:TEST", view))[0]["answer"]
        assert "limit" not in calls[-2].url.params and client.budget_remaining == 1
        invalid = tools["quantset_sec_ownership_and_segments"]("us:TEST", "invalid")
        assert json.loads(invalid)["error"]["code"] == "invalid_parameter"
        assert len(calls) == 6


def test_agent_metadata_and_typed_errors(qs, wire):
    from quantset.tools import build_agent_functions

    calls = wire(
        paid([{"close": 2}], warnings=["Missing bars"]),
        httpx.Response(429, json={"detail": "Wait"}, headers={"Retry-After": "5"}),
        httpx.Response(422, json={"detail": "Over budget", "code": "credit_budget_exceeded"}),
    )
    with qs.Client() as c:
        fn = next(
            f
            for f in build_agent_functions(client=c, include_metadata=True)
            if f.__name__ == "quantset_quotes"
        )
        page = json.loads(fn(["us:TEST"]))
        assert page["provenance"]["limitations"] and page["receipt"]["credit_cost"] == 1
        with pytest.raises(qs.RateLimitError) as exc:
            c.quote("us:TEST")
        assert exc.value.retry_after == "5"
        with pytest.raises(qs.CreditLimitError):
            c.quote("us:TEST")
    assert len(calls) == 3


def test_bounded_reads_raw_pages_and_selected_fields(qs, wire):
    calls = wire(*(paid([{"instrument_id": "us:TEST"}]) for _ in range(4)))
    with qs.Client(max_credits_per_request=4, credit_budget=10) as c:
        listing = c.listing("us:TEST")
        listing.prices(period="1mo", end="2026-01-31", credit_budget=5, max_credits=2)
        assert calls[0].headers["X-Max-Credits"] == "2"
        assert "max_credits" not in calls[0].url.params
        listing.line_items("free_cash_flow", period="ttm")
        assert json.loads(calls[1].content)["line_items"] == ["free_cash_flow"]
        listing.sec_facts(concept="Assets")
        assert calls[2].url.params["ticker"] == "us:TEST"
        assert c.page("segments", ticker="us:TEST").one()["instrument_id"] == "us:TEST"
        assert c.budget_remaining == 6


def test_transport_failure_freezes_budget_and_never_retries(qs, monkeypatch):
    count = 0

    def timeout(*args, **kwargs):
        nonlocal count
        count += 1
        raise httpx.ReadTimeout("outcome unknown")

    with qs.Client(credit_budget=5) as c:
        monkeypatch.setattr(c._http, "request", timeout)
        with pytest.raises(httpx.ReadTimeout):
            c.quote("us:TEST")
        with pytest.raises(qs.BudgetError):
            c.quote("us:TEST")
    assert count == 1
