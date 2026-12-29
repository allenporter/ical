"""Calendar availability components (RFC 7953).

Unlike events (which mark individual occupied appointments), an `Availability`
component (`VAVAILABILITY`) describes when a user is generally available or
unavailable for scheduling—for example, regular working hours, office hours, or
a vacation block.

An `Availability` covers an optional time range (or all time when `dtstart`
and `dtend`/`duration` are omitted). Within that range, time is treated as
busy by default according to `busytype` (`BUSY-UNAVAILABLE` unless set
otherwise). Nested `Available` (`AVAILABLE`) subcomponents carve out the
free time slots within that range, and can repeat using standard recurrence
rules (such as Monday-Friday, 9am-5pm).

Multiple `Availability` components can exist on a calendar with different
`priority` values so a higher-priority schedule (such as a holiday or travel
week) overrides a lower-priority baseline schedule.

To turn these availability rules (together with events and any existing
free/busy blocks) into a flat, privacy-safe UTC `FreeBusy` (`VFREEBUSY`)
snapshot for a specific time window, call `Calendar.evaluate_freebusy`.
"""

from __future__ import annotations

from collections.abc import Sequence
import datetime
from typing import Annotated, NamedTuple, Self

from pydantic import Field, StringConstraints, field_validator, model_validator

from .component import (
    ComponentModel,
    add_rdate_period_value_param,
    validate_uid_non_empty,
    validate_uid_present,
    validate_until_dtstart,
)
from .event import Event, EventStatus
from .freebusy import FreeBusy
from .parse_context import get_parse_context
from .parsing.component import ParsedComponent
from .parsing.property import ParsedProperty
from .recurrence import (
    as_rrule,
    filter_unsupported_rscale_overrides,
    find_unexpandable_rscale_uids,
)
from .rrule.ruleset import between
from .timeline import calendar_timeline
from .types import (
    CalAddress,
    Classification,
    ExtensibleEnum,
    ExtraProperty,
    Link,
    Period,
    Priority,
    Recur,
    RecurrenceId,
    Uri,
)
from .types.data_types import DATA_TYPE, PropertySpec
from .types.duration import add_duration
from .types.uri import StrictUri
from .types.extra import is_valid_rfc_name
from .types.period import FreeBusyType
from .util import dtstamp_factory, uid_factory

__all__ = ["Availability", "Available", "BusyType"]


@DATA_TYPE.register("BUSYTYPE")
class BusyType(ExtensibleEnum):
    """Default busy time type for a VAVAILABILITY component (RFC 7953 §3.2)."""

    BUSY = "BUSY"
    """Time is busy due to scheduled activity."""

    BUSY_UNAVAILABLE = "BUSY-UNAVAILABLE"
    """Time is unavailable for scheduling (default)."""

    BUSY_TENTATIVE = "BUSY-TENTATIVE"
    """Time is tentatively busy."""

    @classmethod
    def _missing_(cls, value: object) -> Self | None:
        """Allow iana-token/x-name values while rejecting FREE and invalid tokens."""
        if (
            not isinstance(value, str)
            or not is_valid_rfc_name(value)
            or value.upper() == "FREE"
        ):
            return None
        return super()._missing_(value)

    @classmethod
    def __parse_property_value__(cls, prop: ParsedProperty) -> Self:
        """Parse a BUSYTYPE property value."""
        return cls(prop.value)


def _validate_aware_datetime(
    value: datetime.datetime | None, field_name: str
) -> datetime.datetime | None:
    """Require UTC or TZID-qualified DATE-TIME per RFC 7953 §3.1 (no floating time)."""
    if value is not None and value.tzinfo is None:
        raise ValueError(
            f"{field_name} must be a UTC or TZID-qualified DATE-TIME (floating time is not allowed)"
        )
    return value


def _validate_non_negative_duration(
    value: datetime.timedelta | None,
) -> datetime.timedelta | None:
    """Reject negative DURATION values on VAVAILABILITY/AVAILABLE."""
    if value is not None and value < datetime.timedelta(0):
        raise ValueError("DURATION must be non-negative")
    return value


