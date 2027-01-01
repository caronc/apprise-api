# Apprise Server Development Guide

This guide covers the day-to-day commands for working on Apprise Server:
running it from source, testing, linting, translations and images.

See [CONTRIBUTING.md](./CONTRIBUTING.md) for how to submit a change. This guide
is also on the
[Apprise documentation site](https://appriseit.com/contributing/server/).

## Getting Started

You need Python 3.14, `git` and [tox](https://tox.wiki/). Tox creates an
environment for each task and installs what it needs.

```bash
git clone https://github.com/caronc/apprise-api.git
cd apprise-api
python -m pip install tox
```

Run `tox list` to see every task available.

Without Python 3.14, tox skips the task instead of running it, so check that
the summary says `OK`.

### Working Without Tox

You can also install everything into one environment and call each tool
directly. This works with Python 3.12 or newer:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e '.[dev]'
```

Then use these in place of `tox`:

| With tox | Without tox |
| -------- | ----------- |
| `tox -e runserver` | `python -m apprise_api.runserver` |
| `tox -e test` | `pytest apprise_api` |
| `tox -e lint` | `ruff check apprise_api scripts` and `ruff format --check apprise_api scripts` |
| `tox -e format` | `ruff check --fix apprise_api scripts` and `ruff format apprise_api scripts` |
| `tox -e translations` | `python scripts/translations.py` |

The tox lint and format tasks also cover the web page templates.
`tox -e lint` checks `openapi.yaml` too, and `tox -e format` tidies the CSS.

## Running the Server

Each method serves your code at <http://localhost:8000/>.

| Method | Best for | After a change |
| ------ | -------- | -------------- |
| Tox | Everyday work on the code and web interface | Restarts by itself |
| Docker Compose | Trying your code with Nginx in front of it | Restart the container after a Python change |
| Your own image | Checking the exact image people will run | Build the image again |

### Tox

```bash
tox -e runserver
```

Use a different address or port:

```bash
tox -e runserver -- "localhost:8080"
tox -e runserver -- "0.0.0.0:8080"
```

Run against a specific Apprise Core branch:

```bash
tox -e runserver -- --branch=1341-retries-and-priorities
```

Run the same command again to fetch the latest changes on that branch. Leave
out `--branch` to return to the released version of Apprise.

To try the administrator pages, turn on logins. Use these credentials only on
your own computer:

```bash
APPRISE_STATEFUL_MODE=simple APPRISE_AUTH_REQUIRED=yes \
    APPRISE_USER=admin APPRISE_PASSWORD=changeme \
    tox -e runserver -- 127.0.0.1:8000
```

### Docker Compose

Compose builds an image from your checkout, then mounts your source code into
it. It picks up `docker-compose.override.yml` by itself.

```bash
# Pre-create the paths you will mount to
mkdir -p attach config plugin

# Run the stack
PUID=$(id -u) PGID=$(id -g) docker compose up --build
```

On Fedora, RHEL and other systems using SELinux, the container may stop with
`Permission denied`. Let containers read the folders first:

```bash
chcon -R -t container_file_t apprise_api attach config plugin
```

### Your Own Image

```bash
docker build -t apprise-api:dev .
mkdir -p attach config plugin

docker run --rm --name apprise-dev \
    --user "$(id -u):$(id -g)" \
    --publish 127.0.0.1:8000:8000 \
    --env APPRISE_STATEFUL_MODE=simple \
    --env APPRISE_WORKER_COUNT=1 \
    --volume "$PWD/config:/config:z" \
    --volume "$PWD/attach:/attach:z" \
    --volume "$PWD/plugin:/plugin:z" \
    apprise-api:dev
```

Add `--env STRICT_MODE=yes` to test the stricter routing and rate limits that
only the container has.

### Browsing the API

Run the following command from the repository root to view
[`openapi.yaml`](openapi.yaml) in [Swagger UI](http://127.0.0.1:8001/).

```bash
docker compose -f docker-compose.openapi.yml up
```

The viewer listens on the loopback interface. Set `SWAGGER_PORT` to change
the port. Start Apprise Server separately to send requests.
If the viewer still shows an older copy after an edit, stop it and run
`docker compose -f docker-compose.openapi.yml up --force-recreate`.

Validate the OpenAPI 3.2 document with `python -m openapi_spec_validator openapi.yaml`.

## Running Tests

| Command | What it does |
| ------- | ------------ |
| `tox -e test` | All tests, plus coverage |
| `tox -e qa` | Lint checks, then all tests, plus coverage |

Anything after `--` is passed to `pytest` by `tox -e test`:

```bash
# Only run the tests that match a name
tox -e test -- -k "some_test_name" --no-cov
```

Leave out `--no-cov` and a partial run fails, because it covers too little of
the code.

A few tests drive the web interface in a real browser. They use an installed
Google Chrome, or the Chromium that Playwright downloads, and are skipped when
neither is available:

```bash
.tox/test/bin/python -m playwright install chromium
```

## Linting and Formatting

```bash
tox -e lint    # report problems, change nothing
tox -e format  # fix what can be fixed automatically
```

| Checked | Tool |
| ------- | ---- |
| Python code | [Ruff](https://docs.astral.sh/ruff/) |
| Web page templates | [djLint](https://djlint.com/) |
| `openapi.yaml` | openapi-spec-validator |
| CSS (`tox -e format` only) | css-beautify |

## Translations

The supported languages are defined in `apprise_api/core/settings/__init__.py`.
Updating and compiling catalogs needs the GNU gettext tools (`xgettext`,
`msgmerge`, and `msgfmt`) on your PATH; the Python development dependencies
alone are not enough. Install them with `dnf install gettext`,
`apt install gettext`, or `brew install gettext`.

After adding or changing human-readable text, refresh every catalog:

- Wrap Python text shown to people with Django's `gettext` helpers.
- Wrap template text with `{% trans %}` or `{% blocktrans %}`.
- Do not translate JSON keys, enum values, status tokens, or other values that
  client code must interpret consistently. A value the API parses, such as
  `success` or `text`, stays English even where the words around it do not.
- Write apostrophes as `’`, never `'`. Many translations sit inside JavaScript
  strings, where a straight quote can break the page. The report flags it
  early, and the tests check every page's scripts in every language.
- Check both an LTR language and Arabic when changing shared page layout.

```bash
tox -e translations -- --update
```

The command reports every supported language and lists each missing or fuzzy
translation beneath its catalog. Edit the corresponding file under
`apprise_api/locale/<language>/LC_MESSAGES/django.po` until the report is
clean. Do not leave fuzzy translations in the repository.

Run the report without changing files at any time:

```bash
tox -e translations
```

After the report is clean, compile and validate the catalogs:

```bash
tox -e translations -- --compile
```

Only the `.po` files are kept in git; commit those. The compiled `.mo` files
are ignored and rebuilt for you by `tox -e runserver`, the test suite, and the
Docker image build. The Docker smoke test in CI checks that the image holds a
compiled catalog for every language and that a German page shows in German.

With Docker Compose, run the compile command above once first or every page
shows in English. Your local `apprise_api/` folder is mounted over the image.

### Apprise Core Translations

Apprise Core has its own catalogs, separate from the ones above. An
Apprise installed from PyPI already includes them compiled. An Apprise
installed from git (a `--branch` or a `git+https://` line in
`requirements.txt`) only has the `.po` sources, so they have to be compiled
before other languages show up. This is done for you:

- **`tox -e runserver`**: compiled every time it starts, including after a
  `--branch` install.
- **Docker** (`docker build` or `docker compose up`): compiled while the image
  is built.

Only missing or outdated catalogs are compiled, so starts stay fast.

## Preparing a Release

### Version Number

The API release version is defined once in `apprise_api/core/version.py`.
Update `__version__` there when preparing a release. Python package metadata,
the web UI, webhook user agents, and the TerraMaster package builder all use
that value. The `info.version` in `openapi.yaml` must be updated to match
(a test checks this).

Keep the module free of imports: Docker and native source installs copy or
rename `apprise_api/` to `webapp/` without installing the API package.
The Apprise Core version in `requirements.txt` and the project dependencies
is separate and should be updated independently as needed.

### TerraMaster Package

See [packaging/terramaster/README.md](./packaging/terramaster/README.md) to
build and publish the TerraMaster app.
