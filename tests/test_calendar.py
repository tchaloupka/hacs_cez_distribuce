"""Offline unit tests for the ČEZ Distribuce calendar entities.

Uses lightweight dummy hub/coordinator stubs rather than a full HA runtime so
the parsing/merging logic in calendar.py can be exercised quickly.
"""
import datetime as dt

from types import SimpleNamespace

from custom_components.cez_distribuce.calendar import (
    CezCurrentSignalCalendar,
    CezOutageCalendar,
    fill_missing_days,
)


class DummyCoordinator:
    """Minimal stand-in for DataUpdateCoordinator.

    CoordinatorEntity stores the coordinator in ``__init__``; the listener
    subscription only happens later in ``async_added_to_hass`` (never called
    in these tests), so a stub with ``data`` is enough.
    """

    def __init__(self, data):
        self.data = data

    def async_add_listener(self, update_callback, context=None):
        # DataUpdateCoordinator.async_add_listener takes (callback, context)
        # and must return an unsubscribe callable.
        return lambda: None


class DummyHub(SimpleNamespace):
    pass


async def test_current_signal_calendar_merges_overlaps_and_filters_window():
    # Signals for a single day with overlaps and duplicates, all sharing one
    # signal name. The merge logic in CezCurrentSignalCalendar.async_get_events
    # should collapse them into 5 disjoint intervals.
    day = "10.10.2025"
    signals_payload = {
        "signals": [
            {"datum": day, "nazevSignalu": "NT",
             "casy": "00:00 - 05:35; 06:30 - 08:55; 09:54 - 15:16; 16:15 - 20:16; 22:10 - 23:51"},
            # Overlapping/duplicate fragments that should be merged away
            {"datum": day, "nazevSignalu": "NT",
             "casy": "01:10 - 05:11; 06:30 - 08:55; 09:54 - 15:16; 16:15 - 20:16"},
        ]
    }

    hass = SimpleNamespace()
    hass.config = SimpleNamespace(time_zone="Europe/Prague")

    # The signals coordinator stores data keyed by EAN (see CezHub._update_signals)
    hub = DummyHub(
        ean="123",
        signals_coordinator=DummyCoordinator({"123": signals_payload}),
        hass=hass,
    )

    cal = CezCurrentSignalCalendar(hub, "123")

    # Query a window that covers the whole day in UTC (calendar normalizes)
    start = dt.datetime(2025, 10, 9, 22, 0, tzinfo=dt.timezone.utc)
    end = dt.datetime(2025, 10, 11, 0, 0, tzinfo=dt.timezone.utc)

    events = await cal.async_get_events(hass, start, end)

    # Expect merged, non-duplicated intervals -> should be 5 events
    assert len(events) == 5
    # Basic sanity: all summaries are the same and within range
    for ev in events:
        assert ev.summary == "Signál NT"
        assert start <= ev.start <= end
        assert start <= ev.end <= end
        assert ev.end > ev.start


async def test_current_signal_calendar_event_returns_active_interval():
    # Build an interval that definitely covers "now" as HA sees it.
    # CezCurrentSignalCalendar.event compares against dt_util.now(), which in
    # the test runtime is UTC; the interval times are interpreted in the hub's
    # configured time zone (Europe/Prague). To stay independent of DST offsets
    # we build a wide interval spanning most of the day.
    from homeassistant.util import dt as dt_util

    now = dt_util.now()
    # Use the same calendar day the runtime "now" falls on, expressed in the
    # hub's local timezone, so the strptime("%d.%m.%Y") match works.
    ha_tz = dt_util.get_time_zone("Europe/Prague") or now.tzinfo
    now_local = now.astimezone(ha_tz)
    today = now_local.strftime("%d.%m.%Y")
    # Wide window around the current local time
    start_local = (now_local - dt.timedelta(hours=2)).time().replace(second=0, microsecond=0)
    end_local = (now_local + dt.timedelta(hours=2)).time().replace(second=0, microsecond=0)

    signals_payload = {
        "signals": [
            {"datum": today,
             "casy": f"{start_local.strftime('%H:%M')} - {end_local.strftime('%H:%M')}",
             "nazevSignalu": "A1"},
        ]
    }

    hass = SimpleNamespace()
    hass.config = SimpleNamespace(time_zone="Europe/Prague")

    # Coordinator data is keyed by EAN
    hub = DummyHub(
        ean="123",
        signals_coordinator=DummyCoordinator({"123": signals_payload}),
        hass=hass,
    )

    cal = CezCurrentSignalCalendar(hub, "123")

    ev = cal.event
    assert ev is not None
    assert ev.summary == "Signál A1"
    assert ev.start < ev.end


def _signal_calendar(signals, now, monkeypatch):
    """A CezCurrentSignalCalendar over ``signals`` with ``dt_util.now()`` pinned."""
    from homeassistant.util import dt as dt_util

    monkeypatch.setattr(dt_util, "now", lambda: now)
    hass = SimpleNamespace(config=SimpleNamespace(time_zone="Europe/Prague"))
    hub = DummyHub(ean="123", signals_coordinator=DummyCoordinator({"123": {"signals": signals}}), hass=hass)
    return CezCurrentSignalCalendar(hub, "123"), hass


PRAGUE = dt.timezone(dt.timedelta(hours=1))  # CET, the tests below use winter dates