class Available(ComponentModel):
    """An AVAILABLE subcomponent marking free time inside a VAVAILABILITY (RFC 7953 §3.1)."""

    dtstamp: datetime.datetime = Field(default_factory=lambda: dtstamp_factory())
    """Date and time when the AVAILABLE subcomponent was created or last revised."""

    uid: str = Field(default_factory=lambda: uid_factory())
    """Persistent globally unique identifier for this AVAILABLE subcomponent."""

    dtstart: datetime.datetime
    """Start of the available time window (UTC or TZID-qualified DATE-TIME)."""

    dtend: datetime.datetime | None = None
    """End of the available time window (mutually exclusive with duration)."""

    duration: datetime.timedelta | None = None
    """Duration of the available time window (mutually exclusive with dtend)."""

    created: datetime.datetime | None = None
    """Date and time when the available subcomponent was created."""

    description: str | None = None
    """Description of this available time window."""

    last_modified: datetime.datetime | None = Field(alias="last-modified", default=None)
    """Date and time when the available subcomponent was last modified."""

    location: str | None = None
    """Location associated with this available time window."""

    recurrence_id: RecurrenceId | None = Field(alias="recurrence-id", default=None)
    """Specific recurrence instance overridden by this AVAILABLE subcomponent."""

    rrule: Recur | None = None
    """Recurrence rule for repeating available time windows."""

    summary: str | None = None
    """Short summary of this available time window."""

    categories: list[str] = Field(default_factory=list)
    """Categories associated with this available time window."""

    comment: list[str] = Field(default_factory=list)
    """Comments associated with this available time window."""

    contacts: list[str] = Field(alias="contact", default_factory=list)
    """Contacts associated with this available time window."""

    concept: Annotated[list[StrictUri], PropertySpec(allowed_value_type="URI")] = Field(
        default_factory=list
    )
    """Formal URI categories for this available time window (RFC 9253 Section 8.1)."""

    refid: Annotated[
        list[Annotated[str, StringConstraints(min_length=1)]],
        PropertySpec(allowed_value_type="TEXT"),
    ] = Field(default_factory=list)
    """Grouping keys associating related calendar entities (RFC 9253 Section 8.3)."""

    link: list[Link] = Field(default_factory=list)
    """Typed relationship links associated with this component (RFC 9253 Section 8.2)."""

    exdate: list[datetime.datetime] = Field(default_factory=list)
    """Exception date-times excluded from the recurrence set."""

    rdate: list[datetime.datetime | Period] = Field(default_factory=list)
    """Additional recurrence date-times or periods."""

    extras: list[ExtraProperty] = Field(default_factory=list)
    """Additional x-prop or iana-prop properties."""

    def __encode_component__(self, name: str) -> ParsedComponent:
        """Encode component properties, adding VALUE=PERIOD for Period RDATEs."""
        return add_rdate_period_value_param(
            super().__encode_component__(name), self.rdate
        )

    _validate_uid_present = model_validator(mode="before")(validate_uid_present)
    _validate_uid_non_empty = field_validator("uid", mode="after")(
        validate_uid_non_empty
    )
    _validate_until_dtstart = model_validator(mode="after")(validate_until_dtstart)

    @field_validator("dtstart", "dtend", mode="after")
    @classmethod
    def _validate_datetimes(
        cls, value: datetime.datetime | None
    ) -> datetime.datetime | None:
        return _validate_aware_datetime(value, "AVAILABLE DATE-TIME")

    @field_validator("recurrence_id", mode="after")
    @classmethod
    def _validate_recurrence_id(cls, value: RecurrenceId | None) -> RecurrenceId | None:
        if value is not None:
            dt_val = RecurrenceId.to_value(value)
            if not isinstance(dt_val, datetime.datetime) or dt_val.tzinfo is None:
                raise ValueError(
                    "AVAILABLE RECURRENCE-ID must be a UTC or TZID-qualified DATE-TIME"
                )
        return value

    @field_validator("exdate", mode="after")
    @classmethod
    def _validate_exdate(
        cls, values: list[datetime.datetime]
    ) -> list[datetime.datetime]:
        for value in values:
            _validate_aware_datetime(value, "AVAILABLE EXDATE")
        return values

    @field_validator("rdate", mode="after")
    @classmethod
    def _validate_rdate(
        cls, values: list[datetime.datetime | Period]
    ) -> list[datetime.datetime | Period]:
        for value in values:
            if isinstance(value, Period):
                _validate_aware_datetime(value.start, "AVAILABLE RDATE")
                _validate_aware_datetime(value.end, "AVAILABLE RDATE")
            else:
                _validate_aware_datetime(value, "AVAILABLE RDATE")
        return values

    @field_validator("duration", mode="after")
    @classmethod
    def _validate_duration(
        cls, value: datetime.timedelta | None
    ) -> datetime.timedelta | None:
        return _validate_non_negative_duration(value)

    @model_validator(mode="after")
    def _validate_time_range(self) -> Self:
        """Enforce mutually exclusive DTEND/DURATION and DTEND >= DTSTART."""
        if self.dtend is not None and self.duration is not None:
            raise ValueError("AVAILABLE must not specify both DTEND and DURATION")
        if self.dtend is not None and self.dtend < self.dtstart:
            raise ValueError("AVAILABLE DTEND must be equal to or after DTSTART")
        return self


