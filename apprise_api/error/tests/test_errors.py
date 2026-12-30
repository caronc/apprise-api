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

from api.utils import CONFIG_KEY_MAX_LENGTH
from django.test import SimpleTestCase
from django.test.utils import override_settings
import yaml


class ErrorTests(SimpleTestCase):
    def test_accept_selects_response_format(self):
        """Error responses use Accept instead of request Content-Type."""
        for url in (
            "/_/401",
            "/_/403",
            "/_/404",
            "/_/405",
            "/_/413",
            "/_/414",
            "/_/421",
            "/_/429",
            "/_/50x",
        ):
            with self.subTest(url=url):
                response = self.client.get(
                    url,
                    CONTENT_TYPE="application/json",
                    HTTP_ACCEPT="text/html",
                )
                assert response["Content-Type"].startswith("text/html")

                response = self.client.get(url, HTTP_ACCEPT="application/json")
                assert response["Content-Type"].startswith("application/json")

                response = self.client.get(
                    url,
                    CONTENT_TYPE="application/json",
                )
                assert response["Content-Type"].startswith("application/json")

                response = self.client.get(
                    url,
                    CONTENT_TYPE="application/json",
                    HTTP_ACCEPT="*/*",
                )
                assert response["Content-Type"].startswith("application/json")

    @override_settings(APPRISE_AUTH_REQUIRED=True, APPRISE_BASIC_AUTH_TOKEN="admin-token")
    def test_auth_error_pages_bypass_authentication(self):
        """Internal error pages remain reachable while authentication is on."""
        response = self.client.get("/_/401", HTTP_ACCEPT="text/html")
        assert response.status_code == 401
        assert response["WWW-Authenticate"] == 'Basic realm="Apprise"'
        assert b"Authentication Required" in response.content

        response = self.client.get("/_/403", HTTP_ACCEPT="text/html")
        assert response.status_code == 403
        assert b"Permission Denied" in response.content

        response = self.client.get("/_/405", HTTP_ACCEPT="text/html")
        assert response.status_code == 405
        assert response["Allow"] == "GET, HEAD"
        assert b"Method Not Allowed" in response.content

        response = self.client.get("/_/413", HTTP_ACCEPT="text/html")
        assert response.status_code == 413
        assert b"Content Too Large" in response.content

        response = self.client.get("/_/414", HTTP_ACCEPT="text/html")
        assert response.status_code == 414
        assert b"URI Too Long" in response.content

        response = self.client.get("/_/429", HTTP_ACCEPT="text/html")
        assert response.status_code == 429
        assert response["Retry-After"] == "60"
        assert b"Too Many Requests" in response.content

    def test_nginx_maps_auth_error_pages(self):
        """Nginx keeps local pages while preserving Django auth responses."""
        etc_dir = Path(__file__).resolve().parents[2] / "etc"
        error_pages = (
            "error_page 401 = /_/401/;",
            "error_page 403 = /_/403/;",
            "error_page 404 = /_/404/;",
            "error_page 405 = /_/405/;",
            "error_page 413 = /_/413/;",
            "error_page 414 = /_/414/;",
            "error_page 421 = /_/421/;",
            "error_page 429 = /_/429/;",
            "error_page 500 = /_/50x/;",
            "error_page 502 503 504 /50x.html;",
        )
        qr_location = 'location ~ "^/qr(/([\\w_-]{{1,{}}}|@))?/?$"'.format(CONFIG_KEY_MAX_LENGTH)
        for filename in ("nginx.conf", "nginx-strict.conf"):
            config = (etc_dir / filename).read_text(encoding="utf-8")
            with self.subTest(filename=filename):
                for error_page in error_pages:
                    assert error_page in config
                assert "proxy_intercept_errors off;" in config
                assert "proxy_set_header X-Original-URI $request_uri;" in config
                assert "proxy_set_header X-Original-Method $request_method;" in config
                assert "location = /50x.html {" in config
                assert "root /usr/share/nginx/html/s;" in config
                assert 'location ~ "^/login/?$"' in config
                assert "limit_req_status 429;" in config
                assert 'map "$uri:$status" $apprise_access_loggable {' in config
                assert "access_log /dev/stdout combined if=$apprise_access_loggable;" in config
                assert "map $status $apprise_retry_after {" in config
                assert "proxy_hide_header Retry-After;" in config
                assert "add_header Retry-After $apprise_retry_after always;" in config
                assert config.count("access_log off;") == 1
                assert config.count('add_header Allow "GET, HEAD" always;') == 4
                assert "if ($request_method !~ ^(GET|HEAD)$)" in config
                assert "proxy_set_header X-Real-IP $remote_addr;" in config
                assert "proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;" in config
                assert 'location ~ "^/notify/?$"' in config
                assert 'location ~ "^/cfg/?$"' in config
                assert 'location ~ "^/cfg/([\\w_-]{{1,{}}}|@)/?$"'.format(CONFIG_KEY_MAX_LENGTH) in config
                assert (
                    'location ~ "^/(status(/([\\w_-]{{1,{}}}|@))?|metrics)/?$"'.format(CONFIG_KEY_MAX_LENGTH) in config
                )
                assert qr_location in config

                qr_start = config.index(qr_location)
                qr_end = config.index("# 7. Django Error Handling", qr_start)
                qr_block = config[qr_start:qr_end]
                assert "if ($request_method !~ ^(GET|HEAD)$)" in qr_block
                assert 'add_header Allow "GET, HEAD" always;' in qr_block
                assert "proxy_pass_request_body off;" in qr_block
                assert 'proxy_set_header Content-Length "";' in qr_block
                assert "proxy_buffering off;" in qr_block
                assert "proxy_hide_header Cache-Control;" in qr_block
                assert 'add_header Cache-Control "no-store" always;' in qr_block

                if filename == "nginx-strict.conf":
                    assert "limit_req zone=key_auth burst=20 nodelay;" in qr_block
                else:
                    assert "limit_req zone=key_auth" not in qr_block

        fallback = Path(__file__).resolve().parents[2] / "static" / "50x.html"
        assert fallback.is_file()
        assert "Service Temporarily Unavailable" in fallback.read_text(encoding="utf-8")
        assert "Apprise cannot process this request" in fallback.read_text(encoding="utf-8")

        strict = (etc_dir / "nginx-strict.conf").read_text(encoding="utf-8")
        regular = (etc_dir / "nginx.conf").read_text(encoding="utf-8")
        assert "limit_req_zone $auth_limit_key zone=auth:10m rate=1r/s;" in strict
        assert "limit_req_zone $binary_remote_addr zone=key_auth:10m rate=10r/s;" in strict
        assert "limit_req zone=key_auth burst=20 nodelay;" in strict
        assert "zone=auth:10m" not in regular
        assert "zone=key_auth:10m" not in regular
        assert 'location ~ "^/logout/?$"' in strict
        assert 'location ~ "^/auth(/([\\w_-]{{1,{}}}|@))?/?$"'.format(CONFIG_KEY_MAX_LENGTH) in strict
        assert "return 444;" not in strict
        assert "return 404;" in strict

        for config in (strict, regular):
            assert "status(?:/.*)?|metrics|favicon\\.ico|robots\\.txt" in config

    def test_method_rejections_include_allowed_methods(self):
        """Django supplies standards-based 405 responses for known routes."""
        for path, allowed in (
            ("/notify", "POST"),
            ("/status", "GET"),
            ("/add/test", "POST"),
            ("/qr/test", "GET"),
        ):
            with self.subTest(path=path):
                response = self.client.put(path)
                assert response.status_code == 405
                assert allowed in response["Allow"].split(", ")

    def test_swagger_exposes_mobile_qr(self):
        """The API specification documents both supported API forms."""
        swagger_path = Path(__file__).resolve().parents[3] / "swagger.yaml"
        specification = yaml.safe_load(swagger_path.read_text(encoding="utf-8"))

        for path in ("/qr/{key}", "/qr/"):
            operation = specification["paths"][path]["get"]
            assert "security" not in operation
            assert operation["responses"]["200"]["content"]["application/json"]["schema"] == {
                "$ref": "#/components/schemas/MobileQrResponse"
            }

        schema = specification["components"]["schemas"]["MobileQrResponse"]
        assert set(schema["required"]) == {"url", "uses_admin_credentials", "password_required"}

    def test_get_401(self):
        """The static authentication page includes its challenge header."""
        response = self.client.get("/_/401")
        assert response.status_code == 401
        assert response["WWW-Authenticate"] == 'Basic realm="Apprise"'

    def test_get_404(self):
        """
        Test 404
        """
        response = self.client.get("/_/404", HTTP_ACCEPT="text/html")
        assert response.status_code == 404
        assert b"could not be found on this server." in response.content

    def test_get_403(self):
        """The permission page returns the forbidden status."""
        response = self.client.get("/_/403")
        assert response.status_code == 403

    def test_get_405(self):
        """The method page preserves request details and allowed methods."""
        response = self.client.get(
            "/_/405",
            HTTP_ACCEPT="text/html",
            HTTP_X_ORIGINAL_URI="/robots.txt",
            HTTP_X_ORIGINAL_METHOD="POST",
            HTTP_X_REAL_IP="192.0.2.1",
        )
        assert response.status_code == 405
        assert response["Allow"] == "GET, HEAD"
        assert b"POST" in response.content
        assert b"/robots.txt" in response.content
        assert b"192.0.2.1" in response.content

    def test_get_421(self):
        """
        Test 421
        """
        response = self.client.get("/_/421")
        assert response.status_code == 421

    def test_get_request_size_errors(self):
        """Oversized bodies and URLs return their branded error responses."""
        response = self.client.get("/_/413", HTTP_ACCEPT="application/json")
        assert response.status_code == 413
        assert response.json() == {"error": "Content Too Large"}

        response = self.client.get("/_/414", HTTP_ACCEPT="application/json")
        assert response.status_code == 414
        assert response.json() == {"error": "URI Too Long"}

    def test_get_429(self):
        """The static rate-limit page tells clients when to retry."""
        response = self.client.get("/_/429")
        assert response.status_code == 429
        assert response["Retry-After"] == "60"
        assert response["Cache-Control"] == "no-store"

    def test_get_50x(self):
        """
        Test 50x
        """
        response = self.client.get("/_/50x", HTTP_ACCEPT="text/html")
        assert response.status_code == 500
        assert b"The server encountered an internal error" in response.content
