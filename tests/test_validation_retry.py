from datetime import UTC, datetime, timedelta

import pytest

from travel_deal_watcher.planner import (
    PlannedQuery,
    mark_query_result,
    reserve_query,
    serapi_queries_used,
)
from travel_deal_watcher.state import empty_state


def validation_query():
    return PlannedQuery("serpapi", "REC", "SZX", "2027-10-01", "2027-10-31", 14,
                        "source_validation_calendar")


def test_manual_validation_retry_counts_again_and_preserves_history_and_normal_cache():
    state = empty_state()
    query = validation_query()
    assert reserve_query(state, query, 2) == (True, "reserved")
    mark_query_result(state, query, "error")
    assert reserve_query(state, query, 2) == (False, "cached")
    assert reserve_query(state, query, 2, retry_validation=True) == (True, "reserved")
    assert serapi_queries_used(state) == 2
    assert state["query_log"][0]["status"] == "error"
    assert reserve_query(state, query, 2, retry_validation=True) == (False, "monthly_budget_exhausted")
    assert len(state["query_log"]) == 2


def test_manual_validation_retry_still_respects_hourly_limit():
    state = empty_state()
    query = validation_query()
    now = datetime.now(UTC)
    state["query_cache"][query.key] = (now + timedelta(hours=1)).isoformat()
    state["query_log"] = [{"provider": "serpapi", "created_at": now.isoformat()} for _ in range(50)]
    assert reserve_query(state, query, 200, retry_validation=True) == (False, "hourly_budget_exhausted")
    assert len(state["query_log"]) == 50


def test_cache_bypass_cannot_be_used_for_regular_monitor_queries():
    query = PlannedQuery("serpapi", "REC", "SZX", "2027-10-01", "2027-10-31", 14, "calendar")
    with pytest.raises(ValueError, match="Only manual SerpApi source validation"):
        reserve_query(empty_state(), query, 200, retry_validation=True)