class Availability(ComponentModel):
    """A VAVAILABILITY component describing user availability (RFC 7953 §3.1)."""

    dtstamp: datetime.datetime = Field(default_factory=lambda: dtstamp_factory())
    """Date and time when the VAVAILABILITY component was created or last revised."""

    uid: str = Field(default_factory=lambda: uid_factory())
    """Persistent globally unique identifier for this VAVAILABILITY component."""

    busytype: BusyType = BusyType.BUSY_UNAVAILABLE
    """Default busy time type outside AVAILABLE windows (default BUSY-UNAVAILABLE)."""

    classification: Classification | None = Field(alias="class", default=None)
    """Access classification for the availability component."""

    created: datetime.datetime | None = None
    """Date and time when the availability component was created."""

    description: str | None = None
    """Description of the availability component."""

    dtstart: datetime.datetime | None = None
    """Optional start of the availability range (unbounded if omitted)."""

    dtend: datetime.datetime | None = None
    """Optional end of the availability range (mutually exclusive with duration)."""

    duration: datetime.timedelta | None = None
    """Optional duration of the availability range (requires dtstart, excludes dtend)."""

    last_modified: datetime.datetime | None = Field(alias="last-modified", default=None)
    """Date and time when the availability component was last modified."""

    location: str | None = None
    """Location associated with the availability component."""

    organizer: CalAddress | None = None
    """Calendar user associated with the published availability."""

    priority: Priority | None = None
    """Priority (0/omitted lowest, 9..1 ascending) used when combining components."""

    sequence: int | None = None
    """Revision sequence number of the availability component."""

    summary: str | None = None
    """Short summary of the availability component."""

    url: Uri | None = None
    """URL associated with the availability component."""

    categories: list[str] = Field(default_factory=list)
    """Categories associated with the availability component."""

    comment: list[str] = Field(default_factory=list)
    """Comments associated with the availability component."""

    contacts: list[str] = Field(alias="contact", default_factory=list)
    """Contacts associated with the availability component."""

    concept: Annotated[list[StrictUri], PropertySpec(allowed_value_type="URI")] = Field(
        default_factory=list
    )
    """Formal URI categories for the availability component (RFC 9253 Section 8.1)."""

    refid: Annotated[
        list[Annotated[str, StringConstraints(min_length=1)]],
        PropertySpec(allowed_value_type="TEXT"),
    ] = Field(default_factory=list)
    """Grouping keys associating related calendar entities (RFC 9253 Section 8.3)."""

    link: list[Link] = Field(default_factory=list)
    """Typed relationship links associated with this component (RFC 9253 Section 8.2)."""

    available: list[Available] = Field(default_factory=list)
    """Nested AVAILABLE subcomponents marking free periods within this range."""

    extras: list[ExtraProperty] = Field(default_factory=list)
    """Additional x-prop or iana-prop properties."""

    _validate_uid_present = model_validator(mode="before")(validate_uid_present)
    _validate_uid_non_empty = field_validator("uid", mode="after")(
        validate_uid_non_empty
    )

    @field_validator("dtstart", "dtend", mode="after")
    @classmethod
    def _validate_datetimes(
        cls, value: datetime.datetime | None
    ) -> datetime.datetime | None:
        return _validate_aware_datetime(value, "VAVAILABILITY DATE-TIME")

    @field_validator("duration", mode="after")
    @classmethod
    def _validate_duration(
        cls, value: datetime.timedelta | None
    ) -> datetime.timedelta | None:
        return _validate_non_negative_duration(value)

    @model_validator(mode="after")
    def _validate_time_range(self) -> Self:
        """Enforce RFC 7953 §3.1 DTSTART/DTEND/DURATION rules on VAVAILABILITY."""
        if self.dtend is not None and self.duration is not None:
            raise ValueError("VAVAILABILITY must not specify both DTEND and DURATION")
        if self.duration is not None and self.dtstart is None:
            raise ValueError("VAVAILABILITY DURATION requires DTSTART")
        if (
            self.dtstart is not None
            and self.dtend is not None
            and self.dtend < self.dtstart
        ):
            raise ValueError("VAVAILABILITY DTEND must be equal to or after DTSTART")
        return self

    @model_validator(mode="after")
    def _validate_unsupported_rscale_overrides(self) -> Self:
        """Reject or drop RECURRENCE-ID overrides for unexpandable RSCALE AVAILABLE masters (RFC 7529 §6)."""
        unexpandable_uids = find_unexpandable_rscale_uids(self.available)
        if not unexpandable_uids:
            return self
        skip_invalid = get_parse_context().skip_invalid_components
        # Slice-assign in place so `validate_assignment=True` does not re-enter validation.
        self.available[:] = filter_unsupported_rscale_overrides(
            self.available, unexpandable_uids, skip_invalid=skip_invalid
        )
        return self


