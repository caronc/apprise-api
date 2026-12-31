# Copyright (C) 2026 Chris Caron <lead2gold@gmail.com>
# All rights reserved.
#
# This code is licensed under the MIT License.
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files(the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and / or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions :
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT.IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
# THE SOFTWARE.
from concurrent.futures import Future
from contextlib import nullcontext, suppress
from datetime import UTC, date, datetime, time as clock, timedelta
import errno
import fcntl
from importlib import import_module
import io
from itertools import pairwise
import logging
import os
import signal
import sys
import threading
import time
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import apprise
from dateblock import dateblock
from django.conf import settings
from django.core import management
from django.core.management.base import CommandError
from django.test import override_settings
import pytest

from .. import schedule as schedule_module, scheduler as scheduler_module
from ..auth import ConfigAuthRecord
from ..exceptions import AppriseAPIError
from ..schedule import (
    find_zone,
    format_moment,
    holiday_countries,
    holiday_dates,
    holiday_language,
    holiday_start,
    is_one_off,
    next_run,
    parse_moment,
    parse_time_of_day,
    send_gaps,
    shortest_gap,
    upcoming,
)
from ..scheduler import (
    RECHECK,
    Scheduler,
    _leave_signals_to_main_thread,
    access_allows,
    deliver,
    prepare_send,
    reminder_attachments,
    wait_until,
)
from ..utils import AppriseConfigCache, AppriseStoreMode, MoveResult
from .helpers import notify_result

TORONTO = ZoneInfo("America/Toronto")


@pytest.fixture
def store(tmpdir):
    """Point the scheduler at an empty configuration directory."""
    cache = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.HASH)
    with patch.object(scheduler_module, "ConfigCache", cache):
        yield cache


@pytest.fixture(autouse=True)
def ignore_wake_signal():
    """Keep the scheduler's wake signal from ending the test run.

    - A send that finishes while the pool is full wakes the scheduler with
      SIGUSR1. Tests that call scan() without run() have no handler for it,
      and by default that signal ends the process.
    """
    saved = signal.signal(signal.SIGUSR1, signal.SIG_IGN)
    yield
    signal.signal(signal.SIGUSR1, saved)


@pytest.fixture
def restore_signals():
    """Put back the signal handlers and blocked signals the scheduler replaces."""
    saved = {signum: signal.getsignal(signum) for signum in (signal.SIGUSR1, signal.SIGTERM, signal.SIGINT)}
    mask = signal.pthread_sigmask(signal.SIG_BLOCK, [])
    yield
    signal.pthread_sigmask(signal.SIG_SETMASK, mask)
    for signum, handler in saved.items():
        signal.signal(signum, handler)


def _save(store, key, events):
    """Store a configuration and its reminders, returning the reminder file."""
    assert store.put(key, "json://localhost", apprise.ConfigFormat.TEXT.value)
    reminder_file = store.reminder_path(key)
    assert store.write_reminders(reminder_file, events)
    return reminder_file


def test_next_run_one_off():
    """A one-off is due at its local time once, then never again."""
    after = datetime(2026, 12, 1, tzinfo=UTC)
    event = {"when": {"tz": "America/Toronto", "at": "2026-12-25T09:00:00"}}
    expected = int(datetime(2026, 12, 25, 9, tzinfo=TORONTO).timestamp())
    assert next_run(event, after) == expected

    # It stays due after its time passes so a late send can be considered
    assert next_run(event, datetime(2027, 1, 1, tzinfo=UTC)) == expected

    # A time with its own offset ignores the event timezone
    event = {"when": {"tz": "America/Toronto", "at": "2026-12-25T09:00:00+00:00"}}
    assert next_run(event, after) == int(datetime(2026, 12, 25, 9, tzinfo=UTC).timestamp())

    event["runs"] = 1
    assert next_run(event, after) is None


def test_next_run_repeating_follows_local_time():
    """A repeating event keeps its local time across a daylight saving change."""
    event = {"when": {"tz": "America/Toronto", "cron": "0 0 9 * * Mon-Fri"}}
    # Friday before the clocks change on Sunday November 1st, 2026
    friday = datetime(2026, 10, 30, 12, tzinfo=TORONTO)
    monday = next_run(event, friday)
    assert datetime.fromtimestamp(monday, TORONTO) == datetime(2026, 11, 2, 9, tzinfo=TORONTO)

    # The 5-field crontab layout gives the same answer
    event = {"when": {"tz": "America/Toronto", "cron": "0 9 * * Mon-Fri", "isc": True}}
    assert next_run(event, friday) == monday


@override_settings(TIME_ZONE="Etc/UTC")
def test_next_run_limits():
    """Run counts, end times and missing times are all respected."""
    after = datetime(2026, 1, 1, tzinfo=UTC)
    daily = {"when": {"cron": "0 0 9"}}
    assert next_run(daily, after) == int(datetime(2026, 1, 1, 9, tzinfo=UTC).timestamp())

    assert next_run({**daily, "count": 3, "runs": 2}, after) is not None
    assert next_run({**daily, "count": 3, "runs": 3}, after) is None

    assert next_run({**daily, "until": "2026-01-01T08:00:00+00:00"}, after) is None

    with pytest.raises(ValueError):
        next_run({"when": {}}, after)

    with pytest.raises(SyntaxError):
        next_run({"when": {"cron": "garbage"}}, after)


def test_upcoming_lists_the_next_runs():
    """Upcoming runs stop at the run count or end time, and a one-off has one."""
    after = datetime(2026, 1, 1, tzinfo=UTC)
    daily = {"when": {"tz": "America/Toronto", "cron": "0 0 9"}}
    assert upcoming(daily, after, 3) == [
        int(datetime(2026, 1, day, 9, tzinfo=TORONTO).timestamp()) for day in (1, 2, 3)
    ]
    assert len(upcoming({**daily, "count": 2}, after, 5)) == 2
    # The end time is read in the reminder's own timezone
    assert len(upcoming({**daily, "until": "2026-01-02T12:00:00"}, after, 5)) == 2

    once = {"when": {"tz": "America/Toronto", "at": "2026-02-01T10:00:00"}}
    assert upcoming(once, after, 5) == [int(datetime(2026, 2, 1, 10, tzinfo=TORONTO).timestamp())]


def _every(at, every, after=None, count=4):
    """Return the next local times an ``every`` rule starting at ``at`` is due."""
    event = {"when": {"tz": "America/Toronto", "at": at, "every": every}}
    after = after or datetime(2026, 11, 8, 12, tzinfo=UTC)
    return [datetime.fromtimestamp(due, TORONTO).strftime("%a %Y-%m-%d %H:%M") for due in upcoming(event, after, count)]


def test_every_rule_counts_its_interval_from_the_start():
    """Each unit repeats from the start time, skipping the units between sends."""
    assert _every("2026-11-10T09:00:00", {"unit": "days", "interval": 3}) == [
        "Tue 2026-11-10 09:00",
        "Fri 2026-11-13 09:00",
        "Mon 2026-11-16 09:00",
        "Thu 2026-11-19 09:00",
    ]
    assert _every("2026-11-10T09:00:00", {"unit": "weeks", "interval": 2, "days": ["Mon", "Wed"]}) == [
        "Wed 2026-11-11 09:00",
        "Mon 2026-11-23 09:00",
        "Wed 2026-11-25 09:00",
        "Mon 2026-12-07 09:00",
    ]
    # Five months carries on across the end of the year
    assert _every("2026-11-10T09:00:00", {"unit": "months", "interval": 5}, count=3) == [
        "Tue 2026-11-10 09:00",
        "Sat 2027-04-10 09:00",
        "Fri 2027-09-10 09:00",
    ]
    # A day some months lack, and a day some years lack, are skipped there
    assert _every("2026-01-31T09:00:00", {"unit": "months"}, count=3) == [
        "Thu 2026-12-31 09:00",
        "Sun 2027-01-31 09:00",
        "Wed 2027-03-31 09:00",
    ]
    assert _every("2026-11-10T09:00:00", {"unit": "years", "interval": 3}, count=2) == [
        "Tue 2026-11-10 09:00",
        "Sat 2029-11-10 09:00",
    ]
    assert _every("2024-02-29T09:00:00", {"unit": "years", "interval": 2}, count=2) == [
        "Tue 2028-02-29 09:00",
        "Sun 2032-02-29 09:00",
    ]


def test_every_rule_limits_and_short_units():
    """Minutes and hours repeat through the day, inside the chosen weekdays and months."""
    assert _every("2026-11-08T09:00:00", {"unit": "minutes", "interval": 90, "days": ["Mon"]}, count=2) == [
        "Mon 2026-11-09 00:00",
        "Mon 2026-11-09 01:30",
    ]
    assert _every("2026-11-10T09:00:00", {"unit": "hours", "interval": 7, "months": [12]}, count=3) == [
        "Tue 2026-12-01 02:00",
        "Tue 2026-12-01 09:00",
        "Tue 2026-12-01 16:00",
    ]
    # A start that its own limits leave out is not sent; the next match is
    assert _every("2026-11-14T09:00:00", {"unit": "days", "days": ["Mon"]}, count=1) == ["Mon 2026-11-16 09:00"]
    # Weeks without chosen days keep to the start date's weekday
    assert _every("2026-11-10T09:00:00", {"unit": "weeks"}, count=2) == ["Tue 2026-11-10 09:00", "Tue 2026-11-17 09:00"]

    with patch.object(schedule_module, "EVERY_SEARCH_MAX", 1):
        assert _every("2026-11-10T09:00:00", {"unit": "days", "interval": 4, "days": ["Mon"]}, count=1) == []

    with pytest.raises(ValueError):
        # No year has a 30th of February
        _every("2026-01-30T09:00:00", {"unit": "months", "months": [2]})

    assert is_one_off({"at": "2026-11-10T09:00:00"})
    assert not is_one_off({"at": "2026-11-10T09:00:00", "every": {"unit": "days"}})


def test_every_rule_in_seconds():
    """Seconds repeat from the start, inside the chosen weekdays."""
    after = datetime(2026, 11, 8, tzinfo=UTC)
    start = int(datetime(2026, 11, 10, 9, tzinfo=UTC).timestamp())
    event = {"when": {"tz": "Etc/UTC", "at": "2026-11-10T09:00:00", "every": {"unit": "seconds", "interval": 45}}}
    assert upcoming(event, after, 3) == [start, start + 45, start + 90]

    # The start is a Tuesday; the next allowed time is Wednesday at midnight
    event["when"]["every"]["days"] = ["Wed"]
    assert upcoming(event, after, 2) == [start + 54000, start + 54045]

    # Times on or after the end of a window are left out
    assert upcoming(event, after, 5, before=start + 54045) == [start + 54000]


@pytest.mark.parametrize(
    ("unit", "interval"),
    [("seconds", 1800), ("minutes", 30), ("minutes", 45), ("hours", 1), ("hours", 2), ("days", 1)],
)
def test_every_rule_moves_forward_when_the_clocks_change(unit, interval):
    """Each next time is later than the last, through the hour the clocks go back or skip."""
    # The night the clocks go back, and the night they jump ahead, in Toronto.
    for start, first in (
        ("2026-10-31T23:30", datetime(2026, 11, 1, 2, tzinfo=UTC)),
        ("2027-03-13T23:30", datetime(2027, 3, 14, 3, tzinfo=UTC)),
    ):
        event = {"when": {"tz": "America/Toronto", "at": start, "every": {"unit": unit, "interval": interval}}}
        # Asked at every point across the change, the answer is always later
        for minutes in range(0, 360, 5):
            after = first + timedelta(minutes=minutes)
            due = next_run(event, after)
            assert due is not None
            assert due > after.timestamp()


def test_find_zone_refuses_a_name_too_long():
    """A real name is found, an empty one is the server's, and a very long one is refused."""
    assert find_zone("America/Toronto") == TORONTO
    assert find_zone(None) == ZoneInfo(settings.TIME_ZONE)
    with pytest.raises(ValueError):
        find_zone("a/" * 246 + "b")


def test_unknown_holiday_country_is_refused():
    """A code the holidays package does not know is refused, even one it has a name for."""
    for country in ("PUBLIC", "JAN", "ZZ"):
        with pytest.raises(NotImplementedError):
            holiday_dates(country, None, 2026)


def test_shortest_gap_between_runs():
    """The gap ignores skipped times, ends and counts, and a one-off has none."""
    after = datetime(2026, 11, 8, tzinfo=UTC)
    start = int(datetime(2026, 11, 10, 9, tzinfo=UTC).timestamp())
    event = {"when": {"tz": "Etc/UTC", "at": "2026-11-10T09:00:00", "every": {"unit": "seconds", "interval": 30}}}
    assert shortest_gap(event, after) == 30
    assert shortest_gap({**event, "skip": [start + 30], "count": 1, "until": "2026-11-10T09:00:00"}, after) == 30

    assert shortest_gap({"when": {"tz": "Etc/UTC", "cron": "0,10 * * * * *"}}, after) == 10
    assert shortest_gap({"when": {"tz": "Etc/UTC", "at": "2026-11-10T09:00:00"}}, after) is None
    # Nor does one that starts after the last time supported
    late = {"tz": "America/New_York", "at": "9999-12-31T23:00:00", "every": {"unit": "days", "interval": 1}}
    assert shortest_gap({"when": late}, after) is None
    # Or one with a single time left before then
    assert shortest_gap({"when": {**late, "at": "9999-12-31T18:59:59"}}, after) is None

    # Its last evening is already the year 10000 in UTC, so that one is left out
    evenings = {"when": {"tz": "America/New_York", "cron": "0 0 18,20"}}
    assert shortest_gap(evenings, datetime(9999, 12, 31, 12, tzinfo=UTC)) == 22 * 3600

    # One close pair late in the hour, or late in the month, is found too
    assert shortest_gap({"when": {"tz": "Etc/UTC", "cron": "0 0-57/3,58 *"}}, after) == 60
    assert shortest_gap({"when": {"tz": "Etc/UTC", "cron": "0 0 9 1-27/2,28"}}, after) == 86400
    # So is the shorter day when the clocks change
    assert shortest_gap({"when": {"tz": "America/New_York", "cron": "0 0 9"}}, after) == 23 * 3600


