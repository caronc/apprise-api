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
"""Test the Basic Auth presentation shown in the web interface."""

import base64
from contextlib import suppress
import os
import re
import shutil
from unittest.mock import patch

from django.test import SimpleTestCase
from django.test.utils import override_settings

from ..auth import Authentication
from ..utils import ConfigCache


def _basic(user, password):
    return "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()


_MASTER_TOKEN = base64.b64encode(b"master:pass").decode()
_MASTER = {"authorization": _basic("master", "pass")}
_SHARED = {"authorization": _basic("alice", "secret")}
_BROWSER = {"accept": "text/html,application/xhtml+xml"}


class AuthGuiTests(SimpleTestCase):
    """Exercise auth state, permissions, and rendered controls together."""

    key = "auth_gui_key"

    def tearDown(self):
        path, filename = ConfigCache.auth_path(self.key)
        with suppress(OSError):
            os.chmod(os.path.join(path, filename), 0o600)
        ConfigCache.clear(self.key)
        ConfigCache.clear_auth(self.key)

    def test_disabled_mode_ignores_a_stale_lock(self):
        """Turning global auth off restores the original open GUI."""
        ConfigCache.set_auth(self.key, "alice", "secret")
        self.assertEqual(Authentication.config_state(self.key).mode, Authentication.MODE_DISABLED)

        response = self.client.get("/cfg/{}".format(self.key))
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertNotIn('id="cfg-auth"', content)
        self.assertNotIn("config-auth-link", content)
        self.assertIn("config-auth-status is-disabled", content)
        self.assertIn('data-auth-state="off"', content)
        self.assertIn("No Authorization", content)
        self.assertIn("No authorization is required", content)
        self.assertIn('viewBox="0 0 512 512"', content)
        self.assertNotIn("auth-divider", content)

        auth_page = self.client.get("/auth/", headers=_BROWSER)
        self.assertEqual(auth_page.status_code, 200)
        auth_content = auth_page.content.decode()
        self.assertIn("auth-disabled-card", auth_content)
        self.assertIn("Authentication Not Required", auth_content)
        self.assertIn(
            "No authentication is required for this hosted version of Apprise.",
            auth_content,
        )
        self.assertNotIn('id="cfg-auth"', auth_content)

    def test_current_alias_requires_browser_state(self):
        """The private aliases never guess a key when browser state is absent."""
        self.assertEqual(self.client.get("/cfg/@", headers=_BROWSER).status_code, 400)
        self.client.cookies.clear()
        self.assertEqual(self.client.get("/cfg/@", headers={"accept": "application/json"}).status_code, 400)
        self.client.cookies.clear()
        self.assertEqual(self.client.post("/cfg/@", headers={"accept": "application/json"}).status_code, 400)
        self.client.cookies.clear()
        self.assertEqual(self.client.get("/auth/@", headers=_BROWSER).status_code, 400)
        self.client.cookies.clear()
        self.assertEqual(self.client.post("/auth/@").status_code, 400)
        self.client.cookies.clear()
        self.assertEqual(self.client.delete("/auth/@").status_code, 400)

    @override_settings(
        APPRISE_AUTH_REQUIRED=True,
        APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN,
        APPRISE_USER="master",
        APPRISE_STATEFUL_MODE="simple",
    )
    def test_access_help_explains_who_manages_reminders(self):
        """The access modes help says who manages reminders, only while reminders are on."""
        with override_settings(APPRISE_REMINDER_ENABLED=True):
            content = self.client.get("/auth/{}".format(self.key), headers=_MASTER).content.decode()
        self.assertIn("Its user also manages the reminders.", content)
        self.assertEqual(content.count("Only an administrator manages reminders, and they still run."), 2)
        self.assertIn("Its reminders are kept, but none run or can be changed.", content)

        with override_settings(APPRISE_REMINDER_ENABLED=False):
            content = self.client.get("/auth/{}".format(self.key), headers=_MASTER).content.decode()
        self.assertIn("Only an administrator may use it. The configuration and login are kept.", content)
        self.assertNotIn("manages reminders", content)
        self.assertNotIn("Its reminders are kept", content)

    @override_settings(
        APPRISE_AUTH_REQUIRED=True,
        APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN,
        APPRISE_USER="master",
    )
    def test_master_sees_auth_editor_and_generator(self):
        """The administrator can create the key's first shared login."""
        self.assertEqual(Authentication.config_state(self.key).mode, Authentication.MODE_GLOBAL)
        response = self.client.get("/auth/{}".format(self.key), headers=_MASTER)

        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn("Configuration Access & Management", content)
        self.assertIn("Manage this configuration's login, permissions, and tools.", content)
        self.assertIn("auth-card-grid is-admin", content)
        self.assertIn("auth-credentials-card", content)
        self.assertIn("auth-lock-card-icon", content)
        # Once a login exists, the heading follows the access mode being chosen
        self.assertIn("function authUpdateIndicators(state, scope) {", content)
        self.assertIn("authUpdateIndicators(authAccess.value, document.querySelector('.auth-credentials-card", content)
        self.assertIn("Configuration Login", content)
        self.assertIn("Set the login and permissions for this Config ID.", content)
        # Login, Move, and the Reminder Limits card that waits hidden until a login is saved
        self.assertEqual(content.count('class="auth-content-panel"'), 3)
        # On a phone, one header button opens the menu and turns into its close button
        self.assertIn('id="mobile-menu-open"', content)
        self.assertIn('class="mobile-menu-toggle"', content)
        self.assertIn('data-close-label="Close"', content)
        self.assertIn('id="site-side-menu"', content)
        self.assertNotIn('id="mobile-menu-close"', content)
        self.assertNotIn("mobile-menu-tab", content)
        self.assertNotIn("mobile-menu-backdrop", content)
        self.assertIn('<span class="mobile-menu-icon-open" aria-hidden="true">', content)
        self.assertIn('<span class="mobile-menu-icon-close" aria-hidden="true">', content)
        # The API health stays in the header; the other controls sit at the bottom of the menu
        self.assertIn('<ul class="mobile-menu-footer" role="none">', content)
        self.assertIn("if (!item.classList.contains('auth-health-nav')) footer.appendChild(item);", content)
        # A wider screen puts every control back in the header, in the same order
        self.assertIn("items.forEach(function(item) { actions.appendChild(item); });", content)
        self.assertIn("home.parent.insertBefore(home.node, home.next);", content)
        # Popups, dialogs and the menu all close with the same X
        self.assertIn('<template id="close-icon-template">', content)
        self.assertIn("closeButtonHtml: document.querySelector('#close-icon-template').innerHTML.trim(),", content)
        self.assertNotIn('<path d="M18 6 6 18"></path>', content)
        # The page behind the open menu can't be reached with Tab
        self.assertIn("behind.forEach(function(element) { element.inert = active; });", content)
        self.assertIn("window.appriseCloseMobileMenu = function()", content)
        self.assertIn("!isToast && typeof window.appriseCloseMobileMenu", content)
        self.assertIn("config-auth-status is-unassigned", content)
        self.assertLess(content.index("config-auth-status"), content.index("config-id-label"))
        self.assertIn('class="config-id-input"', content)
        self.assertIn('data-current-config-id="auth_gui_key"', content)
        self.assertIn('value="auth_current"', content)
        self.assertIn('data-explicit-config-base="/auth/"', content)
        self.assertIn('class="btn-flat btn-icon btn-small config-id-apply"', content)
        self.assertIn('class="btn-flat btn-icon btn-small config-id-revert"', content)
        self.assertIn('id="config-id-mismatch-notice"', content)
        self.assertIn('class="config-id-mismatch-icon"', content)
        self.assertIn("Changed Config ID Not Applied", content)
        self.assertIn("not the configuration currently being managed", content)
        self.assertIn("data-config-id-notice-apply", content)
        self.assertIn("data-config-id-notice-revert", content)
        self.assertIn("data-value-toggle", content)
        self.assertIn('data-config-id-copy="auth_gui_key"', content)
        # The tools to fill in and reset the login sit in the login card itself
        self.assertIn('id="auth-generate"', content)
        self.assertNotIn("auth-tools-card", content)
        self.assertIn("Generate New Credentials", content)
        # Starts closed so the randomize button is not clicked by accident
        self.assertIn('<details class="auth-generate">', content)
        # The dice is a full button, and the instructions show it as the one to press
        dice = r'id="auth-generate"\s+class="btn btn-icon btn-secondary waves-effect waves-light auth-randomize-button"'
        self.assertRegex(content, dice)
        self.assertIn('Choose what to generate, then press <span class="auth-generate-dice" role="img"', content)
        self.assertIn("dice.append(generateButton.querySelector('svg').cloneNode(true));", content)
        self.assertIn('class="btn btn-danger waves-effect waves-light auth-remove-button"', content)
        self.assertIn('id="auth-mode-status"', content)
        self.assertIn('class="auth-mode-status is-admin"', content)
        # Shown as a card on the right of the heading, with a title and a user icon
        self.assertLess(content.index("page-section-heading__actions"), content.index('id="auth-mode-status"'))
        self.assertIn("Your Access Level", content)
        self.assertIn('class="auth-mode-status__icon"', content)
        self.assertIn("auth-state-admin", content)
        self.assertIn("Administrator", content)
        self.assertIn("no configuration login is assigned", content)
        self.assertIn("window.appriseSetTooltip", content)
        self.assertIn("tooltipObserver", content)
        self.assertNotIn("Global Login Only", content)
        self.assertNotIn("Global administrator credentials can always access", content)
        self.assertNotIn("The saved password is never displayed", content)
        self.assertIn('id="auth-generate"', content)
        self.assertIn('id="auth-generate-user"', content)
        self.assertIn('id="auth-generate-password"', content)
        # Both fields to randomize start out picked
        options = content[content.index('class="auth-randomize-options"') :]
        self.assertEqual(options[: options.index("</div>")].count('aria-pressed="true"'), 2)
        self.assertIn(">Username</button>", content)
        self.assertIn('title="Randomize the Selected Fields"', content)
        self.assertIn("Reset User Access", content)
        self.assertIn("Reset Configuration", content)
        self.assertIn("Reset Access and Configuration", content)
        self.assertIn('id="swal-reset-config-id"', content)
        self.assertIn("authDeleteConfigUrl", content)
        self.assertIn('name="username"', content)
        self.assertIn('autocomplete="off"', content)
        self.assertEqual(content.count('data-1p-ignore="true"'), 2)
        self.assertEqual(content.count('data-bwignore="true"'), 2)
        self.assertEqual(content.count('data-lpignore="true"'), 2)
        self.assertIn('autocomplete="new-password"', content)
        self.assertNotIn('name="password_confirm"', content)
        self.assertNotIn('value="master"', content)
        self.assertIn("Open Authentication Settings", content)
        self.assertNotIn("is-master", content)
        self.assertIn('id="cfg-gen"', content)
        self.assertIn("auth-divider", content)
        self.assertIn("abstract-user-cutout", content)
        self.assertLess(content.index("API HEALTH"), content.index('id="theme-toggle"'))
        self.assertLess(content.index('id="theme-toggle"'), content.index("auth-divider"))
        self.assertLess(content.index("auth-divider"), content.index("auth-account"))
        self.assertLess(content.index("auth-account"), content.index("auth-logout-form"))
        self.assertIn('href="/auth/auth_gui_key"', content)
        self.assertIn('action="/logout"', content)
        self.assertIn('data-tooltip="Logout"', content)
        self.assertIn('data-position="left"\n                            data-tooltip="Logout"', content)
        self.assertIn("auth-logout-icon", content)
        self.assertIn("logout-confirm-icon", content)
        self.assertIn("Are you sure you wish to log out?", content)
        self.assertNotIn("Abstract user", content)
        # The page-wide select setup in base.html builds this menu too.
        self.assertNotIn("appriseSelect(authAccess);", content)
        self.assertIn("document.querySelectorAll('select:not(.browser-default)').forEach(appriseSelect);", content)
        # Form fields and confirmation dialogs share the same reveal control.
        self.assertEqual(content.count('class="btn-flat btn-icon value-visibility-toggle"'), 6)
        self.assertEqual(
            content.count('class="btn-flat btn-icon value-visibility-toggle"\n        tabindex="-1"'),
            3,
        )
        self.assertEqual(
            content.count('class="btn-flat btn-icon value-visibility-toggle"\n                      tabindex="-1"'),
            3,
        )
        self.assertIn(">visibility_off</i>", content)
        self.assertIn(
            "toggle.querySelector('i').textContent = show ? 'visibility' : 'visibility_off';",
            content,
        )
        self.assertIn(
            "toggle.querySelector('i').textContent = show ? 'visibility' : 'visibility_off';",
            content,
        )
        # Config IDs are text fields drawn as dots, so password managers leave them alone
        self.assertIn('type="text" name="from"', content)
        self.assertIn('type="text" name="to"', content)
        self.assertNotRegex(content, r'id="(page-config-id|swal-reset-config-id)"[^>]*type="password"')
        self.assertRegex(
            content, r'<input id="page-config-id"\s+class="config-id-input"\s+type="text"\s+data-concealed-text="true"'
        )
        self.assertIn(
            '<input id="swal-reset-config-id" type="text" data-concealed-text="true" spellcheck="false"'
            ' autocapitalize="none" readonly>',
            content,
        )
        self.assertEqual(content.count('data-show-label="Show Config ID"'), 5)
        self.assertIn("Move Configuration?", content)
        self.assertIn("Confirm that you want to move this configuration:", content)
        self.assertIn('id="swal-move-from-config-id"', content)
        self.assertIn('id="swal-move-to-config-id"', content)
        self.assertIn("if (!confirmation.isConfirmed)", content)
        self.assertIn('id="move-randomize-destination"', content)
        self.assertIn("moveToConfigId.value = appriseRandomConfigId()", content)
        self.assertIn("optionSelected(generateUser)", content)
        self.assertIn("optionSelected(generatePassword)", content)
        self.assertIn('name="access"', content)
        self.assertIn('class="auth-access-label"', content)
        self.assertIn('class="auth-access-control-row"', content)
        self.assertIn('class="btn-flat btn-icon btn-secondary auth-access-help"', content)
        access_help_start = content.index('id="auth-access-help"')
        self.assertIn('tabindex="-1"', content[access_help_start : access_help_start + 500])
        self.assertIn('class="auth-save-result"', content)
        self.assertIn('class="btn-flat btn-icon btn-secondary auth-save-copy"', content)
        # Copying credentials includes everything needed to reach the
        # configuration, the Config ID included.
        self.assertIn("'USERNAME=' + savedUsername", content)
        self.assertIn("+ '\\nPASSWORD=' + savedPassword", content)
        self.assertIn("+ '\\nCONFIG_ID=' + authConfigId", content)
        self.assertIn("Copy Username, Password, and Config ID to Clipboard", content)
        self.assertIn("Username, password, and Config ID copied to clipboard", content)
        self.assertIn(">User</option>", content)
        self.assertIn(">Locked</option>", content)
        self.assertIn(">Public</option>", content)
        self.assertIn(">Disabled</option>", content)
        self.assertNotIn("Administrator Only", content)
        self.assertIn('value="locked"', content)
        self.assertIn('value="public"', content)
        self.assertIn("setOptionSelected(other, true)", content)
        self.assertIn("(authCurrentPassword || authUsername || authPassword).focus()", content)
        self.assertIn("const requiredFields = [authCurrentPassword, authPasswordConfirm]", content)
        self.assertNotIn("Enter a password before saving.", content)
        self.assertIn("novalidate", content)
        self.assertIn("authUsername.value = '';", content)
        self.assertIn('id="auth-form-error"', content)
        self.assertIn("authShowError", content)

    @override_settings(
        APPRISE_AUTH_REQUIRED=True,
        APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN,
        APPRISE_USER="master",
        APPRISE_ADMIN=True,
        APPRISE_STATEFUL_MODE="simple",
    )
    def test_master_login_wins_when_shared_lock_exists(self):
        """Master credentials retain full access when the key has a lock."""
        ConfigCache.set_auth(self.key, "alice", "secret")

        response = self.client.get("/cfg/{}".format(self.key), headers=_MASTER)
        config_list = self.client.get("/cfg", headers=_MASTER)

        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertNotIn("is-master", content)
        self.assertIn('auth-account-name">master</span>', content)
        self.assertIn("Save Configuration", content)
        self.assertNotIn("Global administrator credentials are required to save", content)
        self.assertEqual(config_list.status_code, 200)
        list_content = config_list.content.decode()
        self.assertIn("hideMode ? 'visibility' : 'visibility_off'", list_content)
        self.assertEqual(
            list_content.count('class="btn-flat btn-icon value-visibility-toggle"\n                    tabindex="-1"'),
            2,
        )
        # One list-wide toggle and both move fields use Config-ID labels.
        self.assertEqual(list_content.count('data-show-label="Show Config ID"'), 3)
        self.assertEqual(list_content.count('data-hide-label="Hide Config ID"'), 3)

    @override_settings(
        APPRISE_AUTH_REQUIRED=True,
        APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN,
        APPRISE_USER="master",
    )
    def test_master_switches_to_locked_key_and_saves(self):
        """Selecting a locked Config ID never reduces administrator access."""
        ConfigCache.set_auth(self.key, "alice", "secret")
        login = self.client.post(
            "/login",
            {"username": "master", "password": "pass"},
            headers=_BROWSER,
        )
        self.assertEqual(login.status_code, 302)

        switched = self.client.post(
            "/cfg/@",
            {"key": self.key},
            headers=_BROWSER,
        )
        self.assertEqual(switched.status_code, 302)
        self.assertEqual(switched.url, "/cfg/@")
        self.assertIn(Authentication.WEB_COOKIE, self.client.cookies)
        self.assertNotEqual(self.client.cookies[Authentication.WEB_COOKIE]["max-age"], 0)

        page = self.client.get("/cfg/@", headers=_BROWSER)
        self.assertEqual(page.status_code, 200)
        self.assertIn("Save Configuration", page.content.decode())
        self.assertNotIn(
            "Global administrator credentials are required to save",
            page.content.decode(),
        )

        saved = self.client.post(
            "/add/{}".format(self.key),
            {"urls": "json://localhost"},
            headers={"accept": "application/json", Authentication.WEB_HEADER: "1"},
        )
        self.assertEqual(saved.status_code, 200)
        self.assertTrue(ConfigCache.get(self.key)[0].startswith("json://localhost/"))

    @override_settings(
        APPRISE_AUTH_REQUIRED=True,
        APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN,
        APPRISE_USER="master",
    )
    def test_shared_user_sees_saved_username(self):
        """A key user sees their username but never the saved password."""
        ConfigCache.set_auth(self.key, "alice", "secret")
        self.assertEqual(Authentication.config_state(self.key).mode, Authentication.MODE_ASSIGNED)

        response = self.client.get("/auth/{}".format(self.key), headers=_SHARED)
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn('value="alice"', content)
        self.assertIn('class="auth-mode-status is-user">', content)
        self.assertIn("<strong>User</strong>", content)
        self.assertIn("auth-card-grid is-user", content)
        self.assertIn("auth-credentials-card", content)
        self.assertNotIn('id="auth-generate"', content)
        self.assertNotIn('id="auth-remove"', content)
        self.assertIn("User Profile", content)
        self.assertIn("Updates to account information are made here.", content)
        self.assertIn("Update Credentials", content)
        self.assertIn("config-auth-status is-assigned", content)
        self.assertIn("User", content)
        self.assertNotIn('name="access"', content)
        self.assertNotIn('id="auth-access-help"', content)
        self.assertIn("if (authIsAdmin && authAccess)", content)
        self.assertIn("readonly", content)
        self.assertIn('name="current_password"', content)
        self.assertIn("auth-password-fields", content)
        self.assertIn("Current Password", content)
        self.assertIn("New Password", content)
        self.assertIn("Confirm New Password", content)
        self.assertIn('name="password_confirm"', content)
        self.assertEqual(content.count('data-1p-ignore="true"'), 4)
        self.assertEqual(content.count('data-bwignore="true"'), 4)
        self.assertEqual(content.count('data-lpignore="true"'), 4)
        self.assertEqual(content.count('class="btn-flat btn-icon value-visibility-toggle"'), 8)
        self.assertNotIn('id="auth-generate"', content)
        self.assertNotIn('id="auth-remove"', content)
        self.assertNotIn("secret", content)
        self.assertIn("Open Authentication Settings", content)
        self.assertNotIn("is-master", content)
        self.assertNotIn('id="cfg-gen"', content)

    @override_settings(APPRISE_AUTH_REQUIRED=True, APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN, APPRISE_USER="master")
    def test_password_only_user_does_not_see_username(self):
        """A password-only configuration login shows only password fields."""
        ConfigCache.set_auth(self.key, "", "secret")
        response = self.client.get(
            "/auth/{}".format(self.key),
            headers={"authorization": _basic("", "secret")},
        )

        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertNotIn('name="username"', content)
        self.assertIn('name="current_password"', content)
        self.assertIn('name="password"', content)
        self.assertIn('name="password_confirm"', content)
        self.assertIn("username: authUsername ? authUsername.value : ''", content)
        self.assertEqual(content.count('class="btn-flat btn-icon value-visibility-toggle"'), 8)
        self.assertNotIn("auth-account", content)
        self.assertIn('class="auth-session-nav">', content)
        self.assertIn("auth-logout-link", content)

    @override_settings(
        APPRISE_AUTH_REQUIRED=True,
        APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN,
        APPRISE_USER="master",
    )
    def test_json_state_uses_accept_header(self):
        """The GET endpoint keeps the API and HTML representations aligned."""
        ConfigCache.set_auth(self.key, "alice", "secret")
        response = self.client.get(
            "/auth/{}".format(self.key),
            headers={**_SHARED, "accept": "application/json"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {
                "mode": Authentication.MODE_ASSIGNED,
                "access": Authentication.ACCESS_USER,
                "username": "alice",
            },
        )

    @override_settings(
        APPRISE_AUTH_REQUIRED=True,
        APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN,
        APPRISE_USER="master",
    )
    def test_admin_auth_page_shows_each_access_indicator(self):
        """The administrator sees the saved access state in the shared indicator."""
        for access in Authentication.ACCESS_CHOICES:
            with self.subTest(access=access):
                ConfigCache.set_auth(self.key, "alice", "secret", access=access)
                response = self.client.get("/auth/{}".format(self.key), headers=_MASTER)
                self.assertEqual(response.status_code, 200)
                self.assertIn('data-auth-state="{}"'.format(access), response.content.decode())

    @override_settings(
        APPRISE_AUTH_REQUIRED=True,
        APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN,
        APPRISE_USER="master",
        APPRISE_ADMIN=True,
        APPRISE_STATEFUL_MODE="simple",
    )
    def test_shared_gui_hides_admin_controls_and_masks_examples(self):
        """Per-key access shows only key-scoped controls and safe examples."""
        ConfigCache.set_auth(self.key, "alice", "secret")
        response = self.client.get("/cfg/{}".format(self.key), headers=_SHARED)

        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn('id="cfg-auth"', content)
        self.assertNotIn('id="cfg-list"', content)
        self.assertIn("config-auth-link", content)
        self.assertIn("-u &quot;alice:****&quot;", content)
        self.assertIn("if (copyText.includes('****'))", content)
        self.assertIn("snippet-password-warning", content)
        self.assertIn("Replace **** with your password before using this example.", content)
        self.assertNotIn("secret", content)

    @override_settings(
        APPRISE_AUTH_REQUIRED=True,
        APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN,
        APPRISE_USER="master",
    )
    def test_locked_shared_gui_hides_configuration_save(self):
        """Only effective user access presents the configuration editor."""
        ConfigCache.set_auth(
            self.key,
            "alice",
            "secret",
            access=Authentication.ACCESS_LOCK,
        )

        response = self.client.get("/cfg/{}".format(self.key), headers=_SHARED)

        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn("Your Configuration Is Locked", content)
        self.assertNotIn('id="addconfig"', content)
        self.assertNotIn("Save Configuration", content)

    @override_settings(
        APPRISE_AUTH_REQUIRED=True,
        APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN,
        APPRISE_USER="master",
        APPRISE_ADMIN=True,
        APPRISE_STATEFUL_MODE="simple",
    )
    def test_shared_login_cannot_list_configuration_ids(self):
        """A key login cannot open the administrator's configuration list."""
        ConfigCache.set_auth(self.key, "alice", "secret")

        browser = self.client.get("/cfg", headers={**_SHARED, "accept": "text/html"})
        api = self.client.get("/cfg", headers={**_SHARED, "accept": "application/json"})

        self.assertEqual(browser.status_code, 302)
        self.assertTrue(browser.url.startswith("/login?"))
        self.assertNotIn(self.key, browser.content.decode())
        self.assertEqual(api.status_code, 401)
        self.assertNotIn(self.key, api.content.decode())

    @override_settings(APPRISE_AUTH_REQUIRED=True, APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN, APPRISE_USER="master")
    def test_lock_file_retains_username_and_access(self):
        """Saved records retain the username and debut access mode."""
        self.assertTrue(ConfigCache.set_auth(self.key, "alice", "secret"))
        self.assertEqual(ConfigCache.get_auth_record(self.key).username, "alice")
        self.assertTrue(ConfigCache.verify_auth(self.key, "alice", "secret"))
        record = ConfigCache.get_auth_record(self.key)
        self.assertEqual(record.access, Authentication.ACCESS_USER)

    @override_settings(
        APPRISE_API_ONLY=True,
        APPRISE_AUTH_REQUIRED=True,
        APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN,
        APPRISE_USER="master",
    )
    def test_api_only_hides_auth_page(self):
        """API-only mode keeps the HTML authentication page unavailable."""
        response = self.client.get("/auth/{}".format(self.key), headers=_MASTER)
        self.assertEqual(response.status_code, 421)

    @override_settings(APPRISE_AUTH_REQUIRED=True, APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN, APPRISE_USER="master")
    def test_browser_denials_use_login_page(self):
        """Browser requests use the login form without a Basic challenge."""
        response = self.client.get("/auth/{}".format(self.key), headers=_BROWSER)
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.url.startswith("/login?"))
        self.assertNotIn("WWW-Authenticate", response)

    @override_settings(APPRISE_AUTH_REQUIRED=True, APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN, APPRISE_USER="master")
    def test_login_form_validation(self):
        """The browser form rejects invalid fields without a Basic challenge."""
        page = self.client.get("/login", headers=_BROWSER)
        self.assertEqual(page.status_code, 200)
        # An empty field shows its label inside it, as a placeholder would.
        self.assertEqual(page.content.decode().count('placeholder=" "'), 3)
        self.assertIn('<span class="browser-login-submit-icon" aria-hidden="true">', page.content.decode())
        self.assertEqual(page.cookies[Authentication.WEB_COOKIE]["max-age"], 0)
        self.assertEqual(page.cookies["key"]["max-age"], 0)
        self.assertNotIn("apprise_support_dismissed", page.cookies)
        content = page.content.decode()
        self.assertIn('autocomplete="username" autofocus', content)
        self.assertIn('autocomplete="current-password"', content)
        self.assertNotIn('data-1p-ignore="true"', content)
        self.assertIn("browser-login-card", content)
        self.assertIn("browser-login-icon", content)
        self.assertNotIn('id="mobile-menu-open"', content)
        self.assertNotIn('class="mobile-menu-toggle"', content)
        self.assertNotIn('id="site-side-menu"', content)
        self.assertIn('class="page-footer-legal"', content)
        self.assertIn("Licensed under the MIT License.", content)
        self.assertIn(
            "Provide the login credentials required to access this server.",
            content,
        )
        self.assertEqual(content.count('class="btn-flat btn-icon value-visibility-toggle"'), 2)
        self.assertEqual(content.count('class="btn-flat btn-icon value-visibility-toggle"\n        tabindex="-1"'), 2)
        self.assertIn('aria-controls="id_password"', content)
        self.assertIn('aria-controls="id_key"', content)
        self.assertIn("A Configuration ID is required for non-administrative accounts", content)
        self.assertNotIn('name="key" value="apprise"', content)
        self.assertIn("loginError || loginUsername", content)
        self.assertIn("window.requestAnimationFrame", content)
        self.assertIn("loginInitialField.focus({preventScroll: true})", content)
        self.assertIn("novalidate", content)

        not_browser = self.client.post("/login", {"username": "master", "password": "pass"})
        self.assertEqual(not_browser.status_code, 406)

        missing = self.client.post("/login", {"username": "master"}, headers=_BROWSER)
        self.assertEqual(missing.status_code, 400)
        self.assertIn("has-errors", missing.content.decode())

        colon = self.client.post(
            "/login",
            {"username": "master:extra", "password": "pass"},
            headers=_BROWSER,
        )
        self.assertEqual(colon.status_code, 400)

        wrong = self.client.post(
            "/login",
            {"username": "master", "password": "wrong"},
            headers=_BROWSER,
        )
        self.assertEqual(wrong.status_code, 401)
        self.assertIn('class="auth-login-error" role="alert"', wrong.content.decode())
        self.assertNotIn("WWW-Authenticate", wrong)
        self.assertEqual(wrong.cookies[Authentication.WEB_COOKIE]["max-age"], 0)
        self.assertEqual(wrong.cookies["key"]["max-age"], 0)
        # Login cleanup intentionally leaves the support-banner cycle alone.
        self.assertNotIn("apprise_support_dismissed", wrong.cookies)

    @override_settings(APPRISE_AUTH_REQUIRED=True, APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN, APPRISE_USER="master")
    def test_login_mobile_promo_links_to_app_stores(self):
        """The login page's mobile card links straight to both app stores."""
        from ..templatetags.mobile_stores import APP_STORE_URL, GOOGLE_PLAY_URL

        content = self.client.get("/login", headers=_BROWSER).content.decode()
        promo = re.search(r'<div class="browser-login-mobile-promo">.*?</div>\s*</div>', content, re.S)
        self.assertIsNotNone(promo)
        self.assertIn("Manage this server from your Android or iOS device.", promo.group(0))
        self.assertIn(f'href="{APP_STORE_URL}"', promo.group(0))
        self.assertIn(f'href="{GOOGLE_PLAY_URL}"', promo.group(0))
        self.assertNotIn("data-mobile-app-open", promo.group(0))

    @override_settings(APPRISE_AUTH_REQUIRED=True, APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN, APPRISE_USER="master")
    def test_login_prefills_key_from_destination(self):
        """A keyed local destination fills in the optional Config ID."""
        page = self.client.get(
            "/login",
            {"next": "/notify/{}?tags=all".format(self.key)},
            headers=_BROWSER,
        )

        self.assertEqual(page.status_code, 200)
        content = page.content.decode()
        self.assertIn('name="key" value="{}"'.format(self.key), content)
        self.assertIn('type="password"', content)

        # An explicit valid key takes priority over the destination.
        explicit = self.client.get(
            "/login",
            {"next": "/cfg/other_key", "key": self.key},
            headers=_BROWSER,
        )
        self.assertIn(
            'name="key" value="{}"'.format(self.key),
            explicit.content.decode(),
        )

    @override_settings(APPRISE_AUTH_REQUIRED=True, APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN, APPRISE_USER="master")
    def test_shared_login_with_entered_key_opens_configuration(self):
        """A manually entered Config ID gives a shared login a useful destination."""
        ConfigCache.set_auth(self.key, "alice", "secret")

        response = self.client.post(
            "/login",
            {"username": "alice", "password": "secret", "key": self.key},
            headers=_BROWSER,
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, "/cfg/@")
        self.assertIn(Authentication.WEB_COOKIE, response.cookies)

        auth_destination = self.client.post(
            "/login",
            {
                "username": "alice",
                "password": "secret",
                "key": self.key,
                "next": "/auth/{}".format(self.key),
            },
            headers=_BROWSER,
        )
        self.assertEqual(auth_destination.url, "/auth/@")

        # However its Config ID is written in the address
        key = self.key + "\u00e9"
        self.addCleanup(ConfigCache.clear, key)
        self.addCleanup(ConfigCache.clear_auth, key)
        ConfigCache.set_auth(key, "alice", "secret")
        for encoded in ("%C3%A9", "%c3%a9", "\u00e9"):
            for page in ("cfg", "auth"):
                with self.subTest(encoded=encoded, page=page):
                    destination = self.client.post(
                        "/login",
                        {
                            "username": "alice",
                            "password": "secret",
                            "key": key,
                            "next": "/{}/{}{}".format(page, self.key, encoded),
                        },
                        headers=_BROWSER,
                    )
                    self.assertEqual(destination.url, "/{}/@".format(page))

        welcome_destination = self.client.post(
            "/login",
            {
                "username": "alice",
                "password": "secret",
                "key": self.key,
                "next": "/",
            },
            headers=_BROWSER,
        )
        # Only matching keyed destinations are shortened to cookie aliases.
        self.assertEqual(welcome_destination.url, "/")

    @override_settings(APPRISE_AUTH_REQUIRED=True, APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN, APPRISE_USER="master")
    def test_password_only_login_accepts_blank_username(self):
        """A configuration login may use a password without a username."""
        ConfigCache.set_auth(self.key, "", "secret")

        response = self.client.post(
            "/login",
            {"username": "", "password": "secret", "key": self.key},
            headers=_BROWSER,
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, "/cfg/@")
        self.assertIn(Authentication.WEB_COOKIE, response.cookies)

    @override_settings(
        APPRISE_API_ONLY=True,
        APPRISE_AUTH_REQUIRED=True,
        APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN,
        APPRISE_USER="master",
    )
    def test_api_only_hides_login_page(self):
        """API-only mode does not add a browser login surface."""
        response = self.client.get("/login", headers=_BROWSER)
        self.assertEqual(response.status_code, 421)

    @override_settings(APPRISE_AUTH_REQUIRED=True, APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN, APPRISE_USER="master")
    def test_other_gui_examples_mask_the_selected_username(self):
        """General examples show the relevant username and a masked password."""
        ConfigCache.set_auth(self.key, "alice", "secret")

        welcome = self.client.get("/?key={}".format(self.key), headers=_MASTER)
        details = self.client.get("/details", headers=_MASTER)

        self.assertIn("alice:****@", welcome.content.decode())
        self.assertRegex(welcome.content.decode(), r"alice:\*{4}@[^\"]*/details/")
        self.assertNotIn("secret", welcome.content.decode())
        self.assertNotIn("master:pass", details.content.decode())

    @override_settings(APPRISE_AUTH_REQUIRED=True, APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN, APPRISE_USER="master")
    def test_config_bookmark_url_omits_the_password_placeholder(self):
        """Bookmark URLs omit the masked password used in CLI examples.

        A `:****@` placeholder could be read as a real password when the URL
        is pasted into Apprise Mobile. The safe form is `user@` without a
        password or colon.
        """
        ConfigCache.set_auth(self.key, "alice", "secret")

        page = self.client.get("/cfg/{}".format(self.key), headers=_MASTER)
        content = page.content.decode()

        match = re.search(
            r"Apprise Configuration URL copied to clipboard'\s*"
            r"data-copy-text='([^']*)'",
            content,
        )
        self.assertIsNotNone(match, "bookmark snippet not found in rendered page")
        bookmark_url = match.group(1)
        self.assertIn("alice@", bookmark_url)
        self.assertIn("/cfg/{}".format(self.key), bookmark_url)
        self.assertNotIn("****", bookmark_url)
        self.assertNotIn("secret", bookmark_url)

    @override_settings(APPRISE_AUTH_REQUIRED=True, APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN, APPRISE_USER="master")
    def test_config_bookmark_url_without_a_login(self):
        """Without a login on the Config ID, the bookmark URL has no stray '@'."""
        content = self.client.get("/cfg/{}".format(self.key), headers=_MASTER).content.decode()
        match = re.search(
            r"Apprise Configuration URL copied to clipboard'\s*"
            r"data-copy-text='([^']*)'",
            content,
        )
        self.assertIsNotNone(match, "bookmark snippet not found in rendered page")
        self.assertNotIn("@", match.group(1))
        self.assertNotIn("://@", content)

    @override_settings(APPRISE_AUTH_REQUIRED=True, APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN, APPRISE_USER="master")
    def test_logout_ends_browser_session_despite_cached_basic_auth(self):
        """Chrome-style cached Basic credentials cannot restore a web login."""
        ConfigCache.set_auth(self.key, "alice", "secret")
        login = self.client.post(
            "/login",
            data={"username": "master", "password": "pass", "next": "/cfg/{}".format(self.key)},
            headers=_BROWSER,
        )
        self.assertEqual(login.status_code, 302)
        self.assertIn(Authentication.WEB_COOKIE, login.cookies)
        self.assertTrue(login.cookies[Authentication.WEB_COOKIE]["httponly"])
        self.assertEqual(login.cookies[Authentication.WEB_COOKIE]["samesite"], "Lax")
        self.assertEqual(login.cookies[Authentication.WEB_COOKIE]["max-age"], 24 * 60 * 60)
        self.assertTrue(login.cookies[Authentication.WEB_COOKIE]["expires"])

        page = self.client.get("/cfg/{}".format(self.key), headers=_BROWSER)
        self.assertEqual(page.status_code, 200)
        self.assertIn('auth-account-name">master</span>', page.content.decode())
        # The phone menu puts a named session first
        self.assertIn('class="auth-session-nav" data-named>', page.content.decode())

        response = self.client.post("/logout", headers=_BROWSER)

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, "/login")
        self.assertEqual(response["Cache-Control"], "no-store")
        self.assertEqual(response.cookies[Authentication.WEB_COOKIE]["max-age"], 0)
        self.assertEqual(response.cookies["key"]["max-age"], 0)
        self.assertEqual(response.cookies["apprise_logout_notice"].value, "1")
        self.assertTrue(response.cookies["apprise_logout_notice"]["httponly"])

        login_page = self.client.get(response.url, headers=_BROWSER)
        self.assertEqual(login_page.status_code, 200)
        content = login_page.content.decode()
        self.assertIn("Successfully logged out.", content)
        self.assertIn('class="auth-logout-success"', content)
        self.assertNotIn("auth-account", content)
        self.assertEqual(login_page.cookies["apprise_logout_notice"]["max-age"], 0)

        # The banner is a one-time notice and disappears on refresh.
        refreshed_login = self.client.get("/login", headers=_BROWSER)
        self.assertNotIn("Successfully logged out.", refreshed_login.content.decode())

        # Chrome may still send this header, but HTML now requires the cookie.
        refresh = self.client.get(
            "/cfg/{}".format(self.key),
            headers={**_BROWSER, **_MASTER},
        )
        self.assertEqual(refresh.status_code, 302)
        self.assertTrue(refresh.url.startswith("/login?"))

        # API clients still authenticate independently after GUI logout.
        api = self.client.get(
            "/status",
            headers={"accept": "application/json", **_MASTER},
        )
        self.assertEqual(api.status_code, 200)

    @override_settings(
        APPRISE_AUTH_REQUIRED=True,
        APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN,
        APPRISE_USER="master",
        APPRISE_WEB_AUTH_MAX_AGE=24 * 60 * 60,
    )
    def test_active_browser_login_renews_before_expiry(self):
        """Each authenticated request renews the 24-hour login window."""
        with patch("django.core.signing.time.time", return_value=1000):
            login = self.client.post(
                "/login",
                data={"username": "master", "password": "pass"},
                headers=_BROWSER,
            )
        self.assertEqual(login.status_code, 302)

        with patch("django.core.signing.time.time", return_value=80000):
            active = self.client.get("/", headers=_BROWSER)
        self.assertEqual(active.status_code, 200)
        self.assertIn(Authentication.WEB_COOKIE, active.cookies)

        # This is past the original expiry but within 24 hours of activity.
        with patch("django.core.signing.time.time", return_value=160000):
            renewed = self.client.get("/", headers=_BROWSER)
        self.assertEqual(renewed.status_code, 200)

        # Inactivity beyond the renewed window requires another login.
        with patch("django.core.signing.time.time", return_value=250000):
            expired = self.client.get("/", headers=_BROWSER)
        self.assertEqual(expired.status_code, 302)
        self.assertTrue(expired.url.startswith("/login?"))

    @override_settings(APPRISE_AUTH_REQUIRED=True, APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN, APPRISE_USER="master")
    def test_master_login_replaces_a_previous_config_cookie(self):
        """A new administrator does not inherit the prior user's selected ID."""
        self.client.cookies["key"] = "previous_private_key"

        response = self.client.post(
            "/login",
            data={"username": "master", "password": "pass"},
            headers=_BROWSER,
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.cookies["key"].value, "apprise")

    @override_settings(APPRISE_CONFIG_LOCK=True)
    def test_config_lock_keeps_tabs_in_their_grid_columns(self):
        """Locked tabs retain normal sizing while remaining disabled."""
        response = self.client.get("/cfg/{}".format(self.key), headers=_BROWSER)

        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertEqual(content.count('class="tab disabled col s3"'), 2)
        self.assertNotIn("disabledcol", content)
        self.assertEqual(content.count('class="config-tab-label"'), 5)
        self.assertIn('aria-label="Overview"', content)
        self.assertIn('aria-label="Configuration"', content)
        self.assertIn('aria-label="Review"', content)
        self.assertIn('aria-label="Notifications"', content)
        self.assertIn('aria-label="Reminders"', content)
        self.assertIn("Choose at least one tag", content)
        self.assertIn("Required Tag", content)
        self.assertIn("wireNotifyTagAutoCommit(chipElement);", content)
        self.assertIn("chipInput.addEventListener('keyup'", content)
        self.assertIn("chipInput.addEventListener('blur'", content)
        self.assertIn("commitNotifyTags(true)", content)
        self.assertIn("NOTIFY_TAG_DELIMITER_RE = /[^a-zA-Z0-9_-]+/", content)
        self.assertIn("getSelectedNotifyTargetCount() === 0", content)
        self.assertNotIn('class="auth-editor-card auth-move-card"', content)
        self.assertNotIn("Save Configuration", content)

    def test_config_tabs_switch_to_icons_when_labels_do_not_fit(self):
        """The config page measures its tab labels and hides them once one is cut short."""
        response = self.client.get("/cfg/{}".format(self.key), headers=_BROWSER)

        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn("label.scrollWidth > label.clientWidth", content)
        self.assertIn("tabsElem.classList.toggle('config-tabs-compact', cut);", content)
        self.assertIn("new ResizeObserver(fitLabels).observe(tabsElem);", content)

    @override_settings(
        APPRISE_CONFIG_LOCK=True,
        APPRISE_AUTH_REQUIRED=True,
        APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN,
        APPRISE_USER="master",
    )
    def test_locked_admin_keeps_configuration_editor(self):
        """The global administrator retains the complete configuration UI."""
        login = self.client.post(
            "/login",
            data={"username": "master", "password": "pass"},
            headers=_BROWSER,
        )
        self.assertEqual(login.status_code, 302)

        response = self.client.get("/cfg/{}".format(self.key), headers=_BROWSER)
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn('id="addconfig"', content)
        self.assertIn('id="url-list"', content)
        self.assertIn("Save Configuration", content)
        self.assertNotIn("Your Configuration Is Locked", content)

    def test_unlocked_tags_keep_saved_tag_autocomplete(self):
        """Unlocked tags retain autocomplete without delimiter handling."""
        response = self.client.get("/cfg/{}".format(self.key), headers=_BROWSER)

        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn("notifyTagOptionMap", content)
        self.assertIn("decorateNotifyAutocompleteOptions", content)
        self.assertNotIn("commitLockedNotifyTags", content)
        self.assertNotIn("rawValue.split(/[\\s,]+/)", content)

    def test_tag_suggestions_are_shown_as_plain_text(self):
        """Saved tags are drawn as text, never as HTML, in the tag suggestions."""
        response = self.client.get("/cfg/{}".format(self.key), headers=_BROWSER)

        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        # Materialize only reads a suggestion as HTML when told to.
        self.assertNotIn("allowUnsafeHTML", content)
        self.assertIn("autocomplete.menuItems = notifyTagSuggestions.filter(function (entry) {", content)
        self.assertIn("plain.append(...text.childNodes);", content)

    def test_tag_field_adds_and_removes_tags(self):
        """The tag field takes typed tags and removes them without sending the form."""
        response = self.client.get("/cfg/{}".format(self.key), headers=_BROWSER)

        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertEqual(content.count("allowUserInput: true,"), 2)
        self.assertIn("M.Chips.init(chipElement, {allowUserInput: true, placeholder:", content)
        self.assertIn("const $this = M.Chips.getInstance(chipElement);", content)
        self.assertIn("chipInstance.addChip({ id: this.dataset.tagToken });", content)
        self.assertIn("if (event.key === 'Enter') {", content)
        self.assertIn("if (event.target.closest('.chip .close')) {", content)
        self.assertIn(
            "chipElement.append(...chipElement.querySelectorAll("
            "':scope > .autocomplete-content, :scope > .status-info'));",
            content,
        )

    def test_tag_maps_keep_prototype_names_as_keys(self):
        """Maps keyed by tag or template names have no prototype to overwrite."""
        response = self.client.get("/cfg/{}".format(self.key), headers=_BROWSER)

        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        for line in (
            "const groups = Object.create(null);",
            "const optionMap = Object.create(null);",
            "const priorityMap = Object.create(null);",
            "priorityMap[name] = priorityMap[name] || Object.create(null);",
            "const variables = Object.create(null);",
            "const details = Object.create(null);",
            "const values = Object.create(null);",
            "      result[item.token] = item;\n      return result;\n    }, Object.create(null));",
            "        return values;\n      }, Object.create(null)),",
        ):
            self.assertIn(line, content)

    @override_settings(
        APPRISE_CONFIG_LOCK=True,
        APPRISE_AUTH_REQUIRED=True,
        APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN,
        APPRISE_USER="master",
    )
    def test_locked_admin_browser_can_poll_health(self):
        """CONFIG_LOCK does not interfere with an administrator health poll."""
        login = self.client.post(
            "/login",
            data={"username": "master", "password": "pass"},
            headers=_BROWSER,
        )
        self.assertEqual(login.status_code, 302)

        response = self.client.get(
            "/status",
            headers={"accept": "application/json", Authentication.WEB_HEADER: "1"},
        )

        self.assertEqual(response.status_code, 200)
        status = response.json()
        # The global policy remains enabled, but this administrator is not
        # personally locked out of configuration content.
        self.assertFalse(status["config_lock"])
        self.assertFalse(status["status"]["can_write_config"])
        self.assertEqual(status["status"]["details"], ["OK"])
        self.assertEqual(status["privilege"], "admin")

        auth_page = self.client.get("/auth/{}".format(self.key), headers=_BROWSER)
        self.assertEqual(auth_page.status_code, 200)
        content = auth_page.content.decode()
        self.assertIn('class="auth-editor-card auth-move-card"', content)
        self.assertIn("Transfer this configuration to a different Config ID.", content)
        # The browser suppresses only the expected CONFIG_LOCK write notice.
        self.assertIn("data.config_lock !== true", content)
        self.assertNotIn("data.config_lock === false", content)

    @override_settings(
        APPRISE_CONFIG_LOCK=True,
        APPRISE_AUTH_REQUIRED=True,
        APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN,
        APPRISE_USER="master",
    )
    def test_locked_shared_browser_does_not_load_move_tools(self):
        """A configuration user does not receive unavailable move markup or JavaScript."""
        ConfigCache.set_auth(self.key, "alice", "secret")
        login = self.client.post(
            "/login",
            data={"username": "alice", "password": "secret", "key": self.key},
            headers=_BROWSER,
        )
        self.assertEqual(login.status_code, 302)

        response = self.client.get("/auth/{}".format(self.key), headers=_BROWSER)
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertNotIn('class="auth-editor-card auth-move-card"', content)
        self.assertNotIn("const moveForm", content)

    @override_settings(APPRISE_AUTH_REQUIRED=True, APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN, APPRISE_USER="master")
    def test_login_rejects_external_return_url(self):
        """A successful login cannot redirect the browser to another site."""
        response = self.client.post(
            "/login",
            data={
                "username": "master",
                "password": "pass",
                "next": "https://evil.example.com/collect",
            },
            headers=_BROWSER,
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, "/")

    @override_settings(APPRISE_AUTH_REQUIRED=True, APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN, APPRISE_USER="master")
    def test_browser_cookie_never_replaces_api_basic_auth(self):
        """API calls ignore the GUI cookie unless made by the GUI itself."""
        login = self.client.post(
            "/login",
            data={"username": "master", "password": "pass"},
            headers=_BROWSER,
        )
        self.assertEqual(login.status_code, 302)

        api = self.client.get("/status", headers={"accept": "application/json"})
        self.assertEqual(api.status_code, 401)

        api = self.client.get(
            "/status",
            headers={"accept": "application/json", **_MASTER},
        )
        self.assertEqual(api.status_code, 200)

        gui_fetch = self.client.get(
            "/status",
            headers={"accept": "application/json", Authentication.WEB_HEADER: "1"},
        )
        self.assertEqual(gui_fetch.status_code, 200)

    @override_settings(APPRISE_AUTH_REQUIRED=True, APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN, APPRISE_USER="master")
    def test_tampered_browser_cookie_is_rejected(self):
        """Changing any signed cookie content returns the browser to login."""
        login = self.client.post(
            "/login",
            data={"username": "master", "password": "pass"},
            headers=_BROWSER,
        )
        value = login.cookies[Authentication.WEB_COOKIE].value
        self.client.cookies[Authentication.WEB_COOKIE] = value[:-1] + ("a" if value[-1] != "a" else "b")

        response = self.client.get("/", headers=_BROWSER)

        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.url.startswith("/login?"))

    @override_settings(APPRISE_AUTH_REQUIRED=True, APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN, APPRISE_USER="master")
    def test_shared_password_change_refreshes_browser_cookie(self):
        """A shared password change replaces and invalidates its old cookie."""
        ConfigCache.set_auth(self.key, "alice", "secret")
        login = self.client.post(
            "/login",
            data={"username": "alice", "password": "secret", "key": self.key},
            headers=_BROWSER,
        )
        old_cookie = login.cookies[Authentication.WEB_COOKIE].value

        missing_current = self.client.post(
            "/auth/{}".format(self.key),
            data='{"username":"alice","password":"new-secret","password_confirm":"new-secret"}',
            content_type="application/json",
            headers={"accept": "application/json", Authentication.WEB_HEADER: "1"},
        )
        self.assertEqual(missing_current.status_code, 400)
        self.assertEqual(missing_current.json()["field"], "current_password")

        invalid_current = self.client.post(
            "/auth/{}".format(self.key),
            data='{"username":"alice","current_password":1,"password":"new-secret","password_confirm":"new-secret"}',
            content_type="application/json",
            headers={"accept": "application/json", Authentication.WEB_HEADER: "1"},
        )
        self.assertEqual(invalid_current.status_code, 400)

        wrong_current = self.client.post(
            "/auth/{}".format(self.key),
            data=(
                '{"username":"alice","current_password":"wrong",'
                '"password":"new-secret","password_confirm":"new-secret"}'
            ),
            content_type="application/json",
            headers={"accept": "application/json", Authentication.WEB_HEADER: "1"},
        )
        self.assertEqual(wrong_current.status_code, 400)
        self.assertEqual(wrong_current.json()["field"], "current_password")
        self.assertTrue(ConfigCache.verify_auth(self.key, "alice", "secret"))

        text_error = self.client.post(
            "/auth/{}".format(self.key),
            data=(
                '{"username":"alice","current_password":"wrong",'
                '"password":"new-secret","password_confirm":"new-secret"}'
            ),
            content_type="application/json",
            headers={"accept": "text/plain", Authentication.WEB_HEADER: "1"},
        )
        self.assertEqual(text_error.status_code, 400)
        self.assertEqual(text_error.content, b"The current password was not accepted")

        unchanged = self.client.post(
            "/auth/{}".format(self.key),
            data=('{"username":"alice","current_password":"secret","password":"secret","password_confirm":"secret"}'),
            content_type="application/json",
            headers={"accept": "application/json", Authentication.WEB_HEADER: "1"},
        )
        self.assertEqual(unchanged.status_code, 400)
        self.assertEqual(unchanged.json()["field"], "password")

        changed = self.client.post(
            "/auth/{}".format(self.key),
            data=(
                '{"username":"alice","current_password":"secret",'
                '"password":"new-secret","password_confirm":"new-secret"}'
            ),
            content_type="application/json",
            headers={"accept": "application/json", Authentication.WEB_HEADER: "1"},
        )

        self.assertEqual(changed.status_code, 200)
        self.assertEqual(changed.json()["auth_state"], Authentication.ACCESS_USER)
        self.assertIn(Authentication.WEB_COOKIE, changed.cookies)
        self.assertNotEqual(changed.cookies[Authentication.WEB_COOKIE].value, old_cookie)
        self.assertEqual(
            self.client.get("/cfg/{}".format(self.key), headers=_BROWSER).status_code,
            200,
        )

        # Replaying the cookie from before the password change must fail.
        self.client.cookies[Authentication.WEB_COOKIE] = old_cookie
        rejected = self.client.get("/cfg/{}".format(self.key), headers=_BROWSER)
        self.assertEqual(rejected.status_code, 302)

    @override_settings(
        APPRISE_AUTH_REQUIRED=True,
        APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN,
        APPRISE_USER="master",
        APPRISE_ADMIN=True,
        APPRISE_STATEFUL_MODE="simple",
    )
    def test_shared_browser_session_stays_with_its_config(self):
        """A shared web login works in the GUI but cannot cross key boundaries."""
        ConfigCache.set_auth(self.key, "alice", "secret")
        login = self.client.post(
            "/login",
            data={
                "username": "alice",
                "password": "secret",
                "key": self.key,
                "next": "/cfg/{}".format(self.key),
            },
            headers=_BROWSER,
        )
        self.assertEqual(login.status_code, 302)

        page = self.client.get("/cfg/{}".format(self.key), headers=_BROWSER)
        self.assertEqual(page.status_code, 200)
        page_content = page.content.decode()
        self.assertNotIn("is-master", page_content)
        self.assertNotIn('id="cfg-list"', page_content)
        self.assertNotIn('id="cfg-gen"', page_content)
        self.assertIn('id="config-id-select-form"', page_content)
        self.assertIn("Save Configuration", page_content)
        self.assertNotIn("Global administrator credentials are required to save", page_content)
        self.assertIn("'X-Apprise-Config-ID': '{}',".format(self.key), page_content)

        config_list = self.client.get("/cfg", headers=_BROWSER)
        self.assertEqual(config_list.status_code, 403)
        other_key = self.client.get("/cfg/some_other_key", headers=_BROWSER)
        self.assertEqual(other_key.status_code, 302)

        welcome = self.client.get("/?key=some_other_key", headers=_BROWSER)
        self.assertEqual(welcome.status_code, 200)
        welcome_content = welcome.content.decode()
        self.assertIn("alice:****@", welcome_content)
        self.assertIn('href="/cfg/@"', welcome_content)
        self.assertIn('href="/auth/@"', welcome_content)
        self.assertIn('href="/status/@"', welcome_content)
        self.assertIn("'X-Apprise-Config-ID': '{}',".format(self.key), welcome_content)
        self.assertEqual(welcome.cookies["key"].value, self.key)

        # Future unkeyed pages do not inherit shared access automatically.
        metrics = self.client.get("/metrics", headers=_BROWSER)
        self.assertEqual(metrics.status_code, 302)

        gui_fetch = self.client.post(
            "/get/{}".format(self.key),
            headers={"accept": "application/json", Authentication.WEB_HEADER: "1"},
        )
        self.assertEqual(gui_fetch.status_code, 204)

        saved = self.client.post(
            "/add/{}".format(self.key),
            {"urls": "json://localhost"},
            headers={"accept": "application/json", Authentication.WEB_HEADER: "1"},
        )
        self.assertEqual(saved.status_code, 200)
        self.assertTrue(ConfigCache.get(self.key)[0].startswith("json://localhost/"))

        # Shared health requests must name the configuration they authenticate.
        health_without_key = self.client.get(
            "/status",
            headers={"accept": "application/json", Authentication.WEB_HEADER: "1"},
        )
        self.assertEqual(health_without_key.status_code, 401)
        health_with_key = self.client.get(
            "/status",
            headers={
                "accept": "application/json",
                Authentication.WEB_HEADER: "1",
                "X-Apprise-Config-ID": self.key,
            },
        )
        self.assertEqual(health_with_key.status_code, 200)

        # Navigation uses the signed key without exposing it in the address.
        browser_health = self.client.get("/status/@", headers=_BROWSER)
        self.assertEqual(browser_health.status_code, 200)

        api = self.client.post(
            "/get/{}".format(self.key),
            headers={"accept": "application/json"},
        )
        self.assertEqual(api.status_code, 401)

    @override_settings(APPRISE_AUTH_REQUIRED=True, APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN, APPRISE_USER="master")
    def test_a_browser_login_follows_the_config_id_header(self):
        """The header's Config ID decides access, whatever the address names."""
        ConfigCache.set_auth(self.key, "alice", "secret")
        ConfigCache.put(self.key, "json://localhost", "text")
        other = "other_key"
        self.client.post("/login", {"username": "alice", "password": "secret", "key": self.key}, headers=_BROWSER)
        web = {"accept": "application/json", Authentication.WEB_HEADER: "1"}
        for method, path, allowed in (
            ("post", "/get/{}", 200),
            ("get", "/json/urls/{}", 200),
            # Allowed in, so only its missing body is refused
            ("post", "/attach/{}", 400),
        ):
            for url_key, header_key, status in (
                (other, self.key, allowed),
                (self.key, other, 401),
                (self.key, self.key, allowed),
                (self.key, "bad key", 400),
                (other, "bad key", 401),
            ):
                with self.subTest(path=path, url_key=url_key, header_key=header_key):
                    response = getattr(self.client, method)(
                        path.format(url_key), headers={**web, "X-Apprise-Config-ID": header_key}
                    )
                    self.assertEqual(response.status_code, status)

        # A page is not sent to a login for the address's Config ID, nor is the header's put in one
        page = self.client.get(f"/cfg/{self.key}", headers={**_BROWSER, "X-Apprise-Config-ID": other})
        self.assertEqual(page.status_code, 401)
        self.assertNotIn(other, page.content.decode())
        # Without a login, the same Config ID in both still leads to it
        self.client.cookies.clear()
        page = self.client.get(f"/cfg/{self.key}", headers={**_BROWSER, "X-Apprise-Config-ID": self.key})
        self.assertEqual(page.status_code, 302)

    @override_settings(APPRISE_AUTH_REQUIRED=True, APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN, APPRISE_USER="master")
    def test_current_aliases_follow_signed_browser_state(self):
        """Cookie-backed aliases hide the key while explicit URLs keep working."""
        ConfigCache.set_auth(self.key, "alice", "secret")
        login = self.client.post(
            "/login",
            {"username": "alice", "password": "secret", "key": self.key},
            headers=_BROWSER,
        )
        self.assertEqual(login.url, "/cfg/@")

        config_page = self.client.get("/cfg/@", headers=_BROWSER)
        auth_page = self.client.get("/auth/@", headers=_BROWSER)
        health_page = self.client.get("/status/@", headers=_BROWSER)
        self.assertEqual(config_page.status_code, 200)
        self.assertEqual(auth_page.status_code, 200)
        self.assertEqual(health_page.status_code, 200)
        self.assertContains(config_page, self.key)
        self.assertContains(auth_page, self.key)

        # The current-key alias is only for a signed browser session.
        api_health = self.client.get("/status/@", headers={"accept": "application/json"})
        self.assertEqual(api_health.status_code, 401)

        # The original address remains available for bookmarks and clients
        # that do not use the convenience alias.
        explicit = self.client.get("/cfg/{}".format(self.key), headers=_BROWSER)
        self.assertEqual(explicit.status_code, 200)

    @override_settings(APPRISE_AUTH_REQUIRED=True, APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN, APPRISE_USER="master")
    def test_switching_users_requires_the_destination_login(self):
        """A shared browser session cannot cross into another user's key."""
        other_key = "auth_gui_other_key"
        try:
            ConfigCache.put(self.key, "json://first.example", "text")
            ConfigCache.set_auth(self.key, "alice", "secret")
            ConfigCache.put(other_key, "json://second.example", "text")
            ConfigCache.set_auth(other_key, "bob", "other-secret")
            self.client.post(
                "/login",
                {"username": "alice", "password": "secret", "key": self.key},
                headers=_BROWSER,
            )

            # API and browser fetches both reject the first user's credentials
            # before any content belonging to the second key is returned.
            api = self.client.post(
                "/get/{}".format(other_key),
                headers={"accept": "application/json", **_SHARED},
            )
            browser_fetch = self.client.post(
                "/get/{}".format(other_key),
                headers={"accept": "application/json", Authentication.WEB_HEADER: "1"},
            )
            self.assertEqual(api.status_code, 401)
            self.assertEqual(browser_fetch.status_code, 401)
            self.assertNotIn("second.example", api.content.decode())
            self.assertNotIn("second.example", browser_fetch.content.decode())

            switched = self.client.post(
                "/cfg/@",
                {"key": other_key},
                headers=_BROWSER,
            )
            self.assertEqual(switched.status_code, 302)
            self.assertEqual(switched.url, "/login?next=%2Fcfg%2F%40")
            self.assertNotIn(other_key, switched.url)
            self.assertEqual(switched.cookies[Authentication.WEB_COOKIE]["max-age"], 0)
            self.assertEqual(switched.cookies["key"].value, other_key)

            login_page = self.client.get(switched.url, headers=_BROWSER)
            self.assertEqual(login_page.status_code, 200)
            self.assertIn(
                'name="key" value="{}"'.format(other_key),
                login_page.content.decode(),
            )

            rejected = self.client.post(
                "/login",
                {"username": "alice", "password": "secret", "key": other_key},
                headers=_BROWSER,
            )
            self.assertEqual(rejected.status_code, 401)

            accepted = self.client.post(
                "/login",
                {"username": "bob", "password": "other-secret", "key": other_key},
                headers=_BROWSER,
            )
            self.assertEqual(accepted.status_code, 302)
            self.assertEqual(accepted.url, "/cfg/@")
            loaded = self.client.post(
                "/get/{}".format(other_key),
                headers={"accept": "application/json", Authentication.WEB_HEADER: "1"},
            )
            self.assertEqual(loaded.status_code, 200)
            self.assertEqual(loaded.json()["config"], "json://second.example")
        finally:
            ConfigCache.clear(other_key)
            ConfigCache.clear_auth(other_key)

    @override_settings(APPRISE_AUTH_REQUIRED=True, APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN, APPRISE_USER="master")
    def test_switching_identical_locks_requires_login(self):
        """A copied lock never extends a browser session to another Config ID."""
        other_key = "auth_gui_same_login"
        try:
            ConfigCache.set_auth(self.key, "alice", "secret")
            source_path, source_name = ConfigCache.auth_path(self.key)
            target_path, target_name = ConfigCache.auth_path(other_key)
            os.makedirs(target_path, exist_ok=True)
            shutil.copyfile(
                os.path.join(source_path, source_name),
                os.path.join(target_path, target_name),
            )
            self.client.post(
                "/login",
                {"username": "alice", "password": "secret", "key": self.key},
                headers=_BROWSER,
            )

            switched = self.client.post(
                "/cfg/@",
                {"key": other_key},
                headers=_BROWSER,
            )

            self.assertEqual(switched.status_code, 302)
            self.assertTrue(switched.url.startswith("/login?"))
            self.assertEqual(switched.cookies[Authentication.WEB_COOKIE]["max-age"], 0)
        finally:
            ConfigCache.clear(other_key)
            ConfigCache.clear_auth(other_key)

    @override_settings(APPRISE_AUTH_REQUIRED=True, APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN, APPRISE_USER="master")
    def test_current_auth_alias_supports_update_and_admin_delete(self):
        """The private alias supports the same credential operations as a keyed URL."""
        ConfigCache.set_auth(self.key, "alice", "secret")
        self.client.post(
            "/login",
            {"username": "alice", "password": "secret", "key": self.key},
            headers=_BROWSER,
        )
        changed = self.client.post(
            "/auth/@",
            data=(
                '{"username":"alice","current_password":"secret",'
                '"password":"new-secret","password_confirm":"new-secret"}'
            ),
            content_type="application/json",
            headers={"accept": "application/json", Authentication.WEB_HEADER: "1"},
        )
        self.assertEqual(changed.status_code, 200)
        self.assertTrue(ConfigCache.verify_auth(self.key, "alice", "new-secret"))

        # An administrator can use the same alias after selecting this key.
        self.client.cookies.clear()
        self.client.post("/login", {"username": "master", "password": "pass"}, headers=_BROWSER)
        self.client.get("/cfg/{}".format(self.key), headers=_BROWSER)
        removed = self.client.delete(
            "/auth/@",
            headers={"accept": "application/json", Authentication.WEB_HEADER: "1"},
        )
        self.assertEqual(removed.status_code, 200)
        self.assertEqual(removed.json()["auth_state"], "admin")
        self.assertFalse(ConfigCache.has_auth(self.key))

    @override_settings(APPRISE_AUTH_REQUIRED=True, APPRISE_BASIC_AUTH_TOKEN=_MASTER_TOKEN, APPRISE_USER="master")
    def test_shared_move_refreshes_current_browser_key(self):
        """Moving a shared configuration keeps its browser session signed in."""
        destination = "auth_gui_moved_key"
        try:
            ConfigCache.put(self.key, "json://localhost", "text")
            ConfigCache.set_auth(self.key, "alice", "secret")
            self.client.post(
                "/login",
                {"username": "alice", "password": "secret", "key": self.key},
                headers=_BROWSER,
            )

            moved = self.client.post(
                "/move/{}".format(self.key),
                {"from": self.key, "to": destination},
                headers={"accept": "application/json", Authentication.WEB_HEADER: "1"},
            )
            self.assertEqual(moved.status_code, 200)
            self.assertIn(Authentication.WEB_COOKIE, moved.cookies)
            self.assertEqual(moved.cookies["key"].value, destination)
            self.assertEqual(self.client.get("/auth/@", headers=_BROWSER).status_code, 200)
        finally:
            ConfigCache.clear(destination)
            ConfigCache.clear_auth(destination)

    def test_login_controls_hidden_when_auth_is_disabled(self):
        """Without Basic Auth, login controls return to the welcome page."""
        for path in ("/login", "/logout"):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 302)
            self.assertEqual(response.url, "/")
