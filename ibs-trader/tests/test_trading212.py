import base64
import json

import pytest
import requests

from ibs_trader.brokers.trading212 import Trading212Broker, Trading212Client, Trading212Error


class FakeResp:
    def __init__(self, status=200, body=None, headers=None):
        self.status_code = status
        self._body = body
        self.headers = headers or {}
        self.content = b"" if body is None else json.dumps(body).encode()
        self.text = self.content.decode()

    def json(self):
        return self._body


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)  # list of FakeResp or Exception
        self.calls = []

    def request(self, method, url, headers=None, timeout=None, json=None, **kw):
        self.calls.append({"method": method, "url": url, "headers": headers, "json": json})
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


class Clock:
    def __init__(self):
        self.t = 1000.0
        self.slept = []

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.slept.append(s)
        self.t += s


def client(responses, secret=None, env="demo"):
    clk = Clock()
    s = FakeSession(responses)
    c = Trading212Client("KEY", secret, env, session=s, sleep=clk.sleep, clock=clk)
    return c, s, clk


def test_auth_headers_and_base_url():
    c, s, _ = client([FakeResp(body={"free": 1}), FakeResp(body={"free": 1})])
    c.account_cash()
    assert s.calls[0]["headers"]["Authorization"] == "KEY"
    assert s.calls[0]["url"] == "https://demo.trading212.com/api/v0/equity/account/cash"

    c2, s2, _ = client([FakeResp(body={})], secret="SECRET", env="live")
    c2.account_cash()
    expected = "Basic " + base64.b64encode(b"KEY:SECRET").decode()
    assert s2.calls[0]["headers"]["Authorization"] == expected
    assert s2.calls[0]["url"].startswith("https://live.trading212.com/api/v0")


def test_market_order_body_and_sell_sign():
    c, s, _ = client([FakeResp(body={"id": 1, "status": "NEW"})])
    c.place_market_order("AAPL_US_EQ", -1.5)
    call = s.calls[0]
    assert call["method"] == "POST" and call["url"].endswith("/equity/orders/market")
    assert call["json"] == {"ticker": "AAPL_US_EQ", "quantity": -1.5, "extendedHours": False}


def test_429_is_retried_and_throttle_respected():
    c, s, clk = client([FakeResp(429, {"e": 1}, {"Retry-After": "3"}), FakeResp(body=[])])
    assert c.portfolio() == []
    assert len(s.calls) == 2
    assert 3.0 in clk.slept


def test_http_error_raises():
    c, _, _ = client([FakeResp(401, {"msg": "bad key"})])
    with pytest.raises(Trading212Error) as e:
        c.account_info()
    assert e.value.status == 401


def test_broker_position_and_currency():
    c, _, _ = client([
        FakeResp(body=[{"ticker": "AAPL_US_EQ", "quantity": 2.5}, {"ticker": "MSFT_US_EQ", "quantity": 1}]),
        FakeResp(body={"currencyCode": "GBP", "id": 1}),
        FakeResp(body=[{"ticker": "AAPL_US_EQ", "currencyCode": "USD", "name": "Apple"}]),
    ])
    b = Trading212Broker(c)
    assert b.position("AAPL_US_EQ") == 2.5
    assert b.account_currency() == "GBP"
    assert b.instrument_currency("AAPL_US_EQ") == "USD"


def test_order_filled_when_it_leaves_pending_list():
    c, s, _ = client([
        FakeResp(body={"id": 42, "status": "NEW"}),
        FakeResp(body={"id": 42, "status": "CONFIRMED"}),
        FakeResp(404, {"msg": "not found"}),
    ])
    res = Trading212Broker(c).market_order("AAPL_US_EQ", 1.0, 100.0)
    assert res.ok and res.order_id == "42" and not res.ambiguous
    assert [x["method"] for x in s.calls] == ["POST", "GET", "GET"]


def test_order_rejected_and_ambiguous_paths():
    c, _, _ = client([FakeResp(400, {"code": "InsufficientFreeForStocksBuy"})])
    res = Trading212Broker(c).market_order("AAPL_US_EQ", 1.0, 100.0)
    assert not res.ok and not res.ambiguous

    c, _, _ = client([requests.Timeout("timed out")])
    res = Trading212Broker(c).market_order("AAPL_US_EQ", 1.0, 100.0)
    assert not res.ok and res.ambiguous

    c, _, _ = client([FakeResp(body={"id": 7, "status": "NEW"}), FakeResp(body={"id": 7, "status": "REJECTED"})])
    res = Trading212Broker(c).market_order("AAPL_US_EQ", 1.0, 100.0)
    assert not res.ok and "REJECTED" in res.message


def test_order_timeout_is_ambiguous():
    pending = [FakeResp(body={"id": 9, "status": "NEW"})] * 200
    c, _, _ = client([FakeResp(body={"id": 9, "status": "NEW"}), *pending])
    res = Trading212Broker(c, fill_timeout=5).market_order("AAPL_US_EQ", 1.0, 100.0)
    assert not res.ok and res.ambiguous
