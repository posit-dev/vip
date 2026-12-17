"""Connect dashboard and login page selectors.

Framework code shared by the Connect product tests, so there is one copy of the
selectors. They mirror the ``data-automation`` hooks in Connect's own UI
(``CurrentUser.vue`` mounts ``CurrentUserMenu`` only when the session is
authenticated; ``LoginCard.vue`` owns the login form).
"""

from __future__ import annotations


class Dashboard:
    """Selectors for the Connect dashboard header."""

    # The account menu trigger. Connect renders it only for an authenticated
    # session, so it is the evidence that a login actually succeeded.
    CURRENT_USER = "[data-automation='profile-button']"


class LoginPage:
    """Selectors for the Connect password login form."""

    FORM = "[data-automation='login-panel']"
    USERNAME = "[name='username'], #username"
    PASSWORD = "[name='password'], #password"
    SUBMIT = "[data-automation='login-panel-submit']"
