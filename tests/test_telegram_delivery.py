import asyncio
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest

from travel_deal_watcher.notifications.telegram import DeliveryResult, TelegramNotifier
from travel_deal_watcher.pipeline import run
from travel_deal_watcher.state import StateStore, empty_state


def configure_telegram(config, monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "fake-test-token")
    monkeypatch.setenv("TELEGRAM_CHAT_IDS", "test-chat")
    for source in config.sources.values():
        source.enabled = False


def test_all_does_not_count_previously_sent_digest_as_a_new_alert(config, tmp_path, monkeypatch, caplog):
    configure_telegram(config, monkeypatch)
    store = StateStore(tmp_path / "state.json")
    state = empty_state()
    today = datetime.now(UTC).astimezone(ZoneInfo("America/Fortaleza")).date()
    notifier = TelegramNotifier()
    recipient_key = notifier.recipients[0][1]
    state["deliveries"][f"digest:{today}:{recipient_key}"] = {"status": "sent"}
    store.save(state)

    async def unexpected_send(*args):
        pytest.fail("A previously delivered digest must not be sent again")

    monkeypatch.setattr(TelegramNotifier, "send_to", unexpected_send)
    with caplog.at_level("INFO"):
        result = asyncio.run(run(config, store, "all"))
    assert result["alerts"] == 0
    assert "already_sent" in caplog.text


@pytest.mark.parametrize("status,alerts,errors", [("sent", 1, 0), ("failed", 0, 1), ("unknown", 0, 1)])
def test_explicit_telegram_test_has_fresh_identity_without_flight_queries(
    config, tmp_path, monkeypatch, status, alerts, errors,
):
    configure_telegram(config, monkeypatch)
    store = StateStore(tmp_path / "state.json")
    messages = []

    async def send(self, chat_id, message):
        messages.append(message)
        return DeliveryResult("test", status, "Telegram HTTP 400" if status == "failed" else None)

    monkeypatch.setattr(TelegramNotifier, "send_to", send)
    for _ in range(2):
        result = asyncio.run(run(config, store, "telegram-test"))
        assert result["queries"] == 0
        assert result["alerts"] == alerts
        assert result["errors"] == errors
    assert len(messages) == 2
    assert "Teste de conexão" in messages[0]
    assert store.load()["query_log"] == []


def test_explicit_telegram_test_reports_missing_configuration(config, tmp_path, monkeypatch):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_IDS", raising=False)
    result = asyncio.run(run(config, StateStore(tmp_path / "state.json"), "telegram-test"))
    assert result["errors"] == 1
    assert result["alerts"] == 0


def test_chunk_retry_counts_new_delivery_without_resending_completed_parts(tmp_path, monkeypatch):
    from travel_deal_watcher.pipeline import _deliver

    store = StateStore(tmp_path / "state.json")
    state = empty_state()
    notifier = TelegramNotifier(bot_token="test", chat_ids=["test"])
    calls = []
    statuses = iter(["sent", "failed", "sent"])

    async def send(chat_id, message):
        calls.append(message)
        return DeliveryResult("test", next(statuses))

    monkeypatch.setattr(notifier, "send_to", send)
    message = "x" * 6000
    assert not asyncio.run(_deliver(store, state, notifier, "chunks", message))
    assert asyncio.run(_deliver(store, state, notifier, "chunks", message))
    assert not asyncio.run(_deliver(store, state, notifier, "chunks", message))
    assert len(calls) == 3
    assert calls[0].startswith("(1/2)")
    assert calls[1].startswith("(2/2)")
    assert calls[2].startswith("(2/2)")
