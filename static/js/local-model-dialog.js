(function (root) {
    'use strict';

    // Local model downloads asked for before a switch: the first switch to the
    // local provider, and a switch to 快速 / 混合 while the selected local
    // translation model is missing. Also provides the dedicated Local Model
    // Management dialog opened from Settings.

    const PROGRESS_POLL_MS = 500;
    const DEFAULT_ASR_MODEL = 'qwen3-asr';
    const DEFAULT_TRANSLATION_MODEL = 'hymt3-1.8b';
    const ASR_STRENGTH_BADGE_KEYS = {
        'qwen3-asr': 'local_asr_badge_zh_strong',
        'cohere-transcribe-2': 'local_asr_badge_ja_strong',
    };
    const HYMT3_UPGRADE_PROMPT_KEY = 'hymt3UpgradePromptShown';
    // VRAM thresholds in GiB (what drivers report), each a little under the
    // round number so a nominal 8 / 16 GB card still passes.
    const GIB = 1024 ** 3;
    const VRAM_MIN_TOTAL = 7.8 * GIB;
    const VRAM_MIN_FREE = 3.8 * GIB;
    const VRAM_GAME_TOTAL = 15.8 * GIB;

    function formatGb(bytes) {
        const value = Number(bytes) || 0;
        return `${(value / 1e9).toFixed(1)} GB`;
    }

    // The runtime and VAD are a few MB: "0.0 GB / 0.0 GB" says nothing.
    function formatProgress(bytes) {
        const value = Number(bytes) || 0;
        return value < 1e9 ? `${Math.max(0, Math.round(value / 1e6))} MB` : formatGb(value);
    }

    function formatDiskSize(bytes) {
        const value = Number(bytes) || 0;
        if (value <= 0) return '0 MB';
        const mb = value / (1024 * 1024);
        return mb >= 1024 ? `${(mb / 1024).toFixed(1)} GB` : `${Math.max(1, Math.round(mb))} MB`;
    }

    // VRAM in GiB, labelled GB like Task Manager does.
    function formatVram(bytes) {
        const value = Number(bytes) || 0;
        return `${(value / GIB).toFixed(1)} GB`;
    }

    // Whether the local provider runs a local translation model with this UI
    // state: 准确 needs no local model, but only while an LLM is there to do
    // the translating.
    function needsMachineTranslation({ uiTranslationMode, translationUiMode, llmAvailable }) {
        if (uiTranslationMode === 'none' || translationUiMode === 'off') return false;
        return !(llmAvailable && translationUiMode === 'accurate');
    }

    function create(options = {}) {
        const documentRef = options.document || root.document;
        const fetchRef = typeof options.fetch === 'function'
            ? options.fetch
            : (typeof root.fetch === 'function' ? root.fetch.bind(root) : null);
        const t = typeof options.t === 'function' ? options.t : (key) => key;
        const setTimer = options.setTimeout || root.setTimeout.bind(root);
        const clearTimer = options.clearTimeout || root.clearTimeout.bind(root);
        const showConfirm = typeof options.showConfirm === 'function'
            ? options.showConfirm
            : () => Promise.resolve(true);
        const showToast = typeof options.showToast === 'function'
            ? options.showToast
            : () => {};
        // Called after every download attempt (done, cancelled or failed) so
        // other views of the model status can refresh.
        const onDownloadsEnded = typeof options.onDownloadsEnded === 'function'
            ? options.onDownloadsEnded
            : () => {};
        const onModelsChanged = typeof options.onModelsChanged === 'function'
            ? options.onModelsChanged
            : () => { onDownloadsEnded(); };
        const onSelectModels = typeof options.onSelectModels === 'function'
            ? options.onSelectModels
            : null;
        const getSelectedModels = typeof options.getSelectedModels === 'function'
            ? options.getSelectedModels
            : null;
        let storage = options.storage;
        if (!Object.prototype.hasOwnProperty.call(options, 'storage')) {
            try {
                storage = (documentRef && documentRef.defaultView && documentRef.defaultView.localStorage)
                    || root.localStorage;
            } catch (error) {
                storage = null;
            }
        }
        let overlay = null;
        let dialog = null;
        let pollTimer = null;
        let dialogKeydownHandler = null;
        let dialogPreviousFocus = null;
        let stackedPromptCount = 0;

        function readStorageFlag(key) {
            try {
                return storage && typeof storage.getItem === 'function' ? storage.getItem(key) : null;
            } catch (error) {
                return null;
            }
        }

        function writeStorageFlag(key, value) {
            try {
                if (!storage || typeof storage.setItem !== 'function') return false;
                storage.setItem(key, String(value));
                return true;
            } catch (error) {
                return false;
            }
        }

        async function fetchStatus() {
            const response = await fetchRef('/local-inference/status');
            const data = await response.json();
            if (!response.ok) throw new Error(data.message || 'status failed');
            return data;
        }

        function modelInfo(status, preferredModelId = null, preferredAsrId = null) {
            const models = (status && status.models) || {};
            const asrMap = models.asr || {};
            const fallbackAsrDefault = models.default_asr_model
                || (asrMap[DEFAULT_ASR_MODEL] ? DEFAULT_ASR_MODEL : null)
                || Object.keys(asrMap)[0]
                || DEFAULT_ASR_MODEL;
            const selectedAsrId = preferredAsrId
                || (status && status.config && status.config.asr_model)
                || (models.asr_selected && models.asr_selected.engine)
                || fallbackAsrDefault;
            const asr = asrMap[selectedAsrId]
                || models.asr_selected
                || asrMap[fallbackAsrDefault]
                || asrMap['qwen3-asr']
                || {};
            const asrId = asr.engine || selectedAsrId || fallbackAsrDefault;
            const translationMap = models.translation || {};
            const fallbackDefault = models.default_translation_model
                || (translationMap[DEFAULT_TRANSLATION_MODEL] ? DEFAULT_TRANSLATION_MODEL : null)
                || (translationMap.hymt2 ? 'hymt2' : DEFAULT_TRANSLATION_MODEL);
            const selectedId = preferredModelId
                || (status && status.config && status.config.translation_model)
                || (models.translation_selected && models.translation_selected.engine)
                || fallbackDefault;
            const mt = translationMap[selectedId]
                || models.translation_selected
                || translationMap[fallbackDefault]
                || translationMap.hymt2
                || {};
            const mtId = mt.engine || selectedId || fallbackDefault;
            const mtDownloadable = mt.downloadable !== undefined ? !!mt.downloadable : (mtId === 'hymt2');
            return { asr, asrId, mt, mtId, mtDownloadable };
        }

        function hasAnyInstalledModels(status) {
            const models = (status && status.models) || {};
            if (typeof models.has_any_models === 'boolean') return models.has_any_models;
            const asrMap = models.asr || {};
            if (Object.values(asrMap).some((entry) => entry && (entry.ready || entry.model_ready))) {
                return true;
            }
            const translationMap = models.translation || {};
            if (Object.values(translationMap).some((entry) => entry && (entry.ready || entry.model_ready))) {
                return true;
            }
            return !!(models.legacy && models.legacy.count > 0);
        }

        function element(tag, className, text) {
            const node = documentRef.createElement(tag);
            if (className) node.className = className;
            if (text !== undefined) node.textContent = text;
            return node;
        }

        function getFocusableIn(container) {
            if (!container || typeof container.querySelectorAll !== 'function') return [];
            return Array.from(container.querySelectorAll(
                'button:not(:disabled), a[href], input:not(:disabled):not([type="hidden"]), select:not(:disabled), textarea:not(:disabled), [tabindex]:not([tabindex="-1"])',
            )).filter((el) => !el.hidden && !(el.closest && el.closest('[hidden]')) && el.style.display !== 'none');
        }

        function trapTabIn(container, event) {
            if (!container || !event || event.key !== 'Tab') return;
            const focusables = getFocusableIn(container);
            if (!focusables.length) {
                event.preventDefault();
                return;
            }
            const first = focusables[0];
            const last = focusables[focusables.length - 1];
            const active = documentRef.activeElement;
            if (event.shiftKey) {
                if (!container.contains(active) || active === first) {
                    event.preventDefault();
                    last.focus();
                }
            } else if (!container.contains(active) || active === last) {
                event.preventDefault();
                first.focus();
            }
        }

        function close() {
            if (pollTimer !== null) clearTimer(pollTimer);
            pollTimer = null;
            if (dialogKeydownHandler && documentRef) {
                documentRef.removeEventListener('keydown', dialogKeydownHandler, true);
                dialogKeydownHandler = null;
            }
            if (overlay) overlay.remove();
            if (dialog) dialog.remove();
            overlay = null;
            dialog = null;
            const toRestore = dialogPreviousFocus;
            dialogPreviousFocus = null;
            if (toRestore && toRestore.isConnected && !toRestore.disabled && typeof toRestore.focus === 'function') {
                toRestore.focus();
            }
        }

        function open(title, { dialogClass = '', closable = false, onClose = null } = {}) {
            close();
            dialogPreviousFocus = documentRef ? documentRef.activeElement : null;
            overlay = element('div', 'confirm-overlay');
            dialog = element('div', `confirm-dialog local-model-dialog${dialogClass ? ` ${dialogClass}` : ''}`);
            dialog.setAttribute('role', 'dialog');
            dialog.setAttribute('aria-modal', 'true');
            dialog.tabIndex = -1;
            let closeBtn = null;
            if (closable) {
                const header = element('div', 'local-model-dialog-header');
                header.appendChild(element('h2', 'local-model-dialog-title', title));
                closeBtn = element('button', 'panel-close-button');
                closeBtn.type = 'button';
                closeBtn.title = t('close');
                closeBtn.setAttribute('aria-label', t('close'));
                if (typeof documentRef.createElementNS === 'function') {
                    const svgNS = 'http://www.w3.org/2000/svg';
                    const closeIcon = documentRef.createElementNS(svgNS, 'svg');
                    closeIcon.setAttribute('class', 'panel-close-icon');
                    closeIcon.setAttribute('viewBox', '0 0 24 24');
                    closeIcon.setAttribute('aria-hidden', 'true');
                    for (const d of ['M18 6 6 18', 'm6 6 12 12']) {
                        const path = documentRef.createElementNS(svgNS, 'path');
                        path.setAttribute('d', d);
                        closeIcon.appendChild(path);
                    }
                    closeBtn.appendChild(closeIcon);
                }
                if (typeof onClose === 'function') {
                    closeBtn.addEventListener('click', onClose);
                    overlay.addEventListener('click', onClose);
                }
                header.appendChild(closeBtn);
                dialog.appendChild(header);
            } else {
                dialog.appendChild(element('h2', 'local-model-dialog-title', title));
            }
            const body = element('div', 'local-model-dialog-body');
            const actions = element('div', 'confirm-actions local-model-dialog-actions');
            dialog.appendChild(body);
            dialog.appendChild(actions);
            documentRef.body.appendChild(overlay);
            documentRef.body.appendChild(dialog);
            const currentDialog = dialog;
            dialogKeydownHandler = (event) => {
                if (!dialog || dialog !== currentDialog || stackedPromptCount > 0) return;
                if (event.key === 'Tab') {
                    trapTabIn(dialog, event);
                    return;
                }
                if (event.key === 'Escape') {
                    event.preventDefault();
                    event.stopPropagation();
                    if (typeof event.stopImmediatePropagation === 'function') {
                        event.stopImmediatePropagation();
                    }
                    if (closable && typeof onClose === 'function') {
                        onClose();
                    }
                }
            };
            if (documentRef) documentRef.addEventListener('keydown', dialogKeydownHandler, true);
            Promise.resolve().then(() => {
                if (!dialog || dialog !== currentDialog || stackedPromptCount > 0) return;
                if (dialog.contains(documentRef.activeElement)) return;
                const focusables = getFocusableIn(dialog);
                if (focusables.length) focusables[0].focus();
                else dialog.focus();
            });
            return { body, actions, closeBtn, overlay, dialog };
        }

        function button(label, className, onClick) {
            const node = element('button', className, label);
            node.type = 'button';
            node.addEventListener('click', onClick);
            return node;
        }

        // Lightweight path-input modal used as fallback when running in a
        // browser without the native desktop folder picker.
        function promptDirectoryPath({ title = '', initialValue = '' } = {}) {
            return new Promise((resolve) => {
                const promptOverlay = element('div', 'confirm-overlay');
                promptOverlay.style.zIndex = '10025';
                const promptDialog = element('div', 'confirm-dialog local-model-dialog');
                promptDialog.style.zIndex = '10026';
                promptDialog.setAttribute('role', 'dialog');
                promptDialog.setAttribute('aria-modal', 'true');
                promptDialog.appendChild(element(
                    'h2',
                    'local-model-dialog-title',
                    title || t('local_models_dir_input_title'),
                ));
                const body = element('div', 'local-model-dialog-body');
                body.appendChild(element('p', 'field-hint', t('local_models_dir_input_hint')));
                const input = element('input', 'local-model-path-input');
                input.type = 'text';
                input.value = String(initialValue || '');
                input.spellcheck = false;
                body.appendChild(input);
                const actions = element('div', 'confirm-actions local-model-dialog-actions');
                const prevFocus = documentRef ? documentRef.activeElement : null;
                stackedPromptCount += 1;
                const onPromptKeyDown = (event) => {
                    if (event.key === 'Tab') {
                        trapTabIn(promptDialog, event);
                        return;
                    }
                    if (event.key === 'Escape') {
                        event.preventDefault();
                        event.stopPropagation();
                        if (typeof event.stopImmediatePropagation === 'function') {
                            event.stopImmediatePropagation();
                        }
                        cleanup(null);
                    }
                };
                const cleanup = (value) => {
                    stackedPromptCount = Math.max(0, stackedPromptCount - 1);
                    if (documentRef) documentRef.removeEventListener('keydown', onPromptKeyDown, true);
                    promptOverlay.remove();
                    promptDialog.remove();
                    if (prevFocus && prevFocus.isConnected && !prevFocus.disabled && typeof prevFocus.focus === 'function') {
                        prevFocus.focus();
                    }
                    resolve(value);
                };
                const submit = () => {
                    const value = input.value.trim();
                    cleanup(value || null);
                };
                input.addEventListener('keydown', (event) => {
                    if (event.key === 'Enter') {
                        event.preventDefault();
                        submit();
                    }
                });
                if (documentRef) documentRef.addEventListener('keydown', onPromptKeyDown, true);
                promptOverlay.addEventListener('click', () => cleanup(null));
                actions.appendChild(button(t('cancel'), 'secondary-button', () => cleanup(null)));
                actions.appendChild(button(t('confirm'), 'primary-button', submit));
                promptDialog.appendChild(body);
                promptDialog.appendChild(actions);
                documentRef.body.appendChild(promptOverlay);
                documentRef.body.appendChild(promptDialog);
                input.focus();
                if (typeof input.select === 'function') input.select();
            });
        }

        // Stacked modal for entering and verifying a remote inference server
        // directly from the local-model download prompt. Cancelling returns
        // null so the underlying download dialog stays open.
        function promptRemoteServer({ initialValue = '' } = {}) {
            return new Promise((resolve) => {
                const promptOverlay = element('div', 'confirm-overlay');
                promptOverlay.style.zIndex = '10025';
                const promptDialog = element('div', 'confirm-dialog local-model-dialog local-remote-prompt-dialog');
                promptDialog.style.zIndex = '10026';
                promptDialog.setAttribute('role', 'dialog');
                promptDialog.setAttribute('aria-modal', 'true');
                promptDialog.appendChild(element(
                    'h2',
                    'local-model-dialog-title',
                    t('local_dialog_remote_title'),
                ));
                const body = element('div', 'local-model-dialog-body');
                body.appendChild(element('p', 'field-hint', t('local_dialog_remote_hint')));
                const input = element('input', 'local-model-path-input');
                input.type = 'text';
                input.value = String(initialValue || '');
                input.placeholder = 'ws://127.0.0.1:18775';
                input.spellcheck = false;
                body.appendChild(input);
                const errorNode = element('p', 'local-model-dialog-error', '');
                errorNode.hidden = true;
                body.appendChild(errorNode);

                const actions = element('div', 'confirm-actions local-model-dialog-actions');
                const prevFocus = documentRef ? documentRef.activeElement : null;
                let closed = false;
                let checking = false;
                stackedPromptCount += 1;

                const onPromptKeyDown = (event) => {
                    if (event.key === 'Tab') {
                        trapTabIn(promptDialog, event);
                        return;
                    }
                    if (event.key === 'Escape') {
                        event.preventDefault();
                        event.stopPropagation();
                        if (typeof event.stopImmediatePropagation === 'function') {
                            event.stopImmediatePropagation();
                        }
                        cleanup(null);
                    }
                };

                const cleanup = (result) => {
                    if (closed) return;
                    closed = true;
                    stackedPromptCount = Math.max(0, stackedPromptCount - 1);
                    if (documentRef) documentRef.removeEventListener('keydown', onPromptKeyDown, true);
                    promptOverlay.remove();
                    promptDialog.remove();
                    if (prevFocus && prevFocus.isConnected && !prevFocus.disabled && typeof prevFocus.focus === 'function') {
                        prevFocus.focus();
                    }
                    resolve(result);
                };

                const showError = (message) => {
                    errorNode.textContent = String(message || '');
                    errorNode.hidden = !errorNode.textContent;
                };

                const cancelBtn = button(t('cancel'), 'secondary-button', () => cleanup(null));
                const confirmBtn = button(t('confirm'), 'primary-button', () => {
                    void submit();
                });

                const submit = async () => {
                    if (checking || closed) return;
                    const rawUrl = input.value.trim();
                    if (!rawUrl) {
                        showError(t('local_dialog_remote_empty'));
                        input.focus();
                        return;
                    }
                    checking = true;
                    showError('');
                    input.disabled = true;
                    confirmBtn.disabled = true;
                    confirmBtn.textContent = t('local_dialog_remote_checking');
                    try {
                        const response = await fetchRef('/local-inference/probe', {
                            method: 'POST',
                            headers: { 'Content-Type': 'application/json' },
                            body: JSON.stringify({ server_url: rawUrl }),
                        });
                        const data = await response.json().catch(() => ({}));
                        if (closed) return;
                        if (!response.ok) {
                            throw new Error(data.message || 'probe failed');
                        }
                        const remoteStatus = data.remote_status && typeof data.remote_status === 'object'
                            ? data.remote_status
                            : null;
                        if (!remoteStatus || !remoteStatus.ready) {
                            throw new Error((remoteStatus && remoteStatus.error) || data.message || 'not ready');
                        }
                        const verifiedUrl = String(data.server_url || rawUrl).trim() || rawUrl;
                        cleanup({ serverUrl: verifiedUrl, remoteStatus });
                    } catch (error) {
                        if (closed) return;
                        checking = false;
                        input.disabled = false;
                        confirmBtn.disabled = false;
                        confirmBtn.textContent = t('confirm');
                        showError(t('local_dialog_remote_failed', {
                            error: String(error && error.message ? error.message : error),
                        }));
                        input.focus();
                    }
                };

                input.addEventListener('keydown', (event) => {
                    if (event.key === 'Enter') {
                        event.preventDefault();
                        void submit();
                    }
                });
                if (documentRef) documentRef.addEventListener('keydown', onPromptKeyDown, true);
                promptOverlay.addEventListener('click', () => cleanup(null));
                actions.appendChild(cancelBtn);
                actions.appendChild(confirmBtn);
                promptDialog.appendChild(body);
                promptDialog.appendChild(actions);
                documentRef.body.appendChild(promptOverlay);
                documentRef.body.appendChild(promptDialog);
                input.focus();
                if (typeof input.select === 'function') input.select();
            });
        }

        async function pickDirectory(status, { title = '' } = {}) {
            const currentDir = (status && status.models && status.models.models_dir) || '';
            if (status && status.desktop_folder_picker_available && fetchRef) {
                const response = await fetchRef('/local-inference/models-dir/pick', { method: 'POST' });
                const data = await response.json().catch(() => ({}));
                if (!response.ok) throw new Error(data.message || 'folder picker failed');
                if (data.cancelled || !data.directory) return null;
                return String(data.directory).trim() || null;
            }
            return promptDirectoryPath({ title, initialValue: currentDir });
        }

        function formatAsrDialogName(asr, asrId) {
            if (asrId && asrId !== DEFAULT_ASR_MODEL && asr && asr.display_name) {
                return t('local_dialog_asr_named', { name: asr.display_name });
            }
            return t('local_dialog_asr_name');
        }

        function formatMtDialogName(mt, mtId) {
            if (mt && mt.display_name) {
                return t('local_dialog_mt_named', { name: mt.display_name });
            }
            return mtId === 'hymt2' ? t('local_dialog_mt_name') : t('local_dialog_mt_default_name');
        }

        function modelStrengthBadge(kind, modelId) {
            if (kind !== 'asr') return '';
            const key = ASR_STRENGTH_BADGE_KEYS[modelId];
            return key ? t(key) : '';
        }

        function selectableModels(status, kind, currentId = null) {
            const models = (status && status.models) || {};
            const isAsr = kind === 'asr';
            const map = (isAsr ? models.asr : models.translation) || {};
            const rawOrder = isAsr ? models.asr_order : models.translation_order;
            const order = Array.isArray(rawOrder) && rawOrder.length ? rawOrder : Object.keys(map);
            const seen = new Set();
            const list = [];
            for (const id of [...order, ...Object.keys(map)]) {
                if (!id || seen.has(id)) continue;
                seen.add(id);
                const entry = map[id];
                if (!entry) continue;
                const ready = isAsr ? !!entry.ready : !!entry.model_ready;
                const downloadable = entry.downloadable !== undefined
                    ? !!entry.downloadable
                    : (isAsr || id === 'hymt2');
                if (!downloadable && !ready && id !== currentId) continue;
                const displayName = entry.display_name
                    || (id === DEFAULT_ASR_MODEL ? 'Qwen3-ASR 1.7B' : id);
                list.push({ id, entry, displayName, ready, downloadable });
            }
            return list;
        }

        async function persistSelectedModels({ asrModel = null, translationModel = null } = {}) {
            if (!fetchRef || (!asrModel && !translationModel)) return false;
            const body = {};
            if (asrModel) body.asr_model = asrModel;
            if (translationModel) body.translation_model = translationModel;
            try {
                const response = await fetchRef('/local-inference/models/select', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(body),
                });
                const data = await response.json().catch(() => ({}));
                if (response.ok) {
                    onModelsChanged({ ...data, selectionChanged: true });
                    return true;
                }
            } catch (error) {
                // Keep download outcome even if optional model-select persistence fails.
            }
            return false;
        }

        function modelRow(name, model, {
            downloadable = true,
            kind = '',
            modelId = '',
            ready = false,
            choices = null,
            pickerOpen = false,
            onTogglePicker = null,
            onSelectModel = null,
        } = {}) {
            const row = element('div', 'local-model-dialog-row');
            if (kind) row.dataset.modelKind = kind;
            if (modelId) row.dataset.modelId = modelId;

            const head = element('div', 'local-model-dialog-row-head');
            const titleWrap = element('div', 'local-model-dialog-row-title');
            titleWrap.appendChild(element('strong', '', name));
            const strengthLabel = modelStrengthBadge(kind, modelId);
            if (strengthLabel) {
                titleWrap.appendChild(element('span', 'local-model-badge is-hint', strengthLabel));
            }
            if (ready) {
                titleWrap.appendChild(element('span', 'local-model-badge is-ready', t('local_manager_downloaded')));
            }
            head.appendChild(titleWrap);

            const canSwitch = Array.isArray(choices) && choices.length > 1 && typeof onTogglePicker === 'function';
            if (canSwitch) {
                const switchBtn = button(
                    t('local_dialog_change_model'),
                    `secondary-button local-model-switch-btn${pickerOpen ? ' is-open' : ''}`,
                    onTogglePicker,
                );
                switchBtn.setAttribute('aria-expanded', pickerOpen ? 'true' : 'false');
                head.appendChild(switchBtn);
            }
            row.appendChild(head);

            row.appendChild(element('div', 'field-hint local-model-dialog-row-meta', ready
                ? t('local_manager_model_meta', {
                    disk: formatDiskSize(model.disk_bytes || model.estimated_bytes),
                    vram: formatGb(model.estimated_vram_bytes),
                })
                : (downloadable
                    ? t('local_dialog_model_meta', {
                        download: formatGb(model.estimated_bytes),
                        vram: formatGb(model.estimated_vram_bytes),
                    })
                    : t('local_dialog_local_only_meta', {
                        vram: formatGb(model.estimated_vram_bytes),
                    }))));

            if (!ready && !downloadable && model.install_dir) {
                row.appendChild(element('p', 'field-hint', t('local_translation_manual_path', {
                    path: model.install_dir,
                })));
            }

            if (canSwitch && pickerOpen && typeof onSelectModel === 'function') {
                const picker = element('div', 'local-model-switcher');
                picker.setAttribute('role', 'listbox');
                for (const option of choices) {
                    const isSelected = option.id === modelId;
                    const optBtn = button(
                        '',
                        `local-model-switcher-option${isSelected ? ' is-selected' : ''}`,
                        () => onSelectModel(option.id),
                    );
                    optBtn.dataset.optionModelId = option.id;
                    optBtn.setAttribute('role', 'option');
                    optBtn.setAttribute('aria-selected', isSelected ? 'true' : 'false');

                    const optHead = element('div', 'local-model-switcher-option-head');
                    optHead.appendChild(element('span', 'local-model-switcher-option-name', option.displayName));
                    const optBadges = element('div', 'local-model-switcher-option-badges');
                    const optStrength = modelStrengthBadge(kind, option.id);
                    if (optStrength) {
                        optBadges.appendChild(element('span', 'local-model-badge is-hint', optStrength));
                    }
                    if (option.entry && option.entry.default) {
                        optBadges.appendChild(element('span', 'local-model-badge', t('local_manager_default_badge')));
                    }
                    if (option.ready) {
                        optBadges.appendChild(element('span', 'local-model-badge is-ready', t('local_manager_downloaded')));
                    }
                    if (optBadges.childElementCount) optHead.appendChild(optBadges);
                    optBtn.appendChild(optHead);

                    const optMeta = option.ready
                        ? t('local_manager_model_meta', {
                            disk: formatDiskSize(option.entry.disk_bytes || option.entry.estimated_bytes),
                            vram: formatGb(option.entry.estimated_vram_bytes),
                        })
                        : (option.downloadable
                            ? t('local_dialog_model_meta', {
                                download: formatGb(option.entry.estimated_bytes),
                                vram: formatGb(option.entry.estimated_vram_bytes),
                            })
                            : t('local_dialog_local_only_meta', {
                                vram: formatGb(option.entry.estimated_vram_bytes),
                            }));
                    optBtn.appendChild(element('div', 'field-hint', optMeta));
                    picker.appendChild(optBtn);
                }
                picker.addEventListener('keydown', (event) => {
                    if (!['ArrowDown', 'ArrowUp', 'Home', 'End', 'Escape'].includes(event.key)) return;
                    const optButtons = Array.from(picker.querySelectorAll('.local-model-switcher-option:not(:disabled)'));
                    if (event.key === 'Escape') {
                        event.preventDefault();
                        event.stopPropagation();
                        if (typeof onTogglePicker === 'function') onTogglePicker();
                        return;
                    }
                    if (!optButtons.length) return;
                    const idx = optButtons.indexOf(documentRef.activeElement);
                    if (idx < 0) return;
                    event.preventDefault();
                    let nextIdx = idx;
                    if (event.key === 'ArrowDown') nextIdx = Math.min(optButtons.length - 1, idx + 1);
                    else if (event.key === 'ArrowUp') nextIdx = Math.max(0, idx - 1);
                    else if (event.key === 'Home') nextIdx = 0;
                    else if (event.key === 'End') nextIdx = optButtons.length - 1;
                    optButtons[nextIdx].focus();
                });
                row.appendChild(picker);
            }
            return row;
        }

        function directoryPickerRow(status, onChangeDir) {
            const models = (status && status.models) || {};
            const box = element('div', 'local-model-dir-picker');
            const head = element('div', 'local-model-dir-picker-head');
            head.appendChild(element('strong', '', t('local_models_dir_download_label')));
            const changeBtn = button(t('local_models_dir_change'), 'secondary-button', () => {
                void onChangeDir(changeBtn);
            });
            head.appendChild(changeBtn);
            box.appendChild(head);
            box.appendChild(element('div', 'field-hint local-models-dir-path', models.models_dir || ''));
            if (typeof models.disk_free_bytes === 'number') {
                box.appendChild(element('div', 'field-hint', t('local_models_dir_meta_free', {
                    free: formatGb(models.disk_free_bytes),
                })));
            }
            return box;
        }

        // The card the models will load on; older servers send no
        // selected_device, so fall back to the first card with free memory.
        function selectedGpu(status) {
            if (status && status.selected_device !== undefined) return status.selected_device;
            const devices = Array.isArray(status && status.devices) ? status.devices : [];
            return devices.find((device) => Number(device && device.free_bytes) > 0) || null;
        }

        function gpuName(gpu) {
            return String(gpu.description || gpu.name || 'GPU');
        }

        // Warnings shown only when something falls short: free disk space for
        // downloadBytes, and the selected card's total / free VRAM.
        function resourceWarnings(status, downloadBytes) {
            const warnings = [];
            const models = (status && status.models) || {};
            const diskFree = models.disk_free_bytes;
            if (typeof diskFree === 'number' && downloadBytes > 0 && diskFree < downloadBytes) {
                warnings.push(element('p', 'local-model-dialog-warning', t('local_dialog_disk_low', {
                    need: formatGb(downloadBytes),
                    free: formatGb(diskFree),
                })));
            }
            const gpu = selectedGpu(status);
            const total = Number(gpu && gpu.total_bytes) || 0;
            if (total > 0) {
                const free = Number(gpu.free_bytes) || 0;
                if (total < VRAM_MIN_TOTAL || (free > 0 && free < VRAM_MIN_FREE)) {
                    warnings.push(element('p', 'local-model-dialog-warning', t('local_dialog_vram_low', {
                        gpu: gpuName(gpu), total: formatVram(total), free: formatVram(free),
                    })));
                } else if (total < VRAM_GAME_TOTAL) {
                    warnings.push(element('p', 'local-model-dialog-warning', t('local_dialog_vram_no_game', {
                        gpu: gpuName(gpu), total: formatVram(total),
                    })));
                }
            }
            return warnings;
        }

        function stageLabel(stage, status = null) {
            if (!stage) return t('local_download_preparing');
            const normalized = String(stage).replace(/[.-]/g, '_');
            const key = `local_download_stage_${normalized}`;
            const translated = t(key);
            if (translated !== key) return translated;
            const asrMap = (status && status.models && status.models.asr) || {};
            if (asrMap[stage] && asrMap[stage].display_name) {
                return asrMap[stage].display_name;
            }
            const translationMap = (status && status.models && status.models.translation) || {};
            if (translationMap[stage] && translationMap[stage].display_name) {
                return translationMap[stage].display_name;
            }
            return translated;
        }

        // Runs the downloads in order inside the open dialog. Resolves true
        // when all finished, false when the user cancelled; failures show a
        // retry / close choice and resolve false on close.
        function runDownloads(view, components, status = null) {
            return new Promise((resolve) => {
                let cancelled = false;
                const progressText = element('p', 'local-model-dialog-progress', t('local_download_preparing'));
                const bar = element('progress', 'local-model-dialog-bar');
                bar.max = 1;
                bar.removeAttribute('value');

                function showProgress() {
                    view.body.replaceChildren(progressText, bar);
                    view.actions.replaceChildren(button(t('local_dialog_cancel_download'), 'secondary-button', () => {
                        cancelled = true;
                        void fetchRef('/local-inference/download/cancel', { method: 'POST' }).catch(() => {});
                    }));
                }

                function poll() {
                    pollTimer = setTimer(async () => {
                        pollTimer = null;
                        try {
                            const response = await fetchRef('/local-inference/download/progress');
                            const data = await response.json();
                            const download = (data && data.download) || {};
                            if (download.active) {
                                const total = Number(download.total) || 0;
                                const done = Number(download.done) || 0;
                                let text = stageLabel(download.stage, status);
                                if (total > 0) {
                                    bar.value = Math.min(1, done / total);
                                    text += ` · ${formatProgress(done)} / ${formatProgress(total)}`;
                                } else {
                                    bar.removeAttribute('value');
                                }
                                if (download.retrying) {
                                    text += ` · ${t('local_download_retrying')}`;
                                }
                                progressText.textContent = text;
                            }
                        } catch (error) {
                            // Progress is display only.
                        }
                        if (dialog) poll();
                    }, PROGRESS_POLL_MS);
                }

                async function downloadAll() {
                    showProgress();
                    poll();
                    const finish = (ok) => {
                        onDownloadsEnded();
                        resolve(ok);
                    };
                    try {
                        for (const component of components) {
                            if (cancelled) {
                                finish(false);
                                return;
                            }
                            const response = await fetchRef('/local-inference/download', {
                                method: 'POST',
                                headers: { 'Content-Type': 'application/json' },
                                body: JSON.stringify({ component }),
                            });
                            const data = await response.json().catch(() => ({}));
                            if (!response.ok) {
                                if (data.code === 'download_cancelled' || cancelled) {
                                    finish(false);
                                    return;
                                }
                                throw new Error(data.message || 'download failed');
                            }
                        }
                        finish(true);
                    } catch (error) {
                        if (pollTimer !== null) clearTimer(pollTimer);
                        pollTimer = null;
                        onDownloadsEnded();
                        view.body.replaceChildren(element('p', 'local-model-dialog-error', t('local_dialog_failed', {
                            error: String(error && error.message ? error.message : error),
                        })));
                        view.actions.replaceChildren(
                            button(t('local_dialog_close'), 'secondary-button', () => resolve(false)),
                            button(t('local_dialog_retry'), 'primary-button', () => { void downloadAll(); }),
                        );
                    }
                }

                void downloadAll();
            });
        }

        // Before switching the provider to local, and when restoring local
        // mode at startup (startup: only fully downloaded models count as
        // ready). Resolves
        //   { ok: false }                          cancelled / failed: keep the old provider
        //   { ok: true, skippedTranslation: bool } switch; skippedTranslation means
        //                                          local translation is still missing by choice
        //   { ok: true, skippedTranslation: false, remoteServerUrl, remoteStatus }
        //                                          switch to verified remote inference server
        async function confirmLocalProvider({
            llmAvailable, needsTranslation, startup = false, modelId = null, asrId = null, allowRemote = true, initialServerUrl = '',
        } = {}) {
            let status;
            try {
                status = await fetchStatus();
            } catch (error) {
                return { ok: true, skippedTranslation: false };
            }

            let selectedAsrId = asrId;
            let selectedMtId = modelId;

            const computeMissing = (currentStatus) => {
                const info = modelInfo(currentStatus, selectedMtId, selectedAsrId);
                const asrMissing = !info.asr.ready;
                const mtMissing = startup
                    ? needsTranslation !== false && !info.mt.ready
                    : !info.mt.model_ready && needsTranslation !== false;
                const missing = asrMissing && mtMissing ? 'both' : (asrMissing ? info.asrId : info.mtId);
                return { ...info, asrMissing, mtMissing, missing };
            };

            let state = computeMissing(status);
            if (!state.asrMissing && !state.mtMissing) return { ok: true, skippedTranslation: false };

            const initialAsrId = state.asrId;
            const initialMtId = state.mtId;
            const showAsrRow = state.asrMissing;
            const showMtRow = state.mtMissing;

            const view = open(state.asrMissing ? t('local_dialog_title') : t('local_dialog_mt_title'));
            let dirError = '';
            let remotePromptOpen = false;
            let openPickerKind = null;

            const choice = await new Promise((resolve) => {
                const openRemotePrompt = async () => {
                    if (remotePromptOpen) return;
                    remotePromptOpen = true;
                    try {
                        const prefill = String(
                            initialServerUrl
                            || (status && status.config && status.config.server_url)
                            || '',
                        ).trim();
                        const remote = await promptRemoteServer({ initialValue: prefill });
                        if (remote && remote.serverUrl) {
                            resolve({
                                type: 'remote',
                                serverUrl: remote.serverUrl,
                                remoteStatus: remote.remoteStatus || null,
                            });
                        }
                    } finally {
                        remotePromptOpen = false;
                    }
                };

                const renderPrompt = () => {
                    const models = (status && status.models) || {};
                    const asrLabel = formatAsrDialogName(state.asr, state.asrId);
                    const mtLabel = formatMtDialogName(state.mt, state.mtId);
                    const asrChoices = showAsrRow ? selectableModels(status, 'asr', state.asrId) : [];
                    const mtChoices = showMtRow ? selectableModels(status, 'translation', state.mtId) : [];
                    const intro = [];
                    if (showAsrRow) {
                        intro.push(modelRow(asrLabel, state.asr, {
                            kind: 'asr',
                            modelId: state.asrId,
                            ready: !state.asrMissing,
                            choices: asrChoices,
                            pickerOpen: openPickerKind === 'asr',
                            onTogglePicker: () => {
                                openPickerKind = openPickerKind === 'asr' ? null : 'asr';
                                renderPrompt();
                            },
                            onSelectModel: (nextId) => {
                                selectedAsrId = nextId;
                                openPickerKind = null;
                                state = computeMissing(status);
                                renderPrompt();
                            },
                        }));
                    }
                    if (showMtRow) {
                        intro.push(modelRow(mtLabel, state.mt, {
                            downloadable: state.mtDownloadable,
                            kind: 'translation',
                            modelId: state.mtId,
                            ready: !state.mtMissing,
                            choices: mtChoices,
                            pickerOpen: openPickerKind === 'translation',
                            onTogglePicker: () => {
                                openPickerKind = openPickerKind === 'translation' ? null : 'translation';
                                renderPrompt();
                            },
                            onSelectModel: (nextId) => {
                                selectedMtId = nextId;
                                openPickerKind = null;
                                state = computeMissing(status);
                                renderPrompt();
                            },
                        }));
                    }
                    if (models.models_dir && !hasAnyInstalledModels(status) && !models.models_dir_env_override) {
                        intro.push(directoryPickerRow(status, async (btn) => {
                            btn.disabled = true;
                            dirError = '';
                            try {
                                const picked = await pickDirectory(status, {
                                    title: t('local_models_dir_input_title'),
                                });
                                if (!picked) return;
                                const response = await fetchRef('/local-inference/models-dir', {
                                    method: 'POST',
                                    headers: { 'Content-Type': 'application/json' },
                                    body: JSON.stringify({ directory: picked }),
                                });
                                const data = await response.json().catch(() => ({}));
                                if (!response.ok) throw new Error(data.message || 'failed to change directory');
                                status = await fetchStatus().catch(() => ({
                                    ...status,
                                    models: data.models || status.models,
                                    config: data.config || status.config,
                                }));
                                onModelsChanged(data);
                                state = computeMissing(status);
                                if (!state.asrMissing && !state.mtMissing) {
                                    resolve([]);
                                    return;
                                }
                            } catch (error) {
                                dirError = String(error && error.message ? error.message : error);
                            } finally {
                                btn.disabled = false;
                            }
                            renderPrompt();
                        }));
                    }
                    if (dirError) {
                        intro.push(element('p', 'local-model-dialog-error', dirError));
                    }
                    intro.push(...resourceWarnings(status,
                        (state.asrMissing ? Number(state.asr.estimated_bytes) || 0 : 0)
                        + (state.mtMissing && state.mtDownloadable ? Number(state.mt.estimated_bytes) || 0 : 0)));
                    view.body.replaceChildren(...intro);

                    const buttons = [button(t('local_dialog_cancel'), 'secondary-button', () => resolve(null))];
                    if (allowRemote && fetchRef) {
                        buttons.push(button(t('local_dialog_use_remote'), 'secondary-button', () => {
                            void openRemotePrompt();
                        }));
                    }
                    if (state.asrMissing && state.mtMissing) {
                        if (state.mtDownloadable) {
                            buttons.push(button(t('local_dialog_download_asr'), 'secondary-button',
                                () => resolve([state.asrId])));
                            buttons.push(button(t('local_dialog_download_both'), 'primary-button',
                                () => resolve([state.asrId, state.mtId])));
                        } else {
                            buttons.push(button(t('local_dialog_download_asr'), 'primary-button',
                                () => resolve([state.asrId])));
                        }
                    } else if (state.asrMissing) {
                        buttons.push(button(t('local_dialog_download'), 'primary-button', () => resolve([state.asrId])));
                    } else if (state.mtMissing) {
                        // Without local MT the LLM translates (准确), or translation turns off.
                        buttons.push(button(t(
                            llmAvailable ? 'local_dialog_skip_mt_llm' : 'local_dialog_skip_mt_no_llm',
                        ), state.mtDownloadable ? 'secondary-button' : 'primary-button', () => resolve([])));
                        if (state.mtDownloadable) {
                            buttons.push(button(t('local_dialog_download'), 'primary-button',
                                () => resolve([state.mtId])));
                        }
                    } else {
                        buttons.push(button(t('confirm'), 'primary-button', () => resolve([])));
                    }
                    view.actions.replaceChildren(...buttons);
                };

                renderPrompt();
            });

            if (choice === null) {
                close();
                return startup ? { ok: false, missing: state.missing } : { ok: false };
            }
            if (choice && !Array.isArray(choice) && choice.type === 'remote') {
                close();
                return {
                    ok: true,
                    skippedTranslation: false,
                    remoteServerUrl: choice.serverUrl,
                    remoteStatus: choice.remoteStatus || null,
                };
            }
            const finished = choice.length ? await runDownloads(view, choice, status) : true;
            if (finished) {
                const nextAsr = state.asrId !== initialAsrId
                    && (!state.asrMissing || choice.includes(state.asrId))
                    ? state.asrId
                    : null;
                const nextMt = state.mtId !== initialMtId
                    && (!state.mtMissing || choice.includes(state.mtId))
                    ? state.mtId
                    : null;
                if (nextAsr || nextMt) {
                    await persistSelectedModels({ asrModel: nextAsr, translationModel: nextMt });
                }
            }
            close();
            if (!finished) return startup ? { ok: false, missing: state.missing } : { ok: false };
            return { ok: true, skippedTranslation: state.mtMissing && !choice.includes(state.mtId) };
        }

        // Restoring local mode at startup reuses the same model dialog as a
        // switch to local. Picking ASR only leaves translation off.
        function confirmStartupModels({ needsTranslation = true, allowRemote = true, initialServerUrl = '' } = {}) {
            return confirmLocalProvider({ needsTranslation, startup: true, allowRemote, initialServerUrl });
        }

        // Before selecting 快速 / 混合 on the local provider. Resolves true when
        // the selected translation model is (now) ready.
        async function confirmTranslationModel({ modelId = null } = {}) {
            let status;
            try {
                status = await fetchStatus();
            } catch (error) {
                return true;
            }
            let selectedMtId = modelId;
            let info = modelInfo(status, selectedMtId);
            if (info.mt.model_ready) return true;
            const initialMtId = info.mtId;
            const view = open(t('local_dialog_mt_title'));
            let dirError = '';
            let pickerOpen = false;

            const confirmed = await new Promise((resolve) => {
                const renderPrompt = () => {
                    const models = (status && status.models) || {};
                    const mtLabel = formatMtDialogName(info.mt, info.mtId);
                    const mtReady = !!info.mt.model_ready;
                    const mtChoices = selectableModels(status, 'translation', info.mtId);
                    const intro = [modelRow(mtLabel, info.mt, {
                        downloadable: info.mtDownloadable,
                        kind: 'translation',
                        modelId: info.mtId,
                        ready: mtReady,
                        choices: mtChoices,
                        pickerOpen,
                        onTogglePicker: () => {
                            pickerOpen = !pickerOpen;
                            renderPrompt();
                        },
                        onSelectModel: (nextId) => {
                            selectedMtId = nextId;
                            pickerOpen = false;
                            info = modelInfo(status, selectedMtId);
                            renderPrompt();
                        },
                    })];
                    if (models.models_dir && !hasAnyInstalledModels(status) && !models.models_dir_env_override) {
                        intro.push(directoryPickerRow(status, async (btn) => {
                            btn.disabled = true;
                            dirError = '';
                            try {
                                const picked = await pickDirectory(status, {
                                    title: t('local_models_dir_input_title'),
                                });
                                if (!picked) return;
                                const response = await fetchRef('/local-inference/models-dir', {
                                    method: 'POST',
                                    headers: { 'Content-Type': 'application/json' },
                                    body: JSON.stringify({ directory: picked }),
                                });
                                const data = await response.json().catch(() => ({}));
                                if (!response.ok) throw new Error(data.message || 'failed to change directory');
                                status = await fetchStatus().catch(() => ({
                                    ...status,
                                    models: data.models || status.models,
                                    config: data.config || status.config,
                                }));
                                onModelsChanged(data);
                                info = modelInfo(status, selectedMtId);
                                if (info.mt.model_ready) {
                                    resolve('already_ready');
                                    return;
                                }
                            } catch (error) {
                                dirError = String(error && error.message ? error.message : error);
                            } finally {
                                btn.disabled = false;
                            }
                            renderPrompt();
                        }));
                    }
                    if (dirError) {
                        intro.push(element('p', 'local-model-dialog-error', dirError));
                    }
                    if (!mtReady && info.mtDownloadable) {
                        intro.push(...resourceWarnings(status, Number(info.mt.estimated_bytes) || 0));
                    }
                    view.body.replaceChildren(...intro);
                    if (mtReady) {
                        view.actions.replaceChildren(
                            button(t('local_dialog_cancel'), 'secondary-button', () => resolve(false)),
                            button(t('confirm'), 'primary-button', () => resolve('already_ready')),
                        );
                        return;
                    }
                    if (!info.mtDownloadable) {
                        view.actions.replaceChildren(
                            button(t('local_dialog_close'), 'primary-button', () => resolve(false)),
                        );
                        return;
                    }
                    view.actions.replaceChildren(
                        button(t('local_dialog_cancel'), 'secondary-button', () => resolve(false)),
                        button(t('local_dialog_download'), 'primary-button', () => resolve(true)),
                    );
                };

                renderPrompt();
            });

            if (confirmed === 'already_ready') {
                if (info.mtId !== initialMtId) {
                    await persistSelectedModels({ translationModel: info.mtId });
                }
                close();
                return true;
            }
            const finished = confirmed ? await runDownloads(view, [info.mtId], status) : false;
            if (finished && info.mtId !== initialMtId) {
                await persistSelectedModels({ translationModel: info.mtId });
            }
            close();
            return finished;
        }

        // One-time prompt for existing Hy-MT2 users upgrading to a version that
        // supports Hy-MT3 1.8B. Offers downloading and switching to Hy-MT3, or
        // keeping Hy-MT2. Runs at most once per user.
        async function maybePromptHymt3Upgrade({ needsTranslation = true, status: prefetchedStatus = null } = {}) {
            if (needsTranslation === false) return { prompted: false, upgraded: false };
            if (readStorageFlag(HYMT3_UPGRADE_PROMPT_KEY) === 'true') {
                return { prompted: false, upgraded: false };
            }

            let status = prefetchedStatus;
            if (!status) {
                try {
                    status = await fetchStatus();
                } catch (error) {
                    return { prompted: false, upgraded: false };
                }
            }

            const models = (status && status.models) || {};
            const { asr } = modelInfo(status);
            const translationMap = models.translation || {};
            const hymt2 = translationMap.hymt2 || {};
            const hymt3 = translationMap[DEFAULT_TRANSLATION_MODEL] || {};
            const activeMtId = (status && status.config && status.config.translation_model)
                || (models.translation_selected && models.translation_selected.engine)
                || '';
            if (
                activeMtId !== 'hymt2'
                || !asr.ready
                || !hymt2.model_ready
                || hymt3.model_ready
                || hymt3.downloadable !== true
            ) {
                return { prompted: false, upgraded: false };
            }

            writeStorageFlag(HYMT3_UPGRADE_PROMPT_KEY, 'true');
            const view = open(t('local_dialog_hymt3_upgrade_title'));
            const mtLabel = formatMtDialogName(hymt3, DEFAULT_TRANSLATION_MODEL);
            const intro = [
                element('p', 'confirm-message', t('local_dialog_hymt3_upgrade_desc')),
                modelRow(mtLabel, hymt3, { downloadable: true }),
                ...resourceWarnings(status, Number(hymt3.estimated_bytes) || 0),
            ];
            view.body.replaceChildren(...intro);

            const upgrade = await new Promise((resolve) => {
                view.actions.replaceChildren(
                    button(t('local_dialog_hymt3_keep_hymt2'), 'secondary-button', () => resolve(false)),
                    button(t('local_dialog_hymt3_upgrade'), 'primary-button', () => resolve(true)),
                );
            });

            if (!upgrade) {
                close();
                return { prompted: true, upgraded: false };
            }

            const finished = await runDownloads(view, [DEFAULT_TRANSLATION_MODEL], status);
            if (!finished) {
                close();
                return { prompted: true, upgraded: false };
            }

            let upgraded = true;
            try {
                const response = await fetchRef('/local-inference/models/select', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ translation_model: DEFAULT_TRANSLATION_MODEL }),
                });
                const data = await response.json().catch(() => ({}));
                if (response.ok) {
                    onModelsChanged({ ...data, selectionChanged: true });
                } else {
                    upgraded = false;
                }
            } catch (error) {
                upgraded = false;
            }
            close();
            return { prompted: true, upgraded };
        }

        // Dedicated Local Model Management dialog opened from Settings.
        // Lists ASR, all built-in translation models, and any legacy files;
        // lets the user select which translation model to use, download new
        // models, or delete existing ones.
        async function openManager() {
            let status;
            try {
                status = await fetchStatus();
            } catch (error) {
                showToast(String(error && error.message ? error.message : error), true);
                return false;
            }

            let busy = false;
            let movingDir = false;
            let downloadingComponent = null;
            let downloadCancelled = false;
            let errorMessage = '';
            let resolveClose = null;
            let progressTextNode = null;
            let progressBarNode = null;
            const initialSelected = onSelectModels && getSelectedModels ? (getSelectedModels() || {}) : {};
            let pendingAsrId = initialSelected.asr_model || null;
            let pendingTranslationId = initialSelected.translation_model || null;

            const requestClose = () => {
                if (busy) return;
                close();
                if (resolveClose) {
                    const done = resolveClose;
                    resolveClose = null;
                    done(true);
                }
            };

            const view = open(t('local_manager_title'), {
                dialogClass: 'local-model-manager-dialog',
                closable: true,
                onClose: requestClose,
            });
            view.body.classList.add('local-model-manager-body');

            function stopPolling() {
                if (pollTimer !== null) clearTimer(pollTimer);
                pollTimer = null;
            }

            function pollManagerProgress() {
                pollTimer = setTimer(async () => {
                    pollTimer = null;
                    try {
                        const response = await fetchRef('/local-inference/download/progress');
                        const data = await response.json();
                        const download = (data && data.download) || {};
                        if (download.active && progressTextNode && progressBarNode) {
                            const total = Number(download.total) || 0;
                            const done = Number(download.done) || 0;
                            let text = stageLabel(download.stage, status);
                            if (total > 0) {
                                progressBarNode.value = Math.min(1, done / total);
                                text += ` · ${formatProgress(done)} / ${formatProgress(total)}`;
                            } else {
                                progressBarNode.removeAttribute('value');
                            }
                            if (download.retrying) {
                                text += ` · ${t('local_download_retrying')}`;
                            }
                            progressTextNode.textContent = text;
                        }
                    } catch (_) {
                        // Progress is display only.
                    }
                    if (dialog && downloadingComponent) pollManagerProgress();
                }, PROGRESS_POLL_MS);
            }

            async function refreshManagerStatus() {
                status = await fetchStatus();
            }

            async function startDownload(component) {
                if (busy) return;
                busy = true;
                downloadingComponent = component;
                downloadCancelled = false;
                errorMessage = '';
                render();
                pollManagerProgress();
                try {
                    const response = await fetchRef('/local-inference/download', {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ component }),
                    });
                    const data = await response.json().catch(() => ({}));
                    if (!response.ok) {
                        if (data.code !== 'download_cancelled' && !downloadCancelled) {
                            throw new Error(data.message || 'download failed');
                        }
                    } else {
                        status = {
                            ...status,
                            models: data.models || status.models,
                            config: data.config || status.config,
                        };
                        onModelsChanged(data);
                    }
                    await refreshManagerStatus().catch(() => {});
                } catch (error) {
                    errorMessage = t('local_dialog_failed', {
                        error: String(error && error.message ? error.message : error),
                    });
                } finally {
                    stopPolling();
                    downloadingComponent = null;
                    busy = false;
                    onDownloadsEnded();
                    if (dialog) render();
                }
            }

            async function selectAsrModel(modelId) {
                if (busy) return;
                errorMessage = '';
                if (onSelectModels) {
                    pendingAsrId = modelId;
                    onSelectModels({
                        asr_model: modelId,
                        previousConfig: (status && status.config) || null,
                        models: (status && status.models) || null,
                    });
                    if (dialog) render();
                    return;
                }
                busy = true;
                render();
                try {
                    const response = await fetchRef('/local-inference/models/select', {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ asr_model: modelId }),
                    });
                    const data = await response.json().catch(() => ({}));
                    if (!response.ok) throw new Error(data.message || 'select failed');
                    status = {
                        ...status,
                        models: data.models || status.models,
                        config: data.config || status.config,
                    };
                    onModelsChanged({ ...data, selectionChanged: true });
                } catch (error) {
                    errorMessage = String(error && error.message ? error.message : error);
                } finally {
                    busy = false;
                    if (dialog) render();
                }
            }

            async function selectTranslationModel(modelId) {
                if (busy) return;
                errorMessage = '';
                if (onSelectModels) {
                    pendingTranslationId = modelId;
                    onSelectModels({
                        translation_model: modelId,
                        previousConfig: (status && status.config) || null,
                        models: (status && status.models) || null,
                    });
                    if (dialog) render();
                    return;
                }
                busy = true;
                render();
                try {
                    const response = await fetchRef('/local-inference/models/select', {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ translation_model: modelId }),
                    });
                    const data = await response.json().catch(() => ({}));
                    if (!response.ok) throw new Error(data.message || 'select failed');
                    status = {
                        ...status,
                        models: data.models || status.models,
                        config: data.config || status.config,
                    };
                    onModelsChanged({ ...data, selectionChanged: true });
                } catch (error) {
                    errorMessage = String(error && error.message ? error.message : error);
                } finally {
                    busy = false;
                    if (dialog) render();
                }
            }

            async function deleteModel(component, name, sizeBytes) {
                if (busy) return;
                const isLegacy = component === 'legacy';
                const models = (status && status.models) || {};
                const confirmText = isLegacy
                    ? t('local_legacy_cleanup_confirm', {
                        size: formatDiskSize(sizeBytes),
                        path: models.models_dir || '',
                    })
                    : t('local_manager_delete_confirm', {
                        name,
                        size: formatDiskSize(sizeBytes),
                    });
                const confirmed = await showConfirm(confirmText, {
                    okLabel: t('local_manager_delete'),
                    danger: true,
                });
                if (!confirmed) return;

                busy = true;
                errorMessage = '';
                render();
                try {
                    const response = await fetchRef('/local-inference/models/delete', {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ component }),
                    });
                    const data = await response.json().catch(() => ({}));
                    if (!response.ok) {
                        if (data.code === 'model_in_use') {
                            throw new Error(t('local_manager_delete_in_use'));
                        }
                        throw new Error(data.message || 'delete failed');
                    }
                    if (data.failed && data.failed.length) {
                        errorMessage = isLegacy
                            ? t('local_legacy_cleanup_partial', { count: data.failed.length })
                            : t('local_manager_delete_partial', { count: data.failed.length });
                    }
                    status = {
                        ...status,
                        models: data.models || status.models,
                        config: data.config || status.config,
                    };
                    const deletedPendingAsr = !!(onSelectModels && pendingAsrId && pendingAsrId === component);
                    const deletedPendingMt = !!(onSelectModels && pendingTranslationId && pendingTranslationId === component);
                    if (deletedPendingAsr) pendingAsrId = null;
                    if (deletedPendingMt) pendingTranslationId = null;
                    if (deletedPendingAsr || deletedPendingMt) {
                        onSelectModels({
                            ...(deletedPendingAsr && status.config && status.config.asr_model
                                ? { asr_model: status.config.asr_model }
                                : {}),
                            ...(deletedPendingMt && status.config && status.config.translation_model
                                ? { translation_model: status.config.translation_model }
                                : {}),
                            previousConfig: status.config || null,
                            models: status.models || null,
                        });
                    }
                    onModelsChanged(data);
                } catch (error) {
                    errorMessage = String(error && error.message ? error.message : error);
                } finally {
                    busy = false;
                    if (dialog) render();
                }
            }

            async function changeFolder() {
                const models = (status && status.models) || {};
                if (busy || models.models_dir_env_override) return;
                errorMessage = '';
                try {
                    const picked = await pickDirectory(status, {
                        title: t('local_models_dir_input_title'),
                    });
                    if (!picked) return;
                    if (models.has_movable_files) {
                        const confirmed = await showConfirm(
                            t('local_models_dir_change_confirm', { path: picked }),
                            { okLabel: t('confirm') },
                        );
                        if (!confirmed) return;
                    }
                    busy = true;
                    render();
                    const response = await fetchRef('/local-inference/models-dir', {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ directory: picked }),
                    });
                    const data = await response.json().catch(() => ({}));
                    if (!response.ok) throw new Error(data.message || 'failed to change directory');
                    status = {
                        ...status,
                        models: data.models || status.models,
                        config: data.config || status.config,
                    };
                    onModelsChanged(data);
                    showToast(t('local_models_dir_changed', { path: data.models_dir || picked }), false);
                } catch (error) {
                    errorMessage = String(error && error.message ? error.message : error);
                } finally {
                    busy = false;
                    if (dialog) render();
                }
            }

            async function moveFolder() {
                const models = (status && status.models) || {};
                if (busy || models.models_dir_env_override) return;
                errorMessage = '';
                try {
                    const picked = await pickDirectory(status, {
                        title: t('local_models_dir_input_move_title'),
                    });
                    if (!picked) return;
                    const managedBytes = Number(models.managed_bytes) || 0;
                    const confirmed = await showConfirm(
                        t('local_models_dir_move_confirm', {
                            size: formatDiskSize(managedBytes),
                            path: picked,
                        }),
                        { okLabel: t('local_models_dir_move_ok') },
                    );
                    if (!confirmed) return;
                    busy = true;
                    movingDir = true;
                    render();
                    const response = await fetchRef('/local-inference/models-dir/move', {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ directory: picked }),
                    });
                    const data = await response.json().catch(() => ({}));
                    if (!response.ok) {
                        if (data.code === 'session_running') {
                            throw new Error(t('local_models_dir_session_running'));
                        }
                        throw new Error(data.message || 'failed to move directory');
                    }
                    status = {
                        ...status,
                        models: data.models || status.models,
                        config: data.config || status.config,
                    };
                    onModelsChanged(data);
                    if (data.failed && data.failed.length) {
                        showToast(t('local_models_dir_moved_partial', {
                            path: data.models_dir || picked,
                            count: data.failed.length,
                        }), true);
                    } else {
                        showToast(t('local_models_dir_moved', { path: data.models_dir || picked }), false);
                    }
                } catch (error) {
                    errorMessage = String(error && error.message ? error.message : error);
                } finally {
                    movingDir = false;
                    busy = false;
                    if (dialog) render();
                }
            }

            async function openFolder() {
                if (busy) return;
                try {
                    const response = await fetchRef('/local-inference/models-dir/open', { method: 'POST' });
                    const data = await response.json().catch(() => ({}));
                    if (!response.ok) throw new Error(data.message || 'open folder failed');
                } catch (error) {
                    errorMessage = String(error && error.message ? error.message : error);
                    if (dialog) render();
                }
            }

            function badge(text, variant = '') {
                return element('span', `local-model-badge${variant ? ` ${variant}` : ''}`, text);
            }

            function render() {
                const models = (status && status.models) || {};
                const asrMap = models.asr || {};
                const asrOrder = Array.isArray(models.asr_order) && models.asr_order.length
                    ? models.asr_order
                    : (Object.keys(asrMap).length ? Object.keys(asrMap) : [DEFAULT_ASR_MODEL]);
                const backendAsrId = (status && status.config && status.config.asr_model)
                    || (models.asr_selected && models.asr_selected.engine)
                    || models.default_asr_model
                    || DEFAULT_ASR_MODEL;
                const selectedAsrId = (pendingAsrId && asrMap[pendingAsrId] && asrMap[pendingAsrId].model_ready)
                    ? pendingAsrId
                    : backendAsrId;
                const translationMap = models.translation || {};
                const translationOrder = Array.isArray(models.translation_order) && models.translation_order.length
                    ? models.translation_order
                    : Object.keys(translationMap);
                const backendTranslationId = (status && status.config && status.config.translation_model)
                    || (models.translation_selected && models.translation_selected.engine)
                    || models.default_translation_model
                    || DEFAULT_TRANSLATION_MODEL;
                const selectedTranslationId = (
                    pendingTranslationId
                    && translationMap[pendingTranslationId]
                    && translationMap[pendingTranslationId].model_ready
                )
                    ? pendingTranslationId
                    : backendTranslationId;
                const legacy = models.legacy && models.legacy.count > 0 ? models.legacy : null;
                const envLocked = !!models.models_dir_env_override;
                const hasMovable = !!models.has_movable_files;

                const nodes = [];

                // Model directory management card
                const storageBar = element('div', 'local-model-manager-storage');
                storageBar.appendChild(element('div', 'local-model-manager-storage-title', t('local_models_dir')));
                storageBar.appendChild(element('div', 'local-models-dir-path', models.models_dir || ''));
                const usedBytes = Number(models.managed_bytes) || 0;
                const freeBytes = models.disk_free_bytes;
                if (typeof freeBytes === 'number') {
                    storageBar.appendChild(element('div', 'field-hint', usedBytes > 0
                        ? t('local_models_dir_meta_used_free', {
                            used: formatDiskSize(usedBytes),
                            free: formatGb(freeBytes),
                        })
                        : t('local_models_dir_meta_free', { free: formatGb(freeBytes) })));
                }
                if (envLocked) {
                    storageBar.appendChild(element('div', 'field-hint', t('local_models_dir_env_locked')));
                }
                const dirActions = element('div', 'local-models-dir-actions');
                const changeBtn = button(t('local_models_dir_change'), 'secondary-button', () => {
                    void changeFolder();
                });
                changeBtn.disabled = busy || envLocked;
                dirActions.appendChild(changeBtn);
                if (hasMovable) {
                    const moveBtn = button(
                        t(movingDir ? 'local_models_dir_moving' : 'local_models_dir_move'),
                        'secondary-button',
                        () => { void moveFolder(); },
                    );
                    moveBtn.disabled = busy || envLocked;
                    dirActions.appendChild(moveBtn);
                }
                const openBtn = button(t('local_models_dir_open'), 'secondary-button', () => { void openFolder(); });
                openBtn.disabled = busy;
                dirActions.appendChild(openBtn);
                storageBar.appendChild(dirActions);
                nodes.push(storageBar);

                // Active download progress box
                if (downloadingComponent) {
                    const dlBox = element('div', 'local-model-manager-download-box');
                    const dlHead = element('div', 'local-model-manager-download-head');
                    progressTextNode = element('p', 'local-model-dialog-progress', t('local_download_preparing'));
                    const cancelDlBtn = button(t('local_dialog_cancel_download'), 'secondary-button', () => {
                        downloadCancelled = true;
                        cancelDlBtn.disabled = true;
                        void fetchRef('/local-inference/download/cancel', { method: 'POST' }).catch(() => {});
                    });
                    dlHead.appendChild(progressTextNode);
                    dlHead.appendChild(cancelDlBtn);
                    progressBarNode = element('progress', 'local-model-dialog-bar');
                    progressBarNode.max = 1;
                    progressBarNode.removeAttribute('value');
                    dlBox.appendChild(dlHead);
                    dlBox.appendChild(progressBarNode);
                    nodes.push(dlBox);
                } else {
                    progressTextNode = null;
                    progressBarNode = null;
                }

                if (errorMessage) {
                    nodes.push(element('p', 'local-model-dialog-error', errorMessage));
                }

                // Section 1: ASR
                const asrSection = element('div', 'local-model-manager-section');
                asrSection.appendChild(element('h3', 'local-model-manager-section-title', t('local_manager_section_asr')));
                for (const id of asrOrder) {
                    const entry = asrMap[id] || (id === DEFAULT_ASR_MODEL ? {} : null);
                    if (!entry) continue;
                    const isSelected = id === selectedAsrId;
                    const isDownloaded = !!entry.model_ready;
                    const isReady = !!entry.ready;
                    const isDownloadable = entry.downloadable !== undefined ? !!entry.downloadable : true;
                    const displayName = entry.display_name || (id === DEFAULT_ASR_MODEL ? 'Qwen3-ASR 1.7B' : id);

                    const asrItem = element('div', `local-model-manager-item${isSelected && isReady ? ' is-active' : (isSelected && asrOrder.length > 1 ? ' is-active' : '')}`);
                    asrItem.dataset.modelId = id;
                    const asrHead = element('div', 'local-model-manager-item-head');
                    asrHead.appendChild(element('span', 'local-model-manager-item-name', displayName));
                    const asrBadges = element('div', 'local-model-manager-item-badges');
                    if (isSelected && (isReady || asrOrder.length > 1)) {
                        asrBadges.appendChild(badge(t('local_manager_in_use'), 'is-active'));
                    }
                    if (entry.default && asrOrder.length > 1) {
                        asrBadges.appendChild(badge(t('local_manager_default_badge')));
                    }
                    const strengthLabel = modelStrengthBadge('asr', id);
                    if (strengthLabel) {
                        asrBadges.appendChild(badge(strengthLabel, 'is-hint'));
                    }
                    if (isReady || isDownloaded) {
                        if (!(isSelected && asrOrder.length === 1 && isReady)) {
                            asrBadges.appendChild(badge(t('local_manager_downloaded'), 'is-ready'));
                        }
                    } else {
                        asrBadges.appendChild(badge(t('local_manager_not_downloaded')));
                    }
                    asrHead.appendChild(asrBadges);
                    asrItem.appendChild(asrHead);

                    const asrFoot = element('div', 'local-model-manager-item-foot');
                    const asrMetaText = t('local_manager_model_meta', {
                        disk: isDownloaded
                            ? formatDiskSize(entry.disk_bytes || entry.estimated_bytes)
                            : formatGb(entry.estimated_bytes),
                        vram: formatGb(entry.estimated_vram_bytes),
                    });
                    asrFoot.appendChild(element('div', 'field-hint', asrMetaText));

                    const asrActions = element('div', 'local-model-manager-item-actions');
                    if (isDownloaded && !isSelected) {
                        const useBtn = button(t('local_manager_use'), 'primary-button', () => {
                            void selectAsrModel(id);
                        });
                        useBtn.disabled = busy;
                        asrActions.appendChild(useBtn);
                    }
                    if (!isReady && isDownloadable) {
                        const dlBtn = button(
                            t('local_dialog_download'),
                            isDownloaded ? 'secondary-button' : 'primary-button',
                            () => { void startDownload(id); },
                        );
                        dlBtn.disabled = busy;
                        asrActions.appendChild(dlBtn);
                    }
                    if (isDownloaded || Number(entry.disk_bytes) > 0) {
                        const delBtn = button(t('local_manager_delete'), 'danger-button', () => {
                            void deleteModel(id, displayName, entry.disk_bytes || entry.estimated_bytes);
                        });
                        delBtn.disabled = busy;
                        asrActions.appendChild(delBtn);
                    }
                    if (asrActions.childElementCount) asrFoot.appendChild(asrActions);
                    asrItem.appendChild(asrFoot);
                    asrSection.appendChild(asrItem);
                }
                nodes.push(asrSection);

                // Section 2: Translation models
                const mtSection = element('div', 'local-model-manager-section');
                mtSection.appendChild(element('h3', 'local-model-manager-section-title', t('local_manager_section_translation')));

                for (const id of translationOrder) {
                    const entry = translationMap[id];
                    if (!entry) continue;
                    const isSelected = id === selectedTranslationId;
                    const isDownloaded = !!entry.model_ready;
                    const isDownloadable = entry.downloadable !== undefined ? !!entry.downloadable : (id === 'hymt2');
                    if (!isDownloadable && !isDownloaded && !(Number(entry.disk_bytes) > 0)) continue;
                    const displayName = entry.display_name || id;

                    const item = element('div', `local-model-manager-item${isSelected ? ' is-active' : ''}`);
                    item.dataset.modelId = id;
                    const head = element('div', 'local-model-manager-item-head');
                    head.appendChild(element('span', 'local-model-manager-item-name', displayName));
                    const badges = element('div', 'local-model-manager-item-badges');
                    if (isSelected) {
                        badges.appendChild(badge(t('local_manager_in_use'), 'is-active'));
                    }
                    if (entry.default) {
                        badges.appendChild(badge(t('local_manager_default_badge')));
                    }
                    if (isDownloaded) {
                        badges.appendChild(badge(t('local_manager_downloaded'), 'is-ready'));
                    } else if (isDownloadable) {
                        badges.appendChild(badge(t('local_manager_not_downloaded')));
                    } else {
                        badges.appendChild(badge(t('local_manager_manual_only')));
                    }
                    head.appendChild(badges);
                    item.appendChild(head);

                    const foot = element('div', 'local-model-manager-item-foot');
                    const metaText = isDownloaded || isDownloadable
                        ? t('local_manager_model_meta', {
                            disk: isDownloaded
                                ? formatDiskSize(entry.disk_bytes || entry.estimated_bytes)
                                : formatGb(entry.estimated_bytes),
                            vram: formatGb(entry.estimated_vram_bytes),
                        })
                        : t('local_dialog_local_only_meta', {
                            vram: formatGb(entry.estimated_vram_bytes),
                        });
                    foot.appendChild(element('div', 'field-hint', metaText));

                    const itemActions = element('div', 'local-model-manager-item-actions');
                    if (isDownloaded && !isSelected) {
                        const useBtn = button(t('local_manager_use'), 'primary-button', () => {
                            void selectTranslationModel(id);
                        });
                        useBtn.disabled = busy;
                        itemActions.appendChild(useBtn);
                    }
                    if (!entry.ready && isDownloadable) {
                        const dlBtn = button(t('local_dialog_download'), isDownloaded ? 'secondary-button' : 'primary-button', () => {
                            void startDownload(id);
                        });
                        dlBtn.disabled = busy;
                        itemActions.appendChild(dlBtn);
                    }
                    if (isDownloaded || Number(entry.disk_bytes) > 0) {
                        const delBtn = button(t('local_manager_delete'), 'danger-button', () => {
                            void deleteModel(id, displayName, entry.disk_bytes || entry.estimated_bytes);
                        });
                        delBtn.disabled = busy;
                        itemActions.appendChild(delBtn);
                    }
                    if (itemActions.childElementCount) foot.appendChild(itemActions);
                    item.appendChild(foot);

                    if (!isDownloaded && !isDownloadable && entry.install_dir) {
                        item.appendChild(element('div', 'field-hint local-models-dir-path', t('local_translation_manual_path', {
                            path: entry.install_dir,
                        })));
                    }
                    mtSection.appendChild(item);
                }
                nodes.push(mtSection);

                // Section 3: Legacy files (only when present)
                if (legacy) {
                    const legacySection = element('div', 'local-model-manager-section');
                    legacySection.appendChild(element(
                        'h3',
                        'local-model-manager-section-title',
                        t('local_manager_section_legacy'),
                    ));
                    const legacyItem = element('div', 'local-model-manager-item');
                    legacyItem.dataset.modelId = 'legacy';
                    const foot = element('div', 'local-model-manager-item-foot');
                    foot.appendChild(element('span', 'field-hint', t('local_manager_legacy_desc', {
                        count: legacy.count,
                        size: formatDiskSize(legacy.bytes),
                    })));
                    const actionsDiv = element('div', 'local-model-manager-item-actions');
                    const delBtn = button(t('local_manager_delete'), 'danger-button', () => {
                        void deleteModel('legacy', t('local_manager_section_legacy'), legacy.bytes);
                    });
                    delBtn.disabled = busy;
                    actionsDiv.appendChild(delBtn);
                    foot.appendChild(actionsDiv);
                    legacyItem.appendChild(foot);
                    legacySection.appendChild(legacyItem);
                    nodes.push(legacySection);
                }

                view.body.replaceChildren(...nodes);

                if (view.closeBtn) view.closeBtn.disabled = busy;
                const footerCloseBtn = button(t('close'), 'secondary-button', requestClose);
                footerCloseBtn.disabled = busy;
                view.actions.replaceChildren(footerCloseBtn);
            }

            render();
            return new Promise((resolve) => {
                resolveClose = resolve;
            });
        }

        return {
            close,
            confirmLocalProvider,
            confirmStartupModels,
            confirmTranslationModel,
            maybePromptHymt3Upgrade,
            openManager,
            promptDirectoryPath,
            isOpen: () => !!dialog,
        };
    }

    const api = { create, formatGb, formatDiskSize, needsMachineTranslation };
    root.LocalModelDialog = api;
    if (typeof module !== 'undefined') module.exports = api;
})(typeof window !== 'undefined' ? window : globalThis);
