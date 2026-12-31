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

import base64
import importlib.util
import io
import json
import logging
import os
import tempfile
import time
from unittest import mock

import apprise
from apprise.exception import AppriseImproperlyConfigured
from apprise.utils.pathfilter import ApprisePathFilter
from core.settings.env import env_bool, env_choice, env_int, env_optional_bool
from core.utils import parse_bool, parse_log_level
from django.conf import global_settings
from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase

from ..utils import new_asset

# Path to the settings module under test, resolved relative to this file:
#   apprise_api/api/tests/ -> ../../ -> apprise_api/ -> core/settings/__init__.py
_SETTINGS_PATH = os.path.normpath(
    os.path.join(os.path.dirname(__file__), "..", "..", "core", "settings", "__init__.py")
)


_TEMP_CONFIG_DIR = tempfile.TemporaryDirectory()


def _load_settings(extra_env=None):
    """Execute core/settings/__init__.py as a fresh module in a controlled environment.

    Returns the module so callers can inspect settings values (e.g. TIME_ZONE)
    as they would be set for a given environment, independently of Django's
    already-cached settings object.
    """
    env = dict(extra_env or {})
    # Keep a saved browser-login key out of the source tree
    if "APPRISE_CONFIG_DIR" not in env:
        env["APPRISE_CONFIG_DIR"] = _TEMP_CONFIG_DIR.name
    spec = importlib.util.spec_from_file_location("_settings_under_test", _SETTINGS_PATH)
    assert spec is not None and spec.loader is not None, "Could not load spec from {}".format(_SETTINGS_PATH)
    mod = importlib.util.module_from_spec(spec)
    with mock.patch.dict(os.environ, env, clear=True):
        spec.loader.exec_module(mod)
    return mod


class DefaultConfigIdTests(SimpleTestCase):
    """Test the Config ID the web pages open by default."""

    def test_an_invalid_default_falls_back(self):
        """Every page links to it, so one that cannot be used is replaced and logged."""
        for value in ("my key", "my.key", "\u3164", "\u00e9" * 100):
            with self.subTest(value=value), self.assertLogs(level="WARNING") as logs:
                self.assertEqual(
                    _load_settings({"APPRISE_DEFAULT_CONFIG_ID": value}).APPRISE_DEFAULT_CONFIG_ID, "apprise"
                )
                self.assertIn("APPRISE_DEFAULT_CONFIG_ID", logs.output[0])

    def test_a_valid_or_blank_default(self):
        """A blank value is the same as none, and any valid Config ID is kept."""
        for value, expected in (("", "apprise"), ("  ", "apprise"), (" home ", "home"), ("caf\u00e9", "caf\u00e9")):
            with self.subTest(value=value):
                loaded = _load_settings({"APPRISE_DEFAULT_CONFIG_ID": value})
                self.assertEqual(loaded.APPRISE_DEFAULT_CONFIG_ID, expected)
        self.assertEqual(_load_settings().APPRISE_DEFAULT_CONFIG_ID, "apprise")


class BooleanParsingTests(SimpleTestCase):
    """Test the shared loose boolean convention."""

    def test_true_prefixes(self):
        """Common affirmative prefixes are accepted."""
        # Every value begins with one of the supported truthy characters.
        # "on" is what a ticked HTML checkbox sends
        for value in ("active", "yes", "1", "true", "enable", "+", "  Enabled", "on", "On"):
            self.assertTrue(parse_bool(value))

    def test_false_and_empty_values(self):
        """Negative and empty values use the expected fallback."""
        # Unrecognized prefixes keep the normal false default.
        # Only "on" itself counts, not other words that start with it
        for value in ("no", "false", "0", "disabled", "off", "only", "", "   ", None):
            self.assertFalse(parse_bool(value))

        # Empty input can also preserve a caller-supplied true default.
        self.assertTrue(parse_bool("", default=True))


class EnvironmentSettingHelperTests(SimpleTestCase):
    """Test the small environment readers used by Django settings."""

    def test_boolean_helpers_preserve_loose_parsing(self):
        """Required and optional booleans keep the existing conventions."""
        with mock.patch.dict(
            os.environ,
            {
                "ENABLED_SETTING": " yes please ",
                "DISABLED_SETTING": "disabled",
                "OPTIONAL_SETTING": "1",
            },
            clear=True,
        ):
            self.assertTrue(env_bool("ENABLED_SETTING"))
            self.assertFalse(env_bool("DISABLED_SETTING", default=True))
            self.assertTrue(env_bool("MISSING_SETTING", default=True))
            self.assertTrue(env_optional_bool("OPTIONAL_SETTING"))
            self.assertIsNone(env_optional_bool("MISSING_SETTING"))

    def test_integer_conversion_and_bounds(self):
        """Whole numbers support defaults, legacy absolute values, and bounds."""
        with mock.patch.dict(
            os.environ,
            {
                "COUNT": " 4 ",
                "SIGNED": "-3",
                "TOO_SMALL": "0",
                "TOO_LARGE": "11",
                "INVALID": "many",
            },
            clear=True,
        ):
            self.assertEqual(env_int("COUNT", 1, minimum=1, maximum=10), 4)
            self.assertEqual(env_int("SIGNED", 1, absolute=True), 3)
            self.assertEqual(env_int("MISSING", 7), 7)
            with self.assertRaisesRegex(ImproperlyConfigured, "TOO_SMALL must be at least 1"):
                env_int("TOO_SMALL", 1, minimum=1)
            with self.assertRaisesRegex(ImproperlyConfigured, "TOO_LARGE must not exceed 10"):
                env_int("TOO_LARGE", 1, maximum=10)
            with self.assertRaisesRegex(ImproperlyConfigured, "INVALID must be a whole number"):
                env_int("INVALID", 1)

    def test_choice_matching_and_errors(self):
        """Choices normalize exact values and documented first-letter forms."""
        with mock.patch.dict(
            os.environ,
            {
                "EXACT": " SIMPLE ",
                "SHORT": "s",
                "TYPO": "simpple",
                "INVALID": "unknown",
                "AMBIGUOUS": "a-value",
            },
            clear=True,
        ):
            choices = ("hash", "simple", "disabled")
            self.assertEqual(env_choice("EXACT", "hash", choices), "simple")
            self.assertEqual(env_choice("SHORT", "hash", choices, first_character=True), "simple")
            self.assertEqual(env_choice("TYPO", "hash", choices, first_character=True), "simple")
            self.assertEqual(env_choice("MISSING", "hash", choices), "hash")

            with self.assertRaisesRegex(ImproperlyConfigured, "INVALID must be one of"):
                env_choice("INVALID", "hash", choices)
            with self.assertRaisesRegex(ImproperlyConfigured, "INVALID must be one of"):
                env_choice("INVALID", "hash", choices, first_character=True)
            with self.assertRaisesRegex(ImproperlyConfigured, "AMBIGUOUS must be one of"):
                env_choice("AMBIGUOUS", "auto", ("auto", "active"), first_character=True)