def test_gaps_are_worked_out_once_for_a_schedule():
    """A steady rule needs no search, and checking another again reuses the first answer."""
    after = datetime(2027, 1, 1, 15, 7, tzinfo=UTC)
    steady = {"when": {"tz": "Etc/UTC", "at": "2027-01-01T09:00:00", "every": {"unit": "minutes", "interval": 5}}}
    daily = {"when": {"tz": "Etc/UTC", "cron": "0 0 9"}}
    schedule_module.find_send_gaps.cache_clear()
    with patch.object(schedule_module, "next_run", wraps=next_run) as search:
        assert send_gaps(steady, after) == {300}
        assert not search.called

        assert send_gaps(daily, after) == {86400}
        calls = search.call_count
        assert 0 < calls < 400
        # Moments later, as when it is checked again under the lock
        assert shortest_gap({**daily, "count": 3}, after + timedelta(seconds=5)) == 86400
        assert search.call_count == calls


def test_gaps_count_times_passed_over_on_the_first_day():
    """A rule starting at the last time of its first day still shows how often it repeats."""
    after = datetime(2027, 1, 1, tzinfo=UTC)
    every = {"unit": "minutes", "interval": 1, "days": ["Mon"]}
    event = {"when": {"tz": "Etc/UTC", "at": "2027-01-04T23:59:00", "every": every}}
    assert shortest_gap(event, after) == 60


@pytest.mark.parametrize("zone", ["Etc/UTC", "America/Toronto"])
@pytest.mark.parametrize(
    ("start", "gaps"),
    [("9999-12-31T09:00:00", {3600}), ("9999-12-29T23:50:00", {3600, 90000})],
)
def test_gaps_are_found_on_the_last_day_of_the_calendar(zone, start, gaps):
    """The final day of the year 9999 is measured like any other."""
    every = {"unit": "minutes", "interval": 60, "days": ["Wed", "Fri"]}
    event = {"when": {"tz": zone, "at": start, "every": every}}
    assert send_gaps(event, datetime(2027, 1, 1, tzinfo=UTC)) == gaps


def test_gaps_stop_at_the_end_of_the_calendar():
    """A rule sent centuries apart is measured up to the year 9999."""
    after = datetime(2027, 1, 1, 15, 7, tzinfo=UTC)
    for interval, found in ((800, 1), (9000, 0)):
        every = {"unit": "years", "interval": interval}
        gaps = send_gaps({"when": {"tz": "Etc/UTC", "at": "2027-06-01T09:00:00", "every": every}}, after)
        assert bool(gaps) is bool(found)
        assert all(gap > 790 * 365 * 86400 for gap in gaps)


@pytest.mark.parametrize("zone", ["Etc/UTC", "America/New_York", "Australia/Lord_Howe"])
@pytest.mark.parametrize(
    "when",
    [
        {"cron": "0 */45 *"},
        {"cron": "0 5 1,2,3 *"},
        {"cron": "0 0,30 9,17 1,2,8"},
        {"cron": "0 0 0,23 */3"},
        {"at": "2027-01-01T09:10:00", "every": {"unit": "minutes", "interval": 50, "days": ["Sun", "Mon", "Wed"]}},
        {"at": "2027-01-04T23:50:00", "every": {"unit": "minutes", "interval": 30, "days": ["Mon"]}},
        {"at": "2027-01-01T09:10:00", "every": {"unit": "hours", "interval": 13, "months": [3, 4, 11]}},
    ],
)
def test_passing_over_like_days_misses_no_gap(zone, when):
    """Skipping the middle of days finds the same gaps as looking at every time."""
    after = datetime(2027, 1, 1, tzinfo=UTC)
    event = {"when": {"tz": zone, **when}}
    times = [next_run(event, after)]
    while times[-1] <= times[0] + 366 * 86400:
        times.append(next_run(event, datetime.fromtimestamp(times[-1], UTC)))

    assert send_gaps(event, after) == {later - earlier for earlier, later in pairwise(times)}


def test_dates_and_times_can_leave_out_the_time():
    """A date alone is midnight, and the time may stop at the hour or the minute."""
    assert format_moment("2026-12-25") == "2026-12-25T00:00:00"
    assert format_moment("2026-12-25 09") == "2026-12-25T09:00:00"
    assert format_moment("2026-12-25T09:30") == "2026-12-25T09:30:00"
    assert format_moment(" 2026-12-25 09:30:15 ") == "2026-12-25T09:30:15"
    assert format_moment("2026-12-25T09:30:15+02:00") == "2026-12-25T09:30:15+02:00"

    for bad in ("2026-12-25 25", "2026-13-01", "soon", "2026-12-25 9:5"):
        with pytest.raises(ValueError):
            parse_moment(bad)

    with pytest.raises(TypeError):
        parse_moment(20261225)


def test_start_holds_back_a_repeating_reminder():
    """Nothing repeating is sent before its start, and a start already passed changes nothing."""
    after = datetime(2026, 11, 8, tzinfo=UTC)
    daily = {"when": {"tz": "Etc/UTC", "cron": "0 0 9"}}
    assert next_run({**daily, "start": "2026-11-20"}, after) == int(datetime(2026, 11, 20, 9, tzinfo=UTC).timestamp())
    assert next_run({**daily, "start": "2020-01-01"}, after) == int(datetime(2026, 11, 8, 9, tzinfo=UTC).timestamp())


def test_drift_moves_every_time_later():
    """Drift adds the same seconds to each time, whatever the schedule."""
    after = datetime(2026, 11, 8, tzinfo=UTC)
    nine = int(datetime(2026, 11, 8, 9, tzinfo=UTC).timestamp())
    daily = {"when": {"tz": "Etc/UTC", "cron": "0 0 9", "drift": 90}}
    assert upcoming(daily, after, 2) == [nine + 90, nine + 86400 + 90]

    # A time whose drift has not passed yet is still due
    assert next_run(daily, datetime.fromtimestamp(nine + 30, UTC)) == nine + 90

    # Larger than the repeat, it still just moves each time later
    assert next_run({"when": {**daily["when"], "drift": 90000}}, after) == nine - 86400 + 90000

    # Skipped times and the end date are the drifted times
    assert upcoming({**daily, "skip": [nine + 90]}, after, 1) == [nine + 86400 + 90]
    assert upcoming({**daily, "until": "2026-11-08T09:01:00"}, after, 2) == []

    once = {"when": {"tz": "Etc/UTC", "at": "2026-11-08T09:00:00", "drift": 5}}
    assert next_run(once, after) == nine + 5

    every = {"when": {"tz": "Etc/UTC", "at": "2026-11-08T09:00:00", "every": {"unit": "days"}, "drift": 30}}
    assert upcoming(every, after, 2) == [nine + 30, nine + 86400 + 30]

    christmas = {"country": "CA", "name": "Christmas Day"}
    holiday = {"when": {"tz": "Etc/UTC", "holiday": christmas}, "start": "2026-01-01T09:00:00"}
    plain = next_run(holiday, after)
    assert next_run({**holiday, "when": {**holiday["when"], "drift": 60}}, after) == plain + 60


def test_negative_drift_sends_early():
    """A negative drift sends each time early, like a notice a week before rent is due."""
    week = 7 * 86400
    after = datetime(2026, 11, 10, tzinfo=UTC)
    first = int(datetime(2026, 12, 1, 9, tzinfo=UTC).timestamp())
    second = int(datetime(2027, 1, 1, 9, tzinfo=UTC).timestamp())
    rent = {"when": {"tz": "Etc/UTC", "at": "2026-12-01T09:00:00", "every": {"unit": "months"}, "drift": -week}}

    # The first notice comes a week before the start date
    assert upcoming(rent, after, 2) == [first - week, second - week]

    # Once a notice has passed, the next one is due, though rent itself is not yet
    assert next_run(rent, datetime(2026, 11, 25, tzinfo=UTC)) == second - week

    # The end date and skipped times are the notice times
    assert upcoming({**rent, "until": "2026-11-24T09:00:00"}, after, 2) == [first - week]
    assert upcoming({**rent, "skip": [first - week]}, after, 1) == [second - week]

    once = {"when": {"tz": "Etc/UTC", "at": "2026-12-01T09:00:00", "drift": -week}}
    assert next_run(once, after) == first - week

    christmas = {"country": "CA", "name": "Christmas Day"}
    holiday = {"when": {"tz": "Etc/UTC", "holiday": christmas}, "start": "2026-01-01T09:00:00"}
    assert next_run({**holiday, "when": {**holiday["when"], "drift": -week}}, after) == next_run(holiday, after) - week

    # The start holds back the holiday itself, not its drifted time: a holiday
    # on its start date with a drift of -9 days is sent 9 days before it
    on_the_day = {**holiday, "start": "2026-12-25T09:00:00", "when": {**holiday["when"], "drift": -9 * 86400}}
    christmas = int(datetime(2026, 12, 25, 9, tzinfo=UTC).timestamp())
    assert next_run(on_the_day, after) == christmas - 9 * 86400


@pytest.mark.parametrize(
    ("tz", "cron", "drift", "after"),
    (
        ("Etc/UTC", "0 0 9 * * *", -3600, datetime(2026, 11, 8, 7, 59, tzinfo=UTC)),
        ("Etc/UTC", "0 0 9 * * *", -3600, datetime(2026, 11, 8, 8, 1, tzinfo=UTC)),
        ("Etc/UTC", "0 0 9 * * *", -90000, datetime(2026, 11, 8, tzinfo=UTC)),
        ("Etc/UTC", "0 0 9 1 * *", -604800, datetime(2026, 11, 20, tzinfo=UTC)),
        ("America/Toronto", "0 0 9 11 11 *", -604800, datetime(2027, 1, 1, tzinfo=UTC)),
        ("America/Toronto", "0 0 9 * * *", 90, datetime(2026, 11, 8, 13, tzinfo=UTC)),
    ),
)
def test_drift_matches_dateblock(tz, cron, drift, after):
    """A reminder's drift, early or late, lands where dateblock's own drift does."""
    expected = dateblock(f"{cron} {drift}", block=False, ref=after.astimezone(ZoneInfo(tz)))
    assert next_run({"when": {"tz": tz, "cron": cron, "drift": drift}}, after) == int(expected.timestamp())


def test_start_on_a_second_keeps_that_second():
    """A start with seconds sends on that exact second, every time."""
    after = datetime(2026, 11, 8, tzinfo=UTC)
    start = int(datetime(2026, 11, 8, 9, 0, 30, tzinfo=UTC).timestamp())
    once = {"when": {"tz": "Etc/UTC", "at": "2026-11-08T09:00:30"}}
    assert next_run(once, after) == start

    # Each repeat lands on the same second as the start
    for unit, step in (("minutes", 60), ("hours", 3600), ("days", 86400)):
        every = {"when": {"tz": "Etc/UTC", "at": "2026-11-08T09:00:30", "every": {"unit": unit}}}
        assert upcoming(every, after, 3) == [start, start + step, start + 2 * step], unit

    monthly = {"when": {"tz": "Etc/UTC", "at": "2026-11-08T09:00:30", "every": {"unit": "months"}}}
    assert upcoming(monthly, after, 2) == [start, int(datetime(2026, 12, 8, 9, 0, 30, tzinfo=UTC).timestamp())]

    # A holiday's time, taken from its start, can carry seconds too
    christmas = {"country": "CA", "name": "Christmas Day"}
    holiday = {"when": {"tz": "Etc/UTC", "holiday": christmas}, "start": "2026-11-08T09:00:30"}
    assert next_run(holiday, after) == int(datetime(2026, 12, 25, 9, 0, 30, tzinfo=UTC).timestamp())


def test_skipped_times_are_passed_over():
    """Skipped times are not due and do not count toward the run limit."""
    after = datetime(2026, 1, 1, tzinfo=UTC)
    daily = {"when": {"tz": "Etc/UTC", "cron": "0 0 9"}}
    first, second, third = upcoming(daily, after, 3)
    assert upcoming({**daily, "skip": [first, second]}, after, 2) == [third, third + 86400]
    assert upcoming({**daily, "skip": [second], "count": 2}, after, 5) == [first, third]

    # A skipped one-off is still due; only repeating reminders skip times
    once = {"when": {"tz": "Etc/UTC", "at": "2026-01-02T09:00:00"}}
    assert next_run({**once, "skip": [second]}, after) == second


