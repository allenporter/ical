"""Calendar systems for recurrence rules with an RSCALE part (RFC 7529).

An `RRULE` with `RSCALE` repeats in a calendar system other than the
Gregorian calendar, such as a yearly event on a Hebrew date. The rule's
dates are still written in the Gregorian calendar, and each instance is
converted back to a Gregorian date. Timelines expand these rules
automatically; this package has no public API of its own yet.

The `GREGORIAN`, `HEBREW`, `ISLAMIC-CIVIL` and `ISLAMIC-TBLA` calendar systems
are built in, and the CLDR aliases `GREGORY` and `ISLAMICC` name `GREGORIAN`
and `ISLAMIC-CIVIL`. A rule with any other `RSCALE` value, or with parts the
expansion does not support, yields only its first instance.

This example prints three years of Purim (14 Adar, or 14 Adar II in
a leap year):

```python
import datetime

from ical.calendar import Calendar
from ical.event import Event
from ical.types.recur import Recur

event = Event(
    summary="Purim",
    dtstart=datetime.date(2024, 3, 24),
    rrule=Recur.from_rrule("RSCALE=HEBREW;FREQ=YEARLY;COUNT=3"),
)
calendar = Calendar(events=[event])
print([ev.dtstart for ev in calendar.timeline])
```

The above example will output:
```
[datetime.date(2024, 3, 24), datetime.date(2025, 3, 14), datetime.date(2026, 3, 3)]
```
"""

# Like `ical.tzif`, the package is documented but publishes none of its
# internal modules.
__all__: list[str] = []
