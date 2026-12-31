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
from json import dumps, loads
import os
from unittest import mock
from urllib.parse import quote

import apprise
from django.conf import settings
from django.test import SimpleTestCase
from django.test.utils import override_settings
import yaml

from ..utils import ConfigCache

_MASTER_TOKEN = base64.b64encode(b"master:pass").decode()


def _basic(user, password):
    return "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()


_GOOD_MASTER = {"authorization": _basic("master", "pass")}


class ConfigIdHeaderTests(SimpleTestCase):
    """Test X-Apprise-Config-ID as an alternative to URL-based keys."""

    def tearDown(self):
        for key in (
            "header_get_key",
            "header_add_key",
            "header_del_key",
            "header_auth_key",
            "header_urls_key",
            "header_notify_key",
            "header_status_key",
            "header_reject_key",
            "header_cfg_key",
        ):
            ConfigCache.clear(key)
            ConfigCache.clear_auth(key)

    def test_get_via_header_matches_get_via_url(self):
        key = "header_get_key"
        self.client.post("/add/{}".format(key), {"urls": "json://localhost"})

        by_url = self.client.post("/get/{}".format(key))
        by_header = self.client.post("/get/", headers={"X-Apprise-Config-ID": key})

        self.assertEqual(by_url.status_code, 200)
        self.assertEqual(by_header.status_code, 200)
        self.assertEqual(by_url.content, by_header.content)

    def test_an_encoded_header_names_any_config_id(self):
        """A percent-encoded Config ID is read, and held to the same rules as a plain one."""
        key = "header_\u65e5\u672c"
        self.addCleanup(ConfigCache.clear, key)
        self.assertTrue(ConfigCache.put(key, "json://localhost", "text"))
        for header, status in (
            (quote(key), 200),
            (quote("../x", safe=""), 400),
            ("%00", 400),
            ("%20", 400),
            # Blank and hidden characters
            (quote(key + "\u3164"), 400),
            (quote(key + "\u200b"), 400),
            (quote(key + "\u00a0"), 400),
            # A line break after a Config ID that is there
            (quote(key) + "%0A", 400),
        ):
            with self.subTest(header=header):
                response = self.client.post("/get/", headers={"X-Apprise-Config-ID": header})
                self.assertEqual(response.status_code, status)

    def test_a_config_id_is_limited_in_bytes(self):
        """The longest Config ID works everywhere, and one letter more is refused everywhere."""
        # 128 bytes each, from plain letters to ones that take four bytes
        for key in ("a" * 128, "\u00e9" * 64, "\u65e5" * 42 + "ab", "\U00020bb7" * 32):
            encoded = quote(key)
            with self.subTest(key=key[:1]):
                self.addCleanup(ConfigCache.clear, key)
                self.assertEqual(self.client.post(f"/add/{encoded}", {"urls": "json://localhost"}).status_code, 200)
                self.assertEqual(self.client.post(f"/get/{encoded}").status_code, 200)
                header = {"X-Apprise-Config-ID": encoded}
                self.assertEqual(self.client.post("/get/", headers=header).status_code, 200)
                # Its QR code holds the whole of it, encoded
                url = self.client.get(f"/qr/{encoded}").json()["url"]
                self.assertTrue(url.endswith("/" + encoded))

                longer = quote(key + "a")
                for path in ("add", "get", "del", "notify", "cfg", "auth", "reminder", "json/urls"):
                    self.assertEqual(self.client.get(f"/{path}/{longer}").status_code, 404, path)
                header = {"X-Apprise-Config-ID": longer}
                self.assertEqual(self.client.post("/get/", headers=header).status_code, 400)
                # Nor can a configuration be moved to one
                moved = self.client.post(f"/move/{encoded}", dumps({"to": key + "a"}), content_type="application/json")
                self.assertEqual(moved.status_code, 400)
                moved = self.client.post(f"/move/{encoded}", {"from": key, "to": key + "a"})
                self.assertEqual(moved.status_code, 400)

    @override_settings(APPRISE_AUTH_REQUIRED=True, APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN)
    def test_examples_name_a_config_id_in_any_language(self):
        """The welcome page's examples encode the Config ID wherever they send it."""
        key = "header_\u65e5\u672c"
        self.addCleanup(ConfigCache.clear_auth, key)
        self.assertTrue(ConfigCache.set_auth(key, "alice", "secret"))
        self.client.post(
            "/login", {"username": "alice", "password": "secret", "key": key}, headers={"accept": "text/html"}
        )
        content = self.client.get("/", headers={"accept": "text/html"}).content.decode()
        self.assertIn('add_header("X-Apprise-Config-ID", "<em>{}</em>")'.format(quote(key)), content)
        self.assertIn("/notify/<em>{}</em>".format(quote(key)), content)
        self.assertNotIn("testserver/notify/<em>{}</em>".format(key), content)

    def test_add_via_header(self):
        key = "header_add_key"
        self.assertIsNone(ConfigCache.get(key)[0])

        response = self.client.post(
            "/add/",
            {"urls": "json://localhost"},
            headers={"X-Apprise-Config-ID": key},
        )
        self.assertEqual(response.status_code, 200)
        self.assertIsNotNone(ConfigCache.get(key)[0])

    def test_del_via_header(self):
        key = "header_del_key"
        self.client.post("/add/{}".format(key), {"urls": "json://localhost"})
        self.assertIsNotNone(ConfigCache.get(key)[0])

        response = self.client.post("/del/", headers={"X-Apprise-Config-ID": key})
        self.assertEqual(response.status_code, 204)
        self.assertIsNone(ConfigCache.get(key)[0])

    @override_settings(APPRISE_AUTH_REQUIRED=True, APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN)
    def test_auth_via_header(self):
        key = "header_auth_key"
        # Header-based first locks also require administrator credentials.
        response = self.client.post(
            "/auth/",
            data=dumps({"username": "alice", "password": "secret"}),
            content_type="application/json",
            headers={"X-Apprise-Config-ID": key, **_GOOD_MASTER},
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(ConfigCache.verify_auth(key, "alice", "secret"))

        response = self.client.delete(
            "/auth/",
            headers={"X-Apprise-Config-ID": key, "authorization": _basic("alice", "secret")},
        )
        self.assertEqual(response.status_code, 403)
        self.assertTrue(ConfigCache.has_auth(key))

        response = self.client.delete(
            "/auth/",
            headers={"X-Apprise-Config-ID": key, **_GOOD_MASTER},
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(ConfigCache.has_auth(key))

    def test_json_urls_via_header(self):
        key = "header_urls_key"
        self.client.post("/add/{}".format(key), {"urls": "json://localhost"})

        response = self.client.get("/json/urls/", headers={"X-Apprise-Config-ID": key})
        self.assertEqual(response.status_code, 200)

        # The header form follows the same configuration lock as the URL form.
        with override_settings(APPRISE_CONFIG_LOCK=True):
            response = self.client.get("/json/urls/", headers={"X-Apprise-Config-ID": key})
            self.assertEqual(response.status_code, 403)

    def test_status_via_header_matches_status_via_url(self):
        key = "header_status_key"
        by_url = self.client.get("/status/{}".format(key), **{"HTTP_ACCEPT": "application/json"})
        by_header = self.client.get(
            "/status", headers={"X-Apprise-Config-ID": key}, **{"HTTP_ACCEPT": "application/json"}
        )
        self.assertEqual(by_url.status_code, by_header.status_code)
        self.assertEqual(loads(by_url.content).keys(), loads(by_header.content).keys())

    @override_settings(APPRISE_AUTH_REQUIRED=True, APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN)
    def test_status_header_enforces_per_key_auth(self):
        key = "header_status_key"
        self.client.post(
            "/auth/{}".format(key),
            data=dumps({"username": "alice", "password": "secret"}),
            content_type="application/json",
            headers=_GOOD_MASTER,
        )

        denied = self.client.get("/status", headers={"X-Apprise-Config-ID": key})
        self.assertEqual(denied.status_code, 401)

        allowed = self.client.get(
            "/status",
            headers={"X-Apprise-Config-ID": key, "authorization": _basic("alice", "secret")},
        )
        self.assertEqual(allowed.status_code, 200)

    @override_settings(APPRISE_AUTH_REQUIRED=True, APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN)
    def test_details_header_enforces_per_key_auth(self):
        """/details has no key in its URL at all -- the header is the only way in."""
        key = "header_details_key"
        self.client.post(
            "/auth/{}".format(key),
            data=dumps({"username": "alice", "password": "secret"}),
            content_type="application/json",
            headers=_GOOD_MASTER,
        )

        no_creds = self.client.get("/details", headers={"X-Apprise-Config-ID": key})
        self.assertEqual(no_creds.status_code, 401)

        wrong_creds = self.client.get(
            "/details",
            headers={"X-Apprise-Config-ID": key, "authorization": _basic("alice", "wrong")},
        )
        self.assertEqual(wrong_creds.status_code, 401)

        allowed = self.client.get(
            "/details",
            headers={"X-Apprise-Config-ID": key, "authorization": _basic("alice", "secret")},
            **{"HTTP_ACCEPT": "application/json"},
        )
        self.assertEqual(allowed.status_code, 200)
        self.assertIn("schemas", loads(allowed.content))

    @override_settings(APPRISE_AUTH_REQUIRED=True, APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN)
    def test_details_follows_the_same_rules_as_resolve(self):
        """On a public or disabled configuration, only the administrator may use /details."""
        key = "header_details_rules"
        self.client.post(
            "/auth/{}".format(key),
            data=dumps({"username": "alice", "password": "secret"}),
            content_type="application/json",
            headers=_GOOD_MASTER,
        )
        alice = {"X-Apprise-Config-ID": key, "authorization": _basic("alice", "secret")}
        master = {"X-Apprise-Config-ID": key, **_GOOD_MASTER}
        for access, expected in (("locked", 200), ("public", 403), ("disabled", 403)):
            self.assertTrue(ConfigCache.set_access(key, access))
            response = self.client.get("/details", headers=alice, **{"HTTP_ACCEPT": "application/json"})
            self.assertEqual(response.status_code, expected, access)
            response = self.client.get("/details", headers=master, **{"HTTP_ACCEPT": "application/json"})
            self.assertEqual(response.status_code, 200, access)
        ConfigCache.clear_auth(key)

    @override_settings(APPRISE_AUTH_REQUIRED=True, APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN)
    def test_details_header_still_accepts_master_credentials(self):
        response = self.client.get(
            "/details",
            headers={"X-Apprise-Config-ID": "any-key", **_GOOD_MASTER},
            **{"HTTP_ACCEPT": "application/json"},
        )
        self.assertEqual(response.status_code, 200)

    @override_settings(APPRISE_AUTH_REQUIRED=True, APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN)
    def test_details_with_invalid_header_is_rejected(self):
        response = self.client.get(
            "/details",
            headers={"X-Apprise-Config-ID": "not a valid key!!", **_GOOD_MASTER},
        )
        self.assertEqual(response.status_code, 400)

    def test_details_without_header_is_unaffected(self):
        """A keyless /details request behaves exactly as before this feature existed."""
        response = self.client.get("/details", **{"HTTP_ACCEPT": "application/json"})
        self.assertEqual(response.status_code, 200)
        self.assertIn("schemas", loads(response.content))

    def test_status_without_header_is_unaffected(self):
        """A keyless status request remains unchanged."""
        response = self.client.get("/status")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"OK")

    def test_status_reports_admin_privilege_when_auth_disabled(self):
        """No global token configured means every caller is unrestricted."""
        response = self.client.get("/status", **{"HTTP_ACCEPT": "application/json"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(loads(response.content)["privilege"], "admin")

    @override_settings(APPRISE_AUTH_REQUIRED=True, APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN)
    def test_status_reports_admin_and_user_privilege(self):
        key = "header_status_key"
        self.client.post(
            "/auth/{}".format(key),
            data=dumps({"username": "alice", "password": "secret"}),
            content_type="application/json",
            headers=_GOOD_MASTER,
        )

        admin = self.client.get(
            "/status",
            headers={"X-Apprise-Config-ID": key, **_GOOD_MASTER},
            **{"HTTP_ACCEPT": "application/json"},
        )
        self.assertEqual(admin.status_code, 200)
        self.assertEqual(loads(admin.content)["privilege"], "admin")

        user = self.client.get(
            "/status",
            headers={"X-Apprise-Config-ID": key, "authorization": _basic("alice", "secret")},
            **{"HTTP_ACCEPT": "application/json"},
        )
        self.assertEqual(user.status_code, 200)
        self.assertEqual(loads(user.content)["privilege"], "user")

    @staticmethod
    def _asset_spy_class():
        """Build an AppriseAsset that ignores unsupported test arguments."""
        real_asset_cls = apprise.AppriseAsset

        class SpyAsset(real_asset_cls):
            def __init__(self, **kwargs):
                safe_kwargs = {k: v for k, v in kwargs.items() if hasattr(real_asset_cls, k)}
                super().__init__(**safe_kwargs)

        return SpyAsset

    @mock.patch("apprise.Apprise.notify")
    def test_notify_header_with_explicit_urls_remains_stateless(self, mock_notify):
        key = "header_notify_key"
        self.client.post("/add/{}".format(key), {"urls": "json://localhost"})

        # Without authentication, the optional header does not replace the
        # stateless payload with the saved configuration.
        with mock.patch("apprise.AppriseAsset", self._asset_spy_class()):
            response = self.client.post(
                "/notify",
                {"urls": "json://remote-target", "body": "hello"},
                headers={"X-Apprise-Config-ID": key},
            )
        self.assertEqual(response.status_code, 200)
        mock_notify.assert_called_once()

    @mock.patch("apprise.Apprise.notify")
    def test_notify_header_without_urls_preserves_v2_stateful_route(self, mock_notify):
        """The v2 client header still selects its saved configuration."""
        key = "header_notify_key"
        self.client.post("/add/{}".format(key), {"urls": "json://localhost"})

        with mock.patch("apprise.AppriseAsset", self._asset_spy_class()):
            response = self.client.post(
                "/notify",
                {"body": "hello"},
                headers={"X-Apprise-Config-ID": key},
            )

        self.assertEqual(response.status_code, 200)
        mock_notify.assert_called_once()

    @mock.patch("apprise.Apprise.notify")
    def test_notify_without_header_stays_stateless(self, mock_notify):
        """Without the header, /notify remains stateless."""
        with mock.patch("apprise.AppriseAsset", self._asset_spy_class()):
            response = self.client.post("/notify", {"urls": "json://localhost", "body": "hello"})
        self.assertEqual(response.status_code, 200)
        mock_notify.assert_called_once()

    def test_bare_route_without_key_is_rejected(self):
        for path in ("/get/", "/add/", "/del/"):
            self.assertEqual(self.client.post(path).status_code, 400, msg=path)
        self.assertEqual(self.client.get("/json/urls/").status_code, 400, msg="/json/urls/")

    def test_invalid_header_is_rejected(self):
        response = self.client.post("/get/", headers={"X-Apprise-Config-ID": "not a valid key!!"})
        self.assertEqual(response.status_code, 400)

    @mock.patch("apprise.Apprise.notify")
    def test_invalid_notify_header_is_rejected(self, mock_notify):
        """An invalid authorization scope must not be silently ignored."""
        response = self.client.post(
            "/notify",
            {"body": "hello"},
            headers={"X-Apprise-Config-ID": "not a valid key!!"},
        )
        self.assertEqual(response.status_code, 400)
        mock_notify.assert_not_called()

    @override_settings(APPRISE_STATEFUL_MODE="simple")
    def test_path_traversal_header_is_rejected(self):
        """Reject unsafe header keys before SIMPLE mode uses them as filenames."""
        malicious = "../../../../tmp/apprise-traversal-poc"
        response = self.client.post(
            "/add/",
            {"urls": "json://localhost"},
            headers={"X-Apprise-Config-ID": malicious},
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(os.path.exists("/tmp/apprise-traversal-poc.cfg"))
        self.assertFalse(os.path.exists("/tmp/apprise-traversal-poc.yml"))

    def test_header_takes_precedence_over_url_key(self):
        """The header key wins when the URL also supplies a key."""
        url_key = "header_get_key"
        header_key = "header_status_key"
        self.client.post("/add/{}".format(url_key), {"urls": "json://localhost"})
        self.client.post("/add/{}".format(header_key), {"urls": "json://example.com"})

        response = self.client.post(
            "/get/{}".format(url_key),
            headers={"X-Apprise-Config-ID": header_key},
        )
        self.assertEqual(response.status_code, 200)
        # Confirms it read header_key's config, not url_key's.
        self.assertIn("example.com", response.content.decode())
        self.assertNotIn("localhost", response.content.decode())

    def test_an_attachment_preview_uses_the_header_key(self):
        """It is previewed for the header's configuration, not the one in the URL."""
        self.client.post("/add/header_get_key", {"urls": "json://localhost"})
        for url_key, header_key, status in (
            ("header_get_key", "header_status_key", 404),
            # Found, so only its empty body is refused
            ("header_status_key", "header_get_key", 400),
        ):
            with self.subTest(header_key=header_key):
                response = self.client.post(
                    f"/attach/{url_key}",
                    "",
                    content_type="application/json",
                    headers={"X-Apprise-Config-ID": header_key},
                )
                self.assertEqual(response.status_code, status)

    def test_invalid_header_does_not_fall_back_to_url_key(self):
        """An invalid header is rejected even when the URL key is valid."""
        url_key = "header_reject_key"
        self.client.post("/add/{}".format(url_key), {"urls": "json://localhost"})

        response = self.client.post(
            "/get/{}".format(url_key),
            headers={"X-Apprise-Config-ID": "../../etc/passwd"},
        )
        self.assertEqual(response.status_code, 400)

    @override_settings(
        APPRISE_AUTH_REQUIRED=True, APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN, APPRISE_REMINDER_ENABLED=True
    )
    def test_every_keyed_operation_documents_the_header(self):
        """Each one in swagger.yaml lists the header and its 400, and the server gives that 400."""
        with open(os.path.join(settings.BASE_DIR, "..", "swagger.yaml"), encoding="utf-8") as spec:
            paths = yaml.safe_load(spec)["paths"]

        headers = {**_GOOD_MASTER, "X-Apprise-Config-ID": "bad key"}
        keyed = [(path, method) for path in paths if "{key}" in path for method in paths[path]]
        self.assertTrue(keyed)
        for path, method in keyed:
            with self.subTest(path=path, method=method):
                operation = paths[path][method]
                names = [entry.get("$ref", "").rpartition("/")[2] for entry in operation["parameters"]]
                self.assertIn("ConfigIdHeader", names)
                self.assertIn("400", operation["responses"])
                url = path.format(key="header_reject_key", id="0" * 32)
                response = self.client.generic(
                    method.upper(), url, "{}", content_type="application/json", headers=headers
                )
                self.assertEqual(response.status_code, 400)
                self.assertIn("X-Apprise-Config-ID", response.content.decode())

    def test_a_blank_character_in_the_header_is_refused(self):
        """Only the spaces and tabs HTTP allows are removed, and nothing falls back to the URL key."""
        key = "header_blank_key"
        self.client.post("/add/{}".format(key), {"urls": "json://localhost"})
        for blank in ("\u00a0", "\u0085", "\u00a0{}".format(key), "{}\u00a0".format(key)):
            with self.subTest(blank=blank):
                headers = {"X-Apprise-Config-ID": blank}
                self.assertEqual(self.client.post("/get/{}".format(key), headers=headers).status_code, 400)
                self.assertEqual(self.client.get("/status", headers=headers).status_code, 400)
                self.assertEqual(self.client.post("/notify", {"body": "x"}, headers=headers).status_code, 400)

        response = self.client.post("/get/", headers={"X-Apprise-Config-ID": " \t{} ".format(key)})
        self.assertEqual(response.status_code, 200)

    @override_settings(APPRISE_AUTH_REQUIRED=True, APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN)
    def test_cfg_header_controls_auth(self):
        """The header key controls configuration-page access and content."""
        url_key, header_key = "header_reject_key", "header_cfg_key"
        self.client.post(
            "/auth/{}".format(header_key),
            data=dumps({"username": "alice", "password": "secret"}),
            content_type="application/json",
            headers=_GOOD_MASTER,
        )

        # The protected header key takes precedence over the unlocked URL key.
        denied = self.client.get(
            "/cfg/{}".format(url_key),
            headers={"X-Apprise-Config-ID": header_key},
        )
        self.assertEqual(denied.status_code, 401)

        allowed = self.client.get(
            "/cfg/{}".format(url_key),
            headers={"X-Apprise-Config-ID": header_key, "authorization": _basic("alice", "secret")},
        )
        self.assertEqual(allowed.status_code, 200)
        self.assertIn(header_key, allowed.content.decode())

    @override_settings(APPRISE_AUTH_REQUIRED=True, APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN)
    def test_an_editor_opened_by_header_is_the_one_remembered(self):
        """Opening the current configuration afterwards shows the same one; a refused one changes nothing."""
        url_key, header_key = "header_reject_key", "header_cfg_key"
        self.client.post("/login", {"username": "master", "password": "pass"}, headers={"accept": "text/html"})
        for page in ("cfg", "auth"):
            for header, status in ((header_key, 200), ("bad key", 400)):
                with self.subTest(page=page, header=header):
                    # Another one was open before
                    self.client.cookies["key"] = "header_get_key"
                    remembered = header_key if status == 200 else "header_get_key"
                    headers = {"accept": "text/html", "X-Apprise-Config-ID": header}
                    opened = self.client.get(f"/{page}/{url_key}", headers=headers)
                    self.assertEqual(opened.status_code, status)
                    self.assertEqual(opened.cookies["key"].value, remembered)
                    current = self.client.get(f"/{page}/@", headers={"accept": "text/html"})
                    self.assertEqual(current.context["key"], remembered)

    @override_settings(APPRISE_AUTH_REQUIRED=True, APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN)
    def test_html_auth_failure_does_not_copy_header_key_into_a_url(self):
        """The confidential header contract survives browser-style failures."""
        key = "header_cfg_key"
        response = self.client.get(
            "/auth",
            headers={
                "accept": "text/html",
                "X-Apprise-Config-ID": key,
            },
        )
        self.assertEqual(response.status_code, 401)
        self.assertNotIn("Location", response)
        self.assertNotIn(key, response.content.decode())

    def test_cfg_rejects_invalid_header(self):
        """An invalid header is rejected even when the URL key is valid."""
        url_key = "header_reject_key"

        response = self.client.get(
            "/cfg/{}".format(url_key),
            headers={"X-Apprise-Config-ID": "../../etc/passwd"},
        )
        self.assertEqual(response.status_code, 400)
