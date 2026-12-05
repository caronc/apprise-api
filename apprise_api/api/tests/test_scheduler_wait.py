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
"""Tests for the small program the scheduler rests in."""

from contextlib import nullcontext
import fcntl
from importlib import import_module
import os
import runpy
import signal
import subprocess
import sys
import threading
from unittest.mock import MagicMock, patch

import pytest

from .. import scheduler_wait
from ..scheduler_wait import LOCK_ENV, WAKE_SIGNALS, main, wait
from ..utils import AppriseConfigCache, AppriseStoreMode

# The command line main() is given in the tests that do not start a process.
COMMAND = ["/usr/bin/python3", "manage.py", "scheduler"]


@pytest.fixture
def restore_signals():
    """Put back the blocked signals, alarm handler and timer the waiter changes."""
    mask = signal.pthread_sigmask(signal.SIG_BLOCK, [])
    alarm = signal.getsignal(signal.SIGALRM)
    yield
    signal.setitimer(signal.ITIMER_REAL, 0)
    signal.pthread_sigmask(signal.SIG_SETMASK, mask)
    signal.signal(signal.SIGALRM, alarm)


def _main(stamp, *received, times=None):
    """Run the waiter with sigwait() giving ``received`` in turn.

    - ``times``: what the stamp reads as on each look; the real file otherwise.
    - Returns the mocked execve().
    """
    with (
        patch.object(scheduler_wait.signal, "sigwait", side_effect=list(received)),
        patch.object(scheduler_wait.os, "execve") as execve,
        patch.object(scheduler_wait, "stamp_time", side_effect=times) if times else nullcontext(),
    ):
        main(["7", str(stamp), "100", "60", *COMMAND])

    return execve


def test_a_changed_stamp_starts_the_scheduler_again(tmpdir, restore_signals):
    """A change made during the hand-over brings the scheduler straight back, still holding the lock."""
    stamp = tmpdir.join(".reminder.changed")
    stamp.write("")
    execve = _main(stamp)
    program, argv, env = execve.call_args.args
    assert (program, argv) == (COMMAND[0], COMMAND)
    # The scheduler takes over the lock it names, tied to this same process
    assert env[LOCK_ENV] == f"7:{os.getpid()}"
    # The wake and stop signals stay blocked for the scheduler; the timer's is not
    blocked = signal.pthread_sigmask(signal.SIG_BLOCK, [])
    assert set(WAKE_SIGNALS) <= blocked
    assert signal.SIGALRM not in blocked


def test_a_wake_signal_starts_the_scheduler_again(tmpdir, restore_signals):
    """SIGUSR1 from a save brings the scheduler back."""
    execve = _main(tmpdir.join("missing"), signal.SIGUSR1, times=[100])
    execve.assert_called_once()


def test_a_stamp_change_is_found_without_a_signal(tmpdir, restore_signals):
    """A change saved on another host is found when the timer says to look at the stamp again."""
    with patch.object(scheduler_wait.signal, "setitimer") as timer:
        execve = _main(tmpdir.join("missing"), signal.SIGALRM, signal.SIGALRM, times=[100, 100, 200])

    execve.assert_called_once()
    # The stamp is looked at again every 60 seconds, then the timer is stopped
    assert [call.args for call in timer.call_args_list] == [
        (signal.ITIMER_REAL, 60),
        (signal.ITIMER_REAL, 60),
        (signal.ITIMER_REAL, 0),
    ]


def test_the_scheduler_comes_back_every_hour_regardless(tmpdir, restore_signals):
    """After RESYNC seconds with no change seen, the scheduler looks over every reminder anyway."""
    # The clock reads: at the start, after one wait, then past the hour
    clock = iter([0, 1800, scheduler_wait.RESYNC])
    with (
        patch.object(scheduler_wait.time, "monotonic", side_effect=lambda: next(clock)),
        patch.object(scheduler_wait.signal, "setitimer"),
    ):
        execve = _main(tmpdir.join("missing"), signal.SIGALRM, signal.SIGALRM, times=[100, 100])

    execve.assert_called_once()


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT])
def test_a_stop_signal_ends_the_waiter(tmpdir, restore_signals, signum):
    """SIGTERM or SIGINT ends the waiter without starting the scheduler."""
    execve = _main(tmpdir.join("missing"), signum, times=[100])
    execve.assert_not_called()


def test_an_alarm_left_pending_never_reaches_the_scheduler(tmpdir, restore_signals):
    """An alarm raised as the wait ends is taken, so it cannot end the scheduler that follows."""
    delivered = []
    signal.signal(signal.SIGALRM, lambda signum, _frame: delivered.append(signum))
    signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGALRM})
    # Sent to this thread alone, so no other thread of the test run can take it
    signal.pthread_kill(threading.main_thread().ident, signal.SIGALRM)
    assert signal.SIGALRM in signal.sigpending()

    stamp = tmpdir.join(".reminder.changed")
    stamp.write("")
    assert wait(str(stamp), 100, 60) is True
    assert signal.SIGALRM not in signal.sigpending()
    assert delivered == []


