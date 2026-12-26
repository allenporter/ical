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

import logging
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from pydantic import Field

from .calendar import Calendar
from .component import ComponentModel
from .parsing.component import (
    EncodeOptions,
    encode_content,
    parse_content,
)
from .exceptions import CalendarFetchError, CalendarParseError

if TYPE_CHECKING:
    import aiohttp

_LOGGER = logging.getLogger(__name__)

__all__ = ["CalendarStream", "EncodeOptions", "IcsCalendarStream"]

_ASYNC_EXTRA_ERROR = (
    "The aiohttp library is required for async URL fetching. Install it "
    "with the optional extra: `pip install ical[async]`"
)


async def _read_limited(
    response: aiohttp.ClientResponse, url: str, max_bytes: int
) -> str:
    """Read a response body, raising if it is larger than max_bytes."""
    chunks: list[bytes] = []
    total = 0
    async for chunk in response.content.iter_chunked(8192):
        total += len(chunk)
        if total > max_bytes:
            raise CalendarParseError(
                f"Calendar from url {url!r} exceeds the maximum size "
                f"of {max_bytes} bytes"
            )
        chunks.append(chunk)
    return b"".join(chunks).decode(response.charset or "utf-8")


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
        contains a non-`VCALENDAR` root component, omits or duplicates
        `VERSION` or uses a value other than `"2.0"`, contains a
        component-named property, or contains an unrecognized sub-component.
        Top-level `VCALENDAR` `X-*` extension components (RFC 5545 `x-name`)
        are accepted and preserved in `Calendar.extra_components` unless they
        contain nested modeled or invalidly named components. This check
        composes with `allow_partial_parse()`, which only skips malformed
        known components.
        """
        components = parse_content(content)
        if strict and not components:
            raise CalendarParseError("Calendar stream is empty")
        calendars: list[Calendar] = []
        for component in components:
            if component.name == "vcalendar":
                calendars.append(
                    Calendar._from_parsed_component(component, strict=strict)
                )
            elif strict:
                raise CalendarParseError(
                    f"Unsupported component {component.name.upper()} inside STREAM"
                )
        return cls(calendars=calendars)

    @classmethod
    async def from_url(
        cls,
        url: str,
        session: aiohttp.ClientSession | None = None,
        username: str | None = None,
        password: str | None = None,
        timeout: aiohttp.ClientTimeout | float | None = None,
        headers: Mapping[str, str] | None = None,
        max_bytes: int | None = None,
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

        Optional request options may be provided:

        - `timeout`: total request timeout in seconds or an
          `aiohttp.ClientTimeout`.
        - `headers`: extra HTTP headers sent with the request, such as
          `User-Agent` or `If-None-Match`.
        - `max_bytes`: maximum response size in bytes; a larger response
          raises `CalendarParseError`.
        """
        if password is not None and username is None:
            raise ValueError("username must be provided when password is specified")

        try:
            import aiohttp  # noqa: PLC0415
        except ImportError as err:
            raise ImportError(_ASYNC_EXTRA_ERROR) from err

        request_headers = dict(headers) if headers is not None else {}
        if username is not None:
            request_headers["Authorization"] = aiohttp.encode_basic_auth(
                username, password or ""
            )
        request_timeout: aiohttp.ClientTimeout | None = None
        if timeout is not None:
            request_timeout = (
                timeout
                if isinstance(timeout, aiohttp.ClientTimeout)
                else aiohttp.ClientTimeout(total=timeout)
            )

        async def _fetch(active_session: aiohttp.ClientSession) -> str:
            request_kwargs: dict[str, Any] = {}
            if request_headers:
                request_kwargs["headers"] = request_headers
            if request_timeout is not None:
                request_kwargs["timeout"] = request_timeout
            try:
                async with active_session.get(url, **request_kwargs) as response:
                    response.raise_for_status()
                    if max_bytes is not None:
                        return await _read_limited(response, url, max_bytes)
                    return await response.text()
            except (aiohttp.ClientError, TimeoutError) as err:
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
        timeout: aiohttp.ClientTimeout | float | None = None,
        headers: Mapping[str, str] | None = None,
        max_bytes: int | None = None,
    ) -> Calendar:
        """Async convenience method to fetch and load a single calendar from a url.

        See `from_url` for details on the optional `ical[async]` dependency,
        the `session` argument, HTTP Basic Authentication (`username` and
        `password`), and the `timeout`, `headers`, and `max_bytes` options.
        """
        stream = await cls.from_url(
            url,
            session=session,
            username=username,
            password=password,
            timeout=timeout,
            headers=headers,
            max_bytes=max_bytes,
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
