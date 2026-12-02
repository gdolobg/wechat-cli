"""get-new-messages 命令 — 增量消息查询，状态持久化到磁盘"""

import json
import hashlib
import os
from pathlib import Path
import re
from contextlib import closing
from datetime import datetime

import click

from ..core.config import STATE_DIR
from ..core.contacts import get_contact_names
from ..core.db_cache import DatabaseAccessError
from ..core.messages import decompress_content, format_msg_type
from ..output.formatter import output, report_error

STATE_FILE = os.path.join(STATE_DIR, "last_check.json")


def _load_last_state():
    if not os.path.exists(STATE_FILE):
        return {}
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError):
        return {}


def _save_last_state(state):
    os.makedirs(STATE_DIR, exist_ok=True)
    with open(STATE_FILE, 'w', encoding="utf-8") as f:
        json.dump(state, f)


def _save_state(app, state):
    if getattr(app, 'memory_only', False):
        app.last_message_state = state
    else:
        _save_last_state(state)


def _message_snapshot(app, previous):
    """Count newly inserted local records using per-database/table ID cursors."""
    cursors, counts = {}, {}
    root = Path(app.db_dir)
    paths = sorted((root / 'message').glob('message_*.db'))
    for path in paths:
        if not re.fullmatch(r'message_\d+\.db', path.name):
            continue
        relative = path.relative_to(root).as_posix()
        database = app.cache.get(relative)
        if database is None:
            raise DatabaseAccessError('消息数据库暂不可用，本次检查状态未推进，请重试')
        with closing(database.connect()) as conn:
            # MAX and COUNT must observe the same WAL snapshot for this database.
            conn.execute('BEGIN')
            tables = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'Msg_%'").fetchall()
            cursors[relative] = {}
            for (table,) in tables:
                if not re.fullmatch(r'Msg_[0-9a-f]{32}', table):
                    continue
                maximum = conn.execute(f'SELECT MAX(local_id) FROM [{table}]').fetchone()[0] or 0
                cursors[relative][table] = maximum
                if previous is None:
                    continue
                old = previous.get(relative, {}).get(table, 0)
                if maximum < old:
                    raise DatabaseAccessError('消息记录发生重建，请重启 MCP 或重置增量状态后重新建立基线')
                delta = conn.execute(f'SELECT COUNT(*) FROM [{table}] WHERE local_id > ? AND local_id <= ?', (old, maximum)).fetchone()[0] if maximum > old else 0
                counts[table] = counts.get(table, 0) + delta
    return cursors, counts