_UTC_MIN = datetime.datetime.min.replace(tzinfo=datetime.UTC)
_BUSYTYPE_PRECEDENCE: dict[str, int] = {
    FreeBusyType.BUSY: 4,
    FreeBusyType.BUSY_UNAVAILABLE: 3,
    FreeBusyType.BUSY_TENTATIVE: 2,
}


def _fbtype_precedence(fbtype: FreeBusyType | None) -> int:
    """Return RFC 7953 §4 busy-type precedence (BUSY > BUSY-UNAVAILABLE > BUSY-TENTATIVE > FREE)."""
    if fbtype is None:
        return 0
    return _BUSYTYPE_PRECEDENCE.get(fbtype, 1)


def _priority_rank(priority: Priority | None) -> int:
    """Return RFC 7953 §4 priority rank (0/omitted lowest -> 0; 9..1 ascending -> 1..9)."""
    if priority is None or priority == 0:
        return 0
    return 10 - priority


def _availability_window(
    availability: Availability,
    query_start: datetime.datetime,
    query_end: datetime.datetime,
) -> tuple[datetime.datetime, datetime.datetime] | None:
    """Return the availability component's UTC span clipped to `[query_start, query_end)`."""
    va_start = (
        availability.dtstart.astimezone(datetime.UTC)
        if availability.dtstart is not None
        else query_start
    )
    if availability.dtend is not None:
        va_end = availability.dtend.astimezone(datetime.UTC)
    elif availability.duration is not None and availability.dtstart is not None:
        try:
            va_end = add_duration(
                availability.dtstart, availability.duration
            ).astimezone(datetime.UTC)
        except OverflowError:
            va_end = query_end
    else:
        va_end = query_end
    clip_start = max(va_start, query_start)
    clip_end = min(va_end, query_end)
    if clip_end <= clip_start:
        return None
    return (clip_start, clip_end)


