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
"""Drive the web interface in a real browser.

- Needs Playwright and a Chromium (Playwright's own, or an installed Chrome).
- Skipped when neither is there, unless APPRISE_BROWSER_TESTS=required (CI).
- Always skipped with APPRISE_BROWSER_TESTS=skip.
"""

import base64
import calendar
import json
import os
import re
import sys
import time
import unittest
from unittest import mock
from urllib.parse import quote

from apprise.manager_plugins import NotificationManager
from django.conf import settings
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import override_settings
from django.urls import resolve

try:
    from playwright.sync_api import Error as PlaywrightError, expect, sync_playwright
except ImportError:  # pragma: no cover
    sync_playwright = None

KEY = "browser_tag_field"

# The plugins Apprise knows, shared by every test and the server.
N_MGR = NotificationManager()

# Tag names that would run script, or upset a plain object, if shown as markup.
HOSTILE_TAGS = [
    "<img/src/onerror=window.__xss=1>",
    "<svg/onload=window.__xss=2>",
    "&ltb&gt",
    "quote\"tag'",
    "__proto__",
    "constructor",
]

# Anything a tag name turned into a live element, in the chosen tags or the
# suggestions (the only places tag names are drawn).
MARKUP_FOUND = """() => {
  const drawn = '#notify .chips .chip, #notify .autocomplete-content li';
  const inside = [...document.querySelectorAll(drawn)].flatMap(item => [...item.querySelectorAll('*')]);
  const live = inside.filter(element => element.matches('img, svg, script, iframe, object'));
  const handlers = inside.filter(function (element) {
    return [...element.attributes].some(function (attribute) { return attribute.name.startsWith('on'); });
  });
  return live.length + handlers.length;
}"""

# Exactly one configuration row is left after a search.
SHOWN_ROWS_IS_ONE = (
    "document.querySelectorAll('.config-list-item:not(.config-list-header):not(.list-search-hidden)').length === 1"
)

# A page has settled once it asked for nothing new for this many seconds.
QUIET_TIME = 0.5

# How many seconds a page has to settle before its test fails.
SETTLE_LIMIT = 30

# The requests that read a URL, or the fields of one.
RESOLVE = re.compile(r"/resolve")

# Counts each answer the page has read, in window.answersRead.
ANSWERS_READ = """(() => {
  const read = Response.prototype.json;
  window.answersRead = 0;
  Response.prototype.json = function () {
    return read.call(this).then(function (value) {
      window.answersRead++;
      return value;
    });
  };
})()"""

# The tags chosen so far, as the tag field holds them.
CHOSEN_TAGS = "() => M.Chips.getInstance(document.querySelector('#notify .chips')).chipsData.map(c => c.id)"


def _reminder(name):
    """Return a daily reminder, sent to the "family" tag, as JSON."""
    return json.dumps({"name": name, "body": "Time", "tag": "family", "when": {"tz": "Etc/UTC", "cron": "0 0 9"}})


def _server_cache():
    """Return the ConfigCache the server's views use.

    - The views are loaded under a second module name, so they hold their own
      copy; anything stored or patched on another copy does not reach them.
    """
    return sys.modules[resolve("/cfg/").func.__module__].ConfigCache


def _stored_keys(keys):
    """Pretend these Config IDs are stored, where the server's views look them up."""
    return mock.patch.object(_server_cache(), "keys", return_value=keys)


def _launch(playwright):
    """Start Playwright's Chromium, or else an installed Chrome; None when neither starts."""
    for options in ({}, {"channel": "chrome"}):
        try:
            return playwright.chromium.launch(**options)
        except PlaywrightError:
            continue
    return None  # pragma: no cover


# The page's scripts and styles, served the same way as by the development server.
@override_settings(STATICFILES_DIRS=(os.path.join(settings.BASE_DIR, "static"),))
class BrowserTestCase(StaticLiveServerTestCase):
    """Starts one browser for a class of tests, and fails a test on any script error."""

    # The app keeps no database.
    databases = set()

    # How configurations are stored during each test (hash, simple or disabled).
    store_mode = "hash"

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        mode = os.environ.get("APPRISE_BROWSER_TESTS")
        if mode == "skip":  # pragma: no cover
            super().tearDownClass()
            raise unittest.SkipTest("APPRISE_BROWSER_TESTS=skip")

        required = mode == "required"
        cls.playwright = sync_playwright().start() if sync_playwright else None
        cls.browser = _launch(cls.playwright) if cls.playwright else None
        if cls.browser is None:  # pragma: no cover
            if cls.playwright:
                cls.playwright.stop()
            super().tearDownClass()
            if required:
                raise RuntimeError("APPRISE_BROWSER_TESTS=required, but no browser could be started")
            raise unittest.SkipTest("Playwright and a Chromium browser are needed for browser tests")

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        super().tearDownClass()

    def setUp(self):
        # The storage mode is set on the server's copy for every test, so the
        # order the tests run in never changes what the server sees.
        self.cache = _server_cache()
        store_mode = mock.patch.object(self.cache, "mode", self.store_mode)
        store_mode.start()
        self.addCleanup(store_mode.stop)

        self.context = self.browser.new_context()
        self.page = self.context.new_page()
        self.errors = []
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        self.page.on("console", self.console_error)
        self.page.on("response", self.failed_response)

        # The requests still waiting for an answer, and when one last started or ended.
        self.waiting = set()
        self.last_request = time.monotonic()
        self.page.on("request", self.request_started)
        self.page.on("requestfinished", self.request_ended)
        self.page.on("requestfailed", self.request_ended)

    def tearDown(self):
        self.context.close()
        # A test passes only when no page it opened reported a script error.
        self.assertEqual(self.errors, [])

    def console_error(self, message):
        """Keep each error the page logs, except the browser's note about a failed download."""
        # A failed download is kept by failed_response(), with its address.
        if message.type == "error" and not message.text.startswith("Failed to load resource"):
            self.errors.append(message.text)

    def failed_response(self, response):
        """Keep each file or request the page could not load; the page itself may be an error page."""
        if response.status >= 400 and response.request.resource_type != "document":
            self.errors.append(f"{response.status} {response.request.method} {response.url}")

    def open(self, path):
        """Open a page of the live server and wait for it to settle."""
        # Requests of the page being left no longer matter.
        self.waiting.clear()
        self.page.goto(f"{self.live_server_url}{path}")
        self.settle()

    def request_started(self, request):
        """Note a request the page is waiting for."""
        self.waiting.add(request)
        self.last_request = time.monotonic()

    def request_ended(self, request):
        """Note that a request was answered, or given up on."""
        self.waiting.discard(request)
        self.last_request = time.monotonic()

    def settle(self):
        """Wait until every request is answered and no new one starts for a moment.

        - Playwright's own "networkidle" signal sometimes never comes for a
          page that has fully loaded, so the requests are followed here.
        """
        started = time.monotonic()
        while self.waiting or time.monotonic() - max(started, self.last_request) < QUIET_TIME:
            if time.monotonic() - started > SETTLE_LIMIT:
                self.fail(f"{self.page.url} did not settle, waiting for: {[request.url for request in self.waiting]}")

            # Also lets Playwright report the requests that started or ended.
            self.page.wait_for_timeout(50)


class TagFieldBrowserTests(BrowserTestCase):
    """The tag field still works, and stays safe, with the bundled Materialize."""

    def setUp(self):
        super().setUp()
        tags = "\n".join(f"        - {json.dumps(tag)}" for tag in ["family", *HOSTILE_TAGS])
        config = f"urls:\n  - json://localhost:\n      tag:\n{tags}\n"
        self.assertTrue(self.cache.put(KEY, config, "yaml"))
        self.open(f"/cfg/{KEY}#notify")
        self.field = self.page.locator("#notify .chips input")
        self.field.wait_for()

    def tearDown(self):
        self.cache.clear(KEY)
        super().tearDown()

    def suggestions(self, typed=""):
        """Return the text of each suggestion shown under the tag field, once they match what was typed."""
        self.page.wait_for_function(
            """(typed) => {
              const items = [...document.querySelectorAll('#notify .autocomplete-content li')];
              return items.length > 0 && items.every(item => item.textContent.includes(typed));
            }""",
            arg=typed,
        )
        return [text.strip() for text in self.page.locator("#notify .autocomplete-content li").all_text_contents()]

    def test_selected_fields_share_one_highlight(self):
        """Every kind of field shows the same border and ring when selected, in both themes.

        - The browser's own blue outline never shows
        """
        fields = {
            "tags": ("#notify .chips input.input", "#notify .chips"),
            "title": ("#id_title", "#id_title"),
            "body": ("#id_body", "#id_body"),
            "url": ("#notify .notify-url", "#notify .notify-url"),
            "type": ("#notify .notify-top-row input.select-dropdown", "#notify .notify-top-row input.select-dropdown"),
        }
        for theme in ("light", "dark"):
            self.context.add_cookies([{"name": "theme", "value": theme, "url": self.live_server_url}])
            self.page.reload()
            self.settle()
            self.page.locator("#notify-url-add").click()
            looks = {}
            for name, (field, box) in fields.items():
                self.page.locator(field).first.focus()
                looks[name] = self.page.locator(box).first.evaluate(
                    """box => {
                      box.getAnimations().forEach(animation => animation.finish());
                      const look = getComputedStyle(box);
                      return [look.borderTopColor, look.boxShadow, look.outlineStyle,
                              getComputedStyle(box.parentElement).outlineStyle];
                    }"""
                )

            with self.subTest(theme=theme):
                self.assertEqual(looks, dict.fromkeys(fields, looks["body"]))
                self.assertIn("0px 0px 0px 3px", looks["body"][1])
                self.assertEqual(looks["body"][2:], ["none", "none"])

    def test_hostile_tag_names_are_shown_as_plain_text(self):
        """Tag names that look like markup are listed as text, and none of them runs."""
        self.field.click()
        shown = self.suggestions()
        for tag in HOSTILE_TAGS:
            self.assertIn(tag, shown)
        self.assertEqual(self.page.evaluate(MARKUP_FOUND), 0)

        # Choosing one adds it as a tag, still as text
        self.field.press_sequentially("onerror")
        self.suggestions("onerror")
        self.page.locator("#notify .autocomplete-content li", has_text="onerror").first.click()
        self.assertIn(HOSTILE_TAGS[0], self.page.evaluate(CHOSEN_TAGS))
        self.assertEqual(self.page.evaluate(MARKUP_FOUND), 0)
        self.assertIsNone(self.page.evaluate("window.__xss"))

    def test_tags_are_suggested_added_and_removed(self):
        """Typing narrows the suggestions, Enter adds a tag without sending the form, and a tag can be removed."""
        self.field.click()
        self.field.press_sequentially("fam")
        self.assertEqual(self.suggestions("fam"), ["family"])

        page_url = self.page.url
        self.field.press_sequentially("ily")
        self.field.press("Enter")
        self.page.wait_for_function(f"({CHOSEN_TAGS})().includes('family')")
        self.assertEqual(self.page.url, page_url)

        # Clicking a suggestion adds it, not the text typed so far, and a name
        # such as __proto__ is an ordinary tag
        self.field.press_sequentially("proto")
        self.suggestions("proto")
        self.page.locator("#notify .autocomplete-content li", has_text="__proto__").first.click()
        self.assertEqual(self.page.evaluate(CHOSEN_TAGS), ["family", "__proto__"])

        self.page.locator("#notify .chips .chip", has_text="family").locator(".close").click()
        self.assertEqual(self.page.evaluate(CHOSEN_TAGS), ["__proto__"])


