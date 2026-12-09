"""Interactive operator command. Operator credentials are never inherited by HTTP."""
from contextlib import contextmanager
import getpass
import sys
import warnings

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from pydantic import ValidationError

from app.config import ConfigurationError, Settings
from app.schemas import RegisterRequest
from app.security import hash_password
from scripts.manage_db import OWNER


def provision_admin(settings, account, operator_user, operator_password):
    connection = {**settings.connection_kwargs(), "user": operator_user, "password": operator_password}
    with psycopg.connect(**connection, row_factory=dict_row) as conn:
        conn.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(OWNER)))
        result = conn.execute(sql.SQL("SELECT * FROM {}.provision_admin(%s,%s,%s,%s,%s)").format(
            sql.Identifier(settings.schema)), (account.full_name, account.birth_date, account.phone,
                account.email, hash_password(account.password.get_secret_value()))).fetchone()
    return result


@contextmanager
def utf8_terminal():
    """Linux PTYs need IUTF8 to erase a whole Cyrillic character on Backspace."""
    if sys.platform != 'linux':
        yield
        return
    import termios
    fd = sys.stdin.fileno()
    original = termios.tcgetattr(fd)
    configured = original.copy()
    # Python's termios module does not expose IUTF8 on every Linux build.
    configured[0] |= getattr(termios, 'IUTF8', 0x4000)
    termios.tcsetattr(fd, termios.TCSANOW, configured)
    try:
        yield
    finally:
        termios.tcsetattr(fd, termios.TCSANOW, original)


def main():
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        print("An interactive terminal is required; run docker compose exec api python -m scripts.create_admin.",
              file=sys.stderr)
        return 2
    with utf8_terminal():
        return interactive_main()


def interactive_main():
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
        # Reject malformed input before opening a database connection. Never
        # repair or replace bytes silently, particularly in credentials.
        for value in (*fields.values(), password, operator_user, operator_password):
            value.encode('utf-8')
        result = provision_admin(settings, account, operator_user, operator_password)
    except ValidationError as error:
        names = sorted({str(item["loc"][0]) for item in error.errors()})
        print("Invalid account fields: " + ", ".join(names), file=sys.stderr)
        return 2
    except UnicodeError:
        print("Invalid UTF-8 terminal input; retry in a UTF-8 terminal. No administrator was created.",
              file=sys.stderr)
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
    except psycopg.Error as error:
        if error.sqlstate == "P0001" and error.diag.message_primary == "ACCOUNT_EXISTS":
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
