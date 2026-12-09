"""Regression for source-check's HTTP 400 when return search loses its context."""
import asyncio
from datetime import UTC, datetime

import pytest

from travel_deal_watcher.pipeline import run
from travel_deal_watcher.providers.base import ProviderError
from travel_deal_watcher.providers.serpapi import SerpApiProvider
from travel_deal_watcher.state import StateStore, empty_state


@pytest.mark.parametrize("previous_queries", [0, 12])
@pytest.mark.parametrize("mode", ["source-check", "fares"])
def test_return_lookup_preserves_round_trip_search_context(config, tmp_path, monkeypatch, mode, previous_queries):
    config.sources["travelpayouts"].enabled = False
    config.sources["serpapi"].terms_accepted = True
    config.telegram.enabled = False
    monkeypatch.setenv("SERPAPI_API_KEY", "test-key")
    store = StateStore(tmp_path / "state.json")
    state = empty_state()
    if mode == "fares":
        state["validation"]["serpapi"] = {"passed": True}
    state["query_log"] = [
        {"provider": "serpapi", "query_type": "source_validation_calendar",
         "query_key": f"previous-{index}", "status": "success",
         "created_at": datetime.now(UTC).isoformat()}
        for index in range(previous_queries)
    ]
    store.save(state)
    initial_params = {}
    return_calls = []

    def flight(origin, destination, departed, arrived):
        return {"departure_airport": {"id": origin, "time": departed},
                "arrival_airport": {"id": destination, "time": arrived}}

    async def response(self, url, *, params=None, headers=None):
        if url.endswith("account.json"):
            return {"plan_monthly_price": 0, "plan_searches_left": 100}
        if params["engine"] == "google_flights_calendar":
            if params["type"] == 2:
                return {"prices": []}
            return {"prices": [{"price": 7900, "outbound_date": "2027-10-11",
                                "return_date": "2027-10-25"}]}
        if params.get("departure_token"):
            return_calls.append(params)
            required = ("departure_id", "arrival_id", "outbound_date", "return_date",
                        "currency", "gl", "hl", "adults", "children", "infants_in_seat",
                        "travel_class", "type")
            if any(params.get(key) != initial_params[key] for key in required):
                raise ProviderError("serpapi returned HTTP 400: missing or changed round-trip context")
            return {"best_flights": [{"price": 7900, "total_duration": 1200,
                    "flights": [flight(params["arrival_id"], params["departure_id"],
                                       "2027-10-25 12:00", "2027-10-26 08:00")]}]}
        initial_params.update(params)
        return {"best_flights": [{"price": 7800, "departure_token": "opaque-token+/=",
                "total_duration": 1200,
                "flights": [flight(params["departure_id"], params["arrival_id"],
                                   "2027-10-11 10:00", "2027-10-12 08:00")]}]}

    monkeypatch.setattr(SerpApiProvider, "get_json", response)
    result = asyncio.run(run(config, store, mode))
    assert result["errors"] == 0
    assert result["fares"] == (1 if mode == "source-check" else 2)
    assert return_calls[0]["departure_token"] == "opaque-token+/="
    fares = list(store.load()["fares"].values())
    assert fares[0]["total_price"] == "7900"
    if mode == "source-check":
        assert store.load()["validation"]["serpapi"]["passed"] is True
