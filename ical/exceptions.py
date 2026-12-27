"""Exceptions for ical library."""

__all__ = [
    "CalendarError",
    "CalendarFetchError",
    "CalendarParseError",
    "ParameterValueError",
    "RecurrenceError",
    "RecurrenceLimitExceededError",
    "StoreError",
    "EventStoreError",
    "JournalStoreError",
    "TodoStoreError",
]


class CalendarError(Exception):
    """Base exception for all ical errors."""


class CalendarFetchError(CalendarError):
    """Exception raised when fetching an iCalendar url fails.

    Raised by :meth:`ical.calendar_stream.CalendarStream.from_url` when the
    underlying HTTP request fails (e.g. connection error or non-2xx response).
    """


class CalendarParseError(CalendarError):
    """Exception raised when parsing an ical string.

    The 'message' attribute contains a human-readable message about the
    error that occurred. The 'detailed_error' attribute can provide additional
    information about the error, such as a stack trace or detailed parsing
    information, useful for debugging purposes.

    Optional `line_number` (1-based physical line number for ICS syntax errors)
    and `uid` (component `UID` for model validation errors) are populated
    when available and appended to `message`.
    """

    def __init__(
        self,
        message: str,
        *,
        detailed_error: str | None = None,
        line_number: int | None = None,
        uid: str | None = None,
    ) -> None:
        """Initialize the CalendarParseError with a message."""
        context: list[str] = []
        if uid is not None:
            context.append(f"uid={uid}")
        if line_number is not None:
            context.append(f"line {line_number}")
        if context:
            message = f"{message} ({', '.join(context)})"
        super().__init__(message)
        self.message = message
        self.detailed_error = detailed_error
        self.line_number = line_number
        self.uid = uid


class ParameterValueError(ValueError):
    """Exception raised when validating a datetime.

    When validating a ParsedProperty, it may not be known what data-type
    the result should be, so multiple validators may be called. We must
    distinguish between "this property does not look like this data-type"
    from "this property should be this data-type, but it is invalid". The
    former should raise a ValueError and the latter ParameterValueError.
    The motivating example is "DTSTART;TZID=GMT:20250601T171819" as either
    datetime or date. It fails to be a datetime because of an unrecognized
    timezone, and fails to be a date, because it is a datetime. Rather
    than continue trying to validate it as a date, raise ParameterValueError
    to stop, and simply return a single error.

    Note: This exception intentionally extends `ValueError` rather than
    `CalendarError`. This allows pydantic's validation pipeline to catch it
    during field validation. Callers catching `CalendarError` will **not**
    catch this exception.
    """


class RecurrenceError(CalendarError):
    """Exception raised when evaluating a recurrence rule.

    Recurrence rules have complex logic and invalid date or bound
    combinations, so this exception provides additional debug context
    about the rule that failed.
    """


class RecurrenceLimitExceededError(CalendarError):
    """Exception raised when recurrence expansion exceeds `max_steps`."""

    def __init__(self, message: str, *, max_steps: int) -> None:
        """Initialize the error with the configured step limit."""
        super().__init__(message)
        self.max_steps = max_steps


class StoreError(CalendarError):
    """Exception raised by store operations.

    Raised when a store operation fails, for example when trying to edit
    or delete an event that does not exist, or when timezone information
    cannot be resolved for a datetime value being added to the calendar.
    """


class EventStoreError(StoreError):
    """Exception raised by EventStore operations.

    Raised by :class:`ical.store.EventStore` when an event operation fails.
    """


class JournalStoreError(StoreError):
    """Exception raised by JournalStore operations.

    Raised by :class:`ical.store.JournalStore` when a journal operation fails.
    """


class TodoStoreError(StoreError):
    """Exception raised by TodoStore operations.

    Raised by :class:`ical.store.TodoStore` when a todo operation fails.
    """