class LogLevelParsingTests(SimpleTestCase):
    """Test shared notification log-level parsing."""

    def test_valid_levels(self):
        """Supported names map to their logging values."""
        self.assertEqual(parse_log_level(" info "), logging.INFO)
        self.assertEqual(parse_log_level("TRACE"), logging.DEBUG - 1)

    def test_invalid_levels_use_safe_fallbacks(self):
        """Invalid request and configured values fall back safely."""
        self.assertEqual(parse_log_level("invalid", "ERROR"), logging.ERROR)
        self.assertEqual(parse_log_level("invalid", "invalid"), logging.WARNING)


class DevelopmentServerLogTests(SimpleTestCase):
    """Check how the development server logs its requests."""

    def logged(self, message, *args, **extra):
        """Log a line as the development server does, and return it as shown."""
        logger = logging.getLogger("django.server")
        with mock.patch.object(logger.handlers[0], "stream", io.StringIO()) as shown:
            logger.info(message, *args, extra=extra)
        return shown.getvalue().rpartition("django.server: ")[2].rstrip("\n")

    def test_a_request_starts_with_the_address_it_came_from(self):
        """A percent sign in an IPv6 address is kept as it is."""
        for address in (("192.168.0.42", 40498), ("fe80::1%eth0", 40498, 0, 2)):
            with self.subTest(address=address):
                connection = mock.Mock()
                connection.getpeername.return_value = address
                self.assertEqual(
                    self.logged('"%s" %s %s', "GET /status HTTP/1.1", "200", "309", request=connection),
                    f'{address[0]} - - "GET /status HTTP/1.1" 200 309',
                )

    def test_a_notification_is_logged_without_its_query_string(self):
        """It may hold the message or a private address; the same requests are shortened as nginx does."""
        connection = mock.Mock()
        connection.getpeername.return_value = ("10.0.0.1", 1)
        closed = mock.Mock()
        closed.getpeername.side_effect = OSError()
        for request, shown in (
            ("POST /notify/key?attach=https://x/?sig=secret HTTP/1.1", "POST /notify/key HTTP/1.1"),
            ("POST /apprise/notify?body=secret HTTP/1.1", "POST /apprise/notify HTTP/1.1"),
            # An encoded character could spell notify, so it is treated as one
            ("POST /%6eotify/key?body=secret HTTP/1.1", "POST /%6eotify/key HTTP/1.1"),
            ("GET /cfg/key?next=/notify HTTP/1.1", "GET /cfg/key?next=/notify HTTP/1.1"),
            ("POST /notify/key?body=secret", "POST /notify/key"),
            ("POST /notify/key?body= HTTP/secret", "POST /notify/key"),
            ("POST /notify/key HTTP/1.1", "POST /notify/key HTTP/1.1"),
        ):
            with self.subTest(request=request):
                self.assertEqual(self.logged('"%s"', request, request=connection), f'10.0.0.1 - - "{shown}"')
                self.assertEqual(self.logged('"%s"', request, request=closed), f'"{shown}"')

    def test_a_long_address_is_logged_quickly(self):
        """The longest one the server takes, full of encoded characters, is no slower than any other."""
        path = "/" + "%41" * 21800
        began = time.monotonic()
        for query in ("", "?body=secret", "?" + " HTTP/1" * 5000):
            with self.subTest(query=query[:20]):
                shown = self.logged(
                    "%s", f"GET {path}{query} HTTP/1.1", request=mock.Mock(**{"getpeername.side_effect": OSError})
                )
                self.assertEqual(shown, f"GET {path} HTTP/1.1")
        self.assertLess(time.monotonic() - began, 2)

    def test_a_line_without_an_address_is_left_as_it_is(self):
        """The connection may be closed already, or there may be none."""
        closed = mock.Mock()
        closed.getpeername.side_effect = OSError()
        self.assertEqual(self.logged("%s", "x", request=closed), "x")
        self.assertEqual(self.logged("- Broken pipe from %s", "x"), "- Broken pipe from x")


class LogLevelSettingsTests(SimpleTestCase):
    """Ensure the configured console level is always safe for Django."""

    def test_valid_levels_are_normalized(self):
        """Whitespace and custom TRACE values become known level names."""
        for value, expected in ((" error ", "ERROR"), ("TRACE", "TRACE")):
            with self.subTest(value=value):
                configured = _load_settings({"LOG_LEVEL": value})
                self.assertEqual(configured.APPRISE_LOG_LEVEL, expected)
                self.assertEqual(
                    configured.LOGGING["handlers"]["console"]["level"],
                    expected,
                )

    def test_invalid_level_uses_runtime_default(self):
        """A bad environment value cannot prevent application startup."""
        configured = _load_settings({"LOG_LEVEL": "not-a-level"})

        # Tests load normal production settings, where DEBUG is disabled.
        self.assertEqual(configured.APPRISE_LOG_LEVEL, "INFO")
        self.assertEqual(
            configured.LOGGING["handlers"]["console"]["level"],
            "INFO",
        )


class UploadSizeSettingsTests(SimpleTestCase):
    """Validate the request body size limit."""

    def test_django_uses_the_upload_limit(self):
        """APPRISE_UPLOAD_MAX_MEMORY_SIZE sets the limit Django enforces."""
        defaults = _load_settings()
        self.assertEqual(defaults.APPRISE_UPLOAD_MAX_MEMORY_SIZE, 3 * 1048576)
        self.assertEqual(defaults.DATA_UPLOAD_MAX_MEMORY_SIZE, 3 * 1048576)

        configured = _load_settings({"APPRISE_UPLOAD_MAX_MEMORY_SIZE": "1"})
        self.assertEqual(configured.DATA_UPLOAD_MAX_MEMORY_SIZE, 1048576)

        # The configuration limit can never exceed the upload limit
        self.assertEqual(configured.APPRISE_CONFIG_MAX_LENGTH, 512 * 1024)
        configured = _load_settings(
            {
                "APPRISE_UPLOAD_MAX_MEMORY_SIZE": "1",
                "APPRISE_CONFIG_MAX_LENGTH": "2048",
            }
        )
        self.assertEqual(configured.APPRISE_CONFIG_MAX_LENGTH, 1048576)


