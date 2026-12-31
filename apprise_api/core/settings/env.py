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
"""Read and validate environment-backed Django settings.

Values are not cached so tests and commands can replace the environment before
loading the settings module.
"""

import codecs
from collections.abc import Sequence
from enum import Enum
import json
import logging
import os
import re
from typing import Any, get_args, get_origin, get_type_hints

import apprise
from apprise.exception import AppriseImproperlyConfigured
from apprise.utils.parse import parse_bool as apprise_parse_bool
from apprise.utils.pathfilter import ApprisePathFilter
from apprise.utils.urlfilter import AppriseURLFilter
from core.utils import parse_bool
from django.core.exceptions import ImproperlyConfigured
from django.utils.csp import CSP

# A host in ALLOWED_HOSTS: an optional scheme, the name and an optional port
HOST_ADDRESS = re.compile(
    r"(?:(?P<scheme>https?)://)?(?P<name>\.?[a-z0-9_][a-z0-9._-]*|\[[0-9a-f:.]+\])(?::(?P<port>[0-9]+))?"
)

# Every variable starting with this sets one AppriseAsset option.
ASSET_PREFIX = "APPRISE_ASSET_"

# Options Apprise gives no type hint for, whose default of None does not
# show what they hold.
ASSET_HINTS = {
    "interpret_emojis": bool | None,
    "body_format": apprise.NotifyFormat | None,
}

# Asset options the server sets from a dedicated variable of its own. Every
# attachment check reads that variable, so a second way to set them could
# make downloads and file access follow different rules.
ASSET_DEDICATED = {
    "allow_url": "APPRISE_ALLOW_URLS",
    "reject_url": "APPRISE_REJECT_URLS",
    "allow_path": "APPRISE_ALLOW_PATHS",
    "reject_path": "APPRISE_REJECT_PATHS",
}


def env_renamed(name: str, old_name: str, default: str) -> str:
    """Read ``name``, falling back to the name it used to have.

    - The old name still works, but logs a warning saying to use the new one.
    - The new name wins when both are set.
    """
    # Deprecated: only the old APPRISE_ATTACH_* names use this; remove it once
    # they are no longer read
    if name not in os.environ and old_name in os.environ:
        logging.warning("%s is deprecated; use %s instead.", old_name, name)
        return os.environ[old_name]

    return os.environ.get(name, default)


def env_urls(name: str, old_name: str, default: str) -> str:
    """Read a list of web addresses, stopping startup if one is plainly broken.

    - ``old_name`` still works; see ``env_renamed()``.
    - A broken rule, such as one with an impossible port, would never match
      anything. Stopping here says which one it is.
    """
    value = env_renamed(name, old_name, default).lower()
    try:
        # Check the rules now rather than where they are first used
        AppriseURLFilter(value, "")

    except AppriseImproperlyConfigured as e:
        # The message ends with the rule. Show only its host, as a login,
        # path or query may be private.
        reason, _, rule = str(e).partition(": ")
        host = "****" if "@" in rule else re.match(r"(?:https?://)?[^/?#]*", rule)[0]
        raise ImproperlyConfigured(f"{name}: {reason}: {host}") from None

    return value


def browser_origin(address: str) -> str:
    """Return an address the way a browser sends it.

    - Without a path or trailing slash.
    - Without the usual port: 443 for ``https://`` and 80 for ``http://``.
    """
    for scheme, port in (("https://", ":443"), ("http://", ":80")):
        if address.startswith(scheme):
            host = address.removeprefix(scheme).partition("/")[0]
            return f"{scheme}{host}".removesuffix(port)

    return address.rstrip("/")


def env_hosts(name: str) -> list[str]:
    """Read hosts separated by spaces or commas; all are allowed (``*``) when unset."""
    return [browser_origin(host) for host in re.findall(r"[^\s,]+", os.environ.get(name, "*").lower())]


