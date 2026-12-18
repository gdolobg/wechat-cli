import contextlib
import hashlib
import hmac
import io
import struct
import time
import unittest

from wechat_cli.keys import windows_runtime as runtime


class RuntimeTests(unittest.TestCase):
    KEY = bytes(range(32))
    SALT = bytes(range(16))
    BASE = 0x10000

    def page(self):
        page = self.SALT + bytes([0xA7]) * 4016
        mac_key = hashlib.pbkdf2_hmac('sha512', self.KEY,
                                      bytes(b ^ 0x3A for b in self.SALT), 2, 32)
        return page + hmac.new(mac_key, page[16:] + struct.pack('<I', 1), hashlib.sha512).digest()

    def encoded(self, text):
        raw = text.encode('ascii')
        return bytes(b ^ runtime.XOR_MASK[i % len(runtime.XOR_MASK)] for i, b in enumerate(raw))

    def memory(self, *, length=None, pointer=None, name=True):
        data = bytearray(8192)
        name_off, node, config, blob = 300, 1000, 2000, 3000
        if name:
            data[name_off:name_off + len(runtime.CONFIG_NAME)] = runtime.CONFIG_NAME
        struct.pack_into('<QQ', data, node + 0x10, self.BASE + name_off, len(runtime.CONFIG_NAME))
        struct.pack_into('<Q', data, node + 0x28, self.BASE + config)
        payload = self.encoded("x'" + self.KEY.hex() + self.SALT.hex() + "'")
        struct.pack_into('<QQ', data, config + 0x90,
                         self.BASE + blob if pointer is None else pointer,
                         len(payload) if length is None else length)
        data[blob:blob + len(payload)] = payload
        def read(address, size):
            offset = address - self.BASE
            if offset < 0 or offset + size > len(data):
                return None
            return bytes(data[offset:offset + size])
        return [(self.BASE, len(data))], read

    def scan(self, regions, read, page=None, keys=None, remaining=None):
        keys = {} if keys is None else keys
        remaining = {self.SALT.hex()} if remaining is None else remaining
        result = runtime.scan_runtime(regions, read, {self.SALT.hex(): self.page() if page is None else page}, keys, remaining)
        self.assertIsInstance(result, dict)
        return keys, remaining

    def test_recovers_only_hmac_verified_key_without_output(self):
        regions, read = self.memory()
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            keys, remaining = self.scan(regions, read)
        self.assertEqual(keys, {self.SALT.hex(): self.KEY.hex()})
        self.assertEqual(remaining, set())
        self.assertEqual(stdout.getvalue() + stderr.getvalue(), '')

    def test_wrong_hmac_rejected(self):
        regions, read = self.memory()
        keys, remaining = self.scan(regions, read, page=self.page()[:-1] + b'\0')
        self.assertEqual(keys, {})
        self.assertEqual(remaining, {self.SALT.hex()})

    def test_invalid_pointer_length_and_failed_reads(self):
        for options in ({'pointer': 0}, {'pointer': 0xDEADBEEF}, {'length': 0}, {'length': 1025}):
            with self.subTest(options=options):
                self.assertEqual(self.scan(*self.memory(**options))[0], {})
        self.assertEqual(self.scan([(self.BASE, 8192)], lambda a, s: None)[0], {})

    def test_missing_config_and_existing_salt_are_unchanged(self):
        self.assertEqual(self.scan(*self.memory(name=False))[0], {})
        keys = {self.SALT.hex(): 'existing'}
        self.scan(*self.memory(), keys=keys, remaining=set())
        self.assertEqual(keys, {self.SALT.hex(): 'existing'})

    def test_decode_multiple_candidates_and_limits(self):
        key = self.KEY.hex()
        salt = self.SALT.hex()
        decoded = runtime.decode_candidates(self.encoded("x'" + key + "' X'" + key + salt + "'"))
        self.assertIn((key, None), decoded)
        self.assertIn((key, salt), decoded)
        for invalid in (b'', b'a' * 1025, self.encoded("x'bad'")):
            self.assertEqual(runtime.decode_candidates(invalid), [])

    def test_chunk_overlap_preserves_split_markers(self):
        data = b'.' * 30 + runtime.CONFIG_NAME + b'.' * 40 + struct.pack('<QQ', 123, 29) + b'.' * 40
        chunks = list(runtime.iter_chunks([(self.BASE, len(data))], lambda a, n: data[a-self.BASE:a-self.BASE+n], chunk_size=64, overlap=40))
        self.assertTrue(any(runtime.CONFIG_NAME in blob for _, blob in chunks))
        self.assertTrue(any(struct.pack('<QQ', 123, 29) in blob for _, blob in chunks))

    def test_expired_deadline(self):
        regions, read = self.memory()
        with self.assertRaises(runtime.ScanTimeout):
            list(runtime.iter_chunks(regions, read, deadline=time.monotonic() - 1))
        with self.assertRaises(runtime.ScanTimeout):
            runtime.scan_runtime(regions, read, {self.SALT.hex(): self.page()}, {}, {self.SALT.hex()}, deadline=time.monotonic() - 1)


