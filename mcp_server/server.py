from datetime import date
from typing import Literal
import os

from mcp.server.fastmcp import FastMCP
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions

from api_client import AssignmentAPI, APIError

# Public address of the deployed server, e.g. https://54-153-153-92.sslip.io
# Set  -> OAuth is on: users connect via "Add custom connector" and log in.
# Unset -> no OAuth (local use): the key comes from API_KEY in .env.
PUBLIC_URL = os.getenv("PUBLIC_URL")

if PUBLIC_URL:
    from oauth_provider import AssignmentOAuthProvider

    oauth = AssignmentOAuthProvider(PUBLIC_URL)
    mcp = FastMCP(
        "AssignmentTracker",
        host="0.0.0.0",
        port=8001,
        auth_server_provider=oauth,
        auth=AuthSettings(
            issuer_url=PUBLIC_URL,
            resource_server_url=f"{PUBLIC_URL}/mcp",
            client_registration_options=ClientRegistrationOptions(enabled=True),
            validate_token_resource=False,
        ),
    )
    # Our login page (part of the OAuth flow, so it doesn't need a token)
    mcp.custom_route("/oauth/login", methods=["GET", "POST"])(oauth.login_page)
else:
    # The name shown in Claude Desktop.
    # host/port are only used for HTTP; stdio ignores them.
    mcp = FastMCP("AssignmentTracker", host="0.0.0.0", port=8001)

# One API client used by all tools
api = AssignmentAPI()

# The only allowed status values
Status = Literal["pending", "in_progress", "done"]


def caller_key() -> str:
    """The API key of whoever is calling this tool.

    Deployed (OAuth): the SDK has already checked the caller's token - it is their API key.
    Local (stdio): use API_KEY from .env.
    """
    token = get_access_token()
    if token is not None:
        return token.token

    key = os.getenv("API_KEY")
    if not key:
        raise APIError("Not signed in: API_KEY is not set in mcp_server/.env")
    return key


@mcp.tool()
def get_today() -> str:
    """Get today's date (YYYY-MM-DD). Use this to work out what is due soon or overdue."""
    return date.today().isoformat()


@mcp.tool()
def list_assignments(status: Status | None = None) -> list[dict]:
    """List the user's assignments, sorted by due date (soonest first).

    Args:
        status: Optional filter - "pending", "in_progress" or "done". Leave empty to get all.
    """
    params = {"status": status} if status else None
    return api.request("GET", "/assignments", key=caller_key(), params=params)


@mcp.tool()
def get_assignment(assignment_id: int) -> dict:
    """Get the full details of one assignment by its id."""
    return api.request("GET", f"/assignments/{assignment_id}", key=caller_key())


@mcp.tool()
def create_assignment(
    title: str,
    subject: str,
    due_date: date,
    status: Status = "pending",
    notes: str | None = None,
) -> dict:
    """Create a new assignment for the user.

    Args:
        title: Short name of the assignment, e.g. "Database Lab Report".
        subject: The course or subject, e.g. "DBMS".
        due_date: The deadline as YYYY-MM-DD. If the user says something like
            "next Friday", call get_today first and work out the date.
        status: "pending" (default), "in_progress" or "done".
        notes: Optional extra details.
    """
    body = {
        "title": title,
        "subject": subject,
        "due_date": due_date.isoformat(),
        "status": status,
        "notes": notes,
    }
    return api.request("POST", "/assignments", key=caller_key(), json=body)


@mcp.tool()
def update_assignment(
    assignment_id: int,
    title: str | None = None,
    subject: str | None = None,
    due_date: date | None = None,
    status: Status | None = None,
    notes: str | None = None,
    clear_notes: bool = False,
) -> dict:
    """Update an existing assignment. Only pass the fields that should change.

    For example, to mark assignment 3 as done, pass assignment_id=3 and status="done".
    If you don't know the id, call list_assignments first to find it.
    To remove the notes entirely, pass clear_notes=True (and leave notes empty).
    """
    if clear_notes and notes is not None:
        raise ValueError("Pass either notes or clear_notes=True, not both.")

    changes = {
        "title": title,
        "subject": subject,
        "due_date": due_date.isoformat() if due_date else None,
        "status": status,
        "notes": notes,
    }

    # Keep only the fields that were actually given
    changes = {key: value for key, value in changes.items() if value is not None}
    if clear_notes:
        changes["notes"] = None  # explicit null tells the API to clear it

    if not changes:
        raise ValueError("Nothing to update - pass at least one field to change.")

    return api.request(
        "PATCH", f"/assignments/{assignment_id}", key=caller_key(), json=changes
    )


@mcp.tool()
def delete_assignment(assignment_id: int) -> str:
    """Permanently delete an assignment. This cannot be undone.

    Always confirm with the user before calling this, and mention the assignment's title.
    """
    api.request("DELETE", f"/assignments/{assignment_id}", key=caller_key())
    return f"Assignment {assignment_id} was deleted."


if __name__ == "__main__":
    # "stdio" for Claude Desktop (default), "streamable-http" for a web server
    transport = os.getenv("MCP_TRANSPORT", "stdio")
    mcp.run(transport=transport)