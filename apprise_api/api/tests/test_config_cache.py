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
from contextlib import nullcontext
from datetime import UTC, datetime
import errno
import fcntl
import gzip
import json
import logging
import os
import shutil
import signal
import socket
import threading
import time
from unittest.mock import patch

from apprise import ConfigFormat
from apprise.utils.parse import CONFIG_ID_MAXLEN
from django.test import override_settings
import pytest

from .. import utils as utils_module
from ..exceptions import AppriseAPIImproperlyConfigured
from ..utils import (
    AppriseConfigCache,
    AppriseStoreMode,
    AuthStorageError,
    MoveResult,
    SimpleFileExtension,
    _configured_datetime,
    process_space,
    reminder_file_names,
)


def _backdate(path, seconds_ago):
    """Sets a file's mtime (and atime) `seconds_ago` seconds in the past."""
    backdated = time.time() - seconds_ago
    os.utime(path, (backdated, backdated))


def test_clear_preserving_auth_failure_paths(tmpdir):
    """Authenticated deletion fails closed if content or auth cannot be maintained."""
    disabled = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.DISABLED)
    assert disabled.clear_preserving_auth("key") is False

    store = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.SIMPLE)
    with patch.object(store, "_auth_guard", return_value=nullcontext(False)):
        assert store.clear_preserving_auth("key") is False

    assert store.clear_preserving_auth("key") is False
    assert store.set_auth("key", "alice", "secret") is True

    with patch.object(store, "get_auth_record", side_effect=AuthStorageError("damaged")):
        assert store.clear_preserving_auth("key") is False

    with patch.object(store, "clear", return_value=False):
        assert store.clear_preserving_auth("key") is False

    with patch("os.utime", side_effect=OSError):
        assert store.clear_preserving_auth("key") is False


def test_apprise_config_io_hash_mode(tmpdir):
    """
    Test Apprise Config Disk Put/Get using HASH mode
    """
    content = "mailto://test:pass@gmail.com"
    key = "test_apprise_config_io_hash"

    # Create our object to work with
    acc_obj = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.HASH)

    # Verify that the content doesn't already exist
    assert acc_obj.get(key) == (None, "")

    # Write our content assigned to our key
    assert acc_obj.put(key, content, ConfigFormat.TEXT.value)

    # Test the handling of underlining disk/write exceptions
    with patch("tempfile.mkstemp", side_effect=OSError()):
        # We'll fail to write our key now
        assert not acc_obj.put(key, content, ConfigFormat.TEXT.value)

    # Get path details
    conf_dir, _ = acc_obj.path(key)

    # List content of directory
    contents = [name for name in os.listdir(conf_dir) if not name.startswith(".")]

    # There should be just 1 new file in this directory
    assert len(contents) == 1
    assert contents[0].endswith(".{}".format(ConfigFormat.TEXT.value))

    # Verify that the content is retrievable
    assert acc_obj.get(key) == (content, ConfigFormat.TEXT.value)

    # Test the handling of underlining disk/read exceptions
    with patch("gzip.open") as mock_gzopen:
        mock_gzopen.side_effect = OSError()
        # We'll fail to read our key now
        assert acc_obj.get(key) == (None, None)

    # Tidy up our content
    assert acc_obj.clear(key) is True

    # But the second time is okay as it no longer exists
    assert acc_obj.clear(key) is None

    with patch("os.remove") as mock_remove:
        mock_remove.side_effect = OSError(errno.EPERM)
        # OSError
        assert acc_obj.clear(key) is False

        # If we try to put the same file, we'll fail since
        # one exists there already
        assert not acc_obj.put(key, content, ConfigFormat.TEXT.value)

    # Now test with YAML file
    content = """
    version: 1

    urls:
       - windows://
    """

    # Write our content assigned to our key
    # This should gracefully clear the TEXT entry that was
    # previously in the spot
    assert acc_obj.put(key, content, ConfigFormat.YAML.value)

    # List content of directory
    contents = [name for name in os.listdir(conf_dir) if not name.startswith(".")]

    # There should STILL be just 1 new file in this directory
    assert len(contents) == 1
    assert contents[0].endswith(".{}".format(ConfigFormat.YAML.value))

    # Verify that the content is retrievable
    assert acc_obj.get(key) == (content, ConfigFormat.YAML.value)


def test_apprise_config_io_hash_mode_corrupt_encoding(tmpdir):
    """Treat invalid stored text as a read failure."""
    content = "mailto://test:pass@gmail.com"
    key = "test_apprise_config_io_hash_corrupt"

    acc_obj = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.HASH)
    assert acc_obj.put(key, content, ConfigFormat.TEXT.value)

    conf_dir, filename = acc_obj.path(key)
    full_path = os.path.join(conf_dir, "{}.{}".format(filename, ConfigFormat.TEXT.value))
    with gzip.open(full_path, "wb") as f:
        f.write(b"\xff\xfe not valid utf-8")

    assert acc_obj.get(key) == (None, None)


def test_apprise_config_list_simple_mode(tmpdir):
    """
    Test Apprise Config Keys List using SIMPLE mode
    """
    # Create our object to work with
    acc_obj = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.SIMPLE)

    # Add a hidden file to the config directory (which should be ignored)
    hidden_file = os.path.join(str(tmpdir), ".hidden")
    with open(hidden_file, "w") as f:
        f.write("hidden file")

    # Write 5 text configs and 5 yaml configs
    content_text = "mailto://test:pass@gmail.com"
    content_yaml = """
    version: 1
    urls:
         - windows://
    """
    text_key_tpl = "test_apprise_config_list_simple_text_{}"
    yaml_key_tpl = "test_apprise_config_list_simple_yaml_{}"
    text_keys = [text_key_tpl.format(i) for i in range(5)]
    yaml_keys = [yaml_key_tpl.format(i) for i in range(5)]
    key = None
    for key in text_keys:
        assert acc_obj.put(key, content_text, ConfigFormat.TEXT.value)
    for key in yaml_keys:
        assert acc_obj.put(key, content_yaml, ConfigFormat.YAML.value)

    # Hidden bookkeeping files do not affect the ten visible configurations.
    conf_dir, _ = acc_obj.path(key)
    contents = [name for name in os.listdir(conf_dir) if not name.startswith(".")]
    assert len(contents) == 10

    keys = acc_obj.keys()
    assert len(keys) == 10
    assert sorted(keys) == sorted(text_keys + yaml_keys)

    # Add a subdirectory — keys() must skip non-file entries (covers the
    # 'if os.path.isfile(path): False' branch)
    subdir = os.path.join(str(tmpdir), "subdir")
    os.makedirs(subdir)
    keys = acc_obj.keys()
    assert len(keys) == 10


def test_apprise_config_list_includes_lock_only_key(tmpdir):
    """A login-only key is occupied and must appear in the key list."""
    acc_obj = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.SIMPLE)

    # Lock-only key: no content was ever put(), only a login assigned
    assert acc_obj.set_auth("lockonly", "user", "pass")

    # A regular key with actual content for comparison
    assert acc_obj.put("withcontent", "mailto://test:pass@gmail.com", ConfigFormat.TEXT.value)

    keys = acc_obj.keys()
    assert sorted(keys) == sorted(["lockonly", "withcontent"])


@pytest.mark.parametrize("letter", ["a", "\u00e9", "\u65e5", "\U00020bb7"])
def test_the_longest_config_id_fits_a_file_name(tmpdir, letter):
    """Everything kept for the longest Config ID can be saved, listed and removed."""
    store = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.SIMPLE)
    key = letter * (CONFIG_ID_MAXLEN // len(letter.encode()))
    assert store.put(key, "json://localhost", "text") is True
    assert store.set_auth(key, "alice", "secret") is True
    assert store.write_reminders(store.reminder_path(key), []) is True
    assert store.keys() == [key]

    # The longest name of all is the one reminders take while being removed
    with open(store.reminder_path(key), "w") as f:
        f.write("{}")
    assert store.clear(key) is True
    assert store.clear_auth(key) is True
    assert store.keys() == []


def test_apprise_config_list_hash_mode(tmpdir):
    """
    Test Apprise Config Keys List using HASH mode
    """
    # Create our object to work with
    acc_obj = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.HASH)

    # Add a hidden file to the config directory (which should be ignored)
    hidden_file = os.path.join(str(tmpdir), ".hidden")
    with open(hidden_file, "w") as f:
        f.write("hidden file")

    # Write 5 text configs and 5 yaml configs
    content_text = "mailto://test:pass@gmail.com"
    content_yaml = """
    version: 1
    urls:
         - windows://
    """
    text_key_tpl = "test_apprise_config_list_simple_text_{}"
    yaml_key_tpl = "test_apprise_config_list_simple_yaml_{}"
    text_keys = [text_key_tpl.format(i) for i in range(5)]
    yaml_keys = [yaml_key_tpl.format(i) for i in range(5)]
    key = None
    for key in text_keys:
        assert acc_obj.put(key, content_text, ConfigFormat.TEXT.value)
    for key in yaml_keys:
        assert acc_obj.put(key, content_yaml, ConfigFormat.YAML.value)

    # Ensure the 10 configuration files (plus the hidden file) are the only
    # contents of the directory
    conf_dir, _ = acc_obj.path(key)
    contents = [name for name in os.listdir(conf_dir) if not name.startswith(".")]
    assert len(contents) == 1

    # does not search on hash mode
    keys = acc_obj.keys()
    assert len(keys) == 0


def test_apprise_config_io_simple_mode(tmpdir):
    """
    Test Apprise Config Disk Put/Get using SIMPLE mode
    """
    content = "mailto://test:pass@gmail.com"
    key = "test_apprise_config_io_simple"

    # Create our object to work with
    acc_obj = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.SIMPLE)

    # Verify that the content doesn't already exist
    assert acc_obj.get(key) == (None, "")

    # Write our content assigned to our key
    assert acc_obj.put(key, content, ConfigFormat.TEXT.value)

    with patch("tempfile.mkstemp", side_effect=OSError()):
        # We'll fail to write our key now
        assert not acc_obj.put(key, content, ConfigFormat.TEXT.value)

    # Get path details
    conf_dir, _ = acc_obj.path(key)

    # List content of directory
    contents = [name for name in os.listdir(conf_dir) if not name.startswith(".")]

    # There should be just 1 new file in this directory
    assert len(contents) == 1
    assert contents[0].endswith(".{}".format(SimpleFileExtension.TEXT))

    # Verify that the content is retrievable
    assert acc_obj.get(key) == (content, ConfigFormat.TEXT.value)

    # Test the handling of underlining disk/read exceptions
    with patch("builtins.open", side_effect=OSError()):
        # We'll fail to read our key now
        assert acc_obj.get(key) == (None, None)

    # Tidy up our content
    assert acc_obj.clear(key) is True

    # But the second time is okay as it no longer exists
    assert acc_obj.clear(key) is None

    with patch("os.remove") as mock_remove:
        mock_remove.side_effect = OSError(errno.EPERM)
        # OSError
        assert acc_obj.clear(key) is False

        # If we try to put the same file, we'll fail since
        # one exists there already
        assert not acc_obj.put(key, content, ConfigFormat.TEXT.value)

    # Now test with YAML file
    content = """
    version: 1

    urls:
       - windows://
    """

    # Write our content assigned to our key
    # This should gracefully clear the TEXT entry that was
    # previously in the spot
    assert acc_obj.put(key, content, ConfigFormat.YAML.value)

    # List content of directory
    contents = [name for name in os.listdir(conf_dir) if not name.startswith(".")]

    # There should STILL be just 1 new file in this directory
    assert len(contents) == 1
    assert contents[0].endswith(".{}".format(SimpleFileExtension.YAML))

    # Verify that the content is retrievable
    assert acc_obj.get(key) == (content, ConfigFormat.YAML.value)


def test_apprise_config_io_simple_mode_corrupt_encoding(tmpdir):
    """Treat invalid stored text as a read failure."""
    content = "mailto://test:pass@gmail.com"
    key = "test_apprise_config_io_simple_corrupt"

    acc_obj = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.SIMPLE)
    assert acc_obj.put(key, content, ConfigFormat.TEXT.value)

    conf_dir, filename = acc_obj.path(key)
    full_path = os.path.join(conf_dir, "{}.{}".format(filename, SimpleFileExtension.TEXT))
    with open(full_path, "wb") as f:
        f.write(b"\xff\xfe not valid utf-8")

    assert acc_obj.get(key) == (None, None)


def test_apprise_config_io_disabled_mode(tmpdir):
    """
    Test Apprise Config Disk Put/Get using DISABLED mode
    """
    content = "mailto://test:pass@gmail.com"
    key = "test_apprise_config_io_disabled"

    # Create our object to work with using an invalid mode
    acc_obj = AppriseConfigCache(str(tmpdir), mode="invalid")

    # We always fall back to disabled if we can't interpret the mode
    assert acc_obj.mode is AppriseStoreMode.DISABLED

    # Create our object to work with
    acc_obj = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.DISABLED)

    # Verify that the content doesn't already exist
    assert acc_obj.get(key) == (None, "")

    # Write our content assigned to our key
    # This isn't allowed
    assert acc_obj.put(key, content, ConfigFormat.TEXT.value) is False

    # Get path details
    conf_dir, _ = acc_obj.path(key)

    # List content of directory
    contents = os.listdir(conf_dir)

    # There should never be an entry
    assert len(contents) == 0

    # Content never exists
    assert acc_obj.clear(key) is None


def test_move_simple_mode(tmpdir):
    """A move relocates content correctly under SIMPLE mode's plain-filename layout."""
    acc_obj = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.SIMPLE)
    content = "mailto://test:pass@gmail.com"
    assert acc_obj.put("move_simple_src", content, ConfigFormat.TEXT.value)

    assert acc_obj.move("move_simple_src", "move_simple_dst") == MoveResult.MOVED
    assert acc_obj.get("move_simple_dst") == (content, ConfigFormat.TEXT.value)
    assert acc_obj.get("move_simple_src") == (None, "")


def test_move_never_replaces_a_concurrent_destination(tmpdir):
    """A destination created during a move wins and the source remains intact."""
    acc_obj = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.SIMPLE)
    source = "mailto://source:pass@gmail.com"
    competing = "mailto://other:pass@gmail.com"
    assert acc_obj.put("move_race_src", source, ConfigFormat.TEXT.value)
    assert acc_obj.set_auth("move_race_src", "alice", "secret")

    real_link = os.link
    published = False

    def publish_competitor(src, dst):
        nonlocal published
        if not published and dst.endswith(".cfg"):
            published = True
            # Simulate an add that lands after move() checked the destination.
            with open(dst, "wb") as destination:
                destination.write(competing.encode())
        return real_link(src, dst)

    with patch("os.link", side_effect=publish_competitor):
        assert acc_obj.move("move_race_src", "move_race_dst") == MoveResult.CONFLICT

    assert acc_obj.get("move_race_src") == (source, ConfigFormat.TEXT.value)
    assert acc_obj.get("move_race_dst") == (competing, ConfigFormat.TEXT.value)


