(function (root) {
    'use strict';

    const STORAGE_KEY = 'speakSettings.v1';
    const TIMELINE_KEY = 'showSelfInTimeline';
    const COLLAPSED_KEY = 'speakBarCollapsed';

    const SPEAK_LANGUAGES = Object.freeze([
        'ja', 'en', 'zh', 'zh-Hant', 'ko', 'fr', 'de', 'es', 'ru', 'pt', 'it', 'th', 'vi', 'id',
    ]);

    const SHORT_LANG_LABELS = Object.freeze({
        ja: 'JA',
        en: 'EN',
        zh: 'ZH',
        'zh-Hant': '繁',
        ko: 'KO',
        fr: 'FR',
        de: 'DE',
        es: 'ES',
        ru: 'RU',
        pt: 'PT',
        it: 'IT',
        th: 'TH',
        vi: 'VI',
        id: 'ID',
    });

    function create(options = {}) {
        const documentRef = options.document || root.document;
        const windowRef = options.window || root;
        const fetchImpl = options.fetch || (typeof root.fetch === 'function' ? root.fetch.bind(root) : null);
        const storage = options.storage || root.localStorage;
        const t = typeof options.t === 'function' ? options.t : (key) => key;
        const settingsUI = options.settingsUI || root.SettingsUI;
        const ui = settingsUI && typeof settingsUI.create === 'function'
            ? settingsUI.create({ document: documentRef, window: windowRef })
            : null;

        const button = options.button || null;
        const speakBar = options.speakBar || null;
        const subtitleContainer = options.subtitleContainer || null;
        const onOpenMoreSettings = typeof options.onOpenMoreSettings === 'function'
            ? options.onOpenMoreSettings
            : null;
        const onToast = typeof options.onToast === 'function' ? options.onToast : () => {};
        const isLocked = typeof options.isLocked === 'function' ? options.isLocked : () => false;
        const onStateChanged = typeof options.onStateChanged === 'function' ? options.onStateChanged : () => {};

        let config = {
            enabled: false,
            asr_provider: 'qwen',
            local_translation_model: 'local',
            mode: 'translate',
            microphone_device_id: '',
            source_language: 'auto',
            target_language: 'ja',
            secondary_target_language: '',
            fallback_language: 'en',
            smart_target_primary: false,
            smart_target_secondary: false,
            show_original_in_chatbox: false,
            send_partial_to_chatbox: true,
            follow_vrchat_mute: true,
            vad_enabled: true,
            vad_threshold: 0.5,
            vad_silence_duration: 0.8,
            tail_protection_ms: 200,
            formality: 'medium',
            hotwords: '',
            use_international_endpoint: false,
            quick_languages: ['ja', 'en', 'ko', 'zh'],
        };

        let status = {
            enabled: false,
            running: false,
            state: 'idle',
            muted_by_vrchat: false,
            mic_level: 0,
            last_speech_ts: null,
            error_code: '',
            error: '',
        };

        let envStatus = {
            dashscope_env_present: false,
            deepseek_env_present: false,
            local_asr_ready: false,
            local_mt_ready: false,
        };

        let latestUtterance = null;
        let microphones = { available: false, default: null, devices: [] };
        let popover = null;
        let pickers = [];
        let busy = false;
        let idleTimer = null;
        let collapsed = readBool(COLLAPSED_KEY, false);
        let showSelfInTimeline = readBool(TIMELINE_KEY, true);

        function readBool(key, fallback) {
            try {
                const raw = storage && storage.getItem(key);
                if (raw === null || raw === undefined) return fallback;
                return raw === 'true';
            } catch (_) {
                return fallback;
            }
        }

        function writeBool(key, val) {
            try {
                if (storage) storage.setItem(key, String(!!val));
            } catch (_) {}
        }

        function persistConfig(next) {
            try {
                if (!storage) return;
                const copy = { ...next };
                storage.setItem(STORAGE_KEY, JSON.stringify(copy));
            } catch (_) {}
        }

        function langLabel(code) {
            if (!code) return t('speak_lang_none');
            const key = `lang_${String(code).toLowerCase().replace(/-/g, '_')}`;
            const localized = t(key);
            if (localized && localized !== key) return localized;
            return SHORT_LANG_LABELS[code] || code.toUpperCase();
        }

        function shortLang(code) {
            return SHORT_LANG_LABELS[code] || String(code || '').toUpperCase();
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
            if (Array.isArray(data.recent) && data.recent.length > 0 && !latestUtterance) {
                latestUtterance = data.recent[data.recent.length - 1];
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
            try {
                const data = await apiJson('/speak/config', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(patch),
                });
                applyFullState(data);
                return data;
            } catch (err) {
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

        async function switchQuickLanguage(lang) {
            if (!fetchImpl || isLocked() || !lang) return;
            try {
                const data = await apiJson('/speak/target-language', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ target_language: lang }),
                });
                applyFullState(data);
            } catch (err) {
                onToast(err.message || t('speak_update_failed'), 'error');
            }
        }

        // ── Sidebar button visual state ──────────────────────────────

        function updateButtonVisual() {
            if (!button) return;
            const enabled = !!config.enabled;
            const state = status.state || 'idle';
            button.classList.toggle('speak-active', enabled && state !== 'error');
            button.classList.toggle('speak-speaking', enabled && state === 'speaking');
            button.classList.toggle('speak-muted', enabled && (status.muted_by_vrchat || state === 'muted'));
            button.classList.toggle('speak-error', state === 'error' && !!status.error);
            button.setAttribute('aria-pressed', String(enabled));

            let titleKey = 'speak_button_off';
            if (state === 'error' && status.error) titleKey = 'speak_button_error';
            else if (enabled && (status.muted_by_vrchat || state === 'muted')) titleKey = 'speak_button_muted';
            else if (enabled) titleKey = 'speak_button_on';
            button.title = t(titleKey);
        }

        // ── Bottom collapsible Speak bar ─────────────────────────────

        function formatIdleTimer() {
            if (!status.last_speech_ts) return '';
            const elapsed = Math.max(0, Math.floor(Date.now() / 1000 - status.last_speech_ts));
            const mins = String(Math.floor(elapsed / 60)).padStart(2, '0');
            const secs = String(elapsed % 60).padStart(2, '0');
            return `${mins}:${secs}`;
        }

        function ensureIdleTimer() {
            if (idleTimer !== null) return;
            idleTimer = windowRef.setInterval(() => {
                if (!speakBar || speakBar.hidden) return;
                const timerEl = speakBar.querySelector('.speak-bar-timer');
                if (timerEl) {
                    const txt = formatIdleTimer();
                    timerEl.textContent = txt;
                    timerEl.hidden = !txt;
                }
            }, 1000);
        }

        function updateMicMeter(level) {
            if (!speakBar || speakBar.hidden) return;
            const bars = speakBar.querySelectorAll('.speak-meter-bar');
            const clamped = Math.max(0, Math.min(1, Number(level) || 0));
            bars.forEach((bar, index) => {
                const threshold = (index + 1) * 0.18;
                const active = clamped >= threshold * 0.65;
                const heightPct = active
                    ? Math.min(100, Math.max(25, Math.round((clamped * 115) - index * 8)))
                    : 20;
                bar.style.height = `${heightPct}%`;
                bar.classList.toggle('active', active);
            });
        }

        function renderSpeakBar() {
            if (!speakBar) return;
            const visible = !!config.enabled || !!latestUtterance;
            speakBar.hidden = !visible;
            if (!visible) return;
            ensureIdleTimer();

            speakBar.classList.toggle('collapsed', collapsed);
            speakBar.classList.toggle('is-speaking', status.state === 'speaking');
            speakBar.classList.toggle('is-muted', !!status.muted_by_vrchat || status.state === 'muted');
            speakBar.classList.toggle('is-error', status.state === 'error' && !!status.error);

            let statusText = t('speak_status_idle');
            if (status.state === 'error' && status.error) statusText = status.error;
            else if (!config.enabled) statusText = t('speak_status_off');
            else if (status.muted_by_vrchat || status.state === 'muted') statusText = t('speak_status_muted');
            else if (status.state === 'connecting') statusText = t('speak_status_connecting');
            else if (status.state === 'speaking') statusText = t('speak_status_speaking');
            else statusText = t('speak_status_listening');

            const statusLabel = speakBar.querySelector('#speakBarStatusText');
            if (statusLabel) statusLabel.textContent = statusText;

            const timerEl = speakBar.querySelector('.speak-bar-timer');
            if (timerEl) {
                const txt = formatIdleTimer();
                timerEl.textContent = txt;
                timerEl.hidden = !txt;
            }

            const collapseBtn = speakBar.querySelector('#speakBarCollapseButton');
            if (collapseBtn) {
                collapseBtn.setAttribute('aria-expanded', String(!collapsed));
                collapseBtn.title = t(collapsed ? 'speak_bar_expand' : 'speak_bar_collapse');
            }

            const body = speakBar.querySelector('#speakBarBody');
            if (body) body.hidden = collapsed;

            const srcEl = speakBar.querySelector('#speakBarSource');
            const trEl = speakBar.querySelector('#speakBarTranslation');
            const badgeEl = speakBar.querySelector('#speakBarOscBadge');
            if (latestUtterance) {
                if (srcEl) {
                    srcEl.textContent = latestUtterance.source || '';
                    srcEl.hidden = !latestUtterance.source;
                }
                const trParts = [];
                if (latestUtterance.translation) trParts.push(latestUtterance.translation);
                if (latestUtterance.secondary_translation) trParts.push(latestUtterance.secondary_translation);
                if (trEl) {
                    trEl.textContent = trParts.join(' · ') || (config.mode === 'asr_only' ? '' : t('speak_bar_waiting_translation'));
                    trEl.classList.toggle('is-partial', !latestUtterance.is_final);
                    trEl.hidden = !trEl.textContent;
                }
                if (badgeEl) {
                    badgeEl.hidden = !latestUtterance.sent_to_osc && latestUtterance.is_final;
                    badgeEl.textContent = latestUtterance.is_final ? '✓' : '…';
                    badgeEl.classList.toggle('sent', !!latestUtterance.sent_to_osc && !!latestUtterance.is_final);
                }
            } else {
                if (srcEl) {
                    srcEl.textContent = t('speak_bar_placeholder');
                    srcEl.hidden = false;
                }
                if (trEl) {
                    trEl.textContent = '';
                    trEl.hidden = true;
                }
                if (badgeEl) badgeEl.hidden = true;
            }

            const langHost = speakBar.querySelector('#speakQuickLangs');
            if (langHost) {
                const langs = Array.isArray(config.quick_languages) && config.quick_languages.length
                    ? config.quick_languages
                    : ['ja', 'en', 'ko', 'zh'];
                langHost.replaceChildren();
                langs.forEach((code) => {
                    const chip = node('button', 'speak-lang-chip', shortLang(code));
                    chip.type = 'button';
                    chip.dataset.lang = code;
                    chip.title = langLabel(code);
                    const isActive = config.mode !== 'asr_only' && config.target_language === code;
                    chip.classList.toggle('active', isActive);
                    chip.setAttribute('aria-pressed', String(isActive));
                    chip.addEventListener('click', () => { void switchQuickLanguage(code); });
                    langHost.appendChild(chip);
                });
            }
        }

        // ── Inline self timeline bubble ──────────────────────────────

        function upsertSelfTimelineEntry(frame) {
            if (!subtitleContainer || !showSelfInTimeline || !frame || !frame.source) return;
            const emptyState = subtitleContainer.querySelector('.empty-state');
            if (emptyState) emptyState.remove();

            const uid = String(frame.utterance_id || '');
            let bubble = uid
                ? subtitleContainer.querySelector(`.speak-timeline-entry[data-utterance-id="${uid}"]`)
                : null;
            if (!bubble) {
                bubble = node('div', 'speak-timeline-entry');
                if (uid) bubble.dataset.utteranceId = uid;
                const inner = node('div', 'speak-timeline-bubble');
                const meta = node('div', 'speak-timeline-meta');
                meta.appendChild(node('span', 'speak-timeline-tag', t('speak_me_badge')));
                meta.appendChild(node('span', 'speak-timeline-osc'));
                const orig = node('div', 'speak-timeline-source');
                const trans = node('div', 'speak-timeline-translation');
                inner.append(meta, orig, trans);
                bubble.appendChild(inner);
                if (subtitleContainer.classList.contains('flow-down')) {
                    subtitleContainer.insertBefore(bubble, subtitleContainer.firstChild);
                } else {
                    subtitleContainer.appendChild(bubble);
                }
            }
            bubble.classList.toggle('is-final', !!frame.is_final);
            const origEl = bubble.querySelector('.speak-timeline-source');
            const transEl = bubble.querySelector('.speak-timeline-translation');
            const oscEl = bubble.querySelector('.speak-timeline-osc');
            if (origEl) origEl.textContent = frame.source || '';
            const trParts = [];
            if (frame.translation) trParts.push(frame.translation);
            if (frame.secondary_translation) trParts.push(frame.secondary_translation);
            if (transEl) {
                transEl.textContent = trParts.join('\n');
                transEl.hidden = trParts.length === 0;
            }
            if (oscEl) {
                oscEl.textContent = frame.sent_to_osc ? (frame.is_final ? 'OSC ✓' : 'OSC …') : '';
                oscEl.hidden = !frame.sent_to_osc;
            }
            if (!subtitleContainer.classList.contains('flow-down')) {
                subtitleContainer.scrollTop = subtitleContainer.scrollHeight;
            }
        }

        // ── 🎙 Microphone Popover (Yakutan Simple Mode) ──────────────

        function closePickers() {
            pickers.forEach((p) => { if (p && typeof p.close === 'function') p.close(); });
            pickers = [];
        }

        function hidePopover() {
            closePickers();
            if (popover) popover.remove();
            popover = null;
            documentRef.removeEventListener('mousedown', onOutsideClick, true);
            documentRef.removeEventListener('keydown', onEscapeKey, true);
            windowRef.removeEventListener('resize', positionPopover, true);
            if (button) {
                button.setAttribute('aria-expanded', 'false');
            }
            return true;
        }

        function onOutsideClick(event) {
            if (popover && !popover.contains(event.target)
                && (!button || !button.contains(event.target))
                && !event.target.closest('.custom-select-menu')) {
                hidePopover();
            }
        }

        function onEscapeKey(event) {
            if (event.key === 'Escape') {
                if (documentRef.querySelector('.custom-select-menu')) closePickers();
                else hidePopover();
            }
        }

        function positionPopover() {
            if (!popover || !ui) return;
            ui.positionPopoverAtBaseline(popover, () => {}, { verticalRatio: 0.14, minTop: 10 });
        }

        function buildEngineSummaryText() {
            if (config.asr_provider === 'local') {
                return config.local_translation_model === 'cloud'
                    ? t('speak_engine_local_cloud')
                    : t('speak_engine_local_local');
            }
            return t('speak_engine_qwen_deepseek');
        }

        function buildMissingEnvWarning() {
            if (config.asr_provider === 'qwen') {
                const missing = [];
                if (!envStatus.dashscope_env_present) missing.push('DASHSCOPE_API_KEY');
                if (config.mode !== 'asr_only' && !envStatus.deepseek_env_present) {
                    missing.push('DEEPSEEK_API_KEY');
                }
                if (missing.length) {
                    return t('speak_env_missing_hint', { vars: missing.join(', ') });
                }
            } else {
                if (!envStatus.local_asr_ready) return t('speak_local_asr_not_ready');
                if (config.mode !== 'asr_only' && config.local_translation_model === 'cloud' && !envStatus.deepseek_env_present) {
                    return t('speak_env_missing_hint', { vars: 'DEEPSEEK_API_KEY' });
                }
                if (config.mode !== 'asr_only' && config.local_translation_model === 'local' && !envStatus.local_mt_ready) {
                    return t('speak_local_mt_not_ready');
                }
            }
            return '';
        }

        function registerSelect(selectEl) {
            pickers.push(selectEl);
            return selectEl;
        }

        function renderPopoverBody() {
            if (!popover || !ui) return;
            closePickers();
            popover.replaceChildren();

            // Header with master ON/OFF toggle at top
            const header = node('div', 'popover-header-row');
            const titleGroup = node('div', 'speak-popover-title-group');
            titleGroup.appendChild(node('h2', 'lang-popover-title', t('speak_popover_title')));
            const engineChip = node('span', 'speak-engine-badge', buildEngineSummaryText());
            titleGroup.appendChild(engineChip);

            const masterToggle = ui.buildToggleSwitch({
                value: String(!!config.enabled),
                disabled: busy,
                onChange: (val) => { void toggleEnabled(val === 'true'); },
            });
            masterToggle.id = 'speakMasterToggle';
            masterToggle.setAttribute('aria-label', t('speak_popover_title'));
            header.append(titleGroup, masterToggle);
            popover.appendChild(header);

            const warning = buildMissingEnvWarning();
            if (warning) {
                popover.appendChild(node('p', 'field-hint speak-env-warning', warning));
            }
            if (status.state === 'error' && status.error) {
                popover.appendChild(node('p', 'field-hint audio-source-error', status.error));
            }

            // Card 1: Mic device + Mode
            const deviceCard = node('section', 'settings-card speak-popover-card');
            const micField = node('div', 'form-field speak-compact-field');
            micField.appendChild(node('span', 'speak-field-label', t('speak_mic_device_label')));
            const micEntries = [
                {
                    value: '',
                    label: microphones.default?.name
                        ? t('microphone_device_default', { name: microphones.default.name })
                        : t('microphone_device_default_unknown'),
                },
                ...(microphones.devices || []).map((d) => ({ value: d.id, label: d.name })),
            ];
            const micSelect = registerSelect(ui.buildCustomSelect(micEntries, {
                value: config.microphone_device_id || '',
                disabled: busy || !microphones.available,
                onChange: (val) => { void pushPatch({ microphone_device_id: val }); },
            }));
            micField.appendChild(micSelect);
            deviceCard.appendChild(micField);

            const modeSeg = node('div', 'segmented-control speak-mode-seg');
            for (const [m, key] of [['translate', 'speak_mode_translate'], ['asr_only', 'speak_mode_asr_only']]) {
                const btn = node('button', 'segmented-option', t(key));
                btn.type = 'button';
                btn.dataset.speakMode = m;
                btn.classList.toggle('selected', config.mode === m);
                btn.setAttribute('aria-pressed', String(config.mode === m));
                btn.disabled = busy;
                btn.addEventListener('click', () => {
                    if (config.mode !== m) void pushPatch({ mode: m });
                });
                modeSeg.appendChild(btn);
            }
            deviceCard.appendChild(modeSeg);
            popover.appendChild(deviceCard);

            // Card 2: Languages (Yakutan Simple Mode)
            if (config.mode !== 'asr_only') {
                const langCard = node('section', 'settings-card speak-popover-card');
                const langEntries = SPEAK_LANGUAGES.map((code) => ({ value: code, label: langLabel(code) }));
                const optionalEntries = [{ value: '', label: t('speak_lang_none') }, ...langEntries];

                const primaryField = node('div', 'form-field speak-compact-field');
                primaryField.appendChild(node('span', 'speak-field-label', t('speak_target_lang_label')));
                primaryField.appendChild(registerSelect(ui.buildCustomSelect(langEntries, {
                    value: config.target_language || 'ja',
                    disabled: busy,
                    onChange: (val) => { void pushPatch({ target_language: val }); },
                })));
                langCard.appendChild(primaryField);

                const dualRow = node('div', 'speak-two-col');

                const secField = node('div', 'form-field speak-compact-field');
                secField.appendChild(node('span', 'speak-field-label', t('speak_secondary_lang_label')));
                secField.appendChild(registerSelect(ui.buildCustomSelect(optionalEntries, {
                    value: config.secondary_target_language || '',
                    disabled: busy,
                    onChange: (val) => { void pushPatch({ secondary_target_language: val }); },
                })));

                const fbField = node('div', 'form-field speak-compact-field');
                fbField.appendChild(node('span', 'speak-field-label', t('speak_fallback_lang_label')));
                fbField.appendChild(registerSelect(ui.buildCustomSelect(optionalEntries, {
                    value: config.fallback_language || '',
                    disabled: busy,
                    onChange: (val) => { void pushPatch({ fallback_language: val }); },
                })));

                dualRow.append(secField, fbField);
                langCard.appendChild(dualRow);

                const smartRow = node('label', 'settings-row speak-smart-row');
                smartRow.appendChild(node('span', 'settings-row-text', t('speak_smart_target_label')));
                const smartToggle = ui.buildToggleSwitch({
                    value: String(!!config.smart_target_primary),
                    disabled: busy,
                    onChange: (val) => { void pushPatch({ smart_target_primary: val === 'true' }); },
                });
                smartRow.appendChild(smartToggle);
                langCard.appendChild(smartRow);

                popover.appendChild(langCard);
            }

            // Footer: "更多设置 →"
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
        }

        async function showPopover() {
            if (isLocked()) return false;
            if (popover) return hidePopover();
            documentRef.querySelectorAll('.custom-tooltip.visible').forEach((el) => el.classList.remove('visible'));
            popover = node('div', 'lang-popover speak-popover');
            popover.setAttribute('role', 'dialog');
            popover.setAttribute('aria-label', t('speak_popover_title'));
            documentRef.body.appendChild(popover);
            renderPopoverBody();
            positionPopover();
            if (button) button.setAttribute('aria-expanded', 'true');
            documentRef.addEventListener('mousedown', onOutsideClick, true);
            documentRef.addEventListener('keydown', onEscapeKey, true);
            windowRef.addEventListener('resize', positionPopover, true);

            const [stateRes, micRes] = await Promise.allSettled([
                fetchState(),
                fetchImpl ? apiJson('/microphones', { cache: 'no-store' }) : Promise.resolve(null),
            ]);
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
                if (popover) renderPopoverBody();
                onStateChanged({ config, status, env: envStatus });
                return true;
            }
            if (frame.type === 'speak_level') {
                status.mic_level = frame.level || 0;
                updateMicMeter(status.mic_level);
                return true;
            }
            if (frame.type === 'speak_update') {
                latestUtterance = frame;
                status.last_speech_ts = frame.timestamp || Date.now() / 1000;
                renderSpeakBar();
                upsertSelfTimelineEntry(frame);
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

        function setShowSelfInTimeline(val) {
            showSelfInTimeline = !!val;
            writeBool(TIMELINE_KEY, showSelfInTimeline);
        }

        function init() {
            if (button) {
                button.addEventListener('click', () => { void showPopover(); });
            }
            if (speakBar) {
                const collapseBtn = speakBar.querySelector('#speakBarCollapseButton');
                if (collapseBtn) {
                    collapseBtn.addEventListener('click', () => {
                        collapsed = !collapsed;
                        writeBool(COLLAPSED_KEY, collapsed);
                        renderSpeakBar();
                    });
                }
                const barSettingsBtn = speakBar.querySelector('#speakBarSettingsButton');
                if (barSettingsBtn) {
                    barSettingsBtn.addEventListener('click', () => { void showPopover(); });
                }
            }
            windowRef.addEventListener('storage', (ev) => {
                if (ev.key === TIMELINE_KEY) {
                    showSelfInTimeline = ev.newValue !== 'false';
                } else if (ev.key === STORAGE_KEY) {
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
            setShowSelfInTimeline,
            getConfig: () => ({ ...config }),
            getStatus: () => ({ ...status }),
            getEnvStatus: () => ({ ...envStatus }),
            isOpen: () => !!popover,
        };
    }

    const api = { create, SPEAK_LANGUAGES, SHORT_LANG_LABELS };
    root.SpeakUI = api;
    if (typeof module !== 'undefined') module.exports = api;
})(typeof window !== 'undefined' ? window : globalThis);
