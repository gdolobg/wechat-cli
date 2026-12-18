"""Verified, offline-only versioned Windows installations."""
from contextlib import contextmanager
from email.parser import BytesParser
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import sys
import tempfile
import tomlkit as tomllib
import urllib.request
import urllib.error
import zipfile
from packaging.version import Version
from packaging.utils import parse_wheel_filename, canonicalize_name
from packaging.tags import cpython_tags, compatible_tags
import platform

REPOSITORY = 'gdolobg/wechat-cli'
class DistributionError(RuntimeError): pass
class NoReleaseError(DistributionError): pass

def default_root():
    value = os.environ.get('LOCALAPPDATA')
    if not value: raise DistributionError('LOCALAPPDATA is unavailable')
    return Path(value) / 'wechat-cli'

def _root(root, create=True):
    root = Path(root).absolute()
    for part in [root, *root.parents]:
        if part.exists() and (part.is_symlink() or getattr(part.stat(), 'st_file_attributes', 0) & 1024):
            raise DistributionError('Reparse points are forbidden')
    if create: root.mkdir(parents=True, exist_ok=True)
    return root

@contextmanager
def installation_lock(root, timeout=0):
    root = _root(root)
    lock = root / 'install.lock'
    try: fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError as exc: raise DistributionError('Installation is locked; inspect the existing operation') from exc
    try:
        os.write(fd, str(os.getpid()).encode())
        yield
    finally:
        os.close(fd)
        lock.unlink()

def _run(args):
    try: subprocess.run([str(a) for a in args], check=True, capture_output=True, timeout=180, shell=False)
    except (subprocess.SubprocessError, OSError) as exc: raise DistributionError('Installation subprocess failed') from exc

def self_test(python):
    """Check the installed wheel and real stdio using only an empty context."""
    script = '''
import asyncio,json,sys
from wechat_cli.mcp_server import TOOLS
expected={'wechat_'+n for n in 'sessions history search contacts new_messages members export stats unread favorites'.split()}
assert set(TOOLS)==expected
from sqlcipher3 import dbapi2 as sql
conn=sql.connect(':memory:')
assert conn.execute('pragma cipher_version').fetchone()
assert conn.execute('select 1').fetchone()==(1,)
conn.close()
child="from wechat_cli.mcp_server import ResidentSession,run; from wechat_cli.core.context import AppContext; import asyncio; asyncio.run(run(ResidentSession(factory=lambda _:AppContext.from_keys('.',{}))))"
async def check():
    p=await asyncio.create_subprocess_exec(sys.executable,'-I','-c',child,stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE)
    async def exchange(packet):
        p.stdin.write((json.dumps(packet)+'\\n').encode()); await p.stdin.drain()
        return json.loads(await asyncio.wait_for(p.stdout.readline(),15))
    try:
        init=await exchange({'jsonrpc':'2.0','id':1,'method':'initialize','params':{'protocolVersion':'2025-06-18','capabilities':{},'clientInfo':{'name':'installer-check','version':'1'}}})
        assert init['id']==1
        p.stdin.write(b'{"jsonrpc":"2.0","method":"notifications/initialized"}\\n'); await p.stdin.drain()
        tools=await exchange({'jsonrpc':'2.0','id':2,'method':'tools/list'})
        assert {t['name'] for t in tools['result']['tools']}==expected
        p.stdin.close(); await asyncio.wait_for(p.wait(),15)
        assert p.returncode==0 and not await p.stderr.read()
    finally:
        if p.returncode is None: p.kill(); await p.wait()
asyncio.run(check())
'''
    _run([python, '-I', '-c', script])

