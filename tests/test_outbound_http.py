import socket

import pytest

from dmtrigger import outbound_http


@pytest.mark.parametrize("url", [
    "http://allowed.example/", "https://other.example/", "https://allowed.example:80/",
    "https://user@allowed.example/", "https://allowed.example/#fragment",
])
def test_denied_destination_fails_before_dns(url, monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **kw: pytest.fail("DNS was used"))
    with pytest.raises(outbound_http.OutboundError):
        outbound_http.HTTPSClient(("allowed.example",)).request(url, "GET")


def test_resolution_requires_all_addresses_to_be_public(monkeypatch):
    public = (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("1.1.1.1", 443))
    private = (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("127.0.0.1", 443))
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **kw: [public, private])
    with pytest.raises(outbound_http.OutboundError, match="https_address_not_public"):
        outbound_http._resolve("allowed.example")
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **kw: [public])
    assert outbound_http._resolve("allowed.example") == (socket.AF_INET, ("1.1.1.1", 443))


def test_owner_alert_sends_once_even_when_meta_is_blocked(env, monkeypatch):
    from dmtrigger import alerts
    from dmtrigger.worker import Worker

    sent = []

    class FakeHTTPS:
        def request(self, url, method, body, *, read_json):
            sent.append((method, body, read_json))

    monkeypatch.setattr(outbound_http.HTTPSClient, "for_destination", lambda url: FakeHTTPS())
    worker = Worker(env.engine, clock=env.clock, alert_webhook="https://allowed.example/")
    with env.store.tx() as connection:
        alerts.emit(connection, "meta_token_rejected", now=env.clock())
        env.store.set_state(connection, "token_blocked", True)
    worker.tick()
    worker._alerts.join()                       # it is sent in the background
    worker.tick()
    assert sent == [("POST", {"account": env.engine.acc.name, "code": "meta_token_rejected",
                              "at": env.clock()}, False)]
    assert env.store.q1("SELECT status FROM jobs WHERE kind='owner_alert'")[0] == "done"
