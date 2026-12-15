"""The ONE permission table. Routes declare what they need; the default is deny.

docs/auth.md contains a table generated from ROLE_PERMISSIONS, and a test fails if they differ.
"""

from __future__ import annotations

PERMISSIONS: tuple[str, ...] = (
    "parties:read",
    "parties:write",
    "parties:merge",
    "invoices:read",
    "invoices:write",
    "invoices:approve",
    "payments:read",
    "payments:record",
    "reminders:read",
    "reminders:configure",
    "inbox:read",
    "inbox:reply",
    "reports:read",
    "settings:read",
    "settings:manage",
    "users:manage",
    "apikeys:manage",
    "audit:read",
)

ROLES: tuple[str, ...] = ("owner", "accountant", "staff", "viewer")

# Higher number = more powerful. A user can never grant a role above their own.
ROLE_RANK = {"viewer": 1, "staff": 2, "accountant": 3, "owner": 4}

ROLE_PERMISSIONS: dict[str, frozenset[str]] = {
    "owner": frozenset(PERMISSIONS),
    "accountant": frozenset(
        {
            "parties:read",
            "parties:write",
            "parties:merge",
            "invoices:read",
            "invoices:write",
            "invoices:approve",
            "payments:read",
            "payments:record",
            "reminders:read",
            "reminders:configure",
            "inbox:read",
            "inbox:reply",
            "reports:read",
            "settings:read",
            "audit:read",
        }
    ),
    # Staff: parties, invoices (drafts; may approve: product-owner default), inbox.
    "staff": frozenset(
        {
            "parties:read",
            "parties:write",
            "invoices:read",
            "invoices:write",
            "invoices:approve",
            "inbox:read",
            "inbox:reply",
        }
    ),
    # Viewer: read-only on parties, invoices, payments and reports.
    "viewer": frozenset({"parties:read", "invoices:read", "payments:read", "reports:read"}),
}

API_KEY_SCOPES: tuple[str, ...] = ("agent:sync", "agent:heartbeat", "api:read")


def permissions_for(role: str) -> frozenset[str]:
    """Unknown roles get nothing (default deny)."""
    return ROLE_PERMISSIONS.get(role, frozenset())


def can_assign_role(actor_role: str, target_role: str) -> bool:
    """Only owners manage users, and nobody can grant a role above their own."""
    if "users:manage" not in permissions_for(actor_role):
        return False
    return ROLE_RANK.get(target_role, 99) <= ROLE_RANK.get(actor_role, 0)


def permission_table_markdown() -> str:
    """Markdown table (rows = permissions, columns = roles) used in docs/auth.md."""
    header = "| Permission | " + " | ".join(ROLES) + " |"
    divider = "|---|" + "---|" * len(ROLES)
    rows = [
        f"| `{p}` | " + " | ".join("yes" if p in ROLE_PERMISSIONS[r] else "-" for r in ROLES) + " |"
        for p in PERMISSIONS
    ]
    return "\n".join([header, divider, *rows])
