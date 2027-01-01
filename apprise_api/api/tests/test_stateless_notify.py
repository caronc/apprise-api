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
import json
import os
from tempfile import TemporaryDirectory
from unittest import mock

import apprise
from django.core.exceptions import RequestDataTooBig
from django.core.files.uploadedfile import SimpleUploadedFile
from django.http import UnreadablePostError
from django.test import SimpleTestCase
from django.test.utils import override_settings
import requests

from ..forms import NotifyByUrlForm
from ..views import NOTIFY_TEMPLATE_MAX_FIELDS, build_request_asset
from .helpers import NotifyAttachmentSecurityMixin, notify_result

# Grant access to our Notification Manager Singleton
N_MGR = apprise.manager_plugins.NotificationManager()


class StatelessNotifyTests(SimpleTestCase):
    """
    Test stateless notifications
    """

    def test_stateless_notify_rejects_non_object_json(self):
        """A valid JSON value must still be an object payload."""
        response = self.client.post(
            "/notify",
            data=json.dumps(True),
            content_type="application/json",
            headers={"accept": "application/json"},
        )

        assert response.status_code == 400
        assert response.json() == {"error": "The JSON payload must be an object"}

    @mock.patch("apprise.Apprise.notify")
    def test_stateless_notify_rejects_malformed_json_fields(self, mock_notify):
        """JSON field types are validated before they reach Apprise."""
        valid = {
            "urls": "mailto://user:pass@hotmail.com",
            "body": "test notification",
        }
        malformed_fields = (
            ("body", []),
            ("title", {}),
            ("type", 42),
            ("format", False),
            ("urls", {}),
            ("urls", ["json://localhost", 42]),
        )

        for field, value in malformed_fields:
            payload = valid | {field: value}
            response = self.client.post(
                "/notify",
                data=json.dumps(payload),
                content_type="application/json",
                headers={"accept": "application/json"},
            )
            assert response.status_code == 400
            assert response.json()["field"] == field

        mock_notify.assert_not_called()

    @mock.patch("apprise.Apprise.notify")
    def test_notify_accepts_advanced_tag_expression(self, mock_notify):
        """
        Stateless notify should also respect tag filters when provided.
        """
        mock_notify.return_value = notify_result(True)

        response = self.client.post(
            "/notify",
            {
                "urls": "mailto://user:pass@hotmail.com",
                "body": "test notification",
                "tag": "family:2, 3:friends:4",
            },
        )
        assert response.status_code == 200
        assert mock_notify.call_count == 1
        assert mock_notify.call_args.kwargs["tag"] == [
            "family:2",
            "3:friends:4",
        ]

    @mock.patch("apprise.Apprise.notify")
    def test_notify_accepts_query_tag_expression(self, mock_notify):
        """
        Stateless notify should accept tag and tags query-string fallbacks.
        """
        mock_notify.return_value = notify_result(True)

        payload = {
            "urls": "mailto://user:pass@hotmail.com",
            "body": "test notification",
        }

        response = self.client.post("/notify?tag=family:2", payload)
        assert response.status_code == 200
        assert mock_notify.call_args.kwargs["tag"] == ["family:2"]

        mock_notify.reset_mock()
        response = self.client.post("/notify?tags=3:friends:4", payload)
        assert response.status_code == 200
        assert mock_notify.call_args.kwargs["tag"] == ["3:friends:4"]

    @mock.patch("apprise.Apprise.notify")
    def test_notify_accepts_tag_list_without_reparsing(self, mock_notify):
        """
        Stateless notify should pass list-form JSON tags through as-is.
        """
        mock_notify.return_value = notify_result(True)

        response = self.client.post(
            "/notify",
            data=json.dumps(
                {
                    "urls": "mailto://user:pass@hotmail.com",
                    "body": "test notification",
                    "tag": ["family", "3:friends:4"],
                }
            ),
            content_type="application/json",
        )

        assert response.status_code == 200
        assert mock_notify.call_args.kwargs["tag"] == ["family", "3:friends:4"]

    @mock.patch("apprise.Apprise.notify")
    def test_notify_rejects_invalid_tag_query_string(self, mock_notify):
        """
        Stateless notify should reject unsupported tag syntax from the query string.
        """
        response = self.client.post(
            "/notify?tag=family:",
            {
                "urls": "mailto://user:pass@hotmail.com",
                "body": "test notification",
            },
        )

        assert response.status_code == 400
        assert mock_notify.call_count == 0

    @mock.patch("apprise.Apprise.notify")
    def test_notify_rejects_non_string_tag_payload(self, mock_notify):
        """
        Stateless notify should reject tag payloads that are not strings or lists.
        """
        response = self.client.post(
            "/notify",
            data=json.dumps(
                {
                    "urls": "mailto://user:pass@hotmail.com",
                    "body": "test notification",
                    "tag": {"name": "family"},
                }
            ),
            content_type="application/json",
        )

        assert response.status_code == 400
        assert mock_notify.call_count == 0

    @override_settings(APPRISE_ASSET={"app_id": "Operations", "body_format": "html"})
    @mock.patch.object(apprise.Apprise, "notify", autospec=True)
    def test_notify_applies_asset_overrides(self, mock_notify):
        """APPRISE_ASSET_* options win over what the request asks for."""
        mock_notify.return_value = notify_result(True)

        response = self.client.post(
            "/notify",
            data=json.dumps({"urls": "json://localhost", "body": "test", "format": "markdown"}),
            content_type="application/json",
        )

        assert response.status_code == 200
        # The first argument is the Apprise object the view built.
        asset = mock_notify.call_args.args[0].asset
        assert asset.app_id == "Operations"
        assert asset.body_format == "html"

    @mock.patch("apprise.Apprise.notify")
    def test_notify(self, mock_notify):
        """
        Test sending a simple notification
        """

        # Set our return value
        mock_notify.return_value = notify_result(True)

        # Preare our form data
        form_data = {
            "urls": "mailto://user:pass@hotmail.com",
            "body": "test notifiction",
        }

        # At a minimum 'body' is requred
        form = NotifyByUrlForm(data=form_data)
        assert form.is_valid()

        # Required to prevent None from being passed into self.client.post()
        del form.cleaned_data["attachment"]
        if not form.cleaned_data.get("format") and "format" in form.cleaned_data:
            # format is optional; None cannot be encoded as POST data
            del form.cleaned_data["format"]

        response = self.client.post("/notify", form.cleaned_data)
        assert response.status_code == 200
        assert mock_notify.call_count == 1

        # Reset our count
        mock_notify.reset_mock()
        form_data = {
            "urls": "mailto://user:pass@hotmail.com",
            "body": "test notifiction",
            "format": apprise.NotifyFormat.MARKDOWN.value,
        }
        form = NotifyByUrlForm(data=form_data)
        assert form.is_valid()

        # Required to prevent None from being passed into self.client.post()
        del form.cleaned_data["attachment"]
        if not form.cleaned_data.get("format") and "format" in form.cleaned_data:
            # format is optional; None cannot be encoded as POST data
            del form.cleaned_data["format"]

        response = self.client.post("/notify", form.cleaned_data)
        assert response.status_code == 200
        assert mock_notify.call_count == 1

        # Reset our mock object
        mock_notify.reset_mock()

        # Test Headers
        for level in (
            "CRITICAL",
            "ERROR",
            "WARNING",
            "INFO",
            "DEBUG",
            "TRACE",
            "INVALID",
        ):
            form_data = {
                "urls": "mailto://user:pass@hotmail.com",
                "body": "test notifiction",
                "format": apprise.NotifyFormat.MARKDOWN.value,
            }

            attach_data = {"attachment": SimpleUploadedFile("attach.txt", b"content here", content_type="text/plain")}

            # At a minimum, just a body is required
            form = NotifyByUrlForm(form_data, attach_data)
            assert form.is_valid()

            # Prepare our header
            headers = {
                "HTTP_X-APPRISE-LOG-LEVEL": level,
            }

            # Send our notification
            response = self.client.post("/notify", form.cleaned_data, **headers)
            assert response.status_code == 200
            assert mock_notify.call_count == 1

            # Reset our mock object
            mock_notify.reset_mock()

            form_data = {
                "payload": "## test notification",
                "fmt": apprise.NotifyFormat.MARKDOWN.value,
                "extra": "mailto://user:pass@hotmail.com",
            }

            # We sent the notification successfully (use our rule mapping)
            # FORM
            response = self.client.post("/notify/?:payload=body&:fmt=format&:extra=urls", form_data)
            assert response.status_code == 200
            assert mock_notify.call_count == 1

            mock_notify.reset_mock()

            form_data = {
                "payload": "## test notification",
                "fmt": apprise.NotifyFormat.MARKDOWN.value,
                "extra": "mailto://user:pass@hotmail.com",
            }

            # We sent the notification successfully (use our rule mapping)
            # JSON
            response = self.client.post(
                "/notify/?:payload=body&:fmt=format&:extra=urls",
                json.dumps(form_data),
                content_type="application/json",
            )
            assert response.status_code == 200
            assert mock_notify.call_count == 1

            mock_notify.reset_mock()

        # Long Filename
        attach_data = {
            "attachment": SimpleUploadedFile(
                "{}.txt".format("a" * 2000),
                b"content here",
                content_type="text/plain",
            )
        }

        # At a minimum, just a body is required
        form = NotifyByUrlForm(form_data, attach_data)
        assert form.is_valid()

        if not form.cleaned_data.get("format") and "format" in form.cleaned_data:
            # format is optional; None cannot be encoded as POST data
            del form.cleaned_data["format"]

        # Send our notification
        response = self.client.post("/notify", form.cleaned_data)

        # We fail because the filename is too long
        assert response.status_code == 400
        assert mock_notify.call_count == 0

        # Reset our mock object
        mock_notify.reset_mock()

        # Test Webhooks
        with mock.patch("requests.post") as mock_post:
            # Response object
            response = mock.Mock()
            response.status_code = requests.codes.ok
            mock_post.return_value = response

            with override_settings(APPRISE_WEBHOOK_URL="http://localhost/webhook/"):
                # Preare our form data
                form_data = {
                    "urls": "mailto://user:pass@hotmail.com",
                    "body": "test notifiction",
                    "format": apprise.NotifyFormat.MARKDOWN.value,
                }

                # At a minimum, just a body is required
                form = NotifyByUrlForm(data=form_data)
                assert form.is_valid()

                # Required to prevent None from being passed into
                # self.client.post()
                del form.cleaned_data["attachment"]
                if not form.cleaned_data.get("format") and "format" in form.cleaned_data:
                    # format is optional; None cannot be encoded as POST data
                    del form.cleaned_data["format"]

                # Send our notification
                response = self.client.post("/notify", form.cleaned_data)

                # Test our results
                assert response.status_code == 200
                assert mock_notify.call_count == 1
                assert mock_post.call_count == 1

                # Reset our mock object
                mock_notify.reset_mock()

        # Reset our count
        mock_notify.reset_mock()

        form_data = {
            "urls": "mailto://user:pass@hotmail.com",
            "body": "test notifiction",
            # Invalid formats cause an error
            "format": "invalid",
        }
        form = NotifyByUrlForm(data=form_data)
        assert not form.is_valid()

        # Required to prevent None from being passed into self.client.post()
        del form.cleaned_data["attachment"]
        if not form.cleaned_data.get("format") and "format" in form.cleaned_data:
            # format is optional; None cannot be encoded as POST data
            del form.cleaned_data["format"]

        # Send our notification
        response = self.client.post("/notify", form.cleaned_data)

        # Test our results
        assert response.status_code == 200
        assert mock_notify.call_count == 1

    @mock.patch("apprise.NotifyBase.notify")
    def test_partial_notify(self, mock_notify):
        """
        Test sending multiple notifications where one fails
        """

        # Ensure we're enabled for the purpose of our testing
        N_MGR["mailto"].enabled = True

        # Set our return value; first we return a true, then we fail
        # on the second call
        mock_notify.side_effect = (True, False)

        # Preare our form data
        form_data = {
            "urls": ", ".join(
                [
                    "mailto://user:pass@hotmail.com",
                    "mailto://user:pass@gmail.com",
                ]
            ),
            "body": "test notifiction",
        }

        # At a minimum 'body' is requred
        form = NotifyByUrlForm(data=form_data)
        assert form.is_valid()

        # Required to prevent None from being passed into self.client.post()
        del form.cleaned_data["attachment"]
        if not form.cleaned_data.get("format") and "format" in form.cleaned_data:
            # format is optional; None cannot be encoded as POST data
            del form.cleaned_data["format"]

        response = self.client.post("/notify", form.cleaned_data)
        assert response.status_code == 424
        assert mock_notify.call_count == 2

        # Reset our mock object
        mock_notify.reset_mock()

        # Preare our form data
        form_data = {
            "body": "test notifiction",
            "urls": ", ".join(
                [
                    "mailto://user:pass@hotmail.com",
                    "mailto://user:pass@gmail.com",
                ]
            ),
            "attachment": "https://localhost/invalid/path/to/image.png",
        }

        # Send our notification
        response = self.client.post("/notify", form_data)
        # We fail because we couldn't retrieve our attachment
        assert response.status_code == 400
        assert mock_notify.call_count == 0

        # Reset our mock object
        mock_notify.reset_mock()

        # Preare our form data (support attach keyword)
        form_data = {
            "body": "test notifiction",
            "urls": ", ".join(
                [
                    "mailto://user:pass@hotmail.com",
                    "mailto://user:pass@gmail.com",
                ]
            ),
            "attach": "https://localhost/invalid/path/to/image.png",
        }

        # Send our notification
        response = self.client.post("/notify", form_data)
        # We fail because we couldn't retrieve our attachment
        assert response.status_code == 400
        assert mock_notify.call_count == 0

        # Reset our mock object
        mock_notify.reset_mock()

        # Preare our form data (support attachments keyword)
        form_data = {
            "body": "test notifiction",
            "urls": ", ".join(
                [
                    "mailto://user:pass@hotmail.com",
                    "mailto://user:pass@gmail.com",
                ]
            ),
            "attachments": "https://localhost/invalid/path/to/image.png",
        }

        # Send our notification
        response = self.client.post("/notify", form_data)
        # We fail because we couldn't retrieve our attachment
        assert response.status_code == 400
        assert mock_notify.call_count == 0

        # Reset our mock object
        mock_notify.reset_mock()

        # Preare our json data (and support attach keyword as alias)
        json_data = {
            "body": "test notifiction",
            "urls": ", ".join(
                [
                    "mailto://user:pass@hotmail.com",
                    "mailto://user:pass@gmail.com",
                ]
            ),
            "attach": "https://localhost/invalid/path/to/image.png",
        }

        # Same results
        response = self.client.post(
            "/notify/",
            data=json.dumps(json_data),
            content_type="application/json",
        )

        # We fail because we couldn't retrieve our attachment
        assert response.status_code == 400
        assert mock_notify.call_count == 0

        # Reset our mock object
        mock_notify.reset_mock()

        # Preare our json data (and support attachments keyword as alias)
        json_data = {
            "body": "test notifiction",
            "urls": ", ".join(
                [
                    "mailto://user:pass@hotmail.com",
                    "mailto://user:pass@gmail.com",
                ]
            ),
            "attachments": "https://localhost/invalid/path/to/image.png",
        }

        response = self.client.post(
            "/notify/",
            data=json.dumps(json_data),
            content_type="application/json",
        )

        # We fail because we couldn't retrieve our attachment
        assert response.status_code == 400
        assert mock_notify.call_count == 0

        # Reset our mock object
        mock_notify.reset_mock()

        # Test the canonical 'attachment' key directly in a JSON body (with
        # body present).  This exercises the no-op branch where the key is
        # already canonical and requires no renaming.
        json_data = {
            "body": "test notifiction",
            "urls": ", ".join(
                [
                    "mailto://user:pass@hotmail.com",
                    "mailto://user:pass@gmail.com",
                ]
            ),
            "attachment": "https://localhost/invalid/path/to/image.png",
        }

        response = self.client.post(
            "/notify/",
            data=json.dumps(json_data),
            content_type="application/json",
        )

        assert response.status_code == 400
        assert b"Bad Attachment" in response.content
        assert mock_notify.call_count == 0

        # Reset our mock object
        mock_notify.reset_mock()

        # Verify all three aliases via form-data with no body present.
        # The attachment handling must now run before the minimum-requirements
        # check so that attach-only payloads reach Bad Attachment instead of
        # "Payload lacks minimum requirements".
        _urls = ", ".join(
            [
                "mailto://user:pass@hotmail.com",
                "mailto://user:pass@gmail.com",
            ]
        )
        for _alias in ("attach", "attachment", "attachments"):
            form_data = {
                "urls": _urls,
                _alias: "https://localhost/invalid/path/to/image.png",
            }
            response = self.client.post("/notify", form_data)
            assert response.status_code == 400
            assert b"Bad Attachment" in response.content
            assert mock_notify.call_count == 0
            mock_notify.reset_mock()

        # Same coverage via JSON body (no body field) for all three aliases.
        for _alias in ("attach", "attachment", "attachments"):
            json_data = {
                "urls": _urls,
                _alias: "https://localhost/invalid/path/to/image.png",
            }
            response = self.client.post(
                "/notify/",
                data=json.dumps(json_data),
                content_type="application/json",
            )
            assert response.status_code == 400
            assert b"Bad Attachment" in response.content
            assert mock_notify.call_count == 0
            mock_notify.reset_mock()

    @override_settings(APPRISE_RECURSION_MAX=1)
    @mock.patch("apprise.Apprise.notify")
    def test_stateless_notify_recursion(self, mock_notify):
        """
        Test recursion an id header details as part of post
        """

        # Set our return value
        mock_notify.return_value = notify_result(True)

        headers = {
            "HTTP_X-APPRISE-ID": "abc123",
            "HTTP_X-APPRISE-RECURSION-COUNT": str(1),
        }

        # Preare our form data (without url specified)
        # content will fall back to default configuration
        form_data = {
            "urls": "mailto://user:pass@hotmail.com",
            "body": "test notifiction",
        }

        # Monkey Patch
        apprise.plugins.email.NotifyEmail.enabled = True

        # At a minimum 'body' is requred
        form = NotifyByUrlForm(data=form_data)
        assert form.is_valid()

        # Required to prevent None from being passed into self.client.post()
        del form.cleaned_data["attachment"]
        if not form.cleaned_data.get("format") and "format" in form.cleaned_data:
            # format is optional; None cannot be encoded as POST data
            del form.cleaned_data["format"]

        # recursion value is within correct limits
        response = self.client.post("/notify", form.cleaned_data, **headers)
        assert response.status_code == 200
        assert mock_notify.call_count == 1

        headers = {
            # Header specified but with whitespace
            "HTTP_X-APPRISE-ID": "  ",
            # No Recursion value specified
        }

        # Reset our count
        mock_notify.reset_mock()

        # Recursion limit reached
        response = self.client.post("/notify", form.cleaned_data, **headers)
        assert response.status_code == 200
        assert mock_notify.call_count == 1

        headers = {
            "HTTP_X-APPRISE-ID": "abc123",
            # Recursion Limit hit
            "HTTP_X-APPRISE-RECURSION-COUNT": str(2),
        }

        # Reset our count
        mock_notify.reset_mock()

        # Recursion limit reached
        response = self.client.post("/notify", form.cleaned_data, **headers)
        assert response.status_code == 406
        assert mock_notify.call_count == 0

        headers = {
            "HTTP_X-APPRISE-ID": "abc123",
            # Negative recursion value (bad request)
            "HTTP_X-APPRISE-RECURSION-COUNT": str(-1),
        }

        # Reset our count
        mock_notify.reset_mock()

        # invalid recursion specified
        response = self.client.post("/notify", form.cleaned_data, **headers)
        assert response.status_code == 400
        assert mock_notify.call_count == 0

        headers = {
            "HTTP_X-APPRISE-ID": "abc123",
            # Invalid recursion value (bad request)
            "HTTP_X-APPRISE-RECURSION-COUNT": "invalid",
        }

        # Reset our count
        mock_notify.reset_mock()

        # invalid recursion specified
        response = self.client.post("/notify", form.cleaned_data, **headers)
        assert response.status_code == 400
        assert mock_notify.call_count == 0

    @mock.patch("apprise.Apprise.notify", autospec=True)
    def test_notify_urls_may_not_name_server_files(self, mock_notify):
        """A caller's URLs can not name files on this server, such as a template."""
        mock_notify.return_value = notify_result(True)

        response = self.client.post("/notify", {"urls": "json://localhost", "body": "test"})
        assert response.status_code == 200

        # The Apprise object the notification was sent through allows no folder
        assert mock_notify.call_args[0][0].asset.path_filter.allow_rules == ()

    @override_settings(APPRISE_STATELESS_URLS="json://localhost")
    @mock.patch("apprise.Apprise.notify", autospec=True)
    def test_notify_default_urls_follow_the_path_rules(self, mock_notify):
        """APPRISE_STATELESS_URLS may only name files APPRISE_ALLOW_PATHS allows."""
        mock_notify.return_value = notify_result(True)

        for allowed, expected in (("", False), ("*", True)):
            with self.settings(APPRISE_ALLOW_PATHS=allowed):
                response = self.client.post("/notify", {"body": "test"})
            assert response.status_code == 200
            assert mock_notify.call_args[0][0].asset.path_filter.is_allowed(__file__) == expected

    def test_notify_default_urls_template_needs_an_allowed_folder(self):
        """A default URL's local template is refused outside the allowed folders.

        - No folder allowed, or a rejected one, refuses the URL
        - The folder holding the template lets it send
        """
        with TemporaryDirectory() as tmpdir:
            path = os.path.join(tmpdir, "template.json")
            with open(path, "w") as stream:
                stream.write("{}")

            for allowed, rejected, status, sent in (
                ("", "", 400, 0),
                ("*", tmpdir, 400, 0),
                (tmpdir, "", 200, 1),
            ):
                with (
                    self.settings(
                        APPRISE_STATELESS_URLS=f"workflows://host:443/wf/sig/?template=file://{path}",
                        APPRISE_ALLOW_PATHS=allowed,
                        APPRISE_REJECT_PATHS=rejected,
                    ),
                    mock.patch("apprise.Apprise.notify", return_value=notify_result(True)) as mock_notify,
                ):
                    response = self.client.post("/notify", {"body": "test"})
                assert response.status_code == status
                assert mock_notify.call_count == sent

    @override_settings(APPRISE_ALLOW_PATHS="*")
    @mock.patch("apprise.Apprise.notify", autospec=True)
    def test_notify_urls_may_name_server_files_when_allowed(self, mock_notify):
        """APPRISE_ALLOW_PATHS lets a caller's URLs name files on this server."""
        mock_notify.return_value = notify_result(True)

        response = self.client.post("/notify", {"urls": "json://localhost", "body": "test"})
        assert response.status_code == 200
        assert mock_notify.call_args[0][0].asset.path_filter.is_allowed(__file__)

    @override_settings(APPRISE_STATELESS_URLS="mailto://user:pass@localhost")
    @mock.patch("apprise.Apprise.notify")
    def test_notify_default_urls(self, mock_notify):
        """
        Test fallback to default URLS if none were otherwise specified
        in the post
        """

        # Set our return value
        mock_notify.return_value = notify_result(True)

        # Preare our form data (without url specified)
        # content will fall back to default configuration
        form_data = {
            "body": "test notifiction",
        }

        # At a minimum 'body' is requred
        form = NotifyByUrlForm(data=form_data)
        assert form.is_valid()

        # Required to prevent None from being passed into self.client.post()
        del form.cleaned_data["attachment"]
        if not form.cleaned_data.get("format") and "format" in form.cleaned_data:
            # format is optional; None cannot be encoded as POST data
            del form.cleaned_data["format"]

        # This still works as the environment variable kicks in
        response = self.client.post("/notify", form.cleaned_data)
        assert response.status_code == 200
        assert mock_notify.call_count == 1

    @mock.patch("apprise.Apprise.notify")
    def test_notify_with_get_parameters(self, mock_notify):
        """
        Test sending a simple notification using JSON with GET
        parameters
        """

        # Set our return value
        mock_notify.return_value = notify_result(True)

        # Preare our JSON data
        json_data = {
            "urls": "json://user@my.domain.ca",
            "body": "test notifiction",
        }

        # Send our notification as a JSON object
        response = self.client.post(
            "/notify/?title=my%20title&format=text&type=info",
            data=json.dumps(json_data),
            content_type="application/json",
        )

        # Still supported
        assert response.status_code == 200
        assert mock_notify.call_count == 1

        # Reset our count
        mock_notify.reset_mock()

        with mock.patch("json.loads") as mock_loads:
            mock_loads.side_effect = RequestDataTooBig()
            # Send our notification
            response = self.client.post(
                "/notify/?title=my%20title&format=text&type=info",
                data=json.dumps(json_data),
                content_type="application/json",
            )

            # Our notification failed
            assert response.status_code == 431
            assert mock_notify.call_count == 0

    @mock.patch("apprise.Apprise.notify")
    def test_notify_html_response_block(self, mock_notify):
        """
        Test HTML log formatting block is triggered in StatelessNotifyView
        """
        mock_notify.return_value = notify_result(True)
        form_data = {
            "urls": "json://user@localhost",
            "body": "Testing HTML block",
            "type": apprise.NotifyType.INFO.value,
        }

        headers = {
            "HTTP_Accept": "text/html",
        }

        response = self.client.post(
            "/notify",
            data=form_data,
            **headers,
        )

        assert response.status_code == 200
        assert mock_notify.call_count == 1
        assert response["Content-Type"].startswith("text/html")
        # Standard notification output is now streamed in bounded chunks.
        body = b"".join(response.streaming_content)
        assert b'<ul class="logs">' in body

    @mock.patch("apprise.Apprise.notify")
    def test_notify_by_loaded_urls_with_json(self, mock_notify):
        """
        Test sending a simple notification using JSON
        """

        # Set our return value
        mock_notify.return_value = notify_result(True)

        # Preare our JSON data without any urls
        json_data = {
            "urls": "",
            "body": "test notifiction",
            "type": apprise.NotifyType.WARNING.value,
        }

        # Send our empty notification as a JSON object
        response = self.client.post(
            "/notify",
            data=json.dumps(json_data),
            content_type="application/json",
        )

        # Nothing notified
        assert response.status_code == 400
        assert mock_notify.call_count == 0

        # Missing URLs are bad input
        response = self.client.post(
            "/notify",
            data=json.dumps(json_data),
            content_type="application/json",
            headers={"accept": "application/json"},
        )
        assert response.status_code == 400
        assert response.json() == {"error": "There was no valid URLs provided to notify"}
        assert mock_notify.call_count == 0

        # Preare our JSON data
        json_data = {
            "urls": "mailto://user:pass@yahoo.ca",
            "body": "test notifiction",
            "type": apprise.NotifyType.WARNING.value,
        }

        # Send our notification as a JSON object
        response = self.client.post(
            "/notify",
            data=json.dumps(json_data),
            content_type="application/json",
        )

        # Still supported
        assert response.status_code == 200
        assert mock_notify.call_count == 1

        # Reset our count
        mock_notify.reset_mock()

        # Test sending a garbage JSON object
        response = self.client.post(
            "/notify/",
            data="{",
            content_type="application/json",
        )

        assert response.status_code == 400
        assert mock_notify.call_count == 0

        # Test sending with an invalid content type
        response = self.client.post(
            "/notify",
            data="{}",
            content_type="application/xml",
        )

        assert response.status_code == 400
        assert mock_notify.call_count == 0

        # Test sending without any content at all
        response = self.client.post(
            "/notify/",
            data="{}",
            content_type="application/json",
        )

        assert response.status_code == 400
        assert mock_notify.call_count == 0

        # Test sending without a body
        json_data = {
            "type": apprise.NotifyType.WARNING.value,
        }

        response = self.client.post(
            "/notify",
            data=json.dumps(json_data),
            content_type="application/json",
        )

        assert response.status_code == 400
        assert mock_notify.call_count == 0

        # Reset our count
        mock_notify.reset_mock()

        # Preare our JSON data
        json_data = {
            "urls": "mailto://user:pass@yahoo.ca",
            "body": "test notifiction",
            # invalid server side format
            "format": "invalid",
        }

        # Send our notification as a JSON object
        response = self.client.post(
            "/notify",
            data=json.dumps(json_data),
            content_type="application/json",
        )

        # Still supported
        assert response.status_code == 400
        assert mock_notify.call_count == 0

    @mock.patch("apprise.plugins.custom_json.NotifyJSON.send")
    def test_notify_with_filters(self, mock_send):
        """
        Test workings of APPRISE_DENY_SERVICES and APPRISE_ALLOW_SERVICES
        """

        # An allow list turns off every other service for the whole process, so
        # turn the ones on now back on once this test is done
        self.addCleanup(N_MGR.enable_only, *N_MGR.schemas(include_disabled=False))

        # Set our return value
        mock_send.return_value = True

        # Preare our JSON data
        json_data = {
            "urls": "json://user:pass@yahoo.ca",
            "body": "test notifiction",
            "type": apprise.NotifyType.WARNING.value,
        }

        # Send our notification as a JSON object
        response = self.client.post(
            "/notify",
            data=json.dumps(json_data),
            content_type="application/json",
        )

        # Ensure we're enabled for the purpose of our testing
        N_MGR["json"].enabled = True

        # Reset Mock
        mock_send.reset_mock()

        # Send our service with the `json://` denied
        with (
            override_settings(APPRISE_ALLOW_SERVICES=""),
            override_settings(APPRISE_STATELESS_STORAGE="yes"),
            override_settings(APPRISE_DENY_SERVICES="json"),
        ):
            # Send our notification as a JSON object
            response = self.client.post(
                "/notify",
                data=json.dumps(json_data),
                content_type="application/json",
            )

            # json:// is disabled
            assert response.status_code == 400
            assert mock_send.call_count == 0

            # What actually took place behind close doors:
            assert N_MGR["json"].enabled is False

            # Reset our flag (for next test)
            N_MGR["json"].enabled = True

        # Reset Mock
        mock_send.reset_mock()

        # Send our service with the `json://` denied
        with override_settings(APPRISE_ALLOW_SERVICES=""), override_settings(APPRISE_DENY_SERVICES="invalid, syslog"):
            # Send our notification as a JSON object
            response = self.client.post(
                "/notify",
                data=json.dumps(json_data),
                content_type="application/json",
            )

            # json:// is enabled
            assert response.status_code == 200
            assert mock_send.call_count == 1

            # Verify that json was never turned off
            assert N_MGR["json"].enabled is True

        # Reset Mock
        mock_send.reset_mock()

        # Send our service with the `json://` being the only accepted type
        with override_settings(APPRISE_ALLOW_SERVICES="json"), override_settings(APPRISE_DENY_SERVICES=""):
            # Send our notification as a JSON object
            response = self.client.post(
                "/notify",
                data=json.dumps(json_data),
                content_type="application/json",
            )

            # json:// is enabled
            assert response.status_code == 200
            assert mock_send.call_count == 1

            # Verify email was never turned off
            assert N_MGR["json"].enabled is True

        # Reset Mock
        mock_send.reset_mock()

        # Send our service with the `json://` being the only accepted type
        with override_settings(APPRISE_ALLOW_SERVICES="invalid, jsons"), override_settings(APPRISE_DENY_SERVICES=""):
            # Send our notification as a JSON object
            response = self.client.post(
                "/notify",
                data=json.dumps(json_data),
                content_type="application/json",
            )

            # json:// is enabled
            assert response.status_code == 200
            assert mock_send.call_count == 1

            # Verify email was never turned off
            assert N_MGR["json"].enabled is True

        # Reset Mock
        mock_send.reset_mock()

        # Send our service with the `json://` being the only accepted type
        with override_settings(APPRISE_ALLOW_SERVICES="syslog"), override_settings(APPRISE_DENY_SERVICES=""):
            # Send our notification as a JSON object
            response = self.client.post(
                "/notify",
                data=json.dumps(json_data),
                content_type="application/json",
            )

            # json:// is disabled
            assert response.status_code == 400
            assert mock_send.call_count == 0

            # What actually took place behind close doors:
            assert N_MGR["json"].enabled is False

            # Reset our flag (for next test)
            N_MGR["json"].enabled = True

        # Reset Mock
        mock_send.reset_mock()

        # Test case where there is simply no over-rides defined
        with override_settings(APPRISE_ALLOW_SERVICES=""), override_settings(APPRISE_DENY_SERVICES=""):
            # Send our notification as a JSON object
            response = self.client.post(
                "/notify",
                data=json.dumps(json_data),
                content_type="application/json",
            )

            # json:// is disabled
            assert response.status_code == 200
            assert mock_send.call_count == 1

            # nothing was changed
            assert N_MGR["json"].enabled is True

    @mock.patch("apprise.Apprise.notify")
    def test_stateless_notify_invalid_form(self, mock_notify):
        """
        Test that posting a form with an invalid choice field causes the form
        to fail validation, leaving content empty and returning 400.
        """
        mock_notify.return_value = notify_result(True)

        # An invalid 'format' choice value makes NotifyByUrlForm invalid —
        # the form False branch is taken and we get a 400 response.
        response = self.client.post(
            "/notify",
            {"format": "invalid_format_xyz", "urls": "mailto://user:pass@yahoo.ca", "body": "test"},
        )
        assert response.status_code == 400
        assert mock_notify.call_count == 0

    @mock.patch("apprise.Apprise.notify")
    def test_stateless_notify_empty_format(self, mock_notify):
        """
        Test that a JSON payload with an explicit empty 'format' field causes
        body_format to be falsy, skipping the body_format kwarg assignment.
        """
        mock_notify.return_value = notify_result(True)

        # JSON payload with format="" — body_format is "" (falsy) so the
        # 'if body_format:' branch is not taken
        response = self.client.post(
            "/notify",
            data=json.dumps({"body": "test", "urls": "mailto://user:pass@yahoo.ca", "format": ""}),
            content_type="application/json",
        )
        assert response.status_code == 200
        assert mock_notify.call_count == 1

    @mock.patch("apprise.Apprise.notify")
    def test_stateless_notify_invalid_default_log_level(self, mock_notify):
        """
        Test that a request proceeds when the configured default log level is
        not one of the recognised values.  The level string then falls through
        every branch in the level-to-int conversion chain, covering the final
        'elif level == "TRACE"' False branch.
        """
        mock_notify.return_value = notify_result(True)

        from django.conf import settings as _settings

        bad_logging = {
            **_settings.LOGGING,
            "loggers": {
                **_settings.LOGGING["loggers"],
                "apprise": {
                    **_settings.LOGGING["loggers"]["apprise"],
                    "level": "NOTSET",
                },
            },
        }
        with override_settings(LOGGING=bad_logging):
            response = self.client.post(
                "/notify",
                data=json.dumps({"body": "test", "urls": "mailto://user:pass@yahoo.ca"}),
                content_type="application/json",
            )
        assert response.status_code == 200
        assert mock_notify.call_count == 1

    @mock.patch("apprise.Apprise.notify")
    def test_stateless_notify_subfield_mapping(self, mock_notify):
        """
        Test dot-notation subfield mapping rules at the HTTP layer (stateless).

        A missing subfield path must return 400 and not attempt to send.
        """
        mock_notify.return_value = notify_result(True)

        # Missing subfield — form POST, plain-text response → 400
        with self.assertLogs("django", level="WARNING") as _:
            response = self.client.post(
                "/notify/?:event.missing=body",
                data={"event": "not-a-dict"},
            )
        assert response.status_code == 400
        assert b"mapping failed" in response.content
        assert mock_notify.call_count == 0

        mock_notify.reset_mock()

        # Missing subfield — JSON payload → 400
        with self.assertLogs("django", level="WARNING") as _:
            response = self.client.post(
                "/notify/?:event.missing=body",
                data=json.dumps({"urls": "mailto://user:pass@yahoo.ca", "event": {"title": "hi"}}),
                content_type="application/json",
            )
        assert response.status_code == 400
        assert mock_notify.call_count == 0

        mock_notify.reset_mock()

        # Valid nested mapping — JSON payload → 200
        response = self.client.post(
            "/notify/?:event.title=body",
            data=json.dumps({"urls": "mailto://user:pass@yahoo.ca", "event": {"title": "hello"}}),
            content_type="application/json",
        )
        assert response.status_code == 200
        assert mock_notify.call_count == 1

    @mock.patch("api.views.parse_attachments", return_value=[])
    @mock.patch("apprise.Apprise.notify")
    def test_stateless_notify_form_mapping_of_attachments(self, mock_notify, mock_attach):
        """Mapping rules apply to attachment addresses in a form payload."""
        mock_notify.return_value = notify_result(True)
        form_data = {"urls": "mailto://user:pass@hotmail.com", "body": "test"}
        urls = ["https://example.com/a.png", "https://example.com/b.png"]

        for rule, extra, expected in (
            # A renamed field, keeping every value of a repeated one
            (":image=attachment", {"image": urls}, urls),
            # A field mapped to itself
            (":attachment=attachment", {"attachment": urls}, urls),
            # A fixed value
            (f":attachment={urls[0]}", {}, urls[:1]),
            # A removed field
            (":attach=", {"attach": urls[0]}, None),
            # An empty mapped field does not hide another alias
            (":image=attachment", {"image": "", "attachments": urls[0]}, urls[:1]),
            # Nor does one holding only spaces
            (":image=attachment", {"image": "  ", "attachments": urls[0]}, urls[:1]),
        ):
            mock_attach.reset_mock()
            response = self.client.post(f"/notify/?{rule}", {**form_data, **extra})
            assert response.status_code == 200
            assert mock_attach.call_args.args[0] == expected

        # Blank text hides no other alias in a JSON payload either
        for blank in ("", "  ", [""], ["  "]):
            mock_attach.reset_mock()
            response = self.client.post(
                "/notify/",
                json.dumps({**form_data, "attach": blank, "attachments": urls}),
                content_type="application/json",
            )
            assert response.status_code == 200
            assert mock_attach.call_args.args[0] == urls

        # An attachment address does not make an invalid form acceptable
        mock_attach.reset_mock()
        response = self.client.post("/notify/", {**form_data, "format": "invalid", "attach": urls[0]})
        assert response.status_code == 400
        mock_attach.assert_not_called()

    @mock.patch("apprise.Apprise.notify")
    def test_stateless_notify_refuses_invalid_attachment_entries(self, mock_notify):
        """An invalid attachment entry is refused, whether or not another alias is given."""
        payload = {"urls": "mailto://user:pass@hotmail.com", "body": "test", "attach": [None]}
        for other in ({}, {"attachments": "https://example.com/a.png"}):
            response = self.client.post("/notify/", json.dumps({**payload, **other}), content_type="application/json")
            assert response.status_code == 400
        mock_notify.assert_not_called()

    @mock.patch("apprise.Apprise.notify")
    def test_stateless_notify_refuses_attachments_of_the_wrong_type(self, mock_notify):
        """A number or true is no attachment, so it is refused rather than ignored."""
        for name in ("attach", "attachment", "attachments"):
            for value in (True, 5, 1.5):
                payload = {"urls": "json://localhost", "body": "test", name: value}
                response = self.client.post("/notify/", json.dumps(payload), content_type="application/json")
                assert response.status_code == 400
        mock_notify.assert_not_called()

    @mock.patch("apprise.Apprise.notify")
    def test_stateless_notify_accepts_false_as_no_attachment(self, mock_notify):
        """False, 0 and null ask for no attachment, so the notification is still sent."""
        mock_notify.return_value = notify_result(True)
        for name in ("attach", "attachment", "attachments"):
            for value in (False, 0, None):
                mock_notify.reset_mock()
                payload = {"urls": "json://localhost", "body": "test", name: value}
                response = self.client.post("/notify/", json.dumps(payload), content_type="application/json")
                assert response.status_code == 200
                assert mock_notify.call_count == 1

    @mock.patch("apprise.Apprise.notify")
    def test_stateless_notify_ignores_blank_attachments(self, mock_notify):
        """Blank attachment text is ignored under every name, even with attachments turned off."""
        mock_notify.return_value = notify_result(True)
        with override_settings(APPRISE_ATTACH_SIZE=0):
            for name in ("attach", "attachment", "attachments"):
                for blank in ("  ", ["", "  "]):
                    payload = {"urls": "json://localhost", "body": "test", name: blank}
                    response = self.client.post("/notify/", json.dumps(payload), content_type="application/json")
                    assert response.status_code == 200

    @mock.patch("apprise.Apprise.notify")
    def test_notify_streams_logs_and_result(self, mock_notify):
        """Stateless notifications can stream progress and results live."""
        fake_service = type("FakeService", (), {"service_name": "JSON"})()

        def fake_notify(*args, **kwargs):
            log_callback = kwargs["log_callback"]
            log_callback(
                apprise.NotifyLogEntry(level="INFO", message="Sent JSON POST notification."),
                fake_service,
            )
            return notify_result(True)

        mock_notify.side_effect = fake_notify

        response = self.client.post(
            "/notify",
            {"urls": "mailto://user:pass@yahoo.ca", "body": "hello"},
            HTTP_ACCEPT="text/event-stream",
        )
        assert response.status_code == 200
        assert response["Content-Type"] == "text/event-stream"

        body = b"".join(response.streaming_content).decode("utf-8")
        assert "event: log" in body
        assert "Sent JSON POST notification." in body
        assert "event: result" in body
        assert '"status": "SUCCESS"' in body
        assert "yahoo.ca" not in body

    @mock.patch("api.views.send_webhook")
    @mock.patch("apprise.Apprise.notify")
    def test_notify_stream_sends_webhook(self, mock_notify, mock_webhook):
        """Stateless streams send their completion webhook."""
        mock_notify.return_value = notify_result(True)
        payload = {}

        # Consume the bounded webhook while its result storage is still open.
        mock_webhook.side_effect = lambda chunks: payload.update(json.loads("".join(chunks)))

        with override_settings(APPRISE_WEBHOOK_URL="https://localhost/webhook"):
            response = self.client.post(
                "/notify",
                {"urls": "mailto://user:pass@yahoo.ca", "body": "hello"},
                HTTP_ACCEPT="text/event-stream",
            )
            b"".join(response.streaming_content)

        mock_webhook.assert_called_once()
        assert payload["status"] == 0
        assert isinstance(payload["output"], list)

    @mock.patch("apprise.Apprise.notify")
    def test_notify_stream_skips_gzip(self, mock_notify):
        """Stateless event streams remain uncompressed for live delivery."""
        fake_service = type("FakeService", (), {"service_name": "JSON"})()

        def fake_notify(*args, **kwargs):
            kwargs["log_callback"](
                apprise.NotifyLogEntry(level="INFO", message="Sent JSON POST notification."),
                fake_service,
            )
            return notify_result(True)

        mock_notify.side_effect = fake_notify

        response = self.client.post(
            "/notify?stream=yes",
            {"urls": "mailto://user:pass@yahoo.ca", "body": "hello"},
            HTTP_ACCEPT_ENCODING="gzip, deflate",
        )
        assert response.status_code == 200
        assert response["Content-Encoding"] == "identity"

        body = b"".join(response.streaming_content).decode("utf-8")
        assert "event: log" in body
        assert "event: result" in body

    @mock.patch("apprise.Apprise.notify")
    def test_disabled_mode_denies_notify(self, mock_notify):
        """Disabled stateless mode rejects /notify requests."""
        with override_settings(APPRISE_STATELESS_MODE="disabled"):
            response = self.client.post(
                "/notify",
                {"urls": "mailto://user:pass@hotmail.com", "body": "test notification"},
            )
            assert response.status_code == 403
            mock_notify.assert_not_called()

            # JSON response shape matches every other access-control denial
            response = self.client.post(
                "/notify",
                data=json.dumps({"urls": "mailto://user:pass@hotmail.com", "body": "test notification"}),
                content_type="application/json",
            )
            assert response.status_code == 403
            content = json.loads(response.content)
            assert "error" in content
            mock_notify.assert_not_called()