def test_unprotected_move_never_replaces_concurrent_destination(tmpdir):
    """The no-login move path also preserves a concurrently created target."""
    acc_obj = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.SIMPLE)
    source = "mailto://source:pass@gmail.com"
    competing = "mailto://other:pass@gmail.com"
    assert acc_obj.put("move_openrace_src", source, ConfigFormat.TEXT.value)

    real_link = os.link

    def publish_competitor(src, dst):
        # Another writer wins immediately before the hard-link publish step.
        with open(dst, "wb") as destination:
            destination.write(competing.encode())
        return real_link(src, dst)

    with patch("os.link", side_effect=publish_competitor):
        assert acc_obj.move("move_openrace_src", "move_openrace_dst") == MoveResult.CONFLICT

    assert acc_obj.get("move_openrace_src") == (source, ConfigFormat.TEXT.value)
    assert acc_obj.get("move_openrace_dst") == (competing, ConfigFormat.TEXT.value)


def test_move_disabled_mode(tmpdir):
    """A disabled store can never move anything, matching put()/get() being no-ops."""
    acc_obj = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.DISABLED)
    assert acc_obj.move("move_disabled_src", "move_disabled_dst") == MoveResult.FAILED


def test_move_yaml_source(tmpdir):
    """A YAML-stored configuration is found and moved just as a TEXT one is."""
    acc_obj = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.HASH)
    content = "urls:\n  - mailto://test:pass@gmail.com\n"
    assert acc_obj.put("move_yaml_src", content, ConfigFormat.YAML.value)

    assert acc_obj.move("move_yaml_src", "move_yaml_dst") == MoveResult.MOVED
    assert acc_obj.get("move_yaml_dst") == (content, ConfigFormat.YAML.value)


def test_move_fails_when_destination_directory_unavailable(tmpdir):
    """A destination directory that can't be created fails the move cleanly; the source is untouched."""
    acc_obj = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.HASH)
    content = "mailto://test:pass@gmail.com"
    assert acc_obj.put("move_makedirs_src", content, ConfigFormat.TEXT.value)

    with patch("os.makedirs", side_effect=OSError("permission denied")):
        assert acc_obj.move("move_makedirs_src", "move_makedirs_dst") == MoveResult.FAILED

    assert acc_obj.get("move_makedirs_src") == (content, ConfigFormat.TEXT.value)
    assert acc_obj.get("move_makedirs_dst") == (None, "")


def test_move_handles_destination_directory_failure_after_guard(tmpdir):
    """A protected guard does not hide a later destination directory error."""
    acc_obj = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.HASH)
    content = "mailto://test:pass@gmail.com"
    assert acc_obj.put("move_latedir_src", content, ConfigFormat.TEXT.value)

    with (
        patch.object(acc_obj, "_auth_guard", return_value=nullcontext(True)),
        patch("os.makedirs", side_effect=OSError("permission denied")),
    ):
        assert acc_obj.move("move_latedir_src", "move_latedir_dst") == MoveResult.FAILED

    assert acc_obj.get("move_latedir_src") == (content, ConfigFormat.TEXT.value)


def test_move_cleanup_failure_never_restores_old_id(tmpdir):
    """Staging cleanup cannot leave the old Config ID usable."""
    acc_obj = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.HASH)
    content = "mailto://test:pass@gmail.com"
    assert acc_obj.put("move_strayorig_src", content, ConfigFormat.TEXT.value)
    assert acc_obj.set_auth("move_strayorig_src", "alice", "secret")

    with (
        patch("os.remove", side_effect=OSError("permission denied")),
    ):
        assert acc_obj.move("move_strayorig_src", "move_strayorig_dst") == MoveResult.MOVED

    assert acc_obj.get("move_strayorig_dst") == (content, ConfigFormat.TEXT.value)
    assert acc_obj.get("move_strayorig_src") == (None, "")
    assert acc_obj.verify_auth("move_strayorig_dst", "alice", "secret") is True
    assert acc_obj.get_auth("move_strayorig_src") is None


def test_move_keeps_destination_on_lock_cleanup_failure(tmpdir):
    """A destination remains protected when its old lock cannot be removed."""
    acc_obj = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.HASH)
    assert acc_obj.put("move_lockfallback_src", "mailto://test:pass@gmail.com", ConfigFormat.TEXT.value)
    assert acc_obj.set_auth("move_lockfallback_src", "alice", "secret")

    real_remove = os.remove

    def remove_side_effect(path):
        if path.endswith(".lock"):
            raise OSError("permission denied")
        return real_remove(path)

    with patch("os.remove", side_effect=remove_side_effect):
        assert acc_obj.move("move_lockfallback_src", "move_lockfallback_dst") == MoveResult.MOVED

    assert acc_obj.verify_auth("move_lockfallback_dst", "alice", "secret") is True


def test_move_stops_when_auth_lock_copy_fails(tmpdir):
    """Do not move content unless its destination lock is ready."""
    acc_obj = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.HASH)
    assert acc_obj.put("move_lockcopyfail_src", "mailto://test:pass@gmail.com", ConfigFormat.TEXT.value)
    assert acc_obj.set_auth("move_lockcopyfail_src", "alice", "secret")

    real_link = os.link

    def link_side_effect(src, dst):
        if dst.endswith(".lock"):
            raise OSError("cross-device link")
        return real_link(src, dst)

    def copy_side_effect(_src, dst):
        return not dst.endswith(".lock")

    with (
        patch("os.link", side_effect=link_side_effect),
        patch.object(acc_obj, "_exclusive_copy", side_effect=copy_side_effect),
    ):
        assert acc_obj.move("move_lockcopyfail_src", "move_lockcopyfail_dst") == MoveResult.FAILED

    assert acc_obj.get_auth("move_lockcopyfail_dst") is None
    assert acc_obj.verify_auth("move_lockcopyfail_src", "alice", "secret") is True
    assert acc_obj.get("move_lockcopyfail_src")[0] is not None
    assert acc_obj.get("move_lockcopyfail_dst") == (None, "")


def test_move_rolls_back_staged_lock_when_content_copy_fails(tmpdir):
    """A failed content move removes the staged destination lock."""
    acc_obj = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.HASH)
    content = "mailto://test:pass@gmail.com"
    assert acc_obj.put("move_contentfail_src", content, ConfigFormat.TEXT.value)
    assert acc_obj.set_auth("move_contentfail_src", "alice", "secret")

    real_copy2 = shutil.copy2
    real_link = os.link

    def copy2_side_effect(src, dst):
        if not src.endswith(".lock"):
            raise OSError("disk full")
        return real_copy2(src, dst)

    def link_side_effect(src, dst):
        if dst.endswith(".lock"):
            return real_link(src, dst)
        raise OSError("cross-device link")

    with (
        patch("os.link", side_effect=link_side_effect),
        patch("shutil.copy2", side_effect=copy2_side_effect),
    ):
        assert acc_obj.move("move_contentfail_src", "move_contentfail_dst") == MoveResult.FAILED

    assert acc_obj.get("move_contentfail_src") == (content, ConfigFormat.TEXT.value)
    assert acc_obj.get("move_contentfail_dst") == (None, "")
    assert acc_obj.verify_auth("move_contentfail_src", "alice", "secret") is True
    assert acc_obj.get_auth("move_contentfail_dst") is None


def test_move_reports_source_restore_failure(tmpdir):
    """A rollback error is contained after the destination is removed."""
    acc_obj = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.HASH)
    content = "mailto://test:pass@gmail.com"
    source = "move_restorefail_src"
    destination = "move_restorefail_dst"
    assert acc_obj.put(source, content, ConfigFormat.TEXT.value)
    assert acc_obj.set_auth(source, "alice", "secret")

    src_text, _src_yaml = acc_obj._content_paths(source)
    real_replace = os.replace
    real_link = os.link

    def replace_side_effect(from_path, to_path):
        if os.path.basename(from_path).startswith(".move-source-") and to_path == src_text:
            raise OSError("source directory became read-only")
        return real_replace(from_path, to_path)

    def link_side_effect(from_path, to_path):
        if not to_path.endswith(".lock"):
            raise OSError("publish failed")
        return real_link(from_path, to_path)

    with (
        patch("os.replace", side_effect=replace_side_effect),
        patch("os.link", side_effect=link_side_effect),
        patch.object(acc_obj, "_exclusive_copy", return_value=False),
    ):
        assert acc_obj.move(source, destination) == MoveResult.FAILED

    assert acc_obj.get(destination) == (None, "")
    assert acc_obj.get_auth(destination) is None


def test_move_skips_missing_staging_file_during_rollback(tmpdir):
    """Rollback restores the rest when a staging file was removed outside the move."""
    acc_obj = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.SIMPLE)
    source = "move_missingstage_src"
    destination = "move_missingstage_dst"
    content = "mailto://test:pass@gmail.com"
    assert acc_obj.put(source, content, ConfigFormat.TEXT.value)
    assert acc_obj.set_auth(source, "user", "pass")

    def remove_stage(stage, _destination):
        # The login is published first, so it is the one that goes missing
        os.remove(stage)
        raise OSError("publish failed")

    with (
        patch("os.link", side_effect=remove_stage),
        patch.object(acc_obj, "_exclusive_copy", return_value=False),
        patch.object(utils_module.logger, "error", wraps=utils_module.logger.error) as error,
    ):
        assert acc_obj.move(source, destination) == MoveResult.FAILED

    # The missing file is reported and the configuration is still put back
    assert any("Could not restore move source" in call.args[0] for call in error.call_args_list)
    assert acc_obj.get(source) == (content, ConfigFormat.TEXT.value)
    assert acc_obj.get(destination) == (None, "")


def test_move_rolls_back_lock_when_content_directory_fails(tmpdir):
    """A staged lock is removed if the content directory becomes unavailable."""
    acc_obj = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.HASH)
    content = "mailto://test:pass@gmail.com"
    assert acc_obj.put("move_dirfail_src", content, ConfigFormat.TEXT.value)
    assert acc_obj.set_auth("move_dirfail_src", "alice", "secret")

    real_makedirs = os.makedirs
    calls = 0

    def makedirs_side_effect(path, *args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 3:
            raise OSError("permission denied")
        return real_makedirs(path, *args, **kwargs)

    with patch("os.makedirs", side_effect=makedirs_side_effect):
        assert acc_obj.move("move_dirfail_src", "move_dirfail_dst") == MoveResult.FAILED

    assert acc_obj.get("move_dirfail_src") == (content, ConfigFormat.TEXT.value)
    assert acc_obj.get("move_dirfail_dst") == (None, "")
    assert acc_obj.verify_auth("move_dirfail_src", "alice", "secret") is True
    assert acc_obj.get_auth("move_dirfail_dst") is None


def test_move_fails_when_auth_directory_is_unavailable(tmpdir):
    """Keep the source untouched when its destination cannot be protected."""
    acc_obj = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.HASH)
    content = "mailto://test:pass@gmail.com"
    assert acc_obj.put("move_authdir_src", content, ConfigFormat.TEXT.value)
    assert acc_obj.set_auth("move_authdir_src", "alice", "secret")

    with patch("os.makedirs", side_effect=OSError("permission denied")):
        assert acc_obj.move("move_authdir_src", "move_authdir_dst") == MoveResult.FAILED

    assert acc_obj.get("move_authdir_src") == (content, ConfigFormat.TEXT.value)
    assert acc_obj.get("move_authdir_dst") == (None, "")
    assert acc_obj.verify_auth("move_authdir_src", "alice", "secret") is True


def test_move_handles_auth_directory_failure_after_guard(tmpdir):
    """A login-protected source stays intact if its target lock directory fails."""
    acc_obj = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.HASH)
    content = "mailto://test:pass@gmail.com"
    assert acc_obj.put("move_authlate_src", content, ConfigFormat.TEXT.value)
    assert acc_obj.set_auth("move_authlate_src", "alice", "secret")

    with (
        patch.object(acc_obj, "_auth_guard", return_value=nullcontext(True)),
        patch("os.makedirs", side_effect=OSError("permission denied")),
    ):
        assert acc_obj.move("move_authlate_src", "move_authlate_dst") == MoveResult.FAILED

    assert acc_obj.get("move_authlate_src") == (content, ConfigFormat.TEXT.value)
    assert acc_obj.verify_auth("move_authlate_src", "alice", "secret") is True


def test_move_rolls_back_when_source_staging_fails(tmpdir):
    """A failed source rename restores every file staged before it."""
    acc_obj = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.SIMPLE)
    content = "mailto://test:pass@gmail.com"
    assert acc_obj.put("move_lockcleanup_src", content, ConfigFormat.TEXT.value)
    assert acc_obj.set_auth("move_lockcleanup_src", "alice", "secret")
    src_path, src_name = acc_obj.auth_path("move_lockcleanup_src")
    src_file = os.path.join(src_path, src_name)
    real_replace = os.replace

    def replace_side_effect(source, destination):
        if source == src_file:
            raise OSError("permission denied")
        return real_replace(source, destination)

    with patch("os.replace", side_effect=replace_side_effect):
        assert acc_obj.move("move_lockcleanup_src", "move_lockcleanup_dst") == MoveResult.FAILED

    assert acc_obj.get("move_lockcleanup_src") == (content, ConfigFormat.TEXT.value)
    assert acc_obj.verify_auth("move_lockcleanup_src", "alice", "secret") is True
    assert acc_obj.get_auth("move_lockcleanup_dst") is None


def test_move_lock_only_source_relocates_the_lock(tmpdir):
    """A lock-only key moves by relocating its login lock."""
    acc_obj = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.SIMPLE)
    assert acc_obj.set_auth("move_lockonly_src", "alice", "secret")

    assert acc_obj.move("move_lockonly_src", "move_lockonly_dst") == MoveResult.MOVED
    assert acc_obj.verify_auth("move_lockonly_dst", "alice", "secret") is True
    assert acc_obj.get_auth("move_lockonly_src") is None


def test_move_lock_only_fails_when_lock_cannot_move(tmpdir):
    """A lock-only move fails when its protected copy cannot be written."""
    acc_obj = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.SIMPLE)
    assert acc_obj.set_auth("move_lockonlyfail_src", "alice", "secret")

    with (
        patch("os.link", side_effect=OSError("cross-device link")),
        patch.object(acc_obj, "_exclusive_copy", return_value=False),
    ):
        assert acc_obj.move("move_lockonlyfail_src", "move_lockonlyfail_dst") == MoveResult.FAILED

    assert acc_obj.verify_auth("move_lockonlyfail_src", "alice", "secret") is True


