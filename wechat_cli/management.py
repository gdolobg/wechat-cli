"""User-scoped installation commands, deliberately excluded from MCP tools."""
import csv
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile

import click
from packaging.version import Version

from . import __version__
from .codex_registration import RegistrationError, get_registration, register_codex
from .distribution import (DistributionError, NoReleaseError, activate_install,
                           current_install, default_root, download_release,
                           fetch_latest_release, installation_lock, prepare_install)


def secure_root(root):
    """Restrict this application's installation directory to the user and SYSTEM."""
    if os.name != 'nt':
        raise DistributionError('自动安装目前仅支持 Windows x64 / Python 3.12')
    try:
        result = subprocess.run(['whoami.exe', '/user', '/fo', 'csv', '/nh'],
                                check=True, capture_output=True, text=True, timeout=10)
        sid = next(csv.reader(io.StringIO(result.stdout)))[1]
        if not sid.startswith('S-1-5-') or any(c not in 'S-0123456789' for c in sid):
            raise ValueError('Unexpected SID')
        for args in (['icacls.exe', str(root), '/reset'],
                     ['icacls.exe', str(root), '/inheritance:r', '/grant:r',
                      f'*{sid}:(OI)(CI)F', '*S-1-5-18:(OI)(CI)F']):
            subprocess.run(args, check=True, capture_output=True, timeout=15)
    except (OSError, ValueError, IndexError, StopIteration, subprocess.SubprocessError) as error:
        raise DistributionError('无法设置安装目录的当前用户访问权限，已停止安装') from error


def add_user_path(bin_dir):
    """Preserve the user's PATH; changes apply to new terminals, without setx."""
    import winreg
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, 'Environment') as key:
        try:
            value, kind = winreg.QueryValueEx(key, 'Path')
        except FileNotFoundError:
            value, kind = '', winreg.REG_EXPAND_SZ
        if kind not in (winreg.REG_SZ, winreg.REG_EXPAND_SZ) or not isinstance(value, str):
            raise DistributionError('用户 PATH 格式异常，未修改')
        candidate = os.path.normcase(str(bin_dir.resolve()))
        if any(os.path.normcase(os.path.expandvars(p.strip('"'))) == candidate for p in value.split(';') if p):
            _notify_environment()
            return False
        winreg.SetValueEx(key, 'Path', 0, kind, value.rstrip(';') + (';' if value else '') + str(bin_dir.resolve()))
    _notify_environment()
    return True


def _notify_environment():
    """Let Explorer refresh user PATH; do not restart any user application."""
    import ctypes
    from ctypes import wintypes
    try:
        notify = ctypes.WinDLL('user32', use_last_error=True).SendMessageTimeoutW
        notify.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPCWSTR,
                           wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t)]
        notify.restype = ctypes.c_ssize_t
        result = ctypes.c_size_t()
        notify(0xFFFF, 0x001A, 0, 'Environment', 0x0002, 2000, ctypes.byref(result))
    except OSError:
        pass  # PATH persisted; an existing terminal may still need reopening.


def _root(value):
    return Path(value).absolute() if value else default_root()


def perform_install(archive, root, *, codex=True, config_path=None, db_dir=None, update_path=True):
    with installation_lock(root):
        secure_root(root)
        installed = prepare_install(Path(archive), root)
        activate_install(root, installed)
        # Registration is a separate transaction: preserve its old content if it
        # fails, and explicitly report that the program itself installed already.
        try:
            registration = register_codex(Path(installed['python']), config_path=config_path,
                                           db_dir=db_dir, managed_root=root) if codex else {'status': 'skipped'}
        except RegistrationError as error:
            raise DistributionError('程序已安装，但 Codex 注册失败；原配置保留。请解决同名配置冲突后重试安装注册。') from error
        try:
            path_changed = add_user_path(root / 'bin') if update_path else False
        except (OSError, DistributionError) as error:
            raise DistributionError('程序已安装，Codex 注册步骤已完成，但用户 PATH 更新失败；可使用安装目录下 bin 中的命令。') from error
        return {'version': installed['version'], 'registration': registration['status'], 'path_changed': path_changed}


