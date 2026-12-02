"""应用上下文 — 单例持有配置、缓存、密钥等共享状态"""

import json
import os

from .config import load_config
from .db_cache import DBCache
from .key_utils import strip_key_metadata
from .messages import find_msg_db_keys


class AppContext:
    """每次 CLI 调用初始化一次，被所有命令共享。"""

    def __init__(self, config_path=None):
        self.memory_only = False
        self.cfg = load_config(config_path)
        self.db_dir = self.cfg["db_dir"]
        self.decrypted_dir = self.cfg["decrypted_dir"]
        self.keys_file = self.cfg["keys_file"]

        if not os.path.exists(self.keys_file):
            raise FileNotFoundError(
                f"密钥文件不存在: {self.keys_file}\n"
                "请运行: wechat-cli init"
            )

        with open(self.keys_file, encoding="utf-8") as f:
            self.all_keys = strip_key_metadata(json.load(f))

        self.cache = DBCache(self.all_keys, self.db_dir)

        self.msg_db_keys = find_msg_db_keys(self.all_keys)

    @classmethod
    def from_keys(cls, db_dir, keys):
        """Build a resident context without reading configuration or key files."""
        app = cls.__new__(cls)
        app.memory_only = True
        app.last_message_state = None
        app.cfg = {'db_dir': str(db_dir)}
        app.db_dir = str(db_dir)
        app.decrypted_dir = ''  # Legacy argument; direct SQLCipher never uses it.
        app.keys_file = None
        app.all_keys = strip_key_metadata(keys)
        app.cache = DBCache(app.all_keys, app.db_dir)
        app.cache.query_timeout = 10
        app.msg_db_keys = find_msg_db_keys(app.all_keys)
        return app

    def close(self):
        """Drop references, without claiming secure erasure of Python strings."""
        self.all_keys.clear()
        self.msg_db_keys.clear()
        self.last_message_state = None
        self.cache.contact_names = self.cache.contact_full = self.cache.self_username = None

    def display_name_fn(self, username, names):
        from .contacts import display_name_for_username
        return display_name_for_username(username, names, self.db_dir, self.cache, self.decrypted_dir)
