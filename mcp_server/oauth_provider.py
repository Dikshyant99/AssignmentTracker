"""OAuth login for the MCP server.

This lets users connect from Claude's "Add custom connector" by just logging in -
no API keys to copy, no config files to edit.

The MCP SDK handles the OAuth protocol itself (discovery files, /register,
/authorize, /token, PKCE checks). We only fill in the app-specific parts:

  1. Claude registers itself             -> register_client()
  2. Claude sends the user to /authorize -> authorize() sends them to our login page
  3. User logs in on /oauth/login        -> we log in to the backend, create an API key
                                            for them, and send Claude a one-time code
  4. Claude swaps the code for a token   -> exchange_authorization_code()
     The token Claude receives IS that user's API key (atk_...).
  5. Every MCP request                   -> load_access_token() asks the backend
                                            whether the key is still valid
"""
import html
import json
import os
import secrets
import time
from pathlib import Path

import httpx
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    RefreshToken,
    TokenError,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

API_BASE_URL = os.getenv("API_BASE_URL", "http://localhost:8000")
# Registered clients (e.g. Claude) are saved here so they survive restarts
CLIENTS_FILE = Path(os.getenv("OAUTH_CLIENTS_FILE", "/data/oauth_clients.json"))
LOGIN_LIFETIME = 600  # seconds the login page link stays valid
CODE_LIFETIME = 300   # seconds Claude has to swap the code for a token


class KeyAuthorizationCode(AuthorizationCode):
    """An authorization code that also remembers the API key it will be swapped for."""
    api_key: str


class AssignmentOAuthProvider:
    def __init__(self, public_url: str):
        self.public_url = public_url.rstrip("/")
        self.clients: dict[str, OAuthClientInformationFull] = self._load_clients()
        # login_id -> (client, params, expires_at): people who are on the login page
        self.pending_logins: dict[str, tuple[OAuthClientInformationFull, AuthorizationParams, float]] = {}
        # code -> authorization code waiting to be swapped for a token
        self.codes: dict[str, KeyAuthorizationCode] = {}

    # ---------- 1. Client registration ----------
    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        return self.clients.get(client_id)

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        self.clients[client_info.client_id] = client_info
        self._save_clients()

    # ---------- 2. Authorize: send the user to our login page ----------
    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        login_id = secrets.token_urlsafe(32)
        self.pending_logins[login_id] = (client, params, time.time() + LOGIN_LIFETIME)
        return f"{self.public_url}/oauth/login?id={login_id}"

    # ---------- 3. The login page (GET shows the form, POST checks it) ----------
    async def login_page(self, request: Request) -> Response:
        if request.method == "GET":
            login_id = request.query_params.get("id", "")
        else:
            form = await request.form()
            login_id = str(form.get("id", ""))

        pending = self._get_pending_login(login_id)
        if pending is None:
            return HTMLResponse(
                _page("Link expired", "<p>This login link has expired. Go back to Claude and connect again.</p>"),
                status_code=400,
            )
        client, params, _ = pending
        app_name = client.client_name or "An AI app"

        if request.method == "GET":
            return HTMLResponse(_login_form(login_id, app_name))

        email = str(form.get("email", "")).strip()
        password = str(form.get("password", ""))

        async with httpx.AsyncClient(base_url=API_BASE_URL, timeout=10.0) as api:
            # Check the email + password with the backend
            response = await api.post("/auth/login", data={"username": email, "password": password})
            if response.status_code != 200:
                return HTMLResponse(_login_form(login_id, app_name, error="Incorrect email or password."), status_code=401)
            jwt_token = response.json()["access_token"]

            # Create an API key for this user - this becomes Claude's access token
            response = await api.post(
                "/api-keys",
                json={"name": f"Connector: {app_name}"[:100]},
                headers={"Authorization": f"Bearer {jwt_token}"},
            )
            response.raise_for_status()
            api_key = response.json()["key"]

        # One-time code that Claude will swap for the key
        del self.pending_logins[login_id]
        code = secrets.token_urlsafe(32)
        self.codes[code] = KeyAuthorizationCode(
            code=code,
            scopes=params.scopes or [],
            expires_at=time.time() + CODE_LIFETIME,
            client_id=client.client_id,
            code_challenge=params.code_challenge,
            redirect_uri=params.redirect_uri,
            redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
            resource=params.resource,
            api_key=api_key,
        )
        # Send the browser back to Claude with the code
        return RedirectResponse(
            construct_redirect_uri(str(params.redirect_uri), code=code, state=params.state),
            status_code=302,
        )

    # ---------- 4. Swap the code for a token ----------
    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> KeyAuthorizationCode | None:
        code = self.codes.get(authorization_code)
        if code is None or code.client_id != client.client_id:
            return None
        return code

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: KeyAuthorizationCode
    ) -> OAuthToken:
        self.codes.pop(authorization_code.code, None)  # a code works only once
        return OAuthToken(
            access_token=authorization_code.api_key,
            token_type="Bearer",
            scope=" ".join(authorization_code.scopes) or None,
        )

    # We don't issue refresh tokens: the API key stays valid until the user revokes it
    async def load_refresh_token(self, client: OAuthClientInformationFull, refresh_token: str) -> RefreshToken | None:
        return None

    async def exchange_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: RefreshToken, scopes: list[str]
    ) -> OAuthToken:
        raise TokenError("invalid_grant", "Refresh tokens are not supported")

    # ---------- 5. Check the token on every MCP request ----------
    async def load_access_token(self, token: str) -> AccessToken | None:
        if not token.startswith("atk_"):
            return None
        async with httpx.AsyncClient(base_url=API_BASE_URL, timeout=10.0) as api:
            response = await api.get("/auth/me", headers={"Authorization": f"Bearer {token}"})
        if response.status_code != 200:
            return None  # unknown or revoked key -> 401, Claude asks the user to log in again
        return AccessToken(
            token=token,
            client_id="assignment-tracker",
            scopes=[],
            subject=str(response.json()["id"]),
        )

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        pass  # users revoke keys in the app instead

    # ---------- Helpers ----------
    def _get_pending_login(self, login_id: str):
        now = time.time()
        # Forget expired logins and codes
        for key in [k for k, (_, _, exp) in self.pending_logins.items() if exp < now]:
            del self.pending_logins[key]
        for key in [k for k, c in self.codes.items() if c.expires_at < now]:
            del self.codes[key]
        return self.pending_logins.get(login_id)

    def _load_clients(self) -> dict[str, OAuthClientInformationFull]:
        if not CLIENTS_FILE.exists():
            return {}
        data = json.loads(CLIENTS_FILE.read_text())
        return {cid: OAuthClientInformationFull.model_validate(info) for cid, info in data.items()}

    def _save_clients(self) -> None:
        CLIENTS_FILE.parent.mkdir(parents=True, exist_ok=True)
        CLIENTS_FILE.write_text(json.dumps({cid: c.model_dump(mode="json") for cid, c in self.clients.items()}))