def test_move_fails_when_guard_file_creation_fails(tmpdir):
    """A move fails cleanly when its per-key guard cannot be opened."""
    acc_obj = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.HASH)
    content = "mailto://test:pass@gmail.com"
    assert acc_obj.put("move_openfail_src", content, ConfigFormat.TEXT.value)

    real_open = os.open

    def open_side_effect(path, flags, *args, **kwargs):
        if path.endswith(".guard"):
            raise OSError("too many open files")
        return real_open(path, flags, *args, **kwargs)

    with (
        patch("os.open", side_effect=open_side_effect),
    ):
        assert acc_obj.move("move_openfail_src", "move_openfail_dst") == MoveResult.FAILED

    assert acc_obj.get("move_openfail_src") == (content, ConfigFormat.TEXT.value)
    assert acc_obj.get("move_openfail_dst") == (None, "")


def test_move_fails_when_guard_lock_unavailable(tmpdir):
    """A move fails cleanly when its per-key guard cannot be locked."""
    acc_obj = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.HASH)
    content = "mailto://test:pass@gmail.com"
    assert acc_obj.put("move_flockfail_src", content, ConfigFormat.TEXT.value)

    with (
        patch("fcntl.flock", side_effect=OSError("resource temporarily unavailable")),
    ):
        assert acc_obj.move("move_flockfail_src", "move_flockfail_dst") == MoveResult.FAILED

    assert acc_obj.get("move_flockfail_src") == (content, ConfigFormat.TEXT.value)
    assert acc_obj.get("move_flockfail_dst") == (None, "")


def _held_by_another_thread(guard):
    """Return what a ``guard()`` yields when entered from another thread."""
    held = []

    def take():
        with guard() as result:
            held.append(result)

    thread = threading.Thread(target=take)
    thread.start()
    thread.join()
    return held[0]


def test_removing_a_config_id_without_a_login_skips_the_auth_guard(tmpdir):
    """Only a Config ID with a saved login waits for the shared auth guard."""
    store = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.SIMPLE)
    with patch.object(store, "_auth_guard", side_effect=AssertionError("guard taken")):
        assert store.clear_auth("no-login") is None

    assert store.set_auth("login", "user", "pass")
    with patch.object(store, "_auth_guard", wraps=store._auth_guard) as guard:
        assert store.clear_auth("login") is True

    guard.assert_called_once_with()


def test_a_login_on_failing_storage_is_never_reported_as_absent(tmpdir):
    """A login that cannot be looked up is removed or reported as a failure."""
    store = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.SIMPLE)
    failure = OSError(errno.EIO, "storage failed")
    for remove_error, expected in ((failure, False), (None, True)):
        assert store.set_auth("key", "user", "pass")
        auth_file = os.path.join(*store.auth_path("key"))
        real_lstat, real_remove = os.lstat, os.remove

        def lstat(path, *args, real=real_lstat, auth_file=auth_file, **kwargs):
            if path == auth_file:
                raise failure

            return real(path, *args, **kwargs)

        def remove(path, *args, real=real_remove, auth_file=auth_file, error=remove_error, **kwargs):
            if path == auth_file and error:
                raise error

            return real(path, *args, **kwargs)

        with patch("os.lstat", side_effect=lstat), patch("os.remove", side_effect=remove):
            assert store.clear_auth("key") is expected

        # The login only stops working once it was really removed
        assert store.verify_auth("key", "user", "pass") is not expected


@pytest.mark.parametrize("mode", [AppriseStoreMode.HASH, AppriseStoreMode.SIMPLE])
def test_failing_storage_never_leaves_a_configuration_unprotected(tmpdir, mode):
    """A move or prune stops when it cannot tell which files are there."""
    store = AppriseConfigCache(str(tmpdir), mode=mode)
    assert store.put("key", "json://localhost", ConfigFormat.TEXT.value)
    assert store.set_auth("key", "user", "pass")
    auth_file = os.path.join(*store.auth_path("key"))
    os.utime(auth_file, (1, 1))
    real_stat = os.stat

    def failing(*broken):
        """Fail every lookup of these files."""

        def lookup(path, *args, **kwargs):
            if path in broken:
                raise OSError(errno.EIO, "storage failed")

            return real_stat(path, *args, **kwargs)

        return patch("os.stat", side_effect=lookup)

    with failing(auth_file):
        assert store.move("key", "other") == MoveResult.FAILED

    with failing(*store._content_paths("key")):
        assert store.prune_unused_locks(1) == 0

    # Reading reports the failure rather than nothing being saved
    with failing(*store._content_paths("key")), patch("builtins.open", side_effect=OSError(errno.EIO, "failed")):
        assert store.get("key") == (None, None)

    # The configuration and its login are still together
    assert store.get("key")[0] == "json://localhost"
    assert store.verify_auth("key", "user", "pass")
    assert store.get("other") == (None, "")

    # Both work again with the storage
    assert store.move("key", "other") == MoveResult.MOVED
    assert store.verify_auth("other", "user", "pass")


@pytest.mark.parametrize("problem", [None, "taken", "unpublished"])
def test_one_failed_lookup_never_splits_a_move(tmpdir, problem):
    """Whichever single file lookup fails, a configuration stays with its own login.

    - ``taken``: the new Config ID already has a login of its own.
    - ``unpublished``: the files cannot be put in place, so the move is undone.
    """
    # Prepared once, as saving a login takes a while
    ready = AppriseConfigCache(str(tmpdir.mkdir("ready")), mode=AppriseStoreMode.SIMPLE)
    assert ready.put("key", "json://localhost", ConfigFormat.TEXT.value)
    assert ready.set_auth("key", "user", "pass")
    if problem == "taken":
        assert ready.set_auth("other", "someone", "else")

    login = ready.get_auth("key")
    real_stat = os.stat
    results = set()
    failed_at = 0
    finished = False
    while not finished:
        failed_at += 1
        store = AppriseConfigCache(str(tmpdir.join(str(failed_at))), mode=AppriseStoreMode.SIMPLE)
        shutil.copytree(ready.root, store.root)
        lookups = 0

        def lookup(path, *args, root=store.root, failed_at=failed_at, **kwargs):
            """Fail only one of the lookups made in this store."""
            nonlocal lookups
            if str(path).startswith(root + os.sep):
                lookups += 1
                if lookups == failed_at:
                    raise OSError(errno.EIO, "storage failed")

            return real_stat(path, *args, **kwargs)

        broken_link = OSError(errno.EIO, "storage failed") if problem == "unpublished" else None
        with patch("os.stat", side_effect=lookup), patch("os.link", side_effect=broken_link, wraps=os.link):
            result = store.move("key", "other")

        # Every lookup had its turn once one more than there are is reached
        finished = lookups < failed_at
        results.add(result)
        moved = result == MoveResult.MOVED
        assert store.get("other" if moved else "key")[0] == "json://localhost"
        assert store.get_auth("other" if moved else "key") == login
        assert store.get("key" if moved else "other") == (None, "")
        assert store.has_auth("key") is not moved
        assert store.has_auth("other") is (moved or problem == "taken")

    assert failed_at > 10
    assert MoveResult.FAILED in results
    assert (MoveResult.MOVED in results) is (problem is None)


def test_undoing_a_move_puts_the_login_back_first(tmpdir):
    """A configuration put back after a failed move is never there without its login."""
    store = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.SIMPLE)
    assert store.put("key", "json://localhost", ConfigFormat.TEXT.value)
    assert store.set_auth("key", "user", "pass")
    real_replace = os.replace
    restored = []

    def replace(source, destination):
        real_replace(source, destination)
        if os.path.basename(source).startswith(".move-source-"):
            restored.append(store.has_auth("key"))

    with patch("os.link", side_effect=OSError(errno.EIO, "failed")), patch("os.replace", side_effect=replace):
        assert store.move("key", "other") == MoveResult.FAILED

    assert restored
    assert all(restored)
    assert store.get("key")[0] == "json://localhost"


def test_removing_a_login_that_was_just_removed(tmpdir):
    """A login removed by another request during the wait for the guard counts as already gone."""
    store = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.SIMPLE)
    assert store.set_auth("key", "user", "pass")

    def removed_first():
        os.remove(os.path.join(*store.auth_path("key")))
        return nullcontext(True)

    with patch.object(store, "_auth_guard", side_effect=removed_first):
        assert store.clear_auth("key") is None


@patch.object(utils_module, "AUTH_GUARD_WAIT", 0)
def test_a_login_is_not_changed_while_another_change_holds_the_guard(tmpdir):
    """A login change gives up, and keeps the old login, when the guard stays busy."""
    store = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.SIMPLE)
    assert store.set_auth("key", "user", "pass")

    holder = os.open(os.path.join(str(tmpdir), ".auth.guard"), os.O_RDWR | os.O_CREAT)
    fcntl.flock(holder, fcntl.LOCK_EX)
    try:
        assert store.set_auth("key", "user", "other") is False

    finally:
        os.close(holder)

    assert store.verify_auth("key", "user", "pass")


@patch.object(utils_module, "AUTH_GUARD_WAIT", 0.3)
def test_auth_guard_waits_briefly_for_a_busy_writer(tmpdir):
    """A second credential writer waits for the first, and gives up after AUTH_GUARD_WAIT."""
    store = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.HASH)
    with store._auth_guard() as held:
        assert held is True
        # Another request of this process gives up once the wait is over
        started = time.monotonic()
        assert _held_by_another_thread(store._auth_guard) is False
        assert 0.2 < time.monotonic() - started < 5

    # Another process, which holds the lock file itself
    holder = os.open(os.path.join(str(tmpdir), ".auth.guard"), os.O_RDWR)
    fcntl.flock(holder, fcntl.LOCK_EX)
    try:
        started = time.monotonic()
        assert _held_by_another_thread(store._auth_guard) is False
        assert 0.2 < time.monotonic() - started < 5

    finally:
        os.close(holder)

    # Free again once both let go
    assert _held_by_another_thread(store._auth_guard) is True

    # A writer that finishes during the wait lets the next one in
    waiter = []
    with patch.object(utils_module, "AUTH_GUARD_WAIT", 5), store._auth_guard() as held:
        assert held is True
        thread = threading.Thread(target=lambda: waiter.append(_held_by_another_thread(store._auth_guard)))
        thread.start()
        time.sleep(0.2)

    thread.join()
    assert waiter == [True]


def test_set_auth_rejects_colon_in_username(tmpdir):
    """Reject usernames that conflict with Basic Auth's colon separator."""
    acc_obj = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.SIMPLE)
    assert not acc_obj.set_auth("colon_username_key", "ali:ce", "secret")
    assert not acc_obj.has_auth("colon_username_key")


def test_prune_unused_locks_hash_mode(tmpdir):
    """Prune only old HASH-mode locks without configuration content."""
    acc_obj = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.HASH)

    old_key = "test_prune_hash_old"
    young_key = "test_prune_hash_young"
    configured_key = "test_prune_hash_configured"

    assert acc_obj.set_auth(old_key, "alice", "secret")
    assert acc_obj.set_auth(young_key, "alice", "secret")
    assert acc_obj.set_auth(configured_key, "alice", "secret")
    assert acc_obj.put(configured_key, "mailto://test:pass@gmail.com", ConfigFormat.TEXT.value)

    old_path, old_filename = acc_obj.auth_path(old_key)
    _backdate(os.path.join(old_path, old_filename), seconds_ago=1000)
    configured_path, configured_filename = acc_obj.auth_path(configured_key)
    _backdate(os.path.join(configured_path, configured_filename), seconds_ago=1000)

    pruned = acc_obj.prune_unused_locks(older_than_seconds=500)

    assert pruned == 1
    assert not acc_obj.has_auth(old_key)
    assert acc_obj.has_auth(young_key)
    # Configuration content protects an old lock from pruning.
    assert acc_obj.has_auth(configured_key)
    assert acc_obj.get(configured_key) == ("mailto://test:pass@gmail.com", ConfigFormat.TEXT.value)


def test_hash_prune_removes_empty_prefix_directories(tmpdir):
    """Maintenance removes empty hash buckets but never the store root."""
    acc_obj = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.HASH)
    empty_prefix = os.path.join(str(tmpdir), "ab")
    os.makedirs(empty_prefix)

    assert acc_obj.prune_unused_locks(older_than_seconds=500) == 0
    assert not os.path.exists(empty_prefix)
    assert os.path.isdir(str(tmpdir))


def test_hash_prune_tolerates_empty_directory_cleanup_failure(tmpdir):
    """A denied empty-directory cleanup does not fail the prune operation."""
    acc_obj = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.HASH)
    empty_prefix = os.path.join(str(tmpdir), "ab")
    os.makedirs(empty_prefix)

    with patch("os.rmdir", side_effect=OSError(errno.EPERM, "denied")):
        assert acc_obj.prune_unused_locks(older_than_seconds=500) == 0

    assert os.path.isdir(empty_prefix)


def test_prune_releases_guard_after_unexpected_failure(tmpdir):
    """An unexpected scan failure cannot leave the maintenance guard locked."""
    acc_obj = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.HASH)

    with (
        patch.object(acc_obj, "_prune_unused_locks", side_effect=RuntimeError("scan failed")),
        pytest.raises(RuntimeError),
    ):
        acc_obj.prune_unused_locks(older_than_seconds=500)

    # Both locks were let go
    assert _held_by_another_thread(acc_obj._auth_guard) is True
    assert _held_by_another_thread(acc_obj.reminder_guard) is None


def test_login_changes_need_reminder_lock(tmpdir):
    """Login changes, moves and pruning stop cleanly if the reminder lock cannot be opened."""
    acc_obj = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.SIMPLE)
    assert acc_obj.set_auth("key", "user", "pass")

    with patch.object(acc_obj, "reminder_guard", side_effect=OSError("denied")):
        assert acc_obj.set_auth("key", "user", "other") is False
        assert acc_obj.set_access("key", "disabled") is False
        assert acc_obj.clear_auth("key") is False
        assert acc_obj.move("key", "other") == MoveResult.FAILED
        assert acc_obj.prune_unused_locks(older_than_seconds=0) == 0

    # The login was left as it was
    assert acc_obj.verify_auth("key", "user", "pass")


def test_prune_skips_when_guard_is_unavailable(tmpdir):
    """Maintenance leaves every lock untouched if its write guard fails."""
    acc_obj = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.HASH)

    with patch.object(acc_obj, "_auth_guard", return_value=nullcontext(False)):
        assert acc_obj.prune_unused_locks(older_than_seconds=500) == 0