def test_claim_forgets_skipped_times_that_passed(store):
    """Moving a reminder on also drops the skipped times behind it."""
    now = int(time.time())
    event = {"id": "a", "when": {"cron": "0 0 9"}, "next": now, "skip": [now - 60, now + 86400 * 400]}
    reminder_file = _save(store, "key", [event])

    scheduler = Scheduler(workers=1, grace=60)
    with patch.object(scheduler.pool, "submit"):
        scheduler.claim(reminder_file, now)

    assert store.read_reminders(reminder_file)[0]["skip"] == [now + 86400 * 400]


def test_next_run_holiday():
    """A holiday reminder is due on the holiday each year, at its start's local time of day."""
    rule = {"country": "CA", "region": "ON", "name": "Christmas Day"}
    event = {"when": {"tz": "America/Toronto", "holiday": rule}, "start": "2026-12-25T09:00:00"}
    christmas = datetime(2026, 12, 25, 9, tzinfo=TORONTO)
    assert next_run(event, datetime(2026, 12, 1, tzinfo=UTC)) == int(christmas.timestamp())

    # Once this year's has passed, next year's is due
    assert next_run(event, christmas) == int(datetime(2027, 12, 25, 9, tzinfo=TORONTO).timestamp())

    # A start in a later year holds it back until then
    later = {**event, "start": "2028-12-01T17:30:00"}
    assert next_run(later, christmas) == int(datetime(2028, 12, 25, 17, 30, tzinfo=TORONTO).timestamp())

    # Without a start, it is sent at midnight
    midnight = {"when": event["when"]}
    midnight_due = int(datetime(2026, 12, 25, tzinfo=TORONTO).timestamp())
    assert next_run(midnight, datetime(2026, 12, 1, tzinfo=UTC)) == midnight_due

    # Each year's date is worked out for that year, so holidays that move are
    # sent on the right day: Thanksgiving is the second Monday of October, and
    # Good Friday follows Easter
    for name, first, second in (
        ("Thanksgiving Day", (2026, 10, 12), (2027, 10, 11)),
        ("Good Friday", (2026, 4, 3), (2027, 3, 26)),
    ):
        moving = {**event, "when": {**event["when"], "holiday": {**rule, "name": name}}, "start": "2026-01-01T09:00:00"}
        assert upcoming(moving, datetime(2026, 1, 1, tzinfo=UTC), 2) == [
            int(datetime(*first, 9, tzinfo=TORONTO).timestamp()),
            int(datetime(*second, 9, tzinfo=TORONTO).timestamp()),
        ], name

        # Sent only once, it has nothing more after the first
        once = {**moving, "count": 1}
        assert upcoming(once, datetime(2026, 1, 1, tzinfo=UTC), 2) == [
            int(datetime(*first, 9, tzinfo=TORONTO).timestamp())
        ]

    # A name the country does not use is never due
    event = {"when": {"tz": "America/Toronto", "holiday": {**rule, "name": "Not A Holiday"}}}
    assert next_run(event, christmas) is None

    with pytest.raises(NotImplementedError):
        next_run({"when": {"holiday": {**rule, "country": "ZZ"}}}, christmas)


def test_holiday_start_uses_only_its_year_and_time():
    """A holiday's start sets the year it begins in and the time of day, never the date."""
    rule = {"country": "CA", "name": "Christmas Day"}
    after = datetime(2026, 12, 1, tzinfo=UTC)
    event = {"when": {"tz": "Etc/UTC", "holiday": rule}, "start": "2026-12-26T09:30:15"}
    assert next_run(event, after) == int(datetime(2026, 12, 25, 9, 30, 15, tzinfo=UTC).timestamp())

    later = {**event, "start": "2027-01-01T09:00:00"}
    assert next_run(later, after) == int(datetime(2027, 12, 25, 9, tzinfo=UTC).timestamp())


def test_holiday_start_from_a_time_of_day():
    """A time of day alone is placed on the holiday's next date to send."""
    assert parse_time_of_day("09:30") == clock(9, 30)
    assert parse_time_of_day("9:30:15") == clock(9, 30, 15)
    assert parse_time_of_day("2026-12-25 09:30") is None
    assert parse_time_of_day(None) is None
    with pytest.raises(ValueError):
        parse_time_of_day("25:00")

    rule = {"country": "CA", "name": "Christmas Day"}
    utc = ZoneInfo("Etc/UTC")
    start = holiday_start(rule, utc, clock(9, 30))
    assert start.endswith("-12-25T09:30:00")
    due = next_run({"when": {"tz": "Etc/UTC", "holiday": rule}, "start": start}, datetime.now(UTC))
    assert datetime.fromtimestamp(due, UTC).replace(tzinfo=None).isoformat() == start

    # A holiday not held in the years looked at uses today's date
    before = datetime.now(utc).date()
    start = holiday_start({**rule, "name": "Not A Holiday"}, utc, clock(9), drift=60)
    assert start in {f"{day}T09:00:00" for day in (before, datetime.now(utc).date())}


def test_holiday_names_keep_the_country_language():
    """Saved names stay in the country's language whatever the server locale is."""
    holiday_dates.cache_clear()
    with patch.dict(os.environ, {"LANGUAGE": "en_US"}):
        german = dict(holiday_dates("DE", None, 2027))

    assert german[date(2027, 12, 25)] == ("Erster Weihnachtstag",)
    assert dict(holiday_dates("DE", None, 2027, "en_US"))[date(2027, 12, 25)] == ("Christmas Day",)


def test_holiday_names_without_a_language_are_kept():
    """A holiday table without translations keeps the names it provides."""
    christmas = date(2027, 12, 25)
    table = MagicMock(default_language=None)
    table.__iter__.return_value = (christmas,)
    table.get_list.return_value = ["Christmas Day"]

    holiday_dates.cache_clear()
    with patch.object(schedule_module, "_country_holidays", return_value=table) as load:
        assert dict(holiday_dates("AG", None, 2027))[christmas] == ("Christmas Day",)

    # With no language to request, the original table is the only one loaded.
    load.assert_called_once_with("AG", subdiv=None, years=2027)
    holiday_dates.cache_clear()


def test_holiday_countries_and_languages():
    """Countries list their regions, and a page language finds its closest match."""
    canada = next(country for country in holiday_countries() if country["code"] == "CA")
    assert {"code": "ON", "name": "Ontario"} in canada["regions"]

    assert holiday_language("CA", "fr") == "fr"
    assert holiday_language("DE", "en") == "en_US"
    assert holiday_language("CN", "zh-hans") == "zh_CN"
    assert holiday_language("CA", "pl") is None


def test_wait_until_targets_the_exact_second():
    """The sleep ends at the requested second, or at once if it has passed."""
    started = time.monotonic()
    wait_until(int(time.time()) - 30)
    assert time.monotonic() - started < 1

    due = int(datetime(2026, 2, 28, 23, 59, 58, tzinfo=UTC).timestamp())
    with patch.object(scheduler_module, "dateblock") as block:
        wait_until(due)

    assert block.call_args.args[0] == "58 59 23 28 2"
    assert block.call_args.kwargs["ref"] == datetime(2026, 2, 28, 23, 59, 57, tzinfo=UTC)


def test_deliver_sends_with_stored_configuration(store):
    """A scheduled send uses the configuration beside its reminders."""
    reminder_file = _save(store, "key", [{"id": "a"}])
    event = {"id": "a", "title": "Hi", "body": "There", "type": "warning", "tag": "ops dev, qa", "format": "markdown"}

    with (
        patch.object(apprise.Apprise, "notify", return_value=notify_result()) as notify,
        patch.object(scheduler_module, "send_notify_webhook") as webhook,
    ):
        assert deliver(reminder_file, event) is True

    assert notify.call_args.args == ("There",)
    assert notify.call_args.kwargs["title"] == "Hi"
    assert notify.call_args.kwargs["notify_type"] == "warning"
    # A space means AND and a comma means OR, the same as a direct notify
    assert notify.call_args.kwargs["tag"] == [("ops", "dev"), "qa"]
    assert webhook.call_args.args[0] == "reminder"

    with (
        patch.object(apprise.Apprise, "notify", return_value=notify_result(success=False)),
        patch.object(scheduler_module, "send_notify_webhook"),
    ):
        assert deliver(reminder_file, event) is False

    with patch.object(apprise.Apprise, "notify", side_effect=apprise.exception.AppriseException("boom")):
        assert deliver(reminder_file, event) is False

    # The configuration was deleted after the event was queued
    store.clear("key")
    with patch.object(apprise.Apprise, "notify") as notify:
        assert deliver(reminder_file, event) is False

    notify.assert_not_called()


def test_send_uses_the_reminders_own_urls(store):
    """A reminder's own URLs are sent to alone, or with the configuration's its tag picks."""
    reminder_file = _save(store, "key", [{"id": "a"}])
    assert store.put("key", "json://plain.example\nops=json://ops.example", apprise.ConfigFormat.TEXT.value)

    def hosts(event):
        a_obj, kwargs = prepare_send(reminder_file, {"id": "a", "body": "Hi", **event})
        return sorted(server.host for server in a_obj.find(kwargs["tag"]))

    urls = ["json://one.example", "json://two.example"]
    assert hosts({"urls": urls}) == ["one.example", "two.example"]
    # An empty tag adds the configuration's untagged URLs, and a tag its matching ones
    assert hosts({"urls": urls, "tag": ""}) == ["one.example", "plain.example", "two.example"]
    assert hosts({"urls": urls, "tag": "ops"}) == ["one.example", "ops.example", "two.example"]
    # Without them, no tag picks the configuration's untagged URLs, as /notify/{KEY} does
    assert hosts({}) == ["plain.example"]
    assert hosts({"tag": "ops"}) == ["ops.example"]

    # The configuration is not needed to send to them
    store.clear("key")
    assert hosts({"urls": ["json://one.example"]}) == ["one.example"]


def test_send_applies_asset_overrides(store):
    """APPRISE_ASSET_* options win over what the reminder asks for."""
    reminder_file = _save(store, "key", [{"id": "a"}])
    assert store.put("key", "json://plain.example", apprise.ConfigFormat.TEXT.value)
    with override_settings(APPRISE_ASSET={"app_id": "Operations", "body_format": "html"}):
        a_obj, _ = prepare_send(reminder_file, {"id": "a", "body": "Hi", "format": "markdown"})

    assert a_obj.asset.app_id == "Operations"
    assert a_obj.asset.body_format == "html"


def test_send_leaves_out_urls_once_turned_off(store):
    """A reminder's own URLs are not sent to once the server stops allowing them."""
    reminder_file = _save(store, "key", [{"id": "a"}])
    assert store.put("key", "json://plain.example", apprise.ConfigFormat.TEXT.value)
    urls = ["json://one.example"]
    with override_settings(APPRISE_REMINDER_URLS_MAX=0):
        # With nothing else to send to, it is not sent
        assert prepare_send(reminder_file, {"id": "a", "body": "Hi", "urls": urls}) is None
        # Otherwise only the configuration's services are
        a_obj, kwargs = prepare_send(reminder_file, {"id": "a", "body": "Hi", "urls": urls, "tag": ""})
        assert [server.host for server in a_obj.find(kwargs["tag"])] == ["plain.example"]


def test_send_uses_the_configuration_as_it_is_now(store):
    """Each send reads the configuration again, so later tag changes apply."""
    reminder_file = _save(store, "key", [{"id": "a"}])
    event = {"id": "a", "body": "Hi", "tag": "friends"}

    def hosts():
        a_obj, kwargs = prepare_send(reminder_file, event)
        return sorted(server.host for server in a_obj.find(kwargs["tag"]))

    assert store.put("key", "friends=json://one.example", apprise.ConfigFormat.TEXT.value)
    assert hosts() == ["one.example"]

    # The tag moved to another service and gained one after the reminder was saved
    config = "family=json://one.example\nfriends=json://two.example\nfriends=json://three.example"
    assert store.put("key", config, apprise.ConfigFormat.TEXT.value)
    assert hosts() == ["three.example", "two.example"]


def test_scan_hands_out_due_events(store):
    """Due events are claimed and sent, and the soonest remaining time is returned."""
    now = int(time.time())
    soon = now + 600
    reminder_file = _save(
        store,
        "key",
        [
            {"id": "once", "when": {"at": "2000-01-01T00:00:00"}, "next": now - 5},
            {"id": "later", "when": {"at": "2999-01-01T00:00:00"}, "next": soon},
            {"id": "off", "enabled": False, "next": now - 5},
            {"id": "done", "next": None},
        ],
    )
    scheduler = Scheduler(workers=1, grace=60)
    with patch.object(scheduler_module, "deliver", return_value=True) as send:
        assert scheduler.scan() == soon
        scheduler.pool.shutdown(wait=True)

    assert send.call_args.args[1]["id"] == "once"
    events = {event["id"]: event for event in store.read_reminders(reminder_file)}
    assert events["once"]["next"] is None
    assert events["once"]["runs"] == 1
    assert events["once"]["last"]["ok"] is True
    assert events["once"]["last"]["due"] == now - 5
    assert "runs" not in events["off"]


