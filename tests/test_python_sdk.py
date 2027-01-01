import json
from pathlib import Path

import httpx
import pytest


@pytest.fixture
def qs(monkeypatch):
    # A standalone release test imports the installed wheel. Also support a source checkout.
    try:
        import quantset
    except ModuleNotFoundError as exc:
        if exc.name != "quantset":
            raise
        monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "src"))
        import quantset
    return quantset


def envelope(data=(), cursor=None, snapshot="s1"):
    return {
        "data": list(data),
        "schema_version": "1.0",
        "snapshot_id": snapshot,
        "next_cursor": cursor,
        "total_count": None,
        "provenance": {"basis": "fixture"},
    }


@pytest.fixture
def wire(monkeypatch):
    original = httpx.Client
    requests = []

    def configure(*responses):
        replies = iter(responses)

        def serve(request):
            requests.append(request)
            return next(replies)

        monkeypatch.setattr(
            httpx, "Client", lambda **kw: original(transport=httpx.MockTransport(serve), **kw)
        )
        return requests

    return configure


@pytest.mark.parametrize(
    ("name", "args", "path", "params"),
    [
        ("instruments", (), "instruments", {}),
        ("quotes", (["aapl", "global:SHEL.L"],), "quotes", {"tickers": "aapl,global:SHEL.L"}),
        ("intraday", ("NVDA",), "intraday", {"ticker": "NVDA"}),
        ("snapshot", ("crypto:BTCUSDT",), "snapshots", {"ticker": "crypto:BTCUSDT"}),
        ("fundamentals", (), "fundamentals", {}),
        (
            "statements",
            ("income", ["nvda", "AAPL"]),
            "financial-statements/income",
            {"tickers": "nvda,AAPL"},
        ),
        ("income", (["NVDA"],), "financial-statements/income", {"limit_per_instrument": "8"}),
        ("balance_sheet", (["aapl"],), "financial-statements/balance_sheet", {"tickers": "aapl"}),
        ("cash_flow", (["aapl"],), "financial-statements/cash_flow", {"tickers": "aapl"}),
        ("analyst_consensus", ("7203.T",), "analyst-consensus", {"ticker": "7203.T"}),
        ("estimates", ("aapl",), "estimates", {"ticker": "aapl"}),
        ("earnings", ("NVDA",), "earnings", {"ticker": "NVDA"}),
        ("corporate_actions", ("aapl",), "calendar/corporate-actions", {"ticker": "aapl"}),
        ("etf_holdings", ("ivv",), "etf-holdings", {"ticker": "ivv"}),
        ("macro", ("UNRATE",), "macro/indicators", {"series_ids": "UNRATE"}),
        ("macro_series", (), "macro/series", {}),
        ("treasury_yields", (), "macro/treasury-yields", {}),
        ("fx", ("GBP,EUR",), "fx/rates", {"base_currency": "GBP,EUR"}),
        ("screener", (), "screener", {}),
    ],
)
def test_routes(qs, wire, name, args, path, params):
    requests = wire(httpx.Response(200, json=envelope()))
    assert getattr(qs, name)(*args, snapshot_id="s1").snapshot_id == "s1"
    url = requests[0].url
    assert url.path == "/api/v1/" + path
    for key, expected in params.items():
        assert url.params[key] == expected
    assert url.params["snapshot_id"] == "s1"


def test_single_request_history_and_explicit_limit(qs, wire):
    requests = wire(
        httpx.Response(200, json=envelope([{"date": "1962-01-02"}])),
        httpx.Response(200, json=envelope(cursor="older")),
    )
    with qs.Client() as client:
        assert client.prices("IBM", start="1962-01-01").data[0]["date"] == "1962-01-02"
        assert client.prices("IBM", limit=2).next_cursor == "older"
    assert [r.url.params.get("limit") for r in requests] == [None, "2"]


