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

import io
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
from unittest.mock import patch

from django.conf import settings
from django.core import management
from django.core.management.base import CommandError
from django.test import SimpleTestCase, override_settings


class CommandTests(SimpleTestCase):
    def test_command_style(self):
        out = io.StringIO()
        management.call_command("storeprune", days=40, stdout=out)

    def test_authprune_command_style(self):
        out = io.StringIO()
        management.call_command("authprune", seconds=2592000, stdout=out)
        self.assertIn("pruned", out.getvalue())

    def test_authprune_rejects_negative_seconds(self):
        """Reject negative ages that would make every lock eligible."""
        with self.assertRaises(CommandError):
            management.call_command("authprune", seconds=-1, stdout=io.StringIO())

    def test_combined_prune_runs_both_cleanups(self):
        """The container command prunes state, unused locks and reminder files together."""
        out = io.StringIO()
        with (
            patch("api.management.commands.prune.apprise.PersistentStore.disk_prune") as disk_prune,
            patch("api.management.commands.prune.ConfigCache.prune_unused_locks", return_value=2) as lock_prune,
            patch("api.management.commands.prune.ConfigCache.prune_reminder_files", return_value=3) as file_prune,
            patch(
                "api.management.commands.prune.ConfigCache.prune_finished_reminders", return_value=4
            ) as finished_prune,
        ):
            management.call_command("prune", stdout=out)

        disk_prune.assert_called_once()
        lock_prune.assert_called_once()
        file_prune.assert_called_once()
        finished_prune.assert_called_once_with(7 * 86400)
        self.assertIn("2 unused lock(s), 4 finished reminder(s) and 3 unused reminder file(s)", out.getvalue())

    @override_settings(APPRISE_AUTH_PRUNE_SECONDS=-1)
    def test_combined_prune_rejects_negative_lock_age(self):
        """The scheduled command never turns a negative age into prune-all."""
        with self.assertRaises(CommandError):
            management.call_command("prune", stdout=io.StringIO())

    def test_container_pruner_has_timeout_and_supervisor_watchdog(self):
        """The scheduler is syntax checked, bounded, and restarted if it exits."""
        package_dir = Path(__file__).resolve().parents[2]
        loop = package_dir / "etc" / "pruner-loop.sh"
        supervisor = (package_dir / "etc" / "supervisord.conf").read_text()
        loop_content = loop.read_text()

        subprocess.run(["bash", "-n", loop], check=True)
        self.assertIn('if [ "$timeout_seconds" -ge "$interval" ]', loop_content)
        self.assertIn("--kill-after=", loop_content)
        self.assertIn("autorestart=true", supervisor)
        self.assertIn("stopasgroup=true", supervisor)
        self.assertIn("killasgroup=true", supervisor)

    def test_nginx_leaves_notify_queries_out_of_its_log(self):
        """Both nginx configurations log a notification without its query string."""
        for filename in ("nginx.conf", "nginx-strict.conf"):
            content = (Path(settings.BASE_DIR) / "etc" / filename).read_text()
            self.assertIn("access_log /dev/stdout apprise if=$apprise_access_loggable;", content)
            block = content[content.index("map $request $apprise_logged_request {") :]
            # nginx and Python only differ in how a group is named
            pattern = re.compile(re.search(r'"~(.+?)" "', block).group(1).replace("(?<", "(?P<"))
            for request, logged in (
                ("POST /notify?:attachment=secret HTTP/1.1", "POST /notify HTTP/1.1"),
                ("POST /notify/?a=secret HTTP/2.0", "POST /notify/ HTTP/2.0"),
                ("POST /base/notify/key?a=1&b=/x?secret HTTP/1.1", "POST /base/notify/key HTTP/1.1"),
                ("POST /notify/key?a=secret", "POST /notify/key"),
                ("POST //notify//key?a=secret HTTP/1.1", "POST //notify//key HTTP/1.1"),
                # An encoded path reaches the same place
                ("POST /n%6ftify/key?a=secret HTTP/1.1", "POST /n%6ftify/key HTTP/1.1"),
                ("POST /%6Eotify?a=secret HTTP/1.1", "POST /%6Eotify HTTP/1.1"),
                ("POST /notify/key HTTP/1.1", None),
                ("GET /cfg/key?next=/notify/key HTTP/1.1", None),
            ):
                with self.subTest(filename=filename, request=request):
                    match = pattern.search(request)
                    found = match and match["apprise_log_path"] + (match["apprise_log_protocol"] or "")
                    self.assertEqual(found, logged)

            # The longest address nginx takes, full of encoded characters, is passed over at once
            began = time.monotonic()
            self.assertIsNone(pattern.search("GET /" + "%41" * 2700 + " HTTP/1.1"))
            self.assertLess(time.monotonic() - began, 0.2)

    def test_nginx_leaves_queries_out_of_the_logged_referrer(self):
        """Both nginx configurations log the page a request came from without its query string."""
        for filename in ("nginx.conf", "nginx-strict.conf"):
            content = (Path(settings.BASE_DIR) / "etc" / filename).read_text()
            self.assertIn('"$apprise_logged_referer" "$http_user_agent"', content)
            block = content[content.index("map $http_referer $apprise_logged_referer {") :]
            pattern = re.compile(re.search(r'"~(.+?)" "', block).group(1).replace("(?<", "(?P<"))
            for referrer, logged in (
                ("https://example.com/notify/key?body=secret", "https://example.com/notify/key"),
                ("https://example.com/?a=1?b=secret", "https://example.com/"),
                ("https://example.com/cfg/key", None),
            ):
                with self.subTest(filename=filename, referrer=referrer):
                    match = pattern.search(referrer)
                    self.assertEqual(match and match["apprise_log_referer"], logged)

    def test_nginx_accepts_the_same_config_ids_as_django(self):
        """Both nginx configurations let through every Config ID the application accepts."""
        for filename in ("nginx.conf", "nginx-strict.conf"):
            content = (Path(settings.BASE_DIR) / "etc" / filename).read_text()
            # nginx compares the bytes of a decoded address
            found = [re.compile(item.encode()) for item in re.findall(r'location ~ "(.+?)" \{', content)]
            for name in ("notify", "status", "json/urls", "qr", "cfg", "get", "auth", "attach", "resolve", "reminder"):
                for key, accepted in (
                    ("Plain-key_1", True),
                    ("caf\u00e9", True),
                    ("\u65e5\u672c" * 64, True),
                    ("\U00020000" * 128, True),
                    ("\u65e5" * 129, False),
                    ("a" * 129, False),
                    ("with space", False),
                    ("a.b", False),
                    ("a/../b", False),
                ):
                    with self.subTest(filename=filename, name=name, key=key):
                        path = f"/{name}/{key}".encode()
                        self.assertEqual(any(item.search(path) for item in found), accepted)

    def test_strict_nginx_keeps_refused_notifications_out_of_its_error_log(self):
        """A rate limited notification is only in the access log, as the error log shows its query string."""
        content = (Path(settings.BASE_DIR) / "etc" / "nginx-strict.conf").read_text()
        blocks = re.findall(r'location ~ "\^/notify/.*?\n        }', content, re.DOTALL)
        self.assertEqual(len(blocks), 2)
        for block in blocks:
            self.assertIn("limit_req_log_level warn;", block)

    def test_container_uses_nginx_without_rewriting_package(self):
        """Normal and strict mode render Supervisor configuration in /tmp."""
        package_dir = Path(__file__).resolve().parents[2]
        startup = package_dir / "supervisord-startup"
        content = startup.read_text()

        subprocess.run(["bash", "-n", startup], check=True)
        self.assertIn('RUNTIME_SUPERVISORD_CONF="/tmp/apprise/supervisord.conf"', content)
        self.assertIn("nginx-strict\\.conf|${NGINX_CONF}|g", content)
        self.assertIn("nginx\\.conf|${NGINX_CONF}|g", content)
        self.assertIn('"$SUPERVISORD_CONF" > "$RUNTIME_SUPERVISORD_CONF"', content)
        self.assertIn('SUPERVISORD_CONF="$RUNTIME_SUPERVISORD_CONF"', content)
        self.assertNotIn('sed -i -e "s/nginx\\.conf/nginx-strict.conf/g"', content)

    def test_container_base_url_uses_supported_environment_name(self):
        """Only APPRISE_BASE_URL configures the nginx prefix."""
        package_dir = Path(__file__).resolve().parents[2]
        startup = package_dir / "supervisord-startup"
        content = startup.read_text()

        function_start = content.index("apply_base_url_to_nginx() {")
        function_end = content.index("\n}\n", function_start) + 3
        function = content[function_start:function_end]

        with tempfile.TemporaryDirectory() as temp_dir:
            base_conf = Path(temp_dir) / "nginx-base-url.conf"
            function = function.replace(
                'local conf_file="/tmp/apprise/nginx-base-url.conf"',
                f'local conf_file="{base_conf}"',
            )
            script = f"{function}\napply_base_url_to_nginx"

            # The removed BASE_URL alias must not configure nginx.
            env = os.environ.copy()
            env.pop("APPRISE_BASE_URL", None)
            env["BASE_URL"] = "/old-prefix"
            result = subprocess.run(
                ["bash", "-c", script],
                check=False,
                capture_output=True,
                text=True,
                env=env,
            )
            self.assertEqual(result.returncode, 0)
            self.assertEqual(base_conf.read_text(), "")

            # The supported setting still produces the nginx configuration.
            env["APPRISE_BASE_URL"] = "/apprise"
            result = subprocess.run(
                ["bash", "-c", script],
                check=False,
                capture_output=True,
                text=True,
                env=env,
            )
            self.assertEqual(result.returncode, 0)
            self.assertIn("location = /apprise", base_conf.read_text())

    def test_container_stream_timeout(self):
        """The container accepts safe stream timeouts and rejects invalid ones."""
        package_dir = Path(__file__).resolve().parents[2]
        startup = package_dir / "supervisord-startup"
        content = startup.read_text()

        # Run only the timeout function so the full container startup is not invoked.
        function_start = content.index("apply_connection_timeout_to_nginx() {")
        function_end = content.index("\n}\n", function_start) + 3
        function = content[function_start:function_end]

        with tempfile.TemporaryDirectory() as temp_dir:
            timeout_conf = Path(temp_dir) / "nginx-timeout.conf"
            function = function.replace(
                'local timeout_conf="/tmp/apprise/nginx-connection-timeout.conf"',
                f'local timeout_conf="{timeout_conf}"',
            )
            script = f"{function}\napply_connection_timeout_to_nginx"

            # Check the documented boundaries and the default value.
            for value in ("30", "600", "3600"):
                with self.subTest(value=value):
                    result = subprocess.run(
                        ["bash", "-c", script],
                        check=False,
                        capture_output=True,
                        text=True,
                        env={**os.environ, "APPRISE_CONNECTION_TIMEOUT": value},
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn(f"proxy_read_timeout {value}s", timeout_conf.read_text())
                    self.assertIn(f"proxy_send_timeout {value}s", timeout_conf.read_text())

            # Reject malformed values and values outside the supported range.
            for value in ("many", "29", "3601"):
                with self.subTest(value=value):
                    result = subprocess.run(
                        ["bash", "-c", script],
                        check=False,
                        capture_output=True,
                        text=True,
                        env={**os.environ, "APPRISE_CONNECTION_TIMEOUT": value},
                    )
                    self.assertNotEqual(result.returncode, 0)

        # Both nginx modes apply the generated timeout to notification routes,
        # including a reminder's test send.
        for nginx_name in ("nginx.conf", "nginx-strict.conf"):
            nginx = (package_dir / "etc" / nginx_name).read_text()
            self.assertEqual(
                nginx.count("include /tmp/apprise/nginx-connection-timeout.conf;"),
                3,
            )
            # A reminder's test send keeps the app's 503 response too.
            self.assertEqual(
                nginx.count("proxy_next_upstream error timeout http_502 http_504;"),
                3,
            )
