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

from pathlib import Path
from unittest.mock import patch

from api import urls
from core.version import __version__
from django.conf import settings
from django.test import SimpleTestCase
from django.urls import reverse
import yaml


class OpenAPITests(SimpleTestCase):
    """Check the published contract against the server."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # All checks read the same checked-in document.
        path = Path(settings.BASE_DIR).parent / "openapi.yaml"
        cls.spec = yaml.safe_load(path.read_text(encoding="utf-8"))

    def test_versions(self):
        """The specification format and server release have separate versions."""
        self.assertEqual(self.spec["openapi"], "3.2.0")
        self.assertEqual(self.spec["info"]["version"], __version__)

    def test_routes(self):
        """Check both missing and obsolete API operations."""
        # Prometheus registers its own URL outside api.urls.
        expected = {("/metrics", "get")}
        samples = {"key": "KEY", "rid": "a" * 32}
        for route in urls.urlpatterns:
            # Reverse with valid values, then put the OpenAPI names back.
            kwargs = {name: samples[name] for name in route.pattern.regex.groupindex}
            path = reverse(route.name, kwargs=kwargs).rstrip("/")
            path = path.replace(samples["key"], "{key}").replace(samples["rid"], "{id}")
            if route.default_args.get("key") == "@":
                # Reminder and resolve routes share one path parameter.
                # Browser-only routes such as /cfg/@ have separate views.
                path = path.replace("@", "{key}")
                for operation in self.spec["paths"][path].values():
                    self.assertIn({"$ref": "#/components/parameters/ConfigKeyOrCurrent"}, operation["parameters"])

            view = route.callback.view_class
            # Django supplies HEAD and OPTIONS automatically.
            for method in view.http_method_names:
                if method not in ("head", "options") and hasattr(view, method):
                    expected.add((path, method))

        documented = {
            (path.rstrip("/"), method)
            for path, item in self.spec["paths"].items()
            for method, operation in item.items()
            if isinstance(operation, dict) and "responses" in operation
        }
        self.assertEqual(documented, expected)

    def test_stream_events(self):
        """Each stream describes individual events, including terminal failures."""
        for path in ("/notify", "/notify/{key}", "/reminder/{key}/{id}/test"):
            with self.subTest(path=path):
                responses = self.spec["paths"][path]["post"]["responses"]
                stream = responses["200"]["content"]["text/event-stream"]
                self.assertEqual(stream["itemSchema"], {"$ref": "#/components/schemas/StreamEvent"})
                self.assertIn("424", responses)
                self.assertIn("503", responses)

        event = self.spec["components"]["schemas"]["StreamEvent"]
        self.assertCountEqual(event["properties"]["event"]["enum"], ["log", "result", "error"])

    def test_mobile_qr(self):
        """All QR routes inherit the server's optional authentication."""
        for path in ("/qr/{key}", "/qr/", "/qr/@"):
            operation = self.spec["paths"][path]["get"]
            self.assertNotIn("security", operation)
            self.assertEqual(operation["responses"]["200"], {"$ref": "#/components/responses/MobileQr"})

        response = self.spec["components"]["responses"]["MobileQr"]
        self.assertEqual(
            response["content"]["application/json"]["schema"], {"$ref": "#/components/schemas/MobileQrResponse"}
        )
        schema = self.spec["components"]["schemas"]["MobileQrResponse"]
        self.assertCountEqual(schema["required"], ["url", "uses_admin_credentials", "password_required"])

    def test_password_fields(self):
        """Give clients a display hint and keep passwords out of generated response models."""
        schemas = self.spec["components"]["schemas"]
        password = schemas["Password"]
        self.assertTrue(password["writeOnly"])
        self.assertEqual(password["format"], "password")
        for field in ("password", "password_confirm", "current_password"):
            self.assertEqual(schemas["AuthChangeRequest"]["properties"][field]["$ref"], "#/components/schemas/Password")

    @patch("api.views.ConfigCache.get", return_value=(None, None))
    def test_url_read_failure(self, _get):
        """A storage failure returns an error and empty lists on both routes."""
        for path in ("/json/urls/{key}", "/json/urls/"):
            with self.subTest(path=path):
                headers = {} if "{key}" in path else {"X-Apprise-Config-ID": "sample"}
                response = self.client.get(path.format(key="sample"), headers=headers)
                self.assertEqual(response.status_code, 500)
                documented = self.spec["paths"][path]["get"]["responses"]["500"]
                self.assertEqual(documented, {"$ref": "#/components/responses/UrlsReadFailed"})
                payload = response.json()
                self.assertTrue(payload["error"])
                self.assertEqual(payload["urls"], [])
                self.assertEqual(payload["tags"], [])
