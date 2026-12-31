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
import binascii
from collections.abc import Iterable, Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager, suppress
from datetime import UTC, datetime
import errno
import fcntl
import gzip
import hashlib
from json import dumps, loads

# import the logging library
import logging
import os
import re
import shutil
import signal
import socket
import stat
import tempfile
import time
from typing import Any
from urllib.parse import unquote, urlsplit
from uuid import uuid4
import zlib
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import apprise
from apprise.exception import AppriseTemplateError
from apprise.utils.disk import atomic_write, sync_dir, sync_file
from apprise.utils.flock import AppriseLockState, FileLock

# Shared with Apprise on purpose so both projects apply the same destination
# checks; see the module notes in apprise/utils/http.py.
from apprise.utils.http import HTTPPolicySession, is_public_ip_address
from apprise.utils.parse import GET_SCHEMA_RE, IS_CONFIG_ID, is_config_id, parse_paths
from apprise.utils.template import (
    TEMPLATE_NAME_PATTERN,
    TEMPLATE_NAME_RE,
    normalize_name,
    validate_value,
)
from apprise.utils.urlfilter import AppriseURLFilter, resolve_addresses
from django.conf import settings
from django.contrib.auth.hashers import make_password
from django.http import HttpRequest
import requests

from .auth import Authentication, AuthStorageError, ConfigAuthRecord
from .exceptions import (
    AppriseAPIError,
    AppriseAPIImproperlyConfigured,
    AppriseAPIStorageError,
)
from .schedule import DAMAGED_ERRORS, is_moment, is_waiting, last_offset, next_run, nudges_of, parts, plan_nudges
from .scheduler_wait import STOP_SIGNALS, stamp_time

# Get an instance of a logger
logger = logging.getLogger("django")

# Support JSON formats
# text/json
# text/x-json
# application/json
# application/x-json
MIME_IS_JSON = re.compile(r"(text|application)/(x-)?json", re.I)

# Only HTTP(S) attachment sources are allowed; local paths and schemes could
# otherwise expose files on the API server.
ATTACH_HTTP_SCHEME = re.compile(r"^https?://", re.I)

# Accept values that amount to Accept All, once spaces around them are
# removed: */* and a blank one. Compared as text, since a pattern with
# spaces on both sides slows down a lot on a long run of spaces.
ACCEPT_ALL = frozenset({"", "*/*"})

# This header keeps configuration keys out of URLs and access logs. Validate
# it because headers bypass the URL pattern and may become SIMPLE filenames.
CONFIG_KEY_HEADER = "X-Apprise-Config-ID"

# Routes embed CONFIG_ID_PATTERN; everything else checks a key with
# is_config_id(). Both come from Apprise, so its apprise:// service and this
# server always accept the same keys.

# Each Config ID keeps its reminders in a hidden file ending in
# this suffix, beside its configuration.
REMINDER_SUFFIX = ".reminders"

# The layout version written into every reminder file.
REMINDER_VERSION = 1

# How long, in seconds, a reminder change waits for the one before it. The
# lock is normally held for a moment, so a longer wait means the other side
# is stuck; the change then fails rather than piling up behind it.
REMINDER_GUARD_WAIT = 30

# Files attached to reminders live in this hidden folder of the configuration
# directory. Each is named by the SHA-256 of its content, so a file used by
# several reminders is stored once and a config move never has to touch them.
REMINDER_FILES_DIR = ".reminder-files"

# The name of a stored reminder file: a SHA-256, written in lowercase hex.
# Anything else (such as "../x" in a reminder edited by hand) is never
# turned into a path, so it can neither read nor remove a file elsewhere.
REMINDER_FILE_NAME_RE = re.compile(r"[0-9a-f]{64}")

# A stored file no reminder uses is kept this many seconds before pruning, in
# case the reminder that uploaded it is still being saved.
REMINDER_FILE_GRACE = 3600

# Added to a reminder file's name while its configuration is being removed.
# It no longer ends in REMINDER_SUFFIX, so nothing sends from it meanwhile.
REMOVING_SUFFIX = ".removing"

# Replaces REMOVING_SUFFIX once the configuration is gone. Reminders marked
# this way are only ever deleted, even if the Config ID is saved again.
REMOVED_SUFFIX = ".removed"

# An administrator's limits for a Config ID, kept beside its configuration.
LIMITS_SUFFIX = ".limits"

# Touched when a Config ID is used, so idle reminders can be paused.
SEEN_SUFFIX = ".seen"

# The running scheduler holds a lock on this file and records its process ID
# in it. The name must not end in .lock, or SIMPLE mode would list it as a key.
SCHEDULER_PID_FILE = ".scheduler.pid"

# How long, in seconds, a scheduler back from resting waits between tries
# when it cannot tell whether the lock it holds is still the lock file
# (such as a folder whose permissions changed). It sends nothing meanwhile.
SCHEDULER_LOCK_RETRY = 5

# Touched whenever reminders change. A scheduler that cannot be signalled,
# such as one on another host sharing this directory, checks it now and then.
REMINDER_STAMP_FILE = ".reminder.changed"

# The persistent storage namespace (and folder) the health check writes to.
HEALTHCHECK_NAMESPACE = "tmp_hc"

# Seconds a credential change (a login saved, a configuration removed or
# moved) waits for another one to finish before giving up.
AUTH_GUARD_WAIT = 5

# HASH mode stores files under a directory named after two hex characters.
HASH_PREFIX_RE = re.compile(r"^[0-9a-f]{2}$")


def _configured_datetime(timestamp, zone=None):
    """Convert a Unix timestamp to the timezone shown by the API.

    - ``zone``: a timezone name to use instead of the server's own.
    """
    try:
        configured_timezone = ZoneInfo(zone or settings.TIME_ZONE)
    except (TypeError, ValueError, ZoneInfoNotFoundError):
        # Startup normally validates this setting. Keep file details usable if
        # an embedded caller supplies an unsupported timezone.
        return datetime.fromtimestamp(timestamp)

    # The UI shows the timezone separately, so retain its existing timestamp
    # format after applying the correct UTC offset.
    return datetime.fromtimestamp(timestamp, configured_timezone).replace(tzinfo=None)


# Access our Attachment Manager Singleton
A_MGR = apprise.manager_attachment.AttachmentManager()

# Access our Notification Manager Singleton
N_MGR = apprise.manager_plugins.NotificationManager()

# Let the API unload optional modules that no enabled service still needs.
# Other applications embedding Apprise keep loaded modules by default.
N_MGR.evict_on_disable = True

# Prepare our Attachment URL Filter
ATTACH_URL_FILTER = AppriseURLFilter(settings.APPRISE_ALLOW_URLS, settings.APPRISE_REJECT_URLS)

# The attachment preview uses the same rules, and also refuses the local
# network unless APPRISE_ATTACH_PREVIEW_INTERNAL allows it. A deny list that
# already refuses it is used as it is, so the host is never looked up twice.
ATTACH_PREVIEW_FILTER = (
    ATTACH_URL_FILTER
    if settings.APPRISE_ATTACH_PREVIEW_INTERNAL or ATTACH_URL_FILTER.blocks_internal
    else AppriseURLFilter(settings.APPRISE_ALLOW_URLS, settings.APPRISE_REJECT_URLS + " internal")
)


# Keep each multipart read small while leaving enough room for efficient I/O.
ATTACH_UPLOAD_CHUNK_SIZE = 64 * 1024


class AppriseStoreMode:
    """
    Defines the store modes of configuration
    """

    # This is the default option. Content is cached under its key.
    HASH = "hash"

    # Content is written directly to disk under its key.
    SIMPLE = "simple"

    # When set to disabled; stateful functionality is disabled
    DISABLED = "disabled"


class AttachmentPayload:
    """
    Defines the supported Attachment Payload Types
    """

    # BASE64
    BASE64 = "base64"

    # URL request
    URL = "url"


STORE_MODES = (
    AppriseStoreMode.HASH,
    AppriseStoreMode.SIMPLE,
    AppriseStoreMode.DISABLED,
)


def stateful_store_enabled():
    """Return whether persistent configuration features are enabled."""
    mode = str(settings.APPRISE_STATEFUL_MODE).strip().lower()
    return mode in {AppriseStoreMode.HASH, AppriseStoreMode.SIMPLE}


def reminders_enabled() -> bool:
    """Return whether reminders are turned on, which needs saved configurations."""
    return settings.APPRISE_REMINDER_ENABLED and stateful_store_enabled()


# Matches a template[name] form field. A template value is posted as
# template[name]=value.
TEMPLATE_FIELD_RE = re.compile(r"\Atemplate\[(?P<name>" + TEMPLATE_NAME_PATTERN + r")\]\Z")

# Reject malformed template[...] fields instead of silently ignoring them.
TEMPLATE_FIELD_PREFIX = "template["


class TemplateValueError(ValueError):
    """Raised when a supplied set of template values cannot be used."""


def _file_exists(path: str) -> bool | None:
    """Return whether a file is there.

    - Returns ``None`` when that cannot be told, e.g. a network share that is
      not answering, so nothing is removed on a guess.
    """
    try:
        return stat.S_ISREG(os.stat(path).st_mode)

    except (FileNotFoundError, NotADirectoryError):
        return False

    except OSError:
        return None


def process_space() -> int | None:
    """Return an ID for the set of process IDs this process belongs to.

    - Containers each have their own, so the same process ID in two of them
      means two different processes.
    - ``None`` on a system that does not show it (anything but Linux).
    """
    try:
        return os.stat("/proc/self/ns/pid").st_ino

    except OSError:
        return None


def still_the_lock(descriptor: int, path: str) -> bool | None:
    """Return whether a lock handed back still refers to the lock file at ``path``.

    - ``False`` when the descriptor is not an open file, or the file at
      ``path`` is gone or another one.
    - ``None`` when ``path`` cannot be looked at right now (such as a
      folder whose permissions changed), so it cannot be told either way.
    """
    try:
        handed = os.fstat(descriptor)

    except OSError:
        return False

    if not stat.S_ISREG(handed.st_mode):
        return False

    try:
        return os.path.samestat(handed, os.stat(path))

    except FileNotFoundError:
        return False

    except OSError:
        return None


def reminder_file_names(events: list) -> set[str]:
    """Return the name of every stored file the given reminders use.

    - Anything that is not a list of attachments (such as a file edited by
      hand) names no files, rather than stopping a removal or a prune.
    - A name no stored file can have is left out, so it is never removed.
    """
    return {
        entry["file"]
        for event in events
        if isinstance(event.get("attach"), list)
        for entry in event["attach"]
        if isinstance(entry, dict)
        and isinstance(entry.get("file"), str)
        and REMINDER_FILE_NAME_RE.fullmatch(entry["file"])
    }


def normalize_template_values(entries):
    """Return posted template values keyed by their lowercase name.

    JSON and form requests share these rules:

    - ``None`` returns an empty mapping for callers without ``template``.
    - Text is trimmed; blank text is omitted so fallback values can apply.
    - Names and values are validated before use.

    Errors stay general so they reveal nothing about the saved configuration.
    """

    if entries is None:
        # Older clients may omit the template field entirely.
        return {}

    if not isinstance(entries, Mapping):
        # Both JSON and form input must provide name/value pairs.
        raise TemplateValueError("template must be a mapping of name/value pairs")

    values = {}
    for name, value in entries.items():
        if not isinstance(name, str) or not TEMPLATE_NAME_RE.match(name):
            # Reject malformed names before they reach URLs or log messages.
            raise TemplateValueError("invalid template variable name")

        normalized = normalize_name(name)
        if normalized in values:
            # Case variants still identify the same template name.
            raise TemplateValueError("duplicate template variable name")

        if isinstance(value, str):
            # Trim before deciding whether the caller supplied a value.
            value = value.strip()
            if not value:
                # A blank field lets the configuration or environment fill it.
                continue

        try:
            # The library applies the same value and length rules as the CLI.
            values[normalized] = validate_value(normalized, value)

        except AppriseTemplateError:
            # Keep the error independent of saved template names and values.
            raise TemplateValueError("invalid template value") from None

    return values


def extract_template_fields(data):
    """Return values from valid ``template[name]`` form fields.

    Malformed or repeated fields raise :class:`TemplateValueError`.
    """

    # A form can repeat one field name; only a mapping that can report
    # every value knows whether that happened.
    getlist = getattr(data, "getlist", None)

    entries = {}
    for key in data:
        match = TEMPLATE_FIELD_RE.match(key)
        if match:
            if getlist is not None and len(getlist(key)) > 1:
                # The same field sent twice leaves no way to tell which
                # value was meant.
                raise TemplateValueError("duplicate template variable name")

            name = match.group("name")
            if normalize_name(name) in {normalize_name(k) for k in entries}:
                raise TemplateValueError("duplicate template variable name")

            entries[name] = data[key]

        elif key.startswith(TEMPLATE_FIELD_PREFIX):
            # Meant as a template value, but not a usable name
            raise TemplateValueError("invalid template variable name")

    return normalize_template_values(entries)


class SimpleFileExtension:
    """
    Defines the simple file extension lookups.
    """

    # Simple Configuration file
    TEXT = "cfg"

    # YAML Configuration file
    YAML = "yml"


SIMPLE_FILE_EXTENSION_MAPPING = {
    apprise.ConfigFormat.TEXT.value: SimpleFileExtension.TEXT,
    apprise.ConfigFormat.YAML.value: SimpleFileExtension.YAML,
    SimpleFileExtension.TEXT: SimpleFileExtension.TEXT,
    SimpleFileExtension.YAML: SimpleFileExtension.YAML,
}

SIMPLE_FILE_EXTENSIONS = (SimpleFileExtension.TEXT, SimpleFileExtension.YAML)


class MoveResult:
    """
    Outcome of AppriseConfigCache.move()
    """

    # The source configuration (and its lock, if any) now lives at the
    # destination.
    MOVED = "moved"

    # The source key has no configuration to move.
    NOT_FOUND = "not_found"

    # The destination key already has configuration or a lock in place.
    CONFLICT = "conflict"

    # An OS-level error prevented the move from completing.
    FAILED = "failed"


def is_json_response(request: HttpRequest) -> bool:
    """Return whether the request prefers a JSON response.

    Accept takes priority. Missing or wildcard Accept falls back to the
    request Content-Type for backward compatibility.
    """
    accept = request.headers.get("accept", "")
    content_type = request.content_type or request.headers.get("content-type", "")
    return MIME_IS_JSON.match(accept) is not None or (
        accept.strip() in ACCEPT_ALL and MIME_IS_JSON.match(content_type) is not None
    )


