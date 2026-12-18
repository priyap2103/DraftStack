"""Phase 7: checking login tokens. No network and no database: tokens are signed here with throw-away keys."""
import time
from uuid import uuid4

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from app.auth import AuthError, AuthUnavailable, SupabaseTokenVerifier, build_verifier
from app.config import Settings

URL = "https://fakeproject.supabase.co"
ISS = f"{URL}/auth/v1"
SECRET = "a-long-throwaway-shared-secret-for-tests-only-0123456789-0123456789-abcdefgh"

KEY = ec.generate_private_key(ec.SECP256R1())
OTHER_KEY = ec.generate_private_key(ec.SECP256R1())
PUBLIC = KEY.public_key()
PRIVATE_PEM = KEY.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
PUBLIC_PEM = PUBLIC.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)


def claims(**over):
    base = {"sub": str(uuid4()), "email": "Priya@Example.com", "aud": "authenticated", "iss": ISS, "exp": int(time.time()) + 600}
    base.update(over)
    return {k: v for k, v in base.items() if v is not None}


def es256(payload, key=KEY):
    return jwt.encode(payload, key, algorithm="ES256", headers={"kid": "k1"})


def verifier(**kw):
    return SupabaseTokenVerifier(URL, key_resolver=lambda token: PUBLIC, **kw)


def test_a_valid_token_gives_the_user_id_and_a_lowercase_email():
    c = claims()
    user = verifier().verify(es256(c))
    assert str(user.id) == c["sub"] and user.email == "priya@example.com"


@pytest.mark.parametrize("bad", [
    claims(exp=int(time.time()) - 10),                 # expired
    claims(aud="somebody-else"),                       # wrong audience
    claims(iss="https://evil.example.com/auth/v1"),    # wrong issuer
    claims(sub="not-a-uuid"),                          # sub must be a UUID
    claims(exp=None),                                  # no expiry at all
    claims(sub=None),
    claims(email=None),                                # no e-mail
    claims(is_anonymous=True),                         # anonymous sign-in
])
def test_bad_claims_are_refused(bad):
    with pytest.raises(AuthError):
        verifier().verify(es256(bad))


def test_a_token_signed_with_another_key_is_refused():
    with pytest.raises(AuthError):
        verifier().verify(es256(claims(), key=OTHER_KEY))


def test_a_tampered_payload_is_refused():
    head, _, sig = es256(claims()).split(".")
    forged = jwt.encode(claims(sub=str(uuid4())), KEY, algorithm="ES256").split(".")[1]
    with pytest.raises(AuthError):
        verifier().verify(f"{head}.{forged}.{sig}")


def test_alg_none_is_refused():
    unsigned = jwt.encode(claims(), None, algorithm="none")
    with pytest.raises(AuthError):
        verifier(shared_secret=SECRET).verify(unsigned)


def test_algorithm_confusion_is_refused():
    """The attacker signs with HS256 using the PUBLIC key as the password. Without a configured shared secret we must not
    accept HS256 at all, and we must never check an HS256 token with the public key."""
    forged = _hs256_with(PUBLIC_PEM)
    with pytest.raises(AuthError):
        verifier().verify(forged)
    with pytest.raises(AuthError):                 # even if a different shared secret IS configured
        verifier(shared_secret=SECRET).verify(forged)


def _hs256_with(key_bytes: bytes) -> str:
    # PyJWT itself refuses to sign HS256 with a PEM key, so build the token by hand, as an attacker would.
    import base64, hashlib, hmac, json
    b64 = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=").decode()
    head = b64(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    body = b64(json.dumps(claims()).encode())
    sig = b64(hmac.new(key_bytes, f"{head}.{body}".encode(), hashlib.sha256).digest())
    return f"{head}.{body}.{sig}"


def test_legacy_shared_secret_tokens_work_only_when_a_secret_is_configured():
    token = jwt.encode(claims(), SECRET, algorithm="HS256")
    assert verifier(shared_secret=SECRET).verify(token).email == "priya@example.com"
    with pytest.raises(AuthError):
        verifier().verify(token)                                   # no secret configured: HS256 is not accepted
    with pytest.raises(AuthError):
        verifier(shared_secret="the-wrong-secret-the-wrong-secret-12345").verify(token)


def test_other_algorithms_are_refused():
    token = jwt.encode(claims(), SECRET, algorithm="HS512")
    with pytest.raises(AuthError):
        verifier(shared_secret=SECRET).verify(token)


@pytest.mark.parametrize("garbage", ["", "abc", "a.b.c", "Bearer x", "x" * 5000])
def test_garbage_is_refused(garbage):
    with pytest.raises(AuthError):
        verifier().verify(garbage)


def test_an_unknown_signing_key_is_a_plain_auth_error_not_a_crash():
    def resolver(token):
        raise jwt.PyJWKClientError("kid not found")
    with pytest.raises(AuthError):
        SupabaseTokenVerifier(URL, key_resolver=resolver).verify(es256(claims()))


def test_an_unreachable_key_server_is_reported_as_unavailable_not_as_a_bad_token():
    def resolver(token):
        raise jwt.exceptions.PyJWKClientConnectionError("down")
    with pytest.raises(AuthUnavailable):
        SupabaseTokenVerifier(URL, key_resolver=resolver).verify(es256(claims()))


def test_error_messages_never_contain_the_token():
    token = es256(claims(aud="nope"))
    with pytest.raises(AuthError) as exc:
        verifier().verify(token)
    assert token not in str(exc.value) and token.split(".")[1] not in str(exc.value)


def test_without_supabase_url_login_is_unavailable():
    with pytest.raises(AuthUnavailable):
        build_verifier(Settings(_env_file=None, supabase_url=None))


def test_the_verifier_is_built_from_settings_without_exposing_the_secret():
    s = Settings(_env_file=None, supabase_url=URL, supabase_jwt_secret=SECRET)
    assert SECRET not in repr(s)
    assert build_verifier(s).verify(jwt.encode(claims(), SECRET, algorithm="HS256")).email == "priya@example.com"