def _options(function):
    for option in reversed([
        click.option('--archive', type=click.Path(exists=True, dir_okay=False, path_type=Path), help='使用本地校验分发包 zip'),
        click.option('--install-dir', type=click.Path(path_type=Path), help='安装目录，默认当前用户 LOCALAPPDATA/wechat-cli'),
        click.option('--codex/--no-codex', default=True, help='自动注册 Codex（默认开启）'),
        click.option('--config-path', type=click.Path(path_type=Path), help='指定 Codex config.toml，默认尊重 CODEX_HOME'),
        click.option('--db-dir', type=click.Path(exists=True, file_okay=False, path_type=Path), help='多账号时明确绑定 db_storage 目录'),
        click.option('--path/--no-path', 'update_path', default=True, help='将用户安装目录的 bin 加入用户 PATH'),
    ]):
        function = option(function)
    return function


def _install(archive, root, **kwargs):
    if archive is not None:
        return perform_install(archive, root, **kwargs)
    release = fetch_latest_release()
    with tempfile.TemporaryDirectory(prefix='wechat-release-') as temp:
        package = download_release(release, Path(temp))
        return perform_install(package, root, **kwargs)


@click.command('install')
@_options
def install(archive, install_dir, codex, config_path, db_dir, update_path):
    """安装隔离版本，并自动注册当前用户的 Codex。"""
    try:
        result = _install(archive, _root(install_dir), codex=codex, config_path=config_path,
                          db_dir=str(db_dir) if db_dir else None, update_path=update_path)
        click.echo(f"已安装 {result['version']}；Codex：{result['registration']}。重新连接 MCP 后生效。")
        if result['path_changed']:
            click.echo('已加入用户 PATH，新开终端后可执行 wechat-cli update。')
    except NoReleaseError:
        raise click.ClickException('尚无可用的正式 Release，请使用 --archive 指定本地构建包') from None
    except (DistributionError, RegistrationError) as error:
        raise click.ClickException(str(error)) from None
    except OSError:
        raise click.ClickException('安装文件访问失败，请检查目录权限；旧版本保留') from None


@click.command('update')
@_options
@click.option('--check', is_flag=True, help='仅检查版本，不安装或注册')
def update(archive, install_dir, codex, config_path, db_dir, update_path, check):
    """校验并安装正式 Release，保留旧版本和当前 MCP 进程。"""
    root = _root(install_dir)
    try:
        current = current_install(root)
        if archive is None:
            release = fetch_latest_release()
            latest = release['tag_name'].removeprefix('v')
            installed = current['version'] if current else __version__
            if Version(latest) <= Version(installed):
                click.echo(f'当前 {installed} 已是最新或更新版本。')
                return
            if check:
                click.echo(f'可更新：{installed} → {latest}')
                return
            with tempfile.TemporaryDirectory(prefix='wechat-release-') as temp:
                archive = download_release(release, Path(temp))
                result = perform_install(archive, root, codex=codex, config_path=config_path,
                                         db_dir=str(db_dir) if db_dir else None, update_path=update_path)
        else:
            if check:
                raise click.ClickException('--check 仅用于远程 Release 检查')
            result = perform_install(archive, root, codex=codex, config_path=config_path,
                                     db_dir=str(db_dir) if db_dir else None, update_path=update_path)
        click.echo(f"已更新到 {result['version']}；Codex：{result['registration']}。请重新连接微信 MCP。")
    except NoReleaseError:
        click.echo('尚无可用的正式 Release；当前安装和 Codex 配置未修改。')
    except (DistributionError, RegistrationError) as error:
        raise click.ClickException(str(error)) from None
    except OSError:
        raise click.ClickException('更新文件访问失败；旧版本保留，请运行 wechat-cli doctor 检查状态') from None


@click.command('doctor')
@click.option('--install-dir', type=click.Path(path_type=Path))
@click.option('--config-path', type=click.Path(path_type=Path))
@click.option('--json', 'as_json', is_flag=True)
def doctor(install_dir, config_path, as_json):
    """仅检查程序和注册元数据，不扫描微信进程、不读取聊天或密钥。"""
    result = {'running_version': __version__, 'installed': False, 'codex_registered': False,
              'mcp_runtime_exists': False, 'registration_matches_current': False}
    try:
        current = current_install(_root(install_dir))
        registration = get_registration(config_path)
        result['codex_registered'] = registration['enabled'] and registration['command_matches']
        if current:
            result.update(installed=True, installed_version=current['version'],
                          mcp_runtime_exists=Path(current['python']).is_file())
            result['registration_matches_current'] = get_registration(config_path, expected_python=Path(current['python']))['command_matches']
    except (DistributionError, RegistrationError, OSError):
        result['inspection_error'] = True
    click.echo(json.dumps(result, ensure_ascii=False, indent=2) if as_json else '\n'.join(f'{k}: {v}' for k, v in result.items()))