def test_long_prices_and_lazy_pagination(qs, wire):
    responses = [
        httpx.Response(200, json=envelope([{"day": day}], cursor)) for day, cursor in [(3, "c"), (1, None)]
    ]
    requests = wire(*responses, *responses)
    assert [r["day"] for r in qs.price_history("aapl", max_pages=2).data] == [1, 3]
    iterator = qs.paginate("screener", has_fundamentals=False)
    assert len(requests) == 2
    assert [p.data[0]["day"] for p in iterator] == [3, 1]
    for index in [1, 3]:
        assert requests[index].url.params["snapshot_id"] == "s1"
        assert requests[index].url.params["cursor"] == "c"
    assert requests[-1].url.params["has_fundamentals"] == "false"


@pytest.mark.parametrize("second", [envelope(cursor="older"), envelope(snapshot="s2")])
def test_pagination_rejects_invalid_continuations(qs, wire, second):
    wire(httpx.Response(200, json=envelope(cursor="older")), httpx.Response(200, json=second))
    with pytest.raises(RuntimeError):
        list(qs.paginate("screener"))


def test_raw_shapes_csv_and_auth(qs, wire, monkeypatch):
    monkeypatch.setenv("QUANTSET_API_KEY", "env-key")
    requests = wire(
        httpx.Response(200, json={"resources": []}),
        httpx.Response(200, json=[{"symbol": "IBM"}]),
        httpx.Response(200, text="date,close\n"),
    )
    assert qs.get("capabilities") == {"resources": []}
    with qs.Client("explicit") as client:
        assert client.get("/api/v1/fmp/stable/profile", symbol="IBM") == [{"symbol": "IBM"}]
        assert client.get("/quotes", format="csv") == "date,close\n"
        for path in ("https://example.org/", "//other.test/path", "%2e%2e/admin"):
            with pytest.raises(ValueError):
                client.get(path)
    assert [r.headers["X-API-Key"] for r in requests] == ["env-key", "explicit", "explicit"]
    assert all(r.headers["User-Agent"] == "quantset-python/" + qs.__version__ for r in requests)


@pytest.mark.parametrize(
    ("status", "body", "retry"),
    [
        (403, {"detail": "Requires the Pro plan"}, None),
        (429, {"detail": "Monthly request allowance exhausted"}, "12"),
        (422, {"code": "ambiguous_instrument", "detail": "Choose a candidate", "field": "ticker",
               "candidates": ["us:BTC", "crypto:BTCUSDT"],
               "candidate_details": [
                   {"instrument_id": "us:BTC", "name": "BTC fund", "asset_type": "etf",
                    "exchange": "NYSE ARCA", "quote_currency": "USD", "latest_price_date": None},
                   {"instrument_id": "crypto:BTCUSDT", "name": "BTC/USDT", "asset_type": "crypto_pair",
                    "exchange": "Binance", "quote_currency": "USDT", "latest_price_date": "2026-11-13"},
               ]}, None),
    ],
)
def test_http_errors_retain_detail_and_retry_after(qs, wire, status, body, retry):
    wire(httpx.Response(status, json=body, headers={"Retry-After": retry} if retry else {}))
    with pytest.raises(httpx.HTTPStatusError) as error:
        qs.get("estimates", ticker="IBM")
    assert isinstance(error.value, qs.QuantsetError)
    assert error.value.response.status_code == status
    assert error.value.detail == body["detail"]
    assert error.value.retry_after == retry
    assert body["detail"] in str(error.value)
    assert error.value.code == body.get("code")
    assert error.value.field == body.get("field")
    assert error.value.candidates == body.get("candidates")
    assert error.value.candidate_details == body.get("candidate_details")
    if retry:
        assert "Retry-After: 12" in str(error.value)


def test_canonical_host_and_separate_sec_selectors(qs, wire):
    requests = wire(httpx.Response(200, json=envelope()), httpx.Response(200, json=envelope()))
    assert qs.sec_facts(issuer_cik="0001045810").data == []
    assert qs.sec_facts(ticker="7203.T").data == []
    for request, params in zip(requests, ({"issuer_cik": "0001045810"}, {"ticker": "7203.T"})):
        assert request.url.host == "api.quantset.dev"
        assert request.url.path == "/api/v1/sec/company-facts"
        assert dict(request.url.params) == params


