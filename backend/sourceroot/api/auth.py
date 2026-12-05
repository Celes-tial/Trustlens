"""Who is calling. Supabase Auth issues the access token; this module only verifies it.

The API never sees a password and has no login or session endpoint. A request carries
``Authorization: Bearer <access token>``. The token is verified here (signature, expiry,
audience, issuer) and the Supabase user id (``sub``) becomes the owner of whatever the
request creates. A user id sent in a body, query string or custom header is never read.

Fail closed: with no ``SUPABASE_URL`` the verifier raises ``AuthUnavailable`` and every
protected route answers 503 ``authentication unavailable``. There is no setting that turns
authentication off. Tests inject a stub ``TokenVerifier`` through ``create_app(auth_verifier=...)``.

PyJWT is imported lazily so that importing the API never needs it, and never touches the network.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from typing import Protocol

from fastapi import HTTPException, Request

from sourceroot.config import Settings

_LOG = logging.getLogger(__name__)

MAX_TOKEN_CHARS = 8192
MAX_USER_ID_CHARS = 64          # investigations.user_id is VARCHAR(64)
LEEWAY_SECONDS = 10
JWKS_LIFESPAN_SECONDS = 3600     # how long fetched signing keys stay valid with no network
UNKNOWN_KID_SECONDS = 60         # a key id the JWKS did not contain is not looked up again at once

NEEDS_AUTH = "authentication required"
BAD_TOKEN = "invalid or expired token"
UNAVAILABLE = "authentication unavailable"

_SYMMETRIC = frozenset({"HS256"})
_ASYMMETRIC = frozenset({"ES256", "RS256"})


@dataclass(frozen=True)
class AuthUser:
    user_id: str
    email: str | None = None


class AuthError(Exception):
    """The token is missing, malformed, forged, expired or not for this API."""


class AuthUnavailable(Exception):
    """Tokens cannot be judged right now: not configured, or no signing key can be obtained."""


class TokenVerifier(Protocol):
    def verify(self, token: str) -> AuthUser: ...


class SupabaseTokenVerifier:
    """Verify a Supabase access token.

    New Supabase projects sign with an asymmetric key (ES256/RS256) published as a JWKS.
    Legacy projects sign with a shared secret (HS256); that is used only if
    ``SUPABASE_JWT_SECRET`` is set. The ``alg`` in the token header never chooses the key
    type: an HS256 token is rejected unless a secret is configured, and an asymmetric
    token is only ever checked against the project's published keys.
    """

    def __init__(self, settings: Settings, *, jwks_client=None, clock=time.monotonic) -> None:
        self._url = settings.supabase_url
        self._issuer = f"{self._url}/auth/v1" if self._url else None
        self._audience = settings.supabase_jwt_audience
        self._secret = settings.supabase_jwt_secret
        self._jwks = jwks_client
        self._clock = clock
        self._lock = threading.Lock()
        self._unknown_kids: dict[str, float] = {}

    def verify(self, token: str) -> AuthUser:
        try:
            import jwt
        except ModuleNotFoundError:
            _LOG.error("PyJWT is not installed; run: pip install PyJWT")
            raise AuthUnavailable("PyJWT is not installed") from None
        if not self._url or not self._issuer:
            raise AuthUnavailable("SUPABASE_URL is not set")
        if not token or len(token) > MAX_TOKEN_CHARS:
            raise AuthError("token has an unusable size")
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError:
            raise AuthError("token is not a JWT") from None
        algorithm = header.get("alg")
        if algorithm in _SYMMETRIC:
            if not self._secret:
                raise AuthError("symmetric tokens are not accepted by this deployment")
            key = self._secret
        elif algorithm in _ASYMMETRIC:
            key = self._signing_key(jwt, token, header)
        else:
            raise AuthError("unsupported signing algorithm")
        try:
            claims = jwt.decode(
                token, key, algorithms=[algorithm], audience=self._audience, issuer=self._issuer,
                leeway=LEEWAY_SECONDS, options={"require": ["exp", "sub", "aud", "iss"]},
            )
        except jwt.PyJWTError:
            raise AuthError("token rejected") from None
        return _user_from(claims)

    def _signing_key(self, jwt, token: str, header: dict):
        try:
            import cryptography  # noqa: F401  (PyJWT needs it for ES256 / RS256)
        except ModuleNotFoundError:
            _LOG.error("the 'cryptography' package is required to verify asymmetric Supabase tokens")
            raise AuthUnavailable("cryptography is not installed") from None
        kid = header.get("kid")
        if not isinstance(kid, str) or not kid:
            raise AuthError("token has no key id")
        now = self._clock()
        with self._lock:
            until = self._unknown_kids.get(kid)
            if until is not None and now < until:
                raise AuthError("unknown signing key")
            if self._jwks is None:
                self._jwks = jwt.PyJWKClient(
                    f"{self._issuer}/.well-known/jwks.json",
                    cache_keys=True, lifespan=JWKS_LIFESPAN_SECONDS, timeout=5,
                )
            client = self._jwks
        try:
            return client.get_signing_key_from_jwt(token).key
        except jwt.PyJWKClientConnectionError:
            raise AuthUnavailable("signing keys could not be fetched") from None
        except jwt.PyJWKClientError:
            with self._lock:
                if len(self._unknown_kids) > 256:
                    self._unknown_kids.clear()
                self._unknown_kids[kid] = now + UNKNOWN_KID_SECONDS
            raise AuthError("unknown signing key") from None


def _user_from(claims: dict) -> AuthUser:
    subject = claims.get("sub")
    if (
        not isinstance(subject, str) or not subject or len(subject) > MAX_USER_ID_CHARS
        or any(ch.isspace() for ch in subject)
    ):
        raise AuthError("token has no usable subject")
    if claims.get("role") != "authenticated":
        raise AuthError("token is not a signed-in user token")
    if claims.get("is_anonymous") is True:
        raise AuthError("anonymous users are not accepted")
    email = claims.get("email")
    return AuthUser(user_id=subject, email=email if isinstance(email, str) else None)


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(status_code=401, detail=detail, headers={"WWW-Authenticate": "Bearer"})


def current_user(request: Request) -> AuthUser:
    """FastAPI dependency. 401 for any bad credential, 503 when tokens cannot be judged."""
    header = request.headers.get("authorization")
    if not header:
        raise _unauthorized(NEEDS_AUTH)
    scheme, _, token = header.partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not token:
        raise _unauthorized(NEEDS_AUTH)
    try:
        return request.app.state.auth.verify(token)
    except AuthError:
        raise _unauthorized(BAD_TOKEN) from None
    except AuthUnavailable as exc:
        _LOG.warning("authentication unavailable: %s", exc)
        raise HTTPException(status_code=503, detail=UNAVAILABLE) from None
