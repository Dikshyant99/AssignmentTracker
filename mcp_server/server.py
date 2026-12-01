from datetime import date
from typing import Literal
import os

from mcp.server.fastmcp import FastMCP, Context

from api_client import AssignmentAPI, APIError

# The name shown in Claude Desktop.
# host/port are only used for HTTP; stdio ignores them.
mcp = FastMCP("AssignmentTracker", host="0.0.0.0", port=8001)

# One API client used by all tools
api = AssignmentAPI()

# The only allowed status values
Status = Literal["pending", "in_progress", "done"]


def caller_key(ctx: Context) -> str:
    """Find the API key of whoever is calling this tool.

    HTTP (deployed): read it from the request's "Authorization: Bearer atk_..." header,
    so every user only ever sees their own assignments.
    stdio (local Claude Desktop): there is no HTTP request, so use API_KEY from .env.
    """
    request = ctx.request_context.request  # None when running over stdio
    if request is not None:
        auth = request.headers.get("authorization", "")
        if auth.lower().startswith("bearer "):
            return auth[7:].strip()
        raise APIError(
            "Missing API key. Connect with the header 'Authorization: Bearer atk_...'."
        )

    key = os.getenv("API_KEY")
    if not key:
        raise APIError("API_KEY is not set in mcp_server/.env")
    return key


@mcp.tool()
def get_today() -> str:
    """Get today's date (YYYY-MM-DD). Use this to work out what is due soon or overdue."""
    return date.today().isoformat()


@mcp.tool()
def list_assignments(ctx: Context, status: Status | None = None) -> list[dict]:
    """List the user's assignments, sorted by due date (soonest first).

    Args:
        status: Optional filter - "pending", "in_progress" or "done". Leave empty to get all.
    """
    params = {"status": status} if status else None
    return api.request("GET", "/assignments", key=caller_key(ctx), params=params)


@mcp.tool()
def get_assignment(ctx: Context, assignment_id: int) -> dict:
    """Get the full details of one assignment by its id."""
    return api.request("GET", f"/assignments/{assignment_id}", key=caller_key(ctx))


@mcp.tool()
def create_assignment(
    ctx: Context,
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
    return api.request("POST", "/assignments", key=caller_key(ctx), json=body)


@mcp.tool()
def update_assignment(
    ctx: Context,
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
        "PATCH", f"/assignments/{assignment_id}", key=caller_key(ctx), json=changes
    )


@mcp.tool()
def delete_assignment(ctx: Context, assignment_id: int) -> str:
    """Permanently delete an assignment. This cannot be undone.

    Always confirm with the user before calling this, and mention the assignment's title.
    """
    api.request("DELETE", f"/assignments/{assignment_id}", key=caller_key(ctx))
    return f"Assignment {assignment_id} was deleted."


if __name__ == "__main__":
    # "stdio" for Claude Desktop (default), "streamable-http" for a web server
    transport = os.getenv("MCP_TRANSPORT", "stdio")
    mcp.run(transport=transport)