(function () {
    // Chat window of the assistant. The conversation is kept in the session storage of the tab,
    // the server is stateless. Answers come as JSON lines, see app/main/chat/chat_service.py

    const root = document.getElementById('czsky-chat');
    if (!root) {
        return;
    }
    // Only one chat in the window: not in iframes, except of the page shown by the fullscreen shell.
    try {
        if (window !== top && !(window.frameElement && window.frameElement.id === 'realfullscreen-iframe')) {
            return;
        }
    } catch (e) {
        return;
    }

    const texts = JSON.parse(root.dataset.texts);
    const storageKey = 'czskyChat:' + root.dataset.user;
    const mapEl = document.getElementById('fchart-div');
    const chatWindow = root.querySelector('.czsky-chat-window');
    const messagesEl = root.querySelector('.czsky-chat-messages');
    const form = root.querySelector('form');
    const input = root.querySelector('textarea');
    const sendBtn = form.querySelector('button');
    // The server selects from the history what the model gets, see select_history() in chat_service.py
    const MAX_HISTORY = 200;
    const MAX_VIEW = 100;

    // history: messages for the model, view: what is shown in the window
    let state = { open: false, history: [], view: [] };
    let abortController = null;

    function load() {
        try {
            state = Object.assign(state, JSON.parse(sessionStorage.getItem(storageKey) || '{}'));
        } catch (e) {
            // Storage not available or broken, start with an empty conversation
        }
    }

    function save() {
        state.history = state.history.slice(-MAX_HISTORY);
        state.view = state.view.slice(-MAX_VIEW);
        try {
            sessionStorage.setItem(storageKey, JSON.stringify(state));
        } catch (e) {
            // Storage not available or full, the conversation just does not survive the navigation
        }
    }

    function el(tag, className, text) {
        const node = document.createElement(tag);
        if (className) {
            node.className = className;
        }
        if (text !== undefined) {
            node.textContent = text;
        }
        return node;
    }

    // Pages open next to the map: the panel shows the page and the map moves to the object, see panel_shell.js.
    // Without the map the link leads to the map home page with the page in its panel.
    function createPageLink(text, url) {
        const link = el('a', '', text);
        link.href = '/?panel=' + encodeURIComponent(url);
        link.addEventListener('click', function (event) {
            if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) {
                return;
            }
            if (window.PanelShell && window.PanelShell.open(url + (url.includes('?') ? '&' : '?') + 'embed=panel')) {
                event.preventDefault();
            }
            if (window.innerWidth < 768) {
                // The chat covers the whole phone
                setOpen(false, false);
            }
        });
        return link;
    }

    // Append the text with names of objects as links. The names and URLs come from the server.
    function appendLinked(parent, text, links) {
        const names = Object.keys(links || {}).sort(function (a, b) { return b.length - a.length; });
        if (!names.length) {
            parent.appendChild(document.createTextNode(text));
            return parent;
        }
        // Not a part of a longer name, and not "M 59 %", which is the phase of the Moon
        const pattern = new RegExp('(?<![\\p{L}\\d])(' + names.map(function (name) {
            return name.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
        }).join('|') + ')(?![\\p{L}\\d]|-\\d|\\s*%)', 'u');
        text.split(pattern).forEach(function (part, i) {
            if (i % 2) {
                parent.appendChild(createPageLink(part, links[part]));
            } else if (part) {
                parent.appendChild(document.createTextNode(part));
            }
        });
        return parent;
    }

    function appendInline(parent, text, links) {
        text.split(/(\*\*[^*]+\*\*|`[^`]+`)/).forEach(function (part) {
            if (/^\*\*[^*]+\*\*$/.test(part)) {
                appendLinked(parent.appendChild(el('strong')), part.slice(2, -2), links);
            } else if (/^`[^`]+`$/.test(part)) {
                appendLinked(parent.appendChild(el('code')), part.slice(1, -1), links);
            } else if (part) {
                appendLinked(parent, part, links);
            }
        });
    }

    function tableCells(line) {
        return line.trim().replace(/^\||\|$/g, '').split('|').map(function (cell) { return cell.trim(); });
    }

    // Small subset of Markdown. The text of the model is never inserted as HTML,
    // the only links are those to the objects.
    function renderText(parent, text, links) {
        parent.textContent = '';
        let list = null;
        let table = null;
        text.split('\n').forEach(function (line) {
            const item = line.match(/^\s*(?:[-*•]|\d+\.)\s+(.*)$/);
            const isRow = /^\s*\|.*\|\s*$/.test(line);
            if (!item) {
                list = null;
            }
            if (!isRow) {
                table = null;
            }
            if (item) {
                if (!list) {
                    list = parent.appendChild(el(/^\s*\d/.test(line) ? 'ol' : 'ul'));
                }
                appendInline(list.appendChild(el('li')), item[1], links);
            } else if (isRow) {
                if (/^[\s|:-]+$/.test(line)) {
                    return;
                }
                const isHeader = !table;
                if (!table) {
                    table = parent.appendChild(el('div', 'czsky-chat-table')).appendChild(el('table'));
                }
                const row = table.appendChild(el('tr'));
                tableCells(line).forEach(function (cell) {
                    appendInline(row.appendChild(el(isHeader ? 'th' : 'td')), cell, links);
                });
            } else if (line.trim()) {
                const heading = line.match(/^#+\s+(.*)$/);
                const p = parent.appendChild(el('p'));
                appendInline(heading ? p.appendChild(el('strong')) : p, heading ? heading[1] : line, links);
            }
        });
    }

    function renderProposal(entry) {
        const box = el('div', 'czsky-chat-proposal');
        box.appendChild(el('strong', '', entry.heading));
        entry.rows.forEach(function (row) {
            const p = box.appendChild(el('p', '', row[0] + ': '));
            appendLinked(p.appendChild(el('b')), row[1], entry.links);
        });
        if (entry.objects.length) {
            appendLinked(box.appendChild(el('p')),
                texts.objects + ' (' + entry.objects.length + '): ' + entry.objects.join(', '), entry.links);
        }
        if (entry.not_found.length) {
            box.appendChild(el('p', 'czsky-chat-error', texts.notFound + ': ' + entry.not_found.join(', ')));
        }
        if (entry.warning) {
            box.appendChild(el('p', 'czsky-chat-error', entry.warning));
        }
        if (entry.status === 'open') {
            const buttons = box.appendChild(el('div', 'czsky-chat-buttons'));
            const confirmBtn = buttons.appendChild(el('button', 'ui small primary button', texts.confirm));
            const cancelBtn = buttons.appendChild(el('button', 'ui small basic button', texts.cancel));
            confirmBtn.type = cancelBtn.type = 'button';
            confirmBtn.disabled = cancelBtn.disabled = !!abortController;
            confirmBtn.addEventListener('click', function () {
                confirmBtn.disabled = cancelBtn.disabled = true;
                confirmProposal(entry);
            });
            cancelBtn.addEventListener('click', function () {
                finishProposal(entry, 'cancelled', texts.cancelled,
                    '[The application: the user cancelled the proposal, nothing was written.]');
            });
        } else {
            const result = box.appendChild(el('p', 'czsky-chat-result ' + entry.status, entry.message));
            if (entry.url) {
                result.appendChild(document.createTextNode(' '));
                result.appendChild(createPageLink(entry.link || entry.url, entry.url));
            }
        }
        return box;
    }

    function renderEntry(entry) {
        if (entry.type === 'proposal') {
            return renderProposal(entry);
        }
        const node = el('div', 'czsky-chat-' + entry.type);
        if (entry.type === 'assistant') {
            renderText(node, entry.text, entry.links);
        } else {
            node.textContent = entry.text;
        }
        return node;
    }

    function render() {
        messagesEl.querySelectorAll(':scope > :not(.czsky-chat-hint)').forEach(function (node) { node.remove(); });
        state.view.forEach(function (entry) { messagesEl.appendChild(renderEntry(entry)); });
        scrollDown();
    }

    function scrollDown() {
        messagesEl.scrollTop = messagesEl.scrollHeight;
    }

    function getPanelDocument() {
        const frame = window.PanelShell && document.getElementById('fcIframe');
        try {
            return frame ? frame.contentDocument : null;
        } catch (e) {
            return null;
        }
    }

    // Buttons in the navigation bar, in the map toolbar and in the navigation bar of the panel next to the map
    function getLaunchers() {
        const panelDocument = getPanelDocument();
        return [document, panelDocument].filter(Boolean).flatMap(function (doc) {
            return Array.from(doc.querySelectorAll('.czsky-chat-launcher'));
        });
    }

    function initLaunchers(doc) {
        doc.querySelectorAll('.czsky-chat-launcher').forEach(function (launcher) {
            launcher.addEventListener('click', function (event) {
                event.preventDefault();
                setOpen(!state.open, true);
            });
            launcher.addEventListener('keydown', function (event) {
                if (launcher.tagName === 'A' && (event.key === 'Enter' || event.key === ' ')) {
                    event.preventDefault();
                    launcher.click();
                }
            });
            launcher.classList.toggle('active', state.open);
            launcher.setAttribute('aria-expanded', String(state.open));
        });
    }

    // The map toolbar is hidden when there is no room for it, the button in the panel replaces it.
    function updatePanelLaunchers() {
        const panelDocument = getPanelDocument();
        const mapButton = document.getElementById('bchat');
        if (panelDocument) {
            panelDocument.querySelectorAll('.czsky-chat-launcher').forEach(function (launcher) {
                launcher.style.display = mapButton && mapButton.offsetParent ? 'none' : '';
            });
        }
    }

    // Next to the map the window is in the right corner of the map, beside the panel. The centered object must stay
    // visible: the window is either narrow enough to end before the middle of the map, or only in the lower half.
    const MAX_WIDTH = 400;
    const MIN_WIDTH = 300;
    const LOW_WIDTH = 340;
    const WINDOW_MARGIN = 16;
    const OBJECT_RADIUS = 50;
    // Strip with the buttons of the panel at the edge of the map
    const PANEL_BUTTONS_WIDTH = 44;

    function updateMapLayout() {
        const freeWidth = mapEl.clientWidth / 2 - PANEL_BUTTONS_WIDTH - OBJECT_RADIUS;
        const isLow = freeWidth < MIN_WIDTH;
        const width = Math.max(MIN_WIDTH, isLow
            ? Math.min(LOW_WIDTH, mapEl.clientWidth - WINDOW_MARGIN - PANEL_BUTTONS_WIDTH)
            : Math.min(MAX_WIDTH, freeWidth));
        const pageWidth = document.documentElement.clientWidth;
        const right = pageWidth - mapEl.getBoundingClientRect().right + PANEL_BUTTONS_WIDTH;
        chatWindow.style.setProperty('--chat-map-width', width + 'px');
        // Over the panel if the panel leaves almost nothing of the map
        chatWindow.style.setProperty('--chat-map-right', Math.min(right, pageWidth - width - WINDOW_MARGIN) + 'px');
        root.classList.toggle('czsky-chat-low', isLow);
        updatePanelLaunchers();
        scrollDown();
    }

    function initMap() {
        root.classList.add('czsky-chat-on-map');
        updateMapLayout();
        new ResizeObserver(updateMapLayout).observe(mapEl);
        window.addEventListener('resize', updateMapLayout);
        // The panel is created by the map later. Load events do not bubble, but they can be captured.
        document.addEventListener('load', function (event) {
            if (event.target.id === 'fcIframe' && getPanelDocument()) {
                initLaunchers(getPanelDocument());
                updatePanelLaunchers();
            }
        }, true);
        const panelDocument = getPanelDocument();
        if (panelDocument && panelDocument.readyState === 'complete') {
            initLaunchers(panelDocument);
            updatePanelLaunchers();
        }
    }

    function setOpen(open, focus) {
        state.open = open;
        chatWindow.hidden = !open;
        getLaunchers().forEach(function (launcher) {
            launcher.classList.toggle('active', open);
            launcher.setAttribute('aria-expanded', String(open));
        });
        if (open) {
            scrollDown();
            if (focus) {
                input.focus();
            }
        } else if (focus) {
            const launcher = getLaunchers().find(function (item) { return item.offsetParent; });
            if (launcher) {
                launcher.focus();
            }
        }
        save();
    }

    class LoggedOutError extends Error {}

    // The token of the page expires, but the page with the map stays open for hours. A request with an old token
    // is refused before anything is done, so it can be repeated with a new one.
    async function post(url, payload, signal) {
        let response = await postOnce(url, payload, signal);
        if (response.status === 400 || response.redirected) {
            const tokenResponse = await fetch(root.dataset.tokenUrl, { credentials: 'same-origin', signal: signal });
            if (tokenResponse.status === 404) {
                throw new LoggedOutError();
            }
            if (tokenResponse.ok) {
                root.dataset.csrf = (await tokenResponse.json()).token;
                response = await postOnce(url, payload, signal);
            }
        }
        return response;
    }

    function postOnce(url, payload, signal) {
        return fetch(url, {
            method: 'POST',
            credentials: 'same-origin',
            headers: { 'Content-Type': 'application/json', 'X-CSRFToken': root.dataset.csrf },
            body: JSON.stringify(payload),
            signal: signal,
        });
    }

    function finishProposal(entry, status, message, historyText, url, link) {
        entry.status = status;
        entry.message = message;
        entry.url = url || '';
        entry.link = link || '';
        if (historyText) {
            state.history.push({ role: 'user', content: historyText });
        }
        save();
        render();
    }

    async function confirmProposal(entry) {
        try {
            const response = await post(root.dataset.confirmUrl, { token: entry.token });
            const result = await response.json();
            finishProposal(entry, result.ok ? 'done' : 'failed', result.message,
                result.ok ? result.history : '[The application: the confirmed action failed. ' + result.message + ']',
                result.url, result.link);
        } catch (e) {
            // If the answer was lost, the action may have been executed. The button would be refused anyway.
            finishProposal(entry, 'failed', e instanceof LoggedOutError ? texts.loggedOut : texts.failed);
        }
    }

    async function readEvents(response, onEvent) {
        const reader = response.body.getReader();
        const decoder = new TextDecoder();
        let buffer = '';
        for (;;) {
            const chunk = await reader.read();
            buffer += decoder.decode(chunk.value || new Uint8Array(), { stream: !chunk.done });
            const lines = buffer.split('\n');
            buffer = lines.pop();
            lines.filter(Boolean).forEach(function (line) { onEvent(JSON.parse(line)); });
            if (chunk.done) {
                return;
            }
        }
    }

    async function send(text) {
        const controller = new AbortController();
        abortController = controller;
        sendBtn.disabled = true;
        state.view.push({ type: 'user', text: text });
        save();
        render();

        const status = messagesEl.appendChild(el('div', 'czsky-chat-status', texts.thinking));
        let answer = null;
        let answerEl = null;
        let finished = false;
        const turnStart = state.view.length;
        scrollDown();

        function onEvent(event) {
            if (controller.signal.aborted) {
                return;
            }
            const stick = messagesEl.scrollHeight - messagesEl.scrollTop - messagesEl.clientHeight < 60;
            if (event.type === 'text') {
                if (!answer) {
                    answer = { type: 'assistant', text: '' };
                    state.view.push(answer);
                    answerEl = messagesEl.insertBefore(renderEntry(answer), status);
                }
                answer.text += event.text;
                renderText(answerEl, answer.text);
            } else if (event.type === 'tool') {
                answer = null;
                status.textContent = texts.tools[event.name] || texts.thinking;
            } else if (event.type === 'confirm') {
                const entry = Object.assign({}, event, { type: 'proposal', status: 'open' });
                state.view.push(entry);
                messagesEl.insertBefore(renderEntry(entry), status);
                answer = null;
            } else if (event.type === 'error') {
                finished = true;
                state.view.push({ type: 'error', text: event.message });
            } else if (event.type === 'done') {
                finished = true;
                state.history = state.history.concat(event.messages);
                state.view.slice(turnStart).forEach(function (entry) {
                    if (entry.type === 'assistant') {
                        entry.links = event.links;
                    }
                });
            }
            if (stick) {
                scrollDown();
            }
        }

        try {
            const response = await post(root.dataset.messageUrl, { text: text, history: state.history }, controller.signal);
            if (!response.ok || response.redirected) {
                throw new Error('HTTP ' + response.status);
            }
            await readEvents(response, onEvent);
            if (!finished) {
                throw new Error('Incomplete answer');
            }
        } catch (e) {
            if (!controller.signal.aborted) {
                state.view.push({ type: 'error', text: e instanceof LoggedOutError ? texts.loggedOut : texts.failed });
            }
        }
        if (abortController === controller) {
            abortController = null;
            sendBtn.disabled = false;
            save();
            render();
        }
    }

    form.addEventListener('submit', function (event) {
        event.preventDefault();
        const text = input.value.trim();
        if (text && !abortController) {
            input.value = '';
            send(text);
        }
    });
    input.addEventListener('keydown', function (event) {
        if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
            event.preventDefault();
            form.requestSubmit();
        }
    });
    // Keyboard shortcuts of the map must not react to typing in the chat
    ['keydown', 'keyup', 'keypress'].forEach(function (type) {
        root.addEventListener(type, function (event) {
            if (type === 'keydown' && event.key === 'Escape') {
                setOpen(false, true);
            }
            event.stopPropagation();
        });
    });
    root.querySelector('.czsky-chat-close').addEventListener('click', function () { setOpen(false, true); });
    root.querySelector('.czsky-chat-new').addEventListener('click', function () {
        if (abortController) {
            abortController.abort();
            abortController = null;
            sendBtn.disabled = false;
        }
        state.history = [];
        state.view = [];
        save();
        render();
        input.focus();
    });

    load();
    root.hidden = false;
    initLaunchers(document);
    if (mapEl) {
        initMap();
    }
    render();
    setOpen(state.open, false);
})();
