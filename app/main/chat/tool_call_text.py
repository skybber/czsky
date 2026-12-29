"""Tool calls which the model wrote as text.

Models sometimes write the call in their native format into the answer and Ollama does not recognize it. The markup
must not be shown to the user and the call is executed as any other.
"""

import json
import re

_MARKERS = ('<tool_call>', '<function=')
_FUNCTION = re.compile(r'<function=([\w.]+)>(.*?)(?:</function>|$)', re.DOTALL)
_PARAMETER = re.compile(r'<parameter=(\w+)>(.*?)</parameter>', re.DOTALL)
_JSON_CALL = re.compile(r'<tool_call>\s*(\{.*?\})\s*(?:</tool_call>|$)', re.DOTALL)


class TextFilter:
    """Passes the streamed text through until a tool call starts, the rest is collected."""

    def __init__(self):
        self.pending = ''
        self.markup = ''

    def feed(self, text):
        """Return the part of the text which can be shown."""
        if self.markup:
            self.markup += text
            return ''
        self.pending += text
        starts = [self.pending.find(marker) for marker in _MARKERS if marker in self.pending]
        if starts:
            visible, self.markup, self.pending = self.pending[:min(starts)], self.pending[min(starts):], ''
            return visible
        # The end of the text may be the beginning of a marker
        keep = max((size for marker in _MARKERS for size in range(1, len(marker))
                    if self.pending.endswith(marker[:size])), default=0)
        cut = len(self.pending) - keep
        visible, self.pending = self.pending[:cut], self.pending[cut:]
        return visible

    def finish(self):
        visible, self.pending = self.pending, ''
        return visible


def _parse_value(text):
    text = text.strip()
    try:
        return json.loads(text)
    except ValueError:
        return text


def parse_tool_calls(markup):
    calls = []
    for name, body in _FUNCTION.findall(markup):
        arguments = {key: _parse_value(value) for key, value in _PARAMETER.findall(body)}
        calls.append({'function': {'name': name, 'arguments': arguments}})
    if not calls:
        for text in _JSON_CALL.findall(markup):
            value = _parse_value(text)
            if isinstance(value, dict) and value.get('name'):
                calls.append({'function': {'name': str(value['name']), 'arguments': value.get('arguments') or {}}})
    return calls