@click.command("new-messages")
@click.option("--format", "fmt", default="json", type=click.Choice(["json", "text"]), help="输出格式")
@click.pass_context
def new_messages(ctx, fmt):
    """返回更新会话的最新消息预览和新增记录条数

    \b
    示例:
      wechat-cli new-messages               # 首次: 返回未读消息并记录状态
      wechat-cli new-messages               # 再次: 仅返回新增消息
      wechat-cli new-messages --format text  # 纯文本输出
    \b
    状态文件: ~/.wechat-cli/last_check.json (删除此文件可重置)
    """
    app = ctx.obj
    last_state = app.last_message_state if getattr(app, 'memory_only', False) else _load_last_state()
    account = hashlib.sha256(os.path.normcase(os.path.realpath(app.db_dir)).encode()).hexdigest()
    first_call = not last_state or last_state.get('version') != 2 or last_state.get('account') != account
    cursors, counts = _message_snapshot(app, None if first_call else last_state['cursors'])

    path = app.cache.get(os.path.join("session", "session.db"))
    if not path:
        report_error("错误: 无法解密 session.db")
        ctx.exit(3)

    names = get_contact_names(app.cache, app.decrypted_dir)
    with closing(path.connect()) as conn:
        rows = conn.execute("""
            SELECT username, unread_count, summary, last_timestamp,
                   last_msg_type, last_msg_sender, last_sender_display_name
            FROM SessionTable
            WHERE last_timestamp > 0
            ORDER BY last_timestamp DESC
        """).fetchall()

    curr_state = {}
    for r in rows:
        username, unread, summary, ts, msg_type, sender, sender_name = r
        curr_state[username] = {
            'unread': unread, 'summary': summary, 'timestamp': ts,
            'msg_type': msg_type, 'sender': sender or '', 'sender_name': sender_name or '',
        }

    next_state = {'version': 2, 'account': account, 'cursors': cursors,
                  'sessions': {u: s['timestamp'] for u, s in curr_state.items()}}

    if first_call:
        # 首次调用：保存状态，返回未读

        unread_msgs = []
        for username, s in curr_state.items():
            if s['unread'] and s['unread'] > 0:
                display = names.get(username, username)
                is_group = '@chatroom' in username
                summary = s['summary']
                if isinstance(summary, bytes):
                    summary = decompress_content(summary, 4) or '(压缩内容)'
                if isinstance(summary, str) and ':\n' in summary:
                    summary = summary.split(':\n', 1)[1]
                time_str = datetime.fromtimestamp(s['timestamp']).strftime('%H:%M')
                unread_msgs.append({
                    'chat': display,
                    'username': username,
                    'is_group': is_group,
                    'unread': s['unread'],
                    'new_message_count': None,
                    'last_message': str(summary or ''),
                    'msg_type': format_msg_type(s['msg_type']),
                    'time': time_str,
                    'timestamp': s['timestamp'],
                })

        _save_state(app, next_state)
        if fmt == 'json':
            output({'first_call': True, 'unread_count': len(unread_msgs), 'total_new_message_count': None, 'messages': unread_msgs}, 'json')
        else:
            if unread_msgs:
                lines = []
                for m in unread_msgs:
                    tag = " [群]" if m['is_group'] else ""
                    lines.append(f"[{m['time']}] {m['chat']}{tag} ({m['unread']}条未读): {m['last_message']}")
                output(f"当前 {len(unread_msgs)} 个未读会话:\n\n" + "\n".join(lines), 'text')
            else:
                output("当前无未读消息（已记录状态，下次调用将返回新消息）", 'text')
        return

    # 后续调用：对比差异
    new_msgs = []
    for username, s in curr_state.items():
        prev_ts = last_state['sessions'].get(username, 0)
        table = 'Msg_' + hashlib.md5(username.encode()).hexdigest()
        count = counts.get(table)
        if s['timestamp'] > prev_ts or (count is not None and count > 0):
            display = names.get(username, username)
            is_group = '@chatroom' in username
            summary = s['summary']
            if isinstance(summary, bytes):
                summary = decompress_content(summary, 4) or '(压缩内容)'
            if isinstance(summary, str) and ':\n' in summary:
                summary = summary.split(':\n', 1)[1]

            sender_display = ''
            if is_group and s['sender']:
                sender_display = names.get(s['sender'], s['sender_name'] or s['sender'])

            new_msgs.append({
                'chat': display,
                'username': username,
                'is_group': is_group,
                'last_message': str(summary or ''),
                'new_message_count': count,
                'msg_type': format_msg_type(s['msg_type']),
                'sender': sender_display,
                'time': datetime.fromtimestamp(s['timestamp']).strftime('%H:%M:%S'),
                'timestamp': s['timestamp'],
            })

    _save_state(app, next_state)

    new_msgs.sort(key=lambda m: m['timestamp'])

    if fmt == 'json':
        total = sum(m['new_message_count'] for m in new_msgs) if all(m['new_message_count'] is not None for m in new_msgs) else None
        output({'first_call': False, 'new_count': len(new_msgs), 'total_new_message_count': total, 'messages': new_msgs}, 'json')
    else:
        if not new_msgs:
            output("无新消息", 'text')
        else:
            lines = []
            for m in new_msgs:
                entry = f"[{m['time']}] {m['chat']}"
                if m['is_group']:
                    entry += " [群]"
                entry += f": {m['msg_type']}"
                if m['sender']:
                    entry += f" ({m['sender']})"
                count_text = f"新增 {m['new_message_count']} 条" if m['new_message_count'] is not None else '新增条数不可用'
                entry += f" - {count_text} - {m['last_message']}"
                lines.append(entry)
            output(f"{len(new_msgs)} 个更新会话:\n\n" + "\n".join(lines), 'text')
