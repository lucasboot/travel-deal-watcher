from base64 import urlsafe_b64decode
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from urllib.parse import parse_qs, urlsplit

from travel_deal_watcher.complements import complement_suggestions, fresh_fares
from travel_deal_watcher.models import FareObservation, FlightSegment
from travel_deal_watcher.notifications.formatter import format_daily_digest
from travel_deal_watcher.planner import plan_serpapi, promising_followups, reserve_query
from travel_deal_watcher.state import empty_state


def ticket(
    origin, destination, depart, returned, price, *, detailed=False, arrival=None, final=None
):
    fare = FareObservation(
        observation_id=f"{origin}:{destination}:{depart}:{price}",
        source="test",
        confidence="recent_query" if detailed else "cached_indicative",
        observed_at=datetime.now(UTC),
        origin=origin,
        destination=destination,
        departure_date=depart,
        return_date=returned,
        total_price=price,
        currency="BRL",
        passengers=1,
        cabin_class="economy",
        mandatory_costs_included=True if detailed else None,
        protection="protected",
    )
    if detailed:
        fare.segments_outbound = [
            FlightSegment(
                origin=origin,
                destination=destination,
                departure_at=depart + "T10:00",
                arrival_at=arrival or f"{date.fromisoformat(depart) + timedelta(days=1)}T08:00",
            )
        ]
        fare.segments_return = [
            FlightSegment(
                origin=destination,
                destination=origin,
                departure_at=returned + "T12:00",
                arrival_at=final or f"{date.fromisoformat(returned) + timedelta(days=1)}T16:00",
            )
        ]
    return fare


def inner(price=6000, **kwargs):
    return ticket("FCO", "SZX", "2027-10-14", "2027-10-28", price, **kwargs)


def test_pending_complement_dates_include_both_stopovers_and_final_arrival(config):
    fare = inner()
    items = complement_suggestions(fare, [fare], config)
    assert items
    assert [x.origin for x in items] == ["NAT", "REC", "GRU", "GIG", "SSA", "FOR"]
    first = items[0]
    assert first.departure == date(2027, 10, 11)
    assert first.returned == date(2027, 10, 31)
    assert first.remaining_brl == 4500
    assert first.fare is None
    message = format_daily_digest([fare], [], config=config, all_fares=[fare])
    assert "Em análise:" in message
    assert "🇧🇷" not in message and "✈️ Roma" not in message
    from travel_deal_watcher.notifications.flight_links import google_flights_url

    url = google_flights_url(first.origin, first.destination, first.departure, first.returned)
    token = parse_qs(urlsplit(url).query)["tfs"][0]
    payload = urlsafe_b64decode(token + "=" * (-len(token) % 4))
    for value in (b"NAT", b"FCO", b"2027-10-11", b"2027-10-31"):
        assert value in payload


def test_known_validated_complement_preferred_over_cheaper_incomplete(config):
    fare = inner(detailed=True)
    good = ticket("REC", "FCO", "2027-10-11", "2027-10-31", 4000, detailed=True)
    cheap = ticket("NAT", "FCO", "2027-10-11", "2027-10-31", 3000)
    result = complement_suggestions(fare, [fare, good, cheap], config)[0]
    assert result.fare == good and result.assessment.recommended
    message = format_daily_digest([fare], [], config=config, all_fares=[fare, cheap, good])
    assert "🇧🇷 Recife" in message and "Total combinado: R$ 10.000,00" in message
    assert "preço a consultar" not in message


def test_complement_outside_individual_digest_threshold_is_used(config):
    fare = inner(price=1000)
    outer = ticket("GRU", "FCO", "2027-10-11", "2027-10-31", 9000)
    item = complement_suggestions(fare, [fare, outer], config)[0]
    assert item.fare == outer
    message = format_daily_digest([fare], [], config=config, all_fares=[outer, fare])
    assert "R$ 9.000,00" in message and "Total combinado parcial: R$ 10.000,00" in message
    assert "completo recomendado" not in message


def test_remaining_budget_includes_known_mandatory_fees(config):
    fare = inner(price=6000)
    fare.mandatory_extra_brl = Decimal(500)
    outer = ticket("REC", "FCO", "2027-10-11", "2027-10-31", 3900)
    outer.mandatory_extra_brl = Decimal(101)
    result = complement_suggestions(fare, [fare, outer], config)
    assert all(item.fare is None for item in result)
    assert result[0].remaining_brl == 4000
    outer.mandatory_extra_brl = Decimal(100)
    assert complement_suggestions(fare, [fare, outer], config)[0].fare == outer


