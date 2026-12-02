from contextlib import closing
import hashlib
import json
from pathlib import Path
import secrets
import tempfile
import unittest
from unittest.mock import patch

from click.testing import CliRunner
from sqlcipher3 import dbapi2 as cipher

from wechat_cli.core.db_cache import DBCache, DatabaseAccessError
from wechat_cli.main import cli


class EncryptedFixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.db_dir = self.root / 'wxid_self' / 'db_storage'
        self.keys = {}
        self.group = 'test@chatroom'
        self.table = 'Msg_' + hashlib.md5(self.group.encode()).hexdigest()
        self.key = secrets.token_hex(32)
        self.create('contact/contact.db', [
            'CREATE TABLE contact(id INTEGER PRIMARY KEY, username TEXT, nick_name TEXT, remark TEXT, alias TEXT, description TEXT, small_head_url TEXT, big_head_url TEXT, verify_flag INTEGER, local_type INTEGER)',
            "INSERT INTO contact VALUES (1,'test@chatroom','Test Group','','','','','',0,0)",
            "INSERT INTO contact VALUES (2,'wxid_self','Self','','','','','',0,0)",
            'CREATE TABLE chat_room(id INTEGER, owner TEXT)',
            "INSERT INTO chat_room VALUES (1,'wxid_self')",
            'CREATE TABLE chatroom_member(room_id INTEGER, member_id INTEGER)',
            'INSERT INTO chatroom_member VALUES (1,2)',
        ])
        self.create('session/session.db', [
            'CREATE TABLE SessionTable(username TEXT, unread_count INTEGER, summary TEXT, last_timestamp INTEGER, last_msg_type INTEGER, last_msg_sender TEXT, last_sender_display_name TEXT)',
            "INSERT INTO SessionTable VALUES ('test@chatroom',1,'hello',1700000001,1,'wxid_self','Self')",
        ])
        self.create('message/message_0.db', [
            'CREATE TABLE Name2Id(user_name TEXT)',
            "INSERT INTO Name2Id VALUES ('wxid_self')",
            "INSERT INTO Name2Id VALUES ('test@chatroom')",
            f'CREATE TABLE [{self.table}](local_id INTEGER, local_type INTEGER, create_time INTEGER, real_sender_id INTEGER, message_content TEXT, WCDB_CT_message_content INTEGER)',
            f"INSERT INTO [{self.table}] VALUES (1,1,1700000000,1,'wxid_self:' || char(10) || 'hello first',0)",
            f"INSERT INTO [{self.table}] VALUES (2,1,1700000001,1,'wxid_self:' || char(10) || 'hello latest',0)",
        ])
        self.create('favorite/favorite.db', [
            'CREATE TABLE fav_db_item(local_id INTEGER,type INTEGER,update_time INTEGER,content TEXT,fromusr TEXT,realchatname TEXT)',
            "INSERT INTO fav_db_item VALUES (1,1,1700000000,'<favitem><desc>saved hello</desc></favitem>','wxid_self','test@chatroom')",
        ])
        self.keyfile = self.root / 'keys.json'
        self.keyfile.write_text(json.dumps(self.keys), encoding='utf-8')
        self.config = self.root / 'config.json'
        self.config.write_text(json.dumps({'db_dir': str(self.db_dir), 'keys_file': str(self.keyfile)}), encoding='utf-8')
        # A real legacy plaintext file must never take precedence over encrypted data.
        legacy = self.root / 'decrypted/contact/contact.db'
        legacy.parent.mkdir(parents=True)
        legacy.write_bytes(b'legacy-cache-must-not-be-read')
        legacy_favorite = self.root / 'decrypted/favorite/favorite.db'
        legacy_favorite.parent.mkdir(parents=True)
        legacy_favorite.write_bytes(b'legacy-favorite-must-not-be-read')
    def create(self, relative, statements):
        path = self.db_dir / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(cipher.connect(str(path))) as conn:
            conn.execute('PRAGMA cipher_log_level=NONE')
            conn.execute(f'''PRAGMA key="x'{self.key}'"''')
            conn.execute('PRAGMA cipher_compatibility=4')
            for statement in statements:
                conn.execute(statement)
            conn.commit()
        self.keys[relative] = {'enc_key': self.key}

    def invoke(self, *args):
        result = CliRunner().invoke(cli, ['--config', str(self.config), *args])
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertNotIn(self.key, result.output)
        return json.loads(result.output)


