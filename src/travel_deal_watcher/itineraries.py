"""Local, bounded itinerary assembly. No provider calls or fabricated availability."""
from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from decimal import Decimal
from itertools import pairwise
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import Field

from .models import FareObservation, StrictModel, WatcherConfig


class Opportunity(StrictModel):
    key: str
    strategy: str
    tickets: list[FareObservation]
    total_brl: Decimal
    effective_brl: Decimal
    baggage_total_brl: Decimal | None = None
    recommended: bool
    score: Decimal
    components: dict[str, Decimal]
    reasons: list[str]
    issues: list[str]
    warnings: list[str]
    stopovers: list[dict[str, Any]] = Field(default_factory=list)
    transfers: list[dict[str, Any]] = Field(default_factory=list)
    connection_windows: list[dict[str, Any]] = Field(default_factory=list)
    positioning: list[str] = Field(default_factory=list)


def airport_time(value: datetime | None, airport: str, config: WatcherConfig) -> datetime | None:
    """Resolve naive provider timestamps as airport-local, never as UTC."""
    if value is None:
        return None
    zone = config.journey.timezones.get(airport)
    if value.tzinfo is None:
        return value.replace(tzinfo=ZoneInfo(zone)) if zone else None
    return value.astimezone(ZoneInfo(zone)) if zone else value


def _events(tickets: list[FareObservation], config: WatcherConfig):
    events = []
    missing = False
    for index, ticket in enumerate(tickets):
        for direction in (ticket.segments_outbound, ticket.segments_return):
            for segment in direction:
                departure = airport_time(segment.departure_at, segment.origin, config)
                arrival = airport_time(segment.arrival_at, segment.destination, config)
                if departure is None or arrival is None:
                    missing = True
                    continue
                events.append((departure, arrival, segment, index))
    return sorted(events, key=lambda row: row[0].astimezone(UTC)), missing


def _identity(tickets: list[FareObservation]) -> str:
    # Price/source/observation IDs intentionally absent: the same journey can improve.
    payload = []
    for ticket in tickets:
        payload.append({
            "route": [ticket.origin, ticket.destination, ticket.return_origin or ticket.destination,
                      ticket.return_destination or ticket.origin, ticket.ticket_kind],
            "dates": [str(ticket.departure_date), str(ticket.return_date)],
            "passengers": ticket.passengers, "cabin": ticket.cabin_class,
        })
    raw = json.dumps(sorted(payload, key=lambda item: json.dumps(item, sort_keys=True)), sort_keys=True)
    return hashlib.sha256(raw.encode()).hexdigest()[:24]


