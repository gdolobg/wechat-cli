"""Build a Windows/Python 3.12 offline release from hash-locked wheels."""
import argparse
import hashlib
import json
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import tomllib
import zipfile

ROOT = Path(__file__).resolve().parents[1]
RELEASE_DOCUMENTS = ('INSTALL.md', 'AGENT-INSTALL-PROMPT.txt')


def write_release_assets(output, archive, version):
    """Publish version-stamped instructions and hash every downloadable payload."""
    output = Path(output)
    shutil.copy2(ROOT/'scripts/install.ps1', output/'install.ps1')
    for name in RELEASE_DOCUMENTS:
        body = (ROOT/name).read_text(encoding='utf-8')
        (output/name).write_text(f'Release: v{version}\n\n{body}', encoding='utf-8', newline='\n')
    assets = [archive, output/'install.ps1', *(output/name for name in RELEASE_DOCUMENTS)]
    sums = ''.join(f'{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}\n' for p in assets)
    (output/'SHA256SUMS.txt').write_text(sums, encoding='utf-8', newline='\n')


def run(args):
    subprocess.run([str(a) for a in args], check=True, cwd=ROOT)


def build(output, wheel_cache=None):
    if sys.version_info[:2] != (3, 12) or sys.platform != 'win32' or platform.machine().lower() not in ('amd64', 'x86_64'):
        raise RuntimeError('Build on Windows x64 with Python 3.12')
    metadata = tomllib.loads((ROOT/'pyproject.toml').read_text(encoding='utf-8'))
    version = metadata['project']['version']
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='wechat-build-') as temp:
        work = Path(temp)
        wheels = work/'wheels'
        wheels.mkdir()
        # --require-hashes locks every transitive runtime dependency. No sdist.
        command = [sys.executable, '-m', 'pip', 'download', '--disable-pip-version-check',
                   '--no-cache-dir', '--only-binary=:all:', '--require-hashes', '--no-deps',
                   '--dest', wheels, '-r', ROOT/'requirements/windows-py312.txt']
        if wheel_cache:
            command += ['--no-index', '--find-links', wheel_cache.resolve()]
        else:
            command += ['--index-url', 'https://pypi.org/simple']
        run(command)
        run([sys.executable, '-m', 'pip', 'wheel', '--disable-pip-version-check', '--no-cache-dir',
             '--no-build-isolation', '--no-deps', '--wheel-dir', wheels, ROOT])
        application = f'wechat_cli-{version}-py3-none-any.whl'
        if not (wheels/application).is_file():
            raise RuntimeError('Application wheel name/version mismatch')
        hashes = {'wheels/'+p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                  for p in sorted(wheels.glob('*.whl'))}
        manifest = (f'version = {json.dumps(version)}\nplatform = "win_amd64"\npython = "3.12"\n'
                    f'wheel = {json.dumps("wheels/"+application)}\n\n[files]\n')
        manifest += ''.join(f'{json.dumps(name)} = {json.dumps(digest)}\n' for name, digest in hashes.items())
        archive = output/f'wechat-cli-{version}-windows-x64-py312.zip'
        with zipfile.ZipFile(archive, 'w', compression=zipfile.ZIP_DEFLATED) as package:
            package.writestr('manifest.toml', manifest)
            for name in hashes:
                package.write(wheels/Path(name).name, name)
        write_release_assets(output, archive, version)
        print(f'Built {archive.name}: {archive.stat().st_size} bytes; {len(hashes)} wheels')
        return archive


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=ROOT/'dist/release')
    parser.add_argument('--wheel-cache', type=Path, help='Optional local cache, still verified against the lock file')
    args = parser.parse_args()
    build(args.output, args.wheel_cache)
