"""Adapter wrapping production `ical.store.EventStore` / `TodoStore` as a `StoreBackend`.

Bridges canonical `tests/spec/` component dictionaries to real `ical` models using
only public `ical` APIs so `CheckedStore`, scenario vectors, and random/BFS tests can
differentially verify production `EventStore` and `TodoStore` against all 29
RFC-grounded invariants.
"""

from __future__ import annotations

import datetime
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import ValidationError

from ical.calendar import Calendar
from ical.event import Event
from ical.exceptions import CalendarParseError, StoreError as IcalStoreError
from ical.store import EventStore, TodoStore
from ical.timezone import Timezone
from ical.todo import Todo
from ical.types import Period, Range, Recur, RecurrenceId, RelatedTo, RelationshipType

from .oracle_canonical import DEFAULT_DTSTAMP
from .oracle_duration import parse_rfc5545_duration
from .oracle_policy import StoreError as OracleStoreError
from .oracle_temporal import parse_temporal

ICAL_STORE_ERROR_TYPES: tuple[type[Exception], ...] = (
    IcalStoreError,
    CalendarParseError,
    ValidationError,
)

_TEMPORAL_SCALAR_KEYS = frozenset(
    {"dtstart", "dtend", "due", "dtstamp", "created", "last_modified", "completed"}
)
_PASSTHROUGH_SCALAR_KEYS = (
    "summary",
    "description",
    "location",
    "classification",
    "priority",
    "url",
    "percent",
)
_PASSTHROUGH_LIST_KEYS = ("categories", "comment", "resources")


def _to_py_temporal(raw: Any, field_name: str) -> datetime.date | datetime.datetime:
    """Convert a spec temporal string into a Python date or datetime."""
    if isinstance(raw, (datetime.date, datetime.datetime)):
        return raw
    pt = parse_temporal(raw, field_name)
    if pt.kind == "DATE":
        assert isinstance(pt.value, datetime.date)
        return pt.value
    assert isinstance(pt.value, datetime.datetime)
    if pt.kind == "FLOATING":
        return pt.value.replace(tzinfo=None)
    if pt.kind == "UTC":
        return pt.value.astimezone(datetime.timezone.utc)
    if pt.kind == "TZID" and pt.tzid:
        return pt.value.astimezone(ZoneInfo(pt.tzid))
    return pt.value


