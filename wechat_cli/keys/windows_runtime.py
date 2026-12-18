"""Read-only WCDB Config.Cipher discovery, verified on Windows 4.2.1.56.

Layout reference: TANGandXUE/wcdb-key-tool (MIT), wcdb_key_tool_windows.py.
Only validated database keys leave this module; no memory values are logged.
"""
import re
import struct
from time import monotonic

from .common import verify_enc_key

CONFIG_NAME = b'com.Tencent.WCDB.Config.Cipher'
XOR_MASK = bytes.fromhex('d2c7442458020000004889442450488b450048844c2448488944254048584c24')
CHUNK_SIZE = 2 * 1024 * 1024
USER_LIMIT = 0x800000000000
MAX_BLOB = 1024
MAX_REFERENCES = 4096
LITERAL = re.compile(rb"[xX]'([0-9a-fA-F]{64,192})'")


class ScanTimeout(RuntimeError):
    pass


def _check_time(deadline):
    if deadline is not None and monotonic() >= deadline:
        raise ScanTimeout('微信只读扫描达到时间上限，请检查客户端版本和登录状态')


def iter_chunks(regions, read_mem, *, chunk_size=CHUNK_SIZE, overlap=256, deadline=None):
    """Bound allocations; retain overlap only across successfully read bytes."""
    if chunk_size <= 0 or not 0 <= overlap < chunk_size:
        raise ValueError('Invalid chunk size or overlap')
    tail, previous_end = b'', None
    for base, size in regions:
        if base != previous_end:
            tail = b''
        for offset in range(0, size, chunk_size):
            _check_time(deadline)
            requested = min(chunk_size, size - offset)
            data = read_mem(base + offset, requested)
            if not data or len(data) > requested:
                tail = b''
                continue
            joined = tail + data
            yield base + offset - len(tail), joined
            tail = joined[-overlap:] if overlap and len(data) == requested else b''
        previous_end = base + size


def decode_candidates(blob):
    if not blob or len(blob) > MAX_BLOB:
        return []
    decoded = bytes(value ^ XOR_MASK[i % len(XOR_MASK)] for i, value in enumerate(blob))
    candidates = set()
    for match in LITERAL.finditer(decoded):
        run = match.group(1).decode('ascii').lower()
        starts = [0] if len(run) <= 96 else range(0, len(run) - 63, 32)
        for start in starts:
            candidates.add((run[start:start + 64], run[start + 64:start + 96] if start + 96 <= len(run) else None))
    return sorted(candidates, key=lambda item: (item[0], item[1] or ''))


def _read(read_mem, address, size):
    if not 0x10000 <= address < USER_LIMIT or not 0 < size <= MAX_BLOB or address + size > USER_LIMIT:
        return None
    data = read_mem(address, size)
    return data if data is not None and len(data) == size else None


def scan_runtime(regions, read_mem, pages, key_map, remaining_salts, *, deadline=None):
    """Follow bounded object references, then require a database page HMAC match."""
    stats = {'config_names': 0, 'object_refs': 0, 'blobs': 0, 'candidates': 0, 'matched_salts': 0}
    if not remaining_salts:
        return stats
    addresses = set()
    for base, data in iter_chunks(regions, read_mem, chunk_size=CHUNK_SIZE, deadline=deadline):
        position = data.find(CONFIG_NAME)
        while position >= 0:
            addresses.add(base + position)
            if len(addresses) > 64:
                raise RuntimeError('WCDB 配置名称数量超出安全扫描上限')
            position = data.find(CONFIG_NAME, position + 1)
    stats['config_names'] = len(addresses)
    if not addresses:
        return stats
    patterns = [struct.pack('<QQ', address, len(CONFIG_NAME)) for address in sorted(addresses)]
    seen_nodes, seen_objects, seen_candidates = set(), set(), set()
    for base, data in iter_chunks(regions, read_mem, chunk_size=CHUNK_SIZE, deadline=deadline):
        for pattern in patterns:
            position = data.find(pattern)
            while position >= 0:
                _check_time(deadline)
                node_address = base + position - 0x10
                position = data.find(pattern, position + 1)
                if node_address in seen_nodes:
                    continue
                seen_nodes.add(node_address)
                if len(seen_nodes) > MAX_REFERENCES:
                    raise RuntimeError('WCDB 配置引用数量超出安全扫描上限')
                stats['object_refs'] += 1
                node = _read(read_mem, node_address, 0x50)
                if node is None or struct.unpack_from('<QQ', node, 0x10) != struct.unpack('<QQ', pattern):
                    continue
                config = struct.unpack_from('<Q', node, 0x28)[0]
                if config in seen_objects:
                    continue
                seen_objects.add(config)
                descriptor = _read(read_mem, config + 0x88, 0x28)
                if descriptor is None:
                    continue
                pointer, length = struct.unpack_from('<QQ', descriptor, 8)
                blob = _read(read_mem, pointer, length)
                if blob is None:
                    continue
                stats['blobs'] += 1
                for key_hex, salt in decode_candidates(blob):
                    if (key_hex, salt) in seen_candidates:
                        continue
                    seen_candidates.add((key_hex, salt))
                    stats['candidates'] += 1
                    key = bytes.fromhex(key_hex)
                    # Embedded salt narrows the work, but the HMAC is authoritative.
                    targets = [salt] if salt in remaining_salts else list(remaining_salts)
                    for target in targets:
                        _check_time(deadline)
                        if target in pages and verify_enc_key(key, pages[target]):
                            key_map[target] = key_hex
                            remaining_salts.discard(target)
                            stats['matched_salts'] += 1
                    del key
                    if not remaining_salts:
                        return stats
    return stats
