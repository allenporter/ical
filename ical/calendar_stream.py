"""The core, a collection of Calendar and Scheduling objects.

This is an example of parsing an ics file as a stream of calendar objects:
```python
from pathlib import Path
from ical.calendar_stream import IcsCalendarStream

filename = Path("example/calendar.ics")
with filename.open() as ics_file:
    stream = IcsCalendarStream.from_ics(ics_file.read())
    print("File contains %s calendar(s)", len(stream.calendars))
```

You can encode a calendar stream as ics content calling the `ics()` method on
the `IcsCalendarStream`:

```python
from pathlib import Path

filename = Path("/tmp/output.ics")
with filename.open(mode="w") as ics_file:
    ics_file.write(stream.ics())
```

Fetching a remote ics file without blocking the event loop requires the
optional `ical[async]` extra (which installs `aiohttp`):

```python
from ical.calendar_stream import IcsCalendarStream

stream = await IcsCalendarStream.from_url("https://example.com/calendar.ics")
```

"""

from __future__ import annotations

import base64
import logging
from typing import TYPE_CHECKING, Any

from pydantic import Field

from .calendar import CALENDAR_COMPONENT_KEYS, Calendar
from .component import ComponentModel
from .parsing.component import (
    EncodeOptions,
    ParsedComponent,
    encode_content,
    parse_content,
)
from .exceptions import CalendarFetchError, CalendarParseError
from .types.extra import ExtraComponent, parse_extra_component

if TYPE_CHECKING:
    import aiohttp

_LOGGER = logging.getLogger(__name__)

__all__ = ["CalendarStream", "EncodeOptions", "IcsCalendarStream"]

_ASYNC_EXTRA_ERROR = (
    "The aiohttp library is required for async URL fetching. Install it "
    "with the optional extra: `pip install ical[async]`"
)


def _encode_basic_auth(username: str, password: str) -> str:
    """Encode HTTP Basic Authentication credentials for the Authorization header."""
    try:
        from aiohttp import encode_basic_auth  # noqa: PLC0415
    except ImportError:
        if ":" in username:
            raise ValueError(
                'A ":" is not allowed in username (RFC 7617#section-2)'
            ) from None
        creds = f"{username}:{password}".encode()
        return f"Basic {base64.b64encode(creds).decode('ascii')}"
    return encode_basic_auth(username, password)


def _validate_strict_stream(components: list[ParsedComponent]) -> None:
    """Reject empty streams, non-VCALENDAR roots, and unknown VCALENDAR entries."""
    if not components:
        raise CalendarParseError("Calendar stream is empty")
    for component in components:
        if component.name != "vcalendar":
            raise CalendarParseError(
                f"Expected VCALENDAR root component, got {component.name.upper()}"
            )
        for prop in component.properties:
            if prop.name in CALENDAR_COMPONENT_KEYS:
                raise CalendarParseError(
                    f"The calendar is not valid: {prop.name.upper()} must be a component block"
                )
        for subcomponent in component.components:
            if subcomponent.name not in CALENDAR_COMPONENT_KEYS:
                raise CalendarParseError(
                    f"Unsupported component {subcomponent.name.upper()} inside VCALENDAR"
                )


def _calendar_dict_from_component(component: ParsedComponent) -> dict[str, Any]:
    """Convert a VCALENDAR ParsedComponent to a dict, preserving unknown sub-components."""
    result: dict[str, Any] = {}
    for prop in component.properties:
        result.setdefault(prop.name, []).append(prop)
    extra_components: list[ExtraComponent] = []
    for subcomponent in component.components:
        if subcomponent.name in CALENDAR_COMPONENT_KEYS:
            result.setdefault(subcomponent.name, []).append(subcomponent.as_dict())
        else:
            extra_components.append(parse_extra_component(subcomponent))
    if extra_components:
        result["extra_components"] = extra_components
    return result


