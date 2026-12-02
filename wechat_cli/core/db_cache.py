"""Read-only encrypted database handles; no plaintext database cache."""

from dataclasses import dataclass, field
from pathlib import Path
import re
from time import monotonic

from sqlcipher3 import dbapi2 as sqlite3

from .key_utils import get_key_info


class DatabaseAccessError(RuntimeError):
    """Safe, actionable errors that must not be swallowed as empty results."""


class KeyAccessError(DatabaseAccessError):
    """Key refresh may resolve this error; it does not prove key rotation."""


@dataclass(frozen=True)
class Database:
    path: Path
    key_hex: str = field(repr=False)
    query_timeout: float | None = field(default=None, repr=False)

    def __str__(self):
        return self.path.name

    def connect(self):
        conn = None
        try:
            conn = sqlite3.connect(self.path.as_uri() + '?mode=ro', uri=True, timeout=3)
            conn.execute('PRAGMA cipher_log_level = NONE')
            # Keys are validated before interpolation; never enable SQL tracing.
            conn.execute(f'''PRAGMA key = "x'{self.key_hex}'"''')
            conn.execute('PRAGMA cipher_compatibility = 4')
            conn.execute('PRAGMA temp_store = MEMORY')
            conn.execute('PRAGMA query_only = ON')
            if self.query_timeout is not None:
                deadline = monotonic() + self.query_timeout
                conn.set_progress_handler(lambda: int(monotonic() >= deadline), 10000)
            conn.execute('SELECT name FROM sqlite_master LIMIT 1').fetchone()
            return conn
        except sqlite3.Error as error:
            if conn is not None:
                conn.close()
            message = str(error).lower()
            if 'locked' in message or 'busy' in message:
                reason = '数据库正忙，请稍后重试'
            elif 'not a database' in message or 'malformed' in message:
                reason = '密钥失效、数据库损坏或加密格式不兼容，请重新初始化并检查版本'
            else:
                reason = '无法只读访问数据库，请检查文件及 WAL/SHM 的访问权限'
            error_type = KeyAccessError if 'not a database' in message or 'malformed' in message else DatabaseAccessError
            raise error_type(f'{self.path.name}: {reason}') from None


class DBCache:
    """Retains the old caller API, but get() now returns an encrypted handle."""

    def __init__(self, all_keys, db_dir):
        self._all_keys = all_keys
        self._db_dir = Path(db_dir).resolve()
        self.contact_names = self.contact_full = self.self_username = None
        self.query_timeout = None

    def get(self, rel_key):
        path = Path(rel_key.replace('\\', '/'))
        if path.is_absolute() or path.drive or '..' in path.parts:
            raise DatabaseAccessError('数据库路径必须位于配置的数据目录内')
        target = (self._db_dir / path).resolve()
        if not target.is_relative_to(self._db_dir):
            raise DatabaseAccessError('数据库路径超出配置的数据目录')
        if not target.is_file():
            return None
        info = get_key_info(self._all_keys, rel_key)
        key = info.get('enc_key') if isinstance(info, dict) else None
        if not isinstance(key, str) or not re.fullmatch(r'[0-9a-fA-F]{64}', key):
            raise KeyAccessError(f'{target.name}: 密钥缺失或格式错误，请运行 wechat-cli init --force')
        return Database(target, key, self.query_timeout)
