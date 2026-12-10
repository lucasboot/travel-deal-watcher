import asyncio
from datetime import UTC, datetime
from decimal import Decimal

from test_complements import inner, ticket

from travel_deal_watcher import pipeline
from travel_deal_watcher.notifications.formatter import format_daily_digest
from travel_deal_watcher.planner import (
    PlannedQuery,
    comparison_queries,
    serpapi_cycle_allowance,
)
from travel_deal_watcher.providers.serpapi import SerpApiProvider
from travel_deal_watcher.state import StateStore, empty_state


def test_expensive_natal_does_not_hide_recife_or_sao_paulo(config):
    fare = inner(price=6000)
    nat = ticket("NAT", "FCO", "2027-10-11", "2027-10-31", 12000)
    rec = ticket("REC", "FCO", "2027-10-11", "2027-10-31", 4000)
    gru = ticket("GRU", "FCO", "2027-10-11", "2027-10-31", 2000)
    message = format_daily_digest([fare], [], config=config, all_fares=[fare, nat, rec, gru])
    assert "🇧🇷 São Paulo (GRU)" in message
    assert "Total combinado parcial: R$ 8.000,00" in message
    assert "🇧🇷 Natal" not in message and "preço a consultar" not in message


def test_ranking_uses_combined_cost_not_only_inner_price(config):
    rome = inner(price=5000)
    paris = rome.model_copy(update={"origin": "CDG", "total_price": Decimal(6000)})
    rome_outer = ticket("REC", "FCO", "2027-10-11", "2027-10-31", 5000)
    paris_outer = ticket("REC", "CDG", "2027-10-11", "2027-10-31", 2000)
    message = format_daily_digest(
        [rome, paris], [], config=config, all_fares=[rome, paris, rome_outer, paris_outer]
    )
    assert message.index("✈️ Paris") < message.index("✈️ Roma")
    assert "R$ 8.000,00" in message and "R$ 10.000,00" in message


def test_each_comparison_batch_uses_same_anchor_and_covers_all_origins(config):
    state = empty_state()
    for fare in [inner(), ticket("CDG", "SZX", "2027-10-15", "2027-10-29", 6500)]:
        state["fares"][fare.observation_id] = fare.model_dump(mode="json")
    first = comparison_queries(config, state)
    second = comparison_queries(config, state)
    assert [q.origin for q in first] == ["NAT", "REC", "GRU"]
    assert [q.origin for q in second] == ["GIG", "SSA", "FOR"]
    assert all(
        q.destination == "FCO" and q.departure_month == "2027-10-11" and q.trip_days == 20
        for q in first + second
    )
    assert comparison_queries(config, state)[0].destination == "CDG"


def test_monthly_pacing_and_manual_reserve(config):
    state = empty_state()
    now = datetime(2026, 12, 1, tzinfo=UTC)
    assert serpapi_cycle_allowance(config, state, now=now) == 6
    assert 31 * 6 + config.schedule.serpapi_manual_reserve == 200
    state["query_log"] = [{"provider": "serpapi", "created_at": now.isoformat()}] * 100
    assert serpapi_cycle_allowance(config, state, now=now) == 2
    assert serpapi_cycle_allowance(config, state, now=now, manual=True) == 6
    state["query_log"] *= 2
    assert serpapi_cycle_allowance(config, state, now=now, manual=True) == 0
    assert serpapi_cycle_allowance(config, state, now=now) == 0