def is_html_response(request: HttpRequest) -> bool:
    """Return whether HTML is the client's preferred response type.

    Honor Accept priorities so an API's HTML fallback does not start a browser
    login.
    """
    html_preference = None
    json_preference = None
    for position, value in enumerate(request.headers.get("accept", "").split(",")):
        media_type, *parameters = value.split(";")
        media_type = media_type.strip().lower()
        quality = 1.0
        for parameter in parameters:
            name, separator, raw_value = parameter.strip().partition("=")
            if separator and name.lower() == "q":
                try:
                    quality = float(raw_value)
                except ValueError:
                    # An invalid quality value cannot make HTML preferable.
                    quality = 0.0
                break

        if quality <= 0:
            continue

        # Earlier entries win when two response types have equal quality.
        preference = (min(quality, 1.0), -position)
        if media_type == "text/html":
            html_preference = max(html_preference or preference, preference)
        elif media_type in {"text/json", "text/x-json", "application/json", "application/x-json"}:
            json_preference = max(json_preference or preference, preference)

    return html_preference is not None and (json_preference is None or html_preference > json_preference)


def _attachment_storage_error(message, error):
    """Build a storage error while preserving the original error code."""
    error_code = error.errno if isinstance(error.errno, int) else errno.EIO
    return AppriseAPIStorageError(message, error_code=error_code)


def _prepare_attachment_dir():
    """Create and return the configured attachment directory."""
    try:
        os.makedirs(settings.APPRISE_ATTACH_DIR, exist_ok=True)

    except OSError as error:
        raise _attachment_storage_error("Could not create attachment directory", error) from error

    return settings.APPRISE_ATTACH_DIR


def _prepare_attachment_path(filename, path=None):
    """Return the supplied path or create a temporary attachment file."""
    _prepare_attachment_dir()

    if path:
        return path

    try:
        descriptor, path = tempfile.mkstemp(dir=settings.APPRISE_ATTACH_DIR)

    except OSError as error:
        raise _attachment_storage_error(f"Could not prepare attachment {filename}", error) from error

    try:
        # Do not retry: a failed close may still release the descriptor for
        # another thread to reuse.
        os.close(descriptor)

    except OSError as error:
        with suppress(OSError):
            os.remove(path)

        raise _attachment_storage_error(f"Could not prepare attachment {filename}", error) from error

    return path


class Attachment(A_MGR["file"]):
    """
    A Light Weight Attachment Object for Auto-cleanup that wraps the Apprise
    Attachments
    """

    def __init__(self, filename, path=None, delete=True, **kwargs):
        """
        Initialize our attachment
        """
        self._filename = filename
        self.delete = delete
        self._path = None
        self._path = _prepare_attachment_path(filename, path)

        # Prepare our item
        super().__init__(path=self._path, name=filename, **kwargs)

        # Update our file size based on the settings value
        self.max_file_size = settings.APPRISE_ATTACH_SIZE

    @property
    def filename(self):
        return self._filename

    @property
    def size(self):
        """
        Return filesize
        """
        return os.stat(self._path).st_size

    def __del__(self):
        """Clean up files during garbage collection."""
        if self.delete and self._path:
            # Cleanup errors must not escape the destructor.
            with suppress(OSError):
                os.remove(self._path)


class HTTPAttachment(A_MGR["http"]):
    """
    A Light Weight Attachment Object for Auto-cleanup that wraps the Apprise
    Web Attachments
    """

    def __init__(
        self,
        filename: str | None = None,
        delete: bool = True,
        url_filter: AppriseURLFilter | None = None,
        **kwargs: Any,
    ) -> None:
        """
        Initialize our attachment

        - ``url_filter``: the rules the download must pass; the attachment
          rules (``ATTACH_URL_FILTER``) by default.
        """
        # Establish every cleanup attribute before later setup can fail.
        self.http_session = None
        self._temp_file = None
        self.delete = delete

        # Remove the parsed URL name before calling AttachBase twice with it.
        # An explicit filename takes priority over ``?name=``.
        url_name = kwargs.pop("name", None)
        effective_name = filename if filename is not None else url_name

        self._filename = effective_name

        # Bind both checks to one policy so they cannot drift independently.
        self.http_session = HTTPPolicySession((url_filter or ATTACH_URL_FILTER).policy)
        try:
            download_dir = _prepare_attachment_dir()

        except AppriseAPIStorageError:
            # Close the session immediately when construction cannot finish.
            with suppress(Exception):
                self.http_session.close()

            self.http_session = None
            raise

        # Keep downloads in the API attachment directory.
        super().__init__(
            name=effective_name,
            http_session=self.http_session,
            download_dir=download_dir,
            **kwargs,
        )

        # Update our file size based on the settings value
        self.max_file_size = settings.APPRISE_ATTACH_SIZE

    @property
    def filename(self):
        return self._filename

    @property
    def size(self):
        """
        Return filesize
        """
        return len(self)

    def __del__(self):
        """Clean up the download and HTTP session during garbage collection."""
        if self.delete:
            # Let Apprise remove the file created by the HTTP download.
            with suppress(Exception):
                super().__del__()

        # Clear first so manual or repeated cleanup remains harmless.
        http_session = self.http_session
        self.http_session = None
        if http_session is not None:
            with suppress(Exception):
                # Destructors must not leak adapter cleanup errors.
                http_session.close()


def touch(fname, mode=0o666, dir_fd=None, **kwargs):
    """
    Acts like a Linux touch and updates a file with a current timestamp
    """
    flags = os.O_CREAT | os.O_APPEND
    try:
        with os.fdopen(os.open(fname, flags=flags, mode=mode, dir_fd=dir_fd)) as f:
            os.utime(
                f.fileno() if os.utime in os.supports_fd else fname,
                dir_fd=None if os.supports_fd else dir_fd,
                **kwargs,
            )

    except OSError:
        return False

    return True


def url_scheme(url: str) -> str:
    """Return just the scheme of a URL, such as ``json://``.

    - Read the way Apprise reads it, so nothing typed in front of the scheme
      (such as a token) is ever given back.
    - Returns "" when the text has no scheme.
    """
    match = GET_SCHEMA_RE.match(url)
    return match.group("schema").lower() + "://" if match else ""


def _upload_chunks(upload, chunk_size):
    """Yield bounded chunks from a Django upload or file-like object."""
    chunks = getattr(upload, "chunks", None)
    if callable(chunks):
        yield from chunks(chunk_size=chunk_size)
        return

    read = getattr(upload, "read", None)
    if not callable(read):
        raise TypeError("upload does not provide chunks() or read()")

    while chunk := read(chunk_size):
        yield chunk


def _write_uploaded_attachment(attachment, upload, filename, size_limit):
    """Stream one upload to disk and remove any incomplete file on failure."""
    path = attachment.path
    complete = False
    try:
        # Reject honest oversized uploads without reading or writing their data.
        advertised_size = getattr(upload, "size", None)
        if isinstance(advertised_size, int) and advertised_size > size_limit:
            raise AppriseAPIImproperlyConfigured(f"Attachment {filename}'s file size is too large")

        with open(path, "wb") as output:
            bytes_written = 0
            for chunk in _upload_chunks(
                upload,
                min(ATTACH_UPLOAD_CHUNK_SIZE, size_limit + 1),
            ):
                if not isinstance(chunk, (bytes, bytearray, memoryview)):
                    raise AppriseAPIImproperlyConfigured(f"Invalid file content was provided for attachment {filename}")

                # Empty chunks are harmless and do not affect the limit.
                chunk_size = len(chunk)
                if bytes_written + chunk_size > size_limit:
                    raise AppriseAPIImproperlyConfigured(f"Attachment {filename}'s file size is too large")

                # Regular binary files should either write the full chunk or
                # raise. Treat a short write as an I/O failure.
                if output.write(chunk) != chunk_size:
                    raise OSError(errno.EIO, "short attachment write")

                bytes_written += chunk_size

        complete = True

    except AppriseAPIError:
        # Preserve any API exception raised by a lower attachment layer.
        raise

    except (TypeError, ValueError):
        raise AppriseAPIImproperlyConfigured(f"Invalid file content was provided for attachment {filename}") from None

    except OSError as error:
        # This includes read failures, permission errors, quotas, and ENOSPC.
        raise _attachment_storage_error(f"Could not read or write attachment {filename}", error) from error

    except Exception as error:
        # Keep upload backend failures inside the API exception contract.
        raise AppriseAPIStorageError(f"Could not process attachment {filename}") from error

    finally:
        if not complete:
            # Cleanup is best effort and must not hide the original failure.
            with suppress(OSError):
                os.remove(path)


def _decode_base64_attachment(value, filename, size_limit):
    """Decode a base64 attachment after validating its type and size."""
    if isinstance(value, str):
        try:
            encoded = value.encode("ascii")
        except UnicodeEncodeError:
            raise AppriseAPIImproperlyConfigured(
                f"Invalid file content was provided for attachment {filename}"
            ) from None

    elif isinstance(value, (bytes, bytearray, memoryview)):
        encoded = bytes(value)

    else:
        raise AppriseAPIImproperlyConfigured(f"Invalid file content was provided for attachment {filename}")

    # Permit wrapped base64 while rejecting other non-alphabet characters.
    encoded = encoded.translate(None, b" \t\r\n\v\f")

    # Four encoded bytes represent at most three decoded bytes.
    if len(encoded) > 4 * ((size_limit + 2) // 3):
        raise AppriseAPIImproperlyConfigured(f"Attachment {filename}'s file size is too large")

    try:
        decoded = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError):
        raise AppriseAPIImproperlyConfigured(f"Invalid file content was provided for attachment {filename}") from None

    if len(decoded) > size_limit:
        raise AppriseAPIImproperlyConfigured(f"Attachment {filename}'s file size is too large")

    return decoded


def check_attachment_url(url: Any, no: int = 1, url_filter: AppriseURLFilter | None = None) -> dict[str, Any]:
    """Refuse a web attachment the configured rules do not allow, without downloading it.

    - ``url_filter``: the rules to apply; the attachment rules by default.
    - Returns the parsed URL details.
    """
    if not isinstance(url, str) or not ATTACH_HTTP_SCHEME.match(url):
        # Reject local and unsupported sources before parsing the URL.
        raise AppriseAPIImproperlyConfigured(f"Failed to load attachment {no} (not web request)")

    # The HTTP transport checks and pins the destination address.
    if not (url_filter or ATTACH_URL_FILTER).is_allowed(url, resolve=False):
        # Reject URLs blocked by the configured attachment rules.
        raise AppriseAPIImproperlyConfigured(f"Denied attachment {no} (blocked web request)")

    # Apprise sanitizes ``?name=`` and ignores empty values.
    _parsed = A_MGR["http"].parse_url(url)
    if not _parsed:
        raise AppriseAPIImproperlyConfigured(f"Failed to parse attachment {no} URL")

    return _parsed


# Where the documentation explains why an attachment address is refused.
ATTACH_BLOCKED_HELP = "https://appriseit.com/server/deployment/#blocked-attachment-addresses"


def preview_refusal(url: Any) -> dict[str, str] | None:
    """Return why the preview rules refuse a web address, or ``None``.

    - ``reason``: ``"rules"`` when the allow or deny list refuses it,
      ``"internal"`` when its host is on the local network, or
      ``"unresolved"`` when its host can't be found.
    - ``setting``: for ``"rules"`` and ``"internal"``, the environment
      variable the administrator would change.
    - ``help``: where the documentation explains it; not given for
      ``"unresolved"``, since no setting would help.
    - Anything that is not a web address is left for the download to report.
    """
    if not isinstance(url, str) or not ATTACH_HTTP_SCHEME.match(url):
        return None

    # The allow and deny lists alone, without looking the host up
    if not ATTACH_PREVIEW_FILTER.is_allowed(url, resolve=False):
        if not AppriseURLFilter("*", "").is_allowed(url, resolve=False):
            # Not a usable address, so no rule is to blame
            return None

        # The deny list names it, or else the allow list leaves it out. The
        # help page explains both lists.
        denied = not AppriseURLFilter("*", ATTACH_PREVIEW_FILTER.deny_list).is_allowed(url, resolve=False)
        setting = "APPRISE_REJECT_URLS" if denied else "APPRISE_ALLOW_URLS"
        return {"reason": "rules", "setting": setting, "help": ATTACH_BLOCKED_HELP}

    # The lists passed, so only the host's addresses are left to check, and
    # only when local network addresses are refused at all.
    if not ATTACH_PREVIEW_FILTER.blocks_internal:
        return None

    # One lookup answers both questions below, so the reason given always
    # matches the answer that was checked.
    addresses = resolve_addresses(urlsplit(url).hostname or "")
    if addresses is None:
        # A host with no address is a typo or a dead name, not the local
        # network, so no setting would let it through.
        apprise.logger.debug("URL refused: its host has no address")
        return {"reason": "unresolved"}

    # One local network address is enough to refuse the host
    if not all(is_public_ip_address(address) for address in addresses):
        apprise.logger.debug("URL refused: its host is on the local network")

        # Turned off by the deny list itself, or only for previews.
        setting = "APPRISE_REJECT_URLS" if ATTACH_URL_FILTER.blocks_internal else "APPRISE_ATTACH_PREVIEW_INTERNAL"
        return {"reason": "internal", "setting": setting, "help": ATTACH_BLOCKED_HELP}

    return None


def build_http_attachment(
    url: Any,
    no: int,
    fallback_filename: str,
    override_filename: str | None = None,
    url_filter: AppriseURLFilter | None = None,
) -> HTTPAttachment:
    """Build a hosted HTTP attachment from either supported URL input form.

    - Only HTTP(S) URLs that pass the configured rules are accepted.
    - An explicit filename wins over URL-derived names, with
      ``fallback_filename`` used last.
    - ``url_filter``: the rules to apply; the attachment rules by default.
    """
    _parsed = check_attachment_url(url, no, url_filter)

    # Prefer an explicit name, then ``?name=``, the URL path, and the fallback.
    if override_filename:
        _parsed["name"] = override_filename
    elif "name" not in _parsed:
        _path_name = os.path.basename(_parsed.get("fullpath", "").rstrip("/"))
        if not _path_name:
            _parsed["name"] = fallback_filename

    attachment = HTTPAttachment(url_filter=url_filter, **_parsed)
    try:
        available = bool(attachment)
    except OSError as error:
        raise _attachment_storage_error(f"Could not store attachment {no}", error) from error

    if not available:
        download_error = getattr(attachment, "download_error", None)
        if isinstance(download_error, OSError):
            raise _attachment_storage_error(f"Could not store attachment {no}", download_error) from download_error

        # Report download failures through the API's attachment error.
        raise AppriseAPIImproperlyConfigured(f"Failed to retrieve attachment {no}")

    return attachment


