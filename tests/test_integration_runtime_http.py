"""HTTP handler in IntegrationRuntime talks through httpx."""

from __future__ import annotations

import httpx

from hachi.integrations.runtime import IntegrationRuntime
from hachi.og_engine.parser import OGNode


def _http_handler(monkeypatch, status: int, text: str):
    class _Resp:
        def __init__(self) -> None:
            self.status_code = status
            self.text = text

        def raise_for_status(self) -> None:
            if self.status_code >= 400:
                req = httpx.Request("GET", "https://example.com/x")
                resp = httpx.Response(self.status_code, text=self.text, request=req)
                raise httpx.HTTPStatusError("err", request=req, response=resp)

    class _Client:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        def __enter__(self) -> _Client:
            return self

        def __exit__(self, *args: object) -> bool:
            return False

        def request(
            self,
            method: str,
            url: str,
            content: bytes | None = None,
            headers: dict[str, str] | None = None,
        ) -> _Resp:
            return _Resp()

    monkeypatch.setattr("hachi.integrations.runtime.httpx.Client", _Client)
    runtime = IntegrationRuntime()
    node = OGNode(
        name="demo",
        role="integration",
        config={"type": "http", "base_url": "https://example.com"},
    )
    assert runtime._setup_http(node) is True
    return runtime._handlers["demo"]


def test_http_request_ok(monkeypatch) -> None:
    fn = _http_handler(monkeypatch, 200, "hello-world")
    out = fn("GET", "v1/ping")
    assert out.startswith("Status: 200")
    assert "hello-world" in out


def test_http_request_maps_http_error(monkeypatch) -> None:
    fn = _http_handler(monkeypatch, 404, "missing")
    out = fn("GET", "v1/missing")
    assert out.startswith("HTTP Error 404:")
    assert "missing" in out