def evaluate_itinerary(tickets: list[FareObservation], config: WatcherConfig) -> Opportunity:
    if not tickets:
        raise ValueError("An itinerary requires at least one ticket")
    cfg = config.journey
    issues: list[str] = []
    warnings: list[str] = []
    reasons: list[str] = []
    stopovers = []
    transfers = []
    connection_windows = []
    waiting_hours = Decimal(0)
    origins = {origin.code: origin for origin in config.origins}
    destinations = set(cfg.destination_priority) or {
        airport for destination in config.destinations for airport in destination.airports
    }
    if len(tickets) > 1 and not config.connections.separate_tickets_enabled:
        issues.append("separate_tickets_disabled")
    total = sum((t.price_per_person + t.mandatory_extra_brl for t in tickets), Decimal(0))
    if total > cfg.maximum_brl:
        issues.append("budget_exceeded")
    if any(t.currency != "BRL" for t in tickets):
        issues.append("currency_not_brl")
    expected_passengers = config.trip.adults + config.trip.children + config.trip.infants
    if any(t.passengers != expected_passengers or t.cabin_class != config.trip.cabin_class for t in tickets):
        issues.append("passenger_or_cabin_mismatch")
    now = datetime.now(UTC)
    for ticket in tickets:
        observed = ticket.observed_at
        age = (now - observed.astimezone(UTC)).total_seconds() if observed.tzinfo else float("inf")
        if not 0 <= age <= cfg.fare_ttl_hours * 3600:
            issues.append("fare_stale_or_unverified_timestamp")
        if ticket.confidence != "recent_query":
            issues.append("indicative_price")
        if ticket.mandatory_costs_included is not True:
            issues.append("mandatory_costs_unverified")
        if not ticket.segments_outbound or (ticket.ticket_kind != "one_way" and not ticket.segments_return):
            issues.append("ticket_details_missing")
        if ticket.segments_outbound:
            if (ticket.segments_outbound[0].origin != ticket.origin
                    or ticket.segments_outbound[-1].destination != ticket.destination):
                issues.append("ticket_outbound_route_mismatch")
            local_departure = airport_time(ticket.segments_outbound[0].departure_at, ticket.origin, config)
            if local_departure and local_departure.date() != ticket.departure_date:
                issues.append("ticket_departure_date_mismatch")
        if ticket.segments_return:
            if (ticket.segments_return[0].origin != (ticket.return_origin or ticket.destination)
                    or ticket.segments_return[-1].destination != (ticket.return_destination or ticket.origin)):
                issues.append("ticket_return_route_mismatch")
            returned = airport_time(ticket.segments_return[0].departure_at,
                                    ticket.segments_return[0].origin, config)
            if returned and returned.date() != ticket.return_date:
                issues.append("ticket_return_date_mismatch")
        for direction in (ticket.segments_outbound, ticket.segments_return):
            for first, following in pairwise(direction):
                arrival = airport_time(first.arrival_at, first.destination, config)
                departure = airport_time(following.departure_at, following.origin, config)
                if first.destination != following.origin:
                    issues.append("ticket_airport_change_unverified")
                if arrival and departure and departure.astimezone(UTC) <= arrival.astimezone(UTC):
                    issues.append("ticket_segment_order_invalid")
    events, missing = _events(tickets, config)
    if missing or not events:
        issues.append("airport_local_times_missing")
    stops = 0
    protected = 0
    flight_hours = Decimal(0)
    access_cost = Decimal(0)
    visited = set()
    positioning = []
    if events:
        start, finish = events[0], events[-1]
        if start[2].origin not in origins or finish[2].destination not in origins:
            issues.append("international_trip_not_closed")
        if not cfg.departure_start <= start[0].date() <= cfg.departure_end:
            issues.append("departure_outside_window")
        days = (finish[1].date() - start[0].date()).days
        if not config.trip.duration_min_days <= days <= config.trip.duration_max_days:
            issues.append("trip_duration_out_of_range")
        if finish[1].date() > cfg.return_by:
            issues.append("return_outside_window")
        for code in dict.fromkeys([start[2].origin, finish[2].destination]):
            if code != cfg.home_airport and code in origins:
                mode = {"bus": "ônibus", "miles": "milhas", "external": "externo"}[origins[code].positioning_mode]
                positioning.append(
                    f"{cfg.home_airport} ↔ {code}: {mode}; custo externo ao orçamento, "
                    f"planejar chegada com {cfg.positioning_buffer_hours}h de antecedência. "
                    "Disponibilidade e taxas não confirmadas; reservar margem também no retorno."
                )
        for departure, arrival, segment, _ in events:
            hours = Decimal(str((arrival.astimezone(UTC) - departure.astimezone(UTC)).total_seconds() / 3600))
            if hours <= 0:
                issues.append("flight_chronology_invalid")
            flight_hours += max(Decimal(0), hours)
            if hours > cfg.preferred_segment_hours:
                warnings.append(f"long_flight:{segment.origin}-{segment.destination}:{hours:.1f}h")
        for first, following in pairwise(events):
            _, arrival, previous, first_ticket = first
            departure, _, current, next_ticket = following
            hours = Decimal(str((departure.astimezone(UTC) - arrival.astimezone(UTC)).total_seconds() / 3600))
            if hours < 0:
                issues.append("overlapping_flights")
                continue
            airport = previous.destination
            same_airport = airport == current.origin
            in_destination = airport in destinations and current.origin in destinations
            # A China visit is the interval between arrival and onward departure,
            # rather than the Brazil departure date. Airport connections are not tourism.
            if in_destination and hours >= cfg.independent_min_hours:
                visited.update([airport, current.origin])
                if hours >= cfg.independent_min_hours or first_ticket != next_ticket or same_airport:
                    local_end = departure.astimezone(arrival.tzinfo).date()
                    for holiday in cfg.holidays:
                        if (airport in holiday.airports or current.origin in holiday.airports) and (
                            arrival.date() <= holiday.end and local_end >= holiday.start
                        ):
                            issues.append(f"holiday_overlap:{holiday.name}")
                    if arrival.date() >= cfg.preferred_arrival_from:
                        reasons.append("arrival_after_preferred_date")
                    else:
                        warnings.append("arrival_before_preferred_date")
                if not same_airport:
                    # Only use explicit configured route estimates; endpoint-to-Shenzhen
                    # estimates cannot be silently reused for an arbitrary open-jaw.
                    route = f"{airport}-{current.origin}"
                    access = cfg.access.get(route)
                    if access is None or access.hours is None or access.cost_brl is None:
                        issues.append(f"internal_transfer_unverified:{route}")
                    else:
                        access_cost += access.cost_brl
                        transfers.append({"route": route, **access.model_dump(mode="json")})
                        if hours < access.hours + cfg.independent_min_hours:
                            issues.append("internal_transfer_buffer_insufficient")
                continue
            stops += 1
            same_ticket = first_ticket == next_ticket
            protection = tickets[first_ticket].protection if same_ticket else "independent"
            if not same_airport:
                issues.append("airport_change_unverified")
            minimum = max(config.connections.minimum_layover_hours,
                          Decimal(current.minimum_connection_minutes or 0) / 60)
            if protection != "protected":
                minimum = max(minimum, cfg.independent_min_hours)
                if protection == "unknown":
                    warnings.append("connection_protection_unknown")
                warnings.append("self_transfer:imigração, retirada de bagagem e novo check-in")
            else:
                protected += 1
            connection_windows.append({"airport": airport, "hours": str(hours),
                                       "protection": protection, "airport_change": not same_airport})
            waiting_hours += min(hours, Decimal(24))
            if hours < minimum:
                issues.append("unsafe_connection")
            nights = (departure.astimezone(arrival.tzinfo).date() - arrival.date()).days
            if cfg.stopover_min_nights <= nights <= cfg.stopover_max_nights:
                stopovers.append({"airport": airport, "nights": nights,
                                  "hours": str(hours), "city_visit_confirmed": (
                                      airport in tickets[first_ticket].viable_stopover_airports
                                      and airport in tickets[next_ticket].viable_stopover_airports)})
                warnings.append(f"stopover_entry_and_city_access_unverified:{airport}")
            elif hours >= cfg.independent_min_hours:
                warnings.append(f"long_connection_not_preferred_stopover:{airport}:{hours}h")
        if not visited:
            issues.append("china_visit_missing")
        # Access to Shenzhen from the Chinese gateways is an external estimate.
        gateways = visited - {"SZX"}
        for airport in sorted(gateways):
            access = cfg.access.get(airport)
            if access:
                transfers.append({"route": f"{airport} ↔ região de interesse",
                                  **access.model_dump(mode="json")})
                if access.cost_brl is not None:
                    access_cost += access.cost_brl
                else:
                    warnings.append(f"regional_access_cost_unknown:{airport}")
                    if airport in cfg.conditional_airports:
                        issues.append(f"conditional_destination_access_unverified:{airport}")
            elif airport != "SZX":
                warnings.append(f"regional_access_unknown:{airport}")
                if airport in cfg.conditional_airports:
                    issues.append(f"conditional_destination_access_unverified:{airport}")
    effective = total + access_cost
    if any(t.checked_baggage_brl is None for t in tickets):
        baggage = None
        warnings.append("checked_baggage_cost_unknown")
    else:
        baggage = total + sum((t.checked_baggage_brl for t in tickets), Decimal(0))
    priority = max((cfg.destination_priority.get(code, 0) for code in visited), default=0)
    tier = "excellent" if total <= cfg.excellent_brl else "good" if total <= cfg.good_brl else "desired" if total <= cfg.desired_brl else "maximum"
    reasons.append(f"budget_tier:{tier}")
    # All components are normalized 0..1; weights express explicit trade-offs.
    metrics = {
        "arrival": Decimal(int("arrival_after_preferred_date" in reasons)),
        "price": max(Decimal(0), 1 - effective / cfg.maximum_brl),
        "destination": Decimal(priority) / max(1, max(cfg.destination_priority.values(), default=1)),
        "origin": Decimal(1) if events and origins.get(events[0][2].origin) and origins[events[0][2].origin].role != "repositioning" else Decimal(0),
        "stopover": max((Decimal(cfg.stopover_priority.get(s["airport"], 0)) / max(1, max(cfg.stopover_priority.values(), default=1)) for s in stopovers if s["city_visit_confirmed"]), default=Decimal(0)),
        "duration": max(Decimal(0), 1 - (flight_hours + waiting_hours) / 100),
        "connections": Decimal(1) / (1 + stops),
        "protection": Decimal(protected) / stops if stops else Decimal(1),
        "access": Decimal(1) / (1 + len(transfers)),
        "quality": Decimal(1) / (1 + len(set(warnings)) + len(set(issues))),
    }
    components = {key: (value * cfg.weights.get(key, 0)).quantize(Decimal("0.01"))
                  for key, value in metrics.items()}
    strategy = "A" if len(tickets) == 1 else "B"
    if any(t.ticket_kind != "round_trip" or t.return_origin or t.return_destination for t in tickets):
        strategy = "C"
    if any(s["airport"] in cfg.asian_stopover_airports for s in stopovers):
        strategy += "+D"
    if positioning and any(origins.get(code) and origins[code].role == "repositioning" for code in (events[0][2].origin, events[-1][2].destination)):
        strategy += "+E"
    return Opportunity(
        key=_identity(tickets), strategy=strategy, tickets=tickets, total_brl=total,
        effective_brl=effective, baggage_total_brl=baggage, recommended=not issues,
        score=sum(components.values(), Decimal(0)), components=components,
        reasons=list(dict.fromkeys(reasons)), issues=list(dict.fromkeys(issues)),
        warnings=list(dict.fromkeys(warnings)), stopovers=stopovers,
        transfers=transfers, connection_windows=connection_windows, positioning=positioning,
    )