def parse_attachments(attachment_payload, files_request):
    """Build attachments from a `/notify` payload and uploaded files.

    Content is stored temporarily and removed when its attachment is cleaned
    up.
    """
    attachments = []

    # Blank text is no attachment, so no rule or limit below applies to it.
    if isinstance(attachment_payload, str):
        attachment_payload = attachment_payload if attachment_payload.strip() else None

    elif isinstance(attachment_payload, tuple | list | set):
        attachment_payload = [entry for entry in attachment_payload if not isinstance(entry, str) or entry.strip()]

    if settings.APPRISE_ATTACH_SIZE <= 0:
        if not (attachment_payload or files_request):
            # No further processing required
            return []

        # Otherwise we need to raise an error
        raise AppriseAPIImproperlyConfigured("Attachment support has been disabled")

    # Determine how many files we have in the request.FILES
    file_count = 0
    if hasattr(files_request, "lists"):
        file_count = sum(len(v) for _, v in files_request.lists())
    elif isinstance(files_request, dict):
        # conservative fallback
        file_count = len(files_request)

    # Attachment Count
    count = (len(attachment_payload) if isinstance(attachment_payload, (set, tuple, list)) else 0) + file_count

    if isinstance(attachment_payload, dict | str | bytes):
        # Convert and adjust counter
        attachment_payload = (attachment_payload,)
        count += 1

    elif attachment_payload and not isinstance(attachment_payload, tuple | list | set):
        # Such as a number or true
        raise AppriseAPIImproperlyConfigured("An attachment must be text, an object or a list of them")

    if settings.APPRISE_MAX_ATTACHMENTS > 0 and count > settings.APPRISE_MAX_ATTACHMENTS:
        raise AppriseAPIImproperlyConfigured(f"There is a maximum of {settings.APPRISE_MAX_ATTACHMENTS} attachments")

    if isinstance(attachment_payload, tuple | list | set):
        for no, entry in enumerate(attachment_payload, start=1):
            if isinstance(entry, str | bytes):
                filename = f"attachment.{no:03d}"

            elif isinstance(entry, dict):
                try:
                    filename = entry.get("filename", "").strip()
                    override_filename = filename or None

                    # Max filename size is 250
                    if len(filename) > 250:
                        raise AppriseAPIImproperlyConfigured(
                            f"The filename associated with attachment {no} is too long"
                        )

                    elif not filename:
                        filename = f"attachment.{no:03d}"

                except AttributeError:
                    # not a string that was provided
                    raise AppriseAPIImproperlyConfigured(
                        f"An invalid filename was provided for attachment {no}"
                    ) from None

            else:
                # you must pass in a base64 string, or a dict containing our
                # required parameters
                raise AppriseAPIImproperlyConfigured(f"An invalid filename was provided for attachment {no}")

            #
            # Prepare our Attachment
            #
            if isinstance(entry, str):
                attachment = build_http_attachment(entry, no, filename)

            elif isinstance(entry, dict) and AttachmentPayload.URL in entry and AttachmentPayload.BASE64 not in entry:
                # URL dictionaries use the same validation as string URLs.
                attachment = build_http_attachment(
                    entry[AttachmentPayload.URL],
                    no,
                    filename,
                    override_filename=override_filename,
                )

            else:  # base64 or raw
                attachment = Attachment(filename)
                complete = False
                try:
                    with open(attachment.path, "wb") as f:
                        if isinstance(entry, dict) and AttachmentPayload.BASE64 in entry:
                            content = _decode_base64_attachment(
                                entry[AttachmentPayload.BASE64],
                                filename,
                                settings.APPRISE_ATTACH_SIZE,
                            )

                        elif isinstance(entry, bytes):
                            content = entry

                        else:
                            raise AppriseAPIImproperlyConfigured(
                                f"Invalid filetype was provided for attachment {filename}"
                            )

                        # A short write is a storage failure, not valid content.
                        if f.write(content) != len(content):
                            raise OSError(errno.EIO, "short attachment write")

                    complete = True

                except OSError as error:
                    raise _attachment_storage_error(f"Could not write attachment {filename} to disk", error) from error

                finally:
                    if not complete:
                        # Do not retain empty or partial files after rejection.
                        with suppress(OSError):
                            os.remove(attachment.path)

                #
                # Some Validation
                #
                if settings.APPRISE_ATTACH_SIZE > 0 and attachment.size > settings.APPRISE_ATTACH_SIZE:
                    raise AppriseAPIImproperlyConfigured(f"attachment {filename}'s filesize is to large")

            # Add our attachment
            attachments.append(attachment)

    #
    # Now handle the request.FILES
    #
    if hasattr(files_request, "lists"):
        iterable = ((k, f) for k, lst in files_request.lists() for f in lst)
    elif isinstance(files_request, dict):
        iterable = files_request.items()
    else:
        iterable = ()

    for no, (_, meta) in enumerate(iterable, start=len(attachments) + 1):
        try:
            # Filetype is presumed to be of base class
            # django.core.files.UploadedFile
            filename = meta.name.strip()

            # Max filename size is 250
            if len(filename) > 250:
                raise AppriseAPIImproperlyConfigured(f"The filename associated with attachment {no} is too long")

            elif not filename:
                filename = f"attachment.{no:03d}"

        except (AttributeError, TypeError):
            raise AppriseAPIImproperlyConfigured(f"An invalid filename was provided for attachment {no}") from None

        # lower() protects case from the Apprise case sensitive guessing:
        #  - Content-Type: Image/JPEG
        #  - APPLICATION/OCTET-STREAM
        wire_mimetype = getattr(meta, "content_type", "").strip().lower() or None

        if wire_mimetype == "application/octet-stream":
            # disabling mimetype before Attachment() object allows for guessing of type
            wire_mimetype = None

        attachment = Attachment(filename, mimetype=wire_mimetype)
        _write_uploaded_attachment(
            attachment,
            meta,
            filename,
            settings.APPRISE_ATTACH_SIZE,
        )

        # Add our attachment
        attachments.append(attachment)

    return attachments


