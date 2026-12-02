"""Authorized real-data CLI smoke test; no keys/chat output or key persistence."""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sys
import tempfile
from time import perf_counter
from unittest.mock import mock_open, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from click.testing import CliRunner
from wechat_cli.core.config import auto_detect_db_dir
from wechat_cli.core.context import AppContext
from wechat_cli.keys import scanner_windows as scanner
from wechat_cli.main import cli


def main():
    root = Path(auto_detect_db_dir())
    by_salt = scanner.extract_keys(str(root), None, log=lambda *a, **k: None)
    keys = {}
    for path in root.rglob('*.db'):
        with path.open('rb') as file:
            salt = file.read(16).hex()
        if salt in by_salt:
            keys[path.relative_to(root).as_posix()] = {'enc_key': by_salt[salt]}
    cfg = {'db_dir': str(root), 'keys_file': __file__, 'decrypted_dir': str(ROOT/'unused-legacy-directory')}
    with patch('wechat_cli.core.context.load_config', return_value=cfg), \
            patch('wechat_cli.core.context.open', mock_open(read_data=json.dumps(keys))):
        app = AppContext()
    print(json.dumps({'matched_databases': len(keys)}), flush=True)
    # Choose a real group with a standard, nonempty message table without logging its identity.
    with closing(app.cache.get('contact/contact.db').connect()) as conn:
        groups = [row[0] for row in conn.execute("SELECT username FROM contact WHERE username LIKE '%@chatroom'")]
    by_table = {'Msg_'+hashlib.md5(group.encode()).hexdigest(): group for group in groups}
    group = None
    for rel in app.msg_db_keys:
        with closing(app.cache.get(rel).connect()) as conn:
            tables = [row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
            for table in tables:
                if table in by_table and conn.execute(f'SELECT 1 FROM [{table}] LIMIT 1').fetchone():
                    group = by_table[table]
                    break
        if group:
            break
    commands = [('sessions', '--limit', '3'), ('unread', '--limit', '3'),
                ('contacts', '--limit', '3'), ('favorites', '--limit', '3')]
    if group:
        commands += [('history', group, '--limit', '3'),
                     ('search', '的', '--chat', group, '--limit', '3'),
                     ('stats', group), ('members', group), ('export', group, '--limit', '3')]
    failures = 0
    with tempfile.TemporaryDirectory(prefix='cli-smoke-', dir=ROOT) as tmp, \
            patch('wechat_cli.main.AppContext', return_value=app), \
            patch('wechat_cli.commands.new_messages.STATE_DIR', tmp), \
            patch('wechat_cli.commands.new_messages.STATE_FILE', str(Path(tmp)/'last_check.json')):
        commands += [('new-messages',), ('new-messages',)]
        for args in commands:
            started = perf_counter()
            result = CliRunner().invoke(cli, list(args))
            good = result.exit_code == 0
            if good and args[0] != 'export':
                data = json.loads(result.output)
                good = not (isinstance(data, dict) and data.get('failures'))
            failures += not good
            # Never forward captured stdout/stderr or exceptions from real records.
            print(json.dumps({'command': args[0], 'ok': good,
                              'elapsed_ms': round((perf_counter()-started)*1000, 2)}), flush=True)
    return int(failures > 0 or group is None)


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception as error:
        print(json.dumps({'status': 'smoke_failed', 'error_type': type(error).__name__}))
        sys.exit(1)