def test_scan_looks_again_soon_when_something_cannot_be_read(store):
    """A file, folder or configuration that cannot be read is looked at again soon."""
    now = int(time.time())
    later = now + 3 * scheduler_module.RECHECK
    _save(store, "key", [{"id": "later", "when": {"at": "2999-01-01T00:00:00"}, "next": later}])
    scheduler = Scheduler(workers=1, grace=60)
    try:
        assert scheduler.scan() == later

        # A damaged reminder file
        other = store.reminder_path("damaged")
        os.makedirs(os.path.dirname(other), exist_ok=True)
        with open(other, "w") as f:
            f.write("not json")

        assert scheduler.scan() < later
        os.unlink(other)
        assert scheduler.scan() == later

        # A configuration whose file cannot be checked
        with patch.object(store, "reminder_has_config", return_value=None):
            assert scheduler.scan() < later

        # A folder that cannot be listed; the others are still gone through
        real = store.reminder_files
        with patch.object(
            store, "reminder_files", side_effect=lambda complete=False, quiet=False: None if complete else real()
        ):
            assert scheduler.scan() < later

    finally:
        scheduler.pool.shutdown(wait=True)


def test_scan_reports_something_unreadable_once(store, caplog):
    """A file or folder that stays unreadable is warned about once, then only noted at debug level."""
    damaged = store.reminder_path("damaged")
    os.makedirs(os.path.dirname(damaged), exist_ok=True)
    with open(damaged, "w") as f:
        f.write("not json")

    real = store.reminder_files

    def unlistable(complete=False, quiet=False):
        # One folder cannot be listed; the rest still can
        if complete:
            scheduler_module.logger.log(logging.DEBUG if quiet else logging.WARNING, "Could not list reminders in x")
            return None
        return real()

    scheduler = Scheduler(workers=1, grace=60)
    try:
        with patch.object(store, "reminder_files", side_effect=unlistable), caplog.at_level(logging.DEBUG, "django"):
            for _ in range(3):
                scheduler.scan()

        warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
        assert sum("Could not read reminders" in message for message in warnings) == 1
        assert sum("Could not list reminders" in message for message in warnings) == 1
        # Still looked at on every scan, just quietly
        assert sum("Could not read reminders" in r.getMessage() for r in caplog.records) == 3

        # Once it can be read again, a later failure is reported again
        os.unlink(damaged)
        caplog.clear()
        with caplog.at_level(logging.DEBUG, "django"):
            scheduler.scan()
            assert "Read again what could not be read before" in caplog.text
            with open(damaged, "w") as f:
                f.write("not json")

            scheduler.scan()

        warned = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert any("Could not read reminders" in r.getMessage() for r in warned)

    finally:
        scheduler.pool.shutdown(wait=True)


def test_scan_claims_the_longest_overdue_file_first(store):
    """A Config ID that sorts first cannot keep one waiting longer from its turn."""
    now = int(time.time())
    first = _save(
        store, "aaa", [{"id": f"a{n}", "when": {"at": "2000-01-01T00:00:00"}, "next": now - 5} for n in range(3)]
    )
    later = _save(store, "zzz", [{"id": "z", "when": {"at": "2000-01-01T00:00:00"}, "next": now - 50}])
    scheduler = Scheduler(workers=1, grace=600)
    try:
        with (
            patch.object(scheduler_module, "deliver", return_value=True),
            patch.object(scheduler, "claim", wraps=scheduler.claim) as claim,
        ):
            scheduler.scan()

    finally:
        scheduler.pool.shutdown(wait=True)

    # The file 50 seconds late goes before the one only 5 seconds late
    assert [call.args[0] for call in claim.call_args_list] == [later, first]


def test_scan_tries_again_when_the_reminder_lock_cannot_be_opened(store):
    """A lock file that cannot be opened is tried again soon, without stopping the scheduler."""
    now = int(time.time())
    _save(store, "key", [{"id": "due", "when": {"at": "2000-01-01T00:00:00"}, "next": now - 5}])
    scheduler = Scheduler(workers=1, grace=60)
    try:
        with patch.object(scheduler, "claim", side_effect=OSError("read-only")):
            assert scheduler.scan() <= int(time.time()) + scheduler_module.RECHECK

    finally:
        scheduler.pool.shutdown(wait=True)


def test_claim_stops_a_damaged_reminder(store):
    """A reminder damaged on disk is stopped instead of stopping the scheduler."""
    now = int(time.time())
    reminder_file = _save(
        store,
        "key",
        [
            {"id": "when", "when": "garbage", "next": now - 5},
            {"id": "skip", "when": {"cron": "0 0 9"}, "skip": ["x"], "next": now - 5},
            {"id": "runs", "when": {"cron": "0 0 9"}, "runs": "x", "next": now - 5},
        ],
    )
    scheduler = Scheduler(workers=1, grace=60)
    with patch.object(scheduler.pool, "submit"):
        events = scheduler.claim(reminder_file, now)

    assert [event["next"] for event in events] == [None, None, None]


def test_reminders_sent_to_their_own_urls_alone_need_no_configuration(store):
    """Without a configuration, a reminder with only its own URLs is still sent; others wait."""
    now = int(time.time())
    urls = ["json://one.example"]
    events = [
        {"id": "own", "urls": urls, "when": {"at": "2000-01-01T00:00:00"}, "next": now - 5},
        {"id": "own-later", "urls": urls, "when": {"at": "2999-01-01T00:00:00"}, "next": now + 600},
        {"id": "untagged", "urls": urls, "tag": "", "when": {"at": "2000-01-01T00:00:00"}, "next": now - 5},
        {"id": "tagged", "tag": "ops", "when": {"at": "2999-01-01T00:00:00"}, "next": now + 60},
    ]
    reminder_file = store.reminder_path("key")
    assert store.write_reminders(reminder_file, events)

    scheduler = Scheduler(workers=1, grace=60)
    with patch.object(scheduler_module, "deliver", return_value=True) as send:
        assert scheduler.scan() == now + 600
        scheduler.pool.shutdown(wait=True)

    assert [call.args[1]["id"] for call in send.call_args_list] == ["own"]
    saved = {event["id"]: event for event in store.read_reminders(reminder_file)}
    assert saved["own"]["next"] is None
    assert saved["untagged"]["next"] == now - 5


def test_scan_skips_reminders_without_a_configuration(store):
    """Reminders without a configuration wait, unchanged, until one is saved."""
    now = int(time.time())
    events = [
        {"id": "due", "when": {"at": "2000-01-01T00:00:00"}, "next": now - 5},
        {"id": "later", "when": {"at": "2999-01-01T00:00:00"}, "next": now + 600},
        {"id": "off", "enabled": False, "when": {"at": "2999-01-01T00:00:00"}, "next": now + 60},
    ]
    reminder_file = store.reminder_path("key")
    assert store.write_reminders(reminder_file, events)

    scheduler = Scheduler(workers=1, grace=60)
    with patch.object(scheduler_module, "deliver", return_value=True) as send:
        # Nothing is sent and nothing is left to wait for
        assert scheduler.scan() is None
        send.assert_not_called()
        assert store.read_reminders(reminder_file) == events

        # Saving a configuration again lets the due reminder go out
        assert store.put("key", "json://localhost", apprise.ConfigFormat.TEXT.value)
        assert scheduler.scan() == now + 600
        scheduler.pool.shutdown(wait=True)

    assert send.call_args.args[1]["id"] == "due"
    saved = {event["id"]: event for event in store.read_reminders(reminder_file)}
    assert saved["off"]["enabled"] is False


def test_claim_skips_events_past_the_grace_time(store):
    """An overdue one-off is skipped and a repeating event moves on without a backlog."""
    now = int(time.time())
    reminder_file = _save(
        store,
        "key",
        [
            {"id": "once", "when": {"at": "2000-01-01T00:00:00"}, "next": now - 7200},
            {"id": "daily", "when": {"cron": "0 0 9"}, "next": now - 7200},
            {"id": "broken", "when": {"cron": "garbage"}, "next": now - 5},
        ],
    )

    scheduler = Scheduler(workers=1, grace=3600)
    with patch.object(scheduler.pool, "submit") as submit:
        events = {event["id"]: event for event in scheduler.claim(reminder_file, now)}

    assert events["once"]["last"]["reason"] == "late"
    # The time it missed is kept, so its diagnostics show how late it was
    assert events["once"]["last"]["due"] == now - 7200
    # A slower send of an earlier time can no longer replace it
    assert events["once"]["handled"] == now - 7200
    assert events["once"]["next"] is None
    assert events["daily"]["last"]["reason"] == "late"
    assert events["daily"]["next"] > now
    # An event whose time can no longer be worked out sends once, then stops
    assert events["broken"]["next"] is None
    assert [call.args[2]["id"] for call in submit.call_args_list] == ["broken"]
    # A send is told the time it was due
    assert submit.call_args.args[4] == now - 5


@override_settings(APPRISE_AUTH_REQUIRED=True)
@pytest.mark.parametrize(
    "record, runs",
    [
        (None, True),
        (ConfigAuthRecord(access="user", username="u", digest="d"), True),
        (ConfigAuthRecord(access="locked", username="u", digest="d"), True),
        (ConfigAuthRecord(access="public"), True),
        (ConfigAuthRecord(access="disabled"), False),
    ],
)
def test_claim_leaves_disabled_reminders_alone(store, record, runs):
    """A disabled configuration's due reminders are neither sent nor changed."""
    now = int(time.time())
    events = [{"id": "a", "when": {"at": "2000-01-01T00:00:00"}, "next": now}]
    reminder_file = _save(store, "key", events)
    if record is not None:
        assert store._write_auth_record("key", record)

    scheduler = Scheduler(workers=1, grace=60)
    with patch.object(scheduler.pool, "submit") as submit:
        claimed = scheduler.claim(reminder_file, now)

    assert submit.called is runs
    if runs:
        assert claimed[0]["runs"] == 1
    else:
        # Nothing is handed back to wait on, and the file is left as it was
        assert claimed == []
        assert store.read_reminders(reminder_file) == events


@override_settings(APPRISE_AUTH_REQUIRED=True)
def test_scan_never_waits_on_a_disabled_configuration(store):
    """A disabled configuration's reminders are skipped, due or not, until its access changes."""
    now = int(time.time())
    later = now + 600
    reminder_file = _save(
        store,
        "key",
        [
            {"id": "due", "when": {"at": "2000-01-01T00:00:00"}, "next": now - 5},
            {"id": "later", "when": {"at": "2999-01-01T00:00:00"}, "next": later},
        ],
    )
    before = store.read_reminders(reminder_file)
    assert store.set_access("key", "disabled")

    scheduler = Scheduler(workers=1, grace=60)
    try:
        with patch.object(scheduler_module, "deliver") as send:
            # Nothing to wait for, and nothing sent or changed
            assert scheduler.scan() is None
            assert store.read_reminders(reminder_file) == before

            # An access record that cannot be read is looked at again soon
            with patch.object(scheduler_module, "access_allows", return_value=None):
                assert scheduler.scan() <= int(time.time()) + scheduler_module.RECHECK

            # Turned back on, the due reminder goes out and the later one is waited on
            assert store.set_access("key", "public")
            assert scheduler.scan() == later
            scheduler.pool.shutdown(wait=True)

        assert [call.args[1]["id"] for call in send.call_args_list] == ["due"]

    finally:
        scheduler.pool.shutdown(wait=True)


@override_settings(APPRISE_AUTH_REQUIRED=True)
def test_send_drops_a_reminder_disabled_while_it_waited(store):
    """A send still waiting for a worker when its configuration is disabled sends nothing."""
    events = [{"id": "a", "when": {"at": "2000-01-01T00:00:00"}, "next": None}]
    reminder_file = _save(store, "key", events)
    assert store.set_access("key", "disabled")

    with patch.object(scheduler_module, "deliver") as send:
        Scheduler(workers=1, grace=60).send(reminder_file, dict(events[0]))

    send.assert_not_called()
    assert store.read_reminders(reminder_file) == events


@override_settings(APPRISE_AUTH_REQUIRED=True)
def test_send_drops_a_reminder_whose_access_became_unreadable(store):
    """A send still waiting for a worker when its access record breaks sends nothing."""
    events = [{"id": "a", "when": {"at": "2000-01-01T00:00:00"}, "next": None}]
    reminder_file = _save(store, "key", events)
    path, filename = store.auth_path("key")
    with open(os.path.join(path, filename), "w") as f:
        f.write("not json")

    with patch.object(scheduler_module, "deliver") as send:
        Scheduler(workers=1, grace=60).send(reminder_file, dict(events[0]))

    send.assert_not_called()
    assert store.read_reminders(reminder_file) == events


def test_access_allows_without_logins_but_not_with_a_damaged_record(store):
    """Reminders run when logins are off; a damaged access record is unknown."""
    reminder_file = _save(store, "key", [{"id": "a"}])
    assert store._write_auth_record("key", ConfigAuthRecord(access="disabled"))

    with override_settings(APPRISE_AUTH_REQUIRED=False):
        assert access_allows(reminder_file) is True

    with override_settings(APPRISE_AUTH_REQUIRED=True):
        assert access_allows(reminder_file) is False
        path, filename = store.auth_path("key")
        with open(os.path.join(path, filename), "w") as f:
            f.write("not json")

        # A damaged record might say "disabled"
        assert access_allows(reminder_file) is None


