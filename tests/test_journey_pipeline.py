import asyncio
from datetime import UTC, datetime

from test_itineraries import nested

from travel_deal_watcher.notifications.telegram import DeliveryResult, TelegramNotifier
from travel_deal_watcher.pipeline import _deliver, _run_itineraries, run
from travel_deal_watcher.providers.serpapi import SerpApiProvider
from travel_deal_watcher.state import StateStore, empty_state


def test_combination_saved_notified_once_and_realerted(config, tmp_path, monkeypatch):
    store = StateStore(tmp_path / "state.json")
    state = empty_state()
    for fare in nested():
        state["fares"][fare.observation_id] = fare.model_dump(mode="json")
    messages = []
    notifier = TelegramNotifier(bot_token="test", chat_ids=["test"])

    async def send(chat_id, message):
        messages.append(message)
        return DeliveryResult("test", "sent")

    monkeypatch.setattr(notifier, "send_to", send)
    counts = {"alerts": 0}
    asyncio.run(_run_itineraries(config, state, store, notifier, counts))
    assert counts["alerts"] == 1
    assert state["opportunities"]
    assert "completo recomendado" in messages[0]
    asyncio.run(_run_itineraries(config, state, store, notifier, counts))
    assert counts["alerts"] == 1
    for fare in state["fares"].values():
        fare["total_price"] = str(int(fare["total_price"]) - 400)
    asyncio.run(_run_itineraries(config, state, store, notifier, counts))
    assert counts["alerts"] == 2


def test_long_telegram_message_split_without_truncation_or_duplicates(tmp_path, monkeypatch):
    store = StateStore(tmp_path / "state.json")
    state = empty_state()
    notifier = TelegramNotifier(bot_token="test", chat_ids=["test"])
    sent = []

    async def send(chat_id, message):
        sent.append(message)
        assert len(message.encode("utf-16-le")) // 2 < 4096
        return DeliveryResult("test", "sent")

    monkeypatch.setattr(notifier, "send_to", send)
    message = "✈️" * 3000 + " https://example.com/final-ticket"
    assert asyncio.run(_deliver(store, state, notifier, "long", message))
    assert len(sent) > 1
    assert sent[-1].endswith("https://example.com/final-ticket")
    assert not asyncio.run(_deliver(store, state, notifier, "long", message))
    assert len(sent) == 2


def test_quota_one_only_records_indicative_calendar(config, tmp_path, monkeypatch):
    config.sources["serpapi"].terms_accepted = True
    config.telegram.enabled = False
    monkeypatch.setenv("SERPAPI_API_KEY", "test-key")
    store = StateStore(tmp_path / "state.json")
    state = empty_state()
    state["validation"]["serpapi"] = {"passed": True}
    store.save(state)

    async def quota(*args):
        return True, "free", 1

    async def calendar(*args):
        return [{"price": 7800, "outbound_date": "2027-10-10", "return_date": "2027-10-24"}]

    async def no_details(*args, **kwargs):
        raise AssertionError("No provider quota remains for details")

    monkeypatch.setattr(SerpApiProvider, "free_quota_available", quota)
    monkeypatch.setattr(SerpApiProvider, "search_calendar", calendar)
    monkeypatch.setattr(SerpApiProvider, "search_outbound", no_details)
    result = asyncio.run(run(config, store, "fares"))
    assert result["queries"] == 1
    assert result["errors"] == 0
    assert store.load()["fares"]
    assert all(not o["recommended"] for o in store.load()["opportunities"].values())


def test_legacy_state_gets_new_collections_without_reset(tmp_path):
    store = StateStore(tmp_path / "state.json")
    state = empty_state()
    del state["opportunities"]
    del state["opportunity_alerts"]
    state["runs"]["test"] = datetime.now(UTC).isoformat()
    store.save(state)
    loaded = store.load()
    assert loaded["runs"] == state["runs"]
    assert loaded["opportunities"] == {}