class StatelessAttachmentSecurityTests(NotifyAttachmentSecurityMixin, SimpleTestCase):
    """Check unsafe attachments on stateless notifications."""

    def post_attachment(self, payload, as_json=False):
        """Submit an attachment to the stateless notification endpoint."""
        content = {
            "urls": "mailto://user:pass@hotmail.com",
            "body": "test notification",
            "attach": payload,
        }
        if as_json:
            return self.client.post(
                "/notify/",
                data=json.dumps(content),
                content_type="application/json",
            )

        return self.client.post("/notify", content)


@override_settings(APPRISE_STATELESS_URLS="json://localhost")
@mock.patch("api.views.build_request_asset", wraps=build_request_asset)
@mock.patch("apprise.Apprise.notify")
class SimpleNotifyInputTests(SimpleTestCase):
    """Check raw message bodies, X-Apprise-* headers and field precedence."""

    def post_text(self, body, content_type="text/plain", path="/notify", headers=None):
        """Post a raw message body to the stateless endpoint."""
        return self.client.post(path, data=body, content_type=content_type, headers=headers or {})

    @staticmethod
    def body_format(mock_asset):
        """Return the input format handed to the Apprise asset."""
        return mock_asset.call_args.kwargs.get("body_format")

    def test_plain_text_body(self, mock_notify, mock_asset):
        """A text/plain body is sent as-is with the usual defaults."""
        mock_notify.return_value = notify_result(True)

        response = self.post_text("Deployment completed")

        assert response.status_code == 200
        assert mock_notify.call_args.args == ("Deployment completed",)
        assert mock_notify.call_args.kwargs["title"] == ""
        assert mock_notify.call_args.kwargs["notify_type"] == apprise.NotifyType.INFO.value
        assert mock_notify.call_args.kwargs["tag"] == "all"
        assert self.body_format(mock_asset) == apprise.NotifyFormat.TEXT.value

    def test_media_type_sets_the_format(self, mock_notify, mock_asset):
        """HTML and Markdown bodies are sent in their own format."""
        mock_notify.return_value = notify_result(True)

        for content_type, body_format in (
            ("text/html", apprise.NotifyFormat.HTML.value),
            ("text/markdown", apprise.NotifyFormat.MARKDOWN.value),
        ):
            response = self.post_text("**done**", content_type=content_type)
            assert response.status_code == 200
            assert self.body_format(mock_asset) == body_format

    def test_format_query_overrides_media_type(self, mock_notify, mock_asset):
        """?format= wins over the format implied by the content type."""
        mock_notify.return_value = notify_result(True)

        response = self.post_text("# done", path="/notify?format=markdown")

        assert response.status_code == 200
        assert self.body_format(mock_asset) == apprise.NotifyFormat.MARKDOWN.value

    def test_notification_headers(self, mock_notify, mock_asset):
        """X-Apprise-Title, X-Apprise-Type and X-Apprise-Tag fill the message."""
        mock_notify.return_value = notify_result(True)

        response = self.post_text(
            "Deployment completed",
            headers={
                "X-Apprise-Title": "Deployment Status",
                "X-Apprise-Type": "success",
                "X-Apprise-Tag": "devops",
            },
        )

        assert response.status_code == 200
        assert mock_notify.call_args.kwargs["title"] == "Deployment Status"
        assert mock_notify.call_args.kwargs["notify_type"] == "success"
        assert mock_notify.call_args.kwargs["tag"] == ["devops"]

    def test_utf8_header_text_is_decoded(self, mock_notify, mock_asset):
        """A UTF-8 title that arrives as Latin-1 is read correctly."""
        mock_notify.return_value = notify_result(True)

        response = self.post_text(
            "fini",
            headers={"X-Apprise-Title": "Déploiement".encode().decode("latin-1")},
        )

        assert response.status_code == 200
        assert mock_notify.call_args.kwargs["title"] == "Déploiement"

    def test_plain_text_query_fields(self, mock_notify, mock_asset):
        """?title=, ?type= and ?tag= work with a raw body."""
        mock_notify.return_value = notify_result(True)

        response = self.post_text("Database connection lost", path="/notify?type=warning&tag=ops&title=DB")

        assert response.status_code == 200
        assert mock_notify.call_args.kwargs["title"] == "DB"
        assert mock_notify.call_args.kwargs["notify_type"] == "warning"
        assert mock_notify.call_args.kwargs["tag"] == ["ops"]

    def test_headers_win_over_query_string(self, mock_notify, mock_asset):
        """A header value is used instead of the same query string field."""
        mock_notify.return_value = notify_result(True)

        response = self.post_text(
            "done",
            path="/notify?title=query&type=failure&tag=query",
            headers={"X-Apprise-Title": "header", "X-Apprise-Type": "success", "X-Apprise-Tag": "header"},
        )

        assert response.status_code == 200
        assert mock_notify.call_args.kwargs["title"] == "header"
        assert mock_notify.call_args.kwargs["notify_type"] == "success"
        assert mock_notify.call_args.kwargs["tag"] == ["header"]

    def test_payload_wins_over_headers(self, mock_notify, mock_asset):
        """JSON and form fields are kept when headers name the same field."""
        mock_notify.return_value = notify_result(True)
        headers = {"X-Apprise-Title": "header", "X-Apprise-Type": "failure", "X-Apprise-Tag": "header"}
        payload = {"body": "done", "title": "payload", "type": "success", "tags": "payload"}

        for response in (
            self.client.post("/notify", data=json.dumps(payload), content_type="application/json", headers=headers),
            self.client.post("/notify", payload, headers=headers),
        ):
            assert response.status_code == 200
            assert mock_notify.call_args.kwargs["title"] == "payload"
            assert mock_notify.call_args.kwargs["notify_type"] == "success"
            assert mock_notify.call_args.kwargs["tag"] == ["payload"]

    def test_headers_fill_payload_fields(self, mock_notify, mock_asset):
        """Headers supply fields a JSON or form payload left out."""
        mock_notify.return_value = notify_result(True)
        headers = {"X-Apprise-Title": "header", "X-Apprise-Type": "warning"}

        for response in (
            self.client.post(
                "/notify", data=json.dumps({"body": "done"}), content_type="application/json", headers=headers
            ),
            self.client.post("/notify", {"body": "done"}, headers=headers),
        ):
            assert response.status_code == 200
            assert mock_notify.call_args.kwargs["title"] == "header"
            assert mock_notify.call_args.kwargs["notify_type"] == "warning"

    def test_form_uses_query_type(self, mock_notify, mock_asset):
        """A form post without a type picks up ?type=."""
        mock_notify.return_value = notify_result(True)

        response = self.client.post("/notify?type=warning", {"body": "done"})

        assert response.status_code == 200
        assert mock_notify.call_args.kwargs["notify_type"] == "warning"

    def test_template_header_sets_values(self, mock_notify, mock_asset):
        """X-Apprise-Template supplies URL-encoded template values."""
        mock_notify.return_value = notify_result(True)

        response = self.post_text("done", headers={"X-Apprise-Template": "room=ops&token=a%26b"})

        assert response.status_code == 200
        assert mock_notify.call_args.kwargs["template"] == {"room": "ops", "token": "a&b"}

    def test_template_payload_wins_over_header(self, mock_notify, mock_asset):
        """Template values in the payload replace the header values."""
        mock_notify.return_value = notify_result(True)

        response = self.client.post(
            "/notify",
            data=json.dumps({"body": "done", "template": {"room": "payload"}}),
            content_type="application/json",
            headers={"X-Apprise-Template": "room=header&token=abc"},
        )

        assert response.status_code == 200
        assert mock_notify.call_args.kwargs["template"] == {"room": "payload"}

    def test_invalid_template_header(self, mock_notify, mock_asset):
        """Malformed, duplicated or invalid template names return 400."""
        for value in (
            "room",
            "room=a&room=b",
            "bad name=x",
            "room=%ZZ",
            "room=a%2",
            "room=%FF",
        ):
            response = self.post_text("done", headers={"X-Apprise-Template": value, "Accept": "application/json"})
            assert response.status_code == 400
            assert response.json() == {"error": "The X-Apprise-Template header is invalid", "field": "template"}

        mock_notify.assert_not_called()

    def test_template_header_field_limit(self, mock_notify, mock_asset):
        """An excessive number of template fields returns 400."""
        value = "&".join(f"field{index}=x" for index in range(NOTIFY_TEMPLATE_MAX_FIELDS + 1))

        response = self.post_text("done", headers={"X-Apprise-Template": value, "Accept": "application/json"})

        assert response.status_code == 400
        assert response.json() == {"error": "The X-Apprise-Template header is invalid", "field": "template"}
        mock_notify.assert_not_called()

    def test_invalid_type_header(self, mock_notify, mock_asset):
        """An unknown X-Apprise-Type value fails like an unknown type field."""
        response = self.post_text("done", headers={"X-Apprise-Type": "bogus"})

        assert response.status_code == 400
        mock_notify.assert_not_called()

    def test_body_charset(self, mock_notify, mock_asset):
        """The charset named in the content type decodes the body."""
        mock_notify.return_value = notify_result(True)

        response = self.post_text("Déploiement", content_type="text/plain; charset=latin-1")

        assert response.status_code == 200
        assert mock_notify.call_args.args == ("Déploiement",)

    def test_undecodable_body(self, mock_notify, mock_asset):
        """Bytes that do not match the charset return 400."""
        response = self.post_text(b"\xff\xfe", headers={"Accept": "application/json"})

        assert response.status_code == 400
        assert response.json() == {"error": "The message body could not be decoded"}
        mock_notify.assert_not_called()

    def test_empty_plain_text_body(self, mock_notify, mock_asset):
        """A raw post still needs a message."""
        response = self.post_text("")

        assert response.status_code == 400
        mock_notify.assert_not_called()

    @override_settings(APPRISE_STATELESS_URLS="")
    def test_plain_text_requires_urls(self, mock_notify, mock_asset):
        """Without default URLs a stateless raw post has nowhere to go."""
        response = self.post_text("done")

        assert response.status_code == 400
        mock_notify.assert_not_called()

    def test_non_text_charset(self, mock_notify, mock_asset):
        """A charset that is not a text encoding returns 400, not a server error.

        - rot13 and base64 name codecs that cannot decode bytes to text.
        - undefined always fails to decode.
        """
        for charset in ("rot13", "base64", "undefined"):
            response = self.client.generic(
                "POST",
                "/notify",
                data=b"done",
                content_type=f"text/plain; charset={charset}",
                headers={"Accept": "application/json"},
            )
            assert response.status_code == 400
            assert response.json() == {"error": "The message body could not be decoded"}

        mock_notify.assert_not_called()

    def test_unreadable_body(self, mock_notify, mock_asset):
        """A body cut off by a client disconnect returns 400, not a server error."""
        with mock.patch("django.core.handlers.wsgi.LimitedStream.read", side_effect=UnreadablePostError("gone")):
            response = self.post_text("done", headers={"Accept": "application/json"})

        assert response.status_code == 400
        assert response.json() == {"error": "The message body could not be read"}
        mock_notify.assert_not_called()

    @override_settings(DATA_UPLOAD_MAX_MEMORY_SIZE=10)
    def test_oversized_plain_text_body(self, mock_notify, mock_asset):
        """A body over the upload limit returns 431, like an oversized JSON payload."""
        response = self.post_text("x" * 100, headers={"Accept": "application/json"})

        assert response.status_code == 431
        assert response.json() == {"error": "The message body provided is too large"}
        mock_notify.assert_not_called()

    def test_content_type_is_normalized(self, mock_notify, mock_asset):
        """Mixed-case media types with parameters are still read as plain text."""
        mock_notify.return_value = notify_result(True)

        response = self.post_text("done", content_type="Text/Plain; Charset=UTF-8")

        assert response.status_code == 200
        assert mock_notify.call_args.args == ("done",)

    def test_missing_content_type(self, mock_notify, mock_asset):
        """A raw body with no Content-Type is still read as a form, which has no body."""
        response = self.client.generic("POST", "/notify", data=b"done", content_type="")

        assert response.wsgi_request.content_type == ""
        assert response.status_code == 400
        mock_notify.assert_not_called()

    def test_plain_text_ignores_field_mapping(self, mock_notify, mock_asset):
        """?:field= rules do not change or reject a plain text body."""
        mock_notify.return_value = notify_result(True)

        response = self.post_text("done", path="/notify?:message=body")

        assert response.status_code == 200
        assert mock_notify.call_args.args == ("done",)

    def test_blank_headers(self, mock_notify, mock_asset):
        """Whitespace-only header values leave the query string value in place."""
        mock_notify.return_value = notify_result(True)

        response = self.post_text(
            "done",
            path="/notify?title=query&type=warning",
            headers={"X-Apprise-Title": "   ", "X-Apprise-Type": " ", "X-Apprise-Template": " "},
        )

        assert response.status_code == 200
        assert mock_notify.call_args.kwargs["title"] == "query"
        assert mock_notify.call_args.kwargs["notify_type"] == "warning"
        assert mock_notify.call_args.kwargs["template"] is None

    def test_invalid_tag_header(self, mock_notify, mock_asset):
        """A tag header with unsupported characters fails like a tag field."""
        response = self.post_text("done", headers={"X-Apprise-Tag": "bad!tag", "Accept": "application/json"})

        assert response.status_code == 400
        assert response.json() == {"error": "Unsupported characters found in tag definition"}
        mock_notify.assert_not_called()

    def test_template_header_skips_blank_values(self, mock_notify, mock_asset):
        """A name with no value is left for the configuration or environment to fill."""
        mock_notify.return_value = notify_result(True)

        response = self.post_text("done", headers={"X-Apprise-Template": "api_key=&room=ops"})

        assert response.status_code == 200
        assert mock_notify.call_args.kwargs["template"] == {"room": "ops"}

    def test_invalid_format_query(self, mock_notify, mock_asset):
        """An unknown ?format= on a plain text body returns 400."""
        response = self.post_text("done", path="/notify?format=bogus")

        assert response.status_code == 400
        mock_notify.assert_not_called()

    def test_empty_json_type_is_info(self, mock_notify, mock_asset):
        """An empty JSON type counts as not sent and falls back to info."""
        mock_notify.return_value = notify_result(True)

        response = self.client.post(
            "/notify", data=json.dumps({"body": "done", "type": ""}), content_type="application/json"
        )

        assert response.status_code == 200
        assert mock_notify.call_args.kwargs["notify_type"] == apprise.NotifyType.INFO.value

    def test_blank_form_type_uses_header(self, mock_notify, mock_asset):
        """An empty form type field leaves room for X-Apprise-Type."""
        mock_notify.return_value = notify_result(True)

        response = self.client.post("/notify", {"body": "done", "type": ""}, headers={"X-Apprise-Type": "failure"})

        assert response.status_code == 200
        assert mock_notify.call_args.kwargs["notify_type"] == "failure"

    def test_other_content_types(self, mock_notify, mock_asset):
        """Unknown content types are not read as a message body."""
        response = self.post_text("done", content_type="application/octet-stream")

        assert response.status_code == 400
        mock_notify.assert_not_called()

    def test_latin1_header_text(self, mock_notify, mock_asset):
        """Header text that is not UTF-8 is used as received."""
        mock_notify.return_value = notify_result(True)

        response = self.post_text("fini", headers={"X-Apprise-Title": "café"})

        assert response.status_code == 200
        assert mock_notify.call_args.kwargs["title"] == "café"

    def test_json_rejects_invalid_template_header(self, mock_notify, mock_asset):
        """A bad template header also fails a JSON post without template values."""
        response = self.client.post(
            "/notify",
            data=json.dumps({"body": "done"}),
            content_type="application/json",
            headers={"X-Apprise-Template": "room"},
        )

        assert response.status_code == 400
        assert response.json()["field"] == "template"
        mock_notify.assert_not_called()