class AppriseConfigCache:
    """
    Designed to make it easy to store/read contact back from disk in a cache
    type structure that is fast.
    """

    def __init__(self, cache_root, salt="apprise", mode=AppriseStoreMode.HASH):
        """
        Works relative to the cache_root
        """
        self.root = cache_root
        self.salt = salt.encode()
        self.mode = mode.strip().lower()
        if self.mode not in STORE_MODES:
            self.mode = AppriseStoreMode.DISABLED
            logger.error("APPRISE_STATEFUL_MODE {} is not supported; reverted to {}.".format(mode, self.mode))

    def put(self, key, content, fmt):
        """Write configuration content to disk.

        ``key`` identifies the entry, ``content`` is its value, and ``fmt`` is
        an ``apprise.ConfigFormat`` value.
        """
        # There isn't a lot of error handling done here as it is presumed most
        # of the checking has been done higher up.
        if self.mode == AppriseStoreMode.DISABLED:
            # Do nothing
            return False

        # Held for the whole save, so a save in another format, a removal
        # or a move of this Config ID never runs part way through it.
        lock = self.reminder_lock()
        if not lock.acquire(REMINDER_GUARD_WAIT):
            # Another thread kept it, so its state says nothing about this one.
            logger.error("Could not lock configuration save for KEY: %s", key)
            return False

        try:
            if lock.state is AppriseLockState.BUSY:
                # Another process kept it
                logger.error("Could not lock configuration save for KEY: %s", key)
                return False

            aside = self.reminder_path(key) + REMOVING_SUFFIX
            if lock.state is AppriseLockState.UNSUPPORTED and _file_exists(aside) is not False:
                # Finishing that removal changes reminders, which needs the lock
                logger.error("Could not lock the reminders to finish an earlier removal of KEY: %s", key)
                return False

            saved = self._put(key, content, fmt)
            if saved and not any(os.path.isfile(path) for path in self._content_paths(key)):
                # Storage without file locks, such as some network shares, can
                # still save. Another process saving the other format can then
                # remove this copy. Saving it again without removing theirs
                # leaves at least one.
                saved = self._put(key, content, fmt, tidy=False)

            return saved

        finally:
            lock.release()

    def _put(self, key: str, content: str, fmt: str, tidy: bool = True) -> bool:
        """put() once it is this save's turn.

        - ``tidy``: remove a copy saved in the other format.
        """
        # A removal of this Config ID stopped part way; finish it first.
        if _file_exists(self.reminder_path(key) + REMOVING_SUFFIX) is not False and not self._finish_removal(key):
            return False

        # First two characters are reserved for cache level directory writing.
        path, filename = self.path(key)
        created_at = self._creation_timestamp(key)
        try:
            os.makedirs(path, exist_ok=True)

        except OSError:
            # Permission error
            logger.error("Could not create directory {}".format(path))
            return False

        data = content.encode()
        if self.mode == AppriseStoreMode.HASH:
            # Stored compressed
            data = gzip.compress(data)

        else:  # AppriseStoreMode.SIMPLE
            # Update our file extenion based on our fmt
            fmt = SIMPLE_FILE_EXTENSION_MAPPING[fmt]

        try:
            # Readers only ever see the old or the new configuration
            with atomic_write(os.path.join(path, "{}.{}".format(filename, fmt)), strict=False) as f:
                f.write(data)

        except OSError:
            logger.error("Could not write configuration for KEY: {}".format(key))
            return False

        # perform tidy of any other lingering files of other type in case
        # configuration changed from TEXT -> YAML or YAML -> TEXT
        if not tidy:
            logger.debug("Kept any other copy of the configuration using KEY: %s", key)

        elif self.mode == AppriseStoreMode.HASH:
            if self.clear(key, set(apprise.CONFIG_FORMATS) - {fmt}) is False:
                # We couldn't remove an existing entry; clear what we just
                # created
                self.clear(key, {fmt})
                # fail
                return False

        elif self.clear(key, set(SIMPLE_FILE_EXTENSIONS) - {fmt}) is False:
            # We couldn't remove an existing entry; clear what we just
            # created
            self.clear(key, {fmt})
            # fail
            return False

        self._record_creation_time(key, created_at)
        return True

    def get(self, key):
        """Read the configuration identified by ``key``.

        Return ``(content, format)`` when found, ``(None, "")`` when missing,
        or ``(None, None)`` when the read fails.
        """

        if self.mode == AppriseStoreMode.DISABLED:
            # Do nothing
            return (None, "")

        # There isn't a lot of error handling done here as it is presumed most
        # of the checking has been done higher up.

        # First two characters are reserved for cache level directory writing.
        path, filename = self.path(key)
        return self._read_content(path, filename)

    def _read_content(self, path: str, filename: str) -> tuple[str | None, str | None]:
        """Read the configuration named ``filename`` inside ``path``.

        Return values match ``get()``.
        """
        # prepare our format to return
        fmt = None

        # Test the only possible hashed files we expect to find
        if self.mode == AppriseStoreMode.HASH:
            text_file = os.path.join(path, "{}.{}".format(filename, apprise.ConfigFormat.TEXT.value))
            yaml_file = os.path.join(path, "{}.{}".format(filename, apprise.ConfigFormat.YAML.value))

        else:  # AppriseStoreMode.SIMPLE
            text_file = os.path.join(path, "{}.{}".format(filename, SimpleFileExtension.TEXT))
            yaml_file = os.path.join(path, "{}.{}".format(filename, SimpleFileExtension.YAML))

        # A file that cannot be checked counts as there, so reading it reports
        # the failure instead of nothing being saved.
        if _file_exists(text_file) is not False:
            fmt = apprise.ConfigFormat.TEXT.value
            path = text_file

        elif _file_exists(yaml_file) is not False:
            fmt = apprise.ConfigFormat.YAML.value
            path = yaml_file

        else:
            # Not found; we set the fmt to something other than none as
            # an indication for the upstream handling to know that we didn't
            # fail on error
            return (None, "")

        # Initialize our content
        content = None
        if self.mode == AppriseStoreMode.HASH:
            try:
                with gzip.open(path, "rb") as f:
                    # Write our content to disk
                    content = f.read().decode()

            # A cut-short file raises EOFError, and damaged data zlib.error.
            except (OSError, UnicodeDecodeError, EOFError, zlib.error):
                # Two None values distinguish a read failure from a missing file.
                return (None, None)

        else:  # AppriseStoreMode.SIMPLE
            try:
                with open(path, "rb") as f:
                    # Write our content to disk
                    content = f.read().decode()

            except (OSError, UnicodeDecodeError):
                # Two None values distinguish a read failure from a missing file.
                return (None, None)

        # return our read content
        return (content, fmt)

    def clear(self, key: str, formats: set[str] | None = None) -> bool | None:
        """Remove content for ``key``, optionally limited by format.

        - Removing every format removes the configuration's reminders too.
        - Return ``True`` when content was removed, ``None`` when nothing
          existed, or ``False`` when removal failed.
        """
        if self.mode == AppriseStoreMode.DISABLED or formats is not None:
            return self._clear(key, formats)

        # The reminders are moved aside first and only deleted once the
        # configuration is gone, so a failure leaves both as they were.
        reminder_file = self.reminder_path(key)
        aside = reminder_file + REMOVING_SUFFIX
        with self.reminder_guard_held() as held:
            if not held:
                logger.warning("Could not lock the reminders to remove KEY: %s", key)
                return False

            # Reminders an earlier failure left aside are settled first, so
            # moving these aside never overwrites them; if that fails, stop.
            if _file_exists(aside) is not False:
                dropped = set()
                settled = self._settle_aside(aside, dropped)
                self.drop_unused_reminder_files(dropped)
                if not settled and _file_exists(aside) is not False:
                    logger.warning("Could not remove KEY: %s; reminders left aside earlier are still there", key)
                    return False

            try:
                # Set the reminders aside so nothing sends from them while the configuration goes.
                os.replace(reminder_file, aside)
                moved = True

            except FileNotFoundError:
                # No reminders to deal with.
                moved = False

            except OSError as e:
                logger.warning("Could not remove the reminders of KEY: %s", key)
                logger.debug("Reminder removal error: %s", e)
                return False

            # Then remove the configuration itself.
            response = self._clear(key)
            if not moved:
                return response

            if response is False and self.get(key)[1] != "":
                # The configuration is still there, so its reminders go back.
                try:
                    os.replace(aside, reminder_file)

                except OSError as e:
                    logger.error(
                        "The reminders of KEY: %s could not be put back; the scheduler or prune will retry", key
                    )
                    logger.debug("Reminder restore error: %s", e)

                return response

            # Read what they used before deleting them, so files nothing else
            # uses can go now.
            events = self.read_reminders(aside) or []

            # The configuration is gone. Mark the reminders finished before
            # deleting them, so recovery never brings them back, even if the
            # Config ID is saved again first.
            done = reminder_file + REMOVED_SUFFIX
            try:
                os.replace(aside, done)

            except OSError as e:
                logger.error("The removed reminders of KEY: %s could not be marked finished", key)
                logger.debug("Reminder removal error: %s", e)
                done = aside

            # Gone for good, along with any stored file only they used.
            self._remove_file(done)
            self.drop_unused_reminder_files(reminder_file_names(events))
            self.wake_scheduler()

        return response

    def recover_removed_reminders(self) -> int:
        """Finish configuration removals that stopped part way, such as on a crash.

        - Reminders whose configuration is still there go back beside it,
          joined with any saved since.
        - Reminders whose configuration is gone are removed, along with the
          stored files nothing else uses.
        - Returns how many were dealt with.
        """
        # Reminders set aside by a removal, and ones marked finished.
        suffixes = (REMINDER_SUFFIX + REMOVING_SUFFIX, REMINDER_SUFFIX + REMOVED_SUFFIX)

        # Usually there are none, so no lock is taken and nothing is written.
        # This also covers storage that is turned off or read-only.
        if not any(self.reminder_files(suffix) for suffix in suffixes):
            return 0

        handled = 0
        # The stored files of reminders removed here.
        dropped = set()
        with self.reminder_guard_held() as held:
            if not held:
                # Nothing was changed; the scheduler or prune tries again later.
                logger.warning("Could not lock the reminders to finish removals that stopped part way")
                return 0

            # Listed again under the lock, since another process may have
            # finished some meanwhile.
            for aside in self.reminder_files(suffixes[0]) + self.reminder_files(suffixes[1]):
                handled += self._settle_aside(aside, dropped)

            # Files only the removed reminders used can go now.
            self.drop_unused_reminder_files(dropped)

        return handled

    def _settle_aside(self, aside: str, dropped: set[str]) -> bool:
        """Put back or remove one set of reminders left aside.

        - Ones marked REMOVING_SUFFIX go back if their configuration is still
          there. Ones marked REMOVED_SUFFIX, or whose configuration is gone,
          are removed.
        - ``dropped``: gets the stored files of reminders removed here.
        - Returns whether it was dealt with. Hold ``reminder_guard()`` while calling.
        """
        events = self.read_reminders(aside)
        if events is None:
            # Damaged; leave it for a person to look at.
            logger.warning("Could not read the reminders left in %s", aside)
            return False

        # A ``.removed`` file is only ever deleted; a ``.removing`` one may go back.
        finished = aside.endswith(REMOVED_SUFFIX)
        reminder_file = aside[: -len(REMOVED_SUFFIX if finished else REMOVING_SUFFIX)]
        configured = False if finished else self.reminder_has_config(reminder_file)
        if configured is None:
            # Removing them on a guess could lose them; try again later.
            logger.warning("Could not tell whether %s is still configured; left %s for later", reminder_file, aside)
            return False

        if configured:
            # Keep any saved since, then add back the ones set aside.
            current = self.read_reminders(reminder_file)
            if current is None:
                logger.warning("Could not read %s; left %s for later", reminder_file, aside)
                return False

            # A reminder saved meanwhile wins over the copy set aside.
            known = {event.get("id") for event in current}
            restored = current + [event for event in events if event.get("id") not in known]
            if not self.write_reminders(reminder_file, restored):
                return False

            logger.warning("Put back %d reminder(s) left aside in %s", len(events), aside)

        else:
            # The removal finished everything else, so finish it too.
            logger.warning("Removed %d reminder(s) left aside in %s", len(events), aside)
            dropped.update(reminder_file_names(events))

        return self._remove_file(aside) is not False

    def _finish_removal(self, key: str) -> bool:
        """Finish a removal of ``key`` that stopped part way, before it is used again.

        - Reminders left aside while no configuration is saved belong to the
          one removed, so they are marked finished and never come back.
        - Ones whose configuration is still there are put back beside it.
        - Returns ``False`` when they could not be marked or put back, or when
          the files could not be checked. Hold ``reminder_guard()``.
        """
        reminder_file = self.reminder_path(key)
        aside = reminder_file + REMOVING_SUFFIX
        waiting = _file_exists(aside)
        if waiting is False:
            # Nothing left aside.
            return True

        configured = None if waiting is None else self.reminder_has_config(reminder_file)
        if configured is None:
            logger.warning("Could not check an earlier removal of KEY: %s", key)
            return False

        if configured:
            # The removal failed, so its reminders go back and are sent again.
            return self._settle_aside(aside, set())

        # The configuration is gone, so the set-aside reminders are marked for deletion.
        done = reminder_file + REMOVED_SUFFIX
        try:
            os.replace(aside, done)

        except OSError as e:
            logger.warning("Could not finish an earlier removal of KEY: %s", key)
            logger.debug("Reminder removal error: %s", e)
            return False

        # Remove them now; recovery tries again if this fails.
        dropped = set()
        self._settle_aside(done, dropped)
        self.drop_unused_reminder_files(dropped)
        return True

    def _clear(self, key: str, formats: set[str] | None = None) -> bool | None:
        """Remove content for ``key``; see ``clear()``."""
        # Default our response None
        response = None

        if self.mode == AppriseStoreMode.DISABLED:
            # Do nothing
            return response

        clear_creation = formats is None
        if formats is None:
            formats = apprise.CONFIG_FORMATS

        path, filename = self.path(key)
        for fmt in formats:
            # Eliminate any existing content if present
            try:
                # Handle failure
                os.remove(
                    os.path.join(
                        path,
                        "{}.{}".format(
                            filename,
                            (fmt if self.mode == AppriseStoreMode.HASH else SIMPLE_FILE_EXTENSION_MAPPING[fmt]),
                        ),
                    )
                )

                # If we reach here, an element was removed
                response = True

            except OSError as e:
                if e.errno != errno.ENOENT:
                    # We were unable to remove the file
                    response = False

        if clear_creation and response is not False:
            try:
                os.remove(self._creation_path(key))
            except OSError as e:
                if e.errno != errno.ENOENT:
                    response = False

        # The record of when the Config ID was last used goes too.
        if clear_creation and response is not False and self._remove_file(self.seen_path(key)) is False:
            response = False

        return response

    def clear_preserving_auth(self, key):
        """Clear content while preserving its login long enough to replace it.

        The authentication guard prevents pruning during this operation.
        """
        if self.mode == AppriseStoreMode.DISABLED:
            return False

        with self._auth_guard() as held:
            if not held:
                logger.error("Could not lock authenticated configuration deletion for KEY: %s", key)
                return False

            try:
                record = self.get_auth_record(key)
            except AuthStorageError:
                return False
            if record is None:
                return False

            result = self.clear(key)
            if result is False:
                return False

            path, filename = self.auth_path(key)
            try:
                os.utime(os.path.join(path, filename), follow_symlinks=False)
            except OSError:
                logger.error("Could not refresh authentication age for KEY: %s", key)
                return False
            return result

    def path(self, key):
        """
        returns the path and filename content should be written to based on the
        specified key
        """
        if self.mode == AppriseStoreMode.HASH:
            encoded_key = hashlib.sha224(self.salt + key.encode()).hexdigest()
            path = os.path.join(self.root, encoded_key[0:2])
            return (path, encoded_key[2:])

        else:  # AppriseStoreMode.SIMPLE
            return (self.root, key)

    def keys(self):
        """Return stored keys, including keys with only an access record or reminders.

        Those keys are listed because they are still occupied and must
        remain visible to administrators. A file whose name is not a valid
        Config ID cannot be opened, so it is logged and left out.
        """
        keys = set()
        if self.mode != AppriseStoreMode.SIMPLE:
            return []

        lock_suffix = ".lock"
        for filename in os.listdir(self.root):
            if filename.startswith("."):
                # Recover keys only from the hidden lock and reminder filename
                # formats. Other hidden files do not belong to the configuration list.
                if filename.endswith(lock_suffix) and len(filename) > len(lock_suffix) + 1:
                    keys.add(filename[1 : -len(lock_suffix)])
                # Reminders sent only to their own URLs need no configuration.
                elif filename.endswith(REMINDER_SUFFIX) and len(filename) > len(REMINDER_SUFFIX) + 1:
                    keys.add(filename[1 : -len(REMINDER_SUFFIX)])
                continue
            path = os.path.join(self.root, filename)
            if os.path.isfile(path):
                key_name = os.path.splitext(filename)[0]
                keys.add(key_name)

        unusable = {key for key in keys if not is_config_id(key)}
        if unusable:
            logger.info("Files not listed, as their names cannot be used as a Config ID: %s", sorted(unusable))

        return sorted(keys - unusable)

    def auth_path(self, key):
        """Return the directory and hidden lock filename for a key.

        The lock name does not use the config format, so switching between
        text and YAML leaves authentication unchanged.
        """
        path, filename = self.path(key)
        return path, ".{}.lock".format(filename)

    def _auth_guard(self) -> AbstractContextManager[bool]:
        """Lock rare credential writes and moves; login reads never use this.

        - Waits up to ``AUTH_GUARD_WAIT`` seconds while another holds it, so
          two changes at the same moment (such as two removals) both work.
        - Yields ``False`` if it is still held after that.
        """
        # One shared guard avoids creating a lock file for every Config ID.
        return FileLock.get(os.path.join(self.root, ".auth.guard")).hold(AUTH_GUARD_WAIT)

    def set_auth(self, key, username, password, access=Authentication.ACCESS_USER):
        """Save credentials and an access policy for a Config ID.

        Writes are atomic. Colons are rejected because Basic Auth uses one to
        separate the username and password.
        """
        if self.mode == AppriseStoreMode.DISABLED:
            return False

        # Check and hash the login before taking any lock. Hashing is slow on
        # purpose, and reminder saves for every Config ID wait on the lock.
        record = self._auth_record(key, username, password, access)
        if record is None:
            return False

        with self._auth_guard() as held:
            if not held:
                logger.error("Could not lock authentication for KEY: %s", key)
                return False

            try:
                # Wait for a reminder change in progress, so none finishes after
                # the login or its access has changed.
                with self.reminder_guard():
                    saved = self._write_auth_record(key, record)
                    if saved:
                        # The scheduler skips the reminders of a disabled
                        # configuration, so it looks again once access may have changed.
                        self.wake_scheduler()

                    return saved
            except OSError:
                logger.error("Could not lock reminders for KEY: %s", key)
                return False

    @staticmethod
    def _auth_record(key: str, username: str | None, password: str, access: str) -> ConfigAuthRecord | None:
        """Build the login record to save, or ``None`` when it is not valid."""

        if access not in Authentication.ACCESS_CHOICES:
            logger.error("Unsupported configuration access for KEY: %s", key)
            return None

        if username is None:
            username = ""
        if not isinstance(username, str) or not isinstance(password, str):
            logger.error("Credentials must be text for KEY: %s", key)
            return None

        # Normalize usernames while leaving passwords exactly as supplied.
        username = username.strip()
        if ":" in username:
            logger.error("Username cannot contain ':' for KEY: {}".format(key))
            return None

        try:
            # Django's password hasher adds a unique salt.
            digest = make_password("{}:{}".format(username, password))

        except UnicodeError:
            # Both values are text here; only characters that cannot be encoded, such as a lone surrogate, fail.
            logger.error("Could not hash authentication credentials for KEY: {}".format(key))
            return None

        return ConfigAuthRecord(access=access, username=username, digest=digest)

    def set_access(self, key, access):
        """Change access without replacing credentials.

        New public and disabled records may omit credentials. The other modes
        require an existing login so they never become unintentionally
        accessible.
        """
        if self.mode == AppriseStoreMode.DISABLED or access not in Authentication.ACCESS_CHOICES:
            return False

        with self._auth_guard() as held:
            if not held:
                logger.error("Could not lock access policy for KEY: %s", key)
                return False

            try:
                # Wait for a reminder change in progress, so none finishes after
                # the access has changed.
                with self.reminder_guard():
                    try:
                        record = self.get_auth_record(key)
                    except AuthStorageError:
                        return False

                    # Without a login, only access that needs no password can be set.
                    if record is None:
                        if access not in {
                            Authentication.ACCESS_PUBLIC,
                            Authentication.ACCESS_DISABLED,
                        }:
                            return False
                        record = ConfigAuthRecord(access=access)
                    else:
                        if record.digest is None and access not in {
                            Authentication.ACCESS_PUBLIC,
                            Authentication.ACCESS_DISABLED,
                        }:
                            return False
                        # Keep the login as it is and change only its access.
                        record = ConfigAuthRecord(
                            access=access,
                            username=record.username,
                            digest=record.digest,
                        )
                    saved = self._write_auth_record(key, record)
                    if saved:
                        # The scheduler skips the reminders of a disabled
                        # configuration, so it looks again once access may have changed.
                        self.wake_scheduler()

                    return saved
            except OSError:
                logger.error("Could not lock reminders for KEY: %s", key)
                return False

    def _write_auth_record(self, key, record):
        """Atomically replace one access record."""

        # Replace the lock atomically so readers never see a partial record.
        path, filename = self.auth_path(key)
        try:
            os.makedirs(path, exist_ok=True)

        except OSError:
            logger.error("Could not create directory {}".format(path))
            return False

        try:
            with atomic_write(os.path.join(path, filename), "w", strict=False) as f:
                f.write(
                    dumps(
                        {
                            "access": record.access,
                            "username": record.username,
                            "digest": record.digest,
                        },
                        separators=(",", ":"),
                    )
                )

        except OSError:
            logger.error("Could not write authentication for KEY: {}".format(key))
            return False

        return True

    def get_auth_record(self, key):
        """Return a key's saved access record, or ``None`` when absent."""
        path, filename = self.auth_path(key)
        return self._read_auth_record(os.path.join(path, filename), key)

    @staticmethod
    def _read_auth_record(full_path: str, key: str) -> ConfigAuthRecord | None:
        """Read and check one access record file, or return ``None`` when absent."""
        try:
            with open(full_path) as f:
                stored = f.read().strip()

        except FileNotFoundError:
            return None

        except (OSError, UnicodeDecodeError) as e:
            logger.error("Could not read authentication for KEY: {} ({})".format(key, e))
            raise AuthStorageError(str(e)) from e

        try:
            record = loads(stored)
            access = record["access"]
            username = record["username"]
            digest = record["digest"]
            if (
                access not in Authentication.ACCESS_CHOICES
                or (username is None) != (digest is None)
                or (username is not None and not isinstance(username, str))
                or (digest is not None and not isinstance(digest, str))
                or (
                    digest is None
                    and access
                    not in {
                        Authentication.ACCESS_PUBLIC,
                        Authentication.ACCESS_DISABLED,
                    }
                )
            ):
                raise ValueError

        # A damaged file nested very deeply runs out of stack.
        except (KeyError, TypeError, ValueError, RecursionError):
            logger.error("Could not decode authentication for KEY: {}".format(key))
            raise AuthStorageError("Invalid authentication record") from None

        return ConfigAuthRecord(access=access, username=username, digest=digest)

    def get_auth(self, key):
        """Return a key's credential digest, or ``None`` when unlocked."""
        record = self.get_auth_record(key)
        return None if record is None else record.digest

    def has_auth(self, key):
        """Return whether a key is protected, treating unreadable locks as protected."""
        try:
            return self.get_auth(key) is not None

        except AuthStorageError:
            return True

    def verify_auth(self, key, username, password):
        """Check credentials, rejecting missing or unreadable locks."""
        try:
            record = self.get_auth_record(key)

        except AuthStorageError:
            return False

        if record is None:
            return False

        if record.digest is None:
            return False

        return Authentication.credential_verifier.verify(
            key,
            username,
            password,
            record.username,
            record.digest,
        )

    def clear_auth(self, key):
        """Remove a key's lock file.

        Returns None when absent, True when removed, and False on error.
        """
        # Most Config IDs have no login. Leaving out the shared guard for
        # them keeps removals from queuing behind each other for nothing.
        # A login saved at this same moment is kept, just as if it had been
        # saved right after; the guard allows that order too, and pruning
        # removes a login whose configuration is gone.
        path, filename = self.auth_path(key)
        try:
            os.lstat(os.path.join(path, filename))

        except (FileNotFoundError, NotADirectoryError):
            return None

        except OSError as e:
            # It may still be there, so try to remove it anyway
            logger.debug("Could not check authentication for KEY: %s (%s)", key, e)

        with self._auth_guard() as held:
            if not held:
                return False

            try:
                # Wait for a reminder change in progress, so none finishes after
                # the login is gone.
                with self.reminder_guard():
                    removed = self._clear_auth(key)
                    if removed:
                        # The scheduler skips the reminders of a disabled
                        # configuration, so it looks again once access may have changed.
                        self.wake_scheduler()

                    return removed
            except OSError:
                logger.error("Could not lock reminders for KEY: %s", key)
                return False

    def _clear_auth(self, key):
        """Remove one lock while the caller holds its credential guard."""
        path, filename = self.auth_path(key)
        try:
            os.remove(os.path.join(path, filename))
            return True

        except OSError as e:
            if e.errno != errno.ENOENT:
                return False
            return None

    def prune_unused_locks(self, older_than_seconds):
        """Remove old access records that have no matching configuration.

        HASH mode is scanned directly because its original keys are hidden.
        Empty hash directories are removed after their stale locks are gone.
        """
        if self.mode == AppriseStoreMode.DISABLED:
            return 0

        # Share the credential guard so pruning cannot delete a fresh lock.
        with self._auth_guard() as held:
            if not held:
                logger.error("Could not lock authentication pruning")
                return 0

            try:
                # A reminder saved meanwhile keeps the access record beside it.
                with self.reminder_guard():
                    return self._prune_unused_locks(older_than_seconds)
            except OSError as e:
                logger.error("Could not lock reminders for authentication pruning (%s)", e)
                return 0

    def _prune_unused_locks(self, older_than_seconds):
        """Prune stale locks while the shared credential guard is held."""

        # Match only the filenames created by each storage mode.
        hash_name_pattern = re.compile(r"^[0-9a-f]{54}$")

        if self.mode == AppriseStoreMode.HASH:
            # HASH lock files live under root/<prefix>/.<remainder>.lock.
            content_extensions = (apprise.ConfigFormat.TEXT.value, apprise.ConfigFormat.YAML.value)
            name_pattern = hash_name_pattern
            lock_dirs = []
            if os.path.isdir(self.root):
                try:
                    # Keep directory metadata so symlinks can be skipped.
                    with os.scandir(self.root) as it:
                        entries = list(it)

                except OSError as e:
                    logger.warning("Could not list directory {} while pruning: {}".format(self.root, e))
                    entries = []

                for entry in entries:
                    if not HASH_PREFIX_RE.match(entry.name):
                        continue
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            lock_dirs.append(entry.path)

                    except OSError:
                        continue

        else:  # AppriseStoreMode.SIMPLE
            content_extensions = (SimpleFileExtension.TEXT, SimpleFileExtension.YAML)
            name_pattern = IS_CONFIG_ID
            lock_dirs = [self.root] if os.path.isdir(self.root) else []

        lock_suffix = ".lock"
        now = datetime.now().timestamp()
        pruned = 0
        for directory in lock_dirs:
            try:
                filenames = os.listdir(directory)

            except OSError as e:
                logger.warning("Could not list directory {} while pruning: {}".format(directory, e))
                continue

            for filename in filenames:
                if not (filename.startswith(".") and filename.endswith(lock_suffix)):
                    continue

                # Strip the leading '.' and trailing '.lock'.
                name = filename[1 : -len(lock_suffix)]
                if not name_pattern.match(name):
                    continue

                lock_path = os.path.join(directory, filename)
                try:
                    age = now - os.path.getmtime(lock_path)

                except OSError:
                    continue

                if age < older_than_seconds:
                    continue

                # Reminders count too: one sent only to its own URLs needs no
                # configuration, and its access record still decides if it runs.
                # So does a file that cannot be checked, as it may be there.
                has_content = any(
                    _file_exists(os.path.join(directory, "{}.{}".format(name, ext))) is not False
                    for ext in content_extensions
                ) or (_file_exists(os.path.join(directory, ".{}{}".format(name, REMINDER_SUFFIX))) is not False)
                if has_content:
                    continue

                try:
                    os.remove(lock_path)

                except OSError as e:
                    logger.error("Could not prune stale unused authentication lock: {} ({})".format(name, e))
                    continue

                logger.info("Pruned stale unused authentication lock: {}".format(name))
                pruned += 1

                # An administrator's limits belong to the same unused Config ID.
                self._remove_file(os.path.join(directory, ".{}{}".format(name, LIMITS_SUFFIX)))

            if self.mode == AppriseStoreMode.HASH:
                try:
                    # rmdir succeeds only when no configuration, lock, or
                    # concurrent file remains, so it cannot remove content.
                    os.rmdir(directory)
                except OSError as e:
                    if e.errno not in (errno.ENOENT, errno.ENOTEMPTY):
                        logger.warning("Could not remove empty directory %s (%s)", directory, e)

        return pruned

    def _content_paths(self, key):
        """Return the text and YAML paths for a Config ID."""
        path, filename = self.path(key)
        if self.mode == AppriseStoreMode.HASH:
            ext_text, ext_yaml = apprise.ConfigFormat.TEXT.value, apprise.ConfigFormat.YAML.value
        else:  # AppriseStoreMode.SIMPLE
            ext_text, ext_yaml = SimpleFileExtension.TEXT, SimpleFileExtension.YAML
        return (
            os.path.join(path, "{}.{}".format(filename, ext_text)),
            os.path.join(path, "{}.{}".format(filename, ext_yaml)),
        )

    def _creation_path(self, key):
        """Return the hidden file that preserves the Config ID's creation time."""
        path, filename = self.path(key)
        return os.path.join(path, ".{}.created".format(filename))

    def _creation_timestamp(self, key):
        """Return the preserved creation time, falling back to existing content."""
        try:
            return os.path.getmtime(self._creation_path(key))
        except OSError:
            pass

        timestamps = []
        for path in self._content_paths(key):
            try:
                file_stat = os.stat(path)
            except OSError:
                continue
            timestamps.append(min(file_stat.st_ctime, file_stat.st_mtime))
        return min(timestamps) if timestamps else None

    def _record_creation_time(self, key, timestamp=None):
        """Create the timestamp marker once without replacing an existing one."""
        marker = self._creation_path(key)
        try:
            descriptor = os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            return
        except OSError as e:
            logger.warning("Could not preserve creation time for KEY %s (%s)", key, e)
            return

        with suppress(OSError):
            os.close(descriptor)
        if timestamp is not None:
            try:
                os.utime(marker, (timestamp, timestamp))
            except OSError as e:
                logger.warning("Could not restore creation time for KEY %s (%s)", key, e)

    def get_file_times(self, key, zone=None):
        """Return stable creation and current modification times, when available.

        - ``zone``: the timezone name to show them in; the server's own when left out.
        """
        if self.mode == AppriseStoreMode.DISABLED:
            return (None, None)

        for path in self._content_paths(key):
            try:
                file_stat = os.stat(path)
            except FileNotFoundError:
                continue
            except OSError:
                return (None, None)

            return (
                _configured_datetime(self._creation_timestamp(key) or file_stat.st_ctime, zone),
                _configured_datetime(file_stat.st_mtime, zone),
            )

        return (None, None)

    def move(self, from_key, to_key):
        """Move a configuration and its access record to another key.

        A key with only an access record or reminders moves without
        configuration content. The result is a
        ``MoveResult`` value describing success, absence, conflict, or failure.
        """
        if self.mode == AppriseStoreMode.DISABLED:
            return MoveResult.FAILED

        # Guard the source and destination without locking routine logins.
        with self._auth_guard() as held:
            if not held:
                logger.error("Could not lock configuration move from %s to %s", from_key, to_key)
                return MoveResult.FAILED

            try:
                # Keep reminder updates from writing to the old key mid-move.
                with self.reminder_guard():
                    # A removal of either key that stopped part way is finished
                    # first, so the reminders left aside move with their configuration.
                    settled = self._finish_removal(from_key) and self._finish_removal(to_key)
                    result = self._move(from_key, to_key) if settled else MoveResult.FAILED

                if result == MoveResult.MOVED and os.path.isfile(self.reminder_path(to_key)):
                    # The scheduler must find the reminders under its new name.
                    self.wake_scheduler()
                return result
            except OSError as e:
                logger.error("Could not lock configuration move from %s to %s (%s)", from_key, to_key, e)
                return MoveResult.FAILED

    def _move(self, from_key, to_key):
        """Move content after proving every source file can be renamed."""

        src_text, src_yaml = self._content_paths(from_key)
        dst_text, dst_yaml = self._content_paths(to_key)
        src_lock_dir, src_lock_name = self.auth_path(from_key)
        dst_lock_dir, dst_lock_name = self.auth_path(to_key)
        src_lock = os.path.join(src_lock_dir, src_lock_name)
        dst_lock = os.path.join(dst_lock_dir, dst_lock_name)
        src_created = self._creation_path(from_key)
        dst_created = self._creation_path(to_key)

        candidates = [
            (src_text, dst_text),
            (src_yaml, dst_yaml),
            (src_lock, dst_lock),
            (src_created, dst_created),
        ]
        # Reminders, limits and the last-used stamp follow the configuration.
        candidates.extend(
            (self._sidecar_path(from_key, suffix), self._sidecar_path(to_key, suffix))
            for suffix in (REMINDER_SUFFIX, LIMITS_SUFFIX, SEEN_SUFFIX)
        )

        # Each file is looked up once. One that cannot be checked could be left
        # behind, such as the login that protects the configuration.
        present = {path: _file_exists(path) for pair in candidates for path in pair}
        if None in present.values():
            logger.error("Could not check the files to move KEY %s to %s", from_key, to_key)
            return MoveResult.FAILED

        # Reminders sent only to their own URLs need no configuration, so they
        # are enough to move on their own.
        if not any(present[path] for path in (src_text, src_yaml, src_lock, self.reminder_path(from_key))):
            return MoveResult.NOT_FOUND

        # A last-used stamp left beside no reminders is stale, not a conflict.
        dst_seen = self._sidecar_path(to_key, SEEN_SUFFIX)
        if present[dst_seen] and not present[self.reminder_path(to_key)]:
            present[dst_seen] = self._remove_file(dst_seen) is False

        if any(present[destination] for _, destination in candidates):
            return MoveResult.CONFLICT

        sources = [(source, destination) for source, destination in candidates if present[source]]

        staged = []
        published = []
        try:
            # Stage every source before publishing any destination files.
            for source, destination in sources:
                os.makedirs(os.path.dirname(destination), exist_ok=True)
                descriptor, stage = tempfile.mkstemp(prefix=".move-source-", dir=os.path.dirname(source))
                os.close(descriptor)
                try:
                    os.replace(source, stage)
                except OSError:
                    with suppress(OSError):
                        os.remove(stage)
                    raise
                staged.append((stage, source, destination))

            # Publish the lock before content so a destination is never briefly
            # readable without the source's authentication.
            staged.sort(key=lambda item: not item[2].endswith(".lock"))
            for stage, _source, destination in staged:
                try:
                    os.link(stage, destination)
                except FileExistsError:
                    raise
                except OSError as e:
                    if not self._exclusive_copy(stage, destination):
                        raise AppriseAPIStorageError("could not publish staged move") from e
                published.append(destination)

        except OSError as e:
            logger.error("Could not move KEY %s to %s (%s)", from_key, to_key, e)
            for destination in reversed(published):
                with suppress(OSError):
                    os.remove(destination)
            # The login goes back first, so its configuration is never unprotected
            staged.sort(key=lambda item: not item[2].endswith(".lock"))
            for stage, source, _destination in staged:
                try:
                    os.replace(stage, source)
                except OSError as rollback_error:
                    logger.error("Could not restore move source %s (%s)", source, rollback_error)
            destination_exists = any(os.path.isfile(path) for path in (dst_text, dst_yaml, dst_lock))
            return MoveResult.CONFLICT if destination_exists else MoveResult.FAILED

        # Cleanup failures leave only hidden staging files.
        for stage, _source, _destination in staged:
            try:
                os.remove(stage)
            except OSError as e:
                logger.warning("Could not remove completed move staging file %s (%s)", stage, e)

        return MoveResult.MOVED

    def _exclusive_copy(self, src_file, dst_file):
        """Copy a file without replacing a destination created concurrently."""
        tmp_path = None
        try:
            # Copy beside the destination, then publish with a hard link.
            # os.link() is the no-replace step that closes the TOCTOU gap.
            fd, tmp_path = tempfile.mkstemp(prefix=".move-", dir=os.path.dirname(dst_file))
            os.close(fd)
            shutil.copy2(src_file, tmp_path)
            os.link(tmp_path, dst_file)

        except OSError as e:
            logger.error("Could not copy {} to {} ({})".format(src_file, dst_file, e))
            return False

        finally:
            if tmp_path:
                with suppress(OSError):
                    os.remove(tmp_path)

        return True

    def reminder_path(self, key: str) -> str:
        """Return the hidden file that holds a Config ID's reminders."""
        return self._sidecar_path(key, REMINDER_SUFFIX)

    def reminder_files(
        self, suffix: str = REMINDER_SUFFIX, complete: bool = False, quiet: bool = False
    ) -> list[str] | None:
        """Return every reminder file in the configuration directory.

        - ``suffix``: the ending to look for; reminders being removed end in
          REMINDER_SUFFIX + REMOVING_SUFFIX.
        - ``complete``: return ``None`` when a directory could not be listed,
          rather than leaving its files out.
        - ``quiet``: a folder already reported as unreadable is only logged
          at debug level.
        """
        if self.mode == AppriseStoreMode.DISABLED:
            return []

        level = logging.DEBUG if quiet else logging.WARNING
        # SIMPLE mode keeps every file directly in the root.
        directories = [self.root]
        if self.mode == AppriseStoreMode.HASH:
            # HASH reminder files live under root/<prefix>/.<remainder>.reminders.
            try:
                with os.scandir(self.root) as it:
                    # Only the two-character prefix folders, and never a link to one.
                    directories = [
                        entry.path
                        for entry in it
                        if HASH_PREFIX_RE.match(entry.name) and entry.is_dir(follow_symlinks=False)
                    ]

            except FileNotFoundError:
                return []

            except OSError as e:
                logger.log(level, "Could not list reminders in %s", self.root)
                logger.debug("Reminder listing error: %s", e)
                return None if complete else []

        # Gather the hidden reminder files from each directory.
        files = []
        for directory in directories:
            try:
                # The names in one folder; a folder that cannot be read is skipped.
                names = os.listdir(directory)

            except FileNotFoundError:
                # Never made, or removed since it was found, so it holds none.
                continue

            except OSError as e:
                logger.log(level, "Could not list reminders in %s", directory)
                logger.debug("Reminder listing error: %s", e)
                if complete:
                    return None
                continue

            # A match looks like ".<name>.reminders", with a name of at least one character.
            files.extend(
                os.path.join(directory, name)
                for name in names
                if name.startswith(".") and name.endswith(suffix) and len(name) > len(suffix) + 1
            )

        # Sorted, so the files are always read in the same order.
        return sorted(files)

    def reminder_has_config(self, reminder_file: str) -> bool | None:
        """Return whether a configuration is saved beside a reminder file.

        - Returns ``None`` when that cannot be told.
        """
        # ".<name>.reminders" -> "<name>"
        path, name = os.path.split(reminder_file)
        name = name[1 : -len(REMINDER_SUFFIX)]

        # The configuration is saved as either text or YAML.
        if self.mode == AppriseStoreMode.HASH:
            extensions = (apprise.ConfigFormat.TEXT.value, apprise.ConfigFormat.YAML.value)
        else:  # AppriseStoreMode.SIMPLE
            extensions = (SimpleFileExtension.TEXT, SimpleFileExtension.YAML)
        found = [_file_exists(os.path.join(path, "{}.{}".format(name, ext))) for ext in extensions]
        if True in found:
            return True

        # One that could not be checked may be the configuration.
        return None if None in found else False

    def reminder_config(self, reminder_file: str) -> tuple[str | None, str | None]:
        """Read the configuration stored beside a reminder file.

        The scheduler uses this because HASH mode hides the original key.
        Return values match ``get()``.
        """
        # ".<name>.reminders" -> "<name>", the configuration's own file name.
        path, name = os.path.split(reminder_file)
        return self._read_content(path, name[1 : -len(REMINDER_SUFFIX)])

    def release_user_reminders(self, key: str, keep: bool) -> tuple[list[dict], list[dict]] | None:
        """Deal with the reminders a Config ID's user added once their login is removed.

        - ``keep``: hand them to the administrator instead of removing them.
        - Removing a repeating reminder also removes the one-offs that replaced
          some of its times, the same as deleting it.
        - Removing a one-off gives the time it replaced back to its repeating
          reminder.
        - Returns the reminders as they were and as they are now, read and
          saved under one lock, or ``None`` when the lock could not be taken
          or the file could not be read or saved.
        """
        reminder_file = self.reminder_path(key)
        with self.reminder_guard_held() as held:
            if not held:
                logger.warning("Could not lock the reminders of KEY: %s", key)
                return None

            events = self.read_reminders(reminder_file)
            if events is None:
                return None

            # One whose ID was lost or damaged on disk is given a new one, so it
            # is never taken for another reminder below.
            unnamed = [event for event in events if not event.get("id") or not isinstance(event["id"], str)]
            for event in unnamed:
                event["id"] = uuid4().hex
                logger.warning("REMINDER - Gave a reminder in %s a new ID; its own was damaged", reminder_file)

            # A copy of each, as the ones below are changed in place.
            before = [dict(event) for event in events]

            # Nothing more to do when the user added none.
            if not any(event.get("owner") == "user" for event in events):
                return (before, events) if not unnamed or self.write_reminders(reminder_file, events) else None

            # Keeping them: the administrator now owns every reminder.
            if keep:
                for event in events:
                    event["owner"] = "admin"

                return (before, events) if self.write_reminders(reminder_file, events) else None

            # The IDs of the user's reminders, which are being removed.
            removed = {event.get("id") for event in events if event.get("owner") == "user"}

            # The (series ID, time) pairs those one-offs stood in for. Anything
            # else saved there was damaged on disk, and stood in for nothing.
            replaced = {
                (event["series"], event["occurrence"])
                for event in events
                if event.get("id") in removed
                and isinstance(event.get("series"), str)
                and is_moment(event.get("occurrence"))
            }
            # Drop the user's reminders and any one-off that stood in for one of their series.
            events = [
                event
                for event in events
                if event.get("id") not in removed
                and not (isinstance(event.get("series"), str) and event["series"] in removed)
            ]

            # Give each remaining series back the times a removed one-off had taken.
            now = datetime.now(UTC)
            for event in events:
                skipped = event.get("skip")
                if not isinstance(skipped, list):
                    # It skips nothing, or the list was damaged on disk.
                    continue

                skip = [due for due in skipped if not is_moment(due) or (event.get("id"), due) not in replaced]
                if len(skip) < len(skipped):
                    event["skip"] = skip
                    # A time given back may now be the next one to send. One
                    # too damaged to work out keeps the time it has.
                    with suppress(*DAMAGED_ERRORS):
                        moment = int(now.timestamp())
                        if not is_waiting(event, moment):
                            event["next"] = next_run(event, now)

                        plan_nudges(event, moment, keep_waiting=True)

            return (before, events) if self.write_reminders(reminder_file, events) else None

    def reminder_access(self, reminder_file: str) -> str | None:
        """Return the saved access of the configuration beside a reminder file.

        - ``None`` means there is no access record, so the administrator manages it.
        - Raises ``AuthStorageError`` when the record is damaged.
        """
        # The access record sits beside it as ".<name>.lock".
        record = self._read_auth_record(reminder_file[: -len(REMINDER_SUFFIX)] + ".lock", reminder_file)
        return None if record is None else record.access

    @contextmanager
    def reminder_guard(self) -> Iterator[None]:
        """Hold the lock that keeps reminder updates from overlapping.

        - Waits up to ``REMINDER_GUARD_WAIT`` seconds, pausing between tries
          so gevent runs other requests meanwhile.
        - Raises ``OSError`` when it is still busy after that, or cannot be
          taken at all (such as on a read-only store).
        """
        with self.reminder_guard_held() as held:
            if not held:
                # The reason was logged already.
                raise OSError("Could not take the reminder lock")

            yield

    @contextmanager
    def reminder_guard_held(self) -> Iterator[bool]:
        """Hold the same lock as ``reminder_guard()``, but never raise.

        - Yields True while it is held.
        - Yields False when it could not be taken; the reason was logged
          already. The block still runs and decides what to do.
        """
        with self.reminder_lock().hold(REMINDER_GUARD_WAIT) as held:
            yield held

    def reminder_lock(self) -> FileLock:
        """Return the lock shared by every change to reminders or configurations."""
        # One lock file in the root covers every Config ID's reminders.
        return FileLock.get(os.path.join(self.root, ".reminder.guard"))

    @staticmethod
    def read_reminders(reminder_file: str, quiet: bool = False) -> list[dict] | None:
        """Return the events stored in a reminder file.

        - A missing file returns an empty list.
        - An unreadable or damaged file returns ``None``.
        - ``quiet``: a failure already reported is only logged at debug level.
        """
        level = logging.DEBUG if quiet else logging.WARNING
        try:
            with open(reminder_file, encoding="utf-8") as f:
                data = loads(f.read())

        except FileNotFoundError:
            return []

        # Very deeply nested JSON (a damaged file) runs out of stack.
        except (OSError, ValueError, RecursionError) as e:
            logger.log(level, "Could not read reminders %s", reminder_file)
            logger.debug("Reminder read error: %s", e)
            return None

        # The file looks like {"version": 1, "events": [...]}.
        events = data.get("events") if isinstance(data, dict) else None
        if not isinstance(events, list):
            logger.log(level, "Ignored damaged reminders %s", reminder_file)
            return None

        # Anything in the list that is not a reminder is left out.
        return [event for event in events if isinstance(event, dict)]

    def write_reminders(self, reminder_file: str, events: list[dict], quiet: bool = False, wake: bool = True) -> bool:
        """Replace a reminder file in one step, then wake the scheduler.

        - An empty list removes the file.
        - ``quiet``: log a failure at debug level, as it was reported already.
        - ``wake``: mark reminders as changed and wake the scheduler. The
          scheduler turns this off for its own saves, as it already knows
          what it changed.
        - Hold ``reminder_guard()`` while calling.
        """
        # No reminders left: remove the file rather than saving an empty one.
        if not events:
            removed = self._remove_file(reminder_file, quiet=quiet)
            if removed and wake:
                self.wake_scheduler()

            if removed is not False and reminder_file.endswith(REMINDER_SUFFIX):
                # When it was last used only matters while it has reminders;
                # an old stamp would make new ones look idle at once.
                self._remove_file(reminder_file[: -len(REMINDER_SUFFIX)] + SEEN_SUFFIX)

            return removed is not False

        if not self._replace_json(reminder_file, {"version": REMINDER_VERSION, "events": events}, quiet=quiet):
            return False

        # The scheduler reads the change so its next wake-up time stays right.
        if wake:
            self.wake_scheduler()

        return True

    @staticmethod
    def _remove_file(path: str, quiet: bool = False) -> bool | None:
        """Remove a file. Return ``None`` when it was already gone, ``False`` on failure.

        - ``quiet``: log a failure at debug level, as it was reported already.
        """
        try:
            os.remove(path)

        except FileNotFoundError:
            return None

        except OSError as e:
            logger.log(logging.DEBUG if quiet else logging.WARNING, "Could not remove %s", path)
            logger.debug("Removal error: %s", e)
            return False

        return True

    @staticmethod
    def _replace_json(path: str, data: dict, quiet: bool = False) -> bool:
        """Write JSON to a file in one step, so readers never see half of it.

        - ``quiet``: log a failure at debug level, as it was reported already.
        """
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with atomic_write(path, "w", encoding="utf-8", strict=False) as f:
                f.write(dumps(data, separators=(",", ":")))

        except OSError as e:
            logger.log(logging.DEBUG if quiet else logging.WARNING, "Could not write %s", path)
            logger.debug("Write error: %s", e)
            return False

        return True

    def _sidecar_path(self, key: str, suffix: str) -> str:
        """Return a hidden file kept beside a Config ID's configuration."""
        # e.g. "<dir>/abc.text" -> "<dir>/.abc.reminders"
        path, filename = self.path(key)
        return os.path.join(path, ".{}{}".format(filename, suffix))

    def limits_path(self, key: str) -> str:
        """Return the hidden file that holds a Config ID's limits."""
        return self._sidecar_path(key, LIMITS_SUFFIX)

    def get_limits(self, key: str) -> dict | None:
        """Return the limits an administrator saved for a Config ID.

        - An empty dict means none were saved.
        - ``None`` means the file could not be read.
        """
        try:
            with open(self.limits_path(key), encoding="utf-8") as f:
                limits = loads(f.read())

        except FileNotFoundError:
            return {}

        except (OSError, ValueError) as e:
            logger.warning("Could not read limits for KEY: %s", key)
            logger.debug("Limits read error: %s", e)
            return None

        # Anything other than a JSON object is treated as damaged.
        return limits if isinstance(limits, dict) else None

    def set_limits(self, key: str, limits: dict) -> bool:
        """Save a Config ID's limits, removing the file when none are left."""
        if not limits:
            return self._remove_file(self.limits_path(key)) is not False

        return self._replace_json(self.limits_path(key), limits)

    def seen_path(self, key: str) -> str:
        """Return the hidden file touched whenever a Config ID is used."""
        return self._sidecar_path(key, SEEN_SUFFIX)

    def note_use(self, key: str) -> None:
        """Record that a Config ID was used, at most once a day.

        Only kept when idle reminders are paused and the key has reminders.
        """
        # Nothing to track when idle pausing is off or the key has no reminders.
        if settings.APPRISE_REMINDER_IDLE_DAYS <= 0 or not os.path.isfile(self.reminder_path(key)):
            return

        path = self.seen_path(key)
        try:
            # Already touched within the last day (86400 seconds).
            if time.time() - os.path.getmtime(path) < 86400:
                return

        except OSError:
            # Not touched before, so create it below.
            pass

        # Create the file if needed, then set its time to now.
        if not touch(path):
            logger.warning("Could not record use of KEY: %s", key)

    @staticmethod
    def reminder_seen(reminder_file: str) -> float | None:
        """Return when the Config ID beside a reminder file was last used.

        A Config ID never recorded starts counting now. ``None`` means the
        record could not be read or started.
        """
        # ".<name>.reminders" -> ".<name>.seen"
        path = reminder_file[: -len(REMINDER_SUFFIX)] + SEEN_SUFFIX
        try:
            # Opening to append creates a missing file without changing an existing one.
            with open(path, "a"):
                return os.path.getmtime(path)

        except OSError as e:
            logger.warning("Could not read when %s was last used", reminder_file)
            logger.debug("Use record error: %s", e)
            return None

    def reminder_file_path(self, digest: str) -> str:
        """Return where a stored reminder attachment lives.

        - Raises ``AppriseAPIImproperlyConfigured`` for a name that is not a
          stored file's, so no path outside the store is ever made.
        """
        if not isinstance(digest, str) or not REMINDER_FILE_NAME_RE.fullmatch(digest):
            raise AppriseAPIImproperlyConfigured("Not the name of a stored reminder file")

        return os.path.join(self.root, REMINDER_FILES_DIR, digest)

    def reminder_file_stored(self, digest: str) -> bool:
        """Return whether a reminder attachment is in the store."""
        try:
            return os.path.isfile(self.reminder_file_path(digest))

        except AppriseAPIImproperlyConfigured:
            return False

    @staticmethod
    def reminder_file_digest(source: str) -> tuple[str, int] | None:
        """Return the SHA-256 name and size a file would be stored under.

        Nothing is copied. Returns ``None`` when the file cannot be read.
        """
        digest = hashlib.sha256()
        size = 0
        try:
            # Read in 64 KB pieces, hashing and counting the bytes on the way.
            with open(source, "rb") as src:
                for chunk in iter(lambda: src.read(65536), b""):
                    digest.update(chunk)
                    size += len(chunk)

        except OSError as e:
            logger.warning("Could not read a reminder attachment")
            logger.debug("Reminder attachment error: %s", e)
            return None

        return digest.hexdigest(), size

    def store_reminder_file(self, source: str, known: tuple[str, int] | None = None) -> tuple[str, int] | None:
        """Copy a file into the reminder file store.

        - Returns its SHA-256 name and size, or ``None`` when it could not be stored.
        - A file already stored is kept and marked fresh, so pruning leaves it
          alone while the reminder using it is saved. One of the wrong size
          (cut short, such as by a power cut) is replaced.
        - ``known``: its name and size when already worked out. A file stored
          under that name and size is then only marked fresh, without reading
          ``source`` again.
        """
        directory = os.path.join(self.root, REMINDER_FILES_DIR)
        if known is not None:
            stored = os.path.join(directory, known[0])
            # Not stored (or not as it should be): copied below instead.
            with suppress(OSError):
                if os.path.getsize(stored) == known[1]:
                    os.utime(stored)
                    return known

        tmp_path = None
        try:
            os.makedirs(directory, exist_ok=True)
            fd, tmp_path = tempfile.mkstemp(prefix=".tmp-", dir=directory)
            digest = hashlib.sha256()
            size = 0

            # Copy in 64 KB pieces, hashing and counting the bytes on the way.
            with open(source, "rb") as src, os.fdopen(fd, "wb") as dst:
                for chunk in iter(lambda: src.read(65536), b""):
                    digest.update(chunk)
                    dst.write(chunk)
                    size += len(chunk)

                # On disk before it takes its name, so a crash never leaves
                # a short file that later uploads would reuse.
                dst.flush()
                sync_file(dst.fileno())

            # The file is named by its hash, so the same content is stored only once.
            target = os.path.join(directory, digest.hexdigest())
            if os.path.isfile(target) and os.path.getsize(target) == size:
                # Already stored: mark it fresh and drop the copy below.
                os.utime(target)
            else:
                os.replace(tmp_path, target)
                # Moved into place, so there is no temporary copy to remove.
                tmp_path = None

                try:
                    # Put its new name on disk too, so a reminder saved next
                    # never points at a file a power cut took away.
                    sync_dir(directory)

                except OSError as e:
                    # Stored and usable; it only may not survive a crash.
                    logger.debug("Reminder attachment store could not be synced: %s", e)

        except OSError as e:
            logger.warning("Could not store a reminder attachment")
            logger.debug("Reminder attachment error: %s", e)
            return None

        finally:
            if tmp_path:
                with suppress(OSError):
                    os.remove(tmp_path)

        return digest.hexdigest(), size

    @staticmethod
    def is_moment_recent(moment: Any, cutoff: float) -> bool:
        """Return whether a saved UNIX timestamp is after ``cutoff``.

        - One damaged on disk counts as recent, so nothing is lost over it.
        """
        return bool(moment) and (not isinstance(moment, int | float) or moment > cutoff)

    @classmethod
    def is_result_recent(cls, last: Any, cutoff: float) -> bool:
        """Return whether a saved result (``last``) is from after ``cutoff``, as in ``is_moment_recent()``."""
        return cls.is_moment_recent(last.get("at"), cutoff) if isinstance(last, dict) else bool(last)

    def prune_finished_reminders(self, older_than_seconds: int) -> int:
        """Remove reminders that have nothing left to send.

        - A reminder is finished once it has no next time: a sent one-off, or a
          repeating reminder past its end date or count. One with a nudge
          still to send is not finished.
        - It is kept for ``older_than_seconds`` after it last changed or sent,
          so it can still be seen, copied or edited.
        - Paused reminders are kept, since someone chose to stop them.
        - Returns how many were removed.
        """
        # Without any reminders, no lock is taken and nothing is written. This
        # also covers storage that is turned off or read-only.
        if not self.reminder_files():
            return 0

        pruned = 0
        # Anything that last changed or sent before this time may go.
        cutoff = time.time() - older_than_seconds
        with self.reminder_guard_held() as held:
            if not held:
                # Nothing was removed; tried again on the next prune.
                logger.warning("Could not lock the reminders to remove finished ones")
                return 0

            for reminder_file in self.reminder_files():
                events = self.read_reminders(reminder_file)
                # Skip empty files, and damaged ones (None) so nothing is lost.
                if not events:
                    continue

                # Keep a reminder that is paused, still has a time to send,
                # or changed or sent recently. Its latest time counts too, as
                # do its nudges after that, since the result of a send on its
                # way is not saved yet.
                kept = [
                    event
                    for event in events
                    if event.get("enabled") is False
                    or any(part.get("next") is not None for part in parts(event))
                    or self.is_moment_recent(event.get("updated"), cutoff)
                    or self.is_moment_recent(event.get("occurred"), cutoff - last_offset(event))
                    or any(self.is_result_recent(sent.get("last"), cutoff) for sent in (event, *nudges_of(event)))
                ]
                if len(kept) < len(events) and self.write_reminders(reminder_file, kept):
                    pruned += len(events) - len(kept)

        return pruned

    def _used_reminder_files(self) -> set[str] | None:
        """Return the name of every stored file any reminder uses.

        - Returns ``None`` when a reminder file cannot be listed or read,
          since it might use any of them.
        - Hold ``reminder_guard()`` while calling.
        """
        # Reminders left aside by an unfinished removal may still come back.
        suffixes = (REMINDER_SUFFIX, REMINDER_SUFFIX + REMOVING_SUFFIX)
        listed = [self.reminder_files(suffix, complete=True) for suffix in suffixes]
        if None in listed:
            logger.warning("Kept every reminder attachment; the reminder files could not all be listed")
            return None

        # Every stored file named by any reminder, in any Config ID.
        used = set()
        for reminder_file in listed[0] + listed[1]:
            events = self.read_reminders(reminder_file)
            if events is None:
                logger.warning("Kept every reminder attachment; %s could not be read", reminder_file)
                return None

            used.update(reminder_file_names(events))

        return used

    def drop_unused_reminder_files(self, names: Iterable[str]) -> None:
        """Remove stored files right away once no reminder uses them.

        - ``names``: the files to check, such as those of reminders just
          removed or changed.
        - Hold ``reminder_guard()`` while calling, so no save starts using one
          meanwhile. A save that uploaded the same file stores it again.
        """
        # Each name once, and only names a stored file can have; nothing to
        # do when no file was named.
        candidates = {name for name in names if isinstance(name, str) and REMINDER_FILE_NAME_RE.fullmatch(name)}
        if not candidates:
            return

        # Reminders left aside by an unfinished removal may still come back.
        suffixes = (REMINDER_SUFFIX, REMINDER_SUFFIX + REMOVING_SUFFIX)
        listed = [self.reminder_files(suffix, complete=True) for suffix in suffixes]
        if None in listed:
            logger.warning("Kept reminder attachments; the reminder files could not all be listed")
            return

        # A reminder file can only use a file whose name it holds, so its text
        # is searched rather than read as JSON, which takes far longer. A name
        # that only looks used is kept for prune to check properly later.
        for reminder_file in listed[0] + listed[1]:
            try:
                with open(reminder_file, encoding="utf-8", errors="replace") as f:
                    text = f.read()

            except FileNotFoundError:
                continue

            except OSError as e:
                logger.warning("Kept reminder attachments; %s could not be read", reminder_file)
                logger.debug("Reminder read error: %s", e)
                return

            candidates = {name for name in candidates if name not in text}
            if not candidates:
                # Every one is still used.
                return

        for name in candidates:
            self._remove_file(self.reminder_file_path(name))

    def reminder_store_size(self) -> int | None:
        """Return how many bytes every stored reminder attachment takes.

        Returns ``None`` when the store cannot be read.
        """
        try:
            with os.scandir(os.path.join(self.root, REMINDER_FILES_DIR)) as it:
                return sum(entry.stat().st_size for entry in it if entry.is_file(follow_symlinks=False))

        except FileNotFoundError:
            # Nothing stored yet.
            return 0

        except OSError as e:
            logger.warning("Could not measure the reminder attachment store")
            logger.debug("Reminder attachment store error: %s", e)
            return None

    def prune_reminder_files(self, older_than_seconds: int = REMINDER_FILE_GRACE) -> int:
        """Remove stored reminder attachments that no reminder uses any more.

        Files newer than ``older_than_seconds`` are kept, since the reminder
        that uploaded them may still be saving. Returns how many were removed.
        """
        directory = os.path.join(self.root, REMINDER_FILES_DIR)
        if self.mode == AppriseStoreMode.DISABLED or not os.path.isdir(directory):
            return 0

        pruned = 0
        # Unused files last touched before this time may go.
        cutoff = time.time() - older_than_seconds
        with self.reminder_guard_held() as held:
            if not held:
                # Nothing was removed; tried again on the next prune.
                logger.warning("Could not lock the reminders to remove unused attachments")
                return 0

            used = self._used_reminder_files()
            if used is None:
                return 0

            try:
                names = os.listdir(directory)

            except OSError as e:
                logger.warning("Could not list reminder attachments")
                logger.debug("Reminder attachment listing error: %s", e)
                return 0

            # Remove each stored file that is unused and old enough.
            for name in names:
                path = os.path.join(directory, name)
                try:
                    if name in used or os.path.getmtime(path) > cutoff:
                        continue

                    os.remove(path)

                except OSError as e:
                    logger.warning("Could not prune reminder attachment %s", name)
                    logger.debug("Reminder attachment prune error: %s", e)
                    continue

                pruned += 1

        return pruned

    @contextmanager
    def scheduler_lock(self, wait: bool = False, held: int | None = None) -> Iterator[int | None]:
        """Hold the lock that lets only one scheduler run at a time.

        - ``wait``: when another scheduler holds it, wait until it lets go
          (a second instance sharing this directory takes over that way).
        - ``held``: a descriptor of the lock this process already holds,
          handed back by the waiter it rested in. It is kept, so the lock is
          never free in between. One that is not the lock file is ignored.
          When it cannot be checked, ``wait`` waits until it can be.
        - Yields the lock file's descriptor while the lock is held.
        - Yields ``None`` when another scheduler holds it, or ``held`` cannot
          be checked, and ``wait`` is off, or when the lock cannot be taken
          at all.
        - The scheduler's process ID is stored so it can be woken up.
        """
        path = os.path.join(self.root, SCHEDULER_PID_FILE)
        kept = None if held is None else still_the_lock(held, path)
        if kept is None and held is not None:
            if not wait:
                logger.warning("REMINDER - scheduler - Could not check the scheduler lock")
                yield None
                return

            # Keep holding it, but send nothing until it is known to be the
            # lock file, so two schedulers never run at once.
            logger.warning("REMINDER - scheduler - Could not check the scheduler lock; waiting until it can be")
            # Back from resting, the stop signals arrive blocked; a stop must
            # still end the wait.
            signal.pthread_sigmask(signal.SIG_UNBLOCK, STOP_SIGNALS)
            while kept is None:
                time.sleep(SCHEDULER_LOCK_RETRY)
                kept = still_the_lock(held, path)

        try:
            os.makedirs(self.root, exist_ok=True)
            if kept:
                # Locking it again below succeeds at once, as this process
                # holds it already. A process started from here never keeps it.
                descriptor = held
                os.set_inheritable(descriptor, False)

            else:
                # The lock file is created if missing, readable only by this user.
                # A link is never followed, so the record below can never be
                # written over some other file the link points to.
                descriptor = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)

        except OSError as e:
            # Such as a read-only configuration folder.
            logger.warning("REMINDER - scheduler - Could not open the scheduler lock")
            logger.debug("Scheduler lock error: %s", e)
            yield None
            return

        try:
            try:
                # Take the lock without waiting; failing means another scheduler has it.
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)

            except BlockingIOError:
                if not wait:
                    yield None
                    return

                logger.info("REMINDER - scheduler - Another scheduler is running; waiting to take over")
                # A scheduler coming back from rest arrives with its stop
                # signals blocked, so they are let through first.
                signal.pthread_sigmask(signal.SIG_UNBLOCK, STOP_SIGNALS)
                try:
                    # Blocks until the other scheduler stops; a stop signal
                    # still ends this process while it waits.
                    fcntl.flock(descriptor, fcntl.LOCK_EX)

                except OSError as e:
                    logger.warning("REMINDER - scheduler - Could not wait for the scheduler lock")
                    logger.debug("Scheduler lock error: %s", e)
                    yield None
                    return

            except OSError as e:
                logger.warning("REMINDER - scheduler - Could not take the scheduler lock")
                logger.debug("Scheduler lock error: %s", e)
                yield None
                return

            # Record who holds it:
            # - pid: the process to signal when reminders change
            # - host: so a scheduler on another machine is never signalled
            # - space: so one in another container sharing the host name
            #   (where the same process ID means another process) is not either
            # - started: when it started, which diagnostics compare with a late send
            # A lock handed back after resting keeps when this same process
            # first started. The record is only written when it differs, such
            # as one emptied or edited meanwhile.
            record = {
                "pid": os.getpid(),
                "host": socket.gethostname(),
                "space": process_space(),
                "started": int(time.time()),
            }
            written = None
            if descriptor == held:
                # A record that cannot be read (or is damaged) is written again.
                with suppress(OSError, ValueError):
                    written = loads(os.pread(descriptor, 1024, 0))

                if (
                    isinstance(written, dict)
                    and written.get("pid") == record["pid"]
                    and type(written.get("started")) is int
                ):
                    record["started"] = written["started"]

            if written != record:
                try:
                    os.ftruncate(descriptor, 0)
                    # Write from the start; a handed lock may sit past the end of the emptied file
                    data = dumps(record).encode()
                    if os.pwrite(descriptor, data, 0) != len(data):
                        # Only part of it written (such as a nearly full disk)
                        # leaves a record saves cannot read; handled the same.
                        raise OSError(errno.ENOSPC, "Only part of the scheduler record was written")

                except OSError as e:
                    # Such as a full disk. Without a record, saves cannot find
                    # it to wake it, so the lock is let go like any other lock
                    # failure, and the scheduler waits before trying again.
                    logger.warning("REMINDER - scheduler - Could not record the scheduler in its lock file")
                    logger.debug("Scheduler lock error: %s", e)
                    yield None
                    return

            yield descriptor

        finally:
            FileLock.unlock(descriptor)

    def _scheduler_record(self) -> bytes | None:
        """Return what the running scheduler wrote in its lock file.

        Return ``None`` when no scheduler holds the lock.
        """
        try:
            descriptor = os.open(os.path.join(self.root, SCHEDULER_PID_FILE), os.O_RDONLY)

        except OSError:
            return None

        try:
            try:
                # Getting this lock means no scheduler holds the file.
                fcntl.flock(descriptor, fcntl.LOCK_SH | fcntl.LOCK_NB)

            except BlockingIOError:
                # A running scheduler holds the lock, so its process ID is current.
                return os.read(descriptor, 1024)

            except OSError:
                return None

            # Nothing holds the lock, so any process ID inside is stale.
            return None

        finally:
            FileLock.unlock(descriptor)

    def scheduler_running(self) -> bool:
        """Return whether a scheduler is running for this configuration directory."""
        return self._scheduler_record() is not None

    def scheduler_status(self) -> tuple[bool, int | None]:
        """Return whether a scheduler is running, and when it started.

        - Both come from one read of its lock file, so they always agree.
        - The start is a UNIX timestamp, or ``None`` when none is running or
          its record does not say (an older scheduler, or one still writing it).
        """
        record = self._scheduler_record()
        if record is None:
            return False, None

        try:
            return True, int(loads(record)["started"])

        except (TypeError, ValueError, KeyError):
            return True, None

    def reminders_changed(self) -> int:
        """Return when reminders last changed, in nanoseconds, or 0 if never."""
        # Read the same way the resting waiter reads it, so both agree.
        return stamp_time(os.path.join(self.root, REMINDER_STAMP_FILE))

    def wake_scheduler(self) -> bool:
        """Ask the running scheduler to read every reminder file again.

        Return ``False`` when no scheduler on this host holds the lock.
        """
        # Mark the change for a scheduler that checks the stamp instead.
        if not touch(os.path.join(self.root, REMINDER_STAMP_FILE), mode=0o600):
            logger.warning("Could not mark reminders as changed in %s", self.root)

        # Find out which process to signal, if any.
        raw = self._scheduler_record()
        if raw is None:
            return False

        try:
            record = loads(raw)
            pid = int(record["pid"])
            host = record["host"]
            space = record.get("space")

        except (ValueError, KeyError, TypeError):
            return False

        # A process ID from another container could belong to anything there.
        if host != socket.gethostname() or space != process_space() or pid == os.getpid():
            return False

        try:
            # SIGUSR1 makes the scheduler stop waiting and read the files again.
            os.kill(pid, signal.SIGUSR1)

        except OSError as e:
            logger.warning("Could not wake the scheduler (PID %d)", pid)
            logger.debug("Scheduler wake error: %s", e)
            return False

        return True