def prepare_install(archive, root):
    if sys.platform != 'win32' or sys.version_info[:2] != (3, 12) or platform.machine().lower() not in ('amd64', 'x86_64'):
        raise DistributionError('Requires Windows x64 Python 3.12')
    root = _root(root)
    archive = Path(archive)
    with archive.open('rb') as stream:
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
    with zipfile.ZipFile(archive) as z:
        entries = z.infolist()
        names = [i.filename for i in entries]
        if len(names) != len(set(n.casefold() for n in names)): raise DistributionError('Duplicate archive path')
        if sum(i.file_size for i in entries) > 1024**3: raise DistributionError('Archive too large')
        for i in entries:
            p = PurePosixPath(i.filename)
            if '\\' in i.filename or ':' in i.filename or p.is_absolute() or '..' in p.parts or stat.S_ISLNK(i.external_attr >> 16) or i.is_dir(): raise DistributionError('Unsafe archive path')
        if 'manifest.toml' not in names: raise DistributionError('Missing manifest')
        if z.getinfo('manifest.toml').file_size > 65536: raise DistributionError('Manifest too large')
        manifest = tomllib.loads(z.read('manifest.toml').decode('utf-8'))
        version = manifest.get('version', '')
        if not re.fullmatch(r'\d+\.\d+\.\d+', version) or str(Version(version)) != version: raise DistributionError('Invalid version')
        if manifest.get('platform') != 'win_amd64' or manifest.get('python') != '3.12': raise DistributionError('Unsupported platform')
        files = manifest.get('files', {})
        if not files or set(names) != {'manifest.toml', *files}: raise DistributionError('Unexpected archive contents')
        if manifest.get('wheel') not in files: raise DistributionError('Missing application wheel')
        payload = {}
        distributions = set()
        tags = set(cpython_tags((3,12), platforms=['win_amd64'])) | set(compatible_tags((3,12), interpreter='cp312', platforms=['win_amd64']))
        for name, expected in files.items():
            if not re.fullmatch(r'wheels/[A-Za-z0-9_.+-]+\.whl', name): raise DistributionError('Invalid wheel path')
            try: distribution, wheel_version, _, wheel_tags = parse_wheel_filename(Path(name).name)
            except ValueError as exc: raise DistributionError('Invalid wheel filename') from exc
            if distribution in distributions or not tags.intersection(wheel_tags): raise DistributionError('Duplicate or incompatible wheel')
            distributions.add(distribution)
            data = z.read(name)
            if not isinstance(expected, str) or hashlib.sha256(data).hexdigest() != expected: raise DistributionError('Wheel checksum mismatch')
            import io
            with zipfile.ZipFile(io.BytesIO(data)) as w:
                if sum(i.file_size for i in w.infolist()) > 1024**3: raise DistributionError('Wheel too large')
                inner = w.namelist()
                if len(inner) != len(set(n.casefold() for n in inner)): raise DistributionError('Duplicate wheel paths')
                for entry in w.infolist():
                    ip = PurePosixPath(entry.filename)
                    if ip.is_absolute() or '..' in ip.parts or chr(92) in entry.filename or ':' in entry.filename or stat.S_ISLNK(entry.external_attr >> 16): raise DistributionError('Unsafe wheel path')
                metadata = [n for n in w.namelist() if n.endswith('.dist-info/METADATA')]
                if len(metadata) != 1: raise DistributionError('Invalid wheel metadata')
                m = BytesParser().parsebytes(w.read(metadata[0]))
                if canonicalize_name(m.get('Name', '')) != distribution or Version(m.get('Version', '0')) != wheel_version: raise DistributionError('Wheel metadata mismatch')
                if name == manifest['wheel'] and (m['Name'].replace('_', '-').lower() != 'wechat-cli' or m['Version'] != version): raise DistributionError('Application metadata mismatch')
            payload[name] = data
    runtime = root / 'versions' / (version + '-' + digest[:12])
    existing = current_install(root)
    if existing and Version(version) < Version(existing['version']): raise DistributionError('Downgrade forbidden')
    result = dict(version=version, python=str(runtime / 'Scripts' / 'python.exe'), archive_sha256=digest, runtime=str(runtime))
    if runtime.exists():
        _validate_install(root, result)
        if (runtime / 'installed.json').exists():
            self_test(result['python'])
            return result
        # Preserve incomplete attempts for diagnosis instead of recursively
        # deleting a computed path. The validated rename stays inside this root.
        import uuid
        quarantine = root / 'incomplete'
        _root(quarantine)
        destination = quarantine / (runtime.name + '-' + uuid.uuid4().hex)
        if not runtime.resolve().is_relative_to(root.resolve()) or not destination.resolve().is_relative_to(root.resolve()):
            raise DistributionError('Unsafe incomplete installation path')
        runtime.rename(destination)
    python = runtime / 'Scripts' / 'python.exe'
    with tempfile.TemporaryDirectory(dir=root) as temp:
        wheels = Path(temp)
        for name, data in payload.items(): (wheels / Path(name).name).write_bytes(data)
        _run([sys._base_executable, '-I', '-m', 'venv', runtime])
        _run([python, '-I', '-m', 'pip', '--isolated', '--disable-pip-version-check', 'install', '--no-index', '--only-binary=:all:', '--no-deps', *sorted(wheels.glob('*.whl'))])
        _run([python, '-I', '-m', 'pip', '--isolated', '--disable-pip-version-check', 'check'])
        self_test(python)
    _atomic(runtime / 'installed.json', json.dumps(result))
    return result

def _validate_install(root, installation):
    if not isinstance(installation, dict): raise DistributionError('Invalid installation pointer')
    version = installation.get('version', '')
    digest = installation.get('archive_sha256', '')
    if not re.fullmatch(r'\d+\.\d+\.\d+', version) or not re.fullmatch('[a-f0-9]{64}', digest): raise DistributionError('Invalid installation identity')
    runtime = root / 'versions' / (version + '-' + digest[:12])
    if installation.get('runtime') != str(runtime) or installation.get('python') != str(runtime / 'Scripts' / 'python.exe'): raise DistributionError('Invalid installation path')
    for path in (root/'versions', root/'bin', root/'current.json', runtime, runtime/'Scripts', runtime/'Scripts'/'python.exe'):
        _root(path, create=False)
    return installation

