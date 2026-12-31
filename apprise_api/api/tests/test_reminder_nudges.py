#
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
"""Test the nudges a reminder sends before and after its own times."""

from contextlib import contextmanager
from datetime import UTC, datetime
from json import dumps, loads
import logging
import time
from unittest.mock import patch

import apprise
from django.test.utils import override_settings
from django.utils import translation
import pytest

from .. import (
    diagnostics as diagnostics_module,
    schedule as schedule_module,
    scheduler as scheduler_module,
)
from ..diagnostics import check_diagnostics, reminder_diagnostics
from ..schedule import NUDGE_SEARCH_MAX, last_offset, next_nudge, next_run, nudges_of, plan_nudges
from ..scheduler import Scheduler, deliver, nudge_event, written_duration
from ..utils import AppriseConfigCache, AppriseStoreMode, ConfigCache
from ..views import (
    NUDGE_AFTER_MAX,
    NUDGE_GAP_MIN,
    NUDGE_YEARS_MAX,
    REMINDER_NUDGES_MAX,
    expand_kept_urls,
    undo_reminder_release,
)
from .test_reminder_api import ReminderTestCase

MINUTE, HOUR, DAY = 60, 3600, 86400

# When the played schedules begin.
BEGIN = int(datetime(2027, 3, 1, 9, tzinfo=UTC).timestamp())


def _at(due):
    """Write a UNIX timestamp the way a one-off's ``at`` is saved."""
    return datetime.fromtimestamp(due, UTC).strftime("%Y-%m-%dT%H:%M:%S")


@pytest.fixture
def store(tmpdir):
    """Point the scheduler and diagnostics at an empty configuration directory."""
    cache = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.HASH)
    with patch.object(scheduler_module, "ConfigCache", cache), patch.object(diagnostics_module, "ConfigCache", cache):
        yield cache


def _save(store, *events, config=True, now=BEGIN):
    """Plan and store reminders, returning their file."""
    if config:
        assert store.put("key", "json://localhost", apprise.ConfigFormat.TEXT.value)

    for number, event in enumerate(events):
        event.setdefault("id", f"r{number}")
        event.setdefault("next", next_run(event, datetime.fromtimestamp(now, UTC)))
        plan_nudges(event, now)

    reminder_file = store.reminder_path("key")
    assert store.write_reminders(reminder_file, list(events))
    return reminder_file


def _play(until, now=BEGIN, grace=60, limit=200):
    """Run the scheduler on a clock that jumps from one wake-up to the next.

    - Returns every send as ``(seconds after BEGIN, nudge offset or None)``.
    """
    clock = [now]
    sent = []

    def send(_file, event, **_kwargs):
        """Note a send instead of making it."""
        sent.append((clock[0] - BEGIN, event.get("nudge")))
        return True

    scheduler = Scheduler(workers=1, grace=grace)
    scheduler.pool.shutdown()
    with (
        patch.object(scheduler_module.time, "time", side_effect=lambda: clock[0]),
        patch.object(scheduler_module, "deliver", side_effect=send),
        patch.object(scheduler, "submit", side_effect=lambda task, *args: task(*args)),
    ):
        for _ in range(limit):
            due = scheduler.scan()
            if due is None or due > until:
                return sent

            clock[0] = max(due, clock[0])

    raise AssertionError("The scheduler never settled")


def test_an_ignored_nudge_is_never_sent(store):
    """The scheduler passes over it, and it does not keep a finished reminder."""
    event = {
        "body": "x",
        "when": {"cron": "0 0 9"},
        "nudges": [{"offset": -2 * DAY, "ignored": True}, {"offset": -HOUR}, {"offset": 3 * DAY, "ignored": True}],
    }
    _save(store, event)
    assert [nudge["next"] is None for nudge in event["nudges"]] == [True, False, True]
    assert last_offset(event) == 0
    assert {nudge for _, nudge in _play(BEGIN + 5 * DAY)} == {None, -HOUR}


def test_an_ignored_nudge_with_a_time_left_on_it_is_never_sent(store):
    """Another reminder due in the same file does not send it."""
    damaged = {"body": "x", "when": {"cron": "0 0 9"}, "nudges": [{"offset": -2 * DAY, "ignored": True}]}
    due = {"body": "y", "when": {"cron": "0 0 9"}, "next": BEGIN}
    plan_nudges(damaged, BEGIN)
    reminder_file = _save(store, damaged, due)
    damaged["nudges"][0]["next"] = BEGIN
    assert store.write_reminders(reminder_file, [damaged, due])
    assert _play(BEGIN) == [(0, None)]


@pytest.mark.parametrize(
    "seconds,expected",
    [
        (1, "1 second"),
        (2 * DAY, "2 days"),
        (HOUR, "1 hour"),
        (90 * MINUTE, "1 hour and 30 minutes"),
        (3 * DAY + 2 * MINUTE + 31, "3 days, 2 minutes, and 31 seconds"),
        (DAY + HOUR + MINUTE + 1, "1 day, 1 hour, 1 minute, and 1 second"),
    ],
)
def test_a_duration_reads_naturally(seconds, expected):
    """Units are plural only when needed, with "and" before the last."""
    assert written_duration(seconds) == expected


def test_a_nudge_without_a_title_says_how_far_off_the_reminder_is():
    """The title is written for it, in the language saved; the body is the reminder's."""
    event = {"id": "a", "name": "Trip", "title": "Vacation", "body": "Pack", "type": "warning", "attach": ["x"]}
    sent = nudge_event(event, {"offset": -2 * DAY, "type": "info"})
    assert (sent["title"], sent["body"], sent["type"], sent["attach"]) == (
        "[In 2 days] Vacation",
        "Pack",
        "info",
        [],
    )
    assert nudge_event(event, {"offset": HOUR})["title"] == "[1 hour ago] Vacation"

    # Without a title, its name stands in
    assert nudge_event({**event, "title": ""}, {"offset": -1})["title"] == "[In 1 second] Trip"
    assert nudge_event({"body": "x"}, {"offset": -1})["title"] == "[In 1 second] Reminder"

    # The saved language is used, and the active one is put back
    with translation.override("en"):
        assert nudge_event({**event, "language": "fr"}, {"offset": -2 * DAY})["title"] == "[Dans 2 jours] Vacation"
        assert translation.get_language() == "en"


def test_text_given_to_a_nudge_is_laid_over_the_reminder():
    """Its own title is sent as is; with only a body, the title still says how far off it is."""
    event = {"title": "Vacation", "body": "Pack"}
    titled = nudge_event(event, {"offset": -1, "title": "Soon"})
    assert (titled["title"], titled["body"]) == ("Soon", "Pack")
    worded = nudge_event(event, {"offset": -1, "body": "Almost"})
    assert (worded["title"], worded["body"]) == ("[In 1 second] Vacation", "Almost")


def test_a_nudge_goes_where_its_reminder_does_unless_told_otherwise():
    """Its own tag or URLs replace both of the reminder's."""
    event = {"urls": ["json://a"], "tag": "x"}
    for nudge, urls, tag in (
        ({}, ["json://a"], "x"),
        ({"tag": "y"}, None, "y"),
        ({"tag": ""}, None, ""),
        ({"urls": ["json://b"]}, ["json://b"], None),
        ({"urls": ["json://b"], "tag": ""}, ["json://b"], ""),
    ):
        sent = nudge_event(event, {"offset": 1, **nudge})
        assert (sent["urls"], sent["tag"]) == (urls, tag)


def test_a_one_off_sends_its_nudges_around_it(store):
    """Each goes out once at its own time, and the reminder is unchanged by them."""
    at = BEGIN + 20 * DAY
    event = {"when": {"at": _at(at)}, "nudges": [{"offset": offset} for offset in (-10 * DAY, -4 * HOUR, 10 * DAY)]}
    reminder_file = _save(store, event)
    assert _play(BEGIN + 100 * DAY) == [
        (10 * DAY, -10 * DAY),
        (20 * DAY - 4 * HOUR, -4 * HOUR),
        (20 * DAY, None),
        (30 * DAY, 10 * DAY),
    ]

    saved = store.read_reminders(reminder_file)[0]
    assert (saved["runs"], saved["next"], saved["last"]["due"]) == (1, None, at)
    assert [nudge["next"] for nudge in saved["nudges"]] == [None] * 3
    assert [nudge["last"]["due"] - at for nudge in saved["nudges"]] == [-10 * DAY, -4 * HOUR, 10 * DAY]


def test_nudges_are_added_to_the_reminders_own_drift(store):
    """A nudge is counted from when the reminder is really sent."""
    event = {"when": {"at": _at(BEGIN + 3 * DAY), "drift": -DAY}, "nudges": [{"offset": -HOUR}]}
    _save(store, event)
    assert _play(BEGIN + 9 * DAY) == [(2 * DAY - HOUR, -HOUR), (2 * DAY, None)]


def test_every_time_of_a_series_gets_its_nudges(store):
    """The run count and skipped times cover the nudges too, and the last one still follows."""
    event = {
        "when": {"cron": "0 0 9"},
        "count": 3,
        "skip": [BEGIN + 2 * DAY],
        "nudges": [{"offset": -2 * HOUR}, {"offset": 3 * HOUR}],
    }
    _save(store, event)
    assert _play(BEGIN + 30 * DAY) == [
        moment
        for day in (1, 3, 4)
        for moment in (
            (day * DAY - 2 * HOUR, -2 * HOUR),
            (day * DAY, None),
            (day * DAY + 3 * HOUR, 3 * HOUR),
        )
    ]


def test_the_end_date_covers_the_reminder_and_not_what_follows_it(store):
    """A nudge after the last time is sent even once the end date has passed."""
    event = {"when": {"cron": "0 0 9"}, "until": _at(BEGIN + DAY + 1), "nudges": [{"offset": -HOUR}, {"offset": HOUR}]}
    _save(store, event)
    assert _play(BEGIN + 9 * DAY) == [(DAY - HOUR, -HOUR), (DAY, None), (DAY + HOUR, HOUR)]


def test_a_nudge_already_gone_by_is_passed_over(store):
    """Only what is still to come is sent, starting with the next time of a series."""
    event = {"when": {"at": _at(BEGIN + 3 * DAY)}, "nudges": [{"offset": -10 * DAY}, {"offset": -DAY}]}
    _save(store, event)
    assert _play(BEGIN + 30 * DAY) == [(2 * DAY, -DAY), (3 * DAY, None)]

    event = {"when": {"cron": "0 0 9"}, "count": 2, "nudges": [{"offset": -5 * HOUR}]}
    _save(store, event, now=BEGIN - HOUR)
    assert _play(BEGIN + 30 * DAY, now=BEGIN - HOUR) == [(0, None), (DAY - 5 * HOUR, -5 * HOUR), (DAY, None)]


def test_a_nudge_never_warns_of_a_time_that_has_come(store):
    """After downtime an early nudge is skipped; one that follows is still sent."""
    at = BEGIN + DAY
    event = {"when": {"at": _at(at)}, "nudges": [{"offset": -10 * MINUTE}, {"offset": 5 * MINUTE}]}
    reminder_file = _save(store, event)
    assert _play(BEGIN + 9 * DAY, now=at + 6 * MINUTE, grace=HOUR) == [
        (DAY + 6 * MINUTE, None),
        (DAY + 6 * MINUTE, 5 * MINUTE),
    ]
    early = store.read_reminders(reminder_file)[0]["nudges"][0]
    assert (early["last"]["reason"], early["next"]) == ("late", None)


def test_a_nudge_past_the_grace_time_is_skipped(store):
    """One found too late is not sent, and says so."""
    at = BEGIN + DAY
    reminder_file = _save(store, {"when": {"at": _at(at)}, "nudges": [{"offset": 5 * MINUTE}]})
    assert _play(BEGIN + 9 * DAY, now=at + 8 * MINUTE) == []
    assert store.read_reminders(reminder_file)[0]["nudges"][0]["last"]["reason"] == "late"


def test_a_paused_reminder_sends_no_nudges(store):
    """Pausing covers the nudges as well."""
    _save(store, {"when": {"at": _at(BEGIN + DAY)}, "enabled": False, "nudges": [{"offset": -HOUR}]})
    assert _play(BEGIN + 9 * DAY) == []


