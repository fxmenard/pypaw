import pytest
import responses

from pypaw import ApiKeyAuth, BearerTokenAuth, PAWRestException, RestService
from pypaw.rest import odata_quote


def test_api_root_with_and_without_tenant():
    assert RestService("paw.example.com", BearerTokenAuth("t")).api_root == "https://paw.example.com/api/v1"
    rest = RestService("https://paw.example.com:9443/", ApiKeyAuth("k"), tenant="ABC123")
    assert rest.api_root == "https://paw.example.com:9443/api/ABC123/v1"


def test_odata_quote_escapes_quotes_and_keeps_slashes():
    assert odata_quote("it's/Q1 plan") == "it%27%27s/Q1%20plan"


@responses.activate
def test_bearer_token_sent():
    responses.get("https://paw.example.com/api/v1/content/assettypes", json={"value": []})
    RestService("paw.example.com", BearerTokenAuth(lambda: "abc")).GET("content/assettypes")
    assert responses.calls[0].request.headers["Authorization"] == "Bearer abc"


@responses.activate
def test_api_key_sent_as_basic():
    responses.get("https://paw.example.com/api/T1/v1/databases", json=[])
    RestService("paw.example.com", ApiKeyAuth("secret"), tenant="T1").GET("databases")
    assert responses.calls[0].request.headers["Authorization"].startswith("Basic ")


@responses.activate
def test_error_raises_rest_exception():
    responses.get("https://paw.example.com/api/v1/content/x", status=404, json={"error": {"message": "nope"}})
    with pytest.raises(PAWRestException) as err:
        RestService("paw.example.com", BearerTokenAuth("t")).GET("content/x")
    assert err.value.status_code == 404
    assert err.value.message == "nope"


@responses.activate
def test_json_is_decoded_as_utf8_whatever_the_header_says():
    responses.get(
        "https://paw.example.com/api/v1/useradmin/users",
        body='{"displayName": "François"}'.encode("utf-8"),
        content_type="application/json; charset=ISO-8859-1",
    )
    rest = RestService("paw.example.com", BearerTokenAuth("t"))
    assert rest.GET("useradmin/users").json()["displayName"] == "François"


@responses.activate
def test_error_body_with_nested_message_is_reported_as_text(paw):
    from conftest import API

    responses.get(f"{API}/content/x", status=403, json={"message": {"code": "denied", "text": "no access"}})
    try:
        paw.rest.GET("content/x")
    except PAWRestException as e:
        assert e.status_code == 403
        assert "no access" in e.message
    else:
        raise AssertionError("expected PAWRestException")