def test_the_timer_wakes_a_real_wait(tmpdir, restore_signals):
    """The timer really ends sigwait(), so the stamp is looked at again."""
    stamp = tmpdir.join(".reminder.changed")
    with patch.object(scheduler_wait, "stamp_time", side_effect=[100, 200]):
        assert wait(str(stamp), 100, 0.05) is True


def test_run_as_a_program_reads_its_arguments(tmpdir, restore_signals):
    """Run as a script, the waiter takes its settings from the command line."""
    argv = [scheduler_wait.__file__, "7", str(tmpdir.join("missing")), "0", "60", "/usr/bin/python3"]
    with (
        patch.object(sys, "argv", argv),
        patch("signal.setitimer") as timer,
        patch("signal.sigwait", return_value=signal.SIGTERM),
    ):
        runpy.run_path(scheduler_wait.__file__, run_name="__main__")

    timer.assert_any_call(signal.ITIMER_REAL, 60)


def test_a_failed_restart_is_tried_again(tmpdir, restore_signals, capsys):
    """When the scheduler cannot be started, the waiter keeps the lock and tries again later."""
    stamp = tmpdir.join(".reminder.changed")
    with (
        # The stamp is not at the time given, so it starts at once; then each pause runs out
        patch.object(scheduler_wait.signal, "sigwait", side_effect=[signal.SIGALRM, signal.SIGALRM]),
        patch.object(scheduler_wait.signal, "setitimer") as timer,
        # Such as Python being swapped out by an upgrade, twice
        patch.object(scheduler_wait.os, "execve", side_effect=[OSError("gone"), OSError("gone"), None]) as execve,
    ):
        main(["7", str(stamp), "100", "60", *COMMAND])

    assert execve.call_count == 3
    # Tried again after the recheck time, not straight away
    timer.assert_any_call(signal.ITIMER_REAL, 60)
    # Reported once, not on every try
    assert capsys.readouterr().err.count("Could not start the scheduler again") == 1


def _broken_output():
    """Return an output whose reader has gone away."""
    broken = MagicMock()
    broken.write.side_effect = BrokenPipeError("reader gone")
    return broken


# None is what Python gives when it starts with no standard error at all
@pytest.mark.parametrize("output", [_broken_output(), None])
def test_a_broken_output_never_stops_the_retries(tmpdir, restore_signals, output):
    """With nowhere to write the failure (a missing or broken output), the waiter still tries again."""
    stamp = tmpdir.join(".reminder.changed")
    with (
        patch.object(scheduler_wait.sys, "stderr", output),
        patch.object(scheduler_wait.signal, "sigwait", side_effect=[signal.SIGALRM]),
        patch.object(scheduler_wait.signal, "setitimer") as timer,
        patch.object(scheduler_wait.os, "execve", side_effect=[OSError("gone"), None]) as execve,
    ):
        main(["7", str(stamp), "100", "60", *COMMAND])

    assert execve.call_count == 2
    timer.assert_any_call(signal.ITIMER_REAL, 60)


def test_a_stop_ends_the_retries(tmpdir, restore_signals):
    """A stop while waiting to try again ends the waiter."""
    stamp = tmpdir.join(".reminder.changed")
    with (
        patch.object(scheduler_wait.signal, "sigwait", side_effect=[signal.SIGTERM]),
        patch.object(scheduler_wait.os, "execve", side_effect=OSError("gone")) as execve,
    ):
        main(["7", str(stamp), "100", "60", *COMMAND])

    assert execve.call_count == 1


def test_a_real_pause_runs_out(restore_signals):
    """The pause between tries really ends, and leaves no alarm behind."""
    assert scheduler_wait.pause(0.05) is True
    assert signal.SIGALRM not in signal.sigpending()


def test_a_missing_stamp_reads_as_never_changed(tmpdir):
    """Before any reminder is saved there is no stamp file, which counts as no change yet."""
    assert scheduler_wait.stamp_time(str(tmpdir.join("missing"))) == 0
    stamp = tmpdir.join(".reminder.changed")
    stamp.write("")
    assert scheduler_wait.stamp_time(str(stamp)) == os.stat(str(stamp)).st_mtime_ns


def _block_wake_signals():
    """Block the wake and stop signals, as the scheduler does before handing over."""
    signal.pthread_sigmask(signal.SIG_BLOCK, WAKE_SIGNALS)


# Run in place of the scheduler; writes what it was handed and whether it
# holds the lock. A fresh descriptor of the lock file cannot take it.
REPORT = """
import fcntl, os, sys
held, pid = (int(part) for part in os.environ["{env}"].split(":"))
fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
other = os.open(sys.argv[2], os.O_RDONLY)
try:
    fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
    state = "free"
except BlockingIOError:
    state = "held"
open(sys.argv[1], "w").write("{{}} {{}} {{}}".format(held, state, pid == os.getpid()))
"""