def test_prune_unused_locks_simple_mode(tmpdir):
    acc_obj = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.SIMPLE)

    old_key = "test_prune_simple_old"
    young_key = "test_prune_simple_young"
    configured_key = "test_prune_simple_configured"

    assert acc_obj.set_auth(old_key, "alice", "secret")
    assert acc_obj.set_auth(young_key, "alice", "secret")
    assert acc_obj.set_auth(configured_key, "alice", "secret")
    assert acc_obj.put(configured_key, "mailto://test:pass@gmail.com", ConfigFormat.TEXT.value)

    old_path, old_filename = acc_obj.auth_path(old_key)
    _backdate(os.path.join(old_path, old_filename), seconds_ago=1000)
    configured_path, configured_filename = acc_obj.auth_path(configured_key)
    _backdate(os.path.join(configured_path, configured_filename), seconds_ago=1000)

    pruned = acc_obj.prune_unused_locks(older_than_seconds=500)

    assert pruned == 1
    assert not acc_obj.has_auth(old_key)
    assert acc_obj.has_auth(young_key)
    # This old lock remains because its configuration still exists.
    assert acc_obj.has_auth(configured_key)
    assert acc_obj.get(configured_key) == ("mailto://test:pass@gmail.com", ConfigFormat.TEXT.value)


@pytest.mark.parametrize("mode", [AppriseStoreMode.SIMPLE, AppriseStoreMode.HASH])
@pytest.mark.parametrize("access", ["user", "locked", "disabled"])
def test_prune_keeps_locks_beside_reminders(tmpdir, mode, access):
    """An old access record stays while reminders without a configuration still use it."""
    acc_obj = AppriseConfigCache(str(tmpdir), mode=mode)
    key = "test_prune_reminders"
    assert acc_obj.set_auth(key, "alice", "secret", access=access)
    reminder_file = acc_obj.reminder_path(key)
    with acc_obj.reminder_guard():
        assert acc_obj.write_reminders(reminder_file, [{"id": "a", "urls": ["json://one.example"]}])

    path, filename = acc_obj.auth_path(key)
    _backdate(os.path.join(path, filename), seconds_ago=1000)
    assert acc_obj.prune_unused_locks(older_than_seconds=500) == 0
    assert acc_obj.has_auth(key)

    # Once the reminders are gone, the record is pruned as before
    with acc_obj.reminder_guard():
        assert acc_obj.write_reminders(reminder_file, [])

    assert acc_obj.prune_unused_locks(older_than_seconds=500) == 1
    assert not acc_obj.has_auth(key)


def test_keys_include_reminder_only_keys(tmpdir):
    """A Config ID holding only reminders is listed, so the global reminder list finds it."""
    acc_obj = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.SIMPLE)
    with acc_obj.reminder_guard():
        assert acc_obj.write_reminders(acc_obj.reminder_path("only-reminders"), [{"id": "a"}])

    assert acc_obj.keys() == ["only-reminders"]


def test_prune_removes_all_eligible(tmpdir):
    """Prune every eligible lock without changing unlocked configurations."""
    acc_obj = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.SIMPLE)

    keys = ["test_prune_multi_a", "test_prune_multi_b", "test_prune_multi_c"]
    for key in keys:
        assert acc_obj.set_auth(key, "alice", "secret")
        path, filename = acc_obj.auth_path(key)
        _backdate(os.path.join(path, filename), seconds_ago=1000)

    # Pruning must not touch an unrelated, unlocked configuration.
    unlocked_key = "test_prune_multi_unlocked"
    assert acc_obj.put(unlocked_key, "mailto://test:pass@gmail.com", ConfigFormat.TEXT.value)

    pruned = acc_obj.prune_unused_locks(older_than_seconds=500)

    assert pruned == 3
    for key in keys:
        assert not acc_obj.has_auth(key)
    assert acc_obj.get(unlocked_key) == ("mailto://test:pass@gmail.com", ConfigFormat.TEXT.value)


def test_prune_skips_remove_errors(tmpdir):
    """A removal error does not stop the prune run."""
    acc_obj = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.SIMPLE)

    key = "test_prune_remove_failure"
    assert acc_obj.set_auth(key, "alice", "secret")
    path, filename = acc_obj.auth_path(key)
    _backdate(os.path.join(path, filename), seconds_ago=1000)

    with patch("os.remove") as mock_remove:
        mock_remove.side_effect = OSError(errno.EPERM)
        pruned = acc_obj.prune_unused_locks(older_than_seconds=500)

    assert pruned == 0
    assert acc_obj.has_auth(key)


def test_prune_skips_mtime_errors(tmpdir):
    """Skip locks whose modification time cannot be read."""
    acc_obj = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.SIMPLE)

    key = "test_prune_getmtime_failure"
    assert acc_obj.set_auth(key, "alice", "secret")
    path, filename = acc_obj.auth_path(key)
    _backdate(os.path.join(path, filename), seconds_ago=1000)

    with patch("os.path.getmtime") as mock_getmtime:
        mock_getmtime.side_effect = OSError(errno.ENOENT)
        pruned = acc_obj.prune_unused_locks(older_than_seconds=500)

    assert pruned == 0
    assert acc_obj.has_auth(key)


def test_hash_prune_ignores_foreign_dirs(tmpdir):
    """HASH-mode pruning only scans its two-character prefix directories."""
    acc_obj = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.HASH)

    foreign_dir = os.path.join(str(tmpdir), "store")
    os.makedirs(foreign_dir)
    foreign_lock = os.path.join(foreign_dir, ".notavalidhash.lock")
    with open(foreign_lock, "w") as f:
        f.write("not an auth lock")
    _backdate(foreign_lock, seconds_ago=1000)

    assert acc_obj.prune_unused_locks(older_than_seconds=500) == 0
    assert os.path.isfile(foreign_lock)


def test_hash_prune_skips_symlink_dirs(tmpdir):
    """Do not follow prefix-directory links outside the configuration root."""
    acc_obj = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.HASH)

    outside_dir = os.path.join(str(tmpdir), "outside-the-config-root")
    os.makedirs(outside_dir)
    outside_lock = os.path.join(outside_dir, "." + ("a" * 54) + ".lock")
    with open(outside_lock, "w") as f:
        f.write("not an auth lock")
    _backdate(outside_lock, seconds_ago=1000)

    symlinked_prefix = os.path.join(str(tmpdir), "aa")
    os.symlink(outside_dir, symlinked_prefix, target_is_directory=True)

    assert acc_obj.prune_unused_locks(older_than_seconds=500) == 0
    assert os.path.isfile(outside_lock)


def test_simple_prune_ignores_bad_names(tmpdir):
    """SIMPLE-mode pruning ignores invalid configuration keys."""
    acc_obj = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.SIMPLE)
    os.makedirs(str(tmpdir), exist_ok=True)

    malformed_lock = os.path.join(str(tmpdir), ". not valid!.lock")
    with open(malformed_lock, "w") as f:
        f.write("not an auth lock")
    _backdate(malformed_lock, seconds_ago=1000)

    assert acc_obj.prune_unused_locks(older_than_seconds=500) == 0
    assert os.path.isfile(malformed_lock)


def test_prune_skips_list_errors(tmpdir):
    """A directory listing error does not stop the prune run."""
    acc_obj = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.SIMPLE)

    key = "test_prune_listdir_failure"
    assert acc_obj.set_auth(key, "alice", "secret")
    path, filename = acc_obj.auth_path(key)
    _backdate(os.path.join(path, filename), seconds_ago=1000)

    with patch("os.listdir") as mock_listdir:
        mock_listdir.side_effect = OSError(errno.EACCES)
        pruned = acc_obj.prune_unused_locks(older_than_seconds=500)

    assert pruned == 0
    assert acc_obj.has_auth(key)


def test_prune_unused_locks_disabled_mode_is_a_noop(tmpdir):
    acc_obj = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.DISABLED)
    assert acc_obj.prune_unused_locks(older_than_seconds=0) == 0


def test_prune_missing_root(tmpdir):
    """A missing configuration root has nothing to prune."""
    acc_obj = AppriseConfigCache(os.path.join(str(tmpdir), "does-not-exist"), mode=AppriseStoreMode.HASH)
    assert acc_obj.prune_unused_locks(older_than_seconds=0) == 0

    acc_obj = AppriseConfigCache(os.path.join(str(tmpdir), "also-missing"), mode=AppriseStoreMode.SIMPLE)
    assert acc_obj.prune_unused_locks(older_than_seconds=0) == 0

    # The guarded helper remains safe if the root disappears after locking.
    missing = os.path.join(str(tmpdir), "removed-after-guard")
    acc_obj = AppriseConfigCache(missing, mode=AppriseStoreMode.HASH)
    assert acc_obj._prune_unused_locks(older_than_seconds=0) == 0


@pytest.mark.parametrize("mode", (AppriseStoreMode.HASH, AppriseStoreMode.SIMPLE))
def test_get_file_times_for_stored_config(tmpdir, mode):
    """Stored configurations expose stable creation and modification times."""
    store = AppriseConfigCache(str(tmpdir), mode=mode)
    assert store.get_file_times("time-key") == (None, None)

    assert store.put("time-key", "json://localhost", ConfigFormat.TEXT.value)
    created, mtime = store.get_file_times("time-key")

    assert isinstance(created, datetime)
    assert isinstance(mtime, datetime)

    original_timestamp = datetime(2020, 1, 2, 3, 4, 5).timestamp()
    os.utime(store._creation_path("time-key"), (original_timestamp, original_timestamp))
    assert store.put("time-key", "json://example.com", ConfigFormat.TEXT.value)

    updated_created, updated_mtime = store.get_file_times("time-key")
    assert updated_created == datetime.fromtimestamp(original_timestamp)
    assert updated_mtime >= mtime

    assert store.move("time-key", "moved-time-key") == MoveResult.MOVED
    moved_created, _ = store.get_file_times("moved-time-key")
    assert moved_created == updated_created
    assert store.clear("moved-time-key") is True
    assert not os.path.exists(store._creation_path("moved-time-key"))


@override_settings(TIME_ZONE="America/New_York")
def test_get_file_times_use_configured_timezone(tmpdir):
    """Configuration times follow the configured zone across DST changes."""
    store = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.SIMPLE)
    assert store.put("zoned-time-key", "json://localhost", ConfigFormat.TEXT.value)

    created_timestamp = datetime(2026, 1, 15, 12, tzinfo=UTC).timestamp()
    modified_timestamp = datetime(2026, 7, 15, 12, tzinfo=UTC).timestamp()
    os.utime(store._creation_path("zoned-time-key"), (created_timestamp, created_timestamp))
    content_path = next(path for path in store._content_paths("zoned-time-key") if os.path.isfile(path))
    os.utime(content_path, (modified_timestamp, modified_timestamp))

    created, modified = store.get_file_times("zoned-time-key")
    assert created == datetime(2026, 1, 15, 7)
    assert modified == datetime(2026, 7, 15, 8)


@override_settings(TIME_ZONE="Not/A-Timezone")
def test_configured_datetime_handles_unknown_timezone():
    """An invalid embedded setting falls back without hiding file details."""
    assert isinstance(_configured_datetime(0), datetime)


def test_get_file_times_is_empty_when_storage_is_disabled(tmpdir):
    """Disabled storage has no configuration timestamps."""
    store = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.DISABLED)
    assert store.get_file_times("time-key") == (None, None)


def test_clear_reports_creation_marker_removal_failure(tmpdir):
    """A marker we cannot delete makes the clear report a failure."""
    store = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.HASH)
    assert store.put("marker-key", "json://localhost", ConfigFormat.TEXT.value)

    marker = store._creation_path("marker-key")
    real_remove = os.remove

    def remove(path, *args, **kwargs):
        if path == marker:
            raise OSError(errno.EACCES, "denied")

        return real_remove(path, *args, **kwargs)

    with patch("os.remove", side_effect=remove):
        assert store.clear("marker-key") is False


def test_creation_marker_open_failure_is_not_fatal(tmpdir):
    """A marker we cannot create is logged and skipped, not raised."""
    store = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.HASH)

    with patch("os.open", side_effect=OSError(errno.EACCES, "denied")):
        assert store._record_creation_time("open-fail-key") is None

    assert not os.path.exists(store._creation_path("open-fail-key"))


def test_creation_marker_timestamp_failure_is_not_fatal(tmpdir):
    """A marker that cannot be backdated keeps its own creation time."""
    store = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.HASH)
    assert store.put("utime-fail-key", "json://localhost", ConfigFormat.TEXT.value)

    # Drop the marker put() wrote so a fresh one gets created below
    marker = store._creation_path("utime-fail-key")
    os.remove(marker)

    original_timestamp = datetime(2020, 1, 2, 3, 4, 5).timestamp()
    with patch("os.utime", side_effect=OSError(errno.EACCES, "denied")):
        assert store._record_creation_time("utime-fail-key", original_timestamp) is None

    # The marker still exists; only its timestamp could not be restored
    assert os.path.exists(marker)
    assert os.path.getmtime(marker) != original_timestamp


def test_get_file_times_is_empty_when_content_is_unreadable(tmpdir):
    """Content we cannot stat reports no timestamps at all."""
    store = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.HASH)
    assert store.put("unreadable-key", "json://localhost", ConfigFormat.TEXT.value)

    with patch("os.stat", side_effect=OSError(errno.EACCES, "denied")):
        assert store.get_file_times("unreadable-key") == (None, None)


@pytest.mark.parametrize("mode", [AppriseStoreMode.HASH, AppriseStoreMode.SIMPLE])
def test_reminders_round_trip(tmpdir, mode):
    """Reminders are saved, listed, read back and removed in either mode."""
    store = AppriseConfigCache(str(tmpdir), mode=mode)
    assert store.put("reminder-key", "json://localhost", ConfigFormat.TEXT.value)
    reminder_file = store.reminder_path("reminder-key")

    # Nothing is stored until the first event is saved
    assert store.read_reminders(reminder_file) == []
    assert store.reminder_files() == []

    with store.reminder_guard():
        assert store.write_reminders(reminder_file, [{"id": "a"}, {"id": "b"}]) is True

    assert store.read_reminders(reminder_file) == [{"id": "a"}, {"id": "b"}]
    assert store.reminder_files() == [reminder_file]
    # The scheduler finds the configuration through the reminder file alone
    assert store.reminder_config(reminder_file) == ("json://localhost", ConfigFormat.TEXT.value)

    # A reminder file lists its Config ID, never its hidden file name
    if mode == AppriseStoreMode.SIMPLE:
        assert store.keys() == ["reminder-key"]

    # Saving no events removes the file, and removing it again is harmless
    with store.reminder_guard():
        assert store.write_reminders(reminder_file, []) is True
        assert store.write_reminders(reminder_file, []) is True

    assert not os.path.exists(reminder_file)