def assemble_itineraries(fares: list[FareObservation], config: WatcherConfig) -> list[Opportunity]:
    """Combine nested round trips and bounded sets of independent/open-jaw tickets."""
    cfg = config.journey
    origins = {o.code for o in config.origins}
    destinations = set(cfg.destination_priority)
    fresh = []
    now = datetime.now(UTC)
    for fare in fares:
        age = (now - fare.observed_at.astimezone(UTC)).total_seconds() if fare.observed_at.tzinfo else float("inf")
        if (0 <= age <= cfg.fare_ttl_hours * 3600 and fare.currency == "BRL"
                and fare.price_per_person <= cfg.maximum_brl):
            fresh.append(fare)
    # Prefer detailed evidence, then cheap/new observations; retain one per ticket shape.
    unique = {}
    for fare in sorted(fresh, key=lambda f: (f.confidence != "recent_query", not f.segments_outbound,
                                           f.price_per_person, -f.observed_at.timestamp())):
        variant = (_identity([fare]),
                   tuple((s.origin, s.destination, str(s.departure_at), str(s.arrival_at), s.flight_number)
                         for s in fare.segments_outbound + fare.segments_return),
                   fare.protection, fare.mandatory_costs_included)
        unique.setdefault(variant, fare)
    pool = list(unique.values())[:cfg.candidate_limit]
    results: dict[str, Opportunity] = {}

    def record(tickets):
        if sum((t.price_per_person + t.mandatory_extra_brl for t in tickets), Decimal(0)) > cfg.maximum_brl:
            return
        item = evaluate_itinerary(tickets, config)
        if (item.key not in results
                or (item.recommended, item.score) > (results[item.key].recommended, results[item.key].score)) :
            results[item.key] = item

    for fare in pool:
        if fare.origin in origins and fare.destination in destinations and fare.ticket_kind != "one_way":
            record([fare])
    attempts = 0
    outer = [f for f in pool if f.origin in origins and f.destination in config.intermediate_airports]
    inner = [f for f in pool if f.origin in config.intermediate_airports and f.destination in destinations]
    for first in outer if config.connections.separate_tickets_enabled else []:
        for second in inner:
            if (first.destination != second.origin or first.departure_date > second.departure_date
                    or second.return_date > first.return_date):
                continue
            attempts += 1
            record([first, second])
            if attempts >= cfg.max_combinations:
                break
        if attempts >= cfg.max_combinations:
            break
    # C: bounded chronological paths of directional tickets, pruning route,
    # dates and budget before expanding. This reaches four-leg journeys without
    # exhausting the budget on all possible two-ticket subsets first.
    directional = sorted([f for f in pool if f.ticket_kind == "one_way" and config.connections.separate_tickets_enabled],
                         key=lambda f: f.departure_date)

    def extend(path, spent):
        nonlocal attempts
        last = path[-1]
        if last.destination in origins:
            if any(f.destination in destinations for f in path):
                record(path)
            return
        if len(path) >= 4:
            return
        for following in directional:
            if attempts >= cfg.max_combinations:
                return
            if following in path or following.departure_date <= last.departure_date:
                continue
            same_place = last.destination == following.origin
            internal = last.destination in destinations and following.origin in destinations
            if not (same_place or internal):
                continue
            cost = spent + following.price_per_person + following.mandatory_extra_brl
            if cost > cfg.maximum_brl:
                continue
            attempts += 1
            extend([*path, following], cost)

    for fare in directional:
        if fare.origin in origins and attempts < cfg.max_combinations:
            extend([fare], fare.price_per_person + fare.mandatory_extra_brl)
    return sorted(results.values(), key=lambda o: (not o.recommended, -o.score, o.effective_brl))