def _expand_available_instance(
    avail: Available,
    clip_start: datetime.datetime,
    clip_end: datetime.datetime,
    overridden_rids: set[datetime.datetime],
) -> list[tuple[datetime.datetime, datetime.datetime]]:
    """Expand a single AVAILABLE subcomponent to clipped UTC intervals."""
    dt_rdates: list[datetime.datetime | datetime.date | Period] = []
    period_rdates: list[Period] = []
    for rd in avail.rdate:
        if isinstance(rd, Period):
            period_rdates.append(rd)
        else:
            dt_rdates.append(rd)

    exdates_utc = {ex.astimezone(datetime.UTC) for ex in avail.exdate}
    excluded_utc = exdates_utc | overridden_rids

    if avail.dtend is not None:
        base_dur = avail.dtend.astimezone(datetime.UTC) - avail.dtstart.astimezone(
            datetime.UTC
        )
    elif avail.duration is not None:
        base_dur = avail.duration
    else:
        base_dur = datetime.timedelta(0)

    windows: list[tuple[datetime.datetime, datetime.datetime]] = []
    if base_dur > datetime.timedelta(0):
        if avail.rrule is not None or dt_rdates:
            ruleset = as_rrule(avail.rrule, dt_rdates, avail.exdate, avail.dtstart)
            assert ruleset is not None
            # Include a small cushion before clip_start so DST transitions never
            # clip an occurrence that starts before clip_start and overlaps it,
            # clamping to UTC min so huge AVAILABLE spans cannot raise OverflowError.
            try:
                search_start = clip_start - base_dur - datetime.timedelta(hours=2)
            except OverflowError:
                search_start = _UTC_MIN
            occurrences = [
                occ
                for occ in between(ruleset, search_start, clip_end)
                if isinstance(occ, datetime.datetime)
                and occ.astimezone(datetime.UTC) not in overridden_rids
            ]
        elif avail.dtstart.astimezone(datetime.UTC) not in excluded_utc:
            occurrences = [avail.dtstart]
        else:
            occurrences = []

        for occ in occurrences:
            occ_utc = occ.astimezone(datetime.UTC)
            try:
                if avail.duration is not None:
                    end_utc = add_duration(occ, avail.duration).astimezone(datetime.UTC)
                else:
                    end_utc = occ_utc + base_dur
            except OverflowError:
                end_utc = clip_end
            c_start = max(occ_utc, clip_start)
            c_end = min(end_utc, clip_end)
            if c_end > c_start:
                windows.append((c_start, c_end))

    for period in period_rdates:
        p_start = period.start.astimezone(datetime.UTC)
        if p_start in excluded_utc:
            continue
        p_end = period.end_value.astimezone(datetime.UTC)
        c_start = max(p_start, clip_start)
        c_end = min(p_end, clip_end)
        if c_end > c_start:
            windows.append((c_start, c_end))

    return windows


def _expand_available_group(
    availables: Sequence[Available],
    clip_start: datetime.datetime,
    clip_end: datetime.datetime,
) -> list[tuple[datetime.datetime, datetime.datetime]]:
    """Expand all AVAILABLE subcomponents, applying RECURRENCE-ID overrides."""
    overrides_by_uid: dict[str, set[datetime.datetime]] = {}
    for avail in availables:
        if avail.recurrence_id is not None:
            rid_dt = RecurrenceId.to_value(avail.recurrence_id)
            if isinstance(rid_dt, datetime.datetime):
                overrides_by_uid.setdefault(avail.uid, set()).add(
                    rid_dt.astimezone(datetime.UTC)
                )

    windows: list[tuple[datetime.datetime, datetime.datetime]] = []
    for avail in availables:
        overridden = (
            set()
            if avail.recurrence_id is not None
            else overrides_by_uid.get(avail.uid, set())
        )
        windows.extend(
            _expand_available_instance(avail, clip_start, clip_end, overridden)
        )
    return windows


def _collect_overlay_segments(
    events: Sequence[Event],
    freebusy: Sequence[FreeBusy],
    query_start: datetime.datetime,
    query_end: datetime.datetime,
    viewer_tz: datetime.tzinfo,
) -> list[tuple[datetime.datetime, datetime.datetime, FreeBusyType]]:
    """Collect busy intervals from VEVENT and VFREEBUSY components."""
    segments: list[tuple[datetime.datetime, datetime.datetime, FreeBusyType]] = []

    if events:
        for event in calendar_timeline(list(events), viewer_tz).overlapping(
            query_start, query_end
        ):
            if event.transparency and event.transparency.upper() == "TRANSPARENT":
                continue
            if event.status == EventStatus.CANCELLED:
                continue
            fbtype = (
                FreeBusyType.BUSY_TENTATIVE
                if event.status == EventStatus.TENTATIVE
                else FreeBusyType.BUSY
            )
            timespan = event.timespan_of(viewer_tz)
            c_start = max(timespan.start.astimezone(datetime.UTC), query_start)
            c_end = min(timespan.end.astimezone(datetime.UTC), query_end)
            if c_end > c_start:
                segments.append((c_start, c_end, fbtype))

    for fb in freebusy:
        for period in fb.freebusy:
            fbtype = period.free_busy_type or FreeBusyType.BUSY
            if fbtype == FreeBusyType.FREE:
                continue
            c_start = max(period.start.astimezone(datetime.UTC), query_start)
            c_end = min(period.end_value.astimezone(datetime.UTC), query_end)
            if c_end > c_start:
                segments.append((c_start, c_end, fbtype))

    return segments


