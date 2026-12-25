"""Official US macro calendar adapters (Federal Reserve, BLS, BEA).

All network URLs are fixed allowlisted government endpoints. Calendar events
are normalized point-in-time records; missing sources make the snapshot
incomplete so callers must not silently treat missing events as no events.
"""
from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from backend.market_data.research_event_sources import (
    normalize_official_event,
    to_market_event_filter_payload,
)

FED_URL = "https://www.federalreserve.gov/json/calendar.json"
FOMC_URL = "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"
BLS_URL = "https://www.bls.gov/schedule/news_release/bls.ics"
BEA_URL = "https://www.bea.gov/news/schedule/ics/online-calendar-subscription.ics"
OFFICIAL_URLS = {
    "federal_reserve": FED_URL,
    "bls": BLS_URL,
    "bea": BEA_URL,
}
MAX_FEED_BYTES = 4 * 1024 * 1024
EASTERN = ZoneInfo("America/New_York")
UTC = timezone.utc
_HIGH_IMPACT = re.compile(
    r"\b(CPI|PCE|FOMC|GDP|PAYROLL|EMPLOYMENT|UNEMPLOYMENT|INFLATION|INTEREST RATE|CONSUMER PRICE INDEX|PRODUCER PRICE INDEX|PERSONAL CONSUMPTION EXPENDITURES|GROSS DOMESTIC PRODUCT|NONFARM)\b",
    re.IGNORECASE,
)


def _unescape_ics(value):
    return (
        value.replace("\\n", " ")
        .replace("\\N", " ")
        .replace("\\,", ",")
        .replace("\\;", ";")
        .replace("\\\\", "\\")
    )


def _stable_event_uid(prefix, value):
    digest = hashlib.sha256(str(value).encode("utf-8")).hexdigest()
    return f"{prefix}:{digest}"