@override_settings(APPRISE_AUTH_REQUIRED=True)
def test_claim_holds_reminders_while_access_cannot_be_read(store):
    """Due reminders are neither sent nor paused until the access record reads again."""
    now = int(time.time())
    events = [{"id": "a", "when": {"at": "2000-01-01T00:00:00"}, "next": now}]
    reminder_file = _save(store, "key", events)
    path, filename = store.auth_path("key")
    with open(os.path.join(path, filename), "w") as f:
        f.write("not json")

    scheduler = Scheduler(workers=1, grace=60)
    with patch.object(scheduler.pool, "submit") as submit:
        assert scheduler.claim(reminder_file, now) is None

    submit.assert_not_called()
    assert store.read_reminders(reminder_file) == events


def test_claim_rereads_the_file(store):
    """An event removed before the claim is not sent."""
    now = int(time.time())
    reminder_file = _save(store, "key", [{"id": "a", "when": {"at": "2000-01-01T00:00:00"}, "next": now}])
    store.write_reminders(reminder_file, [])

    scheduler = Scheduler(workers=1, grace=60)
    with patch.object(scheduler.pool, "submit") as submit:
        assert scheduler.claim(reminder_file, now) == []

    submit.assert_not_called()


def test_send_records_the_result(store):
    """The result is saved on the event, unless the event was removed meanwhile."""
    reminder_file = _save(store, "key", [{"id": "a"}, {"id": "b"}])
    scheduler = Scheduler(workers=1, grace=60)

    with patch.object(scheduler_module, "deliver", return_value=False):
        scheduler.send(reminder_file, {"id": "b"})
        scheduler.send(reminder_file, {"id": "gone"})

    events = store.read_reminders(reminder_file)
    assert "last" not in events[0]
    assert events[1]["last"]["ok"] is False
    # Sent outside the schedule, it has no time it was due
    assert "due" not in events[1]["last"]


def test_a_slow_send_never_replaces_a_newer_result(store):
    """A send that finishes after a later time was handled leaves that later result."""
    scheduler = Scheduler(workers=1, grace=60)
    for newer in (
        # The next time was skipped as late while this one was still sending
        {"last": {"at": 260, "ok": False, "reason": "late", "due": 200}, "handled": 200},
        # Or it was sent, and finished first
        {"last": {"at": 205, "ok": True, "due": 200}, "handled": 200},
        # Or that later result was then cleared
        {"last": None, "handled": 200},
    ):
        reminder_file = _save(store, "key", [{"id": "a", **newer}])
        with patch.object(scheduler_module, "deliver", return_value=True):
            scheduler.send(reminder_file, {"id": "a"}, due=100)

        assert store.read_reminders(reminder_file)[0] == {"id": "a", **newer}

    # An older result is still replaced, as is one saved by an older release,
    # which has nothing to say what it is done with
    for older in ({"last": {"at": 40, "ok": False, "due": 30}, "handled": 30}, {"last": {"at": 160, "ok": True}}):
        reminder_file = _save(store, "key", [{"id": "a", **older}])
        with patch.object(scheduler_module, "deliver", return_value=True):
            scheduler.send(reminder_file, {"id": "a"}, due=100)

        saved = store.read_reminders(reminder_file)[0]
        assert (saved["last"]["due"], saved["handled"]) == (100, 100)


def test_a_send_from_an_older_schedule_is_not_recorded(store):
    """A send claimed before the reminder got a new time or start, or was paused, is dropped, whatever its time."""
    reminder_file = _save(store, "key", [{"id": "a", "revision": "b" * 32, "last": None}])
    with patch.object(scheduler_module, "deliver", return_value=True):
        # Due later than anything, as after the clock was set back
        Scheduler(workers=1, grace=60).send(reminder_file, {"id": "a", "revision": "a" * 32}, due=10**10)

    assert store.read_reminders(reminder_file)[0]["last"] is None


def test_send_result_is_dropped_when_the_reminder_goes_while_it_is_found(store):
    """A reminder found in another file but gone once that file is locked is not recorded."""
    _save(store, "old", [])
    other = _save(store, "new", [{"id": "a"}])
    scheduler = Scheduler(workers=1, grace=60)
    with (
        patch.object(scheduler_module, "deliver", return_value=True),
        patch.object(Scheduler, "record", return_value=False) as record,
    ):
        scheduler.send(store.reminder_path("old"), {"id": "a"})

    # Its own file, then the file it was found in; nothing else is tried
    assert [call.args[0] for call in record.call_args_list] == [store.reminder_path("old"), other]
    assert "last" not in store.read_reminders(other)[0]


def test_send_result_skips_another_reminder_with_the_same_id(store):
    """A reminder elsewhere that shares the ID, but was added at another time, is left alone."""
    _save(store, "old", [])
    other = _save(store, "new", [{"id": "a", "created": 2}])
    scheduler = Scheduler(workers=1, grace=60)
    with patch.object(scheduler_module, "deliver", return_value=True):
        scheduler.send(store.reminder_path("old"), {"id": "a", "created": 1})

    assert "last" not in store.read_reminders(other)[0]


def test_a_config_id_moved_mid_send_still_sends_and_records(store):
    """A reminder claimed just before its Config ID moves still goes out, and its result is kept."""
    now = int(time.time())
    reminder_file = _save(store, "old", [{"id": "a", "body": "Hi", "when": {"at": "2000-01-01T00:00:00"}, "next": now}])
    scheduler = Scheduler(workers=1, grace=60)
    with patch.object(scheduler.pool, "submit") as submit:
        scheduler.claim(reminder_file, now)

    # The Config ID moves before the queued send starts
    assert store.move("old", "new") == MoveResult.MOVED
    task, *args = submit.call_args.args
    with patch("apprise.Apprise.notify", return_value=True) as notify:
        task(*args)

    notify.assert_called_once()
    (event,) = store.read_reminders(store.reminder_path("new"))
    assert event["last"]["ok"] is True


def test_sleep_is_skipped_after_a_change(store):
    """A change noted during a scan is acted on without sleeping first."""
    scheduler = Scheduler(workers=1, grace=60)
    scheduler._on_signal(signal.SIGUSR1, None)
    assert scheduler.dirty is True
    assert scheduler.stopping is False

    with patch.object(scheduler_module, "wait_until") as wait:
        scheduler.sleep(None)

    wait.assert_not_called()


def test_run_refuses_a_second_scheduler(store):
    """Only one scheduler runs against a configuration directory."""
    with store.scheduler_lock():
        assert Scheduler(workers=1, grace=60).run() is False


def test_run_wakes_for_a_sooner_event(store, restore_signals):
    """A wake signal ends the sleep so a newly added sooner event is sent."""
    # Only something a year away is queued, so the scheduler sleeps on it
    far = int(time.time()) + 365 * 86400
    reminder_file = _save(store, "key", [{"id": "far", "when": {"at": "2999-01-01T00:00:00"}, "next": far}])
    sent = threading.Event()

    def add_sooner():
        # Like a web worker in another process, this thread never takes the signal itself
        _leave_signals_to_main_thread()
        time.sleep(0.5)
        with store.reminder_guard():
            events = store.read_reminders(reminder_file)
            events.append({"id": "soon", "when": {"at": "2000-01-01T00:00:00"}, "next": int(time.time()) + 1})
            store.write_reminders(reminder_file, events)

        # A web request in another process sends this after saving
        os.kill(os.getpid(), signal.SIGUSR1)
        sent.wait(10)
        os.kill(os.getpid(), signal.SIGTERM)

    def record(_schedule_file, event, **_kwargs):
        sent.set()
        return True

    worker = threading.Thread(target=add_sooner)
    started = time.monotonic()
    with patch.object(scheduler_module, "deliver", side_effect=record) as send:
        worker.start()
        assert Scheduler(workers=1, grace=60).run() is True

    worker.join()
    assert time.monotonic() - started < 10
    assert [call.args[1]["id"] for call in send.call_args_list] == ["soon"]


def test_run_waits_quietly_when_nothing_is_queued(store, restore_signals):
    """With nothing queued the scheduler waits for a signal, then stops cleanly."""

    def stop():
        _leave_signals_to_main_thread()
        os.kill(os.getpid(), signal.SIGINT)

    threading.Timer(0.5, stop).start()
    assert Scheduler(workers=1, grace=60).run() is True


def test_run_rests_when_nothing_is_scheduled(store, restore_signals, caplog):
    """After a whole RECHECK with nothing scheduled, the scheduler hands its lock to ``rest``."""
    # A paused reminder needs nothing from the scheduler
    _save(store, "key", [{"id": "off", "when": {"at": "2999-01-01T00:00:00"}, "next": None}])
    handed = []

    def rest(lock, seen):
        handed.append((lock, seen, set(signal.pthread_sigmask(signal.SIG_BLOCK, []))))
        # Still holding the lock, so saves can find and signal it
        assert store.scheduler_running() is True

    started = time.monotonic()
    with patch.object(scheduler_module, "RECHECK", 1), caplog.at_level(scheduler_module.TRACE, logger="django"):
        assert Scheduler(workers=1, grace=60).run(rest=rest) is True

    # It waited out the whole RECHECK first, so it never restarts more often
    assert time.monotonic() - started >= 1
    ((lock, seen, blocked),) = handed
    assert isinstance(lock, int)
    assert seen == store.reminders_changed()
    # The wake and stop signals wait for the next program
    assert set(scheduler_module.WAKE_SIGNALS) <= blocked
    # Routine, so only shown at debug level, with the hand-over at trace level
    (resting,) = [r for r in caplog.records if "resting until reminders change" in r.getMessage()]
    assert resting.levelno == logging.DEBUG
    assert any(r.levelno == scheduler_module.TRACE and "to the waiter" in r.getMessage() for r in caplog.records)
    assert "Scheduler stopped" not in caplog.text


def test_run_takes_back_the_lock_and_signals_from_resting(store, restore_signals, caplog):
    """Back from resting, the scheduler keeps the handed lock and acts on a signal sent meanwhile."""
    path = os.path.join(store.root, ".scheduler.pid")
    os.makedirs(store.root, exist_ok=True)
    held = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(held, fcntl.LOCK_EX)
    taken = []
    real_lock = store.scheduler_lock

    def lock(wait=False, held=None):
        # Note what the scheduler was handed and kept
        taken.append(held)
        return real_lock(wait=wait, held=held)

    # A stop sent while it rested waits, blocked, for the scheduler
    signal.pthread_sigmask(signal.SIG_BLOCK, scheduler_module.WAKE_SIGNALS)
    signal.pthread_kill(threading.main_thread().ident, signal.SIGTERM)
    with (
        patch.object(store, "scheduler_lock", side_effect=lock),
        patch.object(store, "recover_removed_reminders") as recover,
        caplog.at_level(logging.DEBUG, logger="django"),
    ):
        assert Scheduler(workers=1, grace=60).run(held=held) is True

    assert taken == [held]
    assert "Scheduler stopped" in caplog.text
    assert not set(scheduler_module.WAKE_SIGNALS) & signal.pthread_sigmask(signal.SIG_BLOCK, [])
    # Coming back is routine: logged at debug level, and removals are only
    # finished on a real start
    (resumed,) = [r for r in caplog.records if "Scheduler resumed" in r.getMessage()]
    assert resumed.levelno == logging.DEBUG
    recover.assert_not_called()


def test_a_lock_file_replaced_while_resting_is_taken_fresh(store, restore_signals):
    """The old lock handed back is closed, so none piles up, and the new lock file is taken."""
    path = os.path.join(store.root, ".scheduler.pid")
    os.makedirs(store.root, exist_ok=True)
    old = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(old, fcntl.LOCK_EX)
    os.set_inheritable(old, True)
    # Replaced while the waiter held the old one
    os.unlink(path)
    running = []

    def stop():
        running.append(store.scheduler_running())
        _leave_signals_to_main_thread()
        os.kill(os.getpid(), signal.SIGTERM)

    threading.Timer(0.5, stop).start()
    assert Scheduler(workers=1, grace=60).run(held=old) is True
    # The new lock file was taken while it ran
    assert running == [True]
    with pytest.raises(OSError):
        os.fstat(old)


def test_a_handed_number_that_is_a_standard_stream_is_never_closed(store, restore_signals):
    """A wrong lock number never closes the process's own input or output."""
    signal.pthread_sigmask(signal.SIG_BLOCK, scheduler_module.WAKE_SIGNALS)
    signal.pthread_kill(threading.main_thread().ident, signal.SIGTERM)
    assert Scheduler(workers=1, grace=60).run(held=1) is True

    # Standard output is still open
    os.fstat(1)


def test_a_scheduler_back_from_rest_can_be_stopped_while_waiting_for_the_lock(store, restore_signals):
    """With the lock file replaced and taken by another scheduler, a stop still ends the wait."""
    path = os.path.join(store.root, ".scheduler.pid")
    os.makedirs(store.root, exist_ok=True)
    old = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(old, fcntl.LOCK_EX)
    os.unlink(path)
    # Another scheduler holds the replacement
    other = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(other, fcntl.LOCK_EX)

    # Back from rest: the stop signals arrive blocked
    signal.pthread_sigmask(signal.SIG_BLOCK, scheduler_module.WAKE_SIGNALS)
    signal.signal(signal.SIGINT, signal.default_int_handler)
    main = threading.main_thread().ident
    interrupt = threading.Timer(0.5, signal.pthread_kill, (main, signal.SIGINT))
    # Lets the lock go in the end, so a wait that ignored the stop fails rather than hangs
    release = threading.Timer(5, os.close, (other,))
    interrupt.start()
    release.start()
    try:
        with pytest.raises(KeyboardInterrupt):
            Scheduler(workers=1, grace=60).run(wait=True, held=old)

    finally:
        interrupt.cancel()
        release.cancel()
        for descriptor in (other, old):
            with suppress(OSError):
                os.close(descriptor)