def test_reminder_files_skips_unrelated_entries(tmpdir):
    """Only real reminder files are listed."""
    store = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.HASH)
    assert store.reminder_files() == []

    prefix = tmpdir.mkdir("ab")
    prefix.join(".ignored.tmp").write("{}")
    prefix.join(".reminders").write("{}")
    prefix.join("visible.reminders").write("{}")
    prefix.join(".real.reminders").write("{}")
    # Directories that are not hash prefixes are left alone
    tmpdir.mkdir("not-a-prefix").join(".other.reminders").write("{}")
    assert store.reminder_files() == [str(prefix.join(".real.reminders"))]

    # Directories that cannot be listed are left out, or make a complete
    # listing impossible
    with patch("os.listdir", side_effect=OSError(errno.EACCES, "denied")):
        assert store.reminder_files() == []
        assert store.reminder_files(complete=True) is None

    with patch("os.scandir", side_effect=OSError(errno.EIO, "unavailable")):
        assert store.reminder_files() == []
        assert store.reminder_files(complete=True) is None

    disabled = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.DISABLED)
    assert disabled.reminder_files() == []

    missing = AppriseConfigCache(str(tmpdir.join("missing")), mode=AppriseStoreMode.HASH)
    assert missing.reminder_files() == []
    assert missing.reminder_files(complete=True) == []


def test_read_reminders_rejects_damaged_files(tmpdir):
    """A damaged reminders reads as None instead of raising."""
    path = tmpdir.join(".key.reminders")

    path.write("not json")
    assert AppriseConfigCache.read_reminders(str(path)) is None

    path.write('["no", "events", "key"]')
    assert AppriseConfigCache.read_reminders(str(path)) is None

    path.write('{"events": "not a list"}')
    assert AppriseConfigCache.read_reminders(str(path)) is None

    # Entries that are not events are dropped
    path.write('{"events": [{"id": "a"}, 7]}')
    assert AppriseConfigCache.read_reminders(str(path)) == [{"id": "a"}]


@pytest.mark.parametrize("content", ["not json", '{"events": "not a list"}'])
def test_a_reminder_file_already_reported_is_read_quietly(tmpdir, caplog, content):
    """A damaged file is warned about, or only noted at debug level once already reported."""
    path = tmpdir.join(".key.reminders")
    path.write(content)
    with caplog.at_level(logging.DEBUG, logger="django"):
        assert AppriseConfigCache.read_reminders(str(path)) is None
        assert AppriseConfigCache.read_reminders(str(path), quiet=True) is None

    levels = [r.levelno for r in caplog.records if str(path) in r.getMessage()]
    assert levels == [logging.WARNING, logging.DEBUG]


def test_an_unlistable_reminder_folder_is_reported(tmpdir, caplog):
    """A configuration folder that cannot be listed is logged, quietly once already reported."""
    store = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.HASH)
    with (
        patch("os.scandir", side_effect=OSError(errno.EACCES, "denied")),
        caplog.at_level(logging.DEBUG, logger="django"),
    ):
        assert store.reminder_files(complete=True) is None
        assert store.reminder_files(complete=True, quiet=True) is None

    levels = [r.levelno for r in caplog.records if "Could not list reminders" in r.getMessage()]
    assert levels == [logging.WARNING, logging.DEBUG]


def test_write_reminders_failures(tmpdir):
    """A reminder file that cannot be written leaves no temporary file behind."""
    store = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.SIMPLE)
    reminder_file = store.reminder_path("key")

    with patch("tempfile.mkstemp", side_effect=OSError(errno.EACCES, "denied")):
        assert store.write_reminders(reminder_file, [{"id": "a"}]) is False

    with patch("os.replace", side_effect=OSError(errno.EACCES, "denied")):
        assert store.write_reminders(reminder_file, [{"id": "a"}]) is False

    assert os.listdir(str(tmpdir)) == []

    assert store.write_reminders(reminder_file, [{"id": "a"}]) is True
    with patch("os.remove", side_effect=OSError(errno.EACCES, "denied")):
        assert store.write_reminders(reminder_file, []) is False

    # A folder that cannot be put on disk, as on some network shares, is fine
    with patch("os.fsync", side_effect=[None, OSError(errno.EINVAL, "not supported")]):
        assert store.write_reminders(reminder_file, [{"id": "b"}]) is True

    # So is a file that cannot be, but a real write error still fails
    with patch("os.fsync", side_effect=OSError(errno.ENOTSUP, "not supported")):
        assert store.write_reminders(reminder_file, [{"id": "b"}]) is True

    with patch("os.fsync", side_effect=OSError(errno.EIO, "disk error")):
        assert store.write_reminders(reminder_file, [{"id": "c"}]) is False

    assert store.read_reminders(reminder_file) == [{"id": "b"}]


def test_saves_count_once_readers_see_them(tmpdir):
    """A save already in place counts even when its folder cannot be put on disk."""
    store = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.SIMPLE)
    reminder_file = store.reminder_path("key")
    real_fsync = os.fsync

    def fsync(descriptor):
        # Files reach the disk; their folder does not
        if os.path.isdir("/proc/self/fd/{}".format(descriptor)):
            raise OSError(errno.EIO, "I/O")
        real_fsync(descriptor)

    with patch("os.fsync", side_effect=fsync):
        assert store.put("key", "json://localhost", ConfigFormat.TEXT.value) is True
        assert store.set_auth("key", "user", "pass") is True
        assert store.write_reminders(reminder_file, [{"id": "a"}]) is True

    assert store.get("key") == ("json://localhost", ConfigFormat.TEXT.value)
    assert store.verify_auth("key", "user", "pass") is True
    assert store.read_reminders(reminder_file) == [{"id": "a"}]


def test_clear_removes_reminders(tmpdir):
    """Replacing a configuration keeps its reminders; deleting it removes them."""
    for mode in (AppriseStoreMode.HASH, AppriseStoreMode.SIMPLE):
        store = AppriseConfigCache(str(tmpdir.mkdir(str(mode))), mode=mode)
        assert store.put("key", "json://localhost", ConfigFormat.TEXT.value)
        source = tmpdir.join(f"{mode}.txt")
        source.write_binary(str(mode).encode())
        digest, _size = store.store_reminder_file(str(source))
        reminder_file = store.reminder_path("key")
        event = {"id": "a", "enabled": False, "attach": [{"file": digest}]}
        assert store.write_reminders(reminder_file, [event]) is True
        assert store.reminder_has_config(reminder_file) is True

        # Replacing the configuration keeps its reminders
        assert store.put("key", "urls:\n  - json://localhost", ConfigFormat.YAML.value)
        assert store.read_reminders(reminder_file) == [event]

        # Reminders that cannot be moved aside leave everything in place
        with patch("os.replace", side_effect=OSError(errno.EACCES, "denied")):
            assert store.clear("key") is False

        assert store.get("key")[0] is not None
        assert store.read_reminders(reminder_file) == [event]

        # A configuration that could not be removed gets its reminders back
        with patch.object(store, "_clear", return_value=False):
            assert store.clear("key") is False

        assert store.read_reminders(reminder_file) == [event]

        # If they cannot be put back, they wait aside for recovery
        replace = os.replace

        def move_aside_only(source, target, reminder_file=reminder_file, replace=replace):
            if target == reminder_file:
                raise OSError(errno.EACCES, "denied")

            return replace(source, target)

        with patch.object(store, "_clear", return_value=False), patch("os.replace", side_effect=move_aside_only):
            assert store.clear("key") is False

        assert os.path.exists(reminder_file + ".removing")
        with patch.object(store, "wake_scheduler"):
            assert store.recover_removed_reminders() == 1

        assert store.read_reminders(reminder_file) == [event]

        # Left aside again, then deleted: the leftover goes with this delete
        os.replace(reminder_file, reminder_file + ".removing")
        assert store.write_reminders(reminder_file, [{"id": "b"}])
        with patch.object(store, "wake_scheduler"):
            assert store.clear("key") is True

        assert not os.path.exists(reminder_file + ".removing")
        assert not os.path.exists(reminder_file)
        assert store.put("key", "json://localhost", ConfigFormat.TEXT.value)

        # Removed reminders that cannot be deleted stay marked finished, so
        # saving the Config ID again never brings them back
        assert store.write_reminders(reminder_file, [event])
        remove = store._remove_file

        def keep_finished(path, remove=remove):
            return False if path.endswith(".removed") else remove(path)

        with patch.object(store, "_remove_file", side_effect=keep_finished), patch.object(store, "wake_scheduler"):
            assert store.clear("key") is True

        assert os.path.exists(reminder_file + ".removed")
        assert store.put("key", "json://localhost", ConfigFormat.TEXT.value)
        assert store.recover_removed_reminders() == 1
        assert store.read_reminders(reminder_file) == []

        # Reminders that cannot be marked finished are still deleted
        assert store.write_reminders(reminder_file, [event])

        def no_marking(source, target, replace=replace):
            if target.endswith(".removed"):
                raise OSError(errno.EACCES, "denied")

            return replace(source, target)

        with patch("os.replace", side_effect=no_marking), patch.object(store, "wake_scheduler"):
            assert store.clear("key") is True

        assert not os.path.exists(reminder_file + ".removing")
        assert store.put("key", "json://localhost", ConfigFormat.TEXT.value)
        assert store.write_reminders(reminder_file, [event])

        # Deleting it removes them, and the files nothing else uses, then wakes the scheduler
        with patch.object(store, "wake_scheduler") as wake:
            assert store.clear("key") is True

        wake.assert_called_once_with()
        assert not os.path.exists(reminder_file)
        assert store.reminder_file_stored(digest) is False

        # Once the configuration itself is gone, its reminders go even if the rest failed
        assert store.put("key", "json://localhost", ConfigFormat.TEXT.value)
        assert store.write_reminders(reminder_file, [event]) is True
        seen = store.seen_path("key")
        remove = store._remove_file

        def remove_all_but_seen(path, seen=seen, remove=remove):
            return path != seen and remove(path)

        with patch.object(store, "_remove_file", side_effect=remove_all_but_seen):
            assert store.clear("key") is False

        assert store.get("key") == (None, "")
        assert store.read_reminders(reminder_file) == []


def test_recover_removed_reminders(tmpdir):
    """Reminders a crash left aside go back, or finish being removed."""
    store = AppriseConfigCache(str(tmpdir.mkdir("cfg")), mode=AppriseStoreMode.SIMPLE)
    source = tmpdir.join("photo.jpg")
    source.write_binary(b"picture")
    digest, _size = store.store_reminder_file(str(source))

    def leave_aside(key, events):
        # As if a removal stopped right after moving the reminders aside
        assert store.write_reminders(store.reminder_path(key), events)
        os.replace(store.reminder_path(key), store.reminder_path(key) + ".removing")

    # Still configured: they go back, joined with any saved since
    assert store.put("kept", "json://localhost", ConfigFormat.TEXT.value)
    leave_aside("kept", [{"id": "a"}, {"id": "b"}])
    assert store.write_reminders(store.reminder_path("kept"), [{"id": "b", "name": "newer"}])

    # No longer configured: they are removed, with files nothing else uses
    leave_aside("gone", [{"id": "c", "attach": [{"file": digest}]}])

    # Files of reminders left aside count as used until then
    with store.reminder_guard():
        store.drop_unused_reminder_files([digest])

    assert store.reminder_file_stored(digest) is True

    with patch.object(store, "wake_scheduler"):
        assert store.recover_removed_reminders() == 2

    assert store.read_reminders(store.reminder_path("kept")) == [{"id": "b", "name": "newer"}, {"id": "a"}]
    assert store.reminder_files(".reminders.removing") == []
    assert store.reminder_file_stored(digest) is False

    # Ones that cannot be dealt with stay aside for later
    leave_aside("kept", [{"id": "d"}])
    with patch.object(store, "write_reminders", return_value=False):
        assert store.recover_removed_reminders() == 0

    with open(store.reminder_path("kept"), "w") as f:
        f.write("damaged")

    assert store.recover_removed_reminders() == 0
    os.remove(store.reminder_path("kept"))

    with patch.object(store, "_remove_file", return_value=False):
        assert store.recover_removed_reminders() == 0

    with open(store.reminder_path("kept") + ".removing", "w") as f:
        f.write("damaged")

    assert store.recover_removed_reminders() == 0
    assert len(store.reminder_files(".reminders.removing")) == 1
    os.remove(store.reminder_path("kept") + ".removing")

    # A Config ID saved or moved to again finishes the stopped removal first,
    # so the old ones never come back
    leave_aside("again", [{"id": "f"}])
    with patch("os.replace", side_effect=OSError("denied")):
        assert store.put("again", "json://localhost", ConfigFormat.TEXT.value) is False

    assert store.put("again", "json://localhost", ConfigFormat.TEXT.value)
    assert store.reminder_files(".reminders.removing") == []
    assert store.recover_removed_reminders() == 0
    assert store.read_reminders(store.reminder_path("again")) == []

    assert store.put("moving", "json://localhost", ConfigFormat.TEXT.value)
    leave_aside("target", [{"id": "t"}])
    with patch("os.replace", side_effect=OSError("denied")):
        assert store.move("moving", "target") == MoveResult.FAILED

    assert store.move("moving", "target") == MoveResult.MOVED
    assert store.reminder_files(".reminders.removing") == []
    assert store.read_reminders(store.reminder_path("target")) == []

    # Saving a configuration that is still there puts its reminders back
    leave_aside("target", [{"id": "u"}])
    assert store.put("target", "json://localhost", ConfigFormat.TEXT.value)
    assert store.read_reminders(store.reminder_path("target")) == [{"id": "u"}]

    # Moving a configuration whose reminders were left aside takes them along
    assert store.put("source", "json://localhost", ConfigFormat.TEXT.value)
    leave_aside("source", [{"id": "s"}])
    assert store.move("source", "dest") == MoveResult.MOVED
    assert store.recover_removed_reminders() == 0
    assert store.read_reminders(store.reminder_path("dest")) == [{"id": "s"}]

    # It is not saved while they cannot go back, so they are never forgotten
    leave_aside("target", [{"id": "v"}])
    with patch.object(store, "write_reminders", return_value=False):
        assert store.put("target", "json://localhost", ConfigFormat.TEXT.value) is False
        assert store.move("moving", "target") == MoveResult.FAILED

    assert len(store.reminder_files(".reminders.removing")) == 1
    os.remove(store.reminder_path("target") + ".removing")

    # Files that cannot be checked (e.g. a share not answering) are never
    # taken as missing, so nothing is saved over or removed on a guess
    leave_aside("target", [{"id": "w"}])
    real_exists = utils_module._file_exists
    for unknown in (".removing", ".cfg"):

        def exists(path, unknown=unknown):
            return None if path.endswith(unknown) else real_exists(path)

        with patch.object(utils_module, "_file_exists", side_effect=exists):
            assert store.put("target", "json://localhost", ConfigFormat.TEXT.value) is False
            assert store.move("moving", "target") == MoveResult.FAILED
            if unknown == ".cfg":
                assert store.recover_removed_reminders() == 0
                assert store.clear("target") is False

        assert store.read_reminders(store.reminder_path("target") + ".removing") == [{"id": "w"}]

    aside = store.reminder_path("target") + ".removing"
    assert real_exists(aside) is True
    assert real_exists(aside + "/missing") is False
    with patch("os.stat", side_effect=OSError(errno.EIO, "unavailable")):
        assert real_exists(aside) is None

    os.remove(store.reminder_path("target") + ".removing")

    # A removal stops when reminders left aside earlier cannot be settled
    with open(store.reminder_path("again") + ".removing", "w") as f:
        f.write("damaged")

    assert store.write_reminders(store.reminder_path("again"), [{"id": "g"}])
    assert store.clear("again") is False
    assert store.get("again")[0] is not None
    assert store.read_reminders(store.reminder_path("again")) == [{"id": "g"}]
    os.remove(store.reminder_path("again") + ".removing")

    # Ones marked finished are only ever removed, even though "kept" exists
    assert store.write_reminders(store.reminder_path("kept"), [{"id": "e"}])
    os.replace(store.reminder_path("kept"), store.reminder_path("kept") + ".removed")
    assert store.recover_removed_reminders() == 1
    assert store.read_reminders(store.reminder_path("kept")) == []
    assert store.reminder_files(".reminders.removed") == []


