param(
    [string]$Archive,
    [string]$InstallDir,
    [string]$ConfigPath,
    [string]$DbDir,
    [switch]$NoPath
)
$ErrorActionPreference = 'Stop'
# This installer is current-user only. It never elevates or reads WeChat data.
$candidates = @()
if (Get-Command py.exe -ErrorAction SilentlyContinue) { $candidates += ,@('py.exe', '-3.12') }
if (Get-Command python.exe -ErrorAction SilentlyContinue) { $candidates += ,@('python.exe') }
$bootstrapPython = $null
foreach ($candidate in $candidates) {
    $exe = $candidate[0]
    $pythonArgs = @($candidate | Select-Object -Skip 1)
    # Avoid embedded quotes: Windows PowerShell 5 rewrites native -c arguments.
    try {
        $detected = & $exe @pythonArgs -c 'import sys,struct; print(sys.executable if sys.version_info[:2]==(3,12) and struct.calcsize(chr(80))==8 else str())' 2>$null
    } catch {
        continue
    }
    if ($LASTEXITCODE -eq 0 -and $detected -and (Test-Path -LiteralPath $detected)) {
        $bootstrapPython = $detected.Trim()
        break
    }
}
if (-not $bootstrapPython) { throw 'Python 3.12 x64 is required. Install it from python.org and rerun this script.' }

$bootstrapCode = @'
import argparse, hashlib, json, os, re, stat, subprocess, sys, tempfile, tomllib, urllib.error, urllib.parse, urllib.request, zipfile
from pathlib import Path, PurePosixPath
REPO='gdolobg/wechat-cli'
def check_url(url):
    p=urllib.parse.urlsplit(url)
    if p.scheme!='https' or p.username or p.password or p.port not in (None,443) or p.hostname not in {'api.github.com','github.com','release-assets.githubusercontent.com','objects.githubusercontent.com'}:
        raise RuntimeError('Untrusted release URL')
class Redirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,req,fp,code,msg,headers,url):
        check_url(url)
        return super().redirect_request(req,fp,code,msg,headers,url)
def fetch(url,limit):
    check_url(url)
    req=urllib.request.Request(url,headers={'User-Agent':'wechat-cli-installer'})
    with urllib.request.build_opener(Redirect()).open(req,timeout=30) as r: data=r.read(limit+1)
    if len(data)>limit: raise RuntimeError('Release exceeds size limit')
    return data