def test_a_stop_is_not_held_up_when_the_lock_cannot_be_opened(store, restore_signals):
    """Back from rest with the lock out of reach, a stop that arrived meanwhile still ends the process."""
    # Back from rest: the stop signals arrive blocked, and one is waiting
    signal.pthread_sigmask(signal.SIG_BLOCK, scheduler_module.WAKE_SIGNALS)
    signal.signal(signal.SIGINT, signal.default_int_handler)
    signal.pthread_kill(threading.main_thread().ident, signal.SIGINT)
    # Such as a configuration folder that can no longer be reached
    with (
        patch.object(store, "scheduler_lock", side_effect=lambda **_kwargs: nullcontext(None)),
        pytest.raises(KeyboardInterrupt),
    ):
        Scheduler(workers=1, grace=60).run(wait=True)


def test_a_failed_rest_keeps_the_scheduler_sending(store, restore_signals, caplog):
    """When the waiter cannot be started, the scheduler keeps its lock and goes on sending."""
    reminder_file = _save(store, "key", [{"id": "off", "when": {"at": "2999-01-01T00:00:00"}, "next": None}])
    rested = []
    held = []
    sent = threading.Event()

    def rest(lock, _seen):
        rested.append(lock)
        # Such as Python being replaced by an upgrade
        raise FileNotFoundError("no such interpreter")

    def add_due():
        _leave_signals_to_main_thread()
        deadline = time.monotonic() + 10
        while not rested and time.monotonic() < deadline:
            time.sleep(0.05)

        time.sleep(0.2)
        with store.reminder_guard():
            due = {"id": "soon", "when": {"at": "2000-01-01T00:00:00"}, "next": int(time.time())}
            store.write_reminders(reminder_file, [due])

        os.kill(os.getpid(), signal.SIGUSR1)
        sent.wait(10)
        os.kill(os.getpid(), signal.SIGTERM)

    def record(_reminder_file, event, **_kwargs):
        # Still the running scheduler, and the lock is not passed on to anything it starts
        held.append((store.scheduler_running(), os.get_inheritable(rested[0])))
        sent.set()
        return True

    worker = threading.Thread(target=add_due)
    with (
        patch.object(scheduler_module, "RECHECK", 1),
        patch.object(scheduler_module, "deliver", side_effect=record) as send,
        caplog.at_level(logging.WARNING, logger="django"),
    ):
        worker.start()
        assert Scheduler(workers=1, grace=60).run(rest=rest) is True

    worker.join()
    # Tried once only, then kept going in full
    assert len(rested) == 1
    assert [call.args[1]["id"] for call in send.call_args_list] == ["soon"]
    assert held == [(True, False)]
    assert sum("Could not rest" in r.getMessage() for r in caplog.records) == 1


def test_a_burst_of_changes_costs_one_scan(store, restore_signals):
    """Many saves in a row are handled by one scan rather than one each."""
    scheduler = Scheduler(workers=1, grace=60)
    real_scan = scheduler.scan
    scans = []

    def scan():
        scans.append(time.monotonic())
        return real_scan()

    def burst():
        _leave_signals_to_main_thread()
        time.sleep(0.5)
        # Like 50 saves arriving back to back
        for _ in range(50):
            os.kill(os.getpid(), signal.SIGUSR1)
            time.sleep(0.002)

        time.sleep(1)
        os.kill(os.getpid(), signal.SIGTERM)

    worker = threading.Thread(target=burst)
    with patch.object(scheduler, "scan", side_effect=scan), patch.object(scheduler_module, "WAKE_DELAY", 0.5):
        worker.start()
        assert scheduler.run() is True

    worker.join()
    # The first scan, then one or two for the whole burst
    assert len(scans) <= 3


def test_a_handed_lock_that_cannot_be_recorded_is_closed_once(store, restore_signals):
    """Back from rest with a full disk, the scheduler gives up its lock, closing it exactly once."""
    path = os.path.join(store.root, ".scheduler.pid")
    os.makedirs(store.root, exist_ok=True)
    handed = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(handed, fcntl.LOCK_EX)
    signal.pthread_sigmask(signal.SIG_BLOCK, scheduler_module.WAKE_SIGNALS)
    with (
        patch("os.pwrite", side_effect=OSError(errno.ENOSPC, "No space left on device")),
        patch("os.close", wraps=os.close) as close,
    ):
        assert Scheduler(workers=1, grace=60).run(wait=True, held=handed) is False

    # Closed once, so a number reused by another file in between is never closed by mistake
    assert [call.args[0] for call in close.call_args_list].count(handed) == 1
    assert store.scheduler_running() is False


def test_a_handed_number_that_is_not_a_file_is_never_closed(store, restore_signals):
    """A wrong lock number that points at something other than a file is left open."""
    reader, writer = os.pipe()
    try:
        signal.pthread_sigmask(signal.SIG_BLOCK, scheduler_module.WAKE_SIGNALS)
        signal.pthread_kill(threading.main_thread().ident, signal.SIGTERM)
        assert Scheduler(workers=1, grace=60).run(held=reader) is True

        # The pipe is still open
        os.fstat(reader)

    finally:
        os.close(reader)
        os.close(writer)


def test_a_real_start_is_logged_and_finishes_removals(store, restore_signals, caplog):
    """A fresh start is logged at info level and finishes removals a crash left part way."""
    signal.pthread_sigmask(signal.SIG_BLOCK, scheduler_module.WAKE_SIGNALS)
    signal.pthread_kill(threading.main_thread().ident, signal.SIGTERM)
    with (
        patch.object(store, "recover_removed_reminders", return_value=0) as recover,
        caplog.at_level(logging.INFO, logger="django"),
    ):
        assert Scheduler(workers=1, grace=60).run() is True

    (started,) = [r for r in caplog.records if "Scheduler started" in r.getMessage()]
    assert started.levelno == logging.INFO
    recover.assert_called_once_with()


def test_run_keeps_running_while_a_reminder_is_scheduled(store, restore_signals):
    """A reminder still to come keeps the full scheduler running."""
    far = int(time.time()) + 365 * 86400
    _save(store, "key", [{"id": "far", "when": {"at": "2999-01-01T00:00:00"}, "next": far}])

    def stop():
        _leave_signals_to_main_thread()
        os.kill(os.getpid(), signal.SIGTERM)

    threading.Timer(0.5, stop).start()
    with patch.object(scheduler_module, "wait_until", side_effect=lambda _due: time.sleep(5)):
        assert Scheduler(workers=1, grace=60).run(rest=lambda *_args: pytest.fail("rested")) is True


@pytest.mark.parametrize("signum", [signal.SIGUSR1, signal.SIGTERM])
def test_a_signal_while_the_last_sends_finish_is_kept_for_the_waiter(store, restore_signals, signum):
    """A change or stop that lands while the last sends finish waits for the waiter, so it is never lost."""
    scheduler = Scheduler(workers=1, grace=60)
    real_shutdown = scheduler.pool.shutdown
    pending = []

    def shutdown(wait=True):
        # The signal lands while sends are finishing
        signal.pthread_kill(threading.main_thread().ident, signum)
        real_shutdown(wait=wait)

    def rest(_lock, _seen):
        pending.append(signal.sigpending())
        # Taken here, as the waiter would take it
        signal.sigwait({signum})

    with (
        patch.object(scheduler_module, "RECHECK", 0),
        patch.object(scheduler.pool, "shutdown", side_effect=shutdown),
    ):
        assert scheduler.run(rest=rest) is True

    (waiting,) = pending
    assert signum in waiting
    # This process never acted on it
    assert scheduler.stopping is False


def test_a_change_noted_before_resting_is_looked_at_first(store, restore_signals):
    """A save that lands during the last scan is scanned for before the scheduler rests."""
    scheduler = Scheduler(workers=1, grace=60)
    real_scan = scheduler.scan
    # The signals blocked during each scan
    blocked = []

    def scan():
        blocked.append(signal.pthread_sigmask(signal.SIG_BLOCK, []))
        # A save lands during the first scan only
        scheduler.dirty = len(blocked) == 1
        return real_scan()

    rest = MagicMock()
    with (
        patch.object(scheduler_module, "RECHECK", 0),
        patch.object(scheduler_module, "WAKE_DELAY", 0),
        patch.object(scheduler, "scan", side_effect=scan),
    ):
        assert scheduler.run(rest=rest) is True

    # Scanned again, with the signals let through, before resting
    assert len(blocked) == 2
    assert not set(scheduler_module.WAKE_SIGNALS) & blocked[1]
    rest.assert_called_once()


def test_rest_hands_the_lock_to_the_waiter(store):
    """Resting swaps the process for the waiter, which keeps the lock and starts this command again."""
    command_module = import_module("api.management.commands.scheduler")
    with (
        patch.object(command_module, "ConfigCache", store),
        store.scheduler_lock() as lock,
        patch.object(command_module.os, "execv") as execv,
        patch.object(command_module.sys, "orig_argv", ["python3", "-X", "dev", "manage.py", "scheduler"]),
    ):
        command_module.rest(lock, 1234)
        # The waiter's copy of the lock stays open through the swap
        assert os.get_inheritable(lock) is True

    program, argv = execv.call_args.args
    assert argv[:4] == [program, "-I", "-S", command_module.scheduler_wait.__file__]
    assert argv[4:8] == [str(lock), os.path.join(store.root, ".reminder.changed"), "1234", str(RECHECK)]
    # Once reminders change, the waiter runs this same command again, Python options included
    assert argv[8:] == [program, "-X", "dev", "manage.py", "scheduler"]


@pytest.mark.parametrize("executable", ["", None])
def test_rest_fails_cleanly_without_a_known_python(store, executable):
    """Without a path to Python, resting raises OSError, so the scheduler goes on without it."""
    command_module = import_module("api.management.commands.scheduler")
    with (
        patch.object(command_module, "ConfigCache", store),
        store.scheduler_lock() as lock,
        patch.object(command_module.sys, "executable", executable),
        patch.object(command_module.os, "execv") as execv,
    ):
        with pytest.raises(OSError):
            command_module.rest(lock, 1234)

        # Nothing started could be handed the lock
        assert os.get_inheritable(lock) is False

    execv.assert_not_called()


@override_settings(APPRISE_REMINDER_ENABLED=False)
def test_command_exits_when_disabled():
    """A disabled scheduler exits cleanly without starting."""
    out = io.StringIO()
    with patch("api.management.commands.scheduler.Scheduler") as scheduler:
        management.call_command("scheduler", stdout=out)

    scheduler.assert_not_called()
    assert "disabled" in out.getvalue()


@override_settings(APPRISE_STATEFUL_MODE="disabled")
def test_command_exits_without_stateful_storage():
    """Without stored configurations there is nothing to schedule."""
    with patch("api.management.commands.scheduler.Scheduler") as scheduler:
        management.call_command("scheduler", stdout=io.StringIO())

    scheduler.assert_not_called()


@override_settings(APPRISE_REMINDER_WORKERS=3, APPRISE_REMINDER_GRACE=90)
def test_command_runs_the_scheduler():
    """The command starts the scheduler with its settings."""
    with (
        patch("api.management.commands.scheduler.Scheduler") as scheduler,
        patch("api.management.commands.scheduler.rest") as rest,
        patch.object(sys, "argv", ["manage.py", "scheduler"]),
    ):
        scheduler.return_value.run.return_value = True
        # Started on the command line, as "manage.py scheduler"
        management.execute_from_command_line(["manage.py", "scheduler"])

    scheduler.assert_called_once_with(3, 90)
    # A second instance sharing the directory waits to take over, and with
    # nothing scheduled it rests in a smaller process
    scheduler.return_value.run.assert_called_once_with(wait=True, rest=rest, held=None)

    # Without the lock it pauses before failing, so restarts never spin
    with (
        patch("api.management.commands.scheduler.Scheduler") as scheduler,
        patch("api.management.commands.scheduler.time.sleep") as sleep,
    ):
        scheduler.return_value.run.return_value = False
        with pytest.raises(CommandError):
            management.call_command("scheduler", stdout=io.StringIO())

    sleep.assert_called_once_with(RECHECK)


@pytest.mark.parametrize("argv", [["app.py", "--serve"], ["app.py", "scheduler"]])
def test_the_scheduler_never_rests_inside_another_program(argv):
    """Run through call_command() from another program, the scheduler never replaces that program."""
    with (
        patch("api.management.commands.scheduler.Scheduler") as scheduler,
        # Even a host program started with "scheduler" as its own argument
        patch.object(sys, "argv", argv),
    ):
        scheduler.return_value.run.return_value = True
        management.call_command("scheduler", stdout=io.StringIO())

    scheduler.return_value.run.assert_called_once_with(wait=True, rest=None, held=None)


