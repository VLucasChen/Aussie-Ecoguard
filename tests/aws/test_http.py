import json

import pytest

from eco_common.http import json_response


def test_allows_only_the_configured_origin(monkeypatch):
    monkeypatch.setenv("ALLOWED_ORIGIN", "https://app.example.com/")
    response = json_response(200, {"ok": True})
    assert response["headers"]["Access-Control-Allow-Origin"] == "https://app.example.com"
    assert json.loads(response["body"]) == {"ok": True}


@pytest.mark.parametrize("value", [None, "", "*"])
def test_no_cors_header_without_an_explicit_origin(monkeypatch, value):
    if value is None:
        monkeypatch.delenv("ALLOWED_ORIGIN", raising=False)
    else:
        monkeypatch.setenv("ALLOWED_ORIGIN", value)
    assert "Access-Control-Allow-Origin" not in json_response(200, {})["headers"]
