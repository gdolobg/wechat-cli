"""Conservative, comment-preserving Codex MCP registration."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import tempfile
import uuid

import tomlkit


class RegistrationError(RuntimeError):
    pass


def _config_path(config_path=None):
    return Path(config_path) if config_path is not None else Path(os.environ.get('CODEX_HOME', str(Path.home() / '.codex'))) / 'config.toml'


def _safe_path(path):
    for item in (path, *path.parents):
        if item.is_symlink() or (hasattr(item, 'is_junction') and item.is_junction()):
            raise RegistrationError('Refusing a symbolic link or junction configuration path')
        if item.exists() and getattr(item.stat(), 'st_file_attributes', 0) & 0x400:
            raise RegistrationError('Refusing a reparse-point configuration path')


def _read(path):
    return path.read_bytes() if path.exists() else None


def _digest(data):
    return hashlib.sha256(data).digest() if data is not None else None


def _parse(data):
    try:
        return tomlkit.parse(data.decode('utf-8-sig') if data is not None else '')
    except Exception as exc:
        raise RegistrationError('Cannot parse Codex configuration') from exc


def _module_args(args):
    return isinstance(args, (list, tuple)) and (list(args[:2]) == ['-m', 'wechat_cli.mcp_server'] or list(args[:3]) == ['-I', '-m', 'wechat_cli.mcp_server'])


def get_registration(config_path=None, *, expected_python: Path | None = None):
    path = _config_path(config_path)
    _safe_path(path)
    try:
        doc = _parse(_read(path))
        block = doc.get('mcp_servers', {}).get('wechat')
        if not isinstance(block, dict):
            return {'enabled': False, 'command_matches': False}
        command = block.get('command')
        matches = isinstance(command, str) and Path(command).is_absolute() and _module_args(block.get('args'))
        if expected_python is not None:
            matches = matches and Path(command).resolve() == Path(expected_python).resolve()
        return {'enabled': block.get('enabled', True) is not False, 'command_matches': matches}
    except RegistrationError:
        raise
    except Exception as exc:
        raise RegistrationError('Cannot inspect Codex registration') from exc


def register_codex(python_path: Path, *, config_path: Path | None = None, db_dir: str | None = None, managed_root: Path | None = None) -> dict:
    path = _config_path(config_path)
    _safe_path(path)
    python_path = Path(python_path).absolute()
    try:
        original = _read(path)
        doc = _parse(original)
        servers = doc.get('mcp_servers')
        if servers is None:
            servers = tomlkit.table()
            doc['mcp_servers'] = servers
        if not isinstance(servers, dict):
            raise RegistrationError('Invalid MCP server configuration')
        block = servers.get('wechat')
        if block is not None:
            owned = False
            if isinstance(block, dict) and managed_root is not None and isinstance(block.get('command'), str) and _module_args(block.get('args')):
                command = Path(block['command'])
                owned = command.is_absolute() and command.resolve().is_relative_to(Path(managed_root).resolve())
            if not owned:
                raise RegistrationError('An unrelated wechat MCP registration already exists')
        else:
            block = tomlkit.table()
            servers['wechat'] = block
        block['command'] = str(python_path)
        if 'args' not in block:
            block['args'] = ['-I', '-m', 'wechat_cli.mcp_server']
        elif list(block['args'][:2]) == ['-m', 'wechat_cli.mcp_server']:
            block['args'] = ['-I', *list(block['args'])]
        if db_dir is not None:
            args = list(block['args'])
            updated = []
            index = 0
            while index < len(args):
                arg = args[index]
                if arg == '--db-dir':
                    index += 2
                    continue
                if str(arg).startswith('--db-dir='):
                    index += 1
                    continue
                updated.append(arg)
                index += 1
            args = [*updated, '--db-dir', str(db_dir)]
            block['args'] = args
        for key, value in [('startup_timeout_sec', 60), ('tool_timeout_sec', 120)]:
            if key not in block:
                block[key] = value
        rendered = tomlkit.dumps(doc).encode('utf-8')
        if rendered == original:
            return {'status': 'unchanged', 'backup': None}
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        backup = None
        try:
            with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.codex-registration-', delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(rendered)
                stream.flush()
                os.fsync(stream.fileno())
            _safe_path(path)
            if _digest(_read(path)) != _digest(original):
                raise RegistrationError('Codex configuration changed concurrently; retry registration')
            if original is not None:
                backup = path.with_name(path.name + '.backup-' + uuid.uuid4().hex)
                with backup.open('xb') as stream:
                    stream.write(original)
            _safe_path(path)
            if _digest(_read(path)) != _digest(original):
                raise RegistrationError('Codex configuration changed concurrently; retry registration')
            os.replace(temporary, path)
            return {'status': 'registered', 'backup': str(backup) if backup else None}
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
    except RegistrationError:
        raise
    except Exception as exc:
        raise RegistrationError('Could not safely update Codex configuration') from exc