class StreamSizeSettingsTests(SimpleTestCase):
    """Validate live-stream resource settings."""

    def test_defaults_and_overrides(self):
        """Stream sizes use MB environment values and documented defaults."""
        # Load once without overrides to verify the shipped allowances.
        defaults = _load_settings()
        self.assertEqual(defaults.APPRISE_STREAM_MEMORY_SIZE, 2 * 1048576)
        self.assertEqual(defaults.APPRISE_STREAM_DISK_SIZE, 256 * 1048576)
        self.assertEqual(defaults.APPRISE_STREAM_WORKER_COUNT, 4)
        self.assertEqual(defaults.APPRISE_STREAM_QUEUE_SIZE, 8)
        self.assertEqual(defaults.APPRISE_STREAM_RETRY_AFTER_SECONDS, 15)
        self.assertEqual(defaults.APPRISE_STREAM_HEARTBEAT_SECONDS, 15)

        # Environment values are whole megabytes and become bytes at startup.
        configured = _load_settings(
            {
                "APPRISE_STREAM_MEMORY_SIZE": "4",
                "APPRISE_STREAM_DISK_SIZE": "8",
                "APPRISE_STREAM_WORKER_COUNT": "6",
                "APPRISE_STREAM_QUEUE_SIZE": "12",
            }
        )
        self.assertEqual(configured.APPRISE_STREAM_MEMORY_SIZE, 4 * 1048576)
        self.assertEqual(configured.APPRISE_STREAM_DISK_SIZE, 8 * 1048576)
        self.assertEqual(configured.APPRISE_STREAM_WORKER_COUNT, 6)
        self.assertEqual(configured.APPRISE_STREAM_QUEUE_SIZE, 12)

    def test_zero_is_allowed(self):
        """Zero remains available for each documented fallback mode."""
        # Buffering and admission waiting can be disabled independently.
        configured = _load_settings(
            {
                "APPRISE_STREAM_MEMORY_SIZE": "0",
                "APPRISE_STREAM_DISK_SIZE": "0",
                "APPRISE_STREAM_QUEUE_SIZE": "0",
            }
        )
        self.assertEqual(configured.APPRISE_STREAM_MEMORY_SIZE, 0)
        self.assertEqual(configured.APPRISE_STREAM_DISK_SIZE, 0)
        self.assertEqual(configured.APPRISE_STREAM_QUEUE_SIZE, 0)

    def test_invalid_values_fail_at_startup(self):
        """Negative, fractional, and non-numeric sizes are rejected."""
        # Apply every invalid shape to both supported size settings.
        for name in ("APPRISE_STREAM_MEMORY_SIZE", "APPRISE_STREAM_DISK_SIZE"):
            for value in ("-1", "1.5", "many"):
                with self.subTest(name=name, value=value), self.assertRaisesRegex(ImproperlyConfigured, name):
                    _load_settings({name: value})

        for value in ("0", "-1", "1.5", "many"):
            with (
                self.subTest(value=value),
                self.assertRaisesRegex(
                    ImproperlyConfigured,
                    "APPRISE_STREAM_WORKER_COUNT",
                ),
            ):
                _load_settings({"APPRISE_STREAM_WORKER_COUNT": value})

        for value in ("-1", "1.5", "many"):
            with (
                self.subTest(value=value),
                self.assertRaisesRegex(
                    ImproperlyConfigured,
                    "APPRISE_STREAM_QUEUE_SIZE",
                ),
            ):
                _load_settings({"APPRISE_STREAM_QUEUE_SIZE": value})


class AdminListingSettingTests(SimpleTestCase):
    """Check the configuration listing switch."""

    def test_configuration_list_is_enabled_unless_turned_off(self):
        """The list is on out of the box and honours a negative value.

        - no environment variable: on
        - `APPRISE_ADMIN=no`: off
        """
        self.assertTrue(_load_settings().APPRISE_ADMIN)
        self.assertFalse(_load_settings({"APPRISE_ADMIN": "no"}).APPRISE_ADMIN)


class ChoiceSettingsTests(SimpleTestCase):
    """Validate canonical and first-character mode settings."""

    def test_mode_defaults_and_first_character_forms(self):
        """Short forms and harmless spelling mistakes become canonical modes."""
        defaults = _load_settings()
        self.assertEqual(defaults.APPRISE_DEFAULT_THEME, "auto")
        self.assertEqual(defaults.APPRISE_STORAGE_MODE, "auto")
        self.assertEqual(defaults.APPRISE_STATEFUL_MODE, "hash")

        configured = _load_settings(
            {
                "APPRISE_DEFAULT_THEME": "dakr",
                "APPRISE_STORAGE_MODE": "f",
                "APPRISE_STATEFUL_MODE": "simpple",
            }
        )
        self.assertEqual(configured.APPRISE_DEFAULT_THEME, "dark")
        self.assertEqual(configured.APPRISE_STORAGE_MODE, "flush")
        self.assertEqual(configured.APPRISE_STATEFUL_MODE, "simple")

        for value in ("auto", "a", "Atuo"):
            self.assertEqual(_load_settings({"APPRISE_DEFAULT_THEME": value}).APPRISE_DEFAULT_THEME, "auto")

    def test_invalid_modes_fail_with_a_clear_configuration_error(self):
        """Unknown first letters never silently select an operating mode."""
        for name in (
            "APPRISE_DEFAULT_THEME",
            "APPRISE_STORAGE_MODE",
            "APPRISE_STATEFUL_MODE",
        ):
            with self.subTest(name=name), self.assertRaisesRegex(ImproperlyConfigured, name):
                _load_settings({name: "unknown"})

    def test_stateless_mode_keeps_boolean_compatibility(self):
        """The boolean-style stateless mode still accepts legacy spellings."""
        for value in ("yes", "1", "true", "enable", "active", "+"):
            with self.subTest(value=value):
                self.assertEqual(_load_settings({"APPRISE_STATELESS_MODE": value}).APPRISE_STATELESS_MODE, "enabled")

        for value in ("no", "0", "false", "disabled"):
            with self.subTest(value=value):
                self.assertEqual(_load_settings({"APPRISE_STATELESS_MODE": value}).APPRISE_STATELESS_MODE, "disabled")


class NumericSettingsTests(SimpleTestCase):
    """Validate documented bounds on general numeric settings."""

    def test_storage_uid_length_uses_documented_bounds(self):
        """Storage identifiers accept lengths from 2 through 64."""
        self.assertEqual(_load_settings({"APPRISE_STORAGE_UID_LENGTH": "2"}).APPRISE_STORAGE_UID_LENGTH, 2)
        self.assertEqual(_load_settings({"APPRISE_STORAGE_UID_LENGTH": "64"}).APPRISE_STORAGE_UID_LENGTH, 64)

        for value in ("1", "65", "invalid"):
            with (
                self.subTest(value=value),
                self.assertRaisesRegex(
                    ImproperlyConfigured,
                    "APPRISE_STORAGE_UID_LENGTH",
                ),
            ):
                _load_settings({"APPRISE_STORAGE_UID_LENGTH": value})