@override_settings(
    APPRISE_AUTH_REQUIRED=True,
    APPRISE_BASIC_AUTH_TOKEN=base64.b64encode(b"master:pass").decode(),
    APPRISE_USER="master",
    APPRISE_ADMIN=True,
    APPRISE_STATEFUL_MODE="simple",
)
class PageBrowserTests(BrowserTestCase):
    """Each page loads and its main controls work, signed in as the administrator."""

    store_mode = "simple"

    def setUp(self):
        super().setUp()
        self.assertTrue(self.cache.put(KEY, "urls:\n  - json://localhost:\n      tag: family\n", "yaml"))
        self.assertTrue(self.cache.set_auth(KEY, "alice", "secret", access="user"))
        self.open("/login")
        self.page.fill("input[name=username]", "master")
        self.page.fill("input[name=password]", "pass")
        with self.page.expect_navigation():
            self.page.press("input[name=password]", "Enter")

    def tearDown(self):
        self.cache.clear(KEY)
        self.cache.clear_auth(KEY)
        super().tearDown()

    def view_tab(self, name):
        """The calendar's button for the view called [name]."""
        return self.page.get_by_role("tab", name=f"{name} view")

    def list_next_month(self):
        """Show next month's reminder list, which always holds times still to come."""
        self.view_tab("List").click()
        self.page.get_by_role("button", name=re.compile(r"^Next ")).click()

    def test_every_page_loads_without_script_errors(self):
        """The main pages, and each configuration tab, run without a script error."""
        with _stored_keys([KEY]):
            for path in ("/", "/details", "/cfg", "/reminders", f"/auth/{KEY}"):
                self.open(path)
        self.open(f"/cfg/{KEY}")
        for tab in ("#config", "#review", "#notify", "#reminders", "#overview"):
            self.page.click(f".tabs.config-overview a[href='{tab}']")
            self.page.wait_for_selector(f"{tab}.active, {tab}[style*='block']", state="attached")

        # Every menu keeps the label the server gave it, and opens when clicked.
        served = self.page.request.get(f"{self.live_server_url}/cfg/{KEY}").text()
        labelled = re.findall(r'<label for="([^"]+)"', served)
        self.page.click(".tabs.config-overview a[href='#notify']")
        lost = self.page.evaluate(
            """(labelled) => [...document.querySelectorAll('select:not(.browser-default)')]
              .filter(s => labelled.includes(s.id) && !document.querySelector('label[for="' + s.id + '"]'))
              .map(s => s.id)""",
            labelled,
        )
        self.assertEqual(lost, [])
        self.page.locator("#notify .select-wrapper input.select-dropdown").first.click()
        self.page.locator("#notify .select-wrapper .dropdown-content").first.wait_for()

    def test_review_copy_gives_the_full_url(self):
        """Each Review card shows its own URL masked, and its copy button copies that one in full."""
        self.assertTrue(
            self.cache.put(KEY, "urls:\n  - json://one:first@localhost\n  - json://two:second@example.com\n", "yaml")
        )
        self.open(f"/cfg/{KEY}#review")
        copy = self.page.locator("#url-list .copy-url-btn").nth(1)
        copy.wait_for()
        shown = self.page.locator("#url-list code.url-text").nth(1)
        expect(shown).to_contain_text("example.com")
        expect(shown).not_to_contain_text("second")
        self.page.evaluate(
            "() => { window.copied = []; navigator.clipboard.writeText = async (text) => window.copied.push(text); }"
        )
        copy.click()
        self.page.wait_for_function("() => window.copied.length")
        self.assertIn("json://two:second@example.com", self.page.evaluate("() => window.copied[0]"))

    def test_review_tags_light_up_when_pointed_at(self):
        """In both themes a Review tag lights up when pointed at, and a picked one keeps readable text."""
        chip = self.page.locator("#url-list .url-tags .chip").nth(1)

        def look(pointed):
            """Return the tag's text, fill, gradient and edge colours, pointed at or not."""
            if pointed:
                chip.hover()
            else:
                self.page.mouse.move(0, 0)

            # Wait out the colour change before reading it
            self.page.wait_for_timeout(250)
            return chip.evaluate(
                "chip => { const s = getComputedStyle(chip);"
                " return [s.color, s.backgroundColor, s.backgroundImage, s.borderColor]; }"
            )

        for theme in ("dark", "light"):
            self.open(f"/cfg/{KEY}?theme={theme}#review")
            chip.wait_for()

            # Not picked: its text, fill and edge all change
            resting, pointed = look(False), look(True)
            for part in (0, 1, 3):
                self.assertNotEqual(resting[part], pointed[part], (theme, part))

            # Picked: a brighter gradient, with the same text and edge
            chip.click()
            resting, pointed = look(False), look(True)
            self.assertNotEqual(resting[2], pointed[2], theme)
            self.assertEqual((resting[0], resting[3]), (pointed[0], pointed[3]), theme)

    def test_configuration_format_label_sits_above_its_menu(self):
        """The Format label on the Configuration tab is shown above its menu, not on top of it."""
        self.open(f"/cfg/{KEY}#config")
        gap = self.page.evaluate(
            """() => {
              const label = document.querySelector('#addconfig label[for="id_format"]');
              const menu = label.parentElement.querySelector('.select-wrapper');
              return menu.getBoundingClientRect().top - label.getBoundingClientRect().bottom;
            }"""
        )
        self.assertGreaterEqual(gap, 0)

    def test_reset_dialog_starts_with_removing_the_configuration(self):
        """Reset Access removes the configuration unless switched off, which then offers to keep reminders."""
        self.open(f"/auth/{KEY}")
        self.page.click("#auth-remove")
        switch = self.page.locator("#swal-reset-configuration")
        switch.wait_for()
        self.assertEqual(switch.get_attribute("aria-checked"), "true")
        self.assertFalse(self.page.is_visible("#swal-keep-reminders"))
        self.assertEqual(self.page.inner_text(".swal2-confirm"), "Reset Access and Configuration")

        switch.click()
        self.assertEqual(switch.get_attribute("aria-checked"), "false")
        self.assertTrue(self.page.is_visible("#swal-keep-reminders"))
        self.assertEqual(self.page.inner_text(".swal2-confirm"), "Reset User Access")
        # Leave without resetting anything
        self.page.click(".swal2-cancel")
        self.assertTrue(self.cache.get_auth_record(KEY))

    def test_details_search_and_first_field(self):
        """The service search filters and clears, and choosing a service moves to its first field."""
        self.open("/details")
        self.page.fill("#details-search", "no-such-service")
        self.page.locator("#details-search-no-match").wait_for()
        self.page.click(".list-search-clear")
        self.page.locator("#details-search-no-match").wait_for(state="hidden")
        self.assertEqual(self.page.input_value("#details-search"), "")

        # Africa's Talking has one schema, shown as text that focus passes by
        self.page.fill("#details-search", "africas")
        self.page.locator(".details-service:visible").first.click()
        self.page.wait_for_function("document.activeElement && document.activeElement.closest('#details-service')")
        focused = self.page.evaluate("document.activeElement.closest('[data-field]').dataset.field")
        self.assertNotEqual(focused, "schema")
        self.assertTrue(self.page.locator("[data-field=schema] input").evaluate("i => i.readOnly"))

    def test_details_long_value_is_not_checked_against_its_pattern(self):
        """A field marks a short value that breaks its pattern, but takes a longer one than 256 unchecked."""
        self.open("/details")
        self.page.fill("#details-search", "ryver")
        self.page.locator(".details-service:visible").first.click()
        field = self.page.locator("[data-field=organization] input")

        marked = re.compile(r"\bis-invalid\b")
        field.fill("!")
        expect(field).to_have_class(marked)
        field.fill("!" * 257)
        expect(field).not_to_have_class(marked)
        field.fill("!" * 256)
        expect(field).to_have_class(marked)

    def test_details_incomplete_url_cannot_be_copied(self):
        """A loadable URL with missing fields cannot be copied from either builder entry point."""
        self.open("/details")
        self.page.fill("#details-paste-url", "viber://token")
        self.page.click("#details-parse")
        expect(self.page.locator("#details-url-missing")).to_be_visible()
        expect(self.page.locator("#details-copy")).to_be_disabled()
        expect(self.page.locator("#details-url")).to_have_value("")
        with self.page.expect_response(RESOLVE):
            self.page.locator("[data-field=token] input").fill("other-token")
        expect(self.page.locator("#details-copy")).to_be_disabled()
        with self.page.expect_response(RESOLVE):
            self.page.locator("[data-field=targets] input").fill("abc")
        expect(self.page.locator("#details-copy")).to_be_enabled()

    def test_details_parse_is_ready_again_after_the_page_changes(self):
        """
        Parse reads the same pasted URL again once:
        - the paste box is cleared and filled again
        - another service is chosen
        - a field is changed
        """
        parse = self.page.locator("#details-parse")
        host = self.page.locator("[data-field=host] input")
        self.open("/details")
        self.page.fill("#details-paste-url", "json://example.com")
        with self.page.expect_response(RESOLVE):
            parse.click()
        expect(host).to_have_value("example.com")
        expect(parse).to_be_disabled()

        self.page.fill("#details-paste-url", "")
        expect(parse).to_be_disabled()
        self.page.fill("#details-paste-url", "json://example.com")
        expect(parse).to_be_enabled()
        with self.page.expect_response(RESOLVE):
            parse.click()
        expect(parse).to_be_disabled()

        self.page.fill("#details-search", "africas")
        self.page.locator(".details-service:visible").first.click()
        expect(parse).to_be_enabled()
        with self.page.expect_response(RESOLVE):
            parse.click()
        expect(host).to_have_value("example.com")
        expect(parse).to_be_disabled()

        host.fill("other.example")
        expect(parse).to_be_enabled()

    def test_details_parse_and_field_changes_never_undo_each_other(self):
        """
        With a slow server, the newest of a parse and a field change wins:
        - Parse pressed after a field change reads the pasted URL
        - a field change made while Parse waits is kept
        - a pasted URL no service reads still sends the changed fields
        - a request that fails keeps the form, and Parse can try again
        - a failed Parse leaves a URL that was already made
        - changing the pasted URL while it is read drops its answer
        - a failed Parse finishes making a URL it interrupted
        - the URL is neither shown nor copied while a field change waits
        """
        parse = self.page.locator("#details-parse")
        host = self.page.locator("[data-field=host] input")
        copy = self.page.locator("#details-copy")
        url = self.page.locator("#details-url")
        held = self.hold_answers()
        self.page.clock.install()
        self.open("/details")
        self.page.fill("#details-paste-url", "json://example.com")
        parse.click()
        self.release(held)
        expect(host).to_have_value("example.com")

        # Time only moves when the test says so
        self.page.clock.pause_at(self.page.evaluate("Date.now()") + 1000)

        host.fill("other.example")
        expect(copy).to_be_disabled()
        url.focus()
        expect(url).to_have_value("")
        parse.click()
        self.page.clock.run_for(1000)
        self.release(held)
        expect(host).to_have_value("example.com")
        expect(parse).to_be_disabled()
        expect(copy).to_be_enabled()
        self.page.fill("#details-paste-url", "json://typed.example")
        self.page.fill("#details-paste-url", "json://example.com")
        self.page.wait_for_timeout(100)
        self.assertEqual(held, [])
        expect(copy).to_be_enabled()

        host.fill("other.example")
        parse.click()
        host.fill("mine.example")
        self.release(held)
        self.page.clock.run_for(1000)
        self.release(held)
        expect(url).to_have_value(re.compile("mine.example"))
        expect(host).to_have_value("mine.example")
        expect(parse).to_be_enabled()
        expect(copy).to_be_enabled()

        host.fill("edited.example")
        self.page.fill("#details-paste-url", "nosuchservice://example.com")
        parse.click()
        self.release(held)
        expect(self.page.locator("#details-paste-error")).to_be_visible()
        self.release(held)
        expect(url).to_have_value(re.compile("edited.example"))
        expect(copy).to_be_enabled()

        self.page.fill("#details-paste-url", "json://example.com")
        host.fill("kept.example")
        parse.click()
        self.asked(held)
        held.pop(0).abort()
        expect(self.page.locator("#details-paste-error")).to_be_visible()
        expect(host).to_have_value("kept.example")
        expect(parse).to_be_enabled()
        self.release(held)
        expect(url).to_have_value(re.compile("kept.example"))

        self.page.fill("#details-paste-url", "json://other.example")
        parse.click()
        self.asked(held)
        held.pop(0).abort()
        expect(self.page.locator("#details-paste-error")).to_be_visible()
        expect(url).to_have_value(re.compile("kept.example"))
        expect(copy).to_be_enabled()
        self.page.wait_for_timeout(100)
        self.assertEqual(held, [])

        parse.click()
        self.asked(held)
        self.page.fill("#details-paste-url", "")
        self.release(held)
        expect(host).to_have_value("kept.example")
        expect(self.page.locator("#details-paste-error")).to_be_hidden()
        expect(parse).to_be_disabled()

        host.fill("last.example")
        self.page.fill("#details-paste-url", "json://other.example")
        parse.click()
        self.asked(held)
        self.page.fill("#details-paste-url", "json://another.example")
        self.asked(held, count=2)
        self.release(held)
        expect(host).to_have_value("last.example")
        expect(url).to_have_value(re.compile("last.example"))
        expect(parse).to_be_enabled()

        # A URL the server reads but can't load has its fields' URL made
        # again; a failed Parse pressed meanwhile starts that over.
        self.page.fill("#details-paste-url", "json://example.com?method=BAD")
        parse.click()
        self.release(held)
        self.asked(held)
        self.page.fill("#details-paste-url", "json://other.example")
        parse.click()
        self.asked(held, count=2)
        held.pop(1).abort()
        expect(self.page.locator("#details-paste-error")).to_be_visible()
        self.asked(held, count=2)
        self.release(held)

    def test_details_service_chosen_while_parse_waits_stays_chosen(self):
        """A service the server can't use, chosen while Parse waits, is not replaced by the parsed URL."""
        held = self.hold_answers()
        # Turned off for this test only
        form_off = mock.patch.object(N_MGR["form"], "enabled", False)
        form_off.start()
        self.addCleanup(form_off.stop)
        self.open("/details?all=yes")
        self.page.fill("#details-paste-url", "json://example.com")
        self.page.click("#details-parse")
        self.asked(held)
        self.page.fill("#details-search", "form")
        chosen = self.page.locator(".details-service:visible:has(.is-disabled)").first
        chosen.click()
        self.release(held)
        expect(chosen).to_have_attribute("aria-pressed", "true")
        expect(self.page.locator("#details-disabled")).to_be_visible()

    def hold_answers(self):
        """Hold each request that reads a URL until release(); call it before the page opens."""
        held = []
        self.page.add_init_script(ANSWERS_READ)
        self.page.route(RESOLVE, lambda route: held.append(route))
        return held

    def asked(self, held, count=1):
        """Wait for the page to ask the server something, or this many things."""
        for _ in range(250):
            if len(held) >= count:
                return
            self.page.wait_for_timeout(20)
        self.fail("The page never asked the server")

    def release(self, held):
        """Let every held request through, and wait until the page has read each answer."""
        self.asked(held)
        read = self.page.evaluate("window.answersRead") + len(held)
        while held:
            held.pop(0).continue_()
        for _ in range(250):
            if self.page.evaluate("window.answersRead") >= read:
                return
            self.page.wait_for_timeout(20)
        self.fail("The page never read the server's answer")

    def test_phone_menu_keeps_the_header_tooltips(self):
        """
        The header's controls move into the phone menu and back:
        - their tooltips still show in the menu and after the move back
        - the menu lists Get Apprise Mobile only once
        """
        theme = self.page.locator("#theme-toggle")
        tooltip = self.page.locator(".material-tooltip", has_text="Toggle light / dark theme")
        self.page.set_viewport_size({"width": 390, "height": 844})
        self.open("/")
        self.page.click("#mobile-menu-open")
        expect(self.page.locator(".mobile-menu-footer #theme-toggle")).to_be_visible()
        expect(self.page.locator(".mobile-menu-footer [data-mobile-app-open]")).to_be_hidden()
        expect(self.page.locator(".side-nav-item[data-mobile-app-open]")).to_be_visible()
        theme.hover()
        expect(tooltip).to_be_visible()

        self.page.keyboard.press("Escape")
        self.page.set_viewport_size({"width": 1280, "height": 800})
        expect(self.page.locator(".nav-actions #theme-toggle")).to_be_visible()
        self.page.mouse.move(0, 0)
        expect(tooltip).to_be_hidden()
        theme.hover()
        expect(tooltip).to_be_visible()

    def test_phone_menu_tab_order_follows_what_is_shown(self):
        """
        In the phone menu, Tab moves through the header's controls in the order
        they are shown, and a wider screen puts the header back as it was.
        """
        controls = "e => Array.from(e.querySelectorAll('a, button, select')).filter(c => c.getClientRects().length)"
        names = controls + ".map(c => c.id || c.className || c.name)"
        self.open("/")
        header = self.page.locator(".nav-actions").evaluate(names)

        self.page.set_viewport_size({"width": 390, "height": 844})
        self.page.click("#mobile-menu-open")
        footer = self.page.locator(".mobile-menu-footer")
        # Top to bottom, then left to right, as each control is drawn
        shown = footer.evaluate(
            controls
            + ".map(c => [c, c.getBoundingClientRect()])"
            + ".sort((a, b) => Math.round(a[1].top + a[1].height / 2) - Math.round(b[1].top + b[1].height / 2)"
            + " || a[1].left - b[1].left)"
            + ".map(([c]) => c.id || c.className || c.name)"
        )
        self.assertGreater(len(shown), 3)
        footer.evaluate(controls + "[0].focus()")
        tabbed = []
        for _ in shown:
            tabbed.append(
                self.page.evaluate(
                    "() => document.activeElement.id || document.activeElement.className || document.activeElement.name"
                )
            )
            self.page.keyboard.press("Tab")
        self.assertEqual(tabbed, shown)

        self.page.keyboard.press("Escape")
        self.page.set_viewport_size({"width": 1280, "height": 800})
        expect(self.page.locator(".nav-actions #theme-toggle")).to_be_visible()
        self.assertEqual(self.page.locator(".nav-actions").evaluate(names), header)

    def test_phone_menu_keeps_logout_beside_the_theme_without_a_name(self):
        """With no name to show, the phone menu puts logout on the theme's row."""
        key = "browser_no_name"
        self.assertTrue(self.cache.put(key, "urls:\n  - json://localhost\n", "yaml"))
        self.assertTrue(self.cache.set_auth(key, "", "secret"))
        self.addCleanup(self.cache.clear_auth, key)
        self.addCleanup(self.cache.clear, key)
        # A login with only a password and the Config ID has no name to show
        context = self.browser.new_context(viewport={"width": 390, "height": 844})
        self.addCleanup(context.close)
        page = context.new_page()
        page.goto(f"{self.live_server_url}/login")
        page.fill("input[name=password]", "secret")
        page.fill("input[name=key]", key)
        with page.expect_navigation():
            page.press("input[name=key]", "Enter")
        page.click("#mobile-menu-open")
        # How far down the page the middle of each control sits
        middle = "s => { const box = document.querySelector(s).getBoundingClientRect(); return box.y + box.height/2; }"
        theme, logout = (page.evaluate(middle, selector) for selector in ("#theme-toggle", ".auth-logout-link"))
        self.assertAlmostEqual(logout, theme, delta=2)

    def test_phone_header_keeps_its_controls_without_javascript(self):
        """Without JavaScript the phone menu cannot open, so the header keeps its controls."""
        context = self.browser.new_context(
            java_script_enabled=False,
            storage_state=self.context.storage_state(),
            viewport={"width": 390, "height": 844},
        )
        self.addCleanup(context.close)
        page = context.new_page()
        page.goto(f"{self.live_server_url}/")
        expect(page.locator("#site-side-menu")).to_be_attached()
        expect(page.locator(".nav-actions #theme-toggle")).to_be_visible()
        # Privacy Mode needs the page's script, so it is not offered without it
        expect(page.locator("#privacy-toggle")).to_be_hidden()
        expect(page.locator(".language-selector-submit")).to_be_visible()
        expect(page.locator("#mobile-menu-open")).to_be_hidden()

    def test_configuration_list_search(self):
        """The configuration list search finds a row by its Config ID or username, and clears."""
        rows = ".config-list-item:not(.config-list-header):visible"
        with _stored_keys([KEY, "other-config", "third-config"]):
            self.open("/cfg")
        self.assertEqual(self.page.locator(rows).count(), 3)
        self.page.fill("#config-list-search", "ALICE")
        self.page.wait_for_function(SHOWN_ROWS_IS_ONE)
        self.page.fill("#config-list-search", "other")
        self.page.wait_for_function(SHOWN_ROWS_IS_ONE)
        self.page.click(".list-search-clear")
        self.assertEqual(self.page.locator(rows).count(), 3)

    def test_privacy_mode_off_shows_every_hidden_value(self):
        """
        Privacy Mode off shows every hidden value and takes away its eye:
        - the choice is kept by this browser for every page
        - Config IDs drawn later, like reminder cards, are shown too
        - turning it back on hides them all again
        """
        response = self.client.post(
            f"/reminder/{KEY}/",
            _reminder("Standup"),
            content_type="application/json",
            headers={"authorization": "Basic " + base64.b64encode(b"master:pass").decode()},
        )
        self.assertEqual(response.status_code, 200, response.content)
        display = "e => getComputedStyle(e).display"

        with _stored_keys([KEY]):
            self.open("/cfg")
        code = self.page.locator(".config-list-item .config-id")
        eye = self.page.locator(".config-list-item [data-config-id-toggle]")
        expect(code).to_have_text("••••••••")
        # The switch is coloured like the theme link beside it
        colours = "['#privacy-toggle', '#theme-toggle'].map(s => getComputedStyle(document.querySelector(s)).color)"
        self.assertEqual(*self.page.evaluate(colours))
        self.page.click("#privacy-toggle")
        expect(code).to_have_text(KEY)
        expect(eye).to_be_hidden()
        # Off, the switch stands out from the theme link beside it
        self.assertNotEqual(*self.page.evaluate(colours))
        expect(self.page.locator("#config-list-toggle-all")).to_be_hidden()
        self.assertIn(("privacy", "off"), [(cookie["name"], cookie["value"]) for cookie in self.context.cookies()])

        self.open("/reminders")
        expect(self.page.locator("#reminder-list .reminder-card .config-id")).to_have_text(KEY)

        self.open(f"/cfg/{KEY}")
        snippet = self.page.locator("#overview .snippet-config-id").first
        snippet_eye = self.page.locator("#overview .snippet-visibility-btn").first
        qr = self.page.locator("#overview-mobile-qr")
        config_id = self.page.locator("#page-config-id")
        expect(snippet).to_have_text(KEY)
        expect(qr).not_to_have_class(re.compile("is-concealed"))
        self.assertEqual(snippet_eye.evaluate(display), "none")
        self.assertEqual(config_id.evaluate("e => getComputedStyle(e).webkitTextSecurity"), "none")
        self.assertEqual(self.page.locator("#config-id-select-form .config-id-visibility").evaluate(display), "none")

        # Back on, every value on the page is hidden again
        self.page.click("#privacy-toggle")
        expect(snippet).to_have_text("••••••••")
        expect(qr).to_have_class(re.compile("is-concealed"))
        self.assertNotEqual(snippet_eye.evaluate(display), "none")
        self.assertEqual(config_id.evaluate("e => getComputedStyle(e).webkitTextSecurity"), "disc")
        self.assertNotIn("privacy", [cookie["name"] for cookie in self.context.cookies()])

    def test_qr_dialog_follows_privacy_mode(self):
        """
        The Apprise Mobile dialog shows its URL in a read-only box:
        - shortened with an eye while Privacy Mode is on
        - complete, with no eye, while it is off
        """
        for privacy in ("on", "off"):
            if privacy == "off":
                self.context.add_cookies([{"name": "privacy", "value": "off", "url": self.live_server_url}])
            self.open(f"/cfg/{KEY}")
            self.page.click("#config-id-select-form .config-id-qr")
            url = self.page.locator(".swal2-popup textarea.apprise-qr-url")
            eye = self.page.locator(".swal2-popup .apprise-qr-visibility")
            if privacy == "on":
                expect(url).not_to_have_value(re.compile(KEY))
                expect(eye).to_be_visible()
            else:
                expect(url).to_have_value(re.compile(KEY))
                expect(eye).to_be_hidden()
            # The box grows to show the whole URL
            self.assertEqual(*url.evaluate("e => [e.scrollHeight, e.clientHeight]"))

    def test_access_mode_help_shows_each_mode_lock(self):
        """The access mode help puts each mode's own coloured lock before its name."""
        self.open(f"/auth/{KEY}")
        self.page.click("#auth-access-help")
        heads = self.page.locator(".swal2-popup .auth-access-table tbody th")
        expect(heads).to_have_count(4)
        icons = heads.locator(".auth-access-mode-icon")
        expect(icons).to_have_count(4)
        colours = icons.evaluate_all("all => all.map(e => getComputedStyle(e).color)")
        self.assertEqual(len(set(colours)), 4)
        # The lock comes before the name, and is left out for screen readers
        self.assertTrue(heads.first.evaluate("e => e.firstElementChild.classList.contains('auth-access-mode-icon')"))
        self.assertEqual(icons.first.get_attribute("aria-hidden"), "true")

    def test_long_configuration_list_shows_more_on_request(self):
        """The list shows 100 rows at a time, with a Show More button that counts the rest."""
        rows = ".config-list-item:not(.config-list-header):visible"
        with _stored_keys([f"config-{index:03d}" for index in range(101)]):
            self.open("/cfg")
        self.assertEqual(self.page.locator(rows).count(), 100)
        more = self.page.locator("#config-list-search-more")
        self.assertEqual(more.locator(".list-search-more-count").inner_text(), "(1)")

        more.click()
        self.assertEqual(self.page.locator(rows).count(), 101)
        self.assertFalse(more.is_visible())

        # A new search starts from the first page again, and finds every match
        self.page.fill("#config-list-search", "config-100")
        self.page.wait_for_function(SHOWN_ROWS_IS_ONE)
        self.assertFalse(more.is_visible())

    def test_reminder_form_refreshes_the_default_start_when_opened(self):
        """The form leaves the start out and fills it from the preview's first time."""
        zone = {"name": "apprise_reminder_zone", "value": "America/New_York", "url": self.live_server_url}
        self.context.add_cookies([zone])
        preview = re.compile(r"/preview\?")
        date = self.page.locator("#reminder-date")
        time = self.page.locator("#reminder-time")
        # 2030-01-01 00:00, then 02:00 UTC while the tab is still open: 19:00
        # and 21:00 the day before in New York.
        starts = [1893456000, 1893463200]
        self.page.route(preview, lambda route: route.fulfill(json={"next": [starts[0]]}))
        with self.page.expect_response(preview) as initial:
            self.open(f"/cfg/{KEY}#notify")
        self.assertNotIn("at=", initial.value.url)
        expect(date).to_have_value("2029-12-31")
        expect(time).to_have_value("19:00")

        starts.pop(0)
        self.page.click("#notify-add-reminder")
        expect(time).to_have_value("21:00")

    def test_small_buttons_centre_their_icon_and_keep_its_colour(self):
        """Each icon-only button on the Configuration List centres its icon, the same wherever it is hovered."""
        self.open("/cfg/")
        state = """(b) => {
          const i = b.querySelector('i.material-icons');
          const r = b.getBoundingClientRect();
          const ir = i.getBoundingClientRect();
          const middle = [ir.left + ir.width / 2, ir.top + ir.height / 2];
          return {
            icon: getComputedStyle(i).color,
            text: getComputedStyle(b).color,
            looks: /btn-(secondary|danger)/.test(b.className),
            edge: [r.left + 3, r.top + r.height / 2],
            mid: middle,
            off: Math.max(Math.abs(middle[0] - r.left - r.width / 2), Math.abs(middle[1] - r.top - r.height / 2)),
          };
        }"""
        buttons = self.page.locator(".config-list-item .btn-icon:has(i.material-icons)")
        self.assertGreater(buttons.count(), 0)
        for index in range(buttons.count()):
            button = buttons.nth(index)
            name = button.get_attribute("class")
            rest = button.evaluate(state)
            self.assertLessEqual(rest["off"], 1, name)
            self.page.mouse.move(*rest["edge"])
            edge = button.evaluate(state)
            self.page.mouse.move(*rest["mid"])
            over = button.evaluate(state)
            self.assertEqual(edge["icon"], over["icon"], name)
            if rest["looks"]:
                self.assertEqual(over["icon"], over["text"], name)

    def test_one_banner_shows_at_a_time_until_each_is_dismissed(self):
        """The support and Apprise Mobile banners take turns; each stays away once closed."""
        visible = self.page.locator(".support-banner:visible")
        cookies = {"apprise_support_dismissed", "apprise_mobile_dismissed"}
        for _ in range(2):
            self.open("/details/")
            expect(visible).to_have_count(1)
            visible.locator(".support-banner-close").click()
            expect(visible).to_have_count(0)

        # Both are remembered, so neither shows again
        self.assertEqual(cookies, {c["name"] for c in self.context.cookies()} & cookies)
        self.open("/details/")
        expect(visible).to_have_count(0)

    def test_mobile_banner_opens_the_apprise_mobile_dialog(self):
        """The Apprise Mobile banner's link opens the same dialog as the menu."""
        support = {"name": "apprise_support_dismissed", "value": "1", "url": self.live_server_url}
        self.context.add_cookies([support])
        self.open("/details/")
        self.page.click("#mobile-banner [data-mobile-app-open]")
        expect(self.page.locator("#mobile-app-dialog")).to_be_visible()

    def test_add_reminder_in_the_reminders_heading_opens_the_form(self):
        """Add Reminder in the Reminders heading opens the form with its Reminder section ready."""
        self.open(f"/cfg/{KEY}#reminders")
        self.page.click("#reminder-heading-add")
        expect(self.page.locator("#notify")).to_be_visible()
        expect(self.page.locator("#reminder-toggle")).to_have_attribute("aria-expanded", "true")
        expect(self.page.locator("#id_body")).to_be_focused()

    def test_times_can_be_shown_in_the_configuration_timezone(self):
        """A button beside "Show times in" picks the configuration's timezone, and follows a save that changes it."""
        config = "asset:\n  timezone: Asia/Kolkata\nurls:\n  - json://localhost:\n      tag: family\n"
        self.assertTrue(self.cache.put(KEY, config, "yaml"))
        zone = {"name": "apprise_reminder_zone", "value": "America/New_York", "url": self.live_server_url}
        self.context.add_cookies([zone])
        self.open(f"/cfg/{KEY}#reminders")
        shown = self.page.locator("#reminder-view-zone")
        button = self.page.locator("#reminder-view-zone-config")
        expect(shown).to_have_value("America/New_York")

        button.click()
        expect(shown).to_have_value("Asia/Kolkata")
        expect(button).to_be_disabled()

        # A save that changes the configuration's timezone hands the new one over
        self.page.evaluate("window.__appriseConfigZoneChanged('Europe/Paris')")
        expect(button).to_be_enabled()
        button.click()
        expect(shown).to_have_value("Europe/Paris")

        # One this browser cannot show, which Python may still accept, is never applied
        self.page.evaluate("window.__appriseConfigZoneChanged('posixrules')")
        expect(button).to_be_disabled()
        expect(shown).to_have_value("Europe/Paris")
        # Nor is it offered in the list
        shown.fill("posix")
        expect(self.page.locator("#reminder-view-zone-list li")).to_have_count(0)

    def test_a_saved_timezone_the_browser_cannot_show_still_previews(self):
        """A reminder saved in a timezone the browser does not know still lists its times when edited."""
        response = self.client.post(
            f"/reminder/{KEY}/",
            _reminder("Standup"),
            content_type="application/json",
            headers={"authorization": "Basic " + base64.b64encode(b"master:pass").decode()},
        )
        self.assertEqual(response.status_code, 200, response.content)

        # The page is told it was saved in "posixrules", which Python may know but browsers do not
        def unknown_zone(route):
            answer = route.fetch()
            route.fulfill(response=answer, body=answer.text().replace('"Etc/UTC"', '"posixrules"'))

        self.page.route(re.compile(rf"/reminder/{KEY}/(\?.*)?$"), unknown_zone)
        self.page.route(
            re.compile(r"/preview/\?"),
            lambda route: route.continue_(url=route.request.url.replace("tz=posixrules", "tz=Etc%2FUTC")),
        )
        self.open(f"/cfg/{KEY}#reminders")
        self.list_next_month()
        upcoming = self.page.locator(".reminder-upcoming-item").first
        for choice in ("Edit the series", "Edit this time"):
            self.page.locator(".reminder-calendar-list").get_by_role("button", name="Edit", exact=True).first.click()
            self.page.locator(".reminder-menu button", has_text=choice).click()
            expect(upcoming).to_be_visible()
            expect(self.page.get_by_text("This reminder would never be sent")).to_have_count(0)
            self.open(f"/cfg/{KEY}#reminders")
            self.list_next_month()

        # An end is saved in the reminder's own timezone, which the browser
        # cannot work in, so an empty one is not filled in with a guess
        self.page.locator(".reminder-calendar-list").get_by_role("button", name="Edit", exact=True).first.click()
        self.page.locator(".reminder-menu button", has_text="Edit the series").click()
        # Its times say which timezone they are shown in instead
        expect(self.page.locator(".reminder-upcoming-item.is-zone .reminder-zone-tag")).to_be_visible()
        self.page.click("#reminder-until-at")
        self.page.click(".reminder-picker-confirm")
        expect(self.page.locator("#reminder-until-date")).to_have_value("")

    def test_the_start_joins_the_fields_above_on_a_large_screen(self):
        """It shares their line only when there is room, and its switch stays put when turned on."""
        self.open(f"/cfg/{KEY}#notify")
        self.page.click("#notify-add-reminder")

        def places(*names):
            """Where each field's label or switch is, as (left, top)."""
            return self.page.evaluate(
                """names => names.map(name => {
                  const box = document.querySelector(name).getBoundingClientRect();
                  return [Math.round(box.left), Math.round(box.top + scrollY)];
                })""",
                names,
            )

        fields = ("label[for=reminder-send]", "label[for=reminder-timezone]", "label[for=reminder-at]")
        switch = ".reminder-recurring-toggle"
        for width, lines in ((1600, 1), (1200, 1), (1199, 2), (375, 3)):
            with self.subTest(width=width):
                self.page.set_viewport_size({"width": width, "height": 900})
                self.assertEqual(len({top for _, top in places(*fields)}), lines)

        self.page.set_viewport_size({"width": 1600, "height": 900})
        before = places(switch)
        self.page.click(switch)
        expect(self.page.locator("#reminder-until-at")).to_be_visible()
        self.assertEqual(places(switch), before)
        # Ends leads the next line, below Send on
        [send, ends] = places("label[for=reminder-send]", "label[for=reminder-until-at]")
        self.assertEqual(ends[0], send[0])
        self.assertGreater(ends[1], send[1])

        # A holiday has more to show, so its start moves down beside the holiday's name
        self.page.evaluate("""() => {
          const send = document.querySelector('#reminder-send');
          send.value = 'holiday';
          send.dispatchEvent(new Event('change', {bubbles: true}));
        }""")
        [send, holiday, start] = places(fields[0], "label[for=reminder-holiday]", fields[2])
        self.assertEqual(holiday[1], start[1])
        self.assertGreater(start[1], send[1])
        # Its date and time still show in full
        self.page.set_viewport_size({"width": 1200, "height": 900})
        self.assertTrue(
            self.page.evaluate("""() => {
          const start = document.querySelector('#reminder-at');
          return start.scrollWidth <= start.clientWidth;
        }""")
        )

    def test_clicking_a_listed_reminder_edits_it(self):
        """A click on a row opens its reminder, in List and in the rows under Week and Month."""
        response = self.client.post(
            f"/reminder/{KEY}/",
            _reminder("Standup"),
            content_type="application/json",
            headers={"authorization": "Basic " + base64.b64encode(b"master:pass").decode()},
        )
        self.assertEqual(response.status_code, 200, response.content)

        self.open(f"/cfg/{KEY}#reminders")
        body = self.page.locator("#id_body")
        for view in ("List", "Week", "Month"):
            for part in (".reminder-event-text", ".reminder-event-time", "Enter"):
                with self.subTest(view=view, part=part):
                    self.page.goto("about:blank")
                    self.open(f"/cfg/{KEY}#reminders")
                    self.view_tab(view).click()
                    self.page.get_by_role("button", name=re.compile(r"^Next ")).click()
                    rows = "#reminder-calendar .reminder-calendar-event"
                    if view != "List":
                        # Picking a time on the calendar lists it below, and does not open it
                        self.page.locator(rows).last.click()
                        rows = "#reminder-selection-list .reminder-calendar-event"
                        expect(self.page.locator(rows)).to_have_count(1)
                        expect(body).to_be_hidden()

                    row = self.page.locator(rows).first
                    # A row's buttons keep to what they do
                    row.get_by_role("button", name="Edit", exact=True).click()
                    expect(self.page.locator(".reminder-menu")).to_have_count(1)
                    expect(body).to_be_hidden()
                    self.page.keyboard.press("Escape")
                    if part == "Enter":
                        row.focus()
                        self.page.keyboard.press(part)
                    else:
                        row.locator(part).click()

                    expect(body).to_be_visible()
                    expect(body).to_have_value("Time")
                    expect(self.page.locator("#reminder-name")).to_have_value("Standup")
                    self.assertRegex(self.page.url, r"#notify/[0-9a-f]{32}$")

    def test_the_banner_says_what_is_being_edited(self):
        """The banner's words, icon and colour tell a whole series from one time of it or a one-off reminder."""
        series = self.call_reminders("post", payload=json.loads(_reminder("Standup")))
        one_off = self.call_reminders(
            "post",
            payload={**json.loads(_reminder("Dentist")), "when": {"tz": "Etc/UTC", "at": "2099-01-01T09:00:00"}},
        )
        label = self.page.locator("[data-reminder-editing-label]")
        icon = self.page.locator("[data-reminder-editing-icon]")
        colors = []

        def color():
            return label.evaluate("element => getComputedStyle(element).color")

        for reminder, text, symbol in (
            (series, "Editing the series", "repeat"),
            (one_off, "Editing reminder", "event"),
        ):
            with self.subTest(text=text):
                self.page.goto("about:blank")
                self.open(f"/cfg/{KEY}#notify/{reminder['id']}")
                expect(label).to_have_text(text)
                expect(icon).to_have_text(symbol)
                colors.append(color())
        self.assertNotEqual(*colors)

        self.page.goto("about:blank")
        self.open(f"/cfg/{KEY}#reminders")
        self.list_next_month()
        self.page.locator(".reminder-calendar-list").get_by_role("button", name="Edit", exact=True).first.click()
        self.page.locator(".reminder-menu button", has_text="Edit this time").click()
        expect(label).to_have_text("Editing one time of")
        expect(icon).to_have_text("event")
        self.assertEqual(color(), colors[1])
        # It sits in the heading, in view, until Cancel drops the changes and goes back
        card = self.page.locator("#notify .page-section-heading #notify-reminder-editing")
        expect(card).to_be_in_viewport()
        # Typing can scroll the page to the message, so it comes after the check above
        self.page.fill("#id_body", "Changed")
        card.get_by_role("button", name="Cancel").click()
        expect(self.page.locator("#reminder-calendar")).to_be_in_viewport()
        self.assertRegex(self.page.url, r"#reminders$")
        self.page.click(".tabs.config-overview a[href='#notify']")
        expect(card).to_be_hidden()
        expect(self.page.locator("#id_body")).to_have_value("")
        # A reminder opened by its own link has the tab to go to as well
        self.page.goto("about:blank")
        self.open(f"/cfg/{KEY}#notify/{series['id']}")
        card.get_by_role("button", name="Cancel").click()
        expect(self.page.locator("#reminder-calendar")).to_be_visible()
        # The calendar is still loading its reminders
        self.settle()

    def test_a_reminder_is_paused_and_deleted_from_the_form(self):
        """The Enabled switch is saved with the form, and Delete asks before the saved reminder goes."""
        path = self.cache.reminder_path(KEY)
        self.assertTrue(self.cache.put(KEY, "urls:\n  - json://localhost\n", "yaml"))
        self.open(f"/cfg/{KEY}#notify")
        switch = self.page.locator(".reminder-enabled-toggle")
        enabled = self.page.locator("#reminder-enabled")
        delete = self.page.locator("#notify-reminder-editing").get_by_role("button", name="Delete", exact=True)
        self.page.fill("#id_body", "Hi")
        # The switch belongs to the open section, and using it does not close that
        expect(switch).to_be_hidden()
        self.page.click("#notify-add-reminder")
        expect(enabled).to_be_checked()
        expect(delete).to_be_hidden()
        switch.click()
        expect(self.page.locator("#reminder-panel")).to_be_visible()
        saved = self.save_reminder()
        self.assertIs(saved["enabled"], False)

        # Opened again it is still off, and turning it on is a change to save
        button = self.page.locator("#notify-add-reminder")
        self.page.goto("about:blank")
        self.open(f"/cfg/{KEY}#notify/{saved['id']}")
        expect(enabled).not_to_be_checked()
        switch.click()
        expect(button).to_have_class(re.compile("is-unsaved"))
        self.assertIs(self.save_reminder()["enabled"], True)

        # Keeping it leaves the changes in the form; deleting it goes back to the reminders
        self.page.goto("about:blank")
        self.open(f"/cfg/{KEY}#notify/{saved['id']}")
        self.page.fill("#id_body", "Changed")
        prompt = self.page.locator(".reminder-delete-popup")
        delete.click()
        prompt.get_by_role("button", name="Cancel").click()
        expect(prompt).to_have_count(0)
        expect(self.page.locator("#id_body")).to_have_value("Changed")
        self.assertEqual(len(self.cache.read_reminders(path)), 1)
        delete.click()
        prompt.get_by_role("button", name="Delete", exact=True).click()
        expect(self.page.locator("#reminders")).to_be_visible()
        self.settle()
        self.assertFalse(self.cache.read_reminders(path))
        self.page.click(".tabs.config-overview a[href='#notify']")
        expect(self.page.locator("#id_body")).to_have_value("")
        expect(delete).to_be_hidden()

    def test_back_returns_to_the_reminders_as_they_were_left(self):
        """Back from the form shows the same calendar dates and scroll position; Forward keeps the form."""
        self.call_reminders("post", payload=json.loads(_reminder("Standup")))
        # Something to go back to before the reminders, which Back must not reach
        self.open("/")
        self.open(f"/cfg/{KEY}#reminders")
        self.list_next_month()
        self.settle()
        title = self.page.locator("#reminder-calendar .reminder-calendar-title").first.inner_text()
        rows = self.page.locator(".reminder-calendar-list .reminder-event-row")
        body = self.page.locator("#id_body")

        def click(name):
            return lambda: rows.nth(12).get_by_role("button", name=name, exact=True).click()

        def pick(choice):
            click("Edit")()
            self.page.locator(".reminder-menu button", has_text=choice).click()

        for name, leave in (
            ("row", lambda: rows.nth(12).locator(".reminder-event-text").click()),
            ("series", lambda: pick("Edit the series")),
            ("one time", lambda: pick("Edit this time")),
            ("clone", click("Clone")),
        ):
            with self.subTest(name=name):
                rows.nth(12).scroll_into_view_if_needed()
                before = self.page.evaluate("() => window.scrollY")
                self.assertGreater(before, 0)
                leave()
                expect(body).to_have_value("Time")
                body.fill("Changed")
                self.page.go_back()
                expect(rows.nth(12)).to_be_visible()
                self.assertRegex(self.page.url, r"#reminders$")
                self.page.wait_for_function("y => Math.abs(window.scrollY - y) < 2", arg=before)
                expect(self.page.locator("#reminder-calendar .reminder-calendar-title").first).to_have_text(title)
                # What was typed is still there going forward again
                self.page.go_forward()
                expect(body).to_be_visible()
                expect(body).to_have_value("Changed")
                self.page.go_back()
                expect(rows.nth(12)).to_be_visible()

    def test_a_saved_reminder_stays_marked_when_drawn_again(self):
        """Newer reminders arriving do not take the mark away early, and it still goes by itself."""
        self.call_reminders("post", payload=json.loads(_reminder("Standup")))
        self.open(f"/cfg/{KEY}#reminders")
        self.page.evaluate("reminderReveal(reminderItems[0])")
        marked = "#reminder-calendar .reminder-event-saved"
        expect(self.page.locator(marked)).to_have_count(1)
        # Whatever is marked now is replaced by the next drawing
        self.page.evaluate(
            """marked => {
          document.querySelector(marked).dataset.earlier = '';
          reminderCalendar.refetchEvents();
        }""",
            marked,
        )
        expect(self.page.locator(f"{marked}:not([data-earlier])")).to_be_in_viewport()
        expect(self.page.locator(marked)).to_have_count(0)

    def test_a_saved_reminder_left_with_nudges_ends_a_search_that_hides_it(self):
        """Its card shows, whatever was searched for before."""
        payload = json.loads(_reminder("Standup"))
        self.call_reminders("post", payload=payload)
        self.open(f"/cfg/{KEY}#reminders")
        self.page.fill("#reminder-search", "Nothing like it")
        expect(self.page.locator("#reminder-calendar .reminder-card")).to_be_hidden()

        self.page.evaluate("reminderReveal({...reminderItems[0], next: null})")

        expect(self.page.locator("#reminder-search")).to_have_value("")
        expect(self.view_tab("All")).to_have_attribute("aria-selected", "true")
        expect(self.page.locator("#reminder-calendar .reminder-card-saved")).to_be_in_viewport()

    def test_leaving_the_form_keeps_one_history_entry(self):
        """After Cancel or Save, Back leaves the page rather than showing the reminders a second time."""
        self.call_reminders("post", payload=json.loads(_reminder("Standup")))
        rows = self.page.locator(".reminder-calendar-list .reminder-event-row")
        for name, switch in (("Cancel", False), ("Save", False), ("Cancel", True), ("Back", True)):
            with self.subTest(name=name, switch=switch):
                self.open("/")
                self.open(f"/cfg/{KEY}#reminders")
                self.list_next_month()
                self.settle()
                if switch:
                    # Open a reminder further up, then pick the Reminders tab instead of Cancel
                    rows.nth(2).locator(".reminder-event-text").click()
                    expect(self.page.locator("#id_body")).to_have_value("Time")
                    self.page.click(".tabs.config-overview a[href='#reminders']")
                    expect(rows.nth(12)).to_be_visible()
                rows.nth(12).scroll_into_view_if_needed()
                before = self.page.evaluate("() => window.scrollY")
                rows.nth(12).get_by_role("button", name="Edit", exact=True).click()
                self.page.locator(".reminder-menu button", has_text="Edit the series").click()
                expect(self.page.locator("#id_body")).to_have_value("Time")
                if name != "Save":
                    if name == "Cancel":
                        self.page.locator("#notify-reminder-editing").get_by_role("button", name="Cancel").click()
                    else:
                        self.page.go_back()
                    expect(rows.nth(12)).to_be_visible()
                    self.page.wait_for_function("y => Math.abs(window.scrollY - y) < 2", arg=before)
                else:
                    self.save_reminder()
                    # The reminder saved is shown at its first time
                    expect(self.page.locator("#reminder-calendar .reminder-event-saved")).to_be_in_viewport()
                self.assertRegex(self.page.url, r"#reminders$")
                self.settle()
                self.page.go_back()
                self.assertEqual(self.page.url, f"{self.live_server_url}/")
                self.settle()

    def test_a_late_save_leaves_the_next_reminder_alone(self):
        """A save still running when another reminder is opened changes neither its form nor the page shown."""
        self.call_reminders("post", payload=json.loads(_reminder("Standup")))
        rows = self.page.locator(".reminder-calendar-list .reminder-event-row")
        body = self.page.locator("#id_body")
        button = self.page.locator("#notify-add-reminder")
        for ending in ("saved", "refused", "other tab"):
            with self.subTest(ending=ending):
                self.page.goto("about:blank")
                self.open(f"/cfg/{KEY}#reminders")
                self.list_next_month()
                self.settle()
                rows.first.locator(".reminder-event-text").click()
                expect(body).to_have_value("Time")
                held = self.hold_changes()
                button.click()
                self.asked(held)
                expect(button).to_be_disabled()
                if ending == "other tab":
                    self.page.click(".tabs.config-overview a[href='#overview']")
                else:
                    self.page.go_back()
                    rows.nth(1).get_by_role("button", name="Clone", exact=True).click()
                    body.fill("Draft")

                if ending == "refused":
                    held[0].fulfill(status=409, json={"error": "Busy", "field": "name"})
                else:
                    held[0].continue_()
                expect(button).to_be_enabled()
                self.settle()
                self.page.unroute_all()
                expect(self.page.locator(".reminder-field-error")).to_have_count(0)
                if ending == "other tab":
                    # The form saved is cleared, but the tab picked since stays open
                    self.assertRegex(self.page.url, r"#overview$")
                    expect(body).to_have_value("")
                else:
                    self.assertRegex(self.page.url, r"#notify$")
                    expect(body).to_have_value("Draft")
        # The refused save is the only error expected
        self.errors = [error for error in self.errors if not error.startswith("409 ")]

    def test_the_form_is_locked_while_a_reminder_is_saved(self):
        """Nothing typed during a save is lost: the form takes no typing until the answer arrives."""
        reminder = self.call_reminders("post", payload=json.loads(_reminder("Standup")))
        self.open(f"/cfg/{KEY}#notify/{reminder['id']}")
        body = self.page.locator("#id_body")
        form = self.page.locator("#donotify")
        button = self.page.locator("#notify-add-reminder")
        expect(body).to_have_value("Time")
        held = self.hold_changes()
        body.fill("First")
        button.click()
        self.asked(held)
        body.click(force=True)
        self.page.keyboard.type("More")
        expect(body).to_have_value("First")

        # Refused: everything is still there, with the field at fault ready to correct
        held.pop().fulfill(status=409, json={"error": "Busy", "field": "name"})
        expect(self.page.locator(".reminder-field-error")).to_have_count(1)
        expect(self.page.locator("#reminder-name")).to_be_focused()
        expect(form).to_have_js_property("inert", False)
        body.fill("Second")

        # No answer at all unlocks it too
        button.click()
        self.asked(held)
        held.pop().abort()
        expect(button).to_be_enabled()
        expect(form).to_have_js_property("inert", False)
        expect(body).to_have_value("Second")

        self.page.unroute_all()
        self.assertEqual(self.save_reminder()["body"], "Second")
        expect(form).to_have_js_property("inert", False)
        self.settle()
        # The refused and the dropped save are the only errors expected
        self.errors = [error for error in self.errors if not error.startswith("409 ")]

    def test_a_slow_list_does_not_interrupt_a_new_draft(self):
        """Once saved, the form stays locked until the reminders are shown, unless another one is opened."""
        reminder = self.call_reminders("post", payload=json.loads(_reminder("Standup")))
        body = self.page.locator("#id_body")
        form = self.page.locator("#donotify")
        held = []
        for opened in (False, True):
            with self.subTest(opened=opened):
                self.page.goto("about:blank")
                self.open(f"/cfg/{KEY}#notify/{reminder['id']}")
                expect(body).to_have_value("Time")
                self.page.route(re.compile(rf"/reminder/{KEY}/(\?.*)?$"), lambda route: held.append(route), times=1)
                self.page.click("#notify-add-reminder")
                self.asked(held)
                expect(body).to_have_value("")
                if opened:
                    self.page.click(".tabs.config-overview a[href='#reminders']")
                    self.page.evaluate(
                        "id => reminderClone(reminderItems.find(item => item.id === id))", reminder["id"]
                    )
                    body.fill("Draft")
                else:
                    expect(form).to_have_js_property("inert", True)
                    body.click(force=True)
                    self.page.keyboard.type("Draft")
                    expect(body).to_have_value("")

                held.pop().continue_()
                expect(self.page.locator("#notify-add-reminder")).to_be_enabled()
                self.settle()
                expect(form).to_have_js_property("inert", False)
                self.assertRegex(self.page.url, r"#notify$" if opened else r"#reminders$")
                expect(body).to_have_value("Draft" if opened else "")

    def hold_changes(self):
        """Hold each change to a saved reminder for the test to answer."""
        held = []

        def hold(route):
            if route.request.method == "PUT":
                held.append(route)
            else:
                route.continue_()

        self.page.route(re.compile(rf"/reminder/{KEY}/[0-9a-f]+/?$"), hold)
        return held

    def call_reminders(self, method, path="", payload=None):
        """Use the reminder API as the administrator and return the reminder it answers with."""
        response = getattr(self.client, method)(
            f"/reminder/{KEY}/{path}",
            json.dumps(payload) if payload else None,
            content_type="application/json",
            headers={"authorization": "Basic " + base64.b64encode(b"master:pass").decode()},
        )
        # A 202 is saved too, with nothing left to send
        self.assertIn(response.status_code, (200, 202), response.content)
        return response.json().get("reminder")

    def nudge(self, row, count=None, unit=None, side=None):
        """Fill in one nudge row the way a person would."""
        # By its field's id, as the rows are sorted while it is filled in
        field = row.locator(".reminder-interval").get_attribute("id")
        row = self.page.locator(f".reminder-nudge-row:has(#{field})")
        if count is not None:
            row.locator(".reminder-interval").press_sequentially(count)
        if unit:
            # Centred first, as a page that scrolls for the choice moves the menu from under the click
            row.evaluate("row => row.scrollIntoView({block: 'center', behavior: 'instant'})")
            row.locator("input.select-dropdown").click()
            # Clicked where it is, as a page still scrolling closes the menu
            row.locator(".dropdown-content li", has_text=unit).dispatch_event("click")
        if side:
            row.locator(".reminder-nudge-choices label", has_text=side).click()

    def nudges_shown(self):
        """The nudge rows from top to bottom, as (number, unit in seconds, side, icon)."""
        return self.page.evaluate(
            """() => [...document.querySelectorAll('.reminder-nudge-row')].map(row => [
              row.querySelector('.reminder-interval').value,
              row.querySelector('select').value,
              row.querySelector('[type=radio]:checked').value,
              row.querySelector('.reminder-nudge-icon').textContent,
            ].join(' '))"""
        )

    def save_reminder(self, status=200):
        """Save the form's reminder and return it as stored."""
        with self.page.expect_response(
            lambda answer: answer.request.method in ("POST", "PUT") and f"/reminder/{KEY}/" in answer.url
        ) as answered:
            self.page.click("#notify-add-reminder")
        self.assertEqual(answered.value.status, status, answered.value.text())
        # Saving ends on the Reminders tab
        expect(self.page.locator("#reminders")).to_be_visible()
        # The emptied form still asks for its next times, which a test must not end before
        self.settle()
        return answered.value.json()["reminder"]

    def test_nudges_are_added_sorted_and_saved(self):
        """Each row takes a whole number, a unit and a side, and the rows follow the order they are sent."""
        self.assertTrue(self.cache.put(KEY, "urls:\n  - json://localhost\n", "yaml"))
        self.open(f"/cfg/{KEY}#notify")
        self.page.fill("#id_body", "Hi")
        self.page.click("#notify-add-reminder")
        add = self.page.locator("#reminder-nudge-add")
        rows = self.page.locator(".reminder-nudge-row")
        expect(add).to_be_hidden()
        self.page.click("#reminder-nudges-toggle")

        # An empty row is ready, in minutes and before; another waits until it is filled in
        expect(rows).to_have_count(1)
        expect(rows.nth(0).locator(".reminder-interval")).to_be_focused()
        self.assertEqual(self.nudges_shown(), [" 60 before history"])
        expect(add).to_be_disabled()
        self.nudge(rows.nth(0), "0")
        expect(add).to_be_disabled()
        # No sign, decimal point or exponent gets in
        self.nudge(rows.nth(0), "-+.e10")
        expect(add).to_be_enabled()
        self.nudge(rows.nth(0), side="After")

        add.click()
        self.nudge(rows.nth(1), "2", unit="Days")
        expect(rows.nth(0).locator(".reminder-interval")).to_have_value("2")
        add.click()
        self.nudge(rows.nth(2), "3", unit="Hours")
        self.page.click("#reminder-name")
        expect(rows.nth(1).locator(".reminder-interval")).to_have_value("3")
        self.assertEqual(self.nudges_shown(), ["2 86400 before history", "3 3600 before history", "10 60 after update"])

        # Nothing hidden in a row widens the page
        self.assertLessEqual(self.page.evaluate("document.documentElement.scrollWidth - innerWidth"), 0)

        # The bin takes one away on the first click, even straight from another row
        rows.nth(0).locator(".reminder-interval").fill("1")
        rows.nth(1).locator(".notify-template-remove").click()
        expect(rows).to_have_count(2)

        saved = self.save_reminder()
        self.assertEqual([nudge["offset"] for nudge in saved["nudges"]], [-86400, 600])
        # The form is left empty for the next one
        expect(rows).to_have_count(0)

    def test_an_empty_nudge_is_left_out_when_saving(self):
        """Opening the section without filling in its row saves the reminder as if it was never opened."""
        self.assertTrue(self.cache.put(KEY, "urls:\n  - json://localhost\n", "yaml"))
        self.open(f"/cfg/{KEY}#notify")
        self.page.fill("#id_body", "Hi")
        self.page.click("#notify-add-reminder")
        toggle = self.page.locator("#reminder-nudges-toggle")
        rows = self.page.locator(".reminder-nudge-row")
        toggle.click()
        expect(rows).to_have_count(1)
        # Closing and opening it again adds no more
        toggle.click()
        toggle.click()
        expect(rows).to_have_count(1)
        self.assertEqual(self.save_reminder()["nudges"], [])

        # Nor does one beside a filled in row get in the way
        self.page.click("#reminder-heading-add")
        self.page.fill("#id_body", "Hi")
        toggle.click()
        self.nudge(rows.nth(0), "5")
        self.page.click("#reminder-nudge-add")
        expect(rows).to_have_count(2)
        self.assertEqual([nudge["offset"] for nudge in self.save_reminder()["nudges"]], [-300])

    def test_nudges_that_do_not_fit_are_pointed_out(self):
        """Two at one time are shown under the rows and not saved; one past the next time is only marked."""
        self.open(f"/cfg/{KEY}#notify")
        self.page.fill("#id_body", "Hi")
        self.page.click("#notify-add-reminder")
        self.page.click("#reminder-nudges-toggle")
        rows = self.page.locator(".reminder-nudge-row")
        error = self.page.locator("#reminder-nudges-panel .reminder-field-error")
        self.nudge(rows.last, "5")
        self.page.click("#reminder-nudge-add")
        self.nudge(rows.last, "5")
        self.page.click("#reminder-name")
        expect(error).to_contain_text("30 seconds apart")

        sent = []
        self.page.on("request", lambda request: sent.append(request.method))
        self.page.click("#notify-add-reminder")
        expect(self.page.locator(".reminder-nudge-row input.invalid")).to_be_focused()
        self.assertNotIn("POST", sent)

        rows.nth(1).locator(".notify-template-remove").click()
        expect(error).to_have_count(0)
        # Repeating each day leaves no room for one 2 days before
        self.nudge(rows.nth(0), unit="Days")
        self.page.locator(".reminder-recurring-toggle").click()
        self.page.evaluate("""() => {
          document.querySelector('#reminder-unit').value = 'days';
          document.querySelector('#reminder-unit').dispatchEvent(new Event('change'));
        }""")
        note = self.page.locator("#reminder-nudges-ignored")
        expect(note).to_be_visible()
        expect(error).to_have_count(0)
        self.nudge(rows.nth(0), unit="Hours")
        expect(note).to_be_hidden()

        # The same goes for one added once the schedule is set
        self.page.click("#reminder-nudge-add")
        self.nudge(rows.last, "2", unit="Days")
        self.page.click("#reminder-name")
        expect(note).to_contain_text("2 days before")
        expect(self.page.locator(".reminder-nudge-row.is-ignored")).to_have_count(1)

    def test_nudges_that_will_not_be_sent_are_named_and_saved(self):
        """Changing how often it repeats says which nudges are not sent, and saving keeps them."""
        self.assertTrue(self.cache.put(KEY, "urls:\n  - json://localhost\n", "yaml"))
        saved = self.call_reminders(
            "post",
            payload={
                "name": "Trip",
                "body": "Pack",
                "when": {"tz": "Etc/UTC", "at": "2099-06-01T09:00:00"},
                "nudges": [{"offset": -3 * 86400}, {"offset": -3600}],
            },
        )
        self.open(f"/cfg/{KEY}#notify/{saved['id']}")
        rows = self.page.locator(".reminder-nudge-row")
        expect(rows).to_have_count(2)
        note = self.page.locator("#reminder-nudges-ignored")
        expect(note).to_be_hidden()

        toggle = self.page.locator(".reminder-recurring-toggle")
        toggle.click()
        self.page.evaluate("""() => {
          document.querySelector('#reminder-unit').value = 'days';
          document.querySelector('#reminder-unit').dispatchEvent(new Event('change'));
        }""")
        expect(note).to_contain_text("3 days before")
        expect(note).not_to_contain_text("1 hour before")
        expect(self.page.locator("#reminder-nudges-panel .reminder-field-error")).to_have_count(0)
        # Its row, its field and its card are marked, and no others
        expect(self.page.locator(".reminder-nudge-row.is-ignored")).to_have_count(1)
        expect(rows.nth(0).locator("input.invalid")).to_have_value("3")
        expect(self.page.locator("#reminder-nudge-cards label.is-ignored")).to_contain_text("3 days before")

        # Changed to a time that fits, it is sent
        self.nudge(rows.nth(0), unit="Hours")
        self.page.click("#reminder-name")
        expect(note).to_be_hidden()
        expect(self.page.locator("#reminder-form .is-ignored, .reminder-nudge-row .invalid")).to_have_count(0)
        self.nudge(rows.nth(0), unit="Days")
        self.page.click("#reminder-name")
        expect(note).to_be_visible()

        # Sent once again, all of them fit
        toggle.click()
        expect(note).to_be_hidden()
        toggle.click()
        expect(note).to_be_visible()
        nudges = self.save_reminder()["nudges"]
        self.assertEqual([(n["offset"], n["ignored"]) for n in nudges], [(-3 * 86400, True), (-3600, False)])
        expect(note).to_be_hidden()

    def test_a_nudge_changed_while_the_schedule_is_checked_is_checked_too(self):
        """An answer for the earlier nudges is followed by one for those in the form."""
        self.open(f"/cfg/{KEY}#notify")
        self.page.fill("#id_body", "Hi")
        self.page.click("#notify-add-reminder")
        self.page.click("#reminder-nudges-toggle")
        row = self.page.locator(".reminder-nudge-row")
        self.nudge(row, "2", unit="Hours")
        self.settle()

        # Hold the next answer until the nudge has changed
        held = []
        self.page.route(re.compile(r"/preview\?"), held.append, times=1)
        self.page.locator(".reminder-recurring-toggle").click()
        self.page.evaluate("""() => {
          document.querySelector('#reminder-unit').value = 'days';
          document.querySelector('#reminder-unit').dispatchEvent(new Event('change'));
        }""")
        for _ in range(100):
            if held:
                break
            self.page.wait_for_timeout(50)
        self.assertIn("nudges=-7200", held[0].request.url)
        self.nudge(row, unit="Days")
        self.page.click("#reminder-name")
        self.page.wait_for_timeout(200)
        held[0].continue_()

        note = self.page.locator("#reminder-nudges-ignored")
        expect(note).to_contain_text("2 days before")
        expect(self.page.locator(".reminder-nudge-row.is-ignored")).to_have_count(1)

    def test_a_late_preview_error_does_not_replace_a_newer_answer(self):
        """An error still being read when the next preview answers is dropped."""
        self.open(f"/cfg/{KEY}#notify")
        self.page.click("#notify-add-reminder")
        self.settle()

        # Hold the text of the first answer, an error, until the second is shown
        self.page.evaluate("""() => {
          const real = window.appriseFetch;
          window.appriseFetch = async function () {
            window.appriseFetch = real;
            return {
              ok: false,
              json: function () {
                return new Promise(function (resolve) { window.lateError = resolve; });
              }
            };
          };
          reminderSchedulePreview();
        }""")
        self.page.wait_for_function("() => window.lateError")
        with self.page.expect_response(re.compile(r"/preview/?\?")):
            self.page.evaluate("reminderSchedulePreview()")
        self.page.wait_for_function("() => reminderPreviewAnswered")
        shown = self.page.locator(".reminder-upcoming").inner_text()
        self.page.evaluate("""async () => {
          window.lateError({error: 'Out of date'});
          await new Promise(function (resolve) { setTimeout(resolve, 100); });
        }""")
        self.assertEqual(self.page.locator(".reminder-upcoming").inner_text(), shown)
        self.assertTrue(self.page.evaluate("reminderUpcomingTimes.length > 0"))
        expect(self.page.get_by_text("Out of date")).to_have_count(0)

    def test_saving_names_an_ignored_nudge_the_form_had_not(self):
        """Saved before the preview answers, the message says which one is not sent."""
        self.assertTrue(self.cache.put(KEY, "urls:\n  - json://localhost\n", "yaml"))
        daily = {"tz": "Etc/UTC", "cron": "0 0 9 * * *"}
        nudges = [{"offset": -2 * 86400}, {"offset": -3600}]
        saved = self.call_reminders("post", payload={"name": "Trip", "body": "Pack", "when": daily, "nudges": nudges})
        toast = self.page.locator(".toast, .swal2-toast").filter(has_text="Reminder saved.")
        note = self.page.locator("#reminder-nudges-ignored")
        for answers in (False, True):
            with self.subTest(preview_answers=answers):
                if not answers:
                    self.page.route(re.compile(r"/preview/?\?"), lambda route: route.abort())
                self.open(f"/cfg/{KEY}#notify/{saved['id']}")
                expect(self.page.locator("#reminder-name")).to_have_value("Trip")
                if answers:
                    # Named above the Save button, so the message does not repeat it
                    expect(note).to_contain_text("2 days before")
                else:
                    expect(note).to_be_hidden()
                self.page.click("#notify-add-reminder")
                expect(toast).to_be_visible()
                if answers:
                    expect(toast).not_to_contain_text("Not sent")
                else:
                    expect(toast).to_contain_text("Reminder saved. Not sent: 2 days before")
                self.page.unroute_all()
                self.page.goto("about:blank")

    def test_a_late_save_names_its_own_ignored_nudges(self):
        """What the form warns about for the next reminder does not count for the one still saving."""
        self.assertTrue(self.cache.put(KEY, "urls:\n  - json://localhost\n", "yaml"))
        daily = {"tz": "Etc/UTC", "cron": "0 0 9 * * *"}
        first, second = (
            self.call_reminders(
                "post", payload={"name": name, "body": name, "when": daily, "nudges": [{"offset": -2 * 86400}]}
            )
            for name in ("First", "Second")
        )
        preview = re.compile(r"/preview/?\?")
        self.page.route(preview, lambda route: route.abort())
        self.open(f"/cfg/{KEY}#notify/{first['id']}")
        expect(self.page.locator("#reminder-name")).to_have_value("First")
        held = self.hold_changes()
        self.page.click("#notify-add-reminder")
        self.asked(held)

        # The next one has the same nudge, and is warned about it
        self.page.unroute(preview)
        self.page.evaluate("hash => { window.location.hash = hash; }", f"#notify/{second['id']}")
        expect(self.page.locator("#reminder-name")).to_have_value("Second")
        expect(self.page.locator("#reminder-nudges-ignored")).to_contain_text("2 days before")
        held[0].continue_()
        toast = self.page.locator(".toast, .swal2-toast").filter(has_text="Reminder saved.")
        expect(toast).to_contain_text("Reminder saved. Not sent: 2 days before")
        self.settle()

    def test_a_nudge_after_its_reminder_stops_at_the_limit(self):
        """A larger number becomes the most its unit allows, and only after the reminder."""
        self.open(f"/cfg/{KEY}#notify")
        self.page.fill("#id_body", "Hi")
        self.page.click("#notify-add-reminder")
        self.page.click("#reminder-nudges-toggle")
        row = self.page.locator(".reminder-nudge-row")
        self.nudge(row, "4000", unit="Days")
        expect(row.locator(".reminder-interval")).to_have_value("4000")
        self.nudge(row, side="After")
        expect(row.locator(".reminder-interval")).to_have_value("3650")
        self.settle()

    def test_a_saved_nudge_past_the_limit_is_kept(self):
        """Changing something else leaves it as it is; changing it brings back the limit."""
        self.assertTrue(self.cache.put(KEY, "urls:\n  - json://localhost\n", "yaml"))
        offset = 4000 * 86400
        with mock.patch("api.views.NUDGE_AFTER_MAX", offset):
            saved = self.call_reminders(
                "post",
                payload={
                    "name": "Trip",
                    "body": "Pack",
                    "when": {"tz": "Etc/UTC", "at": "2050-06-01T09:00:00"},
                    "nudges": [{"offset": offset}],
                },
            )
        self.open(f"/cfg/{KEY}#notify/{saved['id']}")
        field = self.page.locator(".reminder-nudge-row .reminder-interval")
        expect(field).to_have_value("4000")
        self.page.fill("#reminder-name", "Holiday")
        reminder = self.save_reminder()
        self.assertEqual((reminder["name"], [n["offset"] for n in reminder["nudges"]]), ("Holiday", [offset]))

        self.open(f"/cfg/{KEY}#notify/{saved['id']}")
        expect(field).to_have_value("4000")
        field.fill("4001")
        expect(field).to_have_value("3650")

    def test_a_new_nudge_starts_in_the_unit_that_fits_the_schedule(self):
        """Room between sends, or until a single one, picks days, hours or minutes until the user does."""
        self.open(f"/cfg/{KEY}#notify")
        # What the server lists next, in seconds from now
        times = []
        self.page.route(
            re.compile(r"/preview\?"),
            lambda route: route.fulfill(json={"next": [int(time.time()) + due for due in times]}),
        )
        self.page.click("#notify-add-reminder")
        self.page.click("#reminder-nudges-toggle")
        unit = self.page.locator(".reminder-nudge-row select")
        day = 86400

        def shows(size, *due):
            times[:] = due
            self.page.evaluate("reminderSchedulePreview()")
            expect(unit).to_have_value(str(size))

        # Sent once: how far away it is
        shows(86400, 10 * day)
        shows(3600, day)
        shows(60, 3000)
        # Repeating: the time between sends, however far away the first is
        self.page.locator(".reminder-recurring-toggle").click()
        shows(86400, 60, 60 + 30 * day, 60 + 58 * day)
        shows(3600, 90 * day, 91 * day, 92 * day)
        shows(60, 90 * day, 90 * day + 3600)
        shows(86400, 60, 60 + 7 * day)

        # A unit that was picked stays; seconds can be, but not under 30
        row = self.page.locator(".reminder-nudge-row")
        self.nudge(row, unit="Seconds")
        times[:] = [60, 60 + 30 * day]
        with self.page.expect_response(re.compile(r"/preview\?")):
            self.page.evaluate("reminderSchedulePreview()")
        expect(unit).to_have_value("1")
        error = self.page.locator("#reminder-nudges-panel .reminder-field-error")
        self.nudge(row, "29")
        self.page.click("#reminder-name")
        expect(error).to_contain_text("30 seconds apart")
        row.locator(".reminder-interval").fill("30")
        self.page.click("#reminder-name")
        expect(error).to_have_count(0)

    def test_nudge_cards_offer_what_fits_and_add_it(self):
        """The cards beside Nudges suggest times that suit the schedule, and add or remove one when picked."""
        self.assertTrue(self.cache.put(KEY, "urls:\n  - json://localhost\n", "yaml"))
        self.open(f"/cfg/{KEY}#notify")
        times = []

        def preview(route):
            """List these times next, in seconds from now."""
            route.fulfill(json={"next": [int(time.time()) + due for due in times]})

        self.page.route(re.compile(r"/preview\?"), preview)
        self.page.fill("#id_body", "Hi")
        self.page.click("#notify-add-reminder")
        cards = self.page.locator("#reminder-nudge-cards label")
        lit = self.page.locator("#reminder-nudge-cards label:has(:checked)")
        rows = self.page.locator(".reminder-nudge-row")
        day = 86400

        def shows(due, *names):
            times[:] = due
            self.page.evaluate("reminderSchedulePreview()")
            expect(cards).to_have_text([re.compile(f"{name}$") for name in names])

        month, week, days, one, hours, hour, half, quarter, five = (
            f"{name} before"
            for name in (
                "1 month",
                "1 week",
                "3 days",
                "1 day",
                "3 hours",
                "1 hour",
                "30 minutes",
                "15 minutes",
                r"\D5 minutes",
            )
        )
        # Sent once: only what is still ahead, and nothing once it has passed
        shows([40 * day], month, week, one, hour, quarter)
        shows([4 * day - 60], days, one, hours, hour, quarter)
        shows([1200], quarter, five)
        shows([])
        # Repeating: only what is closer than the next time
        self.page.locator(".reminder-recurring-toggle").click()
        shows([60, 60 + 7 * day, 60 + 14 * day], days, one, hours, hour, quarter)
        shows([60, 60 + day], hours, hour, half, quarter, five)
        self.page.locator(".reminder-recurring-toggle").click()
        shows([40 * day], month, week, one, hour, quarter)

        # Picking one adds its row, and leaves the section closed for the user to open
        expect(lit).to_have_count(0)
        panel = self.page.locator("#reminder-nudges-panel")
        expect(panel).to_be_hidden()
        cards.nth(2).click()
        expect(lit).to_have_text([re.compile(one)])
        expect(panel).to_be_hidden()
        cards.nth(4).click()
        expect(lit).to_have_text([re.compile(one), re.compile(quarter)])
        expect(panel).to_be_hidden()
        expect(rows).to_have_count(2)
        # Once open it stays open, and a card picked then keeps an empty row ready for more
        self.page.click("#reminder-nudges-toggle")
        expect(panel).to_be_visible()
        expect(rows).to_have_count(2)
        cards.nth(4).click()
        expect(rows).to_have_count(1)
        cards.nth(4).click()
        expect(lit).to_have_text([re.compile(one), re.compile(quarter)])
        expect(panel).to_be_visible()
        expect(rows).to_have_count(3)
        # The rows are sorted a moment later, which leaves the empty one last
        expect(rows.last.locator(".reminder-interval")).to_have_value("")
        self.assertEqual(self.nudges_shown()[:2], ["1 86400 before history", "15 60 before history"])
        # Picking it again removes it
        cards.nth(2).click()
        expect(lit).to_have_text([re.compile(quarter)])
        expect(cards).to_have_count(5)
        expect(panel).to_be_visible()

        # A row of one's own gets a card; one too close to it is no longer offered
        self.nudge(rows.last, "3600", unit="Seconds")
        self.page.click("#reminder-name")
        expect(lit).to_have_text([re.compile(hour), re.compile(quarter)])
        rows.nth(0).locator(".reminder-interval").fill("3601")
        self.page.click("#reminder-name")
        expect(cards).to_have_text([re.compile(name) for name in (month, week, one, "3,601 seconds before", quarter)])
        cards.nth(3).click()
        expect(rows).to_have_count(1)

        # An empty row already open stays, under what the card adds
        self.page.click("#reminder-nudge-add")
        rows.last.evaluate("row => { row.dataset.mine = '1'; }")
        cards.nth(2).click()
        expect(rows).to_have_count(3)
        expect(rows.nth(0).locator(".reminder-interval")).to_have_value("1")
        self.assertEqual(self.nudges_shown()[:2], ["1 86400 before history", "15 60 before history"])
        expect(rows.last).to_have_attribute("data-mine", "1")
        expect(rows.last.locator(".reminder-interval")).to_have_value("")
        self.page.unroute(re.compile(r"/preview\?"), preview)

        # The Before and After choice is as tall as the fields beside it
        heights = rows.nth(0).evaluate(
            """row => ['.reminder-interval', '.reminder-nudge-choices', '.notify-template-remove']
              .map(name => Math.round(row.querySelector(name).getBoundingClientRect().height))"""
        )
        self.assertLessEqual(max(heights) - min(heights), 1, heights)

    def test_save_reminder_shows_when_there_are_changes(self):
        """Save Reminder is marked while a saved reminder differs from how it was opened."""
        self.assertTrue(self.cache.put(KEY, "urls:\n  - json://localhost:\n      tag: family, work\n", "yaml"))
        saved = self.call_reminders(
            "post",
            payload={
                "name": "Trip",
                "body": "Pack",
                "tag": "family,work",
                "when": {"tz": "Etc/UTC", "at": "2099-06-01T09:00:00"},
                "template": {"b": "1", "a": "2"},
                "nudges": [{"offset": 600}, {"offset": -86400}],
            },
        )
        save = self.page.locator("#notify-add-reminder")
        marked, plain = re.compile("is-unsaved"), re.compile(r"^(?!.*is-unsaved)")

        # A new one is never marked
        self.open(f"/cfg/{KEY}#notify")
        self.page.fill("#id_body", "Hi")
        self.page.click("#notify-add-reminder")
        self.page.fill("#reminder-name", "New")
        self.page.wait_for_timeout(300)
        expect(save).to_have_class(plain)

        self.page.goto("about:blank")
        self.open(f"/cfg/{KEY}#notify/{saved['id']}")
        rows = self.page.locator(".reminder-nudge-row")
        expect(rows).to_have_count(2)
        # Looking around changes nothing
        self.page.click("#reminder-name")
        self.page.click("#reminder-nudge-add")
        self.page.wait_for_timeout(300)
        expect(save).to_have_class(plain)

        # Each change marks it, and changing it back clears it
        for field, value, before in (("#id_body", "Pack!", "Pack"), ("#reminder-name", "Trips", "Trip")):
            self.page.fill(field, value)
            expect(save).to_have_class(marked)
            expect(save).to_have_attribute("data-tooltip", "Unsaved changes")
            self.page.fill(field, before)
            expect(save).to_have_class(plain)
            self.assertIsNone(save.get_attribute("data-tooltip"))
        chip = self.page.locator("#notify .chips .chip", has_text="family")
        chip.locator(".close").click()
        expect(save).to_have_class(marked)
        self.page.locator("#notify .chips input").fill("family")
        self.page.locator("#notify .chips input").press("Enter")
        expect(save).to_have_class(plain)
        self.page.locator(".reminder-recurring-toggle").click()
        expect(save).to_have_class(marked)
        self.page.locator(".reminder-recurring-toggle").click()
        expect(save).to_have_class(plain)
        self.nudge(rows.last, "2", unit="Days")
        expect(save).to_have_class(marked)
        self.page.locator("#reminder-nudge-cards label:has(:checked)", has_text="2 days").click()
        expect(save).to_have_class(plain)

        # Saving it leaves nothing waiting
        self.page.fill("#id_body", "Pack!")
        expect(save).to_have_class(marked)
        save.click()
        expect(self.page.locator("#reminders")).to_be_visible()
        expect(save).to_have_class(plain)

    def test_a_reminder_link_opened_on_a_loaded_page_survives_a_refresh(self):
        """The address keeps the reminder's ID while it is being changed, and only then."""
        when = {"tz": "Etc/UTC", "at": "2099-06-01T09:00:00"}
        first, second = (
            self.call_reminders("post", payload={"name": name, "body": name, "tag": "family", "when": when})
            for name in ("Trip", "Visit")
        )
        name = self.page.locator("#reminder-name")
        for tab in ("overview", "notify", "reminders"):
            with self.subTest(tab=tab):
                self.page.goto("about:blank")
                self.open(f"/cfg/{KEY}#{tab}")
                for reminder in (first, second):
                    link = f"{self.live_server_url}/cfg/{KEY}#notify/{reminder['id']}"
                    self.open(f"/cfg/{KEY}#notify/{reminder['id']}")
                    expect(name).to_have_value(reminder["name"])
                    self.assertEqual(self.page.url, link)

                # Choosing the tab it is already on changes nothing
                self.page.click(".tabs.config-overview a[href='#notify']")
                self.assertEqual(self.page.url, link)
                self.page.reload()
                self.settle()
                expect(name).to_have_value("Visit")
                self.assertEqual(self.page.url, link)

                # Another tab has its own address
                self.page.click(".tabs.config-overview a[href='#overview']")
                self.assertEqual(self.page.url, f"{self.live_server_url}/cfg/{KEY}#overview")

    def test_the_language_of_a_reminder_is_shown_and_can_be_changed(self):
        """It starts as the page's, stays as saved for whoever edits it, and is tagged on every card."""
        self.assertTrue(self.cache.put(KEY, "urls:\n  - json://localhost\n", "yaml"))
        field = self.page.locator("#reminder-language-field")
        shown = field.locator("input.select-dropdown")
        self.open(f"/cfg/{KEY}#notify")
        self.page.fill("#id_body", "Hi")
        # Only a reminder has one, so it waits for that section
        expect(field).to_be_hidden()
        self.page.click("#notify-add-reminder")
        expect(field).to_be_visible()
        # It sits at the end of the name's line, taking little room
        name = self.page.locator("#reminder-name").bounding_box()
        box = field.bounding_box()
        self.assertGreaterEqual(box["x"] + 1, name["x"] + name["width"])
        self.assertLess(box["y"], name["y"] + name["height"])
        self.assertLess(box["width"], 130)
        self.page.click("#reminder-nudges-toggle")
        self.nudge(self.page.locator(".reminder-nudge-row").first, "2")
        expect(shown).to_have_value("EN")
        saved = self.save_reminder()
        self.assertEqual(saved["language"], "en")

        # Someone reading in French sees, and keeps, the language it has
        self.context.add_cookies([{"name": settings.LANGUAGE_COOKIE_NAME, "value": "fr", "url": self.live_server_url}])
        self.page.goto("about:blank")
        self.open("/reminders")
        tag = self.page.locator("#reminder-list .reminder-card .reminder-language-tag")
        expect(tag.locator("[aria-hidden]")).to_have_text("EN")
        expect(tag.locator(".sr-only")).to_have_text("Langue: English")
        self.open(f"/cfg/{KEY}#notify/{saved['id']}")
        expect(shown).to_have_value("EN")
        self.nudge(self.page.locator(".reminder-nudge-row").first, "2")
        self.assertEqual(self.save_reminder()["language"], "en")

        # Until they pick another, which counts as a change to save
        self.page.goto("about:blank")
        self.open(f"/cfg/{KEY}#notify/{saved['id']}")
        expect(shown).to_have_value("EN")
        shown.click()
        field.locator(".dropdown-content li", has_text="FR").dispatch_event("click")
        expect(shown).to_have_value("FR")
        expect(self.page.locator("#notify-add-reminder")).to_have_class(re.compile("is-unsaved"))
        self.assertEqual(self.save_reminder()["language"], "fr")
        self.open("/reminders")
        expect(tag.locator("[aria-hidden]")).to_have_text("FR")

        # One saved without a language, or without nudges, is tagged the same
        with self.cache.reminder_guard():
            path = self.cache.reminder_path(KEY)
            events = self.cache.read_reminders(path)
            events[0].pop("language")
            events[0]["nudges"] = []
            self.cache.write_reminders(path, events)
        self.open("/reminders")
        expect(tag.locator("[aria-hidden]")).to_have_text("EN")

        # So is each of its times on the calendar, once in every view
        self.page.goto("about:blank")
        self.open(f"/cfg/{KEY}#reminders")
        for view in ("listMonth", "timeGridWeek", "dayGridMonth"):
            self.page.evaluate(
                "([view, at]) => reminderCalendar.changeView(view, new Date(at * 1000))", [view, events[0]["next"]]
            )
            listed = self.page.locator("#reminder-calendar .reminder-calendar-event")
            expect(listed).to_have_count(1)
            expect(listed.locator(".reminder-language-tag [aria-hidden]")).to_have_text("EN")
            if view == "timeGridWeek":
                # On a filled block it is as easy to read as the name, in both themes
                for theme in ("light", "dark"):
                    self.page.goto("about:blank")
                    self.open(f"/cfg/{KEY}?theme={theme}#reminders")
                    self.page.evaluate(
                        "([view, at]) => reminderCalendar.changeView(view, new Date(at * 1000))",
                        [view, events[0]["next"]],
                    )
                    expect(listed).to_have_count(1)
                    look = listed.evaluate("""event => {
                      const tag = getComputedStyle(event.querySelector('.reminder-language-tag'));
                      const time = getComputedStyle(event.querySelector('.reminder-event-time'));
                      return {tag: tag.color, time: time.color, opacity: tag.opacity};
                    }""")
                    self.assertEqual(look["tag"], look["time"])
                    self.assertEqual(look["opacity"], "1")
        # The form is back to the page's own for the next one
        self.open(f"/cfg/{KEY}#notify")
        self.page.click("#notify-add-reminder")
        expect(shown).to_have_value("FR")

    def test_a_reminder_set_in_the_past_is_saved_with_its_follow_up(self):
        """The form warns that it will not be sent, saves it all the same, and shows it as skipped."""
        self.assertTrue(self.cache.put(KEY, "urls:\n  - json://localhost\n", "yaml"))
        self.open(f"/cfg/{KEY}#notify")
        self.page.fill("#id_body", "Hi")
        self.page.click("#notify-add-reminder")
        self.page.click("#reminder-nudges-toggle")
        self.nudge(self.page.locator(".reminder-nudge-row").nth(0), "2", unit="Days", side="After")
        # A day ago, at the same time
        self.page.evaluate("""() => {
          const parts = reminderLocalParts(Math.floor(Date.now() / 1000) - 86400, reminderViewZone);
          reminderElement('reminder-date').value = parts.date;
          reminderElement('reminder-time').value = parts.time;
          reminderStartDefault = null;
          reminderSchedulePreview();
        }""")
        expect(self.page.locator(".reminder-field-warning")).to_have_text(
            "This time has already passed, so the reminder will not be sent."
        )

        saved = self.save_reminder(202)
        # Said again once saved, for someone who saves before the form's own warning shows
        toast = self.page.locator(".toast, .swal2-toast").filter(has_text="Reminder saved.")
        expect(toast).to_contain_text("This time has already passed, so the reminder will not be sent.")
        self.assertIsNone(saved["next"])
        self.assertGreater(saved["nudges"][0]["next"], time.time())
        # With no time of its own left, the calendar cannot show it, so its card does
        expect(self.view_tab("All")).to_have_attribute("aria-selected", "true")
        expect(self.page.locator("#reminders .reminder-card-saved")).to_be_in_viewport()
        expect(self.page.locator("#reminders .reminder-card-saved")).to_have_count(0)
        self.open("/reminders")
        card = self.page.locator("#reminder-list .reminder-card")
        expect(card).to_contain_text("Skipped")
        self.assertEqual(self.page.evaluate("saved => reminderStates(saved)", saved), "active skipped")

    def test_days_in_the_list_open_and_close(self):
        """Days gone by start closed; a filter opens them all, and clearing it puts each back as it was left."""
        now = int(time.time())
        for name in ("One", "Two"):
            self.call_reminders("post", payload=json.loads(_reminder(name)))
        path = self.cache.reminder_path(KEY)
        with self.cache.reminder_guard():
            events = self.cache.read_reminders(path)
            for event, days in zip(events, (2, 4), strict=True):
                event["last"] = {"at": now - days * 86400, "ok": False, "reason": "late"}
            self.cache.write_reminders(path, events)

        self.open(f"/cfg/{KEY}#reminders")
        # A list of the days around today, whichever months they fall in
        self.page.evaluate(
            "([start, end]) => reminderCalendar.changeView('list', {start: new Date(start), end: new Date(end)})",
            [(now - 5 * 86400) * 1000, (now + 5 * 86400) * 1000],
        )
        # A custom range does not load its own reminders, so ask for them
        self.page.evaluate("reminderCalendar.refetchEvents()")
        self.settle()
        days = self.page.locator("#reminder-calendar .reminder-calendar-day")
        past = self.page.locator("#reminder-calendar .reminder-calendar-day[data-past]")
        expect(past).to_have_count(2)
        first, second = (past.nth(at).locator(".reminder-calendar-day-header") for at in (0, 1))
        self.assertGreater(days.count(), 2)

        def shown():
            return [past.nth(at).locator(".reminder-event-row").is_visible() for at in (0, 1)]

        def pick(state):
            self.page.evaluate(
                """state => {
                  reminderStateSelect.value = state;
                  reminderStateSelect.dispatchEvent(new Event('change'));
                }""",
                state,
            )
            self.settle()

        self.assertEqual(shown(), [False, False])
        expect(days.last.locator(".reminder-event-row").first).to_be_visible()
        expect(first).to_have_attribute("aria-expanded", "false")
        first.click()
        expect(first).to_have_attribute("aria-expanded", "true")
        self.assertEqual(shown(), [True, False])
        # As it is after the list is loaded again
        self.page.evaluate("reminderLoad()")
        self.settle()
        self.assertEqual(shown(), [True, False])

        # Filtered, both open; then each is as it was
        pick("skipped")
        self.assertEqual(shown(), [True, True])
        pick("")
        self.assertEqual(shown(), [True, False])

        # One closed during a filter stays closed after it, and opens again with the next
        pick("skipped")
        first.press("Enter")
        self.assertEqual(shown(), [False, True])
        pick("")
        self.assertEqual(shown(), [False, False])
        pick("skipped")
        self.assertEqual(shown(), [True, True])
        pick("")

        # A search shows the All view, and leaves the days as they were
        second.press("Space")
        self.page.fill("#reminder-search", "One")
        expect(self.page.locator(".reminder-all-view")).to_be_visible()
        self.page.fill("#reminder-search", "")
        self.settle()
        self.assertEqual(shown(), [False, True])

    def test_every_day_in_the_list_closes_and_opens_together(self):
        """One button closes or opens every day, and each heading still counts its reminders."""
        now = int(time.time())
        for name in ("One", "Two", "Three"):
            self.call_reminders("post", payload=json.loads(_reminder(name)))
        path = self.cache.reminder_path(KEY)
        with self.cache.reminder_guard():
            events = self.cache.read_reminders(path)
            events[0]["last"] = {"at": now - 2 * 86400, "ok": False, "reason": "late"}
            events[2]["enabled"] = False
            self.cache.write_reminders(path, events)

        self.open(f"/cfg/{KEY}#reminders")
        self.page.evaluate(
            "([start, end]) => reminderCalendar.changeView('list', {start: new Date(start), end: new Date(end)})",
            [(now - 5 * 86400) * 1000, (now + 5 * 86400) * 1000],
        )
        # A custom range does not load its own reminders, so ask for them
        self.page.evaluate("reminderCalendar.refetchEvents()")
        self.settle()
        button = self.page.locator("#reminder-days-toggle")
        headers = self.page.locator("#reminder-calendar .reminder-calendar-day-header")
        rows = self.page.locator("#reminder-calendar .reminder-event-row:visible")
        days = headers.count()
        self.assertGreater(days, 2)

        def counts(header):
            return header.locator(".reminder-day-counts .sr-only").all_text_contents()

        self.assertEqual(counts(headers.first), ["Skipped: 1"])
        self.assertEqual(counts(headers.last), ["Active: 2", "Paused: 1"])

        # Closed together, with the counts still in sight
        expect(button).to_have_attribute("aria-label", "Collapse All")
        button.click()
        expect(rows).to_have_count(0)
        expect(headers.last.locator(".reminder-day-counts")).to_be_visible()
        expect(button).to_have_attribute("aria-label", "Expand All")

        # Then opened together, days gone by included
        button.click()
        expect(
            self.page.locator("#reminder-calendar .reminder-calendar-day-header[aria-expanded='true']")
        ).to_have_count(days)
        expect(headers.first).to_have_attribute("aria-expanded", "true")
        expect(button).to_have_attribute("aria-label", "Collapse All")

        # The counts follow a change
        self.call_reminders("patch", f"{events[1]['id']}", {"enabled": False})
        self.page.evaluate("reminderLoad()")
        self.settle()
        self.assertEqual(counts(headers.last), ["Active: 1", "Paused: 2"])

        # Closed together during a filter, they stay closed after it
        choose = """state => {
          reminderStateSelect.value = state;
          reminderStateSelect.dispatchEvent(new Event('change'));
        }"""
        self.page.evaluate(choose, "paused")
        self.settle()
        self.assertEqual(counts(headers.last), ["Paused: 2"])
        button.click()
        self.page.evaluate(choose, "")
        self.settle()
        expect(headers.last).to_have_attribute("aria-expanded", "false")

        # Only the list has days to open
        self.page.evaluate("reminderCalendar.changeView('dayGridMonth')")
        expect(button).to_be_hidden()
        self.page.evaluate("reminderCalendar.changeView('listMonth')")
        expect(button).to_be_visible()

    def test_a_sent_reminder_can_be_paused_until_its_last_nudge(self):
        """Its card has a Pause button while a nudge is still to come, and none once finished."""
        for name, nudges in (("Finished", []), ("Nudged", [{"offset": 86400}])):
            when = {"tz": "Etc/UTC", "at": "2099-01-01T09:00:00"}
            self.call_reminders("post", payload={**json.loads(_reminder(name)), "when": when, "nudges": nudges})
        path = self.cache.reminder_path(KEY)
        sent = int(time.time()) - 60
        with self.cache.reminder_guard():
            events = self.cache.read_reminders(path)
            for event in events:
                event.update({"next": None, "runs": 1, "occurred": sent, "last": {"at": sent, "ok": True}})
                for nudge in event["nudges"]:
                    nudge["next"] = sent + nudge["offset"]
            self.cache.write_reminders(path, events)

        self.open("/reminders")
        cards = self.page.locator("#reminder-list .reminder-card")
        expect(cards).to_have_count(2)
        expect(cards.filter(has_text="Finished").get_by_role("button", name="Pause", exact=True)).to_have_count(0)
        card = cards.filter(has_text="Nudged")
        line = card.locator(".reminder-card-line", has_text="Next")
        due = self.page.evaluate("due => reminderFormatTime(due)", sent + 86400)
        for button, enabled in (("Pause", False), ("Resume", True)):
            # Next names the nudge it waits for, which the count then leaves out
            expect(line).to_have_text("Next: -" if enabled else f"Next Nudge: {due}")
            expect(card.locator(".reminder-card-line", has_text="Nudges")).to_have_text("Nudges: 1")
            card.get_by_role("button", name=button, exact=True).click()
            expect(card.get_by_role("button", name="Pause" if enabled else "Resume", exact=True)).to_be_visible()
            saved = next(event for event in self.cache.read_reminders(path) if event["name"] == "Nudged")
            self.assertEqual((saved["enabled"], saved["nudges"][0]["next"]), (enabled, sent + 86400))

        # It still takes one line on a phone
        self.page.set_viewport_size({"width": 375, "height": 800})
        expect(line).to_have_text(f"Next Nudge: {due}")
        last = card.locator(".reminder-card-line", has_text="Last")
        heights = [part.evaluate("part => part.getBoundingClientRect().height") for part in (line, last)]
        self.assertAlmostEqual(*heights, delta=2)
        expect(cards.filter(has_text="Finished").locator(".reminder-card-line", has_text="Next")).to_have_text(
            "Next: -"
        )

    def test_deleting_a_reminder_always_asks_first(self):
        """A past row clears its result at once, but asks before its whole reminder is deleted."""
        past = int(time.time()) - 60
        later = {"when": {"tz": "Etc/UTC", "at": "2099-01-01T09:00:00"}}
        for name, nudges in (("Finished", []), ("Nudged", [{"offset": -3600}, {"offset": 86400}]), ("Series", [])):
            when = {} if name == "Series" else later
            self.call_reminders("post", payload={**json.loads(_reminder(name)), **when, "nudges": nudges})
        path = self.cache.reminder_path(KEY)
        with self.cache.reminder_guard():
            events = self.cache.read_reminders(path)
            for event in events:
                event["last"] = {"at": past, "ok": False, "reason": "late"}
                if event["name"] != "Series":
                    event["next"] = None
            self.cache.write_reminders(path, events)

        self.open(f"/cfg/{KEY}#reminders")
        self.page.evaluate("at => reminderCalendar.changeView('listMonth', new Date(at * 1000))", past)
        self.settle()
        # Just after midnight this day has passed, so it would start closed
        self.page.evaluate("at => reminderDaysPick([reminderClock(at, reminderViewZone).date], true)", past)
        prompt = self.page.locator(".reminder-delete-popup")
        rows = self.page.locator("#reminder-calendar .reminder-calendar-event").filter(has_text="Skipped")
        expect(rows).to_have_count(3)

        # Even one with nothing left to send
        rows.filter(has_text="Finished").get_by_role("button", name="Delete", exact=True).click()
        expect(prompt.locator(".reminder-delete-card")).to_contain_text("Finished")
        prompt.get_by_role("button", name="Cancel").click()
        expect(prompt).to_have_count(0)
        expect(rows).to_have_count(3)
        rows.filter(has_text="Finished").get_by_role("button", name="Delete", exact=True).click()
        prompt.get_by_role("button", name="Delete", exact=True).click()
        expect(rows).to_have_count(2)
        # Clearing a result keeps the reminder, so its button has another icon
        icons = [rows.filter(has_text=name).locator(".reminder-action-delete i") for name in ("Series", "Nudged")]
        self.assertEqual([icon.text_content() for icon in icons], ["close", "delete"])
        rows.filter(has_text="Series").get_by_role("button", name="Clear this result", exact=True).click()
        toast = self.page.locator(".toast, .swal2-toast")
        expect(toast.filter(has_text="Result cleared.")).to_be_visible()
        expect(rows).to_have_count(1)
        expect(prompt).to_have_count(0)
        # The series itself is still there, only without its last result
        self.assertEqual({event["name"] for event in self.cache.read_reminders(path)}, {"Nudged", "Series"})

        rows.filter(has_text="Nudged").get_by_role("button", name="Delete", exact=True).click()
        # It names the nudges that go with it
        expect(prompt.locator(".reminder-delete-card")).to_contain_text("Nudges: 1 hour before · 1 day after")
        prompt.get_by_role("button", name="Cancel").click()
        expect(prompt).to_have_count(0)

        # The list of every reminder asks the same way, with nothing about nudges when there are none
        self.open("/reminders")
        cards = self.page.locator("#reminder-list .reminder-card")
        for name, text in (("Nudged", "Nudges: 1 hour before · 1 day after"), ("Series", None)):
            cards.filter(has_text=name).get_by_role("button", name="Delete", exact=True).click()
            card = prompt.locator(".reminder-delete-card")
            expect(card).to_contain_text(name)
            if text:
                expect(card).to_contain_text(text)
            else:
                expect(card).not_to_contain_text("Nudges")
            prompt.get_by_role("button", name="Cancel").click()
            expect(prompt).to_have_count(0)
        self.settle()
        self.assertEqual({event["name"] for event in self.cache.read_reminders(path)}, {"Nudged", "Series"})

    def test_removing_one_time_says_so(self):
        """Removing one time of a series says that it was removed, not saved."""
        self.call_reminders("post", payload=json.loads(_reminder("Series")))
        self.open(f"/cfg/{KEY}#reminders")
        self.page.evaluate("reminderCalendar.next()")
        self.settle()
        row = self.page.locator("#reminder-calendar .reminder-calendar-event").first
        row.get_by_role("button", name="Delete", exact=True).click()
        self.page.locator(".reminder-delete-popup").get_by_role("button", name="Delete Entry").click()
        toast = self.page.locator(".toast, .swal2-toast")
        expect(toast.filter(has_text="Entry removed.")).to_be_visible()
        [event] = self.cache.read_reminders(self.cache.reminder_path(KEY))
        self.assertEqual(len(event["skip"]), 1)

    def test_times_skipped_in_another_tab_stay_skipped(self):
        """Removing one time, or saving the form, keeps a time skipped since the page was loaded."""
        path = self.cache.reminder_path(KEY)
        for save in (False, True):
            with self.subTest(form=save):
                added = self.call_reminders("post", payload=json.loads(_reminder("Series")))
                self.open(f"/cfg/{KEY}#reminders")
                self.page.evaluate("reminderCalendar.next()")
                self.settle()
                # The month shown, as the days beside it are loaded too
                due = self.page.evaluate(
                    """reminderCalendar.getEvents()
                      .filter(event => event.start >= reminderCalendar.view.currentStart)
                      .map(event => event.extendedProps.at).sort()"""
                )
                # Another tab skips a later time
                self.call_reminders("patch", added["id"], {"skip": [due[2]]})
                if save:
                    self.page.evaluate("reminderEdit(reminderItems[0])")
                    self.page.fill("#reminder-name", "Renamed")
                    self.save_reminder()
                    expected = {due[2]}
                else:
                    row = self.page.locator("#reminder-calendar .reminder-calendar-event").first
                    row.get_by_role("button", name="Delete", exact=True).click()
                    self.page.locator(".reminder-delete-popup").get_by_role("button", name="Delete Entry").click()
                    expect(self.page.locator(".toast, .swal2-toast").filter(has_text="Entry removed.")).to_be_visible()
                    expected = {due[0], due[2]}
                [event] = self.cache.read_reminders(path)
                self.assertEqual(event["name"], "Renamed" if save else "Series")
                self.assertEqual(set(event["skip"]), expected)
                # Away from the page, so nothing is still being loaded
                self.open("/")
                with self.cache.reminder_guard():
                    self.cache.write_reminders(path, [])

    def test_cards_and_list_rows_show_the_next_nudge(self):
        """A reminder says how many nudges it has and when the next one is sent."""
        soon = int(time.time()) // 60 * 60 + 7200
        when = {"tz": "Etc/UTC", "at": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(soon))}
        nudges = [{"offset": -3600}, {"offset": -86400}, {"offset": 600}]
        self.call_reminders(
            "post", payload={"name": "Trip", "body": "x", "tag": "family", "when": when, "nudges": nudges}
        )
        self.call_reminders("post", payload={"name": "Plain", "body": "x", "tag": "family", "when": when})
        self.open("/reminders")
        cards = self.page.locator("#reminder-list .reminder-card")
        due = self.page.evaluate("due => reminderFormatTime(due)", soon - 3600)
        expect(cards.filter(has_text="Trip")).to_contain_text(f"Nudges: 3 · Next: {due}")
        expect(cards.filter(has_text="Plain")).not_to_contain_text("Nudges")

        self.open(f"/cfg/{KEY}#reminders")
        self.view_tab("List").click()
        # The time may fall in the next month
        self.page.evaluate("at => reminderCalendar.gotoDate(at * 1000)", soon)
        row = self.page.locator(".reminder-event-text", has_text="Trip")
        due = self.page.evaluate("due => reminderFormatTime(due)", soon - 3600)
        expect(row).to_contain_text(f"Nudges: 3 · Next: {due}")

        # The nudges share a line while there is room, and take their own when there is not
        tops = """row => Array.from(row.querySelector('.reminder-shared-line').children)
          .map(line => Math.round(line.getBoundingClientRect().bottom))"""
        size = self.page.viewport_size
        first, second = row.evaluate(tops)
        self.assertLessEqual(abs(first - second), 6)
        self.page.set_viewport_size({"width": 375, "height": 800})
        first, second = row.evaluate(tops)
        self.assertGreater(second - first, 10)
        self.page.set_viewport_size(size)

        # Only the time it is sent is written, not a range
        times = self.page.locator("#reminder-calendar .reminder-event-time")
        expect(times.first).to_have_text(re.compile(r"^\d+:\d\d ?[ap]m$", re.IGNORECASE))
        # In another timezone the nudge's time follows, and only that timezone is named
        self.page.evaluate("reminderSetViewZone('Asia/Tokyo')")
        moment = time.gmtime(soon - 3600 + 9 * 3600)
        tokyo = f"{time.strftime('%b', moment)} {moment.tm_mday}, {moment.tm_year}, {moment.tm_hour % 12 or 12}"
        listed = self.page.locator("#reminder-calendar .reminder-event-row", has_text="Trip")
        expect(listed).to_contain_text(f"Next: {tokyo}:{moment.tm_min:02d}")
        expect(listed).to_contain_text(f"Once · {time.strftime('%H:%M', time.gmtime(soon + 9 * 3600))} · Asia/Tokyo")
        expect(listed).not_to_contain_text("Etc/UTC")
        expect(listed.locator(".reminder-zone-tag")).to_have_count(0)
        # One late in the evening is listed once, not on the next day too
        self.page.evaluate("reminderSetViewZone('Etc/UTC')")
        late = time.strftime("%Y-%m-%dT23:30:00", time.gmtime(soon))
        self.call_reminders(
            "post", payload={"name": "Late", "body": "x", "tag": "family", "when": {"tz": "Etc/UTC", "at": late}}
        )
        self.page.evaluate("reminderLoad()")
        expect(self.page.locator(".reminder-event-text", has_text="Late")).to_have_count(1)

        # Each time of a series counts down to its own nudges; a sent one only to its follow-ups
        text = "([reminder, at, past]) => reminderNudgesText(reminder, at, past)"
        series = {
            "when": {"cron": "0 0 9"},
            "nudges": [{"offset": -3600, "next": soon + 82800}, {"offset": 600, "next": soon + 600}],
        }
        shown = self.page.evaluate("due => reminderFormatTime(due)", soon + 82800)
        self.assertEqual(self.page.evaluate(text, [series, soon + 86400, False]), f"2 · Next: {shown}")
        self.assertEqual(self.page.evaluate(text, [series, soon - 7300, True]), "2")
        series["nudges"][1]["next"] = soon - 7000
        shown = self.page.evaluate("due => reminderFormatTime(due)", soon - 7000)
        self.assertEqual(self.page.evaluate(text, [series, soon - 7600, True]), f"2 · Next: {shown}")
        self.assertEqual(self.page.evaluate(text, [{**series, "enabled": False}, None, False]), "2")

    def test_lists_tell_a_reminder_in_the_timezone_shown(self):
        """A reminder's time and days are told in the timezone shown; what cannot be moved keeps its own."""
        self.open(f"/cfg/{KEY}#reminders")

        def told(zone, when, at, **extra):
            """The reminder's line, and whether it has the tag naming the timezone shown."""
            return self.page.evaluate(
                """([zone, reminder, at]) => {
                  reminderViewZone = zone;
                  return [reminderSummary(reminder, at), Boolean(reminderShownInTag(reminder))];
                }""",
                [zone, {"when": when, **extra}, at],
            )

        def every(unit, **rule):
            return {
                "tz": "America/Toronto",
                "at": "2026-01-05T23:30:00",
                "every": {"unit": unit, "interval": 1, **rule},
            }

        winter = calendar.timegm((2026, 1, 6, 4, 30, 0))
        summer = calendar.timegm((2026, 7, 7, 3, 30, 0))
        week = every("weeks", days=["Mon", "Sat", "Sun"])
        self.assertEqual(
            told("America/Toronto", week, winter), ["Every week · Mon, Sat, Sun · 23:30 · America/Toronto", False]
        )
        # Past midnight in Tokyo, so each day moves on; the hour follows the clocks of that date
        self.assertEqual(told("Asia/Tokyo", week, winter), ["Every week · Mon, Tue, Sun · 13:30 · Asia/Tokyo", False])
        self.assertEqual(told("Asia/Tokyo", week, summer), ["Every week · Mon, Tue, Sun · 12:30 · Asia/Tokyo", False])
        # Drift is told beside the timezone, not in the time
        self.assertEqual(
            told("America/Vancouver", {**week, "drift": 90}, winter + 90),
            ["Every week · Mon, Sat, Sun · 20:30 · America/Vancouver +90s", False],
        )
        # The 1st of a month here can be the last of the month before there
        first = {"tz": "Asia/Tokyo", "at": "2026-02-01T09:00:00"}
        first["every"] = {"unit": "months", "interval": 1, "months": [1, 2]}
        at = calendar.timegm((2026, 2, 1, 0, 0, 0))
        self.assertEqual(
            told("America/Toronto", first, at), ["Every month · Jan, Dec · 19:00 · America/Toronto", False]
        )
        # A finished one with no time left uses its own date
        once = {"tz": "Etc/UTC", "at": "2020-07-01T09:00:00"}
        self.assertEqual(told("America/Toronto", once, None), ["Once · 05:00 · America/Toronto", False])

        # These only make sense in their own timezone, so they keep it and get the tag
        for when in (
            {"tz": "America/Toronto", "cron": "0 0 9"},
            every("minutes", days=["Mon"]),
            {"tz": "Not/Known", "at": "2099-01-01T09:00:00"},
        ):
            with self.subTest(when=when):
                line, tagged = told("Asia/Tokyo", when, winter)
                self.assertTrue(line.endswith(when["tz"]), line)
                self.assertTrue(tagged)

    def test_an_open_unit_menu_keeps_its_row_in_place(self):
        """Rows wait to be sorted while a unit menu is open, so it does not close on its own."""
        self.open(f"/cfg/{KEY}#notify")
        self.page.click("#notify-add-reminder")
        self.page.click("#reminder-nudges-toggle")
        rows = self.page.locator(".reminder-nudge-row")
        self.nudge(rows.last, "5")
        self.page.click("#reminder-nudge-add")
        # This one is sent first, so leaving it for the other row's menu is due to move it up
        rows.last.evaluate("row => row.scrollIntoView({block: 'center', behavior: 'instant'})")
        rows.last.locator(".reminder-interval").press_sequentially("20")
        rows.first.locator("input.select-dropdown").click()
        self.page.wait_for_timeout(400)
        menu = self.page.locator(".reminder-nudge-row .dropdown-content:popover-open")
        expect(menu).to_have_count(1)
        expect(rows.last.locator(".reminder-interval")).to_have_value("20")
        # Once it is closed, they are sorted
        self.page.keyboard.press("Escape")
        expect(menu).to_have_count(0)
        expect(rows.first.locator(".reminder-interval")).to_have_value("20")

    def test_no_more_than_ten_nudges_can_be_added(self):
        """Add Nudge turns off once a reminder holds the most it can."""
        self.open(f"/cfg/{KEY}#notify")
        self.page.click("#notify-add-reminder")
        self.page.click("#reminder-nudges-toggle")
        rows = self.page.locator(".reminder-nudge-row")
        add = self.page.locator("#reminder-nudge-add")
        self.nudge(rows.last, "1")
        for count in range(2, 11):
            add.click()
            self.nudge(rows.last, str(count))
        expect(rows).to_have_count(10)
        expect(add).to_be_disabled()
        rows.nth(0).locator(".notify-template-remove").click()
        expect(add).to_be_enabled()

    def test_editing_keeps_what_the_form_does_not_show_of_a_nudge(self):
        """A saved nudge opens in its largest unit, and its own message and services survive a change."""
        config = "urls:\n  - json://localhost\n  - json://localhost:\n      tag: family\n"
        self.assertTrue(self.cache.put(KEY, config, "yaml"))
        saved = self.call_reminders(
            "post",
            payload={
                "name": "Trip",
                "body": "Pack",
                "tag": "family",
                "when": {"tz": "Etc/UTC", "cron": "0 0 9 1"},
                "nudges": [
                    {"offset": -172800, "title": "Soon", "type": "warning", "urls": ["json://localhost/a"]},
                    {"offset": 90, "tag": ""},
                ],
            },
        )
        self.open(f"/cfg/{KEY}#notify/{saved['id']}")
        rows = self.page.locator(".reminder-nudge-row")
        expect(rows).to_have_count(2)
        toggle = self.page.locator("#reminder-nudges-toggle")
        expect(toggle).to_have_attribute("aria-expanded", "true")
        # Closed, the cards still show them
        toggle.click()
        expect(rows.nth(0)).to_be_hidden()
        expect(self.page.locator("#reminder-nudge-cards label:has(:checked)")).to_have_text(
            [re.compile("2 days before"), re.compile("90 seconds after")]
        )
        self.page.click("#reminder-nudges-toggle")
        self.assertEqual(self.nudges_shown(), ["2 86400 before history", "90 1 after update"])

        rows.nth(0).locator(".reminder-interval").fill("3")
        first, last = self.save_reminder()["nudges"]
        self.assertEqual((first["offset"], first["title"], first["type"]), (-259200, "Soon", "warning"))
        self.assertEqual(first["url_ids"], saved["nudges"][0]["url_ids"])
        self.assertEqual((last["offset"], last["tag"]), (90, ""))

        # A copy brings them along, and removing every row removes them
        self.open(f"/cfg/{KEY}#notify/{saved['id']}")
        expect(rows).to_have_count(2)
        self.page.evaluate("reminderClone(reminderItems[0])")
        expect(rows).to_have_count(2)
        copy = self.save_reminder()
        self.assertNotEqual(copy["id"], saved["id"])
        self.assertEqual([nudge["offset"] for nudge in copy["nudges"]], [-259200, 90])
        self.assertEqual(copy["nudges"][0]["url_ids"], first["url_ids"])

        self.open(f"/cfg/{KEY}#notify/{saved['id']}")
        expect(rows).to_have_count(2)
        for _ in range(2):
            rows.nth(0).locator(".notify-template-remove").click()
        self.assertEqual(self.save_reminder()["nudges"], [])

    def stored_reminder(self, reminder_id):
        """Return a reminder as it is saved on disk."""
        events = self.cache.read_reminders(self.cache.reminder_path(KEY))
        return next(event for event in events if event["id"] == reminder_id)

    def nudges_with_urls_that_look_the_same(self):
        """Move a nudge, then copy its reminder, when two of its nudges' URLs share an ID."""
        first, second = (f"json://user:hunter2@localhost/a?+X-Token={token}" for token in ("one", "two"))
        saved = self.call_reminders(
            "post",
            payload={
                "name": "Trip",
                "body": "Pack",
                "tag": "family",
                "when": {"tz": "Etc/UTC", "cron": "0 0 9 1"},
                "nudges": [{"offset": -7200, "urls": [first]}, {"offset": 7200, "urls": [second]}],
            },
        )
        ids = [nudge["url_ids"] for nudge in saved["nudges"]]
        self.assertEqual(ids[0], ids[1])
        self.open(f"/cfg/{KEY}#notify/{saved['id']}")
        rows = self.page.locator(".reminder-nudge-row")
        expect(rows).to_have_count(2)
        rows.nth(0).locator(".reminder-interval").fill("3")
        self.save_reminder()
        # Read from disk, where the URLs are whole
        changed = self.stored_reminder(saved["id"])
        urls = [[first], [second]]
        self.assertEqual([nudge["offset"] for nudge in changed["nudges"]], [-10800, 7200])
        self.assertEqual([nudge["urls"] for nudge in changed["nudges"]], urls)

        self.open(f"/cfg/{KEY}#notify/{saved['id']}")
        expect(rows).to_have_count(2)
        self.page.evaluate("reminderClone(reminderItems[0])")
        copy = self.stored_reminder(self.save_reminder()["id"])
        self.assertNotEqual(copy["id"], saved["id"])
        self.assertEqual([nudge["urls"] for nudge in copy["nudges"]], urls)

    def test_a_changed_or_copied_nudge_goes_only_where_it_did(self):
        """Each nudge keeps its own URL when moved or copied."""
        self.nudges_with_urls_that_look_the_same()

    @override_settings(APPRISE_AUTH_REQUIRED=False, APPRISE_CONFIG_LOCK=True)
    def test_a_locked_configuration_keeps_nudges_apart_too(self):
        """The same without logins, where everyone is shown the URLs with their passwords hidden."""
        self.context.clear_cookies()
        self.nudges_with_urls_that_look_the_same()
        shown = self.page.evaluate("reminderItems.flatMap(item => item.nudges.flatMap(nudge => nudge.urls))")
        self.assertEqual(len(shown), 4)
        self.assertNotIn("hunter2", " ".join(shown))

    @override_settings(APPRISE_AUTH_REQUIRED=False, APPRISE_CONFIG_LOCK=True)
    def test_a_locked_copy_goes_only_where_its_reminder_did(self):
        """Copying one of two reminders whose URLs share an ID keeps its own, with or without the URL rows."""
        self.context.clear_cookies()
        when = {"tz": "Etc/UTC", "cron": "0 0 9 1"}
        first, second = (
            self.call_reminders(
                "post",
                payload={
                    "name": token,
                    "body": "Pack",
                    "when": when,
                    "urls": [f"json://user:hunter2@localhost/a?+X-Token={token}"],
                },
            )
            for token in ("one", "two")
        )
        self.assertEqual(first["url_ids"], second["url_ids"])
        for mode in ("enabled", "disabled"):
            with override_settings(APPRISE_STATELESS_MODE=mode):
                for reminder in (first, second):
                    with self.subTest(mode=mode, name=reminder["name"]):
                        stored = self.stored_reminder(reminder["id"])["urls"]
                        self.page.goto("about:blank")
                        self.open(f"/cfg/{KEY}#reminders")
                        self.page.evaluate(
                            "id => reminderClone(reminderItems.find(item => item.id === id))", reminder["id"]
                        )
                        copy = self.save_reminder()
                        self.assertNotEqual(copy["id"], reminder["id"])
                        self.assertNotIn("hunter2", copy["urls"][0])
                        self.assertEqual(self.stored_reminder(copy["id"])["urls"], stored)

    @override_settings(APPRISE_AUTH_REQUIRED=False, APPRISE_CONFIG_LOCK=True)
    def test_a_locked_reminder_keeps_its_passwords_when_edited(self):
        """The hidden form shown in the URL rows is never saved over the real URL."""
        self.context.clear_cookies()
        url = "json://user:hunter2@localhost/a?+X-Token=one"
        saved = self.call_reminders(
            "post",
            payload={"name": "Trip", "body": "Pack", "when": {"tz": "Etc/UTC", "cron": "0 0 9 1"}, "urls": [url]},
        )
        self.open(f"/cfg/{KEY}#notify/{saved['id']}")
        field = self.page.locator("#notify-url-rows .notify-url")
        expect(field).to_have_value(re.compile("localhost"))
        # Looked at and left alone, then saved with another one added
        field.focus()
        field.blur()
        expect(field).to_have_value(re.compile("localhost"))
        self.page.click("#notify-url-add")
        self.page.locator("#notify-url-rows .notify-url").last.fill("json://localhost/b")
        self.page.fill("#reminder-name", "Trip 2")
        self.save_reminder()
        changed = self.stored_reminder(saved["id"])
        self.assertEqual(changed["name"], "Trip 2")
        self.assertEqual(changed["urls"][0], url)
        self.assertEqual(len(changed["urls"]), 2)
        self.assertIn("localhost/b", changed["urls"][1])

    @override_settings(APPRISE_AUTH_REQUIRED=False, APPRISE_CONFIG_LOCK=True)
    def test_removing_a_locked_url_removes_only_that_one(self):
        """Of two URLs that look alike or share an ID, the one whose row is removed goes and the other stays."""
        self.context.clear_cookies()
        rows = self.page.locator("#notify-url-rows .notify-url-row")
        for looks, urls in (
            ("alike", ["json://user:hunter2@localhost/a", "json://user:hunter3@localhost/a"]),
            ("different", ["json://localhost/a?+X-Token=one", "json://localhost/a?+X-Token=two"]),
        ):
            for removed in (0, 1):
                with self.subTest(looks=looks, removed=removed):
                    saved = self.call_reminders(
                        "post",
                        payload={
                            "name": "Trip",
                            "body": "Pack",
                            "when": {"tz": "Etc/UTC", "cron": "0 0 9 1"},
                            "urls": urls,
                        },
                    )
                    stored = self.stored_reminder(saved["id"])["urls"]
                    self.assertEqual(len(stored), 2)
                    self.page.goto("about:blank")
                    self.open(f"/cfg/{KEY}#notify/{saved['id']}")
                    expect(rows).to_have_count(2)
                    rows.nth(removed).locator("button").click()
                    expect(rows).to_have_count(1)
                    expect(self.page.locator("#notify-add-reminder")).to_have_class(re.compile("is-unsaved"))
                    self.save_reminder()
                    self.assertEqual(self.stored_reminder(saved["id"])["urls"], [stored[1 - removed]])

    @override_settings(APPRISE_AUTH_REQUIRED=False, APPRISE_CONFIG_LOCK=True)
    def test_a_locked_form_left_open_never_changes_where_a_reminder_goes(self):
        """Saving after someone else removed one of its URLs is refused, not sent to another."""
        self.context.clear_cookies()
        saved = self.call_reminders(
            "post",
            payload={
                "name": "Trip",
                "body": "Pack",
                "when": {"tz": "Etc/UTC", "cron": "0 0 9 1"},
                "urls": ["json://localhost/a?+X-Token=one", "json://localhost/a?+X-Token=two"],
            },
        )
        stored = self.stored_reminder(saved["id"])["urls"]
        self.open(f"/cfg/{KEY}#notify/{saved['id']}")
        rows = self.page.locator("#notify-url-rows .notify-url-row")
        expect(rows).to_have_count(2)
        # Named in full, as both look the same once their secrets are hidden
        self.call_reminders("patch", f"{saved['id']}/", {"urls": stored[1:]})
        self.assertEqual(self.stored_reminder(saved["id"])["urls"], stored[1:])

        rows.nth(1).locator("button").click()
        with self.page.expect_response(lambda answer: answer.request.method == "PUT") as answer:
            self.page.click("#notify-add-reminder")
        self.assertEqual(answer.value.status, 400)
        expect(self.page.get_by_text("The urls field is invalid")).to_be_visible()
        self.assertEqual(self.stored_reminder(saved["id"])["urls"], stored[1:])
        # The refused save is what was expected
        self.errors.clear()

    @override_settings(APPRISE_AUTH_REQUIRED=False, APPRISE_CONFIG_LOCK=True)
    def test_a_locked_copy_waits_until_its_urls_can_be_told_apart(self):
        """Loaded while the store could not be written, it asks for a reload rather than use a shared ID."""
        self.assertTrue(self.cache.put(KEY, "urls:\n  - json://localhost\n", "yaml"))
        self.context.clear_cookies()
        when = {"tz": "Etc/UTC", "cron": "0 0 9 1"}
        url = "json://localhost/a?+X-Token="
        self.call_reminders("post", payload={"name": "Other", "body": "x", "when": when, "urls": [f"{url}other"]})
        for name, own in (
            ("Reminder", {"urls": [f"{url}one"]}),
            ("Nudge", {"nudges": [{"offset": -60, "urls": [f"{url}one"]}]}),
        ):
            with self.subTest(name=name):
                saved = self.call_reminders("post", payload={"name": name, "body": "x", "when": when, **own})
                path = self.cache.reminder_path(KEY)
                with self.cache.reminder_guard():
                    events = self.cache.read_reminders(path)
                    events[-1].pop("url_key")
                    self.cache.write_reminders(path, events)

                clone = "id => reminderClone(reminderItems.find(item => item.id === id))"
                self.page.goto("about:blank")
                with mock.patch.object(self.cache, "write_reminders", return_value=False):
                    self.open(f"/cfg/{KEY}#reminders")

                self.page.evaluate(clone, saved["id"])
                self.page.click("#notify-add-reminder")
                expect(self.page.get_by_text("Reload the page, then try again.")).to_be_visible()
                self.assertEqual(len(self.cache.read_reminders(path)), len(events))

                # Loaded again, the copy goes only where its reminder does
                self.page.goto("about:blank")
                self.open(f"/cfg/{KEY}#reminders")
                self.page.evaluate(clone, saved["id"])
                copy = self.stored_reminder(self.save_reminder()["id"])
                holder = copy["nudges"][0] if "nudges" in own else copy
                self.assertEqual(holder["urls"], [f"{url}one"])

    @override_settings(APPRISE_AUTH_REQUIRED=False, APPRISE_CONFIG_LOCK=True)
    def test_a_locked_reminder_keeps_its_untagged_services(self):
        """One sent to its own URLs and the untagged services still is when edited, copied or moved once."""
        self.assertTrue(self.cache.put(KEY, "urls:\n  - json://localhost\n", "yaml"))
        self.context.clear_cookies()
        payload = {"name": "Trip", "body": "Pack", "when": {"tz": "Etc/UTC", "cron": "0 0 9"}}
        both, alone = (
            self.call_reminders("post", payload={**payload, "urls": ["json://localhost/a"], **tag})
            for tag in ({"tag": None}, {})
        )
        find = "reminderItems.find(item => item.id === id)"
        for mode in ("enabled", "disabled"):
            for reminder, tag in ((both, ""), (alone, None)):
                for action in (
                    f"id => reminderEdit({find})",
                    f"id => reminderClone({find})",
                    f"id => reminderEditOccurrence({find}, {find}.next)",
                ):
                    with (
                        self.subTest(mode=mode, tag=tag, action=action),
                        override_settings(APPRISE_STATELESS_MODE=mode),
                    ):
                        self.page.goto("about:blank")
                        self.open(f"/cfg/{KEY}#reminders")
                        self.page.evaluate(action, reminder["id"])
                        self.page.fill("#reminder-name", "Trip 2")
                        stored = self.stored_reminder(self.save_reminder()["id"])
                        self.assertEqual(stored["name"], "Trip 2")
                        self.assertEqual(stored["tag"], tag)
                        self.assertEqual(len(stored["urls"]), 1)

    def test_a_nudge_switched_off_and_on_keeps_its_settings(self):
        """Picking its card twice brings back its own message and services."""
        self.assertTrue(self.cache.put(KEY, "urls:\n  - json://localhost\n", "yaml"))
        own = {"offset": -86400, "title": "Soon", "type": "warning", "urls": ["json://localhost/own"]}
        saved = self.call_reminders(
            "post",
            payload={
                "name": "Trip",
                "body": "Pack",
                "when": {"tz": "Etc/UTC", "at": "2099-06-01T09:00:00"},
                "nudges": [own],
            },
        )
        self.open(f"/cfg/{KEY}#notify/{saved['id']}")
        card = self.page.locator("#reminder-nudge-cards label", has_text=re.compile("1 day before"))
        lit = self.page.locator("#reminder-nudge-cards label:has(:checked)")
        save = self.page.locator("#notify-add-reminder")
        expect(lit).to_have_count(1)
        card.click()
        expect(lit).to_have_count(0)
        expect(save).to_have_class(re.compile("is-unsaved"))
        card.click()
        expect(lit).to_have_count(1)
        # Nothing is different any more
        expect(save).to_have_class(re.compile(r"^(?!.*is-unsaved)"))
        nudge = self.save_reminder()["nudges"][0]
        self.assertEqual({name: nudge.get(name) for name in own}, own)

    def test_picking_the_unit_already_shown_counts_as_a_choice(self):
        """The nudge gets its card at once, and keeps its unit when the schedule changes."""
        self.assertTrue(self.cache.put(KEY, "urls:\n  - json://localhost\n", "yaml"))
        saved = self.call_reminders(
            "post",
            payload={"name": "Trip", "body": "Pack", "when": {"tz": "Etc/UTC", "at": "2099-06-01T09:00:00"}},
        )
        self.open(f"/cfg/{KEY}#notify/{saved['id']}")
        self.page.click("#reminder-nudges-toggle")
        row = self.page.locator(".reminder-nudge-row")
        expect(row).to_have_count(1)
        expect(row.locator("select")).to_have_value("86400")
        lit = self.page.locator("#reminder-nudge-cards label:has(:checked)")
        self.nudge(row, "2", unit="Days")
        expect(lit).to_have_text([re.compile("2 days before")])
        self.assertIsNone(row.get_attribute("data-auto-unit"))

    def test_picking_a_day_or_hour_lists_its_reminders(self):
        """Picking a day in Month, or a reminder in Week, lists its times under the calendar.

        - Each row has its time, name and buttons.
        - A picked reminder is marked on the calendar.
        """
        self.context.add_cookies([{"name": "apprise_reminder_zone", "value": "Etc/UTC", "url": self.live_server_url}])
        response = self.client.post(
            f"/reminder/{KEY}/",
            _reminder("Standup"),
            content_type="application/json",
            headers={"authorization": "Basic " + base64.b64encode(b"master:pass").decode()},
        )
        self.assertEqual(response.status_code, 200, response.content)

        self.open(f"/cfg/{KEY}#reminders")
        selection = self.page.locator("#reminder-selection")
        title = self.page.locator("#reminder-selection-title")
        rows = self.page.locator("#reminder-selection-list .reminder-event-row")
        times = self.page.locator("#reminder-selection-list .reminder-event-time")
        buttons = self.page.locator("#reminder-selection-list .reminder-event-actions button")
        expect(selection).to_be_hidden()

        # Next month is always to come, so the 15th has its 9:00 time. The
        # click lands below that time, on the day itself.
        self.view_tab("Month").click()
        self.page.get_by_role("button", name=re.compile(r"^Next ")).click()
        day = self.page.locator("#reminder-calendar [data-date$='-15']")
        expect(day.locator(".reminder-calendar-event")).to_have_count(1)
        day.scroll_into_view_if_needed()
        day.click(position={"x": 5, "y": day.bounding_box()["height"] - 5})
        expect(selection).to_be_visible()
        expect(title).to_contain_text("15")
        expect(rows).to_have_count(1)
        expect(rows).to_contain_text("Standup")
        expect(times).to_have_text(["9:00am"])
        expect(buttons).to_have_count(6)

        # Another view starts with nothing picked; a reminder picks its hour.
        self.view_tab("Week").click()
        expect(selection).to_be_hidden()
        self.page.locator("#reminder-calendar .reminder-calendar-event").last.click()
        expect(selection).to_be_visible()
        expect(title).to_contain_text("9:00 \u2013 10:00am")
        expect(rows).to_have_count(1)
        expect(times).to_have_text(["9:00am"])
        expect(buttons).to_have_count(6)
        expect(self.page.locator("#reminder-calendar .reminder-calendar-event.is-picked")).to_have_count(1)

    def test_a_closed_reminder_menu_stops_listening_for_clicks(self):
        """Closed with Escape or by picking a choice, a reminder menu leaves no click listener behind."""
        response = self.client.post(
            f"/reminder/{KEY}/",
            _reminder("Standup"),
            content_type="application/json",
            headers={"authorization": "Basic " + base64.b64encode(b"master:pass").decode()},
        )
        self.assertEqual(response.status_code, 200, response.content)

        self.open(f"/cfg/{KEY}#reminders")
        self.list_next_month()
        # Keep track of the page's own click listeners from here on
        self.page.evaluate(
            """() => {
              window.listening = new Set();
              const add = document.addEventListener.bind(document);
              const remove = document.removeEventListener.bind(document);
              document.addEventListener = (type, fn, ...rest) => {
                if (type === 'mousedown') { window.listening.add(fn); }
                return add(type, fn, ...rest);
              };
              document.removeEventListener = (type, fn, ...rest) => {
                if (type === 'mousedown') { window.listening.delete(fn); }
                return remove(type, fn, ...rest);
              };
            }"""
        )
        row = self.page.locator(".reminder-calendar-list .reminder-event-row").first
        edit = row.get_by_role("button", name="Edit", exact=True)
        menu = self.page.locator(".reminder-menu")
        for _ in range(3):
            edit.click()
            # It opens right below its button, lined up with its right edge
            button, box = edit.bounding_box(), menu.bounding_box()
            self.assertAlmostEqual(box["y"] - button["y"] - button["height"], 4, delta=1)
            self.assertAlmostEqual(box["x"] + box["width"], button["x"] + button["width"], delta=1)
            # Longer than a tooltip takes to appear; it must not cover the menu
            self.page.wait_for_timeout(500)
            expect(self.page.locator(".material-tooltip:visible")).to_have_count(0)
            self.page.wait_for_function("() => window.listening.size === 1")
            self.page.keyboard.press("Escape")
            expect(menu).to_have_count(0)
            self.assertEqual(self.page.evaluate("() => window.listening.size"), 0)

        edit.click()
        self.page.wait_for_function("() => window.listening.size === 1")
        self.page.locator(".reminder-menu button", has_text="Edit the series").click()
        expect(menu).to_have_count(0)
        self.assertEqual(self.page.evaluate("() => window.listening.size"), 0)

    def test_quick_save_leaves_the_default_start_to_the_server(self):
        """Saved before the preview answers, an untouched default start is left for the server to pick."""
        # The preview never answers, as on a slow connection
        self.page.route(re.compile(r"/preview\\?"), lambda route: route.abort())
        self.open(f"/cfg/{KEY}#notify")
        self.page.fill("#id_body", "Hi")
        self.page.click("#notify-add-reminder")

        def adds(response):
            return response.request.method == "POST" and f"/reminder/{KEY}/" in response.url

        # Only what is sent matters here; the answer is waited for, then set aside.
        with self.page.expect_response(adds) as answered:
            self.page.click("#notify-add-reminder")
        sent = answered.value.request.post_data
        reminder = json.loads(re.search(r'name="reminder"\r\n\r\n(.*?)\r\n--', sent, re.S).group(1))
        self.assertNotIn("at", reminder["when"])
        self.errors.clear()

    def test_quick_save_keeps_the_suggested_start_until_it_passes(self):
        """The start the server suggested is saved as shown; once it has passed, the server picks again."""
        self.page.clock.install()
        self.open(f"/cfg/{KEY}#notify")
        self.page.fill("#id_body", "Hi")
        self.page.click("#notify-add-reminder")

        def saved():
            # Save, and return the reminder the page sent.
            with self.page.expect_response(
                lambda response: response.request.method == "POST" and f"/reminder/{KEY}/" in response.url
            ) as answered:
                self.page.click("#notify-add-reminder")
            sent = answered.value.request.post_data
            return json.loads(re.search(r'name="reminder"\r\n\r\n(.*?)\r\n--', sent, re.S).group(1))

        def suggested():
            # Wait for the preview to fill in the server's start, and return it as shown.
            self.page.locator(".reminder-upcoming-item").first.wait_for()
            return self.page.input_value("#reminder-date") + "T" + self.page.input_value("#reminder-time")

        # Still ahead: saved exactly as shown, so it cannot move to a later hour
        shown = suggested()
        self.assertTrue(saved()["when"]["at"].startswith(shown), shown)

        # Passed while the form sat open: left for the server to pick
        self.page.fill("#id_body", "Hi")
        suggested()
        self.page.clock.fast_forward("02:00:00")
        self.assertNotIn("at", saved()["when"])

        # Another timezone makes it a guess again, even before that timezone's
        # own preview answers
        self.page.fill("#id_body", "Hi")
        suggested()
        self.page.route(re.compile(r"/preview/"), lambda route: None)
        self.page.fill("#reminder-timezone", "Kiritimati")
        self.page.press("#reminder-timezone", "Enter")
        sent = saved()["when"]
        self.assertEqual(sent["tz"], "Pacific/Kiritimati")
        self.assertNotIn("at", sent)
        # Only what is sent matters here, so the answers are set aside
        self.errors.clear()

    def test_reminder_list_search(self):
        """The reminder list search finds a reminder by its title."""
        for name in ("Standup", "Payroll"):
            response = self.client.post(
                f"/reminder/{KEY}/",
                _reminder(name),
                content_type="application/json",
                headers={"authorization": "Basic " + base64.b64encode(b"master:pass").decode()},
            )
            self.assertEqual(response.status_code, 200, response.content)

        cards = "#reminder-list .reminder-card:visible"
        self.open("/reminders")
        self.page.locator(cards).first.wait_for()
        self.assertEqual(self.page.locator(cards).count(), 2)
        self.page.fill("#reminder-list-search", "pay")
        self.page.wait_for_function(
            "document.querySelectorAll('#reminder-list .reminder-card:not(.list-search-hidden)').length === 1"
        )
        self.assertIn("Payroll", self.page.locator(cards).inner_text())

    def test_reminders_can_be_listed_by_status(self):
        """One menu lists only the reminders in a state on both lists, and is remembered."""
        hour_ago = int(time.time()) - 3600
        ids = {}
        for name, at, nudges in (
            ("Coming up", hour_ago + 86400, []),
            ("Old visit", hour_ago, []),
            ("On hold", hour_ago + 86400, []),
        ):
            when = {"tz": "Etc/UTC", "at": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(at))}
            payload = {"name": name, "body": "x", "tag": "family", "when": when, "nudges": nudges}
            ids[name] = self.call_reminders("post", payload=payload)["id"]
        self.call_reminders("patch", f"{ids['On hold']}/", {"enabled": False})

        def pick(word):
            self.page.locator(".reminder-state-filter input.select-dropdown").click()
            # Clicked where it is, as a menu still opening moves from under the pointer
            self.page.locator(".reminder-state-filter .dropdown-content li", has_text=word).dispatch_event("click")

        def names(text):
            return sorted(self.page.locator(f"{text} .reminder-card:visible strong").all_inner_texts())

        self.open("/reminders")
        cards = self.page.locator("#reminder-list .reminder-card:visible")
        expect(cards).to_have_count(3)
        for word, wanted in (
            ("Finished", ["Old visit"]),
            ("Paused", ["On hold"]),
            ("Active", ["Coming up"]),
        ):
            pick(word)
            expect(cards).to_have_count(len(wanted))
            self.assertEqual(names("#reminder-list"), wanted)

        # The search looks only through what the menu lists
        note = self.page.locator("#reminder-list-search-no-match")
        self.page.fill("#reminder-list-search", "visit")
        expect(note).to_be_visible()
        self.page.fill("#reminder-list-search", "")
        expect(note).to_be_hidden()
        # An empty state says so too
        pick("Failed")
        expect(note).to_be_visible()
        pick("Active")

        # Every view of the Reminders tab follows the same choice
        self.open(f"/cfg/{KEY}#reminders")
        menu = self.page.locator(".reminder-state-filter")
        times = self.page.locator("#reminder-calendar .reminder-event-text")
        self.view_tab("List").click()
        # The times may fall in the next month
        self.page.evaluate("at => reminderCalendar.gotoDate(at * 1000)", hour_ago + 86400)
        expect(times).to_have_count(1)
        expect(times).to_contain_text("Coming up")
        pick("Paused")
        expect(times).to_have_count(1)
        expect(times).to_contain_text("On hold")
        pick("Failed")
        expect(times).to_have_count(0)
        expect(self.page.locator("#reminder-calendar")).to_contain_text("No reminders match your search.")
        self.view_tab("Month").click()
        month = self.page.locator("#reminder-calendar").get_by_text(re.compile("^(Coming up|On hold)$"))
        expect(month).to_have_count(0)
        pick("Active")
        expect(month).to_have_text(["Coming up"])
        self.view_tab("All").click()
        expect(menu.locator("input.select-dropdown")).to_have_value("Active")
        cards = self.page.locator("#reminder-calendar .reminder-card:visible")
        expect(cards).to_have_count(1)
        pick("All")
        expect(cards).to_have_count(3)

    def test_reminder_cards_are_listed_by_their_last_send(self):
        """A last result decides whether a reminder, or its sent time, is sent, skipped or failed."""
        self.open("/reminders")
        for last, wanted in (
            (None, "active"),
            ({"ok": True}, "active sent"),
            ({"ok": False}, "active failed"),
            ({"ok": False, "reason": "late"}, "active skipped"),
            ({"ok": False, "reason": "idle"}, "active"),
        ):
            self.assertEqual(self.page.evaluate("last => reminderStates({next: 1, last: last})", last), wanted)
        # Its own time has passed, but its follow-up is still to come
        self.assertEqual(self.page.evaluate("reminderStates({next: null, nudges: [{next: 1}]})"), "active")
        self.assertEqual(self.page.evaluate("reminderStates({next: null, nudges: [{next: null}]})"), "finished")
        # On the calendar, a time still to come is not its last send, and a sent one is not active
        listed = """([state, reminder, past]) => {
          reminderStateSelect.value = state;
          return reminderTimeListed(reminder, past);
        }"""
        series = {"next": 1, "last": {"ok": False}}
        done = {"next": None, "last": {"ok": True}}
        for state, reminder, past, wanted in (
            ("active", series, False, True),
            ("failed", series, False, False),
            ("active", series, True, False),
            ("failed", series, True, True),
            ("finished", done, True, True),
            ("sent", done, True, True),
            ("", series, True, True),
        ):
            with self.subTest(state=state, past=past):
                self.assertEqual(self.page.evaluate(listed, [state, reminder, past]), wanted)

    def test_reminders_tab_search_uses_the_all_view(self):
        """Searching the Reminders tab switches to All, and clearing it goes back to the earlier view."""
        for name in ("Standup", "Payroll"):
            response = self.client.post(
                f"/reminder/{KEY}/",
                _reminder(name),
                content_type="application/json",
                headers={"authorization": "Basic " + base64.b64encode(b"master:pass").decode()},
            )
            self.assertEqual(response.status_code, 200, response.content)

        self.open(f"/cfg/{KEY}#reminders")
        week = self.view_tab("Week")
        week.click()
        expect(week).to_have_attribute("aria-selected", "true")
        cards = self.page.locator("#reminder-calendar .reminder-card:visible")

        # Typing switches to All and filters its cards
        self.page.fill("#reminder-search", "pay")
        expect(self.view_tab("All")).to_have_attribute("aria-selected", "true")
        expect(cards).to_have_count(1)
        self.assertIn("Payroll", cards.inner_text())

        # Nothing matching says so, the same way as the Reminder List
        self.page.fill("#reminder-search", "nothing-like-this")
        expect(cards).to_have_count(0)
        expect(self.page.locator("#reminder-search-no-match")).to_be_visible()

        # Clearing goes back to the week
        self.page.click("#reminder-search-filter .list-search-clear")
        expect(week).to_have_attribute("aria-selected", "true")
        expect(self.page.locator("#reminder-search-no-match")).to_be_hidden()

        # Picking another view while searching ends the search
        self.page.fill("#reminder-search", "pay")
        self.view_tab("Month").click()
        expect(self.page.locator("#reminder-search")).to_have_value("")
        self.view_tab("All").click()
        expect(cards).to_have_count(2)

    def test_dice_in_the_instructions_matches_its_button(self):
        """The dice drawn in the instructions has the button's picture and name."""
        self.open(f"/auth/{KEY}")
        self.page.click(".auth-generate summary")
        dice = self.page.locator(".auth-generate-dice")
        self.assertEqual(dice.get_attribute("aria-label"), "Randomize the Selected Fields")
        self.assertEqual(dice.locator("svg").count(), 1)

    def open_another_tab(self):
        """Open another configuration in a second tab, so the browser remembers that one."""
        other = f"{KEY}_other"
        self.assertTrue(self.cache.put(other, "urls:\n  - json://localhost\n", "yaml"))
        self.addCleanup(self.cache.clear, other)
        self.assertTrue(self.cache.set_auth(other, "bob", "other-secret", access="user"))
        self.addCleanup(self.cache.clear_auth, other)
        tab = self.context.new_page()
        tab.goto(f"{self.live_server_url}/auth/{other}")
        self.assertIn(other, [cookie["value"] for cookie in self.context.cookies() if cookie["name"] == "key"])
        tab.close()
        return other

    def test_login_changes_stay_with_the_configuration_shown(self):
        """Saving or resetting a login never changes the one opened in another tab."""
        self.open(f"/auth/{KEY}")
        other = self.open_another_tab()
        self.page.fill("#id_password", "new-secret")
        self.page.click("#auth-form button[type=submit]")
        self.page.locator(".swal2-confirm").click()
        # Closed fully, so the next dialog's button is the one clicked
        expect(self.page.locator(".swal2-container")).to_have_count(0)
        self.assertTrue(self.cache.verify_auth(KEY, "alice", "new-secret"))
        self.assertTrue(self.cache.verify_auth(other, "bob", "other-secret"))

        # Opened again elsewhere, as saving makes the browser remember this one
        self.context.add_cookies([{"name": "key", "value": other, "url": self.live_server_url}])
        self.page.click("#auth-remove")
        # Only the login is reset; the configuration stays
        self.page.click("#swal-reset-configuration")
        with self.page.expect_response(lambda response: response.request.method == "DELETE") as answer:
            self.page.locator(".swal2-confirm").click()
        self.assertEqual(answer.value.status, 200)
        self.assertFalse(self.cache.verify_auth(KEY, "alice", "new-secret"))
        self.assertTrue(self.cache.verify_auth(other, "bob", "other-secret"))

    def test_links_stay_with_the_configuration_shown(self):
        """Links between the Configuration and login pages never open the one in another tab."""
        other = self.open_another_tab()
        shown = self.page.locator("#page-config-id")
        for path, link, arrives in (
            ("cfg", ".config-auth-link", "auth"),
            ("cfg", "#cfg-auth", "auth"),
            ("cfg", ".auth-account:visible", "auth"),
            ("auth", ".config-auth-link", "cfg"),
            ("auth", ".side-nav-item[data-config-page=config_current]", "cfg"),
        ):
            for modifiers in ([], ["Control"]):
                with self.subTest(path=path, link=link, modifiers=modifiers):
                    self.open(f"/{path}/{KEY}")
                    self.context.add_cookies([{"name": "key", "value": other, "url": self.live_server_url}])
                    address = f"{self.live_server_url}/{arrives}/@"
                    if modifiers:
                        # Opened beside this page, which stays as it is
                        with self.context.expect_page() as opened:
                            self.page.locator(link).first.click(modifiers=modifiers)
                        expect(opened.value.locator("#page-config-id")).to_have_value(KEY)
                        self.assertEqual(opened.value.url, address)
                        opened.value.close()
                        self.assertIn(f"/{path}/", self.page.url)
                    else:
                        self.page.locator(link).first.click()
                        # The Config ID is never part of the address
                        self.page.wait_for_url(address)
                        expect(shown).to_have_value(KEY)
                        self.settle()

    def test_qr_codes_stay_with_the_configuration_shown(self):
        """A QR code is never for the configuration opened in another tab."""
        # The Overview tab asks for its code as the page loads
        with self.page.expect_request(re.compile("/qr/")) as asked:
            self.open(f"/cfg/{KEY}")
        self.assertEqual(asked.value.headers.get("x-apprise-config-id"), KEY)

        other = self.open_another_tab()
        with self.page.expect_response(re.compile("/qr/")) as answer:
            self.page.click("#config-id-select-form .config-id-qr")
        self.assertIn(KEY, answer.value.json()["url"])
        self.assertNotIn(other, answer.value.json()["url"])

    def test_a_config_id_in_any_language_can_be_used(self):
        """
        A Config ID with letters no header can carry works like any other:
        - it can be typed into the selector, and has its QR codes
        - its login can be saved, then reset
        """
        # Japanese, then accented letters a header could carry as they are
        for key in ("\u65e5\u672c_browser", "caf\u00e9_browser"):
            with self.subTest(key=key):
                self.assertTrue(self.cache.put(key, "urls:\n  - json://localhost\n", "yaml"))
                self.addCleanup(self.cache.clear, key)
                self.assertTrue(self.cache.set_auth(key, "carol", "secret", access="user"))
                self.addCleanup(self.cache.clear_auth, key)

                self.open(f"/cfg/{KEY}")
                self.page.fill("#page-config-id", key)
                self.page.press("#page-config-id", "Enter")
                # The Overview tab asks for its code as the page loads
                with self.page.expect_response(re.compile("/qr/")) as answer:
                    self.page.locator(".swal2-confirm").click()
                self.assertIn(quote(key), answer.value.json()["url"])
                expect(self.page.locator("#page-config-id")).to_have_value(key)
                with self.page.expect_response(re.compile("/qr/")) as answer:
                    self.page.click("#config-id-select-form .config-id-qr")
                self.assertIn(quote(key), answer.value.json()["url"])

                self.open(f"/auth/{key}")
                self.page.fill("#id_password", "new-secret")
                self.page.click("#auth-form button[type=submit]")
                self.page.locator(".swal2-confirm").click()
                expect(self.page.locator(".swal2-container")).to_have_count(0)
                self.assertTrue(self.cache.verify_auth(key, "carol", "new-secret"))

                self.page.click("#auth-remove")
                # Only the login is reset; the configuration stays
                self.page.click("#swal-reset-configuration")
                with self.page.expect_response(lambda response: response.request.method == "DELETE") as answer:
                    self.page.locator(".swal2-confirm").click()
                self.assertEqual(answer.value.status, 200)
                self.assertFalse(self.cache.has_auth(key))

    def test_a_moved_configuration_opens_at_its_new_id(self):
        """After a move the page shows the new Config ID, never the one opened in another tab."""
        destination = f"{KEY}_moved"
        self.open(f"/auth/{KEY}")
        self.open_another_tab()
        self.addCleanup(self.cache.clear, destination)
        self.addCleanup(self.cache.clear_auth, destination)
        self.page.fill("#id_to", destination)
        self.page.click("#move-form button[type=submit]")
        with self.page.expect_response(re.compile("/move/")) as answer:
            self.page.locator(".swal2-confirm").click()
        self.assertEqual(answer.value.status, 200)
        with self.page.expect_navigation(url=re.compile("/auth/@$")):
            self.page.locator(".swal2-confirm", has_text="OK").click()
        expect(self.page.locator("#page-config-id")).to_have_value(destination)
        self.settle()

    def test_login_save_waits_for_a_change(self):
        """
        The login form's Save waits for something to change:
        - it is offered once another access mode is picked, and not after saving
        - the reopened access list highlights only the saved mode
        """
        save = self.page.locator("#auth-form button[type=submit]")
        field = self.page.locator(".auth-credential-field .select-wrapper input.select-dropdown")
        items = self.page.locator(".auth-credential-field .dropdown-content li")
        self.open(f"/auth/{KEY}")
        expect(save).to_be_disabled()

        field.click()
        # The list fades and grows into place; a click before it settles can
        # land on the field beneath it on a slow machine, so wait for the end
        locked = items.filter(has_text="Locked")
        menu = locked.locator("xpath=..")
        expect(menu).to_have_css("opacity", "1")
        expect(menu).to_have_css("transform", "matrix(1, 0, 0, 1, 0, 0)")
        locked.click()
        expect(save).to_be_enabled()
        save.click()
        self.page.locator(".swal2-confirm").click()
        expect(save).to_be_disabled()

        field.click()
        expect(self.page.locator(".auth-credential-field .dropdown-content li.active")).to_have_count(1)
        expect(items.filter(has_text="Locked")).to_have_class(re.compile("active"))

        # Typing a new password offers it again
        self.page.keyboard.press("Escape")
        self.page.fill("#id_password", "another-password")
        expect(save).to_be_enabled()

    def test_limits_and_move_wait_for_a_change(self):
        """
        Save Limits and Move wait for something to send, and Reset Limits
        puts the limits back to the server defaults:
        - a waiting button is grey, with no gradient
        - Reset Limits shows only while a limit of its own is set
        """
        save = self.page.locator("#reminder-limits-form button[type=submit]")
        reset = self.page.locator("#reminder-limits-reset")
        move = self.page.locator("#move-form button[type=submit]")
        count = self.page.locator("#reminder-limit-count")
        self.open(f"/auth/{KEY}")
        expect(save).to_be_disabled()
        expect(move).to_be_disabled()
        expect(reset).to_be_hidden()
        self.assertEqual(save.evaluate("e => getComputedStyle(e).backgroundImage"), "none")

        count.fill("5")
        expect(save).to_be_enabled()
        save.click()
        expect(reset).to_be_visible()
        expect(save).to_be_disabled()

        reset.click()
        confirm = self.page.locator(".swal2-confirm")
        # A dialog's red button keeps its own look, with no teal gradient
        self.assertEqual(confirm.evaluate("e => getComputedStyle(e).backgroundImage"), "none")
        confirm.hover()
        self.assertEqual(confirm.evaluate("e => getComputedStyle(e).backgroundImage"), "none")
        confirm.click()
        expect(reset).to_be_hidden()
        expect(count).to_have_value("")

        # Move waits for a destination other than the source
        self.page.fill("#id_to", KEY)
        expect(move).to_be_disabled()
        self.page.click("#move-randomize-destination")
        expect(move).to_be_enabled()

    def test_a_save_on_its_way_cannot_be_sent_again(self):
        """
        While a save is on its way, its buttons stay off however the form is edited:
        - the login records what was sent, so an edit made meanwhile is still offered
        - Save Limits and Reset Limits both wait until the limits are shown again
        """
        held = []
        # The limits saved here are not left for the tests after it
        self.addCleanup(self.cache.set_limits, KEY, {})
        save = self.page.locator("#auth-form button[type=submit]")
        limits = self.page.locator("#reminder-limits-form button[type=submit]")
        reset = self.page.locator("#reminder-limits-reset")
        self.open(f"/auth/{KEY}")
        # Hold every save until the test lets it through; pages still load
        self.page.route(
            re.compile(r"/(auth|reminder)/"),
            lambda route: held.append(route) if route.request.method == "POST" else route.continue_(),
        )

        # A new username needs a password with it
        self.page.fill("#id_username", "bob")
        self.page.fill("#id_password", "bob-password")
        save.click()
        self.asked(held)
        self.page.fill("#id_username", "carol")
        expect(save).to_be_disabled()
        # Saving the login also reloads the limits card; typing a limit before
        # that finishes would have it cleared again
        with self.page.expect_response(re.compile(r"/reminder/[^/]+/limits$")):
            held.pop(0).continue_()
        self.page.locator(".swal2-confirm").click()
        # bob was saved and his password cleared; carol still waits to be saved
        expect(self.page.locator("#id_password")).to_have_value("")
        expect(save).to_be_enabled()

        count = self.page.locator("#reminder-limit-count")
        count.fill("5")
        limits.click()
        self.asked(held)
        count.fill("6")
        expect(limits).to_be_disabled()
        held.pop(0).continue_()
        # Once saved, the card shows the limits the server holds
        expect(reset).to_be_visible()
        expect(count).to_have_value("5")
        expect(limits).to_be_disabled()

        count.fill("6")
        limits.click()
        self.asked(held)
        expect(reset).to_be_disabled()
        held.pop(0).continue_()
        expect(reset).to_be_enabled()

    def test_saving_a_login_shows_the_reminder_limits(self):
        """The reminder limits card waits until the Config ID has a login, then shows without a reload."""
        key = "browser_new_login"
        self.assertTrue(self.cache.put(key, "json://localhost", "text"))
        try:
            self.open(f"/auth/{key}")
            card = self.page.locator("#auth-reminder-limits")
            self.assertFalse(card.is_visible())
            self.page.fill("#id_username", "bob")
            self.page.fill("#id_password", "secret-password")
            self.page.click(".auth-form-actions button[type=submit]")
            card.wait_for()
            # Close the dialog that confirms the save
            self.page.locator(".swal2-confirm").click()

        finally:
            self.cache.clear(key)
            self.cache.clear_auth(key)


