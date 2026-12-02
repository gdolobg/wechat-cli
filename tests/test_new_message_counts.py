from contextlib import closing
import unittest
from unittest.mock import patch

from sqlcipher3 import dbapi2 as cipher

from test_sqlcipher_queries import EncryptedFixture
from wechat_cli.core.context import AppContext
from wechat_cli.core.db_cache import DatabaseAccessError
from wechat_cli.mcp_server import ResidentSession


class NewMessageCountTests(EncryptedFixture):
    def setUp(self):
        super().setUp()
        self.session = ResidentSession(factory=lambda _: AppContext.from_keys(self.db_dir, self.keys))
        self.addCleanup(self.session.close)

    def query(self):
        return self.session.query('wechat_new_messages', {})

    def write(self, relative, statements):
        with closing(cipher.connect(str(self.db_dir/relative))) as conn:
            conn.execute(f'''PRAGMA key="x'{self.key}'"''')
            conn.execute('PRAGMA cipher_compatibility=4')
            for statement in statements:
                conn.execute(statement)
            conn.commit()

    def test_same_second_messages_are_counted_even_if_read(self):
        first = self.query()
        self.assertIsNone(first['total_new_message_count'])
        self.assertIsNone(first['messages'][0]['new_message_count'])
        self.write('message/message_0.db', [
            f"INSERT INTO [{self.table}] VALUES ({i},1,1700000001,1,'new message',0)" for i in (3, 4, 5)
        ])
        self.write('session/session.db', ["UPDATE SessionTable SET summary='new message', unread_count=0"])
        result = self.query()
        self.assertEqual(result['new_count'], 1)
        self.assertEqual(result['messages'][0]['new_message_count'], 3)
        self.assertEqual(result['messages'][0]['last_message'], 'new message')
        self.assertEqual(result['total_new_message_count'], 3)
        again = self.query()
        self.assertEqual(again['total_new_message_count'], 0)
        self.assertEqual(again['messages'], [])

    def test_counts_across_new_shard_and_preserves_cursor_on_key_refresh(self):
        self.query()
        self.write('message/message_0.db', [f"INSERT INTO [{self.table}] VALUES (3,1,1700000002,1,'new',0)"])
        self.create('message/message_1.db', [
            f'CREATE TABLE [{self.table}](local_id INTEGER, create_time INTEGER)',
            f'INSERT INTO [{self.table}] VALUES (1,1700000002)',
            f'INSERT INTO [{self.table}] VALUES (2,1700000002)',
        ])
        self.write('session/session.db', ['UPDATE SessionTable SET last_timestamp=1700000002'])
        result = self.query()
        self.assertFalse(result['first_call'])
        self.assertEqual(result['total_new_message_count'], 3)

    def test_failed_scan_does_not_advance_state(self):
        self.query()
        previous = self.session.app.last_message_state
        with patch('wechat_cli.commands.new_messages._message_snapshot', side_effect=DatabaseAccessError('busy')):
            with self.assertRaises(DatabaseAccessError):
                self.query()
        self.assertIs(self.session.app.last_message_state, previous)

    def test_unsupported_session_count_is_unknown_not_unread(self):
        self.query()
        self.write('session/session.db', [
            "INSERT INTO SessionTable VALUES ('unsupported',99,'preview',1700000003,1,'','')",
        ])
        result = self.query()
        self.assertIsNone(result['messages'][0]['new_message_count'])
        self.assertIsNone(result['total_new_message_count'])


if __name__ == '__main__':
    unittest.main()
