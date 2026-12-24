(function (root) {
    'use strict';

    const STORAGE_KEY = 'featurePacks.v1';

    const EXISTING_INSTALL_KEYS = Object.freeze([
        'subtitleServer.v1',
        'providerSettings.v1',
        'uiTranslationMode',
        'translationUiMode',
        'segmentMode',
        'displayMode',
        'subtitleFlowDirection',
        'autoRestartEnabled',
        'sleepOnSilenceEnabled',
        'interruptRepairEnabled',
        'oscSensitiveFilterEnabled',
        'oscSensitiveFilterNoticeDisabled',
        'bottomSafeAreaEnabled',
        'useBundledCjkFont',
        'theme',
        'audioSource',
        'vrOverlayEnabled',
        'vrOverlayAttachMode',
        'translationLanguagePreferences.v1',
        'clientUpdateReminderLastShown',
        'clientUpdateLastCheckedVersion',
        'inviteRewardReminderFirstSeen',
        'inviteRewardReminderLastShown',
    ]);

    const PACKS = Object.freeze([
        Object.freeze({
            id: 'vrchat',
            nameKey: 'pack_vrchat_name',
            descKey: 'pack_vrchat_desc',
            elementIds: Object.freeze([
                'oscTranslationButton',
                'vrOverlayButton',
                'oscSettingsSection',
                'vrOverlaySection',
            ]),
        }),
        Object.freeze({
            id: 'learning',
            nameKey: 'pack_learning_name',
            descKey: 'pack_learning_desc',
            elementIds: Object.freeze([
                'furiganaButton',
                'learningSettingsSection',
            ]),
        }),
        Object.freeze({
            id: 'obs',
            nameKey: 'pack_obs_name',
            descKey: 'pack_obs_desc',
            elementIds: Object.freeze([
                'obsCopyLinkButton',
            ]),
        }),
        Object.freeze({
            id: 'transcript',
            nameKey: 'pack_transcript_name',
            descKey: 'pack_transcript_desc',
            elementIds: Object.freeze([
                'exportTranscriptButton',
                'transcriptSettingsSection',
            ]),
        }),
    ]);

    const PACK_IDS = Object.freeze(PACKS.map((pack) => pack.id));
    const DEFAULT_UPGRADE_ENABLED = Object.freeze({
        vrchat: true,
        learning: true,
        obs: false,
        transcript: false,
    });
    const DEFAULT_NEW_ENABLED = Object.freeze({
        vrchat: false,
        learning: false,
        obs: false,
        transcript: false,
    });

    function detectExistingInstall(storage) {
        if (!storage || typeof storage.getItem !== 'function') return false;
        for (const key of EXISTING_INSTALL_KEYS) {
            try {
                if (storage.getItem(key) !== null) return true;
            } catch (_) {
                // ignore storage read errors
            }
        }
        return false;
    }

    function normalizeEnabledMap(raw, fallback) {
        const result = {};
        const base = fallback || DEFAULT_NEW_ENABLED;
        const source = raw && typeof raw === 'object' ? raw : {};
        for (const id of PACK_IDS) {
            result[id] = typeof source[id] === 'boolean' ? source[id] : !!base[id];
        }
        return result;
    }

    function create(options = {}) {
        const documentRef = options.document || root.document;
        const storage = options.storage || root.localStorage;
        const fetchImpl = typeof options.fetch === 'function'
            ? options.fetch
            : (typeof root.fetch === 'function' ? root.fetch.bind(root) : null);
        const t = typeof options.t === 'function' ? options.t : (key) => key;
        const getRuntimeState = typeof options.getRuntimeState === 'function'
            ? options.getRuntimeState
            : () => ({});
        const logger = options.console || root.console || { warn() {}, error() {} };
        const hooks = options.hooks && typeof options.hooks === 'object' ? options.hooks : {};
        const elements = options.elements || {};

        let state = loadOrInitializeState();
        let pickerOpen = false;
        let pickerSelection = {};
        let pickerResolve = null;
        let pickerKeydownHandler = null;
        let pickerPreviousFocus = null;

        function runtimeState() {
            const value = getRuntimeState();
            return value && typeof value === 'object' ? value : {};
        }

        function saveState(nextState) {
            state = {
                version: 1,
                confirmed: !!nextState.confirmed,
                isUpgrade: !!nextState.isUpgrade,
                enabled: normalizeEnabledMap(nextState.enabled, DEFAULT_NEW_ENABLED),
            };
            if (storage && typeof storage.setItem === 'function') {
                try {
                    storage.setItem(STORAGE_KEY, JSON.stringify(state));
                } catch (error) {
                    logger.warn('Failed to persist feature packs state:', error);
                }
            }
            return state;
        }

        function loadOrInitializeState() {
            let raw = null;
            if (storage && typeof storage.getItem === 'function') {
                try {
                    raw = storage.getItem(STORAGE_KEY);
                } catch (_) {
                    raw = null;
                }
            }
            if (raw) {
                try {
                    const parsed = JSON.parse(raw);
                    if (parsed && typeof parsed === 'object') {
                        const isUpgrade = !!parsed.isUpgrade;
                        const fallback = isUpgrade && !parsed.confirmed
                            ? DEFAULT_UPGRADE_ENABLED
                            : DEFAULT_NEW_ENABLED;
                        return {
                            version: 1,
                            confirmed: !!parsed.confirmed,
                            isUpgrade,
                            enabled: normalizeEnabledMap(parsed.enabled, fallback),
                        };
                    }
                } catch (_) {
                    // fall through to re-initialize
                }
            }
            const isUpgrade = detectExistingInstall(storage);
            const initial = {
                version: 1,
                confirmed: false,
                isUpgrade,
                enabled: normalizeEnabledMap(null, isUpgrade ? DEFAULT_UPGRADE_ENABLED : DEFAULT_NEW_ENABLED),
            };
            if (storage && typeof storage.setItem === 'function') {
                try {
                    storage.setItem(STORAGE_KEY, JSON.stringify(initial));
                } catch (_) {
                    // ignore
                }
            }
            return initial;
        }

        function isEnabled(packId) {
            return !!state.enabled[packId];
        }

        function getEnabledMap() {
            return { ...state.enabled };
        }

        function isConfirmed() {
            return !!state.confirmed;
        }

        function isUpgrade() {
            return !!state.isUpgrade;
        }

        function applyPackVisibility(pack) {
            if (!documentRef) return;
            const enabled = isEnabled(pack.id);
            for (const id of pack.elementIds) {
                const el = documentRef.getElementById(id);
                if (el) el.hidden = !enabled;
            }
        }

        function invokeHook(packId, enabled) {
            const entry = hooks[packId];
            if (!entry || typeof entry !== 'object') return;
            const fn = enabled ? entry.onEnable : entry.onDisable;
            if (typeof fn === 'function') {
                try {
                    fn(enabled);
                } catch (error) {
                    logger.error(`Feature pack hook failed for ${packId}:`, error);
                }
            }
        }

        async function syncToBackend() {
            if (!fetchImpl) return false;
            try {
                const payload = { packs: getEnabledMap() };
                if (!state.confirmed) {
                    payload.confirmed = false;
                    payload.isUpgrade = !!state.isUpgrade;
                }
                const response = await fetchImpl('/feature-packs', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(payload),
                });
                return !!response.ok;
            } catch (error) {
                logger.warn('Failed to sync feature packs to backend:', error);
                return false;
            }
        }

        function applyAll({ sync = true, invokeHooks = true } = {}) {
            for (const pack of PACKS) {
                applyPackVisibility(pack);
                if (invokeHooks) {
                    invokeHook(pack.id, isEnabled(pack.id));
                }
            }
            if (sync) {
                void syncToBackend();
            }
        }

        function applyBackendPacks(packs) {
            if (!packs || typeof packs !== 'object') return false;
            const changedPacks = [];
            const nextEnabled = { ...state.enabled };
            for (const pack of PACKS) {
                if (typeof packs[pack.id] === 'boolean' && nextEnabled[pack.id] !== packs[pack.id]) {
                    nextEnabled[pack.id] = packs[pack.id];
                    changedPacks.push(pack);
                }
            }
            if (!changedPacks.length) return false;
            let confirmed = !!state.confirmed;
            if (!confirmed && storage && typeof storage.getItem === 'function') {
                try {
                    const raw = storage.getItem(STORAGE_KEY);
                    if (raw) {
                        const parsed = JSON.parse(raw);
                        if (parsed && parsed.confirmed) confirmed = true;
                    }
                } catch (_) {
                    // ignore storage read errors
                }
            }
            saveState({
                ...state,
                confirmed,
                enabled: nextEnabled,
            });
            for (const pack of changedPacks) {
                applyPackVisibility(pack);
                invokeHook(pack.id, isEnabled(pack.id));
            }
            return true;
        }

        function setEnabled(packId, nextValue, { sync = true } = {}) {
            const pack = PACKS.find((item) => item.id === packId);
            if (!pack) return false;
            const enabled = !!nextValue;
            if (state.enabled[packId] === enabled && state.confirmed) {
                return false;
            }
            const nextEnabled = { ...state.enabled, [packId]: enabled };
            saveState({
                ...state,
                confirmed: true,
                enabled: nextEnabled,
            });
            applyPackVisibility(pack);
            invokeHook(pack.id, enabled);
            if (sync) {
                void syncToBackend();
            }
            return true;
        }

        function confirmSelection(selectedMap, { sync = true } = {}) {
            const nextEnabled = {};
            for (const id of PACK_IDS) {
                nextEnabled[id] = !!(selectedMap && selectedMap[id]);
            }
            saveState({
                ...state,
                confirmed: true,
                enabled: nextEnabled,
            });
            applyAll({ sync, invokeHooks: true });
            return getEnabledMap();
        }

        function getPickerElements() {
            const overlay = elements.pickerOverlay
                || (documentRef && documentRef.getElementById('featurePackOverlay'));
            const dialog = elements.pickerDialog
                || (documentRef && documentRef.getElementById('featurePackDialog'));
            const title = elements.pickerTitle
                || (documentRef && documentRef.getElementById('featurePackTitle'));
            const hint = elements.pickerHint
                || (documentRef && documentRef.getElementById('featurePackHint'));
            const list = elements.pickerList
                || (documentRef && documentRef.getElementById('featurePackList'));
            const confirmButton = elements.pickerConfirmButton
                || (documentRef && documentRef.getElementById('featurePackConfirmButton'));
            const cancelButton = elements.pickerCancelButton
                || (documentRef && documentRef.getElementById('featurePackCancelButton'));
            return { overlay, dialog, title, hint, list, confirmButton, cancelButton };
        }

        function renderPickerCards() {
            const { title, hint, list, confirmButton, cancelButton } = getPickerElements();
            if (title) title.textContent = t('feature_packs_picker_title');
            if (hint) hint.textContent = t('feature_packs_picker_hint');
            if (confirmButton) confirmButton.textContent = t('feature_packs_picker_confirm');
            if (cancelButton) cancelButton.textContent = t('cancel');
            if (!list || !documentRef) return;

            list.innerHTML = '';
            for (const pack of PACKS) {
                const selected = !!pickerSelection[pack.id];
                const card = documentRef.createElement('label');
                card.className = 'feature-pack-card';
                if (selected) card.classList.add('is-selected');
                card.dataset.packId = pack.id;

                const checkbox = documentRef.createElement('input');
                checkbox.type = 'checkbox';
                checkbox.className = 'feature-pack-checkbox';
                checkbox.checked = selected;
                checkbox.value = pack.id;
                checkbox.addEventListener('change', () => {
                    pickerSelection[pack.id] = checkbox.checked;
                    card.classList.toggle('is-selected', checkbox.checked);
                });

                const content = documentRef.createElement('span');
                content.className = 'feature-pack-card-text';

                const nameEl = documentRef.createElement('span');
                nameEl.className = 'mode-card-title';
                nameEl.textContent = t(pack.nameKey);

                const descEl = documentRef.createElement('span');
                descEl.className = 'mode-card-desc';
                descEl.textContent = t(pack.descKey);

                content.appendChild(nameEl);
                content.appendChild(descEl);
                card.appendChild(checkbox);
                card.appendChild(content);
                list.appendChild(card);
            }
        }

        function closePicker(result) {
            if (pickerKeydownHandler && documentRef) {
                documentRef.removeEventListener('keydown', pickerKeydownHandler);
                pickerKeydownHandler = null;
            }
            const { overlay, dialog } = getPickerElements();
            if (overlay) overlay.hidden = true;
            if (dialog) dialog.hidden = true;
            pickerOpen = false;
            const toRestore = pickerPreviousFocus;
            pickerPreviousFocus = null;
            if (toRestore && toRestore.isConnected && !toRestore.disabled && typeof toRestore.focus === 'function') {
                toRestore.focus();
            }
            const resolve = pickerResolve;
            pickerResolve = null;
            if (typeof resolve === 'function') {
                resolve(result);
            }
        }

        /**
         * Show the picker. The first-run picker (no prior choice) must be
         * confirmed; `cancellable` (opened from the Settings button) adds a
         * Cancel that resolves null and changes nothing.
         */
        function openPicker({ cancellable = false } = {}) {
            const { overlay, dialog, confirmButton, cancelButton } = getPickerElements();
            if (!overlay || !dialog) {
                return Promise.resolve(getEnabledMap());
            }
            if (pickerOpen && pickerResolve) {
                return new Promise((resolve) => {
                    const prev = pickerResolve;
                    pickerResolve = (val) => {
                        prev(val);
                        resolve(val);
                    };
                });
            }
            pickerOpen = true;
            pickerPreviousFocus = documentRef ? documentRef.activeElement : null;
            if (state.confirmed) {
                pickerSelection = getEnabledMap();
            } else {
                pickerSelection = state.isUpgrade
                    ? normalizeEnabledMap(state.enabled, DEFAULT_UPGRADE_ENABLED)
                    : normalizeEnabledMap(null, DEFAULT_NEW_ENABLED);
            }
            renderPickerCards();
            overlay.hidden = false;
            dialog.hidden = false;

            const firstControl = dialog.querySelector('input:not(:disabled), button:not(:disabled)') || confirmButton;
            if (firstControl && typeof firstControl.focus === 'function') firstControl.focus();

            return new Promise((resolve) => {
                pickerResolve = resolve;
                if (documentRef) {
                    pickerKeydownHandler = (event) => {
                        if (event.key === 'Tab') {
                            const focusables = Array.from(dialog.querySelectorAll('input:not(:disabled), button:not(:disabled), a[href], [tabindex]:not([tabindex="-1"])'))
                                .filter((el) => !el.hidden && !(el.closest && el.closest('[hidden]')));
                            if (focusables.length) {
                                const first = focusables[0];
                                const last = focusables[focusables.length - 1];
                                const active = documentRef.activeElement;
                                if (event.shiftKey) {
                                    if (!dialog.contains(active) || active === first) {
                                        event.preventDefault();
                                        last.focus();
                                    }
                                } else if (!dialog.contains(active) || active === last) {
                                    event.preventDefault();
                                    first.focus();
                                }
                            }
                            return;
                        }
                        if (cancellable && event.key === 'Escape') {
                            event.preventDefault();
                            event.stopPropagation();
                            closePicker(null);
                        }
                    };
                    documentRef.addEventListener('keydown', pickerKeydownHandler);
                }
                if (confirmButton) {
                    confirmButton.onclick = () => {
                        const result = confirmSelection(pickerSelection);
                        closePicker(result);
                    };
                }
                if (cancelButton) {
                    cancelButton.hidden = !cancellable;
                    cancelButton.onclick = cancellable ? () => closePicker(null) : null;
                }
            });
        }

        function canAutoShowPicker() {
            const runtime = runtimeState();
            if (runtime.lockManualControls) return false;
            if (state.confirmed) return false;
            return true;
        }

        async function maybeShowStartupPicker() {
            if (!canAutoShowPicker()) return false;
            const runtime = runtimeState();
            if (runtime.relayAvailable) {
                const loggedIn = !!(runtime.backendLoggedIn || runtime.signedIn);
                const directMode = runtime.connectionMode === 'direct';
                if (!loggedIn && !directMode) {
                    return false;
                }
            }
            await openPicker();
            return true;
        }

        async function maybeShowAfterLogin() {
            if (!canAutoShowPicker()) return false;
            await openPicker();
            return true;
        }

        async function maybeShowOnModeEnter(mode) {
            if (!canAutoShowPicker()) return false;
            if (mode !== 'direct') return false;
            await openPicker();
            return true;
        }

        function applyI18n() {
            if (pickerOpen) {
                renderPickerCards();
            }
        }

        return {
            PACKS,
            PACK_IDS,
            STORAGE_KEY,
            applyAll,
            applyBackendPacks,
            applyI18n,
            confirmSelection,
            getEnabledMap,
            isConfirmed,
            isEnabled,
            isPickerOpen: () => pickerOpen,
            isUpgrade,
            maybeShowAfterLogin,
            maybeShowOnModeEnter,
            maybeShowStartupPicker,
            openPicker,
            setEnabled,
            syncToBackend,
        };
    }

    const api = {
        EXISTING_INSTALL_KEYS,
        PACKS,
        PACK_IDS,
        STORAGE_KEY,
        create,
        detectExistingInstall,
    };
    root.FeaturePacks = api;
    if (typeof module !== 'undefined') module.exports = api;
})(typeof window !== 'undefined' ? window : globalThis);
