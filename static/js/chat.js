document.addEventListener('DOMContentLoaded', function () {
    function formatMessageTime(isoString) {
        const date = isoString ? new Date(isoString) : new Date();
        if (Number.isNaN(date.getTime())) return '';
        const time = date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
        const now = new Date();
        const isToday = date.toDateString() === now.toDateString();
        if (isToday) return `today ${time}`;
        return date.toLocaleString([], {
            day: '2-digit',
            month: '2-digit',
            year: 'numeric',
            hour: '2-digit',
            minute: '2-digit',
        });
    }

    function localizeServerMessageTimes(root) {
        (root || document).querySelectorAll('.message-time[data-timestamp]').forEach((el) => {
            const formatted = formatMessageTime(el.dataset.timestamp);
            if (formatted) el.textContent = formatted;
        });
    }

    // Format times before early-return so history is localized even without an open form.
    localizeServerMessageTimes(document);

    const messagesContainer = document.getElementById('chat-messages');
    const form = document.getElementById('message-form');
    if (!form || !messagesContainer) return;

    const streamUrl = form.dataset.streamUrl;
    const branchId = form.dataset.branchId;
    const username = form.dataset.username || 'You';
    const assistantLabel = form.dataset.assistantLabel || 'Assistant';
    const isTeorMode = form.dataset.teorMode === 'true';
    const isDebug = form.dataset.debug === 'true';
    const showReasoning = form.dataset.showReasoning === 'true';
    const personaAvatarUrl = form.dataset.personaAvatarUrl || '';
    const textarea = document.getElementById('message-input');
    const sendButton = document.getElementById('send-button');
    const stopButton = document.getElementById('stop-button');
    const expandToggle = document.getElementById('expand-toggle');
    const overlay = document.getElementById('overlay');
    const inputGroup = document.querySelector('.input-group');
    const fileInput = document.getElementById('fileInput');

    let abortController = null;
    let assistantState = null;
    let isStreaming = false;

    function getCsrfToken() {
        return form.querySelector('[name=csrfmiddlewaretoken]').value;
    }

    function notifyError(message) {
        if (!message) return;
        if (typeof window.showAppToast === 'function') {
            window.showAppToast(message, 'danger');
        }
    }

    function setStreamingState(active) {
        isStreaming = active;
        textarea.disabled = active;
        sendButton.style.display = active ? 'none' : '';
        stopButton.style.display = active ? '' : 'none';
        if (expandToggle) expandToggle.disabled = active;
    }

    function scrollToBottom() {
        messagesContainer.scrollTop = messagesContainer.scrollHeight;
    }

    function updateBranchMessageCount(delta) {
        if (!branchId || !delta) return;
        const link = document.querySelector(`.chat-list a[data-branch-id="${branchId}"]`);
        const badge = link?.querySelector('.branch-message-count');
        if (!badge) return;
        const current = parseInt(badge.textContent, 10) || 0;
        badge.textContent = Math.max(0, current + delta);
    }

    function setMessageTime(el, isoString) {
        if (!el) return;
        const ts = isoString || new Date().toISOString();
        el.dataset.timestamp = ts;
        el.textContent = formatMessageTime(ts);
    }

    function renderMarkdown(text) {
        if (!text) return '';
        let html;
        if (typeof marked !== 'undefined') {
            html = marked.parse(text);
        } else {
            html = text.replace(/</g, '&lt;').replace(/>/g, '&gt;');
        }
        return `<div class="markdown-content">${html}</div>`;
    }

    function actionButtonsHtml(sender) {
        let html = '';
        if (!isTeorMode && sender === 'user') {
            html += '<button type="button" class="btn btn-outline-light btn-edit-message" title="Edit & regenerate"><i class="bi-pencil"></i></button>';
        }
        if (sender === 'assistant') {
            html += '<button type="button" class="btn btn-outline-light btn-copy-message" title="Copy response"><i class="bi-clipboard"></i></button>';
        }
        if (!isTeorMode && (sender === 'user' || sender === 'assistant')) {
            html += '<button type="button" class="btn btn-outline-light btn-regenerate-message" title="Regenerate"><i class="bi-arrow-clockwise"></i></button>';
        }
        return html;
    }

    function messageAvatarHtml(sender) {
        if (!isTeorMode || sender !== 'assistant') return '';
        if (personaAvatarUrl) {
            return `<img src="${personaAvatarUrl}" class="message-avatar" alt="${assistantLabel}">`;
        }
        return `<div class="message-avatar message-avatar-placeholder" aria-hidden="true"><i class="bi-person-hearts"></i></div>`;
    }

    function createMessageBubble(sender, label, messageId) {
        const wrapper = document.createElement('div');
        const withAvatar = isTeorMode && sender === 'assistant';
        wrapper.className = `message-wrapper ${sender === 'user' ? 'user-message' : 'bot-message'} mb-3${withAvatar ? ' has-message-avatar' : ''}`;
        if (messageId) wrapper.dataset.messageId = messageId;
        wrapper.dataset.sender = sender;
        const headerIcon = sender === 'user'
            ? `<i class="bi-person me-2"></i>${label}`
            : sender === 'system'
                ? '<i class="bi-exclamation-triangle me-2"></i>System'
                : `${isTeorMode ? '' : '<i class="bi-robot me-2"></i>'}${assistantLabel}`;
        wrapper.innerHTML = `
            ${messageAvatarHtml(sender)}
            <div class="message-content p-3 rounded">
                <div class="d-flex justify-content-between align-items-start mb-2 gap-2">
                    <strong>${headerIcon}</strong>
                    <div class="d-flex align-items-center gap-2">
                        <div class="message-actions btn-group btn-group-sm">${actionButtonsHtml(sender)}</div>
                        <small class="text-muted message-time"></small>
                    </div>
                </div>
                <div class="message-body">
                    <div class="message-text"></div>
                </div>
            </div>`;
        setMessageTime(wrapper.querySelector('.message-time'));
        return wrapper;
    }

    function getPlainTextFromMessage(wrapper) {
        const markdown = wrapper.querySelector('.content-markdown');
        if (markdown) return markdown.innerText.trim();
        const live = wrapper.querySelector('.content-live');
        if (live) return live.innerText.trim();
        const textEl = wrapper.querySelector('.message-text');
        return textEl ? textEl.innerText.trim() : '';
    }

    async function handleCopyMessage(wrapper) {
        const text = getPlainTextFromMessage(wrapper);
        if (!text) return;
        try {
            await navigator.clipboard.writeText(text);
            const btn = wrapper.querySelector('.btn-copy-message');
            const icon = btn?.querySelector('i');
            if (icon) {
                icon.classList.replace('bi-clipboard', 'bi-check-lg');
                setTimeout(() => icon.classList.replace('bi-check-lg', 'bi-clipboard'), 2000);
            }
        } catch (err) {
            console.error('Copy failed:', err);
        }
    }

    function buildThinkSpoiler(thinkId, thinkingHtml, expanded) {
        const chevron = expanded ? 'bi-chevron-down' : 'bi-chevron-right';
        const collapseClass = expanded ? 'collapse show' : 'collapse';
        const spoiler = document.createElement('div');
        spoiler.className = 'think-spoiler mb-2';
        spoiler.innerHTML = `
            <a class="d-flex align-items-center spoiler-toggle text-decoration-none"
               data-bs-toggle="collapse"
               href="#${thinkId}"
               role="button"
               aria-expanded="${expanded ? 'true' : 'false'}">
                <i class="bi ${chevron} toggle-icon me-2" style="color: #0ddabb;"></i>
                <span class="small fw-medium" style="color: #0ddabb;">Show model reasoning</span>
            </a>
            <div class="${collapseClass} mt-1" id="${thinkId}">
                <div class="reasoning-content p-2 bg-info-subtle rounded">
                    <i class="bi bi-lightbulb me-2" style="color: #0D6EFD;"></i>
                    <div class="text-muted think-markdown">${thinkingHtml}</div>
                </div>
            </div>`;
        return spoiler;
    }

    function setMessageContent(wrapper, content, thinking) {
        const textEl = wrapper.querySelector('.message-text');
        let html = '';
        if (showReasoning && thinking) {
            const thinkId = `think-live-${Date.now()}`;
            const spoiler = buildThinkSpoiler(thinkId, renderMarkdown(thinking), false);
            html += spoiler.outerHTML;
        }
        html += `<div class="content-markdown">${renderMarkdown(content)}</div>`;
        textEl.innerHTML = html;
    }

    function appendUserMessage(data) {
        const bubble = createMessageBubble('user', username, data.id);
        if (data.image_url) {
            const img = document.createElement('img');
            img.src = data.image_url;
            img.className = 'message-thumbnail';
            img.alt = 'Uploaded image';
            bubble.querySelector('.message-content').insertBefore(
                img,
                bubble.querySelector('.d-flex')
            );
        }
        setMessageContent(bubble, data.content || '', '');
        if (data.timestamp) {
            setMessageTime(bubble.querySelector('.message-time'), data.timestamp);
        }
        messagesContainer.appendChild(bubble);
        scrollToBottom();
        return bubble;
    }

    function updateUserMessage(data) {
        const wrapper = messagesContainer.querySelector(`[data-message-id="${data.id}"]`);
        if (!wrapper) return appendUserMessage(data);
        setMessageContent(wrapper, data.content || '', '');
        if (data.timestamp) {
            setMessageTime(wrapper.querySelector('.message-time'), data.timestamp);
        }
        scrollToBottom();
    }

    function removeMessagesByIds(ids) {
        ids.forEach((id) => {
            const node = messagesContainer.querySelector(`[data-message-id="${id}"]`);
            if (node) node.remove();
        });
    }

    function createAssistantStreamBubble() {
        const bubble = createMessageBubble('assistant', assistantLabel);
        const textEl = bubble.querySelector('.message-text');
        textEl.classList.add('streaming', 'streaming-cursor');

        const thinkId = `think-live-${Date.now()}`;
        let thinkSpoiler = null;
        let thinkContent = null;
        if (showReasoning) {
            thinkSpoiler = buildThinkSpoiler(thinkId, '', true);
            thinkContent = thinkSpoiler.querySelector('.think-markdown');
            thinkSpoiler.style.display = 'none';
            textEl.appendChild(thinkSpoiler);
        }

        const toolsEl = document.createElement('div');
        toolsEl.className = 'tool-trace mb-2';
        toolsEl.style.display = 'none';
        textEl.appendChild(toolsEl);

        const contentEl = document.createElement('span');
        contentEl.className = 'content-live';
        textEl.appendChild(contentEl);

        messagesContainer.appendChild(bubble);
        scrollToBottom();

        return {
            bubble,
            textEl,
            contentEl,
            toolsEl,
            thinkSpoiler,
            thinkContent,
            content: '',
            thinking: '',
            toolMessageCount: 0,
        };
    }

    function formatToolArgs(args) {
        if (!args || (typeof args === 'object' && !Object.keys(args).length)) return '';
        try {
            return typeof args === 'string' ? args : JSON.stringify(args);
        } catch (err) {
            return String(args);
        }
    }

    function appendToolCallLine(state, data) {
        if (!isDebug || !state?.toolsEl) return;
        state.toolsEl.style.display = '';
        const line = document.createElement('div');
        line.className = 'tool-trace-line tool-call-line';
        const argsText = formatToolArgs(data.arguments);
        line.innerHTML = `<i class="bi-box-arrow-up-right me-1"></i>Called <code></code>`;
        line.querySelector('code').textContent = data.name || 'tool';
        if (argsText) {
            const args = document.createElement('span');
            args.className = 'tool-trace-args';
            args.textContent = argsText;
            line.appendChild(document.createTextNode(' '));
            line.appendChild(args);
        }
        state.toolsEl.appendChild(line);
        scrollToBottom();
    }

    function appendToolResultLine(state, data) {
        if (!isDebug || !state?.toolsEl) return;
        state.toolsEl.style.display = '';
        const line = document.createElement('div');
        line.className = 'tool-trace-line tool-result-line';
        line.innerHTML = `<i class="bi-box-arrow-in-down-left me-1"></i>Result from <code></code>`;
        line.querySelector('code').textContent = data.name || 'tool';
        const pre = document.createElement('pre');
        pre.className = 'tool-trace-result mb-0';
        pre.textContent = data.content || '';
        line.appendChild(pre);
        state.toolsEl.appendChild(line);
        scrollToBottom();
    }

    function appendSystemMessage(message, messageId) {
        const bubble = createMessageBubble('system', 'System', messageId);
        bubble.querySelector('.message-text').textContent = message;
        messagesContainer.appendChild(bubble);
        scrollToBottom();
    }

    function finalizeAssistantStream(state, data) {
        state.content = data.content || state.content;
        state.thinking = data.thinking || state.thinking;
        state.textEl.classList.remove('streaming', 'streaming-cursor');
        if (data.message_id) state.bubble.dataset.messageId = data.message_id;
        state.bubble.dataset.sender = 'assistant';

        const toolsHtml = isDebug && state.toolsEl && state.toolsEl.childNodes.length
            ? state.toolsEl.outerHTML
            : '';
        setMessageContent(state.bubble, state.content, state.thinking);
        if (toolsHtml) {
            const textEl = state.bubble.querySelector('.message-text');
            const markdown = textEl.querySelector('.content-markdown');
            const toolsMount = document.createElement('div');
            toolsMount.innerHTML = toolsHtml;
            const toolsNode = toolsMount.firstElementChild;
            if (toolsNode) {
                if (markdown) textEl.insertBefore(toolsNode, markdown);
                else textEl.appendChild(toolsNode);
            }
        }
        if (data.timestamp) {
            setMessageTime(state.bubble.querySelector('.message-time'), data.timestamp);
        }
        if (isTeorMode && isDebug) {
            updateTeorStatePanel(data);
            if (data.emotion) {
                setAssistantEmotionBadge(state.bubble, data.emotion);
            }
        }
        scrollToBottom();
    }

    function formatTeorFloat(value) {
        const num = Number(value);
        if (!Number.isFinite(num)) return '—';
        return num.toFixed(2);
    }

    function updateTeorStatePanel(data) {
        const panel = document.getElementById('teor-state-panel');
        if (!panel) return;

        const setField = (name, text) => {
            const el = panel.querySelector(`[data-teor-field="${name}"]`);
            if (el) el.textContent = text || '—';
        };

        if (data.emotion) setField('emotion', data.emotion);
        if (data.amygdala_state) setField('amygdala', data.amygdala_state);
        if (data.relationship_summary) setField('relationship', data.relationship_summary);

        const personality = data.personality || {};
        if (Object.keys(personality).length) {
            setField(
                'ocean',
                `O ${formatTeorFloat(personality.openness)}`
                + ` · C ${formatTeorFloat(personality.conscientiousness)}`
                + ` · E ${formatTeorFloat(personality.extraversion)}`
                + ` · A ${formatTeorFloat(personality.agreeableness)}`
                + ` · N ${formatTeorFloat(personality.neuroticism)}`
            );
        }

        if (data.trust != null || data.affection != null) {
            setField(
                'bond',
                `trust ${data.trust != null ? formatTeorFloat(data.trust) : '—'}`
                + ` · affection ${data.affection != null ? formatTeorFloat(data.affection) : '—'}`
            );
        }

        panel.dataset.hasState = 'true';
    }

    function setAssistantEmotionBadge(bubble, emotion) {
        const strong = bubble.querySelector('.message-content strong');
        if (!strong || !emotion) return;
        let badge = strong.querySelector('.teor-emotion-badge');
        if (!badge) {
            badge = document.createElement('span');
            badge.className = 'badge teor-emotion-badge ms-2';
            strong.appendChild(badge);
        }
        badge.textContent = emotion;
    }

    function finalizeStoppedStream(state) {
        if (!state || !state.content) {
            if (state?.bubble) state.bubble.remove();
            return;
        }
        state.textEl.classList.remove('streaming', 'streaming-cursor');
        state.content += '\n\n*[generation stopped]*';
        setMessageContent(state.bubble, state.content, state.thinking);
        scrollToBottom();
    }

    function parseSSEBlock(block) {
        const lines = block.split('\n');
        let eventType = 'message';
        const dataLines = [];
        for (const line of lines) {
            if (line.startsWith('event:')) eventType = line.slice(6).trim();
            else if (line.startsWith('data:')) dataLines.push(line.slice(5).trim());
        }
        if (!dataLines.length) return null;
        return { type: eventType, data: JSON.parse(dataLines.join('\n')) };
    }

    async function consumeSSEStream(response, handlers) {
        const reader = response.body.getReader();
        const decoder = new TextDecoder();
        let buffer = '';
        while (true) {
            const { done, value } = await reader.read();
            if (done) break;
            buffer += decoder.decode(value, { stream: true });
            const blocks = buffer.split('\n\n');
            buffer = blocks.pop() || '';
            for (const block of blocks) {
                if (!block.trim()) continue;
                const event = parseSSEBlock(block);
                if (event && handlers[event.type]) handlers[event.type](event.data);
            }
        }
    }

    async function runStream(formData) {
        abortController = new AbortController();
        assistantState = null;
        setStreamingState(true);

        const teorFailMsg = 'Не удалось подключиться к TEOR. Проверьте, что сервис запущен.';
        const genericFailMsg = 'Connection error. Please try again.';

        try {
            const response = await fetch(streamUrl, {
                method: 'POST',
                headers: {
                    'X-CSRFToken': getCsrfToken(),
                    'X-Requested-With': 'XMLHttpRequest',
                },
                body: formData,
                signal: abortController.signal,
            });

            if (!response.ok) {
                const failMsg = isTeorMode ? teorFailMsg : genericFailMsg;
                notifyError(failMsg);
                appendSystemMessage(failMsg);
                throw new Error(`HTTP ${response.status}`);
            }

            await consumeSSEStream(response, {
                truncated(data) {
                    removeMessagesByIds(data.removed_ids || []);
                    updateBranchMessageCount(-(data.removed_ids?.length || 0));
                },
                user_message(data) {
                    appendUserMessage(data);
                    updateBranchMessageCount(1);
                },
                message_updated(data) {
                    updateUserMessage(data);
                },
                generating() {
                    if (!assistantState) {
                        assistantState = createAssistantStreamBubble();
                        assistantState.contentEl.textContent = 'Generating response…';
                    }
                },
                chunk(data) {
                    if (!assistantState) assistantState = createAssistantStreamBubble();
                    if (data.type === 'content') {
                        assistantState.content += data.text;
                        assistantState.contentEl.textContent = assistantState.content;
                    } else if (data.type === 'thinking' && assistantState.thinkContent) {
                        assistantState.thinking += data.text;
                        assistantState.thinkSpoiler.style.display = '';
                        assistantState.thinkContent.innerHTML = renderMarkdown(assistantState.thinking);
                    }
                    scrollToBottom();
                },
                tool_call(data) {
                    if (!assistantState) assistantState = createAssistantStreamBubble();
                    appendToolCallLine(assistantState, data);
                },
                tool_result(data) {
                    if (!assistantState) assistantState = createAssistantStreamBubble();
                    appendToolResultLine(assistantState, data);
                },
                tool_turn(data) {
                    if (!assistantState) assistantState = createAssistantStreamBubble();
                    const ids = data.message_ids || [];
                    assistantState.toolMessageCount += ids.length;
                    // Prepare for the next model turn after tools execute.
                    assistantState.content = '';
                    assistantState.thinking = '';
                    if (assistantState.contentEl) assistantState.contentEl.textContent = '';
                    if (assistantState.thinkContent) {
                        assistantState.thinkContent.innerHTML = '';
                        if (assistantState.thinkSpoiler) {
                            assistantState.thinkSpoiler.style.display = 'none';
                        }
                    }
                    scrollToBottom();
                },
                done(data) {
                    if (!assistantState) assistantState = createAssistantStreamBubble();
                    finalizeAssistantStream(assistantState, data);
                    const count = 1 + (assistantState.toolMessageCount || 0);
                    updateBranchMessageCount(data.message_id ? count : (assistantState.toolMessageCount || 0));
                    assistantState = null;
                },
                error(data) {
                    if (assistantState?.bubble) {
                        assistantState.bubble.remove();
                        assistantState = null;
                    }
                    const text = data.message || (isTeorMode ? teorFailMsg : 'Something went wrong');
                    appendSystemMessage(text, data.message_id);
                    notifyError(text);
                    updateBranchMessageCount(1);
                },
            });
        } catch (error) {
            if (error.name === 'AbortError') {
                finalizeStoppedStream(assistantState);
                assistantState = null;
                return;
            }
            console.error('Stream error:', error);
            // Avoid duplicate toasts when !response.ok already notified.
            if (!String(error.message || '').startsWith('HTTP ')) {
                const failMsg = isTeorMode ? teorFailMsg : genericFailMsg;
                notifyError(failMsg);
                appendSystemMessage(failMsg);
            }
            if (assistantState?.bubble) {
                assistantState.bubble.remove();
                assistantState = null;
            }
        } finally {
            abortController = null;
            setStreamingState(false);
        }
    }

    async function handleSubmit(e) {
        e.preventDefault();
        if (isStreaming) return;

        const formData = new FormData(form);
        const message = (formData.get('message') || '').trim();
        const imageFile = formData.get('image');
        const hasImage = imageFile && imageFile.size > 0;
        if (!message && !hasImage) return;

        await runStream(formData);

        textarea.value = '';
        if (fileInput) {
            fileInput.value = '';
            const icon = fileInput.closest('.file-upload')?.querySelector('i');
            if (icon) icon.parentElement.classList.remove('file-selected');
        }
    }

    async function handleRegenerate(messageId) {
        if (isStreaming) return;
        const formData = new FormData();
        formData.append('regenerate_message_id', messageId);
        await runStream(formData);
    }

    async function handleEditSave(wrapper, newContent) {
        if (isStreaming || !newContent.trim()) return;
        const messageId = wrapper.dataset.messageId;
        const formData = new FormData();
        formData.append('edit_message_id', messageId);
        formData.append('message', newContent.trim());
        await runStream(formData);
    }

    function startEditMessage(wrapper) {
        if (isStreaming || wrapper.dataset.editing === 'true') return;
        wrapper.dataset.editing = 'true';
        const body = wrapper.querySelector('.message-body');
        const originalHtml = body.innerHTML;
        const currentText = getPlainTextFromMessage(wrapper);

        body.innerHTML = `
            <textarea class="form-control message-edit-area"></textarea>
            <div class="message-edit-actions">
                <button type="button" class="btn btn-sm btn-primary btn-save-edit">Save & regenerate</button>
                <button type="button" class="btn btn-sm btn-secondary btn-cancel-edit">Cancel</button>
            </div>`;

        const textareaEdit = body.querySelector('.message-edit-area');
        textareaEdit.value = currentText;
        textareaEdit.focus();

        body.querySelector('.btn-cancel-edit').addEventListener('click', () => {
            body.innerHTML = originalHtml;
            delete wrapper.dataset.editing;
        });

        body.querySelector('.btn-save-edit').addEventListener('click', async () => {
            const value = textareaEdit.value.trim();
            if (!value) return;
            body.innerHTML = originalHtml;
            delete wrapper.dataset.editing;
            await handleEditSave(wrapper, value);
        });
    }

    messagesContainer.addEventListener('click', (e) => {
        const wrapper = e.target.closest('.message-wrapper');
        if (!wrapper) return;
        if (e.target.closest('.btn-copy-message')) {
            handleCopyMessage(wrapper);
            return;
        }
        if (isStreaming) return;
        if (e.target.closest('.btn-edit-message')) {
            startEditMessage(wrapper);
        } else if (e.target.closest('.btn-regenerate-message')) {
            handleRegenerate(wrapper.dataset.messageId);
        }
    });

    stopButton.addEventListener('click', () => {
        if (abortController) abortController.abort();
    });

    if (expandToggle && overlay) {
        expandToggle.addEventListener('click', () => {
            inputGroup.classList.toggle('expanded');
            overlay.style.display = inputGroup.classList.contains('expanded') ? 'block' : 'none';
            const icon = expandToggle.querySelector('i');
            icon.classList.toggle('bi-arrows-fullscreen');
            icon.classList.toggle('bi-fullscreen-exit');
        });
        overlay.addEventListener('click', () => expandToggle.click());
    }

    form.addEventListener('submit', handleSubmit);
    textarea.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' && !e.shiftKey) {
            e.preventDefault();
            handleSubmit(e);
        }
    });

    scrollToBottom();
});
