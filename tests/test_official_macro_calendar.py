from backend.market_data.official_macro_calendar import (
    parse_federal_reserve_calendar,
    parse_ics_events,
    fetch_official_macro_events,
)


def test_parse_bea_ics_uses_utc_timestamp_and_official_identity():
    feed = """BEGIN:VCALENDAR
BEGIN:VEVENT
SUMMARY:PCE Personal Consumption Expenditures
DTSTART;VALUE=DATE-TIME:20270129T133000Z
DTSTAMP;VALUE=DATE-TIME:20261220T120000Z
UID:bea-123@example.gov
END:VEVENT
END:VCALENDAR
"""
    events = parse_ics_events(feed, source_id="bea", fetched_at_ms=1)
    assert len(events) == 1
    assert events[0]["event_time_ms"] == 1_801_229_400_000
    assert events[0]["severity"] == "high"
    assert "@" not in events[0]["source_event_id"]


def test_parse_ics_rejects_date_only_events():
    feed = """BEGIN:VCALENDAR
BEGIN:VEVENT
SUMMARY:Release date only
DTSTART;VALUE=DATE:20270129
UID:date-only
END:VEVENT
END:VCALENDAR
"""
    assert parse_ics_events(feed, source_id="bea", fetched_at_ms=1) == []


def test_parse_fed_calendar_converts_eastern_time_with_dst():
    payload = {"events": [{
        "title": "FOMC Meeting", "month": "2027-03", "days": "17",
        "time": "2:00 p.m.", "type": "Stat",
    }]}
    events = parse_federal_reserve_calendar(payload, fetched_at_ms=1)
    assert len(events) == 1
    assert events[0]["severity"] == "high"
    assert events[0]["event_time_ms"] > 1


def test_official_macro_snapshot_is_incomplete_if_one_source_fails():
    def text_fetch(url):
        if "bls.gov" in url:
            raise RuntimeError("temporary source failure")
        return """BEGIN:VCALENDAR
BEGIN:VEVENT
SUMMARY:GDP
DTSTART:20270129T133000Z
UID:gdp-1
END:VEVENT
END:VCALENDAR
"""
    def json_fetch(url):
        return {"events": []}
    result = fetch_official_macro_events(
        start_ms=1_700_000_000_000, end_ms=1_900_000_000_000,
        now_ms=1_800_014_400_000, fetch_text=text_fetch, fetch_json=json_fetch,
    )
    assert result["status"] == "incomplete"
    assert result["snapshot_complete"] is False
    assert result["entry_filter_eligible"] is False


def test_fed_calendar_expands_every_day_in_stat_release_series():
    payload = {"events": [{
        "title": "H.8 - Assets and Liabilities of Commercial Banks",
        "month": "2027-01", "days": "8, 15, 22", "time": "4:15 p.m.",
        "type": "Stat",
    }, {
        "title": "Governor speech", "month": "2027-01", "days": "9",
        "time": "10:00 a.m.", "type": "Speeches",
    }]}
    events = parse_federal_reserve_calendar(payload, fetched_at_ms=1)
    assert len(events) == 3
    assert len({event["event_time_ms"] for event in events}) == 3


def test_complete_macro_snapshot_refreshes_fail_closed_risk_filter():
    from backend.risk.market_event_filter import MarketEventRiskFilter
    from backend.market_data.official_macro_calendar import refresh_market_event_filter

    now_ms = 1_800_014_400_000
    feed = """BEGIN:VCALENDAR
BEGIN:VEVENT
SUMMARY:CPI Consumer Price Index
DTSTART:20270115T120000Z
UID:cpi-1
END:VEVENT
END:VCALENDAR
"""
    risk_filter = MarketEventRiskFilter(clock=lambda: now_ms)

    def text_fetch(url):
        if "bea.gov" in url:
            return feed
        if "federalreserve.gov" in url:
            return "<h1>Federal Open Market Committee</h1><h2>Meeting calendars</h2>"
        return "BEGIN:VCALENDAR\nEND:VCALENDAR"

    result = refresh_market_event_filter(
        risk_filter, start_ms=1_700_000_000_000,
        end_ms=1_900_000_000_000, now_ms=now_ms,
        fetch_text=text_fetch, fetch_json=lambda url: {"events": []},
    )
    assert result["status"] == "success", result
    assert result["event_count"] == 1
    blocked = risk_filter.check_entry("BTCUSDT", now_ms=1_800_014_400_000)
    assert blocked["allowed"] is False


def test_incomplete_macro_refresh_clears_previous_risk_snapshot():
    from backend.risk.market_event_filter import MarketEventRiskFilter
    from backend.market_data.official_macro_calendar import refresh_market_event_filter

    now_ms = 1_800_014_400_000
    risk_filter = MarketEventRiskFilter(clock=lambda: now_ms)
    risk_filter.replace_events([], updated_at_ms=now_ms)

    def text_fetch(url):
        if "bls.gov" in url:
            raise RuntimeError("BLS unavailable")
        return "BEGIN:VCALENDAR\nEND:VCALENDAR"

    result = refresh_market_event_filter(
        risk_filter, start_ms=1_700_000_000_000,
        end_ms=1_900_000_000_000, now_ms=now_ms,
        fetch_text=text_fetch, fetch_json=lambda url: {"events": []},
    )
    assert result["status"] == "blocked"
    assert risk_filter.status()["updated_at_ms"] is None


def test_fomc_calendar_uses_second_day_statement_time_and_skips_strategy_meeting():
    from datetime import datetime, timezone
    from backend.market_data.official_macro_calendar import parse_fomc_calendar_html

    html = """
    <h1>Federal Open Market Committee</h1><h2>Meeting calendars</h2><h2>2027 FOMC Meetings</h2>
    <p>January</p><p>26-27</p>
    <p>October</p><p>26-27</p><p>Monetary Policy Strategy Meeting</p>
    <p>November</p><p>16-17*</p>
    <p>Note: meeting dates are tentative.</p>
    """
    start_ms = int(datetime(2027, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)
    end_ms = int(datetime(2027, 12, 31, tzinfo=timezone.utc).timestamp() * 1000)
    events = parse_fomc_calendar_html(
        html, start_ms=start_ms, end_ms=end_ms, published_at_ms=start_ms
    )
    assert len(events) == 2
    assert {event["source_event_id"] for event in events} == {
        "fomc:2027:01:27", "fomc:2027:11:17"
    }
    assert all(event["severity"] == "critical" for event in events)


def test_official_calendar_parsers_reject_non_calendar_payloads():
    import pytest
    with pytest.raises(ValueError):
        parse_ics_events("temporary error page", source_id="bea", fetched_at_ms=1)
    from backend.market_data.official_macro_calendar import parse_fomc_calendar_html
    with pytest.raises(ValueError):
        parse_fomc_calendar_html(
            "<html>temporarily unavailable</html>",
            start_ms=1_800_000_000_000,
            end_ms=1_900_000_000_000,
            published_at_ms=1_800_000_000_000,
        )
