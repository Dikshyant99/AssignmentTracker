import os
from pathlib import Path

import httpx
from dotenv import load_dotenv


# Load mcp_server/.env (works no matter which folder you run from)
load_dotenv(Path(__file__).parent / ".env")
API_BASE_URL = os.getenv("API_BASE_URL", "http://localhost:8000")


class APIError(Exception):
    """An error from the Assignment Tracker API"""


class AssignmentAPI:
    def __init__(self):
        # One client reused for every request
        self.client = httpx.Client(base_url=API_BASE_URL, timeout=10.0)

    # ---------- Main method every tool will use ----------
    def request(self, method: str, path: str, key: str, **kwargs):
        headers = {"Authorization": f"Bearer {key}"}
        try:
            response = self.client.request(method, path, headers=headers, **kwargs)
        except httpx.ConnectError:
            raise APIError(
                f"Can't reach the API at {API_BASE_URL}. Is 'docker compose up' running?"
            )

        if response.status_code == 401:
            raise APIError("Invalid or revoked API key. Create a new one and reconnect.")
        if response.status_code >= 400:
            raise APIError(self._error_message(response))
        if response.status_code == 204:  # DELETE returns no body
            return None
        return response.json()

    # ---------- Helpers ----------
    @staticmethod
    def _error_message(response: httpx.Response) -> str:
        try:
            detail = response.json().get("detail")
        except ValueError:
            return f"HTTP {response.status_code}"
        # 422 validation errors come as a list
        if isinstance(detail, list):
            return "; ".join(f"{d['loc'][-1]}: {d['msg']}" for d in detail)
        return str(detail) if detail else f"HTTP {response.status_code}"