# Initialize our singleton
ConfigCache = AppriseConfigCache(
    settings.APPRISE_CONFIG_DIR,
    salt=settings.SECRET_KEY,
    mode=settings.APPRISE_STATEFUL_MODE,
)


def header_config_key(request: HttpRequest) -> str:
    """Return the Config ID sent in the header, or an empty value without one.

    - Headers cannot carry every letter a Config ID may use, so it may be
      percent-encoded. A plain Config ID never holds a "%" and is kept as is.
    - Only the spaces and tabs HTTP allows around a value are removed. Any
      other blank character is kept, so the Config ID is refused.
    """
    return unquote(request.headers.get(CONFIG_KEY_HEADER, "").strip(" \t"))


def resolve_config_key(request: HttpRequest, key: str) -> str:
    """Return the request's effective configuration key.

    A valid header takes precedence over the URL key. An invalid header
    returns an empty value instead of falling back to the URL.
    """
    header_key = header_config_key(request)
    if not header_key:
        return key
    return header_key if is_config_id(header_key) else ""


def config_key_header_present_but_invalid(request: HttpRequest) -> bool:
    """Return whether the request supplied an invalid config ID header."""
    header_key = header_config_key(request)
    return bool(header_key) and not is_config_id(header_key)


# A schema named in an allow or deny list, e.g. "json" in "json, xml".
SERVICE_NAME_RE = re.compile(r"^(?P<name>[a-z][a-z0-9]+)", re.IGNORECASE)