# The administrator's login, for the settings that turn on logins.
SIGN_IN = {
    "APPRISE_AUTH_REQUIRED": True,
    "APPRISE_BASIC_AUTH_TOKEN": base64.b64encode(b"master:pass").decode(),
    "APPRISE_USER": "master",
}

# Every page in the web interface, as a visitor would open it.
PAGES = (
    "/",
    "/login",
    "/details",
    "/details?all=yes",
    "/cfg",
    "/cfg/@",
    f"/cfg/{KEY}",
    "/reminders",
    f"/auth/{KEY}",
    "/auth/@",
    "/no-such-page",
)

# Each scenario turns parts of the site on or off, then signs someone in.
# - settings: the settings to use
# - mode: how configurations are stored (hash, simple or disabled)
# - access: the access the Config ID's own login has (none when not set)
# - who: admin, user (the Config ID's own login), or none
# - look: optional, "phone" for a dark, right-to-left page at phone width
SCENARIOS = {
    "open": {},
    "open_simple_store": {"mode": "simple"},
    "open_without_saved_configurations": {"mode": "disabled"},
    "open_without_stateless": {"settings": {"APPRISE_STATELESS_MODE": "disabled"}},
    "open_without_any_storage": {"mode": "disabled", "settings": {"APPRISE_STATELESS_MODE": "disabled"}},
    "open_with_config_lock": {"settings": {"APPRISE_CONFIG_LOCK": True}},
    "open_without_reminders": {"settings": {"APPRISE_REMINDER_ENABLED": False}},
    "open_without_admin_list": {"settings": {"APPRISE_ADMIN": False}},
    "open_without_templates": {"settings": {"APPRISE_ALLOW_TEMPLATES": False}},
    "open_api_only": {"settings": {"APPRISE_API_ONLY": True}},
    "open_on_a_phone": {"look": "phone"},
    "login_signed_out": {"settings": SIGN_IN, "access": "user"},
    "login_admin": {"settings": SIGN_IN, "access": "user", "who": "admin"},
    "login_admin_without_a_config_login": {"settings": SIGN_IN, "who": "admin"},
    "login_admin_with_config_lock": {"settings": {**SIGN_IN, "APPRISE_CONFIG_LOCK": True}, "who": "admin"},
    "login_admin_without_reminders": {"settings": {**SIGN_IN, "APPRISE_REMINDER_ENABLED": False}, "who": "admin"},
    "login_admin_without_stateless": {"settings": {**SIGN_IN, "APPRISE_STATELESS_MODE": "disabled"}, "who": "admin"},
    "login_admin_without_saved_configurations": {"settings": SIGN_IN, "mode": "disabled", "who": "admin"},
    "login_admin_without_admin_list": {"settings": {**SIGN_IN, "APPRISE_ADMIN": False}, "who": "admin"},
    "login_admin_disabled_config": {"settings": SIGN_IN, "access": "disabled", "who": "admin"},
    "login_admin_on_a_phone": {"settings": SIGN_IN, "access": "user", "who": "admin", "look": "phone"},
    "login_user": {"settings": SIGN_IN, "access": "user", "who": "user"},
    "login_user_with_config_lock": {
        "settings": {**SIGN_IN, "APPRISE_CONFIG_LOCK": True},
        "access": "user",
        "who": "user",
    },
    "login_user_without_reminders": {
        "settings": {**SIGN_IN, "APPRISE_REMINDER_ENABLED": False},
        "access": "user",
        "who": "user",
    },
    "login_user_without_stateless": {
        "settings": {**SIGN_IN, "APPRISE_STATELESS_MODE": "disabled"},
        "access": "user",
        "who": "user",
    },
    "login_locked_user": {"settings": SIGN_IN, "access": "locked", "who": "user"},
    "login_public_visitor": {"settings": SIGN_IN, "access": "public"},
}


