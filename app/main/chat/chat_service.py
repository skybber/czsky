"""Conversation loop: model -> tools -> model, reported as a stream of events for the chat window."""

import json
import threading
import time

import redis
from flask import current_app
from flask_babel import gettext as _

from app.compat.flask_rq import get_connection

from .chat_links import find_object_links
from .chat_prompt import build_system_prompt
from .chat_tools import get_tool_definitions, run_tool
from .ollama_client import OllamaError, stream_chat
from .tool_call_text import TextFilter, parse_tool_calls

MAX_ROUNDS = 10
MAX_TOOL_CALLS = 25
MAX_CONCURRENT_CHATS = 2
MAX_MESSAGE_LENGTH = 4000
MAX_HISTORY_MESSAGES = 200
# Questions of the user sent to the model with their answers, and how many of them keep the tool results
MAX_HISTORY_TURNS = 10
MAX_HISTORY_TURNS_WITH_TOOLS = 3
# Notes about confirmed proposals, written by chat_tools.py and chat.js. They belong to the previous question.
APPLICATION_NOTE_PREFIX = '[The application:'

# Measured on the tool definitions, 15 thousand characters are 4.5 thousand tokens. Czech needs more tokens.
CHARS_PER_TOKEN = 2.5
ANSWER_TOKENS = 3000
OMITTED_RESULT = '{"note":"older result omitted, call the tool again if needed"}'

_message_counts = {}
_message_counts_lock = threading.Lock()
_chat_slots = threading.BoundedSemaphore(MAX_CONCURRENT_CHATS)


def is_chat_configured():
    return bool(current_app.config.get('OLLAMA_URL') and current_app.config.get('OLLAMA_MODEL'))


def is_chat_available(user):
    """The chat is for all logged-in users, its tools work with the data of the user."""
    return is_chat_configured() and user.is_authenticated


