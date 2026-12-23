#!/usr/bin/env python3
"""Serve a scripted Messages API that asks Claude Code to run each permission probe in turn."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import sys
from typing import Any


def tool_results(messages: list[dict[str, Any]]) -> dict[str, str]:
    """Return the text of each tool result in a conversation, by tool use ID."""
    results = {}
    for message in messages:
        content = message.get('content')
        for block in content if isinstance(content, list) else []:
            if block.get('type') == 'tool_result':
                body = block.get('content') or ''
                results[block['tool_use_id']] = body if isinstance(body, str) else json.dumps(body)
    return results


def next_block(probes: list[dict[str, Any]], results: dict[str, str]) -> dict[str, Any]:
    """Return the tool call of the first probe without a result, or a closing text."""
    for probe in probes:
        if probe['id'] not in results:
            return {
                'type': 'tool_use',
                'id': probe['id'],
                'name': probe['tool'],
                'input': probe['input'],
            }
    return {'type': 'text', 'text': 'Done.'}


def events(model: str, block: dict[str, Any]) -> list[dict[str, Any]]:
    """Return the streaming events of a message that holds one content block."""
    if block['type'] == 'tool_use':
        start = {**block, 'input': {}}
        delta = {'type': 'input_json_delta', 'partial_json': json.dumps(block['input'])}
        stop_reason = 'tool_use'
    else:
        start = {'type': 'text', 'text': ''}
        delta = {'type': 'text_delta', 'text': block['text']}
        stop_reason = 'end_turn'
    message = {
        'id': 'msg_probe',
        'type': 'message',
        'role': 'assistant',
        'model': model,
        'content': [],
        'stop_reason': None,
        'stop_sequence': None,
        'usage': {'input_tokens': 1, 'output_tokens': 1},
    }
    return [
        {'type': 'message_start', 'message': message},
        {'type': 'content_block_start', 'index': 0, 'content_block': start},
        {'type': 'content_block_delta', 'index': 0, 'delta': delta},
        {'type': 'content_block_stop', 'index': 0},
        {
            'type': 'message_delta',
            'delta': {'stop_reason': stop_reason, 'stop_sequence': None},
            'usage': {'output_tokens': 1},
        },
        {'type': 'message_stop'},
    ]


def serve(probes: list[dict[str, Any]], results_file: Path, port: int) -> None:
    """Answer every Messages API request and record the tool results that it carries."""

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            request = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            block = {'type': 'text', 'text': 'Done.'}
            # Requests without tools are side calls, such as the session title.
            if request.get('tools'):
                results = tool_results(request['messages'])
                results_file.write_text(json.dumps(results), encoding='utf-8')
                block = next_block(probes, results)
            stream = ''.join(
                f'event: {event["type"]}\ndata: {json.dumps(event)}\n\n'
                for event in events(request.get('model', ''), block)
            ).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.send_header('Content-Length', str(len(stream)))
            self.end_headers()
            self.wfile.write(stream)

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            """Keep the probe output free of request logs."""

    HTTPServer(('127.0.0.1', port), Handler).serve_forever()


if __name__ == '__main__':
    serve(
        json.loads(Path(sys.argv[1]).read_text(encoding='utf-8')),
        Path(sys.argv[2]),
        int(sys.argv[3]),
    )
