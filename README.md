<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/caronc/apprise-api/master/apprise-logo-dark.svg">
  <img alt="Apprise logo" width="400" src="https://raw.githubusercontent.com/caronc/apprise-api/master/apprise-logo.svg">
</picture>

<hr/>

**ap·prise** / *verb*<br/>
To inform or tell (someone). To make one aware of something.
<hr/>

# Apprise

**One private place for every notification.**

Apprise Server (formerly Apprise API) is a self-hosted notification hub. Keep every notification URL in one private place, let all your tools send through it, and have it send your reminders on a schedule.

Save your notification URLs once, on a server you run. After that, anything that can make an HTTP request (Home Assistant, a cron job, a CI pipeline, a monitoring tool or a short script) can send a notification with a single call, without knowing which services you use or holding any of their passwords. It runs on [Apprise Core](https://github.com/caronc/apprise), so it can reach more than 200 notification services. It can also send scheduled reminders for you: once, on a repeating schedule, or on a public holiday.

[![Paypal](https://img.shields.io/badge/paypal-donate-green.svg)](https://www.paypal.com/donate/?hosted_button_id=CR6YF7KLQWQ5E)
[![Follow](https://img.shields.io/twitter/follow/l2gnux)](https://twitter.com/l2gnux/)<br/>
[![Discord](https://img.shields.io/discord/558793703356104724.svg?colorB=7289DA&label=Discord&logo=Discord&logoColor=7289DA&style=flat-square)](https://discord.gg/EGg4rhmpC2)
[![Build Status](https://github.com/caronc/apprise-api/actions/workflows/tests.yml/badge.svg)](https://github.com/caronc/apprise-api/actions/workflows/tests.yml)
[![CodeCov Status](https://codecov.io/github/caronc/apprise-api/branch/master/graph/badge.svg)](https://codecov.io/github/caronc/apprise-api)
[![Docker Pulls](https://img.shields.io/docker/pulls/caronc/apprise.svg?style=flat-square)](https://hub.docker.com/r/caronc/apprise)

## Quick Start

```bash
mkdir -p config
docker run --name apprise -p 8000:8000 --user "$(id -u):$(id -g)" -v ./config:/config -e APPRISE_STATEFUL_MODE=simple -d caronc/apprise:latest
```

Then open `http://localhost:8000/` in your browser. See [Installation](#installation) for every option, or read the [server documentation](https://appriseit.com/server/) for a full guide.

## Features

- **More than 200 notification services** through Apprise Core: Telegram, Discord, Slack, email, SMS and many more.
- **Saved configurations:** store your Apprise URLs under a Configuration ID you choose ([persistent storage](#persistent-stateful-storage-solution)), or pass the URLs with each request ([stateless](#stateless-solution)).
- **Tags:** group your services with tags, then notify only the ones that need to know ([Tagging](#tagging)).
- **Web interface:** create and edit configurations, review what was loaded and send test notifications from your browser.
- **Logins and access control:** an optional administrator login, plus credentials and an access level for each configuration ([Authentication](#authentication)).
- **Template values:** keep secrets out of a saved configuration and fill them in when a notification is sent ([Template Values](#template-values)).
- **Scheduled reminders:** send a notification later, once, on a repeating schedule, or on a public holiday ([Reminders](#reminders)).
- **Attachments:** send uploaded files, or files fetched from a URL, along with a message.
- **Webhook mapping:** accept payloads from third-party tools and map their fields onto a notification ([Third Party Webhook Support](#third-party-webhook-support)).
- **Private by design:** messages go straight from your own server to each service, with no third party in between.
- **Apprise Mobile:** an optional [Android and iOS companion app](#apprise-mobile).

Visit the [server documentation](https://appriseit.com/server/) for guides, every endpoint and every setting.

## How It Works

Apprise provides one consistent notification interface for your apps, automation, and infrastructure. Generate an Apprise URL, send it through the Apprise REST API or Apprise Core, and deliver notifications to a large number of supported services.

<a href="https://appriseit.com/getting-started/#how-apprise-fits-together">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/caronc/apprise-api/master/Apprise-Overview-dark.svg">
    <img alt="Apprise overview showing notification sources, API entry points, and supported destinations" src="https://raw.githubusercontent.com/caronc/apprise-api/master/Apprise-Overview.svg">
  </picture>
</a>

For example, send one message to the `family` tag, and the server delivers it to everyone in the family, on the service each one already uses:

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/caronc/apprise-api/master/Apprise-server-dark.svg">
  <img alt="A person sends Dinner's ready! to the family tag on their Apprise Server, which keeps the configuration and passes the message on to Discord, email, Home Assistant and Signal" src="https://raw.githubusercontent.com/caronc/apprise-api/master/Apprise-server.svg">
</picture>

Everything you run can share the same server. Each one names a tag, and the server keeps every address and password in one place:

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/caronc/apprise-api/master/Apprise-server-hub-dark.svg">
  <img alt="Home Assistant, Immich, the Apprise CLI and your own scripts all send to one Apprise Server, which delivers to Discord, email, Home Assistant, ntfy and Telegram" src="https://raw.githubusercontent.com/caronc/apprise-api/master/Apprise-server-hub.svg">
</picture>

It can also remember things for you. Plan a [reminder](https://appriseit.com/server/reminders/) once, and the server sends it on time to everyone who needs it, once or on a repeat:

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/caronc/apprise-api/master/Apprise-server-reminders-dark.svg">
  <img alt="Four family reminders are saved on an Apprise Server: Date Night every Friday, picking up Kelly from ballet, Danny's overnight bag for a sleepover, and leaving early for Tim's haircut. The server sends each one at its time to ntfy, Signal, Telegram and a Home Assistant speaker" src="https://raw.githubusercontent.com/caronc/apprise-api/master/Apprise-server-reminders.svg">
</picture>

The [server documentation](https://appriseit.com/server/#how-people-use-it) has more examples, including apps with Apprise built in and machines that share one configuration.

## Screenshots

There is a small built-in *Configuration Manager* that can be optionally accessed through your web browser allowing you to create and save as many configurations as you'd like. Each configuration is differentiated by a unique _Configuration ID_ that you decide on:

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/caronc/apprise-api/master/Screenshot-1-dark.png">
  <img alt="Configuration tab: set a Configuration ID, write your Apprise URLs, then save" src="https://raw.githubusercontent.com/caronc/apprise-api/master/Screenshot-1.png">
</picture>

Below is a screenshot of the review tab where you can preview what Apprise URL(s) got loaded from your defined configuration. It also allows you to view the tags associated with them (if any). Should you chose to send a test notification through Apprise, you can select the tags in advance you wish to target from here.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/caronc/apprise-api/master/Screenshot-2-dark.png">
  <img alt="Review tab: see every loaded URL and select the ones to send to by tag" src="https://raw.githubusercontent.com/caronc/apprise-api/master/Screenshot-2.png">
</picture>

With configuration in place, you'll be able to use the *Notification* tab to send a test message to one or more of the services you defined in your configuration. You can also select from the tags (if any) you pre-assigned to your URLs defined. If you did not define any tags with you configured URLs, then you do not need to identify any here. You can use the tag `all` to notify all of your services regardless of what tag had otherwise been assigned to them (if any at all).

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/caronc/apprise-api/master/Screenshot-3-dark.png">
  <img alt="Notifications tab: pick tags, write a message, then send it now or as a reminder" src="https://raw.githubusercontent.com/caronc/apprise-api/master/Screenshot-3.png">
</picture>

The same message can be sent later instead, once or on a repeating schedule. Open the *Reminder* section under it, choose when it starts and how it repeats, then save it with *Add Reminder*. The server sends it on time from then on, even with the page closed.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/caronc/apprise-api/master/Screenshot-4-dark.png">
  <img alt="Reminder section: a message that repeats every Friday at 5:00 PM, with the next send times listed" src="https://raw.githubusercontent.com/caronc/apprise-api/master/Screenshot-4.png">
</picture>

At the end of the day, the GUI just simply offers a user friendly interface to the same API developers can directly interface with if they wish to.

## Apprise Mobile

**Apprise Mobile** is the Android and iOS companion app for your Apprise Server. Send a message, photo, or file to one destination, a group, or every destination you have configured. The app requires access to your running Apprise Server; it is not a standalone notification service.

<a href="https://apps.apple.com/app/id6821633589"><img height="40" src="https://raw.githubusercontent.com/caronc/apprise-api/master/apprise_api/static/mobile/store-badges/app-store-en.svg" alt="Download on the App Store"></a> <a href="https://play.google.com/store/apps/details?id=com.appriseit.mobile"><img height="40" src="https://raw.githubusercontent.com/caronc/apprise-api/master/apprise_api/static/mobile/store-badges/google-play-en.svg" alt="Get it on Google Play"></a>

Android requires Android 8.0 or later. iPhone and iPad require iOS 17.2 or later. See the [setup guide](https://appriseit.com/mobile/getting-started/) to connect your server.

<table>
<tr>
<th width="25%" align="center">Dashboard</th>
<th width="25%" align="center">Reminders</th>
<th width="25%" align="center">URL Builder</th>
<th width="25%" align="center">Delivery Report</th>
</tr>
<tr>
<td align="center"><img width="80%" alt="Apprise Mobile dashboard" src="https://raw.githubusercontent.com/caronc/apprise-api/master/apprise_api/static/mobile/apprise-mobile-dashboard.png"></td>
<td align="center"><img width="80%" alt="Apprise Mobile reminders" src="https://raw.githubusercontent.com/caronc/apprise-api/master/apprise_api/static/mobile/apprise-mobile-reminders.png"></td>
<td align="center"><img width="80%" alt="Apprise Mobile URL Builder" src="https://raw.githubusercontent.com/caronc/apprise-api/master/apprise_api/static/mobile/apprise-mobile-url-builder.png"></td>
<td align="center"><img width="80%" alt="Apprise Mobile delivery report" src="https://raw.githubusercontent.com/caronc/apprise-api/master/apprise_api/static/mobile/apprise-mobile-delivery-report.png"></td>
</tr>
</table>

### Connecting to Your Server

Once the app is installed, open the *Configuration Manager* in your browser and reveal the **Apprise Mobile Quick Setup** QR code on any configuration you've saved. Scanning it from the app adds your server and loads that configuration in one step, without typing URLs on a phone keyboard.

Visit the [Apprise Mobile](https://appriseit.com/mobile/) page for more details, screenshots, and the app's privacy policy and terms.


## Installation

The following options should allow you to access the API at: `http://localhost:8000/` from your browser.

Using [dockerhub](https://hub.docker.com/r/caronc/apprise) you can do the following:

```bash
# Retrieve container
docker pull caronc/apprise:latest

# Start it up:
# /config is used for a spot to write all of the configuration files
#         generated through the API. The internal persistent store lives
#         under /config/store so a single /config volume is sufficient.
# /plugin is used for a location you can add your own custom apprise plugins.
#         You do not have to mount this if you don't intend to use it.
# /attach is used for file attachments
# /tmp    Temporary files, suitable for `tmpfs` in hardened deployments.
#
# The below example sets a the APPRISE_WORKER_COUNT to a small value (overriding
# a full production environment setting).  This may be all that is needed for
# a light-weight self hosted solution.
#
# setting APPRISE_STATEFUL_MODE to simple allows you to map your defined {key}
# straight to a file found in the `/config` path.  In simple home configurations
# this is sometimes the ideal expectation.
#
# Set your User ID or Group ID if you wish to override the default of 1000
# in the below example, we make sure it runs as the user we created the container as

docker run --name apprise \
   -p 8000:8000 \
   --user "$(id -u):$(id -g)" \
   -v /path/to/local/config:/config \
   -v /path/to/local/plugin:/plugin \
   -v /path/to/local/attach:/attach \
   -e APPRISE_STATEFUL_MODE=simple \
   -e APPRISE_WORKER_COUNT=1 \
   -e APPRISE_DEFAULT_FORMAT=text \
   -e TZ=America/Toronto \
   -d caronc/apprise:latest
```

You can also choose to build yourself a custom version after checking out the source code. This is sometimes useful when you want to make a change to the source code and try it out.
A common change one might make is to update the Dockerfile to point to the master branch of Apprise instead of using the stable version.
The image build compiles the Apprise translations for you, so this works even when Apprise comes straight from git.
```bash
# Setup your environment the way you like
docker build -t apprise/local:latest -f Dockerfile .

# Set up a directory you wish to store your configuration in:
mkdir -p /etc/apprise

# Launch your instance
docker run --name apprise \
   -p 8000:8000 \
   --user "$(id -u):$(id -g)" \
   -e APPRISE_STATEFUL_MODE=simple \
   -e APPRISE_WORKER_COUNT=1 \
   -e APPRISE_DEFAULT_FORMAT=text \
   -e TZ=America/Toronto \
   -v /etc/apprise:/config \
   -d apprise/local:latest

# Change your paths to what you want them to be, you may also wish to
# just do the following:
mkdir -p config
docker run --name apprise \
   -p 8000:8000 \
   --user "$(id -u):$(id -g)" \
   -e APPRISE_STATEFUL_MODE=simple \
   -e APPRISE_WORKER_COUNT=1 \
   -e APPRISE_DEFAULT_FORMAT=text \
   -e TZ=America/Toronto \
   -v ./config:/config \
   -d apprise/local:latest
```

### Docker Compose Examples

A minimal `docker-compose.yml` might look like this:

```yaml
services:
  apprise:
    image: caronc/apprise:latest
    container_name: apprise
    ports:
      - "8000:8000"
    environment:
      APPRISE_STATEFUL_MODE: simple
      APPRISE_WORKER_COUNT: "1"
      APPRISE_DEFAULT_FORMAT: "text"
      TZ: America/Toronto
    volumes:
      - ./config:/config
      - ./plugin:/plugin
      - ./attach:/attach
```

For production deployments, do not use `docker-compose.override.yml`.
Deploy using only `docker-compose.yml`, so the container uses the immutable image and its bundled static assets.
```bash
# Pre-create the paths you will mount to
mkdir -p attach config plugin

# Ensure you've got the latest image:
docker pull caronc/apprise:latest

# Ignore override, use only the base file
PUID=$(id -u) PGID=$(id -g) \
   docker compose -f docker-compose.yml up -d
```

A more hardened configuration might look like:
```yaml
services:
  apprise:
    image: caronc/apprise:latest
    container_name: apprise
    user: "${PUID:-1000}:${PGID:-1000}"

    # Hardened runtime
    read_only: true
    security_opt:
      - no-new-privileges:true
    cap_drop:
      - ALL

    ports:
      - "8000:8000"

    environment:
      APPRISE_STATEFUL_MODE: simple
      APPRISE_WORKER_COUNT: "1"
      APPRISE_DEFAULT_FORMAT: "text"
      TZ: America/Toronto

    # Persistent state
    volumes:
      - ./config:/config
      - ./plugin:/plugin
      - ./attach:/attach

    # Ephemeral runtime and temp files
    tmpfs:
      - /tmp
```

## Dockerfile Details

The following architectures are supported: `amd64`, `arm/v7`, and `arm64`. The following tags can be used:
- `latest`: Points to the latest stable build.
- `edge`: Points to the last push to the master branch.

### Container Runtime Model and Filesystem Layout

The Apprise container is designed to be "container native":

- All logs (nginx, gunicorn, supervisord) are written to `stdout` and `stderr`.
  No files are written under `/var/log`. You should use `docker logs`,
  `kubectl logs`, or your orchestrator’s log collection instead.
- Nginx and the application use `/tmp` for all temporary files
  (request bodies, proxy buffers, etc.).
- Runtime state such as pid and socket information is written under `/tmp/apprise`.

Persistent or writable locations are:

- `/config` – configuration created and managed through the API or UI.
  The internal persistent store lives under `/config/store`.
- `/attach` – uploaded attachments.
- `/plugin` – custom Apprise plugins.
- `/tmp` – temporary files, suitable for `tmpfs` in hardened deployments.

For simple deployments you only need to mount persistent storage for `/config`, `/attach`, if you want that data to survive container restarts. You only require `/plugin` if you intend to add some custom plugins into your Apprise instance for others to use.

Stateless `/notify` usage can still use `/attach` for file uploads and optionally `/plugin` for custom plugins. In those cases you can back them with either persistent volumes or ephemeral storage, depending on your needs.

## Apprise URLs

📣 In order to trigger a notification, you first need to define one or more [Apprise URLs](https://appriseit.com/services/) to support the services you wish to leverage. Visit <https://appriseit.com/services/> to see the ever-growing list of the services supported today.

## API Details

### Health Checks

You can perform status or health checks on your server configuration by accessing `/status`.

| Path         | Method | Description |
|------------- | ------ | ----------- |
| `/status` |  GET  | Simply returns a server status.  The server http response code is a `200` if the server is working correctly and a `417` if there was an unexpected issue.  You can set the `Accept` header to `application/json` or `text/plain` for different response outputs.

Below is a sample of just a simple text response:
```bash
# Request a general text response
# Output will read `OK` if everything is fine, otherwise it will return
# one or more of the following separated by a comma:
#  - ATTACH_PERMISSION_ISSUE: Can not write attachments (likely a permission issue)
#  - CONFIG_PERMISSION_ISSUE: Can not write configuration (likely a permission issue)
#  - STORE_PERMISSION_ISSUE: Can not write to persistent storage (likely a permission issue)
curl -X GET http://localhost:8000/status
```

Below is a sample of a JSON response:
```bash
curl -X GET -H "Accept: application/json" http://localhost:8000/status
```
The above output may look like this:
```json
{
  "attach_lock": false,
  "config_lock": false,
  "stateful_enabled": true,
  "stateless_enabled": true,
  "degraded": false,
  "max_attachments": 6,
  "attach_size": 209715200,
  "status": {
    "persistent_storage": true,
    "can_write_config": true,
    "can_write_attach": true,
    "details": ["OK"]
  }
}
```

- The `attach_lock` always cross references if the `APPRISE_ATTACH_SIZE` on whether or not it is `0` (zero) or less.
- `config_lock` reports whether this caller may view configuration content. It
  is `false` for an administrator who can bypass the lock.
- `stateful_enabled` and `stateless_enabled` report the server-wide mode
  switches. They do not grant the current caller permission to use each mode.
- `degraded` is `true` when both notification modes are disabled.
- `max_attachments` is the active `APPRISE_MAX_ATTACHMENTS` value.
- `attach_size` is the active `APPRISE_ATTACH_SIZE` value.
- The `status.persistent_storage` defines if the persistent storage is enabled or not.  If the environment variable `APPRISE_STORAGE_PATH` is empty, this value will always read `false` and it will not impact the `status.details`
- The `status.can_write_config` defines if the configuration directory is writable or not.  If the environment variable `APPRISE_STATEFUL_MODE` is set to `disabled`, this value will always read `false` and it will not impact the `status.details`
- The `status.can_write_attach` defines if the attachment directory is writable or not.  If the environment variable `APPRISE_ATTACH_SIZE`. This value will always read `false` and it will not impact the `status.details`.
- The `status.details` identifies the overall status. If there is more then 1 issue to report here, they will all show in this list.  In a working orderly environment, this will always be set to `OK` and the http response type will be `200`.

### Stateless Solution

Some people may wish to only have a sidecar solution that does require use of any persistent storage.  The following API endpoint can be used to directly send a notification of your choice to any of the [supported services by Apprise](https://appriseit.com/services/) without any storage based requirements:

| Path         | Method | Description |
|------------- | ------ | ----------- |
| `/notify/` |  POST  | Sends one or more notifications to the URLs identified as part of the payload, or those identified in the environment variable `APPRISE_STATELESS_URLS`. <br/>*Payload Parameters*<br/>📌 **urls**: One or more URLs identifying where the notification should be sent to. If this field isn't specified, a request with an `X-Apprise-Config-ID` header sends through that saved configuration instead; otherwise the `APPRISE_STATELESS_URLS` environment variable is used.<br/>📌 **body**: Your message body. This is a required field.<br/>📌 **title**: Optionally define a title to go along with the *body*.<br/>📌 **type**: Defines the message type you want to send as.  The valid options are `info`, `success`, `warning`, and `failure`. If no *type* is specified then `info` is the default value used.<br/>📌 **format**: Optionally identify the text format of the data you're feeding Apprise. The valid options are `text`, `markdown`, `html`. If nothing is specified, no format is applied and the content is passed through untouched.<br/>📌 Add `?stream=yes` (or `Accept: text/event-stream`) for progress while notification work is still running; see [Live Progress Streaming](#live-progress-streaming) below.<br/>This path does not work if `APPRISE_STATELESS_MODE` is set to `disabled`.

Stateless `/notify` calls do not require `/config`, but they do leverage `/attach` for file uploads (assuming `APPRISE_ATTACH_SIZE` is not set to `0` (zero).  You can optionally use `/plugin` if you have custom Apprise plugins you wish to use.

When authentication is enabled, an administrator may call `/notify` directly. A configuration user must send explicit `urls`, their matching `X-Apprise-Config-ID` header, and credentials for a configuration with `user` access. The header authorizes the caller but does not replace those URLs. The `locked`, `public`, and `disabled` access modes cannot send stateless notifications. For compatibility with Apprise API v2 clients, a header-bearing `/notify` request without `urls` remains a stateful send through the saved configuration.

Here is a *stateless* example of how one might send a notification (using `/notify/`):

```bash
# Send your notifications directly
curl -X POST -d 'urls=mailto://user:pass@gmail.com&body=test message' \
    http://localhost:8000/notify

# Send a notification with an attachment:
curl -X POST \
    -F 'urls=mailto://user:pass@gmail.com' \
    -F 'body=test message' \
    -F attach=@Screenshot-1.png \
    http://localhost:8000/notify

# Send multiple attachments; just make sure the attach keyword is unique:
curl -X POST \
    -F 'urls=mailto://user:pass@gmail.com' \
    -F 'body=test message' \
    -F attach1=@Screenshot-1.png \
    -F attach2=@/my/path/to/Apprise.doc \
    http://localhost:8000/notify

# This example shows how you can place the body among other parameters
# in the GET parameter and not the payload as another option.
curl -X POST -d 'urls=mailto://user:pass@gmail.com&body=test message' \
    -F @/path/to/your/attachment \
    http://localhost:8000/notify

# The body is not required if an attachment is provided:
curl -X POST -d 'urls=mailto://user:pass@gmail.com' \
    -F @/path/to/your/attachment \
    http://localhost:8000/notify

# Send your notifications directly using JSON
curl -X POST -d '{"urls": "mailto://user:pass@gmail.com", "body":"test message"}' \
    -H "Content-Type: application/json" \
    http://localhost:8000/notify

# attach= is an alias of attachment=
# Send a notification with a URL based attachment
curl -X POST \
    -F 'urls=mailto://user:pass@gmail.com' \
    -F attach=https://raw.githubusercontent.com/caronc/apprise/master/apprise/assets/themes/default/apprise-logo.png \
    http://localhost:8000/notify
```

You can also send notifications that are URLs.  Apprise will download the item so that it can send it along to all end points that should be notified about it.
```bash
# Use the 'attachment' parameter and send along a web request
curl -X POST \
    -F 'urls=mailto://user:pass@gmail.com' \
    -F attachment=https://i.redd.it/my2t4d2fx0u31.jpg \
    http://localhost:8000/notify

# To send more then one URL, the following would work:
curl -X POST \
    -F 'urls=mailto://user:pass@gmail.com' \
    -F attachment=https://i.redd.it/my2t4d2fx0u31.jpg \
    -F attachment=https://path/to/another/remote/file.pdf \
    http://localhost:8000/notify

# Finally feel free to mix and match local files with external ones:
curl -X POST \
    -F 'urls=mailto://user:pass@gmail.com' \
    -F attachment=https://i.redd.it/my2t4d2fx0u31.jpg \
    -F attachment=https://path/to/another/remote/file.pdf \
    -F @/path/to/your/local/file/attachment \
    http://localhost:8000/notify
```

### Persistent (Stateful) Storage Solution

You can pre-save all of your Apprise configuration and/or set of Apprise URLs and associate them with a `{KEY}` of your choosing. Once set, the configuration persists for retrieval by the `apprise` [CLI tool](https://appriseit.com/cli/) or any other custom integration you've set up. The built in website with comes with a user interface that you can use to leverage these API calls as well. Those who wish to build their own application around this can use the following API end points:

Stateful endpoints also accept `X-Apprise-Config-ID`. This keeps the Config ID out of the URL. On `/status` it selects that ID's login. On `/notify`, a request without `urls` selects the saved configuration; explicit `urls` make it stateless and use the ID only for authentication. The `/cfg` listing does not accept it.

If both the URL and header contain a key, the header wins. Invalid headers return `400`. Existing URL-based requests remain supported.

The `/cfg` list requires `APPRISE_STATEFUL_MODE=simple` and is available by default; set `APPRISE_ADMIN=no` to turn it off. When `APPRISE_CONFIG_LOCK` is enabled, the list also requires an authenticated administrator.

| Path         | Method | Description |
|------------- | ------ | ----------- |
| `/add/{KEY}` |  POST  | Saves Apprise Configuration (or set of URLs) to the persistent store.<br/>*Payload Parameters*<br/>📌 **urls**: Define one or more Apprise URL(s) here. Use a comma and/or space to separate one URL from the next.<br/>📌 **config**: Provide the contents of either a YAML or TEXT based Apprise configuration.<br/>📌 **format**: This field is only required if you've specified the *config* parameter. Used to tell the server which of the supported (Apprise) configuration types you are passing. Valid options are *text* and *yaml*. Under `APPRISE_CONFIG_LOCK`, this requires an authenticated administrator.
| `/del/{KEY}` |  POST  | Removes Apprise Configuration from the persistent store. Under `APPRISE_CONFIG_LOCK`, this requires an authenticated administrator.
| `/move/{KEY}` |  POST  | Moves the configuration stored at *{KEY}* to a new Config ID.<br/>*Payload Parameters*<br/>📌 **to**: The destination Config ID. It must not already have a configuration. Under `APPRISE_CONFIG_LOCK`, this requires an authenticated administrator.
| `/cfg/{KEY}` |  POST  | Returns the Apprise Configuration from the persistent store.  This can be directly used with the *Apprise CLI* and/or the *AppriseConfig()* object ([see here for details](https://appriseit.com/getting-started/configuration/)). Under `APPRISE_CONFIG_LOCK`, this requires an authenticated administrator. This is an alias of `/get/{KEY}` (identified next).
| `/get/{KEY}` |  POST  | Returns the Apprise Configuration from the persistent store.  This can be directly used with the *Apprise CLI* and/or the *AppriseConfig()* object ([see here for details](https://appriseit.com/getting-started/configuration/)). Under `APPRISE_CONFIG_LOCK`, this requires an authenticated administrator. This is also provided via `/cfg/{KEY}` as an alias.
| `/notify/{KEY}` |  POST  | Sends notification(s) through a saved configuration. `disabled` configurations are available only to the administrator.<br/>*Payload Parameters*<br/>📌 **body**: Your message body.<br/>📌 **title**: An optional title.<br/>📌 **type**: `info`, `success`, `warning`, or `failure`; defaults to `info`.<br/>📌 **tag**: Optionally select destinations by tag. It is required for `locked` and `public` access, where `all` is rejected.<br/>📌 **format**: Optionally use `text`, `markdown`, or `html`.<br/>📌 Add `?stream=yes` (or `Accept: text/event-stream`) for live progress; see [Live Progress Streaming](#live-progress-streaming).<br/>📌 **template**: Values for a configuration written with `${NAME}` markers. Send a JSON object (`"template": {"api_key": "..."}`) or one form field per name (`template[api_key]=...`).
| `/resolve/{KEY}` |  POST  | Checks Apprise URLs (`{"urls": ...}`) without contacting them. Returns each URL in full, with its secrets hidden, and split into the fields `/details` lists, along with any required field still `missing`. Send fields in place of a URL to put it back together.
| `/attach/{KEY}` |  POST  | Downloads an attachment web address (`{"url": ...}`) the way a send would and returns the file, or a `424` with `logs` saying why it failed. The same attachment rules as `/notify` apply, and local network addresses are refused unless `APPRISE_ATTACH_PREVIEW_INTERNAL` is set. A refused address also returns `reason`, the `setting` to change and a `help` link.
| `/json/urls/{KEY}` |  GET  | Returns the URLs and tags associated with the key. Each URL lists its template names. With `privacy=0`, each name carries its configuration default (or `null`). With `privacy=1`, URL secrets are hidden and every name is `null`. Under `APPRISE_CONFIG_LOCK`, an authenticated administrator is required and every name is `null`.
| `/status/{KEY}` |  GET  | Returns `/status`, protected by the key's credentials. Its `config_lock` value includes the key's access mode and is relative to the authenticated caller (false for a global administrator that can bypass the lock).
| `/auth/{KEY}` |  GET  | Opens the access editor, or returns the mode, `access`, and username as JSON. Passwords are never returned.
| `/auth/{KEY}` |  POST  | Sets credentials and `access`. Administrators may change access; configuration users may change their password.
| `/auth/{KEY}` |  DELETE | Removes the key's Basic Auth without removing its configuration. Global administrator credentials are required. `/del/{KEY}` removes both.
| `/reminder/{KEY}` |  GET, POST | Lists or adds [reminders](#reminders). See [Reminders](https://appriseit.com/server/endpoints/#reminders) for every reminder route and its payload.
| `/details` |  GET  | Opens a page that builds Apprise URLs for the services on this server. Set the `Accept` Header to `application/json` and retrieve a JSON response object that contains all of the supported Apprise URLs. See [here for more details](https://appriseit.com/library/inspection/)
| `/metrics` |  GET  | Prometheus endpoint for _basic_ Metrics Collection & Analysis and/or Observability.

As an example, the `/json/urls/{KEY}` response might return something like this:

```json
{
   "tags": ["devops", "admin", "me"],
   "urls": [
      {
         "url": "slack://TokenA/TokenB/TokenC",
         "tags": ["devops", "admin"]
      },
      {
         "url": "discord://WebhookID/WebhookToken",
         "tags": ["devops"]
      },
      {
         "url": "mailto://user:pass@gmail.com",
         "tags": ["me"]
      }
   ]
}
```

You can pass `privacy=1` to `/json/urls/{KEY}` to hide passwords and secret
tokens. The `template` section of each URL still lists every name it uses, but
each is `null`. With `privacy=0`, each name maps to its configuration default,
or `null` when none was declared. Server environment values, and whether they
exist, are never returned. Use `tag=` to filter results with a comma-separated
set of tags; if omitted, `tag=all` is used.

When `APPRISE_CONFIG_LOCK` is set, only an authenticated administrator may use `/json/urls/{KEY}`, and every `template` name is `null`. Other callers receive `403` without revealing saved URLs or tags. Non-admin notification callers must provide a specific tag; `all` is rejected.

Here is an example using `curl` as to how someone might send a notification to everyone associated with the tag `abc123` (using `/notify/{key}`):

```bash
# Send notification(s) to a {key} defined as 'abc123'
curl -X POST -d "body=test message" \
    http://localhost:8000/notify/abc123

# Here is the same request but using JSON instead:
curl -X POST -d '{"body":"test message"}' \
    -H "Content-Type: application/json" \
    http://localhost:8000/notify/abc123

# Send attachments:
curl -X POST \
    -F 'urls=mailto://user:pass@gmail.com' \
    -F 'body=test message' \
    -F attach1=@Screenshot-1.png \
    -F attach2=@/my/path/to/Apprise.doc \
    http://localhost:8000/notify/abc123

# attach= is an alias of attachment=
# Send a notification with a URL based attachment
curl -X POST \
    -F 'urls=mailto://user:pass@gmail.com' \
    -F attach=https://raw.githubusercontent.com/caronc/apprise/master/apprise/assets/themes/default/apprise-logo.png \
    http://localhost:8000/notify/abc123
```

🏷️ Leveraging *tagging* allows you to associate one or more tags (or categories) with your Apprise URLs.  By doing this, notifications only need to be referred to by their easy to remember notify tag name such as `devops`, `admin`, `family`, etc. You can very easily group more than one notification service under the same *tag* allowing you to notify a group of services at once.  This is accomplished through configuration files ([documented here](https://appriseit.com/getting-started/configuration/)) that can be saved to the persistent storage previously associated with a `{KEY}`.

```bash
# Send notification(s) to a {KEY} defined as 'abc123'
# but only notify the URLs associated with the 'devops' tag
curl -X POST -d 'tag=devops&body=test message' \
    http://localhost:8000/notify/abc123

# Here is the same request but using JSON instead:
curl -X POST -d '{"tag":"devops", "body":"test message"}' \
    -H "Content-Type: application/json" \
    http://localhost:8000/notify/abc123
```

### Reminders

Save a notification now and let the server send it later. A reminder can go out once, repeat on a schedule (every weekday at 9:00, every second Tuesday, the first of each month), or arrive on a public holiday every year. Create, pause and test them from the **Reminders** tab, or through the API:

```bash
# Every weekday at 9:00 Toronto time, sent to the 'devops' tag of 'abc123'
curl -X POST -H "Content-Type: application/json" \
    -d '{"body": "Stand-up in 5 minutes", "tag": "devops",
         "when": {"tz": "America/Toronto", "cron": "0 0 9 * * Mon-Fri"}}' \
    http://localhost:8000/reminder/abc123
```

See [Reminders](https://appriseit.com/server/reminders/) for what they can do, and the [API reference](https://appriseit.com/server/endpoints/#reminders) for every option, including attachments, holidays and [troubleshooting](https://appriseit.com/server/reference/reminder-diagnostics/).

After a minute with no reminder waiting to be sent, the scheduler that sends them waits in a small process until reminders change. See [Resource Usage](https://appriseit.com/qa/resource-usage/#reminders) for the memory it uses.

### Plain Text Messages and Headers

`/notify` and `/notify/{KEY}` also accept the message as the whole request body. The `Content-Type` sets its format:

| Content-Type    | The body is sent as |
| --------------- | ------------------- |
| `text/plain`    | Text                |
| `text/html`     | HTML                |
| `text/markdown` | Markdown            |

Add `?format=` to use a different format. Requests with any other `Content-Type`, or none at all, work as before.

```bash
# Notify the untagged URLs saved under 'abc123'
curl -X POST -H "Content-Type: text/plain" \
    --data-raw 'Deployment completed' \
    http://localhost:8000/notify/abc123

# Stateless: sends to APPRISE_STATELESS_URLS
curl -X POST -H "Content-Type: text/plain" \
    --data-raw 'Deployment completed' \
    http://localhost:8000/notify
```

These headers work with every supported request format, including JSON and forms:

| Header               | Sets                                                             |
| -------------------- | ---------------------------------------------------------------- |
| `X-Apprise-Title`    | The title                                                        |
| `X-Apprise-Type`     | The type: `info`, `success`, `warning` or `failure`              |
| `X-Apprise-Tag`      | The tag expression                                               |
| `X-Apprise-Template` | Template values as URL-encoded pairs, e.g. `api_key=abc&room=ops` |

```bash
curl -X POST \
    -H "Content-Type: text/plain" \
    -H "X-Apprise-Title: Deployment Status" \
    -H "X-Apprise-Type: success" \
    -H "X-Apprise-Tag: devops" \
    --data-raw 'Deployment completed successfully' \
    http://localhost:8000/notify/abc123
```

When the same field is sent more than once, the first one found is used:

1. The JSON or form payload.
2. The `X-Apprise-*` header.
3. The query string (`?title=`, `?type=`, `?tag=`).

Without a tag, a stateful request notifies only the URLs that have no tag, just like the Apprise CLI. The tag rules for `locked` and `public` configurations apply wherever the tag comes from.

### Template Values

A saved YAML configuration can leave a value out of a URL and have it filled in
when the notification is sent. This lets you store the configuration without
the secrets in it, or let the caller fill in a value chosen by the author.

Write `${NAME}` where the value belongs and declare every name in a `template:`
section:

```yaml
template:
  # A default is used unless the notification supplies a value
  smtp_host: smtp.example.com
  # No default: the notification or server environment must fill this name
  api_key:

urls:
  - sendgrid://${API_KEY}:noreply@example.com/you@example.com:
      - tag: alerts
```

Send the values along with the notification, as a JSON object:

```bash
curl -X POST -H "Content-Type: application/json" \
    -d '{"tag":"alerts", "body":"test message",
         "template": {"api_key": "your-secret-key"}}' \
    http://localhost:8000/notify/abc123
```

...or as one form field per name:

```bash
curl -X POST \
    -F "tag=alerts" \
    -F "body=test message" \
    -F "template[api_key]=your-secret-key" \
    http://localhost:8000/notify/abc123
```

Apprise uses the first value it finds: the one sent with the notification, then
the default in the `template:` section, then `APPRISE_TEMPLATE_<NAME>` from the
server's own environment. Environment values are never shown to a caller. A URL
still missing a value is skipped and the response reports `424` without saying
which name it was. The **Notifications** and **Review** tabs prompt for the
names a configuration needs, and `/json/urls/{KEY}` reports them to other
clients.

:warning: A variable placed in a URL can change any part of it, including its
host. A named YAML setting is safer when a less-trusted caller should control
only one option, which matters most for `public` and `locked` configurations.

Set `APPRISE_ALLOW_TEMPLATES=no` to switch the feature off; `${NAME}` is then
ordinary text.

For the full details -- where each value may be placed, what the API returns,
and how to fill in markers from your own client -- see
[appriseit.com](https://appriseit.com/server/usage/#supplying-template-values).

### Tagging

Tagging is one of the things that makes Apprise super handy and easy to use.  Not only can you group one or more notifications together (all sharing the same tag), but you can assign multiple tags to the same URL and trigger it through crafted and selected tag expressions.

|  Example              | Effect                         |
| --------------------- | ------------------------------ |
| TagA                  |  TagA
| TagA, TagB            |  TagA **OR** TagB
| TagA TagC, TagB       |  (TagA **AND** TagC) **OR** TagB
| TagB TagC             |  TagB **AND** TagC

```bash
# 'AND' Example
# Send notification(s) to a {KEY} defined as 'abc123'
# Notify the URLs associated with the 'devops' and 'after-hours' tag
# The 'space' acts as an 'AND' You can also use '+' character (in spot of the
# space to achieve the same results)
curl -X POST -d '{"tag":"devops after-hours", "body":"repo outage"}' \
    -H "Content-Type: application/json" \
    http://localhost:8000/notify/abc123


# 'OR' Example
# Send notification(s) to a {KEY} defined as 'def456'
# Notify the URLs associated with the 'dev' OR 'qa' tag
# The 'comma' acts as an 'OR'.  The whitespace around the comma is ignored (if
# defined) You can also use '+' character (in spot of the space to achieve the
# same results)
curl -X POST -d '{"tag":"dev, qa", "body":"bug #000123 is back :("}' \
    -H "Content-Type: application/json" \
    http://localhost:8000/notify/def456


# 'AND' and 'OR' Example
# Send notification(s) to a {KEY} defined as 'projectX'
# Notify the URLs associated with the 'leaders AND teamA' AND additionally
# the 'leaders AND teamB'.
curl -X POST -d '{"tag":"leaders teamA, leaders teamB", "body":"meeting now"}' \
    -H "Content-Type: application/json" \
    http://localhost:8000/notify/projectX
```

### Live Progress Streaming

Both notification endpoints can stream progress as each service is notified. Use `?stream=yes` or send `Accept: text/event-stream`.

Normal responses still wait for notification work to finish, but send retained
logs one entry at a time. This avoids rebuilding a large result in memory. Live
progress streaming sends logs while notification work is still running.

The response contains `log` events followed by one `result` event. An unexpected processing failure produces an `error` event instead. See the `StreamEvent` schema in `swagger.yaml` for the event fields.

#### Log Detail

Send `X-Apprise-Log-Level` to choose how much detail comes back (`trace`,
`debug`, `info`, `warning`, `error`, or `critical`). For saved configurations,
`debug` and `trace` require administrator privileges or `user` access. Calls
using `locked`, `public`, or `disabled` access are limited to `info`. Stateless
calls allow every level because the caller provides their own URLs.

Slow clients keep up to 2 MB in memory before using automatically cleaned temporary storage, which holds up to 256 MB by default. During normal operation, events remain ordered and are not omitted while the client stays connected.

If the storage limit is reached or temporary storage fails, notification delivery continues and the stream reports an `ERROR` log asking the caller to contact the server administrator. Later logs continue whenever space becomes available.

```bash
curl -N -X POST -d '{"tag":"devops", "body":"repo outage"}' \
    -H "Content-Type: application/json" \
    "http://localhost:8000/notify/abc123?stream=yes"
```

```text
event: log
data: {"level": "INFO", "asctime": "2025-01-01 12:00:00,000", "message": "Sent to Telegram", "service": "Telegram"}

event: result
data: {"status": "SUCCESS"}
```

### API Response Codes

| HTTP Code | Name                            | Effect |
| --------- | ------------------------------- | ------ |
| 200       | OK                              | The request succeeded. |
| 204       | No Content                      | A removal succeeded (`/del`, or `DELETE` on a reminder), or nothing was found to retrieve or remove (`/get`, `/cfg`, `/json/urls` or `/del`). The response has no body. |
| 302       | Found                           | The Web interface redirected the browser after a login, logout, or configuration selection. |
| 400       | Bad Request                     | The request contained an invalid key, payload, field, format, tag, or recursion header, or a stateless `/notify` had no valid URLs to send to. |
| 401       | Unauthorized                    | Required Basic Auth credentials were missing or invalid. |
| 403       | Forbidden                       | The server mode or caller's access level denied the operation. |
| 404       | Not Found                       | The route, requested configuration, or reminder does not exist, including a `/notify/{KEY}` with no saved configuration. Every `/reminder` route returns this when reminders are turned off. Strict mode returns this for unknown routes. |
| 405       | Method Not Allowed              | The route does not support the request method. See the response's `Allow` header. |
| 406       | Not Acceptable                  | A recursion limit or another server rule rejected the operation. |
| 409       | Conflict                        | A configuration move targeted an existing Config ID, or a configuration already has the most reminders allowed. |
| 413       | Content Too Large               | Nginx rejected a body larger than the route or server upload limit, or a reminder's attachments do not fit its configuration's quota or the server's attachment space. |
| 414       | URI Too Long                    | Nginx rejected a request target that was too long. |
| 417       | Expectation Failed              | The health check found a blocking configuration or permission problem. |
| 421       | Misdirected Request             | A Web interface page was requested while `APPRISE_API_ONLY=yes`. |
| 424       | Failed Dependency               | At least one notification failed, no requested tag matched, the configuration store could not complete a dependent operation, or an attachment preview (`/attach`) could not download the file. |
| 429       | Too Many Requests               | Nginx temporarily rate-limited the request. Packaged deployments return `Retry-After: 60`. |
| 431       | Request Header Fields Too Large | Django rejected a JSON payload or plain text message body above `APPRISE_UPLOAD_MAX_MEMORY_SIZE`. |
| 500       | Internal Server Error           | The server could not save or load data, or encountered an unexpected I/O error. |
| 502       | Bad Gateway                     | Nginx could not obtain a valid response from the application worker. |
| 503       | Service Unavailable             | The application worker is temporarily unavailable. |
| 504       | Gateway Timeout                 | The application worker did not respond before the proxy timeout. |


### API Notes

- `{KEY}` must be 1-128 alphanumeric characters in length. In addition to this, the underscore (`_`) and dash (`-`) are also accepted.
  - Consider using keys like `sha1`, `sha512`, `uuid`, etc to secure shared namespaces if you wish to open your platform to others. Or keep it simple in a controlled environment and just use the default string `apprise` as your key (and as illustrated in the examples above). You can override this default value by setting the `APPRISE_DEFAULT_CONFIG_ID`(see below).
- Specify the `Content-Type` of `application/json` to use the JSON support otherwise the default expected format is `application/x-www-form-urlencoded` (whether it is specified or not).
- Authentication is disabled by default. Set `APPRISE_AUTH_REQUIRED=yes` to enable it; see [Authentication](#authentication).
- There are no additional dependencies (such as database requirements, etc) should you choose to use the optional persistent store (mounted as `/config`).

### Environment Variables

The use of environment variables allow you to provide overrides to default settings.

| Variable             | Description |
|--------------------- | ----------- |
| `PUID` | The User ID you wish the Apprise services under the hood to run as when the container starts as root and no explicit `--user` / `user:` has been set. The default is `1000` if not otherwise specified.
| `PGID` | The Group ID used in the same scenario as `PUID`. If the container is started with an explicit `--user` or `user:`, that value takes precedence and `PUID` / `PGID` are not consulted for process privileges.
| `IPV4_ONLY` | Force an all IPv4 only environment (default supports both IPV4 and IPv6). If `IPV6_ONLY` is also set, this is treated as an invalid, ambiguous configuration and the startup script will exit with an error.
| `IPV6_ONLY` | Force an all IPv6 only environment (default supports both IPv4 and IPv6). If `IPV4_ONLY` is also set, this is treated as an invalid, ambiguous configuration and the startup script will exit with an error.
| `HTTP_PORT` | Force the default listening port to be something other than `8000` within the Docker container.
| `APPRISE_ALLOW_TEMPLATES` | Pass template support directly to Apprise. Defaults to `yes`, matching the CLI. Set it to `no` to ignore `template:` sections and `APPRISE_TEMPLATE_<NAME>`, leave `${NAME}` as ordinary text, and skip template-specific checks. Only the server operator controls this setting.
| `APPRISE_TEMPLATE_<NAME>` | Fills a `${NAME}` in saved YAML only when the notification supplies no value and the configuration has no default. Blank values are ignored. |
| `STRICT_MODE` | Applicable only to container deployments. Set this to `yes` to allow only known Apprise routes and add tighter authentication rate limits. Unknown routes return `404`, unsupported methods return `405`, and rate-limited requests return `429`, allowing reverse proxies and other security tooling to handle them reliably. The default is `no`.
| `APPRISE_CONNECTION_TIMEOUT` | How long the container waits for activity from a live notification stream, in seconds. Accepts `30` to `3600` and defaults to `600` (10 minutes). This does not limit the total notification time.
| `APPRISE_DEFAULT_THEME` | Can be set to `light`, `dark` or `auto`; it defaults to `auto` if not otherwise provided. `auto` follows the light or dark setting of the visitor's system. The values are case-insensitive, and `l`, `d` or `a` may be used as shorthand. The theme can be toggled from within the website as well.
| `APPRISE_DEFAULT_CONFIG_ID` | Defaults to `apprise`.   This is the presumed configuration ID you always default to when accessing the configuration manager via the website.
| `APPRISE_CONFIG_DIR` | Defines an (optional) persistent store location of all configuration files saved. By default:<br/> - Configuration is written to the `apprise_api/var/config` directory when just using the _Django_ `manage runserver` script. However for the path for the container is `/config`.
| `APPRISE_STORAGE_DIR` | Defines an (optional) persistent store location of all cache files saved. By default persistent storage is written into the `<APPRISE_CONFIG_DIR>/store`.
| `APPRISE_STORAGE_MODE` | Defines the storage mode to use.  If no `APPRISE_STORAGE_DIR` is identified, then this is set to `memory` in all circumtances regardless what it might otherwise be set to. The possible options are:<br/>📌 **auto**: This is also the default. Writes cache files on demand only. <br/>📌 **memory**: Persistent storage is disabled; local memory is used for simple internal references. This is effectively the behavior of Apprise of versions 1.8.1 and earlier.<br/>📌 **flush**: A bit more i/o intensive then `auto`.  Content is written to disk constantly if changed in anyway. This mode is still experimental.<br/>Values are case-insensitive; `a`, `m`, and `f` may be used as shorthand.
| `APPRISE_STORAGE_UID_LENGTH` | Defines the unique key lengths used to identify an Apprise URL.  By default this is set to `8`.  Value can not be set to a smaller value then `2` or larger then `64`.
| `APPRISE_STATELESS_STORAGE` | Allow stateless URLs (in addition to stateful) to also leverage persistent storage. This defaults to `no` and can however be set to `yes` by simply defining the global variable as such.
| `APPRISE_STORAGE_PRUNE_DAYS` | Age in days before `storeprune` removes persistent notification state. Defaults to `30`.
| `APPRISE_AUTH_PRUNE_SECONDS` | Age in seconds before `authprune` removes a lock that has no configuration. Defaults to `2592000` (30 days). Locks with configuration are retained.
| `APPRISE_PRUNE_INTERVAL_SECONDS` | How often the container prunes persistent state and unused authentication locks. Defaults to `86400` (daily).
| `APPRISE_PRUNE_TIMEOUT_SECONDS` | Maximum time allowed for each automatic prune run. Defaults to `28800` (8 hours) and is shortened automatically when it is not below the prune interval.
| `APPRISE_PRUNE_ENABLED` | Set to `no` to stop automatic pruning. Manual commands remain available. Defaults to `yes`.
| `APPRISE_REMINDER_ENABLED` | Set to `no` to turn off reminders (notifications saved now and sent later). Defaults to `yes`.
| `APPRISE_REMINDER_WORKERS` | The number of reminders that can be sent at the same time. Defaults to `4`.
| `APPRISE_REMINDER_GRACE` | How many seconds late a reminder may still be sent, for example after a restart. Older ones are skipped. Defaults to `3600` (1 hour).
| `APPRISE_REMINDER_URLS_MAX` | The most Apprise URLs one reminder can hold. `0` turns them off. Defaults to `100`.
| `APPRISE_REMINDER_MAX` | The most reminders a Config ID can have, for everyone but the administrator. Defaults to `100`.
| `APPRISE_REMINDER_USER_MIN_INTERVAL` | The fewest seconds apart anyone but the administrator may set a reminder to repeat. `0` or `1` sets no limit. Defaults to `60`.
| `APPRISE_REMINDER_ATTACH_QUOTA` | The most space, in MB, the attachments stored with a Config ID's reminders may take, for everyone but the administrator. `0` turns attachments off for reminders, web addresses included. Defaults to `50`.
| `APPRISE_REMINDER_STORE_MAX` | The most space, in MB, all stored reminder attachments on the server may take together, for everyone but the administrator. `0` sets no limit. Defaults to `1024`.
| `APPRISE_REMINDER_IDLE_DAYS` | Pause a Config ID's reminders after this many days without use. Defaults to `0` (never pause).
| `APPRISE_REMINDER_PRUNE_DAYS` | Days a finished reminder (nothing left to send) is kept before prune removes it. Defaults to `7`.
| `APPRISE_ATTACH_DIR` | The directory the uploaded attachments are placed in. By default:<br/> - Attachments are written to the `apprise_api/var/attach` directory when just using the _Django_ `manage runserver` script. However for the path for the container is `/attach`.
| `APPRISE_ATTACH_SIZE` | Over-ride the attachment size (defined in MB). By default it is set to `200` (Megabytes). You can set this up to a maximum value of `500` which is the restriction in place for NginX (internal hosting ervice) at this time.  If you set this to zero (`0`) then attachments will not be passed along even if provided.
| `APPRISE_UPLOAD_MAX_MEMORY_SIZE` | Over-ride the in-memory accepted payload size (defined in MB). By default it is set to `3` (Megabytes). There is no reason the HTTP payload (excluding attachments) should exceed this limit.  This value is only configurable for those who have edge cases where there are exceptions to this rule.
| `APPRISE_CONFIG_MAX_LENGTH` | Over-ride the maximum accepted configuration payload length (defined in KB). The value provided (in KB) is internally converted to bytes and can never exceed `APPRISE_UPLOAD_MAX_MEMORY_SIZE` (defined in MB). The default is `512` (KB).
| `APPRISE_STREAM_MEMORY_SIZE` | Memory used by each live stream before waiting logs move to disk, in MB. The same value limits memory used by completed result logs. The default is `2`. Set it to `0` to use disk immediately when disk storage is enabled.
| `APPRISE_STREAM_DISK_SIZE` | Temporary disk allowance for each live stream and, separately, each completed result, in MB. The default is `256`. Set it to `0` to disable temporary disk storage and keep result logs in memory. Live streams also remain in memory when the memory size is greater than `0`; when both sizes are `0`, live-stream backlog retention is disabled.
| `APPRISE_STREAM_WORKER_COUNT` | Maximum streamed notifications that can actively send at the same time. Additional streams wait according to `APPRISE_STREAM_QUEUE_SIZE`, then receive `503` when that queue is full. The default is `4` per application process and should suit most installations.
| `APPRISE_STREAM_QUEUE_SIZE` | Additional live streams that may remain connected while waiting or finishing their responses. Further streams receive `503` with a `Retry-After` header. The default is `8` per application process.
| `APPRISE_STATELESS_URLS` | For a non-persistent solution, you can take advantage of this global variable. Use this to define a default set of Apprise URLs to notify when using API calls to `/notify`.  If no `{KEY}` is defined when calling `/notify` then the URLs defined here are used instead. By default, nothing is defined for this variable.
| `APPRISE_STATEFUL_MODE` | This can be set to the following possible modes:<br/>📌 **hash**: This is also the default.  It stores the server configuration in a hash formatted that can be easily indexed and compressed.<br/>📌 **simple**: Configuration is written straight to disk using the `{KEY}.cfg` (if `TEXT` based) and `{KEY}.yml` (if `YAML` based).<br/>📌 **disabled**: Straight up deny any read/write queries to the servers stateful store.  Effectively turn off the Apprise Stateful feature completely.<br/>Values are case-insensitive.
| `APPRISE_STATELESS_MODE` | Controls stateless `/notify` calls:<br/>📌 **enabled**: Accept stateless notifications. This is the default.<br/>📌 **disabled**: Reject stateless notifications. If stateful mode is also disabled, `/status` reports `degraded`.
| `APPRISE_CONFIG_LOCK` | Hides configuration content and management from regular users. An authenticated administrator retains full access. Without authentication, management operations are denied. Stateful and stateless notifications continue to work normally, including optional stateful tag selection. Defaults to `no`.
| `APPRISE_AUTH_REQUIRED` | Enables built-in authentication when set to `yes`. Defaults to `no`. When disabled, `APPRISE_USER`, `APPRISE_PASSWORD`, and saved configuration logins are ignored. See [Authentication](#authentication).
| `APPRISE_USER` | Optional administrator username used only when `APPRISE_AUTH_REQUIRED=yes`. It requires `APPRISE_PASSWORD`; colons are not allowed.
| `APPRISE_PASSWORD` | Optional administrator password used only when `APPRISE_AUTH_REQUIRED=yes`. It may be used without a username. Leave it unset to run authentication without an administrator account.
| `APPRISE_BASIC_AUTH_REALM` | Label shown in Basic Auth prompts. Defaults to `Apprise`; use a different label for each instance sharing a host.
| `APPRISE_WEB_AUTH_SECRET` | Optional key used to sign browser logins and the Review page's test sends. When unset, a random key is created once and saved as `.web_auth_secret` in `APPRISE_CONFIG_DIR` while logins are required, or made at each start otherwise. Servers that share one `APPRISE_CONFIG_DIR` need the same value. Changing it signs users out without moving hash-mode configurations.
| `APPRISE_TRUSTED_ORIGINS` | Origins allowed to make browser writes, separated by commas. Use `scheme://host[:port]`, such as `https://apprise.example.com`. HTTPS deployments should set this because bundled nginx does not forward the original scheme ([issue #275](https://github.com/caronc/apprise-api/issues/275)).
| `APPRISE_ADMIN` | Shows the configuration list when `APPRISE_STATEFUL_MODE=simple`. Authentication permissions still decide who may use it. Defaults to `yes`; set it to `no` to hide the list.
| `APPRISE_INTERPRET_EMOJIS` | Override the Apprise `interpret-emojis` setting. This defaults to `none` (not set), but can be enforced to `no` or `yes`.
| `APPRISE_HTTP_REDIRECTS` | By default, Apprise follows HTTP 3xx redirects, matching the behaviour of the underlying requests library. Set to `no` to disable redirect following globally across all plugins without having to add `redirect=no` to every individual URL. Individual URLs can always override this with `?redirect=yes` or `?redirect=no` regardless of this setting. This defaults to `yes`.
| `APPRISE_DEFAULT_FORMAT` | Optional `text`, `html`, or `markdown` default for API requests that omit `format`. Blank, `null`, and explicit request values take priority. The Web UI starts with `TEXT` selected and always submits a choice, so this setting applies only to direct API calls.
| `APPRISE_ASSET_<NAME>` | Sets the [Apprise asset](https://appriseit.com/library/assets/) option named by `<NAME>` in lower case, such as `APPRISE_ASSET_APP_ID=Operations` for `app_id`. It wins over any other variable that sets the same option. An unknown option, or a value Apprise refuses, stops the server from starting.
| `APPRISE_DENY_SERVICES` | A comma separated set of entries identifying what plugins to deny access to. You only need to identify one schema entry associated with a plugin to in turn disable all of it.  Hence, if you wanted to disable the `glib` plugin, you do not need to additionally include `qt` as well since it's included as part of the (`dbus`) package; consequently specifying `qt` would in turn disable the `glib` module as well (another way to accomplish the same task).  To exclude/disable more the one upstream service, simply specify additional entries separated by a `,` (comma) or ` ` (space). The `APPRISE_DENY_SERVICES` entries are ignored if the `APPRISE_ALLOW_SERVICES` is identified. By default, this is initialized to `windows, dbus, gnome, macosx, syslog, cups, ipp` (blocking local actions from being issued inside of the docker container, and stopping callers from printing to printers on your network) An entry that is not a known schema (such as a typo) is ignored; a warning is logged once and the server keeps running.
| `APPRISE_ALLOW_SERVICES` | A comma separated set of entries identifying what plugins to allow access to. You may only use alpha-numeric characters as is the restriction of Apprise Schemas (schema://) anyway.  To exclusively include more the one upstream service, simply specify additional entries separated by a `,` (comma) or ` ` (space). The `APPRISE_DENY_SERVICES` entries are ignored if the `APPRISE_ALLOW_SERVICES` is identified. An entry that is not a known schema (such as a typo) is ignored; a warning is logged once and the server keeps running.
| `APPRISE_API_ONLY` | This option will disable the entire access to web administration interface and only the API will be available for use. By default, this option will be set to `no`, or you can omit this variable if you wish.
| `APPRISE_ALLOW_URLS` | The web addresses this server may download from: attachments, files a notification URL names (such as `template=`), and configuration `include` lines. Separate entries with commas or spaces; the wildcards `*` and `?` work. By default this is `*` (any address).
| `APPRISE_REJECT_URLS` | Web addresses this server never downloads from. It always wins over `APPRISE_ALLOW_URLS`. Separate entries with commas or spaces; the wildcards `*` and `?` work. By default this is `127.0.* localhost*`. Add the keyword `internal` to also refuse any address that resolves to a private network (loopback, LAN devices, cloud metadata); it is off by default because it also blocks your own LAN.
| `APPRISE_ATTACH_PREVIEW_INTERNAL` | Set to `yes` to let the attachment preview (`/attach`) download from local network addresses, such as a camera on your LAN. By default this is set to `no`.
| `APPRISE_ALLOW_PATHS` | The folders on this server whose files may be read by notification URLs (`template=`, `keyfile=`) and saved configuration `include` lines. Separate entries with commas. `*` allows every folder; wildcards such as `/home/*/apprise` (one folder) or `/home/**/apprise` (any depth) also work. Anyone who can send or save a notification URL can read the files in these folders, so only allow folders meant to be shared. By default this is empty (no local files).
| `APPRISE_REJECT_PATHS` | Folders inside the allowed ones whose files are still refused, or plain names (such as `.git` or `.config`) refused anywhere in a path. It always wins over `APPRISE_ALLOW_PATHS`. This server's own folders (`APPRISE_CONFIG_DIR`, `APPRISE_STORAGE_DIR` and `APPRISE_ATTACH_DIR`) are always refused as well. By default this is empty.
| `SECRET_KEY`       | A Django variable acting as a *salt* for most things that require security. This API uses it for the hash sequences when writing the configuration files to disk (`hash` mode only).
| `ALLOWED_HOSTS`    | A list of strings representing the host/domain names that this API can serve. This is a security measure to prevent HTTP Host header attacks, which are possible even under many seemingly-safe web server configurations. By default this is set to `*` allowing any host. Use space to delimit more than one host.
| `APPRISE_PLUGIN_PATHS` | Apprise supports the ability to define your own `schema://` definitions and load them.  To read more about how you can create your own customizations, check out [this link here](https://appriseit.com/library/extending/decorator/). You may define one or more paths (separated by comma `,`) here. By default the `apprise_api/var/plugin` directory is scanned (which does not include anything). Feel free to set this to an empty string to disable any custom plugin loading.
| `APPRISE_RECURSION_MAX` | This defines the number of times one Apprise Server can (recursively) call another.  This is to both support and mitigate abuse through [the `apprise://` schema](https://appriseit.com/services/apprise_api/) for those who choose to use it. When leveraged properly, you can increase this (recursion max) value and successfully load balance the handling of many notification requests through many additional Apprise Servers.  By default this value is set to `1` (one).
| `APPRISE_WEBHOOK_URL` | Define a Webhook that Apprise should `POST` results to upon each notification call made.  This must be in the format of an `http://` or `https://` URI.  By default no URL is specified and no webhook is actioned.
| `APPRISE_WORKER_COUNT` | Over-ride the number of workers to run.  by default this is calculated `(2 * CPUS_DETECTED) + 1` [as advised by Gunicorn's website](https://gunicorn.org/design/#how-many-workers). Hobby enthusiasts and/or users who are simply setting up Apprise to support their home (light-weight usage) may wish to set this value to `1` to limit the resources the Apprise Server prepares for itself.
| `APPRISE_WORKER_TIMEOUT` | Over-ride the worker timeout value (in seconds); by default this is `300` (5 min) which should be more than enough time to send all pending notifications.
| `APPRISE_BASE_URL`    | Those who are hosting the API behind a proxy that requires a subpath to gain access to this API should specify this path here as well.  By default this is not set at all.
| `LOG_LEVEL`    | Adjust the log level to the console. Possible values are `CRITICAL`, `ERROR`, `WARNING`, `INFO`, and `DEBUG`.
| `DEBUG`            | This defaults to `no` and can however be set to `yes` by simply defining the global variable as such.
| `TZ` | Sets the timezone for all log timestamps produced by both Nginx and the application. Both services run inside the same container and share this setting. Defaults to `Etc/UTC` if not specified. Any IANA timezone name is accepted (e.g. `America/New_York`, `Europe/London`) as `tzdata` is included in the container image. See the [list of tz database time zones](https://en.wikipedia.org/wiki/List_of_tz_database_time_zones) for valid values.


## Nginx Overrides

The 2 files you can override are:
1. `/etc/nginx/location-override.conf` which is included within all of the Apprise NginX `location` references.
1. `/etc/nginx/server-override.conf` which is included within the Apprise `server` reference.

### Authentication

#### Built-in Basic Auth
Apprise can protect its endpoints with HTTP Basic Auth. Enable it with `APPRISE_AUTH_REQUIRED=yes`. Unauthenticated requests receive `401` unless an administrator explicitly marks a Config ID as public for tagged notifications:
```bash
docker run --name apprise \
   -p 8000:8000 \
   -v /path/to/local/config:/config \
   -e APPRISE_AUTH_REQUIRED=yes \
   -e APPRISE_USER=foobar \
   -e APPRISE_PASSWORD=your-password-here \
   caronc/apprise:latest
```

| Mode | Settings | Description |
| --- | --- | --- |
| Disabled | `APPRISE_AUTH_REQUIRED=no` | Requests remain open. Administrator settings and saved configuration logins are ignored. |
| Administrator enabled | `APPRISE_AUTH_REQUIRED=yes` with `APPRISE_PASSWORD` | The administrator can access every key and manage configuration logins. `APPRISE_USER` is optional. |
| Administrator disabled | `APPRISE_AUTH_REQUIRED=yes` without `APPRISE_PASSWORD` | Only existing configuration logins can access their own keys. New logins cannot be created until an administrator password is configured. |

Global mode switches always win: no caller, including the administrator, can use stateful or stateless notifications when that mode is disabled. Administrator credentials bypass per-configuration access and `APPRISE_CONFIG_LOCK`, but never a disabled global mode.

`APPRISE_USER` without `APPRISE_PASSWORD` produces a warning and leaves the administrator account disabled. This is useful when each person should use only their assigned Config ID.

Set `APPRISE_BASIC_AUTH_REALM` to give each instance a recognizable label in login prompts. It defaults to `Apprise`.

Basic Auth does not encrypt credentials. Use HTTPS whenever the server is reachable outside a trusted network.

API clients send Basic Auth with every request. Recent successful per-configuration checks use a bounded five-minute memory cache, avoiding repeated password hashing without creating an API session or retaining credentials. Failed checks are remembered only within their current request.

Browser pages use a signed login so **Logout** can end the session. JSON and plain-text API calls cannot use this browser login.

Browser logins expire after 24 hours without activity, and each authenticated request renews that window. Changing `APPRISE_WEB_AUTH_SECRET` signs out every browser without changing hash-mode configuration paths.

After browser login, `/cfg/@` and `/auth/@` use the Config ID saved in the browser session. Existing keyed addresses remain supported for bookmarks, cookie-free clients, and API compatibility. Logout clears the remembered ID.

The Config ID field can open another configuration without exposing its ID in the address bar. Users must log in when the new ID has different credentials. Administrators can also choose or generate an ID from **New Configuration**.

#### Per-Configuration Access
Each Config ID has one access mode. The administrator can recover and manage every configuration.

| Access | Description |
| --- | --- |
| `user` | Requires its credentials. Tags are optional. The user may edit or clear their configuration. |
| `locked` | Requires its credentials plus a specific tag other than `all`. Content is hidden, but the user may change their password and move the Config ID. |
| `public` | Requires only the Config ID and a specific tag other than `all`. Content stays hidden. Saved credentials, if present, retain the `locked` user abilities. |
| `disabled` | Freezes configuration from use by others.  The administrator account can however still send notifications using this if they choose. |

Public access applies only to `POST /notify/{KEY}`. Health, configuration, listing, management, and stateless endpoints still require suitable credentials. Attachments remain available to public notification callers.

For stateless `POST /notify`, administrator credentials work without a Config ID. A configuration user must provide explicit `urls`, valid credentials, and the matching `X-Apprise-Config-ID`; the access mode must be `user`. Without `urls`, the v2 header form remains a stateful saved-configuration call. The other access modes are rejected for stateless destinations.

Configuration users use their credentials with their Config ID in the URL or `X-Apprise-Config-ID`. The header is required for their stateless calls. `user` and `locked` accounts may retrieve `/status` and `/details` this way; a disabled account cannot, and a public one cannot retrieve `/details`. Administrators may include a valid Config ID header for client convenience, but do not need one.

Open a configuration and select its lock icon or **Authentication**. Choose access, enter credentials when required, and select **Save**. Administrators can also use **Randomize**.

The Config ID and credentials are separate values. Share the Config ID and configured credentials with the user. A username is optional; saved passwords are not displayed again.

API clients manage access with `POST /auth/{KEY}`. Access defaults to `user` when omitted, or `locked` while `APPRISE_CONFIG_LOCK=yes`. An administrator may create `public` or `disabled` access without a username or password. Configuration users may change their own password, but must omit the administrator-only `access` field entirely.

Administrators may change or remove any login. Configuration users authenticate with their current login, repeat the saved username, and provide a new password. The browser asks for the new password twice.
```bash
# Set (or replace) a password just for this one configuration ID.
# The very first time requires the global credentials:
curl -X POST -H "Content-Type: application/json" \
   -u foobar:your-password-here \
   -d '{"access": "locked", "username": "alice", "password": "s3cret"}' \
   http://localhost:8000/auth/my-config-id

# Make tagged notifications public. Credentials are optional in this mode.
curl -X POST -H "Content-Type: application/json" \
   -u foobar:your-password-here \
   -d '{"access": "public"}' \
   http://localhost:8000/auth/my-public-config

# Public callers need the Config ID and a specific tag.
curl -X POST -d 'body=test message' -d 'tag=customers' \
   http://localhost:8000/notify/my-public-config

# Freeze this account while preserving its configuration and credentials.
curl -X POST -H "Content-Type: application/json" \
   -u foobar:your-password-here \
   -d '{"access": "disabled"}' \
   http://localhost:8000/auth/my-config-id

# Replace it with the key's current credentials:
curl -X POST -H "Content-Type: application/json" \
   -u alice:s3cret \
   -d '{"username": "alice", "password": "new-password"}' \
   http://localhost:8000/auth/my-config-id

# Remove it as the global administrator (the configuration is untouched):
curl -X DELETE -u foobar:your-password-here http://localhost:8000/auth/my-config-id
```
Other Config IDs are unaffected. Administrator credentials always take priority and bypass per-configuration tag restrictions.

Per-key locks are ignored while `APPRISE_AUTH_REQUIRED` is disabled, restoring the original open behavior. Their saved files remain in place and take effect again when authentication is enabled.

**Logout** ends the signed browser login. Credentials cached by a browser cannot silently restore it.

`APPRISE_CONFIG_LOCK` does not block setting, rotating, or removing per-key credentials.

Old locks without configuration are removed after `APPRISE_AUTH_PRUNE_SECONDS` (30 days by default). When a `user` clears their configuration, their credentials remain and this grace period restarts so they can save a replacement. Locks with configuration remain. See [Pruning](#pruning).

#### Moving a Configuration
`POST /move/{KEY}` moves a configuration, credentials, and access to a free Config ID. With the global `APPRISE_CONFIG_LOCK`, only an authenticated administrator may move or delete entries.

Configuration users may move only their own Config ID. Administrators may move any ID and may select a different source in the Web interface.
```bash
# Move 'my-config-id' to 'my-new-config-id' using that key's own credentials:
curl -X POST -H "Content-Type: application/json" \
   -u alice:s3cret \
   -d '{"to": "my-new-config-id"}' \
   http://localhost:8000/move/my-config-id

# The same, performed by a global administrator:
curl -X POST -H "Content-Type: application/json" \
   -u foobar:your-password-here \
   -d '{"to": "my-new-config-id"}' \
   http://localhost:8000/move/my-config-id
```

#### Reverse-proxy (NginX) Basic Auth
Under the hood, the Apprise container runs a small NginX instance.  It allows for you to inject your own configuration into it. One thing you may wish to add is basic authentication.

Below we create ourselves some nginx directives we'd like to apply to our Apprise Server:
```nginx
# Our override.conf file:
auth_basic            "Apprise Restricted Area";
auth_basic_user_file  /etc/nginx/.htpasswd;
```

Now let's set ourselves up with a simple password file (for more info on htpasswd files, see [here](https://docs.nginx.com/nginx/admin-guide/security-controls/configuring-http-basic-authentication/)
```bash
# Create ourselves a for our user 'foobar'; the below will prompt you for the pass
# you want to provide:
htpasswd -c apprise_api.htpasswd foobar

# Note: the -c above is only needed to create the database for the first time
```

Now we can create our docker container with this new authentication information:
```bash
# Pre-create the paths you will mount to
mkdir -p /path/to/local/{attach,config,plugin}

# Create our container containing Basic Auth:
docker run --name apprise \
   -p 8000:8000 \
   --user "$(id -u):$(id -g)" \
   -v /path/to/local/config:/config \
   -v /path/to/local/attach:/attach \
   -v /path/to/local/plugin:/plugin \
   -v ./override.conf:/etc/nginx/location-override.conf:ro \
   -v ./apprise_api.htpasswd:/etc/nginx/.htpasswd:ro \
   -e APPRISE_STATEFUL_MODE=simple \
   -e APPRISE_WORKER_COUNT=1 \
   -e APPRISE_DEFAULT_FORMAT=text \
   -e TZ=America/Toronto \
   -d caronc/apprise:latest
```

Visit http://localhost:8000 to see if things are working as expected. If you followed the example above, you should log in as the user `foobar` using the credentials you provided the account.

You can add further accounts to the existing database by omitting the `-c` switch:
```bash
# Add another account
htpasswd apprise_api.htpasswd user2
```

## Pruning
The packaged container runs one low-priority cleanup cycle each day. It covers the areas below and has a time limit:

| Area | What it prunes | Retention setting |
| ---- | -------------- | ----------------- |
| Persistent state | Apprise's notification-state storage (`APPRISE_STORAGE_DIR`). | `APPRISE_STORAGE_PRUNE_DAYS` (default `30` days) |
| Authentication | Per-key locks without configuration. | `APPRISE_AUTH_PRUNE_SECONDS` (default `2592000`, or 30 days) |
| Reminders | Finished reminders (nothing left to send), then stored attachments no reminder uses. | `APPRISE_REMINDER_PRUNE_DAYS` (default `7` days); attachments kept for 1 hour after upload |

`APPRISE_PRUNE_INTERVAL_SECONDS` controls the daily schedule. Set `APPRISE_PRUNE_ENABLED=no` to disable it, or use `APPRISE_PRUNE_TIMEOUT_SECONDS` to change the 8-hour time limit. Automatic runs are stopped when they exceed this limit, and Supervisor restarts the scheduler if it exits. The combined or individual commands may still run manually:
```bash
# From inside the running container:
docker exec -it apprise python manage.py prune
docker exec -it apprise python manage.py storeprune --days 30
docker exec -it apprise python manage.py authprune --seconds 2592000
```

## Kubernetes

### Example Kubernetes Deployment
Thanks to @steled, here is what a potential Kubernetes deployment configuration could also look like (note that this uses the legacy PGID and PUID global variables:
```yaml
apiVersion: v1
kind: Namespace
metadata:
  labels:
    name: apprise
  name: apprise
---
apiVersion: v1
kind: ConfigMap
metadata:
  labels:
    name: apprise
  name: apprise-api-override-conf-config
  namespace: apprise
data:
  location-override.conf: |
    auth_basic            "Apprise Restricted Area";
    auth_basic_user_file  /etc/nginx/.htpasswd;
---
apiVersion: v1
kind: Secret
metadata:
  labels:
    name: apprise
  name: apprise-api-htpasswd-secret
  namespace: apprise
data:
  .htpasswd: <base64_encoded> # add output of: htpasswd -c apprise_api.htpasswd <USERNAME> && cat apprise_api.htpasswd | base64
---
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  labels:
    name: apprise
  name: apprise-data
  namespace: apprise
spec:
  accessModes:
  - ReadWriteOnce
  resources:
    requests:
      storage: 1Gi
---
apiVersion: v1
kind: Service
metadata:
  labels:
    name: apprise
  name: apprise
  namespace: apprise
spec:
  ports:
  - name: http
    port: 80
    protocol: TCP
    targetPort: 8000
  selector:
    name: apprise
  type: ClusterIP
---
apiVersion: apps/v1
kind: Deployment
metadata:
  labels:
    name: apprise
  name: apprise
  namespace: apprise
spec:
  replicas: 1
  selector:
    matchLabels:
      name: apprise
  strategy:
    type: Recreate
  template:
    metadata:
      labels:
        name: apprise
    spec:
      containers:
        - env:
            - name: APPRISE_STATEFUL_MODE
              value: simple
            - name: PGID
              value: "1000"
            - name: PUID
              value: "1000"
            - name: TZ
              value: America/Toronto
          image: caronc/apprise:1.1
          name: apprise
          ports:
            - containerPort: 8000
              protocol: TCP
          resources:
            limits:
              cpu: "500m"
              memory: "512Mi"
            requests:
              cpu: "250m"
              memory: "128Mi"
          volumeMounts:
            - mountPath: /config
              name: apprise-data
            - mountPath: /plugin
              name: apprise-data
            - mountPath: /attach
              name: apprise-data
            # the following mountPath can be removed if not wanted/used
            - mountPath: /etc/nginx/.htpasswd
              name: apprise-api-htpasswd-secret-volume
              readOnly: true
              subPath: .htpasswd
            # the following mountPath can be removed if not wanted/used
            - mountPath: /etc/nginx/location-override.conf
              name: apprise-api-override-conf-config-volume
              readOnly: true
              subPath: location-override.conf
      restartPolicy: Always
      volumes:
        - name: apprise-data
          persistentVolumeClaim:
            claimName: apprise-data
        # the following volume can be removed if not wanted/used
        - name: apprise-api-htpasswd-secret-volume
          secret:
            secretName: apprise-api-htpasswd-secret
        # the following volume can be removed if not wanted/used
        - name: apprise-api-override-conf-config-volume
          configMap:
            name: apprise-api-override-conf-config
```

### Hardened Kubernetes Deployment (Rootless and Read Only)

For a more security conscious setup, you can run Apprise as a non-root
user with a read only root filesystem and explicit ephemeral volumes.

The following example assumes you already created persistent volume claims
for `/config`, `/plugin`, and `/attach`.

```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  labels:
    app: apprise
  name: apprise
  namespace: apprise
spec:
  replicas: 1
  selector:
    matchLabels:
      app: apprise
  template:
    metadata:
      labels:
        app: apprise
    spec:
      securityContext:
        runAsNonRoot: true
        runAsUser: 1000
        fsGroup: 1000
        readOnlyRootFilesystem: true
      containers:
        - name: apprise
          image: caronc/apprise:latest
          imagePullPolicy: IfNotPresent
          securityContext:
            allowPrivilegeEscalation: false
            capabilities:
              drop: ["ALL"]
          env:
            - name: APPRISE_STATEFUL_MODE
              value: simple
            - name: APPRISE_WORKER_COUNT
              value: "1"
            - name: TZ
              value: America/Toronto
          ports:
            - containerPort: 8000
              name: http
          volumeMounts:
            # Persistent data
            - name: config
              mountPath: /config
            - name: plugin
              mountPath: /plugin
            - name: attach
              mountPath: /attach

            # Ephemeral runtime and temp files
            - name: tmp
              mountPath: /tmp

      volumes:
        - name: config
          persistentVolumeClaim:
            claimName: apprise-config
        - name: plugin
          persistentVolumeClaim:
            claimName: apprise-plugin
        - name: attach
          persistentVolumeClaim:
            claimName: apprise-attach

        # The deployment mounts /tmp as an in-memory emptyDir, which is where nginx,
        # gunicorn, and supervisord store pids, sockets, and temporary files.
        # This is configured as an ephemeral volume, stored in memory.
        - name: tmp
          emptyDir:
            medium: Memory
```

## Development Environment
The following should get you a working development server to test with:

### Bare Metal
```bash
# Start the development server in debug mode:
tox -e runserver
# Then visit: http://localhost:8000/

# If you want to run on a different port:
tox -e runserver -- "localhost:8080"
# Then visit: http://localhost:8000/

# You can also bind it to all of your interfaces like so:
tox -e runserver -- "0.0.0.0:8080"
```

To test the server against a specific Apprise Core branch:

```bash
tox -e runserver -- --branch=1341-retries-and-priorities
```

The `--branch` option force-reinstalls Apprise from the named GitHub branch with
pip caching disabled. Running `tox -e runserver` without `--branch` switches the
environment back to the PyPI Apprise package when a branch build had previously
been installed.

### Docker Compose for Development
Running `docker compose up` in a fresh checkout will automatically apply `docker-compose.override.yml`.
This mounts the local source tree and static assets into the container so UI and template changes are
reflected immediately without rebuilding the image.
```bash
# Pre-create the paths you will mount to
mkdir -p attach config plugin
```

Then:
```bash
PUID=$(id -u) PGID=$(id -g) docker compose up
```

### Quality Assurance and Testing (via Tox)

The project uses `tox` to manage linting, testing, and formatting in a reproducible way.

```bash
# Run unit tests
tox -e test

# Test structure; calls ruff under the hood
tox -e lint
```

**Note**: You can combine environments, e.g.:
```bash
tox -e test,lint
```

Automatically format your code if possible to pass linting after changes:
```bash
tox -e format
```

### Manual Tools (optional)
The following also works assuming you have provided all development dependencies (`pip install .[dev]`)
```bash
# Run unit tests manually (if needed)
pytest apprise_api

# Lint code with Ruff
ruff check .

# Format code with Ruff
ruff format .
```

## Apprise Integration

First you'll need to have it installed:
```bash
# install apprise into your environment
pip install apprise
```

### Apprise CLI Pull Example

A scenario where you want to poll the API for your configuration:

```bash
# A simple example of the Apprise CLI
# pulling down previously stored configuration
apprise -vvv --body="test message" \
   --config=http://localhost:8000/get/{KEY}
```

You can also use the `import` parameter supported in Apprise configuration files. A locked server requires global administrator credentials:

```nginx
# Linux users can place this in ~/.apprise
# Windows users can place this info in %APPDATA%/Apprise/apprise

# Swap {KEY} with your apprise key you configured on your API
import http://localhost:8000/get/{KEY}
```

Now you'll just automatically source the configuration file without the need of the `--config` switch:

```bash
# Configuration is automatically loaded from our server.
apprise -vvv --body="my notification"
```

If you used tagging, then you can notify the specific service like so:

```bash
# Configuration is automatically loaded from our server.
apprise -vvv --tag=devops \
   --body="Tell James GitLab is down again."
```


If you're server has the `APPRISE_CONFIG_LOCK` set, you can still leverage [the `apprise://` plugin](https://appriseit.com/services/apprise_api/) to trigger our pre-saved notifications:
```bash
# Swap {KEY} with your apprise key you configured on your API
apprise -vvv --body="There are donut's in the front hall if anyone wants any" \
   apprise://localhost:8000/{KEY}
```

Alternatively we can set this up in a configuration file and even tie our local tags to our upstream ones like so:

```nginx
# Linux users can place this in ~/.apprise
# Windows users can place this info in %APPDATA%/Apprise/apprise

# Swap {KEY} with your apprise key you configured on your API
devteam=apprise://localhost:8000/{KEY}?tags=devteam

# the only catch is you need to map your tags on the local server to the tags
# you want to pass upstream to your Apprise Server using this method.
# In the above we tied the local keyword `devteam` to the apprise server using the tag `devteam`
```

We could trigger our notification to our devteam now like:

```bash
# Trigger our service:
apprise -vvv --tag=devteam \
    --body="Guys, don't forget about the audit tomorrow morning."
```

### AppriseConfig() Pull Example

Using the [Apprise Python library](https://github.com/caronc/apprise), you can easily access and load your saved configuration from this API in order to use for future notifications.

```python
import apprise

# Point our configuration to this API server:
config = apprise.AppriseConfig()

# A locked server requires global administrator credentials for this request.
# Other callers can use an apprise:// URL to send through the saved configuration.
config.add('http://localhost:8000/get/{KEY}')

# Create our Apprise Instance
a = apprise.Apprise()

# Store our new configuration
a.add(config)

# Send a test message
a.notify('test message')
```

## Third Party Webhook Support
It can be understandable that third party applications can't always publish the format expected by this API tool.  To work-around this, you can re-map the fields just before they're processed.  For example; consider that we expect the follow minimum payload items for a stateful notification:
```json
{
    "body": "Message body"
}
```

But what if your tool you're using is only capable of sending:
```json
{
   "subject": "My Title",
   "payload": "My Body"
}
```

We would want to map `subject` to `title` in this case and `payload` to `body`.  This can easily be done using the `:` (colon) argument when we prepare our payload:

```bash
# Note the keyword arguments prefixed with a `:` (colon).   These
# instruct the API to map the payload (which we may not have control over)
# to align with what Apprise expects.
#
# We also convert `subject` to `title` too:
curl -X POST \
    -F "subject=Mesage Title" \
    -F "payload=Message Body" \
    "http://localhost:8000/notify/{KEY}?:subject=title&:payload=body"

```

Here is the JSON Version and tests out the Stateless query (which requires at a minimum the `urls` and `body`:
```bash
# We also convert `subject` to `title` too:
curl -X POST -d '{"href": "mailto://user:pass@gmail.com", "subject":"My Title", "payload":"Body"}' \
    -H "Content-Type: application/json" \
    "http://localhost:8000/notify/{KEY}?:subject=title&:payload=body&:href=urls"
```

The colon `:` prefix is the switch that starts the re-mapping rule engine.  You can do 3 possible things with the rule engine:
1. `:existing_key=expected_key`: Rename an existing (expected) payload key to one Apprise expects
1. `:existing_key=`: By setting no value, the existing key is simply removed from the payload entirely
1. `:expected_key=A value to give it`: You can also fix an expected apprise key to a pre-generated string value.

### Nested / Subfield Mapping

If your third-party payload contains nested objects, use **dot-notation** on the source side to walk into them:

```bash
# Payload sent by the third-party tool:
# {
#   "event":     { "title": "CPU spike", "state": "critical" },
#   "component": { "name": "web-server-01" }
# }
#
# Map nested fields to the flat Apprise fields:
curl -X POST \
    -H "Content-Type: application/json" \
    -d '{"event":{"title":"CPU spike","state":"critical"},"component":{"name":"web-server-01"}}' \
    "http://localhost:8000/notify/{KEY}?:event.title=title&:event.state=type&:component.name=body"
```

If your payload contains **arrays**, use **bracket-notation** (`[N]`) to dereference an element by index. Dot-notation and bracket-notation can be freely combined:

```bash
# Payload from a forum / project-management webhook (e.g. Scoold / Para):
# {
#   "items": [ { "title": "New post", "objectURI": "https://example.com/q/1234" } ]
# }
curl -g -X POST \
    -H "Content-Type: application/json" \
    -d '{"items":[{"title":"New post","objectURI":"https://example.com/q/1234"}]}' \
    "http://localhost:8000/notify/{KEY}?:items[0].title=title&:items[0].objectURI=body"
```
## Metrics Collection & Analysis

Basic Prometheus support added through `/metrics` reference point.

## OpenAPI / Swagger Specification

This repository includes an OpenAPI 3 specification in `swagger.yaml` at the root
of the repository.

For local development you can bring up a standalone Swagger UI that reads the
checked-in spec file without changing how Apprise runs:

```bash
docker compose -f docker-compose.swagger.yml up -d
# Then browse to:
#   http://localhost:8001
```

# Want To Learn More?

If you're interested in reading more about this and other methods on how to customize your own notifications, please check out the following links:
* 🌎 [Server and Web Interface](https://appriseit.com/server/)
* 🛠️ [Development API](https://appriseit.com/library/)
* ⚙️ [Configuration File Help](https://appriseit.com/getting-started/configuration/)
* ⚡ [Create Your Own Custom Notifications](https://appriseit.com/library/extending/decorator/)
* 📣 [Using the CLI](https://appriseit.com/cli/)
* 📖 [Apprise Documentation Source](https://github.com/caronc/apprise-docs/)
* 🔧 [Troubleshooting](https://appriseit.com/qa/)
* 🎉 [Showcase](https://appriseit.com/contributing/showcase/)

Want to help make Apprise better?
* 💡 [Contribute to the Apprise Code Base](https://appriseit.com/contributing/)
* ❤️ [Sponsorship and Donations](https://appriseit.com/contributing/sponsors/)