def test_unused_reminder_files_dropped(tmpdir):
    """Stored files nothing uses are removed at once, unless a reminder file cannot be read."""
    store = AppriseConfigCache(str(tmpdir.mkdir("cfg")), mode=AppriseStoreMode.SIMPLE)
    assert store.reminder_store_size() == 0
    source = tmpdir.join("photo.jpg")
    source.write_binary(b"picture")
    digest, _size = store.store_reminder_file(str(source))
    assert store.reminder_store_size() == 7
    with patch("os.scandir", side_effect=PermissionError("denied")):
        assert store.reminder_store_size() is None

    # Still used by a reminder
    assert store.write_reminders(store.reminder_path("a"), [{"id": "a", "attach": [{"file": digest}]}])
    with store.reminder_guard():
        store.drop_unused_reminder_files([])
        store.drop_unused_reminder_files([digest])

    assert store.reminder_file_stored(digest) is True

    # A damaged reminder file that holds its name might use it, so it is kept
    assert store.write_reminders(store.reminder_path("a"), [])
    with open(store.reminder_path("b"), "w") as f:
        f.write("{" + digest)

    with store.reminder_guard():
        store.drop_unused_reminder_files([digest])

    assert store.reminder_file_stored(digest) is True

    # One that never names it cannot use it
    with open(store.reminder_path("b"), "w") as f:
        f.write("{")

    with store.reminder_guard():
        store.drop_unused_reminder_files([digest])

    assert store.reminder_file_stored(digest) is False


# Names a reminder edited by hand could hold that no stored file ever has.
NOT_STORED_NAMES = ["/etc/passwd", "../../secret", "../" + "a" * 61, "A" * 64, "a" * 63, "a" * 65, "", None, 7]


@pytest.mark.parametrize("name", NOT_STORED_NAMES)
def test_a_name_no_stored_file_has_never_becomes_a_path(tmpdir, name):
    """Only a SHA-256 name is turned into a path, so nothing outside the store is reached."""
    store = AppriseConfigCache(str(tmpdir.mkdir("cfg")), mode=AppriseStoreMode.SIMPLE)
    with pytest.raises(AppriseAPIImproperlyConfigured):
        store.reminder_file_path(name)

    assert store.reminder_file_stored(name) is False
    # A removal or prune never counts it as one of the reminder's files
    assert reminder_file_names([{"attach": [{"file": name}]}]) == set()


def test_removing_a_reminder_never_deletes_a_file_outside_the_store(tmpdir):
    """A hand-edited name such as "../outside" is never removed with the reminder."""
    store = AppriseConfigCache(str(tmpdir.mkdir("cfg")), mode=AppriseStoreMode.SIMPLE)
    outside = tmpdir.join("outside")
    outside.write("keep me")
    with store.reminder_guard():
        store.drop_unused_reminder_files(["../../outside", str(outside), "../outside"])

    assert outside.read() == "keep me"
    """A moved configuration keeps its reminders and wakes the scheduler."""
    store = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.HASH)
    assert store.put("old", "json://localhost", ConfigFormat.TEXT.value)
    assert store.write_reminders(store.reminder_path("old"), [{"id": "a"}]) is True

    with patch.object(store, "wake_scheduler") as wake:
        assert store.move("old", "new") == MoveResult.MOVED

    wake.assert_called_once_with()
    assert not os.path.exists(store.reminder_path("old"))
    assert store.read_reminders(store.reminder_path("new")) == [{"id": "a"}]

    # A configuration without reminders moves without waking anything
    with patch.object(store, "wake_scheduler") as wake:
        assert store.move("new", "newer") == MoveResult.MOVED
        assert store.move("newer", "plain") == MoveResult.MOVED

    assert wake.call_count == 2
    os.remove(store.reminder_path("plain"))
    with patch.object(store, "wake_scheduler") as wake:
        assert store.move("plain", "last") == MoveResult.MOVED

    wake.assert_not_called()


@pytest.mark.parametrize("mode", [AppriseStoreMode.HASH, AppriseStoreMode.SIMPLE])
def test_move_reminders_only(tmpdir, mode):
    """A Config ID that holds only reminders moves like any other."""
    store = AppriseConfigCache(str(tmpdir), mode=mode)
    assert store.write_reminders(store.reminder_path("old"), [{"id": "a"}]) is True

    with patch.object(store, "wake_scheduler"):
        assert store.move("old", "new") == MoveResult.MOVED

    assert not os.path.exists(store.reminder_path("old"))
    assert store.read_reminders(store.reminder_path("new")) == [{"id": "a"}]
    assert store.get("new") == (None, "")

    # Limits alone are not something to move
    assert store.set_limits("lonely", {"reminders": 3})
    assert store.move("lonely", "elsewhere") == MoveResult.NOT_FOUND


def test_move_refuses_existing_destination_reminders(tmpdir):
    """Reminders already at the destination blocks the move."""
    store = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.SIMPLE)
    assert store.put("old", "json://localhost", ConfigFormat.TEXT.value)
    assert store.write_reminders(store.reminder_path("new"), [{"id": "a"}]) is True

    assert store.move("old", "new") == MoveResult.CONFLICT


def test_scheduler_lock_allows_one_holder(tmpdir):
    """Only one scheduler can hold the lock, and it records its process ID."""
    store = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.SIMPLE)
    with store.scheduler_lock() as held:
        assert held is not None
        with store.scheduler_lock() as second:
            assert second is None

        assert str(os.getpid()) in tmpdir.join(".scheduler.pid").read()

    # The pid file is not mistaken for a key
    assert store.keys() == []

    with store.scheduler_lock() as held:
        assert held is not None


def test_scheduler_lock_takeover(tmpdir):
    """A second scheduler can wait for the lock, and gets it when the first lets go."""
    store = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.SIMPLE)
    taken = threading.Event()
    results = []

    def second():
        with store.scheduler_lock(wait=True) as held:
            results.append(held)
            taken.set()

    with store.scheduler_lock() as held:
        assert held is not None
        worker = threading.Thread(target=second)
        worker.start()
        # It waits while the first one runs
        assert taken.wait(0.3) is False

    assert taken.wait(5) is True
    worker.join()
    assert results[0] is not None


def test_scheduler_lock_refused(tmpdir):
    """A lock the system refuses, or a wait that fails, means no scheduler runs here."""
    store = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.SIMPLE)
    real_flock = fcntl.flock

    def refused(descriptor, operation):
        # Taking the lock fails; letting it go still works
        if operation & fcntl.LOCK_EX:
            raise OSError(errno.ENOLCK, "no locks")
        return real_flock(descriptor, operation)

    def busy_then_refused(descriptor, operation):
        # Another scheduler holds it, then waiting for it fails
        if operation == fcntl.LOCK_EX | fcntl.LOCK_NB:
            raise BlockingIOError()
        return refused(descriptor, operation)

    for flock in (refused, busy_then_refused):
        with patch.object(utils_module.fcntl, "flock", side_effect=flock), store.scheduler_lock(wait=True) as held:
            assert held is None

    # A lock file that cannot be made, such as in a read-only folder
    with patch("os.open", side_effect=PermissionError("read-only")), store.scheduler_lock(wait=True) as held:
        assert held is None


def test_scheduler_lock_never_follows_a_link(tmpdir):
    """A lock file replaced by a link is refused, and its target is left alone."""
    store = AppriseConfigCache(str(tmpdir.mkdir("cfg")), mode=AppriseStoreMode.SIMPLE)
    target = tmpdir.join("victim")
    target.write("keep me")
    os.symlink(str(target), os.path.join(store.root, ".scheduler.pid"))

    with store.scheduler_lock(wait=True) as held:
        assert held is None

    assert target.read() == "keep me"


def test_scheduler_lock_keeps_a_lock_handed_back(tmpdir):
    """A lock handed back by the waiter is kept as is, so it is never free in between."""
    store = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.SIMPLE)
    handed = os.open(str(tmpdir.join(".scheduler.pid")), os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(handed, fcntl.LOCK_EX)
    os.set_inheritable(handed, True)
    # Written when the scheduler first started, before it rested
    first = {"pid": os.getpid(), "host": socket.gethostname(), "space": process_space(), "started": 123}
    os.write(handed, json.dumps(first).encode())
    with store.scheduler_lock(held=handed) as lock:
        assert lock == handed
        assert store.scheduler_running() is True
        # A process the scheduler starts can never keep the lock alive
        assert os.get_inheritable(lock) is False
        # Still says when it first started, so late sends are judged correctly
        assert store.scheduler_status() == (True, 123)

    assert store.scheduler_running() is False


@pytest.mark.parametrize("record", ["", "not json", '{"pid": 1, "started": 123}', "[]"])
def test_a_damaged_record_handed_back_is_written_again(tmpdir, record):
    """A lock record emptied or changed while resting is written again, so saves can still signal it."""
    store = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.SIMPLE)
    handed = os.open(str(tmpdir.join(".scheduler.pid")), os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(handed, fcntl.LOCK_EX)
    os.write(handed, record.encode())
    before = int(time.time())
    with store.scheduler_lock(held=handed) as lock:
        assert lock == handed
        saved = json.loads(tmpdir.join(".scheduler.pid").read())
        assert saved["pid"] == os.getpid()
        assert saved["started"] >= before


def test_a_handed_record_missing_its_host_is_repaired(tmpdir):
    """A record from this process that lacks what saves need to signal it is written again, start time kept."""
    store = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.SIMPLE)
    handed = os.open(str(tmpdir.join(".scheduler.pid")), os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(handed, fcntl.LOCK_EX)
    os.write(handed, json.dumps({"pid": os.getpid(), "started": 123}).encode())
    with store.scheduler_lock(held=handed) as lock:
        assert lock == handed
        saved = json.loads(tmpdir.join(".scheduler.pid").read())
        assert saved["host"] == socket.gethostname()
        assert saved["space"] == process_space()
        assert saved["started"] == 123


def _unreachable_for(path, times, then=None):
    """Return an ``os.stat`` that cannot look at ``path`` the first ``times`` times.

    - ``then``: run once those tries are used up, such as replacing the file.
    """
    real = os.stat
    tries = []

    def stat(target, *args, **kwargs):
        if target == path:
            tries.append(target)
            if len(tries) <= times:
                raise PermissionError("folder locked down")

            if len(tries) == times + 1 and then:
                then()

        return real(target, *args, **kwargs)

    return stat, tries


def test_a_handed_lock_is_kept_once_its_folder_can_be_checked_again(tmpdir, caplog):
    """A lock that cannot be checked is held, unused, until it is known to still be the lock file."""
    store = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.SIMPLE)
    path = str(tmpdir.join(".scheduler.pid"))
    handed = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(handed, fcntl.LOCK_EX)
    stat, tries = _unreachable_for(path, 3)
    with (
        patch.object(utils_module, "SCHEDULER_LOCK_RETRY", 0.01),
        patch("os.stat", side_effect=stat),
        caplog.at_level(logging.WARNING, "django"),
        store.scheduler_lock(wait=True, held=handed) as lock,
    ):
        assert lock == handed

    # Checked again until it could be told, and warned about once
    assert len(tries) == 4
    assert sum("Could not check the scheduler lock" in r.getMessage() for r in caplog.records) == 1


@pytest.mark.parametrize(
    "pwrite",
    [
        {"side_effect": OSError(errno.ENOSPC, "No space left on device")},
        # Only part of it written, which raises nothing
        {"return_value": 3},
    ],
)
def test_a_lock_record_that_cannot_be_written_gives_up_the_lock(tmpdir, caplog, pwrite):
    """When the lock file cannot be fully written (such as a full disk), the lock is let go like any lock failure."""
    store = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.SIMPLE)
    with (
        patch("os.pwrite", **pwrite),
        caplog.at_level(logging.WARNING, "django"),
        store.scheduler_lock(wait=True) as lock,
    ):
        assert lock is None

    # Let go, so a later try (or another scheduler) can take it
    assert store.scheduler_running() is False
    assert "Could not record the scheduler" in caplog.text


def test_a_lock_that_cannot_be_checked_is_not_waited_on_unless_asked(tmpdir):
    """Without ``wait``, a handed lock that cannot be checked gives nothing at once, rather than waiting."""
    store = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.SIMPLE)
    path = str(tmpdir.join(".scheduler.pid"))
    handed = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(handed, fcntl.LOCK_EX)
    stat, tries = _unreachable_for(path, 1000)
    try:
        with (
            patch.object(utils_module.time, "sleep") as sleep,
            patch("os.stat", side_effect=stat),
            store.scheduler_lock(held=handed) as lock,
        ):
            assert lock is None

    finally:
        os.close(handed)

    # Looked at once, and never waited
    assert len(tries) == 1
    sleep.assert_not_called()


def test_a_stop_ends_the_wait_for_a_lock_that_cannot_be_checked(tmpdir):
    """Back from rest with its stop signals blocked, a stop still ends the wait to check the lock."""
    store = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.SIMPLE)
    path = str(tmpdir.join(".scheduler.pid"))
    handed = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(handed, fcntl.LOCK_EX)
    stat, _tries = _unreachable_for(path, 1000)
    mask = signal.pthread_sigmask(signal.SIG_BLOCK, [signal.SIGINT])
    handler = signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        # A stop that arrived while resting
        signal.pthread_kill(threading.main_thread().ident, signal.SIGINT)
        with (
            patch.object(utils_module, "SCHEDULER_LOCK_RETRY", 0.01),
            patch("os.stat", side_effect=stat),
            pytest.raises(KeyboardInterrupt),
            store.scheduler_lock(wait=True, held=handed),
        ):
            pass

    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, mask)
        signal.signal(signal.SIGINT, handler)
        os.close(handed)


