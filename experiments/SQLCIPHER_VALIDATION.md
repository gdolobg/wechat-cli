# SQLCipher Windows synthetic validation

Validated on 2026-12-02. This experiment does not change the CLI database
access layer or its production dependencies. It accepts no real account paths
or keys, and does not access WeChat processes or `~/.wechat-cli`.

## Environment and reproduction

- Windows x64, CPython 3.12.1.
- `sqlcipher3==0.6.5`, prebuilt `cp312-cp312-win_amd64` PyPI wheel.
- Runtime reports SQLCipher `4.20.0 community`, SQLite `3.54.1`.
- `pycryptodome==3.23.0`, used for the existing project's page-decryption check.
- Dependencies installed only in the project's ignored `.venv`.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --only-binary=:all: --index-url https://pypi.org/simple -r experiments/requirements-sqlcipher.txt
.\.venv\Scripts\python.exe -B experiments/sqlcipher_probe.py
```

The driver maintainer documents self-contained wheels beginning with 0.6.2:
https://pypi.org/project/sqlcipher3/0.6.5/
This is a third-party binding, not a Zetetic-supplied Windows package. Its
published binary/source correspondence and supply chain were not audited here.

## Results: 5 tests passed

1. Create and read 1,000 synthetic messages using a random 32-byte raw key.
   SQLCipher 4 compatibility mode uses 4096-byte pages and HMAC-SHA512.
   The project's existing `verify_enc_key` accepts the first encrypted page;
   its existing `decrypt_page` also decodes that page in memory and confirms
   the 80 reserved bytes. No plaintext page is written to disk.
2. A wrong raw key and ordinary SQLite both fail to read the encrypted schema.
3. URI `mode=ro` plus `query_only=ON` permits SELECT and rejects writes. Main
   database write rejection also holds with `query_only` disabled. The file's
   SHA-256 remains unchanged. A missing file is not created by read-only open.
4. With a writer kept open and auto-checkpoint disabled, a read-only reader
   sees a committed WAL-only row and a later commit. An encrypted main-only
   copy lacks that row, proving WAL participation. Reader operations do not
   change main/WAL content hashes; test data is not plaintext in WAL.
5. After a synthetic sorted SELECT with `temp_store=MEMORY`, the isolated test
   directory contains only the encrypted database, with no plaintext copy or
   unencrypted test-message marker.

All synthetic files are confined to per-test temporary directories under the
project and removed on completion. Keys remain in memory and are never printed;
SQL tracing is not enabled, and native SQLCipher logging is disabled in the probe.

## Boundaries for the next phase

- This demonstrates feasibility on generated SQLCipher 4 files, not actual
  WeChat compatibility or a speedup on a large database.
- No real WeChat database, key file, login state, or process was accessed.
- `mode=ro` does not promise zero filesystem activity: WAL coordination may
  access/create/update `-shm` depending on permissions and existing files. The
  probe checks main/WAL content, not that shared-memory metadata is untouched.
- Do not use `immutable=1` on a live changing database to avoid lock handling.
- `temp_store=MEMORY` and the absence of a plaintext DB copy do not guarantee
  plaintext can never enter OS paging, crash dumps, or other process storage.
- Before production integration, separately verify actual WeChat parameters,
  its database/WAL locking and consistency behavior, file permissions, and
  representative cold-query performance. Existing CLI caching remains intact.

References:

- Raw-key semantics, compatibility settings and logging:
  https://www.zetetic.net/sqlcipher/sqlcipher-api/
- SQLite WAL and read-only constraints:
  https://sqlite.org/wal.html

## Local WeChat preflight (2026-12-02, separately authorized)

- Running process: `WeChat.exe`, not the project's supported `Weixin.exe`.
- Installed executable product version: `3.9.12.1000`; file version: `3.9.12.51`.
- Default CLI configuration and key files are absent.
- The legacy WeChat configuration points to one account with
  `Msg/MicroMsg.db` (approximately 9.9 MiB); its header is not plaintext SQLite.
- No v4 `db_storage` directory was found through the configured root.
- Read only configuration, executable version metadata and 16 database header
  bytes. No chat content or keys were printed or extracted; no database was
  decrypted and no SQL query was attempted against the real database.
- Real-data SQLCipher compatibility, WAL behavior and performance remain
  unverified: obtaining a v3-compatible key and determining its encryption
  settings is a prerequisite. The current v4-only scanner cannot provide that.
- Synthetic validation above remains valid but does not establish v3 support.

## Updated local WeChat validation (after user upgrade, 2026-12-02)

The updated application runs as `Weixin.exe`; automatic discovery now finds
30 encrypted databases (approximately 383.1 MiB), including 10 message files.
An explicitly authorized elevated run of `sqlcipher_local_probe.py` obtained
30 salt/key matches in 3.353 seconds. Keys were kept only in process memory:
the scanner's JSON writer and its logging were replaced for this probe.

Results for the 12 selected databases (session, contact and all 10 message files):

- All 12 passed the existing first-page HMAC check and SQLCipher schema reads.
- All connections used URI `mode=ro`, `query_only=ON`, memory temp storage and
  disabled native logging. No write statement or checkpoint was issued.
- All 12 had a WAL file and reported WAL journal mode. This establishes reading
  live WAL-mode databases, not proof that any particular sampled real row was
  WAL-only. WAL-only visibility was independently established synthetically.
- Session query returned 20 timestamp rows. Eight message files had tables
  matching the project's `Msg_[0-9a-f]{32}` pattern: seven samples returned 20
  records and one returned 2. The other two files passed schema reads but had
  no matching tables, so no message sample was attempted there.
- Open plus schema reads: 11.93–31.13 ms; message sample SELECT: 0.44–42.97 ms.
  These are single observations after memory scanning, not an OS-cache-cold
  benchmark or a measured comparison against full-file decryption.
- No plaintext database copy or key file was generated by this script. No chat
  text, account identifiers, database paths, or key values were emitted.

The first sandbox run could not enumerate processes. An elevated attempt then
exposed a ctypes address-argument mismatch in the experiment; correcting the
probe's Windows API declarations enabled the successful run. Production code
was not changed. The experiment explicitly sets 64-bit handle/address types.

Conclusion: direct SQLCipher 4 read-only access is compatible with the tested
local v4 database schema and sampled messages. Production CLI integration,
full-database integrity, large searches, sustained concurrent use and strict
cold-query performance are still outside this validation. WAL shared-memory
coordination can touch metadata; no claim of zero filesystem activity is made.

## Production query integration (2026-12-02)

- `DBCache.get()` now returns an encrypted database handle. Its `connect()`
  uses the tested SQLCipher 4 raw-key settings, URI read-only mode, memory temp
  storage, disabled native logs and a three-second busy timeout.
- All query commands use these handles; legacy plaintext-directory fallbacks
  were removed. Old cache files are left untouched. The legacy decryption
  utility remains for the independent experiment but is not called by queries.
- Windows process API declarations now specify 64-bit handles and addresses.
- Synthetic command tests cover JSON and text output, history pagination,
  global and scoped search, contact details, groups, stats, favorites, export,
  incremental state, read-only WAL, key failures, path boundaries, permission
  and busy errors, and preservation/avoidance of old plaintext cache files.
- The authorized `cli_local_smoke.py` exercised production command callbacks
  with in-memory real keys and captured outputs: sessions, unread, contacts,
  favorites, history, scoped search, stats, members, export and two incremental
  calls all passed. Incremental state was isolated in a temporary directory;
  no real key file or plaintext database was written. No chat output was logged.
- Observed command times were approximately 1–175 ms, with shared process
  state and OS caches. These are smoke-test timings, not cold-start benchmarks.
- No release artifacts were rebuilt. Published binaries still require a new
  build. Full-scale search performance and sustained concurrency remain untested.
