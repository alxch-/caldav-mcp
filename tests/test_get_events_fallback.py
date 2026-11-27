"""Synthetic tests for the SabreDAV recurrence expansion fallback."""

from datetime import datetime, timezone
from unittest.mock import Mock, call

import pytest
from caldav import Event
from caldav.lib.error import ReportError

from mcp_caldav.client import CalDAVClient

START = datetime(2030, 1, 1, tzinfo=timezone.utc)
END = datetime(2030, 1, 5, tzinfo=timezone.utc)
SABRE_EXCEPTION = r"Sabre\VObject\ParseException"
SABRE_MESSAGE = "This parser only supports VCARD and VCALENDAR files"


def _report_error(status=500, exception=SABRE_EXCEPTION, message=SABRE_MESSAGE):
    body = (
        '<d:error xmlns:d="DAV:" xmlns:s="http://sabredav.org/ns">'
        f"<s:exception>{exception}</s:exception><s:message>{message}</s:message>"
        "</d:error>"
    )
    # Match the payload that caldav 1.x passes to ReportError for a failed REPORT.
    return ReportError(f"{status} Synthetic error\n\n{body}")


def _event(*components):
    return Event(
        data="\r\n".join(
            ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Synthetic tests//EN"]
            + [line for component in components for line in component]
            + ["END:VCALENDAR", ""]
        )
    )


def _vevent(uid, day, *properties):
    return (
        "BEGIN:VEVENT",
        f"UID:{uid}",
        "DTSTAMP:20291201T000000Z",
        f"DTSTART:203001{day:02d}T100000Z",
        f"DTEND:203001{day:02d}T110000Z",
        *properties,
        "END:VEVENT",
    )


@pytest.fixture
def client_and_calendar():
    client = CalDAVClient("https://calendar.invalid/", "synthetic", "synthetic")
    calendar = Mock()
    client.principal = Mock()
    client.principal.calendars.return_value = [calendar]
    return client, calendar


def test_get_events_fallback_expands_rrule_and_honors_exdate(client_and_calendar):
    client, calendar = client_and_calendar
    series = _event(
        _vevent("series", 2, "RRULE:FREQ=DAILY;COUNT=5", "EXDATE:20300103T100000Z")
    )
    calendar.date_search.side_effect = [_report_error(), [series]]

    events = client.get_events(start_date=START, end_date=END)

    assert calendar.date_search.call_args_list == [
        call(start=START, end=END),
        call(start=START, end=END, expand=False),
    ]
    assert [(e["uid"], e["start"], e["end"]) for e in events] == [
        ("series", "2030-01-02T10:00:00+00:00", "2030-01-02T11:00:00+00:00"),
        ("series", "2030-01-04T10:00:00+00:00", "2030-01-04T11:00:00+00:00"),
    ]
    assert all(e["recurrence"] is None for e in events)


def test_get_events_fallback_splits_already_expanded_resource(client_and_calendar):
    client, calendar = client_and_calendar
    expanded = _event(
        _vevent("expanded", 4, "RECURRENCE-ID:20300104T100000Z", "SUMMARY:Later"),
        _vevent("expanded", 2, "RECURRENCE-ID:20300102T100000Z", "SUMMARY:Earlier"),
    )
    single = _event(_vevent("single", 3, "SUMMARY:Single"))
    calendar.date_search.side_effect = [_report_error(), [expanded, single]]

    events = client.get_events(start_date=START, end_date=END)

    assert [(e["uid"], e["title"], e["start"]) for e in events] == [
        ("expanded", "Earlier", "2030-01-02T10:00:00+00:00"),
        ("single", "Single", "2030-01-03T10:00:00+00:00"),
        ("expanded", "Later", "2030-01-04T10:00:00+00:00"),
    ]


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(
            _report_error(
                exception=r"Sabre\DAV\Exception", message="Unexpected failure"
            ),
            id="unrelated-500",
        ),
        pytest.param(_report_error(message="Invalid date"), id="wrong-message"),
        pytest.param(
            _report_error(exception=r"Sabre\DAV\Exception"), id="wrong-exception"
        ),
        pytest.param(_report_error(status=503), id="wrong-status"),
    ],
)
def test_get_events_does_not_retry_unrelated_report_errors(client_and_calendar, error):
    client, calendar = client_and_calendar
    calendar.date_search.side_effect = error

    with pytest.raises(RuntimeError, match="Failed to get events") as raised:
        client.get_events(start_date=START, end_date=END)

    assert raised.value.__cause__ is error
    calendar.date_search.assert_called_once_with(start=START, end=END)


def test_get_events_propagates_retry_error(client_and_calendar):
    client, calendar = client_and_calendar
    retry_error = _report_error(status=503, message="Synthetic retry failure")
    calendar.date_search.side_effect = [_report_error(), retry_error]

    with pytest.raises(RuntimeError, match="Synthetic retry failure") as raised:
        client.get_events(start_date=START, end_date=END)

    assert raised.value.__cause__ is retry_error
    assert calendar.date_search.call_args_list == [
        call(start=START, end=END),
        call(start=START, end=END, expand=False),
    ]
