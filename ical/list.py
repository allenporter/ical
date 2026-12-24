"""A List is a set of objects on a calendar.

A List is used to iterate over all objects, including expanded recurring
objects. A List is similar to a Timeline, except it does not repeat recurring
objects on the list and they are only shown once. A list does not repeat
forever.
"""

from __future__ import annotations

import datetime
from collections.abc import Generator

from .todo import Todo
from .recur_adapter import items_by_uid, merge_and_expand_items
from .util import local_timezone, normalize_datetime, to_utc

# Not part of the public API
__all__: list[str] = []


def _pick_todo(todos: list[Todo], dtstart: datetime.datetime) -> Todo | None:
    """Pick the active todo from items sharing a single UID as of ``dtstart``.

    Returns the latest item or recurrence occurrence starting at or before
    ``dtstart``, using ``dtstart.tzinfo`` (or the local timezone if naive) to
    anchor all-day, floating, due-only, and dateless items. Returns ``None`` if
    no occurrences remain (for example, when all occurrences are excluded).
    """
    tzinfo = dtstart.tzinfo or local_timezone()
    dtstart_utc = to_utc(normalize_datetime(dtstart, tzinfo))
    # For a recurring todo, the dtstart is after the last due date. Therefore
    # we can sort items by dtstart and pick the last one that hasn't happened
    root_iter = merge_and_expand_items(todos, tzinfo)

    it = iter(root_iter)
    if (last := next(it, None)) is None:
        return None
    # Compare pre-normalized Timespan keys in UTC to avoid materializing Todo
    # copies per occurrence and to anchor all-day/floating items in tzinfo.
    while cur := next(it, None):
        if cur.key.start_utc > dtstart_utc:
            break
        last = cur
    return last.item


def todo_list_view(
    todos: list[Todo],
    dtstart: datetime.datetime | None = None,
    tzinfo: datetime.tzinfo | None = None,
) -> Generator[Todo, None, None]:
    """Create a list view for todos on a calendar, including recurrence.

    The dtstart value is used to determine the current time for the list and
    for deciding which instance of a recurring todo to return.
    """
    if tzinfo is None:
        tzinfo = local_timezone()
    if dtstart is None:
        dtstart = datetime.datetime.now(tz=tzinfo)
    elif dtstart.tzinfo is None:
        dtstart = dtstart.replace(tzinfo=tzinfo)
    todos_by_uid = items_by_uid(todos)
    for uid_todos in todos_by_uid.values():
        if (todo := _pick_todo(uid_todos, dtstart)) is not None:
            yield todo
