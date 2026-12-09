"""Terminal regression tests; provision_admin is stubbed, no database is used."""
from types import SimpleNamespace
import sys

import pytest

from cli_terminal import run_admin_cli
from scripts import create_admin


def test_cyrillic_backspace_in_docker_style_pty_preserves_name_and_restores_flags():
    if sys.platform != 'linux':
        pytest.skip('Linux IUTF8 terminal flag')
    settings = SimpleNamespace(host='unused.invalid', port=1, database='unused', user='unused',
                               password='unused', schema='unused', jwt_secret='unused', token_ttl_seconds=60)
    account = dict(full_name='Иванн\x7f Тестовый', birth_date='1990-04-12',
                   phone='+79990000001', email='terminal@example.test', password='hidden-password-123')
    program = '''
import sys, termios
from scripts import create_admin as cli
fd = sys.stdin.fileno()
original = termios.tcgetattr(fd)
original[0] &= ~getattr(termios, 'IUTF8', 0x4000)
termios.tcsetattr(fd, termios.TCSANOW, original)
cli.Settings.from_env = lambda: object()
def provision(settings, account, operator_user, operator_password):
    assert account.full_name == 'Иван Тестовый'
    assert account.password.get_secret_value() == 'hidden-password-123'
    assert operator_user == 'postgres' and operator_password == 'hidden-operator-123'
    return {'created': True, 'id': 42}
cli.provision_admin = provision
status = cli.main()
assert termios.tcgetattr(fd) == original
sys.exit(status)
'''
    status, transcript, hidden = run_admin_cli(settings, account, 'postgres', 'hidden-operator-123',
                                              command=[sys.executable, '-c', program])
    assert status == 0, transcript
    assert 'Administrator created (id=42).' in transcript
    assert hidden == [True, True, True]
    assert account['password'] not in transcript and 'hidden-operator-123' not in transcript


def test_malformed_terminal_input_is_rejected_before_database_access(monkeypatch, capsys):
    monkeypatch.setattr(create_admin.Settings, 'from_env', lambda: object())
    answers = iter(['\udcd0', '1990-04-12', '+79990000001', 'terminal@example.test', 'postgres'])
    monkeypatch.setattr('builtins.input', lambda prompt: next(answers))
    passwords = iter(['hidden-password-123', 'hidden-password-123', 'hidden-operator-123'])
    monkeypatch.setattr(create_admin.getpass, 'getpass', lambda prompt: next(passwords))
    def forbidden(*args):
        pytest.fail('Malformed input reached the database boundary')
    monkeypatch.setattr(create_admin, 'provision_admin', forbidden)
    assert create_admin.interactive_main() == 2
    result = capsys.readouterr()
    assert 'Invalid UTF-8 terminal input' in result.err
    assert 'Traceback' not in result.err
    assert 'hidden-password-123' not in result.err
    assert 'hidden-operator-123' not in result.err
