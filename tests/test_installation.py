import ast
from pathlib import Path
import unittest
import os
import subprocess
import tempfile


class BootstrapTests(unittest.TestCase):
    @unittest.skipUnless(os.name == 'nt', 'Windows PowerShell compatibility')
    def test_windows_powershell_python_detection(self):
        script = (Path(__file__).resolve().parents[1]/'scripts/install.ps1').read_text(encoding='utf-8')
        prefix = script.split("$bootstrapCode = @'", 1)[0]
        with tempfile.TemporaryDirectory() as directory:
            test = Path(directory)/'detect.ps1'
            test.write_text(prefix + '\nWrite-Output $bootstrapPython\n', encoding='utf-8')
            result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', str(test)],
                                    capture_output=True, text=True, timeout=20)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(Path(result.stdout.strip()).is_file())

    def test_embedded_bootstrap_is_valid_python_and_offline_install_is_wheel_only(self):
        script = (Path(__file__).resolve().parents[1]/'scripts/install.ps1').read_text(encoding='utf-8')
        python = script.split("$bootstrapCode = @'\n", 1)[1].split("\n'@", 1)[0]
        ast.parse(python)
        self.assertIn("'--no-index','--no-deps','--only-binary=:all:'", python)
        self.assertIn('hashlib.sha256(data).hexdigest()!=digest', python)
        self.assertNotIn('Invoke-Expression', script)


if __name__ == '__main__':
    unittest.main()