@pytest.mark.parametrize("enabled,sent", [(True, [(DAY, DAY)]), (False, [])])
def test_pausing_a_sent_reminder_stops_its_last_nudge(store, enabled, sent):
    """A nudge still to follow a reminder already sent goes out only while it is not paused."""
    event = {
        "when": {"at": _at(BEGIN)},
        "runs": 1,
        "next": None,
        "occurred": BEGIN,
        "enabled": enabled,
        "nudges": [{"offset": DAY}],
    }
    _save(store, event)
    assert event["nudges"][0]["next"] == BEGIN + DAY
    assert _play(BEGIN + 9 * DAY) == sent


def test_only_what_needs_a_configuration_waits_for_one(store):
    """Without one, a nudge with URLs of its own goes out while its reminder waits, and the reverse."""
    elsewhere = {"offset": -HOUR, "urls": ["json://localhost"]}
    _save(store, {"when": {"at": _at(BEGIN + DAY)}, "nudges": [elsewhere]}, config=False)
    assert _play(BEGIN + 9 * DAY) == [(DAY - HOUR, -HOUR)]

    alone = {"when": {"at": _at(BEGIN + DAY)}, "urls": ["json://localhost"], "nudges": [{"offset": -HOUR, "tag": "x"}]}
    _save(store, alone, config=False)
    assert _play(BEGIN + 9 * DAY) == [(DAY, None)]


def test_nudges_wait_for_room_after_the_reminders(store):
    """With the pool full they stay due, and the reminder goes first."""
    reminder_file = _save(store, {"when": {"at": _at(BEGIN)}, "nudges": [{"offset": -5}]}, now=BEGIN - 9)
    scheduler = Scheduler(workers=1, grace=60)
    with patch.object(scheduler, "submit") as submit, patch.object(scheduler, "room", return_value=0):
        scheduler.claim(reminder_file, BEGIN - 4)
        assert scheduler.backlog
        assert not submit.called

    assert store.read_reminders(reminder_file)[0]["nudges"][0]["next"] == BEGIN - 5
    scheduler.pool.shutdown()


def test_damaged_nudges_never_stop_the_scheduler(store, caplog):
    """Ones that cannot be read are ignored, and one that cannot be planned again is stopped."""
    assert nudges_of({"nudges": "x"}) == nudges_of({"nudges": [1, {}, {"offset": "1"}]}) == nudges_of({}) == []

    event = {"when": {"at": _at(BEGIN + DAY)}, "nudges": [{"offset": -HOUR}]}
    reminder_file = _save(store, event)
    with (
        caplog.at_level(logging.WARNING, "django"),
        patch.object(schedule_module, "next_nudge", side_effect=ValueError),
    ):
        assert _play(BEGIN + 9 * DAY) == [(DAY - HOUR, -HOUR), (DAY, None)]

    assert "Stopped a nudge of reminder r0" in caplog.text
    assert store.read_reminders(reminder_file)[0]["nudges"][0]["next"] is None


@pytest.mark.parametrize("offset", [0, True, False, 2**31, -(2**31)])
def test_an_offset_the_api_would_refuse_is_ignored(store, offset):
    """One put in the file by hand is never sent, and the rest carry on."""
    event = {"when": {"at": _at(BEGIN + DAY)}, "nudges": [{"offset": -HOUR}]}
    reminder_file = _save(store, event)
    # Added to the file itself, as planning a reminder drops it
    events = store.read_reminders(reminder_file)
    events[0]["nudges"].append({"offset": offset, "next": BEGIN})
    assert store.write_reminders(reminder_file, events)
    assert _play(BEGIN + 2 * DAY) == [(DAY - HOUR, -HOUR), (DAY, None)]


@pytest.mark.parametrize("language", ["xx", "", 5, ["fr"], {"a": 1}])
def test_a_damaged_language_never_stops_a_nudge(store, language):
    """The title is written in the server's language instead."""
    event = {"when": {"at": _at(BEGIN + DAY)}, "nudges": [{"offset": -HOUR}], "language": language}
    _save(store, event)
    assert _play(BEGIN + 2 * DAY) == [(DAY - HOUR, -HOUR), (DAY, None)]


def test_a_nudge_that_cannot_be_planned_never_stops_its_reminder(store, caplog):
    """Only the nudge is stopped; the reminder keeps its next time."""
    event = {"when": {"cron": "0 0 9"}, "nudges": [{"offset": -HOUR}, {"offset": HOUR}]}
    reminder_file = _save(store, event)
    with store.reminder_guard():
        events = store.read_reminders(reminder_file)
        due = events[0]["next"]
        events[0]["nudges"][0]["next"] = None
        store.write_reminders(reminder_file, events)

    def plan(event, offset, now):
        """Fail for the nudge sent before."""
        if offset < 0:
            raise ValueError("damaged")

        return next_nudge(event, offset, now)

    scheduler = Scheduler(workers=1, grace=60)
    scheduler.pool.shutdown()
    with (
        caplog.at_level(logging.WARNING, "django"),
        patch.object(schedule_module, "next_nudge", side_effect=plan),
        patch.object(scheduler, "submit") as submit,
    ):
        scheduler.claim(reminder_file, due)

    assert submit.call_count == 1
    saved = store.read_reminders(reminder_file)[0]
    assert saved["next"] == due + DAY
    assert [nudge["next"] for nudge in saved["nudges"]] == [None, due + HOUR]
    assert "Stopped a nudge" in caplog.text
    assert "Stopped reminder" not in caplog.text


def test_the_search_for_a_nudge_gives_up():
    """An offset far longer than its series, only possible by a hand edit, cannot hold up the scheduler."""
    event = {"when": {"cron": "0,30 * * * * *"}, "next": BEGIN}
    with patch.object(
        schedule_module, "next_run", side_effect=lambda _event, after: int(after.timestamp()) + 30
    ) as search:
        assert next_nudge(event, -365 * DAY, BEGIN) is None

    assert search.call_count == NUDGE_SEARCH_MAX


def test_the_result_of_a_removed_nudge_is_dropped(store):
    """A nudge taken away while it was sending leaves the reminder as it is."""
    event = {"when": {"at": _at(BEGIN + DAY)}, "nudges": [{"offset": -HOUR}]}
    reminder_file = _save(store, event)
    saved = store.read_reminders(reminder_file)
    assert Scheduler.record(reminder_file, {**saved[0], "nudge": 5}, True, due=BEGIN)
    assert store.read_reminders(reminder_file) == saved


def test_a_nudge_is_delivered_with_its_own_message(store):
    """Apprise is given the nudge's text, type and no attachments."""
    event = {"id": "a", "title": "Trip", "body": "Pack", "type": "warning", "attach": [{"file": "gone"}]}
    reminder_file = _save(store, {"when": {"at": _at(BEGIN + DAY)}})
    with (
        patch.object(scheduler_module, "send_notify_webhook"),
        patch.object(apprise.Apprise, "notify", return_value=True) as notify,
    ):
        assert deliver(reminder_file, nudge_event(event, {"offset": -HOUR, "type": "info"}))

    assert notify.call_args.args == ("Pack",)
    sent = notify.call_args.kwargs
    assert (sent["title"], sent["notify_type"], sent["attach"]) == ("[In 1 hour] Trip", "info", None)


@pytest.mark.parametrize(
    "own,title_maxlen,title,body",
    [
        ({}, 250, "[In 1 hour] Trip", "Pack"),
        ({"title": "Soon"}, 250, "Soon", "Pack"),
        # A service without titles has it placed above the body by Apprise
        ({}, 0, "", "[In 1 hour] Trip\r\nPack"),
        ({"title": "Soon"}, 0, "", "Soon\r\nPack"),
    ],
)
def test_only_the_reminders_title_says_how_far_off_it_is(store, own, title_maxlen, title, body):
    """A nudge's own title is sent as written, whether or not the service has titles."""
    reminder_file = _save(store, {"when": {"at": _at(BEGIN + DAY)}})
    event = {"id": "a", "title": "Trip", "body": "Pack", "type": "info", "urls": ["json://localhost"]}
    service = type(apprise.Apprise.instantiate("json://localhost"))
    with (
        patch.object(scheduler_module, "send_notify_webhook"),
        patch.object(service, "title_maxlen", title_maxlen),
        patch.object(service, "send", return_value=True) as send,
    ):
        assert deliver(reminder_file, nudge_event(event, {"offset": -HOUR, "type": "info", **own}))

    assert (send.call_args.kwargs["title"], send.call_args.kwargs["body"]) == (title, body)


def test_a_finished_reminder_is_kept_until_its_last_nudge(store):
    """Prune leaves a sent one-off alone while a nudge is still to follow it."""
    old = int(time.time()) - 30 * DAY
    event = {"id": "a", "when": {"at": _at(old)}, "runs": 1, "next": None, "updated": old, "last": {"at": old}}
    reminder_file = store.reminder_path("key")
    for nudge, pruned in (
        ({"offset": 60 * DAY, "next": old + 60 * DAY}, 0),
        ({"offset": 29 * DAY, "next": None, "last": {"at": int(time.time()) - DAY}}, 0),
        ({"offset": DAY, "next": None, "last": {"at": old + DAY}}, 1),
    ):
        assert store.write_reminders(reminder_file, [{**event, "nudges": [nudge]}])
        assert store.prune_finished_reminders(7 * DAY) == pruned


@pytest.mark.parametrize("last", ["x", 5, ["x"], {"at": "x"}, {"at": ["x"]}])
def test_a_damaged_result_never_stops_the_cleanup(store, last):
    """A finished reminder whose result cannot be read is kept, and the others are still removed."""
    old = {"when": {"at": _at(BEGIN - DAY)}, "next": None, "updated": 1}
    broken = {**old, "nudges": [{"offset": 60}]}
    reminder_file = _save(store, dict(broken), {**old, "last": last}, dict(old))
    events = store.read_reminders(reminder_file)
    events[0]["nudges"][0]["last"] = last
    assert store.write_reminders(reminder_file, events)

    assert store.prune_finished_reminders(60) == 1
    assert [event["id"] for event in store.read_reminders(reminder_file)] == ["r0", "r1"]


@pytest.mark.parametrize("nudges,offset", [([], 0), ([{"offset": 30 * DAY}], 30 * DAY)])
def test_a_reminder_being_sent_is_never_cleaned_up(store, nudges, offset):
    """Its last send, or its last nudge's, still has a result to save, however old the one before it is."""
    event = {"when": {"at": _at(BEGIN)}, "updated": BEGIN - 90 * DAY, "nudges": nudges}
    reminder_file = _save(store, event, now=BEGIN - HOUR)
    scheduler = Scheduler(workers=1, grace=60)
    scheduler.pool.shutdown()
    with patch.object(scheduler, "submit") as submit:
        for due in sorted({BEGIN, BEGIN + offset}):
            scheduler.claim(reminder_file, due)

    now = BEGIN + offset + 5
    with (
        patch.object(scheduler_module.time, "time", return_value=now),
        patch.object(scheduler_module, "deliver", return_value=True),
    ):
        assert store.read_reminders(reminder_file)[0]["next"] is None
        assert store.prune_finished_reminders(7 * DAY) == 0
        task, *args = submit.call_args.args
        task(*args)

    saved = store.read_reminders(reminder_file)[0]
    assert (saved["nudges"][0] if nudges else saved)["last"]["due"] == BEGIN + offset

    # Once that is old too, it goes
    with patch.object(scheduler_module.time, "time", return_value=now + 8 * DAY):
        assert store.prune_finished_reminders(7 * DAY) == 1


@pytest.mark.parametrize("extra", [{}, {"count": 500}])
@pytest.mark.parametrize("offset", [-10 * MINUTE, 10 * MINUTE])
def test_nudges_recover_from_a_long_wait_for_a_configuration(store, offset, extra):
    """However long the reminder waits for its configuration, its nudges follow it again afterwards."""
    event = {
        "when": {"cron": "0 0 * * * *"},
        "nudges": [{"offset": offset, "urls": ["json://localhost"]}],
        **extra,
    }
    reminder_file = _save(store, event, config=False)
    lost = 10 * DAY
    sent = _play(BEGIN + lost, limit=400)
    assert {nudge for _due, nudge in sent} == {offset}
    if not extra:
        # Without a count, the nudge never pauses
        assert len(sent) in (239, 240)

    assert store.put("key", "json://localhost", apprise.ConfigFormat.TEXT.value)
    sent = _play(BEGIN + lost + 5 * HOUR, now=BEGIN + lost + 1)
    assert [nudge for _due, nudge in sent].count(None) >= 4
    assert [nudge for _due, nudge in sent].count(offset) >= 4
    assert store.read_reminders(reminder_file)[0]["nudges"][0]["next"] is not None