def test_a_handed_lock_replaced_while_it_could_not_be_checked_is_not_used(tmpdir):
    """A lock file replaced while its folder could not be looked in is taken afresh, never the old one."""
    store = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.SIMPLE)
    path = str(tmpdir.join(".scheduler.pid"))
    handed = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(handed, fcntl.LOCK_EX)

    def replace():
        os.unlink(path)
        open(path, "w").close()

    stat, _tries = _unreachable_for(path, 1, then=replace)
    try:
        with (
            patch.object(utils_module, "SCHEDULER_LOCK_RETRY", 0.01),
            patch("os.stat", side_effect=stat),
            store.scheduler_lock(wait=True, held=handed) as lock,
        ):
            assert lock not in (None, handed)
            assert os.path.samestat(os.fstat(lock), os.stat(path))

    finally:
        os.close(handed)


def test_scheduler_lock_ignores_a_descriptor_that_is_not_the_lock(tmpdir):
    """A handed descriptor of some other file is left alone, and the lock is taken as usual."""
    store = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.SIMPLE)
    other = os.open(str(tmpdir.join("other")), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        with store.scheduler_lock(held=other) as lock:
            assert lock not in (None, other)
            assert store.scheduler_running() is True

        # Still open, as it was never this lock's to close
        os.fstat(other)

    finally:
        os.close(other)

    # One that is not open at all is ignored the same way
    with store.scheduler_lock(held=9999) as lock:
        assert lock is not None


def test_scheduler_status_and_change_stamp(tmpdir):
    """Callers can tell whether a scheduler runs, and when reminders last changed."""
    store = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.SIMPLE)
    assert store.scheduler_running() is False
    assert store.scheduler_status() == (False, None)
    assert store.reminders_changed() == 0

    before = int(time.time())
    with store.scheduler_lock():
        assert store.scheduler_running() is True
        running, started = store.scheduler_status()
        assert running is True
        assert before <= started <= time.time()
        # A record that does not say when it started, is still being written,
        # or cannot be read still means one is running
        for record in (b'{"pid": 1}', b"", b"[]", b"garbage"):
            with patch.object(store, "_scheduler_record", return_value=record):
                assert store.scheduler_status() == (True, None), record

    # Waking marks reminders as changed, even with no scheduler to signal
    assert store.wake_scheduler() is False
    assert store.reminders_changed() > 0

    # A stamp that cannot be written is only logged
    with patch.object(utils_module, "touch", return_value=False):
        assert store.wake_scheduler() is False


def test_access_changes_wake_the_scheduler(tmpdir):
    """Saving or removing a login wakes the scheduler, since a disabled configuration's reminders are skipped."""
    store = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.SIMPLE)
    with patch.object(store, "wake_scheduler") as wake:
        assert store.set_auth("key", "alice", "secret")
        assert store.set_access("key", "disabled")
        assert store.clear_auth("key")
        assert wake.call_count == 3

        # Nothing saved, nothing to look at again
        assert store.clear_auth("key") is None
        assert not store.set_access("key", "user")
        with patch.object(store, "_write_auth_record", return_value=False):
            assert not store.set_access("key", "disabled")
        assert wake.call_count == 3


def test_wake_scheduler_targets(tmpdir):
    """The wake signal goes only to a scheduler that holds the lock on this host."""
    store = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.SIMPLE)
    pid_file = tmpdir.join(".scheduler.pid")

    # No scheduler has ever run
    assert store.wake_scheduler() is False

    # A stale record left behind by a stopped scheduler is ignored
    here = {"host": socket.gethostname(), "space": process_space()}
    pid_file.write(json.dumps({"pid": 4242, **here}))
    with patch("os.kill") as kill:
        assert store.wake_scheduler() is False

    kill.assert_not_called()

    holder = os.open(str(pid_file), os.O_RDWR)
    fcntl.flock(holder, fcntl.LOCK_EX)
    try:
        with patch("os.kill") as kill:
            assert store.wake_scheduler() is True

        kill.assert_called_once_with(4242, signal.SIGUSR1)

        with patch("os.kill", side_effect=ProcessLookupError):
            assert store.wake_scheduler() is False

        # Another machine, or another container with the same host name,
        # where process 4242 is some other process
        elsewhere = json.dumps({"pid": 4242, "host": "elsewhere", "space": process_space()})
        other_space = json.dumps({"pid": 4242, **here, "space": -1})
        for record in ("not json", '{"pid": 4242}', elsewhere, other_space):
            pid_file.write(record)
            with patch("os.kill") as kill:
                assert store.wake_scheduler() is False

            kill.assert_not_called()

        # The scheduler never signals itself
        pid_file.write(json.dumps({"pid": os.getpid(), **here}))
        assert store.wake_scheduler() is False

    finally:
        os.close(holder)

    with patch("fcntl.flock", side_effect=OSError(errno.ENOLCK, "no locks")):
        assert store.wake_scheduler() is False


def test_limits_round_trip(tmpdir):
    """Limits are saved, read back, and removed once none are left."""
    store = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.HASH)
    assert store.get_limits("key") == {}
    assert store.set_limits("key", {"attach_size": 10}) is True
    assert store.get_limits("key") == {"attach_size": 10}

    assert store.set_limits("key", {}) is True
    assert not os.path.exists(store.limits_path("key"))
    assert store.set_limits("key", {}) is True

    # A damaged file cannot be read
    os.makedirs(os.path.dirname(store.limits_path("key")), exist_ok=True)
    for content in ("not json", "[1]"):
        with open(store.limits_path("key"), "w") as f:
            f.write(content)
        assert store.get_limits("key") is None


@override_settings(APPRISE_REMINDER_IDLE_DAYS=30)
def test_note_use_daily(tmpdir):
    """Use is recorded only for a key with reminders, and at most daily."""
    store = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.SIMPLE)
    seen = store.seen_path("key")
    store.note_use("key")
    assert not os.path.exists(seen)

    assert store.write_reminders(store.reminder_path("key"), [{"id": "a"}])
    store.note_use("key")
    assert os.path.exists(seen)

    # A recent record is left alone, and an old one is renewed
    os.utime(seen, (1000, 1000))
    with patch("time.time", return_value=1000 + 3600):
        store.note_use("key")
    assert os.path.getmtime(seen) == 1000

    store.note_use("key")
    assert os.path.getmtime(seen) > 1000

    os.utime(seen, (1000, 1000))
    with patch("os.open", side_effect=OSError(errno.EACCES, "denied")):
        store.note_use("key")
    assert os.path.getmtime(seen) == 1000

    with override_settings(APPRISE_REMINDER_IDLE_DAYS=0):
        store.note_use("key")
    assert os.path.getmtime(seen) == 1000


def test_reminder_seen_starts_counting(tmpdir):
    """A key never recorded starts counting the first time it is checked."""
    store = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.SIMPLE)
    reminder_file = store.reminder_path("key")
    assert store.reminder_seen(reminder_file) > 0
    assert os.path.exists(store.seen_path("key"))

    with patch("builtins.open", side_effect=OSError(errno.EACCES, "denied")):
        assert store.reminder_seen(reminder_file) is None


def test_store_reminder_file_keeps_one_copy(tmpdir):
    """The same content is stored once and renewed when stored again."""
    store = AppriseConfigCache(str(tmpdir.mkdir("cfg")), mode=AppriseStoreMode.HASH)
    source = tmpdir.join("photo.jpg")
    source.write_binary(b"picture")

    digest, size = store.store_reminder_file(str(source))
    assert size == 7
    with open(store.reminder_file_path(digest), "rb") as f:
        assert f.read() == b"picture"
    os.utime(store.reminder_file_path(digest), (1000, 1000))

    assert store.store_reminder_file(str(source)) == (digest, 7)
    assert os.path.getmtime(store.reminder_file_path(digest)) > 1000
    assert os.listdir(os.path.dirname(store.reminder_file_path(digest))) == [digest]

    assert store.store_reminder_file(str(tmpdir.join("missing"))) is None
    assert os.listdir(os.path.dirname(store.reminder_file_path(digest))) == [digest]

    # Hashing alone gives the same name and size without storing anything
    other = tmpdir.join("other.jpg")
    other.write_binary(b"another")
    name, size = store.reminder_file_digest(str(other))
    assert size == 7
    assert store.reminder_file_stored(digest) is True
    assert store.reminder_file_stored(name) is False
    assert store.reminder_file_digest(str(tmpdir.join("missing"))) is None


def test_store_reminder_file_folder_sync_failure(tmpdir):
    """A folder that cannot be synced still keeps the stored file."""
    store = AppriseConfigCache(str(tmpdir.mkdir("cfg")), mode=AppriseStoreMode.HASH)
    source = tmpdir.join("photo.jpg")
    source.write_binary(b"picture")

    with patch.object(utils_module, "sync_dir", side_effect=OSError(errno.EIO, "io")) as sync:
        digest, size = store.store_reminder_file(str(source))

    assert sync.call_count == 1
    assert size == 7
    with open(store.reminder_file_path(digest), "rb") as f:
        assert f.read() == b"picture"


def test_prune_reminder_files(tmpdir):
    """Stored files no reminder uses are pruned once they are old enough."""
    store = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.HASH)
    assert store.prune_reminder_files() == 0

    # Stored files are named by their SHA-256
    used, unused, fresh = "a" * 64, "b" * 64, "c" * 64
    directory = os.path.dirname(store.reminder_file_path(used))
    os.makedirs(directory)
    for name in (used, unused, fresh):
        with open(os.path.join(directory, name), "w") as f:
            f.write(name)
        if name != fresh:
            os.utime(os.path.join(directory, name), (1000, 1000))

    assert store.put("key", "json://localhost", ConfigFormat.TEXT.value)
    reminder_file = store.reminder_path("key")
    assert store.write_reminders(reminder_file, [{"id": "a", "attach": [{"file": used}, {"url": "http://x"}]}])
    assert store.prune_reminder_files() == 1
    assert sorted(os.listdir(directory)) == [used, fresh]

    # Nothing is removed while a reminder file cannot be read
    os.utime(os.path.join(directory, fresh), (1000, 1000))
    with open(reminder_file, "w") as f:
        f.write("damaged")
    assert store.prune_reminder_files() == 0
    assert store.write_reminders(reminder_file, [{"id": "a"}])

    # Nor while a configuration directory cannot be listed
    real_listdir = os.listdir
    blocked = os.path.dirname(reminder_file)

    def listdir(path):
        if path == blocked:
            raise OSError(errno.EIO, "unavailable")
        return real_listdir(path)

    with patch("os.listdir", side_effect=listdir):
        assert store.prune_reminder_files() == 0

    assert sorted(os.listdir(directory)) == [used, fresh]

    # Or the stored files themselves
    blocked = directory
    with patch("os.listdir", side_effect=listdir):
        assert store.prune_reminder_files() == 0

    with patch("os.remove", side_effect=OSError(errno.EACCES, "denied")):
        assert store.prune_reminder_files() == 0

    assert store.prune_reminder_files() == 2
    assert AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.DISABLED).prune_reminder_files() == 0


def test_prune_finished_reminders(tmpdir):
    """Reminders with nothing left to send are removed once old enough, freeing their files."""
    store = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.HASH)
    assert store.prune_finished_reminders(0) == 0

    now = int(time.time())
    old = now - 8 * 86400
    # A stored file, named by its SHA-256
    stored = "f" * 64
    events = [
        {"id": "sent", "next": None, "updated": old, "last": {"at": old, "ok": True}, "attach": [{"file": stored}]},
        {"id": "recent", "next": None, "updated": old, "last": {"at": now, "ok": True}},
        {"id": "ended", "next": None, "updated": old},
        {"id": "paused", "enabled": False, "next": None, "updated": old},
        {"id": "due", "next": now + 60, "updated": old},
    ]
    assert store.put("key", "json://localhost", ConfigFormat.TEXT.value)
    reminder_file = store.reminder_path("key")
    assert store.write_reminders(reminder_file, events)
    directory = os.path.dirname(store.reminder_file_path(stored))
    os.makedirs(directory)
    with open(os.path.join(directory, stored), "w") as f:
        f.write("f")
    os.utime(os.path.join(directory, stored), (old, old))

    # A reminders file with nothing in it is passed over
    assert store.put("other", "json://localhost", ConfigFormat.TEXT.value)
    with open(store.reminder_path("other"), "w") as f:
        f.write('{"version": 1, "events": []}')

    # A failed save removes nothing
    with patch.object(store, "write_reminders", return_value=False):
        assert store.prune_finished_reminders(7 * 86400) == 0

    assert store.prune_finished_reminders(7 * 86400) == 2
    assert [event["id"] for event in store.read_reminders(reminder_file)] == ["recent", "paused", "due"]
    # The attachment only the sent reminder used goes with it
    assert store.prune_reminder_files() == 1

    # With no wait, every finished reminder goes; an emptied file is removed
    assert store.write_reminders(reminder_file, [events[1]])
    assert store.prune_finished_reminders(0) == 1
    assert not os.path.exists(reminder_file)
    assert AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.DISABLED).prune_finished_reminders(0) == 0


def test_move_clear_limits_and_use(tmpdir):
    """Limits and the use record move with a configuration; clearing keeps the limits."""
    store = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.HASH)
    assert store.put("old", "json://localhost", ConfigFormat.TEXT.value)
    assert store.set_limits("old", {"reminders": 3})
    store.reminder_seen(store.reminder_path("old"))

    assert store.move("old", "new") == MoveResult.MOVED
    assert store.get_limits("new") == {"reminders": 3}
    assert os.path.exists(store.seen_path("new"))
    assert not os.path.exists(store.seen_path("old"))

    assert store.clear("new") is True
    assert not os.path.exists(store.seen_path("new"))
    # Limits are the administrator's, so a user's delete does not drop them
    assert store.get_limits("new") == {"reminders": 3}

    # The use record that cannot be removed fails the delete
    assert store.put("new", "json://localhost", ConfigFormat.TEXT.value)
    with patch.object(store, "_remove_file", return_value=False):
        assert store.clear("new") is False


def test_prune_unused_locks_removes_their_limits(tmpdir):
    """Limits go with the unused lock of a configuration that was deleted."""
    store = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.SIMPLE)
    assert store.set_auth("gone", "alice", "secret")
    assert store.set_limits("gone", {"reminders": 3})
    assert store.prune_unused_locks(0) == 1
    assert not os.path.exists(store.limits_path("gone"))


