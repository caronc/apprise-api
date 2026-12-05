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
"""Run the scheduler that sends reminders."""

import errno
import os
import sys
import time
from typing import Any

from api import scheduler_wait
from api.scheduler import RECHECK, Scheduler
from api.utils import REMINDER_STAMP_FILE, ConfigCache, reminders_enabled
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


def rest(lock: int, seen: int) -> None:
    """Replace this process with a small one that waits for reminders to change.

    - ``lock``: the scheduler lock's descriptor, kept open for the waiter.
    - ``seen``: when reminders last changed, as the scheduler saw it.
    - The waiter starts this same command again once they change.
    - Raises ``OSError`` when the waiter cannot be started; the scheduler
      then goes on without resting.
    """
    if not sys.executable:
        # Python could not tell where its own program is, so neither the
        # waiter nor the scheduler after it could be started.
        raise OSError(errno.ENOENT, "The path to Python is not known")

    os.set_inheritable(lock, True)
    os.execv(
        sys.executable,
        [
            sys.executable,
            # Isolated: the waiter only needs the standard library, so it
            # ignores PYTHON* variables, user site packages and its own
            # folder, and nothing there can stand in for a module it uses.
            "-I",
            # Nor does it load the site module, so no installed start-up
            # hook (.pth or sitecustomize) runs in it or adds to its memory.
            "-S",
            scheduler_wait.__file__,
            str(lock),
            os.path.join(ConfigCache.root, REMINDER_STAMP_FILE),
            str(seen),
            str(RECHECK),
            sys.executable,
            # The command as first run, with any Python options (such as -X or -O)
            *sys.orig_argv[1:],
        ],
    )


def handed_lock() -> int | None:
    """Return the scheduler lock the waiter handed back, if any.

    - It is removed from the environment, so nothing started from here sees it.
    - The waiter writes it as ``<descriptor>:<process ID>``. Only one naming
      this process counts, so a value set anywhere else (such as copied into
      a container's settings) never makes the scheduler adopt, or close, a
      file that is not its lock.
    """
    descriptor, _, pid = os.environ.pop(scheduler_wait.LOCK_ENV, "").partition(":")
    try:
        descriptor, pid = int(descriptor), int(pid)

    except ValueError:
        # Missing, or not written by the waiter.
        return None

    return descriptor if pid == os.getpid() else None


class Command(BaseCommand):
    """Send reminders until stopped."""

    help = "Send reminders when they are due"

    # Set when this process was started as the scheduler on the command line.
    standalone = False

    def run_from_argv(self, argv: list[str]) -> None:
        """Run from the command line (such as "manage.py scheduler").

        - Only Django's command line comes through here; ``call_command()``
          does not. The command line must also be this process's own, so
          running it again later starts the scheduler, not some other program.
        """
        self.standalone = list(argv) == sys.argv
        try:
            super().run_from_argv(argv)

        finally:
            # Only for this run; a later call_command() on the same object
            # must never replace the program it runs in.
            self.standalone = False

    def handle(self, *args: Any, **options: Any) -> None:
        """Run the scheduler, or exit cleanly when it is turned off."""
        held = handed_lock()
        if not reminders_enabled():
            # A clean exit tells the process manager to leave it stopped.
            self.stdout.write("The scheduler is disabled")
            return

        # Runs until stopped. While another instance sharing this directory
        # runs its scheduler, this one waits quietly to take over. With
        # nothing scheduled, it rests in a smaller process until reminders change.
        scheduler = Scheduler(settings.APPRISE_REMINDER_WORKERS, settings.APPRISE_REMINDER_GRACE)
        # Resting replaces this process, then runs its command line again,
        # so it is only done when the process was started as the scheduler.
        # Run from inside another program (call_command()), the scheduler
        # stays in that program instead.
        if not scheduler.run(wait=True, rest=rest if self.standalone else None, held=held):
            # The lock file could not be used, such as in a read-only folder.
            # Waiting first keeps the process manager from restarting it
            # over and over without a pause.
            time.sleep(RECHECK)
            raise CommandError("Could not take the scheduler lock")