def test_a_reused_command_never_rests_inside_another_program():
    """The same command object, run from the command line and then by call_command(), only rests the first time."""
    command_module = import_module("api.management.commands.scheduler")
    command = command_module.Command()
    with (
        patch("api.management.commands.scheduler.Scheduler") as scheduler,
        patch("api.management.commands.scheduler.rest") as rest,
        patch.object(sys, "argv", ["manage.py", "scheduler"]),
    ):
        scheduler.return_value.run.return_value = True
        command.run_from_argv(["manage.py", "scheduler"])
        management.call_command(command, stdout=io.StringIO())

    assert scheduler.return_value.run.call_args_list[0].kwargs["rest"] is rest
    assert scheduler.return_value.run.call_args_list[1].kwargs["rest"] is None


def test_a_command_line_that_is_not_this_process_never_rests():
    """A program that hands Django a made-up command line is not replaced either."""
    with (
        patch("api.management.commands.scheduler.Scheduler") as scheduler,
        patch.object(sys, "argv", ["app.py", "--serve"]),
    ):
        scheduler.return_value.run.return_value = True
        management.execute_from_command_line(["manage.py", "scheduler"])

    scheduler.return_value.run.assert_called_once_with(wait=True, rest=None, held=None)


@pytest.mark.parametrize(
    ("value", "held"),
    [("5:{pid}", 5), ("5:{other}", None), ("5", None), ("junk:{pid}", None), ("junk", None)],
)
def test_command_takes_the_lock_handed_back(value, held):
    """Back from resting, the command passes the waiter's lock on, and nothing it starts sees it.

    - Only a value naming this process counts; one set anywhere else is ignored.
    """
    value = value.format(pid=os.getpid(), other=os.getpid() + 1)
    with (
        patch.dict(os.environ, {"APPRISE_SCHEDULER_LOCK_FD": value}),
        patch("api.management.commands.scheduler.Scheduler") as scheduler,
    ):
        scheduler.return_value.run.return_value = True
        management.call_command("scheduler", stdout=io.StringIO())
        assert "APPRISE_SCHEDULER_LOCK_FD" not in os.environ

    assert scheduler.return_value.run.call_args.kwargs["held"] == held


def test_reminder_attachments(store, tmpdir):
    """Stored files and web addresses are attached; a missing file is left out."""
    source = tmpdir.join("photo.jpg")
    source.write_binary(b"picture")
    digest, _size = store.store_reminder_file(str(source))
    event = {
        "id": "a",
        "attach": [
            {"file": digest, "filename": "photo.jpg"},
            {"file": "0" * 64, "filename": "gone.jpg"},
            {"url": "https://example.com/a.png"},
        ],
    }

    with patch.object(scheduler_module, "parse_attachments", return_value=["web"]) as fetch:
        attach = reminder_attachments(event)

    # Web addresses are downloaded only now, when the reminder is sent
    fetch.assert_called_once_with([{"url": "https://example.com/a.png"}], None)
    assert attach[0].name == "photo.jpg"
    assert attach[1:] == ["web"]
    # Stored files are never removed when an attachment is cleaned up
    assert attach[0].delete is False

    with override_settings(APPRISE_ATTACH_SIZE=0):
        with pytest.raises(AppriseAPIError):
            reminder_attachments(event)

        # Nothing to attach is fine either way
        assert reminder_attachments({"id": "b"}) == []


@pytest.mark.parametrize("name", ["/etc/passwd", "../../secret", "../" + "a" * 61, "A" * 64, "a" * 63])
def test_a_stored_file_name_outside_the_store_is_never_sent(store, name):
    """A hand-edited name that is no stored file's (an absolute path, "../", not a SHA-256) stops the send."""
    reminder_file = _save(store, "key", [])
    outcome = {}
    with patch("apprise.Apprise.notify") as notify:
        event = {"id": "a", "body": "Hi", "attach": [{"file": name, "filename": "x"}]}
        assert deliver(reminder_file, event, outcome=outcome) is False

    notify.assert_not_called()
    assert outcome == {"reason": "attach"}


def test_a_stored_file_that_is_a_link_is_never_sent(store, tmpdir):
    """A link placed in the store could point anywhere, so it stops the send."""
    secret = tmpdir.join("secret")
    secret.write("private")
    link = store.reminder_file_path("a" * 64)
    os.makedirs(os.path.dirname(link), exist_ok=True)
    os.symlink(str(secret), link)
    reminder_file = _save(store, "key", [])
    outcome = {}
    with patch("apprise.Apprise.notify") as notify:
        event = {"id": "a", "body": "Hi", "attach": [{"file": "a" * 64, "filename": "x"}]}
        assert deliver(reminder_file, event, outcome=outcome) is False

    notify.assert_not_called()
    assert outcome == {"reason": "attach"}


@pytest.mark.parametrize("attach", [{"file": "abc"}, ["https://example.com/a.png"], [{"file": "abc"}, 7]])
def test_damaged_attachments_stop_the_send_as_an_attachment_problem(store, attach):
    """Attachments damaged on disk stop the send with reason ``attach``, rather than failing unexpectedly."""
    reminder_file = _save(store, "key", [])
    outcome = {}
    with patch("apprise.Apprise.notify") as notify:
        assert deliver(reminder_file, {"id": "a", "body": "Hi", "attach": attach}, outcome=outcome) is False

    notify.assert_not_called()
    assert outcome == {"reason": "attach"}


def test_deliver_refuses_unusable_attachments(store):
    """A reminder whose attachments cannot be used is not sent."""
    reminder_file = _save(store, "key", [{"id": "a"}])
    event = {"id": "a", "body": "There", "attach": [{"url": "http://localhost/x.png"}]}
    with patch.object(apprise.Apprise, "notify") as notify:
        assert deliver(reminder_file, event) is False

    notify.assert_not_called()


@override_settings(APPRISE_REMINDER_IDLE_DAYS=10)
def test_claim_pauses_idle_configurations(store):
    """An unused configuration has every reminder paused and is told once."""
    now = int(time.time())
    reminder_file = _save(
        store,
        "key",
        [
            {"id": "due", "when": {"at": "2000-01-01T00:00:00"}, "next": now},
            {"id": "later", "when": {"cron": "0 0 9"}, "next": now + 3600},
            {"id": "off", "enabled": False, "when": {"cron": "0 0 9"}, "next": now},
        ],
    )
    seen = store.seen_path("key")
    store.reminder_seen(reminder_file)
    os.utime(seen, (now - 11 * 86400, now - 11 * 86400))

    scheduler = Scheduler(workers=1, grace=60)

    # With the pool full, nothing is paused until the notice can be sent too
    with patch.object(scheduler, "room", return_value=0), patch.object(scheduler.pool, "submit") as submit:
        events = scheduler.claim(reminder_file, now)

    submit.assert_not_called()
    assert scheduler.backlog is True
    assert [event.get("enabled", True) for event in store.read_reminders(reminder_file)] == [True, True, False]

    with patch.object(scheduler.pool, "submit") as submit:
        events = scheduler.claim(reminder_file, now)

    assert [event["enabled"] for event in events] == [False, False, False]
    assert {event["last"]["reason"] for event in events[:2]} == {"idle"}
    # A send claimed before the pause is not saved over it; nor is the time
    # each is done with moved, so one due this very second still counts once resumed
    assert all(len(event["revision"]) == 32 and "handled" not in event for event in events[:2])
    # A reminder that was already off keeps its last result
    assert "last" not in events[2]
    assert submit.call_args_list[-1].args[:2] == (scheduler.send_idle_notice, reminder_file)
    # The notice carries the configuration it goes out through
    assert submit.call_args_list[-1].args[2][0] == "json://localhost"
    assert len(submit.call_args_list) == 1

    # A recently used configuration keeps sending
    os.utime(seen, (now, now))
    assert Scheduler.idle(reminder_file, now) is False
    with override_settings(APPRISE_REMINDER_IDLE_DAYS=0):
        assert Scheduler.idle(reminder_file, now + 99 * 86400) is False

    with patch.object(store, "reminder_seen", return_value=None):
        assert Scheduler.idle(reminder_file, now + 99 * 86400) is False


@override_settings(APPRISE_REMINDER_IDLE_DAYS=10)
def test_idle_notice_names_the_days(store):
    """The idle notice says how long the configuration went unused."""
    with patch.object(scheduler_module, "deliver") as send:
        Scheduler.send_idle_notice("reminder-file")

    event = send.call_args.args[1]
    assert "10" in event["body"]
    assert event["type"] == "warning"


def test_claim_sends_nothing_when_the_file_cannot_be_saved(store):
    """A due reminder whose next time cannot be saved is not sent, and is tried again later."""
    now = int(time.time())
    reminder_file = _save(store, "key", [{"id": "a", "when": {"at": "2000-01-01T00:00:00"}, "next": now}])
    scheduler = Scheduler(workers=1, grace=60)
    with patch.object(store, "write_reminders", return_value=False), patch.object(scheduler.pool, "submit") as submit:
        assert scheduler.claim(reminder_file, now) is None
        assert scheduler.scan() >= now + scheduler_module.RECHECK

    submit.assert_not_called()
    assert store.read_reminders(reminder_file)[0]["next"] == now


def test_a_file_that_stays_unsaveable_is_reported_once(store, caplog):
    """A reminder file that cannot be saved is warned about once, then noted at debug level until it can be."""
    now = int(time.time())
    _save(store, "key", [{"id": "a", "when": {"at": "2000-01-01T00:00:00"}, "next": now}])
    scheduler = Scheduler(workers=1, grace=60)
    with (
        patch.object(scheduler.pool, "submit") as submit,
        caplog.at_level(logging.DEBUG, "django"),
    ):
        # Such as a folder that turned read-only
        with patch("tempfile.mkstemp", side_effect=PermissionError("read-only")):
            for _ in range(3):
                scheduler.scan()

        warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
        assert sum("Could not write" in message for message in warnings) == 1
        assert sum("Could not save" in message for message in warnings) == 1
        # Still tried on every scan, just quietly
        assert sum("Could not save" in r.getMessage() for r in caplog.records) == 3
        submit.assert_not_called()

        # Saved once it can be, and sent
        caplog.clear()
        scheduler.scan()

    assert "Saved" in caplog.text
    assert submit.call_count == 1
    assert scheduler.unsaved == set()


def test_nothing_saved_is_never_reported_as_saved_again(store, caplog):
    """A file that could not be saved, then emptied, is not reported as saved again."""
    now = int(time.time())
    reminder_file = _save(store, "key", [{"id": "a", "when": {"at": "2000-01-01T00:00:00"}, "next": now}])
    scheduler = Scheduler(workers=1, grace=60)
    scheduler.unsaved.add(reminder_file)
    # Emptied before it could be saved, so there is nothing to write
    os.unlink(reminder_file)
    with caplog.at_level(logging.DEBUG, "django"):
        assert scheduler.claim(reminder_file, now, quiet=True) == []

    assert "Saved" not in caplog.text
    scheduler.pool.shutdown(wait=True)


def test_a_reminder_lock_that_stays_unopenable_is_reported_once(store, caplog):
    """A reminder lock that cannot be opened is warned about once, and a file that is gone is forgotten."""
    now = int(time.time())
    reminder_file = _save(store, "key", [{"id": "a", "when": {"at": "2000-01-01T00:00:00"}, "next": now}])
    scheduler = Scheduler(workers=1, grace=60)
    with (
        patch.object(scheduler.pool, "submit") as submit,
        patch.object(store, "reminder_guard", side_effect=PermissionError("read-only")),
        caplog.at_level(logging.DEBUG, "django"),
    ):
        for _ in range(3):
            scheduler.scan()

    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert sum("Could not lock the reminders" in message for message in warnings) == 1
    submit.assert_not_called()
    assert scheduler.unsaved == {reminder_file}

    os.unlink(reminder_file)
    scheduler.scan()
    assert scheduler.unsaved == set()


def test_claim_leaves_reminders_due_while_the_pool_is_full(store):
    """Only as many reminders as the pool has room for are handed out."""
    now = int(time.time())
    reminder_file = _save(
        store, "key", [{"id": rid, "when": {"at": "2000-01-01T00:00:00"}, "next": now} for rid in "abc"]
    )
    scheduler = Scheduler(workers=1, grace=60)
    scheduler.queued = scheduler.capacity - 2
    with patch.object(scheduler.pool, "submit") as submit:
        events = {event["id"]: event for event in scheduler.claim(reminder_file, now)}

    assert [call.args[2]["id"] for call in submit.call_args_list] == ["a", "b"]
    assert scheduler.backlog is True
    assert scheduler.room() == 0
    # The one left over keeps its time for a later scan
    assert events["c"]["next"] == now
    assert "runs" not in events["c"]


def test_claim_leaves_the_file_alone_while_every_due_event_waits(store):
    """A file whose due reminders all wait for room is not written again."""
    now = int(time.time())
    reminder_file = _save(store, "key", [{"id": "a", "when": {"at": "2000-01-01T00:00:00"}, "next": now}])
    before = os.stat(reminder_file)
    scheduler = Scheduler(workers=1, grace=60)
    scheduler.queued = scheduler.capacity
    with (
        patch.object(store, "write_reminders", wraps=store.write_reminders) as write,
        patch.object(scheduler.pool, "submit") as submit,
    ):
        events = scheduler.claim(reminder_file, now)

    # Nothing was sent, saved or changed; it stays due for a later scan
    submit.assert_not_called()
    write.assert_not_called()
    assert scheduler.backlog is True
    assert events[0]["next"] == now
    assert os.stat(reminder_file).st_ino == before.st_ino
    assert store.read_reminders(reminder_file)[0]["next"] == now

    # Once there is room it is sent and saved as usual
    scheduler.queued = 0
    with patch.object(scheduler.pool, "submit") as submit:
        events = scheduler.claim(reminder_file, now)

    assert submit.call_count == 1
    assert events[0]["runs"] == 1
    assert store.read_reminders(reminder_file)[0]["runs"] == 1