# Allow and deny list entries already warned about.  The lists are read on
# every request, so each mistake is only logged once.
_REPORTED_SERVICE_NAMES: set[tuple[str, str]] = set()


def _service_names(value: str, setting: str) -> list[str]:
    """Return the schemas named in the allow or deny list ``setting``.

    An entry that is not a known schema is logged once and otherwise ignored.
    """
    names = []
    for entry in re.split(r"[ ,]+", value):
        if not entry:
            # Separators on their own name nothing
            continue

        # Entries that name no schema at all are skipped
        match = SERVICE_NAME_RE.match(entry)
        name = match.group("name").lower() if match else None
        if name:
            names.append(name)

        if (name and name in N_MGR) or (setting, entry) in _REPORTED_SERVICE_NAMES:
            # A known schema, or a mistake that was already reported
            continue

        if setting == "APPRISE_DENY_SERVICES" and entry in settings.DEFAULT_DENY_SERVICES:
            # The built-in list may name a service this version of Apprise
            # does not have yet; nobody typed it, so there is nothing to fix.
            continue

        # A typo, or a schema this version of Apprise does not have, must
        # never stop the server
        _REPORTED_SERVICE_NAMES.add((setting, entry))
        logger.warning(
            "%s lists '%s', which is not a known schema; it is ignored.",
            setting,
            entry,
        )

    return names


