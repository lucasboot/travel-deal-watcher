"""Bounded local matching and date suggestions for nested round-trip tickets."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_CEILING, Decimal

from pydantic import ValidationError

from .itineraries import Opportunity, airport_time, evaluate_itinerary
from .models import FareObservation, WatcherConfig


@dataclass(frozen=True)
class ComplementSuggestion:
    component: FareObservation
    origin: str
    destination: str
    departure: date
    returned: date
    remaining_brl: Decimal
    fare: FareObservation | None = None
    assessment: Opportunity | None = None


# These issues express missing evidence, not an identified unsafe/invalid journey.
INCOMPLETE = {
    "indicative_price",
    "mandatory_costs_unverified",
    "ticket_details_missing",
    "airport_local_times_missing",
    "international_trip_not_closed",
    "china_visit_missing",
}


def cost(fare: FareObservation) -> Decimal:
    return fare.price_per_person + fare.mandatory_extra_brl


def fresh_fares(rows, config: WatcherConfig, now: datetime | None = None) -> list[FareObservation]:
    now = now or datetime.now(UTC)
    result = {}
    for row in rows:
        try:
            fare = (
                row
                if isinstance(row, FareObservation)
                else FareObservation.model_validate(
                    {
                        key: value
                        for key, value in row.items()
                        if key in FareObservation.model_fields
                    }
                )
            )
            age = (now - fare.observed_at).total_seconds() if fare.observed_at.tzinfo else -1
            if not 0 <= age <= config.journey.fare_ttl_hours * 3600:
                continue
            if (
                fare.currency != "BRL"
                or fare.passengers
                != config.trip.adults + config.trip.children + config.trip.infants
                or fare.cabin_class != config.trip.cabin_class
            ):
                continue
            key = (
                fare.origin,
                fare.destination,
                fare.return_origin or fare.destination,
                fare.return_destination or fare.origin,
                fare.departure_date,
                fare.return_date,
                fare.ticket_kind,
                fare.passengers,
                fare.cabin_class,
            )
            rank = (
                fare.confidence == "recent_query",
                bool(fare.segments_outbound),
                -cost(fare),
                fare.observed_at,
            )
            if key not in result or rank > result[key][0]:
                result[key] = (rank, fare)
        except (ValidationError, ValueError, TypeError):
            continue
    return [value[1] for value in result.values()][: config.journey.candidate_limit]


def is_inner(fare: FareObservation, config: WatcherConfig) -> bool:
    return (
        fare.ticket_kind == "round_trip"
        and fare.return_date > fare.departure_date
        and fare.origin in config.intermediate_airports
        and fare.destination in config.journey.destination_priority
        and (fare.return_destination or fare.origin) == fare.origin
        and (fare.return_origin or fare.destination) in config.journey.destination_priority
    )


def _arrival(fare: FareObservation, returning: bool, config: WatcherConfig) -> date:
    segments = fare.segments_return if returning else fare.segments_outbound
    if segments:
        value = airport_time(segments[-1].arrival_at, segments[-1].destination, config)
        if value is not None:
            return value.date()
    start = fare.return_date if returning else fare.departure_date
    return start + timedelta(days=config.journey.planning_flight_days)


def _holiday_clear(inner: FareObservation, config: WatcherConfig) -> bool:
    arrival = _arrival(inner, False, config)
    airports = {inner.destination, inner.return_origin or inner.destination}
    return not any(
        airports.intersection(holiday.airports)
        and arrival <= holiday.end
        and inner.return_date >= holiday.start
        for holiday in config.journey.holidays
    )


def _outer_dates_valid(departure: date, returned: date, final: date, config: WatcherConfig) -> bool:
    cfg = config.journey
    return (
        cfg.departure_start <= departure <= cfg.departure_end
        and returned >= departure
        and final <= cfg.return_by
        and config.trip.duration_min_days
        <= (final - departure).days
        <= config.trip.duration_max_days
    )


def _fits(outer: FareObservation, inner: FareObservation, config: WatcherConfig) -> bool:
    cfg = config.journey
    outward_nights = (inner.departure_date - _arrival(outer, False, config)).days
    inward_nights = (outer.return_date - _arrival(inner, True, config)).days
    return (
        outer.destination == inner.origin
        and (outer.return_origin or outer.destination) == inner.origin
        and (outer.return_destination or outer.origin) in {o.code for o in config.origins}
        and cfg.stopover_min_nights <= outward_nights <= cfg.stopover_max_nights
        and cfg.stopover_min_nights <= inward_nights <= cfg.stopover_max_nights
        and _outer_dates_valid(
            outer.departure_date, outer.return_date, _arrival(outer, True, config), config
        )
    )


def complement_suggestions(
    inner: FareObservation, fares: list[FareObservation], config: WatcherConfig
) -> list[ComplementSuggestion]:
    """Known matches first, then bounded planning dates; estimates never validate safety."""
    cfg = config.journey
    remaining = cfg.maximum_brl - cost(inner)
    if not is_inner(inner, config) or remaining <= 0 or not _holiday_clear(inner, config):
        return []
    intrinsic = evaluate_itinerary([inner], config)
    allowed = INCOMPLETE | {
        "departure_outside_window",
        "trip_duration_out_of_range",
        "return_outside_window",
    }
    if set(intrinsic.issues) - allowed:
        return []
    origins = sorted(config.origins, key=lambda item: item.role != "primary")
    order = {origin.code: index for index, origin in enumerate(origins)}
    found = []
    for outer in fares:
        if (
            outer.ticket_kind != "round_trip"
            or outer.origin not in order
            or outer.passengers != inner.passengers
            or outer.cabin_class != inner.cabin_class
            or outer.currency != "BRL"
            or cost(outer) > remaining
            or not _fits(outer, inner, config)
        ):
            continue
        assessment = evaluate_itinerary([outer, inner], config)
        if set(assessment.issues) - INCOMPLETE:
            continue
        found.append(
            ComplementSuggestion(
                inner,
                outer.origin,
                outer.destination,
                outer.departure_date,
                outer.return_date,
                remaining,
                outer,
                assessment,
            )
        )
    found.sort(
        key=lambda item: (
            not item.assessment.recommended,
            -item.assessment.score,
            cost(item.fare),
            order[item.origin],
        )
    )
    suggested = []
    minimum = max(
        cfg.stopover_min_nights,
        int((cfg.independent_min_hours / 24).to_integral_value(rounding=ROUND_CEILING)),
    )
    for outbound in range(minimum, cfg.stopover_max_nights + 1):
        for inbound in range(minimum, cfg.stopover_max_nights + 1):
            departure = inner.departure_date - timedelta(days=outbound + cfg.planning_flight_days)
            returned = _arrival(inner, True, config) + timedelta(days=inbound)
            final = returned + timedelta(days=cfg.planning_flight_days)
            if not _outer_dates_valid(departure, returned, final, config):
                continue
            for origin in origins:
                suggested.append(
                    ComplementSuggestion(
                        inner, origin.code, inner.origin, departure, returned, remaining
                    )
                )
    return found + suggested


def priced_comparisons(
    inner: FareObservation, fares: list[FareObservation], config: WatcherConfig
) -> list[ComplementSuggestion]:
    """Price research, including rejected options; never a recommendation list."""
    if not is_inner(inner, config) or not _holiday_clear(inner, config):
        return []
    origins = {origin.code for origin in config.origins}
    result = {}
    for outer in fares:
        if (
            outer.ticket_kind != "round_trip"
            or outer.origin not in origins
            or outer.passengers != inner.passengers
            or outer.cabin_class != inner.cabin_class
            or outer.currency != "BRL"
            or not _fits(outer, inner, config)
        ):
            continue
        assessment = evaluate_itinerary([outer, inner], config)
        item = ComplementSuggestion(
            inner,
            outer.origin,
            outer.destination,
            outer.departure_date,
            outer.return_date,
            config.journey.maximum_brl - cost(inner),
            outer,
            assessment,
        )
        rank = (bool(set(assessment.issues) - INCOMPLETE), assessment.total_brl)
        if outer.origin not in result or rank < result[outer.origin][0]:
            result[outer.origin] = (rank, item)
    return [item for _, item in sorted(result.values(), key=lambda value: value[0])]
