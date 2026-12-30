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
"""Test the reminder API."""

import base64
from contextlib import contextmanager
from datetime import UTC, date, datetime
import hashlib
from json import dumps, loads
import os
from pathlib import Path
import re
import threading
import time
from unittest.mock import PropertyMock, patch
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from api import utils as runtime_utils, views as runtime_views
from api.scheduler import Scheduler
import apprise
from apprise.utils.flock import FileLock
from apprise.utils.urlfilter import AppriseURLFilter
from dateblock import DRIFT_MAX, DRIFT_MIN
from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.http import UnreadablePostError
from django.http.request import RequestDataTooBig
from django.test import RequestFactory, SimpleTestCase
from django.test.client import BOUNDARY, encode_multipart
from django.test.utils import override_settings
from django.utils.html import escapejs

from ..schedule import HOLIDAY_YEARS, log_time
from ..utils import ConfigCache
from ..views import REMINDER_DAYS, REMINDER_PREVIEW_MAX
from .helpers import notify_result


def _basic(username, password):
    """Build one Basic Auth header value."""
    return "Basic " + base64.b64encode(f"{username}:{password}".encode()).decode()


_MASTER_TOKEN = base64.b64encode(b"master:pass").decode()
_MASTER = {"authorization": _basic("master", "pass")}
_USER = {"authorization": _basic("alice", "secret")}

# A reminder that repeats every day at 9:00 in UTC.
_DAILY = {"name": "Standup", "body": "Time to meet", "when": {"tz": "Etc/UTC", "cron": "0 0 9"}}

# Christmas Day in Canada at 9:00.
_CHRISTMAS = {"country": "CA", "name": "Christmas Day"}


class ReminderTestCase(SimpleTestCase):
    """Shared helpers for the reminder tests."""

    key = "reminder-api"

    def setUp(self):
        """Save a configuration to hold reminders."""
        self.assertTrue(ConfigCache.put(self.key, "json://localhost", "text"))

    def tearDown(self):
        """Remove the configuration and everything beside it."""
        ConfigCache.clear(self.key)
        ConfigCache.clear_auth(self.key)
        ConfigCache.set_limits(self.key, {})
        with ConfigCache.reminder_guard():
            ConfigCache.write_reminders(ConfigCache.reminder_path(self.key), [])

    def send(self, method, path, payload=None, **kwargs):
        """Send JSON to a reminder route and return the response."""
        return getattr(self.client, method)(
            path,
            data=dumps(payload) if payload is not None else None,
            content_type="application/json",
            **kwargs,
        )

    def add(self, payload=None, **kwargs):
        """Add a reminder, returning the response."""
        return self.send("post", f"/reminder/{self.key}/", _DAILY if payload is None else payload, **kwargs)

    def stored(self):
        """Return the reminders saved on disk."""
        return ConfigCache.read_reminders(ConfigCache.reminder_path(self.key))

    def shown(self):
        """Return the reminders saved on disk as the API shows them, without what only the scheduler keeps."""
        hidden = {*runtime_views.REMINDER_HIDDEN_FIELDS} - {"language"}
        return [{name: value for name, value in event.items() if name not in hidden} for event in self.stored()]

    def age_url_views(self):
        """Mark every reminder's saved URL views as made by an older Apprise."""
        with ConfigCache.reminder_guard():
            events = self.stored()
            for event in events:
                if event.get("url_views"):
                    event["url_views"]["apprise"] = "0.0"
            ConfigCache.write_reminders(ConfigCache.reminder_path(self.key), events)

    def status(self):
        """Return /status as JSON."""
        return loads(self.client.get("/status", headers={"Accept": "application/json"}).content)


