import hashlib
import os
import secrets
from datetime import datetime, timedelta, timezone
from typing import Annotated


import jwt
from fastapi import Depends, HTTPException
from fastapi.security import OAuth2PasswordBearer
from jwt.exceptions import InvalidTokenError
from pwdlib import PasswordHash
from sqlmodel import Session, select

from database import get_session
from models import ApiKey, User

SECRET_KEY = os.getenv("SECRET_KEY")
ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = 60

password_hash = PasswordHash.recommended()  # uses Argon2

# Tokens come from the "Authorization: Bearer ..." header.
# tokenUrl powers the Authorize button in /docs.
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="auth/login")


# ---------- Passwords ----------

def hash_password(password: str) -> str:
    return password_hash.hash(password)


def verify_password(plain_password: str, hashed_password: str) -> bool:
    return password_hash.verify(plain_password, hashed_password)


# ---------- API keys ----------

API_KEY_PREFIX = "atk_"


def generate_api_key() -> str:
    """A long random key, e.g. atk_k3J9x... (shown to the user once)."""
    return API_KEY_PREFIX + secrets.token_urlsafe(32)


def hash_api_key(key: str) -> str:
    """SHA-256 is fine here: keys are random and long, unlike passwords."""
    return hashlib.sha256(key.encode()).hexdigest()


# ---------- Tokens ----------

def create_access_token(user_id: int) -> str:
    expire = datetime.now(timezone.utc) + timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    payload = {"sub": str(user_id), "exp": expire}
    return jwt.encode(payload, SECRET_KEY, algorithm=ALGORITHM)


def get_current_user(
    token: Annotated[str, Depends(oauth2_scheme)],
    session: Annotated[Session, Depends(get_session)],
) -> User:
    credentials_error = HTTPException(
        status_code=401,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )

    # ---- Option 1: API key (used by the MCP server / AI clients) ----
    if token.startswith(API_KEY_PREFIX):
        api_key = session.exec(
            select(ApiKey).where(ApiKey.key_hash == hash_api_key(token))
        ).first()
        if api_key is None:
            raise credentials_error

        api_key.last_used_at = datetime.now(timezone.utc)
        session.add(api_key)
        session.commit()

        user = session.get(User, api_key.user_id)
        if user is None:
            raise credentials_error
        return user

    # ---- Option 2: JWT from normal login (used by the frontend and /docs) ----
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        user_id = payload.get("sub")
        if user_id is None:
            raise credentials_error
    except InvalidTokenError:
        raise credentials_error

    user = session.get(User, int(user_id))
    if user is None:
        raise credentials_error
    return user


# Shortcut: "this endpoint needs a logged-in user"
CurrentUser = Annotated[User, Depends(get_current_user)]