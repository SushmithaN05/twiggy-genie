"""Authentication, password hashing (scrypt), opaque bearer tokens, and profile logic."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import DEFAULT_USER_BUDGET_INR
from app.models import AuthToken, User
from app.policy import VALID_DIETS, PolicyViolation, normalize_allergens

_SCRYPT_N = 2**14
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCRYPT_DKLEN = 32
_DEFAULT_TOKEN_TTL_DAYS = 30

_CITY_DEFAULT_ADDRESSES = {
    "Bengaluru": "12 MG Road, Bengaluru",
    "Mumbai": "45 Bandra West, Mumbai",
    "Delhi": "18 Connaught Place, New Delhi",
    "Hyderabad": "22 Jubilee Hills, Hyderabad",
    "Chennai": "14 T Nagar, Chennai",
    "Pune": "9 Koregaon Park, Pune",
}


class AuthError(ValueError):
    """Raised on authentication or registration failure."""

    def __init__(self, code: str, message: str, status_code: int = 401) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def hash_password(password: str) -> str:
    if not password or len(password) < 6:
        raise AuthError("weak_password", "Password must be at least 6 characters.", status_code=400)
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        dklen=_SCRYPT_DKLEN,
    )
    salt_b64 = base64.b64encode(salt).decode("ascii")
    digest_b64 = base64.b64encode(digest).decode("ascii")
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${salt_b64}${digest_b64}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        scheme, n_s, r_s, p_s, salt_b64, digest_b64 = stored_hash.split("$")
        if scheme != "scrypt":
            return False
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(digest_b64)
        actual = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=int(n_s),
            r=int(r_s),
            p=int(p_s),
            dklen=len(expected),
        )
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


def hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _validate_diet(diet: str) -> str:
    norm = diet.strip().lower()
    if norm not in VALID_DIETS:
        raise PolicyViolation(
            code="invalid_diet",
            message=f"Invalid diet '{diet}'. Must be one of: {', '.join(sorted(VALID_DIETS))}.",
        )
    return norm


def create_auth_token(session: Session, user_id: str, ttl_days: int = _DEFAULT_TOKEN_TTL_DAYS) -> str:
    raw_token = secrets.token_urlsafe(32)
    expires_at = datetime.now(timezone.utc) + timedelta(days=ttl_days)
    row = AuthToken(
        token_hash=hash_token(raw_token),
        user_id=user_id,
        expires_at=expires_at,
    )
    session.add(row)
    session.commit()
    return raw_token


def resolve_user_from_token(session: Session, raw_token: str | None) -> User | None:
    """Resolve the authenticated User in ONE single JOIN query."""
    if not raw_token or not raw_token.strip():
        return None
    stmt = (
        select(User, AuthToken.expires_at)
        .join(AuthToken, AuthToken.user_id == User.id)
        .where(AuthToken.token_hash == hash_token(raw_token.strip()))
    )
    row = session.execute(stmt).first()
    if row is None:
        return None
    user, expires_at = row
    if expires_at is not None:
        exp = expires_at if expires_at.tzinfo else expires_at.replace(tzinfo=timezone.utc)
        if exp <= datetime.now(timezone.utc):
            return None
    return user


def revoke_token(session: Session, raw_token: str) -> bool:
    token_row = session.get(AuthToken, hash_token(raw_token.strip()))
    if token_row is None:
        return False
    session.delete(token_row)
    session.commit()
    return True


def serialize_user(user: User) -> dict[str, Any]:
    return {
        "id": user.id,
        "email": user.email,
        "full_name": user.full_name,
        "address": user.address,
        "city": user.city,
        "diet": user.diet,
        "allergens": sorted(normalize_allergens(user.allergens)),
        "default_budget": int(user.default_budget),
    }


def signup_user(
    session: Session,
    *,
    email: str,
    password: str,
    address: str,
    city: str,
    full_name: str = "",
    diet: str = "veg",
    allergens: list[str] | None = None,
    default_budget: int = DEFAULT_USER_BUDGET_INR,
) -> tuple[User, str]:
    email_norm = email.strip().lower()
    if not email_norm or "@" not in email_norm:
        raise AuthError("invalid_email", "A valid email address is required.", status_code=400)
    if session.scalar(select(User.id).where(User.email == email_norm)) is not None:
        raise AuthError("email_taken", "An account with this email already exists.", status_code=409)
    if default_budget < 0:
        raise AuthError("invalid_budget", "Budget must be non-negative.", status_code=400)

    user = User(
        email=email_norm,
        password_hash=hash_password(password),
        full_name=full_name.strip(),
        address=address.strip(),
        city=city.strip(),
        diet=_validate_diet(diet),
        allergens=sorted(normalize_allergens(allergens)),
        default_budget=int(default_budget),
    )
    session.add(user)
    session.flush()
    raw_token = secrets.token_urlsafe(32)
    session.add(
        AuthToken(
            token_hash=hash_token(raw_token),
            user_id=user.id,
            expires_at=datetime.now(timezone.utc) + timedelta(days=_DEFAULT_TOKEN_TTL_DAYS),
        )
    )
    session.commit()
    session.refresh(user)
    return user, raw_token


def login_user(session: Session, *, email: str, password: str) -> tuple[User, str]:
    email_norm = email.strip().lower()
    user = session.scalar(select(User).where(User.email == email_norm))
    if user is None or not verify_password(password, user.password_hash):
        raise AuthError("invalid_credentials", "Invalid email or password.", status_code=401)
    token = create_auth_token(session, user.id)
    return user, token


def update_user_profile(
    session: Session,
    user: User,
    *,
    full_name: str | None = None,
    address: str | None = None,
    city: str | None = None,
    diet: str | None = None,
    allergens: list[str] | None = None,
    default_budget: int | None = None,
) -> User:
    if full_name is not None:
        user.full_name = full_name.strip()
    if address is not None:
        if not address.strip():
            raise AuthError("invalid_address", "Address cannot be empty.", status_code=400)
        user.address = address.strip()
    if city is not None:
        if not city.strip():
            raise AuthError("invalid_city", "City cannot be empty.", status_code=400)
        user.city = city.strip()
    if diet is not None:
        user.diet = _validate_diet(diet)
    if allergens is not None:
        user.allergens = sorted(normalize_allergens(allergens))
    if default_budget is not None:
        if default_budget < 0:
            raise AuthError("invalid_budget", "Budget must be non-negative.", status_code=400)
        user.default_budget = int(default_budget)
    session.commit()
    session.refresh(user)
    return user


def create_eval_user_and_token(
    session: Session,
    *,
    diet: str,
    allergens: list[str] | None = None,
    city: str = "Bengaluru",
    budget: int = DEFAULT_USER_BUDGET_INR,
) -> tuple[User, str]:
    """Create a fresh isolated user for evals/testing and return (user, bearer_token)."""
    diet_norm = _validate_diet(diet)
    city_clean = city.strip() or "Bengaluru"
    if budget < 0:
        raise AuthError("invalid_budget", "Budget must be non-negative.", status_code=400)

    suffix = secrets.token_hex(8)
    address = _CITY_DEFAULT_ADDRESSES.get(city_clean, f"1 Main Road, {city_clean}")
    random_pw = secrets.token_urlsafe(24)

    user = User(
        email=f"eval-{suffix}@twiggy.local",
        password_hash=hash_password(random_pw),
        full_name=f"Eval User {suffix[:6]}",
        address=address,
        city=city_clean,
        diet=diet_norm,
        allergens=sorted(normalize_allergens(allergens)),
        default_budget=int(budget),
    )
    session.add(user)
    session.flush()
    raw_token = secrets.token_urlsafe(32)
    session.add(
        AuthToken(
            token_hash=hash_token(raw_token),
            user_id=user.id,
            expires_at=datetime.now(timezone.utc) + timedelta(days=7),
        )
    )
    session.commit()
    session.refresh(user)
    return user, raw_token
