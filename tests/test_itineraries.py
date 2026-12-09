from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from pydantic import ValidationError

from travel_deal_watcher.itineraries import (
    airport_time,
    assemble_itineraries,
    evaluate_itinerary,
    should_alert,
)
from travel_deal_watcher.models import AccessEstimate, FareObservation, FlightSegment
from travel_deal_watcher.notifications.formatter import format_opportunity
from travel_deal_watcher.planner import plan_serpapi, search_pairs
from travel_deal_watcher.state import empty_state


def segment(origin, destination, departure, arrival):
    return FlightSegment(origin=origin, destination=destination,
                         departure_at=departure, arrival_at=arrival, airline="Test Air")


def ticket(origin="REC", destination="SZX", departure="2027-10-10", returned="2027-10-26",
           price=8000, *, arrival=None, return_arrival=None, return_origin=None):
    # Local timestamps deliberately carry no offset, as in SerpApi payloads.
    outbound_arrival = arrival or f"{date.fromisoformat(departure) + timedelta(days=1)}T08:00"
    inbound_origin = return_origin or destination
    inbound_arrival = return_arrival or f"{date.fromisoformat(returned) + timedelta(days=1)}T16:00"
    return FareObservation(
        observation_id=f"test:{origin}:{destination}:{departure}:{returned}",
        source="fixture", confidence="recent_query", observed_at=datetime.now(UTC),
        origin=origin, destination=destination, departure_date=departure, return_date=returned,
        total_price=price, currency="BRL", passengers=1, cabin_class="economy",
        protection="protected", mandatory_costs_included=True, return_origin=return_origin,
        segments_outbound=[segment(origin, destination, f"{departure}T10:00", outbound_arrival)],
        segments_return=[segment(inbound_origin, origin, f"{returned}T12:00", inbound_arrival)],
    )


def nested(price_outer=2500, price_inner=7500):
    outer = ticket("REC", "FCO", "2027-10-06", "2027-10-25", price_outer,
                   arrival="2027-10-07T06:00", return_arrival="2027-10-25T23:00")
    inner = ticket("FCO", "SZX", "2027-10-09", "2027-10-22", price_inner,
                   arrival="2027-10-10T07:00", return_arrival="2027-10-23T08:00")
    return [outer, inner]


@pytest.mark.parametrize("prices,valid", [((2500, 7500), True), ((4000, 6500), True),
                                          ((4000, 6501), False)])
def test_total_budget_overrides_component_references(config, prices, valid):
    result = evaluate_itinerary(nested(*prices), config)
    assert result.recommended is valid
    assert result.total_brl == sum(prices)
    assert ("budget_exceeded" in result.issues) is (not valid)


def test_stopovers_both_directions_and_golden_week_departure_allowed(config):
    result = evaluate_itinerary(nested(), config)
    assert result.recommended
    assert [s["nights"] for s in result.stopovers] == [2, 2]
    assert not any(s["city_visit_confirmed"] for s in result.stopovers)
    assert result.components["stopover"] == 0  # A long connection isn't proof of a city visit.
    assert "arrival_after_preferred_date" in result.reasons


def test_mainland_holiday_uses_arrival_local_date(config):
    fare = ticket(departure="2027-10-05", returned="2027-10-22",
                  arrival="2027-10-06T08:00")
    result = evaluate_itinerary([fare], config)
    assert not result.recommended
    assert "holiday_overlap:Golden Week 2027" in result.issues
    fare.segments_outbound[0].arrival_at = datetime.fromisoformat("2027-10-07T17:00:00+00:00")
    # UTC October 7 is already October 8 in Shenzhen.
    result = evaluate_itinerary([fare], config)
    assert "holiday_overlap:Golden Week 2027" not in result.issues


def test_holiday_overlap_entire_stay_and_inclusive_end(config):
    fare = ticket(departure="2027-10-01", returned="2027-10-18",
                  arrival="2027-10-07T23:59")
    assert "holiday_overlap:Golden Week 2027" in evaluate_itinerary([fare], config).issues


@pytest.mark.parametrize("side", ["outbound", "return"])
def test_independent_short_connection_rejected_both_directions(config, side):
    outer, inner = nested()
    if side == "outbound":
        inner.segments_outbound[0].departure_at = datetime.fromisoformat("2027-10-07T10:00")
        inner.departure_date = date(2027, 10, 7)
    else:
        outer.segments_return[0].departure_at = datetime.fromisoformat("2027-10-23T12:00")
        outer.return_date = date(2027, 10, 23)
    result = evaluate_itinerary([outer, inner], config)
    assert "unsafe_connection" in result.issues
    assert not result.recommended


