# Contributing to Apprise Server

Thank you for your interest in contributing to Apprise Server.

This repository holds Apprise Server: the web application and REST API built on Apprise Core. Contributions are welcome across code, bug fixes, UI improvements, documentation, and deployment tooling.

This repository uses the MIT License.

## Source of Truth

The canonical contribution documentation for Apprise Server lives in the Apprise documentation site:

- https://appriseit.com/contributing/server/

This file is intentionally concise and focuses on contribution expectations and the most common local workflows.

## Quick Checklist Before You Submit

- Lint and style checks pass:
  ```bash
  tox -e lint
  ```
  This also validates the OpenAPI spec (`swagger.yaml`) and checks Django
  templates. If it reports issues, auto-fix with:
  ```bash
  tox -e format
  ```

- Tests pass:
  ```bash
  tox -e test
  ```

- For broader changes, run the full quality gate:
  ```bash
  tox -e qa
  ```
  This combines linting and tests with coverage.

- Your pull request description clearly explains what changed and why.

## Retrieve from GitHub

```bash
git clone git@github.com:caronc/apprise-api.git
cd apprise-api
```

## Development Workflows

Apprise Server supports both a local (bare metal) workflow and Docker Compose workflows.

### Workflow A: Bare Metal

Run the Django development server:

```bash
tox -e runserver
# visit: http://localhost:8000/
```

Bind to a different address or port:

```bash
tox -e runserver -- "localhost:8080"
tox -e runserver -- "0.0.0.0:8080"
```

Run against a specific Apprise Core branch:

```bash
tox -e runserver -- --branch=1341-retries-and-priorities
```

When `--branch` is provided, the runserver environment force-reinstalls Apprise
from that GitHub branch with pip caching disabled, so rerunning the command
refreshes branch changes. Running `tox -e runserver` without `--branch` restores
the PyPI Apprise package if the environment was previously switched to a branch.

Run the test suite (supports pytest positional arguments):

```bash
tox -e test
tox -e test -- -k "some_test_name"
```

### Workflow B: Docker Compose for Development

A fresh checkout can be run with Docker Compose. Running `docker compose up` will apply `docker-compose.override.yml` automatically, and is designed for live iteration.

```bash
# Pre-create the paths you will mount to
mkdir -p attach config plugin

# Run the stack
PUID=$(id -u) PGID=$(id -g) docker compose up
```

Notes:

- For production-style deployments, prefer the base Compose file only, so you run the immutable image and its bundled static assets.
- Development compose mounts the local source tree and static assets so template and UI changes reflect without rebuilding.

### Workflow C: Standalone Swagger UI (OpenAPI)

This repository includes an OpenAPI 3 specification in `swagger.yaml`.

For local development you can bring up a standalone Swagger UI that reads the checked-in spec file:

```bash
docker compose -f docker-compose.swagger.yml up -d
# browse: http://localhost:8001
```

## Repository Standards

### Linting and Formatting

`tox -e lint` runs all checks in read-only mode:

- Ruff lint check (`ruff check`)
- Ruff style check (`ruff format --check`)
- djlint for Django template linting
- OpenAPI validation for `swagger.yaml`

```bash
tox -e lint
```

`tox -e format` auto-fixes everything it can:

- Ruff lint auto-fix (`ruff check --fix`)
- Ruff style formatting (`ruff format`)
- djlint template reformatting
- CSS formatting via css-beautify

```bash
tox -e format
```

The workflow is: run `tox -e lint` to see what is wrong, then `tox -e format`
to fix it, then re-run `tox -e lint` to confirm clean.

### Tests and Coverage

Run tests:

```bash
tox -e test
```

Coverage reporting is configured via `pyproject.toml`, and the QA environment runs coverage in parallel mode as part of `tox -e qa`.

### Translations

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

With `docker compose up` for development, your local `apprise_api/` folder is
mounted over the image, so run `tox -e translations -- --compile` once first
or every page shows in English.

#### Apprise Core Translations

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

## API Version

The API release version is defined once in `apprise_api/core/version.py`.
Update `__version__` there when preparing a release. Python package metadata,
the web UI, webhook user agents, and the TerraMaster package builder all use
that value. The `info.version` in `swagger.yaml` must be updated to match
(a test checks this).

Keep the module free of imports: Docker and native source installs copy or
rename `apprise_api/` to `webapp/` without installing the API package.
The Apprise Core version in `requirements.txt` and the project dependencies
is separate and should be updated independently as needed.

## Pull Request Guidance

- Prefer small, well-scoped pull requests.
- Include tests when practical, especially for behavioural changes.
- If you modify templates or UI, ensure `tox -e lint` is clean (djlint checks are included).
- If you modify the OpenAPI spec, ensure `tox -e lint` passes (OpenAPI validation is included).

## Thank You

Your contributions help keep Apprise reliable and maintainable. Thank you.
