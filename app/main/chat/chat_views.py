import json

from flask import Blueprint, Response, abort, current_app, jsonify, request, stream_with_context
from flask_babel import gettext as _
from flask_login import current_user, login_required
from flask_wtf.csrf import generate_csrf

from app import db

from .chat_service import MAX_MESSAGE_LENGTH, is_chat_available, sanitize_history, stream_answer
from .chat_tools import ActionError, execute_action

main_chat = Blueprint('main_chat', __name__)


@main_chat.app_template_global('is_chat_available')
def is_chat_available_for_current_user():
    # A global, macros imported without context do not see the context processors
    return is_chat_available(current_user)


def _get_payload():
    if not is_chat_available(current_user):
        abort(404)
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        abort(400)
    return payload


@main_chat.route('/chat/token', methods=['GET'])
def chat_token():
    """New CSRF token, a page with the map is often open longer than the token is valid."""
    if not is_chat_available(current_user):
        abort(404)
    response = jsonify(token=generate_csrf())
    response.headers['Cache-Control'] = 'no-store'
    return response


@main_chat.route('/chat/message', methods=['POST'])
@login_required
def chat_message():
    """Answer a message of the user, the answer is a stream of JSON lines."""
    payload = _get_payload()
    text = payload.get('text')
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_MESSAGE_LENGTH:
        abort(400)
    history = sanitize_history(payload.get('history'))
    user_id = current_user.id
    # Do not hold the database connection while the model is generating
    db.session.remove()

    def generate():
        for event in stream_answer(history, text.strip(), user_id):
            yield json.dumps(event, ensure_ascii=False) + '\n'

    return Response(stream_with_context(generate()), mimetype='application/x-ndjson',
                    headers={'Cache-Control': 'no-store', 'X-Accel-Buffering': 'no'})


@main_chat.route('/chat/confirm', methods=['POST'])
@login_required
def chat_confirm():
    """Execute an action proposed by the assistant and confirmed by the user."""
    token = _get_payload().get('token')
    if not isinstance(token, str):
        abort(400)
    try:
        return jsonify(ok=True, **execute_action(token, current_user.id))
    except ActionError as e:
        return jsonify(ok=False, message=str(e))
    except Exception:
        current_app.logger.exception('Chat action failed')
        return jsonify(ok=False, message=_('The action failed.')), 500
