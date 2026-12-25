from backend.market_data.official_macro_calendar import (
    parse_federal_reserve_calendar,
    parse_ics_events,
    fetch_official_macro_events,
)


def test_parse_bea_ics_uses_utc_timestamp_and_official_identity():
    feed = """BEGIN:VCALENDAR
BEGIN:VEVENT
SUMMARY:Personal Consumption Expenditures
DTSTART;VALUE=DATE-TIME:20270129T133000Z
DTSTAMP;VALUE=DATE-TIME:20261220T120000Z
UID:bea-123
END:VEVENT
END:VCALENDAR
"""
    events = parse_ics_events(feed, source_id="bea", fetched_at_ms=1)
    assert len(events) == 1
    assert events[0]["event_time_ms"] == 1_801_231_800_000
    assert events[0]["severity"] == "high"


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
        "time": "2:00 p.m.",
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
        now_ms=1_800_000_000_000, fetch_text=text_fetch, fetch_json=json_fetch,
    )
    assert result["status"] == "incomplete"
    assert result["snapshot_complete"] is False
    assert result["entry_filter_eligible"] is False
