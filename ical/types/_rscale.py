"""Shared RSCALE capability check for recurrence rules."""

from collections.abc import Sequence


def is_dateutil_expandable(
    rscale: str | None, skip: str | None, by_month: Sequence[int | object]
) -> bool:
    """Return True if `dateutil` can expand a rule with these parts exactly.

    Rules without RSCALE, and Gregorian rules that omit invalid dates and have
    no leap months, follow the RFC 5545 semantics `dateutil` implements.
    """
    if rscale is None:
        return True
    return (
        rscale == "GREGORIAN"
        and skip in (None, "OMIT")
        and all(isinstance(val, int) for val in by_month)
    )