def test_diagnostics_show_each_nudge(store):
    """They say when each is due and how it went, but never its message."""
    nudge = {
        "offset": -HOUR,
        "title": "Secret",
        "tag": "family",
        "urls": ["json://localhost"],
        "last": {"at": BEGIN, "due": BEGIN, "ok": True},
    }
    event = {"when": {"at": _at(BEGIN + DAY), "tz": "Etc/UTC"}, "nudges": [nudge, {"offset": HOUR}]}
    reminder_file = _save(store, event)
    shown = reminder_diagnostics(reminder_file, event, BEGIN)
    assert "Secret" not in dumps(shown)

    report = check_diagnostics(dumps(shown))
    assert "Nudge      -3600 seconds, next 2027-03-02 08:00:00; last 2027-03-01 09:00:00 sent" in report
    assert "Nudge      3600 seconds, next 2027-03-02 10:00:00" in report

    # One that is never sent says why
    event["nudges"][1]["ignored"] = True
    plan_nudges(event, BEGIN)
    report = check_diagnostics(dumps(reminder_diagnostics(reminder_file, event, BEGIN)))
    assert "Nudge      3600 seconds, ignored as it does not fit how the reminder repeats" in report

    redacted = dumps(reminder_diagnostics(reminder_file, event, BEGIN, privacy=True))
    assert "family" not in redacted
    assert "localhost" not in redacted


