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
from apprise.utils.parse import CONFIG_ID_PATTERN
from django.urls import re_path

from . import views

_KEY = r"(?P<key>{})".format(CONFIG_ID_PATTERN)
# The same reminder ID shape a new reminder may choose.
_REMINDER_ID = r"(?P<rid>{})".format(views.REMINDER_ID_RE.pattern)
# Passed to the views of '@' routes, which use the current configuration.
_CURRENT = {"key": "@"}

urlpatterns = [
    re_path(r"^$", views.WelcomeView.as_view(), name="welcome"),
    re_path(r"^login/?$", views.LoginView.as_view(), name="login"),
    re_path(r"^logout/?$", views.LogoutView.as_view(), name="logout"),
    re_path(r"^status/?$", views.HealthCheckView.as_view(), name="health"),
    re_path(r"^status/@/?$", views.CurrentHealthCheckView.as_view(), name="health_current"),
    re_path(
        r"^status/{}/?$".format(_KEY),
        views.KeyedHealthCheckView.as_view(),
        name="health_key",
    ),
    re_path(r"^details/?$", views.DetailsView.as_view(), name="details"),
    # Browser sessions can keep their current ID out of the address bar. The
    # '@' cannot collide with a valid configuration ID.
    re_path(r"^cfg/@/?$", views.CurrentConfigView.as_view(), name="config_current"),
    re_path(
        r"^cfg/{}/?$".format(_KEY),
        views.ConfigView.as_view(),
        name="config",
    ),
    re_path(r"^cfg/?$", views.ConfigListView.as_view(), name="config_list"),
    re_path(r"^add/{}/?$".format(_KEY), views.AddView.as_view(), name="add"),
    # Bare routes read the key from X-Apprise-Config-ID, keeping it out of
    # proxy and web server access logs.
    re_path(r"^add/?$", views.AddView.as_view(), name="add_by_header"),
    re_path(r"^del/{}/?$".format(_KEY), views.DelView.as_view(), name="del"),
    re_path(r"^del/?$", views.DelView.as_view(), name="del_by_header"),
    re_path(r"^get/{}/?$".format(_KEY), views.GetView.as_view(), name="get"),
    re_path(r"^get/?$", views.GetView.as_view(), name="get_by_header"),
    re_path(r"^move/{}/?$".format(_KEY), views.MoveView.as_view(), name="move"),
    re_path(r"^move/?$", views.MoveView.as_view(), name="move_by_header"),
    re_path(r"^auth/@/?$", views.CurrentAuthView.as_view(), name="auth_current"),
    re_path(
        r"^auth/{}/?$".format(_KEY),
        views.AuthView.as_view(),
        name="auth",
    ),
    re_path(r"^auth/?$", views.AuthView.as_view(), name="auth_by_header"),
    re_path(r"^qr/@/?$", views.CurrentMobileQrView.as_view(), name="qr_current"),
    re_path(
        r"^qr/{}/?$".format(_KEY),
        views.MobileQrView.as_view(),
        name="qr",
    ),
    re_path(r"^qr/?$", views.MobileQrView.as_view(), name="qr_by_header"),
    re_path(
        r"^notify/{}/?$".format(_KEY),
        views.StatefulNotifyView.as_view(),
        name="notify",
    ),
    # Without explicit URLs the header selects a saved configuration. With
    # explicit URLs it scopes configuration-user authentication instead.
    re_path(r"^notify/?$", views.StatelessNotifyView.as_view(), name="s_notify"),
    re_path(
        r"^json/urls/{}/?$".format(_KEY),
        views.JsonUrlView.as_view(),
        name="json_urls",
    ),
    re_path(r"^json/urls/?$", views.JsonUrlView.as_view(), name="json_urls_by_header"),
    re_path(r"^attach/{}/?$".format(_KEY), views.AttachPreviewView.as_view(), name="attach_preview"),
    re_path(r"^resolve/?$", views.ResolveView.as_view(), name="resolve_by_header"),
    re_path(r"^resolve/@/?$", views.ResolveView.as_view(), _CURRENT, name="resolve_current"),
    re_path(r"^resolve/{}/?$".format(_KEY), views.ResolveView.as_view(), name="resolve"),
    re_path(r"^reminders/?$", views.ReminderOverviewView.as_view(), name="reminder_overview"),
    re_path(r"^reminder/?$", views.ReminderListView.as_view(), name="reminder_by_header"),
    re_path(r"^reminder/{}/?$".format(_KEY), views.ReminderListView.as_view(), name="reminder"),
    re_path(r"^reminder/{}/preview/?$".format(_KEY), views.ReminderPreviewView.as_view(), name="reminder_preview"),
    re_path(r"^reminder/{}/limits/?$".format(_KEY), views.ReminderLimitsView.as_view(), name="reminder_limits"),
    re_path(r"^reminder/{}/holidays/?$".format(_KEY), views.ReminderHolidaysView.as_view(), name="reminder_holidays"),
    re_path(r"^reminder/{}/{}/?$".format(_KEY, _REMINDER_ID), views.ReminderView.as_view(), name="reminder_item"),
    re_path(
        r"^reminder/{}/{}/test/?$".format(_KEY, _REMINDER_ID),
        views.ReminderTestView.as_view(),
        name="reminder_test",
    ),
    re_path(
        r"^reminder/{}/{}/skip/?$".format(_KEY, _REMINDER_ID),
        views.ReminderSkipView.as_view(),
        name="reminder_skip",
    ),
    re_path(
        r"^reminder/{}/{}/diagnostics/?$".format(_KEY, _REMINDER_ID),
        views.ReminderDiagnosticsView.as_view(),
        name="reminder_diagnostics",
    ),
    # '@' takes the key from the header, or else from the browser login, so a
    # reminder ID can still follow it.
    re_path(r"^reminder/@/?$", views.ReminderListView.as_view(), _CURRENT, name="reminder_current"),
    re_path(
        r"^reminder/@/preview/?$",
        views.ReminderPreviewView.as_view(),
        _CURRENT,
        name="reminder_preview_current",
    ),
    re_path(
        r"^reminder/@/limits/?$",
        views.ReminderLimitsView.as_view(),
        _CURRENT,
        name="reminder_limits_current",
    ),
    re_path(
        r"^reminder/@/holidays/?$",
        views.ReminderHolidaysView.as_view(),
        _CURRENT,
        name="reminder_holidays_current",
    ),
    re_path(
        r"^reminder/@/{}/?$".format(_REMINDER_ID),
        views.ReminderView.as_view(),
        _CURRENT,
        name="reminder_item_current",
    ),
    re_path(
        r"^reminder/@/{}/test/?$".format(_REMINDER_ID),
        views.ReminderTestView.as_view(),
        _CURRENT,
        name="reminder_test_current",
    ),
    re_path(
        r"^reminder/@/{}/skip/?$".format(_REMINDER_ID),
        views.ReminderSkipView.as_view(),
        _CURRENT,
        name="reminder_skip_current",
    ),
    re_path(
        r"^reminder/@/{}/diagnostics/?$".format(_REMINDER_ID),
        views.ReminderDiagnosticsView.as_view(),
        _CURRENT,
        name="reminder_diagnostics_current",
    ),
]
