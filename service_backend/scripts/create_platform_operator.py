"""Create the FIRST platform operator (Platform Admin) on a fresh deployment.

Boot seeding never creates users in production, so the first operator login is
made once, explicitly:

    python -m scripts.create_platform_operator <email> [--name NAME]

The password is read from ``PLATFORM_OPERATOR_PASSWORD`` when set, otherwise
prompted for twice (hidden input - preferred, it leaves nothing in the
environment or shell history). It must meet the server password policy.
Refuses when the platform tenant already has a user - later operators are
managed from inside the platform. Run after ``bootstrap_db``.
"""
import argparse
import getpass
import os
import sys
from typing import Callable, List, Optional

from pydantic import EmailStr, TypeAdapter, ValidationError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.models import PLATFORM_TENANT_ID, Tenant, User
from app.schemas.password import (
    PASSWORD_MAX_LENGTH,
    PASSWORD_MIN_LENGTH,
    validate_password_strength,
)
from app.seed import PlatformOperatorExists, create_platform_operator

PASSWORD_ENV = "PLATFORM_OPERATOR_PASSWORD"
# Same validator the login schema uses (LoginRequest.email: EmailStr), so an
# address accepted here can always sign in.
_EMAIL = TypeAdapter(EmailStr)


def _read_password() -> Optional[str]:
    from_env = os.environ.get(PASSWORD_ENV)
    if from_env:
        return from_env
    first = getpass.getpass("Operator password: ")
    second = getpass.getpass("Repeat password: ")
    if first != second:
        print("error: passwords do not match", file=sys.stderr)
        return None
    return first


def _policy_error(password: str) -> Optional[str]:
    if not PASSWORD_MIN_LENGTH <= len(password) <= PASSWORD_MAX_LENGTH:
        return (
            f"Password must be {PASSWORD_MIN_LENGTH}-{PASSWORD_MAX_LENGTH} characters."
        )
    try:
        validate_password_strength(password)
    except ValueError as exc:
        return str(exc)
    return None


def main(
    argv: Optional[List[str]] = None,
    session_factory: Optional[Callable[[], Session]] = None,
) -> int:
    parser = argparse.ArgumentParser(description="Create the first platform operator.")
    parser.add_argument("email")
    parser.add_argument("--name", default="Platform Operator")
    args = parser.parse_args(argv)

    try:
        email = _EMAIL.validate_python(args.email.strip()).lower()
    except ValidationError:
        print("error: email is not a valid address", file=sys.stderr)
        return 2

    if session_factory is None:
        from app.database import SessionLocal

        session_factory = SessionLocal

    db = session_factory()
    try:
        # Lock the platform tenant row so two concurrent runs can't both pass
        # the "no operator yet" check (no-op on SQLite). ``of=Tenant``: the
        # joined-eager ``Tenant.status`` makes this a LEFT OUTER JOIN, and
        # Postgres refuses a bare FOR UPDATE on the nullable side of it.
        tenant = (
            db.query(Tenant)
            .filter(Tenant.id == PLATFORM_TENANT_ID)
            .with_for_update(of=Tenant)
            .one_or_none()
        )
        if tenant is None:
            print("error: platform tenant missing - run bootstrap_db first", file=sys.stderr)
            return 1
        # Early, read-only check so nobody types a password just to be refused;
        # create_platform_operator re-checks under the lock (authoritative).
        if db.query(User).filter(User.tenant_id == PLATFORM_TENANT_ID).first():
            print("error: a platform operator already exists - nothing changed", file=sys.stderr)
            return 1
        password = _read_password()
        if password is None:
            return 1
        problem = _policy_error(password)
        if problem:
            print(f"error: {problem}", file=sys.stderr)
            return 1
        try:
            operator = create_platform_operator(
                db, email=email, password=password, name=args.name
            )
            db.commit()
        except PlatformOperatorExists:
            db.rollback()
            print("error: a platform operator already exists - nothing changed", file=sys.stderr)
            return 1
        except SQLAlchemyError:
            # Generic message: the driver error would echo the INSERT params.
            db.rollback()
            print("error: could not create the operator (database error) - nothing changed", file=sys.stderr)
            return 1
        print(f"created platform operator {operator.email}")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