def install():
    p=argparse.ArgumentParser(); p.add_argument('--archive'); p.add_argument('--install-dir'); p.add_argument('--config-path'); p.add_argument('--db-dir'); p.add_argument('--no-path',action='store_true'); a=p.parse_args()
    with tempfile.TemporaryDirectory(prefix='wechat-bootstrap-') as temporary:
        work=Path(temporary)
        if a.archive: archive=Path(a.archive).resolve()
        else:
            try: release=json.loads(fetch(f'https://api.github.com/repos/{REPO}/releases/latest',2*1024**2))
            except urllib.error.HTTPError as e:
                if e.code==404: raise RuntimeError('No stable Release yet. Use -Archive with a locally built release zip.') from None
                raise
            tag=release.get('tag_name','')
            if not re.fullmatch(r'v\d+\.\d+\.\d+',tag) or release.get('draft') or release.get('prerelease'): raise RuntimeError('Unsupported release')
            name=f'wechat-cli-{tag[1:]}-windows-x64-py312.zip'
            def asset(name):
                items=[x for x in release.get('assets',[]) if x.get('name')==name]
                expected=f'https://github.com/{REPO}/releases/download/{tag}/{name}'
                if len(items)!=1 or items[0].get('browser_download_url')!=expected: raise RuntimeError('Missing/untrusted release asset')
                return expected
            sums=fetch(asset('SHA256SUMS.txt'),1024**2).decode('utf-8')
            hashes=[line.split()[0] for line in sums.splitlines() if len(line.split())==2 and line.split()[1].lstrip('*')==name]
            if len(hashes)!=1 or not re.fullmatch(r'[a-fA-F0-9]{64}',hashes[0]): raise RuntimeError('Invalid release checksum list')
            payload=fetch(asset(name),512*1024**2)
            if hashlib.sha256(payload).hexdigest()!=hashes[0].lower(): raise RuntimeError('Release hash mismatch')
            archive=work/name; archive.write_bytes(payload)
        wheels=work/'wheels'; wheels.mkdir()
        with zipfile.ZipFile(archive) as z:
            entries=z.infolist(); names=[x.filename for x in entries]
            if len(names)!=len({n.casefold() for n in names}) or sum(x.file_size for x in entries)>1024**3: raise RuntimeError('Invalid archive size/duplicate names')
            for x in entries:
                q=PurePosixPath(x.filename)
                if q.is_absolute() or '..' in q.parts or '\\' in x.filename or ':' in x.filename or stat.S_ISLNK(x.external_attr>>16) or x.is_dir(): raise RuntimeError('Unsafe archive path')
            if 'manifest.toml' not in names or z.getinfo('manifest.toml').file_size>1024**2: raise RuntimeError('Invalid manifest')
            m=tomllib.loads(z.read('manifest.toml').decode('utf-8')); files=m.get('files',{})
            if m.get('python')!='3.12' or m.get('platform')!='win_amd64' or not re.fullmatch(r'\d+\.\d+\.\d+',m.get('version','')): raise RuntimeError('Unsupported package')
            if set(names)!={'manifest.toml',*files} or m.get('wheel') not in files: raise RuntimeError('Unexpected package entries')
            for name,digest in files.items():
                if not re.fullmatch(r'wheels/[A-Za-z0-9_.+-]+\.whl',name): raise RuntimeError('Invalid wheel name')
                data=z.read(name)
                if hashlib.sha256(data).hexdigest()!=digest: raise RuntimeError('Wheel hash mismatch')
                (wheels/Path(name).name).write_bytes(data)
        runtime=work/'runtime'
        subprocess.run([sys.executable,'-I','-m','venv',str(runtime)],check=True)
        python=runtime/'Scripts/python.exe'
        subprocess.run([str(python),'-I','-m','pip','--isolated','--disable-pip-version-check','install','--no-index','--no-deps','--only-binary=:all:',*[str(x) for x in sorted(wheels.glob('*.whl'))]],check=True)
        command=[str(python),'-I','-m','wechat_cli.main','install','--archive',str(archive),'--codex']
        for flag,value in [('--install-dir',a.install_dir),('--config-path',a.config_path),('--db-dir',a.db_dir)]:
            if value: command.extend([flag,value])
        if a.no_path: command.append('--no-path')
        subprocess.run(command,check=True)
try: install()
except Exception:
    print('Installation failed. Check the release package, Python version, and installation/configuration permissions.',file=sys.stderr)
    sys.exit(1)
'@
$arguments = @()
if ($Archive) { $arguments += @('--archive', (Resolve-Path -LiteralPath $Archive).Path) }
if ($InstallDir) { $arguments += @('--install-dir', $InstallDir) }
if ($ConfigPath) { $arguments += @('--config-path', $ConfigPath) }
if ($DbDir) { $arguments += @('--db-dir', $DbDir) }
if ($NoPath) { $arguments += '--no-path' }
$bootstrapCode | & $bootstrapPython - @arguments
if ($LASTEXITCODE -ne 0) { throw 'WeChat CLI installation did not complete.' }
$managedRoot = if ($InstallDir) { [IO.Path]::GetFullPath($InstallDir) } else { Join-Path $env:LOCALAPPDATA 'wechat-cli' }
$managedBin = Join-Path $managedRoot 'bin'
if (-not $NoPath -and (Test-Path -LiteralPath (Join-Path $managedBin 'wechat-cli.cmd'))) {
    $env:PATH = $managedBin + [IO.Path]::PathSeparator + $env:PATH
}