class ReminderCrudTests(ReminderTestCase):
    """Add, list, change and remove reminders."""

    def test_one_time_is_skipped_beside_the_others(self):
        """Skipping one time keeps those already skipped, and can be asked for twice."""
        series = loads(self.add().content)["reminder"]
        first = series["next"]
        path = f"/reminder/{self.key}/{series['id']}/"
        self.assertEqual(self.send("patch", path, {"skip": [first + 2 * 86400]}).status_code, 200)

        for route in (path, f"/reminder/@/{series['id']}/"):
            response = self.send(
                "post", f"{route}skip/", {"occurrence": first}, headers={"X-Apprise-Config-ID": self.key}
            )
            self.assertEqual(response.status_code, 200)
            saved = loads(response.content)["reminder"]
            self.assertEqual(saved["skip"], [first, first + 2 * 86400])
            self.assertEqual(saved["next"], first + 86400)

        # Only what it skips, and what follows from it, has changed
        changed = {name for name in series if saved[name] != series[name]}
        self.assertLessEqual(changed, {"skip", "next", "updated"})

    def test_only_a_time_still_due_is_skipped(self):
        """A time the reminder is not due at is refused, and nothing changes."""
        series = loads(self.add().content)["reminder"]
        first = series["next"]
        once = loads(self.add({**_DAILY, "when": {"tz": "Etc/UTC", "at": "2099-01-01T09:00:00"}}).content)["reminder"]
        before = self.stored()
        path = f"/reminder/{self.key}/{series['id']}/skip/"
        for value in (first + 1, first - 30 * 86400, 0, -1, True, str(first), None, [first], 10**20):
            with self.subTest(value=value):
                response = self.send("post", path, {"occurrence": value})
                self.assertEqual(response.status_code, 400)
                self.assertEqual(loads(response.content)["field"], "occurrence")
        # One sent once has no other times
        response = self.send("post", f"/reminder/{self.key}/{once['id']}/skip/", {"occurrence": once["next"]})
        self.assertEqual(loads(response.content)["field"], "occurrence")
        for body in ({}, [first]):
            self.assertEqual(self.send("post", path, body).status_code, 400)
        # A web form is not read
        self.assertEqual(self.client.post(path, {"occurrence": first}).status_code, 400)
        response = self.send("post", f"/reminder/{self.key}/{'0' * 32}/skip/", {"occurrence": first})
        self.assertEqual(response.status_code, 404)
        self.assertEqual(self.client.get(path).status_code, 405)
        self.assertEqual(self.stored(), before)

    def test_a_damaged_schedule_has_no_time_to_skip(self):
        """A schedule that cannot be read is refused, not an error, and is left as it is."""
        for when in (5, "x", {}, {"tz": "Nowhere/Here", "cron": "0 0 9"}, {"tz": "Etc/UTC", "cron": "x"}):
            with self.subTest(when=when):
                series = loads(self.add().content)["reminder"]
                with ConfigCache.reminder_guard():
                    events = self.stored()
                    events[-1]["when"] = when
                    ConfigCache.write_reminders(ConfigCache.reminder_path(self.key), events)

                before = self.stored()
                path = f"/reminder/{self.key}/{series['id']}/skip/"
                response = self.send("post", path, {"occurrence": series["next"]})
                self.assertEqual(response.status_code, 400)
                self.assertEqual(loads(response.content)["field"], "occurrence")
                self.assertEqual(self.stored(), before)

    def test_the_only_time_left_is_not_skipped(self):
        """A reminder with one time left is paused or removed instead."""
        series = loads(self.add().content)["reminder"]
        due = series["next"]
        ends = datetime.fromtimestamp(due, UTC).strftime("%Y-%m-%dT%H:%M:%S")
        path = f"/reminder/{self.key}/{series['id']}/"
        self.assertEqual(self.send("patch", path, {"until": ends}).status_code, 200)
        before = self.stored()
        self.assertEqual(self.send("post", f"{path}skip/", {"occurrence": due}).status_code, 400)
        self.assertEqual(self.stored(), before)

    def test_a_skip_that_cannot_be_saved_says_so(self):
        """Reminders that cannot be read or written answer with a 500."""
        series = loads(self.add().content)["reminder"]
        path = f"/reminder/{self.key}/{series['id']}/skip/"
        for name, value in (("read_reminders", None), ("write_reminders", False)):
            with self.subTest(name=name), patch.object(runtime_utils.ConfigCache, name, return_value=value):
                self.assertEqual(self.send("post", path, {"occurrence": series["next"]}).status_code, 500)
        with patch.object(runtime_views, "REMINDER_SIZE_MAX", 10):
            self.assertEqual(self.send("post", path, {"occurrence": series["next"]}).status_code, 400)
        # A login removed while it waited changes nothing
        gone = runtime_views.HttpResponse(status=401)
        with patch.object(runtime_views, "reminder_user_gone_error", return_value=gone):
            self.assertEqual(self.send("post", path, {"occurrence": series["next"]}).status_code, 401)
        self.assertEqual(self.stored()[0]["skip"], [])

    def test_a_skip_only_changes_times(self):
        """Skipping loads no URLs and keeps the message, URLs and nudges as saved."""
        url = "json://localhost/a"
        nudge = {"offset": -3600, "urls": [url]}
        series = loads(self.add({**_DAILY, "urls": [url], "nudges": [nudge]}).content)["reminder"]
        self.add({**_DAILY, "urls": ["json://localhost/b"]})
        # Every saved ID is from an older Apprise
        with ConfigCache.reminder_guard():
            events = self.stored()
            for event in events:
                event["url_views"]["apprise"] = "0"
            ConfigCache.write_reminders(ConfigCache.reminder_path(self.key), events)

        path = f"/reminder/{self.key}/{series['id']}/skip/"
        with patch.object(runtime_views, "build_url_views") as build:
            # The short answer lists no URLs
            headers = {"Accept": "text/plain"}
            response = self.client.post(
                path, dumps({"occurrence": series["next"]}), content_type="application/json", headers=headers
            )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response["Content-Type"], "text/plain")
            self.assertEqual(response["X-Apprise-Reminder-ID"], series["id"])
            build.assert_not_called()

        before, after = events[0], self.stored()[0]
        self.assertEqual(after["next"], series["next"] + 86400)
        self.assertEqual(after["nudges"][0]["next"], after["next"] - 3600)
        for reminder in (before, after):
            reminder["nudges"] = [{**entry, "next": None} for entry in reminder["nudges"]]
        changed = {name for name in before if before[name] != after[name]}
        self.assertLessEqual(changed, {"skip", "next", "updated"})

    def add_waiting(self, **changes):
        """Add a reminder every 2 hours that is due now, and return it with its time due.

        - Its first nudge is due now too, for the time after that.
        - Its last nudge is due now, for an earlier time.
        """
        due = int(time.time()) - 10
        at = datetime.fromtimestamp(due, UTC).strftime("%Y-%m-%dT%H:%M:%S")
        when = {"tz": "Etc/UTC", "at": at, "every": {"unit": "hours", "interval": 2}}
        nudges = [{"offset": -7100}, {"offset": 3600}]
        series = loads(self.add({**_DAILY, "when": when, "nudges": nudges}).content)["reminder"]
        with ConfigCache.reminder_guard():
            events = self.stored()
            events[-1].update(next=due, **changes)
            events[-1]["nudges"][0].update(offset=-7195, next=due + 5)
            events[-1]["nudges"][1]["next"] = due + 5
            ConfigCache.write_reminders(ConfigCache.reminder_path(self.key), events)

        return series, due

    def test_skipping_a_later_time_keeps_a_send_already_due(self):
        """A send waiting for the scheduler is kept, however a later time is skipped."""
        for way in ("skip", "patch", "stand-in"):
            with self.subTest(way=way):
                series, due = self.add_waiting()
                later = due + 7200
                path = f"/reminder/{self.key}/{series['id']}/"
                if way == "skip":
                    response = self.send("post", f"{path}skip/", {"occurrence": later})
                elif way == "patch":
                    response = self.send("patch", path, {"skip": [later]})
                else:
                    moved = {"tz": "Etc/UTC", "at": "2099-01-01T10:00:00"}
                    response = self.add(
                        {**_DAILY, "when": moved, "nudges": [], "series": series["id"], "occurrence": later}
                    )

                self.assertEqual(response.status_code, 200, response.content)
                saved = next(event for event in self.stored() if event["id"] == series["id"])
                self.assertEqual((saved["next"], saved["skip"]), (due, [later]))
                # The nudge of the skipped time moves on; the other is still due
                self.assertEqual([nudge["next"] for nudge in saved["nudges"]], [later + 7200 - 7195, due + 5])

    def test_a_repeated_skip_saves_what_it_repairs(self):
        """A damaged next time is put right on disk, not only in the answer."""
        series = loads(self.add({**_DAILY, "nudges": [{"offset": -3600}]}).content)["reminder"]
        first = series["next"]
        path = f"/reminder/{self.key}/{series['id']}/skip/"
        self.assertEqual(self.send("post", path, {"occurrence": first}).status_code, 200)
        good = self.stored()
        with ConfigCache.reminder_guard():
            events = self.stored()
            events[0]["next"] = "x"
            ConfigCache.write_reminders(ConfigCache.reminder_path(self.key), events)

        # An answer is only given once the repair is saved
        with patch.object(runtime_utils.ConfigCache, "write_reminders", return_value=False):
            self.assertEqual(self.send("post", path, {"occurrence": first}).status_code, 500)

        response = self.send("post", path, {"occurrence": first})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(loads(response.content)["reminder"]["next"], first + 86400)
        self.assertEqual(self.stored(), good)

        # With nothing to repair, nothing is written
        with patch.object(runtime_utils.ConfigCache, "write_reminders") as write:
            self.assertEqual(self.send("post", path, {"occurrence": first}).status_code, 200)
            write.assert_not_called()

    @override_settings(APPRISE_REMINDER_GRACE=600)
    def test_a_send_too_late_to_go_out_is_not_a_time_left(self):
        """The last time to come is only skipped while one already due can still be sent."""
        grace = settings.APPRISE_REMINDER_GRACE
        for overdue, count, status in ((10, None, 200), (grace + 60, None, 400), (grace + 60, 2, 400)):
            for method, route in (("post", "skip/"), ("patch", "")):
                with self.subTest(overdue=overdue, count=count, method=method):
                    due = int(time.time()) - overdue
                    later = due + 7200
                    at, until = (
                        datetime.fromtimestamp(moment, UTC).strftime("%Y-%m-%dT%H:%M:%S") for moment in (due, later)
                    )
                    when = {"tz": "Etc/UTC", "at": at, "every": {"unit": "hours", "interval": 2}}
                    payload = {**_DAILY, "when": when, "until": until, "count": count}
                    series = loads(self.add(payload).content)["reminder"]
                    self.assertEqual(series["next"], later)
                    with ConfigCache.reminder_guard():
                        events = self.stored()
                        events[-1]["next"] = due
                        ConfigCache.write_reminders(ConfigCache.reminder_path(self.key), events)

                    body = {"occurrence": later} if route else {"skip": [later]}
                    response = self.send(method, f"/reminder/{self.key}/{series['id']}/{route}", body)
                    self.assertEqual(response.status_code, status, response.content)
                    # The overdue time stays for the scheduler to deal with
                    saved = self.stored()[-1]
                    self.assertEqual((saved["next"], saved["skip"]), (due, [later] if status == 200 else []))

    def test_a_late_send_is_kept_while_more_times_follow(self):
        """With other times to come, one is skipped even when the send due is too late."""
        late = int(time.time()) - settings.APPRISE_REMINDER_GRACE - 60
        series = loads(self.add().content)["reminder"]
        with ConfigCache.reminder_guard():
            events = self.stored()
            events[0]["next"] = late
            ConfigCache.write_reminders(ConfigCache.reminder_path(self.key), events)

        response = self.send("post", f"/reminder/{self.key}/{series['id']}/skip/", {"occurrence": series["next"]})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(loads(response.content)["reminder"]["next"], late)

    def test_a_paused_reminder_keeps_no_send_waiting(self):
        """While paused nothing waits to be sent, so skipping a time moves it on."""
        series, due = self.add_waiting(enabled=False)
        response = self.send("post", f"/reminder/{self.key}/{series['id']}/skip/", {"occurrence": due + 7200})
        self.assertEqual(loads(response.content)["reminder"]["next"], due + 2 * 7200)

    def test_removing_a_login_keeps_a_send_already_due(self):
        """Giving a series back a time its removed one-off took keeps a send already due."""
        series, due = self.add_waiting()
        moved = {"tz": "Etc/UTC", "at": "2099-01-01T10:00:00"}
        self.add({**_DAILY, "when": moved, "nudges": [], "series": series["id"], "occurrence": due + 7200})
        path = ConfigCache.reminder_path(self.key)
        with ConfigCache.reminder_guard():
            events = self.stored()
            events[0]["owner"], events[1]["owner"] = "admin", "user"
            ConfigCache.write_reminders(path, events)

        self.assertIsNotNone(ConfigCache.release_user_reminders(self.key, keep=False))
        saved = self.stored()[0]
        self.assertEqual((saved["next"], saved["skip"]), (due, []))
        self.assertEqual(saved["nudges"][1]["next"], due + 5)

    def test_a_repeated_skip_is_answered_without_the_lock(self):
        """Old saved URL names are worked out for the answer once other saves can go ahead."""
        series = loads(self.add({**_DAILY, "urls": ["json://localhost/a"]}).content)["reminder"]
        path = f"/reminder/{self.key}/{series['id']}/skip/"
        self.assertEqual(self.send("post", path, {"occurrence": series["next"]}).status_code, 200)
        with ConfigCache.reminder_guard():
            events = self.stored()
            events[0]["url_views"]["apprise"] = "0"
            ConfigCache.write_reminders(ConfigCache.reminder_path(self.key), events)

        held = []
        lock = runtime_views.hold_reminder_lock
        build = runtime_views.build_url_views

        @contextmanager
        def watched_lock():
            """Note while the lock is held."""
            with lock():
                held.append(True)
                try:
                    yield
                finally:
                    held.pop()

        def watched_build(urls):
            """Fail if the lock is still held."""
            self.assertFalse(held)
            return build(urls)

        with (
            patch.object(runtime_views, "hold_reminder_lock", watched_lock),
            patch.object(runtime_views, "build_url_views", side_effect=watched_build) as built,
        ):
            response = self.send(
                "post", f"{path}?privacy=yes", {"occurrence": series["next"]}, headers={"Accept": "application/json"}
            )

        self.assertEqual(response.status_code, 200)
        built.assert_called()

    def test_a_time_skipped_by_a_finished_reminder_says_nothing_is_left(self):
        """Asking again for a skipped time answers with a 202 when nothing is left to send."""
        series = loads(self.add().content)["reminder"]
        with ConfigCache.reminder_guard():
            events = self.stored()
            events[0].update(skip=[series["next"]], next=None)
            ConfigCache.write_reminders(ConfigCache.reminder_path(self.key), events)

        response = self.send("post", f"/reminder/{self.key}/{series['id']}/skip/", {"occurrence": series["next"]})
        self.assertEqual(response.status_code, 202)
        self.assertIn("warning", loads(response.content))

    def test_a_new_time_forgets_how_the_last_send_went(self):
        """Moving a reminder to a new time clears its last result; other changes keep it."""
        rid = loads(self.add().content)["reminder"]["id"]
        with ConfigCache.reminder_guard():
            events = self.stored()
            events[0]["last"] = {"at": int(time.time()), "ok": False}
            self.assertTrue(ConfigCache.write_reminders(ConfigCache.reminder_path(self.key), events))

        path = f"/reminder/{self.key}/{rid}/"
        changed = loads(self.send("patch", path, {"name": "Renamed"}).content)["reminder"]
        self.assertFalse(changed["last"]["ok"])
        moved = loads(self.send("patch", path, {"when": {"tz": "Etc/UTC", "cron": "0 0 10"}}).content)["reminder"]
        self.assertIsNone(moved["last"])

    def test_a_chosen_id_is_added_only_once(self):
        """Adding again with the same chosen ID answers with the first reminder."""
        chosen = "0123456789abcdef0123456789abcdef"
        first = self.add({**_DAILY, "id": chosen})
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first["X-Apprise-Reminder-ID"], chosen)
        added = loads(first.content)["reminder"]
        self.assertEqual(added["id"], chosen)

        # A try after the answer was lost, even with other text, changes nothing
        again = self.add({**_DAILY, "id": chosen, "name": "Changed"})
        self.assertEqual(again.status_code, 200)
        self.assertEqual(loads(again.content)["reminder"], added)
        self.assertEqual(self.shown(), [added])

        # Plain text callers get the short message and the same ID
        again = self.add({**_DAILY, "id": chosen}, headers={"Accept": "text/plain"})
        self.assertEqual(again["X-Apprise-Reminder-ID"], chosen)
        self.assertEqual(len(self.stored()), 1)

        # Another ID is another reminder
        self.assertEqual(self.add({**_DAILY, "id": "f" * 32}).status_code, 200)
        self.assertEqual(len(self.stored()), 2)

    def test_a_chosen_id_must_look_like_a_reminder_id(self):
        """A chosen ID that is not 32 lowercase hex characters is refused."""
        for chosen in ("", "ABCDEF0123456789ABCDEF0123456789", "1234", "g" * 32, 7, ["a" * 32]):
            response = self.add({**_DAILY, "id": chosen})
            self.assertEqual(response.status_code, 400)
            self.assertEqual(loads(response.content)["field"], "id")
        self.assertEqual(self.stored(), [])

    def test_a_chosen_id_added_meanwhile_is_not_added_twice(self):
        """Two tries at once: the one that gets the lock second answers with the first."""
        chosen = "a" * 32
        existing = {**loads(self.add({**_DAILY, "id": chosen}).content)["reminder"]}
        with ConfigCache.reminder_guard():
            ConfigCache.write_reminders(ConfigCache.reminder_path(self.key), [])

        # The first read finds nothing; the one under the lock finds the other try's reminder
        real = ConfigCache.read_reminders
        reads = iter([real, lambda path: [existing]])
        with patch("api.views.ConfigCache.read_reminders", side_effect=lambda path: next(reads)(path)):
            response = self.add({**_DAILY, "id": chosen})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(loads(response.content)["reminder"]["id"], chosen)
        self.assertEqual(self.stored(), [])

    def test_last_result_can_be_cleared(self):
        """Null, or the result as it was listed, forgets how the last send went."""
        rid = loads(self.add().content)["reminder"]["id"]
        shown = {"at": int(time.time()), "ok": False, "due": int(time.time()) - 5}
        with ConfigCache.reminder_guard():
            events = self.stored()
            events[0].update(last=shown, handled=shown["due"])
            self.assertTrue(ConfigCache.write_reminders(ConfigCache.reminder_path(self.key), events))

        path = f"/reminder/{self.key}/{rid}/"
        response = self.send("patch", path, {"last": "yes"})
        self.assertEqual(loads(response.content)["field"], "last")

        # A result that is no longer the latest, such as one replaced since it
        # was shown, leaves the latest alone
        response = self.send("patch", path, {"last": {**shown, "ok": True}})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(loads(response.content)["field"], "last")
        self.assertEqual(self.stored()[0]["last"], shown)

        cleared = loads(self.send("patch", path, {"last": shown}).content)["reminder"]
        self.assertIsNone(cleared["last"])
        self.assertEqual(cleared["name"], _DAILY["name"])
        # The scheduler still knows which time it is done with; nobody else sees it
        self.assertEqual(self.stored()[0]["handled"], shown["due"])
        self.assertNotIn("handled", cleared)

        # Null clears whatever is there
        with ConfigCache.reminder_guard():
            events = self.stored()
            events[0]["last"] = shown
            self.assertTrue(ConfigCache.write_reminders(ConfigCache.reminder_path(self.key), events))

        self.assertIsNone(loads(self.send("patch", path, {"last": None}).content)["reminder"]["last"])

    def test_a_send_still_going_when_the_schedule_changes_is_not_recorded(self):
        """A new time saved during a send, even one set back again, keeps that send's result out."""
        reminder_file = ConfigCache.reminder_path(self.key)
        moved = {**_DAILY["when"], "cron": "0 0 10"}

        for changes, recorded in (([{"when": moved}, {"when": _DAILY["when"]}], False), ([{"body": "Again"}], True)):
            rid = loads(self.add().content)["reminder"]["id"]
            path = f"/reminder/{self.key}/{rid}/"
            # The reminder as the scheduler claimed it
            claimed = runtime_views.find_reminder(self.stored(), rid)

            # Each edit's answer, checked once the send is done
            answers = []

            def edit(*_args, changes=changes, path=path, answers=answers, **_kwargs):
                # Saved from the web page while the send is still going
                answers.extend(self.send("patch", path, change).status_code for change in changes)
                return True

            with self.subTest(changes=changes), patch("api.scheduler.deliver", side_effect=edit):
                Scheduler(workers=1, grace=60).send(reminder_file, claimed, due=int(time.time()) - 5)
                self.assertEqual(answers, [200] * len(changes))
                saved = runtime_views.find_reminder(self.stored(), rid)
                # Set back to the time it was claimed with, or never moved
                self.assertEqual(saved["when"], claimed["when"])
                # Any other change while it sends keeps its result
                self.assertEqual(saved["last"] is not None, recorded)

        # Neither the revision nor the time it is done with is ever shown
        listed = loads(self.client.get(f"/reminder/{self.key}/").content)["reminders"]
        self.assertTrue(all("revision" not in event and "handled" not in event for event in listed))

    def test_a_reminder_added_again_never_takes_the_old_ones_send(self):
        """Removed and added again with the same ID in the same second, it keeps no result of the old one."""
        chosen = "b" * 32
        now = int(time.time())
        with patch("api.views.time.time", return_value=now):
            self.add({**_DAILY, "id": chosen})
            claimed = runtime_views.find_reminder(self.stored(), chosen)
            self.assertEqual(self.send("delete", f"/reminder/{self.key}/{chosen}/").status_code, 204)
            self.add({**_DAILY, "id": chosen})

        added = runtime_views.find_reminder(self.stored(), chosen)
        self.assertEqual(added["created"], claimed["created"])
        with patch("api.scheduler.deliver", return_value=True):
            Scheduler(workers=1, grace=60).send(ConfigCache.reminder_path(self.key), claimed, due=now - 5)

        self.assertIsNone(runtime_views.find_reminder(self.stored(), chosen)["last"])

    def test_a_reminder_retimed_to_now_records_its_send(self):
        """A one-off moved to this very second is sent and its result kept."""
        rid = loads(self.add().content)["reminder"]["id"]
        now = int(time.time())
        moment = datetime.fromtimestamp(now, ZoneInfo("Etc/UTC")).strftime("%Y-%m-%dT%H:%M:%S")
        with patch("api.views.time.time", return_value=now):
            response = self.send("patch", f"/reminder/{self.key}/{rid}/", {"when": {"tz": "Etc/UTC", "at": moment}})
        self.assertEqual(response.status_code, 200)

        # Claimed and sent within the same second it was moved in
        claimed = runtime_views.find_reminder(self.stored(), rid)
        with patch("api.scheduler.deliver", return_value=True):
            Scheduler(workers=1, grace=60).send(ConfigCache.reminder_path(self.key), claimed, due=now)

        self.assertEqual(runtime_views.find_reminder(self.stored(), rid)["last"]["due"], now)

    def test_reminder_round_trip(self):
        """A reminder is added, listed, read, changed and removed."""
        response = self.add()
        self.assertEqual(response.status_code, 200)
        added = loads(response.content)["reminder"]
        self.assertEqual(len(added["id"]), 32)
        self.assertEqual(added["owner"], "admin")
        self.assertEqual(added["name"], "Standup")
        self.assertEqual(added["type"], "info")
        self.assertGreater(added["next"], time.time())
        self.assertEqual(self.shown(), [added])

        listed = loads(self.client.get(f"/reminder/{self.key}/").content)["reminders"]
        self.assertEqual(listed, [added])

        path = f"/reminder/{self.key}/{added['id']}/"
        self.assertEqual(loads(self.client.get(path).content)["reminder"], added)

        # A partial change keeps the other fields and the next due time
        response = self.send("patch", path, {"name": "Daily standup"})
        self.assertEqual(response.status_code, 200)
        changed = loads(response.content)["reminder"]
        self.assertEqual(changed["name"], "Daily standup")
        self.assertEqual(changed["body"], "Time to meet")
        self.assertEqual(changed["next"], added["next"])

        # A full replacement needs every field again
        response = self.send("put", path, {"name": "Only a name"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(loads(response.content)["field"], "body")

        # Removing answers the same way /del does: a 204 with no body
        response = self.send("delete", path, headers={"Accept": "application/json"})
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.content, b"")
        self.assertEqual(self.stored(), [])

        for method in ("get", "patch", "delete"):
            response = self.send(method, path, {} if method == "patch" else None)
            self.assertEqual(response.status_code, 404)

    def test_header_and_current_key_routes(self):
        """The Config ID header and the '@' route reach the same reminders."""
        response = self.send("post", "/reminder/", _DAILY, headers={"X-Apprise-Config-ID": self.key})
        self.assertEqual(response.status_code, 200)
        rid = loads(response.content)["reminder"]["id"]

        response = self.client.get(f"/reminder/@/{rid}/", headers={"X-Apprise-Config-ID": self.key})
        self.assertEqual(loads(response.content)["reminder"]["id"], rid)

        # The browser's remembered key is used when there is no header
        self.client.cookies["key"] = self.key
        response = self.client.get("/reminder/@/")
        self.assertEqual([event["id"] for event in loads(response.content)["reminders"]], [rid])

        # A bare route needs the header, and a bad header is refused
        del self.client.cookies["key"]
        self.assertEqual(self.client.get("/reminder/").status_code, 400)
        response = self.client.get("/reminder/", headers={"X-Apprise-Config-ID": "bad key!"})
        self.assertEqual(response.status_code, 400)

    def test_changing_the_time_starts_over(self):
        """A new time resets the run count, and turning it back on plans it again."""
        rid = loads(self.add().content)["reminder"]["id"]
        path = f"/reminder/{self.key}/{rid}/"
        with ConfigCache.reminder_guard():
            events = self.stored()
            events[0].update({"runs": 4, "enabled": False, "next": 1})
            ConfigCache.write_reminders(ConfigCache.reminder_path(self.key), events)

        # Turning it back on works out a new next time
        event = loads(self.send("patch", path, {"enabled": True}).content)["reminder"]
        self.assertGreater(event["next"], time.time())
        self.assertEqual(event["runs"], 4)

        # Changing only the end keeps the run count
        event = loads(self.send("patch", path, {"until": "2099-01-01T00:00:00"}).content)["reminder"]
        self.assertEqual(event["runs"], 4)

        event = loads(self.send("patch", path, {"when": {"tz": "Etc/UTC", "cron": "0 30 9"}}).content)["reminder"]
        self.assertEqual(event["runs"], 0)

        # A holiday sent once, moved to a later year, is sent again
        once = {**_DAILY, "when": {"tz": "Etc/UTC", "holiday": _CHRISTMAS}, "start": "2026-12-25 09:00", "count": 1}
        rid = loads(self.add(once).content)["reminder"]["id"]
        with ConfigCache.reminder_guard():
            events = self.stored()
            events[-1].update({"runs": 1, "next": None})
            ConfigCache.write_reminders(ConfigCache.reminder_path(self.key), events)

        event = loads(self.send("patch", f"/reminder/{self.key}/{rid}/", {"start": "2098-12-25 09:00"}).content)
        self.assertEqual(event["reminder"]["runs"], 0)
        self.assertEqual(event["reminder"]["next"], int(datetime(2098, 12, 25, 9, tzinfo=UTC).timestamp()))

        # A time that would never send is refused; 30 February never comes
        response = self.send("patch", path, {"when": {"tz": "Etc/UTC", "cron": "0 0 9 30 2"}})
        self.assertEqual(response.status_code, 400)

    def test_patch_keeps_changes_made_meanwhile(self):
        """Two changes to different fields of one reminder at once both stay."""
        rid = loads(self.add().content)["reminder"]["id"]
        saved = self.stored()
        # Another request changes the title after this one first reads the reminder
        answers = [saved, [{**saved[0], "title": "Changed meanwhile"}]]
        read = ConfigCache.read_reminders
        with patch(
            "api.views.ConfigCache.read_reminders", side_effect=lambda path: answers.pop(0) if answers else read(path)
        ):
            response = self.send("patch", f"/reminder/{self.key}/{rid}/", {"body": "New body"})

        event = loads(response.content)["reminder"]
        self.assertEqual((event["title"], event["body"]), ("Changed meanwhile", "New body"))
        self.assertEqual((self.stored()[0]["title"], self.stored()[0]["body"]), ("Changed meanwhile", "New body"))

    def test_open_access_is_held_to_the_limits(self):
        """Without logins nobody is the administrator, so every caller is held to the limits."""
        with override_settings(APPRISE_REMINDER_MAX=1):
            self.assertEqual(self.add().status_code, 200)
            self.assertEqual(self.add().status_code, 409)

        every_second = {"tz": "Etc/UTC", "at": "2099-01-01T09:00:00", "every": {"unit": "seconds"}}
        self.assertEqual(self.add({**_DAILY, "when": every_second}).status_code, 400)

        # Nor can they change the limits
        self.assertEqual(self.send("post", f"/reminder/{self.key}/limits/", {"reminders": 500}).status_code, 403)

    def test_missing_configuration(self):
        """A reminder needs a saved configuration, unless it is sent to its own URLs alone."""
        ConfigCache.clear(self.key)
        self.assertEqual(self.add().status_code, 404)
        self.assertEqual(self.add({**_DAILY, "urls": ["json://one.example"], "tag": None}).status_code, 404)
        self.assertEqual(self.add({**_DAILY, "urls": ["json://one.example"]}).status_code, 200)

        with patch("api.views.ConfigCache.get", return_value=(None, None)):
            self.assertEqual(self.add().status_code, 500)

    def test_storage_failures(self):
        """Damaged or unwritable reminder files are reported."""
        rid = loads(self.add().content)["reminder"]["id"]
        path = f"/reminder/{self.key}/{rid}/"

        with patch("api.views.ConfigCache.write_reminders", return_value=False):
            self.assertEqual(self.add().status_code, 500)
            self.assertEqual(self.send("patch", path, {"name": "x"}).status_code, 500)
            self.assertEqual(self.send("delete", path).status_code, 500)

        with patch("api.views.ConfigCache.read_reminders", return_value=None):
            self.assertEqual(self.client.get(f"/reminder/{self.key}/").status_code, 500)
            self.assertEqual(self.add().status_code, 500)
            self.assertEqual(self.client.get(path).status_code, 500)
            self.assertEqual(self.send("patch", path, {"name": "x"}).status_code, 500)
            self.assertEqual(self.send("delete", path).status_code, 500)
            self.assertEqual(self.send("post", path + "test/").status_code, 500)

    def test_read_only_store(self):
        """A store where the reminder lock can't be made refuses changes but is still read."""
        rid = loads(self.add({**_DAILY, "urls": ["json://user:hunter2@one.example"]}).content)["reminder"]["id"]
        path = f"/reminder/{self.key}/{rid}/"
        self.age_url_views()
        json_only = {"Accept": "application/json"}

        with patch("api.views.ConfigCache.reminder_guard", side_effect=PermissionError("read-only")):
            for response in (
                self.add(headers=json_only),
                self.send("patch", path, {"name": "x"}, headers=json_only),
                self.send("delete", path, headers=json_only),
            ):
                self.assertEqual(response.status_code, 500)
                self.assertEqual(loads(response.content)["error"], "The reminders could not be saved")

            # Old URL views are worked out for each read instead of being saved
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(len(loads(response.content)["reminder"]["url_ids"]), 1)

        self.assertEqual(self.stored()[0]["name"], _DAILY["name"])
        self.assertEqual(self.stored()[0]["url_views"]["apprise"], "0.0")

    def test_changes_are_read_from_json_or_a_form(self):
        """Changes are a JSON object, under any JSON media type, or form fields."""
        # A form still needs a body
        response = self.client.post(f"/reminder/{self.key}/", data={"name": "x"})
        self.assertEqual(response.status_code, 400)

        response = self.client.post(f"/reminder/{self.key}/", data="[1]", content_type="application/json")
        self.assertEqual(response.status_code, 400)

        # Any JSON media type is read, the same as /notify
        for kind in ("text/json", "application/x-json", "Application/JSON"):
            response = self.client.post(f"/reminder/{self.key}/", data=dumps(_DAILY), content_type=kind)
            self.assertEqual(response.status_code, 200, kind)

        # Anything else is refused
        rid = loads(self.add().content)["reminder"]["id"]
        for kind in ("application/octet-stream", "text/plain"):
            response = self.client.patch(f"/reminder/{self.key}/{rid}/", data="name=x", content_type=kind)
            self.assertEqual(response.status_code, 400, kind)

    def test_reminders_turned_off(self):
        """With reminders off, the routes do not exist and status leaves them out."""
        self.assertTrue(
            loads(self.client.get("/status", headers={"Accept": "application/json"}).content)["reminders_enabled"]
        )

        for changes in ({"APPRISE_REMINDER_ENABLED": False}, {"APPRISE_STATEFUL_MODE": "disabled"}):
            with override_settings(**changes):
                self.assertEqual(self.client.get(f"/reminder/{self.key}/").status_code, 404)
                status = loads(self.client.get("/status", headers={"Accept": "application/json"}).content)
                self.assertNotIn("reminders_enabled", status)


class ReminderUrlTests(ReminderTestCase):
    """A reminder may send to its own Apprise URLs instead of the configuration's."""

    def test_reminder_keeps_its_own_urls(self):
        """URLs are taken as one string or a list, and null or empty means none."""
        added = loads(self.add({**_DAILY, "urls": "json://one.example, json://two.example"}).content)["reminder"]
        self.assertEqual(added["urls"], ["json://one.example", "json://two.example"])

        path = f"/reminder/{self.key}/{added['id']}/"
        changed = loads(self.send("patch", path, {"urls": ["json://three.example"]}).content)["reminder"]
        self.assertEqual(changed["urls"], ["json://three.example"])

        # Left out of a PATCH keeps them; null removes them
        self.assertEqual(loads(self.send("patch", path, {"name": "x"}).content)["reminder"]["urls"], changed["urls"])
        self.assertIsNone(loads(self.send("patch", path, {"urls": None}).content)["reminder"]["urls"])

        for empty in ("", " ", []):
            self.assertIsNone(loads(self.add({**_DAILY, "urls": empty}).content)["reminder"]["urls"])

        # Left out entirely, there are none
        self.assertIsNone(loads(self.add().content)["reminder"]["urls"])

    def test_url_ids_name_each_url_the_way_json_urls_does(self):
        """Every read lists one ID per URL, the same ID a configuration gives that URL."""
        first, second = "json://user:hunter2@one.example?x=1", "json://two.example"
        added = loads(self.add({**_DAILY, "urls": [first, second]}).content)["reminder"]
        path = f"/reminder/{self.key}/{added['id']}/"
        expected = [apprise.Apprise.instantiate(url).url_id() for url in (first, second)]

        self.assertEqual(added["url_ids"], expected)
        self.assertEqual(loads(self.client.get(path).content)["reminder"]["url_ids"], expected)
        self.assertEqual(loads(self.client.get(f"{path}?privacy=yes").content)["reminder"]["url_ids"], expected)
        # Options don't change the ID, as in a configuration
        self.assertEqual(apprise.Apprise.instantiate("json://user:hunter2@one.example?x=2").url_id(), expected[0])
        # Saved with the reminder, so a read never loads the URLs again; the
        # saved copy itself is never shown
        self.assertEqual(self.stored()[0]["url_views"]["ids"], expected)
        self.assertNotIn("url_ids", self.stored()[0])
        self.assertNotIn("url_views", loads(self.client.get(path).content)["reminder"])
        with patch("api.views.apprise.Apprise.instantiate") as instantiate:
            self.assertEqual(loads(self.client.get(path).content)["reminder"]["url_ids"], expected)
        instantiate.assert_not_called()

        # A URL Apprise can't identify still gets one, made from the URL
        self.age_url_views()
        with patch("api.views.apprise.Apprise.instantiate", return_value=None):
            fallback = loads(self.client.get(path).content)["reminder"]["url_ids"]
        self.assertEqual(fallback[0], hashlib.sha256(first.encode("utf-8")).hexdigest()[:8])

    def test_old_url_views_are_worked_out_again_and_saved(self):
        """Views saved by another Apprise version are redone once, on the next read."""
        added = loads(self.add({**_DAILY, "urls": ["json://user:hunter2@one.example"]}).content)["reminder"]
        # A reminder without URLs beside it needs nothing redone
        self.add()
        self.age_url_views()
        self.assertEqual(self.stored()[0]["url_views"]["apprise"], "0.0")

        # Read once: worked out again, and saved for every read after it
        self.assertEqual(
            loads(self.client.get(f"/reminder/{self.key}/").content)["reminders"][0]["url_ids"], added["url_ids"]
        )
        self.assertEqual(self.stored()[0]["url_views"]["apprise"], apprise.__version__)

        # Each kind of read and change does the same
        for request in (
            lambda: self.client.get(f"/reminder/{self.key}/{added['id']}/"),
            lambda: self.send("patch", f"/reminder/{self.key}/{added['id']}/", {"name": "x"}),
            lambda: self.add({**_DAILY, "urls": ["@" + added["url_ids"][0]]}),
        ):
            self.age_url_views()
            self.assertEqual(request().status_code, 200)
            self.assertEqual(self.stored()[0]["url_views"]["apprise"], apprise.__version__)

        # A file that cannot be read again under the lock is left alone; the
        # views are worked out for that read instead
        self.age_url_views()
        real = ConfigCache.read_reminders
        reads = iter([real, lambda path: None])
        with patch("api.views.ConfigCache.read_reminders", side_effect=lambda path: next(reads)(path)):
            listed = loads(self.client.get(f"/reminder/{self.key}/").content)["reminders"]
        self.assertEqual(listed[0]["url_ids"], added["url_ids"])
        self.assertEqual(self.stored()[0]["url_views"]["apprise"], "0.0")

        # Views that do not line up with the URLs (such as a file edited by hand) are redone too
        with ConfigCache.reminder_guard():
            events = self.stored()
            events[0]["url_views"] = {"apprise": apprise.__version__, "ids": [], "hidden": []}
            ConfigCache.write_reminders(ConfigCache.reminder_path(self.key), events)
        self.client.get(f"/reminder/{self.key}/")
        self.assertEqual(len(self.stored()[0]["url_views"]["ids"]), 1)

    def test_a_stored_configuration_that_cannot_be_read_has_no_targets(self):
        """A reminder for a saved YAML file Apprise cannot read is told it has nothing to send to."""
        self.assertTrue(ConfigCache.put(self.key, "tag: !!bool x\nurls:\n  - json://localhost\n", "yaml"))
        response = self.add(_DAILY)
        self.assertEqual((response.status_code, loads(response.content)["field"]), (400, "urls"))

    def test_urls_can_be_kept_by_their_id(self):
        """An edit can keep URLs it only knows hidden, by ID, beside new ones."""
        first, second = "json://user:hunter2@one.example", "json://two.example"
        added = loads(self.add({**_DAILY, "urls": [first, second]}).content)["reminder"]
        path = f"/reminder/{self.key}/{added['id']}/"
        first_id, second_id = added["url_ids"]

        response = self.send("patch", path, {"urls": [f"@{second_id}", "json://three.example"]})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self.stored()[0]["urls"], [second, "json://three.example"])

        # Kept alone, they are saved again as they are
        self.assertEqual(self.send("patch", path, {"urls": [f"@{second_id}"]}).status_code, 200)
        self.assertEqual(self.stored()[0]["urls"], [second])

        # An ID it doesn't hold (here, the URL just dropped) is refused
        response = self.send("patch", path, {"urls": [f"@{first_id}"]})
        self.assertEqual((response.status_code, loads(response.content)["field"]), (400, "urls"))
        response = self.add({**_DAILY, "urls": ["@00000000"]})
        self.assertEqual((response.status_code, loads(response.content)["field"]), (400, "urls"))

        # A new reminder (a copy, say) may keep URLs another reminder here holds
        copied = self.add({**_DAILY, "urls": [f"@{second_id}"]})
        self.assertEqual(copied.status_code, 200, copied.content)
        self.assertEqual(self.stored()[1]["urls"], [second])

    def test_kept_urls_are_not_checked_again(self):
        """A URL the reminder already holds stays, even if a newly added one is checked."""
        kept = "json://one.example"
        added = loads(self.add({**_DAILY, "urls": [kept]}).content)["reminder"]
        path = f"/reminder/{self.key}/{added['id']}/"

        checked = []
        real_add = apprise.Apprise.add

        def add(self, url, *args, **kwargs):
            checked.append(url)
            return real_add(self, url, *args, **kwargs)

        with patch("api.views.apprise.Apprise.add", add):
            response = self.send("patch", path, {"urls": [f"@{added['url_ids'][0]}", "json://two.example"]})

        self.assertEqual(response.status_code, 200, response.content)
        self.assertIn("json://two.example", checked)
        self.assertNotIn(kept, checked)

    def test_privacy_hides_url_secrets(self):
        """With ?privacy=yes, every read and save shows the URLs with their secrets hidden."""
        secret = "json://user:hunter2@one.example"
        added = loads(self.add({**_DAILY, "urls": secret}).content)["reminder"]
        path = f"/reminder/{self.key}/{added['id']}/"

        # Without privacy the URL comes back as saved
        self.assertEqual(loads(self.client.get(path).content)["reminder"]["urls"], [secret])

        reads = (
            loads(self.client.get(f"{path}?privacy=yes").content)["reminder"],
            loads(self.client.get(f"/reminder/{self.key}/?privacy=yes").content)["reminders"][0],
            loads(self.send("patch", f"{path}?privacy=yes", {"name": "x"}).content)["reminder"],
        )
        for reminder in reads:
            self.assertEqual(len(reminder["urls"]), 1)
            self.assertNotIn("hunter2", reminder["urls"][0])
            self.assertTrue(reminder["urls"][0].startswith("json://"))

        # Hiding them for one answer never changes what is stored
        self.assertEqual(loads(self.client.get(path).content)["reminder"]["urls"], [secret])

    def test_config_lock_always_hides_url_secrets(self):
        """Under the configuration lock, reminder URLs come back with their secrets hidden."""
        secret = "json://user:hunter2@one.example"
        added = loads(self.add({**_DAILY, "urls": secret}).content)["reminder"]
        path = f"/reminder/{self.key}/{added['id']}/"
        with override_settings(APPRISE_CONFIG_LOCK=True):
            for reminder in (
                loads(self.client.get(path).content)["reminder"],
                loads(self.client.get(f"/reminder/{self.key}/").content)["reminders"][0],
                loads(self.send("patch", path, {"name": "x"}).content)["reminder"],
            ):
                self.assertNotIn("hunter2", reminder["urls"][0])

        # Nothing stored was changed
        self.assertEqual(self.stored()[0]["urls"], [secret])

        # Attachment web addresses have their passwords hidden too
        attach = ["https://cam:hunter2@example.com/snap.jpg", {"url": "https://example.com/b.png", "filename": "b.png"}]
        self.send("patch", path, {"attach": attach})
        shown = loads(self.client.get(f"{path}?privacy=yes").content)["reminder"]["attach"]
        self.assertTrue(shown[0]["url"].startswith("https://cam:****@example.com/snap.jpg"))
        self.assertNotIn("hunter2", shown[0]["url"])
        self.assertEqual(shown[1], {"url": "https://example.com/b.png", "filename": "b.png"})
        self.assertEqual(self.stored()[0]["attach"][0]["url"], attach[0])

        # Query and header values are hidden too, but Apprise's own options are not
        attach = [
            "https://example.com/file?token=SECRET&X-Amz-Signature=SIGNED&name=a.txt",
            "https://example.com/c.png?+Authorization=Bearer%20HIDDEN",
        ]
        self.send("patch", path, {"attach": attach})
        shown = loads(self.client.get(f"{path}?privacy=yes").content)["reminder"]["attach"]
        for secret in ("SECRET", "SIGNED", "HIDDEN"):
            self.assertNotIn(secret, str(shown))
        self.assertIn("token=", shown[0]["url"])
        self.assertIn("name=a.txt", shown[0]["url"])
        self.assertIn("Authorization=", shown[1]["url"])
        self.assertEqual([entry["url"] for entry in self.stored()[0]["attach"]], attach)

        # Sending back what a read showed keeps the saved addresses
        self.send("patch", path, {"attach": shown})
        self.assertEqual([entry["url"] for entry in self.stored()[0]["attach"]], attach)

        # Stored files and anything else are shown as they are, and an address
        # that no longer reads (such as one edited by hand) keeps only its schema
        with ConfigCache.reminder_guard():
            events = self.stored()
            events[0]["attach"] = [{"file": "abc", "size": 1}, {"url": "ftp://x"}, {"url": "https://:pw@"}]
            ConfigCache.write_reminders(ConfigCache.reminder_path(self.key), events)
        shown = loads(self.client.get(f"{path}?privacy=yes").content)["reminder"]["attach"]
        self.assertEqual(shown, [{"file": "abc", "size": 1}, {"url": "ftp://x"}, {"url": "https://"}])

        # A URL that no longer loads shows only its schema
        self.age_url_views()
        with patch("api.views.apprise.Apprise.instantiate", return_value=None):
            self.assertEqual(loads(self.client.get(f"{path}?privacy=yes").content)["reminder"]["urls"], ["json://"])

        # A reminder without URLs is returned as it is
        self.add()
        reminders = loads(self.client.get(f"/reminder/{self.key}/?privacy=yes").content)["reminders"]
        self.assertIsNone(reminders[1]["urls"])

    def test_reminder_urls_are_checked(self):
        """Unusable URLs, too many or none allowed are refused under the urls field."""
        for urls in (5, ["json://one.example", 5], "nope://nothing", ["json://one.example", "nope://"]):
            response = self.add({**_DAILY, "urls": urls})
            self.assertEqual(response.status_code, 400)
            self.assertEqual(loads(response.content)["field"], "urls")

        with override_settings(APPRISE_REMINDER_URLS_MAX=2):
            self.assertEqual(self.add({**_DAILY, "urls": "json://a json://b"}).status_code, 200)
            response = self.add({**_DAILY, "urls": "json://a json://b json://c"})
            self.assertEqual(loads(response.content)["field"], "urls")

        with override_settings(APPRISE_REMINDER_URLS_MAX=0):
            response = self.add({**_DAILY, "urls": "json://a"})
            self.assertEqual(loads(response.content)["field"], "urls")
            # Nothing to save is still fine
            self.assertEqual(self.add({**_DAILY, "urls": []}).status_code, 200)

        # Services the server denies are refused too
        try:
            with override_settings(APPRISE_DENY_SERVICES="json"):
                response = self.add({**_DAILY, "urls": "json://denied.example"})
                self.assertEqual(loads(response.content)["field"], "urls")

        finally:
            # Denied services stay off until turned back on
            apprise.manager_plugins.NotificationManager()["json"].enabled = True

    def test_reminder_needs_a_service_to_send_to(self):
        """A reminder must reach a service through its tag or its own URLs."""
        # The configuration only has untagged URLs, so a tag picks nothing
        response = self.add({**_DAILY, "tag": "nope"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(loads(response.content)["field"], "tag")

        # Every URL of this configuration is tagged, so a reminder without a tag picks none
        self.assertTrue(ConfigCache.put(self.key, "ops=json://localhost", "text"))
        self.assertEqual(loads(self.add().content)["field"], "urls")
        self.assertEqual(self.add({**_DAILY, "tag": "ops"}).status_code, 200)
        added = loads(self.add({**_DAILY, "urls": "json://one.example"}).content)["reminder"]

        # Nor may a change leave it with nothing
        path = f"/reminder/{self.key}/{added['id']}/"
        self.assertEqual(loads(self.send("patch", path, {"urls": None}).content)["field"], "urls")

    def test_tag_and_urls_work_together(self):
        """Tag, urls or both may be given; a null or empty tag beside urls adds the untagged URLs."""
        self.assertTrue(ConfigCache.put(self.key, "ops=json://localhost", "text"))
        url = "json://one.example"
        empty_tags = ({"tag": None}, {"tag": []}, {"tag": [[]]}, {"tag": ["", []]}, {"tags": []}, {"tags": None})
        no_urls = ({}, {"urls": None}, {"urls": []}, {"urls": ""}, {"urls": ["", " "]})
        for empty_tag in ({}, *empty_tags):
            for empty_urls in no_urls:
                case = {**empty_tag, **empty_urls}
                # Neither: this configuration has only tagged URLs, so nothing is reached
                response = self.add({**_DAILY, **case})
                self.assertEqual(response.status_code, 400, case)
                self.assertEqual(loads(response.content)["field"], "urls", case)

                # Only a tag
                event = loads(self.add({**_DAILY, **empty_urls, "tag": ["ops"]}).content)["reminder"]
                self.assertEqual((event["tag"], event["urls"]), ("ops", None), case)

        # URLs with no tag at all send to them alone
        event = loads(self.add({**_DAILY, "urls": [url]}).content)["reminder"]
        self.assertEqual((event["tag"], event["urls"]), (None, [url]))

        # URLs with a null or empty tag also send to the untagged URLs, saved as ""
        for empty_tag in empty_tags:
            event = loads(self.add({**_DAILY, **empty_tag, "urls": [url]}).content)["reminder"]
            self.assertEqual((event["tag"], event["urls"]), ("", [url]), empty_tag)

        # Both, however the tag is given
        for response in (
            self.add({**_DAILY, "tag": "ops", "urls": url}),
            self.add({**_DAILY, "tags": ["ops"], "urls": [url]}),
            self.add({**_DAILY, "urls": url}, headers={"X-Apprise-Tag": "ops"}),
            self.send("post", f"/reminder/{self.key}/?tag=ops", {**_DAILY, "urls": url}),
        ):
            event = loads(response.content)["reminder"]
            self.assertEqual((event["tag"], event["urls"]), ("ops", [url]))

        # A PATCH keeps how it was saved unless the tag is sent
        alone = loads(self.add({**_DAILY, "urls": url}).content)["reminder"]
        untagged = loads(self.add({**_DAILY, "urls": url, "tag": None}).content)["reminder"]
        for event, tag in ((alone, None), (untagged, "")):
            path = f"/reminder/{self.key}/{event['id']}/"
            self.assertEqual(loads(self.send("patch", path, {"name": "x"}).content)["reminder"]["tag"], tag)

        path = f"/reminder/{self.key}/{alone['id']}/"
        self.assertEqual(loads(self.send("patch", path, {"tag": []}).content)["reminder"]["tag"], "")
        self.assertEqual(loads(self.send("patch", path, {"tag": "ops"}).content)["reminder"]["tag"], "ops")

        # Anything else is refused as before
        for bad, field in (({"tag": 5}, "tag"), ({"tag": [5]}, "tag"), ({"tag": [[5]]}, "tag"), ({"urls": {}}, "urls")):
            response = self.add({**_DAILY, "urls": url, **bad})
            self.assertEqual(loads(response.content)["field"], field, bad)

    def test_reminder_urls_follow_stateless_mode(self):
        """New reminder URLs need stateless mode and the URL limit; saved ones stay usable."""
        rid = loads(self.add({**_DAILY, "urls": ["json://one.example"]}).content)["reminder"]["id"]
        path = f"/reminder/{self.key}/{rid}/"
        with override_settings(APPRISE_STATELESS_MODE="disabled"):
            # A new reminder with its own URLs is refused
            response = self.add({**_DAILY, "urls": "json://two.example"})
            self.assertEqual(response.status_code, 400)
            self.assertEqual(loads(response.content)["field"], "urls")

            # The saved one keeps its URL and can still be changed
            self.assertEqual(self.send("patch", path, {"name": "Renamed"}).status_code, 200)
            self.assertEqual(self.stored()[0]["urls"], ["json://one.example"])

            # The page no longer offers URL rows, and /status and the limits
            # say no URL can be given, so an app does not offer one either
            page = self.client.get(f"/cfg/{self.key}", headers={"Accept": "text/html"})
            self.assertNotIn('id="notify-url-rows"', page.content.decode())
            self.assertEqual(self.status()["reminder_urls_max"], 0)
            limits = loads(self.client.get(f"/reminder/{self.key}/limits").content)
            self.assertEqual(limits["rules"]["urls_max"], 0)

        # Allowed again, the limit is reported as set
        self.assertEqual(self.status()["reminder_urls_max"], 100)

        with override_settings(APPRISE_REMINDER_URLS_MAX=0):
            response = self.add({**_DAILY, "urls": "json://one.example"})
            self.assertEqual(loads(response.content)["field"], "urls")
            self.assertEqual(self.status()["reminder_urls_max"], 0)

    def test_copies_by_id_count_toward_the_url_limit(self):
        """Naming other reminders' URLs by ID cannot hold more than the URL limit."""
        ids = []
        for name in ("a", "b", "c"):
            urls = [f"json://{name}1.example", f"json://{name}2.example"]
            ids += loads(self.add({**_DAILY, "urls": urls}).content)["reminder"]["url_ids"]

        with override_settings(APPRISE_REMINDER_URLS_MAX=2):
            response = self.add({**_DAILY, "urls": ["@" + url_id for url_id in ids]})
            self.assertEqual(response.status_code, 400)
            self.assertEqual(loads(response.content)["field"], "urls")

            # Two copies fit, and are kept as the URLs they name
            response = self.add({**_DAILY, "urls": ["@" + url_id for url_id in ids[:2]]})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(self.stored()[-1]["urls"], ["json://a1.example", "json://a2.example"])

    def test_saved_url_views_do_not_count_toward_the_size_limit(self):
        """Only what the caller sent counts toward the size limit, not the views saved with it."""
        added = loads(self.add({**_DAILY, "urls": ["json://user:hunter2@one.example"]}).content)["reminder"]
        stored = self.stored()[0]
        without = {name: value for name, value in stored.items() if name != "url_views"}
        limit = len(dumps(without, ensure_ascii=False).encode()) + 50
        self.assertGreater(len(dumps(stored, ensure_ascii=False).encode()), limit)
        with patch("api.views.REMINDER_SIZE_MAX", limit):
            response = self.send("patch", f"/reminder/{self.key}/{added['id']}/", {"name": "Standup"})
            self.assertEqual(response.status_code, 200)

    def test_reminder_urls_can_be_dropped_once_turned_off(self):
        """A reminder can drop one of its URLs by ID after new ones are turned off."""
        added = loads(self.add({**_DAILY, "urls": ["json://one.example", "json://two.example"]}).content)
        path = f"/reminder/{self.key}/{added['reminder']['id']}/"
        with override_settings(APPRISE_STATELESS_MODE="disabled"):
            response = self.send("patch", path, {"urls": ["@" + added["reminder"]["url_ids"][0]]})
            self.assertEqual(response.status_code, 200)

        self.assertEqual(self.stored()[0]["urls"], ["json://one.example"])

    def test_saved_urls_stay_editable_once_turned_off(self):
        """A reminder keeps the URLs it has when they are turned off, but takes no new ones."""
        rid = loads(self.add({**_DAILY, "urls": ["json://one.example"]}).content)["reminder"]["id"]
        path = f"/reminder/{self.key}/{rid}/"
        with override_settings(APPRISE_REMINDER_URLS_MAX=0):
            # It can still be paused, changed and saved whole
            self.assertEqual(self.send("patch", path, {"enabled": False}).status_code, 200)
            self.assertEqual(self.send("patch", path, {"name": "Renamed"}).status_code, 200)
            self.assertEqual(self.send("put", path, {**_DAILY, "urls": ["json://one.example"]}).status_code, 200)
            # A different URL is refused
            response = self.send("patch", path, {"urls": ["json://two.example"]})
            self.assertEqual(loads(response.content)["field"], "urls")

        self.assertEqual(self.stored()[0]["urls"], ["json://one.example"])

    def save_meanwhile(self, rid, changes):
        """Return a stand-in for the targets check that saves ``changes`` to a reminder first.

        - Each entry of ``changes`` is saved on one call, as if another
          request landed just then; ``calls`` lists whether the reminder lock
          was held during each.
        """
        real = runtime_views.reminder_targets_missing_error
        calls = []

        def check(*args):
            calls.append(self._guard_free())
            if len(calls) <= len(changes):
                with ConfigCache.reminder_guard():
                    events = self.stored()
                    next(event for event in events if event["id"] == rid).update(changes[len(calls) - 1])
                    ConfigCache.write_reminders(ConfigCache.reminder_path(self.key), events)

            return real(*args)

        return check, calls

    def _guard_free(self):
        """Return whether no request holds the reminder lock in this process."""
        return FileLock.get(os.path.join(ConfigCache.root, ".reminder.guard")).depth == 0

    def test_targets_are_checked_again_while_saving(self):
        """A change saved meanwhile cannot leave a reminder with nowhere to send."""
        self.assertTrue(ConfigCache.put(self.key, "ops=json://localhost", "text"))
        rid = loads(self.add({**_DAILY, "urls": ["json://one.example"]}).content)["reminder"]["id"]

        # Another save drops its URLs while this one sets a tag nothing has
        check, calls = self.save_meanwhile(rid, [{"urls": None, "tag": "ops"}])
        with patch("api.views.reminder_targets_missing_error", side_effect=check):
            response = self.send("patch", f"/reminder/{self.key}/{rid}/", {"tag": "nothing"})

        self.assertEqual(response.status_code, 400)
        # Checked again for where it would now send, never under the lock
        self.assertEqual(calls, [True, True])
        self.assertEqual((self.stored()[0]["urls"], self.stored()[0]["tag"]), (None, "ops"))

    def test_targets_still_reached_are_saved_after_checking_again(self):
        """A change saved meanwhile that still reaches a service lets the save go ahead."""
        self.assertTrue(ConfigCache.put(self.key, "ops=json://localhost", "text"))
        rid = loads(self.add({**_DAILY, "urls": ["json://one.example"]}).content)["reminder"]["id"]

        check, calls = self.save_meanwhile(rid, [{"urls": None, "tag": "ops"}])
        with patch("api.views.reminder_targets_missing_error", side_effect=check):
            response = self.send("patch", f"/reminder/{self.key}/{rid}/", {"name": "Renamed"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(calls, [True, True])
        self.assertEqual((self.stored()[0]["name"], self.stored()[0]["tag"]), ("Renamed", "ops"))

    def test_targets_that_keep_changing_stop_the_save(self):
        """A save gives up when other saves keep changing where the reminder sends."""
        tags = ("a", "b", "c", "d", "e")
        self.assertTrue(ConfigCache.put(self.key, "\n".join(f"{tag}=json://localhost" for tag in tags), "text"))
        rid = loads(self.add({**_DAILY, "tag": "a"}).content)["reminder"]["id"]

        # Each save meanwhile picks a tag not checked yet
        check, calls = self.save_meanwhile(rid, [{"tag": tag} for tag in tags[1:]])
        with patch("api.views.reminder_targets_missing_error", side_effect=check):
            response = self.send("patch", f"/reminder/{self.key}/{rid}/", {"name": "Renamed"})

        self.assertEqual(response.status_code, 500)
        self.assertEqual(len(calls), 3)
        self.assertEqual(self.stored()[0]["name"], "Standup")

    def test_a_configuration_gone_meanwhile_is_left_to_the_save(self):
        """A change made while the configuration cannot be read is not refused for having no services."""
        rid = loads(self.add().content)["reminder"]["id"]
        with patch("api.views.ConfigCache.get", return_value=(None, None)):
            response = self.send("patch", f"/reminder/{self.key}/{rid}/", {"name": "x"})

        self.assertEqual(response.status_code, 200)

    def test_status_reports_how_many_urls_a_reminder_may_hold(self):
        """/status says how many URLs a reminder may hold, 0 when none."""
        for limit in (100, 0):
            with override_settings(APPRISE_REMINDER_URLS_MAX=limit):
                status = loads(self.client.get("/status", headers={"Accept": "application/json"}).content)
                self.assertEqual(status["reminder_urls_max"], limit)

        with override_settings(APPRISE_REMINDER_ENABLED=False):
            status = loads(self.client.get("/status", headers={"Accept": "application/json"}).content)
            self.assertNotIn("reminder_urls_max", status)

    def test_a_long_url_list_is_refused_quickly(self):
        """A very long list of URLs that also names one by ID is refused without slowing down."""
        urls = " ".join(f"json://u{index}.example" for index in range(50000)) + " @unknown"
        started = time.monotonic()
        response = self.add({**_DAILY, "urls": urls})
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(loads(response.content)["field"], "urls")

        # A URL listed twice is kept once
        added = loads(self.add({**_DAILY, "urls": ["json://one.example", "json://one.example"]}).content)
        self.assertEqual(added["reminder"]["urls"], ["json://one.example"])

    def test_hidden_urls_saved_back_keep_their_secrets(self):
        """A reminder read with its secrets hidden can be saved back, or copied, as it was read."""
        secret = "json://user:hunter2@one.example"
        added = loads(self.add({**_DAILY, "urls": [secret]}).content)["reminder"]
        path = f"/reminder/{self.key}/{added['id']}/"
        with override_settings(APPRISE_CONFIG_LOCK=True):
            read = loads(self.client.get(path).content)["reminder"]
            self.assertNotIn("hunter2", read["urls"][0])
            fields = {name: read[name] for name in ("name", "body", "when", "urls")}
            self.assertEqual(self.send("put", path, fields).status_code, 200)

        self.assertEqual(self.stored()[0]["urls"], [secret])

        # A copy made from what was read holds the same URL
        self.assertEqual(self.add({**_DAILY, "urls": read["urls"]}).status_code, 200)
        self.assertEqual(self.stored()[1]["urls"], [secret])

    def test_copies_of_saved_urls_are_allowed_once_turned_off(self):
        """A URL the configuration's reminders already hold can be copied, even once new ones are refused."""
        self.add({**_DAILY, "urls": ["json://one.example"]})
        with override_settings(APPRISE_STATELESS_MODE="disabled"):
            self.assertEqual(self.add({**_DAILY, "urls": ["json://one.example"]}).status_code, 200)
            self.assertEqual(self.stored()[1]["urls"], ["json://one.example"])
            self.assertEqual(loads(self.add({**_DAILY, "urls": ["json://two.example"]}).content)["field"], "urls")

    def test_the_next_time_is_worked_out_once_the_save_holds_the_lock(self):
        """A change works out the next time from when it is saved, not when it arrived."""
        rid = loads(self.add().content)["reminder"]["id"]
        due = int(datetime(2099, 6, 1, 9, tzinfo=UTC).timestamp())
        # The scheduler claimed the 09:00 send just before the change took the lock
        with ConfigCache.reminder_guard():
            events = self.stored()
            events[0]["next"] = due + 86400
            ConfigCache.write_reminders(ConfigCache.reminder_path(self.key), events)

        clock = [due - 1]
        real_guard = runtime_views.ConfigCache.reminder_guard

        @contextmanager
        def later_guard():
            # Taking the lock waited past the send
            clock[0] = due + 1
            with real_guard():
                yield

        with (
            patch("api.views.time.time", side_effect=lambda: clock[0]),
            patch("api.views.ConfigCache.reminder_guard", later_guard),
        ):
            response = self.send("patch", f"/reminder/{self.key}/{rid}/", {"until": "2100-01-01T00:00:00"})

        # Not made due again for the time already claimed
        self.assertEqual(loads(response.content)["reminder"]["next"], due + 86400)


class ReminderDefaultTests(ReminderTestCase):
    """Only the body and when are needed; null is the same as leaving a field out."""

    def test_smallest_reminder(self):
        """A body and a time are all a reminder needs."""
        response = self.add({"body": "Hi", "when": {"at": "2099-01-01"}})
        self.assertEqual(response.status_code, 200)
        added = loads(response.content)["reminder"]
        self.assertEqual(added["name"], "Hi")
        self.assertEqual(added["when"], {"tz": settings.TIME_ZONE, "at": "2099-01-01T00:00:00"})

    def test_configuration_timezone_is_used_when_none_is_given(self):
        """A reminder naming no timezone takes its configuration's, when saved, changed or previewed."""
        config = "asset:\n  timezone: Asia/Kolkata\nurls:\n  - json://localhost\n"
        self.assertTrue(ConfigCache.put(self.key, config, "yaml"))
        added = loads(self.add({"body": "Hi", "when": {"at": "2099-01-01"}}).content)["reminder"]
        self.assertEqual(added["when"], {"tz": "Asia/Kolkata", "at": "2099-01-01T00:00:00"})

        changed = self.send("patch", f"/reminder/{self.key}/{added['id']}/", {"when": {"at": "2099-02-01"}})
        self.assertEqual(loads(changed.content)["reminder"]["when"]["tz"], "Asia/Kolkata")

        # Kolkata is half an hour off UTC, so its next full hour falls on a UTC half hour
        preview = self.client.get(f"/reminder/{self.key}/preview/", headers={"Accept": "application/json"})
        self.assertEqual(loads(preview.content)["next"][0] % 3600, 1800)

    def test_configuration_timezone_is_only_read_when_needed_and_before_the_lock(self):
        """A reminder naming its timezone never reads the configuration's; one naming none reads it before the lock."""
        config = "asset:\n  timezone: Asia/Kolkata\nurls:\n  - json://localhost\n"
        self.assertTrue(ConfigCache.put(self.key, config, "yaml"))
        held = []
        seen = []
        real_lock = runtime_views.hold_reminder_lock
        real_zone = runtime_views.find_config_timezone

        @contextmanager
        def lock():
            held.append(True)
            try:
                with real_lock():
                    yield
            finally:
                held.pop()

        def zone(content, config_format):
            # Whether the reminder lock was held while the configuration was read.
            seen.append(bool(held))
            return real_zone(content, config_format)

        with (
            patch.object(runtime_views, "hold_reminder_lock", lock),
            patch.object(runtime_views, "find_config_timezone", zone),
        ):
            added = loads(self.add({"body": "Hi", "when": {"tz": "Etc/UTC", "at": "2099-01-01"}}).content)["reminder"]
            path = f"/reminder/{self.key}/{added['id']}/"
            for change in ({"name": "Renamed"}, {"when": {"tz": "Etc/UTC", "at": "2099-03-01"}}):
                self.assertEqual(self.send("patch", path, change).status_code, 200, change)
            self.assertEqual(seen, [])

            # Naming none: read once, before the lock
            changed = self.send("patch", path, {"when": {"at": "2099-04-01"}})
            self.assertEqual(loads(changed.content)["reminder"]["when"]["tz"], "Asia/Kolkata")
            self.assertEqual(seen, [False])

    def test_null_fields_take_their_defaults(self):
        """Every field set to null is saved as if it were left out."""
        nulls = dict.fromkeys(
            (
                "name",
                "title",
                "type",
                "format",
                "tag",
                "tags",
                "template",
                "enabled",
                "start",
                "until",
                "count",
                "skip",
                "attach",
                "urls",
                "series",
                "occurrence",
            )
        )
        when = {"at": "2099-01-01", "tz": None, "drift": None, "isc": None, "every": None, "cron": None}
        response = self.add({**nulls, "body": "Hi", "when": when})
        self.assertEqual(response.status_code, 200)
        added = loads(response.content)["reminder"]
        expected = loads(self.add({"body": "Hi", "when": {"at": "2099-01-01"}}).content)["reminder"]
        for field in ("id", "created", "updated"):
            added.pop(field)
            expected.pop(field)

        self.assertEqual(added, expected)

        # Empty lists and objects are the same as leaving them out
        empties = {"tag": [], "tags": [], "template": {}, "attach": [], "skip": [], "urls": [], "name": ""}
        added = loads(self.add({**empties, "body": "Hi", "when": {"at": "2099-01-01"}}).content)["reminder"]
        for field in ("id", "created", "updated"):
            added.pop(field)

        self.assertEqual(added, expected)
        self.assertEqual(added["type"], "info")
        self.assertEqual(added["format"], settings.APPRISE_DEFAULT_FORMAT)
        self.assertIs(added["enabled"], True)

        # Inside a repeating rule too
        every = {"at": "2099-01-01", "every": {"unit": "days", "interval": None, "days": None, "months": None}}
        self.assertEqual(self.add({"body": "Hi", "when": every}).status_code, 200)
        every["every"].update({"days": [], "months": []})
        self.assertEqual(self.add({"body": "Hi", "when": every}).status_code, 200)

    def test_patch_null_puts_back_the_default(self):
        """A PATCH setting a field to null puts back its default; leaving it out keeps it."""
        added = loads(self.add({**_DAILY, "until": "2099-01-01", "count": 3, "enabled": False}).content)["reminder"]
        path = f"/reminder/{self.key}/{added['id']}/"
        kept = loads(self.send("patch", path, {"title": "x"}).content)["reminder"]
        self.assertEqual((kept["until"], kept["count"], kept["enabled"]), ("2099-01-01T00:00:00", 3, False))

        reset = loads(self.send("patch", path, {"until": None, "count": None, "enabled": None}).content)["reminder"]
        self.assertEqual((reset["until"], reset["count"], reset["enabled"]), (None, None, True))

    def test_patch_keeps_a_blank_format(self):
        """A format left blank stays blank when other fields change."""
        with override_settings(APPRISE_DEFAULT_FORMAT="markdown"):
            added = loads(self.add({**_DAILY, "format": ""}).content)["reminder"]
            self.assertIsNone(added["format"])
            changed = loads(self.send("patch", f"/reminder/{self.key}/{added['id']}/", {"name": "x"}).content)
            self.assertIsNone(changed["reminder"]["format"])

            # A format that was set stays set
            added = loads(self.add({**_DAILY, "format": "html"}).content)["reminder"]
            changed = loads(self.send("patch", f"/reminder/{self.key}/{added['id']}/", {"name": "x"}).content)
            self.assertEqual(changed["reminder"]["format"], "html")

    def test_patch_adding_urls_keeps_sending_through_the_configuration(self):
        """URLs added to a reminder that sends through its configuration are sent to as well."""
        added = loads(self.add().content)["reminder"]
        self.assertIsNone(added["tag"])
        path = f"/reminder/{self.key}/{added['id']}/"
        changed = loads(self.send("patch", path, {"urls": ["json://one.example"]}).content)["reminder"]
        # Saved as an empty tag: its URLs and the configuration's untagged services
        self.assertEqual((changed["urls"], changed["tag"]), (["json://one.example"], ""))

        # One that sends to its URLs alone keeps doing so
        alone = loads(self.add({**_DAILY, "urls": ["json://two.example"]}).content)["reminder"]
        self.assertIsNone(alone["tag"])
        path = f"/reminder/{self.key}/{alone['id']}/"
        changed = loads(self.send("patch", path, {"urls": ["json://three.example"]}).content)["reminder"]
        self.assertIsNone(changed["tag"])

    def test_an_every_rule_started_in_the_repeated_hour_keeps_its_pass(self):
        """A repeating reminder started in the second pass of the repeated hour counts from that pass."""
        # 06:10:30 UTC is 01:10:30 in New York, the second time round (EST)
        moment = datetime(2026, 11, 1, 6, 10, 30, tzinfo=UTC).timestamp()

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime.fromtimestamp(moment, tz)

        every = {"tz": "America/New_York", "every": {"unit": "minutes", "interval": 90}}
        with patch("api.views.datetime", Clock):
            added = loads(self.add({**_DAILY, "when": every}).content)["reminder"]

        self.assertEqual(added["when"]["at"], "2026-11-01T01:10:00-05:00")


class ReminderNotifyFieldTests(ReminderTestCase):
    """Reminders read their message fields the same way /notify does."""

    def test_names_and_aliases_match_notify(self):
        """The same field names and aliases as /notify are accepted."""
        self.assertTrue(ConfigCache.put(self.key, "json://localhost\nme=json://localhost", "text"))
        payload = {"body": "Rent is due\nPay it", "tags": [["home", "bills"], "me"], "when": _DAILY["when"]}
        event = loads(self.add(payload).content)["reminder"]
        # Without a name, the first line of the message names it
        self.assertEqual(event["name"], "Rent is due")
        # A list inside the tag list needs all of its tags
        self.assertEqual(event["tag"], "home bills, me")
        self.assertIsNone(event["template"])

        # "attachment" is the same as "attach"
        event = loads(self.add({**_DAILY, "attachment": "https://example.com/a.png"}).content)["reminder"]
        self.assertEqual(event["attach"], [{"url": "https://example.com/a.png"}])

        # Blank text in one name does not hide another
        payload = {**_DAILY, "attach": "  ", "attachment": "https://example.com/a.png", "attachments": " "}
        event = loads(self.add(payload).content)["reminder"]
        self.assertEqual(event["attach"], [{"url": "https://example.com/a.png"}])

        # Nor does it count toward the limit, or need attachments turned on
        payload = {**_DAILY, "attach": ["", "https://example.com/a.png", "  "]}
        with override_settings(APPRISE_MAX_ATTACHMENTS=1):
            event = loads(self.add(payload).content)["reminder"]
        self.assertEqual(event["attach"], [{"url": "https://example.com/a.png"}])
        with override_settings(APPRISE_ATTACH_SIZE=0):
            self.assertEqual(self.add({**_DAILY, "attach": "  "}).status_code, 200)

        # False, 0 and null ask for none, and other wrong types are refused, whichever name is used
        for size in (settings.APPRISE_ATTACH_SIZE, 0):
            with override_settings(APPRISE_ATTACH_SIZE=size):
                for name in ("attach", "attachment", "attachments"):
                    for value in (False, 0, None):
                        response = self.add({**_DAILY, name: value})
                        self.assertEqual(response.status_code, 200, (size, name, value))
                        self.assertEqual(loads(response.content)["reminder"]["attach"], [])
                    for value in (True, 5):
                        self.assertEqual(self.add({**_DAILY, name: value}).status_code, 400, (size, name, value))

        # An invalid entry is refused rather than ignored
        for name in ("attach", "attachment"):
            payload = {**_DAILY, name: [None], "attachments": "https://example.com/a.png"}
            self.assertEqual(self.add(payload).status_code, 400)

        # With no title or message either, it is simply called Reminder
        payload = {"body": "", "attach": "https://example.com/b.png", "when": _DAILY["when"]}
        self.assertEqual(loads(self.add(payload).content)["reminder"]["name"], "Reminder")

    def test_headers_and_query_fill_in_like_notify(self):
        """X-Apprise-* headers, then the query string, fill in what the payload left out."""
        self.assertTrue(ConfigCache.put(self.key, "ops=json://localhost", "text"))
        path = f"/reminder/{self.key}/?format=markdown&tag=ops"
        payload = {"body": "Hi", "when": _DAILY["when"]}
        headers = {"X-Apprise-Title": "Heads up", "X-Apprise-Template": "room=ops"}
        event = loads(self.send("post", path, payload, headers=headers).content)["reminder"]
        self.assertEqual(
            (event["name"], event["title"], event["format"], event["tag"]), ("Heads up", "Heads up", "markdown", "ops")
        )
        self.assertEqual(event["template"], {"room": "ops"})

        # The payload wins over a header
        response = self.send("post", path, {**payload, "title": "Mine"}, headers=headers)
        self.assertEqual(loads(response.content)["reminder"]["title"], "Mine")

        # A bad template header is refused the same way /notify refuses it
        response = self.send("post", path, payload, headers={"X-Apprise-Template": "%zz"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(loads(response.content)["field"], "template")

    def test_answers_follow_accept(self):
        """Saving answers like /add: JSON when asked for, plain text otherwise."""
        form = encode_multipart(BOUNDARY, {"reminder": dumps(_DAILY)})
        response = self.client.post(
            f"/reminder/{self.key}/",
            data=form,
            content_type=f"multipart/form-data; boundary={BOUNDARY}",
            headers={"Accept": "text/plain"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content.decode(), "Successfully saved reminder")
        rid = response["X-Apprise-Reminder-ID"]
        self.assertEqual([event["id"] for event in self.stored()], [rid])

        # JSON callers get the reminder itself, with the same header
        path = f"/reminder/{self.key}/{rid}/"
        response = self.send("patch", path, {"title": "New"})
        self.assertEqual(loads(response.content)["reminder"]["title"], "New")
        self.assertEqual(response["X-Apprise-Reminder-ID"], rid)

        # Removing answers like /del, a 204 with no body, whatever was asked for
        response = self.client.delete(path, headers={"Accept": "text/plain"})
        self.assertEqual((response.status_code, response.content), (204, b""))


class ReminderValidationTests(ReminderTestCase):
    """Refuse reminder fields that cannot be used."""

    def assert_refused(self, changes, field):
        """Adding the reminder with these changes fails on ``field``."""
        response = self.add({**_DAILY, **changes})
        self.assertEqual(response.status_code, 400, changes)
        self.assertEqual(loads(response.content)["field"], field, changes)

    def test_times_may_leave_out_parts(self):
        """Dates and times are stored to the second, whatever parts were sent."""
        once = {**_DAILY, "when": {"tz": "Etc/UTC", "at": "2099-01-01 09"}, "start": None}
        self.assertEqual(loads(self.add(once).content)["reminder"]["when"]["at"], "2099-01-01T09:00:00")

        timed = {**_DAILY, "start": "2099-01-01", "until": "2099-02-01 17:30"}
        stored = loads(self.add(timed).content)["reminder"]
        self.assertEqual((stored["start"], stored["until"]), ("2099-01-01T00:00:00", "2099-02-01T17:30:00"))
        self.assertEqual(stored["next"], int(datetime(2099, 1, 1, 9, tzinfo=UTC).timestamp()))

        # A holiday is sent at its start's time of day, which may carry seconds
        holiday = {**_DAILY, "when": {"tz": "Etc/UTC", "holiday": _CHRISTMAS}, "start": "2098-12-25 9"}
        stored = loads(self.add(holiday).content)["reminder"]
        self.assertEqual(stored["start"], "2098-12-25T09:00:00")
        self.assertEqual(stored["next"], int(datetime(2098, 12, 25, 9, tzinfo=UTC).timestamp()))
        stored = loads(self.add({**holiday, "start": "2098-12-25 09:00:30"}).content)["reminder"]
        self.assertEqual(stored["next"], int(datetime(2098, 12, 25, 9, 0, 30, tzinfo=UTC).timestamp()))

    def test_holiday_start_may_be_a_time_of_day(self):
        """A holiday's start may be just a time of day, stored on the holiday's next date."""
        rule = {"country": "CA", "region": "NS", "name": "Remembrance Day"}
        holiday = {**_DAILY, "when": {"tz": "Etc/UTC", "holiday": rule}}
        for given, clock in (("10:45", "10:45:00"), ("10:45:30", "10:45:30")):
            stored = loads(self.add({**holiday, "start": given}).content)["reminder"]
            self.assertRegex(stored["start"], rf"^\d{{4}}-11-11T{clock}$")
            start = datetime.fromisoformat(stored["start"]).replace(tzinfo=UTC)
            self.assertEqual(stored["next"], int(start.timestamp()))

        # The same works in a preview
        response = self.client.get(
            f"/reminder/{self.key}/preview/?holiday=Remembrance+Day&country=CA&region=NS&tz=Etc/UTC&start=10:45",
            headers={"Accept": "application/json"},
        )
        self.assertEqual(time.gmtime(loads(response.content)["next"][0])[1:5], (11, 11, 10, 45))

    def test_holiday_start_uses_only_its_year(self):
        """A holiday's start sets the year it begins in; the holiday sets the month and day."""
        holiday = {**_DAILY, "when": {"tz": "Etc/UTC", "holiday": _CHRISTMAS}, "start": "2098-12-26 09:00"}
        stored = loads(self.add(holiday).content)["reminder"]
        self.assertEqual(stored["next"], int(datetime(2098, 12, 25, 9, tzinfo=UTC).timestamp()))

        # An end in the start's year is fine, even before the start's month and day
        self.assertEqual(self.add({**holiday, "until": "2098-12-25 23:00"}).status_code, 200)

        # An end in an earlier year is not
        response = self.add({**holiday, "until": "2097-12-31"})
        self.assertEqual(loads(response.content)["field"], "until")

    def test_end_date_that_leaves_nothing_is_named(self):
        """When only the end date stops every send, the warning names that field."""
        # Mondays only, from a Thursday to the Saturday after it
        mondays = {**_DAILY, "when": {"tz": "Etc/UTC", "cron": "0 0 9 * * Mon"}, "start": "2099-01-01"}
        response = self.add({**mondays, "until": "2099-01-03"})
        self.assertEqual(response.status_code, 202)
        self.assertEqual(loads(response.content)["field"], "until")

        query = "cron=0+0+9+*+*+Mon&tz=Etc/UTC&start=2099-01-01"
        json_only = {"Accept": "application/json"}
        response = self.client.get(f"/reminder/{self.key}/preview/?{query}&until=2099-01-03", headers=json_only)
        self.assertEqual(response.status_code, 202)
        self.assertEqual(loads(response.content)["field"], "until")

        # A rule or holiday that falls on no date is refused, and blamed on its time
        for never in (
            "every=months&months=2&at=2099-01-30T09:00:00&until=2100-01-01",
            "holiday=Not+A+Holiday&country=CA",
        ):
            response = self.client.get(f"/reminder/{self.key}/preview/?{never}&tz=Etc/UTC", headers=json_only)
            self.assertEqual(response.status_code, 400)
            self.assertEqual(loads(response.content)["field"], "when")

    def test_an_unknown_holiday_is_refused_whatever_else_stops_it(self):
        """A past end date does not hide a misspelled name, while a real holiday is saved with a warning."""
        for name, status, field in (("Not A Holiday", 400, "when"), (_CHRISTMAS["name"], 202, "until")):
            holiday = {**_CHRISTMAS, "name": name}
            with self.subTest(name=name):
                response = self.add({**_DAILY, "when": {"holiday": holiday}, "until": "2000-01-01"})
                self.assertEqual((response.status_code, loads(response.content)["field"]), (status, field))
                response = self.client.get(
                    f"/reminder/{self.key}/preview/",
                    {"holiday": name, "country": _CHRISTMAS["country"], "until": "2000-01-01"},
                    headers={"Accept": "application/json"},
                )
                self.assertEqual((response.status_code, loads(response.content)["field"]), (status, field))

    def test_end_before_start_is_refused(self):
        """An end before the start is refused, whether the start is its own field or the rule's time."""
        weekly = {"tz": "Etc/UTC", "at": "2099-01-01 09:00", "every": {"unit": "weeks"}}
        for payload in (
            {**_DAILY, "when": weekly, "until": "2098-12-31"},
            {**_DAILY, "start": "2099-01-01", "until": "2098-01-01"},
        ):
            response = self.add(payload)
            self.assertEqual(response.status_code, 400)
            content = loads(response.content)
            self.assertEqual((content["field"], content["error"]), ("until", "The end date is before the start"))

        # The same end as the start is fine
        self.assertEqual(self.add({**_DAILY, "start": "2099-01-01", "until": "2099-01-01 09:00"}).status_code, 200)

        # Times with their own UTC offsets are compared as moments, not as text
        later = {**_DAILY, "start": "2099-01-01T10:00:00+14:00", "until": "2099-01-01T09:00:00-12:00"}
        self.assertEqual(self.add(later).status_code, 200)
        earlier = {**_DAILY, "start": "2099-01-01T09:00:00-12:00", "until": "2099-01-01T10:00:00+14:00"}
        self.assertEqual(loads(self.add(earlier).content)["field"], "until")

        # A holiday counts from the start of its start's year in its own
        # timezone, where this start is still New Year's Eve of 2098
        holiday = {
            **_DAILY,
            "when": {"tz": "Etc/UTC", "holiday": _CHRISTMAS},
            "start": "2099-01-01T02:00:00+05:00",
            "until": "2098-12-31T23:00:00",
        }
        self.assertEqual(self.add(holiday).status_code, 200)

    def test_passed_times_are_kept_but_not_sent(self):
        """A one-off in the past, or a repeating reminder past its end date, is saved but never sent."""
        starting_now = {"tz": "Etc/UTC", "every": {"unit": "days"}}
        for payload in (
            {**_DAILY, "when": {"tz": "Etc/UTC", "at": "2000-01-01T09:00:00"}},
            {**_DAILY, "until": "2000-01-01T00:00:00"},
            # Starting now with an end already passed is not an end before its start
            {**_DAILY, "when": starting_now, "until": "2000-01-01T00:00:00"},
        ):
            response = self.add(payload)
            self.assertEqual(response.status_code, 202)
            self.assertIsNone(loads(response.content)["reminder"]["next"])

        # The one-off reads as skipped
        self.assertEqual([(event["last"] or {}).get("reason") for event in self.stored()], ["late", None, None])

        # The preview lists nothing for them, without an error
        json_only = {"Accept": "application/json"}
        for query in ("at=2000-01-01T09:00:00&tz=Etc/UTC", "cron=0+0+9&tz=Etc/UTC&until=2000-01-01"):
            response = self.client.get(f"/reminder/{self.key}/preview/?{query}", headers=json_only)
            self.assertEqual(response.status_code, 202)
            self.assertEqual(loads(response.content)["next"], [])

        # Moved to the future, a passed one-off is sent again
        rid = loads(self.add({**_DAILY, "when": {"tz": "Etc/UTC", "at": "2000-01-01T09:00:00"}}).content)["reminder"]
        changed = self.send("patch", f"/reminder/{self.key}/{rid['id']}/", {"when": {"at": "2099-01-01T09:00:00"}})
        self.assertGreater(loads(changed.content)["reminder"]["next"], time.time())

    def test_a_reminder_with_nothing_to_send_is_saved_with_a_warning(self):
        """It is answered with a 202 naming the cause, by the preview too, and is sent once put right."""
        ends = {"tz": "Etc/UTC", "cron": "0 0 9 * * Mon"}
        for fields, query, field, reason in (
            ({"when": {"tz": "Etc/UTC", "at": "2000-01-01 09:00"}}, "at=2000-01-01+09:00", "when", "This time has"),
            ({"until": "2000-01-01"}, "cron=0+0+9&until=2000-01-01", "until", "The end date has"),
            (
                {"when": ends, "start": "2099-01-01", "until": "2099-01-03"},
                "cron=0+0+9+*+*+Mon&start=2099-01-01&until=2099-01-03",
                "until",
                "Nothing would be sent before",
            ),
            (
                {"when": {"tz": "Etc/UTC", "at": "9999-12-31 23:59", "drift": 60}},
                "at=9999-12-31+23:59&drift=60",
                "when",
                "This reminder would never",
            ),
            # Its end date is not the reason
            (
                {"when": {"tz": "Etc/UTC", "at": "9999-12-31 23:59", "drift": 60}, "until": "9999-12-31 23:59"},
                "at=9999-12-31+23:59&drift=60&until=9999-12-31+23:59",
                "when",
                "This reminder would never",
            ),
        ):
            with self.subTest(fields=fields):
                response = self.add({**_DAILY, **fields})
                self.assertEqual(response.status_code, 202, response.content)
                answer = loads(response.content)
                self.assertEqual((answer["reminder"]["next"], answer["field"]), (None, field))
                self.assertTrue(answer["warning"].startswith(reason), answer["warning"])

                preview = self.client.get(
                    f"/reminder/{self.key}/preview/?tz=Etc/UTC&{query}", headers={"Accept": "application/json"}
                )
                self.assertEqual(preview.status_code, 202, preview.content)
                self.assertEqual(
                    loads(preview.content), {"next": [], "warning": answer["warning"], "field": answer["field"]}
                )

                # A caller asking for text gets the reason as well
                path = f"/reminder/{self.key}/{answer['reminder']['id']}/"
                response = self.client.patch(
                    path, dumps({"name": "x"}), content_type="application/json", headers={"Accept": "text/plain"}
                )
                self.assertEqual(response.status_code, 202)
                self.assertEqual(response.content.decode(), f"Successfully saved reminder\n{answer['warning']}")

                later = {"when": _DAILY["when"], "start": None, "until": None}
                response = self.send("patch", path, later)
                self.assertEqual(response.status_code, 200, response.content)
                self.assertNotIn("warning", loads(response.content))
                self.assertGreater(loads(response.content)["reminder"]["next"], time.time())

    def test_a_sent_reminder_changed_later_has_no_warning(self):
        """One that was sent did what it was for, so changing its name is a plain 200."""
        rid = loads(self.add({**_DAILY, "when": {"tz": "Etc/UTC", "at": "2099-01-01"}}).content)["reminder"]["id"]
        path = ConfigCache.reminder_path(self.key)
        with ConfigCache.reminder_guard():
            events = ConfigCache.read_reminders(path)
            events[0].update({"runs": 1, "next": None})
            ConfigCache.write_reminders(path, events)

        self.assertEqual(self.send("patch", f"/reminder/{self.key}/{rid}/", {"name": "x"}).status_code, 200)

    def test_repeating_rule_without_a_start_counts_from_now(self):
        """An every rule with no time starts at its start, or else the minute it is saved."""
        every = {**_DAILY, "when": {"tz": "Etc/UTC", "every": {"unit": "days"}}}
        before = int(time.time())
        stored = loads(self.add(every).content)["reminder"]
        anchor = datetime.fromisoformat(stored["when"]["at"]).replace(tzinfo=UTC).timestamp()
        self.assertLessEqual(abs(anchor - before), 65)
        self.assertEqual(datetime.fromisoformat(stored["when"]["at"]).second, 0)

        stored = loads(self.add({**every, "start": "2099-03-04 05:06"}).content)["reminder"]
        self.assertEqual(stored["when"]["at"], "2099-03-04T05:06:00")

    def test_invalid_fields(self):
        """Each unusable value names the field it is in."""
        for changes, field in (
            ({"name": 5}, "name"),
            ({"name": "x" * 101}, "name"),
            ({"template": "token=abc"}, "template"),
            ({"template": {"bad name!": "abc"}}, "template"),
            ({"title": 5}, "title"),
            ({"title": "x" * 251}, "title"),
            ({"body": " "}, "body"),
            ({"body": "x" * 32769}, "body"),
            ({"tag": "a," * 501}, "tag"),
            ({"when": {"cron": "0 " * 128}}, "when"),
            ({"type": "loud"}, "type"),
            ({"type": ["info"]}, "type"),
            ({"format": "fancy"}, "format"),
            ({"format": 5}, "format"),
            ({"tag": "bad tag!"}, "tag"),
            ({"tag": ["ok", 5]}, "tag"),
            ({"tag": 5}, "tag"),
            ({"enabled": "yes"}, "enabled"),
            ({"when": "tomorrow"}, "when"),
            ({"when": {"at": "2099-01-01T00:00:00", "cron": "0 0 9"}}, "when"),
            ({"when": {"tz": "Mars/Base"}}, "when"),
            ({"when": {"corn": "0 0 9"}}, "when"),
            ({"when": {"cron": " "}}, "when"),
            ({"when": {"cron": 5}}, "when"),
            ({"when": {"cron": "0 0 9", "isc": "yes"}}, "when"),
            ({"when": {"cron": "0 0 9", "tz": "Mars/Base"}}, "when"),
            # A name too long to be real is refused before it is looked up
            ({"when": {"cron": "0 0 9", "tz": "a/" * 246 + "b"}}, "when"),
            ({"when": {"at": "soon"}}, "when"),
            ({"when": {"cron": "garbage"}}, "when"),
            ({"when": {"holiday": "Christmas Day"}}, "when"),
            ({"when": {"holiday": _CHRISTMAS, "cron": "0 0 9"}}, "when"),
            ({"when": {"holiday": {**_CHRISTMAS, "name": None}}}, "when"),
            ({"when": {"holiday": {**_CHRISTMAS, "region": 5}}}, "when"),
            ({"when": {"holiday": {**_CHRISTMAS, "country": "ZZ"}}}, "when"),
            ({"when": {"holiday": {**_CHRISTMAS, "region": "ZZ"}}}, "when"),
            ({"when": {"holiday": {**_CHRISTMAS, "name": "Not A Holiday"}}}, "when"),
            ({"until": 5}, "until"),
            ({"until": "later"}, "until"),
            ({"start": "later"}, "start"),
            # A time of day alone only suits a holiday, and must exist
            ({"start": "09:00"}, "start"),
            ({"when": {"holiday": _CHRISTMAS}, "start": "25:00"}, "start"),
            ({"count": True}, "count"),
            ({"count": "2"}, "count"),
            ({"count": 0}, "count"),
            ({"count": 1000001}, "count"),
            ({"skip": [253402300800]}, "skip"),
            ({"template": {f"t{index}": "x" for index in range(257)}}, "template"),
            ({"when": {"cron": "0 0 9", "every": {"unit": "days"}}}, "when"),
            ({"when": {"at": "2099-01-01T09:00:00", "every": "daily"}}, "when"),
            ({"when": {"at": "2099-01-01T09:00:00", "every": {"unit": "fortnights"}}}, "when"),
            ({"when": {"at": "2099-01-01T09:00:00", "every": {"unit": "days", "interval": 0}}}, "when"),
            ({"when": {"at": "2099-01-01T09:00:00", "every": {"unit": "days", "interval": 1000}}}, "when"),
            ({"when": {"at": "2099-01-01T09:00:00", "every": {"unit": "days", "interval": True}}}, "when"),
            ({"when": {"at": "2099-01-01T09:00:00", "every": {"unit": "days", "months": [13]}}}, "when"),
            ({"when": {"at": "2099-01-01T09:00:00", "every": {"unit": "days", "months": "Jan"}}}, "when"),
            ({"when": {"at": "2099-01-01T09:00:00", "every": {"unit": "years", "months": [1]}}}, "when"),
            ({"when": {"at": "2099-01-01T09:00:00", "every": {"unit": "days", "days": ["Funday"]}}}, "when"),
            ({"when": {"at": "2099-01-01T09:00:00", "every": {"unit": "days", "days": "Mon"}}}, "when"),
            ({"when": {"at": "2099-01-01T09:00:00", "every": {"unit": "months", "days": ["Mon"]}}}, "when"),
            ({"skip": "soon"}, "skip"),
            ({"skip": [True]}, "skip"),
            ({"skip": ["4102444800"]}, "skip"),
            ({"skip": list(range(201))}, "skip"),
        ):
            self.assert_refused(changes, field)

    def test_oversized_reminders_are_refused(self):
        """A reminder whose saved form would be too large is refused, even when each field fits."""
        template = {f"t{index}": "x" * 1024 for index in range(256)}
        response = self.add({**_DAILY, "template": template})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(loads(response.content)["error"], "The reminder is too large to save")

        rid = loads(self.add().content)["reminder"]["id"]
        response = self.send("patch", f"/reminder/{self.key}/{rid}/", {"template": template})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(len(self.stored()), 1)

    def test_skipping_the_last_time_is_refused(self):
        """A repeating reminder cannot skip the only time it has left before its end date."""
        first = loads(self.add().content)["reminder"]["next"]
        until = datetime.fromtimestamp(first + 3600, UTC).strftime("%Y-%m-%d %H:%M")
        event = loads(self.add({**_DAILY, "until": until}).content)["reminder"]
        path = f"/reminder/{self.key}/{event['id']}/"
        response = self.send("patch", path, {"skip": [event["next"]]})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(loads(response.content)["field"], "until")
        self.assertEqual(self.stored()[1]["next"], event["next"])

    def test_values_are_tidied(self):
        """Lists of tags, empty formats and crontab layouts are stored plainly."""
        self.assertTrue(ConfigCache.put(self.key, "json://localhost\nops=json://localhost", "text"))
        event = loads(
            self.add(
                {
                    **_DAILY,
                    "tag": ["ops", "qa"],
                    "format": " ",
                    "when": {"cron": " 0 9 * * * ", "isc": True},
                    "count": 2,
                    "skip": [4102444800, 1000, 4102444800],
                }
            ).content
        )["reminder"]
        self.assertEqual(event["tag"], "ops, qa")
        self.assertIsNone(event["format"])
        self.assertEqual(event["when"], {"tz": settings.TIME_ZONE, "cron": "0 9 * * *", "isc": True})
        self.assertEqual(event["count"], 2)
        # Skipped times that have passed are dropped, and the rest kept once
        self.assertEqual(event["skip"], [4102444800])

        # A tag with nothing in it is the same as no tag
        self.assertIsNone(loads(self.add({**_DAILY, "tag": ","}).content)["reminder"]["tag"])

        rule = {"country": " ca ", "region": " ON ", "name": "Christmas Day"}
        event = loads(self.add({**_DAILY, "when": {"tz": "America/Toronto", "holiday": rule}}).content)["reminder"]
        self.assertEqual(event["when"]["holiday"], {**_CHRISTMAS, "region": "ON"})
        self.assertGreater(event["next"], time.time())

        # A repeating rule keeps only the limits that leave something out
        every = {"unit": "days", "days": ["Wed", "Mon", "Wed"], "months": list(range(1, 13)), "interval": None}
        event = loads(self.add({**_DAILY, "when": {"at": "2026-01-05T09:00:00", "every": every}}).content)["reminder"]
        self.assertEqual(event["when"]["every"], {"interval": 1, "unit": "days", "days": ["Mon", "Wed"]})

        # Weeks keep every day when all are chosen, as no days means the start's weekday
        every = {"unit": "weeks", "days": list(REMINDER_DAYS)}
        event = loads(self.add({**_DAILY, "when": {"at": "2026-01-05T09:00:00", "every": every}}).content)["reminder"]
        self.assertEqual(event["when"]["every"]["days"], list(REMINDER_DAYS))
        self.assertGreater(event["next"], time.time())

        # Without a region the whole country's holidays are used
        rule = {**_CHRISTMAS, "region": None}
        event = loads(self.add({**_DAILY, "when": {"holiday": rule}}).content)["reminder"]
        self.assertEqual(event["when"]["holiday"], _CHRISTMAS)


class ReminderTestSendTests(ReminderTestCase):
    """Send a reminder on demand."""

    def test_send_now(self):
        """A test send goes out, and is answered, the same way as /notify."""
        event = loads(self.add({**_DAILY, "template": {"room": "ops"}}).content)["reminder"]
        path = f"/reminder/{self.key}/{event['id']}/test/"

        cache = runtime_views.ConfigCache
        with (
            patch.object(apprise.Apprise, "notify", return_value=notify_result()) as notify,
            patch.object(cache, "reminder_config", wraps=cache.reminder_config) as read,
        ):
            response = self.send("post", path)
            body = loads(b"".join(response.streaming_content))

        self.assertEqual(response.status_code, 200)
        # The configuration is read once, for both the send and its log times
        self.assertEqual(read.call_count, 1)
        self.assertEqual(body["error"], None)
        self.assertIn("details", body)
        self.assertEqual(notify.call_args.kwargs["template"], {"room": "ops"})
        # The schedule is not changed by a test send
        self.assertEqual(self.shown(), [event])

        # Without JSON, the answer is plain text, as from /notify
        with patch.object(apprise.Apprise, "notify", return_value=notify_result(success=False)):
            response = self.client.post(path, headers={"Accept": "text/plain"})
            b"".join(response.streaming_content)

        self.assertEqual(response.status_code, 424)
        self.assertTrue(response["Content-Type"].startswith("text/plain"))

        missing = f"/reminder/{self.key}/{'0' * 32}/test/"
        self.assertEqual(self.send("post", missing).status_code, 404)

    def test_send_now_to_its_own_urls_skips_the_configuration(self):
        """A reminder sent only to its own URLs never reads the configuration."""
        event = loads(self.add({**_DAILY, "urls": ["json://one.example"]}).content)["reminder"]

        cache = runtime_views.ConfigCache
        with (
            patch.object(apprise.Apprise, "notify", return_value=notify_result()),
            patch.object(cache, "reminder_config", wraps=cache.reminder_config) as read,
        ):
            response = self.send("post", f"/reminder/{self.key}/{event['id']}/test/")
            b"".join(response.streaming_content)

        self.assertEqual(response.status_code, 200)
        read.assert_not_called()

    def test_send_now_with_a_live_log(self):
        """A test send can stream each service's log and the result, like /notify."""
        event = loads(self.add().content)["reminder"]
        path = f"/reminder/{self.key}/{event['id']}/test/"

        with patch.object(apprise.Apprise, "notify", return_value=notify_result()) as notify:
            response = self.client.post(path, headers={"Accept": "text/event-stream"})
            body = b"".join(response.streaming_content).decode()

        self.assertTrue(response["Content-Type"].startswith("text/event-stream"))
        self.assertIn("event: result", body)
        self.assertIn('"status": "SUCCESS"', body)
        self.assertEqual(notify.call_args.args[0], "Time to meet")
        self.assertEqual(self.shown(), [event])

        # Nothing it could send through
        with patch("api.scheduler.prepare_send", return_value=None):
            self.assertEqual(self.client.post(path + "?stream=1").status_code, 424)

        # No room for another live stream
        with patch("api.views._STREAM_MANAGER.try_admit", return_value=False):
            response = self.client.post(path + "?stream=1")

        self.assertEqual(response.status_code, 503)
        self.assertIn("Retry-After", response)


class ReminderPreviewTests(ReminderTestCase):
    """Preview upcoming times without saving."""

    def preview(self, query):
        """Return the preview response for a query string."""
        return self.client.get(f"/reminder/{self.key}/preview/?{query}", headers={"Accept": "application/json"})

    def test_preview_lists_upcoming_times(self):
        """A cron lists its next runs, and a one-off that has passed lists nothing."""
        times = loads(self.preview("cron=0+0+9&tz=Etc/UTC&limit=3").content)["next"]
        self.assertEqual(len(times), 3)
        self.assertEqual(times[1] - times[0], 86400)

        times = loads(self.preview("cron=0+9+*+*+*&isc=yes&count=2").content)["next"]
        self.assertEqual(len(times), 2)

        self.assertEqual(loads(self.preview("at=2000-01-01T00:00:00").content)["next"], [])
        self.assertEqual(len(loads(self.preview("at=2099-01-01T00:00:00").content)["next"]), 1)

        query = "at=2026-01-05T09:00:00&tz=Etc/UTC&every=weeks&interval=2&days=Mon,Wed&months=1,2,3,4,5,6,7,8,9,10,11"
        times = loads(self.preview(query + "&limit=4").content)["next"]
        self.assertEqual(len(times), 4)
        self.assertTrue(all(time.gmtime(due).tm_wday in (0, 2) and time.gmtime(due).tm_mon != 12 for due in times))
        self.assertEqual(self.preview("at=2026-01-05T09:00:00&every=days&interval=two").status_code, 400)

        query = "holiday=Christmas+Day&country=CA&region=ON&tz=Etc/UTC&start=2026-01-01T09:00:00&limit=2"
        times = loads(self.preview(query).content)["next"]
        self.assertEqual(len(times), 2)
        self.assertEqual(time.gmtime(times[0])[1:4], (12, 25, 9))
        self.assertEqual(self.preview("holiday=Christmas+Day&country=ZZ").status_code, 400)

    def test_preview_suggests_a_time_when_the_schedule_is_omitted(self):
        """Without a schedule, preview shows a one-off at the next start, in the asked or server timezone."""
        # 15:50 UTC is 10:50 in New York, 21:20 in Kolkata, and 00:50 the next day in Tokyo
        moment = datetime(2026, 11, 27, 15, 50, tzinfo=UTC).timestamp()

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime.fromtimestamp(moment, tz)

        with patch("api.views.datetime", Clock):
            new_york = loads(self.preview("tz=America/New_York").content)
            kolkata = loads(self.preview("tz=Asia/Kolkata").content)
            with override_settings(TIME_ZONE="Asia/Tokyo"):
                default = loads(self.preview("").content)
                # A blank timezone is the same as none
                self.assertEqual(loads(self.preview("tz=&at=").content), default)

        # 11:00 is only 10 minutes away, so it starts at 12:00 in New York,
        # and at 02:00 in Tokyo: the same moment
        noon = int(datetime(2026, 11, 27, 17, tzinfo=UTC).timestamp())
        self.assertEqual(new_york, {"next": [noon]})
        self.assertEqual(default, {"next": [noon]})
        # Kolkata's clock is half an hour off: 21:20 there starts at 22:00
        self.assertEqual(kolkata, {"next": [int(datetime(2026, 11, 27, 16, 30, tzinfo=UTC).timestamp())]})

        # A blank limit lists the default number of times
        self.assertEqual(len(loads(self.preview("cron=0+0+9&limit=+").content)["next"]), 5)

    @override_settings(TIME_ZONE="Asia/Tokyo")
    def test_a_reminder_with_only_a_body_starts_on_the_next_hour(self):
        """A new reminder without a schedule is sent once, at the next start in its timezone."""
        # 15:50 UTC is 00:50 the next day in Tokyo, so 01:00 is too soon
        moment = datetime(2026, 11, 27, 15, 50, tzinfo=UTC).timestamp()
        with patch("api.views.time.time", return_value=moment):
            added = [
                loads(self.add({"body": "Remember this", **fields}).content)["reminder"]
                for fields in ({}, {"when": None}, {"when": {}}, {"when": {"tz": "Etc/UTC", "at": None}})
            ]

        self.assertEqual(
            [reminder["when"] for reminder in added],
            [{"tz": "Asia/Tokyo", "at": "2026-11-28T02:00:00"}] * 3 + [{"tz": "Etc/UTC", "at": "2026-11-27T17:00:00"}],
        )
        due = int(datetime(2026, 11, 27, 17, tzinfo=UTC).timestamp())
        self.assertEqual({reminder["next"] for reminder in added}, {due})
        self.assertEqual([reminder["start"] for reminder in added], [None] * 4)

        # Anything else in "when" is still a schedule that must be whole
        for when in ({"tz": "Etc/UTC", "drift": 60}, {"isc": True}, {"every": {"unit": "days"}, "cron": "0 0 9"}):
            response = self.add({"body": "Remember this", "when": when})
            self.assertEqual(loads(response.content)["field"], "when", when)

    def test_start_alone_sets_the_one_off_time(self):
        """A start without a schedule is the one-off's time, and is not kept as a start."""
        start = "2099-01-01 12:00"
        response = self.add({"body": "Remember this", "start": start, "when": {"tz": "America/Toronto"}})
        self.assertEqual(response.status_code, 200)
        reminder = loads(response.content)["reminder"]
        self.assertEqual(reminder["when"], {"tz": "America/Toronto", "at": "2099-01-01T12:00:00"})
        self.assertIsNone(reminder["start"])
        preview = loads(self.preview("tz=America/Toronto&start=2099-01-01T12:00:00").content)
        self.assertEqual(preview["next"], [reminder["next"]])

        # An unreadable start names the start
        self.assertEqual(loads(self.add({"body": "Remember this", "start": "noon"}).content)["field"], "start")

    def test_a_change_still_needs_a_schedule(self):
        """Replacing or clearing a saved reminder's schedule does not pick a time for it."""
        rid = loads(self.add().content)["reminder"]["id"]
        path = f"/reminder/{self.key}/{rid}/"
        for method, payload in (
            ("put", {"body": "Remember this"}),
            ("put", {"body": "Remember this", "start": "2099-01-01T12:00:00"}),
            ("patch", {"when": None}),
            ("patch", {"when": {"tz": "Etc/UTC"}}),
        ):
            response = self.send(method, path, payload)
            self.assertEqual(response.status_code, 400, payload)
            self.assertEqual(loads(response.content)["field"], "when", payload)

        self.assertEqual(self.stored()[0]["when"], _DAILY["when"])

    def test_preview_refuses_bad_values(self):
        """Unusable query values name the field they are in."""
        for query, field in (
            ("cron=0+0+9&count=two", "count"),
            ("cron=0+0+9&limit=two", "limit"),
            ("cron=0+0+9&limit=0", "limit"),
            ("cron=0+0+9&limit=26", "limit"),
            ("tz=Mars/Base", "when"),
            ("cron=0+9+*+*+*&isc=maybe", "isc"),
        ):
            response = self.preview(query)
            self.assertEqual(response.status_code, 400, query)
            self.assertEqual(loads(response.content)["field"], field, query)

        # A cron that dateblock cannot read is refused too
        self.assertEqual(self.preview("cron=garbage").status_code, 400)

    def test_drift_is_checked_and_kept(self):
        """Drift is a whole number of seconds within what dateblock accepts."""
        times = loads(self.preview("cron=0+0+9&tz=Etc/UTC&drift=90&limit=1").content)["next"]
        self.assertEqual(times[0] % 86400, 9 * 3600 + 90)
        for drift in ("two", str(DRIFT_MIN - 1), str(DRIFT_MAX + 1)):
            response = self.preview(f"cron=0+0+9&drift={drift}")
            self.assertEqual(response.status_code, 400, drift)
            self.assertEqual(loads(response.content)["field"], "drift", drift)

        event = loads(self.add({**_DAILY, "when": {**_DAILY["when"], "drift": DRIFT_MAX}}).content)["reminder"]
        self.assertEqual(event["when"]["drift"], DRIFT_MAX)
        # No drift is the same as leaving it out
        event = loads(self.add({**_DAILY, "when": {**_DAILY["when"], "drift": 0}}).content)["reminder"]
        self.assertNotIn("drift", event["when"])
        for drift in (True, "90", 1.5):
            response = self.add({**_DAILY, "when": {**_DAILY["when"], "drift": drift}})
            self.assertEqual(loads(response.content)["field"], "drift", drift)

        # A negative drift sends each time early, down to dateblock's DRIFT_MIN
        event = loads(self.add({**_DAILY, "when": {**_DAILY["when"], "drift": DRIFT_MIN}}).content)["reminder"]
        self.assertEqual(event["when"]["drift"], DRIFT_MIN)
        event = loads(self.add({**_DAILY, "when": {**_DAILY["when"], "drift": -3600}}).content)["reminder"]
        times = loads(self.preview("cron=0+0+9&tz=Etc/UTC&drift=-3600&limit=1").content)["next"]
        self.assertEqual(event["when"]["drift"], -3600)
        self.assertEqual(times[0] % 86400, 8 * 3600)


class ReminderSeriesTests(ReminderTestCase):
    """Change or skip one time of a repeating reminder."""

    def stand_in(self, repeating, at, **changes):
        """Add a one-off in place of the time ``at`` of ``repeating``, returning the response."""
        payload = {
            **_DAILY,
            "name": "Moved",
            "when": {"tz": "Etc/UTC", "at": "2099-01-01T10:00:00"},
            "series": repeating["id"],
            "occurrence": at,
        }
        return self.add({**payload, **changes})

    def test_one_off_and_repeating_switch_back_and_forth(self):
        """Saving a one-off as repeating, and back again, changes only its schedule."""
        once = {**_DAILY, "when": {"tz": "Etc/UTC", "at": "2099-01-01 09:00"}}
        event = loads(self.add(once).content)["reminder"]
        path = f"/reminder/{self.key}/{event['id']}/"

        repeating = {**once, "when": {**once["when"], "every": {"unit": "days", "interval": 2}}}
        changed = loads(self.send("put", path, repeating).content)["reminder"]
        self.assertEqual(changed["when"]["every"], {"interval": 2, "unit": "days"})
        self.assertEqual(changed["next"], event["next"])

        changed = loads(self.send("put", path, once).content)["reminder"]
        self.assertNotIn("every", changed["when"])
        self.assertEqual((changed["id"], changed["next"], changed["body"]), (event["id"], event["next"], event["body"]))

    def test_stand_ins_do_not_count_toward_the_skip_limit(self):
        """A series at the skip limit stays editable after one of its times is replaced."""
        series = loads(self.add().content)["reminder"]
        path = f"/reminder/{self.key}/{series['id']}/"
        # The most skipped times a caller may set, none of them its next time
        skips = [series["next"] + day * 86400 for day in range(1, 201)]
        self.assertEqual(self.send("patch", path, {"skip": skips}).status_code, 200)

        # Replacing its next time adds a 201st skipped time
        self.assertEqual(self.stand_in(series, series["next"]).status_code, 200)
        saved = loads(self.client.get(path).content)["reminder"]
        self.assertEqual(len(saved["skip"]), 201)

        # Still changes, and saves back whole, as it was read
        self.assertEqual(self.send("patch", path, {"enabled": False}).status_code, 200)
        whole = {name: saved[name] for name in ("name", "body", "when", "skip")}
        self.assertEqual(self.send("put", path, whole).status_code, 200)
        self.assertIn(series["next"], self.stored()[0]["skip"])

        # A caller still cannot set more than the limit of their own
        response = self.send("patch", path, {"skip": [*skips, series["next"] + 300 * 86400]})
        self.assertEqual(loads(response.content)["field"], "skip")
        response = self.send("post", f"{path}skip/", {"occurrence": series["next"] + 300 * 86400})
        self.assertEqual(loads(response.content)["field"], "skip")

        # With one fewer of their own, one more can be skipped
        self.assertEqual(self.send("patch", path, {"skip": skips[1:]}).status_code, 200)
        response = self.send("post", f"{path}skip/", {"occurrence": skips[0]})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(loads(response.content)["reminder"]["skip"], saved["skip"])

    def test_occurrence_past_the_last_date_is_refused(self):
        """A replaced time too far off to be a date is refused, not an error."""
        series = loads(self.add().content)["reminder"]
        for at in (253402300800, 2**63, 10**20):
            response = self.stand_in(series, at)
            self.assertEqual(response.status_code, 400, at)
            self.assertEqual(loads(response.content)["field"], "occurrence")

    def test_stand_in_made_repeating_stands_alone(self):
        """A one-off that replaced one time stops being part of its series once it repeats."""
        series = loads(self.add().content)["reminder"]
        first = series["next"]
        stand_in = loads(self.stand_in(series, first).content)["reminder"]
        path = f"/reminder/{self.key}/{stand_in['id']}/"
        weekly = {"tz": "Etc/UTC", "at": "2099-01-01 10:00", "every": {"unit": "weeks"}}
        repeating = {**_DAILY, "name": "Moved", "when": weekly}
        changed = loads(self.send("put", path, repeating).content)["reminder"]
        self.assertNotIn("series", changed)
        self.assertNotIn("occurrence", changed)

        # The series still skips the time it replaced, even when saved again with it
        stored = {event["id"]: event for event in self.stored()}
        self.assertEqual(stored[series["id"]]["skip"], [first])
        path = f"/reminder/{self.key}/{series['id']}/"
        saved = loads(self.send("put", path, {**_DAILY, "skip": [first]}).content)["reminder"]
        self.assertEqual(saved["skip"], [first])

        # Removing the series leaves it in place
        self.assertEqual(self.client.delete(path).status_code, 204)
        self.assertEqual([event["id"] for event in self.stored()], [stand_in["id"]])

    def test_one_time_is_replaced(self):
        """The replaced time is skipped, and the one-off names its series."""
        series = loads(self.add().content)["reminder"]
        first = series["next"]
        response = self.stand_in(series, first)
        self.assertEqual(response.status_code, 200)
        stand_in = loads(response.content)["reminder"]
        self.assertEqual((stand_in["series"], stand_in["occurrence"]), (series["id"], first))

        stored = {event["id"]: event for event in self.stored()}
        self.assertEqual(stored[series["id"]]["skip"], [first])
        self.assertEqual(stored[series["id"]]["next"], first + 86400)

        # Replacing the whole skip list still keeps the replaced time skipped
        path = f"/reminder/{self.key}/{series['id']}/"
        changed = loads(self.send("patch", path, {"skip": [first + 86400]}).content)["reminder"]
        self.assertEqual(changed["skip"], [first, first + 86400])
        self.assertEqual(changed["next"], first + 86400 * 2)

        # Removing the series also removes what stands in for its times
        other = loads(self.add().content)["reminder"]
        self.assertEqual(self.send("delete", path).status_code, 204)
        self.assertEqual([event["id"] for event in self.stored()], [other["id"]])

    def test_an_expired_replacement_keeps_the_time(self):
        """A one-off with nothing left to send is refused, and the series still sends that time."""
        series = loads(self.add().content)["reminder"]
        now = int(time.time())
        gone = {"tz": "Etc/UTC", "at": datetime.fromtimestamp(now - 7200, UTC).strftime("%Y-%m-%dT%H:%M:%S")}
        for nudges in ([], [{"offset": 3600}]):
            response = self.stand_in(series, series["next"], when=gone, nudges=nudges)
            self.assertEqual(response.status_code, 400)
            self.assertEqual(loads(response.content)["field"], "when")
            self.assertEqual([(event["next"], event["skip"]) for event in self.stored()], [(series["next"], [])])

        # A nudge still to come is something to send
        response = self.stand_in(series, series["next"], when=gone, nudges=[{"offset": 86400}])
        self.assertLess(response.status_code, 300)
        self.assertEqual(self.stored()[0]["skip"], [series["next"]])

    @override_settings(APPRISE_REMINDER_GRACE=60)
    def test_a_replacement_that_expires_while_waiting_keeps_the_time(self):
        """One overdue by more than the grace time once the lock is held is refused; within it, it is saved."""
        series = loads(self.add().content)["reminder"]
        started = int(time.time())
        soon = {
            "tz": "Etc/UTC",
            "at": datetime.fromtimestamp(started + 10, UTC).strftime("%Y-%m-%dT%H:%M:%S"),
        }
        hold = runtime_views.hold_reminder_lock
        for waited, status, skip in ((71, 400, []), (70, 200, [series["next"]])):
            clock = [started]

            @contextmanager
            def slow_lock(clock=clock, waited=waited):
                """Take the lock only after waiting for it."""
                with hold():
                    clock[0] += waited
                    yield

            with (
                patch("api.views.time.time", side_effect=lambda clock=clock: clock[0]),
                patch("api.views.hold_reminder_lock", slow_lock),
            ):
                response = self.stand_in(series, series["next"], when=soon, nudges=[])

            self.assertEqual(response.status_code, status, waited)
            self.assertEqual(self.stored()[0]["skip"], skip, waited)

    def test_repeating_rule_times_can_be_replaced(self):
        """A reminder that repeats with an ``every`` rule can have one time replaced."""
        weekly = {"tz": "Etc/UTC", "at": "2026-01-05T09:00:00", "every": {"unit": "weeks"}}
        series = loads(self.add({**_DAILY, "when": weekly}).content)["reminder"]
        response = self.stand_in(series, series["next"])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.stored()[0]["next"], series["next"] + 7 * 86400)

    def test_stand_in_keeps_the_series_attachments(self):
        """A one-off standing in for a time may keep the series' stored files."""
        stored = {"file": "f" * 64, "filename": "notes.txt", "size": 1}
        series = loads(self.add().content)["reminder"]
        path = ConfigCache.reminder_path(self.key)
        self.assertTrue(ConfigCache.write_reminders(path, [{**series, "attach": [stored]}]))

        # A file no longer in the store, such as one pruned meanwhile, cannot be kept
        response = self.stand_in(series, series["next"], attach=[{"file": "f" * 64}])
        self.assertEqual(response.status_code, 400)
        self.assertEqual(loads(response.content)["field"], "attach")

        stored_path = ConfigCache.reminder_file_path("f" * 64)
        os.makedirs(os.path.dirname(stored_path), exist_ok=True)
        with open(stored_path, "w") as handle:
            handle.write("x")

        # Removing the configuration afterwards removes the file too, once nothing uses it.
        response = self.stand_in(series, series["next"], attach=[{"file": "f" * 64}])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(loads(response.content)["reminder"]["attach"], [stored])

    def test_unusable_replacements_are_refused(self):
        """Unknown series, one-off series and times the series is not due name the field."""
        series = loads(self.add().content)["reminder"]
        once = loads(self.add({**_DAILY, "when": {"at": "2099-01-01T10:00:00"}}).content)["reminder"]
        first = series["next"]
        weekly = {"at": "2099-01-01T10:00:00", "every": {"unit": "weeks"}}
        for changes, field in (
            ({"when": weekly}, "series"),
            ({"series": "0" * 32}, "series"),
            ({"series": once["id"]}, "series"),
            ({"series": 5}, "series"),
            ({"when": {"cron": "0 0 10"}}, "series"),
            ({"occurrence": None}, "occurrence"),
            ({"occurrence": True}, "occurrence"),
            ({"occurrence": 1000}, "occurrence"),
            ({"occurrence": first + 60}, "occurrence"),
        ):
            response = self.stand_in(series, first, **changes)
            self.assertEqual(response.status_code, 400, changes)
            self.assertEqual(loads(response.content)["field"], field, changes)

        # A time without the series it belongs to is refused too
        response = self.add({**_DAILY, "when": {"at": "2099-01-01T10:00:00"}, "occurrence": first})
        self.assertEqual(loads(response.content)["field"], "series")

        # A series whose saved time cannot be read cannot be matched
        path = ConfigCache.reminder_path(self.key)
        self.assertTrue(ConfigCache.write_reminders(path, [{**series, "when": {"cron": "garbage"}}]))
        self.assertEqual(loads(self.stand_in(series, first).content)["field"], "occurrence")
        self.assertEqual(len(self.stored()), 1)

    def test_removed_stand_ins_never_block_an_edit(self):
        """Times left skipped by removed stand-ins keep the series editable."""
        series = loads(self.add().content)["reminder"]
        path = f"/reminder/{self.key}/{series['id']}/"
        with patch("api.views.REMINDER_SKIP_MAX", 2):
            # The most of its own, then a stand-in added and removed
            skips = [series["next"] + day * 86400 for day in (1, 2)]
            self.assertEqual(self.send("patch", path, {"skip": skips}).status_code, 200)
            added = loads(self.stand_in(series, series["next"] + 3 * 86400).content)["reminder"]
            self.assertEqual(self.send("delete", f"/reminder/{self.key}/{added['id']}/").status_code, 204)

            # Its time stays skipped, one more than a caller may set
            self.assertEqual(len(self.stored()[0]["skip"]), 3)
            self.assertEqual(self.send("patch", path, {"name": "Renamed"}).status_code, 200)
            whole = loads(self.client.get(path).content)["reminder"]
            whole = {name: whole[name] for name in ("name", "body", "when", "skip")}
            self.assertEqual(self.send("put", path, whole).status_code, 200)

            # Something new must still fit the limit with them
            response = self.send("patch", path, {"skip": [*whole["skip"], series["next"] + 9 * 86400]})
            self.assertEqual(loads(response.content)["field"], "skip")

            # And once over the limit, no more stand-ins pile up
            response = self.stand_in(series, series["next"] + 5 * 86400)
            self.assertEqual(loads(response.content)["field"], "skip")


class ReminderOverviewTests(ReminderTestCase):
    """List every Config ID's reminders for the administrator."""

    def overview(self, **headers):
        """Return the reminder list as JSON."""
        return self.client.get("/reminders/", headers={"Accept": "application/json", **headers})

    @override_settings(APPRISE_ADMIN=True, APPRISE_STATEFUL_MODE="simple")
    def test_a_damaged_next_time_is_listed_last(self):
        """It shows no next time, and never stops the others being listed."""
        nudges = {"nudges": [{"offset": 60}]}
        damaged = loads(self.add({**_DAILY, **nudges}).content)["reminder"]
        healthy = loads(self.add().content)["reminder"]
        path = ConfigCache.reminder_path(self.key)
        for bad in ("x", {"a": 1}, [1], 1e30, -5, True):
            with self.subTest(bad=bad):
                with ConfigCache.reminder_guard():
                    events = ConfigCache.read_reminders(path)
                    broken = next(event for event in events if event["id"] == damaged["id"])
                    broken["next"] = broken["nudges"][0]["next"] = bad
                    ConfigCache.write_reminders(path, events)

                with patch("api.views.ConfigCache.keys", return_value=[self.key]):
                    found = loads(self.overview().content)["reminders"]
                    self.assertEqual(self.client.get("/reminders/").status_code, 200)

                self.assertEqual([event["id"] for event in found], [healthy["id"], damaged["id"]])
                self.assertEqual((found[1]["next"], found[1]["nudges"][0]["next"]), (None, None))

    @override_settings(APPRISE_ADMIN=True, APPRISE_STATEFUL_MODE="simple")
    def test_every_reminder_with_its_key(self):
        """Reminders from every Config ID are listed soonest first."""
        later = loads(self.add({**_DAILY, "when": {"at": "2099-01-01T10:00:00"}}).content)["reminder"]
        sooner = loads(self.add().content)["reminder"]
        with patch("api.views.ConfigCache.keys", return_value=[self.key, "no-reminders"]):
            found = loads(self.overview().content)["reminders"]

        # The menu link shows in simple mode, which also moves where files are looked for
        with patch("api.context_processors.ConfigCache.mode", "simple"):
            html = self.client.get("/reminders/").content.decode()

        listed = [(event["key"], event["id"]) for event in found]
        self.assertEqual(listed, [(self.key, sooner["id"]), (self.key, later["id"])])
        self.assertIn('id="reminder-overview-data"', html)
        self.assertIn('id="reminder-overview"', html)
        # One eye shows or hides every Config ID, the same as the configuration list
        self.assertRegex(html, r'<button type="button"\s+id="reminder-list-toggle-all"')
        self.assertIn("appriseWireConfigIdToggleAll(reminderToggleAll", html)
        # Send Now shows the same live log dialog as the Notifications form
        self.assertIn("function sendNotifyStream(", html)
        self.assertIn("sendNotifyStream(url, {method: 'POST'", html)
        # With nothing listed, the page points to the configuration list
        self.assertRegex(html, r'Open a configuration from the <a href="/cfg/?" class="tab-chip tab-chip-link">')
        # A note rather than a warning
        self.assertIn('class="notify-target-guidance notify-target-guidance--info reminder-empty"', html)
        # Each card's last result shares its bottom row with the buttons
        self.assertIn("footer.className = 'reminder-card-footer';", html)
        self.assertIn("footer.append(reminderResultPill(reminder.last));", html)
        self.assertIn("footer.append(reminderActions(reminder, page));", html)
        # A search finds a reminder by its title, and is hidden while there are none
        self.assertIn('id="reminder-list-search"', html)
        self.assertIn("No reminders match your search.", html)
        self.assertIn("card.dataset.searchText = reminder.name || '';", html)
        self.assertIn('id="reminder-list-search-more"', html)
        self.assertIn("reminderElement('reminder-list-filter').hidden = reminderItems.length === 0;", html)

        # A reminder file that cannot be read is left out
        with (
            patch("api.views.ConfigCache.keys", return_value=[self.key]),
            patch("api.views.ConfigCache.read_reminders", return_value=None),
        ):
            self.assertEqual(loads(self.overview().content)["reminders"], [])

    def test_only_where_the_configuration_list_is_allowed(self):
        """The list follows the configuration list's rules."""
        self.assertEqual(self.overview().status_code, 403)
        with override_settings(APPRISE_ADMIN=True, APPRISE_STATEFUL_MODE="hash"):
            self.assertEqual(self.overview().status_code, 403)

        with override_settings(APPRISE_ADMIN=True, APPRISE_STATEFUL_MODE="simple", APPRISE_REMINDER_ENABLED=False):
            self.assertEqual(self.overview().status_code, 404)

        with override_settings(APPRISE_ADMIN=True, APPRISE_STATEFUL_MODE="simple", APPRISE_API_ONLY=True):
            self.assertEqual(self.client.get("/reminders/").status_code, 421)
            self.assertEqual(self.overview().status_code, 200)

    @override_settings(
        APPRISE_ADMIN=True,
        APPRISE_STATEFUL_MODE="simple",
        APPRISE_AUTH_REQUIRED=True,
        APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN,
        APPRISE_USER="master",
    )
    def test_every_configuration_but_a_disabled_one_is_listed(self):
        """The administrator sees every configuration's reminders, except a disabled one's."""
        self.add(headers=_MASTER)
        with patch("api.views.ConfigCache.keys", return_value=[self.key]):
            for access, listed in (("public", 1), ("disabled", 0)):
                self.assertTrue(ConfigCache.set_access(self.key, access))
                self.assertEqual(len(loads(self.overview(**_MASTER).content)["reminders"]), listed, access)

    @override_settings(
        APPRISE_ADMIN=True,
        APPRISE_STATEFUL_MODE="simple",
        APPRISE_AUTH_REQUIRED=True,
        APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN,
        APPRISE_USER="master",
    )
    def test_logins_need_the_administrator(self):
        """With logins required, only the administrator sees the list."""
        self.assertEqual(self.overview().status_code, 401)
        self.assertEqual(self.overview(**_MASTER).status_code, 200)

    @override_settings(APPRISE_ADMIN=True, APPRISE_STATEFUL_MODE="simple")
    def test_url_secrets_hidden_on_the_page_and_when_asked(self):
        """The page never carries URL secrets; the JSON list hides them with ?privacy=yes."""
        self.add({**_DAILY, "urls": "json://user:hunter2@one.example"})
        with patch("api.views.ConfigCache.keys", return_value=[self.key]):
            self.assertIn("hunter2", self.overview().content.decode())
            hidden = self.client.get("/reminders/?privacy=yes", headers={"Accept": "application/json"})
            self.assertNotIn("hunter2", hidden.content.decode())
            with patch("api.context_processors.ConfigCache.mode", "simple"):
                self.assertNotIn("hunter2", self.client.get("/reminders/").content.decode())


class ReminderHolidayTests(ReminderTestCase):
    """List the holidays a reminder can be sent on."""

    def holidays(self, query="", **headers):
        """Return the holidays response for a query string."""
        return self.client.get(
            f"/reminder/{self.key}/holidays/?{query}", headers={"Accept": "application/json", **headers}
        )

    def test_countries_and_their_regions(self):
        """Without a country, every country is listed with its regions."""
        countries = loads(self.holidays().content)["countries"]
        canada = next(country for country in countries if country["code"] == "CA")
        self.assertIn({"code": "ON", "name": "Ontario"}, canada["regions"])

        # The '@' route reads the key from the header
        response = self.client.get(
            "/reminder/@/holidays/", headers={"Accept": "application/json", "X-Apprise-Config-ID": self.key}
        )
        self.assertEqual(loads(response.content), {"countries": countries})

    def test_a_countrys_holidays(self):
        """A country's holidays cover the next year, named for saving and for showing."""
        found = loads(self.holidays("country=ca&region=QC", **{"Accept-Language": "fr"}).content)["holidays"]
        christmas = next(entry for entry in found if entry["name"] == "Christmas Day")
        self.assertEqual(christmas["label"], "Jour de Noël")
        self.assertEqual(christmas["date"][5:], "12-25")
        self.assertEqual(len([entry for entry in found if entry["name"] == "Christmas Day"]), 1)

        # A page language the country has no names for shows the saved names
        found = loads(self.holidays("country=CA", **{"Accept-Language": "pl"}).content)["holidays"]
        self.assertTrue(all(entry["label"] == entry["name"] for entry in found))

        year = time.gmtime().tm_year + 1
        found = loads(self.holidays(f"country=CA&year={year}").content)["holidays"]
        self.assertEqual({entry["date"][:4] for entry in found}, {str(year)})

    def test_names_used_when_labels_differ(self):
        """A day listed differently in the page language shows the saved names."""
        day = date(time.gmtime().tm_year, 12, 31)

        def dates(country, region, year, language=None):
            return ((day, ("Eve",) if language is None else ("Veille", "Autre")),)

        with patch("api.views.holiday_dates", side_effect=dates):
            found = loads(self.holidays(f"country=CA&year={day.year}", **{"Accept-Language": "fr"}).content)

        self.assertEqual(found["holidays"], [{"date": day.isoformat(), "name": "Eve", "label": "Eve"}])

    def test_bad_values_are_refused(self):
        """Unknown countries, regions and years name the field at fault."""
        for query, field in (
            ("country=ZZ", "country"),
            # Names the holidays package keeps that are not countries
            ("country=PUBLIC", "country"),
            ("country=JAN", "country"),
            ("country=CA&region=ZZ", "region"),
            # An unknown country is named even beside a region
            ("country=ZZ&region=ON", "country"),
            ("country=CA&year=1999", "year"),
            ("country=CA&year=soon", "year"),
        ):
            response = self.holidays(query)
            self.assertEqual(response.status_code, 400, query)
            self.assertIn(field, loads(response.content)["error"], query)
            self.assertEqual(loads(response.content)["field"], field, query)


@override_settings(APPRISE_AUTH_REQUIRED=True, APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN, APPRISE_USER="master")
class ReminderAccessTests(ReminderTestCase):
    """Only the administrator and the configuration's user may manage reminders."""

    def login(self, access):
        """Give the configuration a user with this access setting."""
        self.assertTrue(ConfigCache.set_auth(self.key, "alice", "secret", access="user"))
        if access != "user":
            self.assertTrue(ConfigCache.set_access(self.key, access))

    def test_user_access(self):
        """The configuration's user may add reminders, which they then own."""
        self.login("user")
        self.assertEqual(self.add().status_code, 401)

        response = self.add(headers=_USER)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(loads(response.content)["reminder"]["owner"], "user")

        # They may also read its diagnostics
        rid = loads(response.content)["reminder"]["id"]
        self.assertEqual(self.client.get(f"/reminder/{self.key}/{rid}/diagnostics/", headers=_USER).status_code, 200)

    def test_a_login_removed_while_saving_is_noticed(self):
        """A user whose login goes while their save waits for the lock cannot add or change reminders."""
        self.login("user")
        rid = loads(self.add(headers=_USER).content)["reminder"]["id"]
        views = runtime_views
        real_guard = views.ConfigCache.reminder_guard
        real_read = views.ConfigCache.read_reminders

        @contextmanager
        def removed_meanwhile():
            # The login is removed just before the save gets the lock. It is
            # removed directly, as clear_auth() would come back here.
            views.ConfigCache._clear_auth(self.key)
            with real_guard():
                yield

        for method, path in (
            ("post", f"/reminder/{self.key}/"),
            ("patch", f"/reminder/{self.key}/{rid}/"),
            ("delete", f"/reminder/{self.key}/{rid}/"),
        ):
            self.login("user")
            with patch("api.views.ConfigCache.reminder_guard", removed_meanwhile):
                response = self.send(method, path, {**_DAILY, "name": "Late"}, headers=_USER)

            self.assertEqual(response.status_code, 403, method)

        self.assertEqual([event["name"] for event in self.stored()], [_DAILY["name"]])

        # Sending it now checks the login again too
        self.login("user")
        # The login is removed as the request reads the reminders
        with patch(
            "api.views.ConfigCache.read_reminders",
            side_effect=lambda path: (views.ConfigCache.clear_auth(self.key), real_read(path))[1],
        ):
            response = self.send("post", f"/reminder/{self.key}/{rid}/test/", headers=_USER)

        self.assertEqual(response.status_code, 403)

        # A login that can no longer be read is treated the same way
        request = RequestFactory().get("/")
        request.apprise_auth_permission = views.Authentication.ROLE_USER
        with patch("api.views.ConfigCache.get_auth_record", side_effect=views.AuthStorageError("damaged")):
            self.assertEqual(views.reminder_user_gone_error(request, self.key).status_code, 403)

    def test_a_retry_after_the_login_is_removed_is_refused(self):
        """A retry that finds its reminder only once it holds the lock is refused if the login went meanwhile."""
        self.login("user")
        chosen = "c" * 32
        # One the administrator added, which the user may see
        self.assertEqual(self.add({**_DAILY, "id": chosen}, headers=_MASTER).status_code, 200)
        (first,) = self.stored()
        with ConfigCache.reminder_guard():
            ConfigCache.write_reminders(ConfigCache.reminder_path(self.key), [])

        views = runtime_views
        real_guard = views.ConfigCache.reminder_guard

        @contextmanager
        def removed_meanwhile():
            # The login is removed, and the first try saved, while the retry waited for the lock.
            # It is removed directly, as clear_auth() would come back here.
            views.ConfigCache._clear_auth(self.key)
            with real_guard():
                ConfigCache.write_reminders(ConfigCache.reminder_path(self.key), [first])
                yield

        with patch("api.views.ConfigCache.reminder_guard", removed_meanwhile):
            response = self.add({**_DAILY, "id": chosen}, headers=_USER)

        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.stored(), [first])

    def test_a_login_change_waits_for_a_reminder_change_in_progress(self):
        """Removing a login or changing its access waits until a user's save or delete is done."""
        views = runtime_views
        real_check = views.reminder_user_gone_error

        for method, status, revoke in (
            ("patch", 200, lambda: ConfigCache.clear_auth(self.key)),
            ("delete", 204, lambda: ConfigCache.set_access(self.key, "disabled")),
        ):
            self.login("user")
            # One the administrator added, which the user may change
            rid = loads(self.add(headers=_MASTER).content)["reminder"]["id"]
            revoking = threading.Thread(target=revoke)
            waited = []

            def checked(request, key, revoking=revoking, waited=waited):
                # The login is changed right after the check passes
                found = real_check(request, key)
                revoking.start()
                revoking.join(1)
                waited.append(revoking.is_alive())
                return found

            with patch("api.views.reminder_user_gone_error", side_effect=checked):
                response = self.send(method, f"/reminder/{self.key}/{rid}/", {"name": "Changed"}, headers=_USER)

            revoking.join(10)
            with self.subTest(method=method):
                # The change was made while the login was still there
                self.assertEqual(response.status_code, status)
                self.assertEqual(waited, [True])
                # The login change went ahead once it was done
                self.assertFalse(revoking.is_alive())
                self.assertNotEqual(self.client.get(f"/reminder/{self.key}/", headers=_USER).status_code, 200)

    def test_every_route_needs_credentials(self):
        """Callers without credentials are refused on every reminder route."""
        self.login("user")
        rid = loads(self.add(headers=_MASTER).content)["reminder"]["id"]
        path = f"/reminder/{self.key}/{rid}/"
        header = {"X-Apprise-Config-ID": self.key}
        for method, route, kwargs in (
            ("get", f"/reminder/{self.key}/", {}),
            ("post", f"/reminder/{self.key}/", {}),
            ("get", "/reminder/", {"headers": header}),
            ("post", "/reminder/", {"headers": header}),
            ("get", "/reminder/@/", {"headers": header}),
            ("get", path, {}),
            ("put", path, {}),
            ("patch", path, {}),
            ("delete", path, {}),
            ("get", f"/reminder/@/{rid}/", {"headers": header}),
            ("post", f"{path}test/", {}),
            ("post", f"{path}skip/", {}),
            ("post", f"/reminder/@/{rid}/skip/", {"headers": header}),
            ("get", f"{path}diagnostics/", {}),
            ("get", f"/reminder/@/{rid}/diagnostics/", {"headers": header}),
            ("get", f"/reminder/{self.key}/preview/?cron=0+0+9", {}),
            ("get", f"/reminder/{self.key}/holidays/", {}),
            ("get", f"/reminder/{self.key}/limits/", {}),
            ("post", f"/reminder/{self.key}/limits/", {}),
        ):
            with self.subTest(method=method, route=route):
                payload = _DAILY if method in {"post", "put", "patch"} else None
                self.assertEqual(self.send(method, route, payload, **kwargs).status_code, 401)

        # Nothing was changed or sent along the way
        self.assertEqual([event["id"] for event in self.stored()], [rid])

        # A login for one configuration cannot reach another's reminders
        other = "reminder-api-other"
        self.assertTrue(ConfigCache.put(other, "json://localhost", "text"))
        try:
            self.assertEqual(self.client.get(f"/reminder/{other}/", headers=_USER).status_code, 401)
            response = self.client.get("/reminder/", headers={**_USER, "X-Apprise-Config-ID": other})
            self.assertEqual(response.status_code, 401)

        finally:
            ConfigCache.clear(other)

    def test_reminders_stay_with_their_configuration(self):
        """A reminder, stored file or series of another Config ID is unknown under this one."""
        self.login("user")
        other = "reminder-api-other"
        stored = {"file": "f" * 64, "filename": "notes.txt", "size": 1}
        other_file = ConfigCache.reminder_path(other)
        self.assertTrue(ConfigCache.put(other, "json://localhost", "text"))
        try:
            theirs = loads(self.send("post", f"/reminder/{other}/", _DAILY, headers=_MASTER).content)["reminder"]
            theirs = {**theirs, "attach": [stored]}
            self.assertTrue(ConfigCache.write_reminders(other_file, [theirs]))

            # Their reminder ID is not found under this configuration
            path = f"/reminder/{self.key}/{theirs['id']}/"
            for method in ("get", "put", "patch", "delete"):
                payload = _DAILY if method in {"put", "patch"} else None
                self.assertEqual(self.send(method, path, payload, headers=_USER).status_code, 404, method)

            self.assertEqual(self.send("post", f"{path}test/", headers=_USER).status_code, 404)

            # A new reminder cannot keep their files or stand in for their times
            once = {"tz": "Etc/UTC", "at": "2099-01-01T10:00:00"}
            for changes in (
                {"attach": [{"file": stored["file"]}]},
                {"when": once, "series": theirs["id"], "occurrence": theirs["next"]},
            ):
                self.assertEqual(self.add({**_DAILY, **changes}, headers=_USER).status_code, 400, changes)

            self.assertFalse(self.stored())
            self.assertEqual(ConfigCache.read_reminders(other_file), [theirs])

        finally:
            ConfigCache.clear(other)
            with ConfigCache.reminder_guard():
                ConfigCache.write_reminders(other_file, [])

    def test_status_says_whether_the_caller_may_add_reminders(self):
        """/status reports reminders_enabled for the caller and Config ID asked about."""

        def allowed(**headers):
            response = self.client.get("/status", headers={"Accept": "application/json", **headers})
            return loads(response.content)["reminders_enabled"]

        keyed = {"X-Apprise-Config-ID": self.key}
        # Without a Config ID, the administrator may
        self.assertTrue(allowed(**_MASTER))

        # A configuration's own login may while its access is "user"
        self.login("user")
        self.assertTrue(allowed(**keyed, **_USER))
        self.assertTrue(allowed(**keyed, **_MASTER))

        # Locked: only the administrator may add them
        self.assertTrue(ConfigCache.set_access(self.key, "locked"))
        self.assertFalse(allowed(**keyed, **_USER))
        self.assertTrue(allowed(**keyed, **_MASTER))

        # The administrator may on a public configuration, but nobody may on a disabled one
        self.assertTrue(ConfigCache.set_access(self.key, "public"))
        self.assertTrue(allowed(**keyed, **_MASTER))
        self.assertTrue(ConfigCache.set_access(self.key, "disabled"))
        self.assertFalse(allowed(**keyed, **_MASTER))

        # Turned off, the field is left out as on an older server
        with override_settings(APPRISE_REMINDER_ENABLED=False):
            response = self.client.get("/status", headers={"Accept": "application/json", **_MASTER})
            self.assertNotIn("reminders_enabled", loads(response.content))

    def test_locked_user_cannot_use_reminders(self):
        """A locked configuration's user cannot reach its reminders; the administrator can."""
        self.login("locked")
        rid = loads(self.add(headers=_MASTER).content)["reminder"]["id"]
        path = f"/reminder/{self.key}/{rid}/"

        for method, route in (("get", path), ("get", f"/reminder/{self.key}/"), ("post", f"/reminder/{self.key}/")):
            payload = _DAILY if method == "post" else None
            self.assertEqual(self.send(method, route, payload, headers=_USER).status_code, 403)

        self.assertEqual(self.send("delete", path, headers=_USER).status_code, 403)
        self.assertEqual(self.client.get(path, headers=_MASTER).status_code, 200)

    def test_public_configurations(self):
        """The administrator manages reminders on a public configuration; nobody else can."""
        self.assertTrue(ConfigCache.set_access(self.key, "public"))
        response = self.add(headers=_MASTER)
        self.assertEqual(response.status_code, 200)
        path = f"/reminder/{self.key}/{loads(response.content)['reminder']['id']}/"
        self.assertEqual(self.client.get(path, headers=_MASTER).status_code, 200)
        self.assertEqual(self.send("patch", path, {"title": "New"}, headers=_MASTER).status_code, 200)

        # Nobody without the administrator's login can reach them
        self.assertEqual(self.client.get(f"/reminder/{self.key}/").status_code, 401)

        self.assertEqual(self.send("delete", path, headers=_MASTER).status_code, 204)

    def test_disabled_configurations_turn_reminders_off(self):
        """Nobody, not even the administrator, can reach a disabled configuration's reminders."""
        rid = loads(self.add(headers=_MASTER).content)["reminder"]["id"]
        path = f"/reminder/{self.key}/{rid}/"
        self.assertTrue(ConfigCache.set_access(self.key, "disabled"))

        for method, route, payload in (
            ("get", f"/reminder/{self.key}/", None),
            ("post", f"/reminder/{self.key}/", _DAILY),
            ("get", path, None),
            ("patch", path, {"enabled": True}),
            ("delete", path, None),
            ("post", f"{path}test/", None),
        ):
            response = self.send(method, route, payload, headers=_MASTER)
            self.assertEqual(response.status_code, 403, (method, route))

        # Kept as they were, and back once the configuration is turned on again
        self.assertTrue(ConfigCache.set_access(self.key, "public"))
        self.assertEqual(self.client.get(path, headers=_MASTER).status_code, 200)

        # A configuration disabled while a save waited refuses the administrator too
        self.assertTrue(ConfigCache.set_access(self.key, "disabled"))
        request = RequestFactory().get("/")
        request.apprise_auth_permission = runtime_views.Authentication.ROLE_ADMIN
        self.assertEqual(runtime_views.reminder_user_gone_error(request, self.key).status_code, 403)

    def test_browser_user_reaches_current_reminders(self):
        """A signed-in configuration user manages reminders through '@' routes."""
        self.login("user")
        login = self.client.post(
            "/login",
            {"username": "alice", "password": "secret", "key": self.key},
            headers={"accept": "text/html"},
        )
        self.assertEqual(login.status_code, 302)

        # Browser scripts mark their requests with the web header
        web = {"X-Apprise-Web-Auth": "1"}
        response = self.send("post", "/reminder/@/", _DAILY, headers=web)
        self.assertEqual(response.status_code, 200)
        rid = loads(response.content)["reminder"]["id"]

        response = self.client.get("/reminder/@/", headers=web)
        self.assertEqual([event["id"] for event in loads(response.content)["reminders"]], [rid])
        self.assertEqual(self.client.get(f"/reminder/@/{rid}/diagnostics/", headers=web).status_code, 200)
        self.assertEqual(self.client.get(f"/reminder/{self.key}/{rid}/diagnostics/", headers=web).status_code, 200)
        self.assertEqual(self.send("delete", f"/reminder/@/{rid}/", headers=web).status_code, 204)

        # The login covers only its own configuration
        response = self.client.get("/reminder/@/", headers={**web, "X-Apprise-Config-ID": "another-key"})
        self.assertEqual(response.status_code, 401)


class ReminderAttachmentTests(ReminderTestCase):
    """Attach files and web addresses to reminders."""

    def upload(self, method, path, payload, *names, headers=None):
        """Send a reminder with uploaded files, returning the response."""
        data = {"reminder": dumps(payload), "attach": [SimpleUploadedFile(name, name.encode()) for name in names]}
        return getattr(self.client, method)(
            path,
            data=encode_multipart(BOUNDARY, data),
            content_type=f"multipart/form-data; boundary={BOUNDARY}",
            headers={"Accept": "application/json", **(headers or {})},
        )

    def test_a_chosen_id_added_meanwhile_keeps_its_files(self):
        """
        A retry that finds the first try saved once it holds the lock:
        - answers with the first try's reminder
        - keeps the files that reminder uses
        - removes the files only the retry stored
        """
        chosen = "b" * 32
        path = f"/reminder/{self.key}/"
        self.assertEqual(self.upload("post", path, {**_DAILY, "id": chosen}, "kept.txt").status_code, 200)
        (first,) = self.stored()
        with ConfigCache.reminder_guard():
            ConfigCache.write_reminders(ConfigCache.reminder_path(self.key), [])

        real_guard = runtime_views.ConfigCache.reminder_guard

        @contextmanager
        def first_try_saved():
            # The first try saved its reminder while this one waited for the lock
            with real_guard():
                ConfigCache.write_reminders(ConfigCache.reminder_path(self.key), [first])
                yield

        with patch("api.views.ConfigCache.reminder_guard", first_try_saved):
            response = self.upload("post", path, {**_DAILY, "id": chosen}, "kept.txt", "extra.txt")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(loads(response.content)["reminder"]["attach"], first["attach"])
        self.assertEqual(self.stored(), [first])
        self.assertTrue(ConfigCache.reminder_file_stored(hashlib.sha256(b"kept.txt").hexdigest()))
        self.assertFalse(ConfigCache.reminder_file_stored(hashlib.sha256(b"extra.txt").hexdigest()))

    def test_uploads_are_stored_and_kept(self):
        """Uploaded files are stored once, kept by reference, and replaced on request."""
        response = self.upload("post", f"/reminder/{self.key}/", {**_DAILY, "body": ""}, "a.txt", "b.txt")
        self.assertEqual(response.status_code, 200)
        event = loads(response.content)["reminder"]
        self.assertEqual([entry["filename"] for entry in event["attach"]], ["a.txt", "b.txt"])
        self.assertEqual(event["attach"][0]["size"], 5)
        path = f"/reminder/{self.key}/{event['id']}/"

        # A change that leaves out the attachments keeps them
        changed = loads(self.send("patch", path, {"name": "Renamed"}).content)["reminder"]
        self.assertEqual(changed["attach"], event["attach"])

        # A multipart change adds to the ones it keeps
        keep = [{"file": event["attach"][0]["file"]}]
        changed = loads(self.upload("patch", path, {"attach": keep}, "c.txt").content)["reminder"]
        self.assertEqual([entry["filename"] for entry in changed["attach"]], ["a.txt", "c.txt"])

        # A replacement without them drops them
        changed = loads(self.send("put", path, _DAILY).content)["reminder"]
        self.assertEqual(changed["attach"], [])

        # Only files this configuration's reminders already have can be kept
        response = self.send("patch", path, {"attach": [{"file": "0" * 64}]})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(loads(response.content)["field"], "attach")

    def test_upload_patch_keeps_attachments_changed_meanwhile(self):
        """Files uploaded by a change are added to the attachments the reminder has by then."""
        event = loads(self.upload("post", f"/reminder/{self.key}/", _DAILY, "a.txt").content)["reminder"]
        path = f"/reminder/{self.key}/{event['id']}/"
        read = ConfigCache.read_reminders

        def patched(answers):
            # The first read sees ``answers[0]``, the read under the lock ``answers[1]``.
            return patch(
                "api.views.ConfigCache.read_reminders",
                side_effect=lambda path: answers.pop(0) if answers else read(path),
            )

        # Another request swaps a.txt for a web address after this one first reads the reminder
        saved = self.stored()
        with patched([saved, [{**saved[0], "attach": [{"url": "https://example.com/b.png"}]}]]):
            response = self.upload("patch", path, {}, "c.txt")

        attach = loads(response.content)["reminder"]["attach"]
        names = [entry.get("filename") or entry["url"] for entry in attach]
        self.assertEqual(names, ["https://example.com/b.png", "c.txt"])

        # Too many once added to the ones there by then is refused
        saved = self.stored()
        with override_settings(APPRISE_MAX_ATTACHMENTS=2), patched([[{**saved[0], "attach": attach[:1]}], saved]):
            response = self.upload("patch", path, {}, "d.txt")

        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.stored()[0]["attach"], attach)

    def test_copy_keeps_stored_files(self):
        """A new reminder, such as a copy, may keep files another reminder of the configuration stores."""
        original = loads(self.upload("post", f"/reminder/{self.key}/", _DAILY, "a.txt").content)["reminder"]
        copy = {**_DAILY, "name": "Copy", "attach": [{"file": original["attach"][0]["file"]}]}
        response = self.add(copy)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(loads(response.content)["reminder"]["attach"], original["attach"])

    def test_body_may_be_left_out_with_an_attachment(self):
        """A reminder with an attachment needs no body at all."""
        payload = {key: value for key, value in _DAILY.items() if key != "body"}
        response = self.add({**payload, "attach": ["https://example.com/a.png"]})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(loads(response.content)["reminder"]["body"], "")

    def test_web_addresses_are_saved_without_downloading(self):
        """Web addresses are checked when saved and downloaded only when sent."""
        attach = ["https://example.com/a.png", {"url": "https://example.com/b.png", "filename": "b.png"}, " "]
        event = loads(self.add({**_DAILY, "attach": attach}).content)["reminder"]
        self.assertEqual(
            event["attach"],
            [{"url": "https://example.com/a.png"}, {"url": "https://example.com/b.png", "filename": "b.png"}],
        )

        for bad in (
            "http://localhost/x.png",
            "http://127.0.0.1/x.png",
            "/etc/passwd",
            "file:///etc/passwd",
            {"url": "file:///etc/passwd"},
            {"file": "../../etc/passwd"},
            {"url": "https://example.com/c.png", "filename": 5},
        ):
            response = self.add({**_DAILY, "attach": bad})
            self.assertEqual(response.status_code, 400, bad)

        # Changing a reminder can replace its attachments entirely
        path = f"/reminder/{self.key}/{event['id']}/"
        changed = loads(self.send("put", path, {**_DAILY, "attach": ["https://example.com/new.png"]}).content)
        self.assertEqual(changed["reminder"]["attach"], [{"url": "https://example.com/new.png"}])

        # Embedded content is stored like an upload
        event = loads(self.add({**_DAILY, "attach": [{"base64": "aGVsbG8=", "filename": "hi.txt"}]}).content)
        self.assertEqual(event["reminder"]["attach"][0]["size"], 5)

    def test_kept_web_addresses_survive_stricter_rules(self):
        """A web address a reminder already has is kept after the rules refuse it; a new one is not."""
        event = loads(self.add({**_DAILY, "attach": ["https://example.com/a.png"]}).content)["reminder"]
        path = f"/reminder/{self.key}/{event['id']}/"
        with patch("api.utils.ATTACH_URL_FILTER", AppriseURLFilter("*", "example.com")):
            self.assertEqual(self.send("patch", path, {"name": "Renamed"}).status_code, 200)
            self.assertEqual(self.send("patch", path, {"attach": ["https://example.com/b.png"]}).status_code, 400)

        self.assertEqual(self.stored()[0]["attach"], [{"url": "https://example.com/a.png"}])

    def test_attachment_rules(self):
        """The attachment count, the global switch and storage failures are respected."""
        with override_settings(APPRISE_MAX_ATTACHMENTS=1):
            response = self.upload("post", f"/reminder/{self.key}/", _DAILY, "a.txt", "b.txt")
            self.assertEqual(response.status_code, 400)

        with override_settings(APPRISE_ATTACH_SIZE=0):
            response = self.add({**_DAILY, "attach": "https://example.com/a.png"})
            self.assertEqual(response.status_code, 400)

        with patch("api.views.ConfigCache.store_reminder_file", return_value=None):
            response = self.upload("post", f"/reminder/{self.key}/", _DAILY, "a.txt")
            self.assertEqual(response.status_code, 500)

        # When a later file cannot be stored, the ones stored before it are removed
        store = ConfigCache.store_reminder_file
        calls = []

        def first_only(path, known=None):
            calls.append(path)
            return store(path, known) if len(calls) == 1 else None

        with patch("api.views.ConfigCache.store_reminder_file", side_effect=first_only):
            response = self.upload("post", f"/reminder/{self.key}/", _DAILY, "first-of-two.txt", "second.txt")
            self.assertEqual(response.status_code, 500)

        self.assertFalse(ConfigCache.reminder_file_stored(hashlib.sha256(b"first-of-two.txt").hexdigest()))

        # A file that must be stored again under the lock, but cannot be, is refused too
        calls.clear()
        with (
            patch("api.views.ConfigCache.reminder_file_stored", return_value=False),
            patch("api.views.ConfigCache.store_reminder_file", side_effect=first_only),
        ):
            response = self.upload("post", f"/reminder/{self.key}/", _DAILY, "stored-again.txt")
            self.assertEqual(response.status_code, 500)

        with patch("api.views.ConfigCache.reminder_file_digest", return_value=None):
            response = self.upload("post", f"/reminder/{self.key}/", _DAILY, "a.txt")
            self.assertEqual(response.status_code, 500)

        # A change whose new file cannot be stored is not saved
        rid = loads(self.add().content)["reminder"]["id"]
        with patch("api.views.ConfigCache.store_reminder_file", return_value=None):
            response = self.upload("patch", f"/reminder/{self.key}/{rid}/", {}, "a.txt")
            self.assertEqual(response.status_code, 500)

    def test_damaged_attachment_list_does_not_stop_a_removal(self):
        """A reminder file edited by hand to hold a bad attachment list can still be removed."""
        self.add()
        with ConfigCache.reminder_guard():
            events = self.stored()
            events[0]["attach"] = 5
            ConfigCache.write_reminders(ConfigCache.reminder_path(self.key), events)

        self.assertTrue(ConfigCache.clear(self.key))
        self.assertEqual(ConfigCache.prune_reminder_files(0), 0)

    def test_bad_multipart_payloads(self):
        """The reminder field of an upload must hold a JSON object."""
        path = f"/reminder/{self.key}/"
        for value in ("not json", "[1]", "[" * 200000):
            response = self.client.post(path, data={"reminder": value})
            self.assertEqual(response.status_code, 400, value[:20])

        with patch("api.views.json.loads", side_effect=RequestDataTooBig):
            self.assertEqual(self.client.post(path, data={"reminder": "{}"}).status_code, 431)

    def test_hidden_attachment_addresses_saved_back_keep_their_passwords(self):
        """An attachment address read with its password hidden can be saved back, or copied, as read."""
        secret = "https://cam:hunter2@example.com/snap.jpg"
        added = loads(self.add({**_DAILY, "attach": [secret]}).content)["reminder"]
        path = f"/reminder/{self.key}/{added['id']}/"
        with override_settings(APPRISE_CONFIG_LOCK=True):
            read = loads(self.client.get(path).content)["reminder"]
            self.assertNotIn("hunter2", read["attach"][0]["url"])
            fields = {name: read[name] for name in ("name", "body", "when", "attach")}
            self.assertEqual(self.send("put", path, fields).status_code, 200)

        self.assertEqual(self.stored()[0]["attach"], [{"url": secret}])

        # A copy made from what was read holds the same address
        self.assertEqual(self.add({**_DAILY, "attach": read["attach"]}).status_code, 200)
        self.assertEqual(self.stored()[1]["attach"], [{"url": secret}])

    def test_blank_attachment_entries_still_need_a_body(self):
        """Blank attachment entries are skipped, so they do not stand in for a message."""
        response = self.add({**_DAILY, "body": "", "attach": [""]})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(loads(response.content)["field"], "body")
        self.assertEqual(self.stored(), [])


class ReminderFormTests(ReminderTestCase):
    """Send a reminder as plain form fields instead of JSON."""

    def form(self, method, path, fields, multipart=False):
        """Send form fields to a reminder route, returning the response."""
        data = encode_multipart(BOUNDARY, fields) if multipart else urlencode(fields, doseq=True)
        kind = f"multipart/form-data; boundary={BOUNDARY}" if multipart else "application/x-www-form-urlencoded"
        return getattr(self.client, method)(path, data=data, content_type=kind, headers={"Accept": "application/json"})

    def test_a_form_adds_a_repeating_reminder(self):
        """Every reminder field can be sent as text, the same way the preview query takes them."""
        fields = {
            "name": "Payroll",
            "body": "Check the hours",
            "title": "Payroll",
            "type": "warning",
            "format": "markdown",
            "tags": "ops",
            "enabled": "no",
            "tz": "Etc/UTC",
            "at": "2099-01-05 09:00",
            "every": "weeks",
            "interval": "2",
            "days": "Mon, Wed",
            "months": "1, 2",
            "drift": "60",
            "until": "2099-12-31",
            "count": "3",
            "template[room]": "Ops",
            "urls": ["json://one.example", "json://two.example"],
        }
        for multipart in (False, True):
            response = self.form("post", f"/reminder/{self.key}/", fields, multipart)
            self.assertEqual(response.status_code, 200, multipart)
            reminder = loads(response.content)["reminder"]
            self.assertEqual(
                reminder["when"],
                {
                    "tz": "Etc/UTC",
                    "at": "2099-01-05T09:00:00",
                    "drift": 60,
                    "every": {"interval": 2, "unit": "weeks", "months": [1, 2], "days": ["Mon", "Wed"]},
                },
            )
            self.assertEqual(
                {name: reminder[name] for name in ("name", "type", "format", "tag", "enabled", "count", "until")},
                {
                    "name": "Payroll",
                    "type": "warning",
                    "format": "markdown",
                    "tag": "ops",
                    "enabled": False,
                    "count": 3,
                    "until": "2099-12-31T00:00:00",
                },
            )
            self.assertEqual(reminder["template"], {"room": "Ops"})
            self.assertEqual(reminder["urls"], ["json://one.example", "json://two.example"])

    def test_a_form_with_only_a_body_starts_on_the_next_hour(self):
        """Blank fields count as left out, so a bare form is a one-off at the next start."""
        moment = datetime(2026, 11, 27, 15, 50, tzinfo=UTC).timestamp()
        fields = {"body": "Remember this", "tz": "Etc/UTC", "at": "", "cron": " ", "count": "", "template[room]": ""}
        with patch("api.views.time.time", return_value=moment):
            reminder = loads(self.form("post", f"/reminder/{self.key}/", fields).content)["reminder"]

        self.assertEqual(reminder["when"], {"tz": "Etc/UTC", "at": "2026-11-27T17:00:00"})
        self.assertIsNone(reminder["count"])
        self.assertIsNone(reminder["template"])

    def test_a_form_sends_a_holiday_or_cron(self):
        """A holiday and a cron are read the same way as the preview query."""
        reminder = loads(
            self.form(
                "post",
                f"/reminder/{self.key}/",
                {"body": "Merry", "holiday": "Christmas Day", "country": "ca", "region": "ON", "start": "09:00"},
            ).content
        )["reminder"]
        self.assertEqual(reminder["when"]["holiday"], {"country": "CA", "region": "ON", "name": "Christmas Day"})
        self.assertTrue(reminder["start"].endswith("-12-25T09:00:00"))

        reminder = loads(
            self.form("post", f"/reminder/{self.key}/", {"body": "Daily", "cron": "0 9 * * *", "isc": "yes"}).content
        )["reminder"]
        self.assertEqual((reminder["when"]["cron"], reminder["when"]["isc"]), ("0 9 * * *", True))

    def test_a_form_changes_only_the_fields_it_sends(self):
        """A PATCH form keeps the schedule it leaves out, and a PUT form replaces every field."""
        rid = loads(self.add().content)["reminder"]["id"]
        path = f"/reminder/{self.key}/{rid}/"
        for multipart in (False, True):
            response = self.form("patch", path, {"title": "Moved", "enabled": "yes"}, multipart)
            changed = loads(response.content)["reminder"]
            self.assertEqual((changed["title"], changed["body"]), ("Moved", "Time to meet"))
            self.assertEqual((changed["when"], changed["enabled"]), (_DAILY["when"], True))

        # Each yes and no spelling, including the "on" a ticked checkbox sends
        for value, enabled in (("on", True), ("TRUE", True), (" 1 ", True), ("off", False), ("No", False)):
            changed = loads(self.form("patch", path, {"enabled": value}).content)["reminder"]
            self.assertEqual(changed["enabled"], enabled, value)

        replaced = loads(self.form("put", path, {"body": "New", "at": "2099-01-01 09:00"}).content)["reminder"]
        self.assertEqual((replaced["title"], replaced["when"]["at"]), ("", "2099-01-01T09:00:00"))

        # A JSON reminder field still works in a PUT form, and a bare form still needs a schedule
        response = self.form("put", path, {"reminder": dumps(_DAILY)})
        self.assertEqual(loads(response.content)["reminder"]["when"], _DAILY["when"])
        response = self.form("put", path, {"body": "New"}, multipart=True)
        self.assertEqual(loads(response.content)["field"], "when")

    def test_a_form_with_unreadable_values_names_the_field(self):
        """A number, yes or no, or template value that cannot be read is refused on its own field."""
        path = f"/reminder/{self.key}/"
        for fields, field in (
            ({"drift": "soon"}, "drift"),
            ({"count": "twice"}, "count"),
            ({"enabled": "maybe"}, "enabled"),
            ({"cron": "0 9 * * *", "isc": "sometimes"}, "isc"),
            ({"every": "days", "interval": "two"}, "when"),
            ({"every": "months", "months": "Jan"}, "when"),
            ({"template[room]": ["a", "b"]}, "template"),
            ({"template[]": "a"}, "template"),
        ):
            for multipart in (False, True):
                response = self.form("post", path, {"body": "Remember this", **fields}, multipart)
                self.assertEqual(response.status_code, 400, fields)
                self.assertEqual(loads(response.content)["field"], field, fields)

        self.assertEqual(self.stored(), [])

    def test_a_form_too_large_is_refused(self):
        """A form body over the upload limit is refused, the same as a JSON one."""
        rid = loads(self.add().content)["reminder"]["id"]
        with patch("django.http.request.HttpRequest.body", new_callable=PropertyMock, side_effect=RequestDataTooBig):
            response = self.form("patch", f"/reminder/{self.key}/{rid}/", {"title": "Moved"})

        self.assertEqual(response.status_code, 431)

    def test_a_body_cut_off_part_way_is_refused(self):
        """A body the client stopped sending part way is refused, as a form or as JSON."""
        rid = loads(self.add().content)["reminder"]["id"]
        path = f"/reminder/{self.key}/{rid}/"
        cut = UnreadablePostError("The client went away")
        with patch("django.http.request.HttpRequest.body", new_callable=PropertyMock, side_effect=cut):
            change = {"title": "Moved"}
            for response in (self.form("patch", path, change), self.send("patch", path, change)):
                self.assertEqual(response.status_code, 400)
                self.assertIn(b"could not be read", response.content)

    @override_settings(APPRISE_AUTH_REQUIRED=True, APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN, APPRISE_USER="master")
    def test_limits_refuse_plain_form_fields(self):
        """The limits are only read from JSON, so a plain form is refused."""
        response = self.client.post(
            f"/reminder/{self.key}/limits/",
            data="reminders=3",
            content_type="application/x-www-form-urlencoded",
            headers=_MASTER,
        )
        self.assertEqual(response.status_code, 400)


@override_settings(APPRISE_AUTH_REQUIRED=True, APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN, APPRISE_USER="master")
class ReminderLimitsTests(ReminderTestCase):
    """Set limits, which hold back everyone but the administrator."""

    def setUp(self):
        """Give the configuration a user."""
        super().setUp()
        self.assertTrue(ConfigCache.set_auth(self.key, "alice", "secret", access="user"))

    def limits(self, payload=None, headers=_MASTER):
        """Read the limits, or save them when a payload is given."""
        path = f"/reminder/{self.key}/limits/"
        if payload is None:
            return self.client.get(path, headers=headers)

        return self.send("post", path, payload, headers=headers)

    def test_limits_round_trip(self):
        """Limits are saved, reported with their use, and reset with null."""
        self.assertEqual(
            loads(self.limits().content)["limits"],
            {"reminders": 100, "reminders_used": 0, "attach_size": 50 * 1048576, "attach_used": 0, "custom": []},
        )

        saved = loads(self.limits({"reminders": 2, "attach_size": 10}).content)["limits"]
        self.assertEqual(saved["reminders"], 2)
        self.assertEqual(saved["attach_size"], 10)

        # Leaving a field out keeps it, and null puts it back to its default
        saved = loads(self.limits({"reminders": None}).content)["limits"]
        self.assertEqual((saved["reminders"], saved["attach_size"]), (100, 10))
        saved = loads(self.limits({"attach_size": None}).content)["limits"]
        self.assertEqual(saved["attach_size"], 50 * 1048576)

        # A server quota of 0 turns reminder uploads off, except for the administrator
        with override_settings(APPRISE_REMINDER_ATTACH_QUOTA=0):
            self.limits({"attach_size": None})
            self.assertEqual(loads(self.limits().content)["limits"]["attach_size"], 0)
            path = f"/reminder/{self.key}/"
            response = ReminderAttachmentTests.upload(self, "post", path, _DAILY, "no-quota.txt", headers=_USER)
            self.assertEqual(response.status_code, 413)
            response = ReminderAttachmentTests.upload(self, "post", path, _DAILY, "no-quota.txt", headers=_MASTER)
            self.assertEqual(response.status_code, 200)

        for payload, field in (
            ({"reminders": 0}, "reminders"),
            ({"attach_size": -1}, "attach_size"),
            ({"attach_size": True}, "attach_size"),
            ({"reminders": "2"}, "reminders"),
        ):
            response = self.limits(payload)
            self.assertEqual(response.status_code, 400, payload)
            self.assertEqual(loads(response.content)["field"], field)

        # Limits are sent as JSON
        response = self.client.post(f"/reminder/{self.key}/limits/", data={"reminders": 3}, headers=_MASTER)
        self.assertEqual(response.status_code, 400)

    @override_settings(TIME_ZONE="Europe/Paris")
    def test_configuration_timezone_is_the_default(self):
        """A YAML configuration's asset timezone is the default; anything else keeps the server's."""

        def zone(content, config_format="yaml"):
            self.assertTrue(ConfigCache.put(self.key, content, config_format))
            return loads(self.limits().content)["rules"]["timezone"]

        # Start with nothing remembered from other tests
        runtime_views.find_apprise_timezone.cache_clear()
        urls = "urls:\n  - json://localhost\n"
        self.assertEqual(zone("asset:\n  timezone: America/Toronto\n" + urls), "America/Toronto")
        # The tz alias, and the UTC spellings Apprise accepts
        self.assertEqual(zone("asset:\n  tz: utc\n" + urls), "UTC")
        # timezone wins over tz, as it does in Apprise
        self.assertEqual(zone("asset:\n  tz: Asia/Tokyo\n  timezone: America/Toronto\n" + urls), "America/Toronto")

        # Kept as the server's
        for content in (
            "asset:\n  timezone: Mars/Olympus\n" + urls,
            "asset:\n  app_id: Ops\n" + urls,
            "asset:\n  - timezone: America/Toronto\n" + urls,
            "asset:\n  timezone: [America/Toronto]\n" + urls,
            # Nested deeper than YAML can write back out
            "asset:\n  timezone: {}x{}\n".format("[" * 400, "]" * 400) + urls,
            "asset: [\n",
            # A date that does not exist, which YAML cannot build
            "asset:\n  timezone: 2026-13-45\n" + urls,
            # Typed values YAML cannot build, each raising a different error
            "asset:\n  timezone: !!timestamp x\n" + urls,
            "asset:\n  timezone: !!bool x\n" + urls,
            "asset:\n  timezone: !!int ''\n" + urls,
            "- json://localhost\n",
            urls,
        ):
            self.assertEqual(zone(content), "Europe/Paris", content)

        # Spaces around a name are dropped, as Apprise drops them
        self.assertEqual(zone('asset:\n  timezone: "  America/Toronto  "\n' + urls), "America/Toronto")

        # A name too long to be one, or holding a line break or a control
        # character, is never handed to Apprise, so it never reaches the log
        with patch("api.views.ConfigBase.config_parse_yaml") as parse:
            for value in ('"{}"'.format("A" * 65), '"America/\\nToronto"', '"America/\\x07Toronto"'):
                self.assertEqual(zone("asset:\n  timezone: {}\n".format(value) + urls), "Europe/Paris", value)
        parse.assert_not_called()

        # Some Apprise releases raise for a malformed name, such as a path
        with patch("apprise.config.base.ConfigBase.config_parse_yaml", side_effect=ValueError("not a timezone")):
            self.assertEqual(zone("asset:\n  timezone: a//b\n" + urls), "Europe/Paris")

        # A name is only looked up once, whether Apprise knows it or not
        with patch("api.views.ConfigBase.config_parse_yaml") as parse:
            self.assertEqual(zone("asset:\n  timezone: America/Toronto\n" + urls), "America/Toronto")
            self.assertEqual(zone("asset:\n  timezone: Mars/Olympus\n" + urls), "Europe/Paris")
        parse.assert_not_called()

        # A name Apprise does not know keeps whatever the server's is now
        with override_settings(TIME_ZONE="Asia/Tokyo"):
            self.assertEqual(zone("asset:\n  timezone: Mars/Olympus\n" + urls), "Asia/Tokyo")

        self.assertEqual(zone("json://localhost", "text"), "Europe/Paris")
        ConfigCache.clear(self.key)
        self.assertEqual(loads(self.limits().content)["rules"]["timezone"], "Europe/Paris")

    @override_settings(APPRISE_REMINDER_USER_MIN_INTERVAL=60, TIME_ZONE="America/Toronto")
    def test_limits_list_the_reminder_rules(self):
        """The rules a reminder must follow are listed beside the limits."""
        rules = loads(self.limits(headers=_USER).content)["rules"]
        self.assertEqual(rules["min_interval"], 60)
        self.assertEqual((rules["drift_min"], rules["drift_max"]), (DRIFT_MIN, DRIFT_MAX))
        self.assertEqual(rules["timezone"], "America/Toronto")
        self.assertEqual(rules["preview_max"], REMINDER_PREVIEW_MAX)
        self.assertEqual(rules["urls_max"], 100)
        self.assertGreaterEqual(rules["holiday_last_year"], datetime.now(UTC).year + HOLIDAY_YEARS - 2)

        # The administrator may repeat as often as they like
        self.assertEqual(loads(self.limits().content)["rules"]["min_interval"], 0)

    def test_reminder_count_limit(self):
        """The user is held to the server default, or to the configuration's own limit."""
        with override_settings(APPRISE_REMINDER_MAX=1):
            self.assertEqual(self.add(headers=_USER).status_code, 200)
            self.assertEqual(self.add(headers=_USER).status_code, 409)

        self.limits({"reminders": 2})
        self.assertEqual(self.add(headers=_USER).status_code, 200)
        self.assertEqual(self.add(headers=_USER).status_code, 409)
        self.assertEqual(loads(self.limits().content)["limits"]["reminders_used"], 2)

        # The administrator is never limited
        self.assertEqual(self.add(headers=_MASTER).status_code, 200)

    def test_attachment_quota(self):
        """Stored files count once against the quota, and a lowered quota never blocks other edits."""

        def upload(method, path, payload, name, headers=_USER):
            return ReminderAttachmentTests.upload(self, method, path, payload, name, headers=headers)

        self.limits({"attach_size": 10})
        first = loads(upload("post", f"/reminder/{self.key}/", _DAILY, "aaaa.txt").content)["reminder"]

        # The same file on a second reminder takes no more room
        self.assertEqual(upload("post", f"/reminder/{self.key}/", _DAILY, "aaaa.txt").status_code, 200)
        self.assertEqual(loads(self.limits().content)["limits"]["attach_used"], 8)

        response = upload("post", f"/reminder/{self.key}/", _DAILY, "bbbb.txt")
        self.assertEqual(response.status_code, 413)
        self.assertEqual(loads(response.content)["field"], "attach")
        # A refused upload is not stored
        self.assertFalse(ConfigCache.reminder_file_stored(hashlib.sha256(b"bbbb.txt").hexdigest()))

        # The administrator is never held to the quota
        self.assertEqual(upload("post", f"/reminder/{self.key}/", _DAILY, "bbbb.txt", _MASTER).status_code, 200)

        self.limits({"attach_size": 0})
        response = self.send("patch", f"/reminder/{self.key}/{first['id']}/", {"name": "Still fine"}, headers=_USER)
        self.assertEqual(response.status_code, 200)
        response = upload("patch", f"/reminder/{self.key}/{first['id']}/", {}, "cc.txt")
        self.assertEqual(response.status_code, 413)
        self.assertFalse(ConfigCache.reminder_file_stored(hashlib.sha256(b"cc.txt").hexdigest()))

    def test_zero_quota_turns_attachments_off(self):
        """A quota of 0 refuses new attachments, web addresses included; ones already there may stay."""
        with_url = {**_DAILY, "attach": "https://example.com/a.png"}

        # The administrator may still add one
        rid = loads(self.add(with_url, headers=_MASTER).content)["reminder"]["id"]
        self.limits({"attach_size": 0})

        response = self.add(with_url, headers=_USER)
        self.assertEqual(response.status_code, 413)
        message = loads(response.content)["error"]
        self.assertEqual(message, "Attachments are turned off for this configuration's reminders")

        # Changing a reminder that already has one is fine
        path = f"/reminder/{self.key}/{rid}/"
        self.assertEqual(self.send("patch", path, {"name": "Renamed"}, headers=_USER).status_code, 200)

    def test_server_attachment_limit(self):
        """New files must fit the space left on the server, except for the administrator."""

        def upload(method, path, payload, name, headers=_USER):
            return ReminderAttachmentTests.upload(self, method, path, payload, name, headers=headers)

        # Room for one more 18 byte file than is stored now
        with override_settings(APPRISE_REMINDER_STORE_MAX=ConfigCache.reminder_store_size() + 20):
            first = loads(upload("post", f"/reminder/{self.key}/", _DAILY, "server-limit-a.txt").content)["reminder"]
            response = upload("post", f"/reminder/{self.key}/", _DAILY, "server-limit-b.txt")
            self.assertEqual(response.status_code, 413)
            message = loads(response.content)["error"]
            self.assertEqual(message, "There is not enough attachment space left on this server")

            # A file already stored takes no more room, and changes without new files are fine
            self.assertEqual(upload("post", f"/reminder/{self.key}/", _DAILY, "server-limit-a.txt").status_code, 200)
            path = f"/reminder/{self.key}/{first['id']}/"
            self.assertEqual(self.send("patch", path, {"name": "Renamed"}, headers=_USER).status_code, 200)
            self.assertEqual(upload("patch", path, {}, "server-limit-c.txt").status_code, 413)

            # Saves that each fit alone, but not together, are caught under the lock
            name = "server-limit-d.txt"
            stored = hashlib.sha256(name.encode()).hexdigest()
            with patch("api.views.ConfigCache.reminder_store_size", side_effect=[0, 10**12]):
                self.assertEqual(upload("post", f"/reminder/{self.key}/", _DAILY, name).status_code, 413)

            self.assertFalse(ConfigCache.reminder_file_stored(stored))

            # A store whose size cannot be read has no room
            with patch("api.views.ConfigCache.reminder_store_size", return_value=None):
                self.assertEqual(upload("post", f"/reminder/{self.key}/", _DAILY, name).status_code, 413)

            # The administrator is never held to it
            response = upload("post", f"/reminder/{self.key}/", _DAILY, "server-limit-b.txt", _MASTER)
            self.assertEqual(response.status_code, 200)

    def test_changes_made_meanwhile_are_checked_again(self):
        """A save checks again under the lock, in case the reminders changed after the first check."""
        rid = loads(self.add(headers=_USER).content)["reminder"]["id"]
        saved = self.stored()
        # Another reminder that takes all of the default attachment space
        big = {**saved[0], "id": "b" * 32, "attach": [{"file": "9" * 64, "filename": "big", "size": 50 * 1048576}]}

        read = ConfigCache.read_reminders

        def reads(second):
            # The first read sees the reminders as saved; the one under the lock sees
            # ``second``; any later read, such as when tidying files, sees what is saved.
            answers = [saved, second]
            return patch(
                "api.views.ConfigCache.read_reminders",
                side_effect=lambda path: answers.pop(0) if answers else read(path),
            )

        path = f"/reminder/{self.key}/{rid}/"
        for second, status in ((None, 500), ([], 404), ([*saved, big], 413)):
            with reads(second):
                response = ReminderAttachmentTests.upload(self, "patch", path, {}, "x.txt", headers=_USER)
                self.assertEqual(response.status_code, status, second)

        # A file stored for a change that was then refused is removed again
        self.assertFalse(ConfigCache.reminder_file_stored(hashlib.sha256(b"x.txt").hexdigest()))

        with reads(None):
            self.assertEqual(self.add(headers=_USER).status_code, 500)

        with reads([*saved, big]):
            response = ReminderAttachmentTests.upload(
                self, "post", f"/reminder/{self.key}/", _DAILY, "x.txt", headers=_USER
            )
            self.assertEqual(response.status_code, 413)

        # A file kept from before must still be in the store
        with patch("api.views.ConfigCache.reminder_file_stored", return_value=False):
            response = ReminderAttachmentTests.upload(self, "patch", path, {}, "x.txt", headers=_USER)
            self.assertEqual(response.status_code, 400)

        self.assertEqual(len(self.stored()), 1)

    def test_limit_storage_failures(self):
        """Limits that cannot be read or saved are reported."""
        rid = loads(self.add(headers=_USER).content)["reminder"]["id"]
        with patch("api.views.ConfigCache.get_limits", return_value=None):
            self.assertEqual(self.limits().status_code, 500)
            self.assertEqual(self.limits({"reminders": 3}).status_code, 500)
            self.assertEqual(self.add(headers=_USER).status_code, 500)
            response = self.send("patch", f"/reminder/{self.key}/{rid}/", {"name": "x"}, headers=_USER)
            self.assertEqual(response.status_code, 500)

        with patch("api.views.ConfigCache.set_limits", return_value=False):
            self.assertEqual(self.limits({"reminders": 3}).status_code, 500)

        with patch("api.views.ConfigCache.read_reminders", return_value=None):
            self.assertEqual(self.limits().status_code, 500)
            self.assertEqual(self.limits({"reminders": 3}).status_code, 500)

    def test_only_the_administrator_sets_limits(self):
        """A configuration's user can read its limits but not change them."""
        self.assertEqual(self.limits(headers={}).status_code, 401)
        self.assertEqual(self.limits({"reminders": 3}, headers={}).status_code, 401)
        self.assertEqual(self.limits(headers=_USER).status_code, 200)
        self.assertEqual(self.limits({"reminders": 3}, headers=_USER).status_code, 403)
        self.assertEqual(self.limits({"reminders": 3}, headers=_MASTER).status_code, 200)

    def test_limits_say_which_were_set(self):
        """The limits name the ones the administrator set, so defaults can be told apart."""
        self.assertEqual(loads(self.limits().content)["limits"]["custom"], [])
        self.limits({"reminders": 5})
        self.assertEqual(loads(self.limits().content)["limits"]["custom"], ["reminders"])
        self.limits({"attach_size": 0})
        self.assertEqual(loads(self.limits().content)["limits"]["custom"], ["attach_size", "reminders"])
        self.limits({"reminders": None})
        self.assertEqual(loads(self.limits().content)["limits"]["custom"], ["attach_size"])


@override_settings(APPRISE_AUTH_REQUIRED=True, APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN, APPRISE_USER="master")
class ReminderAccountTests(ReminderTestCase):
    """Reminders follow the configuration's login."""

    def seed(self):
        """Add one reminder as the administrator and one as the user."""
        self.assertTrue(ConfigCache.set_auth(self.key, "alice", "secret", access="user"))
        self.assertEqual(self.add(headers=_MASTER).status_code, 200)
        self.assertEqual(self.add(headers=_USER).status_code, 200)

    def test_reset_access_removes_the_users_reminders(self):
        """Removing the login removes what its user added."""
        self.seed()
        before = self.stored()

        # A login that cannot be removed keeps its user's reminders
        with patch("api.views.ConfigCache.clear_auth", return_value=False):
            self.assertEqual(self.client.delete(f"/auth/{self.key}", headers=_MASTER).status_code, 500)

        self.assertEqual(self.stored(), before)

        # So does a reminder file that cannot be read first
        with patch("api.views.ConfigCache.read_reminders", return_value=None):
            self.assertEqual(self.client.delete(f"/auth/{self.key}", headers=_MASTER).status_code, 500)

        # A change made meanwhile is kept, and the user's reminder still comes back
        path = ConfigCache.reminder_path(self.key)
        added = {"id": "c" * 32, "owner": "admin"}

        def change_then_fail(key):
            with ConfigCache.reminder_guard():
                (admin,) = ConfigCache.read_reminders(path)
                ConfigCache.write_reminders(path, [{**admin, "name": "Changed"}, added])

            return False

        with patch("api.views.ConfigCache.clear_auth", side_effect=change_then_fail):
            self.assertEqual(self.client.delete(f"/auth/{self.key}", headers=_MASTER).status_code, 500)

        restored = self.stored()
        self.assertEqual([event["id"] for event in restored], [before[0]["id"], added["id"], before[1]["id"]])
        self.assertEqual(restored[0]["name"], "Changed")
        self.assertEqual(restored[2], before[1])

        # Nothing is put back when the reminders cannot be read then
        def fail(key):
            return False

        read = ConfigCache.read_reminders
        with (
            patch("api.views.ConfigCache.clear_auth", side_effect=fail),
            patch("api.views.ConfigCache.read_reminders", side_effect=[read(path), None]),
        ):
            self.assertEqual(self.client.delete(f"/auth/{self.key}", headers=_MASTER).status_code, 500)

        with ConfigCache.reminder_guard():
            ConfigCache.write_reminders(path, before)

        self.assertEqual(self.client.delete(f"/auth/{self.key}", headers=_MASTER).status_code, 200)
        self.assertEqual([event["owner"] for event in self.stored()], ["admin"])

    def test_reset_access_tidies_replaced_times(self):
        """Removing the user's reminders gives back times they replaced, and drops what replaced theirs."""
        self.assertTrue(ConfigCache.set_auth(self.key, "alice", "secret", access="user"))
        admin_series = loads(self.add(headers=_MASTER).content)["reminder"]
        user_series = loads(self.add({**_DAILY, "name": "Mine"}, headers=_USER).content)["reminder"]
        moved = {**_DAILY, "name": "Moved", "when": {"tz": "Etc/UTC", "at": "2099-01-01T10:00:00"}}
        for series, headers in ((admin_series, _USER), (user_series, _MASTER)):
            payload = {**moved, "series": series["id"], "occurrence": series["next"]}
            self.assertEqual(self.add(payload, headers=headers).status_code, 200)

        self.assertEqual(self.client.delete(f"/auth/{self.key}", headers=_MASTER).status_code, 200)
        (stored,) = self.stored()
        self.assertEqual(stored["id"], admin_series["id"])
        self.assertEqual(stored["skip"], [])
        self.assertEqual(stored["next"], admin_series["next"])

    def test_reset_access_can_keep_the_users_reminders(self):
        """With keep_reminders the administrator takes over the user's reminders."""
        self.seed()
        response = self.client.delete(f"/auth/{self.key}?keep_reminders=yes", headers=_MASTER)
        self.assertEqual(response.status_code, 200)
        self.assertEqual([event["owner"] for event in self.stored()], ["admin", "admin"])

        # A failure to update them leaves the login in place
        self.assertTrue(ConfigCache.set_auth(self.key, "alice", "secret", access="user"))
        with patch("api.views.ConfigCache.release_user_reminders", return_value=None):
            self.assertEqual(self.client.delete(f"/auth/{self.key}", headers=_MASTER).status_code, 500)

        self.assertIsNotNone(ConfigCache.get_auth(self.key))

    def test_reset_access_catches_a_reminder_saved_meanwhile(self):
        """A reminder the user saved while their login was being removed goes with it."""
        self.seed()
        views = runtime_views
        real_clear = views.ConfigCache.clear_auth

        def clear_after_a_late_save(key):
            # The user's save lands after their reminders were dealt with
            with ConfigCache.reminder_guard():
                events = self.stored()
                events.append({**events[0], "id": "late", "owner": "user"})
                self.assertTrue(ConfigCache.write_reminders(ConfigCache.reminder_path(self.key), events))

            return real_clear(key)

        with patch("api.views.ConfigCache.clear_auth", side_effect=clear_after_a_late_save):
            self.assertEqual(self.client.delete(f"/auth/{self.key}", headers=_MASTER).status_code, 200)

        self.assertNotIn("user", [event.get("owner") for event in self.stored()])

        # A second check that fails still removes the login
        self.assertTrue(ConfigCache.set_auth(self.key, "alice", "secret", access="user"))
        real_release = views.ConfigCache.release_user_reminders
        with patch("api.views.ConfigCache.release_user_reminders", side_effect=[real_release(self.key, False), None]):
            self.assertEqual(self.client.delete(f"/auth/{self.key}", headers=_MASTER).status_code, 200)

        self.assertIsNone(ConfigCache.get_auth(self.key))

    def test_admin_delete_removes_limits(self):
        """Deleting a configuration as the administrator removes its limits too."""
        self.assertTrue(ConfigCache.set_limits(self.key, {"reminders": 3}))
        self.assertEqual(self.client.post(f"/del/{self.key}", headers=_MASTER).status_code, 204)
        self.assertEqual(ConfigCache.get_limits(self.key), {})

        self.assertTrue(ConfigCache.put(self.key, "json://localhost", "text"))
        with patch("api.views.ConfigCache.set_limits", return_value=False):
            self.assertEqual(self.client.post(f"/del/{self.key}", headers=_MASTER).status_code, 204)

    def test_deleting_the_configuration_removes_its_reminders(self):
        """Whoever deletes the configuration, its reminders go with it."""
        for headers in (_USER, _MASTER):
            self.seed()
            self.assertEqual(self.client.post(f"/del/{self.key}", headers=headers).status_code, 204)
            self.assertFalse(self.stored())
            self.assertTrue(ConfigCache.put(self.key, "json://localhost", "text"))

        # A failure to remove them leaves the configuration in place
        self.seed()
        with patch("os.replace", side_effect=OSError("denied")):
            self.assertEqual(self.client.post(f"/del/{self.key}", headers=_MASTER).status_code, 500)

        self.assertEqual(ConfigCache.get(self.key)[0], "json://localhost")
        self.assertEqual(len(self.stored()), 2)

    @override_settings(APPRISE_REMINDER_IDLE_DAYS=30)
    def test_use_is_recorded(self):
        """A request that passes the access check records the configuration as used."""
        self.seed()
        seen = ConfigCache.seen_path(self.key)
        if os.path.exists(seen):
            os.remove(seen)

        self.assertEqual(self.client.get(f"/reminder/{self.key}/", headers=_USER).status_code, 200)
        self.assertTrue(os.path.exists(seen))


@override_settings(APPRISE_AUTH_REQUIRED=True, APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN, APPRISE_USER="master")
class ReminderIntervalTests(ReminderTestCase):
    """A configuration's user cannot set a reminder to repeat too often."""

    def setUp(self):
        """Give the configuration a user."""
        super().setUp()
        self.assertTrue(ConfigCache.set_auth(self.key, "alice", "secret", access="user"))

    @staticmethod
    def every(interval, unit="seconds"):
        """Return a reminder that repeats every ``interval`` units."""
        when = {"tz": "Etc/UTC", "at": "2099-01-01T09:00:00", "every": {"unit": unit, "interval": interval}}
        return {**_DAILY, "when": when}

    def test_user_is_held_to_the_interval(self):
        """A user's reminder may not repeat more often than the setting allows."""
        response = self.add(self.every(30), headers=_USER)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(loads(response.content)["field"], "when")
        self.assertEqual(self.add(self.every(60), headers=_USER).status_code, 200)

        # A crontab firing twice a minute is held to it too
        twice = {**_DAILY, "when": {"tz": "Etc/UTC", "cron": "0,30 * * * * *"}}
        self.assertEqual(self.add(twice, headers=_USER).status_code, 400)

        once = {**_DAILY, "when": {"tz": "Etc/UTC", "at": "2099-01-01T09:00:00"}}
        self.assertEqual(self.add(once, headers=_USER).status_code, 200)

    def test_administrator_and_open_settings_have_no_limit(self):
        """The administrator may repeat every second, and so may a user once the setting is 0 or 1."""
        self.assertEqual(self.add(self.every(1), headers=_MASTER).status_code, 200)
        for limit in (0, 1):
            with override_settings(APPRISE_REMINDER_USER_MIN_INTERVAL=limit):
                self.assertEqual(self.add(self.every(1), headers=_USER).status_code, 200)

    def test_user_may_keep_or_slow_an_administrator_reminder(self):
        """A user can edit a faster reminder the administrator set, but not make it faster."""
        rid = loads(self.add(self.every(10), headers=_MASTER).content)["reminder"]["id"]
        path = f"/reminder/{self.key}/{rid}/"
        self.assertEqual(self.send("patch", path, {"body": "Changed"}, headers=_USER).status_code, 200)
        self.assertEqual(self.send("patch", path, self.every(20), headers=_USER).status_code, 200)
        self.assertEqual(self.send("patch", path, self.every(15), headers=_USER).status_code, 400)
        self.assertEqual(self.send("patch", path, self.every(2, "minutes"), headers=_USER).status_code, 200)
        self.assertEqual(self.send("patch", path, self.every(20), headers=_USER).status_code, 400)

    def preview(self, interval, headers, rid=None):
        """Return the preview for a rule repeating every ``interval`` seconds."""
        query = f"tz=Etc/UTC&at=2099-01-01T09:00:00&every=seconds&interval={interval}"
        if rid:
            query += f"&id={rid}"
        return self.client.get(
            f"/reminder/{self.key}/preview/?{query}", headers={"Accept": "application/json", **headers}
        )

    def test_preview_refuses_what_saving_would(self):
        """The upcoming times already warn about a rule that repeats too often, so nothing fails on save."""
        response = self.preview(30, _USER)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(loads(response.content)["field"], "when")
        self.assertEqual(self.preview(60, _USER).status_code, 200)
        self.assertEqual(self.preview(1, _MASTER).status_code, 200)

        # A user changing the administrator's faster reminder may keep its times.
        rid = loads(self.add(self.every(10), headers=_MASTER).content)["reminder"]["id"]
        self.assertEqual(self.preview(10, _USER, rid).status_code, 200)
        self.assertEqual(self.preview(5, _USER, rid).status_code, 400)
        # An unknown reminder is no exception.
        self.assertEqual(self.preview(10, _USER, "0" * 32).status_code, 400)

    def test_unusable_times_are_refused(self):
        """A time whose later runs cannot be worked out is refused, and so is a damaged saved one."""
        with patch("api.views.shortest_gap", side_effect=ValueError):
            response = self.add(self.every(30), headers=_USER)

        self.assertEqual(loads(response.content)["field"], "when")

        rid = loads(self.add(self.every(10), headers=_MASTER).content)["reminder"]["id"]
        with patch("api.views.shortest_gap", side_effect=[20, ValueError]):
            response = self.send("patch", f"/reminder/{self.key}/{rid}/", self.every(20), headers=_USER)

        self.assertEqual(response.status_code, 400)


class ReminderCalendarTests(ReminderTestCase):
    """List when each reminder is due, for the calendar."""

    def test_occurrences_between_two_times(self):
        """Each reminder lists the times it is due inside the window, from now on."""
        daily = loads(self.add().content)["reminder"]
        paused = loads(self.add({**_DAILY, "name": "Off", "enabled": False}).content)["reminder"]
        start = daily["next"] - 1
        response = self.client.get(f"/reminder/{self.key}/?start={start}&end={start + 3 * 86400}")
        found = {event["id"]: event["occurrences"] for event in loads(response.content)["reminders"]}
        self.assertEqual(found[daily["id"]], [daily["next"], daily["next"] + 86400, daily["next"] + 2 * 86400])
        self.assertEqual(found[paused["id"]], [])

        # A window in the past shows nothing, since sends already made are not repeated
        response = self.client.get(f"/reminder/{self.key}/?start=0&end=1000")
        self.assertEqual([event["occurrences"] for event in loads(response.content)["reminders"]], [[], []])

    def test_paused_times_listed_on_request(self):
        """A paused reminder lists its times only when ``disabled=show`` asks for them."""
        paused = loads(self.add({**_DAILY, "name": "Off", "enabled": False}).content)["reminder"]
        start = paused["next"] - 1
        window = f"start={start}&end={start + 3 * 86400}"
        listed = loads(self.client.get(f"/reminder/{self.key}/?{window}").content)["reminders"]
        self.assertEqual(listed[0]["occurrences"], [])

        listed = loads(self.client.get(f"/reminder/{self.key}/?{window}&disabled=show").content)["reminders"]
        self.assertEqual(listed[0]["occurrences"], [paused["next"] + day * 86400 for day in range(3)])

    def test_occurrences_skip_unusable_times(self):
        """A reminder whose time cannot be worked out, or is damaged on disk, lists nothing."""
        self.add()
        start = int(time.time())
        for when in ({"cron": "garbage"}, "damaged", {"tz": "Etc/UTC"}):
            with ConfigCache.reminder_guard():
                events = self.stored()
                events[0]["when"] = when
                ConfigCache.write_reminders(ConfigCache.reminder_path(self.key), events)

            response = self.client.get(f"/reminder/{self.key}/?start={start}&end={start + 86400 * 30}")
            self.assertEqual(response.status_code, 200, when)
            self.assertEqual(loads(response.content)["reminders"][0]["occurrences"], [], when)

    def test_window_is_limited_to_400_days(self):
        """A window longer than 400 days is refused on its end."""
        start = int(time.time())
        response = self.client.get(
            f"/reminder/{self.key}/?start={start}&end={start + 400 * 86400}", headers={"Accept": "application/json"}
        )
        self.assertEqual(response.status_code, 200)

        response = self.client.get(
            f"/reminder/{self.key}/?start={start}&end={start + 400 * 86400 + 1}", headers={"Accept": "application/json"}
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(loads(response.content)["field"], "end")

    def test_window_must_be_numbers(self):
        """Both ends of the window must be UNIX timestamps."""
        response = self.client.get(f"/reminder/{self.key}/?start=soon", headers={"Accept": "application/json"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(loads(response.content)["field"], "start")

        # A start too far off to be a date is refused the same way
        response = self.client.get(
            f"/reminder/{self.key}/?start={10**20}&end={10**20 + 1}", headers={"Accept": "application/json"}
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(loads(response.content)["field"], "start")

        # A good start with a missing or unusable end names the end
        start = int(time.time())
        for end in ("", "&end=soon", f"&end={10**20}"):
            response = self.client.get(
                f"/reminder/{self.key}/?start={start}{end}", headers={"Accept": "application/json"}
            )
            self.assertEqual(response.status_code, 400, end)
            self.assertEqual(loads(response.content)["field"], "end", end)


class ReminderPageTests(ReminderTestCase):
    """The configuration page offers reminders when they are turned on."""

    def page(self):
        """Return the configuration page's HTML."""
        return self.client.get(f"/cfg/{self.key}", headers={"Accept": "text/html"}).content.decode()

    def sign_in(self, username, password, key=None):
        """Sign the browser in, as the administrator or as the configuration's user."""
        self.client.cookies.clear()
        form = {"username": username, "password": password, **({"key": key} if key else {})}
        response = self.client.post("/login", form, headers={"Accept": "text/html"})
        self.assertEqual(response.status_code, 302)

    def test_reminder_tab_and_section(self):
        """The tab lists reminders; the Notifications form holds when to send one."""
        html = self.page()
        for marker in (
            '<a href="#reminders" aria-label=',
            'id="reminder-calendar"',
            'id="reminder-toggle"',
            'id="reminder-form"',
            'id="notify-add-reminder"',
            'id="reminder-holiday"',
            # A holiday's start moves a year at a time
            'id="reminder-holiday-previous"',
            'id="reminder-holiday-next"',
            # It goes as far ahead as a reminder looks for a holiday
            f'data-last-year="{datetime.now(ZoneInfo(settings.TIME_ZONE)).year + HOLIDAY_YEARS - 1}"',
            # A start saved past those years steps back into them
            "let year = Math.min(Number(current.slice(0, 4)), last + 1);",
            # The picker offers the start of the day as well
            "['00:00', '09:00', '12:00', '17:00']",
            # Apprise URLs: rows with their secrets hidden, and the untagged box
            'id="notify-url-rows"',
            'id="notify-url-untagged"',
            f"'/resolve/{self.key}'",
            # Clicking in shows the full URL /resolve wrote out; leaving shows it hidden
            "notifyUrlFull.set(input, answer.url);",
            "answer.privacy_url : notifyUrlSchema(sent[index])",
            # Without a configuration, URLs can still be used and the tags are greyed out
            "notifyWithoutConfig();",
            "chipElement.classList.add('notify-tags-unavailable');",
            # A day or hour picked on the calendar lists its reminders below it,
            # and a double click starts a new one at that day and hour
            'id="reminder-selection"',
            "reminderCalendarPick(info.date, info.view);",
            "reminderDraftTime || '09:00'",
            "dayMaxEvents: 4,",
            # Picking the same day or hour again unpicks it
            "reminderUnpicked = reminderPicked;",
            # The last send of a reminder with times to come can be cleared
            "body: JSON.stringify({last: reminder.last})",
            # The URL Builder opens in a new tab and is not followed
            'rel="nofollow noopener noreferrer">Click here</a> to get help constructing',
            # The untagged choice is a switch, like the others on the page
            '<input id="notify-url-untagged" type="checkbox">',
            "setNotifyUrls(reminder.urls || [], reminder.tag === '');",
            "sendNotifyStreams(requests,",
            "who.textContent + ' · ' + count;",
            # A linked reminder opens once the services and tags have loaded
            "reminderLoad().then(function () { return notifyReady; })",
            "notifyReady = main_init();",
            "isEnabled && notifyIncludeUntagged()",
            # Saving goes back to the Reminders tab with the form emptied and closed
            "// The Reminder section closes too, so the form is left empty.\n        reminderExpand(false);",
            "reminderRevealing = reminder.next ? {id: reminder.id, at: reminder.next} : null;",
            # An end's picker counts from the start, with its own quick choices
            'data-reminder-from="reminder-date"',
            "A Year Later",
            "reminder-picker-quick button:not([hidden])",
            "if (!date && set === 'end' && reminderUpcomingTimes.length && reminderZoneKnown(zone)) {",
            # A holiday sent once is not a series
            "reminderIsOneOff(reminder.when) || reminder.count === 1",
            # Clear Form refills the start and timezone once the form is reset
            "window.__appriseReminderFormCleared = reminderStopEditing;",
            "window.__appriseReminderFormCleared();",
            # Days and months can be picked all, none or inverted at once
            'data-reminder-pick="reminder-days"',
            'data-reminder-pick="reminder-months"',
            f"/reminder/{self.key}/holidays'",
            "fullcalendar.global.min.js",
            # FullCalendar's look comes from its own stylesheets and theme
            "/s/css/fullcalendar.css?v=7.1.5",
            "/s/css/fullcalendar-classic.css?v=7.1.5",
            "/s/css/fullcalendar-classic-palette.css?v=7.1.5",
            "/s/js/fullcalendar-theme-classic.global.min.js?v=7.1.5",
        ):
            self.assertIn(marker, html)

        # Without stateless sending there are no URL rows, as reminders follow the same rule
        stateless_send = f"'X-Apprise-Config-ID': '{escapejs(self.key)}'"
        self.assertIn(stateless_send, html)
        with override_settings(APPRISE_STATELESS_MODE="disabled"):
            page = self.page()
            self.assertNotIn('id="notify-url-rows"', page)
            self.assertNotIn(stateless_send, page)

        # With reminder URLs turned off, the rows still send directly
        with override_settings(APPRISE_REMINDER_URLS_MAX=0):
            self.assertIn('id="notify-url-rows"', self.page())

        # The schedule sits after the message and before the buttons; the list is on its own tab
        self.assertLess(html.index('id="id_body"'), html.index('id="notify-reminder"'))
        self.assertLess(html.index('id="notify-reminder"'), html.index('id="notify-add-reminder"'))
        self.assertLess(html.index('id="donotify"'), html.index('id="reminders"'))
        self.assertLess(html.index("</form>", html.index('id="donotify"')), html.index('id="reminder-calendar"'))
        # Limits are set on the access page instead
        self.assertNotIn('id="reminder-limits-form"', html)
        # Make recurring uses the same switch as the Review tab's filter.
        self.assertRegex(html, r'<span class="review-selected-filter">\s*<input id="reminder-recurring"')

        with override_settings(APPRISE_REMINDER_ENABLED=False):
            html = self.page()
        for marker in (
            '<a href="#reminders" aria-label=',
            'id="notify-reminder"',
            'id="notify-add-reminder"',
            "fullcalendar.global.min.js",
        ):
            self.assertNotIn(marker, html)

    def test_empty_tab_shows_one_empty_panel(self):
        """With no reminders, the calendar's own empty panel is the only note; Add Reminder covers the rest."""
        html = self.page()
        self.assertIn('id="reminder-heading-add"', html)
        self.assertNotIn('id="reminder-empty"', html)
        self.assertNotIn("No Reminders Yet", html)
        self.assertIn("All pre-saved notifications set to be sent at a later time are listed here.", html)
        # Like Notifications, the tab stays off until the configuration has a URL
        self.assertIn('li a[href="#notify"], .config-overview li a[href="#reminders"]', html)
        # The All view shows the same empty panel as the calendar views
        self.assertIn("reminderAllEmpty.className = 'reminder-all-empty reminder-calendar-empty';", html)
        self.assertIn("reminderAllEmptyText.className = 'reminder-calendar-empty-note';", html)
        self.assertIn("noEventsClass: 'reminder-calendar-empty',", html)
        self.assertIn("noEventsInnerClass: 'reminder-calendar-empty-note',", html)
        self.assertIn("No reminders have been defined for this timeframe.", html)
        # The calendar's buttons take the page's framed look
        self.assertIn("buttonClass: 'reminder-calendar-button',", html)
        self.assertIn("No reminders have been added yet.", html)

    def test_reminders_tab_lists_all_and_picks_a_timezone(self):
        """The tab has an All view of every reminder and a timezone to show times in."""
        html = self.page()
        self.assertRegex(html, r'<label for="reminder-view-zone">Show times in:</label>')
        self.assertIn('aria-controls="reminder-view-zone-list"', html)
        self.assertRegex(html, r'id="reminder-view-zone-reset"[^>]+aria-label="Use my detected timezone"')
        # Option text has no spaces around it, or the dropdown shows them
        self.assertRegex(html, r'<option value="seconds"[^>]*>Seconds</option>')
        self.assertIn("listMonth,timeGridWeek,dayGridMonth,reminderAll", html)
        self.assertIn("buttons: {reminderAll: {text: 'All'}}", html)
        # Calendar times show seconds only for a reminder whose times need them.
        self.assertIn("reminderShowsSeconds(props.reminder.when, props.reminder.start)", html)
        # List rows show the tags and mark a failed send; every past row keeps its buttons
        self.assertIn("None (untagged services only)", html)
        self.assertIn("' is-failed'", html)
        self.assertIn("const clear = reminder.next && reminderButton(", html)
        # The start picks seconds, including a holiday's time of day; the end time does not
        self.assertEqual(len(re.findall(r"data-reminder-seconds\s+aria-haspopup", html)), 1)
        self.assertIn("reminder-picker-second", html)
        # An edit link opens its reminder even after the tabs change the address
        self.assertIn("reminderFromHash(wanted)", html)
        # Pausing a repeating reminder says it pauses the whole series
        self.assertIn("return paused ? 'Resume Series' : 'Pause Series';", html)
        self.assertEqual(html.count("reminderPauseLabel(reminder, paused), async"), 1)
        self.assertIn("actions.append(reminderPauseButton(reminder, reminderPage));", html)
        # Fields Chrome takes for a person or an address get a value it does not know
        self.assertRegex(html, r'<input id="reminder-name"[^>]*autocomplete="apprise-none"')
        self.assertRegex(html, r'<select id="reminder-region"[^>]*autocomplete="apprise-none"')
        self.assertRegex(html, r'<input[^>]*name="title"[^>]*autocomplete="apprise-none"')
        self.assertIn("keyInput.autocomplete = 'apprise-none';", html)
        # One saved timezone, kept in a cookie, is shared by both timezone fields
        self.assertIn("'apprise_reminder_zone'", html)
        self.assertIn("const zone = selected || reminderViewZone;", html)
        self.assertRegex(html, r'<label for="reminder-drift">Drift:</label>')
        # Drift is entered in a unit and saved in seconds
        self.assertRegex(html, r'<select id="reminder-drift-unit"[^>]*>\s*<option value="1">Seconds</option>')
        self.assertIn('<option value="604800">Weeks</option>', html)
        self.assertIn("Number(drift) * reminderDriftSize()", html)
        self.assertIn(f'min="{DRIFT_MIN}"', html)
        self.assertIn(f'max="{DRIFT_MAX}"', html)
        # A holiday shows the drift without the repeat choices
        self.assertIn('<div class="col s12 reminder-every" data-reminder-until>', html)
        self.assertIn('<div class="input-field reminder-every-main" data-reminder-repeat>', html)
        # A negative drift keeps its minus sign
        self.assertIn(r"/^-?\d+$/.test(drift)", html)
        self.assertIn("'Finished'", html)
        # Saving opens the tab at the reminder's first time
        self.assertIn("reminderReveal(saved);", html)
        # The tab shows how many reminders there are, the same as All
        self.assertIn('<span class="reminder-tab-count"></span>', html)

    def test_date_picker_is_served_locally(self):
        """The date picker and its styles come from this server, not a third party."""
        html = self.page()
        self.assertIn("/s/js/air-datepicker.js?v=3.6.0", html)
        self.assertIn("/s/css/air-datepicker.css?v=3.6.0", html)
        self.assertIn('data-reminder-date="reminder-date"', html)
        self.assertNotRegex(html, r'<(script|link)[^>]+(src|href)="https?://')

    def test_attachments_have_their_own_section(self):
        """Files and web addresses are added in one Attachments section, used by sending and by reminders."""
        html = self.page()
        for marker in ('id="notify-attach-rows"', 'id="notify-attach-add"', f"/attach/{self.key}'"):
            self.assertIn(marker, html)

        # Below the message and above the Reminder section
        self.assertLess(html.index('id="id_body"'), html.index('id="notify-attach-rows"'))
        self.assertLess(html.index('id="notify-attach-rows"'), html.index('id="notify-reminder"'))
        # Send Notification passes web addresses on as text for the server to fetch
        self.assertIn("form.append('attach', entry.url);", html)

    def test_preview_explains_a_blocked_address(self):
        """A refused address is explained with the setting to change and a link; the log stays behind it."""
        html = self.page()
        for marker in (
            "function notifyPreviewBlocked(data)",
            "Local network access is turned off",
            "This address is blocked",
            # The setting and link are set as text and a checked web address
            "code.textContent = data.setting;",
            "/^https:\\/\\//.test(data.help)",
            "summary.textContent = 'More Details';",
            # The link reads like every other link away from the site
            "link.rel = 'nofollow noopener noreferrer';",
        ):
            self.assertIn(marker, html)

    def test_hidden_buttons_stay_hidden(self):
        """Materialize buttons still hide when marked hidden; the blocked panel also reads right to left."""
        css = (Path(settings.BASE_DIR) / "static" / "css" / "base.css").read_text(encoding="utf-8")
        for rule in (
            "#reminder-picker .reminder-picker-clear[hidden] {\n  display: none;",
            ".config-list-toggle-all.btn-flat[hidden] {\n  display: none;",
        ):
            self.assertIn(rule, css)

        panel = css[css.index(".notify-attach-blocked {") :]
        self.assertIn("text-align: start;", panel[: panel.index("}")])

    def test_spent_times_are_drawn_as_outlines(self):
        """A time already sent keeps its reminder's colour, but as an outline rather than filled."""
        css = (Path(settings.BASE_DIR) / "static" / "css" / "base.css").read_text(encoding="utf-8")
        for rule in (
            # Week view: no fill, its colour on the edge and text
            "--fc-classic-event-contrast: var(--fc-classic-event);",
            "#reminders .reminder-calendar-block.reminder-event-past {\n  border-color: var(--fc-classic-event);\n"
            "  background-color: var(--reminder-card-bg);",
            # Month view: a ring instead of a dot
            "#reminders .reminder-event-past .reminder-calendar-dot {",
            # List: no fill and a dashed edge, while hovering aside
            "#reminders .reminder-calendar-list .reminder-event-past:not(:hover) {\n  background: transparent;",
            "border: 1px dashed var(--reminder-spent-edge);",
        ):
            self.assertIn(rule, css)

    def test_calendar_controls_read_as_a_sub_heading(self):
        """The calendar's toolbar has the heading's gradient and stays in sight on a wider screen."""
        css = (Path(settings.BASE_DIR) / "static" / "css" / "base.css").read_text(encoding="utf-8")
        toolbar = css[css.index("#reminders .reminder-calendar-toolbar {") :]
        toolbar = toolbar[: toolbar.index("}")]
        self.assertIn("var(--section-heading-start),", toolbar)
        self.assertNotIn("border-left", toolbar)
        wide = css[css.index("@media (min-width: 601px) {\n  #reminders .reminder-calendar-toolbar {") :]
        self.assertIn("position: sticky;", wide[: wide.index("}")])
        # "Show times in" and the search share a row of their own in the toolbar, each filling half until
        # it is too narrow for both
        row = css[css.index("#reminders .reminder-calendar-toolbar .reminder-toolbar-row {") :]
        self.assertIn("flex: 1 1 100%;", row[: row.index("}")])
        halves = "#reminders .reminder-calendar-toolbar .reminder-view-zone,\n"
        halves += "#reminders .reminder-calendar-toolbar #reminder-search-filter {"
        self.assertIn(halves + "\n  flex: 1 1 20rem;", css)
        # Rows and days are spaced only between each other, not above the first or below the last
        days = "#reminders .reminder-calendar-day-body {"
        self.assertIn(days + "\n  display: flex;\n  flex-direction: column;\n  gap: 0.35rem;", css)
        # A result keeps its colour while its row is hovered
        soft = "var(--reminder-pill-soft)"
        self.assertIn(f"background: linear-gradient({soft}, {soft}) var(--reminder-card-bg);", css)
        # The list has no frame; each day is a rounded band, set apart from the day before
        self.assertIn("#reminders .reminder-calendar-list,\n#reminder-calendar .reminder-all-view {\n  border: 0;", css)
        self.assertIn(
            "#reminders .reminder-calendar-day:not(:first-child) .reminder-calendar-day-header::before {\n"
            "  top: 0.75rem;",
            css,
        )
        # Its date and weekday sit in a rounded band drawn behind them
        band = css[css.index("#reminders .reminder-calendar-day-header::before {") :]
        self.assertIn("border-radius: 7px;", band[: band.index("}")])
        # The usage card spans the heading once it no longer fits beside the title
        narrow = "@container (max-width: 40rem) {\n  .page-section-heading__card {\n    flex-basis: 100%;"
        self.assertIn(narrow, css)
        # A spent time hovers in the same grey as a paused one, in both themes
        for theme in ("theme-light.css", "theme-dark.css"):
            colours = (Path(settings.BASE_DIR) / "static" / "css" / theme).read_text(encoding="utf-8")
            paused = colours[colours.index("#reminders .reminder-calendar-root .is-paused {") :]
            grey = re.search(r"--reminder-event-hover: (#[0-9a-f]+);", paused).group(1)
            past = f"#reminders .reminder-calendar-root .reminder-event-past {{\n  --reminder-event-hover: {grey};"
            self.assertIn(past, colours, theme)
        # Cards have no bar down the side either
        card = css[css.index("#reminders .reminder-card {") :]
        self.assertNotIn("border-left", card[: card.index("}")])
        # List rows carry their reminder's colour as a tint, without a bar down the side
        row = css[css.index("#reminders .reminder-calendar-list .reminder-event-time {") :]
        self.assertNotIn("border-left", row[: row.index("}")])

    def test_preview_never_offers_a_file_as_a_page_of_this_site(self):
        """A previewed file is only shown typed when it is a safe picture, sound or video; Download is plain bytes."""
        html = self.page()
        # A browser address for the file belongs to this site, so the download
        # is always plain bytes and opening it in a tab cannot run it.
        self.assertIn("download.href = previewUrl('application/octet-stream');", html)
        # Only these picture types are shown as pictures; SVG is shown as text
        self.assertIn(
            "const NOTIFY_PREVIEW_IMAGES = /^image\\/(png|jpeg|gif|webp|bmp|avif|x-icon|vnd\\.microsoft\\.icon)$/;",
            html,
        )
        self.assertIn("if (NOTIFY_PREVIEW_IMAGES.test(type)) {", html)
        self.assertNotIn("type.startsWith('image/')", html)
        # The remote type is never given to a blob a person can open
        self.assertNotIn("new Blob([await response.arrayBuffer()], {type: type})", html)

    @override_settings(APPRISE_AUTH_REQUIRED=True, APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN, APPRISE_USER="master")
    def test_page_offers_only_what_the_caller_may_do(self):
        """Users see how much of their limits is used; locked users see no reminders; the administrator always does."""
        self.assertTrue(ConfigCache.set_auth(self.key, "alice", "secret", access="user"))
        self.sign_in("alice", "secret", self.key)
        html = self.page()
        self.assertIn('id="notify-add-reminder"', html)
        self.assertIn('id="reminder-usage-count"', html)
        # The usage figures are a card inside the tab's heading, after its title
        tab = html[html.index('<div id="reminders"') :]
        heading = tab[tab.index('class="page-section-heading') : tab.index('id="reminder-scheduler-notice"')]
        self.assertIn('class="reminder-usage page-section-heading__card"', heading)
        self.assertLess(heading.index("page-section-heading__copy"), heading.index("page-section-heading__card"))
        # Add Reminder follows the card, and the administrator has it too
        self.assertLess(heading.index("page-section-heading__card"), heading.index('id="reminder-heading-add"'))
        # The full attachment space alert waits, hidden, on the tab and in the Reminder section
        self.assertEqual(html.count('class="notify-target-guidance reminder-space-full"'), 2)

        # Locked or public: no tab, form, buttons or scripts for its own user
        for access in ("locked", "public"):
            self.assertTrue(ConfigCache.set_access(self.key, access))
            html = self.page()
            for marker in ('<a href="#reminders"', 'id="reminder-form"', 'id="notify-add-reminder"', "remindersInit()"):
                self.assertNotIn(marker, html, access)

        # The administrator still has them on a locked configuration
        self.sign_in("master", "pass")
        self.assertIn('<a href="#reminders"', self.page())

        # The administrator has them on a public configuration, but no usage line
        self.assertTrue(ConfigCache.set_access(self.key, "public"))
        html = self.page()
        self.assertIn('<a href="#reminders"', html)
        self.assertIn('id="reminder-heading-add"', html)
        self.assertIn('id="notify-add-reminder"', html)
        self.assertNotIn('id="reminder-usage-count"', html)
        self.assertNotIn('class="notify-target-guidance reminder-space-full"', html)

        # A disabled configuration has none, even for the administrator
        self.assertTrue(ConfigCache.set_access(self.key, "disabled"))
        html = self.page()
        for marker in ('<a href="#reminders"', 'id="reminder-form"', 'id="notify-add-reminder"', "remindersInit()"):
            self.assertNotIn(marker, html)

    @override_settings(APPRISE_AUTH_REQUIRED=True, APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN, APPRISE_USER="master")
    def test_limits_are_set_on_the_access_page(self):
        """The administrator sets limits on the access page once the configuration has a login."""
        path = f"/auth/{self.key}"
        headers = {"Accept": "text/html"}
        self.sign_in("master", "pass")
        # Without a login the card waits, hidden, and saving one shows it without a reload
        html = self.client.get(path, headers=headers).content.decode()
        card = r'<section id="auth-reminder-limits"\s+class="auth-editor-card auth-reminder-limits-card"'
        self.assertRegex(html, card + r"\s+hidden>")
        # A save always leaves an access record, the same rule the page uses on load
        self.assertIn("authShowReminderLimits(true);", html)
        # A reset hides it again, unless the user's reminders were kept
        self.assertIn("authShowReminderLimits(!resetConfiguration && keepReminders);", html)

        self.assertTrue(ConfigCache.set_auth(self.key, "alice", "secret", access="user"))
        html = self.client.get(path, headers=headers).content.decode()
        self.assertRegex(html, card + r"\s*>")
        self.assertIn('id="reminder-limits-form"', html)
        self.assertIn(f"/reminder/{self.key}/limits", html)
        # The usage figures are filled the same way as on the Reminders tab
        self.assertIn("reminderShowUsage(reminderLimitsUrl)", html)
        # A blank limit falls back to the server's default
        self.assertIn("Leave a field blank to use the server default.", html)
        # Only limits the administrator set fill the fields, only changed ones
        # are sent, and a number the field cannot read is pointed out
        self.assertIn("custom.includes(field[1])", html)
        self.assertIn("count !== reminderLimitsShown.reminders", html)
        self.assertIn("event.target.reportValidity()", html)

        # The user does not see them
        self.sign_in("alice", "secret", self.key)
        self.assertNotIn('id="reminder-limits-form"', self.client.get(path, headers=headers).content.decode())

    @override_settings(APPRISE_AUTH_REQUIRED=True, APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN, APPRISE_USER="master")
    def test_limits_stay_while_kept_reminders_remain(self):
        """Reminders kept after a login is reset keep the limits card shown, after a reload too."""
        self.sign_in("master", "pass")
        self.assertEqual(self.add(headers=_MASTER).status_code, 200)
        html = self.client.get(f"/auth/{self.key}", headers={"Accept": "text/html"}).content.decode()
        self.assertRegex(
            html, r'<section id="auth-reminder-limits"\s+class="auth-editor-card auth-reminder-limits-card"\s*>'
        )

    @override_settings(APPRISE_AUTH_REQUIRED=True, APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN, APPRISE_USER="master")
    def test_seconds_are_offered_only_when_allowed(self):
        """Seconds are hidden from a user held to a minute or more."""
        locked = re.compile(r'<option value="seconds"\s+data-reminder-seconds-locked>')
        self.assertTrue(ConfigCache.set_auth(self.key, "alice", "secret", access="user"))
        self.sign_in("alice", "secret", self.key)
        self.assertRegex(self.page(), locked)
        with override_settings(APPRISE_REMINDER_USER_MIN_INTERVAL=30):
            self.assertNotRegex(self.page(), locked)

        self.sign_in("master", "pass")
        self.assertNotRegex(self.page(), locked)

    def test_scheduler_notice(self):
        """The tab says when no scheduler is running, and checks again each time it opens."""
        notice = re.compile(r'<div id="reminder-scheduler-notice"\s+class="reminder-notice"\s+role="note"\s*(hidden)?>')
        page = self.page()
        self.assertIsNone(notice.search(page).group(1))
        self.assertIn("The scheduler is not running, so reminders are saved but not sent.", page)
        # Kept on the page but hidden, so opening the tab can show it later
        with patch("api.views.ConfigCache.scheduler_running", return_value=True):
            self.assertEqual(notice.search(self.page()).group(1), "hidden")

        # Opening the tab asks the server again
        self.assertIn(f"status: '/status/{self.key}'", page)
        self.assertIn("reminderElement('reminder-scheduler-notice').hidden = status.scheduler_running;", page)
        self.assertIn("    reminderCheckScheduler();\n  };", page)

    def test_tab_icons_match_and_line_up_with_their_labels(self):
        """Each tab's icon takes its label's colour in both themes, and sits level with the label."""
        static = Path(settings.BASE_DIR) / "static" / "css"
        for theme in ("theme-light.css", "theme-dark.css"):
            css = (static / theme).read_text(encoding="utf-8")
            self.assertIn("body .tabs .tab a i {\n  color: inherit !important;", css, theme)

        css = (static / "base.css").read_text(encoding="utf-8")
        self.assertIn("line-height: 1;\n  transform: translateY(1px);", css)
        # With no label beside it, an icon stays in the middle of its tab
        self.assertIn("font-size: 1.45rem;\n  transform: none;", css)

    def test_times_in_another_timezone_are_tagged(self):
        """A reminder told in its own timezone gets a tag naming the one its times use, when they differ."""
        page = self.page()
        self.assertIn("const reminderShownIn = 'Shown in {}';", page)
        own = "if (reminderViewZone === (when.tz || reminderServerZone) || !reminderKeepsOwnZone(when)) {\n"
        self.assertIn(own + "      return null;", page)
        # At the end of a calendar row's last line
        self.assertIn("const shown = reminderShownInTag(reminder);\n    if (shown) {\n      who.append(shown);", page)
        # On a card's Next line, which spans the card, even when it has no next time
        self.assertIn("const shown = reminderShownInTag(reminder);\n    if (shown) {\n      next.append(shown);", page)
        self.assertIn("card.append(next);", page)

    def test_a_finished_card_sits_back(self):
        """A finished card gets a striped fill, softer text and a grey status; its result keeps its colour."""
        self.assertIn("(finished ? ' is-finished' : '')", self.page())
        static = Path(settings.BASE_DIR) / "static" / "css"
        css = (static / "base.css").read_text(encoding="utf-8")
        card = css[css.index("#reminders .reminder-card.is-finished {") :]
        self.assertIn("var(--reminder-finished-stripe)", card[: card.index("}")])
        status = css[css.index("#reminders .reminder-status.is-finished {") :]
        self.assertIn("var(--reminder-finished-soft)", status[: status.index("}")])
        for theme in ("theme-dark.css", "theme-light.css"):
            colours = (static / theme).read_text(encoding="utf-8")
            for name in ("--reminder-finished-stripe:", "--reminder-finished-soft:"):
                self.assertIn(name, colours, theme)

    def test_a_last_send_shows_as_a_coloured_result(self):
        """A card and a calendar row show how the last send went as a pill: an icon, a word, and its reason."""
        page = self.page()
        self.assertIn("function reminderResultPill(last) {", page)
        for look, icon, word in (
            ("''", "check_circle", "Sent"),
            ("' is-warning'", "skip_next", "Skipped"),
            ("' is-warning'", "pause_circle_filled", "Paused"),
            ("' is-failed'", "error", "Failed"),
        ):
            self.assertIn(f"[{look}, '{icon}', '{word}']", page)
        # The full reason is read aloud and shown when hovered
        self.assertIn("spoken.className = 'sr-only';\n    spoken.textContent = reason;", page)
        self.assertIn("pill.title = reason;", page)
        self.assertIn("footer.append(reminderResultPill(reminder.last));", page)
        self.assertIn("row.append(reminderResultPill(reminder.last));", page)
        # A row still to come says whether its reminder is active or paused
        self.assertIn("row.append(reminderPill(...reminderStateLook(reminder)));", page)
        self.assertIn("[' is-warning', 'pause_circle_filled', 'Paused']", page)
        self.assertIn("[' is-upcoming', 'schedule', 'Active']", page)
        self.assertIn("function reminderPill(look, icon, word, reason = word) {", page)
        # Each icon is one the bundled font has; any other name shows as wide text
        codepoints = (Path(settings.BASE_DIR) / "static" / "iconfont" / "codepoints").read_text(encoding="utf-8")
        glyphs = {line.split()[0] for line in codepoints.splitlines() if line.strip()}
        for icon in (
            "check_circle",
            "skip_next",
            "pause_circle_filled",
            "error",
            "schedule",
            "done_all",
            "unfold_less",
            "unfold_more",
        ):
            self.assertIn(icon, glyphs)
        css = (Path(settings.BASE_DIR) / "static" / "css" / "base.css").read_text(encoding="utf-8")
        # Compact, on one line, with its icon and word centred and an edge in its colour
        pill = css[css.index("#reminders .reminder-status {") :]
        for rule in (
            "display: inline-flex;",
            "align-items: center;",
            "white-space: nowrap;",
            "border: 1px solid currentColor;",
        ):
            self.assertIn(rule, pill[: pill.index("}")])
        # A state only sets its colours, so its shape and edge never differ
        for look, rules in re.findall(r"\.reminder-status\.(is-\w+) \{([^}]*)\}", css):
            names = {line.split(":")[0].strip() for line in rules.split(";") if line.strip()}
            self.assertLessEqual(names, {"color", "--reminder-pill-soft"}, look)
        # On a card it sits at the left of the bottom row, centred beside the buttons
        footer = css[css.index("#reminders .reminder-card-footer {") :]
        self.assertIn("align-items: center;", footer[: footer.index("}")])

    def test_calendar_rows_stick_under_the_toolbar(self):
        """While scrolling, the calendar's header rows stop under the toolbar and hide what passes beneath them."""
        page = self.page()
        # The toolbar's height is kept up to date as its controls wrap
        self.assertIn("reminderToolbarWatch.observe(toolbar);", page)
        self.assertIn("style.setProperty('--reminder-toolbar-height'", page)
        css = (Path(settings.BASE_DIR) / "static" / "css" / "base.css").read_text(encoding="utf-8")
        toolbar = css[css.index("  #reminders .reminder-calendar-toolbar {\n    position: sticky;") :]
        # Above the calendar's own sticky rows, which FullCalendar puts at 3
        self.assertIn("z-index: 4;", toolbar[: toolbar.index("}")])
        self.assertIn(
            "  #reminders .reminder-calendar-table-header,\n"
            "  #reminders .reminder-calendar-day-header {\n"
            "    top: var(--reminder-toolbar-height, 0px) !important;",
            css,
        )
        # A list's day band sits above the buttons of the times passing beneath it
        band = css[css.index("\n#reminders .reminder-calendar-day-header {") :]
        self.assertIn("z-index: 2;", band[: band.index("}")])
        self.assertIn("background: var(--fc-classic-background);", band[: band.index("}")])
        # Each sticky row has the page's own colour, so nothing shows through it
        for theme, colour in (("theme-light.css", "#ffffff"), ("theme-dark.css", "#17181c")):
            colours = (Path(settings.BASE_DIR) / "static" / "css" / theme).read_text(encoding="utf-8")
            self.assertIn(f"--fc-classic-background: {colour};", colours, theme)

    def test_timezone_moves_into_the_calendar_toolbar(self):
        """ "Show times in" and the search move into the calendar's toolbar, and back whenever it is drawn again."""
        page = self.page()
        self.assertIn("if (toolbar && row.parentElement !== toolbar) {\n      toolbar.prepend(row);", page)
        # The search sits in the same row as "Show times in"
        tab = page[page.index('<div class="reminder-toolbar-row">') :]
        self.assertLess(tab.index('class="reminder-view-zone"'), tab.index('id="reminder-search-filter"'))
        self.assertIn("    reminderCalendar.render();\n    reminderZoneInToolbar();", page)
        self.assertIn("      datesSet: function (info) {\n        reminderZoneInToolbar();", page)

    def test_phone_toolbar_puts_the_views_on_their_own_row(self):
        """On a phone the title sits between Today and the arrows, with the views spread on the row below."""
        page = self.page()
        self.assertIn("'reminder-calendar-toolbar-section reminder-calendar-toolbar-' + info.name", page)
        self.assertIn("info.hasSelection ? 'reminder-calendar-views' : 'reminder-calendar-arrows'", page)
        css = (Path(settings.BASE_DIR) / "static" / "css" / "base.css").read_text(encoding="utf-8")
        phone = css[css.index("@media (max-width: 600px) {\n  #reminders .reminder-calendar-toolbar-start {") :]
        phone = phone[: phone.index("\n}\n")]
        self.assertIn("#reminders .reminder-calendar-toolbar-start {\n    display: contents;", phone)
        self.assertIn("#reminders .reminder-calendar-arrows {\n    order: 2;", phone)
        self.assertIn("#reminders .reminder-calendar-toolbar-end {\n    flex: 1 1 100%;", phone)
        self.assertIn("#reminders .reminder-calendar-views>* {\n    flex: 1 1 0;", phone)

    @override_settings(APPRISE_AUTH_REQUIRED=True, APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN, APPRISE_USER="master")
    def test_scheduler_notice_tells_the_administrator_how_to_start_it(self):
        """Only the administrator is shown the command that starts the scheduler."""
        command = "<code>python manage.py scheduler</code>"
        self.assertTrue(ConfigCache.set_auth(self.key, "alice", "secret", access="user"))
        self.sign_in("alice", "secret", self.key)
        self.assertNotIn(command, self.page())

        self.sign_in("master", "pass")
        self.assertIn(command, self.page())

    @override_settings(APPRISE_AUTH_REQUIRED=True, APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN, APPRISE_USER="master")
    def test_reset_access_offers_to_keep_reminders(self):
        """The Reset Access dialog can keep the user's reminders when reminders are on."""
        self.assertTrue(ConfigCache.set_auth(self.key, "alice", "secret", access="user"))
        self.sign_in("master", "pass")
        path = f"/auth/{self.key}"
        headers = {"Accept": "text/html"}
        content = self.client.get(path, headers=headers).content.decode()
        self.assertIn('id="swal-keep-reminders"', content)
        # Removing the configuration is on at first; turning it off offers to keep the reminders
        self.assertRegex(content, r'id="swal-reset-configuration"[^>]*aria-checked="true"')
        self.assertRegex(content, r'id="swal-keep-reminders"[^>]*aria-checked="false"\s+hidden>')
        self.assertIn("confirmButtonText: 'Reset Access and Configuration',", content)
        self.assertIn("showChoice(true);", content)
        with override_settings(APPRISE_REMINDER_ENABLED=False):
            self.assertNotIn('id="swal-keep-reminders"', self.client.get(path, headers=headers).content.decode())


class ReminderLoggingTests(ReminderTestCase):
    """What a reminder save logs, to trace one that was not sent."""

    def test_a_save_logs_its_next_time_but_never_its_message(self):
        """A save logs when it is next sent; debug adds its schedule, without its title, body or URLs."""
        with self.assertLogs("django", level="DEBUG") as logs:
            event = loads(self.add({**_DAILY, "urls": ["json://private.example"]}).content)["reminder"]

        rid = event["id"]
        self.assertIn(
            f"INFO:django:REMINDER - 127.0.0.1 - Added reminder {rid} using KEY: {self.key}; "
            f"next {log_time(event['next'], 'Etc/UTC')}",
            logs.output,
        )
        schedule = [line for line in logs.output if f"Reminder {rid} schedule:" in line]
        self.assertEqual(len(schedule), 1)
        self.assertIn('"cron": "0 0 9"', schedule[0])
        self.assertIn('"skip": 0', schedule[0])
        for private in ("Standup", "Time to meet", "private.example"):
            self.assertNotIn(private, "\n".join(logs.output))

        # A paused reminder has no next time to log
        with self.assertLogs("django", level="INFO") as logs:
            self.send("patch", f"/reminder/{self.key}/{rid}/", {"enabled": False})

        self.assertIn(
            f"INFO:django:REMINDER - 127.0.0.1 - Updated reminder {rid} using KEY: {self.key}; next paused",
            logs.output,
        )

    def test_a_save_warns_when_no_scheduler_will_send_it(self):
        """Saving a reminder with no scheduler running warns, as nothing sends it until one starts."""
        with self.assertLogs("django", level="WARNING") as logs:
            rid = loads(self.add().content)["reminder"]["id"]

        self.assertIn(
            f"WARNING:django:REMINDER - 127.0.0.1 - No scheduler is running; reminder {rid} is not sent "
            "until one starts",
            logs.output,
        )

        # Quiet with a scheduler running, and for a paused reminder
        with (
            patch("api.views.ConfigCache.scheduler_running", return_value=True),
            self.assertLogs("django", level="INFO") as logs,
        ):
            self.add()

        with self.assertLogs("django", level="INFO") as quiet:
            self.add({**_DAILY, "enabled": False})

        self.assertFalse([line for line in logs.output + quiet.output if line.startswith("WARNING")])

    def test_a_test_send_names_the_client(self):
        """A test send from the web logs the client's address, like other web requests."""
        rid = loads(self.add().content)["reminder"]["id"]
        with patch("api.scheduler.prepare_send", return_value=None) as prepare:
            self.send("post", f"/reminder/{self.key}/{rid}/test/")

        self.assertEqual(prepare.call_args.kwargs["who"], "127.0.0.1")


class ReminderDiagnosticsTests(ReminderTestCase):
    """Copy what traces a reminder, for a support ticket."""

    def test_diagnostics_show_where_it_sends_but_never_its_message_or_secrets(self):
        """Diagnostics hold the schedule, tag and hidden URLs, but never the message, passwords or Config ID."""
        rid = loads(
            self.add(
                {
                    **_DAILY,
                    "title": "Private title",
                    "urls": ["json://user:secretpass@private.example"],
                    "tag": "family",
                }
            ).content
        )["reminder"]["id"]

        response = self.client.get(f"/reminder/{self.key}/{rid}/diagnostics/")
        self.assertEqual(response.status_code, 200)
        diagnostics = loads(response.content)["diagnostics"]
        reminder = diagnostics["reminder"]
        self.assertEqual((reminder["id"], reminder["name"], reminder["tag"]), (rid, "Standup", "family"))
        self.assertEqual(reminder["when"], _DAILY["when"])
        self.assertEqual(len(reminder["urls"]), 1)
        self.assertTrue(reminder["urls"][0].startswith("json://"))
        # Times read as UTC dates and times
        self.assertTrue(reminder["next"].endswith("+00:00"))
        self.assertTrue(diagnostics["copied"].endswith("+00:00"))
        self.assertEqual(diagnostics["server"]["tz"], settings.TIME_ZONE)
        self.assertEqual(len(diagnostics["upcoming"]), 5)
        self.assertEqual(
            set(diagnostics["versions"]), {"apprise-api", "apprise", "dateblock", "holidays", "python", "tzdata"}
        )
        for private in ("Private title", "Time to meet", "secretpass", self.key):
            self.assertNotIn(private, response.content.decode())

        # Redacted: no name, tag or address, but still one URL and its scheme
        response = self.client.get(f"/reminder/{self.key}/{rid}/diagnostics/?privacy=yes")
        reminder = loads(response.content)["diagnostics"]["reminder"]
        self.assertEqual(
            (reminder["name"], reminder["tag"], reminder["urls"]), ("(redacted)", "(redacted)", ["json://"])
        )
        for private in ("Standup", "family", "private.example"):
            self.assertNotIn(private, response.content.decode())

        # A missing reminder, and reminders that cannot be read
        self.assertEqual(self.client.get(f"/reminder/{self.key}/{'0' * 32}/diagnostics/").status_code, 404)
        with patch("api.views.ConfigCache.read_reminders", return_value=None):
            self.assertEqual(self.client.get(f"/reminder/{self.key}/{rid}/diagnostics/").status_code, 500)

        # Refused to anyone who may not use the configuration's reminders
        with patch("api.views.explain_reminder_refusal", return_value="No"):
            self.assertEqual(self.client.get(f"/reminder/{self.key}/{rid}/diagnostics/").status_code, 403)

    def test_each_reminder_offers_its_diagnostics(self):
        """Reminder cards and every calendar row offer Diagnostics, and every failure reason has words."""
        html = self.client.get(f"/cfg/{self.key}", headers={"Accept": "text/html"}).content.decode()
        self.assertIn("reminderDiagnosticsButton(page.itemUrl(reminder.id, 'diagnostics/'))", html)
        # Upcoming rows follow the card's order, so their buttons line up with past rows
        send = "reminderSendButton(reminderItemUrl(reminder.id, 'test/')),\n"
        self.assertIn(send + "        reminderDiagnosticsButton(reminderItemUrl(reminder.id, 'diagnostics/')),", html)
        # Every past row uses the card's own buttons; a reminder with times
        # still to come clears just that result instead of being deleted
        self.assertIn("const actions = reminderActions(reminder, reminderPage, clear);", html)
        # A click on a row, away from its buttons, opens the reminder
        self.assertIn("if (!info.jsEvent.target.closest('button')) {\n      reminderPage.onEdit(", html)
        self.assertIn("if (!remove && (reminder.enabled === false || reminder.next)) {", html)
        # Coloured by the page's highlighter, keeping its indentation
        self.assertIn("code.innerHTML = hljs.highlight(shown, {language: 'json'}).value;", html)
        # Links to how to read them, and reads left to right
        self.assertIn("help.href = 'https://appriseit.com/server/reference/reminder-diagnostics/';", html)
        # The link, then the switch, beside the buttons, so both stay in sight while the code scrolls
        self.assertIn("Swal.getActions().prepend(help, toggle);", html)
        self.assertIn("customClass: {popup: 'reminder-diagnostics-popup'},", html)
        # Shown and copied redacted unless the switch is turned off; both are
        # read before Copy is pressed
        self.assertIn("[url, url + '?privacy=yes'].map(", html)
        self.assertIn('<input type="checkbox" checked>', html)
        self.assertIn("appriseCopyToClipboard('```json\\n' + (redact.checked ? redacted : text) + '\\n```');", html)
        self.assertNotIn("showDenyButton: true,\n      confirmButtonText: '", html)
        for reason in ("late", "idle", "urls", "config", "attach", "error"):
            self.assertRegex(html, rf"\n    {reason}: '")
