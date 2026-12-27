"""Tests for timeline related calendar events."""

import asyncio
import base64
from collections.abc import Awaitable, Callable, Generator
import datetime
import itertools
import json
import logging
import sys
import textwrap
import pathlib
from typing import cast

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestClient
import pytest
from syrupy import SnapshotAssertion

from ical.calendar import Calendar
from ical.calendar_stream import CalendarStream, EncodeOptions, IcsCalendarStream
from ical.compat import (
    CompatOptions,
    allow_partial_parse,
    enable_compat_mode,
    with_compat_options,
)
from ical.component import ComponentModel
from ical.event import Event
from ical.exceptions import CalendarFetchError, CalendarParseError
from ical.store import TodoStore
from ical.types import ExtraComponent, ExtraProperty, ExtraPropertyParameter

MAX_ITERATIONS = 30
TESTDATA_PATH = pathlib.Path("tests/testdata/")
TESTDATA_FILES = list(TESTDATA_PATH.glob("*.ics"))
TESTDATA_IDS = [x.stem for x in TESTDATA_FILES]

ICS_CONTENT = textwrap.dedent(
    """\
    BEGIN:VCALENDAR
    PRODID:-//example//1.2.3
    VERSION:2.0
    BEGIN:VEVENT
    UID:1
    DTSTART:20220724T120000
    DTEND:20220724T130000
    SUMMARY:Example Event
    END:VEVENT
    END:VCALENDAR
    """
)


AUTH_USERNAME = "caluser"
AUTH_PASSWORD = "calpassword"
EXPECTED_AUTH_HEADER = f"Basic {base64.b64encode(f'{AUTH_USERNAME}:{AUTH_PASSWORD}'.encode()).decode('ascii')}"
EXPECTED_USERNAME_ONLY_HEADER = (
    f"Basic {base64.b64encode(f'{AUTH_USERNAME}:'.encode()).decode('ascii')}"
)


async def _ics_handler(request: web.Request) -> web.Response:
    """Fake server handler that returns a fixed ics payload."""
    return web.Response(text=ICS_CONTENT, content_type="text/calendar")


async def _auth_ics_handler(request: web.Request) -> web.Response:
    """Fake server handler requiring HTTP Basic Auth to return an ics payload."""
    if request.headers.get("Authorization") != EXPECTED_AUTH_HEADER:
        return web.Response(
            status=401,
            headers={"WWW-Authenticate": 'Basic realm="Calendar"'},
        )
    return web.Response(text=ICS_CONTENT, content_type="text/calendar")


async def _auth_username_only_handler(request: web.Request) -> web.Response:
    """Fake server handler requiring HTTP Basic Auth with empty password."""
    if request.headers.get("Authorization") != EXPECTED_USERNAME_ONLY_HEADER:
        return web.Response(
            status=401,
            headers={"WWW-Authenticate": 'Basic realm="Calendar"'},
        )
    return web.Response(text=ICS_CONTENT, content_type="text/calendar")


async def _header_ics_handler(request: web.Request) -> web.Response:
    """Fake server handler requiring a custom header."""
    if request.headers.get("X-Calendar-Token") != "secret":
        return web.Response(status=401)
    return web.Response(text=ICS_CONTENT, content_type="text/calendar")


async def _auth_header_ics_handler(request: web.Request) -> web.Response:
    """Fake server handler requiring both HTTP Basic Auth and a custom header."""
    if (
        request.headers.get("Authorization") != EXPECTED_AUTH_HEADER
        or request.headers.get("X-Calendar-Token") != "secret"
    ):
        return web.Response(
            status=401,
            headers={"WWW-Authenticate": 'Basic realm="Calendar"'},
        )
    return web.Response(text=ICS_CONTENT, content_type="text/calendar")


async def _slow_ics_handler(request: web.Request) -> web.Response:
    """Fake server handler that responds after a delay."""
    await asyncio.sleep(0.3)
    return web.Response(text=ICS_CONTENT, content_type="text/calendar")


@pytest.fixture(name="ics_client")
async def mock_ics_client(
    aiohttp_client: Callable[[web.Application], Awaitable[TestClient]],
) -> TestClient:
    """Fixture that fakes a remote server serving an ics file (no real network)."""
    app = web.Application()
    app.router.add_get("/calendar.ics", _ics_handler)
    app.router.add_get("/auth/calendar.ics", _auth_ics_handler)
    app.router.add_get("/auth/token-only.ics", _auth_username_only_handler)
    app.router.add_get("/headers/calendar.ics", _header_ics_handler)
    app.router.add_get("/auth-headers/calendar.ics", _auth_header_ics_handler)
    app.router.add_get("/slow/calendar.ics", _slow_ics_handler)
    return await aiohttp_client(app)


def test_empty_ics(mock_prodid: Generator[None, None, None]) -> None:
    """Test serialization of an empty ics file."""
    calendar = IcsCalendarStream.calendar_from_ics("")
    ics = IcsCalendarStream.calendar_to_ics(calendar)
    assert ics == textwrap.dedent(
        """\
            BEGIN:VCALENDAR
            PRODID:-//example//1.2.3
            VERSION:2.0
            END:VCALENDAR"""
    )

    calendar.prodid = "-//example//1.2.4"
    ics = IcsCalendarStream.calendar_to_ics(calendar)
    assert ics == textwrap.dedent(
        """\
            BEGIN:VCALENDAR
            PRODID:-//example//1.2.4
            VERSION:2.0
            END:VCALENDAR"""
    )


@pytest.mark.parametrize("filename", TESTDATA_FILES, ids=TESTDATA_IDS)
def test_parse(
    filename: pathlib.Path, snapshot: SnapshotAssertion, json_encoder: json.JSONEncoder
) -> None:
    """Fixture to read golden file and compare to golden output."""
    cal = CalendarStream.from_ics(filename.read_text(encoding="utf-8"))
    data = json.loads(cal.model_dump_json(exclude_unset=True, exclude_none=True))
    assert snapshot == data

    # Re-parse the data object to verify we get the original data values
    # back. This effectively confirms that all fields can be parsed from the
    # python native format in addition to rfc5545.
    cal_reparsed = CalendarStream.model_validate(data)
    data_reparsed = json.loads(
        cal_reparsed.model_dump_json(exclude_unset=True, exclude_none=True)
    )
    assert data_reparsed == data


@pytest.mark.parametrize("filename", TESTDATA_FILES, ids=TESTDATA_IDS)
def test_serialize(filename: pathlib.Path, snapshot: SnapshotAssertion) -> None:
    """Fixture to read golden file and compare to golden output."""
    with filename.open() as f:
        cal = IcsCalendarStream.from_ics(f.read())
    assert cal.ics() == snapshot


@pytest.mark.parametrize("filename", TESTDATA_FILES, ids=TESTDATA_IDS)
def test_timeline_iteration(filename: pathlib.Path) -> None:
    """Fixture to ensure all calendar events are valid and support iteration."""
    with filename.open() as f:
        cal = IcsCalendarStream.from_ics(f.read())
    for calendar in cal.calendars:
        # Iterate over the timeline to ensure events are valid. There is a max
        # to handle recurring events that may repeat forever.
        for event in itertools.islice(calendar.timeline, MAX_ITERATIONS):
            assert event is not None


@pytest.mark.parametrize("filename", TESTDATA_FILES, ids=TESTDATA_IDS)
def test_todo_list_iteration(filename: pathlib.Path) -> None:
    """Fixture to read golden file and compare to golden output."""
    cal = CalendarStream.from_ics(filename.read_text(encoding="utf-8"))
    if not cal.calendars:
        return
    calendar = cal.calendars[0]
    tl = TodoStore(calendar).todo_list()
    for todo in itertools.islice(tl, MAX_ITERATIONS):
        assert todo is not None


@pytest.mark.parametrize(
    "content",
    [
        textwrap.dedent(
            """\
            invalid
            """
        ),
        textwrap.dedent(
            """\
            BEGIN:VCALENDAR
            VERSION:\x007
            END:VCALENDAR
            """
        ),
        textwrap.dedent(
            """\
            BEGIN:VCALENDAR
            PROD\uc27fID://example
            END:VCALENDAR
            """
        ),
        textwrap.dedent(
            """\
            BEGIN:VCALENDAR
            ATTENDEE;MEM\x007ER="mailto:DEV-GROUP@example.com":mailto:joecool@example.com
            END:VCALENDAR
            """
        ),
        textwrap.dedent(
            """\
            BEGIN:VCALENDAR
            ATTENDEE;MEMBER="mailto:DEV-GROUP\x00example.com":mailto:joecool@example.com
            END:VCALENDAR
            """
        ),
    ],
    ids=[
        "invalid",
        "control-char-value",
        "control-char-name",
        "control-param-name",
        "control-param-value",
    ],
)
def test_invalid_ics(content: str) -> None:
    """Test parsing failures for ics content.

    These are tested here so we can add escape sequences. Most other invalid
    encodings are tested in the yaml testdata/ files.
    """
    with pytest.raises(
        CalendarParseError,
        match=r"^Calendar contents are not valid ICS format, see the detailed_error for more information \(line \d+\)$",
    ) as exc_info:
        IcsCalendarStream.calendar_from_ics(content)
    assert exc_info.value.line_number in (1, 2)


def test_component_failure() -> None:
    with pytest.raises(
        CalendarParseError,
        match=r"^The calendar is not valid: Failed to parse EVENT component: Value error, Unexpected dtstart value '2022-07-24 12:00:00' was datetime but dtend value '2022-07-24' was not datetime$",
    ):
        IcsCalendarStream.calendar_from_ics(
            textwrap.dedent(
                """\
                BEGIN:VCALENDAR
                PRODID:-//example//1.2.3
                VERSION:2.0
                BEGIN:VEVENT
                DTSTART:20220724T120000
                DTEND:20220724
                END:VEVENT
                END:VCALENDAR
            """
            )
        )


def test_multiple_calendars() -> None:
    with pytest.raises(CalendarParseError, match="more than one calendar"):
        IcsCalendarStream.calendar_from_ics(
            textwrap.dedent(
                """\
                BEGIN:VCALENDAR
                PRODID:-//example//1.2.3
                VERSION:2.0
                END:VCALENDAR
                BEGIN:VCALENDAR
                PRODID:-//example//1.2.3
                VERSION:2.0
                END:VCALENDAR
            """
            )
        )


async def test_from_url(ics_client: TestClient) -> None:
    """Test fetching and parsing an ics file over http, without a shared session.

    This exercises the code path where `from_url` creates and closes its own
    `aiohttp.ClientSession`. The "remote" server is a local, in-process
    aiohttp test server (no real network traffic).
    """
    url = str(ics_client.make_url("/calendar.ics"))
    stream = await CalendarStream.from_url(url)
    assert len(stream.calendars) == 1
    assert [event.summary for event in stream.calendars[0].events] == ["Example Event"]


