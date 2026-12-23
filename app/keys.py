"""Issue, list and revoke database API keys (shared by the API and the CLI).

CLI (needs database access, e.g. on the server; no API key required)::

    python -m app.keys create --role courier --subject <courier id> --name "Ana's phone"
    python -m app.keys create --role merchant --subject m-42 --name "shop integration" --days 90
    python -m app.keys list [--role courier] [--subject <id>]
    python -m app.keys revoke <key_id>

Rotation: create the new key, deploy it, then revoke the old one; both work
in between. Every issue and revocation is written to ``audit_log``.
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import ROLES, SCOPED_ROLES, generate_key, hash_secret, invalidate_key
from app.models import ApiKey, AuditLog, Courier, utcnow


class KeyError_(ValueError):
    """A key request that can't be honoured (bad role/subject, unknown key)."""


def issue_key(
    session: Session,
    *,
    role: str,
    subject_id: str | None,
    name: str,
    created_by: str,
    expires_at: datetime | None = None,
) -> tuple[ApiKey, str]:
    """Create a key; returns the row and the token (shown once, never stored)."""
    if role not in ROLES:
        raise KeyError_(f"role must be one of {', '.join(ROLES)}")
    if role in SCOPED_ROLES and not subject_id:
        raise KeyError_(f"a {role} key needs a subject (the {role} id)")
    if role not in SCOPED_ROLES and subject_id:
        raise KeyError_(f"a {role} key acts for the whole fleet; it takes no subject")
    if role == "courier" and session.get(Courier, subject_id) is None:
        raise KeyError_(f"courier {subject_id!r} does not exist")
    key_id, secret, token = generate_key()
    row = ApiKey(
        key_id=key_id,
        secret_hash=hash_secret(secret),
        name=name,
        role=role,
        subject_id=subject_id,
        created_at=utcnow(),
        created_by=created_by,
        expires_at=expires_at,
    )
    session.add(row)
    session.add(
        AuditLog(
            actor_principal=created_by,
            action="api_key.issue",
            target=key_id,
            detail={
                "role": role,
                "subject_id": subject_id,
                "name": name,
                "expires_at": expires_at.isoformat() if expires_at else None,
            },
        )  # fmt: skip
    )
    session.commit()
    return row, token


def revoke_key(session: Session, key_id: str, *, actor: str) -> ApiKey:
    row = session.get(ApiKey, key_id)
    if row is None:
        raise KeyError_(f"no key {key_id!r}")
    if row.revoked_at is None:
        row.revoked_at = utcnow()
        session.add(AuditLog(actor_principal=actor, action="api_key.revoke", target=key_id))
        session.commit()
    invalidate_key(key_id)
    return row


def list_keys(
    session: Session, *, role: str | None = None, subject_id: str | None = None
) -> list[ApiKey]:
    q = select(ApiKey).order_by(ApiKey.created_at, ApiKey.key_id)
    if role is not None:
        q = q.where(ApiKey.role == role)
    if subject_id is not None:
        q = q.where(ApiKey.subject_id == subject_id)
    return list(session.scalars(q))


def main(argv: list[str] | None = None) -> int:
    from app.database import SessionLocal, init_db

    parser = argparse.ArgumentParser(prog="python -m app.keys", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create")
    c.add_argument("--role", required=True, choices=ROLES)
    c.add_argument("--subject", default=None, help="courier or merchant id (scoped roles)")
    c.add_argument("--name", required=True)
    c.add_argument("--days", type=float, default=None, help="expire after this many days")
    ls = sub.add_parser("list")
    ls.add_argument("--role", choices=ROLES)
    ls.add_argument("--subject")
    r = sub.add_parser("revoke")
    r.add_argument("key_id")
    args = parser.parse_args(argv)

    init_db()
    with SessionLocal() as session:
        try:
            if args.cmd == "create":
                expires = utcnow() + timedelta(days=args.days) if args.days else None
                row, token = issue_key(
                    session, role=args.role, subject_id=args.subject, name=args.name,
                    created_by="cli", expires_at=expires,
                )  # fmt: skip
                subject = f" {row.subject_id}" if row.subject_id else ""
                print(f"key_id {row.key_id} ({row.role}{subject})")
                print("token (shown once; store it in a secret manager):")
                print(token)
            elif args.cmd == "list":
                for k in list_keys(session, role=args.role, subject_id=args.subject):
                    state = (
                        "revoked"
                        if k.revoked_at
                        else ("expired" if k.expires_at and k.expires_at <= utcnow() else "active")
                    )
                    print(f"{k.key_id}  {k.role:10} {k.subject_id or '-':20} {state:8} {k.name}")
            else:
                revoke_key(session, args.key_id, actor="cli")
                print(f"revoked {args.key_id}")
        except KeyError_ as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
