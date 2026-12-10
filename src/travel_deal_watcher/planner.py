from __future__ import annotations

import calendar
import hashlib
import json
import logging
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

from .complements import complement_suggestions, cost, fresh_fares, is_inner
from .locations import airport_pairs
from .models import WatcherConfig

LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class PlannedQuery:
    provider: str
    origin: str
    destination: str
    departure_month: str
    return_month: str
    trip_days: int | None = None
    query_type: str = "search"
    outbound_date: str | None = None
    return_date: str | None = None
    ticket_kind: str = "round_trip"
    price_limit_brl: str | None = None

    @property
    def key(self) -> str:
        fields = asdict(self)
        # The cap is a local selection rule, not part of the provider request.
        # Keep existing cache keys valid and reuse the same query across components.
        fields.pop("price_limit_brl")
        payload = json.dumps(fields, sort_keys=True)
        return hashlib.sha256(payload.encode()).hexdigest()


def search_pairs(config: WatcherConfig) -> list[tuple[str, str]]:
    if not config.journey.enabled:
        return airport_pairs(config)
    destinations = sorted(config.journey.destination_priority,
                          key=config.journey.destination_priority.get, reverse=True)
    if not destinations:
        destinations = list(dict.fromkeys(d for _, d in airport_pairs(config)))
    origins = sorted(config.origins, key=lambda o: o.role == "repositioning")
    via = sorted(config.intermediate_airports,
                 key=lambda a: config.journey.stopover_priority.get(a, 0), reverse=True)
    # Rotate through A/E, B and D without allocating an unbounded date matrix.
    direct = [(o.code, d) for d in destinations for o in origins]
    outer = [(o.code, v) for v in via for o in origins]
    inner = [(v, d) for d in destinations for v in via]
    result = []
    for index in range(max(len(direct), len(outer), len(inner), 0)):
        for group in (direct, outer, inner):
            if index < len(group) and group[index] not in result:
                result.append(group[index])
    return result


def component_duration_valid(config: WatcherConfig, origin: str, days: int) -> bool:
    if config.journey.enabled and origin in config.intermediate_airports:
        return 1 <= days <= config.trip.duration_max_days
    return config.trip.duration_min_days <= days <= config.trip.duration_max_days


def month_at(offset: int, today: date | None = None) -> tuple[int, int]:
    base = today or datetime.now(UTC).date()
    ordinal = base.year * 12 + base.month - 1 + offset
    return ordinal // 12, ordinal % 12 + 1


def month_string(offset: int, today: date | None = None) -> str:
    year, month = month_at(offset, today)
    return f"{year:04d}-{month:02d}"


def _possible_month_pair(
    depart_offset: int, return_offset: int, config: WatcherConfig, today: date | None = None
) -> bool:
    depart_year, depart_month = month_at(depart_offset, today)
    return_year, return_month = month_at(return_offset, today)
    depart_start = date(depart_year, depart_month, 1)
    depart_end = date(depart_year, depart_month, calendar.monthrange(depart_year, depart_month)[1])
    return_start = date(return_year, return_month, 1)
    return_end = date(return_year, return_month, calendar.monthrange(return_year, return_month)[1])
    shortest = (return_start - depart_end).days
    longest = (return_end - depart_start).days
    return longest >= config.trip.duration_min_days and shortest <= config.trip.duration_max_days


def candidate_month_pairs(config: WatcherConfig, today: date | None = None) -> list[tuple[str, str]]:
    result = []
    if config.journey.enabled:
        start = config.journey.departure_start
        # Inner tickets may depart after the outbound stopover; include November.
        end = config.journey.return_by
        current = start.replace(day=1)
        while current <= end:
            returned = current
            while returned <= end:
                result.append((current.strftime("%Y-%m"), returned.strftime("%Y-%m")))
                returned = (returned.replace(day=28) + timedelta(days=4)).replace(day=1)
            current = (current.replace(day=28) + timedelta(days=4)).replace(day=1)
        return result
    # Include the month containing the latest permitted return date.
    max_offset = config.trip.months_ahead_max + 2
    for departure_offset in range(config.trip.months_ahead_min, config.trip.months_ahead_max + 1):
        for return_offset in range(departure_offset, max_offset + 1):
            if _possible_month_pair(departure_offset, return_offset, config, today):
                result.append((month_string(departure_offset, today), month_string(return_offset, today)))
    return result


def _rotate(values: list[Any], cursor: int, count: int) -> tuple[list[Any], int]:
    if not values or count <= 0:
        return [], cursor
    start = cursor % len(values)
    selected = [values[(start + index) % len(values)] for index in range(min(count, len(values)))]
    return selected, (start + len(selected)) % len(values)