if __name__ == '__main__':
    unittest.main()

class ChunkAndScannerTests(unittest.TestCase):
    KEY, SALT, BASE = RuntimeTests.KEY, RuntimeTests.SALT, RuntimeTests.BASE
    page, encoded = RuntimeTests.page, RuntimeTests.encoded
    memory, scan = RuntimeTests.memory, RuntimeTests.scan

    def test_runtime_across_chunk_boundaries(self):
        from unittest.mock import patch
        regions, read = self.memory()
        original = read(self.BASE, 8192)
        data = bytearray(original)
        data[300:300 + len(runtime.CONFIG_NAME)] = b'.' * len(runtime.CONFIG_NAME)
        data[505:505 + len(runtime.CONFIG_NAME)] = runtime.CONFIG_NAME
        data[1016:1032] = struct.pack('<QQ', self.BASE + 505, len(runtime.CONFIG_NAME))
        def reader(address, size):
            start = address - self.BASE
            return bytes(data[start:start + size]) if start >= 0 and start + size <= len(data) else None
        with patch.object(runtime, 'CHUNK_SIZE', 512):
            self.assertEqual(self.scan(regions, reader)[0], {self.SALT.hex(): self.KEY.hex()})

    def test_failed_or_partial_read_cannot_join_discontinuous_bytes(self):
        for middle in (None, b'B'):
            with self.subTest(middle=middle):
                reads = {0: b'A' * 8, 8: middle, 16: b'C' * 8}
                chunks = list(runtime.iter_chunks([(0, 24)], lambda a, n: reads[a], chunk_size=8, overlap=4))
                self.assertEqual(chunks[-1], (16, b'C' * 8))

    def test_scanner_legacy_priority_fallback_and_handle_cleanup(self):
        from unittest.mock import patch, MagicMock
        from wechat_cli.keys import scanner_windows as scanner
        salt = self.SALT.hex()
        dbs = [('synthetic.db', 'unused', 4096, salt, self.page())]
        for mode in ('legacy', 'runtime', 'timeout'):
            with self.subTest(mode=mode), contextlib.ExitStack() as stack:
                kernel = stack.enter_context(patch.object(scanner, 'kernel32', MagicMock()))
                kernel.OpenProcess.return_value = 123
                stack.enter_context(patch.object(scanner, 'collect_db_files', return_value=(dbs, {salt: ['synthetic.db']})))
                stack.enter_context(patch.object(scanner, '_enum_regions', return_value=[(self.BASE, 8)]))
                stack.enter_context(patch.object(scanner, 'iter_chunks', return_value=iter([(self.BASE, b'fake')])) )
                def legacy(*args):
                    if mode == 'legacy':
                        args[4][salt] = self.KEY.hex()
                        args[5].clear()
                    return 1
                stack.enter_context(patch.object(scanner, 'scan_memory_for_keys', side_effect=legacy))
                def fallback(regions, read_mem, pages, keys, remaining, **kwargs):
                    if mode == 'timeout':
                        raise runtime.ScanTimeout('synthetic timeout')
                    keys[salt] = self.KEY.hex()
                    remaining.clear()
                    return {'candidates': 1, 'matched_salts': 1}
                fallback_mock = stack.enter_context(patch.object(scanner, 'scan_runtime', side_effect=fallback))
                stack.enter_context(patch.object(scanner, 'cross_verify_keys'))
                stack.enter_context(patch.object(scanner, 'save_results', side_effect=lambda dbs, salts, keys, path, log: keys))
                if mode == 'timeout':
                    with self.assertRaises(runtime.ScanTimeout):
                        scanner.extract_keys('unused', None, pid=999, log=lambda *args: None)
                else:
                    self.assertEqual(scanner.extract_keys('unused', None, pid=999, log=lambda *args: None), {salt: self.KEY.hex()})
                self.assertEqual(fallback_mock.call_count, 0 if mode == 'legacy' else 1)
                kernel.CloseHandle.assert_called_once_with(123)