def availability_rank(opportunity: Opportunity) -> int:
    return sum(int(t.confidence == "recent_query") + int(t.mandatory_costs_included is True)
               + int(bool(t.segments_outbound and (t.segments_return or t.ticket_kind == "one_way")))
               for t in opportunity.tickets)


def should_alert(opportunity: Opportunity, previous: dict | None, config: WatcherConfig) -> bool:
    if not opportunity.recommended and not config.journey.notify_partial:
        return False
    allowed_partial = {"indicative_price", "mandatory_costs_unverified", "ticket_details_missing",
                       "airport_local_times_missing", "china_visit_missing"}
    if not opportunity.recommended and any(
        issue not in allowed_partial and not issue.startswith(("conditional_destination_access_unverified:",
                                                               "internal_transfer_unverified:"))
        for issue in opportunity.issues
    ):
        return False
    if not previous:
        return True
    old = Decimal(previous["total_brl"])
    drop = old - opportunity.total_brl
    price_improved = (drop >= config.alerts.re_alert_drop_brl_per_person
                      and drop * 100 / old >= config.alerts.re_alert_drop_percent)
    return (price_improved
            or opportunity.score - Decimal(previous["score"]) >= config.journey.re_alert_score_gain
            or availability_rank(opportunity) > previous.get("availability_rank", availability_rank(opportunity))
            or (opportunity.recommended and not previous.get("recommended")))