def host_names(hosts: Sequence[str]) -> list[str]:
    """Return only the name of each host, for Django's own ``ALLOWED_HOSTS``.

    - ``https://apprise.example.com`` gives ``apprise.example.com``
    - ``http://localhost:8080`` gives ``localhost``. Django drops the port from
      a request before comparing, so a name listed with one never matches.
    - Frames and browser changes still use the port; see ``frame_policy()``
      and ``host_origins()``.
    """
    return [match["name"] if (match := HOST_ADDRESS.fullmatch(host)) else host for host in hosts]


def host_origins(hosts: Sequence[str]) -> list[str]:
    """Return the hosts written with ``http://`` or ``https://``."""
    return [host for host in hosts if (match := HOST_ADDRESS.fullmatch(host)) and match["scheme"]]


def plain_host_origins(hosts: Sequence[str]) -> list[str]:
    """Return both the ``http://`` and ``https://`` address of hosts written without either."""
    return [
        browser_origin(f"{scheme}://{host}")
        for host in hosts
        if (match := HOST_ADDRESS.fullmatch(host)) and not match["scheme"]
        for scheme in ("http", "https")
    ]


def frame_policy(hosts: Sequence[str]) -> dict[str, list[str]]:
    """Return Django's ``SECURE_CSP`` that lets only these hosts frame the pages.

    - ``*`` lets every site.
    - ``https://apprise.example.com`` is used as written.
    - ``apprise.example.com`` covers http, https and every port.
    - ``.example.com`` covers its subdomains too.
    - The server's own address is always allowed.
    """
    if "*" in hosts:
        return {}

    sources = [CSP.SELF]
    for host in hosts:
        match = HOST_ADDRESS.fullmatch(host)
        # Browsers do not accept an IPv6 address here
        if not match or match["name"].startswith("["):
            continue

        # Here, http covers https as well
        scheme = match["scheme"] or "http"
        port = match["port"] or ("" if match["scheme"] else "*")
        name = match["name"].removeprefix(".")
        for source in (name, f"*.{name}") if match["name"].startswith(".") else (name,):
            sources.append(f"{scheme}://{source}:{port}".removesuffix(":"))

    return {"frame-ancestors": sources}


def env_bool(name, default=False):
    """Read a value using the server's first-character boolean rules."""
    # Missing variables inherit the documented default.
    return parse_bool(os.environ.get(name), default=default)


def env_optional_bool(name):
    """Read a boolean, or return ``None`` to preserve a library default."""
    return None if name not in os.environ else env_bool(name)


def env_int(name, default, *, minimum=None, maximum=None, absolute=False):
    """Read a whole number within the optional inclusive bounds.

    ``absolute`` preserves settings that historically accepted negative input.
    """
    # Keep the original text for a clear validation error during startup.
    raw_value = os.environ.get(name, default)
    try:
        value = int(raw_value)
    except (TypeError, ValueError):
        raise ImproperlyConfigured(f"{name} must be a whole number.") from None

    if absolute:
        value = abs(value)

    if minimum is not None and value < minimum:
        raise ImproperlyConfigured(f"{name} must be at least {minimum}.")
    if maximum is not None and value > maximum:
        raise ImproperlyConfigured(f"{name} must not exceed {maximum}.")

    return value


def env_choice(name, default, choices, *, first_character=False):
    """Read a case-insensitive choice and return its canonical value.

    ``first_character`` also accepts values beginning with a unique choice
    letter. Invalid or ambiguous values stop startup with a clear error.
    """
    # Canonicalize both sides once so every setting is case-insensitive.
    normalized_choices = tuple(str(choice).strip().lower() for choice in choices)
    value = str(os.environ.get(name, default)).strip().lower()

    if value in normalized_choices:
        return value

    if first_character and value:
        matches = [choice for choice in normalized_choices if choice.startswith(value[0])]
        if len(matches) == 1:
            return matches[0]

    expected = ", ".join(normalized_choices)
    raise ImproperlyConfigured(f"{name} must be one of: {expected}.")