def apply_global_filters():
    #
    # Apply Any Global Filters (if identified)
    #
    if settings.APPRISE_ALLOW_SERVICES:
        N_MGR.enable_only(*_service_names(settings.APPRISE_ALLOW_SERVICES, "APPRISE_ALLOW_SERVICES"))

    elif settings.APPRISE_DENY_SERVICES:
        N_MGR.disable(*_service_names(settings.APPRISE_DENY_SERVICES, "APPRISE_DENY_SERVICES"))


def service_turned_off(schemas: list[str]) -> bool:
    """Tell whether the allow or deny list turns a service off.

    - ``schemas``: every schema the service answers to.
    """
    names = {schema.lower() for schema in schemas}
    if settings.APPRISE_ALLOW_SERVICES:
        return not names & set(_service_names(settings.APPRISE_ALLOW_SERVICES, "APPRISE_ALLOW_SERVICES"))

    if settings.APPRISE_DENY_SERVICES:
        return bool(names & set(_service_names(settings.APPRISE_DENY_SERVICES, "APPRISE_DENY_SERVICES")))

    return False


def new_asset(**kwargs: Any) -> apprise.AppriseAsset:
    """Return an ``AppriseAsset`` built from ``kwargs``.

    - Options set with ``APPRISE_ASSET_<NAME>`` are applied last and win.
    """
    # Downloads follow the same rules as /notify attachments
    kwargs.setdefault("allow_url", settings.APPRISE_ALLOW_URLS)
    kwargs.setdefault("reject_url", settings.APPRISE_REJECT_URLS)

    # Files on this server only from the folders APPRISE_ALLOW_PATHS names
    kwargs.setdefault("allow_path", settings.APPRISE_ALLOW_PATHS)

    # This server's own folders are always refused, whatever the lists say.
    # They hold every Config ID's saved configuration, stored keys and
    # uploads, so one Config ID can never name another's files.  Plugins
    # still use their own storage, which Apprise opens without these rules.
    kwargs["reject_path"] = parse_paths(
        kwargs.get("reject_path", settings.APPRISE_REJECT_PATHS),
        [
            os.path.abspath(folder)
            for folder in (
                settings.APPRISE_CONFIG_DIR,
                settings.APPRISE_STORAGE_DIR,
                settings.APPRISE_ATTACH_DIR,
            )
            if folder
        ],
    )
    return apprise.AppriseAsset(**(kwargs | settings.APPRISE_ASSET))


