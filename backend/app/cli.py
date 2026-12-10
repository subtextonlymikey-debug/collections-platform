"""Command line tools:  python -m app.cli create-owner --workspace acme --email you@acme.in

The password is asked for interactively (never an argument). ``--password-stdin`` reads one line
from standard input for scripted setups. Runs as the restricted application role.
"""

from __future__ import annotations

import argparse
import getpass
import sys

from sqlalchemy.exc import IntegrityError

from app.auth.errors import ApiError
from app.auth.factory import build_auth_service
from app.config import ConfigError, get_settings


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
    args = parser.parse_args(argv)
    try:
        return create_owner(args)
    except ConfigError as error:
        print(f"\n{error}\n", file=sys.stderr)
    except ApiError as error:
        print(f"Error: {error.message}", file=sys.stderr)
    except IntegrityError:
        print("Error: the workspace code or e-mail is invalid or already used", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