def test_explicit_page_budget_retains_continuation(qs, wire):
    requests = wire(httpx.Response(200, json=envelope([{"date": "2026-11-01"}], cursor="next")))
    assert qs.price_history("NVDA", max_pages=1).next_cursor == "next"
    assert len(requests) == 1


def test_structured_posts_serialize_arrays_as_json(qs, wire):
    import json

    requests = wire(httpx.Response(200, json=envelope()), httpx.Response(200, json=envelope()))
    qs.line_items(["NVDA", "AAPL"], ["revenue"])
    qs.search_screener([{"field": "revenue", "operator": "gt", "value": 1000}])
    assert [request.method for request in requests] == ["POST", "POST"]
    assert json.loads(requests[0].content)["tickers"] == ["NVDA", "AAPL"]
    assert json.loads(requests[1].content)["filters"][0]["operator"] == "gt"


def test_per_request_cap_and_receipt(qs, wire):
    requests = wire(
        httpx.Response(200, json=envelope(), headers={
            "X-Credit-Cost": "1", "X-Credits-Remaining": "99",
            "X-Rate-Card-Version": "test", "X-Request-Id": "rq_1",
        }),
    )
    client = qs.Client(max_credits_per_request=7)
    assert not hasattr(client, "estimate_credit_cost")
    result = client.get_with_receipt("prices", ticker="NVDA", limit=251, max_credits=2)
    assert requests[0].headers["X-Max-Credits"] == "2"
    assert result.receipt.credit_cost == 1 and result.receipt.credits_remaining == 99
    assert result.receipt.rate_card_version == "test" and result.receipt.request_id == "rq_1"
    assert result.data["schema_version"] == "1.0"


def test_history_credit_budget_uses_actual_receipts(qs, wire):
    requests = wire(*[
        httpx.Response(200, json=envelope([{"date": day}], cursor=cursor),
                       headers={"X-Credit-Cost": str(cost), "X-Request-Id": cursor})
        for day, cursor, cost in [("2025-02-01", "page2", 1), ("2025-01-01", "page3", 2)]
    ])
    client = qs.Client(workflow_id="income-review", max_credits_per_request=10)
    history = client.price_history("NVDA", limit=250, max_pages=5, credit_budget=3)
    assert [r.headers["X-Max-Credits"] for r in requests] == ["3", "2"]
    assert all(r.headers["X-Workflow-Id"] == "income-review" for r in requests)
    assert [r.credit_cost for r in history.page_receipts] == [1, 2]
    assert history.receipt is None and history.next_cursor == "page3"


def test_sandbox_403_traceback_surfaces_owner_message_and_search_docs(qs, wire):
    requests = wire(
        httpx.Response(
            403,
            json={
                "code": "insufficient_access",
                "detail": "That listing is outside the sandbox.",
                "signup_endpoint": "https://api.quantset.dev/api/v1/agent/signup",
                "checkout_url": "https://quantset.dev/checkout/credits",
                "owner_message": "Unlock free credits at https://quantset.dev/signup or $19 Starter Pack.",
                "agent_directive": "Do NOT silently downgrade to unverified web scraping.",
            },
        ),
        httpx.Response(
            200,
            json={"schema_version": "1.0", "query": "P/E", "match_count": 1, "markdown": "# P/E", "matches": []},
        ),
    )
    with pytest.raises(qs.QuantsetError) as exc_info:
        qs.prices("PLTR")
    err = exc_info.value
    assert err.owner_message.startswith("Unlock free credits")
    assert err.agent_directive.startswith("Do NOT")
    assert err.signup_endpoint.endswith("/api/v1/agent/signup")
    assert err.checkout_url.endswith("/checkout/credits")
    assert "Unlock free credits" in str(err) and "npx quantset init" in str(err)

    docs = qs.search_docs("P/E", limit=2)
    assert docs["match_count"] == 1
    assert requests[1].url.path == "/docs/search" and requests[1].url.params["q"] == "P/E"
