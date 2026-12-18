"""Authorized local MCP protocol check. Never print tool content or keys."""
import asyncio
import json
from pathlib import Path
import sys
from time import perf_counter


async def main():
    root = Path(__file__).resolve().parents[1]
    keyfile = Path.home()/'.wechat-cli/all_keys.json'
    existed = keyfile.exists()
    proc = await asyncio.create_subprocess_exec(sys.executable, '-I', '-B', '-m', 'wechat_cli.mcp_server', cwd=root,
                                               stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                                               stderr=asyncio.subprocess.PIPE)
    request_id = 0
    async def request(method, params=None):
        nonlocal request_id
        request_id += 1
        packet = {'jsonrpc': '2.0', 'id': request_id, 'method': method}
        if params is not None:
            packet['params'] = params
        proc.stdin.write((json.dumps(packet)+'\n').encode())
        await proc.stdin.drain()
        line = await asyncio.wait_for(proc.stdout.readline(), 60)
        if not line:
            raise RuntimeError('MCP process exited before response')
        response = json.loads(line)
        if response.get('id') != request_id or 'error' in response:
            raise RuntimeError('MCP protocol error')
        return response['result']

    async def call(name, arguments=None):
        start = perf_counter()
        result = await request('tools/call', {'name': name, 'arguments': arguments or {}})
        ok = not result.get('isError', False)
        print(json.dumps({'tool': name, 'ok': ok, 'elapsed_ms': round((perf_counter()-start)*1000, 2)}), flush=True)
        if not ok:
            raise RuntimeError('Tool failed (content suppressed)')
        return json.loads(result['content'][0]['text'])

    try:
        start = perf_counter()
        await request('initialize', {'protocolVersion': '2025-06-18', 'capabilities': {},
                                     'clientInfo': {'name': 'local-validation', 'version': '1'}})
        print(json.dumps({'initialized': True, 'startup_ms': round((perf_counter()-start)*1000, 2)}), flush=True)
        proc.stdin.write(b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
        await proc.stdin.drain()
        tools = await request('tools/list')
        print(json.dumps({'tool_count': len(tools['tools'])}), flush=True)
        sessions = await call('wechat_sessions', {'limit': 5})
        await call('wechat_sessions', {'limit': 1})
        await call('wechat_contacts', {'limit': 1})
        await call('wechat_unread', {'limit': 1})
        await call('wechat_favorites', {'limit': 1})
        group = next((item['username'] for item in sessions if item.get('is_group')), None)
        if group is None:
            candidates = await call('wechat_contacts', {'query': '@chatroom', 'limit': 20})
            for item in candidates:
                result = await request('tools/call', {'name': 'wechat_history', 'arguments': {'chat_name': item['username'], 'limit': 1}})
                if not result.get('isError', False) and json.loads(result['content'][0]['text']).get('count'):
                    group = item['username']
                    break
        if group:
            await call('wechat_history', {'chat_name': group, 'limit': 2})
            await call('wechat_search', {'keyword': '的', 'chat': [group], 'limit': 2})
            await call('wechat_members', {'group_name': group})
            await call('wechat_stats', {'chat_name': group})
            await call('wechat_export', {'chat_name': group, 'limit': 2})
        else:
            print(json.dumps({'group_checks': 'no_recent_group_available'}), flush=True)
        first = await call('wechat_new_messages')
        second = await call('wechat_new_messages')
        if not first.get('first_call') or second.get('first_call'):
            raise RuntimeError('Incremental state was not reused')
        proc.stdin.close()
        await asyncio.wait_for(proc.wait(), 15)
        clean = proc.returncode == 0 and not await proc.stdout.read() and not await proc.stderr.read()
        print(json.dumps({'eof_exit_clean': clean, 'new_default_key_file': not existed and keyfile.exists()}), flush=True)
        return int(not clean or (not existed and keyfile.exists()))
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()


if __name__ == '__main__':
    try:
        sys.exit(asyncio.run(main()))
    except Exception as error:
        print(json.dumps({'status': 'mcp_smoke_failed', 'error_type': type(error).__name__}))
        sys.exit(1)