async def test_from_url_with_shared_session(ics_client: TestClient) -> None:
    """Test fetching an ics file over http, reusing a caller-provided session."""
    stream = await CalendarStream.from_url(
        "/calendar.ics", session=cast(aiohttp.ClientSession, ics_client)
    )
    assert len(stream.calendars) == 1
    assert stream.calendars[0].events[0].summary == "Example Event"


async def test_calendar_from_url(ics_client: TestClient) -> None:
    """Test the async convenience method that returns a single calendar."""
    calendar = await IcsCalendarStream.calendar_from_url(
        "/calendar.ics", session=cast(aiohttp.ClientSession, ics_client)
    )
    assert calendar.events[0].summary == "Example Event"


async def test_from_url_http_error(
    aiohttp_client: Callable[[web.Application], Awaitable[TestClient]],
) -> None:
    """Test that a non-2xx response is surfaced as a CalendarFetchError."""

    async def not_found_handler(request: web.Request) -> web.Response:
        return web.Response(status=404)

    app = web.Application()
    app.router.add_get("/missing.ics", not_found_handler)
    client = await aiohttp_client(app)

    with pytest.raises(CalendarFetchError, match="Failed to fetch calendar"):
        await CalendarStream.from_url(
            "/missing.ics", session=cast(aiohttp.ClientSession, client)
        )


async def test_from_url_missing_optional_dependency(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test the error raised when the optional `ical[async]` extra is missing."""
    monkeypatch.setitem(sys.modules, "aiohttp", None)

    with pytest.raises(ImportError, match=r"ical\[async\]"):
        await CalendarStream.from_url("https://example.com/calendar.ics")


async def test_from_url_with_basic_auth(ics_client: TestClient) -> None:
    """Test fetching an authenticated ics feed with a newly created session."""
    url = str(ics_client.make_url("/auth/calendar.ics"))
    stream = await CalendarStream.from_url(
        url,
        username=AUTH_USERNAME,
        password=AUTH_PASSWORD,
    )
    assert len(stream.calendars) == 1
    assert [event.summary for event in stream.calendars[0].events] == ["Example Event"]


async def test_from_url_with_basic_auth_shared_session(
    ics_client: TestClient,
) -> None:
    """Test fetching an authenticated ics feed reusing a shared session."""
    stream = await CalendarStream.from_url(
        "/auth/calendar.ics",
        session=cast(aiohttp.ClientSession, ics_client),
        username=AUTH_USERNAME,
        password=AUTH_PASSWORD,
    )
    assert len(stream.calendars) == 1
    assert stream.calendars[0].events[0].summary == "Example Event"


async def test_calendar_from_url_with_basic_auth(ics_client: TestClient) -> None:
    """Test `calendar_from_url` forwarding HTTP Basic Authentication credentials."""
    calendar = await IcsCalendarStream.calendar_from_url(
        "/auth/calendar.ics",
        session=cast(aiohttp.ClientSession, ics_client),
        username=AUTH_USERNAME,
        password=AUTH_PASSWORD,
    )
    assert calendar.events[0].summary == "Example Event"


async def test_from_url_with_username_only(ics_client: TestClient) -> None:
    """Test HTTP Basic Authentication when only username is provided."""
    stream = await CalendarStream.from_url(
        "/auth/token-only.ics",
        session=cast(aiohttp.ClientSession, ics_client),
        username=AUTH_USERNAME,
    )
    assert len(stream.calendars) == 1
    assert stream.calendars[0].events[0].summary == "Example Event"


@pytest.mark.parametrize(
    ("username", "password"),
    [
        (None, None),
        (AUTH_USERNAME, "wrong-password"),
        ("wrong-user", AUTH_PASSWORD),
    ],
    ids=["missing-credentials", "wrong-password", "wrong-username"],
)
async def test_from_url_unauthorized(
    ics_client: TestClient,
    username: str | None,
    password: str | None,
) -> None:
    """Test missing or invalid credentials raise CalendarFetchError on HTTP 401."""
    with pytest.raises(CalendarFetchError, match="Failed to fetch calendar"):
        await CalendarStream.from_url(
            "/auth/calendar.ics",
            session=cast(aiohttp.ClientSession, ics_client),
            username=username,
            password=password,
        )


async def test_from_url_password_without_username() -> None:
    """Test passing password without username raises ValueError."""
    with pytest.raises(ValueError, match="username must be provided"):
        await CalendarStream.from_url(
            "https://example.com/calendar.ics",
            password=AUTH_PASSWORD,
        )


async def test_from_url_colon_in_username() -> None:
    """Test username containing a colon raises ValueError."""
    with pytest.raises(ValueError, match=r"':'|\":\""):
        await CalendarStream.from_url(
            "https://example.com/calendar.ics",
            username="bad:user",
            password=AUTH_PASSWORD,
        )


async def test_from_url_with_headers(ics_client: TestClient) -> None:
    """Test fetching an ics feed with custom HTTP headers."""
    stream = await CalendarStream.from_url(
        "/headers/calendar.ics",
        session=cast(aiohttp.ClientSession, ics_client),
        headers={"X-Calendar-Token": "secret"},
    )
    assert stream.calendars[0].events[0].summary == "Example Event"


async def test_from_url_with_basic_auth_and_headers(ics_client: TestClient) -> None:
    """Test HTTP Basic Auth and custom headers are sent together."""
    stream = await CalendarStream.from_url(
        "/auth-headers/calendar.ics",
        session=cast(aiohttp.ClientSession, ics_client),
        username=AUTH_USERNAME,
        password=AUTH_PASSWORD,
        headers={"X-Calendar-Token": "secret"},
    )
    assert stream.calendars[0].events[0].summary == "Example Event"


@pytest.mark.parametrize(
    "timeout",
    [0.05, aiohttp.ClientTimeout(total=0.05)],
    ids=["seconds", "client-timeout"],
)
async def test_from_url_timeout(
    ics_client: TestClient, timeout: float | aiohttp.ClientTimeout
) -> None:
    """Test that a request exceeding the timeout raises CalendarFetchError."""
    with pytest.raises(CalendarFetchError, match="Failed to fetch calendar"):
        await CalendarStream.from_url(
            "/slow/calendar.ics",
            session=cast(aiohttp.ClientSession, ics_client),
            timeout=timeout,
        )


async def test_from_url_max_bytes_exceeded(ics_client: TestClient) -> None:
    """Test that a response larger than max_bytes raises CalendarParseError."""
    with pytest.raises(CalendarParseError, match="exceeds the maximum size"):
        await CalendarStream.from_url(
            "/calendar.ics",
            session=cast(aiohttp.ClientSession, ics_client),
            max_bytes=len(ICS_CONTENT.encode()) - 1,
        )


async def test_from_url_max_bytes_allows_exact_size(ics_client: TestClient) -> None:
    """Test that max_bytes accepts a response of exactly the allowed size."""
    url = str(ics_client.make_url("/calendar.ics"))
    stream = await CalendarStream.from_url(url, max_bytes=len(ICS_CONTENT.encode()))
    assert stream.calendars[0].events[0].summary == "Example Event"


async def test_calendar_from_url_forwards_options(ics_client: TestClient) -> None:
    """Test calendar_from_url forwards timeout, headers, and max_bytes."""
    calendar = await IcsCalendarStream.calendar_from_url(
        "/headers/calendar.ics",
        session=cast(aiohttp.ClientSession, ics_client),
        timeout=5,
        headers={"X-Calendar-Token": "secret"},
        max_bytes=len(ICS_CONTENT.encode()),
    )
    assert calendar.events[0].summary == "Example Event"


def test_calendar_to_ics_crlf_option() -> None:
    """Verify EncodeOptions(crlf=True) emits CRLF delimiters while default remains LF."""
    calendar = Calendar()
    calendar.events.append(
        Event(
            summary="CRLF test",
            dtstart=datetime.date(2025, 5, 1),
            dtend=datetime.date(2025, 5, 2),
        )
    )

    default_ics = IcsCalendarStream.calendar_to_ics(calendar)
    assert "\r\n" not in default_ics

    crlf_ics = IcsCalendarStream.calendar_to_ics(
        calendar, options=EncodeOptions(crlf=True)
    )
    assert crlf_ics.endswith("\r\n")
    assert "\n" not in crlf_ics.replace("\r\n", "")
    assert crlf_ics == default_ics.replace("\n", "\r\n") + "\r\n"
    reparsed = IcsCalendarStream.calendar_from_ics(crlf_ics)
    assert reparsed.events[0].summary == "CRLF test"


def test_calendar_stream_ics_crlf_empty() -> None:
    """Verify empty CalendarStream.ics(options=EncodeOptions(crlf=True)) returns empty."""
    assert CalendarStream().ics(options=EncodeOptions(crlf=True)) == ""


def test_calendar_stream_ics_crlf_multi_calendar() -> None:
    """Verify multi-calendar CalendarStream.ics with crlf=True joins with single CRLFs."""
    stream = CalendarStream(vcalendar=[Calendar(), Calendar()])
    crlf_ics = stream.ics(options=EncodeOptions(crlf=True))
    assert crlf_ics.endswith("\r\n")
    assert "END:VCALENDAR\r\nBEGIN:VCALENDAR\r\n" in crlf_ics
    assert "\r\n\r\n" not in crlf_ics
    assert len(CalendarStream.from_ics(crlf_ics).calendars) == 2


def test_parse_error_reports_uid_for_invalid_event() -> None:
    """Validation error on a VEVENT includes its UID in message and attribute."""
    ics = (
        "BEGIN:VCALENDAR\n"
        "PRODID:-//example//1.2.3\n"
        "VERSION:2.0\n"
        "BEGIN:VEVENT\n"
        "UID:good-1\n"
        "DTSTART:20260501T090000Z\n"
        "DTEND:20260501T100000Z\n"
        "END:VEVENT\n"
        "BEGIN:VEVENT\n"
        "UID:abc-123\n"
        "DTSTART:NOT-A-DATE\n"
        "DTEND:20260501T100000Z\n"
        "END:VEVENT\n"
        "END:VCALENDAR\n"
    )
    with pytest.raises(CalendarParseError) as exc_info:
        IcsCalendarStream.calendar_from_ics(ics)
    assert exc_info.value.uid == "abc-123"
    assert "(uid=abc-123)" in str(exc_info.value)


def test_parse_error_reports_uid_for_invalid_vtodo_dtstart() -> None:
    """Malformed VTODO DTSTART still raises CalendarParseError with UID."""
    ics = (
        "BEGIN:VCALENDAR\n"
        "PRODID:-//example//1.2.3\n"
        "VERSION:2.0\n"
        "BEGIN:VTODO\n"
        "UID:todo-42\n"
        "DTSTART:NOT-A-DATE\n"
        "END:VTODO\n"
        "END:VCALENDAR\n"
    )
    with pytest.raises(CalendarParseError) as exc_info:
        IcsCalendarStream.calendar_from_ics(ics)
    assert exc_info.value.uid == "todo-42"
    assert "(uid=todo-42)" in str(exc_info.value)


def test_direct_model_error_includes_uid() -> None:
    """Direct Event construction error includes UID context."""
    with pytest.raises(CalendarParseError) as exc_info:
        Event(
            uid="direct-1",
            dtstart=datetime.datetime(2026, 5, 1, 9, 0),
            dtend=datetime.date(2026, 5, 2),
        )
    assert exc_info.value.uid == "direct-1"
    assert exc_info.value.line_number is None
    assert "(uid=direct-1)" in str(exc_info.value)


@pytest.mark.parametrize(
    ("bad_component", "expected_log"),
    [
        pytest.param(
            "BEGIN:VEVENT\n"
            "UID:bad-event-dtstart\n"
            "DTSTART:NOT-A-DATE\n"
            "DTEND:20260501T100000Z\n"
            "END:VEVENT\n",
            "Skipping invalid VEVENT component (uid=bad-event-dtstart)",
            id="vevent-bad-dtstart",
        ),
        pytest.param(
            "BEGIN:VEVENT\nDTSTART:NOT-A-DATE\nDTEND:20260501T100000Z\nEND:VEVENT\n",
            "Skipping invalid VEVENT component:",
            id="vevent-missing-uid",
        ),
        pytest.param(
            "BEGIN:VEVENT\n"
            "UID:bad-event-until\n"
            "DTSTART:20260501T090000\n"
            "DTEND:20260501T100000\n"
            "RRULE:FREQ=DAILY;UNTIL=20260510T090000Z\n"
            "END:VEVENT\n",
            "Skipping invalid VEVENT component (uid=bad-event-until)",
            id="vevent-floating-dtstart-utc-until",
        ),
        pytest.param(
            "BEGIN:VEVENT\n"
            "UID:bad-event-rrule\n"
            "DTSTART:20260501T090000Z\n"
            "DTEND:20260501T100000Z\n"
            "RRULE:FREQ=BOGUS\n"
            "END:VEVENT\n",
            "Skipping invalid VEVENT component (uid=bad-event-rrule)",
            id="vevent-bad-rrule",
        ),
        pytest.param(
            "BEGIN:VTODO\nUID:bad-todo\nDTSTART:NOT-A-DATE\nEND:VTODO\n",
            "Skipping invalid VTODO component (uid=bad-todo)",
            id="vtodo-bad-dtstart",
        ),
        pytest.param(
            "BEGIN:VJOURNAL\nUID:bad-journal\nDTSTART:NOT-A-DATE\nEND:VJOURNAL\n",
            "Skipping invalid VJOURNAL component (uid=bad-journal)",
            id="vjournal-bad-dtstart",
        ),
        pytest.param(
            "BEGIN:VFREEBUSY\nUID:bad-fb\nDTSTART:20260501T090000\nEND:VFREEBUSY\n",
            "Skipping invalid VFREEBUSY component (uid=bad-fb)",
            id="vfreebusy-non-utc",
        ),
    ],
)
def test_allow_partial_parse_isolates_component_failures(
    bad_component: str,
    expected_log: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Malformed top-level components are skipped and logged while siblings survive."""
    ics = (
        "BEGIN:VCALENDAR\n"
        "PRODID:-//example//1.2.3\n"
        "VERSION:2.0\n"
        f"{bad_component}"
        "BEGIN:VEVENT\n"
        "UID:good-event\n"
        "DTSTART:20260502T090000Z\n"
        "DTEND:20260502T100000Z\n"
        "SUMMARY:Surviving Event\n"
        "END:VEVENT\n"
        "END:VCALENDAR\n"
    )
    # Strict default still raises CalendarParseError.
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)

    with caplog.at_level(logging.WARNING), allow_partial_parse():
        calendar = IcsCalendarStream.calendar_from_ics(ics)
    assert [e.summary for e in calendar.timeline] == ["Surviving Event"]
    assert expected_log in caplog.text