class BaseUrlParsingTests(SimpleTestCase):
    """Test public URL prefix parsing."""

    def _get_base_url(self, apprise_base=None, base=None):
        """Load the setting with a controlled environment."""
        env = {}
        if apprise_base is not None:
            env["APPRISE_BASE_URL"] = apprise_base
        if base is not None:
            env["BASE_URL"] = base

        return _load_settings(env).BASE_URL

    def test_base_url_normalization(self):
        """APPRISE_BASE_URL is normalized to one leading slash."""
        self.assertEqual(self._get_base_url(apprise_base="  /apprise/  "), "/apprise")
        self.assertEqual(self._get_base_url(apprise_base="apprise/"), "/apprise")
        self.assertEqual(self._get_base_url(apprise_base="/apprise"), "/apprise")
        self.assertEqual(self._get_base_url(apprise_base="apprise"), "/apprise")

        # Surrounding whitespace is removed.
        self.assertEqual(self._get_base_url(apprise_base="\t/apprise\n"), "/apprise")
        self.assertEqual(self._get_base_url(apprise_base="\n/apprise\n"), "/apprise")

        # Extra leading and trailing slashes are removed.
        self.assertEqual(self._get_base_url(apprise_base="///apprise"), "/apprise")
        self.assertEqual(self._get_base_url(apprise_base="///apprise///"), "/apprise")

        # Empty and root paths disable prefixing.
        self.assertEqual(self._get_base_url(apprise_base="/"), "")
        self.assertEqual(self._get_base_url(apprise_base="   "), "")
        self.assertEqual(self._get_base_url(), "")

    def test_base_url_alias_is_ignored(self):
        """The removed BASE_URL environment alias has no effect."""
        self.assertEqual(self._get_base_url(base="/old-prefix"), "")
        self.assertEqual(
            self._get_base_url(apprise_base="/apprise", base="/old-prefix"),
            "/apprise",
        )


class TimezoneSettingsTests(SimpleTestCase):
    """
    Ensure TIME_ZONE follows the container TZ environment variable.
    """

    def test_time_zone_from_tz_env(self):
        """TIME_ZONE must equal TZ when the env variable is present."""
        mod = _load_settings({"TZ": "America/Toronto"})
        self.assertEqual(mod.TIME_ZONE, "America/Toronto")

    def test_time_zone_various_zones(self):
        """TIME_ZONE must follow TZ across a representative set of zones."""
        for tz in ("Europe/Madrid", "Asia/Tokyo", "America/New_York", "Etc/UTC"):
            mod = _load_settings({"TZ": tz})
            self.assertEqual(mod.TIME_ZONE, tz)

    def test_time_zone_default(self):
        """Without TZ, TIME_ZONE defaults to Etc/UTC"""
        mod = _load_settings()  # TZ intentionally absent from environment
        self.assertEqual(mod.TIME_ZONE, "Etc/UTC")
        self.assertNotEqual(
            mod.TIME_ZONE,
            global_settings.TIME_ZONE,
            "TIME_ZONE must not fall back to Django's built-in default "
            "({!r}). Define TIME_ZONE = os.environ.get('TZ', 'Etc/UTC') "
            "in core/settings/__init__.py.".format(global_settings.TIME_ZONE),
        )


