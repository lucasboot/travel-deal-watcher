from datetime import date
from urllib.parse import parse_qs, urlsplit

from travel_deal_watcher.notifications.formatter import _search_url

# Captured working link supplied by the user, not produced by our encoder.
WORKING_TFS = (
    "CBwQAhoeEgoyMDI3LTEwLTAzagcIARIDRkNPcgcIARIDU1pYGh4SCjIwMjctMTAtMTdq"
    "BwgBEgNTWlhyBwgBEgNGQ09AAUgBcAGYAQE"
)


def test_generated_round_trip_matches_user_confirmed_working_link():
    url = _search_url("FCO", "SZX", date(2027, 10, 3), date(2027, 10, 17))
    params = parse_qs(urlsplit(url).query)
    assert params.get("tfs") == [WORKING_TFS]
    assert "q" not in params
    assert params["curr"] == ["BRL"]
    assert params["hl"] == ["pt"]
    assert params["gl"] == ["br"]
    assert params["tfu"] == ["EgIIAg"]


def test_one_way_does_not_include_return_leg():
    from base64 import urlsafe_b64decode

    url = _search_url("FCO", "SZX", date(2027, 10, 3))
    token = parse_qs(urlsplit(url).query)["tfs"][0]
    payload = urlsafe_b64decode(token + "=" * (-len(token) % 4))
    assert payload.count(b"2027-10-03") == 1
    assert payload.count(b"FCO") == 1 and payload.count(b"SZX") == 1
    assert payload.endswith(b"\x98\x01\x02")  # One-way trip enum.


def test_search_keeps_passenger_count_cabin_and_currency():
    from base64 import urlsafe_b64decode

    url = _search_url(
        "FCO", "SZX", date(2027, 10, 3), passengers=2, cabin_class="business", currency="USD"
    )
    params = parse_qs(urlsplit(url).query)
    token = params["tfs"][0]
    payload = urlsafe_b64decode(token + "=" * (-len(token) % 4))
    assert b"\x40\x01\x40\x01\x48\x03" in payload
    assert params["curr"] == ["USD"]