def _count_message(user_id):
    """Number of messages of the user in the current hour, including this one."""
    hour = int(time.time() // 3600)
    key = f'chat-rate:{user_id}:{hour}'
    try:
        connection = get_connection()
        count = connection.incr(key)
        connection.expire(key, 3600)
        return count
    except redis.RedisError as e:
        current_app.logger.warning('Redis is not available, chat messages are counted per process: %s', e)
    with _message_counts_lock:
        for old_key in [item for item in _message_counts if not item.endswith(f':{hour}')]:
            del _message_counts[old_key]
        _message_counts[key] = _message_counts.get(key, 0) + 1
        return _message_counts[key]


def sanitize_history(history):
    """Conversation kept by the browser, reduced to the fields and roles which are allowed there."""
    if not isinstance(history, list):
        return []
    messages = []
    for message in history[-MAX_HISTORY_MESSAGES:]:
        if not isinstance(message, dict) or message.get('role') not in ('user', 'assistant', 'tool') \
                or not isinstance(message.get('content', ''), str):
            continue
        clean = {'role': message['role'], 'content': message.get('content', '')}
        if message['role'] == 'assistant' and isinstance(message.get('tool_calls'), list):
            clean['tool_calls'] = message['tool_calls']
        if message['role'] == 'tool':
            clean['tool_name'] = str(message.get('tool_name', ''))
        messages.append(clean)
    return messages


def select_history(messages):
    """Last turns of the conversation, the older ones without tool calls and results."""
    starts = [i for i, message in enumerate(messages)
              if message['role'] == 'user' and not message['content'].startswith(APPLICATION_NOTE_PREFIX)]
    starts = starts[-MAX_HISTORY_TURNS:]
    if not starts:
        return []
    with_tools_from = starts[-MAX_HISTORY_TURNS_WITH_TOOLS:][0]
    selected = []
    for message in messages[starts[0]:with_tools_from]:
        if message['role'] != 'tool' and message['content']:
            selected.append({'role': message['role'], 'content': message['content']})
    return selected + messages[with_tools_from:]


def _size(value):
    return len(json.dumps(value, ensure_ascii=False))


def fit_messages(messages, max_chars):
    """Drop the oldest turns, then the oldest tool results of the last turn, to fit into the context."""
    messages = list(messages)
    while _size(messages) > max_chars:
        next_turn = next((i for i, message in enumerate(messages) if i > 0 and message['role'] == 'user'), None)
        if next_turn is None:
            break
        messages = messages[next_turn:]
    for i, message in enumerate(messages):
        if _size(messages) <= max_chars:
            break
        if message['role'] == 'tool' and len(message['content']) > len(OMITTED_RESULT):
            messages[i] = {**message, 'content': OMITTED_RESULT}
    return messages


def stream_answer(history, text, user_id):
    """Yield events: tool, text, confirm, error and finally done with the new messages of the conversation."""
    if _count_message(user_id) > current_app.config['CHAT_MESSAGES_PER_HOUR']:
        yield {'type': 'error', 'message': _('You have asked too many questions, try it again in an hour.')}
        return
    if not _chat_slots.acquire(blocking=False):
        yield {'type': 'error', 'message': _('The assistant is busy, try it again in a moment.')}
        return
    try:
        yield from _stream_answer(history, text, user_id)
    except OllamaError as e:
        current_app.logger.error('Ollama failed: %s', e)
        yield {'type': 'error', 'message': _('The assistant is not available now.')}
    except Exception:
        current_app.logger.exception('Chat failed')
        yield {'type': 'error', 'message': _('The assistant is not available now.')}
    finally:
        _chat_slots.release()


def _find_links(*texts):
    try:
        with current_app.app_context():
            return find_object_links('\n'.join(texts))
    except Exception:
        # The answer is more important than its links
        current_app.logger.exception('Searching for links failed')
        return {}


def _stream_answer(history, text, user_id):
    config = current_app.config
    tools = get_tool_definitions()
    system = {'role': 'system', 'content': build_system_prompt()}
    context_chars = (config['OLLAMA_NUM_CTX'] - ANSWER_TOKENS) * CHARS_PER_TOKEN
    max_chars = max(context_chars - _size(tools) - _size(system), 4000)

    history = select_history(history)
    new_messages = [{'role': 'user', 'content': text}]
    tool_call_count = 0
    for round_number in range(MAX_ROUNDS):
        content, tool_calls, text_filter = '', [], TextFilter()
        messages = [system] + fit_messages(history + new_messages, max_chars)
        # The tools are sent in every round, without them Ollama passes the calls of the model as text
        for chunk in stream_chat(config['OLLAMA_URL'], config['OLLAMA_MODEL'], config['OLLAMA_NUM_CTX'],
                                 messages, tools):
            visible = text_filter.feed(chunk.get('content') or '')
            if visible:
                content += visible
                yield {'type': 'text', 'text': visible}
            tool_calls.extend(chunk.get('tool_calls') or [])
        visible = text_filter.finish()
        if visible:
            content += visible
            yield {'type': 'text', 'text': visible}
        if text_filter.markup:
            current_app.logger.warning('The model wrote a tool call as text: %s', text_filter.markup[:500])
            tool_calls.extend(parse_tool_calls(text_filter.markup))

        is_last_round = round_number == MAX_ROUNDS - 1
        if not tool_calls or is_last_round:
            if not content.strip():
                content = _('I could not finish the answer, try to ask more simply.')
                yield {'type': 'text', 'text': content}
            new_messages.append({'role': 'assistant', 'content': content})
            break
        new_messages.append({'role': 'assistant', 'content': content, 'tool_calls': tool_calls})

        for call in tool_calls:
            function = call.get('function') or {}
            name, arguments = function.get('name', ''), function.get('arguments') or {}
            tool_call_count += 1
            proposal = None
            if tool_call_count > MAX_TOOL_CALLS:
                result = '{"error":"Too many tool calls, answer now from what you know"}'
            else:
                yield {'type': 'tool', 'name': name}
                result, proposal = run_tool(name, arguments, user_id)
            new_messages.append({'role': 'tool', 'tool_name': name, 'content': result})
            if proposal:
                yield {'type': 'confirm', **proposal,
                       'links': _find_links(*proposal['objects'], *(row[1] for row in proposal['rows']))}

    answers = [message['content'] for message in new_messages if message['role'] == 'assistant']
    yield {'type': 'done', 'messages': new_messages, 'links': _find_links(*answers)}
