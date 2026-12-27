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
import json
import os
import re
import sys
import unittest
from unittest import mock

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
        self.page.goto(f"{self.live_server_url}{path}")
        self.page.wait_for_load_state("networkidle")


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
        """With no name to show, the phone menu puts logout on the theme's row and the library version last."""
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
        theme, logout, version = (
            page.evaluate(middle, selector) for selector in ("#theme-toggle", ".auth-logout-link", ".apprise-lib-ver")
        )
        self.assertAlmostEqual(logout, theme, delta=2)
        self.assertGreater(version, logout)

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
            self.page.locator(".reminder-calendar-list .reminder-event-text").first.dblclick()
            self.page.locator(".reminder-menu button", has_text=choice).click()
            expect(upcoming).to_be_visible()
            expect(self.page.get_by_text("This reminder would never be sent")).to_have_count(0)
            self.open(f"/cfg/{KEY}#reminders")
            self.list_next_month()

        # An end is saved in the reminder's own timezone, which the browser
        # cannot work in, so an empty one is not filled in with a guess
        self.page.locator(".reminder-calendar-list .reminder-event-text").first.dblclick()
        self.page.locator(".reminder-menu button", has_text="Edit the series").click()
        # Its times say which timezone they are shown in instead
        expect(self.page.locator(".reminder-upcoming-item.is-zone .reminder-zone-tag")).to_be_visible()
        self.page.click("#reminder-until-at")
        self.page.click(".reminder-picker-confirm")
        expect(self.page.locator("#reminder-until-date")).to_have_value("")

    def test_double_clicking_a_listed_reminder_edits_it(self):
        """A double click on a row of the calendar's list does what its Edit button does."""
        response = self.client.post(
            f"/reminder/{KEY}/",
            _reminder("Standup"),
            content_type="application/json",
            headers={"authorization": "Basic " + base64.b64encode(b"master:pass").decode()},
        )
        self.assertEqual(response.status_code, 200, response.content)

        self.open(f"/cfg/{KEY}#reminders")
        self.list_next_month()
        row = self.page.locator(".reminder-calendar-list .reminder-event-text").first
        row.dblclick()
        # It repeats, so it asks whether to change this time or the whole series
        self.page.locator(".reminder-menu button", has_text="Edit the series").click()
        expect(self.page.locator("#id_body")).to_have_value("Time")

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
        row = self.page.locator(".reminder-calendar-list .reminder-event-text").first
        menu = self.page.locator(".reminder-menu")
        for _ in range(3):
            row.dblclick()
            self.page.wait_for_function("() => window.listening.size === 1")
            self.page.keyboard.press("Escape")
            expect(menu).to_have_count(0)
            self.assertEqual(self.page.evaluate("() => window.listening.size"), 0)

        row.dblclick()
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
            self.page.wait_for_load_state("networkidle")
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