def plan_travelpayouts(
    config: WatcherConfig, state: dict[str, Any], today: date | None = None
) -> list[PlannedQuery]:
    pairs = search_pairs(config)
    months = candidate_month_pairs(config, today)
    candidates = [
        PlannedQuery("travelpayouts", origin, destination, dep_month, ret_month)
        for origin, destination in pairs
        for dep_month, ret_month in months
        if (not config.journey.enabled or origin in config.intermediate_airports
            or config.journey.departure_start.strftime("%Y-%m") <= dep_month
            <= config.journey.departure_end.strftime("%Y-%m"))
    ]
    cursor = int(state["cursors"].get("travelpayouts", 0))
    choices, next_cursor = _rotate(
        candidates, cursor, config.schedule.travelpayouts_max_queries_per_cycle
    )
    state["cursors"]["travelpayouts"] = next_cursor
    return choices


def plan_serpapi(
    config: WatcherConfig, state: dict[str, Any], today: date | None = None
) -> list[PlannedQuery]:
    base_date = today or datetime.now(UTC).date()
    pairs = search_pairs(config)
    durations = config.trip.durations_to_sample_days
    candidates: list[PlannedQuery] = []
    if config.journey.enabled:
        months = sorted({dep for dep, _ in candidate_month_pairs(config, today)})
        durations = list(range(1, config.trip.duration_max_days + 1))
    else:
        months = [month_string(offset, base_date) for offset in
                  range(config.trip.months_ahead_min, config.trip.months_ahead_max + 1)]
    # Interleave routes and lengths. Direct/outer routes use total duration;
    # inner routes include shorter stays, leaving room for both stopovers.
    for duration in sorted(durations, key=lambda d: (d not in config.trip.durations_to_sample_days, d)):
        for origin, destination in pairs:
            if (config.journey.enabled and origin in {o.code for o in config.origins}
                    and not config.trip.duration_min_days <= duration <= config.trip.duration_max_days):
                continue
            for month in months:
                year, number = map(int, month.split("-"))
                start = date(year, number, 1)
                end = date(year, number, calendar.monthrange(year, number)[1])
                if config.journey.enabled:
                    start = max(start, config.journey.departure_start)
                    end = min(end, config.journey.return_by - timedelta(days=duration))
                    if origin in {o.code for o in config.origins}:
                        end = min(end, config.journey.departure_end)
                if end >= start:
                    candidates.append(PlannedQuery(
                        provider="serpapi", origin=origin, destination=destination,
                        departure_month=start.isoformat(), return_month=end.isoformat(),
                        trip_days=duration, query_type="calendar",
                    ))
    cursor = int(state["cursors"].get("serpapi", 0))
    # A calendar query can produce multiple dates, so each selected item covers one route/month/duration.
    choices, next_cursor = _rotate(candidates, cursor, 1 if config.journey.enabled else 2)
    state["cursors"]["serpapi"] = next_cursor
    if config.journey.enabled:
        # One calendar slot explores directional tickets for open-jaw combinations.
        directional = []
        for origin, destination in pairs:
            for start_airport, end_airport in ((origin, destination), (destination, origin)):
                directional.append(PlannedQuery(
                    "serpapi", start_airport, end_airport,
                    config.journey.departure_start.isoformat(),
                    config.journey.return_by.isoformat(), query_type="calendar",
                    ticket_kind="one_way",
                ))
        selected, cursor = _rotate(directional, int(state["cursors"].get("one_way", 0)), 1)
        state["cursors"]["one_way"] = cursor
        followups = promising_followups(config, state)
        if followups and next_cursor % 2 == 0:
            cursor = int(state["cursors"].get("complement_followup", 0))
            choices = [followups[cursor % len(followups)]]
            state["cursors"]["complement_followup"] = cursor + 1
        choices = choices[:1] + selected
    return choices