def test_holiday_and_impossible_total_trip_not_highlighted(config):
    holiday = ticket("FCO", "SZX", "2027-10-03", "2027-10-17", 4000)
    long = ticket("FCO", "SZX", "2027-10-10", "2027-10-31", 4000)
    for fare in (holiday, long):
        assert complement_suggestions(fare, [fare], config) == []
        message = format_daily_digest([fare], [], config=config, all_fares=[fare])
        assert "✈️ Roma" not in message


def test_shorter_inner_duration_explores_all_stopover_lengths(config):
    fare = ticket("FCO", "SZX", "2027-10-14", "2027-10-24", 6000)
    result = complement_suggestions(fare, [fare], config)
    assert {x.departure for x in result} == {date(2027, 10, d) for d in (9, 10, 11)}
    assert {x.returned for x in result} == {date(2027, 10, d) for d in (27, 28, 29)}


def test_impossible_connections_are_not_selected_as_known_complements(config):
    fare = inner(detailed=True)
    # Only 18 hours before the next ticket, below the independent-ticket minimum.
    outer = ticket(
        "REC", "FCO", "2027-10-11", "2027-10-31", 3000, detailed=True, arrival="2027-10-13T16:00"
    )
    assert all(item.fare is None for item in complement_suggestions(fare, [fare, outer], config))


def test_observation_deduplication_and_staleness(config):
    fare = inner()
    duplicate = fare.model_copy(update={"observation_id": "duplicate"})
    stale = fare.model_copy(
        update={"origin": "MAD", "observed_at": datetime.now(UTC) - timedelta(days=3)}
    )
    assert len(fresh_fares([fare, duplicate, stale], config)) == 1
    state = empty_state()
    state["fares"] = {"a": fare.model_dump(mode="json"), "b": duplicate.model_dump(mode="json")}
    queries = promising_followups(config, state)
    assert len(queries) == 6
    assert len({q.key for q in queries}) == len(queries)


def test_reverse_followups_rotate_origins_without_extra_slots_and_respect_cache(config):
    fare = inner()
    state = empty_state()
    state["fares"]["inner"] = fare.model_dump(mode="json")
    queries = promising_followups(config, state)
    assert [q.origin for q in queries][:2] == ["NAT", "REC"]
    assert all(q.destination == "FCO" and q.trip_days == 20 for q in queries)
    assert all(q.price_limit_brl == "4500" for q in queries)
    assert reserve_query(state, queries[0], config.schedule.serpapi_max_queries_per_month)[0]
    assert queries[0] not in promising_followups(config, state)
    origins = []
    for index in range(6):
        state["cursors"]["serpapi"] = 1  # Existing follow-up slot on alternating cycles.
        chosen = plan_serpapi(config, state)
        assert len(chosen) <= 4
        origins.extend(q.origin for q in chosen if q.destination == "FCO" and q.price_limit_brl)
    assert set(origins) == {"REC", "GRU", "GIG", "SSA", "FOR"}


def test_known_outer_still_guides_china_query(config):
    outer = ticket("REC", "FCO", "2027-10-06", "2027-10-25", 2500)
    state = empty_state()
    state["fares"]["outer"] = outer.model_dump(mode="json")
    query = promising_followups(config, state)[0]
    assert query.origin == "FCO" and query.destination == "SZX"
    assert query.price_limit_brl == "8000"


def test_no_matching_one_way_or_wrong_return_accepted(config):
    fare = inner()
    outer = ticket("REC", "FCO", "2027-10-11", "2027-10-31", 3000)
    outer.ticket_kind = "one_way"
    assert all(x.fare is None for x in complement_suggestions(fare, [fare, outer], config))
    outer.ticket_kind = "round_trip"
    outer.return_origin = "CDG"
    assert all(x.fare is None for x in complement_suggestions(fare, [fare, outer], config))


def test_real_hourly_safety_checked_on_both_sides(config):
    config.journey.independent_min_hours = Decimal(48)
    fare = inner(detailed=True)
    outbound_risk = ticket(
        "REC", "FCO", "2027-10-11", "2027-10-31", 3000, detailed=True, arrival="2027-10-12T23:00"
    )
    # Two calendar nights but only 35 hours before the next departure.
    assert all(x.fare is None for x in complement_suggestions(fare, [fare, outbound_risk], config))
    fare.segments_return[-1].arrival_at = datetime.fromisoformat("2027-10-29T23:00")
    inbound_risk = ticket("REC", "FCO", "2027-10-11", "2027-10-31", 3000, detailed=True)
    assert all(x.fare is None for x in complement_suggestions(fare, [fare, inbound_risk], config))