def _parse_ics_datetime(value, params):
    value = value.strip()
    if params.get("VALUE") == "DATE" or re.fullmatch(r"\d{8}", value):
        raise ValueError("date-only calendar event has no precise release time")
    if value.endswith("Z"):
        parsed = datetime.strptime(value, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
    else:
        zone_name = params.get("TZID")
        if not zone_name:
            raise ValueError("calendar event has no explicit timezone")
        parsed = datetime.strptime(value, "%Y%m%dT%H%M%S").replace(
            tzinfo=ZoneInfo(zone_name)
        )
    return int(parsed.timestamp() * 1000)


def parse_ics_events(text, *, source_id, fetched_at_ms):
    if source_id not in {"bls", "bea"} or not isinstance(text, str):
        raise ValueError("unsupported ICS source")
    if "BEGIN:VCALENDAR" not in text or "END:VCALENDAR" not in text:
        raise ValueError("official ICS feed envelope is missing")
    unfolded = re.sub(r"\r?\n[ \t]", "", text)
    blocks = re.findall(r"BEGIN:VEVENT\s*(.*?)\s*END:VEVENT", unfolded, re.S)
    events = []
    for block in blocks:
        properties = {}
        for line in block.splitlines():
            if ":" not in line:
                continue
            head, value = line.split(":", 1)
            parts = head.split(";")
            name = parts[0].upper()
            params = {}
            for part in parts[1:]:
                if "=" in part:
                    key, item = part.split("=", 1)
                    params[key.upper()] = item.strip('"')
            properties.setdefault(name, []).append((params, value.strip()))
        try:
            start_params, start_value = properties["DTSTART"][0]
            event_time_ms = _parse_ics_datetime(start_value, start_params)
            title = _unescape_ics(properties["SUMMARY"][0][1])
            uid = properties.get("UID", [({}, "")])[0][1]
            published = fetched_at_ms
            if properties.get("DTSTAMP"):
                stamp_params, stamp_value = properties["DTSTAMP"][0]
                published = _parse_ics_datetime(stamp_value, stamp_params)
            events.append({
                "title": title[:300],
                "event_type": "macro",
                "event_time_ms": event_time_ms,
                "published_at_ms": published,
                "source_event_id": _stable_event_uid(source_id, uid or f"{event_time_ms}:{title}"),
                "url": OFFICIAL_URLS[source_id],
                "severity": "high" if _HIGH_IMPACT.search(title) else "medium",
                "market_wide": True,
                "symbols": [],
            })
        except (KeyError, IndexError, ValueError, TypeError):
            # Reject malformed or imprecise calendar rows, but retain other valid events.
            continue
    return events


def parse_federal_reserve_calendar(payload, *, fetched_at_ms):
    if not isinstance(payload, dict) or not isinstance(payload.get("events"), list):
        raise ValueError("Federal Reserve calendar payload is malformed")
    events = []
    for item in payload["events"]:
        if not isinstance(item, dict):
            continue
        # The Fed JSON also contains speeches, testimony and unrelated board
        # events. Only its statistical-release calendar category is ingested.
        if str(item.get("type", "")).strip().lower() != "stat":
            continue
        try:
            title = str(item["title"]).strip()
            month = str(item["month"]).strip()
            day_values = [
                part.strip() for part in str(item["days"]).split(",")
                if part.strip()
            ]
            time_text = str(item["time"]).strip().lower().replace(".", "")
            if not title or not time_text:
                continue
            for day in day_values:
                parsed = datetime.strptime(
                    f"{month}-{int(day):02d} {time_text}",
                    "%Y-%m-%d %I:%M %p",
                ).replace(tzinfo=EASTERN)
                event_time_ms = int(parsed.timestamp() * 1000)
                events.append({
                    "title": title[:300],
                    "event_type": "macro",
                    "event_time_ms": event_time_ms,
                    "published_at_ms": fetched_at_ms,
                    "source_event_id": _stable_event_uid("fed", f"{month}:{day}:{title}"),
                    "url": FED_URL,
                    "severity": "high" if _HIGH_IMPACT.search(title) else "medium",
                    "market_wide": True,
                    "symbols": [],
                })
        except (KeyError, ValueError, TypeError, OverflowError):
            continue
    return events


def parse_fomc_calendar_html(html, *, start_ms, end_ms, published_at_ms):
    """Parse official FOMC calendar; policy statement assumed 2 p.m. ET day two."""
    if not isinstance(html, str) or len(html) > MAX_FEED_BYTES:
        raise ValueError("FOMC calendar HTML is invalid or oversized")
    text = re.sub(r"<[^>]+>", " ", html)
    if "Federal Open Market Committee" not in text or "Meeting calendars" not in text:
        raise ValueError("official FOMC calendar marker is missing")
    text = re.sub(r"\s+", " ", text)
    text = text.replace("&ndash;", "-").replace("&mdash;", "-")
    month_names = (
        "January", "February", "March", "April", "May", "June",
        "July", "August", "September", "October", "November", "December",
    )
    events = []
    start_year = datetime.fromtimestamp(start_ms / 1000, UTC).year
    end_year = datetime.fromtimestamp(end_ms / 1000, UTC).year
    for year in range(start_year, end_year + 1):
        section_match = re.search(
            rf"{year} FOMC Meetings(.*?)(?:Note:|Last Update:|$)",
            text, re.IGNORECASE,
        )
        if not section_match:
            continue
        section = section_match.group(1)
        pattern = re.compile(
            r"\b(" + "|".join(month_names) + r")\s+(\d{1,2})\s*-\s*(\d{1,2})\s*\*?",
            re.IGNORECASE,
        )
        matches = list(pattern.finditer(section))
        for index, match in enumerate(matches):
            following = section[match.end():matches[index + 1].start() if index + 1 < len(matches) else len(section)]
            if "strategy meeting" in following.lower():
                continue
            month = datetime.strptime(match.group(1), "%B").month
            decision_day = int(match.group(3))
            try:
                scheduled = datetime(
                    year, month, decision_day, 14, 0, tzinfo=EASTERN
                )
            except ValueError:
                continue
            event_time_ms = int(scheduled.timestamp() * 1000)
            if start_ms <= event_time_ms <= end_ms:
                events.append({
                    "title": "FOMC monetary policy statement (scheduled; subject to change)",
                    "event_type": "macro",
                    "event_time_ms": event_time_ms,
                    "published_at_ms": published_at_ms,
                    "source_event_id": f"fomc:{year}:{month:02d}:{decision_day:02d}",
                    "url": FOMC_URL,
                    "severity": "critical",
                    "market_wide": True,
                    "symbols": [],
                })
    return events


def _fetch_text(url, *, opener=urlopen, timeout=15):
    if url not in {BLS_URL, BEA_URL, FOMC_URL}:
        raise ValueError("calendar URL is not allowlisted")
    request = Request(url, headers={"User-Agent": "binance-ai-trader-research/1.0"})
    with opener(request, timeout=timeout) as response:
        payload = response.read(MAX_FEED_BYTES + 1)
    if len(payload) > MAX_FEED_BYTES:
        raise ValueError("calendar feed exceeds size limit")
    return payload.decode("utf-8-sig")


def fetch_official_macro_events(
    *, start_ms, end_ms, now_ms=None, fetch_text=_fetch_text,
    fetch_json=None,
):
    """Fetch three official calendars; incomplete snapshots are never success."""
    for value, name in ((start_ms, "start_ms"), (end_ms, "end_ms")):
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f"{name} must be a non-negative integer")
    if end_ms < start_ms:
        raise ValueError("end_ms precedes start_ms")
    now_ms = int(datetime.now(UTC).timestamp() * 1000) if now_ms is None else now_ms
    if isinstance(now_ms, bool) or not isinstance(now_ms, int) or now_ms < 0:
        raise ValueError("now_ms is invalid")
    if fetch_json is None:
        from backend.market_data.http_client import request_json
        def fetch_json(url):
            return request_json(url, timeout=15, opener=urlopen)
    source_results = {}
    raw_by_source = {}
    for source_id, url in OFFICIAL_URLS.items():
        try:
            if source_id == "federal_reserve":
                payload = fetch_json(url)
                raw = parse_federal_reserve_calendar(payload, fetched_at_ms=now_ms)
                fomc_html = fetch_text(FOMC_URL)
                raw.extend(parse_fomc_calendar_html(
                    fomc_html, start_ms=start_ms, end_ms=end_ms,
                    published_at_ms=now_ms,
                ))
            else:
                feed = fetch_text(url)
                raw = parse_ics_events(feed, source_id=source_id, fetched_at_ms=now_ms)
            normalized = [
                normalize_official_event(source_id, event)
                for event in raw
                if start_ms <= event["event_time_ms"] <= end_ms
            ]
            raw_by_source[source_id] = normalized
            source_results[source_id] = {
                "status": "success", "event_count": len(normalized)
            }
        except Exception as error:
            source_results[source_id] = {
                "status": "error", "error": str(error)[:300]
            }
    events = [
        event for source_events in raw_by_source.values()
        for event in source_events
    ]
    events.sort(key=lambda item: (item["event_time_ms"], item["source"], item["event_id"]))
    complete = all(item["status"] == "success" for item in source_results.values())
    return {
        "status": "success" if complete else "incomplete",
        "snapshot_complete": complete,
        "generated_at_ms": now_ms,
        "start_ms": start_ms,
        "end_ms": end_ms,
        "source_results": source_results,
        "events": events,
        "entry_filter_eligible": complete,
        "execution_enabled": False,
    }