class CalendarStream(ComponentModel):
    """A container that is a collection of calendaring information.

    Supports parsing and encoding RFC 5545 calendar streams. See
    `IcsCalendarStream` for convenience helpers working with single calendars.
    """

    calendars: list[Calendar] = Field(alias="vcalendar", default_factory=list)

    @classmethod
    def from_ics(cls, content: str, *, strict: bool = False) -> CalendarStream:
        """Factory method to create a new instance from an rfc5545 iCalendar content.

        When `strict=True`, raise `CalendarParseError` if the stream is empty,
        contains any non-`VCALENDAR` root component, contains a component-named
        property on `VCALENDAR`, or contains an unrecognized sub-component
        directly inside `VCALENDAR`. This check composes with
        `allow_partial_parse()`, which only skips malformed known components.
        """
        components = parse_content(content)
        if strict:
            _validate_strict_stream(components)
        result: dict[str, list] = {"vcalendar": []}
        for component in components:
            if component.name == "vcalendar":
                result["vcalendar"].append(_calendar_dict_from_component(component))
            else:
                result.setdefault(component.name, []).append(component.as_dict())
        _LOGGER.debug("Parsing object %s", result)
        return cls(**result)

    @classmethod
    async def from_url(
        cls,
        url: str,
        session: aiohttp.ClientSession | None = None,
        username: str | None = None,
        password: str | None = None,
    ) -> CalendarStream:
        """Async factory method to fetch and parse an rfc5545 iCalendar url.

        This avoids blocking the event loop while fetching a remote ics file
        (e.g. a calendar subscription url), which is useful for applications
        such as Home Assistant that are built on asyncio. Parsing the fetched
        content happens synchronously since it is fast and CPU-bound.

        This requires the optional `aiohttp` dependency, installable with the
        `ical[async]` extra. An existing `aiohttp.ClientSession` may be
        passed in to reuse connection pooling; otherwise a session is created
        and closed automatically for this single request.

        Optional HTTP Basic Authentication credentials may be provided via
        `username` and `password` (`username` is required if `password` is
        specified):

        ```python
        stream = await CalendarStream.from_url(
            "https://example.com/calendar.ics",
            username="user",
            password="secret",
        )
        ```
        """
        if password is not None and username is None:
            raise ValueError("username must be provided when password is specified")

        try:
            import aiohttp  # noqa: PLC0415
        except ImportError as err:
            raise ImportError(_ASYNC_EXTRA_ERROR) from err

        headers: dict[str, str] | None = None
        if username is not None:
            headers = {
                "Authorization": _encode_basic_auth(username, password or ""),
            }

        async def _fetch(active_session: aiohttp.ClientSession) -> str:
            try:
                async with active_session.get(url, headers=headers) as response:
                    response.raise_for_status()
                    return await response.text()
            except aiohttp.ClientError as err:
                raise CalendarFetchError(
                    f"Failed to fetch calendar from url {url!r}: {err}"
                ) from err

        if session is not None:
            content = await _fetch(session)
        else:
            async with aiohttp.ClientSession() as owned_session:
                content = await _fetch(owned_session)
        return cls.from_ics(content)

    def ics(self, *, options: EncodeOptions | None = None) -> str:
        """Encode the calendar stream as an rfc5545 iCalendar Stream content.

        Pass `options=EncodeOptions(crlf=True)` to emit RFC 5545 §3.1 CRLF
        (`\\r\\n`) line endings, including a trailing CRLF on non-empty streams.
        """
        return encode_content(
            self.__encode_component_root__().components, options=options
        )


class IcsCalendarStream(CalendarStream):
    """A calendar stream that supports parsing and encoding ICS."""

    @classmethod
    def calendar_from_ics(cls, content: str, *, strict: bool = False) -> Calendar:
        """Load a single calendar from an ics string.

        See `from_ics` for details on `strict=True`.
        """
        stream = cls.from_ics(content, strict=strict)
        return cls._single_calendar(stream)

    @classmethod
    async def calendar_from_url(
        cls,
        url: str,
        session: aiohttp.ClientSession | None = None,
        username: str | None = None,
        password: str | None = None,
    ) -> Calendar:
        """Async convenience method to fetch and load a single calendar from a url.

        See `from_url` for details on the optional `ical[async]` dependency,
        the `session` argument, and HTTP Basic Authentication (`username` and
        `password`).
        """
        stream = await cls.from_url(
            url,
            session=session,
            username=username,
            password=password,
        )
        return cls._single_calendar(stream)

    @staticmethod
    def _single_calendar(stream: CalendarStream) -> Calendar:
        """Return the single calendar in the stream, or raise an error."""
        if len(stream.calendars) == 1:
            return stream.calendars[0]
        if len(stream.calendars) == 0:
            return Calendar()
        raise CalendarParseError("Calendar Stream had more than one calendar")

    @classmethod
    def calendar_to_ics(
        cls, calendar: Calendar, *, options: EncodeOptions | None = None
    ) -> str:
        """Serialize a calendar as an ICS stream.

        Pass `options=EncodeOptions(crlf=True)` to emit RFC 5545 §3.1 CRLF
        (`\\r\\n`) line endings, including a trailing CRLF.
        """
        stream = cls(vcalendar=[calendar])
        return stream.ics(options=options)