def test_release_user_reminders(tmpdir):
    """A removed user's reminders are deleted, or handed to the administrator."""
    store = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.SIMPLE)
    reminder_file = store.reminder_path("key")
    assert store.release_user_reminders("key", keep=False) == ([], [])

    # Both the reminders as they were and as they are now come back
    events = [{"id": "a", "owner": "admin"}, {"id": "b", "owner": "user"}]
    assert store.write_reminders(reminder_file, events)
    before, after = store.release_user_reminders("key", keep=True)
    assert before == events
    assert [event["owner"] for event in after] == ["admin", "admin"]
    assert store.read_reminders(reminder_file) == after

    assert store.write_reminders(reminder_file, events)
    assert store.release_user_reminders("key", keep=False) == (events, [events[0]])
    assert store.read_reminders(reminder_file) == [events[0]]

    # A file that cannot be saved or read is reported
    assert store.write_reminders(reminder_file, events)
    with patch.object(store, "write_reminders", return_value=False):
        assert store.release_user_reminders("key", keep=True) is None
        assert store.release_user_reminders("key", keep=False) is None

    with open(reminder_file, "w") as f:
        f.write("damaged")
    assert store.release_user_reminders("key", keep=False) is None


def test_reminder_guard_waits_for_another_process(tmpdir):
    """The reminder guard waits while another process holds it, and gives up after a while."""
    store = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.SIMPLE)
    holder = os.open(os.path.join(str(tmpdir), ".reminder.guard"), os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(holder, fcntl.LOCK_EX)
    try:
        # Still held once the wait is over
        with (
            patch.object(utils_module, "REMINDER_GUARD_WAIT", 0.1),
            pytest.raises(OSError, match="reminder lock"),
            store.reminder_guard(),
        ):
            pass

        # Let go part way through the wait
        threading.Timer(0.1, fcntl.flock, (holder, fcntl.LOCK_UN)).start()
        with store.reminder_guard():
            pass

    finally:
        os.close(holder)


def test_put_waits_for_the_reminder_guard(tmpdir):
    """A save waits for a removal or move in another process, and gives up after a while."""
    store = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.SIMPLE)
    holder = os.open(os.path.join(str(tmpdir), ".reminder.guard"), os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(holder, fcntl.LOCK_EX)
    try:
        # Still held once the wait is over: nothing is saved
        with patch.object(utils_module, "REMINDER_GUARD_WAIT", 0.1):
            assert store.put("key", "json://localhost", ConfigFormat.TEXT) is False

        assert store.get("key") == (None, "")

        # Let go part way through the wait: saved once it is free
        threading.Timer(0.1, fcntl.flock, (holder, fcntl.LOCK_UN)).start()
        assert store.put("key", "json://localhost", ConfigFormat.TEXT) is True

    finally:
        os.close(holder)

    assert store.get("key") == ("json://localhost", ConfigFormat.TEXT)


def test_reminder_updates_report_a_busy_reminder_guard(tmpdir):
    """While another process keeps the reminder guard, each update reports failure and changes nothing."""
    store = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.SIMPLE)
    source = tmpdir.join("photo.jpg")
    source.write_binary(b"picture")
    digest, _size = store.store_reminder_file(str(source))
    assert store.put("key", "json://localhost", ConfigFormat.TEXT)
    events = [{"id": "a", "owner": "user", "attach": [{"file": digest}]}]
    reminder_file = store.reminder_path("key")
    assert store.write_reminders(reminder_file, events)

    # A removal that stopped part way, waiting to be finished
    aside = store.reminder_path("other") + utils_module.REMOVING_SUFFIX
    assert store.write_reminders(aside, [{"id": "b"}])

    holder = os.open(os.path.join(str(tmpdir), ".reminder.guard"), os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(holder, fcntl.LOCK_EX)
    try:
        with patch.object(utils_module, "REMINDER_GUARD_WAIT", 0.05):
            assert store.clear("key") is False
            assert store.release_user_reminders("key", keep=False) is None
            assert store.recover_removed_reminders() == 0
            assert store.prune_finished_reminders(0) == 0
            assert store.prune_reminder_files(0) == 0

    finally:
        os.close(holder)

    # Everything is as it was
    assert store.get("key") == ("json://localhost", ConfigFormat.TEXT)
    assert store.read_reminders(reminder_file) == events
    assert store.read_reminders(aside) == [{"id": "b"}]
    assert store.reminder_file_stored(digest) is True


def test_put_in_another_format_never_overlaps(tmpdir):
    """Saves of one Config ID in two formats at once always leave one of them."""
    store = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.SIMPLE)
    written = threading.Event()
    real_clear = store._clear

    def slow_clear(key, formats=None):
        # The first save pauses between writing its file and removing the other format
        written.set()
        time.sleep(0.2)
        return real_clear(key, formats)

    with patch.object(store, "_clear", side_effect=slow_clear):
        first = threading.Thread(target=store.put, args=("key", "json://localhost", ConfigFormat.TEXT))
        first.start()
        assert written.wait(5)
        # The second save waits for the first instead of running in between
        assert store.put("key", "urls:\n  - json://localhost", ConfigFormat.YAML) is True
        first.join()

    assert store.get("key") == ("urls:\n  - json://localhost", ConfigFormat.YAML)


@pytest.mark.parametrize("mode", [AppriseStoreMode.HASH, AppriseStoreMode.SIMPLE])
def test_a_configuration_is_saved_without_file_locks(tmpdir, mode):
    """Storage that has no file locks, such as some network shares, can still save."""
    store = AppriseConfigCache(str(tmpdir), mode=mode)
    with patch("fcntl.flock", side_effect=OSError(errno.ENOLCK, "no locks")):
        assert store.put("key", "json://localhost", ConfigFormat.TEXT.value) is True
        # The other format is still tidied up
        assert store.put("key", "urls:\n  - json://localhost", ConfigFormat.YAML.value) is True

    assert store.get("key") == ("urls:\n  - json://localhost", ConfigFormat.YAML.value)


@pytest.mark.parametrize("configured", [True, False])
def test_an_earlier_removal_waits_for_file_locks(tmpdir, configured):
    """Reminders left aside by a removal are only touched while the lock is held."""
    store = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.SIMPLE)
    if configured:
        assert store.put("key", "json://localhost", ConfigFormat.TEXT.value) is True

    before = store.get("key")
    aside = store.reminder_path("key") + utils_module.REMOVING_SUFFIX
    assert store.write_reminders(aside, [{"id": "a"}])

    with patch("fcntl.flock", side_effect=OSError(errno.ENOLCK, "no locks")):
        assert store.put("key", "xml://localhost", ConfigFormat.TEXT.value) is False

    # Nothing changed
    assert store.get("key") == before
    assert store.read_reminders(aside) == [{"id": "a"}]

    # It is finished once locks work again
    assert store.put("key", "xml://localhost", ConfigFormat.TEXT.value) is True
    assert not os.path.exists(aside)
    assert store.read_reminders(store.reminder_path("key")) == ([{"id": "a"}] if configured else [])


def test_saves_in_both_formats_without_file_locks_keep_one(tmpdir):
    """Two processes saving one Config ID in different formats never leave it with neither."""
    store = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.SIMPLE)
    clear = store.clear
    others = [("urls:\n  - json://localhost", ConfigFormat.YAML.value)]

    def other_process_saves(key, formats=None):
        """Let another process save the other format just before the tidy up."""
        if others:
            store._put(key, *others.pop())

        return clear(key, formats)

    with (
        patch("fcntl.flock", side_effect=OSError(errno.ENOLCK, "no locks")),
        patch.object(store, "clear", side_effect=other_process_saves),
    ):
        # Each one removes the other's copy
        assert store.put("key", "json://localhost", ConfigFormat.TEXT.value) is True

    assert store.get("key") == ("json://localhost", ConfigFormat.TEXT.value)


@patch.object(utils_module, "REMINDER_GUARD_WAIT", 0.05)
def test_a_save_is_refused_while_another_thread_has_the_lock(tmpdir):
    """A save is refused while another thread is busy, with or without file locks."""
    for error in (None, OSError(errno.ENOLCK, "no locks")):
        store = AppriseConfigCache(
            str(tmpdir.mkdir("locks" if error is None else "none")), mode=AppriseStoreMode.SIMPLE
        )
        with patch("fcntl.flock", side_effect=error):
            assert store.put("key", "json://localhost", ConfigFormat.TEXT) is True
            taken = threading.Event()
            done = threading.Event()

            def keep_busy(lock=store.reminder_lock(), taken=taken, done=done):
                with lock.hold(1):
                    taken.set()
                    done.wait(10)

            thread = threading.Thread(target=keep_busy)
            thread.start()
            try:
                assert taken.wait(10)
                assert store.put("key", "xml://localhost", ConfigFormat.TEXT) is False

            finally:
                done.set()
                thread.join()

            assert store.get("key") == ("json://localhost", ConfigFormat.TEXT)


@patch.object(utils_module, "REMINDER_GUARD_WAIT", 0)
def test_a_configuration_is_not_saved_while_the_lock_is_busy(tmpdir, caplog):
    """A save is refused, and keeps the old configuration, while another process holds the lock."""
    store = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.SIMPLE)
    assert store.put("key", "json://localhost", ConfigFormat.TEXT) is True

    holder = os.open(os.path.join(str(tmpdir), ".reminder.guard"), os.O_RDWR | os.O_CREAT)
    fcntl.flock(holder, fcntl.LOCK_EX)
    try:
        with caplog.at_level("ERROR", logger="django"):
            assert store.put("key", "xml://localhost", ConfigFormat.TEXT) is False

    finally:
        os.close(holder)

    assert "Could not lock configuration save for KEY: key" in caplog.text
    assert store.get("key") == ("json://localhost", ConfigFormat.TEXT)


def test_unused_files_kept_when_unsure(tmpdir):
    """A stored file is only removed once every reminder file was checked."""
    store = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.SIMPLE)
    source = tmpdir.join("photo.jpg")
    source.write_binary(b"picture")
    digest, _size = store.store_reminder_file(str(source))
    assert store.write_reminders(store.reminder_path("a"), [{"id": "a"}])

    # The reminder files could not all be listed, or one could not be read
    with patch.object(store, "reminder_files", return_value=None), store.reminder_guard():
        store.drop_unused_reminder_files([digest])

    with store.reminder_guard(), patch("builtins.open", side_effect=PermissionError("denied")):
        store.drop_unused_reminder_files([digest])

    assert store.reminder_file_stored(digest) is True

    # A reminder file removed while being checked uses nothing
    gone = str(tmpdir.join(".gone.reminders"))
    with (
        patch.object(store, "reminder_files", side_effect=lambda suffix, complete: [gone]),
        store.reminder_guard(),
    ):
        store.drop_unused_reminder_files([digest])

    assert store.reminder_file_stored(digest) is False


@pytest.mark.parametrize("mode", [AppriseStoreMode.DISABLED, AppriseStoreMode.HASH, AppriseStoreMode.SIMPLE])
def test_reminder_upkeep_without_reminders(tmpdir, mode):
    """With no reminders, upkeep takes no lock, so no folder is made."""
    root = str(tmpdir.join("never-made"))
    store = AppriseConfigCache(root, mode=mode)
    assert store.reminder_files(complete=True) == []
    with patch.object(store, "reminder_guard", side_effect=PermissionError("read-only")):
        assert store.recover_removed_reminders() == 0
        assert store.prune_finished_reminders(0) == 0

    assert not os.path.exists(root)


def test_last_used_stamp_cleanup(tmpdir):
    """When a Config ID was last used is forgotten with its last reminder, and never blocks a move."""
    store = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.HASH)
    assert store.put("a", "json://localhost", ConfigFormat.TEXT.value)
    assert store.write_reminders(store.reminder_path("a"), [{"id": "a"}])
    with override_settings(APPRISE_REMINDER_IDLE_DAYS=30):
        store.note_use("a")

    assert os.path.isfile(store.seen_path("a"))
    assert store.write_reminders(store.reminder_path("a"), [])
    assert not os.path.isfile(store.seen_path("a"))

    # A stamp left beside no reminders is stale, so a move there goes ahead
    os.makedirs(os.path.dirname(store.seen_path("k")), exist_ok=True)
    open(store.seen_path("k"), "w").close()
    assert store.move("a", "k") == MoveResult.MOVED
    assert store.get("k") == ("json://localhost", ConfigFormat.TEXT.value)


def test_stored_files_reused_whole(tmpdir):
    """A file already stored is reused only at its full size; a short copy is replaced."""
    store = AppriseConfigCache(str(tmpdir), mode=AppriseStoreMode.SIMPLE)
    source = tmpdir.join("a.bin")
    source.write_binary(b"content")
    digest, size = store.store_reminder_file(str(source))

    # Already stored whole: the upload is not read again
    assert store.store_reminder_file(str(tmpdir.join("missing")), (digest, size)) == (digest, size)

    # A copy cut short is replaced, whether or not its name and size are known
    for known in ((digest, size), None):
        with open(store.reminder_file_path(digest), "wb") as f:
            f.write(b"con")

        assert store.store_reminder_file(str(source), known) == (digest, size)
        with open(store.reminder_file_path(digest), "rb") as f:
            assert f.read() == b"content"


def test_store_reminder_file_disk_sync(tmpdir):
    """A share that cannot put files on disk still stores; a real disk error does not."""
    store = AppriseConfigCache(str(tmpdir.mkdir("cfg")), mode=AppriseStoreMode.SIMPLE)
    source = tmpdir.join("a.bin")
    source.write_binary(b"content")

    with patch("os.fsync", side_effect=OSError(errno.EIO, "disk error")):
        assert store.store_reminder_file(str(source)) is None

    assert store.reminder_store_size() == 0

    with patch("os.fsync", side_effect=OSError(errno.EINVAL, "not supported")):
        digest, size = store.store_reminder_file(str(source))

    assert store.reminder_file_stored(digest) is True
    assert size == 7


def test_process_space():
    """The process ID set is named on Linux, and unknown where the system does not show it."""
    assert isinstance(process_space(), int)
    with patch("os.stat", side_effect=OSError("no /proc")):
        assert process_space() is None


def test_a_file_that_is_no_config_id_is_not_listed(tmpdir, caplog):
    """A file whose name no page could open is logged, not listed."""
    store = AppriseConfigCache(str(tmpdir), salt="", mode=AppriseStoreMode.SIMPLE)
    assert store.put("usable", "json://localhost", "text")
    for name in ("caf\u00e9.cfg", "my alerts.yml"):
        tmpdir.join(name).write("json://localhost")

    with caplog.at_level("INFO", logger="django"):
        assert store.keys() == ["caf\u00e9", "usable"]
    assert "my alerts" in caplog.text