async def test_current_signal_calendar_event_returns_next_interval_when_none_is_active(monkeypatch):
    """Between two intervals ``event`` is the upcoming one, so HA can schedule its start."""
    signals = [
        {"datum": "04.12.2026", "nazevSignalu": "NT", "casy": "00:00 - 05:56; 06:55 - 08:31"},
        {"datum": "05.12.2026", "nazevSignalu": "NT", "casy": "00:00 - 05:56"},
    ]
    now = dt.datetime(2026, 12, 4, 6, 0, tzinfo=PRAGUE)
    cal, _ = _signal_calendar(signals, now, monkeypatch)

    ev = cal.event

    assert ev.start == dt.datetime(2026, 12, 4, 6, 55, tzinfo=PRAGUE)
    assert ev.end == dt.datetime(2026, 12, 4, 8, 31, tzinfo=PRAGUE)
    assert ev.summary == "Signál NT"


async def test_current_signal_calendar_event_at_interval_end_is_the_next_one(monkeypatch):
    signals = [{"datum": "04.12.2026", "nazevSignalu": "NT", "casy": "00:00 - 05:56; 06:55 - 08:31"}]
    cal, _ = _signal_calendar(signals, dt.datetime(2026, 12, 4, 5, 56, tzinfo=PRAGUE), monkeypatch)

    assert cal.event.start == dt.datetime(2026, 12, 4, 6, 55, tzinfo=PRAGUE)


async def test_current_signal_calendar_event_after_the_last_interval_is_next_weeks_estimate(monkeypatch):
    signals = [{"datum": "04.12.2026", "nazevSignalu": "NT", "casy": "00:00 - 05:56"}]
    cal, _ = _signal_calendar(signals, dt.datetime(2026, 12, 4, 6, 0, tzinfo=PRAGUE), monkeypatch)

    ev = cal.event
    assert ev.start == dt.datetime(2026, 12, 11, 0, 0, tzinfo=PRAGUE)
    assert ev.summary == "Signál NT (odhad)"


async def test_current_signal_calendar_event_is_none_without_any_schedule(monkeypatch):
    cal, _ = _signal_calendar([], dt.datetime(2026, 12, 4, 6, 0, tzinfo=PRAGUE), monkeypatch)

    assert cal.event is None


# Friday and Saturday are known; the schedule was not downloaded since.
STALE_SIGNALS = [
    {"datum": "04.12.2026", "nazevSignalu": "NT", "casy": "00:00 - 05:56; 06:55 - 08:31"},
    {"datum": "05.12.2026", "nazevSignalu": "NT", "casy": "00:00 - 05:56; 06:55 - 09:56"},
]


def test_fill_missing_days_uses_the_last_known_same_weekday():
    filled = fill_missing_days(STALE_SIGNALS, dt.date(2026, 12, 4), dt.date(2026, 12, 12))

    by_day = {s["datum"]: s for s in filled}
    assert by_day["11.12.2026"]["casy"] == STALE_SIGNALS[0]["casy"]  # Friday from Friday
    assert by_day["12.12.2026"]["casy"] == STALE_SIGNALS[1]["casy"]  # Saturday from Saturday
    assert by_day["11.12.2026"]["odhad"] and by_day["12.12.2026"]["odhad"]
    # Downloaded days stay as they are, a weekday never seen stays empty
    assert "odhad" not in by_day["04.12.2026"]
    assert "07.12.2026" not in by_day
    assert len(filled) == 4


def test_fill_missing_days_without_any_schedule_adds_nothing():
    assert fill_missing_days([], dt.date(2026, 12, 4), dt.date(2026, 12, 12)) == []


async def test_current_signal_calendar_runs_on_an_estimate_when_schedule_ran_out(monkeypatch):
    # Friday a week after the last downloaded day
    cal, hass = _signal_calendar(STALE_SIGNALS, dt.datetime(2026, 12, 11, 7, 0, tzinfo=PRAGUE), monkeypatch)

    ev = cal.event
    assert ev.start == dt.datetime(2026, 12, 11, 6, 55, tzinfo=PRAGUE)
    assert ev.end == dt.datetime(2026, 12, 11, 8, 31, tzinfo=PRAGUE)
    assert ev.summary == "Signál NT (odhad)"

    events = await cal.async_get_events(
        hass, dt.datetime(2026, 12, 11, 0, 0, tzinfo=PRAGUE), dt.datetime(2026, 12, 11, 23, 59, tzinfo=PRAGUE))
    assert [(e.start.hour, e.end.hour, e.summary) for e in events] == [
        (0, 5, "Signál NT (odhad)"), (6, 8, "Signál NT (odhad)")]


async def test_current_signal_calendar_does_not_mark_downloaded_days(monkeypatch):
    cal, _ = _signal_calendar(STALE_SIGNALS, dt.datetime(2026, 12, 4, 7, 0, tzinfo=PRAGUE), monkeypatch)

    assert cal.event.summary == "Signál NT"


async def test_outage_calendar_parses_and_handles_midnight_cross():
    # Outage starting in the evening and ending after midnight
    outages_for_ean = [
        {
            "dateFormatted": "29.10.2025",
            "timeFormatted": "22:00 - 01:00",  # next day end
            "number": "12345",
            "sortedParts": [{"description": "Plánovaná odstávka"}],
        }
    ]

    hass = SimpleNamespace()
    hass.config = SimpleNamespace(time_zone="Europe/Prague")

    # Coordinator data is keyed by EAN (see CezHub._update_outages)
    hub = DummyHub(
        ean="123",
        outages_coordinator=DummyCoordinator({"123": outages_for_ean}),
    )

    cal = CezOutageCalendar(hub, "123")

    start = dt.datetime(2025, 10, 29, 0, 0, tzinfo=dt.timezone.utc)
    end = dt.datetime(2025, 10, 30, 23, 59, tzinfo=dt.timezone.utc)

    events = await cal.async_get_events(hass, start, end)
    assert len(events) == 1
    ev = events[0]
    assert ev.summary.startswith("Odstávka")
    assert ev.description and "Plánovaná odstávka" in ev.description
    assert start <= ev.start < ev.end <= end
