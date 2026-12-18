import hashlib
import importlib.util
import os
from pathlib import Path
import subprocess
import tempfile
import tomllib
import unittest

from wechat_cli import __version__


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('release_builder', ROOT/'scripts/build_release.py')
builder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(builder)


class ReleaseAssetsTests(unittest.TestCase):
    def test_release_assets_are_complete_versioned_and_hash_verified(self):
        version = tomllib.loads((ROOT/'pyproject.toml').read_text(encoding='utf-8'))['project']['version']
        self.assertEqual(version, __version__)
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            archive = output/f'wechat-cli-{version}-windows-x64-py312.zip'
            archive.write_bytes(b'synthetic release archive')
            builder.write_release_assets(output, archive, version)
            expected = {archive.name, 'install.ps1', 'INSTALL.md', 'AGENT-INSTALL-PROMPT.txt'}
            self.assertEqual({p.name for p in output.iterdir()}, expected | {'SHA256SUMS.txt'})
            lines = (output/'SHA256SUMS.txt').read_text(encoding='utf-8').splitlines()
            self.assertEqual(len(lines), 4)
            hashes = dict(line.split('  ', 1)[::-1] for line in lines)
            self.assertEqual(set(hashes), expected)
            for name, digest in hashes.items():
                self.assertEqual(hashlib.sha256((output/name).read_bytes()).hexdigest(), digest)
            for name in builder.RELEASE_DOCUMENTS:
                self.assertEqual((output/name).read_text(encoding='utf-8'),
                                 f'Release: v{version}\n\n' + (ROOT/name).read_text(encoding='utf-8'))
            self.assertEqual((output/'install.ps1').read_bytes(), (ROOT/'scripts/install.ps1').read_bytes())
            # A changed payload must fail the published checksum, even if the file still exists.
            (output/'INSTALL.md').write_bytes(b'changed after checksum')
            self.assertNotEqual(hashlib.sha256((output/'INSTALL.md').read_bytes()).hexdigest(), hashes['INSTALL.md'])

    def test_rebuild_updates_document_versions_and_checksums(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            archive = output/'wechat-cli-9.8.7-windows-x64-py312.zip'
            archive.write_bytes(b'first')
            builder.write_release_assets(output, archive, '9.8.6')
            previous = (output/'SHA256SUMS.txt').read_bytes()
            archive.write_bytes(b'second')
            builder.write_release_assets(output, archive, '9.8.7')
            self.assertNotEqual((output/'SHA256SUMS.txt').read_bytes(), previous)
            for name in builder.RELEASE_DOCUMENTS:
                self.assertTrue((output/name).read_text(encoding='utf-8').startswith('Release: v9.8.7\n\n'))

    @unittest.skipUnless(os.name == 'nt', 'PowerShell documentation validation')
    def test_documented_hash_check_rejects_incomplete_duplicate_and_changed_assets(self):
        body = (ROOT/'INSTALL.md').read_text(encoding='utf-8')
        check = body.split('```powershell\n', 1)[1].split('powershell.exe -NoProfile', 1)[0]
        with tempfile.TemporaryDirectory(dir=ROOT) as directory:
            output = Path(directory)
            archive = output/'wechat-cli-9.8.7-windows-x64-py312.zip'
            archive.write_bytes(b'synthetic archive')
            builder.write_release_assets(output, archive, '9.8.7')
            script = output/'check.ps1'
            script.write_text(check, encoding='utf-8')
            sums = output/'SHA256SUMS.txt'
            original = sums.read_text(encoding='utf-8')
            variants = [('valid', original, True), ('empty', '', False),
                        ('missing', '\n'.join(original.splitlines()[:-1]), False),
                        ('duplicate', original + original.splitlines()[0] + '\n', False)]
            for name, content, success in variants:
                with self.subTest(name=name):
                    sums.write_text(content, encoding='utf-8')
                    result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive',
                                             '-ExecutionPolicy', 'Bypass', '-File', str(script)],
                                            cwd=output, capture_output=True, timeout=20)
                    self.assertEqual(result.returncode == 0, success, result.stderr)
            sums.write_text(original, encoding='utf-8')
            archive.write_bytes(b'tampered archive')
            result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive',
                                     '-ExecutionPolicy', 'Bypass', '-File', str(script)],
                                    cwd=output, capture_output=True, timeout=20)
            self.assertNotEqual(result.returncode, 0)


if __name__ == '__main__':
    unittest.main()