def _merge_freebusy_segments(
    segments: list[tuple[datetime.datetime, datetime.datetime, FreeBusyType]],
) -> list[tuple[datetime.datetime, datetime.datetime, FreeBusyType]]:
    """Merge touching or overlapping segments that share the same FreeBusyType."""
    if not segments:
        return []
    merged = [segments[0]]
    for start, end, fbtype in segments[1:]:
        prev_start, prev_end, prev_type = merged[-1]
        if prev_type == fbtype and start <= prev_end:
            merged[-1] = (prev_start, max(prev_end, end), prev_type)
        else:
            merged.append((start, end, fbtype))
    return merged


class _AvailabilityLayer(NamedTuple):
    """A VAVAILABILITY component clipped to the query window with expanded AVAILABLE slots."""

    busytype: FreeBusyType
    start: datetime.datetime
    end: datetime.datetime
    available_windows: list[tuple[datetime.datetime, datetime.datetime]]


def _group_availability_by_priority(
    availability: Sequence[Availability],
    query_start: datetime.datetime,
    query_end: datetime.datetime,
) -> tuple[dict[int, list[_AvailabilityLayer]], set[datetime.datetime]]:
    """Clip VAVAILABILITY components to the query window and group by priority rank."""
    layers_by_rank: dict[int, list[_AvailabilityLayer]] = {}
    boundaries: set[datetime.datetime] = set()
    for item in availability:
        win = _availability_window(item, query_start, query_end)
        if win is None:
            continue
        va_start, va_end = win
        avail_windows = _expand_available_group(item.available, va_start, va_end)
        layer = _AvailabilityLayer(
            busytype=FreeBusyType(str(item.busytype)),
            start=va_start,
            end=va_end,
            available_windows=avail_windows,
        )
        layers_by_rank.setdefault(_priority_rank(item.priority), []).append(layer)
        boundaries.add(va_start)
        boundaries.add(va_end)
        for aw_start, aw_end in avail_windows:
            boundaries.add(aw_start)
            boundaries.add(aw_end)
    return layers_by_rank, boundaries


def _resolve_interval_busytype(
    seg_start: datetime.datetime,
    seg_end: datetime.datetime,
    ordered_ranks: Sequence[int],
    layers_by_rank: dict[int, list[_AvailabilityLayer]],
    overlay_segments: Sequence[
        tuple[datetime.datetime, datetime.datetime, FreeBusyType]
    ],
) -> FreeBusyType | None:
    """Resolve the winning busy type for one elementary interval `[seg_start, seg_end)`.

    Walks VAVAILABILITY priority ranks from lowest to highest so higher-priority
    components override lower ones (including carving out FREE), resolves equal-
    priority ties by BUSYTYPE precedence, and finally overlays VEVENT/VFREEBUSY
    busy intervals.
    """
    state: FreeBusyType | None = None

    # Apply VAVAILABILITY priority layers from lowest rank (0) to highest (9).
    for rank in ordered_ranks:
        covered = False
        rank_state: FreeBusyType | None = None
        for layer in layers_by_rank[rank]:
            if not (layer.start <= seg_start and seg_end <= layer.end):
                continue
            covered = True
            # Inside a VAVAILABILITY, an AVAILABLE window carves out FREE (None).
            entry_state: FreeBusyType | None = layer.busytype
            for aw_start, aw_end in layer.available_windows:
                if aw_start <= seg_start and seg_end <= aw_end:
                    entry_state = None
                    break
            # Equal-priority tie-break: BUSY > BUSY-UNAVAILABLE > BUSY-TENTATIVE > FREE.
            if _fbtype_precedence(entry_state) > _fbtype_precedence(rank_state):
                rank_state = entry_state
        if covered:
            state = rank_state

    # Overlay opaque non-cancelled VEVENT and VFREEBUSY busy periods.
    for ov_start, ov_end, ov_type in overlay_segments:
        if (
            ov_start <= seg_start
            and seg_end <= ov_end
            and _fbtype_precedence(ov_type) >= _fbtype_precedence(state)
        ):
            state = ov_type

    return state