def env_paths(name: str, reject: bool = False) -> str:
    """Read a list of folders, stopping startup if one is plainly broken.

    - Entries are separated by commas; a space only separates two folders,
      so a folder name may hold spaces. ``*`` means every folder.
    - A ``*`` inside a folder matches any one name, as in ``/home/*/apprise``.
    - A folder that can't be used (such as a relative one) is skipped with a warning.
    - ``reject`` checks the list as a reject list, which may also hold plain names such as ``.git``.
    """
    value = os.environ.get(name, "")
    try:
        # Check the rules now rather than on every request
        ApprisePathFilter.parse_rules(value, reject=reject)

    except AppriseImproperlyConfigured as e:
        raise ImproperlyConfigured(f"{name}: {e}") from None

    return value


def _asset_value(key: str, raw: str, hints: dict[str, Any]) -> Any:
    """Convert an environment string into the type an asset option expects.

    - Types come from the ``AppriseAsset()`` type hints, or else from the
      option's default value.
    - Booleans must be a word Apprise knows, such as yes or no.
    - Lists are split on commas, and dictionaries are read as JSON.
    - Raises ValueError when the text does not fit the type.
    """
    if key == "encoding":
        # Apprise only uses it once it encodes something, so an unknown
        # name would otherwise fail on the first notification.
        codecs.lookup(raw)

    hint = hints.get(key)
    types = (get_args(hint) or (hint,)) if hint else (type(getattr(apprise.AppriseAsset, key, None)),)
    if str in types:
        # An option that takes text or False, such as image_path_mask, is
        # turned off with no or false.
        return False if bool in types and raw.strip().lower() in ("no", "false") else raw

    if bool in types:
        # Unknown words are refused rather than read as False, which could
        # quietly turn off an option such as secure_logging.
        value = apprise_parse_bool(raw, None)
        if value is None:
            raise ValueError(f"{raw!r} is not a yes or no value")

        return value

    if float in types:
        return float(raw)

    if int in types:
        return int(raw)

    if any(get_origin(t) is Sequence for t in types):
        return raw.split(",")

    for kind in types:
        if isinstance(kind, type) and issubclass(kind, Enum):
            # Only one of the listed choices is accepted.
            return kind(raw)

        if kind is dict:
            value = json.loads(raw)
            if not isinstance(value, dict):
                raise ValueError("expects a JSON object")

            return value

    return raw


def env_asset() -> dict[str, Any]:
    """Read every ``APPRISE_ASSET_<NAME>`` variable as an ``AppriseAsset`` option.

    - ``<NAME>`` is lowercased, so ``APPRISE_ASSET_APP_ID`` sets ``app_id``.
    - Names starting with ``_`` are internal to Apprise and refused.
    - A name or value the asset refuses stops startup.
    """
    hints = get_type_hints(apprise.AppriseAsset.__init__) | ASSET_HINTS
    options = {}
    for name, raw in os.environ.items():
        if not name.startswith(ASSET_PREFIX) or name == ASSET_PREFIX:
            continue

        key = name[len(ASSET_PREFIX) :].lower()
        if key.startswith("_"):
            # These carry per-request values, such as the recursion count
            # that stops notification loops.
            raise ImproperlyConfigured(f"{name} is not a valid Apprise asset setting: {key} is internal.")

        if key in ASSET_DEDICATED:
            # The server's own setting is used, so the two can never disagree.
            raise ImproperlyConfigured(
                f"{name} is not a valid Apprise asset setting: use {ASSET_DEDICATED[key]} instead."
            )

        if callable(getattr(apprise.AppriseAsset, key, None)):
            # Apprise would replace one of its own functions with the text.
            raise ImproperlyConfigured(f"{name} is not a valid Apprise asset setting: {key} is a function.")

        try:
            options[key] = _asset_value(key, raw, hints)
            # Build with every option read so far, so a mistake, or two
            # options that clash, is reported at startup.
            apprise.AppriseAsset(**options)

        except (AttributeError, LookupError, TypeError, ValueError) as e:
            # AttributeError covers a read-only option such as tzinfo, and
            # LookupError an unknown encoding.
            raise ImproperlyConfigured(f"{name} is not a valid Apprise asset setting: {e}") from None

    return options
