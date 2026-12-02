"""输出格式化 — JSON (大模型友好) / Text (人类可读)"""

import json
import sys
from contextvars import ContextVar

import click

# MCP handlers receive results directly without redirecting protocol stdout.
output_sink = ContextVar('wechat_output_sink', default=None)


def report_error(message):
    if output_sink.get() is not None:
        raise click.ClickException(message)
    click.echo(message, err=True)


def output_json(data, file=None):
    file = file or sys.stdout
    json.dump(data, file, ensure_ascii=False, indent=2)
    file.write('\n')


def output_text(text, file=None):
    file = file or sys.stdout
    file.write(text)
    if not text.endswith('\n'):
        file.write('\n')


def output(data, fmt='json', file=None):
    sink = output_sink.get()
    if sink is not None and file is None:
        sink(data, fmt)
        return
    if fmt == 'json':
        output_json(data, file)
    else:
        if isinstance(data, str):
            output_text(data, file)
        elif isinstance(data, dict) and 'text' in data:
            output_text(data['text'], file)
        else:
            output_json(data, file)
