"""The mini views' whole-month date range."""

import pytest

from config.config import CalendarConfig
from shared.date_utils import calc_calendar_range, get_months_in_range
from visualizers.mini.visualizer import expand_to_month_boundaries


@pytest.mark.parametrize(
    ("start", "end", "expected_start", "expected_end", "months"),
    [
        ("20270301", "20270401", "20270301", "20270331", 1),  # first of next month closes the range
        ("20270301", "20270331", "20270301", "20270331", 1),
        ("20270301", "20270402", "20270301", "20270430", 2),
        ("20270315", "20270501", "20270301", "20270430", 2),
        ("20261201", "20270101", "20261201", "20261231", 1),  # across the year end
        ("20270401", "20270401", "20270401", "20270430", 1),  # a single day keeps its month
    ],
)
def test_expand_to_month_boundaries(start, end, expected_start, expected_end, months):
    config = CalendarConfig()
    config.userstart, config.userend = start, end
    calc_calendar_range(config, start, end)

    expand_to_month_boundaries(config)

    assert (config.adjustedstart, config.adjustedend) == (expected_start, expected_end)
    assert len(get_months_in_range(config.adjustedstart, config.adjustedend)) == months