def _sweep_busy_segments(
    boundaries: set[datetime.datetime],
    layers_by_rank: dict[int, list[_AvailabilityLayer]],
    overlay_segments: Sequence[
        tuple[datetime.datetime, datetime.datetime, FreeBusyType]
    ],
) -> list[tuple[datetime.datetime, datetime.datetime, FreeBusyType]]:
    """Sweep elementary intervals between change points and merge adjacent identical states."""
    ordered_ranks = sorted(layers_by_rank)
    points = sorted(boundaries)
    raw_segments: list[tuple[datetime.datetime, datetime.datetime, FreeBusyType]] = []
    for seg_idx in range(len(points) - 1):
        seg_start = points[seg_idx]
        seg_end = points[seg_idx + 1]
        state = _resolve_interval_busytype(
            seg_start, seg_end, ordered_ranks, layers_by_rank, overlay_segments
        )
        if state is not None:
            raw_segments.append((seg_start, seg_end, state))
    return _merge_freebusy_segments(raw_segments)


def evaluate_freebusy(
    start: datetime.datetime,
    end: datetime.datetime,
    *,
    availability: Sequence[Availability] = (),
    events: Sequence[Event] = (),
    freebusy: Sequence[FreeBusy] = (),
    tzinfo: datetime.tzinfo | None = None,
) -> FreeBusy:
    """Evaluate availability, events, and free/busy components over `[start, end)`.

    Combines `VAVAILABILITY` components in `PRIORITY` order (0/omitted lowest,
    9..1 ascending), carves out recurring `AVAILABLE` windows, overlays opaque
    non-cancelled `VEVENT`s and `VFREEBUSY` entries, and returns a privacy-safe
    `FreeBusy` component in UTC with all user-facing metadata stripped
    (RFC 7953 §4, §5, and §9).

    Floating and all-day (`VALUE=DATE`) `VEVENT`s are anchored in `tzinfo` when
    provided, or `start.tzinfo` otherwise.
    """
    _validate_aware_datetime(start, "start")
    _validate_aware_datetime(end, "end")
    assert start.tzinfo is not None

    viewer_tz = tzinfo if tzinfo is not None else start.tzinfo
    query_start = start.astimezone(datetime.UTC)
    query_end = end.astimezone(datetime.UTC)
    if query_end <= query_start:
        raise ValueError("end must be later than start")

    # 1. Clip VAVAILABILITY layers to the query window and expand AVAILABLE carveouts.
    layers_by_rank, avail_boundaries = _group_availability_by_priority(
        availability, query_start, query_end
    )

    # 2. Collect busy intervals from VEVENTs and existing VFREEBUSY components.
    overlay_segments = _collect_overlay_segments(
        events, freebusy, query_start, query_end, viewer_tz
    )

    # 3. Sweep all change-point boundaries to combine layers and merge adjacent periods.
    boundaries: set[datetime.datetime] = {query_start, query_end, *avail_boundaries}
    for ov_start, ov_end, _ in overlay_segments:
        boundaries.add(ov_start)
        boundaries.add(ov_end)
    merged = _sweep_busy_segments(boundaries, layers_by_rank, overlay_segments)

    # 4. Build a fresh UTC FreeBusy with no user-facing metadata (RFC 7953 §9).
    return FreeBusy(
        dtstart=query_start,
        dtend=query_end,
        freebusy=[
            Period(start=seg_start, end=seg_end, free_busy_type=fbtype)
            for seg_start, seg_end, fbtype in merged
        ],
    )
