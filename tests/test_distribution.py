import unittest
from pathlib import Path
import tempfile
import zipfile
from unittest.mock import patch
from wechat_cli import distribution as d

class DistributionTests(unittest.TestCase):
    def test_untrusted_origins(self):
        for url in ['http://github.com/x', 'https://evil.example/x', 'https://github.com@evil.example/x', 'https://github.com:444/x']:
            with self.subTest(url=url), self.assertRaises(d.DistributionError): d._url(url)

    def test_archive_traversal_executes_nothing(self):
        with tempfile.TemporaryDirectory() as temp:
            archive = Path(temp)/'bad.zip'
            with zipfile.ZipFile(archive, 'w') as z: z.writestr('../evil.whl', b'x')
            with patch.object(d, '_run') as run:
                with self.assertRaises(d.DistributionError): d.prepare_install(archive, Path(temp)/'root')
                run.assert_not_called()

    def test_lock_rejects_parallel_and_releases(self):
        with tempfile.TemporaryDirectory() as temp:
            with d.installation_lock(Path(temp)):
                with self.assertRaises(d.DistributionError):
                    with d.installation_lock(Path(temp)): pass
            self.assertFalse((Path(temp)/'install.lock').exists())

    def test_invalid_release_executes_no_network(self):
        with patch.object(d, '_fetch') as fetch:
            with self.assertRaises(d.DistributionError): d.download_release({'tag_name':'v1.0.0-rc1'}, Path('unused'))
            fetch.assert_not_called()

class InstallationTests(unittest.TestCase):
    def bundle(self, temp, bad_hash=False):
        import io, hashlib
        wheel = io.BytesIO()
        with zipfile.ZipFile(wheel, 'w') as w:
            w.writestr('wechat_cli-0.3.0.dist-info/METADATA', 'Name: wechat-cli\nVersion: 0.3.0\n')
        blob = wheel.getvalue()
        digest = '0'*64 if bad_hash else hashlib.sha256(blob).hexdigest()
        path = Path(temp)/'release.zip'
        manifest = 'version="0.3.0"\nplatform="win_amd64"\npython="3.12"\nwheel="wheels/wechat_cli-0.3.0-py3-none-any.whl"\n[files]\n"wheels/wechat_cli-0.3.0-py3-none-any.whl"="'+digest+'"\n'
        with zipfile.ZipFile(path,'w') as z:
            z.writestr('manifest.toml',manifest)
            z.writestr('wheels/wechat_cli-0.3.0-py3-none-any.whl',blob)
        return path

    def test_bad_hash_no_execution(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(d,'_run') as run:
            with self.assertRaises(d.DistributionError): d.prepare_install(self.bundle(temp,True),Path(temp)/'root')
            run.assert_not_called()

    def test_install_idempotent_activation_failure_preserves_pointer(self):
        def run(args):
            if '-m' in args and 'venv' in args:
                python = Path(args[-1])/'Scripts'/'python.exe'
                python.parent.mkdir(parents=True)
                python.touch()
        with tempfile.TemporaryDirectory() as temp, patch.object(d,'_run',side_effect=run) as calls:
            root=Path(temp)/'root'
            archive=self.bundle(temp)
            install=d.prepare_install(archive,root)
            d.activate_install(root,install)
            original=(root/'current.json').read_bytes()
            count=calls.call_count
            self.assertEqual(install,d.prepare_install(archive,root))
            self.assertEqual(calls.call_count,count+1)
            with patch.object(d,'self_test',side_effect=d.DistributionError('failed')):
                with self.assertRaises(d.DistributionError): d.activate_install(root,install)
            self.assertEqual(original,(root/'current.json').read_bytes())

    def test_external_pointer_and_read_does_not_create(self):
        import json
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)/'absent'
            self.assertIsNone(d.current_install(root))
            self.assertFalse(root.exists())
            root.mkdir()
            (root/'current.json').write_text(json.dumps({'current':{'version':'0.3.0','archive_sha256':'a'*64,'runtime':str(Path(temp)),'python':str(Path(temp)/'python.exe')}}))
            with self.assertRaises(d.DistributionError): d.current_install(root)