def notify_asset_kwargs(body_format: str | None = None, persistent: bool = True) -> dict[str, Any]:
    """Return the ``AppriseAsset`` settings every notification is sent with.

    - ``body_format``: the input format of the message, when one was given.
    - ``persistent``: include the persistent storage settings.
    """
    kwargs = {
        "plugin_paths": settings.APPRISE_PLUGIN_PATHS,
        "interpret_emojis": settings.APPRISE_INTERPRET_EMOJIS,
        "http_redirects": settings.APPRISE_HTTP_REDIRECTS,
        "result_log_memory_size": settings.APPRISE_STREAM_MEMORY_SIZE,
        "result_log_disk_size": settings.APPRISE_STREAM_DISK_SIZE,
        # Only the person running this server decides whether a saved
        # configuration may use template variables.
        "allow_templates": settings.APPRISE_ALLOW_TEMPLATES,
    }
    if persistent:
        # Where Apprise keeps what services remember between sends.
        kwargs.update(
            {
                "storage_path": settings.APPRISE_STORAGE_DIR,
                "storage_idlen": settings.APPRISE_STORAGE_UID_LENGTH,
                "storage_mode": settings.APPRISE_STORAGE_MODE,
            }
        )
    if body_format:
        # The format the message was written in, such as text or markdown.
        kwargs["body_format"] = body_format

    return kwargs


def config_apprise(config: str, fmt: str | None, asset: apprise.AppriseAsset) -> apprise.Apprise:
    """Return an Apprise object holding the services of a stored configuration.

    - Loaded the way /notify loads it, with the same nesting limit.
    """
    a_obj = apprise.Apprise(asset=asset)
    ac_obj = apprise.AppriseConfig(asset=asset, recursion=settings.APPRISE_RECURSION_MAX)
    ac_obj.add_config(config, format=fmt)
    a_obj.add(ac_obj)
    return a_obj


def gen_unique_config_id():
    """
    Generates a unique configuration ID
    """
    # our key to use
    h = hashlib.sha256()
    h.update(datetime.now().strftime("%Y%m%d%H%M%S%f").encode("utf-8"))
    h.update(settings.SECRET_KEY.encode("utf-8"))
    return h.hexdigest()


def send_webhook(payload):
    """POST a mapping or JSON chunk iterator to the webhook."""

    # Prepare HTTP Headers
    headers = {
        # Webhook receivers may filter on this exact name, so it keeps the
        # package name (apprise-api) rather than the product name.
        "User-Agent": f"Apprise-API/{settings.APP_VERSION}",
        "Content-Type": "application/json",
    }

    try:
        if not apprise.utils.parse.VALID_URL_RE.match(settings.APPRISE_WEBHOOK_URL).group("schema"):
            raise AttributeError()

    except (AttributeError, TypeError):
        logger.warning("The Apprise Webhook Result URL is not a valid web based URI")
        return

    # Parse our URL
    results = apprise.URLBase.parse_url(settings.APPRISE_WEBHOOK_URL)
    if not results:
        logger.warning("The Apprise Webhook Result URL is not parseable")
        return

    if results["schema"] not in ("http", "https"):
        logger.warning("The Apprise Webhook Result URL is not using the HTTP protocol")
        return

    # Load our URL
    base = apprise.URLBase(**results)

    # Our Query String Dictionary; we use this to track arguments
    # specified that aren't otherwise part of this class
    params = {k: v for k, v in results.get("qsd", {}).items() if k not in base.template_args}

    # Prepare both forms inside the protected block below.
    body = None
    data = None

    try:
        # A mapping remains convenient for small callers and existing tests.
        data = dumps(payload) if isinstance(payload, Mapping) else None

        if data is None:
            # Build large webhook bodies on disk instead of joining every log.
            body = tempfile.TemporaryFile(mode="w+b")  # noqa: SIM115

            for chunk in payload:
                # Convert text chunks before writing to the binary file.
                value = chunk.encode("utf-8") if isinstance(chunk, str) else chunk

                # Never send JSON after an incomplete write.
                if body.write(value) != len(value):
                    raise AppriseAPIStorageError("Incomplete webhook temporary-file write.")

            # Rewind so the request reads from the beginning.
            body.seek(0)
            data = body

        response = requests.post(
            base.request_url,
            # Small mappings use text; chunked results use the file.
            data=data,
            params=params,
            headers=headers,
            auth=base.request_auth,
            verify=base.verify_certificate,
            timeout=base.request_timeout,
        )

        # Report HTTP failures even when the connection itself succeeded.
        if not 200 <= response.status_code < 300:
            logger.warning(
                "The Apprise Webhook Result URL returned HTTP %d: %s",
                response.status_code,
                base.url(privacy=True),
            )

    except requests.RequestException as e:
        logger.warning("A Connection error occurred sending the Apprise Webhook results to %s.", base.url(privacy=True))
        logger.debug("Socket Exception: %s", str(e))

    except (OSError, TypeError, ValueError) as e:
        # Preparation failures must not change the notification result.
        logger.warning(
            "The Apprise Webhook results could not be prepared for %s.",
            base.url(privacy=True),
        )
        logger.debug("Webhook preparation exception: %s", str(e))

    finally:
        if body is not None:
            try:
                # TemporaryFile removes the buffered webhook when closed.
                body.close()

            except (OSError, ValueError) as e:
                logger.warning("The Apprise Webhook temporary file could not be closed.")
                logger.debug("Webhook cleanup exception: %s", str(e))

    return


def healthcheck(lazy=True):
    """
    Runs a status check on the data and returns the statistics
    """

    # Some status variables we can flip
    response = {
        "persistent_storage": False,
        "can_write_config": False,
        "can_write_attach": False,
        "details": [],
    }

    if stateful_store_enabled() and not settings.APPRISE_CONFIG_LOCK:
        # Update our Configuration Check Block
        path = os.path.join(ConfigCache.root, ".tmp_hc")
        if lazy:
            try:
                modify_date = datetime.fromtimestamp(os.path.getmtime(path))
                delta = (datetime.now() - modify_date).total_seconds()
                if delta <= 30.00:  # 30s
                    response["can_write_config"] = True

            except FileNotFoundError:
                # No worries... continue with below testing
                pass

            except OSError:
                # Permission Issue or something else likely
                # We can take an early exit
                response["details"].append("CONFIG_PERMISSION_ISSUE")

        if not (response["can_write_config"] or "CONFIG_PERMISSION_ISSUE" in response["details"]):
            try:
                os.makedirs(ConfigCache.root, exist_ok=True)
                if touch(path):
                    # Toggle our status
                    response["can_write_config"] = True

                else:
                    # We can take an early exit as there is already a permission issue detected
                    response["details"].append("CONFIG_PERMISSION_ISSUE")

            except OSError:
                # We can take an early exit as there is already a permission issue detected
                response["details"].append("CONFIG_PERMISSION_ISSUE")

    if settings.APPRISE_ATTACH_SIZE > 0:
        # Test our ability to access write attachments

        # Update our Configuration Check Block
        path = os.path.join(settings.APPRISE_ATTACH_DIR, ".tmp_hc")
        if lazy:
            try:
                modify_date = datetime.fromtimestamp(os.path.getmtime(path))
                delta = (datetime.now() - modify_date).total_seconds()
                if delta <= 30.00:  # 30s
                    response["can_write_attach"] = True

            except FileNotFoundError:
                # No worries... continue with below testing
                pass

            except OSError:
                # We can take an early exit as there is already a permission issue detected
                response["details"].append("ATTACH_PERMISSION_ISSUE")

        if not (response["can_write_attach"] or "ATTACH_PERMISSION_ISSUE" in response["details"]):
            # No lazy mode set or content require a refresh
            try:
                os.makedirs(settings.APPRISE_ATTACH_DIR, exist_ok=True)
                if touch(path):
                    # Toggle our status
                    response["can_write_attach"] = True

                else:
                    # We can take an early exit as there is already a permission issue detected
                    response["details"].append("ATTACH_PERMISSION_ISSUE")

            except OSError:
                # We can take an early exit
                response["details"].append("ATTACH_PERMISSION_ISSUE")

    if settings.APPRISE_STORAGE_DIR:
        #
        # Persistent Storage Check
        #
        store = apprise.PersistentStore(
            path=settings.APPRISE_STORAGE_DIR,
            namespace=HEALTHCHECK_NAMESPACE,
            mode=settings.APPRISE_STORAGE_MODE,
        )

        if store.mode != settings.APPRISE_STORAGE_MODE:
            # Persistent storage not as configured
            response["details"].append("STORE_PERMISSION_ISSUE")

        elif store.mode != apprise.PersistentStoreMode.MEMORY:
            # The test below writes into its own folder, so that folder
            # changes each time it passes.
            path = os.path.join(settings.APPRISE_STORAGE_DIR, HEALTHCHECK_NAMESPACE)
            if lazy:
                try:
                    modify_date = datetime.fromtimestamp(os.path.getmtime(path))
                    delta = (datetime.now() - modify_date).total_seconds()
                    if delta <= 30.00:  # 30s
                        response["persistent_storage"] = True

                except OSError:
                    # No worries... continue with below testing
                    pass

            # A test passed within the last 30 seconds is trusted, so a busy
            # health check does not write to the disk on every request.
            if not response["persistent_storage"]:
                if not (store.set("foo", "bar") and store.flush()):
                    # No persistent store
                    response["details"].append("STORE_PERMISSION_ISSUE")
                else:
                    # Toggle our status
                    response["persistent_storage"] = True

                # Clear our test
                store.clear("foo")

    if not response["details"]:
        response["details"].append("OK")

    return response
