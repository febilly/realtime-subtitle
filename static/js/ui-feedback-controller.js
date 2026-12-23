(function (root) {
    'use strict';

    const DEFAULT_TOAST_TIMEOUT_MS = 10000;

    function create(options = {}) {
        const documentRef = options.document || root.document;
        const fetchImpl = options.fetch || root.fetch;
        const subtitleContainer = options.subtitleContainer || null;
        const toastContainer = options.toast || null;
        const t = typeof options.t === 'function' ? options.t : (key) => key;
        const localizeBackendMessage = typeof options.localizeBackendMessage === 'function'
            ? options.localizeBackendMessage
            : (message) => message;
        const escapeHtml = typeof options.escapeHtml === 'function'
            ? options.escapeHtml
            : (value) => String(value ?? '');
        const getErrorContext = typeof options.getErrorContext === 'function'
            ? options.getErrorContext
            : null;
        const logger = options.console || root.console || { error() {} };
        const schedule = options.setTimeout || ((...args) => root.setTimeout(...args));
        const cancel = options.clearTimeout || ((...args) => root.clearTimeout(...args));
        const activeToasts = new Map();

        // Anchor panel notifications to the actual sticky footer, so button
        // wrapping and the form's scrollbar are both accounted for by layout.
        if (toastContainer) {
            const dockParent = toastContainer.parentNode;
            const dockNextSibling = toastContainer.nextSibling;
            const panels = [...documentRef.querySelectorAll('.settings-panel')];
            const syncToastHost = () => {
                const panel = panels.findLast((item) => !item.hidden);
                const footer = panel?.querySelector('.settings-actions');
                if (footer) {
                    if (toastContainer.parentNode !== footer) footer.appendChild(toastContainer);
                } else if (dockParent && toastContainer.parentNode !== dockParent) {
                    dockParent.insertBefore(toastContainer, dockNextSibling);
                }
            };
            const Observer = documentRef.defaultView?.MutationObserver;
            if (Observer && panels.length) {
                const observer = new Observer(syncToastHost);
                panels.forEach((panel) => observer.observe(panel, {
                    attributes: true,
                    attributeFilter: ['hidden'],
                }));
            }
            syncToastHost();
        }

        function hideToast() {
            if (!toastContainer) return;
            for (const entry of activeToasts.values()) {
                if (entry.timer) cancel(entry.timer);
                entry.node.remove();
            }
            activeToasts.clear();
            toastContainer.hidden = true;
        }

        function dismissToast(messageKey) {
            const entry = activeToasts.get(messageKey);
            if (!entry) return;
            if (entry.timer) cancel(entry.timer);
            entry.node.remove();
            activeToasts.delete(messageKey);
            toastContainer.hidden = activeToasts.size === 0;
        }

        function showToast(message, isError = false, toastOptions = {}) {
            if (!toastContainer) return;
            const messageText = String(message ?? '');
            dismissToast(messageText);

            const toast = documentRef.createElement('div');
            toast.className = 'toast';
            toast.setAttribute('role', isError ? 'alert' : 'status');
            // With a title the toast is laid out as title / body / a row of
            // buttons, instead of running the buttons on inline after the text.
            const titleText = toastOptions.title ? String(toastOptions.title) : '';
            let actionHost = toast;
            if (titleText) {
                toast.classList.add('toast--structured');
                const title = documentRef.createElement('strong');
                title.className = 'toast-title';
                title.textContent = titleText;
                toast.appendChild(title);
            }
            const text = documentRef.createElement(titleText ? 'div' : 'span');
            if (titleText) text.className = 'toast-body';
            text.textContent = messageText;
            toast.appendChild(text);
            const configuredActions = Array.isArray(toastOptions.actions)
                ? toastOptions.actions.filter((item) => (
                    item && item.label && typeof item.onAction === 'function'
                ))
                : [];
            const toastActions = configuredActions.length
                ? configuredActions
                : (toastOptions.actionLabel && typeof toastOptions.onAction === 'function'
                    ? [{ label: toastOptions.actionLabel, onAction: toastOptions.onAction }]
                    : []);
            if (titleText && toastActions.length) {
                actionHost = documentRef.createElement('div');
                actionHost.className = 'toast-actions';
                toast.appendChild(actionHost);
            }
            toastActions.forEach((item, index) => {
                if (index > 0 && toastOptions.actionSeparator && !titleText) {
                    const separator = documentRef.createElement('span');
                    separator.className = 'toast-action-separator';
                    separator.textContent = toastOptions.actionSeparator;
                    actionHost.appendChild(separator);
                }
                const action = documentRef.createElement('button');
                action.type = 'button';
                action.className = 'toast-action';
                action.textContent = item.label;
                action.addEventListener('click', () => {
                    dismissToast(messageText);
                    item.onAction();
                });
                actionHost.appendChild(action);
            });
            if (toastActions.length && toastOptions.actionSuffix && !titleText) {
                const suffix = documentRef.createElement('span');
                suffix.textContent = toastOptions.actionSuffix;
                toast.appendChild(suffix);
            }
            const close = documentRef.createElement('button');
            close.type = 'button';
            close.className = 'toast-close';
            close.setAttribute('aria-label', t('close'));
            close.setAttribute('title', t('close'));
            if (typeof documentRef.createElementNS === 'function') {
                const svgNS = 'http://www.w3.org/2000/svg';
                const closeIcon = documentRef.createElementNS(svgNS, 'svg');
                closeIcon.setAttribute('class', 'toast-close-icon');
                closeIcon.setAttribute('viewBox', '0 0 24 24');
                closeIcon.setAttribute('aria-hidden', 'true');
                for (const d of ['M18 6 6 18', 'm6 6 12 12']) {
                    const path = documentRef.createElementNS(svgNS, 'path');
                    path.setAttribute('d', d);
                    closeIcon.appendChild(path);
                }
                close.appendChild(closeIcon);
            }
            close.addEventListener('click', () => {
                dismissToast(messageText);
                if (typeof toastOptions.onDismiss === 'function') toastOptions.onDismiss();
            });
            toast.appendChild(close);
            toast.classList.toggle('error', !!isError);
            toast.classList.toggle('warning', !isError && toastOptions.variant === 'warning');
            toastContainer.appendChild(toast);
            const entry = { node: toast, timer: null };
            activeToasts.set(messageText, entry);
            toastContainer.hidden = false;
            if (isError || toastOptions.persistent === true) return;
            const requestedTimeoutMs = Number(toastOptions.timeoutMs);
            const timeoutMs = Number.isFinite(requestedTimeoutMs) && requestedTimeoutMs > 0
                ? requestedTimeoutMs
                : DEFAULT_TOAST_TIMEOUT_MS;
            entry.timer = schedule(() => {
                if (activeToasts.get(messageText) !== entry) return;
                entry.timer = null;
                dismissToast(messageText);
            }, timeoutMs);
        }

        function resolveErrorSuggestionKey(errorOptions = {}) {
            const code = errorOptions && typeof errorOptions.code === 'string'
                ? errorOptions.code.trim().toLowerCase()
                : '';
            const ctx = getErrorContext ? (getErrorContext() || {}) : null;
            const localBackend = String((ctx && ctx.localBackend) || '').trim().toLowerCase();

            if (code === 'local_remote_error') return 'error_suggestion_local_remote';
            if (code === 'local_inference_error') {
                return localBackend === 'remote'
                    ? 'error_suggestion_local_remote'
                    : 'error_suggestion_local';
            }
            if (code === 'relay_error') return 'error_suggestion_relay';
            if (code === 'api_key') return 'error_suggestion_api';

            if (!ctx) return 'error_suggestion_api';
            const provider = String(ctx.provider || '').trim().toLowerCase();
            const mode = String(ctx.mode || '').trim().toLowerCase();
            if (provider === 'local') {
                return localBackend === 'remote'
                    ? 'error_suggestion_local_remote'
                    : 'error_suggestion_local';
            }
            if (mode === 'relay') return 'error_suggestion_relay';
            if (mode === 'direct') return 'error_suggestion_api';
            return 'error_suggestion_general';
        }

        function displayErrorMessage(message, errorOptions = {}) {
            const localizedMessage = localizeBackendMessage(message);
            const suggestionKey = resolveErrorSuggestionKey(errorOptions);
            subtitleContainer.innerHTML = `
        <div class="error-message-overlay">
            <h2 class="error-title">${escapeHtml(t('error_title'))}</h2>
            <p class="error-text">${escapeHtml(localizedMessage)}</p>
            <p class="error-suggestion">${escapeHtml(t(suggestionKey))}</p>
        </div>
    `;
            subtitleContainer.scrollTop = 0;
        }

        async function fetchApiKeyStatus() {
            try {
                const response = await fetchImpl('/api-key-status');
                if (!response.ok) {
                    logger.error('Failed to fetch API key status:', response.statusText);
                    return;
                }
                const data = await response.json();
                if (data.status === 'error' && data.message) {
                    displayErrorMessage(data.message, { code: 'api_key' });
                }
            } catch (error) {
                logger.error('Error fetching API key status:', error);
                // A temporary startup failure is handled later by the WebSocket path.
            }
        }

        return {
            dismissToast,
            displayErrorMessage,
            fetchApiKeyStatus,
            hideToast,
            showToast,
        };
    }

    const api = { DEFAULT_TOAST_TIMEOUT_MS, create };
    root.UiFeedbackController = api;
    if (typeof module !== 'undefined') module.exports = api;
})(typeof window !== 'undefined' ? window : globalThis);