def refresh_market_event_filter(
    risk_filter, *, start_ms, end_ms, now_ms=None,
    fetch_text=_fetch_text, fetch_json=None,
):
    """Replace the risk filter snapshot only when every official source succeeds.

    Any source failure clears the prior snapshot, causing the existing market
    event filter to fail closed for new entries until a complete refresh.
    """
    from backend.risk.market_event_filter import MarketEventRiskFilter

    if not isinstance(risk_filter, MarketEventRiskFilter):
        raise ValueError("risk_filter must be a MarketEventRiskFilter")
    now_ms = int(datetime.now(UTC).timestamp() * 1000) if now_ms is None else now_ms
    snapshot = fetch_official_macro_events(
        start_ms=start_ms,
        end_ms=end_ms,
        now_ms=now_ms,
        fetch_text=fetch_text,
        fetch_json=fetch_json,
    )
    if not snapshot["snapshot_complete"]:
        risk_filter.clear()
        return {
            "status": "blocked",
            "reason": "one or more official macro calendar sources failed",
            "source_results": snapshot["source_results"],
            "entry_filter_status": risk_filter.status(),
        }
    payloads = [
        to_market_event_filter_payload(event)
        for event in snapshot["events"]
    ]
    try:
        status = risk_filter.replace_events(payloads, updated_at_ms=now_ms)
    except (ValueError, TypeError):
        risk_filter.clear()
        return {
            "status": "blocked",
            "reason": "official event snapshot failed risk-filter validation",
            "source_results": snapshot["source_results"],
            "entry_filter_status": risk_filter.status(),
        }
    return {
        "status": "success",
        "source_results": snapshot["source_results"],
        "event_count": len(payloads),
        "entry_filter_status": status,
    }
