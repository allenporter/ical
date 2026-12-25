"""Test fixtures."""

from collections.abc import Generator
import dataclasses
import json
import os
from typing import Any
from unittest.mock import patch

from hypothesis import settings
from pydantic_core import to_jsonable_python
import pytest

PRODID = "-//example//1.2.3"


def register_hypothesis_profile() -> None:
    """Register and load the deterministic CI Hypothesis profile."""
    max_examples = 500 if os.environ.get("ICAL_EXHAUSTIVE_SPEC") == "1" else 100
    settings.register_profile(
        "ci",
        derandomize=True,
        deadline=None,
        max_examples=max_examples,
    )
    settings.load_profile("ci")


register_hypothesis_profile()


class DataclassEncoder(json.JSONEncoder):
    """Class that can dump data classes as dict for comparison to golden."""

    def default(self, o: Any) -> Any:
        if dataclasses.is_dataclass(o):
            # Omit empty
            return {k: v for (k, v) in dataclasses.asdict(o).items() if v}
        if isinstance(o, dict):
            return {k: v for (k, v) in o.items() if v}
        return to_jsonable_python(o)


@pytest.fixture
def json_encoder() -> json.JSONEncoder:
    """Fixture that creates a json encoder."""
    return DataclassEncoder()


@pytest.fixture(autouse=True)
def mock_prodid() -> Generator[None, None, None]:
    """Mock out the prodid used in tests."""
    with patch("ical.calendar.prodid_factory", return_value=PRODID):
        yield