class SettingsBrowserTests(BrowserTestCase):
    """Every page runs without a script error, whichever parts of the site are turned off."""

    def check_pages(self, scenario):
        """Open every page, and each configuration tab, under one scenario."""
        mode = scenario.get("mode", "hash")
        with (
            mock.patch.object(self.cache, "mode", mode),
            override_settings(APPRISE_STATEFUL_MODE=mode),
        ):
            try:
                self.prepare(scenario)
                with override_settings(**scenario.get("settings", {})):
                    self.sign_in(scenario.get("who"))
                    with _stored_keys([KEY]):
                        for path in PAGES:
                            self.open(path)
                            self.assertEqual(self.errors, [], path)
                            if path == f"/cfg/{KEY}":
                                self.open_each_tab()
                            if scenario.get("look") == "phone":
                                self.open_the_menu()

            finally:
                self.clean_up()

    def prepare(self, scenario):
        """Store the configuration, its login, a reminder, and the page's look."""
        if scenario.get("mode") == "disabled":
            return

        self.assertTrue(self.cache.put(KEY, "urls:\n  - json://localhost:\n      tag: family, team\n", "yaml"))
        response = self.client.post(
            f"/reminder/{KEY}/",
            _reminder("Standup"),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        if scenario.get("access"):
            self.assertTrue(self.cache.set_auth(KEY, "alice", "secret", access=scenario["access"]))

        if scenario.get("look") == "phone":
            # Arabic is written right to left
            self.page.set_viewport_size({"width": 390, "height": 844})
            self.context.add_cookies(
                [
                    {"name": "theme", "value": "dark", "url": self.live_server_url},
                    {"name": settings.LANGUAGE_COOKIE_NAME, "value": "ar", "url": self.live_server_url},
                ]
            )

    def sign_in(self, who):
        """Log in through the login page as the administrator or the Config ID's own user."""
        if not who:
            return

        self.open("/login")
        self.page.fill("input[name=username]", "master" if who == "admin" else "alice")
        self.page.fill("input[name=password]", "pass" if who == "admin" else "secret")
        if who == "user":
            self.page.fill("input[name=key]", KEY)
        with self.page.expect_navigation():
            self.page.press("input[name=password]", "Enter")
        self.assertNotIn("/login", self.page.url)

    def open_each_tab(self):
        """Click each tab the configuration page shows."""
        tabs = self.page.locator(".tabs.config-overview li.tab a[href^='#']:visible")
        for href in [tab.get_attribute("href") for tab in tabs.all()]:
            self.page.click(f".tabs.config-overview a[href='{href}']")
            self.settle()
            self.assertEqual(self.errors, [], href)

    def open_the_menu(self):
        """Open and close the side menu with its button, shown at phone width."""
        opener = self.page.locator("#mobile-menu-open")
        if opener.is_visible():
            opener.click()
            self.page.keyboard.press("Escape")

    def clean_up(self):
        """Remove the configuration and everything stored beside it."""
        if self.cache.mode == "disabled":
            return

        self.cache.clear(KEY)
        self.cache.clear_auth(KEY)
        with self.cache.reminder_guard():
            self.cache.write_reminders(self.cache.reminder_path(KEY), [])


def _scenario_test(name):
    """Build the test for one scenario."""

    def test(self):
        self.check_pages(SCENARIOS[name])

    test.__doc__ = f"Every page runs without a script error: {name.replace('_', ' ')}."
    return test


for _name in SCENARIOS:
    setattr(SettingsBrowserTests, f"test_pages_run_without_script_errors_{_name}", _scenario_test(_name))
