from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from decimal import Decimal
from urllib.parse import parse_qs, urlsplit

import pytest

from travel_deal_watcher.itineraries import Opportunity
from travel_deal_watcher.models import FareObservation, FlightSegment, PromotionPost
from travel_deal_watcher.notifications.formatter import (
    format_daily_digest,
    format_fare_alert,
    format_opportunity,
    format_promotion,
)
from travel_deal_watcher.notifications.telegram import DeliveryResult, TelegramNotifier
from travel_deal_watcher.pipeline import _deliver
from travel_deal_watcher.state import StateStore, empty_state


@pytest.fixture
def fare():
    return FareObservation(
        observation_id="format-test",
        source="serpapi",
        confidence="recent_query",
        observed_at=datetime(2026, 12, 10, 13, 0, tzinfo=UTC),
        origin="REC",
        destination="SZX",
        departure_date="2027-10-11",
        return_date="2027-10-25",
        total_price=8000,
        currency="BRL",
        passengers=1,
        cabin_class="economy",
        link="https://www.google.com/travel/flights?exact-result=1",
        duration_outbound_minutes=1110,
        transfers_outbound=1,
        segments_outbound=[
            FlightSegment(
                origin="REC",
                destination="SZX",
                airline="Test Air",
                departure_at="2027-10-11T10:00",
                arrival_at="2027-10-12T12:00",
            )
        ],
        segments_return=[
            FlightSegment(
                origin="SZX",
                destination="REC",
                airline="Test Air",
                departure_at="2027-10-25T10:00",
                arrival_at="2027-10-26T13:00",
            )
        ],
    )


def test_fare_summary_route_period_link_before_details(fare):
    message = format_fare_alert(fare, {"price_threshold": 9000})
    assert "✈️ Recife (REC) → Shenzhen (SZX)\n↩️ Shenzhen (SZX) → Recife (REC)" in message
    assert "11/10/2027 a 25/10/2027 (14 dias)" in message
    assert "Período com chegada final: 11/10/2027 a 26/10/2027 (15 dias)" in message
    assert "\n\n🔗 Consultar passagem na fonte:\n" + fare.link in message
    assert message.index(fare.link) < message.index("Detalhes")
    assert "18h30 · 1 conexão" in message
    assert "10/12/2026 10:00 (Fortaleza)" in message
    assert "proteção não confirmada" in message
    assert "recent_query" not in message


def test_open_jaw_fallback_searches_have_correct_routes_and_dates(fare):
    fare.return_origin = "HKG"
    fare.return_destination = "GRU"
    fare.link = None
    message = format_daily_digest([fare], [])
    assert "↩️ Hong Kong (HKG) → São Paulo (GRU)" in message
    urls = [line for line in message.splitlines() if line.startswith("https://")]
    assert len(urls) == 2
    queries = [parse_qs(urlsplit(url).query)["q"][0] for url in urls]
    assert queries == [
        "Flights from REC to SZX on 2027-10-11",
        "Flights from HKG to GRU on 2027-10-25",
    ]
    assert "mesma tarifa não garantida" in message


def test_round_trip_fallback_and_unsafe_link(fare):
    fare.link = "javascript:alert(1)"
    message = format_daily_digest([fare], [])
    url = next(line for line in message.splitlines() if line.startswith("https://"))
    assert parse_qs(urlsplit(url).query)["q"] == [
        "Flights from REC to SZX on 2027-10-11 returning 2027-10-25"
    ]
    assert "javascript:" not in message


def test_one_way_no_fictitious_return_or_zero_day_period(fare):
    fare.ticket_kind = "one_way"
    fare.return_date = fare.departure_date
    fare.segments_return = []
    fare.link = None
    fare.origin = "ZZZ"
    message = format_daily_digest([fare], [])
    assert "✈️ ZZZ → Shenzhen (SZX)" in message
    assert "Saída: 11/10/2027 · somente ida" in message
    for missing in ("↩️", "(0 dias)", "Volta:", "chegada final", "returning"):
        assert missing not in message


