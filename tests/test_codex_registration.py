from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import tomlkit
from wechat_cli.codex_registration import register_codex, get_registration, RegistrationError


class RegistrationTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.config = self.root / '中文 空格' / 'config.toml'
        self.config.parent.mkdir()
        self.python = self.root / 'runtime' / 'python.exe'

    def register(self, **kwargs):
        return register_codex(self.python, config_path=self.config, managed_root=self.python.parent, **kwargs)

    def test_preserve_and_repeat(self):
        self.config.write_text('# comment\nmodel = "example"\n', encoding='utf-8')
        result = self.register(db_dir='中文 data')
        self.assertEqual(Path(result['backup']).read_text(), '# comment\nmodel = "example"\n')
        self.assertIn('# comment', self.config.read_text(encoding='utf-8'))
        self.assertTrue(get_registration(self.config, expected_python=self.python)['command_matches'])
        self.assertFalse(get_registration(self.config, expected_python=self.root / 'other')['command_matches'])
        before = self.config.read_bytes()
        self.assertEqual(self.register(db_dir='中文 data')['status'], 'unchanged')
        self.assertEqual(self.config.read_bytes(), before)

    def test_conflict(self):
        self.config.write_text('[mcp_servers.wechat]\ncommand="unrelated"\nargs=[]\n')
        before = self.config.read_bytes()
        with self.assertRaises(RegistrationError):
            self.register()
        self.assertEqual(self.config.read_bytes(), before)

    def test_custom_settings_preserved(self):
        self.register(db_dir='original data')
        doc = tomlkit.parse(self.config.read_text(encoding='utf-8'))
        block = doc['mcp_servers']['wechat']
        block['args'] = ['-m', 'wechat_cli.mcp_server', '--db-dir', 'original data']
        block['env'] = {'CUSTOM_VALUE': 'private-test-value'}
        block['startup_timeout_sec'] = 87
        block['tool_timeout_sec'] = 234
        self.config.write_text(tomlkit.dumps(doc), encoding='utf-8')
        updated_python = self.python.parent / 'new python.exe'
        register_codex(updated_python, config_path=self.config, managed_root=self.python.parent)
        block = tomlkit.parse(self.config.read_text(encoding='utf-8'))['mcp_servers']['wechat']
        self.assertEqual(block['env']['CUSTOM_VALUE'], 'private-test-value')
        self.assertEqual(list(block['args']), ['-I', '-m', 'wechat_cli.mcp_server', '--db-dir', 'original data'])
        self.assertEqual(block['startup_timeout_sec'], 87)
        self.assertEqual(block['tool_timeout_sec'], 234)

    def test_explicit_db_dir_replaces_both_forms(self):
        for old_args in (['--db-dir', 'old account'], ['--db-dir=old account']):
            with self.subTest(args=old_args):
                self.config.unlink(missing_ok=True)
                self.register()
                doc = tomlkit.parse(self.config.read_text(encoding='utf-8'))
                doc['mcp_servers']['wechat']['args'] = ['-I', '-m', 'wechat_cli.mcp_server', *old_args]
                self.config.write_text(tomlkit.dumps(doc), encoding='utf-8')
                self.assertEqual(self.register(db_dir='new account')['status'], 'registered')
                args = tomlkit.parse(self.config.read_text(encoding='utf-8'))['mcp_servers']['wechat']['args']
                self.assertEqual(list(args), ['-I', '-m', 'wechat_cli.mcp_server', '--db-dir', 'new account'])
                self.assertEqual(self.register()['status'], 'unchanged')

    def test_failed_replace_preserves_original(self):
        self.config.write_text('# original\n')
        with patch('wechat_cli.codex_registration.os.replace', side_effect=OSError('failure')):
            with self.assertRaises(RegistrationError):
                self.register()
        self.assertEqual(self.config.read_text(), '# original\n')
        self.assertFalse(list(self.config.parent.glob('.codex-registration-*')))

    def test_concurrent_edit(self):
        from wechat_cli import codex_registration as module
        self.config.write_text('# old\n')
        read = module._read
        calls = 0
        def raced(path):
            nonlocal calls
            calls += 1
            if calls == 2:
                self.config.write_text('# other editor\n')
            return read(path)
        with patch.object(module, '_read', side_effect=raced):
            with self.assertRaisesRegex(RegistrationError, 'concurrently'):
                self.register()
        self.assertEqual(self.config.read_text(), '# other editor\n')


if __name__ == '__main__':
    unittest.main()
