"""Command line tools.

  python -m app.cli create-owner --workspace acme --email you@acme.in      (runtime role)

  python -m app.cli ingest-file --tenant acme --data-source <id> --file data.jsonl [--snapshot]
      (runtime role; ``--file -`` reads standard input)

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
import json
import sys
import uuid
from dataclasses import asdict

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from app.auth.errors import ApiError
from app.auth.factory import build_auth_service
from app.config import ConfigError, get_settings
from app.db import build_engine, get_engine, system_session
from app.ingest.reader import read_batch
from app.ingest.service import MAX_BATCH, IngestFailed, ingest_batch
from app.models import Tenant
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


def ingest_file(args: argparse.Namespace) -> int:
    if args.file == "-":
        batch = read_batch(sys.stdin.buffer, MAX_BATCH)
    else:
        with open(args.file, "rb") as stream:
            batch = read_batch(stream, MAX_BATCH)
    engine = get_engine()
    with system_session(engine=engine) as session:
        tenant_id = session.execute(
            select(Tenant.id).where(Tenant.slug == args.tenant)
        ).scalar_one_or_none()
    if tenant_id is None:
        print("Error: unknown tenant", file=sys.stderr)
        return 1
    result = ingest_batch(
        tenant_id, args.data_source, batch,
        snapshot=args.snapshot, batch_id=args.batch_id, engine=engine,
    )  # fmt: skip
    print(json.dumps(asdict(result), indent=1, ensure_ascii=False))
    return 1 if result.rejected else 0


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
    ingest = commands.add_parser("ingest-file", help="load a JSON Lines file")
    ingest.add_argument("--tenant", required=True, help="workspace code (tenant slug)")
    ingest.add_argument("--data-source", required=True, type=uuid.UUID)
    ingest.add_argument("--file", required=True, help="path, or - for standard input")
    ingest.add_argument("--snapshot", action="store_true", help="the file is the whole source")
    ingest.add_argument("--batch-id", help="makes a repeated run a no-op")
    args = parser.parse_args(argv)
    handlers = {
        "create-owner": create_owner, "create-tenant": create_tenant,
        "suspend-tenant": change_status, "activate-tenant": change_status,
        "ingest-file": ingest_file,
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
    except IngestFailed as error:
        print(f"Error: {error}", file=sys.stderr)
    except OSError:
        print("Error: the file cannot be read", file=sys.stderr)
    except SQLAlchemyError:
        print("Error: the database request failed", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