class ReminderNudgeApiTests(ReminderTestCase):
    """Add, change and remove nudges through the API."""

    daily = {"body": "Stand up", "when": {"tz": "Etc/UTC", "cron": "0 0 9"}}

    def one_off(self, *nudges, days=20, **fields):
        """Return a one-off some days away with these nudges."""
        self.at = int(time.time()) + days * DAY
        return {
            "title": "Trip",
            "body": "Pack",
            "when": {"tz": "Etc/UTC", "at": _at(self.at)},
            "nudges": nudges,
            **fields,
        }

    def saved(self, payload, **kwargs):
        """Add a reminder and return it as answered."""
        response = self.add(payload, **kwargs)
        self.assertEqual(response.status_code, 200, response.content)
        return loads(response.content)["reminder"]

    def change(self, method, reminder, payload, **kwargs):
        """Change a reminder and return it as answered."""
        response = self.send(method, f"/reminder/{self.key}/{reminder['id']}/", payload, **kwargs)
        self.assertEqual(response.status_code, 200, response.content)
        return loads(response.content)["reminder"]

    def refused(self, payload, field="nudges", **kwargs):
        """Check that adding a reminder is refused, naming a field; return the message."""
        response = self.add(payload, **kwargs)
        self.assertEqual(response.status_code, 400, response.content)
        answer = loads(response.content)
        self.assertEqual(answer["field"], field)
        return answer["error"]

    def unsent(self, payload):
        """Add a reminder and return the offsets of the nudges it keeps but does not send."""
        nudges = self.saved(payload)["nudges"]
        self.assertEqual({nudge["offset"] for nudge in nudges}, {nudge["offset"] for nudge in payload["nudges"]})
        # Only one that is sent has a next time
        self.assertEqual([nudge["next"] is None for nudge in nudges], [nudge["ignored"] for nudge in nudges])
        return [nudge["offset"] for nudge in nudges if nudge["ignored"]]

    def test_only_the_offset_is_needed(self):
        """Nothing else is saved for a field left out, and the type is always info."""
        reminder = self.saved(self.one_off({"offset": 60}, {"offset": -DAY}, type="failure"))
        self.assertEqual(
            reminder["nudges"],
            [
                {"offset": -DAY, "type": "info", "ignored": False, "last": None, "next": self.at - DAY},
                {"offset": 60, "type": "info", "ignored": False, "last": None, "next": self.at + 60},
            ],
        )
        self.assertEqual(reminder["language"], "en")
        self.assertNotIn("language", reminder["nudges"][0])

    def test_a_reminder_without_nudges_works_as_before(self):
        """Nothing is needed of an older client; it sees an empty list."""
        self.assertEqual(self.saved(self.daily)["nudges"], [])
        self.assertEqual(self.saved({**self.daily, "nudges": None})["nudges"], [])

    def test_a_client_that_knows_nothing_of_nudges_carries_on(self):
        """One saved before nudges existed is read, changed and sent, and never needs the field."""
        self.assertNotIn("nudges", self.daily)
        reminder = self.saved(self.daily)
        with ConfigCache.reminder_guard():
            events = self.stored()
            for field in ("nudges", "language", "occurred"):
                events[0].pop(field, None)
            ConfigCache.write_reminders(ConfigCache.reminder_path(self.key), events)

        response = self.client.get(f"/reminder/{self.key}/{reminder['id']}/")
        self.assertEqual(response.status_code, 200)
        self.change("patch", reminder, {"title": "New"})
        self.assertEqual(self.change("put", reminder, self.daily)["next"], reminder["next"])

        # Nor does its save take away nudges added by a newer client
        self.change("patch", reminder, {"nudges": [{"offset": -HOUR}]})
        kept = self.change("put", reminder, self.daily)
        self.assertEqual([nudge["offset"] for nudge in kept["nudges"]], [-HOUR])

    def test_unusable_nudges_are_refused(self):
        """Each problem names the nudges field."""
        for nudges in (
            "x",
            {"offset": 5},
            ["x"],
            [{}],
            [{"offset": 0}],
            [{"offset": True}],
            [{"offset": "60"}],
            [{"offset": 2**31}],
            [{"offset": 60}, {"offset": 60}],
            [{"offset": 60, "title": 5}],
            [{"offset": 60, "type": "loud"}],
            [{"offset": 60, "tag": "@#$%"}],
            [{"offset": 60, "urls": ["not a url"]}],
            [{"offset": 60 * n} for n in range(1, REMINDER_NUDGES_MAX + 2)],
        ):
            with self.subTest(nudges=nudges):
                self.refused({**self.one_off(), "nudges": nudges})

        self.assertEqual(self.stored(), [])
        full = [{"offset": 60 * n} for n in range(1, REMINDER_NUDGES_MAX + 1)]
        self.assertEqual(len(self.saved(self.one_off(*full))["nudges"]), REMINDER_NUDGES_MAX)

    def test_nudges_outside_the_times_of_a_series_are_not_sent(self):
        """One as far away as the next time, or landing on another send, is saved but ignored."""
        for offsets, unsent in (
            ([-DAY], [-DAY]),
            ([2 * DAY], [2 * DAY]),
            ([-2 * DAY, -HOUR], [-2 * DAY]),
            # Both are sent at one time, so only the nearest is
            ([-HOUR, DAY - HOUR], [DAY - HOUR]),
            # As near as each other, the one before is sent
            ([-12 * HOUR, 12 * HOUR], [12 * HOUR]),
            ([60 - DAY, DAY - HOUR], []),
            ([60 - DAY], []),
        ):
            with self.subTest(offsets=offsets):
                nudges = [{"offset": offset} for offset in offsets]
                self.assertEqual(self.unsent({**self.daily, "nudges": nudges}), unsent)

        # A month is as short as February
        monthly = {**self.daily, "when": {"tz": "Etc/UTC", "cron": "0 0 9 1"}}
        self.assertEqual(self.unsent({**monthly, "nudges": [{"offset": -29 * DAY}]}), [-29 * DAY])
        self.assertEqual(self.unsent({**monthly, "nudges": [{"offset": -27 * DAY}]}), [])

    def test_nudges_never_meet_when_the_time_between_sends_varies(self):
        """Every length of time between sends is checked, not only the shortest."""
        monthly = {**self.daily, "when": {"tz": "Etc/UTC", "cron": "0 0 9 1"}}
        # 15 days after one and 16 before the next meet in a month of 31 days
        met = self.unsent({**monthly, "nudges": [{"offset": 15 * DAY}, {"offset": -16 * DAY}]})
        self.assertEqual(met, [-16 * DAY])
        self.assertEqual(self.unsent({**monthly, "nudges": [{"offset": 10 * DAY}, {"offset": -10 * DAY}]}), [])

    def test_nudges_fit_a_short_time_between_sends_later_in_the_year(self):
        """Two sends that are close together count, however long until they come."""
        # Every two days, until the 27th and the 28th
        days = ",".join(str(day) for day in [*range(1, 28, 2), 28])
        closer = {**self.daily, "when": {"tz": "Etc/UTC", "cron": f"0 0 9 {days}"}}
        now = datetime(2027, 1, 1, 15, tzinfo=UTC).timestamp()
        with patch("api.views.time.time", return_value=now):
            self.assertEqual(self.unsent({**closer, "nudges": [{"offset": -30 * HOUR}]}), [-30 * HOUR])
            self.assertEqual(self.unsent({**closer, "nudges": [{"offset": -20 * HOUR}]}), [])

    def test_nudges_allow_for_clock_changes(self):
        """A day is 23 or 25 hours long twice a year, however far off that is when it is saved."""
        zone = {**self.daily, "when": {"tz": "America/New_York", "cron": "0 0 9"}}
        # A month with no clock change in sight, then a week before one
        for month, day in ((6, 1), (3, 10)):
            now = datetime(2027, month, day, 15, tzinfo=UTC).timestamp()
            with patch("api.views.time.time", return_value=now):
                for before, unsent in ((-12, 12), (-11, 12), (-13, -13)):
                    with self.subTest(month=month, before=before):
                        nudges = [{"offset": 12 * HOUR}, {"offset": before * HOUR}]
                        self.assertEqual(self.unsent({**zone, "nudges": nudges}), [unsent * HOUR])

                self.assertEqual(self.unsent({**zone, "nudges": [{"offset": 6 * HOUR}, {"offset": -6 * HOUR}]}), [])

    @override_settings(APPRISE_REMINDER_USER_MIN_INTERVAL=0)
    def test_a_reminder_that_repeats_quickly_sends_no_nudges(self):
        """One sent every few seconds has no room for them."""
        quick = {"body": "x", "when": {"every": {"unit": "seconds", "interval": 20}}, "nudges": [{"offset": 30}]}
        self.assertEqual(self.unsent(quick), [30])

    def test_nudges_are_at_least_half_a_minute_apart(self):
        """One cannot be sent a moment before or after another, however often a reminder may repeat."""
        for limit in (0, 60, 300):
            with override_settings(APPRISE_REMINDER_USER_MIN_INTERVAL=limit):
                for offsets in ([-1], [1], [-29], [30, 59]):
                    with self.subTest(limit=limit, offsets=offsets):
                        self.assertIn("30", self.refused(self.one_off(*({"offset": offset} for offset in offsets))))

                self.saved(self.one_off({"offset": -30}, {"offset": 30}, {"offset": 60}))

    def test_a_schedule_that_cannot_be_read_is_refused(self):
        """A failure while comparing times names the schedule."""
        with (
            override_settings(APPRISE_REMINDER_USER_MIN_INTERVAL=0),
            patch("api.views.send_gaps", side_effect=ValueError),
        ):
            self.refused({**self.daily, "nudges": [{"offset": 60}]}, field="when")

    def test_a_nudge_in_the_past_is_saved_quietly(self):
        """It is kept with no next time, and nothing is said."""
        reminder = self.saved(self.one_off({"offset": -30 * DAY}, {"offset": -DAY}))
        self.assertEqual([nudge["next"] for nudge in reminder["nudges"]], [None, self.at - DAY])

    def test_only_null_or_an_empty_list_removes_nudges(self):
        """Any other empty value is a mistake, and leaves them as they are."""
        reminder = self.saved(self.one_off({"offset": 60}))
        path = f"/reminder/{self.key}/{reminder['id']}/"
        for method in ("patch", "put"):
            for value in (False, 0, "", {}):
                with self.subTest(method=method, value=value):
                    response = self.send(method, path, {**self.one_off(), "nudges": value})
                    self.assertEqual(response.status_code, 400, response.content)
                    self.assertEqual(loads(response.content)["field"], "nudges")

        self.assertEqual([nudge["offset"] for nudge in self.stored()[0]["nudges"]], [60])
        for value in (None, []):
            self.change("patch", reminder, {"nudges": [{"offset": 60}]})
            self.assertEqual(self.change("patch", reminder, {"nudges": value})["nudges"], [])

    def test_moving_a_reminder_moves_its_nudges(self):
        """They keep their offset and follow the new time."""
        reminder = self.saved(self.one_off({"offset": -30 * DAY}, {"offset": DAY}))
        later = self.at + 40 * DAY
        moved = self.change("patch", reminder, {"when": {"tz": "Etc/UTC", "at": _at(later)}})
        self.assertEqual([nudge["next"] for nudge in moved["nudges"]], [later - 30 * DAY, later + DAY])

    def test_other_changes_leave_what_a_nudge_has_done(self):
        """Its next time and last result stay; a client that leaves nudges out keeps them."""
        payload = self.one_off({"offset": -DAY, "title": "Soon"})
        reminder = self.saved(payload)
        with ConfigCache.reminder_guard():
            events = self.stored()
            events[0]["nudges"][0].update({"next": None, "last": {"at": 5, "ok": True}, "handled": 5})
            ConfigCache.write_reminders(ConfigCache.reminder_path(self.key), events)

        del payload["nudges"]
        for method, change in (("patch", {"body": "New"}), ("put", payload), ("put", self.shown()[0])):
            changed = self.change(method, reminder, change)["nudges"]
            self.assertEqual(
                changed,
                [
                    {
                        "offset": -DAY,
                        "type": "info",
                        "title": "Soon",
                        "ignored": False,
                        "next": None,
                        "last": {"at": 5, "ok": True},
                    }
                ],
            )

        # One added beside it is planned on its own
        both = self.change("patch", reminder, {"nudges": [{"offset": -DAY}, {"offset": -HOUR}]})["nudges"]
        self.assertEqual([nudge["next"] for nudge in both], [None, self.at - HOUR])

        for empty in ([], None):
            self.assertEqual(self.change("patch", reminder, {"nudges": empty})["nudges"], [])

    def test_resuming_a_reminder_plans_its_nudges_again(self):
        """Ones that went by while it was paused are not sent late."""
        reminder = self.saved({**self.daily, "enabled": False, "nudges": [{"offset": -HOUR}]})
        with ConfigCache.reminder_guard():
            events = self.stored()
            events[0]["next"] -= 9 * DAY
            events[0]["nudges"][0]["next"] -= 9 * DAY
            ConfigCache.write_reminders(ConfigCache.reminder_path(self.key), events)

        resumed = self.change("patch", reminder, {"enabled": True})
        self.assertGreater(resumed["nudges"][0]["next"], time.time())

    def test_a_nudge_can_still_follow_a_time_already_sent(self):
        """One added after a one-off was sent goes out, even when paused and resumed."""
        reminder = self.saved(self.one_off())
        sent = int(time.time()) - HOUR
        with ConfigCache.reminder_guard():
            events = self.stored()
            events[0].update({"next": None, "runs": 1, "occurred": sent})
            ConfigCache.write_reminders(ConfigCache.reminder_path(self.key), events)

        nudges = [{"offset": -60}, {"offset": 60}, {"offset": DAY}]
        for change in ({"nudges": nudges}, {"enabled": False}, {"enabled": True}):
            changed = self.change("patch", reminder, change)["nudges"]
            self.assertEqual([nudge["next"] for nudge in changed], [None, None, sent + DAY])

    def test_a_time_given_back_to_a_series_brings_its_nudges(self):
        """Removing the login that replaced a time puts its nudges back too."""
        series = self.saved({**self.daily, "nudges": [{"offset": -60}]})
        due = series["next"]
        self.saved({"body": "x", "when": {"tz": "Etc/UTC", "at": _at(due)}, "series": series["id"], "occurrence": due})
        with ConfigCache.reminder_guard():
            events = self.stored()
            events[1]["owner"] = "user"
            ConfigCache.write_reminders(ConfigCache.reminder_path(self.key), events)

        before, after = ConfigCache.release_user_reminders(self.key, keep=False)
        self.assertEqual(before[0]["nudges"][0]["next"], due + DAY - 60)
        self.assertEqual(after[0]["nudges"][0]["next"], due - 60)

    def test_a_nudge_is_sent_again_once_the_schedule_fits_it(self):
        """A new schedule keeps every nudge, and only sends the ones it has room for."""
        nudges = [{"offset": -2 * DAY, "title": "Early"}, {"offset": -HOUR, "title": "Soon"}]
        weekly = {"tz": "Etc/UTC", "cron": "0 0 9 * * Mon"}
        for sent in ({}, {"nudges": nudges}):
            with self.subTest(sent=sent):
                reminder = self.saved({**self.daily, "when": weekly, "nudges": nudges})
                self.assertEqual([nudge["ignored"] for nudge in reminder["nudges"]], [False, False])

                early, soon = self.change("patch", reminder, {"when": self.daily["when"], **sent})["nudges"]
                self.assertEqual((early["title"], early["ignored"], early["next"]), ("Early", True, None))
                self.assertEqual((soon["title"], soon["ignored"]), ("Soon", False))
                self.assertIsNotNone(soon["next"])

                # Another change to the reminder does not send it either
                early = self.change("patch", reminder, {"title": "New"})["nudges"][0]
                self.assertEqual((early["ignored"], early["next"]), (True, None))

                back = self.change("patch", reminder, {"when": weekly})
                self.assertEqual([nudge["ignored"] for nudge in back["nudges"]], [False, False])
                self.assertEqual(back["nudges"][0]["next"], reminder["nudges"][0]["next"])

    def test_a_nudge_is_sent_again_once_the_one_in_its_way_is_gone(self):
        """Removing a nudge makes room for the one it clashed with."""
        reminder = self.saved({**self.daily, "nudges": [{"offset": -HOUR}, {"offset": DAY - HOUR}]})
        self.assertEqual([nudge["ignored"] for nudge in reminder["nudges"]], [False, True])
        kept = self.change("patch", reminder, {"nudges": [{"offset": DAY - HOUR}]})["nudges"][0]
        self.assertFalse(kept["ignored"])
        self.assertIsNotNone(kept["next"])

    def test_a_nudge_nearer_the_reminder_takes_the_place_of_another(self):
        """Added to the same schedule, the nearest is sent and the other is ignored."""
        reminder = self.saved({**self.daily, "nudges": [{"offset": DAY - HOUR}]})
        self.assertIsNotNone(reminder["nudges"][0]["next"])
        nudges = self.change("patch", reminder, {"nudges": [{"offset": DAY - HOUR}, {"offset": -HOUR}]})["nudges"]
        self.assertEqual([(n["offset"], n["ignored"]) for n in nudges], [(-HOUR, False), (DAY - HOUR, True)])
        self.assertIsNone(nudges[1]["next"])

    def test_a_caller_cannot_choose_what_is_ignored(self):
        """The server works it out, whatever is sent."""
        reminder = self.saved({**self.daily, "nudges": [{"offset": -HOUR, "ignored": True}]})
        self.assertFalse(reminder["nudges"][0]["ignored"])
        reminder = self.saved({**self.daily, "nudges": [{"offset": -2 * DAY, "ignored": False}]})
        self.assertTrue(reminder["nudges"][0]["ignored"])

    def test_a_one_off_made_to_repeat_sends_the_nudges_closest_to_it(self):
        """Where two do not fit beside each other, the one nearer the reminder is sent."""
        once = self.one_off({"offset": -12 * HOUR}, {"offset": 12 * HOUR}, {"offset": -HOUR}, {"offset": 2 * DAY})
        reminder = self.saved(once)
        changed = self.change("patch", reminder, {"when": self.daily["when"]})
        self.assertEqual([n["offset"] for n in changed["nudges"] if n["ignored"]], [12 * HOUR, 2 * DAY])

        # Sent once again, they all are
        changed = self.change("patch", reminder, {"when": once["when"]})
        self.assertEqual([n["next"] for n in changed["nudges"]], [self.at + n["offset"] for n in changed["nudges"]])

    def test_a_nudge_follows_its_reminder_by_ten_years_at_most(self):
        """One later is refused, while one already saved never blocks a change."""
        self.saved(self.one_off({"offset": NUDGE_AFTER_MAX}))
        self.assertIn(f"{NUDGE_YEARS_MAX} years", self.refused(self.one_off({"offset": NUDGE_AFTER_MAX + 1})))
        # Before a reminder there is no such limit
        self.saved(self.one_off({"offset": -NUDGE_AFTER_MAX - 1}))

        with patch("api.views.NUDGE_AFTER_MAX", 2 * NUDGE_AFTER_MAX):
            reminder = self.saved(self.one_off({"offset": NUDGE_AFTER_MAX + 1}))
        for nudges in ([], [{"offset": -HOUR}]):
            changed = self.change("patch", reminder, {"nudges": [{"offset": NUDGE_AFTER_MAX + 1}, *nudges]})
            self.assertEqual(len(changed["nudges"]), 1 + len(nudges))

    def preview(self, status=(200, 202), **query):
        """Ask for the next times of a schedule and return the answer."""
        response = self.client.get(
            f"/reminder/{self.key}/preview/", {"tz": "Etc/UTC", **query}, headers={"Accept": "application/json"}
        )
        self.assertIn(response.status_code, status, response.content)
        return loads(response.content)

    def test_a_preview_lists_the_nudges_that_would_not_be_sent(self):
        """It names the same ones that saving then ignores."""
        offsets = [-12 * HOUR, 12 * HOUR, -HOUR, 2 * DAY]
        reminder = self.saved(self.one_off(*({"offset": offset} for offset in offsets)))

        # Only when there are nudges to check
        self.assertNotIn("nudges_ignored", self.preview(cron="0 0 9"))
        self.assertEqual(self.preview(at=_at(self.at + DAY), id=reminder["id"])["nudges_ignored"], [])
        listed = self.preview(cron="0 0 9", id=reminder["id"])["nudges_ignored"]
        self.assertEqual(listed, [12 * HOUR, 2 * DAY])
        # Also when nothing is left to send
        ended = self.preview(cron="0 0 9", until="2020-01-01", id=reminder["id"])
        self.assertEqual((ended["next"], ended["nudges_ignored"]), ([], listed))

        changed = self.change("patch", reminder, {"when": self.daily["when"]})
        self.assertEqual([nudge["offset"] for nudge in changed["nudges"] if nudge["ignored"]], listed)

    def test_a_preview_checks_the_nudges_it_is_given(self):
        """Those in the query count, not the ones already saved."""
        given = ",".join(str(offset) for offset in (-2 * DAY, -HOUR, DAY - HOUR))
        self.assertEqual(self.preview(cron="0 0 9", nudges=given)["nudges_ignored"], [-2 * DAY, DAY - HOUR])

        reminder = self.saved({**self.daily, "nudges": [{"offset": -2 * DAY}]})
        self.assertEqual(self.preview(cron="0 0 9", id=reminder["id"], nudges="")["nudges_ignored"], [])
        self.assertEqual(self.preview(cron="0 0 9", id=reminder["id"], nudges="-60")["nudges_ignored"], [])

        many = ",".join(str(60 * number) for number in range(1, REMINDER_NUDGES_MAX + 2))
        for wrong in ("soon", "0", "1.5", "9" * 30, many):
            with self.subTest(wrong=wrong):
                self.assertEqual(self.preview(status=(400,), cron="0 0 9", nudges=wrong)["field"], "nudges")

    def test_a_nudge_too_close_to_a_saved_one_is_refused(self):
        """No schedule leaves room for both, so nothing is saved."""
        reminder = self.saved({**self.daily, "nudges": [{"offset": -HOUR}]})
        path = f"/reminder/{self.key}/{reminder['id']}/"
        response = self.send("patch", path, {"nudges": [{"offset": -HOUR}, {"offset": -HOUR + 29}]})
        self.assertEqual((response.status_code, loads(response.content)["field"]), (400, "nudges"))

    def test_a_stand_in_keeps_the_nudges_of_its_series(self):
        """They follow the one-off to its own time, and the series gives that time's up."""
        series = self.saved({**self.daily, "nudges": [{"offset": -60, "title": "Soon"}]})
        due = series["next"]
        single = {
            "body": "x",
            "when": {"tz": "Etc/UTC", "at": _at(due + HOUR)},
            "series": series["id"],
            "occurrence": due,
        }
        nudge = self.saved(single)["nudges"][0]
        self.assertEqual((nudge["next"], nudge["title"]), (due + HOUR - 60, "Soon"))
        self.assertEqual(self.shown()[0]["nudges"][0]["next"], due + DAY - 60)

        # Unless it is sent none of its own
        self.assertEqual(self.saved({**single, "occurrence": due + DAY, "nudges": []})["nudges"], [])

        # Removing the series takes everything with it
        self.assertEqual(self.client.delete(f"/reminder/{self.key}/{series['id']}/").status_code, 204)
        self.assertEqual(self.stored(), [])

    def test_a_tag_or_urls_replace_where_a_nudge_goes(self):
        """URLs alone, URLs with the untagged services, and a tag alone are each kept as sent."""
        ConfigCache.put(self.key, "family=json://tagged\njson://plain", "text")
        url = "json://user:secret@localhost"
        reminder = self.saved(
            self.one_off(
                {"offset": 60, "urls": url},
                {"offset": 120, "urls": [url], "tag": None},
                {"offset": 180, "tags": ["family"]},
                {"offset": 240, "tag": ""},
                {"offset": 300, "tag": None},
            )
        )
        where = [(nudge.get("urls"), nudge.get("tag")) for nudge in reminder["nudges"]]
        self.assertEqual(where, [([url], None), ([url], ""), (None, "family"), (None, ""), (None, None)])
        # Reading it and saving it back changes nothing, even with secrets hidden
        path = f"/reminder/{self.key}/{reminder['id']}/"
        hidden = loads(self.client.get(path + "?privacy=yes").content)["reminder"]
        self.assertNotIn("secret", dumps(hidden))
        self.assertEqual(self.change("put", reminder, hidden)["nudges"], reminder["nudges"])
        # One may be kept by its ID
        named = "@" + reminder["nudges"][0]["url_ids"][0]
        kept = self.change("patch", reminder, {"nudges": [{"offset": 60, "urls": [named]}]})["nudges"]
        self.assertEqual(kept[0]["urls"], [url])

    def test_nothing_is_due_past_the_last_time_supported(self):
        """What is saved, shown and waited for agree on the end of the year 9999."""
        last = 253402300799
        when = {"at": "9999-12-31T22:59:59", "tz": "Etc/UTC"}
        # A nudge exactly at the end, and one a minute after it
        shown = self.saved({"body": "x", "when": when, "nudges": [{"offset": 3600}, {"offset": 3660}]})
        event = self.stored()[0]
        for holder in (shown, event):
            times = [holder["next"], *(nudge["next"] for nudge in holder["nudges"])]
            self.assertEqual(times, [last - 3600, last, None])

        waiting = list(scheduler_module._sendable([event], True))
        self.assertEqual([part["next"] for part in waiting], [last - 3600, last])

        # A nudge that follows a time already sent, and one saved past the end
        self.assertIsNone(next_nudge({**event, "occurred": last - 5, "next": None}, 60, last - 5))
        self.assertFalse(scheduler_module._pending({**event, "next": last + 1}))

        # A reminder its own drift or timezone moves past the end is never sent
        for extra in ({"drift": 3660}, {"tz": "America/Vancouver"}):
            with self.subTest(extra=extra):
                response = self.add({"body": "x", "when": {**when, **extra}, "nudges": [{"offset": -3600}]})
                self.assertEqual(response.status_code, 202, response.content)
                saved = loads(response.content)["reminder"]
                self.assertEqual((saved["next"], saved["nudges"][0]["next"]), (None, None))

    def test_the_latest_passed_time_is_found_however_many_there_were(self):
        """A nudge follows the last of a year of times, not one from further back."""
        begin = BEGIN - BEGIN % 60
        event = {
            "when": {"tz": "Etc/UTC", "at": _at(begin - 365 * DAY), "every": {"unit": "minutes"}},
            "until": _at(begin - DAY),
            "next": None,
            "nudges": [{"offset": 400 * DAY}],
        }
        schedule_module.note_passed_time(event, begin)
        self.assertIn(begin - DAY - event["occurred"], (0, 60))

        # Out of reach of its nudges, or never due at all
        for change in ({"nudges": [{"offset": HOUR}]}, {"until": _at(begin - 366 * DAY)}):
            other = {**event, **change}
            other.pop("occurred")
            schedule_module.note_passed_time(other, begin)
            self.assertNotIn("occurred", other)

    def test_nudges_still_follow_a_time_that_had_passed(self):
        """A reminder saved too late is finished, but its follow-ups still ahead are sent."""
        now = int(time.time())
        nudges = [{"offset": -HOUR}, {"offset": HOUR}, {"offset": 12 * HOUR}]
        past = now - 2 * HOUR
        for fields in (
            {"when": {"tz": "Etc/UTC", "at": _at(past)}},
            # Every day until just after that same time
            {
                "when": {"tz": "Etc/UTC", "at": _at(past - 5 * DAY), "every": {"unit": "days"}},
                "until": _at(past + 60) + "+00:00",
            },
        ):
            with self.subTest(fields=fields):
                ConfigCache.write_reminders(ConfigCache.reminder_path(self.key), [])
                response = self.add({"title": "Trip", "body": "x", **fields, "nudges": nudges})
                self.assertEqual(response.status_code, 202, response.content)
                added = loads(response.content)["reminder"]
                wanted = [None, None, past + 12 * HOUR]
                self.assertEqual((added["next"], [nudge["next"] for nudge in added["nudges"]]), (None, wanted))
                self.assertEqual(self.stored()[0]["runs"], 0)

                # The same for a nudge added later
                response = self.send(
                    "patch", f"/reminder/{self.key}/{added['id']}/", {"nudges": [{"offset": 6 * HOUR}]}
                )
                self.assertEqual(response.status_code, 202, response.content)
                self.assertEqual(self.stored()[0]["nudges"][0]["next"], past + 6 * HOUR)

    def test_a_nudge_picks_services_the_way_a_reminder_does(self):
        """Once given a tag or URLs, it reaches what a reminder with the same ones would, and nothing else."""
        family, plain, own, other = (f"json://localhost/{name}" for name in ("family", "plain", "own", "other"))
        ConfigCache.put(self.key, f"family={family}\n{plain}", "text")

        def reached(event):
            """Return the services a send of this goes to."""
            services, sent = scheduler_module.prepare_send(ConfigCache.reminder_path(self.key), event)
            return sorted(service.url().split("?")[0].rstrip("/") for service in services.find(sent["tag"]))

        theirs = {"tag": "family", "urls": [other]}
        for target, expected in (
            ({"urls": [own]}, [own]),
            ({"urls": [own], "tag": None}, [own, plain]),
            ({"urls": [own], "tag": ""}, [own, plain]),
            ({"urls": [own], "tag": []}, [own, plain]),
            ({"urls": [own], "tag": "family"}, [own, family]),
            ({"tag": "family"}, [family]),
            ({"tag": ""}, [plain]),
            ({"tag": []}, [plain]),
        ):
            for reminder in ({"tag": "family"}, {"urls": [other]}, theirs, {}):
                with self.subTest(target=target, reminder=reminder):
                    ConfigCache.write_reminders(ConfigCache.reminder_path(self.key), [])
                    # Added with the reminder, then given to a nudge it already has
                    self.saved(self.one_off({"offset": 60, **target}, **reminder))
                    later = self.saved(self.one_off({"offset": 60}, **reminder))
                    self.change("patch", later, {"nudges": [{"offset": 60, **target}]})
                    self.saved(self.one_off(**target))
                    added, changed, alone = self.stored()
                    for event in (added, changed):
                        nudge = scheduler_module.nudge_event(event, event["nudges"][0])
                        self.assertEqual(reached(nudge), sorted(expected))
                    self.assertEqual(reached(alone), sorted(expected))

        # Without either, it goes wherever its reminder does
        for target in ({}, {"tag": None}, {"urls": []}, {"urls": None, "tag": None}):
            with self.subTest(target=target):
                ConfigCache.write_reminders(ConfigCache.reminder_path(self.key), [])
                self.saved(self.one_off({"offset": 60, **target}, **theirs))
                event = self.stored()[0]
                nudge = scheduler_module.nudge_event(event, event["nudges"][0])
                self.assertEqual(reached(nudge), sorted([family, other]))
                self.assertEqual(reached(event), sorted([family, other]))

    def test_two_nudges_whose_urls_look_the_same_keep_their_own(self):
        """A hidden URL sent back means the one that nudge already has."""
        urls = [f"json://user:{secret}@localhost" for secret in ("one", "two", "three")]
        reminder = self.saved(
            self.one_off({"offset": 60, "urls": urls[1]}, {"offset": 120, "urls": urls[2]}, urls=urls[0])
        )
        hidden = loads(self.client.get(f"/reminder/{self.key}/{reminder['id']}/?privacy=yes").content)["reminder"]
        self.assertEqual(hidden["urls"], hidden["nudges"][0]["urls"])
        again = self.change("put", reminder, hidden)
        self.assertEqual([again["urls"], *(nudge["urls"] for nudge in again["nudges"])], [[url] for url in urls])

    def test_each_url_has_a_name_that_only_means_it(self):
        """It tells apart URLs sharing an ID, in a change, a copy or another nudge."""
        urls = [f"json://localhost/a?+X-Token={token}" for token in ("one", "two")]
        reminder = self.saved(
            self.one_off({"offset": 60, "urls": urls[0]}, {"offset": 120, "urls": urls[1]}, urls=urls)
        )
        self.assertEqual(*reminder["url_ids"])
        names = [f"@{ref}" for ref in reminder["url_refs"]]
        self.assertEqual(
            [[f"@{ref}" for ref in nudge["url_refs"]] for nudge in reminder["nudges"]], [names[:1], names[1:]]
        )
        self.assertNotIn("url_key", reminder)

        copy = self.saved(self.one_off({"offset": 300, "urls": names[1]}, urls=[names[0], "json://localhost/b"]))
        self.assertEqual(copy["urls"], [urls[0], "json://localhost/b"])
        self.assertEqual(copy["nudges"][0]["urls"], [urls[1]])
        # A copy has names of its own
        self.assertNotEqual(copy["url_refs"][0], reminder["url_refs"][0])

        moved = self.change("put", reminder, self.one_off({"offset": 120, "urls": [names[0]]}, urls=[names[1]]))
        self.assertEqual(moved["urls"], [urls[1]])
        self.assertEqual(moved["nudges"][0]["urls"], [urls[0]])
        # A URL keeps its name through changes
        self.assertEqual(moved["url_refs"], reminder["url_refs"][1:])

        # Like a new reminder, a change can name a URL another reminder holds
        self.assertEqual(self.change("put", copy, self.one_off(urls=[names[1]]))["urls"], [urls[1]])

    def test_a_copy_can_be_changed_with_its_sources_names(self):
        """A copy whose first answer was lost can be finished with the names its source gave."""
        urls = ["json://localhost/a", "json://localhost/b"]
        source = self.saved(self.one_off({"offset": 60, "urls": [urls[1]]}, urls=[urls[0]]))
        names = [f"@{ref}" for ref in (source["url_refs"][0], source["nudges"][0]["url_refs"][0])]
        sent = self.one_off({"offset": 60, "urls": [names[1]]}, urls=[names[0]])
        copy = self.saved(sent)

        # The same payload sent again as a change of the copy
        again = self.change("put", copy, sent)
        self.assertEqual(again["urls"], [urls[0]])
        self.assertEqual(again["nudges"][0]["urls"], [urls[1]])
        patched = self.change("patch", copy, {"urls": [f"@{source['url_ids'][0]}"]})
        self.assertEqual(patched["urls"], [urls[0]])

        # Once the source drops it, its name means nothing anywhere
        self.change("patch", source, {"urls": ["json://localhost/c"]})
        self.change("patch", copy, {"urls": ["json://localhost/d"]})
        response = self.send("patch", f"/reminder/{self.key}/{copy['id']}/", {"urls": [names[0]]})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(loads(response.content)["field"], "urls")

    def test_an_id_shared_with_another_reminder_means_its_own_url(self):
        """Two reminders hold URLs sharing an ID: a change naming it keeps the changed one's."""
        urls = [f"json://localhost/a?+X-Token={token}" for token in ("one", "two")]
        mine = self.saved(self.one_off(urls=[urls[0]]))
        self.saved(self.one_off(urls=[urls[1]]))
        changed = self.change("patch", mine, {"urls": [f"@{mine['url_ids'][0]}"]})
        self.assertEqual(changed["urls"], [urls[0]])

    def test_naming_another_reminders_url_is_not_a_new_url(self):
        """With new URLs turned off, a change may still name one this configuration holds, as a new reminder may."""
        source = self.saved(self.one_off(urls=["json://localhost/a"]))
        copy = self.saved(self.one_off(urls=["json://localhost/b"]))
        name = f"@{source['url_refs'][0]}"
        with override_settings(APPRISE_STATELESS_MODE="disabled"):
            self.assertEqual(self.change("patch", copy, {"urls": [name]})["urls"], ["json://localhost/a"])
            response = self.send("patch", f"/reminder/{self.key}/{copy['id']}/", {"urls": ["json://localhost/z"]})
            self.assertEqual(response.status_code, 400)

    def test_a_name_sent_many_times_is_only_filled_in_once(self):
        """Repeating a name that stands for many URLs never makes the work grow with each repeat."""
        urls = [f"json://localhost/a?+X-Token={count}" for count in range(50)]
        known = [(url, "abc", "json://localhost/a?+X-Token=****") for url in urls]
        self.assertEqual(expand_kept_urls(["@abc"] * 1000, known), (urls, urls))

    def test_a_url_sent_by_name_and_in_full_is_saved_once(self):
        """Naming a URL and writing it out as well never sends to it twice."""
        reminder = self.saved(self.one_off(urls=["json://localhost/a", "json://localhost/b"]))
        name = f"@{reminder['url_ids'][0]}"
        for sent in ([name, "json://localhost/a"], ["json://localhost/a", name]):
            with self.subTest(sent=sent):
                self.assertEqual(self.change("patch", reminder, {"urls": sent})["urls"], ["json://localhost/a"])

    def test_damaged_url_names_never_stop_other_reminders(self):
        """Names that are not text are worked out again, so every reminder can still be added and changed."""
        for bad in ({"ids": [5]}, {"ids": [None]}, {"hidden": [["x"]]}, {"hidden": [{}]}):
            with self.subTest(bad=bad):
                damaged = self.saved(self.one_off(urls=["json://localhost/a"]))
                other = self.saved(self.one_off(urls=["json://localhost/b"]))
                with ConfigCache.reminder_guard():
                    stored = self.stored()
                    event = next(event for event in stored if event["id"] == damaged["id"])
                    event["url_views"].update(bad)
                    ConfigCache.write_reminders(ConfigCache.reminder_path(self.key), stored)

                changed = self.change("patch", other, {"urls": [f"@{other['url_ids'][0]}"]})
                self.assertEqual(changed["urls"], ["json://localhost/b"])
                self.saved(self.one_off(urls=["json://localhost/c"]))
                # Its own names are right again
                read = loads(self.client.get(f"/reminder/{self.key}/{damaged['id']}/").content)["reminder"]
                self.assertEqual(read["url_ids"], damaged["url_ids"])

    def test_a_name_never_means_another_url_later(self):
        """Once its URL is removed or replaced, it is refused, even if another shares its ID."""
        urls = [f"json://localhost/a?+X-Token={token}" for token in ("one", "two")]
        reminder = self.saved(self.one_off({"offset": 60, "urls": [urls[0]]}, urls=urls))
        name = f"@{reminder['url_refs'][0]}"
        self.change("patch", reminder, {"urls": [urls[1]], "nudges": [{"offset": 60, "urls": [urls[1]]}]})
        for payload, field in (
            ({"urls": [name]}, "urls"),
            ({"nudges": [{"offset": 60, "urls": [name]}]}, "nudges"),
        ):
            with self.subTest(field=field):
                response = self.send("patch", f"/reminder/{self.key}/{reminder['id']}/", payload)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(loads(response.content)["field"], field)
                self.refused(self.one_off(**payload), field=field)

        self.assertEqual(self.stored()[0]["urls"], [urls[1]])

    def test_a_reminder_saved_before_names_existed_is_given_them(self):
        """Its first read saves what they are made with, so they stay the same."""
        reminder = self.saved(self.one_off({"offset": 60, "urls": ["json://localhost/a"]}))
        with ConfigCache.reminder_guard():
            events = self.stored()
            events[0].pop("url_key")
            ConfigCache.write_reminders(ConfigCache.reminder_path(self.key), events)

        path = f"/reminder/{self.key}/{reminder['id']}/"
        first, second = (loads(self.client.get(path).content)["reminder"]["nudges"][0] for _ in range(2))
        self.assertEqual(first["url_refs"], second["url_refs"])
        named = self.change("patch", reminder, {"nudges": [{"offset": 90, "urls": [f"@{first['url_refs'][0]}"]}]})
        self.assertEqual(named["nudges"][0]["urls"], ["json://localhost/a"])

    def test_names_that_would_not_work_are_left_out(self):
        """A reminder saved before names existed lists none until what makes them is saved."""
        reminder = self.saved(self.one_off({"offset": 60, "urls": ["json://localhost/a"]}, urls=["json://localhost/b"]))
        with ConfigCache.reminder_guard():
            events = self.stored()
            events[0].pop("url_key")
            ConfigCache.write_reminders(ConfigCache.reminder_path(self.key), events)

        def refs(shown):
            """Return the names listed for a reminder, then for its nudge."""
            return [holder.get("url_refs") for holder in (shown, shown["nudges"][0])]

        def overview():
            """Return the reminder as the list of every Config ID's has it."""
            with (
                override_settings(APPRISE_ADMIN=True, APPRISE_STATEFUL_MODE="simple"),
                patch("api.views.ConfigCache.keys", return_value=[self.key]),
            ):
                return loads(self.client.get("/reminders/", headers={"Accept": "application/json"}).content)[
                    "reminders"
                ][0]

        path = f"/reminder/{self.key}/{reminder['id']}/"
        self.assertEqual(refs(overview()), [None, None])
        with patch("api.views.ConfigCache.write_reminders", return_value=False):
            self.assertEqual(refs(loads(self.client.get(path).content)["reminder"]), [None, None])

        # Read once it can be saved, both list the same working names
        shown = loads(self.client.get(path).content)["reminder"]
        self.assertEqual(refs(overview()), refs(shown))
        self.assertNotIn(None, refs(shown))
        self.assertEqual(self.saved(self.one_off(urls=[f"@{refs(shown)[1][0]}"]))["urls"], ["json://localhost/a"])

    def test_a_change_needs_a_configuration_once_it_uses_one(self):
        """Without one saved, a reminder sent to its own URLs cannot start using it, nor can a nudge."""
        self.key = f"{self.key}-none"
        alone = self.one_off(urls=["json://localhost"])
        reminder = self.saved(alone)
        path = f"/reminder/{self.key}/{reminder['id']}/"
        for change in (
            {"nudges": [{"offset": 60, "tag": "family"}]},
            {"nudges": [{"offset": 60, "tag": ""}]},
            {"tag": "family"},
            {"urls": None},
        ):
            for method, payload in (("patch", change), ("put", {**alone, **change})):
                with self.subTest(method=method, change=change):
                    self.assertEqual(self.send(method, path, payload).status_code, 404)

        self.assertEqual((self.stored()[0]["tag"], self.stored()[0]["nudges"]), (None, []))
        # One that never uses it can still be changed
        self.change("patch", reminder, {"nudges": [{"offset": 60, "urls": ["json://localhost"]}]})

        # So can one that used it before it was removed
        with ConfigCache.reminder_guard():
            events = self.stored()
            events[0]["tag"] = "family"
            ConfigCache.write_reminders(ConfigCache.reminder_path(self.key), events)

        self.change("patch", reminder, {"enabled": False})

    def test_a_configuration_removed_while_a_change_is_saved_refuses_it(self):
        """It is looked for again just before saving."""
        ConfigCache.put(self.key, "family=json://localhost", "text")
        reminder = self.saved(self.one_off(urls=["json://localhost"]))
        real_guard = ConfigCache.reminder_guard

        @contextmanager
        def guard(*args, **kwargs):
            """Lose the configuration just as the lock is taken."""
            with real_guard(*args, **kwargs) as value, patch("api.views.ConfigCache.get", return_value=(None, "")):
                yield value

        with patch("api.views.ConfigCache.reminder_guard", guard):
            path = f"/reminder/{self.key}/{reminder['id']}/"
            response = self.send("patch", path, {"nudges": [{"offset": 60, "tag": "family"}]})

        self.assertEqual(response.status_code, 404)
        self.assertEqual(self.stored()[0]["nudges"], [])

    def test_a_damaged_url_is_left_out(self):
        """It never stops reminders being listed, added or changed, for a reminder or its nudge."""
        good = "json://localhost/a"
        for bad in ([good, 5], [good, {"a": 1}], [good, "\ud83d"], 5, {"a": 1}):
            for nudge in (False, True):
                for views in (False, True):
                    with self.subTest(bad=ascii(bad), nudge=nudge, views=views):
                        ConfigCache.write_reminders(ConfigCache.reminder_path(self.key), [])
                        own = [{"offset": 60, "urls": [good]}] if nudge else []
                        reminder = self.saved(self.one_off(*own, **({} if nudge else {"urls": [good]})))
                        with ConfigCache.reminder_guard():
                            events = self.stored()
                            holder = events[0]["nudges"][0] if nudge else events[0]
                            holder["urls"] = bad
                            if not views:
                                holder.pop("url_views")
                            ConfigCache.write_reminders(ConfigCache.reminder_path(self.key), events)

                        for query in ("", "?privacy=yes"):
                            shown = loads(self.client.get(f"/reminder/{self.key}/{query}").content)["reminders"][0]
                            holder = shown["nudges"][0] if nudge else shown
                            self.assertEqual(len(holder["urls"] or []), int(isinstance(bad, list)))

                        self.saved(self.one_off())
                        self.saved(self.one_off(urls=[good]))
                        # Saving it as it is shown repairs it
                        self.change("put", reminder, shown)
                        self.change("patch", reminder, {"title": "Hi"})

    def damaged(self, **fields):
        """Add a daily reminder with nudges, then save these over what it holds."""
        ConfigCache.write_reminders(ConfigCache.reminder_path(self.key), [])
        reminder = self.saved({**self.daily, "nudges": [{"offset": -60}, {"offset": 60}]})
        with ConfigCache.reminder_guard():
            events = self.stored()
            for nudge in events[0]["nudges"]:
                nudge.update(fields.get("nudge", {}))
            events[0].update({name: value for name, value in fields.items() if name != "nudge"})
            ConfigCache.write_reminders(ConfigCache.reminder_path(self.key), events)

        return reminder

    def test_damaged_times_are_put_right_when_saving(self):
        """Any change works, and leaves the times it would have had."""
        nudges = [{"offset": -120}, {"offset": 120}]
        for damage in (
            *({"next": value} for value in ("x", {}, 1e30, -5, True)),
            *({"occurred": value} for value in ("x", {}, 1e30)),
            *({"skip": value} for value in (5, "x", ["x"], [{}], {"a": 1})),
            *({"runs": value} for value in ("x", {}, [1])),
            *({"nudge": {"next": value}} for value in ("x", {})),
        ):
            for enabled in (True, False):
                for method, change in (
                    ("patch", {"title": "Hi"}),
                    ("patch", {"nudges": nudges}),
                    ("patch", {"enabled": True}),
                    ("put", {**self.daily, "nudges": nudges}),
                ):
                    with self.subTest(damage=damage, enabled=enabled, method=method, change=change):
                        reminder = self.damaged(**damage, enabled=enabled)
                        saved = self.change(method, reminder, change)
                        due = reminder["next"]
                        self.assertEqual((saved["next"], saved["skip"]), (due, []))
                        self.assertEqual(
                            [nudge["next"] for nudge in saved["nudges"]],
                            [due + nudge["offset"] for nudge in saved["nudges"]],
                        )

    def test_a_time_left_on_an_ignored_nudge_is_cleared(self):
        """It is never shown, and the next change to the reminder removes it."""
        kept = {**self.daily, "nudges": [{"offset": -2 * DAY}]}
        reminder = self.saved(kept)
        with ConfigCache.reminder_guard():
            events = self.stored()
            events[0]["nudges"][0]["next"] = reminder["next"]
            ConfigCache.write_reminders(ConfigCache.reminder_path(self.key), events)

        for path in (f"/reminder/{self.key}/", f"/reminder/{self.key}/{reminder['id']}/"):
            answer = loads(self.client.get(path).content)
            shown = answer["reminder"] if "reminder" in answer else answer["reminders"][0]
            self.assertEqual((shown["nudges"][0]["ignored"], shown["nudges"][0]["next"]), (True, None))

        self.assertIsNone(self.change("patch", reminder, {"title": "Hi"})["nudges"][0]["next"])
        self.assertIsNone(self.stored()[0]["nudges"][0]["next"])

    def test_nudges_move_with_a_repaired_next_time(self):
        """Only one that follows a time already sent stays where it was."""
        for occurred in (False, True):
            for enabled in (True, False):
                with self.subTest(occurred=occurred, enabled=enabled):
                    reminder = self.damaged(next="x", enabled=enabled)
                    due = reminder["next"]
                    with ConfigCache.reminder_guard():
                        events = self.stored()
                        events[0]["nudges"][1]["next"] = due - DAY + 60
                        if occurred:
                            events[0]["occurred"] = due - DAY
                        ConfigCache.write_reminders(ConfigCache.reminder_path(self.key), events)

                    saved = self.change("patch", reminder, {"title": "Hi"})
                    self.assertEqual(saved["next"], due)
                    self.assertEqual(
                        [nudge["next"] for nudge in saved["nudges"]],
                        [due - 60, due - DAY + 60 if occurred else due + 60],
                    )

    def test_one_time_of_a_damaged_series_can_still_be_changed(self):
        """What can be put right is; a series without a schedule is refused."""
        for damage, status in (
            *(({"skip": value}, 200) for value in (5, "x", ["x"], [{}], {"a": 1})),
            *(({name: "x"}, 200) for name in ("next", "occurred", "runs")),
            *(({"when": value}, 400) for value in (None, 5, "x", {}, {"cron": 5}, {"at": "2099-01-01", "every": 5})),
        ):
            with self.subTest(damage=damage):
                series = self.damaged(**damage)
                due = series["next"]
                single = {
                    "body": "x",
                    "when": {"tz": "Etc/UTC", "at": _at(due + HOUR)},
                    "series": series["id"],
                    "occurrence": due,
                }
                response = self.send("post", f"/reminder/{self.key}/", single)
                self.assertEqual(response.status_code, status, response.content)
                stored = self.stored()
                self.assertEqual(len(stored), 2 if status == 200 else 1)
                if status == 200:
                    self.assertEqual((stored[0]["skip"], stored[0]["next"]), ([due], due + DAY))
                    # One damaged itself does not stop its series being changed,
                    # nor another time of it
                    for number, bad in enumerate(("x", [1], {"a": 1}), 1):
                        with ConfigCache.reminder_guard():
                            stored = self.stored()
                            stored[1]["occurrence"] = bad
                            ConfigCache.write_reminders(ConfigCache.reminder_path(self.key), stored)
                        self.change("patch", series, {"title": "Hi"})
                        later = due + number * DAY
                        self.saved({**single, "when": {"tz": "Etc/UTC", "at": _at(later + HOUR)}, "occurrence": later})

    def test_a_damaged_next_time_waits_for_a_schedule_that_can_be_read(self):
        """With its schedule damaged too, it can only be saved with a new one."""
        reminder = self.damaged(next="x", when={"cron": 5})
        response = self.send("patch", f"/reminder/{self.key}/{reminder['id']}/", {"enabled": False})
        self.assertEqual((response.status_code, loads(response.content)["field"]), (400, "when"))

        # The log says so once
        with self.assertLogs("django", "WARNING") as logs:
            saved = self.change("patch", reminder, {"when": self.daily["when"]})

        self.assertEqual(sum("was damaged on disk" in line for line in logs.output), 1)
        self.assertEqual(saved["next"], reminder["next"])
        self.assertEqual([nudge["next"] - saved["next"] for nudge in saved["nudges"]], [-60, 60])

    def test_damaged_nudges_never_stop_a_change(self):
        """Removing one time, pausing or clearing the last result only loses the nudges that are damaged."""
        for bad in ({"drift": 60}, {"offset": 0}, {"offset": "x"}, {}, None, 5):
            for change in ("skip", "enabled", "last"):
                with self.subTest(bad=bad, change=change):
                    reminder = self.damaged()
                    good = reminder["nudges"][0]["offset"]
                    self.damage_nudges([bad, reminder["nudges"][0]])
                    value = {"skip": [reminder["next"]], "enabled": False, "last": self.stored()[0].get("last")}[change]
                    saved = self.change("patch", reminder, {change: value})
                    self.assertEqual([nudge["offset"] for nudge in saved["nudges"]], [good])
        # A list that is not one at all is emptied
        for bad in (5, "x", {"a": 1}):
            with self.subTest(bad=bad):
                reminder = self.damaged(nudges=bad)
                self.assertEqual(self.change("patch", reminder, {"title": "Hi"})["nudges"], [])

    def damage_nudges(self, nudges):
        """Save these nudges on the first reminder, as they are."""
        with ConfigCache.reminder_guard():
            stored = self.stored()
            stored[0]["nudges"] = nudges
            ConfigCache.write_reminders(ConfigCache.reminder_path(self.key), stored)

    def test_damaged_attachments_are_left_out(self):
        """They never stop reminders being changed, added or counted."""
        for attach in (5, 1.5, True, "x", [None], [[]], ["x"], [{}], [{"file": 5}], {"file": "x"}):
            with self.subTest(attach=attach):
                reminder = self.damaged(attach=attach)
                self.assertEqual(self.client.get(f"/reminder/{self.key}/limits/").status_code, 200)
                self.saved(self.one_off())
                self.assertEqual(self.change("patch", reminder, {"title": "Hi"})["attach"], [])

    def test_text_that_cannot_be_encoded_never_stops_a_change(self):
        """Half of an emoji in what the server keeps is no reason to refuse one."""
        for damage in ({"owner": "\ud800"}, {"last": ["\ud800"]}, {"nudge": {"last": ["\ud800"]}}):
            with self.subTest(damage=damage):
                reminder = self.damaged(**damage)
                self.assertEqual(self.change("patch", reminder, {"title": "Hi"})["title"], "Hi")

    def test_removing_a_login_copes_with_damaged_reminders(self):
        """The user's reminders go, and the rest are kept as they are."""
        for damage in (
            *({"skip": value} for value in (5, "x", ["x"], [{}], [[]])),
            *({"when": value} for value in (5, "x", {})),
            *({"series": value} for value in ([], {"a": 1}, 5)),
            {"occurred": "x"},
        ):
            with self.subTest(damage=damage):
                series = self.damaged()
                due = series["next"]
                once = {"tz": "Etc/UTC", "at": _at(due)}
                self.saved({"body": "x", "when": once, "series": series["id"], "occurrence": due})
                self.saved(self.one_off())
                with ConfigCache.reminder_guard():
                    events = self.stored()
                    events[1]["owner"] = events[2]["owner"] = "user"
                    events[2].update({"series": ["x"], "occurrence": {"a": 1}})
                    # Kept beside the time given back, when it still can be
                    skip = damage.get("skip", [])
                    events[0].update({"skip": [due], **damage})
                    if isinstance(skip, list):
                        events[0]["skip"] = [due, *skip]
                    ConfigCache.write_reminders(ConfigCache.reminder_path(self.key), events)

                _before, after = ConfigCache.release_user_reminders(self.key, keep=False)
                self.assertEqual([event["id"] for event in after], [series["id"]])
                self.assertEqual(after[0]["skip"], skip)

    def test_removing_a_login_gives_damaged_ids_new_ones(self):
        """A reminder without a usable ID is never taken for one the user added."""
        for damaged in (None, "", 5, [], ["x"], {"a": 1}):
            for keep in (True, False):
                for owner in ("user", "admin"):
                    with self.subTest(damaged=damaged, keep=keep, owner=owner):
                        ConfigCache.write_reminders(ConfigCache.reminder_path(self.key), [])
                        self.saved(self.one_off(name="Mine"))
                        self.saved(self.one_off(name="Theirs"))
                        with ConfigCache.reminder_guard():
                            events = self.stored()
                            events[0]["id"] = events[1]["id"] = damaged
                            events[1]["owner"] = owner
                            ConfigCache.write_reminders(ConfigCache.reminder_path(self.key), events)

                        before, after = ConfigCache.release_user_reminders(self.key, keep=keep)
                        left = ["Mine"] if owner == "user" and not keep else ["Mine", "Theirs"]
                        self.assertEqual([event["name"] for event in after], left)
                        self.assertEqual(self.stored(), after)
                        self.assertEqual(len({event["id"] for event in before}), 2)

                        # A removal that fails later brings every one of them back
                        self.assertEqual(
                            sorted(event["name"] for event in undo_reminder_release(before, after, self.stored())),
                            ["Mine", "Theirs"],
                        )

    def test_a_damaged_url_key_is_replaced(self):
        """One that cannot make names never stops reminders being listed or changed."""
        reminder = self.saved(self.one_off({"offset": 60, "urls": ["json://localhost/a"]}, urls=["json://localhost/b"]))

        def listed():
            """Return the reminder as the configuration's list has it."""
            return loads(self.client.get(f"/reminder/{self.key}/").content)["reminders"][0]

        def damage(url_key):
            """Save this in place of the reminder's key."""
            with ConfigCache.reminder_guard():
                events = self.stored()
                events[0]["url_key"] = url_key
                ConfigCache.write_reminders(ConfigCache.reminder_path(self.key), events)

        for url_key in (5, True, ["a"], {"a": 1}, "", "short", "\ud83d", "z" * 32):
            with self.subTest(url_key=ascii(url_key)):
                # Changed before anything reads it, then read before it is changed
                damage(url_key)
                self.change("patch", reminder, {"title": "Hi"})
                self.assertRegex(self.stored()[0]["url_key"], r"^[0-9a-f]{32}$")

                damage(url_key)
                with patch("api.views.ConfigCache.write_reminders", return_value=False):
                    self.assertNotIn("url_refs", listed())

                name = f"@{listed()['url_refs'][0]}"
                self.assertRegex(self.stored()[0]["url_key"], r"^[0-9a-f]{32}$")
                self.assertEqual(self.change("patch", reminder, {"urls": [name]})["urls"], ["json://localhost/b"])

    def test_text_that_cannot_be_saved_is_refused(self):
        """Half of an emoji is refused by naming its field, when adding or changing a reminder."""
        reminder = self.saved(self.one_off())
        path = f"/reminder/{self.key}/{reminder['id']}/"
        half = "Hi \ud83d"
        for payload, field in (
            ({"title": half}, "title"),
            ({"body": half}, "body"),
            ({"name": half}, "name"),
            ({"template": {"who": half}}, "template"),
            ({"urls": ["json://localhost/\ud83d"]}, "urls"),
            ({"attach": [{"url": "https://example.com/a.png", "filename": half}]}, "attach"),
            ({"attach": ["https://example.com/a.png?name=\ud83d"]}, "attach"),
            ({"attach": [{"base64": "aGk=", "filename": half}]}, "attach"),
            ({"nudges": [{"offset": 60, "title": half}]}, "nudges"),
            ({"nudges": [{"offset": 60, "body": half}]}, "nudges"),
            ({"nudges": [{"offset": 60, "urls": ["json://localhost/\ud83d"]}]}, "nudges"),
        ):
            with self.subTest(payload=ascii(payload)):
                self.refused(self.one_off(**payload), field=field)
                for method in ("put", "patch"):
                    response = self.send(method, path, self.one_off(**payload) if method == "put" else payload)
                    self.assertEqual(response.status_code, 400)
                    self.assertEqual(loads(response.content)["field"], field)

        self.refused(self.one_off(series=half), field="series")
        # A whole emoji is fine
        self.assertEqual(self.saved(self.one_off(name="Hi \U0001f600"))["name"], "Hi \U0001f600")

    def test_a_damaged_reminder_does_not_stop_others_being_added(self):
        """One saved without its ID is left alone."""
        good = self.saved(self.one_off(urls=["json://localhost/a"]))
        self.saved(self.one_off({"offset": 60, "urls": ["json://localhost/b"]}))
        with ConfigCache.reminder_guard():
            events = self.stored()
            events[1].pop("id")
            ConfigCache.write_reminders(ConfigCache.reminder_path(self.key), events)

        name = f"@{good['url_refs'][0]}"
        self.saved(self.one_off())
        self.saved(self.one_off({"offset": 60}))
        self.assertEqual(self.saved(self.one_off(urls=[name]))["urls"], ["json://localhost/a"])

    @override_settings(APPRISE_REMINDER_USER_MIN_INTERVAL=300)
    def test_a_new_schedule_is_searched_once_before_the_lock(self):
        """Every check of a changed time shares one search, and none is left for when others wait."""
        reminder = self.saved({**self.daily, "nudges": [{"offset": -HOUR}]})
        # Whether the lock was held at each search
        held = []
        real_guard = ConfigCache.reminder_guard
        locked = []

        @contextmanager
        def guard(*args, **kwargs):
            """Note while the lock is held."""
            with real_guard(*args, **kwargs) as value:
                locked.append(True)
                try:
                    yield value

                finally:
                    locked.pop()

        def search(*args):
            """Note a time looked for."""
            held.append(bool(locked))
            return next_run(*args)

        # A time no other test uses, so its gaps are not remembered yet
        retimed = {**self.daily, "when": {"tz": "Etc/UTC", "cron": "7 7 7"}, "nudges": [{"offset": -HOUR}]}
        with (
            patch("api.views.ConfigCache.reminder_guard", guard),
            patch("api.schedule.next_run", search),
        ):
            self.change("put", reminder, retimed)

        self.assertGreater(held.count(False), 300)
        self.assertLess(held.count(False), 400)
        self.assertLess(held.count(True), 5)

    def test_a_rule_sent_centuries_apart_can_be_added(self):
        """Its two times are both within the calendar, though a third far on is not."""
        rare = {
            "body": "x",
            "when": {"tz": "Etc/UTC", "at": "2027-06-01T09:00:00", "every": {"unit": "years", "interval": 800}},
            "count": 2,
        }
        self.saved(rare)
        self.saved({**rare, "nudges": [{"offset": -DAY}]})

    def test_nudges_swap_urls_when_new_ones_are_refused(self):
        """URLs that share an ID are still known as held, not new, on a change."""
        urls = [f"json://localhost/a?+X-Token={token}" for token in ("one", "two")]
        reminder = self.saved(self.one_off({"offset": 60, "urls": [urls[0]]}, {"offset": 120, "urls": [urls[1]]}))
        with override_settings(APPRISE_STATELESS_MODE="disabled"):
            swapped = self.change(
                "put", reminder, self.one_off({"offset": 60, "urls": [urls[1]]}, {"offset": 120, "urls": [urls[0]]})
            )

        self.assertEqual([nudge["urls"] for nudge in swapped["nudges"]], [[urls[1]], [urls[0]]])

    def test_url_views_of_nudges_are_brought_up_to_date(self):
        """An Apprise upgrade works out their hidden forms again."""
        self.saved(self.one_off({"offset": 60, "urls": "json://localhost"}))
        with ConfigCache.reminder_guard():
            events = self.stored()
            events[0]["nudges"][0]["url_views"]["apprise"] = "0.0"
            ConfigCache.write_reminders(ConfigCache.reminder_path(self.key), events)

        self.client.get(f"/reminder/{self.key}/")
        self.assertEqual(self.stored()[0]["nudges"][0]["url_views"]["apprise"], apprise.__version__)

    @override_settings(APPRISE_REMINDER_URLS_MAX=2)
    def test_urls_of_nudges_count_toward_the_limit(self):
        """A reminder and its nudges share one limit, with a repeated URL counted once."""
        own = self.one_off({"offset": 60, "urls": "json://a json://b"}, urls="json://a")
        self.saved(own)
        self.refused({**own, "urls": "json://c"})

    @override_settings(APPRISE_REMINDER_URLS_MAX=2)
    def test_kept_urls_of_nudges_still_count_when_others_are_added(self):
        """Neither keeping a nudge's URL nor moving one about makes room for more."""
        saved = self.saved(self.one_off({"offset": 60, "urls": "json://b"}, urls="json://a"))
        for urls, nudges in (
            (["json://a", "json://c"], {}),
            (["json://c", "json://d"], {}),
            (["json://b", "json://c"], {"nudges": [{"offset": 60, "urls": ["json://a"]}]}),
        ):
            with self.subTest(urls=urls):
                response = self.send("patch", f"/reminder/{self.key}/{saved['id']}/", {"urls": urls, **nudges})
                self.assertEqual(response.status_code, 400, response.content)

        # Swapping one for another fits, and so does moving them
        self.change("patch", saved, {"urls": ["json://b"], "nudges": [{"offset": 60, "urls": ["json://a"]}]})
        self.change("patch", saved, {"urls": ["json://c"]})

        # Those it already has are kept once the limit is lowered, but none are added
        with override_settings(APPRISE_REMINDER_URLS_MAX=1):
            self.change("patch", saved, {"title": "Still saved"})
            response = self.send("patch", f"/reminder/{self.key}/{saved['id']}/", {"urls": ["json://d"]})
            self.assertEqual(response.status_code, 400, response.content)

    def test_a_nudge_that_reaches_nothing_is_refused(self):
        """A tag no service has names the nudges, not the reminder's own tag."""
        self.refused(self.one_off({"offset": 60, "tag": "nobody"}))
        self.refused(self.one_off({"offset": 60}, tag="nobody"), field="tag")
        # Checked even when the reminder itself needs no configuration
        self.refused(self.one_off({"offset": 60, "tag": "nobody"}, urls="json://a"))

    def test_an_ignored_nudge_that_reaches_nothing_blocks_no_change(self):
        """Where it goes only matters once it is sent again."""
        path = f"/reminder/{self.key}/{{}}/"
        weekly = {"tz": "Etc/UTC", "cron": "0 0 9 * * Mon"}
        ConfigCache.put(self.key, "json://plain\nfamily=json://tagged", "text")
        reminder = self.saved({**self.daily, "nudges": [{"offset": -2 * DAY, "tag": "family"}]})
        self.assertTrue(reminder["nudges"][0]["ignored"])

        # The service it named is gone
        ConfigCache.put(self.key, "json://plain", "text")
        self.assertEqual(self.change("patch", reminder, {"title": "New"})["nudges"][0]["tag"], "family")
        response = self.send("patch", path.format(reminder["id"]), {"when": weekly})
        self.assertEqual((response.status_code, loads(response.content)["field"]), (400, "nudges"))

        ConfigCache.put(self.key, "json://plain\nfamily=json://tagged", "text")
        self.assertFalse(self.change("patch", reminder, {"when": weekly})["nudges"][0]["ignored"])

        # Nor does it need a configuration when the reminder has its own URLs
        ConfigCache.clear(self.key)
        alone = self.saved({**self.daily, "urls": "json://a", "nudges": [{"offset": -2 * DAY, "tag": "family"}]})
        self.change("patch", alone, {"title": "New"})
        self.assertEqual(self.send("patch", path.format(alone["id"]), {"when": weekly}).status_code, 404)

    def test_a_result_is_never_saved_on_a_nudge_added_since(self):
        """Not after it was removed and added again at the same offset; one only changed still gets it."""
        reminder = self.saved(self.one_off({"offset": 60}))
        for changes, kept in (
            ([[{"offset": 60, "title": "New"}]], True),
            ([[], [{"offset": 60}]], False),
            ([[{"offset": 90}], [{"offset": 60}]], False),
        ):
            with self.subTest(changes=changes):
                event = self.stored()[0]
                sending = scheduler_module.nudge_event(event, event["nudges"][0])
                for nudges in changes:
                    shown = self.change("patch", reminder, {"nudges": nudges})
                    self.assertNotIn("revision", (shown["nudges"] or [{}])[0])

                reminder_file = ConfigCache.reminder_path(self.key)
                self.assertTrue(scheduler_module.Scheduler.record(reminder_file, sending, True, due=event["next"]))
                self.assertEqual(self.stored()[0]["nudges"][0]["last"] is not None, kept)

    def test_nudges_keep_the_language_they_were_saved_in(self):
        """No later change alters it, whoever makes it, unless it names another language."""
        french, german = ({"HTTP_ACCEPT_LANGUAGE": code} for code in ("fr", "de"))
        reminder = self.saved(self.one_off({"offset": -DAY}), **french)
        self.assertEqual(reminder["language"], "fr")
        for method, changes in (
            ("patch", {"body": "x"}),
            ("patch", {"nudges": [{"offset": -HOUR}]}),
            ("patch", {"language": None}),
            ("put", self.one_off({"offset": -DAY})),
        ):
            with self.subTest(changes=changes):
                self.assertEqual(self.change(method, reminder, changes, **german)["language"], "fr")

        self.assertEqual(self.change("patch", reminder, {"language": "de"}, **french)["language"], "de")
        # As it was read, it can be sent back
        self.assertEqual(self.change("put", reminder, self.one_off(language="de"), **french)["language"], "de")

    def test_a_language_is_matched_loosely_or_taken_from_the_request(self):
        """Left out or blank, the header decides, and English is used when that names none."""
        for sent, header, wanted in (
            ({"language": "fr"}, "de", "fr"),
            ({"language": "FR"}, "de", "fr"),
            ({"language": "fr-CA"}, "de", "fr"),
            ({"language": "pt_BR"}, "de", "pt"),
            ({}, "de", "de"),
            ({"language": None}, "de", "de"),
            ({"language": " "}, "de", "de"),
            ({}, "xx, fr;q=0.5", "fr"),
            ({}, "xx", "en"),
            ({}, ";;,q=", "en"),
            ({}, None, "en"),
        ):
            with self.subTest(sent=sent, header=header):
                extra = {} if header is None else {"HTTP_ACCEPT_LANGUAGE": header}
                self.assertEqual(self.saved(self.one_off({"offset": -DAY}, **sent), **extra)["language"], wanted)

    def test_a_language_the_server_does_not_have_is_refused(self):
        """The error names the field, and nothing is changed."""
        self.saved(self.one_off({"offset": -DAY}))
        for language in ("xx", "klingon", "*", 5, ["fr"], {"a": 1}, False):
            with self.subTest(language=language):
                self.refused(self.one_off({"offset": -DAY}, language=language), field="language")
                self.assertEqual(self.stored()[0]["language"], "en")

    def test_a_nudge_has_no_language_of_its_own(self):
        """Every nudge takes its reminder's; one sent on a nudge is not kept."""
        self.saved(self.one_off({"offset": -DAY, "language": "de"}, {"offset": -HOUR}, language="fr", title="Trip"))
        stored = self.stored()[0]
        self.assertEqual(stored["language"], "fr")
        for nudge, title in zip(stored["nudges"], ("[Dans 1 jour] Trip", "[Dans 1 heure] Trip"), strict=True):
            self.assertNotIn("language", nudge)
            self.assertEqual(nudge_event(stored, nudge)["title"], title)

    def test_a_form_can_name_the_language(self):
        """It is a plain field there, and a blank one counts as left out."""
        for sent, wanted in (("fr", "fr"), ("", "de")):
            response = self.client.post(
                f"/reminder/{self.key}/",
                {"body": "x", "tag": "", "at": "2099-01-01T09:00:00", "language": sent},
                headers={"Accept": "application/json", "Accept-Language": "de"},
            )
            self.assertEqual(response.status_code, 200, response.content)
            self.assertEqual(loads(response.content)["reminder"]["language"], wanted)

    def test_a_damaged_language_is_shown_as_none_and_replaced(self):
        """It never gets in the way of a read or a change."""
        reminder = self.saved(self.one_off({"offset": -DAY}))
        for damaged in ("xx", 5, ["fr"], None):
            with self.subTest(damaged=damaged):
                with ConfigCache.reminder_guard():
                    events = self.stored()
                    events[0]["language"] = damaged
                    ConfigCache.write_reminders(ConfigCache.reminder_path(self.key), events)

                response = self.client.get(f"/reminder/{self.key}/{reminder['id']}/")
                self.assertIsNone(loads(response.content)["reminder"]["language"])
                changed = self.change("patch", reminder, {"body": "y"}, HTTP_ACCEPT_LANGUAGE="de")
                self.assertEqual(changed["language"], "de")

    def test_a_changed_time_of_a_series_keeps_its_language(self):
        """Taking the nudges of its series, it takes what they are written in too."""
        series = self.saved({**self.daily, "nudges": [{"offset": -HOUR}]}, HTTP_ACCEPT_LANGUAGE="fr")
        for sent, wanted in (({}, "fr"), ({"language": "it"}, "it")):
            with self.subTest(sent=sent):
                when = {"tz": "Etc/UTC", "at": _at(series["next"] + 2 * HOUR)}
                stand_in = {"body": "x", "tag": "", "when": when, "series": series["id"], "occurrence": series["next"]}
                added = self.saved({**stand_in, **sent}, HTTP_ACCEPT_LANGUAGE="de")
                self.assertEqual(added["language"], wanted)
                self.client.delete(f"/reminder/{self.key}/{added['id']}/")

    def test_the_rules_tell_an_app_how_many_it_may_add(self):
        """An app can offer nudges only where the server takes them."""
        rules = loads(self.client.get(f"/reminder/{self.key}/limits/").content)["rules"]
        self.assertEqual((rules["nudges_max"], rules["nudge_min_interval"]), (REMINDER_NUDGES_MAX, NUDGE_GAP_MIN))
        self.assertEqual(rules["nudge_after_max"], NUDGE_AFTER_MAX)