def test_allow_partial_parse_isolates_overflow_error(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Date/timezone OverflowError inside one VEVENT is skipped rather than crashing."""
    ics = (
        "BEGIN:VCALENDAR\n"
        "PRODID:-//example//1.2.3\n"
        "VERSION:2.0\n"
        "BEGIN:VEVENT\n"
        "UID:bad-overflow\n"
        "DTSTART;TZID=Asia/Tokyo:00010101T000000\n"
        "DTEND;TZID=Asia/Tokyo:00010101T010000\n"
        "END:VEVENT\n"
        "BEGIN:VEVENT\n"
        "UID:good-event\n"
        "DTSTART:20260502T090000Z\n"
        "DTEND:20260502T100000Z\n"
        "SUMMARY:Surviving Event\n"
        "END:VEVENT\n"
        "END:VCALENDAR\n"
    )
    with caplog.at_level(logging.WARNING), allow_partial_parse():
        calendar = IcsCalendarStream.calendar_from_ics(ics)
    assert [e.summary for e in calendar.timeline] == ["Surviving Event"]
    assert "Skipping invalid VEVENT component (uid=bad-overflow)" in caplog.text


def test_allow_partial_parse_drops_invalid_valarm_and_keeps_event(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A malformed VALARM is dropped while its enclosing VEVENT and valid alarms survive."""
    ics = (
        "BEGIN:VCALENDAR\n"
        "PRODID:-//example//1.2.3\n"
        "VERSION:2.0\n"
        "BEGIN:VEVENT\n"
        "UID:event-with-alarms\n"
        "DTSTART:20260501T090000Z\n"
        "DTEND:20260501T100000Z\n"
        "SUMMARY:Important Meeting\n"
        "BEGIN:VALARM\n"
        "ACTION:DISPLAY\n"
        "TRIGGER:-PT15M\n"
        "END:VALARM\n"
        "BEGIN:VALARM\n"
        "UID:alarm-bad-param\n"
        "ACTION:DISPLAY\n"
        "DESCRIPTION:Broken trigger\n"
        "TRIGGER;RELATED=START,END:-PT5M\n"
        "END:VALARM\n"
        "BEGIN:VALARM\n"
        "ACTION:DISPLAY\n"
        "DESCRIPTION:Good reminder\n"
        "TRIGGER:-PT10M\n"
        "END:VALARM\n"
        "END:VEVENT\n"
        "END:VCALENDAR\n"
    )
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)

    with caplog.at_level(logging.WARNING), allow_partial_parse():
        calendar = IcsCalendarStream.calendar_from_ics(ics)
    assert [e.summary for e in calendar.timeline] == ["Important Meeting"]
    assert [a.description for a in calendar.events[0].alarm] == ["Good reminder"]
    assert "Skipping invalid VALARM component:" in caplog.text
    assert "Skipping invalid VALARM component (uid=alarm-bad-param)" in caplog.text