class EncryptedQueryTests(EncryptedFixture):
    def test_all_query_commands_and_export(self):
        before = {p: hashlib.sha256(p.read_bytes()).digest() for p in self.db_dir.rglob('*.db')}
        self.assertEqual(self.invoke('sessions')[0]['unread'], 1)
        self.assertTrue(self.invoke('unread'))
        self.assertTrue(self.invoke('contacts', '--query', 'Test'))
        self.assertEqual(self.invoke('contacts', '--detail', self.group)['username'], self.group)
        self.assertEqual(self.invoke('members', self.group)['member_count'], 1)
        history = self.invoke('history', self.group, '--limit', '1')
        self.assertEqual(history['count'], 1)
        self.assertIn('hello latest', history['messages'][0])
        self.assertIn('hello first', self.invoke('history', self.group, '--limit', '1', '--offset', '1')['messages'][0])
        self.assertEqual(self.invoke('search', 'hello', '--chat', self.group)['count'], 2)
        self.assertEqual(self.invoke('search', 'hello')['count'], 2)
        self.assertEqual(self.invoke('stats', self.group)['total'], 2)
        self.assertEqual(self.invoke('favorites')['count'], 1)
        # Incremental state stays isolated to this synthetic test.
        with patch('wechat_cli.commands.new_messages.STATE_FILE', str(self.root/'last_check.json')), \
                patch('wechat_cli.commands.new_messages.STATE_DIR', str(self.root)):
            self.assertTrue(self.invoke('new-messages')['first_call'])
            self.assertEqual(self.invoke('new-messages')['new_count'], 0)
        result = CliRunner().invoke(cli, ['--config', str(self.config), 'export', self.group])
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn('hello latest', result.output)
        self.assertIn('hello first', result.output)
        for path, digest in before.items():
            self.assertEqual(hashlib.sha256(path.read_bytes()).digest(), digest)
        self.assertEqual((self.root/'decrypted/contact/contact.db').read_bytes(), b'legacy-cache-must-not-be-read')
        self.assertEqual((self.root/'decrypted/favorite/favorite.db').read_bytes(), b'legacy-favorite-must-not-be-read')

        for args in [('sessions',), ('unread',), ('contacts',), ('favorites',),
                     ('history', self.group), ('search', 'hello'),
                     ('stats', self.group), ('members', self.group)]:
            with self.subTest(text_command=args[0]):
                result = CliRunner().invoke(cli, ['--config', str(self.config), *args, '--format', 'text'])
                self.assertEqual(result.exit_code, 0, result.output)

    def test_wrong_or_missing_key_fails_without_plaintext_fallback(self):
        for bad_key in ('00'*32, 'invalid', None):
            with self.subTest(bad_key=bool(bad_key)):
                keys = dict(self.keys)
                keys['contact/contact.db'] = {'enc_key': bad_key}
                self.keyfile.write_text(json.dumps(keys), encoding='utf-8')
                result = CliRunner().invoke(cli, ['--config', str(self.config), 'contacts'])
                self.assertNotEqual(result.exit_code, 0)
                self.assertIn('密钥', result.output)
                self.assertNotIn(self.key, result.output)
                self.assertNotIn('Traceback', result.output)

    def test_store_readonly_wal_and_path_boundaries(self):
        store = DBCache(self.keys, str(self.db_dir))
        database = store.get('message/message_0.db')
        self.assertNotIn(self.key, repr(database))
        with closing(cipher.connect(str(database.path))) as writer:
            writer.execute(f'''PRAGMA key="x'{self.key}'"''')
            writer.execute('PRAGMA cipher_compatibility=4')
            writer.execute('PRAGMA journal_mode=WAL')
            writer.execute('PRAGMA wal_autocheckpoint=0')
            writer.execute(f"INSERT INTO [{self.table}] VALUES (3,1,1700000002,1,'hello wal',0)")
            writer.commit()
            with closing(database.connect()) as reader:
                self.assertEqual(reader.execute(f'SELECT COUNT(*) FROM [{self.table}]').fetchone()[0], 3)
                self.assertEqual(reader.execute('PRAGMA temp_store').fetchone()[0], 2)
                with self.assertRaises(cipher.OperationalError):
                    reader.execute(f'DELETE FROM [{self.table}]')
        for path in ('../keys.json', str(self.keyfile.resolve())):
            with self.assertRaises(DatabaseAccessError):
                store.get(path)
        self.assertIsNone(store.get('missing.db'))

    def test_busy_and_permission_errors_are_safe_and_actionable(self):
        database = DBCache(self.keys, str(self.db_dir)).get('contact/contact.db')
        for native, expected in [('database is locked', '数据库正忙'),
                                 ('unable to open database file', '访问权限')]:
            with self.subTest(native=native), \
                    patch('wechat_cli.core.db_cache.sqlite3.connect', side_effect=cipher.OperationalError(native)):
                with self.assertRaises(DatabaseAccessError) as error:
                    database.connect()
                self.assertIn(expected, str(error.exception))
                self.assertNotIn(self.key, str(error.exception))


if __name__ == '__main__':
    unittest.main()
