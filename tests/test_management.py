from contextlib import nullcontext
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from click.testing import CliRunner

from wechat_cli import management as m
from wechat_cli.main import cli
from wechat_cli.mcp_server import TOOLS


class ManagementTests(unittest.TestCase):
    def test_admin_commands_need_no_wechat_context_and_are_not_mcp_tools(self):
        with tempfile.TemporaryDirectory() as temp, patch('wechat_cli.main.AppContext', side_effect=AssertionError('must not initialize')):
            result = CliRunner().invoke(cli, ['doctor', '--install-dir', str(Path(temp)/'absent'),
                                              '--config-path', str(Path(temp)/'missing.toml'), '--json'])
            self.assertEqual(result.exit_code, 0, result.output)
            self.assertFalse((Path(temp)/'absent').exists())
        self.assertEqual(len(TOOLS), 10)
        for name in ('wechat_install', 'wechat_update', 'wechat_doctor', 'wechat_init'):
            self.assertNotIn(name, TOOLS)

    def test_registration_failure_reports_partial_install_without_path_change(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with patch.object(m, 'installation_lock', return_value=nullcontext()), \
                    patch.object(m, 'secure_root'), \
                    patch.object(m, 'prepare_install', return_value={'version': '0.3.0', 'python': str(root/'python.exe')}), \
                    patch.object(m, 'activate_install') as activate, \
                    patch.object(m, 'register_codex', side_effect=m.RegistrationError('conflict')), \
                    patch.object(m, 'add_user_path') as path:
                with self.assertRaisesRegex(m.DistributionError, 'Codex'):
                    m.perform_install(root/'archive.zip', root)
                activate.assert_called_once()
                path.assert_not_called()

    def test_repeated_install_uses_registration_and_offline_archive(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with patch.object(m, 'installation_lock', return_value=nullcontext()), patch.object(m, 'secure_root'), \
                    patch.object(m, 'prepare_install', return_value={'version': '0.3.0', 'python': str(root/'python.exe')}), \
                    patch.object(m, 'activate_install'), patch.object(m, 'register_codex', return_value={'status': 'unchanged'}) as register, \
                    patch.object(m, 'fetch_latest_release', side_effect=AssertionError('offline only')):
                result = m.perform_install(root/'archive.zip', root, update_path=False)
                self.assertEqual(result['registration'], 'unchanged')
                register.assert_called_once()

    def test_no_release_update_and_older_release_do_not_install(self):
        with patch.object(m, 'current_install', return_value={'version': '0.3.0'}), \
                patch.object(m, 'fetch_latest_release', side_effect=m.NoReleaseError('none')), \
                patch.object(m, 'perform_install') as install:
            result = CliRunner().invoke(cli, ['update'])
            self.assertEqual(result.exit_code, 0, result.output)
            install.assert_not_called()
        with patch.object(m, 'current_install', return_value={'version': '0.3.0'}), \
                patch.object(m, 'fetch_latest_release', return_value={'tag_name': 'v0.2.0'}), \
                patch.object(m, 'perform_install') as install:
            result = CliRunner().invoke(cli, ['update'])
            self.assertEqual(result.exit_code, 0, result.output)
            install.assert_not_called()


if __name__ == '__main__':
    unittest.main()