def test_missing_return_details_does_not_invent_final_arrival(fare):
    fare.segments_return = []
    message = format_daily_digest([fare], [])
    assert "(14 dias)" in message
    assert "Período com chegada final" not in message
    assert "Volta: duração não informada · conexões não informadas" in message
    assert "Taxas obrigatórias incluídas: não confirmado" in message


def test_digest_separates_offers_and_preserves_links(fare):
    other = fare.model_copy(
        update={"origin": "NAT", "total_price": Decimal(7000), "link": "https://example.com/second"}
    )
    message = format_daily_digest([fare, other], [])
    assert message.index("Natal (NAT)") < message.index("Recife (REC)")
    assert "\n\n✈️ Recife (REC)" in message
    assert fare.link in message and other.link in message
    assert message.count("(14 dias)") == 2
    assert format_daily_digest([], []).endswith("Nenhuma oportunidade nova registrada no período.")


def test_generic_promotion_has_no_invented_dates_or_flight_link():
    post = PromotionPost(
        promotion_id="promo",
        source="rss",
        title="Promoção para China",
        url="https://example.com/promo",
        discovered_at=datetime.now(UTC),
        destination_match="China",
    )
    message = format_promotion(post)
    assert "\n\n🔗 Consultar publicação:\nhttps://example.com/promo\n\nDetalhes" in message
    assert "ainda não verificada" in message
    assert "(0 dias)" not in message and "📅" not in message


def test_combination_has_per_ticket_links_and_translated_warnings(fare):
    other = fare.model_copy(update={"origin": "FCO", "link": None})
    opportunity = Opportunity(
        key="test",
        strategy="B+D",
        tickets=[fare, other],
        total_brl=10000,
        effective_brl=10000,
        recommended=False,
        score=55,
        components={"protection": 5},
        reasons=["budget_tier:desired"],
        issues=["mandatory_costs_unverified"],
        warnings=["connection_protection_unknown", "regional_access_cost_unknown:HKG"],
        stopovers=[{"airport": "FCO", "city_visit_confirmed": False, "nights": 2, "hours": 48}],
    )
    message = format_opportunity(opportunity)
    assert "Bilhete 1\n✈️" in message and "Bilhete 2\n✈️" in message
    assert "Roma (FCO)" in message and "2 noites" in message
    assert fare.link in message and "Busca alternativa" in message
    assert "inclusão das taxas obrigatórias não confirmada" in message
    assert "custo de acesso à região de interesse não informado: HKG" in message
    for code in ("mandatory_costs_unverified", "budget_tier", "connection_protection_unknown"):
        assert code not in message


def test_long_formatted_digest_delivers_all_links_and_last_warning(fare, tmp_path, monkeypatch):
    fares = [fare.model_copy(update={"link": f"https://example.com/ticket/{i}"}) for i in range(10)]
    message = format_daily_digest(fares, []) + "\n\n⚠️ Último aviso: proteção a confirmar."
    assert len(message.encode("utf-16-le")) // 2 > 4000
    notifier = TelegramNotifier(bot_token="test", chat_ids=["test"])
    sent = []

    async def send(chat_id, part):
        sent.append(part)
        return DeliveryResult("test", "sent")

    monkeypatch.setattr(notifier, "send_to", send)
    store = StateStore(tmp_path / "state.json")
    assert asyncio.run(_deliver(store, empty_state(), notifier, "long-digest", message))
    assert len(sent) > 1
    assert all(len(part.encode("utf-16-le")) // 2 <= 4000 for part in sent)
    reconstructed = "".join(part.split("\n", 1)[1] for part in sent)
    assert reconstructed == message
    for i in range(10):
        assert any(f"https://example.com/ticket/{i}" in part for part in sent)


def test_period_across_months_and_multi_city_fallback(fare):
    from datetime import date

    fare.departure_date = date(2027, 10, 20)
    fare.return_date = date(2027, 11, 3)
    fare.segments_outbound = []
    fare.segments_return = []
    fare.ticket_kind = "multi_city"
    fare.link = None
    message = format_daily_digest([fare], [])
    assert "20/10/2027 a 03/11/2027 (14 dias)" in message
    urls = [line for line in message.splitlines() if line.startswith("https://")]
    assert len(urls) == 2
    assert "2027-11-03" in urls[-1]
