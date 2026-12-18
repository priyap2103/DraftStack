"""Checking WHO is calling the API.

The browser logs in with Supabase and sends the access token (a JWT) in the header  Authorization: Bearer <token>.
This file decides whether to believe it. The rules, each of which has a test:
  * The signature must be valid. Supabase projects sign in one of two ways:
      - newer projects: an asymmetric key pair (ES256 or RS256). We download the PUBLIC keys from the project (JWKS) and
        check the signature with them. We hold no secret.
      - older projects: a shared secret (HS256). Only used when SUPABASE_JWT_SECRET is set.
  * The algorithm is chosen from a short allow-list, NEVER taken on trust from the token. "alg: none" and every other
    algorithm are refused. A token that claims HS256 is never checked with a public key (that is the "algorithm confusion"
    attack, where an attacker signs with the public key used as a password).
  * exp (not expired), aud (the right audience), iss (our project) and sub (the user id) must all be present and correct.
  * The user id is `sub`, and it must be a UUID. This is the ONLY place a user id comes from.
  * Anonymous sign-ins (no e-mail) are refused: every user needs a profile with an address.
Error messages are short and generic: they never contain the token, and never say which check failed in a way that helps a guesser.
"""
import logging
from dataclasses import dataclass
from typing import Callable, Protocol
from uuid import UUID

import jwt
from jwt import PyJWKClient
from jwt.exceptions import PyJWKClientConnectionError

from app.config import Settings

log = logging.getLogger(__name__)

ASYMMETRIC_ALGORITHMS = ("ES256", "RS256")   # public-key signatures (the JWKS keys)
SHARED_SECRET_ALGORITHM = "HS256"            # only when SUPABASE_JWT_SECRET is configured


class AuthError(Exception):
    """The token is missing, invalid or not allowed. The message is safe to show."""


class AuthUnavailable(Exception):
    """We could not check the token right now (for example the key server cannot be reached). Not the caller's fault."""


@dataclass(frozen=True)
class AuthUser:
    id: UUID
    email: str


class TokenVerifier(Protocol):
    def verify(self, token: str) -> AuthUser: ...


class SupabaseTokenVerifier:
    """Verifies Supabase access tokens.

    `key_resolver` turns a token into the public key to check it with. In production it downloads the project's keys (and caches
    them). Tests pass their own, so no network is needed.
    """

    def __init__(self, supabase_url: str, shared_secret: str | None = None, audience: str = "authenticated",
                 key_resolver: Callable[[str], object] | None = None):
        base = supabase_url.rstrip("/")
        self.issuer = f"{base}/auth/v1"
        self.audience = audience
        self._shared_secret = shared_secret or None
        if key_resolver is None:
            client = PyJWKClient(f"{self.issuer}/.well-known/jwks.json", cache_keys=True, timeout=10)
            key_resolver = lambda token: client.get_signing_key_from_jwt(token).key  # noqa: E731
        self._resolve_key = key_resolver

    def _key_for(self, token: str, alg: str):
        if alg in ASYMMETRIC_ALGORITHMS:
            try:
                return self._resolve_key(token)
            except PyJWKClientConnectionError:
                raise AuthUnavailable("The login service could not be reached.") from None
            except Exception:
                raise AuthError("Invalid token.") from None
        if alg == SHARED_SECRET_ALGORITHM and self._shared_secret:
            return self._shared_secret
        raise AuthError("Invalid token.")

    def verify(self, token: str) -> AuthUser:
        try:
            alg = jwt.get_unverified_header(token).get("alg")
        except jwt.PyJWTError:
            raise AuthError("Invalid token.") from None
        if not isinstance(alg, str):
            raise AuthError("Invalid token.")
        key = self._key_for(token, alg)
        try:
            claims = jwt.decode(token, key, algorithms=[alg], audience=self.audience, issuer=self.issuer,
                                options={"require": ["exp", "sub", "aud", "iss"]})
        except jwt.ExpiredSignatureError:
            raise AuthError("The login has expired. Sign in again.") from None
        except jwt.PyJWTError:
            raise AuthError("Invalid token.") from None
        try:
            user_id = UUID(str(claims["sub"]))
        except ValueError:
            raise AuthError("Invalid token.") from None
        email = claims.get("email")
        if claims.get("is_anonymous") or not isinstance(email, str) or "@" not in email:
            raise AuthError("A signed-in user with an e-mail address is required.")
        return AuthUser(id=user_id, email=email.strip().lower())


def build_verifier(settings: Settings) -> TokenVerifier:
    if not settings.supabase_url:
        raise AuthUnavailable("Login is not configured (SUPABASE_URL is not set).")
    secret = settings.supabase_jwt_secret.get_secret_value() if settings.supabase_jwt_secret else None
    return SupabaseTokenVerifier(settings.supabase_url, secret, settings.supabase_jwt_audience)