def test_allow_partial_parse_drops_invalid_valarm_and_keeps_todo(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A malformed VALARM inside a VTODO is dropped while the VTODO survives."""
    ics = (
        "BEGIN:VCALENDAR\n"
        "PRODID:-//example//1.2.3\n"
        "VERSION:2.0\n"
        "BEGIN:VTODO\n"
        "UID:todo-with-alarm\n"
        "SUMMARY:Buy Milk\n"
        "BEGIN:VALARM\n"
        "ACTION:DISPLAY\n"
        "TRIGGER:-PT15M\n"
        "END:VALARM\n"
        "END:VTODO\n"
        "END:VCALENDAR\n"
    )
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)

    with caplog.at_level(logging.WARNING), allow_partial_parse():
        calendar = IcsCalendarStream.calendar_from_ics(ics)
    assert [t.summary for t in calendar.todos] == ["Buy Milk"]
    assert calendar.todos[0].alarms == []
    assert "Skipping invalid VALARM component:" in caplog.text


def test_allow_partial_parse_malformed_vtimezone_falls_back_to_iana(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Broken VTIMEZONE is skipped; IANA TZID falls back while custom TZID fails."""
    ics = (
        "BEGIN:VCALENDAR\n"
        "PRODID:-//example//1.2.3\n"
        "VERSION:2.0\n"
        "BEGIN:VTIMEZONE\n"
        "TZID:America/Chicago\n"
        "END:VTIMEZONE\n"
        "BEGIN:VTIMEZONE\n"
        "TZID:Custom/Broken\n"
        "END:VTIMEZONE\n"
        "BEGIN:VEVENT\n"
        "UID:iana-event\n"
        "DTSTART;TZID=America/Chicago:20260501T090000\n"
        "DTEND;TZID=America/Chicago:20260501T100000\n"
        "SUMMARY:Chicago Event\n"
        "END:VEVENT\n"
        "BEGIN:VEVENT\n"
        "UID:custom-broken-event\n"
        "DTSTART;TZID=Custom/Broken:20260501T090000\n"
        "DTEND;TZID=Custom/Broken:20260501T100000\n"
        "SUMMARY:Unresolvable Event\n"
        "END:VEVENT\n"
        "END:VCALENDAR\n"
    )
    with caplog.at_level(logging.WARNING), allow_partial_parse():
        calendar = IcsCalendarStream.calendar_from_ics(ics)
    assert [e.summary for e in calendar.timeline] == ["Chicago Event"]
    dtstart = calendar.events[0].dtstart
    assert isinstance(dtstart, datetime.datetime)
    assert str(dtstart.tzinfo) == "America/Chicago"
    assert "Skipping invalid VTIMEZONE component (tzid=America/Chicago)" in caplog.text
    assert "Skipping invalid VTIMEZONE component (tzid=Custom/Broken)" in caplog.text
    assert "Skipping invalid VEVENT component (uid=custom-broken-event)" in caplog.text


def test_allow_partial_parse_valid_custom_vtimezone_with_x_wr_timezone() -> None:
    """Valid custom VTIMEZONE resolves via X-WR-TIMEZONE alongside skipped events."""
    ics = (
        "BEGIN:VCALENDAR\n"
        "PRODID:-//example//1.2.3\n"
        "VERSION:2.0\n"
        "X-WR-TIMEZONE:Custom/MyZone\n"
        "BEGIN:VTIMEZONE\n"
        "TZID:Custom/MyZone\n"
        "BEGIN:STANDARD\n"
        "DTSTART:19701101T020000\n"
        "TZOFFSETFROM:+0300\n"
        "TZOFFSETTO:+0200\n"
        "END:STANDARD\n"
        "END:VTIMEZONE\n"
        "BEGIN:VEVENT\n"
        "UID:custom-tz-event\n"
        "DTSTART:20260501T090000\n"
        "DTEND:20260501T100000\n"
        "SUMMARY:Custom Zone Event\n"
        "END:VEVENT\n"
        "BEGIN:VEVENT\n"
        "UID:bad-event\n"
        "DTSTART:NOT-A-DATE\n"
        "END:VEVENT\n"
        "END:VCALENDAR\n"
    )
    with allow_partial_parse():
        cal = IcsCalendarStream.calendar_from_ics(ics)
    assert [tz.tz_id for tz in cal.timezones] == ["Custom/MyZone"]
    assert [e.summary for e in cal.timeline] == ["Custom Zone Event"]
    dtstart = cal.events[0].dtstart
    assert isinstance(dtstart, datetime.datetime)
    assert dtstart.utcoffset() == datetime.timedelta(hours=2)


def test_allow_partial_parse_x_wr_timezone_fallback_after_broken_vtimezone() -> None:
    """Malformed VTIMEZONE for X-WR-TIMEZONE falls back to synthesized TZif zone."""
    ics = (
        "BEGIN:VCALENDAR\n"
        "PRODID:-//example//1.2.3\n"
        "VERSION:2.0\n"
        "X-WR-TIMEZONE:America/Chicago\n"
        "BEGIN:VTIMEZONE\n"
        "TZID:America/Chicago\n"
        "END:VTIMEZONE\n"
        "BEGIN:VEVENT\n"
        "UID:floating-event\n"
        "DTSTART:20260501T090000\n"
        "DTEND:20260501T100000\n"
        "SUMMARY:Floating In Chicago\n"
        "END:VEVENT\n"
        "END:VCALENDAR\n"
    )
    with allow_partial_parse():
        cal = IcsCalendarStream.calendar_from_ics(ics)
    assert [tz.tz_id for tz in cal.timezones] == ["America/Chicago"]
    dtstart = cal.events[0].dtstart
    assert isinstance(dtstart, datetime.datetime)
    assert str(dtstart.tzinfo) == "America/Chicago"


def test_allow_partial_parse_keeps_orphaned_recurrence_override() -> None:
    """When a recurring master fails validation, its valid RECURRENCE-ID override survives."""
    ics = (
        "BEGIN:VCALENDAR\n"
        "PRODID:-//example//1.2.3\n"
        "VERSION:2.0\n"
        "BEGIN:VEVENT\n"
        "UID:series-1\n"
        "DTSTART:20260501T090000Z\n"
        "DTEND:20260501T100000Z\n"
        "RRULE:FREQ=INVALID\n"
        "SUMMARY:Broken Master\n"
        "END:VEVENT\n"
        "BEGIN:VEVENT\n"
        "UID:series-1\n"
        "RECURRENCE-ID:20260502T090000Z\n"
        "DTSTART:20260502T110000Z\n"
        "DTEND:20260502T120000Z\n"
        "SUMMARY:Standalone Override\n"
        "END:VEVENT\n"
        "END:VCALENDAR\n"
    )
    with allow_partial_parse():
        calendar = IcsCalendarStream.calendar_from_ics(ics)
    assert [e.summary for e in calendar.timeline] == ["Standalone Override"]
    reparsed = IcsCalendarStream.calendar_from_ics(
        IcsCalendarStream.calendar_to_ics(calendar)
    )
    assert [e.summary for e in reparsed.timeline] == ["Standalone Override"]


def test_allow_partial_parse_composes_with_enable_compat_mode() -> None:
    """allow_partial_parse composes with enable_compat_mode without enabling it by default."""
    ics = (
        "BEGIN:VCALENDAR\n"
        "PRODID:-//Microsoft Exchange Server 2010//EN\n"
        "VERSION:2.0\n"
        "BEGIN:VEVENT\n"
        "UID:ex-series\n"
        "DTSTART:20260501T090000Z\n"
        "DTEND:20260501T100000Z\n"
        "RRULE:FREQ=DAILY;COUNT=3\n"
        "SUMMARY:Master\n"
        "END:VEVENT\n"
        "BEGIN:VEVENT\n"
        "UID:ex-series\n"
        "RECURRENCE-ID:20260502T000000Z\n"
        "DTSTART:20260502T110000Z\n"
        "DTEND:20260502T120000Z\n"
        "SUMMARY:Moved\n"
        "END:VEVENT\n"
        "BEGIN:VEVENT\n"
        "UID:ex-bad\n"
        "DTSTART:NOT-A-DATE\n"
        "END:VEVENT\n"
        "END:VCALENDAR\n"
    )
    # enable_compat_mode alone remains strict on unrecoverable components.
    with pytest.raises(CalendarParseError), enable_compat_mode(ics):
        IcsCalendarStream.calendar_from_ics(ics)

    with enable_compat_mode(ics), allow_partial_parse():
        calendar = IcsCalendarStream.calendar_from_ics(ics)
    assert [e.summary for e in calendar.timeline] == ["Master", "Moved", "Master"]


@pytest.mark.parametrize(
    ("header_lines", "match"),
    [
        pytest.param(
            "X-WR-TIMEZONE:America/New_York\nX-WR-TIMEZONE:Europe/London\n",
            "Expected one value for field",
            id="duplicate-x-wr-timezone",
        ),
        pytest.param(
            "LAST-MODIFIED:NOT-A-DATE\n",
            "Failed to parse CALENDAR",
            id="invalid-last-modified",
        ),
        pytest.param(
            "VTIMEZONE:bogus\n",
            "VTIMEZONE must be a component block",
            id="vtimezone-as-property",
        ),
        pytest.param(
            "VEVENT:bogus\n",
            "VEVENT must be a component block",
            id="vevent-as-property",
        ),
    ],
)
def test_allow_partial_parse_rejects_invalid_calendar_header(
    header_lines: str, match: str
) -> None:
    """Invalid VCALENDAR headers and component-named properties still raise."""
    ics = (
        "BEGIN:VCALENDAR\n"
        "PRODID:-//example//1.2.3\n"
        "VERSION:2.0\n"
        f"{header_lines}"
        "BEGIN:VEVENT\n"
        "UID:good\n"
        "DTSTART:20260501T090000Z\n"
        "DTEND:20260501T100000Z\n"
        "END:VEVENT\n"
        "END:VCALENDAR\n"
    )
    with pytest.raises(CalendarParseError, match=match), allow_partial_parse():
        IcsCalendarStream.calendar_from_ics(ics)


def test_allow_partial_parse_multi_calendar_stream() -> None:
    """CalendarStream.from_ics isolates bad components independently per calendar."""
    ics = (
        "BEGIN:VCALENDAR\n"
        "PRODID:-//example//1.2.3\n"
        "VERSION:2.0\n"
        "BEGIN:VEVENT\n"
        "UID:bad-1\n"
        "DTSTART:NOT-A-DATE\n"
        "END:VEVENT\n"
        "BEGIN:VEVENT\n"
        "UID:good-1\n"
        "DTSTART:20260501T090000Z\n"
        "DTEND:20260501T100000Z\n"
        "SUMMARY:Cal 1 Event\n"
        "END:VEVENT\n"
        "END:VCALENDAR\n"
        "BEGIN:VCALENDAR\n"
        "PRODID:-//example//1.2.3\n"
        "VERSION:2.0\n"
        "BEGIN:VEVENT\n"
        "UID:good-2\n"
        "DTSTART:20260502T090000Z\n"
        "DTEND:20260502T100000Z\n"
        "SUMMARY:Cal 2 Event\n"
        "END:VEVENT\n"
        "END:VCALENDAR\n"
    )
    with allow_partial_parse():
        stream = CalendarStream.from_ics(ics)
    assert [[e.summary for e in cal.timeline] for cal in stream.calendars] == [
        ["Cal 1 Event"],
        ["Cal 2 Event"],
    ]


def test_ics_calendar_stream_inherits_component_model_config() -> None:
    """IcsCalendarStream inherits ComponentModel.model_config unchanged."""
    assert IcsCalendarStream.model_config == ComponentModel.model_config
    stream = IcsCalendarStream(calendars=[Calendar()])
    assert len(stream.calendars) == 1


_UNKNOWN_SUBCOMPONENTS_ICS = textwrap.dedent(
    """\
    BEGIN:VCALENDAR
    PRODID:-//example//1.2.3
    VERSION:2.0
    BEGIN:VAVAILABILITY
    UID:avail-1
    X-A:first
    X-B;LANGUAGE=en:second
    X-A:third
    BEGIN:AVAILABLE
    UID:slot-1
    DTSTART:20260101T090000Z
    END:AVAILABLE
    END:VAVAILABILITY
    BEGIN:VPOLL
    END:VPOLL
    BEGIN:VEVENT
    UID:ev-1
    DTSTART:20260101T100000Z
    DTEND:20260101T110000Z
    SUMMARY:Standup
    END:VEVENT
    END:VCALENDAR"""
)


def test_unknown_subcomponents_preserved_and_round_tripped_ics() -> None:
    """Unknown VCALENDAR sub-components preserve order, nesting, and ICS output."""
    calendar = IcsCalendarStream.calendar_from_ics(_UNKNOWN_SUBCOMPONENTS_ICS)
    assert [e.summary for e in calendar.timeline] == ["Standup"]
    assert calendar.extra_components == [
        ExtraComponent(
            name="vavailability",
            properties=[
                ExtraProperty(name="uid", value="avail-1"),
                ExtraProperty(name="x-a", value="first"),
                ExtraProperty(
                    name="x-b",
                    value="second",
                    params=[ExtraPropertyParameter(name="LANGUAGE", values=["en"])],
                ),
                ExtraProperty(name="x-a", value="third"),
            ],
            components=[
                ExtraComponent(
                    name="available",
                    properties=[
                        ExtraProperty(name="uid", value="slot-1"),
                        ExtraProperty(name="dtstart", value="20260101T090000Z"),
                    ],
                )
            ],
        ),
        ExtraComponent(name="vpoll"),
    ]

    output_ics = IcsCalendarStream.calendar_to_ics(calendar)
    reparsed = IcsCalendarStream.calendar_from_ics(output_ics)
    assert reparsed.extra_components == calendar.extra_components
    assert (
        "BEGIN:VAVAILABILITY\nUID:avail-1\nX-A:first\nX-B;LANGUAGE=en:second\nX-A:third"
        in output_ics
    )
    assert "BEGIN:VPOLL\nEND:VPOLL" in output_ics


def test_unknown_subcomponents_round_trip_crlf() -> None:
    """CRLF encoding preserves unknown sub-components with CRLF delimiters."""
    calendar = IcsCalendarStream.calendar_from_ics(_UNKNOWN_SUBCOMPONENTS_ICS)
    crlf_ics = IcsCalendarStream.calendar_to_ics(
        calendar, options=EncodeOptions(crlf=True)
    )
    assert "BEGIN:VAVAILABILITY\r\nUID:avail-1\r\n" in crlf_ics
    assert "\n" not in crlf_ics.replace("\r\n", "")
    assert IcsCalendarStream.calendar_from_ics(crlf_ics).extra_components == (
        calendar.extra_components
    )


def test_unknown_subcomponents_round_trip_json() -> None:
    """JSON serialization preserves extra_components and omits it when unset."""
    calendar = IcsCalendarStream.calendar_from_ics(_UNKNOWN_SUBCOMPONENTS_ICS)
    data = json.loads(
        IcsCalendarStream(vcalendar=[calendar]).model_dump_json(
            exclude_unset=True, exclude_none=True
        )
    )
    validated_stream = CalendarStream.model_validate(data)
    assert validated_stream.calendars[0].extra_components == calendar.extra_components

    plain_calendar = IcsCalendarStream.calendar_from_ics(ICS_CONTENT)
    plain_data = json.loads(
        plain_calendar.model_dump_json(exclude_unset=True, exclude_none=True)
    )
    assert "extra_components" not in plain_data


def test_unknown_subcomponents_preserved_by_copy_and_validate() -> None:
    """copy_and_validate preserves extra_components on Calendar."""
    calendar = IcsCalendarStream.calendar_from_ics(_UNKNOWN_SUBCOMPONENTS_ICS)
    copied = calendar.copy_and_validate({})
    assert copied.extra_components == calendar.extra_components


def test_unknown_subcomponents_do_not_collide_with_calendar_fields() -> None:
    """Unknown sub-components sharing property or field names are kept distinct."""
    ics = textwrap.dedent(
        """\
        BEGIN:VCALENDAR
        PRODID:-//example//1.2.3
        VERSION:2.0
        NAME:Team
        X-FOO:prop-val
        BEGIN:NAME
        UID:name-comp
        END:NAME
        BEGIN:EVENTS
        UID:events-comp
        END:EVENTS
        BEGIN:X-FOO
        UID:foo-comp
        END:X-FOO
        BEGIN:VEVENT
        UID:ev-1
        DTSTART:20260101T100000Z
        DTEND:20260101T110000Z
        SUMMARY:Real Event
        END:VEVENT
        END:VCALENDAR"""
    )
    calendar = IcsCalendarStream.calendar_from_ics(ics)
    assert calendar.name == ["Team"]
    assert calendar.extras == [ExtraProperty(name="x-foo", value="prop-val")]
    assert [e.summary for e in calendar.events] == ["Real Event"]
    assert [c.name for c in calendar.extra_components] == ["name", "events", "x-foo"]


def test_default_from_ics_ignores_stray_root_component() -> None:
    """Default non-strict parsing continues to ignore non-VCALENDAR root components."""
    ics = textwrap.dedent(
        """\
        BEGIN:VCALENDAR
        PRODID:-//example//1.2.3
        VERSION:2.0
        END:VCALENDAR
        BEGIN:VEVENT
        UID:stray-1
        END:VEVENT"""
    )
    stream = CalendarStream.from_ics(ics)
    assert len(stream.calendars) == 1


@pytest.mark.parametrize(
    ("content", "match"),
    [
        pytest.param("", "Calendar stream is empty", id="empty-string"),
        pytest.param("\r\n\r\n", "Calendar stream is empty", id="blank-lines"),
        pytest.param(
            "BEGIN:VEVENT\nUID:root-event\nEND:VEVENT\n",
            "Unsupported component VEVENT inside STREAM",
            id="non-vcalendar-root-only",
        ),
        pytest.param(
            "BEGIN:VCALENDAR\nPRODID:-//example//1.2.3\nVERSION:2.0\nEND:VCALENDAR\n"
            "BEGIN:VEVENT\nUID:stray\nEND:VEVENT\n",
            "Unsupported component VEVENT inside STREAM",
            id="vcalendar-plus-stray-root-vevent",
        ),
        pytest.param(
            "BEGIN:VCALENDAR\nPRODID:-//example//1.2.3\nVERSION:2.0\n"
            "BEGIN:VAVAILABILITY\nUID:avail-1\nEND:VAVAILABILITY\n"
            "END:VCALENDAR\n",
            "Unsupported component VAVAILABILITY inside VCALENDAR",
            id="unknown-vavailability",
        ),
        pytest.param(
            "BEGIN:VCALENDAR\nPRODID:-//example//1.2.3\nVERSION:2.0\n"
            "BEGIN:X-\nUID:custom-1\nEND:X-\n"
            "END:VCALENDAR\n",
            "Unsupported component X- inside VCALENDAR",
            id="invalid-x-name-empty-suffix",
        ),
        pytest.param(
            "BEGIN:VCALENDAR\nPRODID:-//example//1.2.3\nVERSION:2.0\n"
            "BEGIN:X-BAD_NAME\nUID:custom-1\nEND:X-BAD_NAME\n"
            "END:VCALENDAR\n",
            "Unsupported component X-BAD_NAME inside VCALENDAR",
            id="invalid-x-name-underscore",
        ),
        pytest.param(
            "BEGIN:VCALENDAR\nPRODID:-//example//1.2.3\nVERSION:2.0\n"
            "BEGIN:X-CUSTOM\nBEGIN:V_BAD\nX-A:1\nEND:V_BAD\nEND:X-CUSTOM\n"
            "END:VCALENDAR\n",
            "Unsupported component V_BAD inside X-CUSTOM",
            id="invalid-nested-name-in-x-comp",
        ),
        pytest.param(
            "BEGIN:VCALENDAR\nPRODID:-//example//1.2.3\nVERSION:2.0\n"
            "BEGIN:X-CUSTOM\nBEGIN:VALARM\nACTION:DISPLAY\nEND:VALARM\nEND:X-CUSTOM\n"
            "END:VCALENDAR\n",
            "Unsupported component VALARM inside X-CUSTOM",
            id="valarm-in-x-comp",
        ),
        pytest.param(
            "BEGIN:VCALENDAR\nPRODID:-//example//1.2.3\nVERSION:2.0\n"
            "BEGIN:X-CUSTOM\nBEGIN:X-INNER\nBEGIN:VEVENT\nUID:1\nEND:VEVENT\n"
            "END:X-INNER\nEND:X-CUSTOM\n"
            "END:VCALENDAR\n",
            "Unsupported component VEVENT inside X-INNER",
            id="vevent-in-nested-x-comp",
        ),
        pytest.param(
            "BEGIN:VCALENDAR\nPRODID:-//example//1.2.3\nVERSION:2.0\n"
            "BEGIN:VEVENT\nUID:ev-1\nDTSTART:20260101T100000Z\n"
            "BEGIN:VTODO\nUID:todo-1\nEND:VTODO\nEND:VEVENT\n"
            "END:VCALENDAR\n",
            "Unsupported component VTODO inside VEVENT",
            id="vtodo-in-vevent",
        ),
        pytest.param(
            "BEGIN:VCALENDAR\nPRODID:-//example//1.2.3\n"
            "BEGIN:VEVENT\nUID:ev-1\nDTSTART:20260101T100000Z\nEND:VEVENT\n"
            "END:VCALENDAR\n",
            "VERSION property is required",
            id="missing-version",
        ),
        pytest.param(
            "BEGIN:VCALENDAR\nPRODID:-//example//1.2.3\nVERSION:2.0\nVERSION:2.0\n"
            "END:VCALENDAR\n",
            "VERSION property must occur exactly once",
            id="duplicate-version",
        ),
        pytest.param(
            "BEGIN:VCALENDAR\nPRODID:-//example//1.2.3\nVERSION:1.0\nEND:VCALENDAR\n",
            "Unsupported VERSION '1.0', expected '2.0'",
            id="version-1-0",
        ),
        pytest.param(
            "BEGIN:VCALENDAR\nPRODID:-//example//1.2.3\nVERSION:\nEND:VCALENDAR\n",
            "Unsupported VERSION '', expected '2.0'",
            id="version-empty",
        ),
        pytest.param(
            "BEGIN:VCALENDAR\nPRODID:-//example//1.2.3\nVERSION: 2.0 \nEND:VCALENDAR\n",
            "Unsupported VERSION ' 2.0 ', expected '2.0'",
            id="version-whitespace",
        ),
        pytest.param(
            "BEGIN:VCALENDAR\nPRODID:-//example//1.2.3\nVERSION:2.0\nEND:VCALENDAR\n"
            "BEGIN:VCALENDAR\nPRODID:-//example//1.2.3\nEND:VCALENDAR\n",
            "VERSION property is required",
            id="second-calendar-missing-version",
        ),
        pytest.param(
            "BEGIN:VCALENDAR\nPRODID:-//example//1.2.3\nVERSION:2.0\n"
            "BEGIN:V_BAD\nEND:V_BAD\n"
            "END:VCALENDAR\n",
            "Unsupported component V_BAD inside VCALENDAR",
            id="invalid-component-name",
        ),
        pytest.param(
            "BEGIN:VCALENDAR\nPRODID:-//example//1.2.3\nVERSION:2.0\n"
            "VEVENT:bogus\n"
            "END:VCALENDAR\n",
            "VEVENT must be a component block",
            id="component-named-property",
        ),
        pytest.param(
            "BEGIN:VCALENDAR\nPRODID:-//example//1.2.3\nVERSION:2.0\n"
            "BEGIN:VEVENT\nUID:ev-1\nDTSTART:20260101T100000Z\n"
            "BEGIN:X-SUB\nEND:X-SUB\nEND:VEVENT\nEND:VCALENDAR\n",
            "Unsupported component X-SUB inside VEVENT",
            id="nested-unknown-subcomponent-in-vevent",
        ),
        pytest.param(
            "BEGIN:VCALENDAR\nPRODID:-//example//1.2.3\nVERSION:2.0\n"
            "BEGIN:VEVENT\nUID:ev-1\nDTSTART:20260101T100000Z\n"
            "VALARM:bogus\nEND:VEVENT\nEND:VCALENDAR\n",
            "VALARM must be a component block",
            id="nested-component-named-property-in-vevent",
        ),
        pytest.param(
            "BEGIN:VCALENDAR\nPRODID:-//example//1.2.3\nVERSION:2.0\nEND:VCALENDAR\n"
            "BEGIN:VCALENDAR\nPRODID:-//example//1.2.3\nVERSION:2.0\n"
            "BEGIN:VPOLL\nEND:VPOLL\nEND:VCALENDAR\n",
            "Unsupported component VPOLL inside VCALENDAR",
            id="second-calendar-unknown-component",
        ),
    ],
)
def test_strict_from_ics_rejects_invalid_envelopes(content: str, match: str) -> None:
    """CompatOptions.strict() rejects empty streams, bad roots, and invalid envelopes."""
    with with_compat_options(CompatOptions.strict()):
        with pytest.raises(CalendarParseError, match=match):
            CalendarStream.from_ics(content)
        with pytest.raises(CalendarParseError, match=match):
            IcsCalendarStream.calendar_from_ics(content)


_STRICT_VALID_ICS = textwrap.dedent(
    """\
    BEGIN:VCALENDAR
    PRODID:-//example//1.2.3
    VERSION:2.0
    X-WR-CALNAME:Work
    BEGIN:VEVENT
    UID:ev-1
    DTSTART:20260101T100000Z
    DTEND:20260101T110000Z
    SUMMARY:Strict Event
    END:VEVENT
    END:VCALENDAR"""
)


def test_strict_from_ics_accepts_valid_calendar() -> None:
    """CompatOptions.strict() accepts a valid VCALENDAR with unknown properties."""
    with with_compat_options(CompatOptions.strict()):
        calendar = IcsCalendarStream.calendar_from_ics(_STRICT_VALID_ICS)
    assert [e.summary for e in calendar.timeline] == ["Strict Event"]
    assert calendar.extras == [ExtraProperty(name="x-wr-calname", value="Work")]


def test_strict_from_ics_multiple_calendars() -> None:
    """CompatOptions.strict() accepts multi-calendar streams only via CalendarStream.from_ics."""
    multi_ics = f"{_STRICT_VALID_ICS}\n{_STRICT_VALID_ICS}\n"
    with with_compat_options(CompatOptions.strict()):
        stream = CalendarStream.from_ics(multi_ics)
        assert len(stream.calendars) == 2
        with pytest.raises(CalendarParseError, match="more than one calendar"):
            IcsCalendarStream.calendar_from_ics(multi_ics)


def test_strict_preset_enforces_both_stream_and_uid() -> None:
    """CompatOptions.strict() enforces both strict stream rules and required UID."""
    missing_uid_ics = (
        "BEGIN:VCALENDAR\nPRODID:-//example//1.2.3\nVERSION:2.0\n"
        "BEGIN:VEVENT\nDTSTART:20260101T100000Z\nEND:VEVENT\nEND:VCALENDAR\n"
    )
    with (
        pytest.raises(CalendarParseError, match="UID is required"),
        with_compat_options(CompatOptions.strict()),
    ):
        IcsCalendarStream.calendar_from_ics(missing_uid_ics)

    # Toggling only allow_lenient_stream=False keeps default UID synthesis.
    with with_compat_options(CompatOptions(allow_lenient_stream=False)):
        cal = IcsCalendarStream.calendar_from_ics(missing_uid_ics)
    assert cal.events[0].uid


def test_strict_from_ics_composes_with_allow_partial_parse() -> None:
    """CompatOptions.strict() still rejects unknown components while partial parse skips bad events."""
    unknown_ics = (
        "BEGIN:VCALENDAR\nPRODID:-//example//1.2.3\nVERSION:2.0\n"
        "BEGIN:VPOLL\nEND:VPOLL\nEND:VCALENDAR\n"
    )
    with (
        pytest.raises(CalendarParseError, match="VPOLL"),
        allow_partial_parse(),
        with_compat_options(CompatOptions.strict()),
    ):
        IcsCalendarStream.calendar_from_ics(unknown_ics)

    bad_event_ics = (
        "BEGIN:VCALENDAR\nPRODID:-//example//1.2.3\nVERSION:2.0\n"
        "BEGIN:VEVENT\nUID:bad\nDTSTART:NOT-A-DATE\nEND:VEVENT\n"
        "BEGIN:VEVENT\nUID:good\nDTSTART:20260101T100000Z\n"
        "DTEND:20260101T110000Z\nSUMMARY:Good\nEND:VEVENT\n"
        "END:VCALENDAR\n"
    )
    with allow_partial_parse(), with_compat_options(CompatOptions.strict()):
        calendar = IcsCalendarStream.calendar_from_ics(bad_event_ics)
    assert [e.summary for e in calendar.timeline] == ["Good"]


def test_strict_from_ics_allow_partial_parse_rejects_missing_version() -> None:
    """CompatOptions.strict() still rejects missing VERSION when allow_partial_parse() is active."""
    missing_version_ics = (
        "BEGIN:VCALENDAR\nPRODID:-//example//1.2.3\n"
        "BEGIN:VEVENT\nUID:good\nDTSTART:20260101T100000Z\nEND:VEVENT\n"
        "END:VCALENDAR\n"
    )
    with (
        pytest.raises(CalendarParseError, match="VERSION property is required"),
        allow_partial_parse(),
        with_compat_options(CompatOptions.strict()),
    ):
        IcsCalendarStream.calendar_from_ics(missing_version_ics)


def test_strict_from_ics_allow_partial_parse_preserves_top_level_x_comp() -> None:
    """allow_partial_parse() keeps valid top-level x-comp alongside skipped bad events."""
    ics = (
        "BEGIN:VCALENDAR\nPRODID:-//example//1.2.3\nVERSION:2.0\n"
        "BEGIN:X-CUSTOM\nX-A:1\nEND:X-CUSTOM\n"
        "BEGIN:VEVENT\nUID:bad\nDTSTART:NOT-A-DATE\nEND:VEVENT\n"
        "BEGIN:VEVENT\nUID:good\nDTSTART:20260101T100000Z\n"
        "DTEND:20260101T110000Z\nSUMMARY:Good\nEND:VEVENT\n"
        "END:VCALENDAR\n"
    )
    with allow_partial_parse(), with_compat_options(CompatOptions.strict()):
        calendar = IcsCalendarStream.calendar_from_ics(ics)
    assert [e.summary for e in calendar.timeline] == ["Good"]
    assert calendar.extra_components == [
        ExtraComponent(
            name="x-custom", properties=[ExtraProperty(name="x-a", value="1")]
        )
    ]


@pytest.mark.parametrize(
    "version_line",
    [
        pytest.param("version:2.0\n", id="lowercase-name"),
        pytest.param("VERSION;X-FOO=1:2.0\n", id="x-param"),
    ],
)
def test_strict_from_ics_accepts_valid_version_forms(version_line: str) -> None:
    """CompatOptions.strict() accepts VERSION:2.0 with lowercase names or extra params."""
    ics = f"BEGIN:VCALENDAR\nPRODID:-//example//1.2.3\n{version_line}END:VCALENDAR\n"
    with with_compat_options(CompatOptions.strict()):
        calendar = IcsCalendarStream.calendar_from_ics(ics)
    assert calendar.version == "2.0"


@pytest.mark.parametrize(
    ("version_line", "expected_version"),
    [
        pytest.param("", "2.0", id="missing-defaults-to-2-0"),
        pytest.param("VERSION:1.0\n", "1.0", id="version-1-0"),
    ],
)
def test_default_from_ics_keeps_lenient_version_handling(
    version_line: str, expected_version: str
) -> None:
    """Default non-strict parsing continues to default missing VERSION and accept others."""
    ics = f"BEGIN:VCALENDAR\nPRODID:-//example//1.2.3\n{version_line}END:VCALENDAR\n"
    calendar = IcsCalendarStream.calendar_from_ics(ics)
    assert calendar.version == expected_version


@pytest.mark.parametrize(
    ("x_comp_block", "expected_extra"),
    [
        pytest.param(
            "BEGIN:X-CUSTOM\r\nX-A:1\r\nEND:X-CUSTOM\r\n",
            ExtraComponent(
                name="x-custom", properties=[ExtraProperty(name="x-a", value="1")]
            ),
            id="x-custom",
        ),
        pytest.param(
            "BEGIN:x-acme-meta\r\nX-FLAG:yes\r\nEND:x-acme-meta\r\n",
            ExtraComponent(
                name="x-acme-meta",
                properties=[ExtraProperty(name="x-flag", value="yes")],
            ),
            id="lowercase-vendor-x-comp",
        ),
        pytest.param(
            "BEGIN:X-CUSTOM\r\nBEGIN:X-INNER\r\nX-B:2\r\nEND:X-INNER\r\nEND:X-CUSTOM\r\n",
            ExtraComponent(
                name="x-custom",
                components=[
                    ExtraComponent(
                        name="x-inner",
                        properties=[ExtraProperty(name="x-b", value="2")],
                    )
                ],
            ),
            id="nested-x-inner",
        ),
    ],
)
def test_strict_from_ics_accepts_and_roundtrips_top_level_x_comp(
    x_comp_block: str, expected_extra: ExtraComponent
) -> None:
    """CompatOptions.strict() accepts RFC 5545 §3.6 top-level x-comp blocks and preserves them."""
    ics = (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//example//1.2.3\r\n"
        f"{x_comp_block}"
        "END:VCALENDAR\r\n"
    )
    with with_compat_options(CompatOptions.strict()):
        calendar = IcsCalendarStream.calendar_from_ics(ics)
        assert calendar.extra_components == [expected_extra]
        roundtripped = IcsCalendarStream.calendar_to_ics(
            calendar, options=EncodeOptions(crlf=True)
        )
        reparsed = IcsCalendarStream.calendar_from_ics(roundtripped)
    assert reparsed.extra_components == [expected_extra]


_STRICT_UID_COMPONENTS = [
    pytest.param(
        "VEVENT",
        "events",
        "DTSTART:20260501T090000Z\nDTEND:20260501T100000Z\n",
        id="vevent",
    ),
    pytest.param("VTODO", "todos", "SUMMARY:Task\n", id="vtodo"),
    pytest.param("VJOURNAL", "journal", "SUMMARY:Note\n", id="vjournal"),
    pytest.param(
        "VFREEBUSY",
        "freebusy",
        "DTSTART:20260501T090000Z\nDTEND:20260501T100000Z\n",
        id="vfreebusy",
    ),
]


def _wrap_ics_component(component_type: str, body: str) -> str:
    return (
        "BEGIN:VCALENDAR\n"
        "PRODID:-//example//1.2.3\n"
        "VERSION:2.0\n"
        f"BEGIN:{component_type}\n"
        f"{body}"
        f"END:{component_type}\n"
        "END:VCALENDAR\n"
    )


@pytest.mark.parametrize(
    ("component_type", "attr", "extra_lines"), _STRICT_UID_COMPONENTS
)
def test_default_parsing_still_synthesizes_uid(
    component_type: str, attr: str, extra_lines: str
) -> None:
    """By default (allow_missing_uid=True), missing UID synthesizes a non-empty UID."""
    cal = IcsCalendarStream.calendar_from_ics(
        _wrap_ics_component(component_type, extra_lines)
    )
    components = getattr(cal, attr)
    assert len(components) == 1
    assert components[0].uid


@pytest.mark.parametrize(
    ("component_type", "_attr", "extra_lines"), _STRICT_UID_COMPONENTS
)
def test_strict_uid_rejects_missing_uid(
    component_type: str, _attr: str, extra_lines: str
) -> None:
    """allow_missing_uid=False rejects VEVENT, VTODO, VJOURNAL, and VFREEBUSY without UID."""
    ics = _wrap_ics_component(component_type, extra_lines)
    with (
        pytest.raises(CalendarParseError, match="UID is required"),
        with_compat_options(CompatOptions(allow_missing_uid=False)),
    ):
        IcsCalendarStream.calendar_from_ics(ics)


@pytest.mark.parametrize(
    ("uid_line", "match"),
    [
        pytest.param("UID:\n", "UID must not be empty", id="empty"),
        pytest.param("UID:   \n", "UID must not be empty", id="spaces-only"),
        pytest.param("UID:\t\n", "UID must not be empty", id="tab-only"),
        pytest.param("UID:\\n\n", "UID must not be empty", id="escaped-newline"),
        pytest.param(
            "UID;VALUE=TEXT:\n", "UID must not be empty", id="value-text-empty"
        ),
        pytest.param("UID;VALUE=URI:\n", "UID must not be empty", id="value-uri-empty"),
        pytest.param(
            "UID;VALUE=INTEGER:123\n",
            "Input should be a valid string",
            id="value-integer",
        ),
        pytest.param(
            "UID:first\nUID:second\n",
            "Expected one value for field: uid",
            id="duplicate-uid",
        ),
    ],
)
def test_strict_uid_rejects_invalid_uid_lines(uid_line: str, match: str) -> None:
    """allow_missing_uid=False rejects empty, blank, non-string, and duplicate UIDs."""
    ics = _wrap_ics_component(
        "VEVENT",
        f"{uid_line}DTSTART:20260501T090000Z\nDTEND:20260501T100000Z\n",
    )
    with (
        pytest.raises(CalendarParseError, match=match),
        with_compat_options(CompatOptions(allow_missing_uid=False)),
    ):
        IcsCalendarStream.calendar_from_ics(ics)


@pytest.mark.parametrize(
    ("uid_line", "expected_uid"),
    [
        pytest.param("UID:valid-id@example.com\n", "valid-id@example.com", id="plain"),
        pytest.param("UID:\\;\n", ";", id="escaped-semicolon"),
        pytest.param(
            "UID;VALUE=TEXT:explicit-text\n", "explicit-text", id="value-text"
        ),
        pytest.param(
            "UID;VALUE=URI:urn:uuid:12345678-1234-1234-1234-123456789abc\n",
            "urn:uuid:12345678-1234-1234-1234-123456789abc",
            id="value-uri",
        ),
        pytest.param("UID:  keep-spaces  \n", "  keep-spaces  ", id="padded-preserved"),
        pytest.param(
            "UID:long-folded-\r\n uid-value\r\n",
            "long-folded-uid-value",
            id="folded-line",
        ),
    ],
)
def test_strict_uid_accepts_and_roundtrips_valid_uid(
    uid_line: str, expected_uid: str
) -> None:
    """Valid explicit UIDs parse verbatim and round-trip under allow_missing_uid=False."""
    ics = _wrap_ics_component(
        "VEVENT",
        f"{uid_line}DTSTART:20260501T090000Z\nDTEND:20260501T100000Z\n",
    )
    with with_compat_options(CompatOptions(allow_missing_uid=False)):
        cal = IcsCalendarStream.calendar_from_ics(ics)
        assert cal.events[0].uid == expected_uid
        reparsed = IcsCalendarStream.calendar_from_ics(
            IcsCalendarStream.calendar_to_ics(cal, options=EncodeOptions(crlf=True))
        )
    assert reparsed.events[0].uid == expected_uid


def test_strict_uid_allows_vcalendar_without_uid() -> None:
    """VCALENDAR UID remains optional per RFC 7986 §5.3 under allow_missing_uid=False."""
    ics = _wrap_ics_component(
        "VEVENT",
        "UID:evt-1\nDTSTART:20260501T090000Z\nDTEND:20260501T100000Z\n",
    )
    with with_compat_options(CompatOptions(allow_missing_uid=False)):
        cal = IcsCalendarStream.calendar_from_ics(ics)
    assert cal.uid is None
    assert cal.events[0].uid == "evt-1"


def test_strict_uid_preserved_across_timezone_and_compat_scopes() -> None:
    """Calendar timezone propagation and enable_compat_mode preserve allow_missing_uid=False."""
    ics = (
        "BEGIN:VCALENDAR\n"
        "PRODID:-//Microsoft Exchange Server 2010//EN\n"
        "VERSION:2.0\n"
        "X-WR-TIMEZONE:America/Chicago\n"
        "BEGIN:VEVENT\n"
        "DTSTART:20260501T090000\n"
        "DTEND:20260501T100000\n"
        "END:VEVENT\n"
        "END:VCALENDAR\n"
    )
    with (
        pytest.raises(CalendarParseError, match="UID is required"),
        enable_compat_mode(ics),
        with_compat_options(CompatOptions(allow_missing_uid=False)),
    ):
        IcsCalendarStream.calendar_from_ics(ics)


def test_strict_uid_composes_with_allow_partial_parse(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """allow_partial_parse skips UID-less components while keeping valid siblings."""
    ics = (
        "BEGIN:VCALENDAR\n"
        "PRODID:-//example//1.2.3\n"
        "VERSION:2.0\n"
        "BEGIN:VEVENT\n"
        "DTSTART:20260501T090000Z\n"
        "DTEND:20260501T100000Z\n"
        "SUMMARY:Missing UID\n"
        "END:VEVENT\n"
        "BEGIN:VEVENT\n"
        "UID:\n"
        "DTSTART:20260501T110000Z\n"
        "DTEND:20260501T120000Z\n"
        "SUMMARY:Empty UID\n"
        "END:VEVENT\n"
        "BEGIN:VEVENT\n"
        "UID:good-1\n"
        "DTSTART:20260502T090000Z\n"
        "DTEND:20260502T100000Z\n"
        "SUMMARY:Valid Event\n"
        "END:VEVENT\n"
        "END:VCALENDAR\n"
    )
    with (
        caplog.at_level(logging.WARNING),
        allow_partial_parse(),
        with_compat_options(CompatOptions(allow_missing_uid=False)),
    ):
        cal = IcsCalendarStream.calendar_from_ics(ics)
    assert [e.summary for e in cal.timeline] == ["Valid Event"]
    assert "UID is required" in caplog.text
    assert "UID must not be empty" in caplog.text


_NY_VTIMEZONE = (
    "BEGIN:VTIMEZONE\n"
    "TZID:America/New_York\n"
    "BEGIN:STANDARD\n"
    "DTSTART:19701101T020000\n"
    "TZOFFSETFROM:-0400\n"
    "TZOFFSETTO:-0500\n"
    "TZNAME:EST\n"
    "END:STANDARD\n"
    "END:VTIMEZONE\n"
)

_BERLIN_VTIMEZONE = (
    "BEGIN:VTIMEZONE\n"
    "TZID:Europe/Berlin\n"
    "BEGIN:STANDARD\n"
    "DTSTART:19701025T030000\n"
    "TZOFFSETFROM:+0200\n"
    "TZOFFSETTO:+0100\n"
    "TZNAME:CET\n"
    "END:STANDARD\n"
    "END:VTIMEZONE\n"
)


def _wrap_vcalendar(body: str, header: str = "") -> str:
    return (
        "BEGIN:VCALENDAR\n"
        "PRODID:-//example//1.2.3\n"
        "VERSION:2.0\n"
        f"{header}"
        f"{body}"
        "END:VCALENDAR\n"
    )


def test_default_parsing_allows_missing_vtimezone_for_iana_tzid() -> None:
    """Default mode (allow_missing_vtimezone=True) resolves IANA TZID without VTIMEZONE."""
    ics = _wrap_vcalendar(
        "BEGIN:VEVENT\nUID:ny-1\nDTSTART;TZID=America/New_York:20260115T090000\n"
        "DTEND;TZID=America/New_York:20260115T100000\nSUMMARY:NY Meeting\nEND:VEVENT\n"
    )
    cal = IcsCalendarStream.calendar_from_ics(ics)
    assert [e.summary for e in cal.timeline] == ["NY Meeting"]
    assert isinstance(cal.events[0].start, datetime.datetime)
    assert str(cal.events[0].start.tzinfo) == "America/New_York"
    assert cal.timezones == []


@pytest.mark.parametrize(
    ("ics", "expected_summary", "expected_tz", "expected_vtz_ids"),
    [
        pytest.param(
            _wrap_vcalendar(
                "BEGIN:VEVENT\nUID:u1\nDTSTART:20260115T140000Z\n"
                "DTEND:20260115T150000Z\nSUMMARY:UTC\nEND:VEVENT\n"
            ),
            "UTC",
            "UTC",
            [],
            id="utc",
        ),
        pytest.param(
            _wrap_vcalendar(
                "BEGIN:VEVENT\nUID:f1\nDTSTART:20260115T090000\n"
                "DTEND:20260115T100000\nSUMMARY:Floating\nEND:VEVENT\n"
            ),
            "Floating",
            None,
            [],
            id="floating",
        ),
        pytest.param(
            _wrap_vcalendar(
                "BEGIN:VEVENT\nUID:d1\nDTSTART;VALUE=DATE:20260115\n"
                "DTEND;VALUE=DATE:20260116\nSUMMARY:All Day\nEND:VEVENT\n"
            ),
            "All Day",
            None,
            [],
            id="value-date",
        ),
        pytest.param(
            _wrap_vcalendar(
                "BEGIN:VEVENT\nUID:xwr1\nDTSTART:20260115T090000\n"
                "DTEND:20260115T100000\nSUMMARY:XWR\nEND:VEVENT\n",
                header="X-WR-TIMEZONE:America/New_York\n",
            ),
            "XWR",
            "America/New_York",
            ["America/New_York"],
            id="x-wr-timezone-floating",
        ),
        pytest.param(
            _wrap_vcalendar(
                f"{_NY_VTIMEZONE}BEGIN:VEVENT\nUID:ny1\n"
                "DTSTART;TZID=America/New_York:20260115T090000\n"
                "DTEND;TZID=America/New_York:20260115T100000\nSUMMARY:NY\nEND:VEVENT\n"
            ),
            "NY",
            "America/New_York",
            ["America/New_York"],
            id="matching-iana-vtimezone",
        ),
        pytest.param(
            _wrap_vcalendar(
                "BEGIN:VTIMEZONE\nTZID:Custom/MyZone\nBEGIN:STANDARD\n"
                "DTSTART:19700101T000000\nTZOFFSETFROM:+0200\nTZOFFSETTO:+0200\n"
                "TZNAME:CST\nEND:STANDARD\nEND:VTIMEZONE\n"
                "BEGIN:VEVENT\nUID:c1\nDTSTART;TZID=Custom/MyZone:20260115T090000\n"
                "DTEND;TZID=Custom/MyZone:20260115T100000\nSUMMARY:Custom\nEND:VEVENT\n"
            ),
            "Custom",
            "Custom/MyZone",
            ["Custom/MyZone"],
            id="matching-custom-vtimezone",
        ),
        pytest.param(
            _wrap_vcalendar(
                f"{_NY_VTIMEZONE}BEGIN:VEVENT\nUID:unused1\nDTSTART:20260115T140000Z\n"
                "DTEND:20260115T150000Z\nSUMMARY:Unused TZ\nEND:VEVENT\n"
            ),
            "Unused TZ",
            "UTC",
            ["America/New_York"],
            id="unused-unique-vtimezone",
        ),
    ],
)
def test_strict_vtimezone_accepts_valid_calendars(
    ics: str,
    expected_summary: str,
    expected_tz: str | None,
    expected_vtz_ids: list[str],
) -> None:
    """allow_missing_vtimezone=False accepts valid TZID/VTIMEZONE, UTC, floating, and DATE events."""
    with with_compat_options(CompatOptions(allow_missing_vtimezone=False)):
        cal = IcsCalendarStream.calendar_from_ics(ics)
    assert [e.summary for e in cal.timeline] == [expected_summary]
    assert [tz.tz_id for tz in cal.timezones] == expected_vtz_ids
    start = cal.events[0].start
    actual_tz = (
        str(start.tzinfo)
        if isinstance(start, datetime.datetime) and start.tzinfo is not None
        else None
    )
    assert actual_tz == expected_tz


@pytest.mark.parametrize(
    ("ics", "match"),
    [
        pytest.param(
            _wrap_vcalendar(
                "BEGIN:VEVENT\nUID:m1\n"
                "DTSTART;TZID=America/New_York:20260115T090000\nEND:VEVENT\n"
            ),
            "Missing VTIMEZONE for referenced TZID\\(s\\): America/New_York",
            id="missing-iana-vtimezone",
        ),
        pytest.param(
            _wrap_vcalendar(
                f"{_BERLIN_VTIMEZONE}BEGIN:VEVENT\nUID:w1\n"
                "DTSTART;TZID=America/New_York:20260115T090000\nEND:VEVENT\n"
            ),
            "Missing VTIMEZONE for referenced TZID\\(s\\): America/New_York",
            id="wrong-vtimezone",
        ),
        pytest.param(
            _wrap_vcalendar(
                "BEGIN:VEVENT\nUID:xwr-mask\n"
                "DTSTART;TZID=America/New_York:20260115T090000\nEND:VEVENT\n",
                header="X-WR-TIMEZONE:America/New_York\n",
            ),
            "Missing VTIMEZONE for referenced TZID\\(s\\): America/New_York",
            id="x-wr-timezone-does-not-mask-missing-vtimezone",
        ),
        pytest.param(
            _wrap_vcalendar(
                f"{_NY_VTIMEZONE}BEGIN:VEVENT\nUID:case1\n"
                "DTSTART;TZID=america/new_york:20260115T090000\nEND:VEVENT\n"
            ),
            "Missing VTIMEZONE for referenced TZID\\(s\\): america/new_york",
            id="case-sensitive-tzid-mismatch",
        ),
        pytest.param(
            _wrap_vcalendar(
                "BEGIN:VEVENT\nUID:ex1\nDTSTART:20260115T140000Z\n"
                "RRULE:FREQ=DAILY;COUNT=3\n"
                "EXDATE;TZID=America/New_York:20260116T090000\nEND:VEVENT\n"
            ),
            "Missing VTIMEZONE for referenced TZID\\(s\\): America/New_York",
            id="missing-vtimezone-on-exdate",
        ),
        pytest.param(
            _wrap_vcalendar(
                "BEGIN:VTODO\nUID:t1\nDUE;TZID=America/New_York:20260115T090000\nEND:VTODO\n"
            ),
            "Missing VTIMEZONE for referenced TZID\\(s\\): America/New_York",
            id="missing-vtimezone-on-vtodo-due",
        ),
        pytest.param(
            _wrap_vcalendar(
                "BEGIN:X-CUSTOM\nX-START;TZID=America/New_York:20260115T090000\nEND:X-CUSTOM\n"
            ),
            "Missing VTIMEZONE for referenced TZID\\(s\\): America/New_York",
            id="missing-vtimezone-in-x-component",
        ),
        pytest.param(
            _wrap_vcalendar(
                f"{_NY_VTIMEZONE}{_BERLIN_VTIMEZONE}BEGIN:VEVENT\nUID:dup-param\n"
                "DTSTART;TZID=America/New_York;TZID=Europe/Berlin:20260115T090000\nEND:VEVENT\n"
            ),
            "Property DTSTART must not specify multiple TZID parameters",
            id="duplicate-tzid-param-both-defined",
        ),
        pytest.param(
            _wrap_vcalendar(
                f"{_NY_VTIMEZONE}{_BERLIN_VTIMEZONE}BEGIN:VEVENT\nUID:mv-param\n"
                "DTSTART;TZID=America/New_York,Europe/Berlin:20260115T090000\nEND:VEVENT\n"
            ),
            "TZID parameter must specify a single non-empty value",
            id="multivalued-tzid-param-both-defined",
        ),
        pytest.param(
            _wrap_vcalendar(
                'BEGIN:VEVENT\nUID:ws-param\nDTSTART;TZID="   ":20260115T090000\nEND:VEVENT\n'
            ),
            "TZID parameter must specify a single non-empty value",
            id="whitespace-tzid-parameter",
        ),
        pytest.param(
            _wrap_vcalendar(
                f"{_NY_VTIMEZONE}{_NY_VTIMEZONE}"
                "BEGIN:VEVENT\nUID:dup1\nDTSTART:20260115T140000Z\nEND:VEVENT\n"
            ),
            "Duplicate VTIMEZONE for TZID 'America/New_York'",
            id="duplicate-vtimezone",
        ),
        pytest.param(
            _wrap_vcalendar("BEGIN:VTIMEZONE\nEND:VTIMEZONE\n"),
            "VTIMEZONE must specify exactly one non-empty TZID",
            id="vtimezone-missing-tzid",
        ),
        pytest.param(
            _wrap_vcalendar("BEGIN:VTIMEZONE\nTZID:   \nEND:VTIMEZONE\n"),
            "VTIMEZONE must specify exactly one non-empty TZID",
            id="vtimezone-whitespace-tzid",
        ),
        pytest.param(
            _wrap_vcalendar(
                "BEGIN:VTIMEZONE\nTZID:America/New_York\nTZID:Europe/Berlin\nEND:VTIMEZONE\n"
            ),
            "VTIMEZONE must specify exactly one non-empty TZID",
            id="vtimezone-duplicate-tzid-property",
        ),
        pytest.param(
            _wrap_vcalendar(
                "BEGIN:VEVENT\nUID:two-missing\n"
                "DTSTART;TZID=Zeta/Two:20260115T090000\n"
                "DTEND;TZID=Alpha/One:20260115T100000\nEND:VEVENT\n"
            ),
            "Missing VTIMEZONE for referenced TZID\\(s\\): Alpha/One, Zeta/Two",
            id="multiple-missing-tzids-sorted",
        ),
    ],
)
def test_strict_vtimezone_rejects_invalid_vtimezone_and_tzid(
    ics: str, match: str
) -> None:
    """allow_missing_vtimezone=False rejects missing, empty, duplicate, and multi-valued VTIMEZONE/TZID."""
    with (
        pytest.raises(CalendarParseError, match=match),
        with_compat_options(CompatOptions(allow_missing_vtimezone=False)),
    ):
        IcsCalendarStream.calendar_from_ics(ics)


def test_strict_preset_enforces_and_allows_opting_out_of_vtimezone() -> None:
    """CompatOptions.strict() enforces VTIMEZONE-per-TZID and can opt out individually."""
    ics = _wrap_vcalendar(
        "BEGIN:VEVENT\nUID:opt-out\n"
        "DTSTART;TZID=America/New_York:20260115T090000\n"
        "DTEND;TZID=America/New_York:20260115T100000\n"
        "SUMMARY:Opt Out\nEND:VEVENT\n"
    )
    with (
        pytest.raises(
            CalendarParseError,
            match="Missing VTIMEZONE for referenced TZID\\(s\\): America/New_York",
        ),
        with_compat_options(CompatOptions.strict()),
    ):
        IcsCalendarStream.calendar_from_ics(ics)

    strict_without_vtz = CompatOptions.strict().merge(
        CompatOptions(allow_missing_vtimezone=True)
    )
    with with_compat_options(strict_without_vtz):
        cal = IcsCalendarStream.calendar_from_ics(ics)
    assert [e.summary for e in cal.timeline] == ["Opt Out"]


def test_strict_vtimezone_independent_of_lenient_stream() -> None:
    """allow_missing_vtimezone=False enforces VTIMEZONE rules while stream leniency stays enabled."""
    valid_with_vpoll = _wrap_vcalendar(
        f"{_NY_VTIMEZONE}BEGIN:VPOLL\nEND:VPOLL\nBEGIN:VEVENT\nUID:p2\n"
        "DTSTART;TZID=America/New_York:20260115T090000\n"
        "DTEND;TZID=America/New_York:20260115T100000\n"
        "SUMMARY:Lenient Stream\nEND:VEVENT\n"
    )
    with with_compat_options(CompatOptions(allow_missing_vtimezone=False)):
        cal = IcsCalendarStream.calendar_from_ics(valid_with_vpoll)
    assert [e.summary for e in cal.timeline] == ["Lenient Stream"]
    assert [tz.tz_id for tz in cal.timezones] == ["America/New_York"]


def test_strict_vtimezone_partial_parse_rejects_dropped_referenced_vtimezone() -> None:
    """allow_partial_parse() cannot silently drop a VTIMEZONE referenced by a TZID."""
    ics = _wrap_vcalendar(
        "BEGIN:VTIMEZONE\nTZID:America/New_York\nEND:VTIMEZONE\n"
        "BEGIN:VEVENT\nUID:p1\nDTSTART;TZID=America/New_York:20260115T090000\nEND:VEVENT\n"
    )
    with (
        pytest.raises(
            CalendarParseError,
            match="Missing VTIMEZONE for referenced TZID\\(s\\): America/New_York",
        ),
        allow_partial_parse(),
        with_compat_options(CompatOptions(allow_missing_vtimezone=False)),
    ):
        IcsCalendarStream.calendar_from_ics(ics)


def test_strict_vtimezone_partial_parse_skips_dropped_unreferenced_vtimezone() -> None:
    """allow_partial_parse() still skips a broken VTIMEZONE when no property references it."""
    ics = _wrap_vcalendar(
        f"{_NY_VTIMEZONE}BEGIN:VTIMEZONE\nTZID:Europe/Berlin\nEND:VTIMEZONE\n"
        "BEGIN:VEVENT\nUID:p2\nDTSTART;TZID=America/New_York:20260115T090000\n"
        "DTEND;TZID=America/New_York:20260115T100000\nSUMMARY:Kept\nEND:VEVENT\n"
    )
    with (
        allow_partial_parse(),
        with_compat_options(CompatOptions(allow_missing_vtimezone=False)),
    ):
        cal = IcsCalendarStream.calendar_from_ics(ics)
    assert [e.summary for e in cal.timeline] == ["Kept"]
    assert [tz.tz_id for tz in cal.timezones] == ["America/New_York"]