def current_install(root):
    root = _root(root, create=False)
    path = root / 'current.json'
    _root(path, create=False)
    if not path.exists(): return None
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        current = _validate_install(root, data['current'])
        if data.get('previous') is not None: _validate_install(root, data['previous'])
        return current
    except (ValueError, KeyError, TypeError) as exc: raise DistributionError('Invalid current pointer') from exc

def _atomic(path, contents):
    temp = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as f:
            temp = Path(f.name)
            f.write(contents)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, path)
    finally:
        if temp is not None and temp.exists(): temp.unlink()

def activate_install(root, installation):
    root = _root(root)
    _validate_install(root, installation)
    if not Path(installation['python']).is_file(): raise DistributionError('Missing runtime')
    previous = current_install(root)
    if previous and Version(installation['version']) < Version(previous['version']): raise DistributionError('Downgrade forbidden')
    self_test(installation['python'])
    bindir = root / 'bin'
    bindir.mkdir(exist_ok=True)
    launcher = "import json,pathlib,subprocess,sys\np=pathlib.Path(__file__).absolute().parents[1]\nc=json.loads((p/'current.json').read_text(encoding='utf-8'))['current']\nr=pathlib.Path(c['runtime'])\nassert r.parent==p/'versions' and pathlib.Path(c['python'])==r/'Scripts'/'python.exe'\nassert not any(x.is_symlink() or (x.exists() and getattr(x.stat(),'st_file_attributes',0)&1024) for x in [p,p/'versions',r,r/'Scripts',pathlib.Path(c['python'])])\nraise SystemExit(subprocess.call([c['python'],'-I','-m','wechat_cli.main',*sys.argv[1:]],shell=False))\n"
    _atomic(bindir / 'launcher.py', launcher)
    executable = str(Path(sys._base_executable).absolute()).replace('%', '%%')
    _atomic(bindir / 'wechat-cli.cmd', '@echo off\n"' + executable + '" "%~dp0launcher.py" %*\n')
    data = {'current': installation, 'previous': previous}
    _atomic(root / 'current.json', json.dumps(data))
    return data

class _Redirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)

def _url(url):
    from urllib.parse import urlsplit
    p = urlsplit(url)
    if p.scheme != 'https' or p.username or p.password or p.port not in (None, 443) or p.hostname not in {'api.github.com', 'github.com', 'release-assets.githubusercontent.com', 'objects.githubusercontent.com'}:
        raise DistributionError('Untrusted release URL')

def _fetch(url, limit):
    _url(url)
    from urllib.parse import urlsplit
    if urlsplit(url).hostname not in {'api.github.com', 'github.com'}: raise DistributionError('Invalid initial origin')
    request = urllib.request.Request(url, headers={'User-Agent': 'wechat-cli', 'Accept': 'application/vnd.github+json'})
    try:
        with urllib.request.build_opener(_Redirect()).open(request, timeout=30) as response:
            data = response.read(limit + 1)
    except urllib.error.HTTPError:
        raise
    except (urllib.error.URLError, TimeoutError, OSError) as exc: raise DistributionError('Download failed') from exc
    if len(data) > limit: raise DistributionError('Download exceeds size limit')
    return data

def fetch_latest_release():
    try:
        release = json.loads(_fetch(f'https://api.github.com/repos/{REPOSITORY}/releases/latest', 2*1024**2))
    except urllib.error.HTTPError as exc:
        if exc.code == 404: raise NoReleaseError('No published release') from exc
        raise DistributionError('Release request failed') from exc
    if not re.fullmatch(r'v\d+\.\d+\.\d+', release.get('tag_name', '')) or release.get('draft') or release.get('prerelease'): raise DistributionError('Invalid stable release')
    return release

def download_release(release, destination):
    tag = release.get('tag_name', '')
    if not re.fullmatch(r'v\d+\.\d+\.\d+', tag) or release.get('draft') or release.get('prerelease'): raise DistributionError('Invalid stable release')
    name = f'wechat-cli-{tag[1:]}-windows-x64-py312.zip'
    assets = release.get('assets', [])
    def asset(filename):
        matches = [a for a in assets if a.get('name') == filename]
        if len(matches) != 1: raise DistributionError('Missing or duplicate release asset')
        url = matches[0].get('browser_download_url', '')
        if url != f'https://github.com/{REPOSITORY}/releases/download/{tag}/{filename}': raise DistributionError('Invalid asset origin')
        return url
    archive_url, sums_url = asset(name), asset('SHA256SUMS.txt')
    sums = _fetch(sums_url, 1024**2).decode('utf-8')
    matches = [line.split()[0] for line in sums.splitlines() if len(line.split()) == 2 and line.split()[1].lstrip('*') == name]
    if len(matches) != 1 or not re.fullmatch('[a-fA-F0-9]{64}', matches[0]): raise DistributionError('Missing or duplicate archive checksum')
    data = _fetch(archive_url, 512*1024**2)
    if hashlib.sha256(data).hexdigest() != matches[0].lower(): raise DistributionError('Archive checksum mismatch')
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    path = destination / name
    path.write_bytes(data)
    return path
