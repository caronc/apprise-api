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
from importlib import metadata
import json
from pathlib import Path
import runpy
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
from unittest.mock import MagicMock, patch
import warnings

from django.test import SimpleTestCase

from apprise_api.runserver import (
    apprise_is_vcs_installed,
    install_apprise_branch,
    install_apprise_pypi,
    keep_scheduler,
    main,
    parse_args,
)


class _Distribution:
    def __init__(self, direct_url):
        self.direct_url = direct_url

    def locate_file(self, path):
        return self.direct_url if path == "direct_url.json" else path


class RunserverTests(SimpleTestCase):
    def test_parse_branch_option(self):
        options, runserver_args = parse_args(["--branch=feature/retry", "127.0.0.1:8001"])

        assert options.branch == "feature/retry"
        assert runserver_args == ["127.0.0.1:8001"]

    def test_install_apprise_branch(self):
        with patch("subprocess.check_call") as mock_check_call:
            install_apprise_branch("1341-retries-and-priorities")

        command = mock_check_call.call_args.args[0]
        assert command[-1] == "git+https://github.com/caronc/apprise.git@1341-retries-and-priorities"
        assert "--no-cache-dir" in command
        assert "--no-deps" in command

    def test_install_apprise_branch_rejects_shell_characters(self):
        with (
            patch("subprocess.check_call") as mock_check_call,
            self.assertRaises(ValueError),
        ):
            install_apprise_branch("master;echo-nope")

        mock_check_call.assert_not_called()

    def test_install_apprise_pypi(self):
        with patch("subprocess.check_call") as mock_check_call:
            install_apprise_pypi()

        command = mock_check_call.call_args.args[0]
        assert command[-1] == "apprise"
        assert "--no-cache-dir" in command
        assert "--no-deps" in command
        assert "--force-reinstall" in command

    def test_apprise_is_vcs_installed(self):
        with TemporaryDirectory() as tmpdir:
            direct_url = Path(tmpdir) / "direct_url.json"
            direct_url.write_text(
                json.dumps(
                    {
                        "url": "https://github.com/caronc/apprise.git",
                        "vcs_info": {"vcs": "git"},
                    }
                ),
                encoding="utf-8",
            )
            with patch("apprise_api.runserver.metadata.distribution", return_value=_Distribution(direct_url)):
                assert apprise_is_vcs_installed() is True

            direct_url.write_text(json.dumps({"url": "https://files.pythonhosted.org/apprise.whl"}), encoding="utf-8")
            with patch("apprise_api.runserver.metadata.distribution", return_value=_Distribution(direct_url)):
                assert apprise_is_vcs_installed() is False

            direct_url.write_text("{", encoding="utf-8")
            with patch("apprise_api.runserver.metadata.distribution", return_value=_Distribution(direct_url)):
                assert apprise_is_vcs_installed() is False

            direct_url.unlink()
            with patch("apprise_api.runserver.metadata.distribution", return_value=_Distribution(direct_url)):
                assert apprise_is_vcs_installed() is False

    def test_apprise_is_vcs_installed_missing_distribution(self):
        with patch(
            "apprise_api.runserver.metadata.distribution",
            side_effect=metadata.PackageNotFoundError,
        ):
            assert apprise_is_vcs_installed() is False

    def test_main_restores_pypi_after_branch_install(self):
        with (
            patch("apprise_api.runserver.apprise_is_vcs_installed", return_value=True),
            patch("apprise_api.runserver.install_apprise_pypi") as mock_install_pypi,
            patch("apprise_api.runserver.compile_all_translations") as mock_compile,
            patch("subprocess.Popen"),
            patch("subprocess.call", return_value=0) as mock_call,
        ):
            assert main([]) == 0

        mock_install_pypi.assert_called_once_with()
        mock_compile.assert_called_once_with()
        assert mock_call.call_args.args[0][-2:] == ["manage.py", "runserver"]

    def test_main_does_not_reinstall_pypi_when_already_pypi(self):
        with (
            patch("apprise_api.runserver.apprise_is_vcs_installed", return_value=False),
            patch("apprise_api.runserver.install_apprise_pypi") as mock_install_pypi,
            patch("apprise_api.runserver.compile_all_translations") as mock_compile,
            patch("subprocess.Popen"),
            patch("subprocess.call", return_value=0),
        ):
            assert main([]) == 0

        mock_install_pypi.assert_not_called()
        # Compiled even when nothing was reinstalled
        mock_compile.assert_called_once_with()

    def test_main_installs_requested_branch(self):
        with (
            patch("apprise_api.runserver.install_apprise_branch") as mock_install_branch,
            patch("apprise_api.runserver.apprise_is_vcs_installed") as mock_is_vcs,
            patch("apprise_api.runserver.compile_all_translations") as mock_compile,
            patch("subprocess.Popen"),
            patch("subprocess.call", return_value=0) as mock_call,
        ):
            assert main(["--branch=feature/retry", "127.0.0.1:8001"]) == 0

        mock_install_branch.assert_called_once_with("feature/retry")
        # A branch install from git carries no compiled catalogs
        mock_compile.assert_called_once_with()
        mock_is_vcs.assert_not_called()
        assert mock_call.call_args.args[0][-1] == "127.0.0.1:8001"

    def test_main_runs_scheduler(self):
        """The scheduler starts with the server and stops when it exits."""
        with (
            patch("apprise_api.runserver.apprise_is_vcs_installed", return_value=False),
            patch("apprise_api.runserver.compile_all_translations"),
            patch("subprocess.Popen") as mock_popen,
            patch("subprocess.call", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            main([])

        assert mock_popen.call_args.args[0][-2:] == ["manage.py", "scheduler"]
        mock_popen.return_value.terminate.assert_called_once_with()
        mock_popen.return_value.wait.assert_called_once_with()

    def test_a_scheduler_that_fails_to_start_is_started_again(self):
        """A scheduler whose Python starts but then fails is started again, so reminders resume."""
        with TemporaryDirectory() as tmp:
            started = Path(tmp) / "started"
            # Such as the waiter script being gone after Python has already started
            failed = subprocess.Popen([sys.executable, "-I", "-S", str(Path(tmp) / "missing.py")])
            with (
                patch("apprise_api.runserver.SCHEDULER_RESTART_DELAY", 0.01),
                patch(
                    "apprise_api.runserver.SCHEDULER_COMMAND",
                    [sys.executable, "-c", f"open({str(started)!r}, 'w').close()"],
                ),
            ):
                keep_scheduler([failed], threading.Event(), threading.Lock())

            assert failed.returncode != 0
            assert started.exists()

    def test_a_scheduler_that_cannot_be_launched_is_tried_again(self):
        """A relaunch that fails outright (such as Python missing mid-upgrade) is tried again."""
        failed = MagicMock()
        failed.wait.return_value = 1
        started = MagicMock()
        started.wait.return_value = 0
        running = [failed]
        with (
            patch("apprise_api.runserver.SCHEDULER_RESTART_DELAY", 0.01),
            patch("subprocess.Popen", side_effect=[FileNotFoundError("no python"), OSError("busy"), started]) as popen,
            patch("sys.stderr") as stderr,
        ):
            keep_scheduler(running, threading.Event(), threading.Lock())

        # Tried until it launched, and left running
        assert popen.call_count == 3
        assert running == [started]
        # Reported once, not on every try
        assert stderr.write.call_count == 1

    def test_a_missing_output_never_stops_the_relaunches(self):
        """Started with no standard error at all, the launcher still tries again."""
        failed = MagicMock()
        failed.wait.return_value = 1
        started = MagicMock()
        started.wait.return_value = 0
        running = [failed]
        with (
            patch("apprise_api.runserver.SCHEDULER_RESTART_DELAY", 0.01),
            patch("subprocess.Popen", side_effect=[FileNotFoundError("no python"), started]) as popen,
            # What Python gives when it starts with no standard error
            patch("sys.stderr", None),
        ):
            keep_scheduler(running, threading.Event(), threading.Lock())

        assert popen.call_count == 2
        assert running == [started]

    def test_the_server_stops_cleanly_while_no_scheduler_is_running(self):
        """Stopping while a relaunch is still failing leaves nothing to stop and nothing started."""
        failed = MagicMock()
        failed.wait.return_value = 1
        stop = threading.Event()
        running = [failed]

        def popen(_command):
            # The server stops while the relaunch keeps failing
            stop.set()
            raise FileNotFoundError("no python")

        with (
            patch("apprise_api.runserver.SCHEDULER_RESTART_DELAY", 0.01),
            patch("subprocess.Popen", side_effect=popen),
            patch("sys.stderr"),
        ):
            keep_scheduler(running, stop, threading.Lock())

        assert running == [None]

        # And main() skips stopping a scheduler that is not running
        emptied = threading.Event()

        def keeper(running, *_args):
            running[0] = None
            emptied.set()

        with (
            patch("apprise_api.runserver.apprise_is_vcs_installed", return_value=False),
            patch("apprise_api.runserver.compile_all_translations"),
            patch("apprise_api.runserver.keep_scheduler", side_effect=keeper),
            patch("subprocess.Popen") as mock_popen,
            # The server runs until the scheduler is gone
            patch("subprocess.call", side_effect=lambda *_args: 0 if emptied.wait(10) else 1),
        ):
            assert main([]) == 0

        mock_popen.return_value.terminate.assert_not_called()

    def test_a_scheduler_turned_off_is_left_stopped(self):
        """A clean exit means reminders are turned off, so it is not started again."""
        stopped = subprocess.Popen([sys.executable, "-c", "pass"])
        with patch("subprocess.Popen") as mock_popen:
            keep_scheduler([stopped], threading.Event(), threading.Lock())

        mock_popen.assert_not_called()

    def test_no_scheduler_starts_once_the_server_stops(self):
        """Once the server has stopped, a failed scheduler is not started again."""
        failed = MagicMock()
        failed.wait.return_value = 1
        stop = threading.Event()
        stop.set()
        with patch("subprocess.Popen") as mock_popen:
            keep_scheduler([failed], stop, threading.Lock())

        mock_popen.assert_not_called()

        # Nor when the stop lands just as the restart delay ends
        stop = MagicMock()
        stop.wait.return_value = False
        stop.is_set.return_value = True
        with patch("subprocess.Popen") as mock_popen:
            keep_scheduler([failed], stop, threading.Lock())

        mock_popen.assert_not_called()

    def test_module_entrypoint(self):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            with (
                patch("apprise_api.runserver.apprise_is_vcs_installed", return_value=False),
                patch("apprise_api.apprise_translations.compile_all_translations", return_value=0),
                patch("subprocess.Popen"),
                patch("subprocess.call", return_value=7),
                patch("sys.argv", ["apprise_api.runserver"]),
                self.assertRaises(SystemExit) as ctx,
            ):
                runpy.run_module("apprise_api.runserver", run_name="__main__")

        assert ctx.exception.code == 7