def _start(store, tmpdir):
    """Start the waiter holding the scheduler lock, the way the scheduler hands it over.

    - Returns the waiter process, the lock's descriptor and the report file.
    """
    report = tmpdir.join("report")
    path = os.path.join(store.root, ".scheduler.pid")
    # Taken by hand: letting go of scheduler_lock() would unlock the waiter's copy too
    os.makedirs(store.root, exist_ok=True)
    lock = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(lock, fcntl.LOCK_EX)
    try:
        process = subprocess.Popen(
            [
                sys.executable,
                "-I",
                "-S",
                scheduler_wait.__file__,
                str(lock),
                os.path.join(store.root, ".reminder.changed"),
                str(store.reminders_changed()),
                "60",
                sys.executable,
                "-c",
                REPORT.format(env=LOCK_ENV),
                str(report),
                path,
            ],
            pass_fds=(lock,),
            preexec_fn=_block_wake_signals,
        )

    finally:
        # Closed without unlocking, so only the waiter holds it now
        os.close(lock)

    return process, lock, report


def test_the_waiter_hands_the_lock_back_on_a_save(tmpdir):
    """The real waiter keeps the lock while it waits, and the scheduler it starts still holds it."""
    store = AppriseConfigCache(str(tmpdir.join("config")), mode=AppriseStoreMode.SIMPLE)
    process, lock, report = _start(store, tmpdir)
    try:
        assert store.scheduler_running() is True
        # A save signals it
        os.kill(process.pid, signal.SIGUSR1)
        assert process.wait(10) == 0

    finally:
        process.kill()

    # The lock was never let go, and is named as this same process's
    assert report.read() == f"{lock} held True"
    # Once that process ends, the lock is free again
    assert store.scheduler_running() is False


def test_a_wake_signal_during_start_up_is_not_lost(tmpdir):
    """A save that signals the waiter before it is ready still brings the scheduler back."""
    store = AppriseConfigCache(str(tmpdir.join("config")), mode=AppriseStoreMode.SIMPLE)
    process, _lock, report = _start(store, tmpdir)
    try:
        # Sent at once, while Python is still starting
        os.kill(process.pid, signal.SIGUSR1)
        assert process.wait(10) == 0

    finally:
        process.kill()

    assert report.read().endswith(" held True")


def test_the_waiter_stops_cleanly(tmpdir):
    """A stop signal ends the real waiter with a clean exit, so it is not restarted."""
    store = AppriseConfigCache(str(tmpdir.join("config")), mode=AppriseStoreMode.SIMPLE)
    process, _lock, report = _start(store, tmpdir)
    try:
        os.kill(process.pid, signal.SIGTERM)
        assert process.wait(10) == 0

    finally:
        process.kill()

    assert not report.exists()
    assert store.scheduler_running() is False


def test_the_waiter_ignores_python_settings_from_the_environment(tmpdir):
    """Started the way the scheduler starts it, the waiter imports nothing that PYTHONPATH points at."""
    command_module = import_module("api.management.commands.scheduler")
    store = AppriseConfigCache(str(tmpdir.join("config")), mode=AppriseStoreMode.SIMPLE)
    marker = tmpdir.join("imported")
    hooks = tmpdir.mkdir("hooks")
    # Python imports this at start-up from anywhere on PYTHONPATH, unless isolated
    hooks.join("sitecustomize.py").write(f"open({str(marker)!r}, 'w').close()\n")
    lock = os.open(str(tmpdir.join("lock")), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        with (
            patch.object(command_module, "ConfigCache", store),
            patch.object(command_module.os, "execv") as execv,
            # Started isolated too, so only the waiter could import the hook
            patch.object(command_module.sys, "orig_argv", ["python3", "-I", "-c", "pass"]),
        ):
            command_module.rest(lock, 1234)

        _program, argv = execv.call_args.args
        # The stamp is not at the time given, so the waiter starts the command at once
        result = subprocess.run(argv, env={**os.environ, "PYTHONPATH": str(hooks)}, pass_fds=(lock,), timeout=30)

    finally:
        os.close(lock)

    assert result.returncode == 0
    assert not marker.exists()


def test_the_waiter_loads_nothing_it_does_not_use():
    """The waiter adds no module beyond the few it imports, so it stays small."""
    # Loaded on top of what Python itself starts with
    script = (
        "import os, signal, sys, time; base = set(sys.modules); "
        "sys.path.insert(0, sys.argv[1]); import scheduler_wait; "
        "print(sorted(set(sys.modules) - base - {'scheduler_wait'}))"
    )
    folder = os.path.dirname(scheduler_wait.__file__)
    output = subprocess.run(
        [sys.executable, "-I", "-S", "-c", script, folder], capture_output=True, text=True, timeout=30, check=True
    )
    assert output.stdout.strip() == "[]"
