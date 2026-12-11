"""Interactive operator command. Operator credentials are never inherited by HTTP."""
import getpass
from dataclasses import replace
import sys
import warnings

from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.pool import NullPool

from app.accounts import provision_admin as create_admin
from app.config import ConfigurationError, Settings
from app.errors import ApiError
from app.schemas import RegisterRequest
from app.security import hash_password
from app.transactions import make_session_factory, run_anonymous_operation
from scripts.manage_db import OWNER


def provision_admin(settings, account, operator_user, operator_password):
    # This factory never enters HTTP state and never inherits the backend LOGIN.
    factory = make_session_factory(replace(settings, user=operator_user, password=operator_password),
                                   poolclass=NullPool)
    password_hash = hash_password(account.password.get_secret_value())

    def provision(session):
        session.execute(text(f'SET LOCAL ROLE {OWNER}'))
        return create_admin(session, account, password_hash)

    try:
        return run_anonymous_operation(factory, provision)
    finally:
        factory.kw['bind'].dispose()


def main():
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        print("An interactive terminal is required; run docker compose exec api python -m scripts.create_admin.",
              file=sys.stderr)
        return 2
    try:
        settings = Settings.from_env()
        fields = {"full_name": input("Full name: "), "birth_date": input("Birth date (YYYY-MM-DD): "),
                  "phone": input("Phone: "), "email": input("Email: ")}
        # Refuse insecure getpass fallback rather than echo a secret on an unsuitable terminal.
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            password = getpass.getpass("Account password: ")
            confirmation = getpass.getpass("Confirm account password: ")
            if password != confirmation:
                print("Account passwords do not match.", file=sys.stderr)
                return 2
            account = RegisterRequest.model_validate({**fields, "password": password})
            operator_user = input("Database operator [postgres]: ").strip() or "postgres"
            operator_password = getpass.getpass("Database operator password: ")
        result = provision_admin(settings, account, operator_user, operator_password)
    except ValidationError as error:
        names = sorted({str(item["loc"][0]) for item in error.errors()})
        print("Invalid account fields: " + ", ".join(names), file=sys.stderr)
        return 2
    except ConfigurationError as error:
        print(str(error), file=sys.stderr)
        return 2
    except (getpass.GetPassWarning, EOFError):
        print("A terminal supporting hidden password input is required; command cancelled.", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("Command interrupted.", file=sys.stderr)
        return 130
    except (ApiError, DBAPIError) as error:
        if isinstance(error, ApiError) and error.code == "ACCOUNT_EXISTS":
            print("Account conflict; existing accounts and passwords were preserved.", file=sys.stderr)
        else:
            print("Administrator creation failed; check operator credentials, privileges and migrations.", file=sys.stderr)
        return 1
    if result["created"]:
        print(f"Administrator created (id={result['id']}).")
    else:
        print(f"Administrator already exists (id={result['id']}); password preserved.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
