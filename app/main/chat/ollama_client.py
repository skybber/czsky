"""Minimal streaming client of the native Ollama chat API.

The native API is used instead of the OpenAI compatible one, because only the native one
lets the request set the context size (num_ctx).
"""

import json

import requests

CONNECT_TIMEOUT = 5
READ_TIMEOUT = 180
TEMPERATURE = 0.3


class OllamaError(Exception):
    """Ollama is not reachable or refused the request."""


def stream_chat(base_url, model, num_ctx, messages, tools):
    """Yield message chunks (dicts with optional content, thinking and tool_calls)."""
    payload = {
        'model': model,
        'messages': messages,
        'tools': tools,
        'stream': True,
        # Lower than the default of the models: fewer garbled words and wrong numbers
        'options': {'num_ctx': num_ctx, 'temperature': TEMPERATURE},
    }
    try:
        with requests.post(base_url.rstrip('/') + '/api/chat', json=payload, stream=True,
                           timeout=(CONNECT_TIMEOUT, READ_TIMEOUT)) as response:
            if response.status_code != 200:
                raise OllamaError(f'HTTP {response.status_code}: {response.text[:300]}')
            for line in response.iter_lines():
                if not line:
                    continue
                data = json.loads(line)
                if data.get('error'):
                    raise OllamaError(data['error'])
                yield data.get('message') or {}
                if data.get('done'):
                    return
            raise OllamaError('The response ended prematurely')
    except (requests.RequestException, ValueError) as e:
        raise OllamaError(str(e)) from e
