"""Exercise the real interactive command with a PTY, including getpass echo flags."""
import errno
import os
import select
import subprocess
import sys
import time


def run_admin_cli(settings, account, operator_user, operator_password, *, confirmation=None,
                  expect_operator=True, command=None):
    import pty
    import termios

    env = {key: value for key, value in os.environ.items() if not key.startswith("PG")}
    env.update(DB_HOST=settings.host, DB_PORT=str(settings.port), DB_NAME=settings.database,
               DB_USER=settings.user, DB_PASSWORD=settings.password, DB_SCHEMA=settings.schema,
               JWT_SECRET=settings.jwt_secret, TOKEN_TTL_SECONDS=str(settings.token_ttl_seconds))
    prompts = [("Full name: ", account["full_name"], False),
               ("Birth date (YYYY-MM-DD): ", account["birth_date"], False),
               ("Phone: ", account["phone"], False), ("Email: ", account["email"], False),
               ("Account password: ", account["password"], True),
               ("Confirm account password: ", account["password"] if confirmation is None else confirmation, True)]
    if expect_operator:
        prompts.extend([("Database operator [postgres]: ", operator_user, False),
                        ("Database operator password: ", operator_password, True)])
    master, slave = pty.openpty()
    process = subprocess.Popen(command or [sys.executable, "-m", "scripts.create_admin"], env=env,
                               stdin=slave, stdout=slave, stderr=slave, start_new_session=True)
    os.close(slave)
    output = bytearray()
    hidden_flags = []
    deadline = time.monotonic() + 15

    def read_more():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Interactive administrator command did not finish")
        if not select.select([master], [], [], min(0.2, remaining))[0]:
            return True
        try:
            data = os.read(master, 65536)
        except OSError as error:
            if error.errno == errno.EIO:
                return False
            raise
        output.extend(data)
        return bool(data)

    try:
        for prompt, answer, hidden in prompts:
            while prompt.encode() not in output:
                if not read_more():
                    raise AssertionError("Administrator command exited before the expected prompt")
            if hidden:
                hidden_flags.append(not bool(termios.tcgetattr(master)[3] & termios.ECHO))
            os.write(master, (answer + "\n").encode("utf-8"))
        while read_more():
            pass
        return process.wait(timeout=2), output.decode("utf-8", "replace"), hidden_flags
    finally:
        os.close(master)
        if process.poll() is None:
            process.kill()
            process.wait(timeout=2)
