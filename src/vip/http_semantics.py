"""Small HTTP-semantic helpers used across VIP step definitions and clients.

Keeping these here (rather than inside BDD step modules) lets selftests
import them without triggering pytest-bdd scenario collection side-effects.
"""

from __future__ import annotations

import httpx


def denied_by_external_gateway(resp: httpx.Response) -> bool:
    """Return True when a redirect points to a DIFFERENT host than the request.

    This is the signature of an external OIDC/SSO gateway intercepting an
    unauthenticated request (e.g. an Okta proxy redirecting to the IdP login
    page).  A same-host redirect does NOT qualify — that could be an internal
    Connect login redirect, not a gateway intercept.

    Only 3xx status codes with a ``Location`` header that resolves to a
    different hostname trigger ``True``; all other responses (401, 404, 200,
    same-host redirects, missing Location) return ``False``.
    """
    if resp.status_code not in (301, 302, 303, 307, 308):
        return False
    loc = resp.headers.get("location", "")
    if not loc:
        return False
    target = httpx.URL(loc)
    return bool(target.host) and target.host != resp.url.host


def assert_unauthenticated_rejected(
    resp: httpx.Response,
    *,
    accepted: tuple[int, ...] = (401, 403),
    subject: str = "Unauthenticated request",
) -> None:
    """Fail unless *resp* shows an unauthenticated request was refused.

    Only the listed denial statuses count. A 2xx (the endpoint is open), a
    redirect, or a 5xx is not a refusal, so none of them may satisfy a check
    that access control is enforced.
    """
    if resp.status_code not in accepted:
        raise AssertionError(
            f"{subject} returned HTTP {resp.status_code}; expected one of "
            f"{', '.join(str(s) for s in accepted)}"
        )


def assert_authenticated_ok(
    resp: httpx.Response, *, subject: str = "Authenticated request"
) -> None:
    """Fail unless *resp* is a 2xx, i.e. the credentials were actually accepted.

    A redirect (typically to a login page) or any 4xx/5xx means the caller did
    not get in, so `< 400` is not enough to claim authentication worked.
    """
    if not 200 <= resp.status_code < 300:
        raise AssertionError(
            f"{subject} failed with HTTP {resp.status_code}; expected a 2xx response"
        )
