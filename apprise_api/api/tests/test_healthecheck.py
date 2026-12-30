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
from json import loads
import time
from unittest import mock

from django.test import SimpleTestCase
from django.test.utils import override_settings

from ..utils import healthcheck


class HealthCheckTests(SimpleTestCase):
    def test_current_health_alias_is_browser_only(self):
        """API clients must continue to provide a key path or header."""
        response = self.client.get("/status/@", HTTP_ACCEPT="application/json")
        self.assertEqual(response.status_code, 400)

    def test_post_not_supported(self):
        """
        Test POST requests
        """
        response = self.client.post("/status")
        # 405 as posting is not allowed
        assert response.status_code == 405

    def test_healthcheck_simple(self):
        """
        Test retrieving basic successful health-checks
        """

        # First Status Check
        response = self.client.get("/status")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"OK")
        assert response["Content-Type"].startswith("text/plain")

        # Second Status Check (Lazy Mode kicks in)
        response = self.client.get("/status")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"OK")
        assert response["Content-Type"].startswith("text/plain")

        # JSON Response
        response = self.client.get(
            "/status",
            content_type="application/json",
            **{"HTTP_CONTENT_TYPE": "application/json"},
        )
        self.assertEqual(response.status_code, 200)
        content = loads(response.content)
        assert content == {
            "config_lock": False,
            "attach_lock": False,
            "stateful_enabled": True,
            "stateless_enabled": True,
            "degraded": False,
            "max_attachments": 6,
            "attach_size": 209715200,
            "status": {
                "persistent_storage": True,
                "can_write_config": True,
                "can_write_attach": True,
                "details": ["OK"],
            },
            "privilege": "admin",
            "reminders_enabled": True,
            "scheduler_running": False,
            "reminder_urls_max": 100,
        }
        assert response["Content-Type"].startswith("application/json")

        with override_settings(APPRISE_CONFIG_LOCK=True):
            # Status Check (Form based)
            response = self.client.get("/status")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.content, b"OK")
            assert response["Content-Type"].startswith("text/plain")

            # JSON Response
            response = self.client.get(
                "/status",
                content_type="application/json",
                **{"HTTP_CONTENT_TYPE": "application/json"},
            )
            self.assertEqual(response.status_code, 200)
            content = loads(response.content)
            assert content == {
                "config_lock": True,
                "attach_lock": False,
                "stateful_enabled": True,
                "stateless_enabled": True,
                "degraded": False,
                "max_attachments": 6,
                "attach_size": 209715200,
                "status": {
                    "persistent_storage": True,
                    "can_write_config": False,
                    "can_write_attach": True,
                    "details": ["OK"],
                },
                "privilege": "admin",
                "reminders_enabled": True,
                "scheduler_running": False,
                "reminder_urls_max": 100,
            }

        with override_settings(APPRISE_STATEFUL_MODE="disabled"):
            # Status Check (Form based)
            response = self.client.get("/status")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.content, b"OK")
            assert response["Content-Type"].startswith("text/plain")

            # JSON Response
            response = self.client.get(
                "/status",
                content_type="application/json",
                **{"HTTP_CONTENT_TYPE": "application/json"},
            )
            self.assertEqual(response.status_code, 200)
            content = loads(response.content)
            assert content == {
                "config_lock": False,
                "attach_lock": False,
                "stateful_enabled": False,
                "stateless_enabled": True,
                "degraded": False,
                "max_attachments": 6,
                "attach_size": 209715200,
                "status": {
                    "persistent_storage": True,
                    "can_write_config": False,
                    "can_write_attach": True,
                    "details": ["OK"],
                },
                "privilege": "admin",
            }

        with override_settings(APPRISE_ATTACH_SIZE=0):
            # Status Check (Form based)
            response = self.client.get("/status")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.content, b"OK")
            assert response["Content-Type"].startswith("text/plain")

            # JSON Response
            response = self.client.get(
                "/status",
                content_type="application/json",
                **{"HTTP_CONTENT_TYPE": "application/json"},
            )
            self.assertEqual(response.status_code, 200)
            content = loads(response.content)
            assert content == {
                "config_lock": False,
                "attach_lock": True,
                "stateful_enabled": True,
                "stateless_enabled": True,
                "degraded": False,
                "max_attachments": 6,
                "attach_size": 0,
                "status": {
                    "persistent_storage": True,
                    "can_write_config": True,
                    "can_write_attach": False,
                    "details": ["OK"],
                },
                "privilege": "admin",
                "reminders_enabled": True,
                "scheduler_running": False,
                "reminder_urls_max": 100,
            }

        with override_settings(APPRISE_MAX_ATTACHMENTS=0):
            # Status Check (Form based)
            response = self.client.get("/status")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.content, b"OK")
            assert response["Content-Type"].startswith("text/plain")

            # JSON Response
            response = self.client.get(
                "/status",
                content_type="application/json",
                **{"HTTP_CONTENT_TYPE": "application/json"},
            )
            self.assertEqual(response.status_code, 200)
            content = loads(response.content)
            assert content == {
                "config_lock": False,
                "attach_lock": False,
                "stateful_enabled": True,
                "stateless_enabled": True,
                "degraded": False,
                "max_attachments": 0,
                "attach_size": 209715200,
                "status": {
                    "persistent_storage": True,
                    "can_write_config": True,
                    "can_write_attach": True,
                    "details": ["OK"],
                },
                "privilege": "admin",
                "reminders_enabled": True,
                "scheduler_running": False,
                "reminder_urls_max": 100,
            }

        with override_settings(APPRISE_STATELESS_MODE="disabled"):
            # Status Check (Form based)
            response = self.client.get("/status")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.content, b"OK")
            assert response["Content-Type"].startswith("text/plain")

            # JSON Response
            response = self.client.get(
                "/status",
                content_type="application/json",
                **{"HTTP_CONTENT_TYPE": "application/json"},
            )
            self.assertEqual(response.status_code, 200)
            content = loads(response.content)
            assert content == {
                "config_lock": False,
                "attach_lock": False,
                "stateful_enabled": True,
                "stateless_enabled": False,
                "degraded": False,
                "max_attachments": 6,
                "attach_size": 209715200,
                "status": {
                    "persistent_storage": True,
                    "can_write_config": True,
                    "can_write_attach": True,
                    "details": ["OK"],
                },
                "privilege": "admin",
                "reminders_enabled": True,
                "scheduler_running": False,
                # Reminders can be given no new URLs without stateless mode.
                "reminder_urls_max": 0,
            }

        with override_settings(APPRISE_STATEFUL_MODE=" DISABLED ", APPRISE_STATELESS_MODE=" DISABLED "):
            # Both notification modes are disabled, so the service is degraded.
            response = self.client.get(
                "/status",
                content_type="application/json",
                **{"HTTP_CONTENT_TYPE": "application/json"},
            )
            self.assertEqual(response.status_code, 200)
            content = loads(response.content)
            assert content["stateful_enabled"] is False
            assert content["stateless_enabled"] is False
            assert content["degraded"] is True

    def test_healthcheck_library(self):
        """
        Test underlining healthcheck library
        """

        result = healthcheck(lazy=True)
        assert result == {
            "persistent_storage": True,
            "can_write_config": True,
            "can_write_attach": True,
            "details": ["OK"],
        }

        # A Double lazy check
        result = healthcheck(lazy=True)
        assert result == {
            "persistent_storage": True,
            "can_write_config": True,
            "can_write_attach": True,
            "details": ["OK"],
        }

        # Force a lazy check where we can't acquire the modify time
        with mock.patch("os.path.getmtime") as mock_getmtime:
            mock_getmtime.side_effect = FileNotFoundError()
            result = healthcheck(lazy=True)
            # We still succeed; we just don't leverage our lazy check
            # which prevents addition (unnessisary) writes
            assert result == {
                "persistent_storage": True,
                "can_write_config": True,
                "can_write_attach": True,
                "details": ["OK"],
            }

        # Force a lazy check where we can't acquire the modify time
        with mock.patch("os.path.getmtime") as mock_getmtime:
            mock_getmtime.side_effect = OSError()
            result = healthcheck(lazy=True)
            # We still succeed; we just don't leverage our lazy check
            # which prevents addition (unnessisary) writes
            assert result == {
                "persistent_storage": True,
                "can_write_config": False,
                "can_write_attach": False,
                "details": [
                    "CONFIG_PERMISSION_ISSUE",
                    "ATTACH_PERMISSION_ISSUE",
                ],
            }

        # Force a non-lazy check
        with mock.patch("os.makedirs") as mock_makedirs:
            mock_makedirs.side_effect = OSError()
            result = healthcheck(lazy=False)
            assert result == {
                "persistent_storage": False,
                "can_write_config": False,
                "can_write_attach": False,
                "details": [
                    "CONFIG_PERMISSION_ISSUE",
                    "ATTACH_PERMISSION_ISSUE",
                    "STORE_PERMISSION_ISSUE",
                ],
            }

            with mock.patch("os.path.getmtime") as mock_getmtime, mock.patch("os.fdopen", side_effect=OSError()):
                mock_getmtime.side_effect = OSError()
                mock_makedirs.side_effect = None
                result = healthcheck(lazy=False)
                assert result == {
                    "persistent_storage": True,
                    "can_write_config": False,
                    "can_write_attach": False,
                    "details": [
                        "CONFIG_PERMISSION_ISSUE",
                        "ATTACH_PERMISSION_ISSUE",
                    ],
                }

            with mock.patch("apprise.PersistentStore.flush", return_value=False):
                result = healthcheck(lazy=False)
                assert result == {
                    "persistent_storage": False,
                    "can_write_config": True,
                    "can_write_attach": True,
                    "details": [
                        "STORE_PERMISSION_ISSUE",
                    ],
                }

            # Test a case where we simply do not define a persistent store path
            # health checks will always disable persistent storage
            with (
                override_settings(APPRISE_STORAGE_DIR=""),
                mock.patch("apprise.PersistentStore.flush", return_value=False),
            ):
                result = healthcheck(lazy=False)
                assert result == {
                    "persistent_storage": False,
                    "can_write_config": True,
                    "can_write_attach": True,
                    "details": ["OK"],
                }

            mock_makedirs.side_effect = (
                OSError(),
                OSError(),
                None,
                None,
                None,
                None,
            )
            result = healthcheck(lazy=False)
            assert result == {
                "persistent_storage": True,
                "can_write_config": False,
                "can_write_attach": False,
                "details": [
                    "CONFIG_PERMISSION_ISSUE",
                    "ATTACH_PERMISSION_ISSUE",
                ],
            }

            mock_makedirs.side_effect = (OSError(), None, None, None, None)
            result = healthcheck(lazy=False)
            assert result == {
                "persistent_storage": True,
                "can_write_config": False,
                "can_write_attach": True,
                "details": [
                    "CONFIG_PERMISSION_ISSUE",
                ],
            }

    def test_healthcheck_lazy_stale_mtime(self):
        """
        Test that lazy healthcheck re-checks when the cached .tmp_hc file
        exists but is older than 30 seconds (covers the delta > 30 False
        branch at the 'if delta <= 30.00' guards).
        """
        # First call: creates .tmp_hc files and primes can_write_config
        result = healthcheck(lazy=False)
        assert result["can_write_config"] is True
        assert result["persistent_storage"] is True

        # Second call with mocked mtime returning 60 seconds in the past —
        # delta > 30 so we skip the early-return branch and re-verify.
        old_time = time.time() - 60
        with mock.patch("apprise_api.api.utils.os.path.getmtime", return_value=old_time):
            result = healthcheck(lazy=True)
        assert result["can_write_config"] is True
        assert result["persistent_storage"] is True

    def test_healthcheck_trusts_a_recent_storage_test(self):
        """
        A lazy check writes to persistent storage at most once every 30 seconds.

        - A forced check always writes.
        - A test older than 30 seconds is made again.
        """
        # Pass a storage test now
        assert healthcheck(lazy=False)["persistent_storage"] is True

        # Only the storage test saves a value, so count the saves
        with mock.patch("apprise.PersistentStore.set", return_value=True) as save:
            # A lazy check trusts the test that just passed
            assert healthcheck(lazy=True)["persistent_storage"] is True
            assert save.call_count == 0

            # A forced check writes again
            assert healthcheck(lazy=False)["persistent_storage"] is True
            assert save.call_count == 1

            # A test passed over 30 seconds ago is not trusted
            old_time = time.time() - 60
            with mock.patch("apprise_api.api.utils.os.path.getmtime", return_value=old_time):
                assert healthcheck(lazy=True)["persistent_storage"] is True

            assert save.call_count == 2

    def test_healthcheck_memory_storage_mode(self):
        """
        Test that when APPRISE_STORAGE_MODE is 'memory' the persistent-storage
        elif branch is skipped (store.mode == MEMORY so the elif is False).
        """
        with override_settings(APPRISE_STORAGE_MODE="memory"):
            result = healthcheck(lazy=False)
        assert result["persistent_storage"] is False
        assert "STORE_PERMISSION_ISSUE" not in result["details"]