def promising_followups(config: WatcherConfig, state: dict[str, Any]) -> list[PlannedQuery]:
    """Spend the next round-trip slot on a cheap component's missing counterpart."""
    if not config.journey.enabled:
        return []
    cfg = config.journey
    origins = {o.code for o in config.origins}
    now = datetime.now(UTC)
    result = []
    seen = set()
    fares = fresh_fares(state["fares"].values(), config)
    reverse_limit = max(1, cfg.max_combinations // 2)
    for inner in sorted(fares, key=lambda fare: cost(fare)):
        if not is_inner(inner, config):
            continue
        suggestions = complement_suggestions(inner, fares, config)
        if suggestions and suggestions[0].assessment and suggestions[0].assessment.recommended:
            continue
        for item in suggestions:
            # Requery an incomplete cached fare on its actual dates, or explore a suggestion.
            query = PlannedQuery("serpapi", item.origin, item.destination,
                item.departure.isoformat(), item.departure.isoformat(),
                trip_days=(item.returned-item.departure).days, query_type="calendar",
                price_limit_brl=str(item.remaining_brl))
            expiry = state["query_cache"].get(query.key)
            if (not expiry or expiry <= now.isoformat()) and query.key not in seen:
                result.append(query)
                seen.add(query.key)
            if len(result) >= reverse_limit:
                break
        if len(result) >= reverse_limit:
            break
    reverse_count = len(result)
    for fare in sorted(fares, key=lambda fare: fare.observed_at, reverse=True):
        if (fare.ticket_kind != "round_trip" or fare.origin not in origins
                or fare.destination not in config.intermediate_airports
                or not 0 < cost(fare) < cfg.maximum_brl
                or not cfg.departure_start <= fare.departure_date <= cfg.departure_end):
            continue
        start = fare.departure_date + timedelta(days=cfg.planning_flight_days + cfg.stopover_min_nights)
        end = fare.departure_date + timedelta(days=cfg.planning_flight_days + cfg.stopover_max_nights)
        days = ((fare.return_date - fare.departure_date).days
                - 2 * cfg.stopover_min_nights - 2 * cfg.planning_flight_days)
        if days < 1:
            continue
        for airport in sorted(cfg.destination_priority, key=cfg.destination_priority.get, reverse=True):
            query = PlannedQuery("serpapi", fare.destination, airport, start.isoformat(),
                                 min(end, cfg.return_by - timedelta(days=days)).isoformat(),
                                 trip_days=days, query_type="calendar",
                                 price_limit_brl=str(cfg.maximum_brl - cost(fare)))
            if query.departure_month > query.return_month:
                continue
            expiry = state["query_cache"].get(query.key)
            if (not expiry or expiry <= now.isoformat()) and query.key not in seen:
                result.append(query)
                seen.add(query.key)
            if len(result) >= cfg.max_combinations:
                break
        if len(result) >= cfg.max_combinations:
            break
    # Alternate the two directions so a large reverse queue cannot starve China follow-ups.
    reverse, forward = result[:reverse_count], result[reverse_count:]
    combined = []
    for index in range(max(len(reverse), len(forward))):
        if index < len(reverse):
            combined.append(reverse[index])
        if index < len(forward):
            combined.append(forward[index])
    return combined[:cfg.max_combinations]


def serapi_queries_used(state: dict[str, Any], month: str | None = None) -> int:
    current_month = month or datetime.now(UTC).strftime("%Y-%m")
    return sum(
        1
        for record in state["query_log"]
        if record.get("provider") == "serpapi" and record.get("created_at", "").startswith(current_month)
    )


def reserve_query(
    state: dict[str, Any], query: PlannedQuery, monthly_budget: int,
    *, retry_validation: bool = False,
) -> tuple[bool, str]:
    if retry_validation and not (
        query.provider == "serpapi" and query.query_type.startswith("source_validation_")
    ):
        raise ValueError("Only manual SerpApi source validation may retry a cached query")
    now = datetime.now(UTC)
    expiry = state["query_cache"].get(query.key)
    cached = bool(expiry and expiry > now.isoformat())
    if cached and not retry_validation:
        return False, "cached"
    if query.provider == "serpapi" and serapi_queries_used(state) >= monthly_budget:
        return False, "monthly_budget_exhausted"
    if query.provider == "serpapi":
        hour_ago = (now - timedelta(hours=1)).isoformat()
        recent = sum(1 for row in state["query_log"] if row.get("provider") == "serpapi"
                     and row.get("created_at", "") >= hour_ago)
        if recent >= 50:
            return False, "hourly_budget_exhausted"
    if cached and retry_validation:
        LOGGER.info("provider=serpapi manual validation retry; local cache bypassed with quota enforced")
    state["query_log"].append(
        {
            "provider": query.provider,
            "query_type": query.query_type,
            "query_key": query.key,
            "status": "reserved",
            "created_at": now.isoformat(),
        }
    )
    # Conservative local cache; the upstream's cache may be shorter or longer.
    cache_duration = timedelta(hours=24 if query.provider == "travelpayouts" else 1)
    state["query_cache"][query.key] = (now + cache_duration).isoformat()
    return True, "reserved"


def plan_details_query(
    calendar_query: PlannedQuery,
    outbound_date: str,
    return_date: str,
    direction: str,
) -> PlannedQuery:
    return PlannedQuery(
        provider="serpapi",
        origin=calendar_query.origin,
        destination=calendar_query.destination,
        departure_month=calendar_query.departure_month,
        return_month=calendar_query.return_month,
        trip_days=calendar_query.trip_days,
        query_type=f"{direction}_details",
        outbound_date=outbound_date,
        return_date=return_date,
    )


def mark_query_result(state: dict[str, Any], query: PlannedQuery, status: str) -> None:
    for record in reversed(state["query_log"]):
        if record.get("query_key") == query.key and record.get("status") == "reserved":
            record["status"] = status
            break


def is_due(state: dict[str, Any], task: str, interval: timedelta, now: datetime | None = None) -> bool:
    current = now or datetime.now(UTC)
    last = state["runs"].get(task)
    if not last:
        return True
    try:
        timestamp = datetime.fromisoformat(last)
    except ValueError:
        return True
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=UTC)
    return current - timestamp >= interval


def record_run(state: dict[str, Any], task: str, now: datetime | None = None) -> None:
    state["runs"][task] = (now or datetime.now(UTC)).astimezone(UTC).isoformat()
