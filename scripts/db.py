"""Общий клиент psql. Параметры подключения libpq берёт из переменных PG*, а пароль может прочитать из файла .pgpass."""
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
SQL = ROOT / "sql"
BASELINE = SQL / "baseline"
PERMISSIONS = SQL / "permissions"
ANALYTICS = SQL / "analytics"


def run(statement, *, variables=None, data=None, tuples=False):
    env = dict(os.environ, PGCLIENTENCODING="UTF8", LC_ALL="C", LANGUAGE="C")
    command = [env.get("PSQL", "psql"), "-X", "-w", "-v", "ON_ERROR_STOP=1"]
    if tuples:
        command += ["-qAt", "-F", "|"]
    for key, value in (variables or {}).items():
        command += ["-v", f"{key}={value}"]
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "run.sql"
        path.write_text(statement, encoding="utf-8")
        result = subprocess.run(command + ["-f", str(path)], input=data or b"",
                                env=env, capture_output=True)
    if result.returncode:
        raise RuntimeError(result.stderr.decode("utf-8", "replace"))
    return result.stdout.decode("utf-8")


def transaction(body):
    return "BEGIN;\nSET LOCAL TIME ZONE 'Europe/Moscow';\n" + body + "\nCOMMIT;\n"
