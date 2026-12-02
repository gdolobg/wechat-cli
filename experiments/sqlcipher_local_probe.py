"""Explicitly authorized local read-only probe; never print keys or records."""
from contextlib import closing
import json
from pathlib import Path
import re
import sys
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from wechat_cli.core.config import auto_detect_db_dir
from wechat_cli.keys import scanner_windows as scanner
from wechat_cli.keys.common import verify_enc_key
from experiments.sqlcipher_probe import connect


def main():
    directory = auto_detect_db_dir()
    if not directory:
        print('No supported database directory detected.')
        return 1
    root = Path(directory)
    # Keep extracted keys only in memory; bypass the scanner's JSON persistence.
    started = perf_counter()
    keys = scanner.extract_keys(str(root), None, log=lambda *a, **k: None)
    print(json.dumps({'matched_salts': len(keys), 'key_scan_seconds': round(perf_counter()-started, 3)}), flush=True)
    if not keys:
        print('No keys obtained; no query attempted.')
        return 2

    paths = [root/'session/session.db', root/'contact/contact.db']
    paths += sorted((root/'message').glob('message_*.db'))
    failed = 0
    for index, path in enumerate(paths):
        if not path.is_file():
            continue
        with path.open('rb') as file:
            page = file.read(4096)
        key_hex = keys.get(page[:16].hex())
        result = {'database_index': index, 'kind': 'message' if path.parent.name == 'message' else path.parent.name,
                  'size_mib': round(path.stat().st_size/1024**2, 2),
                  'wal_present': Path(str(path)+'-wal').exists()}
        if not key_hex:
            result['status'] = 'key_unavailable'
            failed += 1
        else:
            key = bytes.fromhex(key_hex)
            result['page_hmac_valid'] = verify_enc_key(key, page)
            started = perf_counter()
            try:
                with closing(connect(path, key, readonly=True)) as conn:
                    conn.execute('PRAGMA busy_timeout=3000')
                    deadline = perf_counter()+10
                    conn.set_progress_handler(lambda: int(perf_counter()>deadline), 10000)
                    tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
                    result['open_schema_ms'] = round((perf_counter()-started)*1000, 2)
                    result['table_count'] = len(tables)
                    result['query_only'] = conn.execute('PRAGMA query_only').fetchone()[0] == 1
                    result['journal_mode'] = conn.execute('PRAGMA journal_mode').fetchone()[0]
                    candidates = [t for t in tables if re.fullmatch(r'Msg_[0-9a-f]{32}', t)]
                    if candidates:
                        started = perf_counter()
                        rows = conn.execute(f'SELECT local_id, create_time, message_content FROM [{candidates[0]}] ORDER BY create_time DESC LIMIT 20').fetchall()
                        result['sample_rows_read'] = len(rows)
                        result['sample_query_ms'] = round((perf_counter()-started)*1000, 2)
                        del rows
                    elif path.parent.name == 'session' and 'SessionTable' in tables:
                        rows = conn.execute('SELECT last_timestamp FROM SessionTable ORDER BY last_timestamp DESC LIMIT 20').fetchall()
                        result['sample_rows_read'] = len(rows)
                        del rows
                    result['status'] = 'ok'
            except Exception as error:
                # Do not emit exception text or tracebacks from real-data operations.
                result['status'] = 'query_failed'
                result['error_type'] = type(error).__name__
                failed += 1
        print(json.dumps(result), flush=True)
    keys.clear()
    return int(failed > 0)


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception as error:
        print(json.dumps({'status': 'probe_failed', 'error_type': type(error).__name__}))
        sys.exit(1)
