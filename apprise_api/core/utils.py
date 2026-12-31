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
import logging

from django.conf import settings
from django.http import HttpRequest

# Keep accepted names and their logging values in one shared lookup.
_LOG_LEVELS = {
    "CRITICAL": logging.CRITICAL,
    "ERROR": logging.ERROR,
    "WARNING": logging.WARNING,
    "INFO": logging.INFO,
    "DEBUG": logging.DEBUG,
    "TRACE": logging.DEBUG - 1,
}

# Existing query options accept these familiar truthy first characters, and
# "on", which a ticked HTML checkbox sends.
_TRUE_PREFIXES = frozenset(("a", "y", "1", "t", "e", "+"))


def https_only_cookies(request: HttpRequest) -> bool:
    """Return whether a browser should only send this server's cookies over HTTPS.

    - Yes when the request came over HTTPS, or this host is listed as https://.
    - No when the host is listed for http:// too, as logins there would fail.
    """
    if request.is_secure():
        return True

    host = request.get_host().lower()
    trusted = settings.APPRISE_TRUSTED_ORIGINS
    return f"https://{host}" in trusted and f"http://{host}" not in [*trusted, *settings.APPRISE_PLAIN_ORIGINS]


def hide_notify_query(line: str) -> str:
    """Return a request line without its query string when it is for /notify.

    - The query can hold the message or a private address, so nginx.conf
      leaves it out of its log too.
    - An encoded character (%) could spell notify, so it is treated as one.
    """
    # Plain text checks, as an address can be long enough to slow down a pattern.
    path, mark, query = line.partition("?")
    if not mark or ("/notify" not in path and "%" not in path):
        return line

    # Keep the protocol that ends the line, such as HTTP/1.1.
    version = query.rpartition(" HTTP/")[2]
    return f"{path} HTTP/{version}" if version != query and version.replace(".", "").isdecimal() else path


class DevelopmentLogFilter(logging.Filter):
    """Log the development server's requests the way nginx does.

    - Each one starts with the address it came from, when it is known.
    - Notifications are logged without their query string.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        """Rewrite a request's line. Every line is kept."""
        # The connection; lines that are not about a request have none.
        connection = getattr(record, "request", None)
        if connection is not None:
            record.args = tuple(hide_notify_query(value) if isinstance(value, str) else value for value in record.args)
            try:
                address = connection.getpeername()[0]

            except OSError:
                # Closed already.
                return True

            record.msg = f"%s - - {record.msg}"
            record.args = (address, *record.args)

        return True


def parse_bool(value, default=False):
    """Parse a loose boolean from its first non-whitespace character."""
    # A missing option should behave exactly like the caller's default.
    if value is None:
        return default

    # Empty strings also fall back instead of causing an index error.
    value = str(value).strip().lower()
    return (value[:1] in _TRUE_PREFIXES or value == "on") if value else default


def parse_log_level(value, default="WARNING"):
    """Return a supported log level, using the default for invalid values."""
    # Normalize request values before comparing them with known names.
    name = str(value).strip().upper()

    if name not in _LOG_LEVELS:
        # A bad configured default safely settles on WARNING below.
        name = str(default).strip().upper()

    # WARNING is the final safe choice when both supplied names are invalid.
    return _LOG_LEVELS.get(name, logging.WARNING)