def test_query_cap_does_not_invalidate_cache_or_quota(config):
    from dataclasses import replace

    from travel_deal_watcher.planner import serapi_queries_used

    state = empty_state()
    state["fares"]["inner"] = inner().model_dump(mode="json")
    query = promising_followups(config, state)[0]
    assert query.key == replace(query, price_limit_brl="3000").key
    assert reserve_query(state, query, 200)[0]
    assert not reserve_query(state, replace(query, price_limit_brl="3000"), 200)[0]
    assert serapi_queries_used(state) == 1


def test_configurable_flight_margin_and_extended_independent_buffer(config):
    fare = ticket("FCO", "SZX", "2027-10-15", "2027-10-24", 5000)
    config.journey.planning_flight_days = 2
    config.journey.independent_min_hours = Decimal(72)
    items = complement_suggestions(fare, [fare], config)
    assert items
    assert all((fare.departure_date - item.departure).days >= 5 for item in items)
    assert all((item.returned - fare.return_date).days >= 5 for item in items)
    assert all((item.returned + timedelta(days=2) - item.departure).days <= 21 for item in items)


def test_followup_directions_interleaved(config):
    state = empty_state()
    for fare in [inner(), ticket("REC", "CDG", "2027-10-06", "2027-10-25", 2500)]:
        state["fares"][fare.observation_id] = fare.model_dump(mode="json")
    queries = promising_followups(config, state)
    assert queries[0].destination == "FCO" and queries[1].origin == "CDG"


def test_digest_pipeline_uses_entire_pool_and_does_not_query(config, tmp_path, monkeypatch):
    import asyncio

    from travel_deal_watcher.notifications.telegram import DeliveryResult, TelegramNotifier
    from travel_deal_watcher.pipeline import run
    from travel_deal_watcher.state import StateStore

    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test")
    monkeypatch.setenv("TELEGRAM_CHAT_IDS", "test")
    fare = inner(price=1000)
    outer = ticket("GRU", "FCO", "2027-10-11", "2027-10-31", 9000)
    state = empty_state()
    for item in [fare, outer]:
        state["fares"][item.observation_id] = item.model_dump(mode="json")
    store = StateStore(tmp_path / "state.json")
    store.save(state)
    sent = []

    async def send(self, chat_id, message):
        sent.append(message)
        return DeliveryResult("test", "sent")

    monkeypatch.setattr(TelegramNotifier, "send_to", send)
    counts = asyncio.run(run(config, store, "digest"))
    assert counts["queries"] == 0 and counts["errors"] == 0
    assert "Total combinado parcial: R$ 10.000,00" in "\n".join(sent)
    assert store.load()["query_log"] == []


def test_detail_lookup_uses_remaining_budget_not_individual_threshold(
    config, tmp_path, monkeypatch
):
    import asyncio

    from travel_deal_watcher import pipeline
    from travel_deal_watcher.planner import PlannedQuery
    from travel_deal_watcher.providers.serpapi import SerpApiProvider
    from travel_deal_watcher.state import StateStore

    config.sources["serpapi"].terms_accepted = True
    config.telegram.enabled = False
    monkeypatch.setenv("SERPAPI_API_KEY", "test")
    calls = []

    async def quota(*args):
        return True, "free", 3

    async def calendar(*args):
        return [
            {"price": 8500, "outbound_date": "2027-10-11", "return_date": "2027-10-31"},
            {"price": 3000, "outbound_date": "2027-10-12", "return_date": "2027-11-01"},
        ]

    async def outbound(*args, **kwargs):
        calls.append(kwargs)
        return {}

    monkeypatch.setattr(SerpApiProvider, "free_quota_available", quota)
    monkeypatch.setattr(SerpApiProvider, "search_calendar", calendar)
    monkeypatch.setattr(SerpApiProvider, "search_outbound", outbound)
    for limit, expected in [("8000", False), ("9000", True)]:
        query = PlannedQuery(
            "serpapi",
            "REC",
            "FCO",
            "2027-10-11",
            "2027-10-11",
            trip_days=20,
            query_type="calendar",
            price_limit_brl=limit,
        )
        monkeypatch.setattr(pipeline, "plan_serpapi", lambda *args, selected=query: [selected])
        store = StateStore(tmp_path / f"{limit}.json")
        state = empty_state()
        state["validation"]["serpapi"] = {"passed": True}
        store.save(state)
        calls.clear()
        result = asyncio.run(pipeline.run(config, store, "fares"))
        assert bool(calls) == expected
        assert result["errors"] == 0 and result["queries"] == (3 if expected else 1)
        assert len(store.load()["fares"]) == 1  # Reject the cheaper date outside the request.
