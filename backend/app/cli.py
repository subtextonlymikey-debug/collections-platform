"""Command line tools.

  python -m app.cli create-owner --workspace acme --email you@acme.in      (runtime role)

Operator commands use the OWNER database role, so run them in the one-shot migrate container:

  docker compose run --rm migrate python -m app.cli create-tenant --slug acme --name "Acme" \
      --owner-email you@acme.in
  docker compose run --rm migrate python -m app.cli suspend-tenant --slug acme
  docker compose run --rm migrate python -m app.cli activate-tenant --slug acme

The password is asked for interactively (never an argument). ``--password-stdin`` reads one line
from standard input for scripted setups.
"""

from __future__ import annotations

import argparse
import getpass
import sys

from sqlalchemy.exc import IntegrityError

from app.auth.errors import ApiError
from app.auth.factory import build_auth_service
from app.config import ConfigError, get_settings
from app.db import build_engine
from app.tenants import operator
from app.tenants.validation import ValidationFailure


def _read_password(from_stdin: bool) -> str:
    if from_stdin:
        return sys.stdin.readline().rstrip("\r\n")
    first = getpass.getpass("Password: ")
    if first != getpass.getpass("Repeat password: "):
        raise ApiError("Passwords do not match")
    return first


def create_owner(args: argparse.Namespace) -> int:
    service = build_auth_service(get_settings())
    password = _read_password(args.password_stdin)
    user_id = service.create_owner(
        workspace=args.workspace,
        email=args.email,
        name=args.name,
        password=password,
        create_workspace_name=args.create_workspace,
    )
    print(f"Owner created: {args.email} in workspace {args.workspace} (user id {user_id})")
    return 0


def _owner_service():
    """An auth service on the OWNER role (operator commands only)."""
    settings = get_settings()
    if not settings.database_url:
        raise ApiError(
            "DATABASE_URL (the owner role) is not set. Run operator commands with "
            "`docker compose run --rm migrate python -m app.cli ...`"
        )
    return build_auth_service(settings, build_engine(settings.database_url, settings))


def create_tenant(args: argparse.Namespace) -> int:
    service = _owner_service()
    password = _read_password(args.password_stdin)
    operator.create_tenant(
        service, slug=args.slug, name=args.name, owner_email=args.owner_email,
        owner_name=args.owner_name, password=password,
    )  # fmt: skip
    print(f"Tenant created: {args.slug} (owner {args.owner_email})")
    return 0


def change_status(args: argparse.Namespace) -> int:
    status = "suspended" if args.command == "suspend-tenant" else "active"
    changed = operator.set_status(_owner_service(), slug=args.slug, status=status)
    note = f"Tenant {args.slug}: {status}" if changed else f"Tenant {args.slug} already {status}"
    print(note)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    commands = parser.add_subparsers(dest="command", required=True)
    owner = commands.add_parser("create-owner", help="create the first owner of a workspace")
    owner.add_argument("--workspace", required=True, help="workspace code (tenant slug)")
    owner.add_argument("--email", required=True)
    owner.add_argument("--name", default="Owner")
    owner.add_argument(
        "--create-workspace", metavar="COMPANY_NAME",
        help="create the workspace too if it does not exist yet",
    )  # fmt: skip
    owner.add_argument("--password-stdin", action="store_true", help="read the password from stdin")
    tenant = commands.add_parser("create-tenant", help="create a tenant with its first owner")
    tenant.add_argument("--slug", required=True, help="workspace code used to log in")
    tenant.add_argument("--name", required=True, help="company name")
    tenant.add_argument("--owner-email", required=True)
    tenant.add_argument("--owner-name", default="Owner")
    tenant.add_argument("--password-stdin", action="store_true", help="password from stdin")
    for command, text in (("suspend-tenant", "suspend"), ("activate-tenant", "activate")):
        sub = commands.add_parser(command, help=f"{text} a tenant")
        sub.add_argument("--slug", required=True)
    args = parser.parse_args(argv)
    handlers = {
        "create-owner": create_owner, "create-tenant": create_tenant,
        "suspend-tenant": change_status, "activate-tenant": change_status,
    }  # fmt: skip
    try:
        return handlers[args.command](args)
    except ValidationFailure as error:
        print(f"Error: {error.field}: {error.message}", file=sys.stderr)
    except ConfigError as error:
        print(f"\n{error}\n", file=sys.stderr)
    except ApiError as error:
        print(f"Error: {error.message}", file=sys.stderr)
    except IntegrityError:
        print("Error: the workspace code or e-mail is invalid or already used", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
