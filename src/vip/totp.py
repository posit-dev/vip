"""Generate TOTP codes from a shared secret for automated MFA flows.

Reads VIP_TEST_TOTP_SECRET (a base32-encoded TOTP seed) and produces
the current 6-digit code on demand. Designed for unattended runs
against dedicated test service accounts ONLY: the seed is equivalent
to bypassing 2FA for the account it belongs to.
"""

from __future__ import annotations

import base64
import os
import time

import pyotp

from vip.errors import AuthConfigError

ENV_VAR = "VIP_TEST_TOTP_SECRET"
MIN_SEED_BITS = 112
# RFC 6238 default step; Keycloak and the mock IdP realm both use it.
TOTP_PERIOD = 30


def validate_secret(secret: str) -> None:
    """Raise AuthConfigError if *secret* is not a usable base32 TOTP seed.

    Called from start_headless_auth before Playwright launches so a bad
    seed fails fast with a clear error instead of mid-login.
    """
    if not secret:
        raise AuthConfigError(f"{ENV_VAR} is set but empty")
    try:
        # pyotp 2.12.3 accepts 80-bit seeds, so enforce vip's own floor here.
        normalized = secret.replace(" ", "").upper()
        normalized += "=" * (-len(normalized) % 8)
        if len(base64.b32decode(normalized)) * 8 < MIN_SEED_BITS:
            raise ValueError(f"seed is shorter than {MIN_SEED_BITS} bits")
        pyotp.TOTP(secret).now()
    except Exception as exc:
        raise AuthConfigError(
            f"{ENV_VAR} is not a valid base32 TOTP seed: {exc}. A seed must be base32 "
            "and decode to at least 112 bits (23 base32 characters); if your IdP issued "
            "a shorter one, re-enroll the account's authenticator to get a longer seed."
        ) from exc


def seconds_until_next_window(period: int = TOTP_PERIOD) -> float:
    """Return the seconds left in the current TOTP window."""
    return period - (time.time() % period)


def get_code(prompt: str = ">>> Enter your verification code: ") -> str:
    """Return a TOTP code: from VIP_TEST_TOTP_SECRET if set, else stdin.

    Generated codes never appear in logs or error messages; only the
    env var *name* may be referenced for troubleshooting.
    """
    secret = os.environ.get(ENV_VAR, "").strip()
    if secret:
        return pyotp.TOTP(secret).now()
    return input(prompt).strip()
