# Security Policy

## Supported Versions

Security fixes go into the latest release.

| Version | Supported          |
| ------- | ------------------ |
| 2.1.x   | :white_check_mark: |
| < 2.1.0 | :x:                |

## Reporting a Vulnerability

Please report vulnerabilities privately through [GitHub's private reporting](https://github.com/caronc/apprise-api/security/advisories/new), not in a public issue. Include the version, the settings involved, and the steps to reproduce it.

## Security Model

Apprise Server sends notifications on behalf of whoever can reach it. Out of the box it has no logins, so it is meant for a trusted network or to sit behind something that controls access. The following are how the server works by design, not vulnerabilities:

- **Open by default.** Without `APPRISE_AUTH_REQUIRED=yes`, anyone who can reach the server can save configurations, send notifications and use every other feature, including reminders.
- **Callers choose where notifications go.** With stateless mode on, a caller can send to any notification URL. With reminders on, a reminder can hold its own notification URLs too.
- **Your own network is reachable.** Notification URLs, attachments, files a notification URL names and configuration `include` lines can all point at addresses on the server's own network, such as other devices on your LAN or a cloud provider's metadata address. Only `localhost` and `127.0.*` downloads are refused out of the box. Add `internal` to `APPRISE_REJECT_URLS` to refuse downloads from every private address.
- **Work that lasts.** Saved configurations, reminders and their attachments stay on disk, and reminders keep sending until they end or are removed.

A server reachable by people you do not trust needs logins and the other settings in the [Security Guide](https://appriseit.com/server/security/). Reports are welcome when one of those settings does not do what it says, or when a caller gets past a login or an access level.