class BasicAuthSettingsTests(SimpleTestCase):
    """Test the global Basic Auth environment settings."""

    def test_unset_by_default(self):
        """Authentication is off unless explicitly enabled."""
        with self.assertLogs(level="INFO") as cm:
            mod = _load_settings()
        self.assertFalse(mod.APPRISE_AUTH_REQUIRED)
        self.assertIsNone(mod.APPRISE_USER)
        self.assertIsNone(mod.APPRISE_PASSWORD)
        self.assertIsNone(mod.APPRISE_BASIC_AUTH_TOKEN)
        self.assertEqual(mod.APPRISE_BASIC_AUTH_REALM, "Apprise")
        self.assertTrue(any("Authentication Mode: Disabled" in message for message in cm.output))

    def test_credentials_are_ignored_while_disabled(self):
        """Credentials alone do not turn authentication on."""
        mod = _load_settings({"APPRISE_USER": "alice", "APPRISE_PASSWORD": "secret"})
        self.assertFalse(mod.APPRISE_AUTH_REQUIRED)
        self.assertIsNone(mod.APPRISE_USER)
        self.assertIsNone(mod.APPRISE_PASSWORD)
        self.assertIsNone(mod.APPRISE_BASIC_AUTH_TOKEN)

    def test_custom_realm(self):
        """The login prompt label can identify a specific instance."""
        mod = _load_settings({"APPRISE_BASIC_AUTH_REALM": "Home Alerts"})
        self.assertEqual(mod.APPRISE_BASIC_AUTH_REALM, "Home Alerts")

    def test_web_secret_is_created_once_and_reused(self):
        """Without a configured key, a private one is saved and shared."""
        with tempfile.TemporaryDirectory() as config_dir:
            env = {"APPRISE_AUTH_REQUIRED": "yes", "APPRISE_CONFIG_DIR": config_dir}
            first = _load_settings(env)
            second = _load_settings(env)

            path = os.path.join(config_dir, first.WEB_AUTH_SECRET_FILENAME)
            self.assertEqual(first.APPRISE_WEB_AUTH_SECRET, second.APPRISE_WEB_AUTH_SECRET)
            self.assertGreaterEqual(len(first.APPRISE_WEB_AUTH_SECRET), 64)
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
            self.assertEqual(first.APPRISE_WEB_AUTH_MAX_AGE, 24 * 60 * 60)
            self.assertNotEqual(first.APPRISE_WEB_AUTH_SECRET, first.SECRET_KEY)

            # Nothing is left behind from writing it
            self.assertEqual(os.listdir(config_dir), [first.WEB_AUTH_SECRET_FILENAME])

    def test_each_server_gets_its_own_web_secret(self):
        """Two servers never share a browser-login key."""
        with tempfile.TemporaryDirectory() as one, tempfile.TemporaryDirectory() as two:
            first = _load_settings({"APPRISE_AUTH_REQUIRED": "yes", "APPRISE_CONFIG_DIR": one})
            second = _load_settings({"APPRISE_AUTH_REQUIRED": "yes", "APPRISE_CONFIG_DIR": two})
        self.assertNotEqual(first.APPRISE_WEB_AUTH_SECRET, second.APPRISE_WEB_AUTH_SECRET)

    def test_workers_share_the_web_secret_without_authentication(self):
        """The key gunicorn makes for its workers is used when logins are off."""
        with tempfile.TemporaryDirectory() as config_dir:
            mod = _load_settings(
                {"APPRISE_CONFIG_DIR": config_dir, "APPRISE_WEB_AUTH_RUNTIME_SECRET": "shared-runtime-key"}
            )
        self.assertEqual(mod.APPRISE_WEB_AUTH_SECRET, "shared-runtime-key")

    def test_servers_without_logins_share_only_a_configured_web_secret(self):
        """Separate servers with logins off agree on the key only when it is set."""
        first = _load_settings({"APPRISE_WEB_AUTH_SECRET": "replica-key"})
        second = _load_settings({"APPRISE_WEB_AUTH_SECRET": "replica-key"})
        self.assertEqual(first.APPRISE_WEB_AUTH_SECRET, "replica-key")
        self.assertEqual(second.APPRISE_WEB_AUTH_SECRET, "replica-key")

        # Left unset, each one makes its own
        self.assertNotEqual(_load_settings().APPRISE_WEB_AUTH_SECRET, _load_settings().APPRISE_WEB_AUTH_SECRET)

    def test_web_secret_is_not_saved_without_authentication(self):
        """Nothing is written when browser logins are not in use."""
        with tempfile.TemporaryDirectory() as config_dir:
            mod = _load_settings({"APPRISE_CONFIG_DIR": config_dir})
            self.assertTrue(mod.APPRISE_WEB_AUTH_SECRET)
            self.assertEqual(os.listdir(config_dir), [])

    def test_django_key_does_not_change_web_secret(self):
        """Changing Django's key does not change browser signing."""
        with tempfile.TemporaryDirectory() as config_dir:
            env = {"APPRISE_AUTH_REQUIRED": "yes", "APPRISE_CONFIG_DIR": config_dir}
            before = _load_settings(env)
            after = _load_settings({**env, "SECRET_KEY": "private-django-key"})
        self.assertEqual(before.APPRISE_WEB_AUTH_SECRET, after.APPRISE_WEB_AUTH_SECRET)

    def test_unwritable_config_uses_the_shared_runtime_key(self):
        """If no key can be saved, every worker uses the one gunicorn made."""
        with tempfile.TemporaryDirectory() as root:
            # A file where the folder should be cannot hold the key
            blocked = os.path.join(root, "config")
            open(blocked, "w").close()
            with self.assertLogs(level="WARNING") as cm:
                mod = _load_settings(
                    {
                        "APPRISE_AUTH_REQUIRED": "yes",
                        "APPRISE_CONFIG_DIR": blocked,
                        "APPRISE_WEB_AUTH_RUNTIME_SECRET": "shared-runtime-key",
                    }
                )
        self.assertEqual(mod.APPRISE_WEB_AUTH_SECRET, "shared-runtime-key")
        self.assertTrue(any("APPRISE_WEB_AUTH_SECRET" in message for message in cm.output))

    def test_unreadable_web_secret_falls_back_with_a_warning(self):
        """A key path that is not a regular file never stops the server."""
        with tempfile.TemporaryDirectory() as config_dir:
            os.mkdir(os.path.join(config_dir, ".web_auth_secret"))
            with self.assertLogs(level="WARNING") as cm:
                mod = _load_settings({"APPRISE_AUTH_REQUIRED": "yes", "APPRISE_CONFIG_DIR": config_dir})
        self.assertTrue(mod.APPRISE_WEB_AUTH_SECRET)
        self.assertTrue(any("Ignoring the browser login key" in message for message in cm.output))

    def test_symlinked_web_secret_is_refused(self):
        """A symlink in place of the key is never followed or trusted."""
        with tempfile.TemporaryDirectory() as config_dir, tempfile.TemporaryDirectory() as elsewhere:
            victim = os.path.join(elsewhere, "victim")
            with open(victim, "w", encoding="utf-8") as handle:
                handle.write("known-value")
            os.symlink(victim, os.path.join(config_dir, ".web_auth_secret"))

            with self.assertLogs(level="WARNING"):
                mod = _load_settings({"APPRISE_AUTH_REQUIRED": "yes", "APPRISE_CONFIG_DIR": config_dir})

            self.assertNotEqual(mod.APPRISE_WEB_AUTH_SECRET, "known-value")
            with open(victim, encoding="utf-8") as handle:
                self.assertEqual(handle.read(), "known-value")

    def test_planted_temporary_symlinks_cannot_redirect_the_write(self):
        """Guessing the temporary file name gives no way to overwrite a file."""
        with tempfile.TemporaryDirectory() as config_dir, tempfile.TemporaryDirectory() as elsewhere:
            victim = os.path.join(elsewhere, "victim")
            with open(victim, "w", encoding="utf-8") as handle:
                handle.write("untouched")
            # Every name derived from this process would have been predictable
            os.symlink(victim, os.path.join(config_dir, ".web_auth_secret.{}.tmp".format(os.getpid())))

            mod = _load_settings({"APPRISE_AUTH_REQUIRED": "yes", "APPRISE_CONFIG_DIR": config_dir})

            with open(victim, encoding="utf-8") as handle:
                self.assertEqual(handle.read(), "untouched")
            self.assertNotEqual(mod.APPRISE_WEB_AUTH_SECRET, "untouched")
            self.assertTrue(os.path.isfile(os.path.join(config_dir, ".web_auth_secret")))

    def test_oversized_web_secret_is_refused(self):
        """Only a small key is ever read into memory."""
        with tempfile.TemporaryDirectory() as config_dir:
            with open(os.path.join(config_dir, ".web_auth_secret"), "w", encoding="utf-8") as handle:
                handle.write("x" * 4096)
            with self.assertLogs(level="WARNING"):
                mod = _load_settings({"APPRISE_AUTH_REQUIRED": "yes", "APPRISE_CONFIG_DIR": config_dir})
        self.assertNotEqual(mod.APPRISE_WEB_AUTH_SECRET, "x" * 4096)

    def test_named_pipe_in_place_of_the_key_does_not_hang_startup(self):
        """A pipe where the key should be is refused without waiting."""
        if not hasattr(os, "mkfifo"):
            self.skipTest("Named pipes are not available on this platform")

        with tempfile.TemporaryDirectory() as config_dir:
            os.mkfifo(os.path.join(config_dir, ".web_auth_secret"))
            with self.assertLogs(level="WARNING"):
                mod = _load_settings({"APPRISE_AUTH_REQUIRED": "yes", "APPRISE_CONFIG_DIR": config_dir})
        self.assertTrue(mod.APPRISE_WEB_AUTH_SECRET)

    def test_empty_web_secret_file_is_not_used(self):
        """An empty key file is never used to sign logins."""
        with tempfile.TemporaryDirectory() as config_dir:
            open(os.path.join(config_dir, ".web_auth_secret"), "w").close()
            mod = _load_settings(
                {
                    "APPRISE_AUTH_REQUIRED": "yes",
                    "APPRISE_CONFIG_DIR": config_dir,
                    "APPRISE_WEB_AUTH_RUNTIME_SECRET": "shared-runtime-key",
                }
            )
        self.assertEqual(mod.APPRISE_WEB_AUTH_SECRET, "shared-runtime-key")

    def test_worker_that_loses_the_race_uses_the_saved_key(self):
        """Workers starting together all end up with the same key."""
        with tempfile.TemporaryDirectory() as config_dir:
            path = os.path.join(config_dir, ".web_auth_secret")
            real_link = os.link

            def another_worker_wins(source, target):
                # Another worker saves its key just before this one does
                with open(target, "w", encoding="utf-8") as handle:
                    handle.write("winning-key")
                return real_link(source, target)

            with mock.patch("os.link", side_effect=another_worker_wins):
                mod = _load_settings({"APPRISE_AUTH_REQUIRED": "yes", "APPRISE_CONFIG_DIR": config_dir})

            self.assertEqual(mod.APPRISE_WEB_AUTH_SECRET, "winning-key")
            self.assertEqual(os.listdir(config_dir), [".web_auth_secret"])
            self.assertTrue(os.path.isfile(path))

    def test_web_secret_is_independent(self):
        """A separate web secret does not replace the configuration hash salt."""
        mod = _load_settings(
            {
                "APPRISE_AUTH_REQUIRED": "yes",
                "SECRET_KEY": "configuration-key",
                "APPRISE_WEB_AUTH_SECRET": "browser-key",
            }
        )
        self.assertEqual(mod.SECRET_KEY, "configuration-key")
        self.assertEqual(mod.APPRISE_WEB_AUTH_SECRET, "browser-key")

    def test_both_set(self):
        """Both set: the token is base64("user:pass")."""
        with self.assertLogs(level="INFO") as cm:
            mod = _load_settings(
                {
                    "APPRISE_AUTH_REQUIRED": "yes",
                    "APPRISE_USER": "alice",
                    "APPRISE_PASSWORD": "secret",
                }
            )
        self.assertTrue(mod.APPRISE_AUTH_REQUIRED)
        self.assertEqual(mod.APPRISE_BASIC_AUTH_TOKEN, base64.b64encode(b"alice:secret").decode())
        self.assertTrue(any("Administration Account Enabled" in message for message in cm.output))

    def test_username_only_disables_auth(self):
        """A username without a password disables auth and logs a warning."""
        with self.assertLogs(level="WARNING") as cm:
            mod = _load_settings({"APPRISE_AUTH_REQUIRED": "yes", "APPRISE_USER": "alice"})
        self.assertTrue(mod.APPRISE_AUTH_REQUIRED)
        self.assertIsNone(mod.APPRISE_BASIC_AUTH_TOKEN)
        self.assertIsNone(mod.APPRISE_USER)
        self.assertTrue(any("APPRISE_PASSWORD" in message for message in cm.output))

    def test_password_only(self):
        """A password without a username is valid."""
        mod = _load_settings({"APPRISE_AUTH_REQUIRED": "yes", "APPRISE_PASSWORD": "secret"})
        self.assertEqual(mod.APPRISE_BASIC_AUTH_TOKEN, base64.b64encode(b":secret").decode())

    def test_colon_in_username_stops_startup(self):
        """A colon in the global username stops startup."""
        with self.assertRaises(ImproperlyConfigured):
            _load_settings(
                {
                    "APPRISE_AUTH_REQUIRED": "yes",
                    "APPRISE_USER": "ali:ce",
                    "APPRISE_PASSWORD": "secret",
                }
            )

    def test_blank_credentials_enable_users_only_mode(self):
        """Blank credentials leave the administrator account disabled."""
        with self.assertLogs(level="INFO") as cm:
            mod = _load_settings(
                {
                    "APPRISE_AUTH_REQUIRED": "yes",
                    "APPRISE_USER": "",
                    "APPRISE_PASSWORD": "",
                }
            )
        self.assertTrue(mod.APPRISE_AUTH_REQUIRED)
        self.assertIsNone(mod.APPRISE_BASIC_AUTH_TOKEN)
        self.assertTrue(any("Administration Account Disabled" in message for message in cm.output))

    def test_empty_username_without_password_uses_users_only_mode(self):
        """An empty username does not create a blank administrator."""
        mod = _load_settings({"APPRISE_AUTH_REQUIRED": "yes", "APPRISE_USER": ""})
        self.assertIsNone(mod.APPRISE_BASIC_AUTH_TOKEN)

    def test_password_only_with_empty_username_is_valid(self):
        """An empty username is valid when a password is supplied."""
        mod = _load_settings(
            {
                "APPRISE_AUTH_REQUIRED": "yes",
                "APPRISE_USER": "",
                "APPRISE_PASSWORD": "secret",
            }
        )
        self.assertEqual(mod.APPRISE_BASIC_AUTH_TOKEN, base64.b64encode(b":secret").decode())


