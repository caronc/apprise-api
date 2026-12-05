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
"""Wait, using little memory, until there are reminders to send.

The scheduler replaces itself with this small program when nothing is
scheduled, and this program replaces itself with the scheduler again once
reminders change. The process ID stays the same throughout.

- It loads nothing but the standard library, so it holds a fraction of the
  scheduler's memory.
- It holds the scheduler lock the whole time and hands it back, so saves
  always find and signal it, and no other scheduler can start in between.
- ``SIGUSR1``, or a change to the reminder stamp file (such as one saved on
  another host), brings the scheduler back.
- It also comes back every ``RESYNC`` seconds regardless, so a change no
  signal or stamp could report (such as a file fixed by hand) is still found.
- ``SIGTERM`` or ``SIGINT`` ends it.
- Should the scheduler fail to start, it keeps the lock and tries again
  every ``recheck`` seconds.
- The wake and stop signals stay blocked from the moment the scheduler hands
  over until it takes back over, so none is lost or ends the process early.

Usage: ``scheduler_wait.py <lock> <stamp> <seen> <recheck> <command...>``

- ``lock``: the file descriptor of the scheduler lock it holds.
- ``stamp``: the file touched whenever reminders change.
- ``seen``: the stamp's modified time, in nanoseconds, when the scheduler
  last looked.
- ``recheck``: how often, in seconds, to look at the stamp.
- ``command``: the program and arguments that start the scheduler again.
"""

import os
import signal
import sys
import time

# The signals that ask the scheduler, or this waiter, to stop.
STOP_SIGNALS = (signal.SIGTERM, signal.SIGINT)

# SIGUSR1 means reminders changed; the rest mean stop. The scheduler uses
# the same ones.
WAKE_SIGNALS = (signal.SIGUSR1, *STOP_SIGNALS)

# How long, in seconds, it waits at most before the scheduler looks over
# every reminder again anyway.
RESYNC = 3600

# The scheduler takes over the lock this names instead of opening its own.
# It holds ``<descriptor>:<process ID>``; the process ID stays the same when
# the waiter starts the scheduler, so the scheduler can tell it came from
# its own waiter rather than from somewhere else.
LOCK_ENV = "APPRISE_SCHEDULER_LOCK_FD"


def stamp_time(stamp: str) -> int:
    """Return when reminders last changed, in nanoseconds, or 0 if never."""
    try:
        return os.stat(stamp).st_mtime_ns

    except OSError:
        return 0


def wait(stamp: str, seen: int, recheck: int) -> bool:
    """Wait until reminders change, or ``RESYNC`` seconds pass.

    - Returns ``True`` to start the scheduler again, ``False`` when asked to stop.
    - No signal handler ever runs: each signal is taken with ``sigwait()``,
      so none can land part way through a step.
    """
    # SIGALRM marks each time to look at the stamp again.
    signals = {*WAKE_SIGNALS, signal.SIGALRM}
    signal.pthread_sigmask(signal.SIG_BLOCK, signals)
    # Not moved by a change to the clock.
    resync = time.monotonic() + RESYNC
    try:
        while stamp_time(stamp) == seen and time.monotonic() < resync:
            signal.setitimer(signal.ITIMER_REAL, recheck)
            received = signal.sigwait(signals)
            if received == signal.SIGUSR1:
                return True

            if received != signal.SIGALRM:
                return False

        return True

    finally:
        _stop_timer()


def pause(seconds: int) -> bool:
    """Wait ``seconds``, unless asked to stop first.

    - Returns ``True`` once the time is up, ``False`` when asked to stop.
    - A wake signal meanwhile stays pending for the scheduler, and does
      not cut the wait short.
    """
    signals = {*STOP_SIGNALS, signal.SIGALRM}
    signal.pthread_sigmask(signal.SIG_BLOCK, signals)
    try:
        signal.setitimer(signal.ITIMER_REAL, seconds)
        return signal.sigwait(signals) == signal.SIGALRM

    finally:
        _stop_timer()


def _stop_timer() -> None:
    """Stop the timer, and take any alarm it already raised.

    - So no alarm reaches the scheduler; the wake and stop signals stay
      blocked for it.
    """
    signal.setitimer(signal.ITIMER_REAL, 0)
    if signal.SIGALRM in signal.sigpending():
        signal.sigwait({signal.SIGALRM})

    signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGALRM})


def main(argv: list[str]) -> None:
    """Wait for a reminder change, then start the scheduler again.

    - Returns only when asked to stop.
    - When the scheduler cannot be started (such as Python being swapped
      out by an upgrade), it keeps the lock and tries again every
      ``recheck`` seconds, so reminders resume once it can.
    """
    lock, stamp, seen, recheck = int(argv[0]), argv[1], int(argv[2]), int(argv[3])
    command = argv[4:]
    if not wait(stamp, seen, recheck):
        return

    reported = False
    while True:
        try:
            # The scheduler takes over the lock, still held, so it is never free.
            os.execve(command[0], command, {**os.environ, LOCK_ENV: f"{lock}:{os.getpid()}"})
            # Never reached, as execve() replaces this program.
            return

        except OSError as e:
            # Reported once, not on every try.
            if not reported:
                reported = True
                # Logging is not set up in this small program; this reaches
                # the same output the scheduler logs to. A missing, closed or
                # broken output never stops the retries.
                if sys.stderr is not None:
                    # Not contextlib.suppress(): loading contextlib would add
                    # about half a megabyte to this small program.
                    try:
                        sys.stderr.write(
                            "REMINDER - scheduler - Could not start the scheduler again; "
                            f"trying every {recheck} seconds: {e}\n"
                        )
                        sys.stderr.flush()

                    except (OSError, ValueError):
                        # Closed or broken; the retries go on regardless.
                        pass

        if not pause(recheck):
            return


if __name__ == "__main__":
    main(sys.argv[1:])
