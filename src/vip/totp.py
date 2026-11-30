"""Generate TOTP codes from a shared secret for automated MFA flows.

Reads VIP_TEST_TOTP_SECRET (a base32-encoded TOTP seed) and produces
the current 6-digit code on demand. Designed for unattended runs
against dedicated test service accounts ONLY: the seed is equivalent
to bypassing 2FA for the account it belongs to.
"""

from __future__ import annotations

import os

import pyotp

from vip.errors import AuthConfigError

ENV_VAR = "VIP_TEST_TOTP_SECRET"


class _IdpSeedTOTP(pyotp.TOTP):
    """TOTP that accepts the seed lengths identity providers actually issue.

    pyotp 2.12 rejects seeds under 112 bits, but the seed is issued by the IdP,
    not chosen by VIP, and common IdPs hand out 80-bit (16 character) seeds.
    Keep accepting those; anything shorter is still rejected.
    """

    min_secret_length_bits = 80


def validate_secret(secret: str) -> None:
    """Raise AuthConfigError if *secret* is not a usable base32 TOTP seed.

    Called from start_headless_auth before Playwright launches so a bad
    seed fails fast with a clear error instead of mid-login.
    """
    if not secret:
        raise AuthConfigError(f"{ENV_VAR} is set but empty")
    try:
        _IdpSeedTOTP(secret).now()
    except Exception as exc:
        raise AuthConfigError(f"{ENV_VAR} is not a valid base32 TOTP seed: {exc}") from exc


def get_code(prompt: str = ">>> Enter your verification code: ") -> str:
    """Return a TOTP code: from VIP_TEST_TOTP_SECRET if set, else stdin.

    Generated codes never appear in logs or error messages; only the
    env var *name* may be referenced for troubleshooting.
    """
    secret = os.environ.get(ENV_VAR, "").strip()
    if secret:
        return _IdpSeedTOTP(secret).now()
    return input(prompt).strip()