class AssetSettingsTests(SimpleTestCase):
    """Read AppriseAsset options from APPRISE_ASSET_<NAME> variables."""

    def test_no_variables_sets_nothing(self):
        """Without any variables, Apprise keeps its own defaults."""
        # The bare prefix names no option, so it is skipped.
        self.assertEqual(_load_settings({"APPRISE_ASSET_": "x"}).APPRISE_ASSET, {})

    def test_values_are_converted(self):
        """Each value takes the type its asset option expects."""
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            mod = _load_settings(
                {
                    "APPRISE_ASSET_APP_ID": "Operations",
                    "APPRISE_ASSET_Async_Mode": "no",
                    "APPRISE_ASSET_SECURE_LOGGING": "no",
                    "APPRISE_ASSET_DEFAULT_SERVICE_RETRY": "3",
                    "APPRISE_ASSET_DEFAULT_SERVICE_WAIT": "1.5",
                    "APPRISE_ASSET_SERVICE_TIMEOUT": "30",
                    "APPRISE_ASSET_PAYLOAD_MAX_SIZE": "1024",
                    "APPRISE_ASSET_STORAGE_MODE": "flush",
                    "APPRISE_ASSET_BODY_FORMAT": "markdown",
                    "APPRISE_ASSET_INTERPRET_EMOJIS": "no",
                    "APPRISE_ASSET_ENCODING": "latin-1",
                    "APPRISE_ASSET_IMAGE_PATH_MASK": "False",
                    "APPRISE_ASSET_PLUGIN_PATHS": f"{a},{b}",
                }
            )

        self.assertEqual(
            mod.APPRISE_ASSET,
            {
                "app_id": "Operations",
                "async_mode": False,
                "secure_logging": False,
                "default_service_retry": 3,
                "default_service_wait": 1.5,
                "service_timeout": 30.0,
                "payload_max_size": 1024,
                "storage_mode": "flush",
                "body_format": "markdown",
                "interpret_emojis": False,
                "encoding": "latin-1",
                "image_path_mask": False,
                "plugin_paths": [a, b],
            },
        )

    def test_invalid_option_stops_startup(self):
        """A name or value the asset refuses names the variable at startup."""
        for name, value in (
            ("APPRISE_ASSET_NOT_AN_OPTION", "x"),
            ("APPRISE_ASSET_SELF", "x"),
            ("APPRISE_ASSET_PAYLOAD_MAX_SIZE", "big"),
            ("APPRISE_ASSET_PAYLOAD_MAX_SIZE", "-1"),
            ("APPRISE_ASSET_DEFAULT_SERVICE_WAIT", "soon"),
            ("APPRISE_ASSET_STORAGE_MODE", "sometimes"),
            ("APPRISE_ASSET_THEME", "../other"),
            ("APPRISE_ASSET_SECURE_LOGGING", "garbage"),
            ("APPRISE_ASSET_HTML_NOTIFY_MAP", "garbage"),
            ("APPRISE_ASSET_HTML_NOTIFY_MAP", "[]"),
            ("APPRISE_ASSET_DEFAULT_IMAGE_SIZE", "garbage"),
            ("APPRISE_ASSET_INTERPRET_EMOJIS", "garbage"),
            ("APPRISE_ASSET_BODY_FORMAT", "garbage"),
            ("APPRISE_ASSET_ENCODING", "not-a-codec"),
            # Functions and read-only values of the asset cannot be replaced.
            ("APPRISE_ASSET_COLOR", "x"),
            ("APPRISE_ASSET_IMAGE_PATH", "x"),
            ("APPRISE_ASSET_TZINFO", "x"),
            # Internal options carry per-request values like the recursion count.
            ("APPRISE_ASSET__RECURSION", "0"),
            ("APPRISE_ASSET__UID", "x"),
            # Options the server sets from a dedicated variable of its own.
            ("APPRISE_ASSET_ALLOW_URL", "*"),
            ("APPRISE_ASSET_REJECT_URL", "internal"),
            ("APPRISE_ASSET_ALLOW_PATH", "*"),
            ("APPRISE_ASSET_REJECT_PATH", "/etc"),
        ):
            with self.subTest(name=name, value=value), self.assertRaisesRegex(ImproperlyConfigured, name):
                _load_settings({name: value})

    def test_folder_lists_skip_unusable_entries(self):
        """Folder lists warn about entries they can't use, and stop on broken ones.

        - An entry it can't use is skipped with a warning; startup carries on
        - A rule Apprise refuses outright stops startup
        """

        def broken(rules, reject=False):
            """Refuse any list that holds something, as a broken rule would."""
            if rules:
                raise AppriseImproperlyConfigured("broken rule")

            return ()

        # A relative allowed folder, and a rejected name stepping up with ..
        for name, unusable in (("APPRISE_ALLOW_PATHS", "relative/folder"), ("APPRISE_REJECT_PATHS", "../folder")):
            with self.subTest(name=name), self.assertLogs("apprise", level="WARNING") as logs:
                mod = _load_settings({name: f"{unusable}, /srv/apprise"})
            self.assertEqual(getattr(mod, name), f"{unusable}, /srv/apprise")
            self.assertIn(unusable, logs.output[0])

            with (
                self.subTest(name=name, broken=True),
                mock.patch.object(ApprisePathFilter, "parse_rules", side_effect=broken),
                self.assertRaisesRegex(ImproperlyConfigured, f"{name}: broken rule"),
            ):
                _load_settings({name: "/srv/apprise"})

    def test_reject_paths_accepts_plain_names(self):
        """A plain name such as .git is a valid reject rule and loads without a warning."""
        with self.assertNoLogs("apprise", level="WARNING"):
            mod = _load_settings({"APPRISE_REJECT_PATHS": ".git, /srv/apprise/old"})

        self.assertEqual(mod.APPRISE_REJECT_PATHS, ".git, /srv/apprise/old")

    def test_old_url_list_names_still_work(self):
        """The old APPRISE_ATTACH_* names are read, with a warning to rename them.

        - The old name fills the new setting
        - The new name wins when both are set
        """
        for new, old in (
            ("APPRISE_ALLOW_URLS", "APPRISE_ATTACH_ALLOW_URL"),
            ("APPRISE_REJECT_URLS", "APPRISE_ATTACH_REJECT_URL"),
        ):
            with self.subTest(name=old), self.assertLogs(level="WARNING") as logs:
                mod = _load_settings({old: "Example.com"})
            self.assertEqual(getattr(mod, new), "example.com")
            self.assertIn(f"{old} is deprecated; use {new} instead.", logs.output[0])

            mod = _load_settings({old: "old.example", new: "new.example"})
            self.assertEqual(getattr(mod, new), "new.example")

    def test_allowed_hosts_limit_who_shows_the_pages_in_a_frame(self):
        """Naming hosts limits frames to them; every site may by default."""
        for environ, sources in (
            ({}, None),
            ({"ALLOWED_HOSTS": "*"}, None),
            ({"ALLOWED_HOSTS": "apprise.example.com *"}, None),
            ({"ALLOWED_HOSTS": "192.168.1.20  nas.lan"}, ["http://192.168.1.20:*", "http://nas.lan:*"]),
            (
                {"ALLOWED_HOSTS": "http://localhost:8080, https://Apprise.example.ca/"},
                ["http://localhost:8080", "https://apprise.example.ca"],
            ),
            (
                {"ALLOWED_HOSTS": "nas.lan:8000,https://.example.com"},
                ["http://nas.lan:8000", "https://example.com", "https://*.example.com"],
            ),
            ({"ALLOWED_HOSTS": ".example.com"}, ["http://example.com:*", "http://*.example.com:*"]),
            ({"ALLOWED_HOSTS": "[::1] http://[::1]:8000 bad.example;script-src http://"}, []),
            # This one is only for browser changes, not frames
            ({"APPRISE_TRUSTED_ORIGINS": "https://apprise.example.com"}, None),
        ):
            with self.subTest(environ=environ):
                policy = _load_settings(environ).SECURE_CSP
                self.assertEqual(policy, {} if sources is None else {"frame-ancestors": ["'self'", *sources]})

    def test_allowed_hosts_take_full_addresses(self):
        """A full address allows its host name; plain names work as before."""
        for value, expected in (
            (None, ["*"]),
            ("*", ["*"]),
            ("apprise.example.com 192.168.1.20 .example.org", ["apprise.example.com", "192.168.1.20", ".example.org"]),
            ("http://localhost:8080, https://apprise.example.ca", ["localhost", "apprise.example.ca"]),
            ("http://[::1]:8000 [::1]", ["[::1]", "[::1]"]),
        ):
            with self.subTest(value=value):
                environ = {} if value is None else {"ALLOWED_HOSTS": value}
                self.assertEqual(_load_settings(environ).ALLOWED_HOSTS, expected)

    def test_usual_ports_and_slashes_are_dropped_from_addresses(self):
        """Browsers leave out the usual port, so addresses are compared without it."""
        mod = _load_settings(
            {
                "ALLOWED_HOSTS": "https://a.example:443/apprise http://b.example:80 nas.lan:443/ https://c.example:80",
                "APPRISE_TRUSTED_ORIGINS": "",
            }
        )
        self.assertEqual(mod.ALLOWED_HOSTS, ["a.example", "b.example", "nas.lan", "c.example"])
        self.assertEqual(mod.APPRISE_TRUSTED_ORIGINS, ["https://a.example", "http://b.example", "https://c.example:80"])
        self.assertEqual(mod.APPRISE_PLAIN_ORIGINS, ["http://nas.lan:443", "https://nas.lan"])

        mod = _load_settings({"APPRISE_TRUSTED_ORIGINS": "https://a.example:443, https://b.example/apprise/"})
        self.assertEqual(mod.APPRISE_TRUSTED_ORIGINS, ["https://a.example", "https://b.example"])

    def test_full_addresses_in_allowed_hosts_are_trusted(self):
        """Full addresses are used as written; plain names get both http and https."""
        for environ, origins, plain, own_host in (
            ({}, [], [], True),
            ({"ALLOWED_HOSTS": "*"}, [], [], True),
            (
                {"ALLOWED_HOSTS": "apprise.example.com nas.lan:8000"},
                [],
                [
                    "http://apprise.example.com",
                    "https://apprise.example.com",
                    "http://nas.lan:8000",
                    "https://nas.lan:8000",
                ],
                True,
            ),
            (
                {"ALLOWED_HOSTS": "http://localhost:8080, https://apprise.example.ca/ nas.lan"},
                ["http://localhost:8080", "https://apprise.example.ca"],
                ["http://nas.lan", "https://nas.lan"],
                True,
            ),
            (
                {"ALLOWED_HOSTS": "https://a.example c.example", "APPRISE_TRUSTED_ORIGINS": "https://b.example"},
                ["https://b.example", "https://a.example"],
                ["http://c.example", "https://c.example"],
                True,
            ),
            # A host already trusted with a scheme only passes with that one
            (
                {"ALLOWED_HOSTS": "a.example", "APPRISE_TRUSTED_ORIGINS": "https://a.example"},
                ["https://a.example"],
                [],
                True,
            ),
            # Any host is accepted, so only the listed ones are trusted
            ({"APPRISE_TRUSTED_ORIGINS": "https://a.example"}, ["https://a.example"], [], False),
        ):
            with self.subTest(environ=environ):
                settings = _load_settings(environ)
                self.assertEqual(settings.APPRISE_TRUSTED_ORIGINS, origins)
                self.assertEqual(settings.APPRISE_PLAIN_ORIGINS, plain)
                self.assertEqual(settings.APPRISE_TRUST_OWN_HOST, own_host)

    def test_a_broken_url_rule_names_its_setting(self):
        """A rule that can never match stops startup, saying which setting holds it."""
        for new, old in (
            ("APPRISE_ALLOW_URLS", "APPRISE_ATTACH_ALLOW_URL"),
            ("APPRISE_REJECT_URLS", "APPRISE_ATTACH_REJECT_URL"),
        ):
            for name in (new, old):
                with self.subTest(name=name), self.assertRaisesRegex(ImproperlyConfigured, rf"{new}: .*http://host:\*"):
                    _load_settings({name: "example.com http://host:*"})

    def test_a_broken_url_rule_hides_private_values(self):
        """The startup error leaves out a login, path or query held in the rule."""
        for rule in (
            "https://user:secret@example.com/a",
            "user:secret@example.com",
            "http://[::1/a?token=secret",
            "http://host:99999/secret?secret",
            "http://host:99999/secret?next=http://other",
            "host:99999/secret?next=http://other",
        ):
            with self.subTest(rule=rule), self.assertRaises(ImproperlyConfigured) as error:
                _load_settings({"APPRISE_REJECT_URLS": rule})

            self.assertIn("APPRISE_REJECT_URLS", str(error.exception))
            self.assertNotIn("secret", str(error.exception))

    def test_clashing_options_stop_startup(self):
        """Options that only fail together are still caught at startup."""
        # The salt is encoded with the unknown encoding as the asset is built.
        with self.assertRaisesRegex(ImproperlyConfigured, "unknown encoding"):
            _load_settings({"APPRISE_ASSET_ENCODING": "not-a-codec", "APPRISE_ASSET_STORAGE_SALT": "x"})

    def test_maps_and_choices_are_usable(self):
        """JSON maps and listed choices build an asset Apprise can use."""
        mod = _load_settings(
            {
                "APPRISE_ASSET_HTML_NOTIFY_MAP": json.dumps({"info": "#000000"}),
                "APPRISE_ASSET_DEFAULT_IMAGE_SIZE": "72x72",
            }
        )
        asset = apprise.AppriseAsset(**mod.APPRISE_ASSET)

        self.assertEqual(asset.color(apprise.NotifyType.INFO), "#000000")
        self.assertIs(asset.default_image_size, apprise.NotifyImageSize.XY_72)

    def test_overrides_win(self):
        """Options from the variables replace the ones the code passes in."""
        with self.settings(APPRISE_ASSET={"app_id": "Operations", "language": "fr"}):
            asset = new_asset(app_id="Other", language="en", app_desc="Kept")

        self.assertEqual(asset.app_id, "Operations")
        self.assertEqual(asset.language, "fr")
        self.assertEqual(asset.app_desc, "Kept")
