"""Synthetic SQLCipher probe. Accepts no paths or keys from the user/WeChat."""

from contextlib import closing
import hashlib
from importlib.metadata import version
from pathlib import Path
import secrets
import shutil
import sqlite3
import sys
import tempfile
import unittest

from sqlcipher3 import dbapi2 as cipher

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from wechat_cli.core.crypto import decrypt_page
from wechat_cli.keys.common import verify_enc_key


def connect(path, key, *, readonly=False):
    uri = path.resolve().as_uri() + ("?mode=ro" if readonly else "?mode=rwc")
    conn = cipher.connect(uri, uri=True)
    try:
        # Never enable SQL tracing: this statement contains the in-memory test key.
        conn.execute("PRAGMA cipher_log_level = NONE")
        conn.execute(f'''PRAGMA key = "x'{key.hex()}'"''')
        conn.execute("PRAGMA cipher_compatibility = 4")
        conn.execute("PRAGMA temp_store = MEMORY")
        if readonly:
            conn.execute("PRAGMA query_only = ON")
        return conn
    except BaseException:
        conn.close()
        raise


def digest(path):
    return hashlib.sha256(path.read_bytes()).digest()


class SQLCipherProbe(unittest.TestCase):
    def setUp(self):
        # All files are generated here; never inspect ~/.wechat-cli or a real account.
        self.temp = tempfile.TemporaryDirectory(prefix="sqlcipher-probe-", dir=ROOT)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.db = self.root / "synthetic.db"
        self.key = secrets.token_bytes(32)
        self.marker = "SYNTHETIC_PRIVATE_MESSAGE_" + secrets.token_hex(16)
        with closing(connect(self.db, self.key)) as conn:
            conn.execute("CREATE TABLE messages(id INTEGER PRIMARY KEY, content TEXT)")
            conn.executemany("INSERT INTO messages(content) VALUES (?)",
                             [(self.marker + str(i),) for i in range(1000)])
            conn.commit()

    def test_raw_key_and_existing_page_format(self):
        with closing(connect(self.db, self.key, readonly=True)) as conn:
            self.assertTrue(conn.execute("PRAGMA cipher_version").fetchone()[0])
            self.assertEqual(conn.execute("PRAGMA cipher_page_size").fetchone()[0], "4096")
            self.assertEqual(conn.execute("PRAGMA cipher_hmac_algorithm").fetchone()[0], "HMAC_SHA512")
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0], 1000)
            self.assertEqual(conn.execute("SELECT content FROM messages WHERE id=1").fetchone()[0], self.marker + "0")
        page = self.db.read_bytes()[:4096]
        self.assertNotEqual(page[:16], b"SQLite format 3\0")
        self.assertTrue(verify_enc_key(self.key, page))
        # Cross-check the existing WeChat-oriented decryptor, in memory only.
        plain_page = decrypt_page(self.key, page, 1)
        self.assertEqual(plain_page[:16], b"SQLite format 3\0")
        self.assertEqual(plain_page[20], 80)  # IV + SHA-512 HMAC reserved bytes.

    def test_wrong_key_and_plain_sqlite_are_rejected(self):
        with closing(connect(self.db, secrets.token_bytes(32), readonly=True)) as conn:
            with self.assertRaises(cipher.DatabaseError):
                conn.execute("SELECT COUNT(*) FROM messages").fetchone()
        with closing(sqlite3.connect(self.db.as_uri() + "?mode=ro", uri=True)) as conn:
            with self.assertRaises(sqlite3.DatabaseError):
                conn.execute("SELECT COUNT(*) FROM messages").fetchone()

    def test_readonly_preserves_database_and_rejects_writes(self):
        before = digest(self.db)
        with closing(connect(self.db, self.key, readonly=True)) as conn:
            self.assertEqual(conn.execute("PRAGMA temp_store").fetchone()[0], 2)
            self.assertEqual(conn.execute("PRAGMA query_only").fetchone()[0], 1)
            conn.execute("SELECT content FROM messages ORDER BY content DESC").fetchall()
            with self.assertRaises(cipher.OperationalError):
                conn.execute("INSERT INTO messages(content) VALUES ('forbidden')")
            # URI mode=ro must still protect main even if query_only is disabled.
            conn.execute("PRAGMA query_only = OFF")
            with self.assertRaises(cipher.OperationalError):
                conn.execute("DELETE FROM messages")
        self.assertEqual(digest(self.db), before)
        missing = self.root / "missing.db"
        with self.assertRaises(cipher.OperationalError):
            connect(missing, self.key, readonly=True)
        self.assertFalse(missing.exists())

    def test_readonly_sees_committed_wal_without_checkpointing(self):
        wal = Path(str(self.db) + "-wal")
        with closing(connect(self.db, self.key)) as writer:
            self.assertEqual(writer.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
            writer.execute("PRAGMA wal_autocheckpoint=0")
            writer.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            writer.execute("INSERT INTO messages(content) VALUES (?)", (self.marker + "wal",))
            writer.commit()
            self.assertGreater(wal.stat().st_size, 32)
            # This encrypted main-only copy proves the extra row exists only in WAL.
            snapshot = self.root / "main_only.db"
            shutil.copyfile(self.db, snapshot)
            with closing(connect(snapshot, self.key, readonly=True)) as baseline:
                self.assertEqual(baseline.execute("SELECT COUNT(*) FROM messages").fetchone()[0], 1000)
            before = (digest(self.db), digest(wal))
            with closing(connect(self.db, self.key, readonly=True)) as reader:
                self.assertEqual(reader.execute("SELECT COUNT(*) FROM messages").fetchone()[0], 1001)
                self.assertEqual(reader.execute("SELECT content FROM messages WHERE id=1001").fetchone()[0], self.marker + "wal")
                with self.assertRaises(cipher.OperationalError):
                    reader.execute("INSERT INTO messages(content) VALUES ('forbidden')")
                self.assertEqual((digest(self.db), digest(wal)), before)
                writer.execute("INSERT INTO messages(content) VALUES (?)", (self.marker + "next",))
                writer.commit()
                self.assertEqual(reader.execute("SELECT COUNT(*) FROM messages").fetchone()[0], 1002)
            self.assertNotIn(self.marker.encode(), wal.read_bytes())

    def test_probe_creates_no_plaintext_database_copy(self):
        with closing(connect(self.db, self.key, readonly=True)) as conn:
            conn.execute("SELECT content FROM messages ORDER BY content").fetchall()
        self.assertEqual({p.name for p in self.root.iterdir()}, {"synthetic.db"})
        self.assertNotIn(self.marker.encode(), self.db.read_bytes())


if __name__ == "__main__":
    with closing(cipher.connect(":memory:")) as conn:
        print(f"sqlcipher3={version('sqlcipher3')}; SQLCipher={conn.execute('PRAGMA cipher_version').fetchone()[0]}; SQLite={cipher.sqlite_version}", flush=True)
    unittest.main(verbosity=2)