def _to_ical_recurrence_id_arg(raw: str | None) -> str | None:
    """Format a spec recurrence_id string into the format accepted by EventStore/TodoStore."""
    if raw is None:
        return None
    try:
        pt = parse_temporal(raw, "recurrence_id")
    except (OracleStoreError, ValueError):
        return raw
    if pt.kind == "DATE":
        assert isinstance(pt.value, datetime.date)
        return pt.value.strftime("%Y%m%d")
    assert isinstance(pt.value, datetime.datetime)
    if pt.kind == "UTC":
        return pt.value.astimezone(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    if pt.kind == "TZID" and pt.tzid:
        local = pt.value.astimezone(ZoneInfo(pt.tzid))
        return f"TZID={pt.tzid}:{local.strftime('%Y%m%dT%H%M%S')}"
    return pt.value.strftime("%Y%m%dT%H%M%S")


def _to_ical_recurrence_id_obj(raw: str) -> RecurrenceId:
    """Convert a spec recurrence_id string into a `RecurrenceId` via its public constructor."""
    val = _to_py_temporal(raw, "recurrence_id")
    if isinstance(val, datetime.datetime):
        if val.tzinfo == datetime.timezone.utc:
            return RecurrenceId(
                val.astimezone(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ"),
                tzinfo=datetime.timezone.utc,
            )
        return RecurrenceId(val.strftime("%Y%m%dT%H%M%S"), tzinfo=val.tzinfo)
    return RecurrenceId(val.strftime("%Y%m%d"))


def _format_py_temporal(val: datetime.date | datetime.datetime) -> str:
    """Format a Python date or datetime into canonical spec ISO / ISO[TZID] / Z form."""
    if isinstance(val, datetime.datetime):
        if val.tzinfo is None:
            return val.strftime("%Y-%m-%dT%H:%M:%S")
        if val.tzinfo == datetime.timezone.utc or str(val.tzinfo) in ("UTC", "Etc/UTC"):
            return val.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        offset = val.strftime("%z")
        offset_fmt = f"{offset[:3]}:{offset[3:]}" if len(offset) == 5 else ""
        # Bare fixed-offset datetime.timezone (non-UTC): emit offset without fake [TZID]
        if isinstance(val.tzinfo, datetime.timezone):
            return f"{val.strftime('%Y-%m-%dT%H:%M:%S')}{offset_fmt}"
        tz_key = getattr(val.tzinfo, "key", None) or str(val.tzinfo)
        return f"{val.strftime('%Y-%m-%dT%H:%M:%S')}{offset_fmt}[{tz_key}]"
    return val.strftime("%Y-%m-%d")


def _to_ical_related_to(raw_rels: list[dict[str, Any]]) -> list[RelatedTo]:
    out: list[RelatedTo] = []
    for rel in raw_rels:
        uid = rel["uid"]
        rt_raw = str(rel.get("reltype") or "PARENT").upper()
        try:
            rt = RelationshipType(rt_raw)
        except ValueError as exc:
            raise IcalStoreError(f"Unsupported RELTYPE {rt_raw!r}") from exc
        out.append(RelatedTo(uid=uid, reltype=rt))
    return out


def _dict_to_model(
    data: dict[str, Any],
    *,
    default_type: str | None = None,
    is_patch: bool = False,
    default_dtstamp: datetime.datetime | None = None,
) -> Event | Todo:
    """Convert a canonical spec component or patch dict into an `Event` or `Todo`."""
    ctype = data.get("type") or default_type
    if ctype not in (None, "VEVENT", "VTODO"):
        raise IcalStoreError(f"Unsupported component type: {ctype!r}")
    is_todo = ctype == "VTODO" or (
        ctype is None and any(k in data for k in ("due", "completed"))
    )
    if is_todo and data.get("dtend") is not None:
        raise IcalStoreError("VTODO component cannot carry dtend")
    if not is_todo and (
        data.get("due") is not None or data.get("completed") is not None
    ):
        raise IcalStoreError("VEVENT component cannot carry due or completed")

    cls: type[Event | Todo] = Todo if is_todo else Event
    kwargs: dict[str, Any] = {}

    for key, val in data.items():
        if key == "type":
            continue
        if key not in cls.model_fields:
            raise IcalStoreError(f"Unsupported field {key!r} for {cls.__name__}")
        if val is None:
            if is_patch:
                kwargs[key] = None
            continue
        if key in _TEMPORAL_SCALAR_KEYS:
            kwargs[key] = _to_py_temporal(val, key)
        elif key == "duration":
            kwargs[key] = (
                parse_rfc5545_duration(val).delta if isinstance(val, str) else val
            )
        elif key == "rrule":
            kwargs[key] = Recur.from_rrule(val) if isinstance(val, str) else val
        elif key in ("rdate", "exdate"):
            kwargs[key] = [_to_py_temporal(v, key) for v in val]
        elif key == "recurrence_id":
            kwargs[key] = _to_ical_recurrence_id_obj(val)
        elif key == "related_to":
            kwargs[key] = _to_ical_related_to(val)
        else:
            kwargs[key] = val

    if not is_patch and "dtstamp" not in kwargs and default_dtstamp is not None:
        kwargs["dtstamp"] = default_dtstamp

    return cls(**kwargs)


def _format_timedelta(td: datetime.timedelta) -> str:
    total = int(td.total_seconds())
    sign = "-" if total < 0 else ""
    total = abs(total)
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, seconds = divmod(rem, 60)
    parts = [f"{sign}P"]
    if days:
        parts.append(f"{days}D")
    if hours or minutes or seconds or not days:
        parts.append("T")
        if hours:
            parts.append(f"{hours}H")
        if minutes:
            parts.append(f"{minutes}M")
        if seconds or (not days and not hours and not minutes):
            parts.append(f"{seconds}S")
    return "".join(parts)


def _model_to_dict(item: Event | Todo) -> dict[str, Any]:
    """Convert a real `Event` or `Todo` back into a canonical spec component dict."""
    comp: dict[str, Any] = {
        "type": "VTODO" if isinstance(item, Todo) else "VEVENT",
    }
    if item.uid is not None:
        comp["uid"] = item.uid
    if item.recurrence_id is not None:
        try:
            rid_val = RecurrenceId.to_value(item.recurrence_id)
            comp["recurrence_id"] = _format_py_temporal(rid_val)
        except (OracleStoreError, ValueError):
            comp["recurrence_id"] = str(item.recurrence_id)
    for key in _PASSTHROUGH_SCALAR_KEYS:
        val = getattr(item, key, None)
        if val is not None:
            comp[key] = val
    for key in _PASSTHROUGH_LIST_KEYS:
        val = getattr(item, key, None)
        if val:
            comp[key] = list(val)
    if item.dtstart is not None:
        comp["dtstart"] = _format_py_temporal(item.dtstart)
    if isinstance(item, Event) and item.dtend is not None:
        comp["dtend"] = _format_py_temporal(item.dtend)
    if isinstance(item, Todo) and item.due is not None:
        comp["due"] = _format_py_temporal(item.due)
    if item.duration is not None:
        comp["duration"] = _format_timedelta(item.duration)
    if item.rrule is not None:
        comp["rrule"] = item.rrule.as_rrule_str()
    if item.rdate:
        comp["rdate"] = [
            _format_py_temporal(v.start if isinstance(v, Period) else v)
            for v in item.rdate
        ]
    if item.exdate:
        comp["exdate"] = [_format_py_temporal(v) for v in item.exdate]
    if item.dtstamp is not None:
        comp["dtstamp"] = _format_py_temporal(item.dtstamp)
    if item.created is not None:
        comp["created"] = _format_py_temporal(item.created)
    if item.last_modified is not None:
        comp["last_modified"] = _format_py_temporal(item.last_modified)
    if item.sequence is not None:
        comp["sequence"] = item.sequence
    if item.status is not None:
        comp["status"] = (
            item.status.value if hasattr(item.status, "value") else str(item.status)
        )
    if isinstance(item, Todo) and item.completed is not None:
        comp["completed"] = _format_py_temporal(item.completed)
    if item.related_to:
        comp["related_to"] = [
            {
                "uid": r.uid,
                "reltype": (
                    r.reltype.value if hasattr(r.reltype, "value") else str(r.reltype)
                ),
            }
            for r in item.related_to
        ]
    return comp


def _to_range(recurrence_range: str | None) -> Range:
    if recurrence_range in (None, "NONE"):
        return Range.NONE
    if recurrence_range in ("THIS_AND_FUTURE", "THISANDFUTURE"):
        return Range.THIS_AND_FUTURE
    raise IcalStoreError(f"Unsupported recurrence_range: {recurrence_range!r}")


def _register_initial_vtimezones(calendar: Calendar, item: Event | Todo) -> None:
    """Register VTIMEZONE entries for TZIDs referenced by an initial component."""
    values: list[datetime.date | datetime.datetime | None] = [item.dtstart]
    if isinstance(item, Event):
        values.append(item.dtend)
    elif isinstance(item, Todo):
        values.append(item.due)
    for rd in item.rdate or ():
        if isinstance(rd, Period):
            values.append(rd.start)
            values.append(rd.end)
        else:
            values.append(rd)
    values.extend(item.exdate or ())
    if item.recurrence_id is not None:
        try:
            values.append(RecurrenceId.to_value(item.recurrence_id))
        except ValueError:
            pass

    existing = {tz.tz_id for tz in calendar.timezones}
    for dt in values:
        if (
            not isinstance(dt, datetime.datetime)
            or dt.tzinfo is None
            or isinstance(dt.tzinfo, datetime.timezone)
        ):
            continue
        tz_key = getattr(dt.tzinfo, "key", None) or str(dt.tzinfo)
        if tz_key not in existing:
            calendar.timezones.append(Timezone.from_tzif(tz_key))
            existing.add(tz_key)


class IcalStoreBackend:
    """`StoreBackend` implementation backed by `ical.store.EventStore` and `TodoStore`."""

    def __init__(self, initial_components: list[dict[str, Any]] | None = None) -> None:
        self.calendar = Calendar()
        self._now: datetime.datetime = _to_py_temporal(DEFAULT_DTSTAMP, "dtstamp")  # type: ignore[assignment]
        self._event_store = EventStore(self.calendar, dtstamp_fn=lambda: self._now)
        self._todo_store = TodoStore(self.calendar, dtstamp_fn=lambda: self._now)

        for raw in initial_components or []:
            if raw.get("type") == "VTIMEZONE":
                tzid = raw.get("tz_id") or raw.get("tzid")
                if tzid and not any(t.tz_id == tzid for t in self.calendar.timezones):
                    self.calendar.timezones.append(Timezone.from_tzif(tzid))
                continue
            model = _dict_to_model(raw, default_dtstamp=self._now)
            if isinstance(model, Todo):
                self.calendar.todos.append(model)
            else:
                self.calendar.events.append(model)
            _register_initial_vtimezones(self.calendar, model)

    @property
    def components(self) -> list[dict[str, Any]]:
        """Serialize current Calendar state to canonical spec component dicts."""
        out: list[dict[str, Any]] = [
            {"type": "VTIMEZONE", "tz_id": tz.tz_id} for tz in self.calendar.timezones
        ]
        out.extend(_model_to_dict(e) for e in self.calendar.events)
        out.extend(_model_to_dict(t) for t in self.calendar.todos)
        return out

    @components.setter
    def components(self, _value: list[dict[str, Any]]) -> None:
        # CheckedStore assigns `self.components = self._backend.components`
        pass

    def _set_now(self, now: str | None) -> None:
        ts = _to_py_temporal(now or DEFAULT_DTSTAMP, "dtstamp")
        assert isinstance(ts, datetime.datetime)
        self._now = ts

    def _is_todo_uid(self, uid: str) -> bool:
        return any(t.uid == uid for t in self.calendar.todos)

    def add(
        self,
        item: dict[str, Any],
        default_type: str | None = None,
        now: str = DEFAULT_DTSTAMP,
    ) -> dict[str, Any]:
        """Add an event or todo to the production store."""
        self._set_now(now)
        model = _dict_to_model(
            item, default_type=default_type, default_dtstamp=self._now
        )
        added: Event | Todo
        if isinstance(model, Todo):
            added = self._todo_store.add(model)
        else:
            added = self._event_store.add(model)
        return _model_to_dict(added)

    def edit(
        self,
        uid: str,
        patch: dict[str, Any],
        recurrence_id: str | None = None,
        recurrence_range: str | None = None,
        now: str | None = None,
        new_uid: str | None = None,  # noqa: ARG002 - production store mints its own UIDs
    ) -> None:
        """Edit an event or todo in the production store."""
        self._set_now(now)
        is_todo = self._is_todo_uid(uid)
        model_patch = _dict_to_model(
            patch,
            default_type="VTODO" if is_todo else "VEVENT",
            is_patch=True,
        )
        rid_arg = _to_ical_recurrence_id_arg(recurrence_id)
        rng = _to_range(recurrence_range)
        if is_todo:
            assert isinstance(model_patch, Todo)
            self._todo_store.edit(
                uid, model_patch, recurrence_id=rid_arg, recurrence_range=rng
            )
        else:
            assert isinstance(model_patch, Event)
            self._event_store.edit(
                uid, model_patch, recurrence_id=rid_arg, recurrence_range=rng
            )

    def delete(
        self,
        uid: str,
        recurrence_id: str | None = None,
        recurrence_range: str | None = None,
        now: str | None = None,
    ) -> None:
        """Delete an event/todo or recurrence scope from the production store."""
        self._set_now(now)
        rid_arg = _to_ical_recurrence_id_arg(recurrence_id)
        rng = _to_range(recurrence_range)
        if self._is_todo_uid(uid):
            self._todo_store.delete(uid, recurrence_id=rid_arg, recurrence_range=rng)
        else:
            self._event_store.delete(uid, recurrence_id=rid_arg, recurrence_range=rng)