# ---------- HTML ----------
def _page(title: str, body: str) -> str:
    return f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)}</title>
<style>
  body {{ font-family: system-ui, sans-serif; background: #f4f5f7; display: flex;
         justify-content: center; align-items: center; min-height: 100vh; margin: 0; }}
  .card {{ background: white; padding: 32px; border-radius: 12px; width: 340px;
          box-shadow: 0 4px 20px rgba(0,0,0,.08); }}
  h1 {{ font-size: 20px; margin-top: 0; }}
  label {{ display: block; margin-top: 14px; font-size: 14px; }}
  input {{ width: 100%; padding: 10px; margin-top: 4px; box-sizing: border-box;
          border: 1px solid #ccc; border-radius: 6px; }}
  button {{ width: 100%; margin-top: 20px; padding: 11px; border: 0; border-radius: 6px;
           background: #2563eb; color: white; font-size: 15px; cursor: pointer; }}
  .error {{ color: #b91c1c; font-size: 14px; }}
  .muted {{ color: #666; font-size: 14px; }}
</style></head><body><div class="card">{body}</div></body></html>"""


def _login_form(login_id: str, app_name: str, error: str | None = None) -> str:
    error_html = f'<p class="error">{html.escape(error)}</p>' if error else ""
    return _page("Connect to Assignment Tracker", f"""
  <h1>Connect to Assignment Tracker</h1>
  <p class="muted"><b>{html.escape(app_name)}</b> wants to view and manage your assignments.
  Log in to allow it.</p>
  {error_html}
  <form method="post" action="/oauth/login">
    <input type="hidden" name="id" value="{html.escape(login_id)}">
    <label>Email <input type="email" name="email" required autofocus></label>
    <label>Password <input type="password" name="password" required></label>
    <button type="submit">Log in and allow</button>
  </form>""")
