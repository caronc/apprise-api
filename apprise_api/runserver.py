import argparse
from contextlib import suppress
from importlib import metadata
import json
from pathlib import Path
import re
import subprocess
import sys
import threading

from apprise_api.apprise_translations import compile_all_translations

BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*$")

# Starts the reminder scheduler beside the server.
SCHEDULER_COMMAND = [sys.executable, "manage.py", "scheduler"]

# How long, in seconds, to wait before starting the scheduler again after it
# stops on an error, so one that cannot start never runs in a tight loop.
SCHEDULER_RESTART_DELAY = 10


def parse_args(argv):
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--branch")
    return parser.parse_known_args(argv)


def install_apprise_branch(branch):
    if not BRANCH_RE.match(branch):
        raise ValueError("Apprise branch names may only contain letters, numbers, '.', '_', '-', and '/'.")

    subprocess.check_call(
        [
            sys.executable,
            "-m",
            "pip",
            "install",
            "--force-reinstall",
            "--no-cache-dir",
            "--no-deps",
            f"git+https://github.com/caronc/apprise.git@{branch}",
        ]
    )


def apprise_is_vcs_installed():
    try:
        dist = metadata.distribution("apprise")
    except metadata.PackageNotFoundError:
        return False

    direct_url = Path(dist.locate_file("direct_url.json"))
    if not direct_url.is_file():
        return False

    try:
        return "vcs_info" in json.loads(direct_url.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return False


def install_apprise_pypi():
    subprocess.check_call(
        [
            sys.executable,
            "-m",
            "pip",
            "install",
            "--force-reinstall",
            "--no-cache-dir",
            "--no-deps",
            "apprise",
        ]
    )


def keep_scheduler(running: list, stop: threading.Event, guard: threading.Lock) -> None:
    """Start the scheduler again whenever it stops on an error, until ``stop`` is set.

    - ``running``: holds the scheduler process, so it can be stopped.
    - ``guard``: held while starting one, so none starts once ``stop`` is set.
    - An exit code of 0 means reminders are turned off (or it was told to
      stop), so it is left stopped.
    - One that cannot be started at all (such as Python being swapped out
      by an upgrade) is tried again after the same delay, and reported
      once until it starts.
    """
    reported = False
    while (running[0] is None or running[0].wait() != 0) and not stop.wait(SCHEDULER_RESTART_DELAY):
        with guard:
            if stop.is_set():
                return

            try:
                running[0] = subprocess.Popen(SCHEDULER_COMMAND)
                reported = False

            except OSError as e:
                running[0] = None
                # A missing, closed or broken output never stops the retries.
                if not reported and sys.stderr is not None:
                    reported = True
                    with suppress(OSError, ValueError):
                        sys.stderr.write(
                            "Could not start the reminder scheduler; "
                            f"trying every {SCHEDULER_RESTART_DELAY} seconds: {e}\n"
                        )


def main(argv=None):
    options, runserver_args = parse_args(sys.argv[1:] if argv is None else argv)
    if options.branch:
        install_apprise_branch(options.branch)
    elif apprise_is_vcs_installed():
        install_apprise_pypi()

    # Only the translation sources are kept in git, and an install of Apprise
    # from git (or an older release) has none compiled either; without them
    # every language would read as English
    compile_all_translations()

    # Run the scheduler beside the server so reminders are sent, and start it
    # again should it fail, as supervisord does in the container.
    running = [subprocess.Popen(SCHEDULER_COMMAND)]
    stop = threading.Event()
    guard = threading.Lock()
    keeper = threading.Thread(target=keep_scheduler, args=(running, stop, guard), daemon=True)
    keeper.start()
    try:
        return subprocess.call([sys.executable, "manage.py", "runserver", *runserver_args])

    finally:
        with guard:
            stop.set()

        if running[0] is not None:
            running[0].terminate()
        # Ends once the scheduler has exited.
        keeper.join()


if __name__ == "__main__":
    raise SystemExit(main())
