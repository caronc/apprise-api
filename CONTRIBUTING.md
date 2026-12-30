# Contributing to Apprise Server

Thank you for your interest in contributing to Apprise Server.

This repository holds Apprise Server: the web application and REST API built on Apprise Core. Contributions are welcome across code, bug fixes, UI improvements, documentation, and deployment tooling.

This repository uses the MIT License.

## Quick Checklist Before You Submit

- Lint and style checks pass:
  ```bash
  tox -e lint
  ```
  If it reports issues, fix what can be fixed automatically with:
  ```bash
  tox -e format
  ```

- Tests pass:
  ```bash
  tox -e test
  ```

- The translation report is clean, if you changed text people read:
  ```bash
  tox -e translations
  ```

- Your pull request description clearly explains what changed and why.

## How to Contribute

1. **Fork the repository** and create a new branch.
2. Set up your environment by following [DEVELOPMENT.md](./DEVELOPMENT.md).
3. Make your changes.
4. Run the checks listed above.
5. Submit a pull request (PR) to the `master` branch.

GitHub Actions runs the tests, the lint checks and a Docker test build on your PR automatically.

## Pull Request Guidance

- Prefer small, well-scoped pull requests.
- Include tests when practical, especially for behavioural changes.
- If you add or change an endpoint, update `swagger.yaml` to match.
- If people will notice the change, update the [documentation](https://github.com/caronc/apprise-docs) too.

## Need Help?

[DEVELOPMENT.md](./DEVELOPMENT.md) has the commands for everything else:

- Running the server from your copy of the code
- Running the tests and lint checks
- Updating translations
- Building an image
- Preparing a release

The same information is on the [Apprise documentation site](https://appriseit.com/contributing/server/).

## Thank You

Your contributions help keep Apprise reliable and maintainable. Thank you.

See [ACKNOWLEDGEMENTS.md](./ACKNOWLEDGEMENTS.md) for a list of contributors.