def test_same_airline_does_not_imply_protection(config):
    outer, inner = nested()
    inner.segments_outbound[0].departure_at = datetime.fromisoformat("2027-10-07T10:00")
    inner.departure_date = date(2027, 10, 7)
    assert "unsafe_connection" in evaluate_itinerary([outer, inner], config).issues


def test_protected_three_hour_connection_and_unknown_protection(config):
    fare = ticket()
    fare.segments_outbound = [
        segment("REC", "FCO", "2027-10-10T10:00", "2027-10-11T05:00"),
        segment("FCO", "SZX", "2027-10-11T08:00", "2027-10-12T06:00"),
    ]
    assert evaluate_itinerary([fare], config).recommended
    fare.protection = "unknown"
    result = evaluate_itinerary([fare], config)
    assert "unsafe_connection" in result.issues
    assert "connection_protection_unknown" in result.warnings
    fare.protection = "protected"
    fare.segments_outbound[1].minimum_connection_minutes = 240
    assert "unsafe_connection" in evaluate_itinerary([fare], config).issues


def test_china_airport_transit_during_holiday_is_not_tourism(config):
    fare = ticket(departure="2027-10-06", returned="2027-10-23")
    fare.segments_outbound = [
        segment("REC", "CAN", "2027-10-06T10:00", "2027-10-07T08:00"),
        segment("CAN", "FCO", "2027-10-07T12:00", "2027-10-08T03:00"),
        segment("FCO", "SZX", "2027-10-10T10:00", "2027-10-11T07:00"),
    ]
    result = evaluate_itinerary([fare], config)
    assert not any(i.startswith("holiday_overlap") for i in result.issues)


def test_open_jaw_requires_explicit_internal_transfer(config):
    fare = ticket(return_origin="HKG")
    result = evaluate_itinerary([fare], config)
    assert not result.recommended
    assert "internal_transfer_unverified:SZX-HKG" in result.issues
    config.journey.access["SZX-HKG"] = AccessEstimate(
        modes=["rail"], cost_brl=200, hours=3, border_crossing=True)
    result = evaluate_itinerary([fare], config)
    assert result.recommended
    assert result.total_brl == 8000
    assert result.effective_brl == 8200
    assert any(t["border_crossing"] for t in result.transfers)
    assert result.strategy == "C"


def test_positioning_miles_are_external_and_not_assumed_available(config):
    result = evaluate_itinerary([ticket(origin="GRU")], config)
    assert result.recommended
    assert result.total_brl == 8000
    assert "milhas" in result.positioning[0]
    assert "taxas não confirmadas" in result.positioning[0]
    assert "+E" in result.strategy


def test_conditional_gateway_waits_for_regional_estimate(config):
    result = evaluate_itinerary([ticket(destination="PEK")], config)
    assert not result.recommended
    assert "conditional_destination_access_unverified:PEK" in result.issues
    config.journey.access["PEK"].cost_brl = 1200
    config.journey.access["PEK"].hours = 10
    result = evaluate_itinerary([ticket(destination="PEK")], config)
    assert result.recommended
    assert result.effective_brl == 9200


@pytest.mark.parametrize("change,issue", [
    ({"mandatory_costs_included": None}, "mandatory_costs_unverified"),
    ({"confidence": "cached_indicative"}, "indicative_price"),
    ({"segments_return": []}, "ticket_details_missing"),
    ({"observed_at": datetime.now(UTC) - timedelta(hours=49)}, "fare_stale_or_unverified_timestamp"),
    ({"currency": "USD"}, "currency_not_brl"),
])
def test_incomplete_or_expired_fares_never_recommended(config, change, issue):
    fare = ticket().model_copy(update=change)
    result = evaluate_itinerary([fare], config)
    assert not result.recommended
    assert issue in result.issues


def test_budget_extras_baggage_and_unknown_baggage(config):
    fare = ticket(price=10300)
    fare.mandatory_extra_brl = Decimal(201)
    assert "budget_exceeded" in evaluate_itinerary([fare], config).issues
    fare.mandatory_extra_brl = Decimal(0)
    assert evaluate_itinerary([fare], config).baggage_total_brl is None
    fare.checked_baggage_brl = Decimal(500)
    assert evaluate_itinerary([fare], config).baggage_total_brl == 10800


def test_local_assembly_deduplicates_sources_and_realerts_improvements(config):
    fares = nested()
    duplicate = fares[0].model_copy(update={"observation_id": "other-source", "source": "other"})
    results = assemble_itineraries([*fares, duplicate], config)
    assert len(results) == 1
    result = results[0]
    assert result.recommended
    previous = {"total_brl": str(result.total_brl), "score": str(result.score), "recommended": True}
    assert should_alert(result, None, config)
    assert not should_alert(result, previous, config)
    result.total_brl -= 600
    assert should_alert(result, previous, config)
    result.total_brl += 600
    result.score += 10
    assert should_alert(result, previous, config)


