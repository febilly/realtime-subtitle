(function (root) {
    'use strict';

    const STORAGE_KEY = 'speakSettings.v1';

    const SPEAK_LANGUAGES = [
        'zh', 'zh-Hant', 'en', 'ja', 'ko',
        'fr', 'de', 'es', 'ru', 'pt', 'it',
        'th', 'vi', 'id', 'ar', 'tr', 'nl', 'pl', 'uk',
    ];

    const DEFAULT_CONFIG = {
        enabled: false,
        asr_provider: 'qwen',
        mode: 'translate',
        microphone_device_id: '',
        source_language: 'auto',
        target_language: 'en',
        secondary_target_language: '',
        fallback_language: '',
        smart_target_primary: false,
        smart_target_secondary: false,
        show_original_in_chatbox: true,
        show_self_in_main: true,
        show_self_in_overlay: true,
        show_self_in_obs: false,
        send_partial_to_chatbox: true,
        follow_vrchat_mute: false,
        vad_enabled: true,
        vad_threshold: 0.5,
        vad_silence_duration: 0.8,
        tail_protection_ms: 200,
        formality: 'medium',
        hotwords_enabled: true,
        hotwords: '',
        remove_trailing_period: false,
        use_international_endpoint: false,
        effective_translation_backend: 'cloud',
    };

    function buildSpeakLanguageList(provider = 'qwen', providerLanguages = null) {
        const catalogApi = root.LanguageCatalog;
        if (catalogApi && typeof catalogApi.getSpeakLanguages === 'function') {
            return catalogApi.getSpeakLanguages(provider, providerLanguages);
        }
        if (catalogApi && typeof catalogApi.buildLanguageList === 'function') {
            return catalogApi.buildLanguageList(SPEAK_LANGUAGES);
        }
        return SPEAK_LANGUAGES.map((code) => ({ code, en: code.toUpperCase(), native: code.toUpperCase() }));
    }

    function create(options = {}) {
        const documentRef = options.document || root.document;
        const windowRef = options.window || root;
        const fetchImpl = options.fetch || (typeof root.fetch === 'function' ? root.fetch.bind(root) : null);
        const storage = options.storage || windowRef.localStorage;
        const t = typeof options.t === 'function' ? options.t : (key) => key;
        const ui = (options.settingsUI || root.SettingsUI).create({ document: documentRef, window: windowRef });
        const languageUI = options.languageUI || null;
        const button = options.button || null;
        const speakBar = options.speakBar || null;
        const isLocked = typeof options.isLocked === 'function' ? options.isLocked : () => false;
        const onOpenMoreSettings = typeof options.onOpenMoreSettings === 'function' ? options.onOpenMoreSettings : null;
        const onSpeakUpdate = typeof options.onSpeakUpdate === 'function' ? options.onSpeakUpdate : null;
        const onSpeakBillingState = typeof options.onSpeakBillingState === 'function' ? options.onSpeakBillingState : null;
        const onSpeakBillingExhausted = typeof options.onSpeakBillingExhausted === 'function' ? options.onSpeakBillingExhausted : null;
        const onStateChanged = typeof options.onStateChanged === 'function' ? options.onStateChanged : () => {};
        const onToast = typeof options.onToast === 'function' ? options.onToast : () => {};

        let vrchatEnabled = typeof options.isVrchatPackEnabled === 'function'
            ? !!options.isVrchatPackEnabled()
            : true;
        let config = loadStoredConfig();
        let status = {
            enabled: false,
            running: false,
            paused: false,
            state: 'idle',
            muted_by_vrchat: false,
            error: '',
            error_code: '',
        };
        let envStatus = {
            dashscope_env_present: false,
            llm_env_present: false,
            local_asr_ready: false,
            local_mt_ready: false,
        };
        let microphones = { available: true, default: null, devices: [] };
        let popover = null;
        let popoverPreviousFocus = null;
        let draft = null;
        let draftTouched = false;
        let activePickers = [];
        let busy = false;
        let optimisticEnabled = null;

        function loadStoredConfig() {
            try {
                const raw = storage && storage.getItem(STORAGE_KEY);
                if (raw) {
                    const parsed = JSON.parse(raw);
                    if (parsed && typeof parsed === 'object') {
                        return { ...DEFAULT_CONFIG, ...parsed, enabled: false };
                    }
                }
            } catch (_) {}
            return { ...DEFAULT_CONFIG };
        }

        function persistConfig(next) {
            try {
                if (!storage) return;
                // Offline mode overrides the engine for this run only.
                const saved = options.isOffline?.()
                    ? { ...next, asr_provider: loadStoredConfig().asr_provider } : next;
                storage.setItem(STORAGE_KEY, JSON.stringify(saved));
            } catch (_) {}
        }

        function node(tag, className, text) {
            const el = documentRef.createElement(tag);
            if (className) el.className = className;
            if (text !== undefined && text !== null) el.textContent = text;
            return el;
        }

        async function apiJson(url, init) {
            const resp = await fetchImpl(url, init);
            const data = await resp.json();
            if (!resp.ok || data.status === 'error') {
                throw new Error(data.message || `HTTP ${resp.status}`);
            }
            return data;
        }

        function applyFullState(data) {
            if (!data || typeof data !== 'object') return;
            if (data.config && typeof data.config === 'object') {
                config = { ...config, ...data.config };
                persistConfig(config);
            }
            if (data.status && typeof data.status === 'object') {
                status = { ...status, ...data.status };
            }
            if (data.env && typeof data.env === 'object') {
                envStatus = { ...envStatus, ...data.env };
            }
            updateButtonVisual();
            renderSpeakBar();
            if (popover) renderPopoverBody();
            onStateChanged({ config, status, env: envStatus });
        }

        async function fetchState() {
            if (!fetchImpl) return null;
            try {
                const data = await apiJson('/speak/config', { cache: 'no-store' });
                applyFullState(data);
                return data;
            } catch (_) {
                return null;
            }
        }

        async function pushPatch(patch) {
            if (!fetchImpl || isLocked()) return null;
            busy = true;
            if (patch && typeof patch.enabled === 'boolean' && patch.enabled !== !!config.enabled) {
                optimisticEnabled = patch.enabled;
                updateButtonVisual();
                renderSpeakBar();
            }
            if (popover) renderPopoverBody();
            try {
                const data = await apiJson('/speak/config', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(patch),
                });
                optimisticEnabled = null;
                applyFullState(data);
                return data;
            } catch (err) {
                optimisticEnabled = null;
                updateButtonVisual();
                renderSpeakBar();
                onToast(err.message || t('speak_update_failed'), 'error');
                return null;
            } finally {
                busy = false;
                if (popover) renderPopoverBody();
            }
        }

        async function toggleEnabled(nextEnabled) {
            const target = typeof nextEnabled === 'boolean' ? nextEnabled : !config.enabled;
            return pushPatch({ enabled: target });
        }

        function setVrchatPackEnabled(enabled) {
            vrchatEnabled = !!enabled;
            if (button) button.hidden = !vrchatEnabled;
            if (!vrchatEnabled && popover) hidePopover();
            updateButtonVisual();
            renderSpeakBar();
        }

        // ── Sidebar button visual state ──────────────────────────────

        function isTranslationEnabled() {
            if (typeof options.isTranslationDisabled === 'function' && options.isTranslationDisabled()) {
                return false;
            }
            return config.mode !== 'asr_only';
        }

        function popoverTitleKey() {
            return isTranslationEnabled() ? 'speak_popover_title' : 'speak_popover_title_asr';
        }

        function updateButtonVisual() {
            if (!button) return;
            button.hidden = !vrchatEnabled;
            const enabled = optimisticEnabled !== null ? optimisticEnabled : !!config.enabled;
            const state = optimisticEnabled === true ? 'connecting' : (status.state || 'idle');
            const isPaused = !!status.paused || state === 'paused';
            const isMuted = !!status.muted_by_vrchat || state === 'muted';
            button.classList.toggle('speak-active', enabled && state !== 'error');
            button.classList.toggle('speak-paused', enabled && isPaused && state !== 'error');
            button.classList.toggle('speak-speaking', enabled && state === 'speaking' && !isPaused);
            button.classList.toggle('speak-muted', enabled && isMuted && !isPaused);
            button.classList.toggle('speak-error', state === 'error' && !!status.error);
            button.setAttribute('aria-pressed', String(enabled));

            const translating = isTranslationEnabled();
            let titleKey = translating ? 'speak_button_off_translate' : 'speak_button_off';
            if (state === 'error' && status.error) {
                titleKey = translating ? 'speak_button_error_translate' : 'speak_button_error';
            } else if (enabled && isPaused) {
                titleKey = translating ? 'speak_button_paused_translate' : 'speak_button_paused';
            } else if (enabled && isMuted) {
                titleKey = translating ? 'speak_button_muted_translate' : 'speak_button_muted';
            } else if (enabled) {
                titleKey = translating ? 'speak_button_on_translate' : 'speak_button_on';
            }
            button.title = t(titleKey);
        }

        // ── Single-line bottom status bar ────────────────────────────

        function renderSpeakBar() {
            if (!speakBar) return;
            const enabled = optimisticEnabled !== null ? optimisticEnabled : !!config.enabled;
            const hasError = optimisticEnabled === null && status.state === 'error' && !!status.error;
            const visible = vrchatEnabled && (enabled || hasError);
            speakBar.hidden = !visible;
            if (!visible) {
                speakBar.classList.remove('is-speaking', 'is-listening', 'is-paused', 'is-muted', 'is-sending', 'is-error');
                const statusLabel = speakBar.querySelector('#speakBarStatusText');
                if (statusLabel) statusLabel.textContent = '';
                return;
            }

            const barState = optimisticEnabled === true ? 'connecting' : (status.state || 'idle');
            const isPaused = optimisticEnabled === null && (!!status.paused || barState === 'paused');
            const isMuted = optimisticEnabled === null && (!!status.muted_by_vrchat || barState === 'muted');
            speakBar.classList.toggle('is-speaking', !isPaused && barState === 'speaking');
            speakBar.classList.toggle('is-muted', !isPaused && isMuted);
            speakBar.classList.toggle('is-paused', isPaused);
            speakBar.classList.toggle('is-error', hasError);

            let detail = t('speak_status_listening');
            if (hasError) detail = t('speak_status_error_fmt', { error: status.error });
            else if (isPaused) detail = t('speak_status_paused');
            else if (isMuted) detail = t('speak_status_muted');
            else if (barState === 'connecting') detail = t('speak_status_connecting');
            else if (barState === 'speaking') detail = t('speak_status_speaking');

            const statusLabel = speakBar.querySelector('#speakBarStatusText');
            if (statusLabel) {
                statusLabel.textContent = hasError
                    ? detail
                    : `${t(popoverTitleKey())} · ${detail}`;
            }
        }

        // ── Symmetric Popover (Total switch + Mic + Language + Apply) ─

        function closePickers() {
            activePickers.forEach((p) => {
                if (p && typeof p.close === 'function') p.close();
            });
            activePickers = [];
            if (languageUI && typeof languageUI.closeSelectMenu === 'function') {
                languageUI.closeSelectMenu();
            }
        }

        function hidePopover() {
            if (busy) return false;
            closePickers();
            if (popover) popover.remove();
            popover = null;
            draft = null;
            draftTouched = false;
            documentRef.removeEventListener('mousedown', onOutsideClick, true);
            documentRef.removeEventListener('keydown', onEscapeKey, true);
            windowRef.removeEventListener('resize', positionPopover, true);
            if (button) button.setAttribute('aria-expanded', 'false');
            const toRestore = popoverPreviousFocus || button;
            popoverPreviousFocus = null;
            if (typeof ui.restoreFocus === 'function') ui.restoreFocus(toRestore);
            else if (button && typeof button.focus === 'function') button.focus();
            return true;
        }

        function onOutsideClick(event) {
            if (!popover) return;
            if (popover.contains(event.target)) return;
            if (button && button.contains(event.target)) return;
            if (speakBar && speakBar.contains(event.target)) return;
            if (event.target.closest && event.target.closest('.custom-select-menu')) return;
            hidePopover();
        }

        function onEscapeKey(event) {
            if (!popover) return;
            if (event.key === 'Tab') {
                if (documentRef.querySelector('.custom-select-menu:not([hidden])')) return;
                if (typeof ui.trapFocusInContainer === 'function') {
                    ui.trapFocusInContainer(popover, event);
                }
                return;
            }
            if (event.key === 'Escape') {
                event.preventDefault();
                event.stopPropagation();
                if (documentRef.querySelector('.custom-select-menu:not([hidden])')) closePickers();
                else hidePopover();
            }
        }

        function positionPopover() {
            if (!popover) return;
            ui.positionPopoverAtBaseline(popover, () => {}, { verticalRatio: 0.12, minTop: 12 });
        }

        function buildLangField(labelText, currentValue, { emptyLabel = null, specialOptions = null, onChange }) {
            const wrap = node('div', 'speak-field');
            wrap.appendChild(node('div', 'speak-field-label', labelText));
            const langList = buildSpeakLanguageList();
            let picker;
            if (languageUI && typeof languageUI.buildPicker === 'function') {
                picker = languageUI.buildPicker(
                    currentValue,
                    emptyLabel ? '' : 'ja',
                    {
                        customLanguages: langList,
                        emptyOption: emptyLabel ? { value: '', label: emptyLabel } : null,
                        specialOptions,
                    },
                );
                picker.addEventListener('change', () => onChange(picker.value));
            } else {
                const entries = [];
                if (Array.isArray(specialOptions)) {
                    specialOptions.forEach((opt) => entries.push({ value: opt.value, label: opt.label }));
                } else if (emptyLabel) {
                    entries.push({ value: '', label: emptyLabel });
                }
                langList.forEach((lang) => {
                    const text = lang.en && lang.native && lang.native !== lang.en
                        ? `${lang.en} - ${lang.native}`
                        : (lang.en || lang.native || lang.code);
                    entries.push({ value: lang.code, label: text });
                });
                picker = ui.buildCustomSelect(entries, {
                    value: currentValue || '',
                    onChange,
                });
                activePickers.push(picker);
            }
            wrap.appendChild(picker);
            return { wrap, picker };
        }

        function renderPopoverBody() {
            if (!popover || !draft) return;
            const active = documentRef.activeElement;
            let focusHint = null;
            if (active && popover.contains(active)) {
                if (active.id) focusHint = { type: 'id', id: active.id };
                else if (active.classList && active.classList.contains('custom-select-button')) focusHint = { type: 'micPicker' };
                else if (active.dataset && active.dataset.speakAction) focusHint = { type: 'action', action: active.dataset.speakAction };
            }
            closePickers();
            popover.replaceChildren();

            // Header: title + master switch (drafted, applied on Confirm)
            const title = t(popoverTitleKey());
            popover.setAttribute('aria-label', title);
            const header = node('div', 'popover-header-row');
            header.appendChild(node('h2', 'lang-popover-title', title));
            const masterToggle = ui.buildToggleSwitch({
                value: String(!!draft.enabled),
                onChange: (val) => {
                    draft.enabled = val === 'true';
                    draftTouched = true;
                },
            });
            masterToggle.id = 'speakMasterToggle';
            masterToggle.setAttribute('aria-label', t('speak_master_switch_label'));
            header.appendChild(masterToggle);
            popover.appendChild(header);

            if (onOpenMoreSettings) {
                const moreRow = node('div', 'popover-more-row');
                const moreBtn = node('button', 'link-button popover-more-button', t('popover_more_settings'));
                moreBtn.type = 'button';
                moreBtn.id = 'speakMoreSettingsButton';
                moreBtn.addEventListener('click', () => {
                    hidePopover();
                    onOpenMoreSettings('speak');
                });
                moreRow.appendChild(moreBtn);
                popover.appendChild(moreRow);
            }

            const scrollBody = node('div', 'popover-scroll-body');

            // Card 1: Microphone device
            const micCard = node('section', 'settings-card speak-popover-card');
            micCard.appendChild(node('div', 'speak-field-label', t('speak_mic_device_label')));
            const micEntries = [{
                value: '',
                label: microphones.default?.name
                    ? t('microphone_device_default', { name: microphones.default.name })
                    : t('microphone_device_default_unknown'),
            }, ...(microphones.devices || []).map((d) => ({ value: d.id, label: d.name }))];
            if (draft.microphone_device_id && !micEntries.some((e) => e.value === draft.microphone_device_id)) {
                micEntries.push({ value: draft.microphone_device_id, label: t('audio_device_missing') });
            }
            const micPicker = ui.buildCustomSelect(micEntries, {
                value: draft.microphone_device_id || '',
                onChange: (val) => { draft.microphone_device_id = val; draftTouched = true; },
                disabled: busy || !microphones.available,
            });
            activePickers.push(micPicker);
            micCard.appendChild(micPicker);
            scrollBody.appendChild(micCard);

            // Standalone translation mode picker for Gemini Speak (independent from Listen)
            const translating = isTranslationEnabled();
            if (config.asr_provider === 'gemini' && translating) {
                const modeCard = node('section', 'settings-card speak-popover-card');
                modeCard.appendChild(node('div', 'speak-field-label', t('translation_mode_setting')));
                const modeEntries = [
                    { value: 'fast', label: t('translation_mode_short_fast') },
                    { value: 'hybrid', label: t('translation_mode_short_hybrid') },
                    { value: 'accurate', label: t('translation_mode_short_accurate') },
                ];
                const modePicker = ui.buildCustomSelect(modeEntries, {
                    value: draft.gemini_translation_mode || config.gemini_translation_mode || 'fast',
                    onChange: (val) => {
                        draft.gemini_translation_mode = val;
                        draftTouched = true;
                    },
                    disabled: busy,
                });
                modePicker.id = 'speakGeminiTransModePopover';
                activePickers.push(modePicker);
                modeCard.appendChild(modePicker);
                scrollBody.appendChild(modeCard);
            }

            // Chatbox & VRChat mute quick toggles (also available in Settings)
            const showOriginalRow = node('label', 'settings-row popover-osc-row');
            if (!translating) {
                showOriginalRow.classList.add('is-mode-disabled');
                showOriginalRow.setAttribute('aria-disabled', 'true');
                showOriginalRow.title = t('disabled_reason_asr_only');
            }
            const showOriginalText = node('span', 'settings-row-text', t('settings_speak_show_original'));
            showOriginalText.id = 'speakShowOriginalPopoverLabel';
            const showOriginalToggle = ui.buildToggleSwitch({
                value: String(!!draft.show_original_in_chatbox),
                disabled: busy || !translating,
                onChange: (val) => {
                    draft.show_original_in_chatbox = val === 'true';
                    draftTouched = true;
                },
            });
            showOriginalToggle.id = 'speakShowOriginalPopoverToggle';
            showOriginalToggle.setAttribute('aria-labelledby', showOriginalText.id);
            showOriginalRow.append(showOriginalText, showOriginalToggle);
            scrollBody.appendChild(showOriginalRow);

            const followMuteRow = node('label', 'settings-row popover-osc-row');
            followMuteRow.title = t('settings_speak_follow_mute_tooltip');
            const followMuteText = node('span', 'settings-row-text');
            followMuteText.id = 'speakFollowMutePopoverLabel';
            const followMuteLabel = node('span', 'audio-tooltip-underline', t('settings_speak_follow_mute'));
            followMuteText.appendChild(followMuteLabel);
            const followMuteToggle = ui.buildToggleSwitch({
                value: String(!!draft.follow_vrchat_mute),
                disabled: busy,
                onChange: (val) => {
                    draft.follow_vrchat_mute = val === 'true';
                    draftTouched = true;
                },
            });
            followMuteToggle.id = 'speakFollowMutePopoverToggle';
            followMuteToggle.setAttribute('aria-labelledby', followMuteText.id);
            followMuteRow.append(followMuteText, followMuteToggle);
            scrollBody.appendChild(followMuteRow);

            popover.appendChild(scrollBody);

            // Sticky footer: Refresh / Cancel / Apply + More settings ->
            const stickyFooter = node('div', 'popover-sticky-footer');
            const actions = node('div', 'lang-popover-actions');
            const refreshBtn = node('button', 'secondary-button', t('audio_refresh_sources'));
            refreshBtn.type = 'button';
            refreshBtn.dataset.speakAction = 'refresh';
            refreshBtn.disabled = busy;
            refreshBtn.addEventListener('click', async () => {
                if (!fetchImpl) return;
                try {
                    const m = await apiJson('/microphones', { cache: 'no-store' });
                    if (m) microphones = m;
                } catch (_) {}
                renderPopoverBody();
            });
            const cancelBtn = node('button', 'secondary-button', t('cancel'));
            cancelBtn.type = 'button';
            cancelBtn.dataset.speakAction = 'cancel';
            cancelBtn.disabled = busy;
            cancelBtn.addEventListener('click', hidePopover);
            const applyBtn = node('button', 'primary-button', t('apply'));
            applyBtn.type = 'button';
            applyBtn.id = 'applySpeakSettings';
            applyBtn.disabled = busy;
            applyBtn.classList.toggle('is-busy', busy);
            if (busy) applyBtn.setAttribute('aria-busy', 'true');
            applyBtn.addEventListener('click', async () => {
                if (!draft || busy) return;
                const patch = {
                    enabled: !!draft.enabled,
                    microphone_device_id: draft.microphone_device_id,
                    follow_vrchat_mute: !!draft.follow_vrchat_mute,
                };
                if (isTranslationEnabled()) {
                    patch.show_original_in_chatbox = !!draft.show_original_in_chatbox;
                    if (config.asr_provider === 'gemini' && draft.gemini_translation_mode) {
                        patch.gemini_translation_mode = draft.gemini_translation_mode;
                    }
                }
                const res = await pushPatch(patch);
                if (res) hidePopover();
            });
            actions.append(refreshBtn, cancelBtn, applyBtn);
            stickyFooter.appendChild(actions);
            popover.appendChild(stickyFooter);

            if (focusHint) {
                let targetEl = null;
                if (focusHint.type === 'id') targetEl = popover.querySelector(`#${focusHint.id}`);
                else if (focusHint.type === 'micPicker') targetEl = popover.querySelector('.custom-select-button');
                else if (focusHint.type === 'action') targetEl = popover.querySelector(`[data-speak-action="${focusHint.action}"]`);
                if (targetEl && !targetEl.disabled) targetEl.focus();
            }
        }

        async function showPopover() {
            if (isLocked() || !vrchatEnabled) return false;
            if (popover) return hidePopover();
            popoverPreviousFocus = documentRef.activeElement;
            documentRef.querySelectorAll('.custom-tooltip.visible').forEach((el) => el.classList.remove('visible'));
            draftTouched = false;
            draft = {
                enabled: !!config.enabled,
                microphone_device_id: config.microphone_device_id || '',
                show_original_in_chatbox: !!config.show_original_in_chatbox,
                follow_vrchat_mute: !!config.follow_vrchat_mute,
                gemini_translation_mode: config.gemini_translation_mode || 'fast',
            };
            popover = node('div', 'lang-popover speak-popover popover-flex-dialog');
            popover.setAttribute('role', 'dialog');
            popover.setAttribute('aria-label', t(popoverTitleKey()));
            documentRef.body.appendChild(popover);
            renderPopoverBody();
            positionPopover();
            if (button) button.setAttribute('aria-expanded', 'true');
            documentRef.addEventListener('mousedown', onOutsideClick, true);
            documentRef.addEventListener('keydown', onEscapeKey, true);
            windowRef.addEventListener('resize', positionPopover, true);
            if (typeof ui.focusFirstInContainer === 'function') {
                ui.focusFirstInContainer(popover);
            }

            const [stateRes, micRes] = await Promise.allSettled([
                fetchState(),
                fetchImpl ? apiJson('/microphones', { cache: 'no-store' }) : Promise.resolve(null),
            ]);
            if (stateRes.status === 'fulfilled' && stateRes.value?.config && draft && !draftTouched) {
                const c = stateRes.value.config;
                draft = {
                    enabled: !!c.enabled,
                    microphone_device_id: c.microphone_device_id || '',
                    show_original_in_chatbox: c.show_original_in_chatbox !== undefined
                        ? !!c.show_original_in_chatbox
                        : !!config.show_original_in_chatbox,
                    follow_vrchat_mute: c.follow_vrchat_mute !== undefined
                        ? !!c.follow_vrchat_mute
                        : !!config.follow_vrchat_mute,
                    gemini_translation_mode: c.gemini_translation_mode || config.gemini_translation_mode || 'fast',
                };
            }
            if (micRes.status === 'fulfilled' && micRes.value) {
                microphones = micRes.value;
            }
            if (popover) {
                renderPopoverBody();
                positionPopover();
            }
            return true;
        }

        // ── WebSocket frame handler ──────────────────────────────────

        function handleWsFrame(frame) {
            if (!frame || typeof frame !== 'object') return false;
            if (frame.type === 'speak_config' && frame.config) {
                config = { ...config, ...frame.config };
                persistConfig(config);
                updateButtonVisual();
                renderSpeakBar();
                if (popover) renderPopoverBody();
                onStateChanged({ config, status, env: envStatus });
                return true;
            }
            if (frame.type === 'speak_status') {
                status = { ...status, ...frame };
                if (typeof frame.enabled === 'boolean') config.enabled = frame.enabled;
                updateButtonVisual();
                renderSpeakBar();
                // Live ASR status must not destroy an open picker or its draft.
                onStateChanged({ config, status, env: envStatus });
                return true;
            }
            if (frame.type === 'speak_level') {
                return true;
            }
            if (frame.type === 'speak_update') {
                if (onSpeakUpdate) onSpeakUpdate(frame);
                renderSpeakBar();
                return true;
            }
            if (frame.type === 'speak_billing_state') {
                if (onSpeakBillingState) onSpeakBillingState(frame);
                return true;
            }
            if (frame.type === 'speak_billing_exhausted') {
                if (onSpeakBillingExhausted) onSpeakBillingExhausted(frame);
                return true;
            }
            if (frame.type === 'speak_error') {
                status.state = 'error';
                status.error_code = frame.code || 'error';
                status.error = frame.message || '';
                updateButtonVisual();
                renderSpeakBar();
                if (popover) renderPopoverBody();
                if (frame.message) {
                    onToast(`${t('speak_error_prefix')}${frame.message}`, 'error');
                }
                return true;
            }
            return false;
        }

        function init() {
            if (button) {
                button.addEventListener('click', () => { void showPopover(); });
            }
            if (speakBar) {
                speakBar.addEventListener('click', () => { void showPopover(); });
            }
            windowRef.addEventListener('storage', (ev) => {
                if (ev.key === STORAGE_KEY) {
                    void fetchState();
                }
            });
            updateButtonVisual();
            renderSpeakBar();
        }

        return {
            init,
            fetchState,
            applyFullState,
            handleWsFrame,
            showPopover,
            hidePopover,
            toggleEnabled,
            pushPatch,
            setVrchatPackEnabled,
            getConfig: () => ({ ...config }),
            getStatus: () => ({ ...status }),
            getEnvStatus: () => ({ ...envStatus }),
            isOpen: () => !!popover,
        };
    }

    const api = { create, SPEAK_LANGUAGES, buildSpeakLanguageList };
    root.SpeakUI = api;
    if (typeof module !== 'undefined') module.exports = api;
})(typeof window !== 'undefined' ? window : globalThis);