def test_calendars_run_before_details_and_total_never_exceeds_cycle_cap(
    config, tmp_path, monkeypatch
):
    config.sources["serpapi"].terms_accepted = True
    config.telegram.enabled = False
    monkeypatch.setenv("SERPAPI_API_KEY", "test")
    store = StateStore(tmp_path / "state.json")
    state = empty_state()
    state["validation"]["serpapi"] = {"passed": True}
    store.save(state)
    planned = [
        PlannedQuery(
            "serpapi",
            origin,
            "FCO",
            "2027-10-11",
            "2027-10-11",
            trip_days=20,
            query_type="calendar",
            price_limit_brl="4500",
        )
        for origin in ["NAT", "REC", "GRU", "GIG"]
    ]
    monkeypatch.setattr(pipeline, "plan_serpapi", lambda *args: planned)
    seen = []

    async def quota(*args):
        return True, "free", 100

    async def calendar(self, query, *args):
        seen.append("calendar:" + query.origin)
        return [
            {
                "price": {"NAT": 12000, "REC": 4000, "GRU": 2000, "GIG": 3000}[query.origin],
                "outbound_date": "2027-10-11",
                "return_date": "2027-10-31",
            }
        ]

    async def outbound(self, **kwargs):
        seen.append("details:" + kwargs["origin"])
        return {"best_flights": [{"departure_token": "fake"}]}

    async def returning(self, *args, **kwargs):
        seen.append("return:" + kwargs["origin"])
        return {}

    monkeypatch.setattr(SerpApiProvider, "free_quota_available", quota)
    monkeypatch.setattr(SerpApiProvider, "search_calendar", calendar)
    monkeypatch.setattr(SerpApiProvider, "search_outbound", outbound)
    monkeypatch.setattr(SerpApiProvider, "search_return", returning)
    monkeypatch.setattr(SerpApiProvider, "build_observation", lambda *args, **kwargs: None)
    result = asyncio.run(pipeline.run(config, store, "fares"))
    assert seen == [
        "calendar:NAT",
        "calendar:REC",
        "calendar:GRU",
        "calendar:GIG",
        "details:GRU",
        "return:GRU",
    ]
    assert result["queries"] == 6 and result["errors"] == 0
    assert len(store.load()["fares"]) == 4


def test_provider_balance_also_paces_automatic_usage(config):
    now = datetime(2026, 12, 1, tzinfo=UTC)
    assert serpapi_cycle_allowance(config, empty_state(), now=now, provider_remaining=100) == 2
    assert (
        serpapi_cycle_allowance(config, empty_state(), now=now, manual=True, provider_remaining=1)
        == 1
    )


def test_small_allowance_still_rotates_all_origins(config):
    state = empty_state()
    fare = inner()
    state["fares"]["inner"] = fare.model_dump(mode="json")
    origins = [comparison_queries(config, state, calendar_limit=1)[0].origin for _ in range(6)]
    assert origins == ["NAT", "REC", "GRU", "GIG", "SSA", "FOR"]


def test_rejected_priced_options_are_reported_as_research_not_recommendations(config):
    from travel_deal_watcher.complements import priced_comparisons

    fare = inner(detailed=True)
    # Protected fare has a date-compatible but too-short independent connection.
    config.journey.independent_min_hours = Decimal(48)
    outer = ticket(
        "REC", "FCO", "2027-10-11", "2027-10-31", 4000, detailed=True, arrival="2027-10-12T23:00"
    )
    expensive = ticket("NAT", "FCO", "2027-10-11", "2027-10-31", 12000)
    comparisons = priced_comparisons(fare, [fare, outer, expensive], config)
    assert len(comparisons) == 2
    message = format_daily_digest([fare], [], config=config, all_fares=[fare, outer, expensive])
    assert "Comparação de preços — itinerários ainda não recomendados" in message
    assert "total parcial R$ 10.000,00" in message
    assert "conexões fora dos mínimos configurados; não recomendado" in message
    assert "acima do orçamento" in message
    assert "completo recomendado" not in message


def test_detailed_rejection_is_not_overridden_by_indicative_copy(config, tmp_path, monkeypatch):
    from travel_deal_watcher.notifications.telegram import TelegramNotifier

    config.journey.independent_min_hours = Decimal(48)
    fare = inner(detailed=True)
    outer = ticket(
        "REC", "FCO", "2027-10-11", "2027-10-31", 4000, detailed=True, arrival="2027-10-12T23:00"
    )
    indicative = outer.model_copy(
        update={"confidence": "cached_indicative", "segments_outbound": [], "segments_return": []}
    )
    state = empty_state()
    for key, item in [("inner", fare), ("outer", outer), ("old", indicative)]:
        state["fares"][key] = item.model_dump(mode="json")
    notifier = TelegramNotifier(bot_token="test", chat_ids=["test"])

    async def unexpected(*args):
        raise AssertionError("Rejected detailed route must not alert via a cached copy")

    monkeypatch.setattr(notifier, "send_to", unexpected)
    store = StateStore(tmp_path / "state.json")
    counts = {"alerts": 0}
    asyncio.run(pipeline._run_itineraries(config, state, store, notifier, counts))
    assert counts["alerts"] == 0