def _scan_with_one_left_waiting(store):
    """Scan a file with 4 reminders due, a pool with room for 3, and another file not due.

    - Returns the scheduler, both reminder files and the time used.
    """
    now = int(time.time())
    due = [{"id": rid, "when": {"at": "2000-01-01T00:00:00"}, "next": now - 10} for rid in "abcd"]
    busy = _save(store, "busy", due)
    later = _save(store, "later", [{"id": "z", "when": {"at": "2999-01-01T00:00:00"}, "next": now + 3600}])
    scheduler = Scheduler(workers=1, grace=3600)
    with patch.object(scheduler.pool, "submit"):
        scheduler.scan()

    return scheduler, busy, later, now


def test_recheck_reads_only_the_files_left_waiting(store):
    """When room frees up, only the files left waiting are claimed again."""
    scheduler, busy, _later, now = _scan_with_one_left_waiting(store)
    assert scheduler.waiting == [(now - 10, busy, True)]
    assert scheduler.should_recheck() is True

    # Room frees up; the file not due is not read again
    scheduler.queued = 0
    with (
        patch.object(store, "read_reminders", wraps=store.read_reminders) as read,
        patch.object(scheduler.pool, "submit") as submit,
    ):
        assert scheduler.recheck() == now + 3600

    assert {call.args[0] for call in read.call_args_list} == {busy}
    assert [call.args[2]["id"] for call in submit.call_args_list] == ["d"]
    # Nothing waits any more, so the next wake-up reads every file
    assert scheduler.waiting == []
    assert scheduler.should_recheck() is False


def test_recheck_keeps_the_next_time_of_what_was_already_sent(store):
    """A repeating reminder sent before the pool filled up still wakes the scheduler for its next time."""
    now = int(time.time())
    repeating = _save(store, "repeating", [{"id": "r", "when": {"cron": "0 0 0", "tz": "Etc/UTC"}, "next": now - 20}])
    due = [{"id": rid, "when": {"at": "2000-01-01T00:00:00"}, "next": now - 10} for rid in "abc"]
    _save(store, "busy", due)
    scheduler = Scheduler(workers=1, grace=3600)
    with patch.object(scheduler.pool, "submit"):
        scheduler.scan()
        (event,) = store.read_reminders(repeating)
        assert event["next"] > now
        assert scheduler.waiting

        scheduler.queued = 0
        assert scheduler.recheck() == event["next"]

    assert scheduler.waiting == []


def test_recheck_keeps_the_retry_of_a_file_that_could_not_be_saved(store):
    """A file that could not be saved is still tried again soon after a recheck."""
    now = int(time.time())
    broken = _save(store, "broken", [{"id": "x", "when": {"at": "2000-01-01T00:00:00"}, "next": now - 20}])
    due = [{"id": rid, "when": {"at": "2000-01-01T00:00:00"}, "next": now - 10} for rid in "abcd"]
    _save(store, "busy", due)
    scheduler = Scheduler(workers=1, grace=3600)
    claim = scheduler.claim

    def claim_unless_broken(path, *args, **kwargs):
        return None if path == broken else claim(path, *args, **kwargs)

    with patch.object(scheduler.pool, "submit"), patch.object(scheduler, "claim", side_effect=claim_unless_broken):
        scheduler.scan()
        assert scheduler.waiting

        scheduler.queued = 0
        assert now + RECHECK <= scheduler.recheck() <= now + RECHECK + 5


def test_files_wait_unread_once_the_pool_is_full(store):
    """Due files are not read once the pool is full; they wait for a send to finish.

    - The first file fills the pool, so the second is never read.
    - The second keeps its place in ``waiting``, and its due time is the soonest.
    """
    now = int(time.time())
    scheduler = Scheduler(workers=1, grace=3600)
    full = [{"id": f"a{n}", "when": {"at": "2000-01-01T00:00:00"}, "next": now - 20} for n in range(scheduler.room())]
    first = _save(store, "first", full)
    second = _save(store, "second", [{"id": "b", "when": {"at": "2000-01-01T00:00:00"}, "next": now - 10}])

    with (
        patch.object(store, "read_reminders", wraps=store.read_reminders) as read,
        patch.object(scheduler.pool, "submit") as submit,
    ):
        soonest = scheduler.claim_due([(now - 20, first, True), (now - 10, second, True)], now, None)

    assert {call.args[0] for call in read.call_args_list} == {first}
    assert submit.call_count == len(full)
    assert scheduler.waiting == [(now - 10, second, True)]
    assert scheduler.backlog is True
    assert soonest == (now - 10, None, None)


def test_recheck_checks_nothing_while_the_pool_is_full(store):
    """A recheck with a full pool reads no file and checks no configuration."""
    now = int(time.time())
    scheduler = Scheduler(workers=1, grace=3600)
    scheduler.waiting = [(now - 100 + n, f"/missing/.file{n:03}.reminders", True) for n in range(500)]
    scheduler.scanned = time.monotonic()
    scheduler.queued = scheduler.capacity

    with (
        patch.object(store, "reminder_has_config") as has_config,
        patch.object(store, "read_reminders") as read,
    ):
        assert scheduler.recheck() == now - 100

    has_config.assert_not_called()
    read.assert_not_called()
    # Every file keeps its place, to be checked when its turn comes
    assert [entry[1] for entry in scheduler.waiting] == [f"/missing/.file{n:03}.reminders" for n in range(500)]
    assert scheduler.backlog is True


def test_partly_sent_file_waits_behind_older_reminders(store):
    """A file partly sent waits by the oldest reminder it has left.

    - Its reminders due long ago are sent; the one left fell due recently.
    - Another file's reminder fell due before that one, so it goes first.
    """
    now = int(time.time())
    scheduler = Scheduler(workers=1, grace=3600)
    room = scheduler.room()
    events = [{"id": f"a{n}", "when": {"at": "2000-01-01T00:00:00"}, "next": now - 100} for n in range(room)]
    events.append({"id": "recent", "when": {"at": "2000-01-01T00:00:00"}, "next": now - 5})
    busy = _save(store, "busy", events)
    other = _save(store, "other", [{"id": "b", "when": {"at": "2000-01-01T00:00:00"}, "next": now - 50}])

    with patch.object(scheduler.pool, "submit") as submit:
        scheduler.claim_due([(now - 100, busy, True), (now - 50, other, True)], now, None)

    assert submit.call_count == room
    assert scheduler.waiting == [(now - 50, other, True), (now - 5, busy, True)]


def test_scan_again_when_another_file_may_need_it(store):
    """A full scan replaces the recheck whenever another file may need one.

    - A reminder changed since the scan.
    - The scan is RECHECK seconds old.
    - A time in another file has come.
    - Whether a configuration is saved cannot be told.
    """
    scheduler, *_unused, now = _scan_with_one_left_waiting(store)
    assert scheduler.should_recheck() is True

    with patch.object(store, "reminders_changed", return_value=scheduler.seen + 1):
        assert scheduler.should_recheck() is False

    scanned = scheduler.scanned
    scheduler.scanned = time.monotonic() - scheduler_module.RECHECK
    assert scheduler.should_recheck() is False
    scheduler.scanned = scanned

    later = scheduler.later
    scheduler.later = (now - 1, "z", None)
    assert scheduler.should_recheck() is False
    scheduler.later = later
    assert scheduler.should_recheck() is True

    # Room frees up, so the waiting file's configuration is checked
    scheduler.queued = 0
    with (
        patch.object(store, "reminder_has_config", return_value=None),
        patch.object(scheduler, "scan", return_value=123) as scan,
    ):
        assert scheduler.recheck() == 123

    scan.assert_called_once_with()
    assert scheduler.scanned is None


def test_scheduler_saves_do_not_wake_the_scheduler(store):
    """Claiming a reminder and recording its send never mark reminders as changed."""
    now = int(time.time())
    reminder_file = _save(store, "key", [{"id": "a", "when": {"at": "2000-01-01T00:00:00"}, "next": now}])
    scheduler = Scheduler(workers=1, grace=60)
    with (
        patch.object(store, "wake_scheduler") as wake,
        patch.object(scheduler.pool, "submit") as submit,
    ):
        assert scheduler.claim(reminder_file, now)[0]["runs"] == 1
        assert Scheduler.record(reminder_file, submit.call_args.args[2], True, due=now)

    wake.assert_not_called()
    assert store.read_reminders(reminder_file)[0]["last"]["ok"] is True


def test_write_reminders_can_skip_the_wake(store):
    """write_reminders() marks a change and wakes the scheduler unless told not to."""
    reminder_file = _save(store, "key", [{"id": "a"}])
    with patch.object(store, "wake_scheduler") as wake:
        assert store.write_reminders(reminder_file, [{"id": "b"}], wake=False)
        assert store.write_reminders(reminder_file, [], wake=False)
        wake.assert_not_called()

        assert store.write_reminders(reminder_file, [{"id": "c"}])
        wake.assert_called_once_with()


def test_scheduler_gives_apprise_room_for_every_send_thread(store):
    """Apprise may send to several services at once for each send thread."""
    with patch.object(scheduler_module, "set_pool_size") as set_pool_size:
        scheduler = Scheduler(workers=8, grace=60)

    set_pool_size.assert_called_once_with(8 * scheduler_module.SERVICES_PER_WORKER)
    scheduler.pool.shutdown(wait=True)


def test_finished_send_frees_room(store):
    """A finished send makes room, and wakes the scheduler if the pool was full."""
    scheduler = Scheduler(workers=1, grace=60)
    scheduler.queued = scheduler.capacity
    done = Future()
    done.set_result(None)
    failed = Future()
    failed.set_exception(RuntimeError("boom"))
    with patch.object(scheduler_module.os, "kill") as kill:
        scheduler.finished(done)
        scheduler.finished(failed)

    kill.assert_called_once_with(os.getpid(), signal.SIGUSR1)
    assert scheduler.room() == 2


def test_send_records_an_unexpected_failure(store):
    """An unexpected error while sending is saved as a failed send."""
    reminder_file = _save(store, "key", [{"id": "a"}])
    scheduler = Scheduler(workers=1, grace=60)
    with patch.object(scheduler_module, "deliver", side_effect=RuntimeError("boom")):
        scheduler.send(reminder_file, {"id": "a"})

    assert store.read_reminders(reminder_file)[0]["last"]["ok"] is False

    # A result that cannot be saved is only logged
    with (
        patch.object(scheduler_module, "deliver", return_value=True),
        patch.object(store, "write_reminders", return_value=False),
    ):
        scheduler.send(reminder_file, {"id": "a"})

    assert store.read_reminders(reminder_file)[0]["last"]["ok"] is False


def test_sleep_checks_for_changes_now_and_then(store):
    """A long sleep wakes now and then, and stops once reminders have changed."""
    scheduler = Scheduler(workers=1, grace=60)
    with (
        patch.object(scheduler_module, "wait_until") as wait,
        patch.object(store, "reminders_changed", side_effect=[0, 1]),
    ):
        scheduler.sleep(None)

    assert wait.call_count == 2

    # A time due before the next check is slept on directly
    due = int(time.time()) + 5
    with patch.object(scheduler_module, "wait_until") as wait:
        scheduler.sleep(due)

    wait.assert_called_once_with(due)


def test_late_sends_are_logged_above_on_time_ones(store):
    """A send on time logs at debug; one over a minute late logs at info."""
    now = int(time.time())
    reminder_file = _save(
        store,
        "key",
        [
            {"id": "on-time", "when": {"at": "2000-01-01T00:00:00"}, "next": now - 5},
            {"id": "late", "when": {"at": "2000-01-01T00:00:00"}, "next": now - 600},
        ],
    )
    scheduler = Scheduler(workers=2, grace=3600)
    with patch.object(scheduler.pool, "submit"), patch.object(scheduler_module, "logger") as logger:
        scheduler.claim(reminder_file, now)

    levels = {call.args[3]: call.args[0] for call in logger.log.call_args_list}
    assert levels == {"on-time": logging.DEBUG, "late": logging.INFO}


def test_sleep_notes_waking_long_after_it_planned(store):
    """Waking well past the planned time, as after the machine slept, is logged."""
    scheduler = Scheduler(workers=1, grace=60)
    due = int(time.time()) + 5
    with patch.object(scheduler_module, "wait_until"), patch.object(scheduler_module, "logger") as logger:
        # A moment's delay says nothing
        with patch.object(scheduler_module.time, "time", return_value=due + 2):
            scheduler.sleep(due)

        logger.info.assert_not_called()
        # Two hours late: the server was asleep or paused
        with patch.object(scheduler_module.time, "time", return_value=due + 7200):
            scheduler.sleep(due)

    assert logger.info.call_args.args[2] == 7200
