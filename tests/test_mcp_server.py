import asyncio
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import jsonschema

from test_sqlcipher_queries import EncryptedFixture
from wechat_cli.core.context import AppContext
from wechat_cli.core.db_cache import KeyAccessError
from wechat_cli.mcp_server import ResidentSession, TOOLS


class McpTests(EncryptedFixture):
    def session(self):
        factory = unittest.mock.Mock(side_effect=lambda _: AppContext.from_keys(self.db_dir, self.keys))
        return ResidentSession(factory=factory), factory

    def test_queries_reuse_memory_keys_and_incremental_state_without_files(self):
        session, factory = self.session()
        self.addCleanup(session.close)
        before = set(self.root.rglob('*'))
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            self.assertEqual(session.query('wechat_sessions', {'limit': 1})[0]['unread'], 1)
            self.assertEqual(session.query('wechat_history', {'chat_name': self.group})['count'], 2)
            self.assertTrue(session.query('wechat_new_messages', {})['first_call'])
            self.assertEqual(session.query('wechat_new_messages', {})['new_count'], 0)
            for name, arguments in [('wechat_search', {'keyword': 'hello'}),
                                    ('wechat_search', {'keyword': 'hello', 'chat': [self.group]}),
                                    ('wechat_unread', {}), ('wechat_contacts', {}),
                                    ('wechat_members', {'group_name': self.group}),
                                    ('wechat_stats', {'chat_name': self.group}),
                                    ('wechat_favorites', {}), ('wechat_export', {'chat_name': self.group})]:
                self.assertIsNotNone(session.query(name, arguments))
        self.assertEqual(factory.call_count, 1)
        self.assertEqual(stdout.getvalue() + stderr.getvalue(), '')
        self.assertEqual(set(self.root.rglob('*')), before)
        keys = session.app.all_keys
        session.close()
        self.assertEqual(keys, {})
        self.assertIsNone(session.app)

    def test_refresh_once_on_key_failure_and_no_secret_errors_on_stdout(self):
        session, factory = self.session()
        self.addCleanup(session.close)
        session.refresh()
        old = session.app
        original = session._invoke
        with patch.object(session, '_invoke', side_effect=[KeyAccessError('expired'), {'ok': True}]):
            self.assertEqual(session.query('wechat_sessions', {}), {'ok': True})
        self.assertEqual(factory.call_count, 2)
        self.assertEqual(old.all_keys, {})
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            with self.assertRaises(Exception):
                original('wechat_history', {'chat_name': 'missing-private-name'})
        self.assertEqual(stdout.getvalue() + stderr.getvalue(), '')

    def test_tool_boundaries_and_account_isolation(self):
        session, _ = self.session()
        self.addCleanup(session.close)
        for name, arguments in [('wechat_init', {}), ('wechat_export', {'chat_name': self.group, 'output_path': 'leak.txt'}),
                                ('wechat_history', {'chat_name': self.group, 'media': True}),
                                ('wechat_sessions', {'limit': 100000}), ('wechat_search', {'keyword': 'x', 'offset': 10001})]:
            with self.subTest(name=name), self.assertRaises((ValueError, jsonschema.ValidationError)):
                session.query(name, arguments)
        self.assertEqual(len(TOOLS), 10)
        first = session.query('wechat_contacts', {})
        self.assertTrue(first)
        other = AppContext.from_keys(self.db_dir, self.keys)
        self.assertIsNone(other.cache.contact_names)
        other.close()

    @unittest.skipUnless(sys.platform == 'win32', 'Windows-only memory scanner')
    def test_memory_extraction_does_not_write_keys_or_logs(self):
        from wechat_cli.keys import scanner_windows as scanner
        before = set(self.root.rglob('*'))
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.object(scanner, '_get_pids', return_value=[(1, 0)]), \
                patch.object(scanner.kernel32, 'OpenProcess', return_value=1), \
                patch.object(scanner.kernel32, 'CloseHandle'), \
                patch.object(scanner, '_enum_regions', return_value=[(0, 4096)]), \
                patch.object(scanner, '_read_mem', return_value=(f"x'{self.key}'"*10).encode()), \
                redirect_stdout(stdout), redirect_stderr(stderr):
            keys = scanner.extract_keys(str(self.db_dir), None, log=lambda *a, **k: None)
        self.assertTrue(keys)
        self.assertEqual(set(self.root.rglob('*')), before)
        self.assertEqual(stdout.getvalue() + stderr.getvalue(), '')

    def test_empty_incremental_state_is_not_reinitialized(self):
        session, _ = self.session()
        self.addCleanup(session.close)
        session.refresh()
        session.query('wechat_new_messages', {})
        session.app.last_message_state['sessions'] = {}
        self.assertFalse(session.query('wechat_new_messages', {})['first_call'])

    def test_stdio_handshake_repeated_calls_and_eof_exit(self):
        # Bootstrap a real MCP subprocess with synthetic keys only, not a test
        # switch in the production server and never any real WeChat scanning.
        bootstrap = '''
import asyncio, json, logging, sys
from pathlib import Path
from wechat_cli.core.context import AppContext
from wechat_cli.mcp_server import ResidentSession, run
logging.disable(logging.CRITICAL)
root=Path(sys.argv[1])
keys=json.loads((root/'keys.json').read_text())
session=ResidentSession(factory=lambda _: AppContext.from_keys(root/'wxid_self/db_storage',keys))
try:
    asyncio.run(run(session))
finally:
    session.close()
'''
        async def exercise():
            proc = await asyncio.create_subprocess_exec(sys.executable, '-B', '-c', bootstrap, str(self.root),
                                                       stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                                                       stderr=asyncio.subprocess.PIPE)
            async def send(message):
                proc.stdin.write((json.dumps(message)+'\n').encode())
                await proc.stdin.drain()
            async def receive():
                line = await asyncio.wait_for(proc.stdout.readline(), 15)
                self.assertTrue(line)
                return json.loads(line)
            try:
                await send({'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {
                    'protocolVersion': '2025-06-18', 'capabilities': {}, 'clientInfo': {'name': 'test', 'version': '1'}}})
                self.assertEqual((await receive())['id'], 1)
                await send({'jsonrpc': '2.0', 'method': 'notifications/initialized'})
                await send({'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'})
                self.assertEqual(len((await receive())['result']['tools']), 10)
                for request_id in (3, 4):
                    await send({'jsonrpc': '2.0', 'id': request_id, 'method': 'tools/call', 'params': {
                        'name': 'wechat_sessions', 'arguments': {'limit': 1}}})
                    reply = await receive()
                    self.assertFalse(reply['result'].get('isError', False))
                    self.assertNotIn(self.key, json.dumps(reply))
                await send({'jsonrpc': '2.0', 'id': 5, 'method': 'tools/call', 'params': {
                    'name': 'wechat_export', 'arguments': {'chat_name': self.group, 'output_path': 'leak.txt'}}})
                self.assertTrue((await receive())['result']['isError'])
                proc.stdin.close()
                await asyncio.wait_for(proc.wait(), 10)
                self.assertEqual(proc.returncode, 0)
                self.assertEqual(await proc.stdout.read(), b'')
                self.assertEqual(await proc.stderr.read(), b'')
            finally:
                if proc.returncode is None:
                    proc.kill()
                    await proc.wait()
        asyncio.run(exercise())


if __name__ == '__main__':
    unittest.main()