def test_two_one_way_open_jaw_and_four_directional_tickets(config):
    outer, inner = nested()
    directional = []
    for fare in (outer, inner):
        for direction in (fare.segments_outbound, fare.segments_return):
            first, last = direction[0], direction[-1]
            item = fare.model_copy(update={
                "origin": first.origin, "destination": last.destination,
                "departure_date": first.departure_at.date(), "return_date": first.departure_at.date(),
                "segments_outbound": direction, "segments_return": [],
                "ticket_kind": "one_way", "total_price": fare.total_price / 2,
            })
            directional.append(item)
    results = assemble_itineraries(directional, config)
    complete = [item for item in results if item.recommended]
    assert len(complete) == 1
    assert len(complete[0].tickets) == 4
    assert complete[0].strategy == "C"
    assert complete[0].total_brl == 10000


def test_configuration_drives_routes_dates_and_legacy_mode(config):
    pairs = search_pairs(config)
    assert ("GRU", "SZX") in pairs
    assert ("FCO", "SZX") in pairs
    assert ("HAN", "SZX") in pairs
    planned = plan_serpapi(config, empty_state(), date(2026, 12, 8))
    assert len(planned) == 2
    assert planned[0].departure_month.startswith("2027-10")
    assert planned[1].ticket_kind == "one_way"
    config.journey.enabled = False
    assert all(o not in {"GRU", "GIG"} for o, _ in search_pairs(config))


def test_unknown_timezone_and_negative_weights(config):
    assert airport_time(datetime(2027, 10, 10), "XXX", config) is None
    data = config.model_dump()
    data["journey"]["weights"]["price"] = -1
    with pytest.raises(ValidationError):
        type(config).model_validate(data)


def test_notification_explains_full_and_partial(config):
    result = evaluate_itinerary(nested(), config)
    message = format_opportunity(result)
    for text in ("completo recomendado", "Bilhete 1", "Bilhete 2", "2 noites", "Pontuação",
                 "Fonte:", "Bagagem", "Posicionamento", "independentes"):
        assert text in message
    result.recommended = False
    result.issues = ["mandatory_costs_unverified"]
    assert "parcial" in format_opportunity(result)
    config.journey.notify_partial = True
    assert should_alert(result, None, config)
    result.issues = ["unsafe_connection"]
    assert not should_alert(result, None, config)


def test_promising_outer_ticket_guides_next_search(config):
    from travel_deal_watcher.planner import promising_followups
    state = empty_state()
    state["fares"]["outer"] = nested()[0].model_dump(mode="json")
    queries = promising_followups(config, state)
    assert queries[0].origin == "FCO"
    assert queries[0].destination == "SZX"
    assert queries[0].departure_month == "2027-10-09"
    assert queries[0].trip_days < config.trip.duration_min_days


def test_safer_option_can_outrank_cheaper_same_dates(config):
    good = ticket(price=8100)
    risky = ticket(price=8000)
    risky.protection = "unknown"
    risky.segments_outbound = [
        segment("REC", "FCO", "2027-10-10T10:00", "2027-10-11T05:00"),
        segment("FCO", "SZX", "2027-10-11T08:00", "2027-10-12T06:00"),
    ]
    results = assemble_itineraries([risky, good], config)
    assert len(results) == 1
    assert results[0].recommended
    assert results[0].total_brl == 8100


def test_invalid_chronology_and_dates_rejected(config):
    fare = ticket()
    fare.segments_return[0].departure_at = datetime.fromisoformat("2027-10-10T11:00")
    result = evaluate_itinerary([fare], config)
    assert not result.recommended
    assert "ticket_return_date_mismatch" in result.issues
    fare = ticket(departure="2027-09-30", returned="2027-10-17")
    assert "departure_outside_window" in evaluate_itinerary([fare], config).issues


def test_baggage_is_per_person_and_regional_cost_does_not_change_cap(config):
    fare = ticket(price=10000, destination="PEK")
    fare.passengers = 2
    fare.total_price = Decimal(20000)
    fare.checked_baggage_brl = Decimal(400)
    config.trip.adults = 2
    config.journey.access["PEK"].cost_brl = Decimal(1500)
    config.journey.access["PEK"].hours = Decimal(8)
    result = evaluate_itinerary([fare], config)
    assert result.recommended
    assert result.total_brl == 10000
    assert result.effective_brl == 11500
    assert result.baggage_total_brl == 10400


def test_independent_tickets_switch_is_respected(config):
    config.connections.separate_tickets_enabled = False
    assert assemble_itineraries(nested(), config) == []
    assert "separate_tickets_disabled" in evaluate_itinerary(nested(), config).issues
