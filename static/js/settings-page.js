(function () {
    'use strict';

    const $ = (id) => document.getElementById(id);
    const t = (key, vars) => (window.I18N && typeof window.I18N.t === 'function' ? window.I18N.t(key, vars) : key);

    const SPEAK_LANGS = [
        'zh', 'zh-Hant', 'en', 'ja', 'ko',
        'fr', 'de', 'es', 'ru', 'pt', 'it',
        'th', 'vi', 'id', 'ar', 'tr', 'nl', 'pl', 'uk',
    ];

    const SMART_VALUE = '__smart__';
    const BYOK_STORAGE_KEY = 'byokConfig.v1';
    const OBS_STORAGE_KEY = 'obsSettings.v1';
    const OBS_PREVIEW_VIRTUAL_WIDTH = 1200;
    const OBS_PREVIEW_VIRTUAL_HEIGHT = 224;
    const OBS_MAX_SENTENCES_SLIDER_MAX = 11;
    const USAGE_LIMIT_TEST_SECONDS = 15;
    const USAGE_LIMIT_MIN_MINUTES = 5;
    const USAGE_LIMIT_MAX_MINUTES = 600;
    const USAGE_MAX_SESSION_DEFAULT_SECONDS = 180 * 60;
    const USAGE_MAX_SAME_LANG_DEFAULT_SECONDS = 30 * 60;
    const USAGE_SLIDER_SUBSTEPS = 30;
    const FOCUS_TARGET_ELEMENT_IDS = {
        max_session: { card: 'listenMaxSessionDurationCard', input: 'listenMaxSessionDurationRange' },
        max_same_lang: { card: 'listenMaxSameLangDurationCard', input: 'listenMaxSameLangDurationRange' },
        local_translation_mode: { card: 'localTranslationModeField', input: 'localTranslationModeHost' },
        env_check_vrchat_running: { card: 'envCheckVrchatRunningTile', input: 'envCheckVrchatRunningToggle' },
        env_check_udp_port_conflict: { card: 'envCheckUdpPortConflictTile', input: 'envCheckUdpPortConflictToggle' },
        env_check_vrchat_osc: { card: 'envCheckVrchatOscTile', input: 'envCheckVrchatOscToggle' },
        env_check_accelerator: { card: 'envCheckAcceleratorTile', input: 'envCheckAcceleratorToggle' },
    };

    function buildUsageLimitNormalStops() {
        const stops = [USAGE_LIMIT_TEST_SECONDS];
        let m = USAGE_LIMIT_MIN_MINUTES;
        while (m <= USAGE_LIMIT_MAX_MINUTES) {
            stops.push(m * 60);
            if (m < 120) m += 5;
            else if (m < 240) m += 15;
            else m += 30;
        }
        stops.push(0);
        return stops;
    }

    const USAGE_LIMIT_NORMAL_STOPS = buildUsageLimitNormalStops();
    const USAGE_SLIDER_MAX_POS = (USAGE_LIMIT_NORMAL_STOPS.length - 1) * USAGE_SLIDER_SUBSTEPS;
    let isCtrlKeyHeld = false;

    function normalizeUsageLimitSeconds(value, fallback) {
        if (value === null || value === undefined || value === '') return fallback;
        const num = Number(value);
        if (!Number.isFinite(num) || num < 0) return fallback;
        if (num === 0) return 0;
        if (Math.round(num) === USAGE_LIMIT_TEST_SECONDS) return USAGE_LIMIT_TEST_SECONDS;
        const mins = Math.round(num / 60);
        return Math.max(USAGE_LIMIT_MIN_MINUTES, Math.min(USAGE_LIMIT_MAX_MINUTES, mins)) * 60;
    }

    function usageLimitSecondsToSliderPos(seconds) {
        if (seconds === 0) return USAGE_SLIDER_MAX_POS;
        if (seconds === USAGE_LIMIT_TEST_SECONDS) return 0;
        const m = Math.max(USAGE_LIMIT_MIN_MINUTES, Math.min(USAGE_LIMIT_MAX_MINUTES, Math.round(seconds / 60)));
        if (m <= 120) return 30 + (m - 5) * 6;
        if (m <= 240) return 720 + (m - 120) * 2;
        return 960 + (m - 240);
    }

    function sliderPosToUsageLimitSeconds(rawPos, { fine = false } = {}) {
        const pos = Math.max(0, Math.min(USAGE_SLIDER_MAX_POS, Number(rawPos)));
        if (!Number.isFinite(pos)) return USAGE_LIMIT_TEST_SECONDS;
        if (!fine) {
            const idx = Math.max(
                0,
                Math.min(USAGE_LIMIT_NORMAL_STOPS.length - 1, Math.round(pos / USAGE_SLIDER_SUBSTEPS)),
            );
            return USAGE_LIMIT_NORMAL_STOPS[idx];
        }
        if (pos < 15) return USAGE_LIMIT_TEST_SECONDS;
        if (pos >= USAGE_SLIDER_MAX_POS - 15) return 0;
        if (pos <= 720) {
            const m = Math.max(USAGE_LIMIT_MIN_MINUTES, Math.min(120, Math.round(5 + (pos - 30) / 6)));
            return m * 60;
        }
        if (pos <= 960) {
            const m = Math.max(120, Math.min(240, Math.round(120 + (pos - 720) / 2)));
            return m * 60;
        }
        const m = Math.max(240, Math.min(USAGE_LIMIT_MAX_MINUTES, Math.round(240 + (pos - 960))));
        return m * 60;
    }

    function stepUsageLimitSeconds(currentSeconds, delta, { fine = false } = {}) {
        const dir = delta >= 0 ? 1 : -1;
        if (fine) {
            if (currentSeconds === USAGE_LIMIT_TEST_SECONDS) {
                return dir > 0 ? USAGE_LIMIT_MIN_MINUTES * 60 : USAGE_LIMIT_TEST_SECONDS;
            }
            if (currentSeconds === 0) {
                return dir < 0 ? USAGE_LIMIT_MAX_MINUTES * 60 : 0;
            }
            const nextMin = Math.round(currentSeconds / 60) + dir;
            if (nextMin < USAGE_LIMIT_MIN_MINUTES) return USAGE_LIMIT_TEST_SECONDS;
            if (nextMin > USAGE_LIMIT_MAX_MINUTES) return 0;
            return nextMin * 60;
        }
        const curPos = usageLimitSecondsToSliderPos(currentSeconds);
        const exactIdx = USAGE_LIMIT_NORMAL_STOPS.indexOf(currentSeconds);
        if (exactIdx >= 0) {
            const nextIdx = Math.max(0, Math.min(USAGE_LIMIT_NORMAL_STOPS.length - 1, exactIdx + dir));
            return USAGE_LIMIT_NORMAL_STOPS[nextIdx];
        }
        const nextIdx = dir > 0
            ? Math.min(USAGE_LIMIT_NORMAL_STOPS.length - 1, Math.ceil(curPos / USAGE_SLIDER_SUBSTEPS))
            : Math.max(0, Math.floor(curPos / USAGE_SLIDER_SUBSTEPS));
        return USAGE_LIMIT_NORMAL_STOPS[nextIdx];
    }

    function formatUsageLimitLabel(seconds) {
        if (seconds === 0) return t('usage_protection_unlimited');
        if (seconds === USAGE_LIMIT_TEST_SECONDS) return t('usage_protection_test_seconds_value');
        return t('usage_protection_minutes_value', { value: Math.round(seconds / 60) });
    }

    function renderUsageLimitSlider(slider, output, mark, seconds, defaultSeconds) {
        if (!slider) return;
        const pos = usageLimitSecondsToSliderPos(seconds);
        const defaultPos = usageLimitSecondsToSliderPos(defaultSeconds);
        slider.min = '0';
        slider.max = String(USAGE_SLIDER_MAX_POS);
        slider.step = '1';
        slider.dataset.default = String(defaultPos);
        slider.value = String(pos);
        if (output) output.textContent = formatUsageLimitLabel(seconds);
        if (slider.parentElement) {
            const fill = USAGE_SLIDER_MAX_POS > 0 ? (pos / USAGE_SLIDER_MAX_POS) * 100 : 0;
            const defaultFrac = USAGE_SLIDER_MAX_POS > 0 ? defaultPos / USAGE_SLIDER_MAX_POS : 0;
            slider.parentElement.style.setProperty('--fill', `${fill}%`);
            slider.parentElement.style.setProperty('--default-frac', String(defaultFrac));
        }
        if (mark) {
            mark.classList.toggle('is-current', seconds === defaultSeconds);
        }
    }

    const SLEEP_IDLE_STOPS = Object.freeze([10, 15, 20, 30, 45, 60, 90, 120, 180, 300, 600, 0]);
    const LISTEN_SLEEP_DEFAULT_SECONDS = 30;
    const SPEAK_SLEEP_DEFAULT_SECONDS = 120;

    function normalizeSleepIdleSeconds(value, fallbackSeconds) {
        const num = Number(value);
        if (!Number.isFinite(num) || num < 0) return fallbackSeconds;
        const rounded = Math.round(num);
        if (rounded === 0) return 0;
        return Math.max(5, Math.min(600, rounded));
    }

    function sleepIdleSecondsToStopIndex(seconds) {
        if (seconds === 0) return SLEEP_IDLE_STOPS.length - 1;
        let bestIdx = 0;
        let bestDist = Infinity;
        for (let i = 0; i < SLEEP_IDLE_STOPS.length - 1; i += 1) {
            const dist = Math.abs(SLEEP_IDLE_STOPS[i] - seconds);
            if (dist < bestDist) {
                bestDist = dist;
                bestIdx = i;
            }
        }
        return bestIdx;
    }

    function formatSleepIdleLabel(seconds) {
        if (seconds === 0) return t('auto_sleep_disabled');
        if (seconds < 60 || seconds % 60 !== 0) {
            return t('auto_sleep_seconds_value', { value: seconds });
        }
        return t('auto_sleep_minutes_value', { value: Math.round(seconds / 60) });
    }

    function renderSleepIdleSlider(slider, output, mark, seconds, defaultSeconds) {
        if (!slider) return;
        const maxIdx = SLEEP_IDLE_STOPS.length - 1;
        const idx = sleepIdleSecondsToStopIndex(seconds);
        const defaultIdx = sleepIdleSecondsToStopIndex(defaultSeconds);
        slider.min = '0';
        slider.max = String(maxIdx);
        slider.step = '1';
        slider.dataset.default = String(defaultIdx);
        slider.value = String(idx);
        if (output) output.textContent = formatSleepIdleLabel(seconds);
        if (slider.parentElement) {
            const fill = maxIdx > 0 ? (idx / maxIdx) * 100 : 0;
            const defaultFrac = maxIdx > 0 ? defaultIdx / maxIdx : 0;
            slider.parentElement.style.setProperty('--fill', `${fill}%`);
            slider.parentElement.style.setProperty('--default-frac', String(defaultFrac));
        }
        if (mark) {
            mark.classList.toggle('is-current', seconds === defaultSeconds);
        }
    }

    function renderLinearRangeSlider(slider, output, mark, value, formatter) {
        if (!slider) return;
        const num = Number(value);
        const min = Number(slider.min);
        const max = Number(slider.max);
        const span = max - min;
        const def = Number(slider.dataset.default);
        const resolved = Number.isFinite(num) ? num : def;
        slider.value = String(resolved);
        if (output) output.textContent = formatter(resolved);
        if (slider.parentElement) {
            const fill = span > 0 ? ((resolved - min) / span) * 100 : 0;
            const defaultFrac = span > 0 ? (def - min) / span : 0;
            slider.parentElement.style.setProperty('--fill', `${fill}%`);
            slider.parentElement.style.setProperty('--default-frac', String(defaultFrac));
        }
        if (mark) {
            mark.classList.toggle('is-current', Math.abs(resolved - def) < 1e-6);
        }
    }

    const customTooltip = typeof CustomTooltip !== 'undefined'
        ? CustomTooltip.create({ document, window })
        : null;

    const state = {
        uiConfig: null,
        audioSource: null,
        outputs: { available: true, default: null, devices: [] },
        windows: { available: false, windows: [] },
        microphones: { available: true, default: null, devices: [] },
        speak: null,
        packs: { vrchat: true, learning: false, obs: false, transcript: false },
        oscEnabled: false,
        overlayOpen: false,
        overlayAvailable: false,
        vrOverlayOpen: false,
        vrOverlayAvailable: false,
        vrAttachMode: 'body',
        learning: null,
        byok: { overrides: {}, env: {}, ready: {} },
    };

    let baseline = null;
    let draft = null;
    let saving = false;
    let byokLoaded = false;
    let uiConfigLoaded = false;
    let listenTransModePicker = null;
    let localTransModePicker = null;
    let speakTransModePicker = null;
    let listenCustomizeExpanded = false;
    let speakCustomizeExpanded = false;
    let obsPreviewLoadedUrl = '';
    let obsPreviewObserver = null;
    let announcementsLoadedOnce = false;
    let fontDownloadFlow = null;
    let pendingFocusKey = '';
    let highlightClearTimer = null;

    const UI_LANG_STORAGE_KEY = (window.I18N && window.I18N.storageKey) || 'uiLanguage';
    const UI_LANG_FALLBACK_NAMES = {
        en: 'English',
        zh: '中文',
        ja: '日本語',
        ko: '한국어',
        ru: 'Русский',
        es: 'Español',
        pt: 'Português',
    };

    function normalizeUiLangPref(value) {
        if (window.I18N && typeof window.I18N.normalizePreferredLang === 'function') {
            return window.I18N.normalizePreferredLang(value);
        }
        const raw = String(value || '').trim().toLowerCase();
        return Object.prototype.hasOwnProperty.call(UI_LANG_FALLBACK_NAMES, raw) ? raw : 'auto';
    }

    function uiLangDisplayName(code) {
        const names = window.ContentI18n && window.ContentI18n.LANGUAGE_NAMES;
        return (names && names[code]) || UI_LANG_FALLBACK_NAMES[code] || code;
    }

    function loadStoredUiLang() {
        try {
            return normalizeUiLangPref(localStorage.getItem(UI_LANG_STORAGE_KEY));
        } catch (_) {
            return 'auto';
        }
    }

    const LOCAL_TRANS_MODE_KEY = (typeof TierPolicy !== 'undefined' && TierPolicy.LOCAL_TRANSLATION_MODE_KEY)
        ? TierPolicy.LOCAL_TRANSLATION_MODE_KEY
        : 'localTranslationUiMode';

    function loadStoredLocalTranslationMode(fallback = 'hybrid') {
        try {
            const val = localStorage.getItem(LOCAL_TRANS_MODE_KEY);
            if (['fast', 'hybrid', 'accurate', 'off'].includes(val)) return val;
        } catch (_) {}
        return fallback;
    }

    function saveStoredLocalTranslationMode(mode) {
        try {
            if (['fast', 'hybrid', 'accurate', 'off'].includes(mode)) {
                localStorage.setItem(LOCAL_TRANS_MODE_KEY, mode);
            }
        } catch (_) {}
    }

    function tierLabelForListen(provider) {
        const tier = typeof TierPolicy !== 'undefined'
            ? TierPolicy.tierForListenProvider(provider)
            : (provider === 'gemini' ? 'standard' : (isSelfHosted(provider) ? 'local' : 'premium'));
        return t('tier_' + tier);
    }

    function tierLabelForSpeak(provider) {
        const tier = typeof TierPolicy !== 'undefined'
            ? TierPolicy.tierForSpeakProvider(provider)
            : (provider === 'gemini' ? 'standard' : (isSelfHosted(provider) ? 'local' : 'premium'));
        return t('tier_' + tier);
    }

    function isCurrentListenCustomized() {
        if (!draft) return false;
        const provider = draft.listen.provider || 'soniox';
        const defaultModel = SettingsPolicy.defaultProviderModel(state.uiConfig?.provider_models, provider) || '';
        if (typeof TierPolicy !== 'undefined') {
            return TierPolicy.isListenCustomized({
                provider,
                translationMode: draft.listen.translation_mode,
                model: draft.listen.model || '',
                latestModel: defaultModel,
            });
        }
        return false;
    }

    function isCurrentSpeakCustomized() {
        if (!draft || draft.speak.asr_provider !== 'gemini') return false;
        const defaultModel = SettingsPolicy.defaultProviderModel(state.uiConfig?.provider_models, 'gemini') || '';
        const mode = draft.speak.gemini_translation_mode || 'fast';
        const model = draft.speak.gemini_model || '';
        if (mode !== 'fast') return true;
        if (model && defaultModel && model !== defaultModel) return true;
        return false;
    }

    function renderTierBadges() {
        if (!draft) return;
        const listenBadge = $('navListenTierBadge');
        if (listenBadge) {
            listenBadge.textContent = tierLabelForListen(draft.listen.provider);
            const custom = isCurrentListenCustomized();
            listenBadge.classList.toggle('is-customized', custom);
            listenBadge.title = custom ? t('tier_customized_badge') : '';
        }
        const speakBadge = $('navSpeakTierBadge');
        if (speakBadge) {
            speakBadge.textContent = tierLabelForSpeak(draft.speak.asr_provider);
            const speakCustom = isCurrentSpeakCustomized();
            speakBadge.classList.toggle('is-customized', speakCustom);
            speakBadge.title = speakCustom ? t('tier_customized_badge') : '';
        }
        renderTierBillingTags();
    }

    function isHostedMode() {
        return !!state.uiConfig?.relay_available && draft?.account?.mode === 'relay';
    }

    function renderTierBillingTags() {
        if (!draft) return;
        // BYOK (including builds with no relay server URL) has no hosted
        // pay-as-you-go/subscription plans, so hide those tags and keep only
        // the Local "Free" tag. Hosted mode keeps all tags unchanged.
        const hosted = isHostedMode();
        for (const id of ['listenTierTagPremium', 'listenTierTagStandard', 'speakTierTagPremium', 'speakTierTagStandard']) {
            const el = $(id);
            if (el) el.hidden = !hosted;
        }
        for (const id of ['listenTierTagLocal', 'speakTierTagLocal']) {
            const el = $(id);
            if (el) el.hidden = false;
        }
        const listenGeminiDesc = $('listenGeminiDesc');
        if (listenGeminiDesc) {
            listenGeminiDesc.textContent = t(hosted ? 'tier_listen_standard_desc' : 'tier_gemini_byok_desc');
        }
        const speakGeminiDesc = $('speakGeminiDesc');
        if (speakGeminiDesc) {
            speakGeminiDesc.textContent = t(hosted ? 'tier_speak_standard_desc' : 'tier_gemini_byok_desc');
        }
        renderEngineCostHints();
    }

    const DEFAULT_ENGINE_CREDITS_PER_MINUTE = { soniox: 60, qwen: 30, gemini: 15 };
    const QWEN_LLM_EXTRA_CREDITS_PER_MINUTE = 15;

    function getProviderBalanceSlice(provider) {
        const view = hostedBalance.currentBalanceView() || hostedBalance.getLastBalanceData();
        if (!view || typeof view !== 'object') return null;
        return view.provider_summaries?.[provider]
            || (provider === 'gemini' ? view.gemini_summary : null)
            || (view.provider === provider ? view : null);
    }

    function providerHasPeriodicQuota(slice, provider) {
        if (!slice || typeof TierPolicy === 'undefined' || typeof TierPolicy.resolveProviderQuotaSlice !== 'function') {
            return false;
        }
        return !!TierPolicy.resolveProviderQuotaSlice(slice, provider);
    }

    function providerCreditsPerMinute(slice, provider) {
        const serverPps = Number(slice?.price_per_second);
        const sttPerMinute = Number.isFinite(serverPps) && serverPps > 0
            ? Math.round(serverPps * 60 * 100) / 100
            : DEFAULT_ENGINE_CREDITS_PER_MINUTE[provider];
        const extra = provider === 'qwen' ? QWEN_LLM_EXTRA_CREDITS_PER_MINUTE : 0;
        return Math.round((sttPerMinute + extra) * 100) / 100;
    }

    function formatEngineCostHint(provider) {
        if (isSelfHosted(provider)) return t('engine_cost_local');
        const normalized = provider === 'gemini' ? 'gemini' : (provider === 'qwen' ? 'qwen' : 'soniox');
        const slice = getProviderBalanceSlice(normalized);
        const base = t(
            providerHasPeriodicQuota(slice, normalized) ? 'engine_cost_per_minute_after_quota' : 'engine_cost_per_minute',
            { credits: String(providerCreditsPerMinute(slice, normalized)) },
        );
        return normalized === 'qwen' ? `${t('engine_cost_qwen_prefix')}${base}` : base;
    }

    function renderEngineCostHintElement(el, provider) {
        if (!el) return;
        const show = isHostedMode() && !state.uiConfig?.offline_mode;
        el.hidden = !show;
        if (!show || !draft) return;
        if (!isSelfHosted(provider)) {
            el.textContent = formatEngineCostHint(provider);
            return;
        }
        el.replaceChildren();
        const template = t('engine_cost_local');
        const linkLabel = t('engine_cost_local_link');
        const parts = template.split('{link}');
        el.appendChild(document.createTextNode(parts[0] || ''));
        if (parts.length > 1) {
            const linkBtn = document.createElement('button');
            linkBtn.type = 'button';
            linkBtn.className = 'engine-cost-link';
            linkBtn.textContent = linkLabel;
            linkBtn.addEventListener('click', () => {
                selectSection('models', { focus: 'local_translation_mode' });
            });
            el.appendChild(linkBtn);
            el.appendChild(document.createTextNode(parts.slice(1).join('{link}')));
        }
    }

    function renderEngineCostHints() {
        renderEngineCostHintElement($('listenEngineCostHint'), draft?.listen.provider || 'soniox');
        renderEngineCostHintElement($('speakEngineCostHint'), draft?.speak.asr_provider || 'qwen');
    }

    function shouldShowAnnouncementsTab() {
        return isHostedMode() && !state.uiConfig?.offline_mode;
    }

    function renderAnnouncementsNav() {
        const show = shouldShowAnnouncementsTab();
        const navBtn = $('navAnnouncements');
        if (navBtn) navBtn.hidden = !show;
        if (!show && $('pageAnnouncements')?.classList.contains('active')) {
            selectSection('listen');
        }
        if (show) updateAnnouncementsUnreadDot();
    }

    const isSelfHosted = (value) => value === 'local' || value === 'remote';
    function deployment() {
        if (state.uiConfig?.offline_mode) return 'local';
        return draft?.listen?.local_config?.backend || settingsStore.loadProviderSettings().localConfig?.backend
            || (draft?.speak?.asr_provider === 'remote' ? 'remote' : 'local');
    }

    function renderDeploymentTag() {
        if (!draft) return;
        const listenActive = !draft.packs.vrchat || draft.listen.enabled;
        const used = (listenActive && draft.listen.provider === 'local')
            || (draft.packs.vrchat && draft.speak.enabled && isSelfHosted(draft.speak.asr_provider));
        const tag = $('deploymentTag');
        if (!tag) return;
        tag.textContent = t(used ? 'deployment_' + deployment() : 'deployment_idle');
        tag.classList.toggle('active', used);
    }

    const settingsStore = SettingsStore.create({
        storage: localStorage,
        getRelayServerUrl: () => state.uiConfig?.server_url || window.__INITIAL_UI_CONFIG__?.server_url || '',
    });
    const settingsUi = SettingsUI.create({ document, window, storage: localStorage });
    const localModelDialog = LocalModelDialog.create({
        document,
        fetch,
        t,
        showToast,
        showConfirm: (message) => Promise.resolve(window.confirm(message)),
        getSelectedModels: () => ({
            asr_model: draft?.listen?.local_config?.asr_model || null,
            translation_model: draft?.listen?.local_config?.translation_model || null,
        }),
        onSelectModels: ({ asr_model, translation_model, previousConfig } = {}) => {
            if (!draft) return;
            const baseLocal = baseline.listen.local_config
                || (previousConfig ? deepClone(previousConfig) : deepClone(localInference.getDraft().localConfig || {}));
            if (!baseline.listen.local_config && baseLocal) {
                baseline.listen.local_config = deepClone(baseLocal);
            }
            draft.listen.local_config = {
                ...(draft.listen.local_config || baseLocal || {}),
                ...(asr_model ? { asr_model } : {}),
                ...(translation_model ? { translation_model } : {}),
            };
            localInference.setSelectedModels({
                ...(asr_model ? { asr_model } : {}),
                ...(translation_model ? { translation_model } : {}),
            });
            renderListenLocalStatus();
            renderSpeakSection();
            syncDirtyState();
        },
        onModelsChanged: async ({ config, models, selectionChanged } = {}) => {
            if (config && (config.asr_model || config.translation_model)) {
                const settings = settingsStore.loadProviderSettings();
                settings.localConfig = {
                    ...settings.localConfig,
                    ...(config.asr_model ? { asr_model: config.asr_model } : {}),
                    ...(config.translation_model ? { translation_model: config.translation_model } : {}),
                };
                settingsStore.saveProviderSettings(settings);
                if (draft?.listen?.local_config) {
                    const asrPending = !selectionChanged
                        && draft.listen.local_config.asr_model
                        && baseline?.listen?.local_config?.asr_model
                        && draft.listen.local_config.asr_model !== baseline.listen.local_config.asr_model;
                    const mtPending = !selectionChanged
                        && draft.listen.local_config.translation_model
                        && baseline?.listen?.local_config?.translation_model
                        && draft.listen.local_config.translation_model !== baseline.listen.local_config.translation_model;
                    if (config.asr_model && !asrPending) {
                        draft.listen.local_config.asr_model = config.asr_model;
                    }
                    if (config.translation_model && !mtPending) {
                        draft.listen.local_config.translation_model = config.translation_model;
                    }
                }
            }
            if (models && state.speak?.env) {
                const asr = models.asr_selected || models.asr?.['qwen3-asr'];
                const mt = models.translation_selected || models.translation?.hymt2;
                if (asr) state.speak.env.local_asr_ready = !!asr.ready;
                if (mt) state.speak.env.local_mt_ready = !!mt.ready;
            }
            await loadLocalConfig();
            renderListenLocalStatus();
            renderSpeakSection();
        },
    });
    const localInference = SettingsPanel.create({
        document,
        fetch,
        t,
        buildCustomSelect: settingsUi.buildCustomSelect,
        loadProviderSettings: () => ({ ...settingsStore.loadProviderSettings(), providerOverride: 'local' }),
        getState: () => ({ offlineMode: !!state.uiConfig?.offline_mode }),
        actions: {
            openLocalModelManager: localModelDialog.openManager,
            onLocalDraftChange: () => {
                if (!draft) return;
                draft.listen.local_config = localInference.getDraft().localConfig;
                if (isSelfHosted(draft.speak.asr_provider)) draft.speak.asr_provider = deployment();
                renderListenLocalStatus();
                renderSpeakSection();
                syncDirtyState();
            },
            onRemoteStatusChange: () => {
                if (!draft) return;
                renderListenLocalStatus();
                renderSpeakSection();
            },
        },
        elements: Object.fromEntries([
            'localInferenceBackend', 'localNativeControls', 'localRemoteControls',
            'localRemoteServerUrl', 'localRemoteTimeoutSeconds', 'localRemoteStatus', 'localRemoteProbeButton',
            'localAsrName', 'localAsrStatus', 'localTranslationName', 'localTranslationStatus',
            'localAsrDevice', 'localEncoderDevice', 'localTranslationDevice', 'localManageModelsButton',
            'localVadSilenceDuration', 'localVadSilenceValue', 'localVadSilenceDefaultMark',
            'localMaxUpdateInterval', 'localMaxUpdateIntervalValue', 'localMaxUpdateIntervalDefaultMark',
        ].map((id) => [id, $(id)])),
    });
    const learningLanguages = LearningLanguages.create({ storage: localStorage, getUiLanguage: () => I18N.lang });
    const hostedBalance = HostedBalance.create({
        settingsOnly: true,
        balanceChannel: HostedBalance.openBalanceChannel(),
        t,
        getRuntimeState: () => ({
            connectionMode: state.uiConfig?.mode,
            hasToken: !!settingsStore.loadServerSettings().token,
            backendLoggedIn: !!state.uiConfig?.logged_in,
            translationProvider: state.uiConfig?.provider,
            systemHour12: typeof state.uiConfig?.system_hour12 === 'boolean'
                ? state.uiConfig.system_hour12
                : null,
        }),
        onAccountSectionChanged: () => hostedAccount.updateSection(),
        onAccountBalanceChanged: () => {
            hostedAccount.updateBalance();
            renderEngineCostHints();
        },
    });
    const hostedAccount = HostedAccount.create({
        t,
        getRuntimeState: () => ({
            backendLoggedIn: !!state.uiConfig?.logged_in,
            relayServerUrl: state.uiConfig?.server_url,
            creditsPurchaseUrl: state.uiConfig?.credits_purchase_url,
        }),
        loadServerSettings: settingsStore.loadServerSettings,
        saveServerSettings: settingsStore.saveServerSettings,
        balance: hostedBalance,
        actions: {
            showToast,
            setBackendLoggedIn: (value) => { if (state.uiConfig) state.uiConfig.logged_in = value; },
            openLogin: () => { void openHostedLogin(); },
        },
        elements: {
            serverHint: $('accountServerHint'),
            identityHint: $('accountIdentityHint'),
            purchaseHint: $('purchaseCreditsHint'),
            purchaseLink: $('purchaseCreditsLink'),
            firstBonusHint: $('firstRedeemBonusHint'),
            balanceHint: $('accountBalanceHint'),
            freePools: $('accountFreePools'),
            subscriptionPools: $('accountSubscriptionPools'),
            llmSubscriptionPools: $('accountLlmSubscriptionPools'),
            redeemButton: $('redeemButton'),
            redeemInput: $('redeemInput'),
            redeemPasteButton: $('redeemPasteButton'),
            reLoginButton: $('reLoginButton'),
            logoutButton: $('logoutButton'),
            copyInviteButton: $('copyInviteButton'),
            openUserWebButton: $('openUserWebButton'),
        },
    });
    const announcements = typeof SubtitleAnnouncements !== 'undefined'
        ? SubtitleAnnouncements.create({
            endpoint: '/account/announcements',
            getStorageKey: () => 'announcementReads:v1:' + (
                window.__INITIAL_UI_CONFIG__?.server_official_url
                || state.uiConfig?.server_official_url
                || state.uiConfig?.server_url
                || ''
            ),
        })
        : null;

    const langCatalog = typeof LanguageCatalog !== 'undefined' ? LanguageCatalog.create() : null;
    const speakLangList = langCatalog
        ? LanguageCatalog.buildLanguageList(SPEAK_LANGS)
        : SPEAK_LANGS.map((code) => ({ code, en: code.toUpperCase(), native: code.toUpperCase() }));

    const languageUi = (typeof LanguageUI !== 'undefined' && langCatalog)
        ? LanguageUI.create({
            document,
            window,
            storage: localStorage,
            t,
            catalog: langCatalog,
            getState: () => ({
                currentTranslationTargetLang: draft?.listen?.target_lang || state.uiConfig?.translation_target_lang || 'zh',
                defaultTranslationTargetLang: 'zh',
                backendTargetLang1: 'en',
                backendTargetLang2: 'ja',
                twoWaySupported: !!state.uiConfig?.capabilities?.two_way,
            }),
        })
        : null;

    function deepClone(obj) {
        return JSON.parse(JSON.stringify(obj));
    }

    function postHostMessage(msg) {
        try {
            const api = window.pywebview?.api;
            if (typeof api?.settings_message === 'function') {
                void api.settings_message(msg);
                return true;
            }
            if (window.chrome && window.chrome.webview && typeof window.chrome.webview.postMessage === 'function') {
                window.chrome.webview.postMessage(String(msg));
                return true;
            }
        } catch (_) {}
        return false;
    }

    function closeWindowNow() {
        postHostMessage('dirty:0');
        if (postHostMessage('close_now')) return;
        try { window.close(); } catch (_) {}
    }

    let toastTimer = null;
    function showToast(message, isError = false) {
        const el = $('settingsPageToast');
        if (!el || !message) return;
        el.textContent = message;
        el.classList.toggle('error', !!isError);
        el.hidden = false;
        if (toastTimer) clearTimeout(toastTimer);
        toastTimer = setTimeout(() => { el.hidden = true; }, isError ? 4500 : 2200);
    }

    // A save can overlap an automatic/manual recognition restart. The server
    // now waits for draining sessions, but if a very slow finalization still
    // yields a transient "please retry" response, retry a few times instead
    // of surfacing an error and leaving the user staring at the settings page.
    const TRANSIENT_RESTART_MESSAGE = /(?:still (?:stopping|shutting down)|start request was ignored|please retry)/i;
    const TRANSIENT_RESTART_RETRY_DELAYS_MS = [50, 100, 200];

    async function apiJson(url, init) {
        for (let attempt = 0; ; attempt += 1) {
            const resp = await fetch(url, init);
            const data = await resp.json().catch(() => ({}));
            if (!resp.ok || data.status === 'error') {
                const message = data.message || `HTTP ${resp.status}`;
                const transient = (resp.status === 409 || resp.status === 503)
                    && TRANSIENT_RESTART_MESSAGE.test(message);
                const delay = TRANSIENT_RESTART_RETRY_DELAYS_MS[attempt];
                if (transient && delay !== undefined) {
                    await new Promise((resolve) => setTimeout(resolve, delay));
                    continue;
                }
                throw new Error(message);
            }
            return data;
        }
    }

    async function openHostedLogin() {
        try {
            await apiJson('/settings/open-login', { method: 'POST' });
            discardChanges();
            closeWindowNow();
        } catch (error) {
            showToast(error.message, true);
        }
    }

    let fontDownloadFocusCleanup = null;
    let unsavedCloseFocusCleanup = null;
    let unsavedCloseOpenedAt = 0;
    let discardingOnClose = false;
    const UNSAVED_CLOSE_CONFIRM_DEBOUNCE_MS = 500;
    const enhancedNativeSelects = [];

    function enhanceAllNativeSelects() {
        if (!settingsUi || typeof settingsUi.enhanceNativeSelect !== 'function') return;
        document.querySelectorAll('select.select-input').forEach((sel) => {
            if (sel._customSelect) return;
            const handle = settingsUi.enhanceNativeSelect(sel);
            if (handle) enhancedNativeSelects.push(handle);
        });
    }

    function syncAllEnhancedSelects() {
        enhancedNativeSelects.forEach((handle) => {
            if (handle && typeof handle.sync === 'function') handle.sync();
        });
    }

    function closeAllEnhancedSelects(opts) {
        enhancedNativeSelects.forEach((handle) => {
            if (handle && typeof handle.close === 'function') handle.close(opts);
        });
    }

    function updateFontDownloadModal(mode, { error = '', progress = null } = {}) {
        const modal = $('fontDownloadModal');
        const wasHidden = !!(modal && modal.hidden);
        const title = $('fontDownloadTitle');
        const desc = $('fontDownloadDesc');
        const progressBox = $('fontDownloadProgress');
        const fill = $('fontDownloadProgressFill');
        const progressText = $('fontDownloadProgressText');
        const cancelBtn = $('fontDownloadCancelBtn');
        const confirmBtn = $('fontDownloadConfirmBtn');
        if (fontDownloadFlow) fontDownloadFlow.phase = mode;
        if (title) title.textContent = t('font_download_title');
        if (mode === 'prompt') {
            if (desc) {
                desc.hidden = false;
                desc.textContent = t('font_download_prompt');
            }
            if (progressBox) progressBox.hidden = true;
            if (cancelBtn) {
                cancelBtn.textContent = t('cancel');
                cancelBtn.disabled = false;
            }
            if (confirmBtn) {
                confirmBtn.hidden = false;
                confirmBtn.disabled = false;
                confirmBtn.textContent = t('local_dialog_download');
            }
        } else if (mode === 'downloading') {
            if (desc) desc.hidden = true;
            if (progressBox) progressBox.hidden = false;
            if (fill) fill.style.width = '0%';
            if (progressText) progressText.textContent = t('local_download_preparing');
            if (cancelBtn) {
                cancelBtn.textContent = t('local_dialog_cancel_download');
                cancelBtn.disabled = false;
            }
            if (confirmBtn) {
                confirmBtn.hidden = false;
                confirmBtn.disabled = true;
                confirmBtn.textContent = t('local_model_downloading');
            }
            if (progress) renderFontDownloadProgress(progress);
        } else if (mode === 'error') {
            if (desc) {
                desc.hidden = false;
                desc.textContent = t('local_dialog_failed', { error });
            }
            if (progressBox) progressBox.hidden = true;
            if (cancelBtn) {
                cancelBtn.textContent = t('cancel');
                cancelBtn.disabled = false;
            }
            if (confirmBtn) {
                confirmBtn.hidden = false;
                confirmBtn.disabled = false;
                confirmBtn.textContent = t('local_dialog_retry');
            }
        }
        if (modal) {
            modal.hidden = false;
            if (wasHidden && !fontDownloadFocusCleanup && window.SettingsUI && typeof window.SettingsUI.bindDialogFocus === 'function') {
                const preferred = (confirmBtn && !confirmBtn.disabled && !confirmBtn.hidden) ? confirmBtn : cancelBtn;
                fontDownloadFocusCleanup = window.SettingsUI.bindDialogFocus({
                    documentRef: document,
                    windowRef: window,
                    container: modal,
                    preferred,
                    capture: true,
                    onEscape: (event) => {
                        event.preventDefault();
                        event.stopPropagation();
                        if (typeof event.stopImmediatePropagation === 'function') event.stopImmediatePropagation();
                        if (cancelBtn && !cancelBtn.disabled) cancelBtn.click();
                    },
                });
            } else if (mode === 'downloading' && cancelBtn && !cancelBtn.disabled && document.activeElement === confirmBtn) {
                cancelBtn.focus();
            }
        }
    }

    function renderFontDownloadProgress(download) {
        const fill = $('fontDownloadProgressFill');
        const text = $('fontDownloadProgressText');
        const stage = String(download.stage || '');
        const done = Number(download.done) || 0;
        const total = Number(download.total) || 0;
        const pct = total > 0 ? Math.min(100, Math.round((done * 100) / total)) : 0;
        if (fill) fill.style.width = `${pct}%`;
        if (!text) return;
        if (stage === 'source-probe') {
            text.textContent = t('local_download_stage_source_probe');
        } else if (download.retrying) {
            text.textContent = t('local_download_retrying');
        } else if (total > 0) {
            const doneMb = (done / 1048576).toFixed(1);
            const totalMb = (total / 1048576).toFixed(1);
            text.textContent = `${doneMb} / ${totalMb} MB (${pct}%)`;
        } else {
            text.textContent = t('local_model_downloading');
        }
    }

    function finishFontDownloadPrompt(result) {
        const flow = fontDownloadFlow;
        if (!flow) return;
        fontDownloadFlow = null;
        const modal = $('fontDownloadModal');
        if (modal) modal.hidden = true;
        if (fontDownloadFocusCleanup) {
            const cleanup = fontDownloadFocusCleanup;
            fontDownloadFocusCleanup = null;
            cleanup();
        }
        flow.resolve(!!result);
    }

    function waitMs(ms) {
        return new Promise((resolve) => setTimeout(resolve, ms));
    }

    async function runFontDownloadFlow(flow) {
        let first = {};
        try {
            const startData = await apiJson('/subtitle-font/download', { method: 'POST' });
            first = startData.download || {};
        } catch (error) {
            const status = await apiJson('/subtitle-font/download/progress', { cache: 'no-store' }).catch(() => null);
            const progress = (status && status.download) || {};
            if (!progress.active && progress.stage !== 'done' && !progress.available) throw error;
            first = progress;
        }
        if (flow.cancelled || fontDownloadFlow !== flow) return;
        if (first.available || (!first.active && first.stage === 'done')) {
            finishFontDownloadPrompt(true);
            return;
        }
        updateFontDownloadModal('downloading', { progress: first });
        while (fontDownloadFlow === flow && !flow.cancelled) {
            const data = await apiJson('/subtitle-font/download/progress', { cache: 'no-store' });
            if (flow.cancelled || fontDownloadFlow !== flow) return;
            const download = data.download || {};
            if (download.available || (!download.active && download.stage === 'done')) {
                finishFontDownloadPrompt(true);
                return;
            }
            if (!download.active) {
                if (download.stage === 'cancelled') {
                    finishFontDownloadPrompt(false);
                    return;
                }
                updateFontDownloadModal('error', { error: download.error || 'download failed' });
                return;
            }
            renderFontDownloadProgress(download);
            await waitMs(400);
        }
    }

    function startFontDownloadFromPrompt() {
        const flow = fontDownloadFlow;
        if (!flow || flow.phase === 'downloading') return;
        flow.cancelled = false;
        updateFontDownloadModal('downloading');
        void runFontDownloadFlow(flow).catch((error) => {
            if (flow.cancelled || fontDownloadFlow !== flow) return;
            updateFontDownloadModal('error', { error: error.message || String(error) });
        });
    }

    async function confirmAndDownloadFont() {
        try {
            const status = await apiJson('/subtitle-font/download/progress', { cache: 'no-store' });
            if (status.download && status.download.available) return true;
        } catch (_) {}
        if (fontDownloadFlow) return false;
        if (!$('fontDownloadModal')) {
            if (!window.confirm(t('font_download_prompt'))) return false;
            try {
                await apiJson('/subtitle-font/download', { method: 'POST' });
            } catch (error) {
                showToast(t('local_dialog_failed', { error: error.message }), true);
                return false;
            }
            return new Promise((resolve) => {
                const flow = { resolve, cancelled: false, phase: 'downloading' };
                fontDownloadFlow = flow;
                void runFontDownloadFlow(flow).catch(() => finishFontDownloadPrompt(false));
            });
        }
        return new Promise((resolve) => {
            fontDownloadFlow = { resolve, cancelled: false, phase: 'prompt' };
            updateFontDownloadModal('prompt');
        });
    }

    function applyThemeVisual(theme) {
        const dark = theme !== 'light';
        document.documentElement.classList.toggle('light-theme', !dark);
        document.body.classList.toggle('dark-theme', dark);
        setSegActive('outputThemeSeg', theme || 'dark');
        postHostMessage(dark ? 'theme:dark' : 'theme:light');
    }

    function setSegActive(segId, value) {
        const seg = $(segId);
        if (!seg) return;
        seg.querySelectorAll('.seg-btn').forEach((btn) => {
            const active = btn.dataset.val === String(value);
            btn.classList.toggle('active', active);
            btn.setAttribute('aria-pressed', String(active));
        });
    }

    function setButtonDisabledState(btn, disabled, reason = '') {
        if (!btn) return;
        btn.classList.toggle('is-disabled', !!disabled);
        btn.setAttribute('aria-disabled', String(!!disabled));
        btn.title = disabled ? (reason || '') : '';
    }

    function setTileDisabledState(tileEl, inputEl, disabled, reason = '') {
        if (inputEl) inputEl.disabled = !!disabled;
        if (tileEl) {
            tileEl.classList.toggle('is-disabled', !!disabled);
            tileEl.title = disabled ? (reason || '') : '';
        }
    }

    function bindSeg(segId, onChange) {
        const seg = $(segId);
        if (!seg) return;
        seg.querySelectorAll('.seg-btn').forEach((btn) => {
            btn.addEventListener('click', () => {
                if (btn.disabled || btn.classList.contains('is-disabled') || btn.getAttribute('aria-disabled') === 'true') {
                    return;
                }
                const val = btn.dataset.val;
                setSegActive(segId, val);
                onChange(val);
            });
        });
        seg.addEventListener('keydown', (event) => {
            if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
            const buttons = Array.from(seg.querySelectorAll('.seg-btn')).filter((btn) => (
                !btn.hidden && !btn.disabled && !btn.classList.contains('is-disabled')
                && btn.getAttribute('aria-disabled') !== 'true'
            ));
            if (!buttons.length) return;
            const idx = buttons.indexOf(document.activeElement);
            if (idx < 0) return;
            event.preventDefault();
            let nextIdx = idx;
            if (event.key === 'ArrowRight') nextIdx = (idx + 1) % buttons.length;
            else if (event.key === 'ArrowLeft') nextIdx = (idx - 1 + buttons.length) % buttons.length;
            else if (event.key === 'Home') nextIdx = 0;
            else if (event.key === 'End') nextIdx = buttons.length - 1;
            buttons[nextIdx].focus();
        });
    }

    function populateSelect(selectEl, options, selectedValue) {
        if (!selectEl) return;
        selectEl.replaceChildren();
        options.forEach(({ value, label }) => {
            const opt = document.createElement('option');
            opt.value = value;
            opt.textContent = label;
            selectEl.appendChild(opt);
        });
        selectEl.value = selectedValue != null ? String(selectedValue) : '';
        if (selectEl._customSelect && typeof selectEl._customSelect.sync === 'function') {
            selectEl._customSelect.sync();
        }
    }

    const SVG_NS = 'http://www.w3.org/2000/svg';
    const STATUS_ICON_PATHS = {
        check: [['path', { d: 'M20 6 9 17l-5-5' }]],
        alert: [
            ['circle', { cx: '12', cy: '12', r: '9' }],
            ['line', { x1: '12', y1: '8', x2: '12', y2: '12' }],
            ['line', { x1: '12', y1: '16', x2: '12.01', y2: '16' }],
        ],
        minus: [
            ['circle', { cx: '12', cy: '12', r: '9' }],
            ['line', { x1: '8', y1: '12', x2: '16', y2: '12' }],
        ],
        server: [
            ['rect', { x: '2', y: '3', width: '20', height: '7', rx: '2' }],
            ['rect', { x: '2', y: '14', width: '20', height: '7', rx: '2' }],
            ['line', { x1: '6', y1: '6.5', x2: '6.01', y2: '6.5' }],
            ['line', { x1: '6', y1: '17.5', x2: '6.01', y2: '17.5' }],
        ],
    };

    function createStatusIconSvg(iconName) {
        const svg = document.createElementNS(SVG_NS, 'svg');
        svg.setAttribute('viewBox', '0 0 24 24');
        svg.setAttribute('class', 'env-pill-icon');
        svg.setAttribute('aria-hidden', 'true');
        const defs = STATUS_ICON_PATHS[iconName] || STATUS_ICON_PATHS.alert;
        for (const [tag, attrs] of defs) {
            const node = document.createElementNS(SVG_NS, tag);
            for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
            svg.appendChild(node);
        }
        return svg;
    }

    function createStatusPill(label, variant = 'ok', { icon = null, title = '' } = {}) {
        const pill = document.createElement('span');
        pill.className = `env-pill ${variant}`;
        if (title) pill.title = title;
        const resolvedIcon = icon || (variant === 'ok' ? 'check' : (variant === 'muted' ? 'minus' : 'alert'));
        pill.appendChild(createStatusIconSvg(resolvedIcon));
        const text = document.createElement('span');
        text.className = 'env-pill-label';
        text.textContent = label;
        pill.appendChild(text);
        return pill;
    }

    function resolveRemoteAsrHost() {
        const raw = String(draft?.listen?.local_config?.server_url || '').trim();
        if (raw) {
            try {
                const parsed = new URL(raw);
                if ((parsed.protocol === 'ws:' || parsed.protocol === 'wss:') && parsed.host) {
                    return parsed.host;
                }
            } catch (_) {}
            return '';
        }
        return state.speak?.env?.remote_asr_host || '';
    }

    function createStatusActionButton(label, onClick) {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'env-pill-action-btn';
        btn.textContent = label;
        btn.addEventListener('click', onClick);
        return btn;
    }

    function renderByokMissingStatus(banner, missingServices) {
        if (!banner) return;
        if (!Array.isArray(missingServices) || !missingServices.length) {
            banner.hidden = true;
            banner.replaceChildren();
            return;
        }
        banner.hidden = false;
        banner.replaceChildren();
        missingServices.forEach((service) => {
            banner.appendChild(createStatusPill(
                t('byok_key_missing_pill', { service }),
                'missing',
            ));
        });
        banner.appendChild(createStatusActionButton(
            t('status_goto_account'),
            () => selectSection('account'),
        ));
    }

    function renderListenLocalStatus() {
        const banner = $('listenLocalStatusBanner');
        if (!banner || !draft) return;
        if (draft.listen.provider === 'local') {
            renderModelStatus(banner, true, draft.listen.translation_mode === 'off');
            return;
        }
        // Missing-key hints ONLY appear in Own-key (BYOK) mode, never in Hosted mode.
        const isRelay = draft.account.mode === 'relay';
        const isOffline = !!state.uiConfig?.offline_mode;
        if (isRelay || isOffline || !byokLoaded || !uiConfigLoaded) {
            banner.hidden = true;
            banner.replaceChildren();
            return;
        }
        const ready = computeByokReady();
        const missing = [];
        if (draft.listen.provider === 'soniox' && !ready.soniox) missing.push('Soniox');
        if (draft.listen.provider === 'gemini' && !ready.gemini) missing.push('Gemini');
        if (['hybrid', 'accurate'].includes(draft.listen.translation_mode) && !ready.llm) {
            missing.push('LLM');
        }
        renderByokMissingStatus(banner, missing);
    }

    function renderModelStatus(banner, show, asrOnly = false) {
        if (!banner) return;
        banner.hidden = !show;
        if (!show) return;
        const env = state.speak?.env || {};
        const offline = state.uiConfig?.offline_mode && state.uiConfig.offline_models;
        const readiness = typeof localInference.getSelectedModelReadiness === 'function'
            ? localInference.getSelectedModelReadiness()
            : {};
        const asrPending = !!(
            draft?.listen?.local_config?.asr_model
            && baseline?.listen?.local_config?.asr_model
            && draft.listen.local_config.asr_model !== baseline.listen.local_config.asr_model
        );
        const mtPending = !!(
            draft?.listen?.local_config?.translation_model
            && baseline?.listen?.local_config?.translation_model
            && draft.listen.local_config.translation_model !== baseline.listen.local_config.translation_model
        );
        const asrReady = offline ? offline.asr : (asrPending ? (readiness.asrReady ?? env.local_asr_ready) : env.local_asr_ready);
        const mtReady = offline ? offline.translation : (mtPending ? (readiness.mtReady ?? env.local_mt_ready) : env.local_mt_ready);
        const isRemote = deployment() === 'remote';
        const remoteHost = resolveRemoteAsrHost();
        banner.replaceChildren();
        if (isRemote) {
            const remoteStatus = typeof localInference.getRemoteStatus === 'function'
                ? localInference.getRemoteStatus()
                : null;
            const probeFailed = !!(remoteStatus && remoteStatus.ready === false);
            const probeReady = !!(remoteStatus && remoteStatus.ready === true);
            const pillLabel = !remoteHost
                ? t('speak_remote_not_configured')
                : (probeFailed
                    ? `${t('local_inference_remote')} · ${remoteHost} (${t('status_not_ready')})`
                    : `${t('local_inference_remote')} · ${remoteHost}`);
            const pillVariant = !remoteHost || probeFailed ? 'missing' : (probeReady ? 'ok' : 'info');
            const pillIcon = !remoteHost || probeFailed ? 'alert' : 'server';
            banner.appendChild(createStatusPill(
                pillLabel,
                pillVariant,
                { icon: pillIcon, title: (probeFailed && remoteStatus.error) || remoteHost },
            ));
            if (!remoteHost || probeFailed) {
                banner.appendChild(createStatusActionButton(
                    t('status_goto_models'),
                    () => selectSection('models'),
                ));
            }
            return;
        }
        banner.appendChild(createStatusPill(
            `${t('local_asr_label')} · ${asrReady ? t('status_ready') : t('status_not_ready')}`,
            asrReady ? 'ok' : 'missing',
        ));
        let needsConfig = !asrReady;
        if (!asrOnly) {
            banner.appendChild(createStatusPill(
                `${t('local_translation_label')} · ${mtReady ? t('status_ready') : t('status_not_ready')}`,
                mtReady ? 'ok' : 'missing',
            ));
            if (!mtReady) needsConfig = true;
        }
        if (needsConfig) {
            banner.appendChild(createStatusActionButton(
                t('status_goto_models'),
                () => selectSection('models'),
            ));
        }
    }

    function computeByokReady() {
        const byok = draft?.byok || {};
        const env = state.byok?.env || {};
        const cfgEnv = state.uiConfig?.env_key_present || {};
        const speakEnv = state.speak?.env || {};
        const sonioxReady = !!(String(byok.soniox_api_key || '').trim() || env.soniox_api_key_present || cfgEnv.soniox);
        const geminiReady = !!(String(byok.gemini_api_key || '').trim() || env.gemini_api_key_present || cfgEnv.gemini);
        const dashscopeReady = !!(String(byok.dashscope_api_key || '').trim() || env.dashscope_api_key_present || speakEnv.dashscope_env_present);
        const llmHasKey = !!(String(byok.llm_api_key || '').trim() || env.llm_api_key_present);
        const llmHasUrl = !!(String(byok.llm_base_url || '').trim() || env.llm_base_url);
        const llmHasModel = !!(String(byok.llm_model || '').trim() || env.llm_model);
        const llmReady = !!((llmHasKey && llmHasUrl && llmHasModel) || speakEnv.llm_env_present);
        return {
            soniox: sonioxReady,
            gemini: geminiReady,
            dashscope: dashscopeReady,
            llm: llmReady,
        };
    }

    function formatSpeakLangName(code) {
        const match = speakLangList.find((l) => String(l.code).toLowerCase() === String(code || '').toLowerCase());
        if (!match) return String(code || '');
        if (match.en && match.native && match.en !== match.native) return `${match.en} - ${match.native}`;
        return match.en || match.native || match.code;
    }

    function mountStarredLangPicker(hostId, currentValue, {
        customLanguages = null,
        fallback = 'zh',
        emptyOption = null,
        specialOptions = null,
        onChange,
    }) {
        const host = $(hostId);
        if (!host) return null;
        const hadFocus = host.contains(document.activeElement);
        if (host.querySelector('.custom-select.open')) languageUi?.closeSelectMenu();
        host.replaceChildren();
        const prevLabel = host.previousElementSibling;
        const labelId = prevLabel && prevLabel.id ? prevLabel.id : '';
        if (languageUi && typeof languageUi.buildPicker === 'function') {
            const picker = languageUi.buildPicker(currentValue, fallback, {
                customLanguages,
                emptyOption,
                specialOptions,
            });
            const trigger = picker.querySelector('.custom-select-button');
            if (trigger && labelId) trigger.setAttribute('aria-labelledby', labelId);
            picker.addEventListener('change', () => onChange(picker.value));
            host.appendChild(picker);
            if (hadFocus && trigger && !trigger.disabled) {
                try { trigger.focus({ preventScroll: true }); } catch (_) { trigger.focus(); }
            }
            return picker;
        }
        const sel = document.createElement('select');
        sel.className = 'select-input';
        const list = customLanguages || speakLangList;
        const opts = [];
        if (Array.isArray(specialOptions)) {
            specialOptions.forEach((opt) => opts.push({ value: opt.value, label: opt.label }));
        } else if (emptyOption) {
            opts.push(emptyOption);
        }
        list.forEach((l) => opts.push({ value: l.code, label: l.en && l.native && l.native !== l.en ? `${l.en} - ${l.native}` : (l.en || l.native || l.code) }));
        populateSelect(sel, opts, currentValue);
        sel.addEventListener('change', (e) => onChange(e.target.value));
        host.appendChild(sel);
        if (hadFocus) sel.focus();
        return sel;
    }

    // ── Baseline / Draft / Dirty tracking ────────────────────────────

    function loadStoredByok() {
        try {
            const raw = localStorage.getItem(BYOK_STORAGE_KEY);
            if (raw) {
                const parsed = JSON.parse(raw);
                if (parsed && typeof parsed === 'object') return parsed;
            }
        } catch (_) {}
        return {};
    }

    function loadObsSettingsFromStorage() {
        const fallback = state.uiConfig?.obs_settings || (typeof ObsSettings !== 'undefined' ? ObsSettings.DEFAULT_SETTINGS : {});
        try {
            const raw = localStorage.getItem(OBS_STORAGE_KEY);
            if (raw) {
                const parsed = JSON.parse(raw);
                if (parsed && typeof parsed === 'object' && typeof ObsSettings !== 'undefined') {
                    return ObsSettings.normalizeSettings(parsed);
                }
            }
        } catch (_) {}
        return typeof ObsSettings !== 'undefined' ? ObsSettings.normalizeSettings(fallback) : { ...fallback };
    }

    function normalizeWindowRef(winObj) {
        if (!winObj || typeof winObj !== 'object') return null;
        return {
            pid: winObj.pid ?? null,
            hwnd: winObj.hwnd ?? null,
            created: winObj.created ?? null,
            executable: winObj.executable || '',
            title: winObj.title || '',
        };
    }

    function captureDraft(data) {
        const audio = data?.settings || {};
        return {
            input: audio.microphone_enabled ? (audio.desktop_enabled ? 'mix' : 'microphone')
                : (data?.source === 'microphone' || data?.source === 'mix' ? data.source : 'system'),
            desktop_mode: audio.desktop_mode === 'window' ? 'window' : 'output',
            output_device_id: audio.output_device_id || '',
            microphone_device_id: audio.microphone_device_id || '',
            window: normalizeWindowRef(audio.window),
            remember: !!audio.remember,
        };
    }

    function captureSettings(snapshot) {
        const { listen, packs } = snapshot;
        const input = packs.vrchat ? 'system' : listen.input;
        return {
            ...state.audioSource?.settings,
            desktop_enabled: input !== 'microphone',
            microphone_enabled: input !== 'system',
            desktop_mode: listen.desktop_mode,
            output_device_id: listen.output_device_id,
            microphone_device_id: listen.microphone_device_id,
            window: listen.window,
            remember: listen.remember,
        };
    }

    function resolveInitialAccountMode(cfg) {
        if (cfg && cfg.mode === 'relay') return 'relay';
        if (cfg && cfg.relay_available && !cfg.offline_mode) {
            const savedServer = settingsStore.loadServerSettings();
            if (savedServer && savedServer.mode === 'relay') {
                return 'relay';
            }
        }
        return (cfg && cfg.mode) || 'direct';
    }

    function buildSnapshotFromState() {
        const cfg = state.uiConfig || {};
        const provider = cfg.provider || 'soniox';
        const modelInfo = (cfg.provider_models || {})[provider];
        const modelOptions = modelInfo && Array.isArray(modelInfo.options) ? modelInfo.options : [];
        const currentModel = modelOptions.length > 0
            ? (modelInfo.current || SettingsPolicy.defaultProviderModel(cfg.provider_models, provider) || modelOptions[0].id)
            : '';
        const sp = state.speak?.config || {};
        const savedProvider = settingsStore.loadProviderSettings();
        const savedByok = loadStoredByok();
        const serverByok = state.byok?.overrides || {};

        return {
            byok: {
                soniox_api_key: savedProvider.keys?.soniox || serverByok.soniox_api_key || '',
                soniox_region: SettingsPolicy.normalizeSonioxRegion(
                    savedProvider.sonioxRegion || serverByok.soniox_region || cfg.soniox_region,
                ) || 'us',
                gemini_api_key: savedProvider.keys?.gemini || serverByok.gemini_api_key || '',
                dashscope_api_key: savedByok.dashscope_api_key ?? serverByok.dashscope_api_key ?? '',
                dashscope_ws_url: savedByok.dashscope_ws_url ?? serverByok.dashscope_ws_url ?? '',
                dashscope_model: savedByok.dashscope_model ?? serverByok.dashscope_model ?? '',
                llm_api_key: savedByok.llm_api_key ?? serverByok.llm_api_key ?? '',
                llm_base_url: savedByok.llm_base_url ?? serverByok.llm_base_url ?? '',
                llm_model: savedByok.llm_model ?? serverByok.llm_model ?? '',
                llm_prompt_suffix: savedByok.llm_prompt_suffix ?? serverByok.llm_prompt_suffix ?? '',
                llm_temperature: savedByok.llm_temperature ?? serverByok.llm_temperature ?? '',
                llm_extra_headers: savedByok.llm_extra_headers ?? serverByok.llm_extra_headers ?? '',
                llm_extra_json: savedByok.llm_extra_json ?? serverByok.llm_extra_json ?? '',
            },
            listen: {
                enabled: cfg.listen_enabled !== false,
                ...captureDraft(state.audioSource),
                provider,
                model: currentModel,
                local_config: baseline?.listen.local_config || null,
                lang_mode: (() => {
                    const raw = ['none', 'one_way', 'two_way'].includes(cfg.translation_mode)
                        ? cfg.translation_mode
                        : 'one_way';
                    return (provider === 'gemini' && raw === 'two_way') ? 'one_way' : raw;
                })(),
                target_lang: cfg.translation_target_lang || 'zh',
                target_lang_1: cfg.target_lang_1 || 'en',
                target_lang_2: cfg.target_lang_2 || 'zh',
                translation_mode: ['fast', 'hybrid', 'accurate', 'off'].includes(cfg.translation_ui_mode)
                    ? cfg.translation_ui_mode
                    : (provider === 'gemini' ? 'fast' : 'hybrid'),
                local_translation_mode: provider === 'local'
                    ? (['fast', 'hybrid', 'accurate', 'off'].includes(cfg.translation_ui_mode) ? cfg.translation_ui_mode : 'hybrid')
                    : (['fast', 'hybrid', 'accurate', 'off'].includes(sp.local_translation_mode)
                        ? sp.local_translation_mode
                        : loadStoredLocalTranslationMode('hybrid')),
                speaker_labels: !cfg.hide_speaker_labels,
                flow_dir: localStorage.getItem('subtitleFlowDirection') === 'down' ? 'down' : 'up',
                osc_enabled: !!state.oscEnabled,
                segment_mode: cfg.segment_mode || 'punctuation',
                interrupt_repair: !!cfg.interrupt_repair_enabled,
                sleep_on_silence: !!cfg.sleep_on_silence_enabled,
                sleep_idle_seconds: cfg.sleep_on_silence_enabled
                    ? normalizeSleepIdleSeconds(cfg.sleep_idle_seconds, LISTEN_SLEEP_DEFAULT_SECONDS)
                    : 0,
                auto_restart: localStorage.getItem('autoRestartEnabled') !== 'false',
                max_session_seconds: normalizeUsageLimitSeconds(
                    cfg.soniox_max_session_seconds ?? (
                        cfg.soniox_max_session_minutes !== undefined ? Number(cfg.soniox_max_session_minutes) * 60 : undefined
                    ),
                    USAGE_MAX_SESSION_DEFAULT_SECONDS,
                ),
                max_same_lang_seconds: normalizeUsageLimitSeconds(
                    cfg.soniox_max_same_lang_seconds ?? (
                        cfg.soniox_max_same_lang_minutes !== undefined ? Number(cfg.soniox_max_same_lang_minutes) * 60 : undefined
                    ),
                    USAGE_MAX_SAME_LANG_DEFAULT_SECONDS,
                ),
            },
            speak: {
                enabled: !!sp.enabled,
                microphone_device_id: sp.microphone_device_id || '',
                asr_provider: cfg.offline_mode ? 'local' : (sp.asr_provider || 'qwen'),
                mode: sp.mode || 'translate',
                source_language: sp.source_language || 'auto',
                target_language: sp.target_language || 'en',
                fallback_language: sp.fallback_language || '',
                secondary_target_language: sp.secondary_target_language || '',
                smart_target_primary: !!sp.smart_target_primary,
                smart_target_secondary: !!sp.smart_target_secondary,
                show_self_in_main: sp.show_self_in_main !== false,
                show_self_in_overlay: sp.show_self_in_overlay !== false,
                show_self_in_obs: !!sp.show_self_in_obs,
                show_original_in_chatbox: sp.show_original_in_chatbox !== false,
                follow_vrchat_mute: !!sp.follow_vrchat_mute,
                vad_enabled: sp.vad_enabled !== false,
                vad_threshold: Number(sp.vad_threshold ?? 0.5),
                vad_silence_duration: Number(sp.vad_silence_duration ?? 0.8),
                tail_protection_ms: Number(sp.tail_protection_ms ?? 200),
                formality: sp.formality || 'medium',
                use_international_endpoint: !!sp.use_international_endpoint,
                hotwords_enabled: sp.hotwords_enabled !== false,
                hotwords: sp.hotwords || '',
                remove_trailing_period: !!sp.remove_trailing_period,
                gemini_translation_mode: ['fast', 'hybrid', 'accurate'].includes(sp.gemini_translation_mode)
                    ? sp.gemini_translation_mode
                    : 'fast',
                gemini_model: sp.gemini_model || '',
                sleep_idle_seconds: normalizeSleepIdleSeconds(sp.sleep_idle_seconds, SPEAK_SLEEP_DEFAULT_SECONDS),
            },
            shared: {
                sensitive_filter: !!cfg.osc_sensitive_filter_enabled,
                sensitive_notice_disabled: !!cfg.osc_sensitive_filter_notice_disabled,
            },
            other: {
                double_mute_clear_enabled: cfg.vrchat_other_settings?.double_mute_clear_enabled !== false,
                enable_arabic_reshaper: cfg.vrchat_other_settings?.enable_arabic_reshaper !== false,
                osc_udp_fallback_enabled: cfg.vrchat_other_settings?.osc_udp_fallback_enabled !== false,
                env_check_vrchat_running: cfg.vrchat_other_settings?.env_check_vrchat_running !== false,
                env_check_udp_port_conflict: cfg.vrchat_other_settings?.env_check_udp_port_conflict !== false,
                env_check_vrchat_osc: cfg.vrchat_other_settings?.env_check_vrchat_osc !== false,
                env_check_accelerator: cfg.vrchat_other_settings?.env_check_accelerator !== false,
            },
            output: {
                theme: localStorage.getItem('theme') || 'dark',
                always_on_top: !!cfg.window_on_top,
                cjk_font: localStorage.getItem('useBundledCjkFont') === 'true',
                listen_overlay: !!state.overlayOpen,
                vr_overlay: !!state.vrOverlayOpen,
                vr_attach_mode: state.vrAttachMode || 'body',
                transcript_auto_save: !!(cfg.transcript_settings && cfg.transcript_settings.auto_save),
                transcript_format: (cfg.transcript_settings && cfg.transcript_settings.format) || 'srt',
            },
            obs: loadObsSettingsFromStorage(),
            account: {
                mode: resolveInitialAccountMode(cfg),
            },
            learning: { ...learningLanguages.getEnabledMap(), ...state.learning },
            packs: {
                vrchat: !!state.packs.vrchat,
                learning: !!state.packs.learning,
                obs: !!state.packs.obs,
                transcript: !!state.packs.transcript,
            },
        };
    }

    function isDirty() {
        if (!baseline || !draft) return false;
        return JSON.stringify(draft) !== JSON.stringify(baseline);
    }

    function syncDirtyState() {
        renderDeploymentTag();
        renderTierBadges();
        const dirty = isDirty();
        const bar = $('unsavedBar');
        if (bar) bar.hidden = !dirty;
        document.body.classList.toggle('has-unsaved-bar', dirty);
        postHostMessage(dirty ? 'dirty:1' : 'dirty:0');
    }

    function discardChanges() {
        if (!baseline) return;
        draft = deepClone(baseline);
        if (draft.listen.local_config) localInference.resetLocalDraft(draft.listen.local_config);
        renderAllSections();
        syncDirtyState();
    }

    function setSavingUi(isSaving) {
        saving = !!isSaving;
        document.querySelector('.settings-shell').inert = saving;
        ['unsavedDiscardBtn', 'unsavedSaveBtn', 'unsavedConfirmBtn', 'unsavedCloseBackBtn', 'unsavedCloseDiscardBtn', 'unsavedCloseSaveBtn'].forEach((id) => {
            const btn = $(id);
            if (btn) btn.disabled = saving;
        });
    }

    function validateByokJsonField(raw, label) {
        const text = String(raw || '').trim();
        if (!text) return true;
        try {
            const parsed = JSON.parse(text);
            if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) return true;
        } catch (_) {}
        showToast(t('byok_invalid_json', { field: label }), true);
        selectSection('account');
        return false;
    }

    async function performSaveAllChanges({ closeOnSuccess = true } = {}) {
        if (!baseline || !draft || saving) return false;
        if (!isDirty()) {
            if (closeOnSuccess) closeWindowNow();
            return true;
        }
        if (!validateByokJsonField(draft.byok.llm_extra_headers, 'LLM_REQUEST_HEADERS')) return false;
        if (!validateByokJsonField(draft.byok.llm_extra_json, 'LLM_REQUEST_JSON')) return false;

        setSavingUi(true);
        const errors = [];
        const b = baseline;
        const d = draft;
        const capture = captureSettings(d);
        const sourceChanged = JSON.stringify(capture) !== JSON.stringify(captureSettings(b));
        if (sourceChanged && capture.desktop_enabled && capture.desktop_mode === 'window' && !capture.window) {
            setSavingUi(false);
            selectSection('listen');
            showToast(t('audio_window_required'), true);
            $('listenSourceSelect').focus();
            return false;
        }

        const byokChanged = JSON.stringify(d.byok) !== JSON.stringify(b.byok);
        let localChanged = JSON.stringify(d.listen.local_config) !== JSON.stringify(b.listen.local_config);
        const connectionChanged = d.account.mode !== b.account.mode;
        const activeProviderKeyChanged = (
            (d.listen.provider === 'soniox' && (
                d.byok.soniox_api_key.trim() !== b.byok.soniox_api_key.trim()
                || d.byok.soniox_region !== b.byok.soniox_region
            ))
            || (d.listen.provider === 'gemini' && d.byok.gemini_api_key.trim() !== b.byok.gemini_api_key.trim())
        );
        const geminiKeyChanged = d.byok.gemini_api_key.trim() !== b.byok.gemini_api_key.trim();
        const dashscopeOrLlmChanged = (
            d.byok.dashscope_api_key.trim() !== b.byok.dashscope_api_key.trim()
            || d.byok.dashscope_ws_url.trim() !== b.byok.dashscope_ws_url.trim()
            || d.byok.dashscope_model.trim() !== b.byok.dashscope_model.trim()
            || d.byok.llm_api_key.trim() !== b.byok.llm_api_key.trim()
            || d.byok.llm_base_url.trim() !== b.byok.llm_base_url.trim()
            || d.byok.llm_model.trim() !== b.byok.llm_model.trim()
            || d.byok.llm_prompt_suffix.trim() !== b.byok.llm_prompt_suffix.trim()
            || String(d.byok.llm_temperature).trim() !== String(b.byok.llm_temperature).trim()
            || d.byok.llm_extra_headers.trim() !== b.byok.llm_extra_headers.trim()
            || d.byok.llm_extra_json.trim() !== b.byok.llm_extra_json.trim()
        );

        let setupChanged = (
            d.listen.provider !== b.listen.provider
            || d.listen.model !== b.listen.model
            || activeProviderKeyChanged
            || connectionChanged
            || (d.listen.provider === 'local' && localChanged)
        );
        if (setupChanged && d.account.mode === 'relay' && !settingsStore.loadServerSettings().token) {
            setSavingUi(false);
            await openHostedLogin();
            return false;
        }
        const localMic = d.packs.vrchat && d.speak.enabled && isSelfHosted(d.speak.asr_provider);
        const checkMicModels = localMic && (!b.speak.enabled || !isSelfHosted(b.speak.asr_provider)
            || d.speak.mode !== b.speak.mode || localChanged);
        const checkListenModels = d.listen.provider === 'local'
            && (setupChanged || d.listen.translation_mode !== b.listen.translation_mode);
        if ((checkListenModels || checkMicModels) && deployment() !== 'remote') {
            const llmAvailable = d.account.mode === 'relay'
                ? !!state.uiConfig?.llm_refine_available
                : computeByokReady().llm;
            const result = await localModelDialog.confirmLocalProvider({
                llmAvailable,
                needsTranslation: (localMic && LocalModelDialog.needsMachineTranslation({
                        uiTranslationMode: d.speak.mode === 'asr_only' ? 'none' : 'one_way',
                        translationUiMode: d.listen.local_translation_mode || 'hybrid',
                        llmAvailable,
                    }))
                    || (checkListenModels && LocalModelDialog.needsMachineTranslation({
                        uiTranslationMode: d.listen.lang_mode || 'one_way',
                        translationUiMode: d.listen.translation_mode,
                        llmAvailable,
                    })),
                modelId: d.listen.local_config?.translation_model,
                asrId: d.listen.local_config?.asr_model,
                allowRemote: !state.uiConfig?.offline_mode,
                initialServerUrl: d.listen.local_config?.server_url,
            });
            if (!result.ok) {
                setSavingUi(false);
                return false;
            }
            if (result.remoteServerUrl) {
                localInference.applyRemoteServerSelection({
                    serverUrl: result.remoteServerUrl, remoteStatus: result.remoteStatus,
                });
                d.listen.local_config = localInference.getDraft().localConfig;
                localChanged = true;
                if (d.listen.provider === 'local') setupChanged = true;
            }
            if (result.skippedTranslation && localMic) d.speak.mode = 'asr_only';
            if (result.skippedTranslation && checkListenModels) d.listen.translation_mode = llmAvailable ? 'accurate' : 'off';
        }

        const runStep = async (fn) => {
            try {
                await fn();
            } catch (err) {
                errors.push(err?.message || String(err));
            }
        };

        // Stop before applying changes (only in VRChat split mode where Listen has a switch).
        const applyListenSwitch = (enabled) => runStep(async () => {
            await apiJson('/listen/enabled', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ enabled }),
            });
            b.listen.enabled = enabled;
            state.uiConfig.listen_enabled = enabled;
            localStorage.setItem('listenEnabled', enabled ? 'true' : 'false');
        });
        if (d.packs.vrchat && b.listen.enabled && (!d.listen.enabled || (sourceChanged && setupChanged))) {
            await applyListenSwitch(false);
        }

        const applyCapture = () => runStep(async () => {
            state.audioSource = await apiJson('/audio-source', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ settings: capture }),
            });
        });
        if (!errors.length && sourceChanged && d.packs.vrchat) await applyCapture();

        // Feature packs
        if (!errors.length && JSON.stringify(d.packs) !== JSON.stringify(b.packs)) {
            await runStep(async () => {
                const res = await apiJson('/feature-packs', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ packs: d.packs }),
                });
                state.packs = res.packs || { ...d.packs };
                try {
                    const raw = JSON.parse(localStorage.getItem('featurePacks.v1') || '{}');
                    raw.version = 1;
                    raw.confirmed = true;
                    raw.enabled = state.packs;
                    localStorage.setItem('featurePacks.v1', JSON.stringify(raw));
                } catch (_) {}
            });
        }

        if (!errors.length && sourceChanged && !d.packs.vrchat) await applyCapture();
        if (errors.length) {
            setSavingUi(false);
            showToast(errors[0], true);
            return false;
        }

        // Listen provider / model / account mode
        if (localChanged && d.listen.provider !== 'local') {
            await runStep(async () => {
                await apiJson('/local-inference/config', {
                    method: 'POST', headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(d.listen.local_config),
                });
                settingsStore.saveProviderSettings({
                    ...settingsStore.loadProviderSettings(), localConfig: d.listen.local_config,
                });
            });
        }
        if (setupChanged) {
            await runStep(async () => {
                const provider = d.listen.provider;
                const saved = settingsStore.loadProviderSettings();
                const account = settingsStore.loadServerSettings();
                const apiKey = provider === 'soniox'
                    ? d.byok.soniox_api_key.trim()
                    : (provider === 'gemini' ? d.byok.gemini_api_key.trim() : '');
                if (d.account.mode === 'direct' && provider !== 'local' && !apiKey
                    && !state.uiConfig?.env_key_present?.[provider]) {
                    throw new Error(t('disabled_reason_configure_key_in_account'));
                }
                const setupBody = SettingsPolicy.buildSetupBody(provider, apiKey, {
                    region: state.uiConfig?.soniox_custom_url ? null : d.byok.soniox_region,
                    model: d.listen.model || null,
                    mode: d.account.mode,
                    token: account.token,
                    localConfig: d.listen.local_config || saved.localConfig,
                });
                const includeTargetLang = (d.listen.lang_mode || 'one_way') === 'one_way'
                    && d.listen.target_lang !== b.listen.target_lang;
                const includeUiTranslationMode = d.listen.translation_mode !== b.listen.translation_mode;
                if (includeTargetLang) setupBody.target_lang = d.listen.target_lang;
                if (includeUiTranslationMode) setupBody.ui_translation_mode = d.listen.translation_mode;
                const result = await apiJson('/setup', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(setupBody),
                });
                if (result.setup_required) throw new Error(t('setup_required_hint'));
                if (!state.uiConfig?.offline_mode) {
                    const models = { ...saved.models };
                    if (d.listen.model && d.listen.model !== SettingsPolicy.defaultProviderModel(state.uiConfig?.provider_models, provider)) {
                        models[provider] = d.listen.model;
                    } else {
                        delete models[provider];
                    }
                    if (d.account.mode === 'direct' && provider !== 'local') {
                        if (apiKey) saved.keys[provider] = apiKey;
                        else delete saved.keys[provider];
                    }
                    if (provider === 'soniox') saved.sonioxRegion = d.byok.soniox_region;
                    if (provider === 'local') saved.localConfig = d.listen.local_config || saved.localConfig;
                    settingsStore.saveProviderSettings({ ...saved, providerOverride: provider, models });
                    settingsStore.saveServerSettings({ ...account, mode: d.account.mode, modeChosen: true });
                }
                if (state.uiConfig) {
                    state.uiConfig.provider = provider;
                    if (result.provider_models) state.uiConfig.provider_models = result.provider_models;
                }
                // Re-fetch /ui-config so provider-specific capabilities (speaker
                // diarization, segment mode, interrupt repair, translation mode)
                // never stay stale after switching Soniox -> Gemini -> Soniox.
                try {
                    const freshUiCfg = await apiJson('/ui-config', { cache: 'no-store' });
                    if (freshUiCfg && typeof freshUiCfg === 'object') {
                        state.uiConfig = freshUiCfg;
                        uiConfigLoaded = true;
                    }
                } catch (_) {}
                if (includeTargetLang) {
                    b.listen.target_lang = d.listen.target_lang;
                }
                if (includeUiTranslationMode) {
                    const effectiveMode = (provider !== 'local' && d.listen.translation_mode === 'off')
                        ? 'hybrid'
                        : d.listen.translation_mode;
                    settingsStore.saveTranslationUiMode(effectiveMode);
                    if (provider === 'local') saveStoredLocalTranslationMode(effectiveMode);
                    b.listen.translation_mode = d.listen.translation_mode;
                }
                b.listen.provider = provider;
                b.listen.model = d.listen.model;
                b.listen.local_config = deepClone(d.listen.local_config);
                b.account.mode = d.account.mode;
            });
        }

        // Push centralized BYOK config only in direct mode and only after /setup validation succeeds.
        if (!errors.length && byokChanged && !state.uiConfig?.offline_mode && d.account.mode === 'direct') {
            await runStep(async () => {
                const payload = {
                    soniox_api_key: d.byok.soniox_api_key.trim(),
                    soniox_region: d.byok.soniox_region,
                    gemini_api_key: d.byok.gemini_api_key.trim(),
                    dashscope_api_key: d.byok.dashscope_api_key.trim(),
                    dashscope_ws_url: d.byok.dashscope_ws_url.trim(),
                    dashscope_model: d.byok.dashscope_model.trim(),
                    llm_api_key: d.byok.llm_api_key.trim(),
                    llm_base_url: d.byok.llm_base_url.trim(),
                    llm_model: d.byok.llm_model.trim(),
                    llm_prompt_suffix: d.byok.llm_prompt_suffix.trim(),
                    llm_temperature: String(d.byok.llm_temperature ?? '').trim(),
                    llm_extra_headers: d.byok.llm_extra_headers.trim(),
                    llm_extra_json: d.byok.llm_extra_json.trim(),
                };
                const res = await apiJson('/byok-config', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(payload),
                });
                state.byok = res;
                if (state.uiConfig && typeof res.llm_refine_available === 'boolean') {
                    state.uiConfig.llm_refine_available = res.llm_refine_available;
                }
                if (res.needs_restart && d.listen.translation_mode === b.listen.translation_mode && !setupChanged) {
                    await apiJson('/restart', {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ auto: true }),
                    });
                }
                const saved = settingsStore.loadProviderSettings();
                if (payload.soniox_api_key) saved.keys.soniox = payload.soniox_api_key;
                else delete saved.keys.soniox;
                if (payload.gemini_api_key) saved.keys.gemini = payload.gemini_api_key;
                else delete saved.keys.gemini;
                saved.sonioxRegion = payload.soniox_region;
                settingsStore.saveProviderSettings(saved);
                try {
                    localStorage.setItem(BYOK_STORAGE_KEY, JSON.stringify({
                        dashscope_api_key: payload.dashscope_api_key,
                        dashscope_ws_url: payload.dashscope_ws_url,
                        dashscope_model: payload.dashscope_model,
                        llm_api_key: payload.llm_api_key,
                        llm_base_url: payload.llm_base_url,
                        llm_model: payload.llm_model,
                        llm_prompt_suffix: payload.llm_prompt_suffix,
                        llm_temperature: payload.llm_temperature,
                        llm_extra_headers: payload.llm_extra_headers,
                        llm_extra_json: payload.llm_extra_json,
                    }));
                } catch (_) {}
            });
        }

        if (JSON.stringify(d.learning) !== JSON.stringify(b.learning)) {
            await runStep(async () => {
                await apiJson('/learning-languages', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ languages: d.learning }),
                });
                localStorage.setItem(LearningLanguages.STORAGE_KEY, JSON.stringify(d.learning));
            });
        }

        // Listen translation language mode & targets
        const langMode = d.listen.lang_mode || 'one_way';
        const langModeChanged = langMode !== (b.listen.lang_mode || 'one_way');
        const targetLangChanged = d.listen.target_lang !== b.listen.target_lang;
        const twoWayLangsChanged = d.listen.target_lang_1 !== b.listen.target_lang_1
            || d.listen.target_lang_2 !== b.listen.target_lang_2;
        if (!errors.length && langMode === 'two_way' && d.listen.target_lang_1 === d.listen.target_lang_2) {
            errors.push(t('two_way_same_language'));
        } else if (!errors.length && (langModeChanged || (langMode === 'one_way' && targetLangChanged) || (langMode === 'two_way' && twoWayLangsChanged))) {
            const isGeminiNone = d.listen.provider === 'gemini' && langMode === 'none';
            if (!isGeminiNone) {
                const restartBody = { auto: true, translation_mode: langMode };
                if (langMode === 'one_way') {
                    restartBody.target_lang = d.listen.target_lang;
                } else if (langMode === 'two_way') {
                    restartBody.target_lang_1 = d.listen.target_lang_1;
                    restartBody.target_lang_2 = d.listen.target_lang_2;
                }
                await runStep(() => apiJson('/restart', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(restartBody),
                }));
            }
            try {
                const savedLangPrefs = JSON.parse(localStorage.getItem('translationLanguagePreferences.v1') || 'null');
                if (savedLangPrefs && savedLangPrefs.remember === true) {
                    localStorage.setItem('translationLanguagePreferences.v1', JSON.stringify({
                        ...savedLangPrefs,
                        mode: langMode,
                        targetLang: d.listen.target_lang,
                        targetLang1: d.listen.target_lang_1,
                        targetLang2: d.listen.target_lang_2,
                    }));
                }
            } catch (_) {}
        }
        if (d.listen.local_translation_mode !== b.listen.local_translation_mode) {
            saveStoredLocalTranslationMode(d.listen.local_translation_mode);
            if (d.listen.provider !== 'local') {
                await runStep(() => apiJson('/speak/config', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ local_translation_mode: d.listen.local_translation_mode }),
                }));
            }
        }
        if (!errors.length && d.listen.translation_mode !== b.listen.translation_mode) {
            await runStep(async () => {
                const result = await apiJson('/translation-mode', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ mode: d.listen.translation_mode }),
                });
                settingsStore.saveTranslationUiMode(result.mode || d.listen.translation_mode);
                if (d.listen.provider === 'local') {
                    saveStoredLocalTranslationMode(result.mode || d.listen.translation_mode);
                }
                if (result.needs_restart) {
                    await apiJson('/restart', {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ auto: true }),
                    });
                }
            });
        }
        if (d.listen.provider === 'soniox' && d.listen.speaker_labels !== b.listen.speaker_labels) {
            await runStep(() => apiJson('/speaker-labels', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ hide: !d.listen.speaker_labels }),
            }));
        }
        if (d.listen.flow_dir !== b.listen.flow_dir) {
            localStorage.setItem('subtitleFlowDirection', d.listen.flow_dir);
        }
        if (d.packs.vrchat && d.listen.osc_enabled !== b.listen.osc_enabled) {
            await runStep(() => apiJson('/osc-translation', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ enabled: d.listen.osc_enabled }),
            }));
        }
        if (d.listen.provider === 'soniox' && d.listen.segment_mode !== b.listen.segment_mode) {
            await runStep(async () => {
                await apiJson('/segment-mode', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ mode: d.listen.segment_mode }),
                });
                localStorage.setItem('segmentMode', d.listen.segment_mode);
            });
        }
        if (d.listen.provider === 'soniox' && d.listen.interrupt_repair !== b.listen.interrupt_repair) {
            await runStep(async () => {
                await apiJson('/interrupt-repair', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ enabled: d.listen.interrupt_repair }),
                });
                localStorage.setItem('interruptRepairEnabled', String(d.listen.interrupt_repair));
            });
        }
        if (
            d.listen.provider !== 'local'
            && (d.listen.sleep_on_silence !== b.listen.sleep_on_silence
                || d.listen.sleep_idle_seconds !== b.listen.sleep_idle_seconds)
        ) {
            await runStep(async () => {
                const payload = d.listen.sleep_idle_seconds === 0
                    ? { enabled: false, idle_seconds: 0 }
                    : { enabled: true, idle_seconds: d.listen.sleep_idle_seconds };
                await apiJson('/sleep-on-silence', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(payload),
                });
                localStorage.setItem('sleepOnSilenceEnabled', String(d.listen.sleep_idle_seconds > 0));
                if (d.listen.sleep_idle_seconds > 0) {
                    localStorage.setItem('sleepIdleSeconds', String(d.listen.sleep_idle_seconds));
                }
            });
        }
        if (d.listen.auto_restart !== b.listen.auto_restart) {
            localStorage.setItem('autoRestartEnabled', String(d.listen.auto_restart));
        }
        if (
            d.listen.max_session_seconds !== b.listen.max_session_seconds
            || d.listen.max_same_lang_seconds !== b.listen.max_same_lang_seconds
        ) {
            await runStep(async () => {
                const res = await apiJson('/soniox-usage-protection', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        max_session_seconds: d.listen.max_session_seconds,
                        max_same_lang_seconds: d.listen.max_same_lang_seconds,
                    }),
                });
                const savedSession = normalizeUsageLimitSeconds(
                    res.max_session_seconds,
                    d.listen.max_session_seconds,
                );
                const savedSameLang = normalizeUsageLimitSeconds(
                    res.max_same_lang_seconds,
                    d.listen.max_same_lang_seconds,
                );
                d.listen.max_session_seconds = savedSession;
                d.listen.max_same_lang_seconds = savedSameLang;
                if (state.uiConfig) {
                    state.uiConfig.soniox_max_session_seconds = savedSession;
                    state.uiConfig.soniox_max_same_lang_seconds = savedSameLang;
                }
                try {
                    localStorage.setItem('sonioxUsageProtection.v1', JSON.stringify({
                        max_session_seconds: savedSession,
                        max_same_lang_seconds: savedSameLang,
                    }));
                } catch (_) {}
            });
        }

        if (d.packs.vrchat && d.listen.enabled && !b.listen.enabled && !errors.length) {
            await applyListenSwitch(true);
        }

        // Speak config
        const speakPatch = {};
        if (isSelfHosted(d.speak.asr_provider)) {
            d.speak.asr_provider = deployment();
            if (localChanged && d.speak.enabled) speakPatch.restart_stream = true;
        }
        if (d.speak.asr_provider === 'gemini' && (connectionChanged || geminiKeyChanged)) {
            speakPatch.restart_stream = true;
        }
        if (d.speak.asr_provider === 'qwen' && d.speak.enabled && (connectionChanged || dashscopeOrLlmChanged)) {
            speakPatch.restart_stream = true;
        }
        Object.keys(d.speak).forEach((key) => {
            if (d.speak[key] !== b.speak[key]) {
                speakPatch[key] = d.speak[key];
            }
        });
        if (!d.packs.vrchat) {
            delete speakPatch.enabled;
            delete speakPatch.restart_stream;
        }
        if (!errors.length && Object.keys(speakPatch).length > 0) {
            await runStep(async () => {
                const res = await apiJson('/speak/config', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(speakPatch),
                });
                state.speak = res;
                if (res.status?.state === 'error' && !res.config?.enabled && d.speak.enabled) {
                    throw new Error(res.status.error || t('speak_update_failed'));
                }
                try {
                    const saved = { ...res.config };
                    if (state.uiConfig?.offline_mode) {
                        saved.asr_provider = JSON.parse(localStorage.getItem('speakSettings.v1') || '{}').asr_provider || 'qwen';
                    }
                    localStorage.setItem('speakSettings.v1', JSON.stringify(saved));
                } catch (_) {}
            });
        }

        // Shared OSC sensitive filter
        if (d.shared.sensitive_filter !== b.shared.sensitive_filter) {
            await runStep(async () => {
                await apiJson('/osc-sensitive-filter', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ enabled: d.shared.sensitive_filter }),
                });
                localStorage.setItem('oscSensitiveFilterEnabled', String(d.shared.sensitive_filter));
            });
        }
        if (d.shared.sensitive_notice_disabled !== b.shared.sensitive_notice_disabled) {
            await runStep(async () => {
                await apiJson('/osc-sensitive-filter-notice', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ disabled: d.shared.sensitive_notice_disabled }),
                });
                localStorage.setItem('oscSensitiveFilterNoticeDisabled', String(d.shared.sensitive_notice_disabled));
            });
        }

        // Other / VRChat utilities & environment check toggles
        if (JSON.stringify(d.other) !== JSON.stringify(b.other)) {
            await runStep(async () => {
                const res = await apiJson('/vrchat-other-settings', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ ...d.other }),
                });
                if (state.uiConfig) {
                    state.uiConfig.vrchat_other_settings = { ...(res.settings || d.other) };
                }
            });
        }

        // Output settings
        if (d.output.theme !== b.output.theme) {
            localStorage.setItem('theme', d.output.theme);
            applyThemeVisual(d.output.theme);
        }
        if (d.output.always_on_top !== b.output.always_on_top) {
            localStorage.setItem('windowAlwaysOnTop', String(d.output.always_on_top));
            await runStep(() => apiJson('/window-on-top', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ on_top: d.output.always_on_top }),
            }));
        }
        if (d.output.cjk_font !== b.output.cjk_font) {
            localStorage.setItem('useBundledCjkFont', String(d.output.cjk_font));
            await runStep(() => apiJson('/subtitle-font', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ use_bundled_cjk_fonts: d.output.cjk_font }),
            }));
        }
        if (d.output.listen_overlay !== b.output.listen_overlay) {
            await runStep(() => apiJson('/overlay', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ action: d.output.listen_overlay ? 'open' : 'close' }),
            }));
        }
        if (d.packs.vrchat && state.vrOverlayAvailable && d.output.vr_overlay !== b.output.vr_overlay) {
            await runStep(async () => {
                await apiJson('/vr-overlay', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ action: d.output.vr_overlay ? 'open' : 'close' }),
                });
                try {
                    localStorage.setItem('vrOverlayEnabled', String(!!d.output.vr_overlay));
                } catch (_) {}
            });
        }
        if (d.packs.vrchat && state.vrOverlayAvailable && d.output.vr_attach_mode !== b.output.vr_attach_mode) {
            await runStep(() => apiJson('/vr-overlay', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ action: 'config', attach_mode: d.output.vr_attach_mode }),
            }));
        }
        if (d.output.transcript_auto_save !== b.output.transcript_auto_save || d.output.transcript_format !== b.output.transcript_format) {
            await runStep(async () => {
                await apiJson('/transcript/settings', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        auto_save: d.output.transcript_auto_save,
                        format: d.output.transcript_format,
                    }),
                });
                let directory = '';
                try { directory = JSON.parse(localStorage.getItem('transcriptSettings.v1'))?.directory || ''; } catch (_) {}
                localStorage.setItem('transcriptSettings.v1', JSON.stringify({
                    autoSave: d.output.transcript_auto_save,
                    format: d.output.transcript_format,
                    directory,
                }));
            });
        }

        // OBS style settings
        if (typeof ObsSettings !== 'undefined' && JSON.stringify(d.obs) !== JSON.stringify(b.obs)) {
            await runStep(async () => {
                const normalized = ObsSettings.normalizeSettings(d.obs);
                await apiJson('/obs-settings', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(ObsSettings.toBackendPayload(normalized)),
                });
                try {
                    localStorage.setItem(OBS_STORAGE_KEY, JSON.stringify(normalized));
                } catch (_) {}
                d.obs = normalized;
            });
        }

        setSavingUi(false);

        if (errors.length > 0) {
            showToast(errors[0], true);
            return false;
        }

        if (!d.packs.vrchat) {
            d.listen.osc_enabled = false;
            if (d.output.vr_overlay || b.output.vr_overlay) {
                try { localStorage.setItem('vrOverlayEnabled', 'false'); } catch (_) {}
            }
            d.output.vr_overlay = false;
        }
        baseline = deepClone(d);
        draft = deepClone(d);
        if (draft.listen.local_config) localInference.resetLocalDraft(draft.listen.local_config);
        renderAllSections();
        syncDirtyState();

        if (closeOnSuccess) {
            closeWindowNow();
        } else {
            showToast(t('settings_saved'));
        }
        return true;
    }

    async function saveAllChanges(options = {}) {
        if (saving) return false;
        try {
            return await performSaveAllChanges(options);
        } catch (error) {
            showToast((error && error.message) || String(error), true);
            return false;
        } finally {
            // Unexpected failures (for example a thrown dialog or aborted
            // request) must never leave the whole settings shell inert.
            if (saving) setSavingUi(false);
        }
    }

    // ── Unsaved close confirmation modal ─────────────────────────────

    function openUnsavedCloseModal() {
        const modal = $('unsavedCloseModal');
        if (!modal) return;
        const wasHidden = modal.hidden;
        modal.hidden = false;
        if (wasHidden) {
            unsavedCloseOpenedAt = Date.now();
        }
        if (wasHidden && !unsavedCloseFocusCleanup && window.SettingsUI && typeof window.SettingsUI.bindDialogFocus === 'function') {
            unsavedCloseFocusCleanup = window.SettingsUI.bindDialogFocus({
                documentRef: document,
                windowRef: window,
                container: modal,
                preferred: $('unsavedCloseBackBtn'),
                capture: true,
                onEscape: (event) => {
                    event.preventDefault();
                    event.stopPropagation();
                    if (typeof event.stopImmediatePropagation === 'function') event.stopImmediatePropagation();
                    closeUnsavedCloseModal();
                },
            });
        }
    }

    function closeUnsavedCloseModal() {
        const modal = $('unsavedCloseModal');
        if (modal) modal.hidden = true;
        unsavedCloseOpenedAt = 0;
        if (unsavedCloseFocusCleanup) {
            const cleanup = unsavedCloseFocusCleanup;
            unsavedCloseFocusCleanup = null;
            cleanup();
        }
    }

    async function discardAndCloseFromCloseButton() {
        if (discardingOnClose) return;
        discardingOnClose = true;
        try {
            closeUnsavedCloseModal();
            try {
                const notify = fetch('/settings/unsaved-discarded', { method: 'POST' }).catch(() => {});
                await Promise.race([
                    notify,
                    new Promise((resolve) => setTimeout(resolve, 400)),
                ]);
            } catch (_) {}
            discardChanges();
            closeWindowNow();
        } finally {
            discardingOnClose = false;
        }
    }

    function requestClose() {
        if (saving || discardingOnClose) return;
        if (!isDirty()) {
            closeWindowNow();
            return;
        }
        const modal = $('unsavedCloseModal');
        if (modal && !modal.hidden) {
            if (Date.now() - unsavedCloseOpenedAt < UNSAVED_CLOSE_CONFIRM_DEBOUNCE_MS) {
                return;
            }
            void discardAndCloseFromCloseButton();
            return;
        }
        openUnsavedCloseModal();
    }

    // ── Section Navigation ───────────────────────────────────────────

    function parseSettingsHash(rawHash) {
        const cleaned = String(rawHash || '').replace(/^#/, '').trim();
        if (!cleaned) return { section: 'listen', focus: '' };
        const qIndex = cleaned.indexOf('?');
        const rawSection = qIndex >= 0 ? cleaned.slice(0, qIndex) : cleaned;
        let section = 'listen';
        try {
            section = decodeURIComponent(rawSection).trim().toLowerCase() || 'listen';
        } catch (_) {
            section = rawSection.trim().toLowerCase() || 'listen';
        }
        let focus = '';
        if (qIndex >= 0) {
            try {
                const params = new URLSearchParams(cleaned.slice(qIndex + 1));
                focus = String(params.get('focus') || '').trim().toLowerCase();
            } catch (_) {}
        }
        return { section, focus };
    }

    function applySettingFocusHighlight(focusKey) {
        const spec = FOCUS_TARGET_ELEMENT_IDS[focusKey];
        if (!spec) return false;
        const card = $(spec.card);
        if (!card || card.closest('[hidden]')) return false;
        if (typeof card.scrollIntoView === 'function') {
            card.scrollIntoView({ behavior: 'smooth', block: 'center' });
        }
        document.querySelectorAll('.setting-highlight-flash').forEach((el) => {
            el.classList.remove('setting-highlight-flash');
        });
        void card.offsetWidth;
        card.classList.add('setting-highlight-flash');
        const rawInput = $(spec.input);
        const input = rawInput?.querySelector?.('.custom-select-button') || rawInput;
        if (input && typeof input.focus === 'function') {
            try { input.focus({ preventScroll: true }); } catch (_) {}
        }
        if (highlightClearTimer) clearTimeout(highlightClearTimer);
        highlightClearTimer = setTimeout(() => {
            card.classList.remove('setting-highlight-flash');
            highlightClearTimer = null;
        }, 2600);
        return true;
    }

    function selectSection(section, options = {}) {
        const packs = draft ? draft.packs : state.packs;
        const valid = ['listen', 'output', 'models', 'packs', 'account', 'about'];
        if (shouldShowAnnouncementsTab()) valid.push('announcements');
        if (packs.vrchat) valid.push('speak');
        if (packs.obs) valid.push('obs');
        if (packs.transcript) valid.push('transcript');
        const target = valid.includes(section) ? section : 'listen';
        const focusKey = String((options && options.focus) || '').trim().toLowerCase();
        if (languageUi) languageUi.closeSelectMenu();
        closeAllEnhancedSelects({ restoreFocus: false });
        if (listenTransModePicker && typeof listenTransModePicker.close === 'function') {
            listenTransModePicker.close();
        }
        if (localTransModePicker && typeof localTransModePicker.close === 'function') {
            localTransModePicker.close();
        }
        document.querySelectorAll('.nav-item').forEach((btn) => {
            const active = btn.dataset.section === target;
            btn.classList.toggle('active', active);
            btn.setAttribute('aria-selected', String(active));
            btn.tabIndex = active ? 0 : -1;
        });
        document.querySelectorAll('.settings-page').forEach((page) => {
            page.classList.toggle('active', page.dataset.page === target);
        });
        let focused = false;
        if (focusKey && FOCUS_TARGET_ELEMENT_IDS[focusKey]) {
            focused = applySettingFocusHighlight(focusKey);
            pendingFocusKey = focused ? '' : focusKey;
        } else {
            pendingFocusKey = '';
        }
        const contentEl = document.querySelector('.settings-content');
        if (contentEl && !focused) contentEl.scrollTop = 0;
        if (target === 'account' || target === 'listen' || target === 'speak') refreshVisibleBalance();
        else hostedBalance.showAccountBalance(false);
        if (target === 'obs') ensureObsPreviewLoaded();
        if (target === 'announcements' && shouldShowAnnouncementsTab()) void loadAnnouncementsTab({ force: !announcementsLoadedOnce });
    }

    function applyStaticI18n() {
        const map = {
            navAppTitle: 'settings',
            navModelsLabel: 'settings_nav_models',
            modelsPageTitle: 'settings_nav_models',
            navPacksLabel: 'feature_packs_section',
            packsPageTitle: 'feature_packs_section',
            navListenLabel: 'settings_nav_listen',
            navSpeakLabel: 'settings_nav_speak',
            navOutputLabel: 'settings_nav_output',
            navObsLabel: 'obs_dialog_title',
            navTranscriptLabel: 'transcript_settings_section',
            navAccountLabel: 'settings_nav_account',
            navAnnouncementsLabel: 'settings_nav_announcements',
            navAboutLabel: 'settings_nav_about',

            listenPageTitle: 'settings_nav_listen',
            listenMasterLabel: 'settings_enabled',
            listenSourceCardTitle: 'settings_card_audio_source',
            listenModeOutputBtn: 'audio_output_mode',
            listenModeWindowBtn: 'audio_window_mode',
            listenRefreshSourcesLabel: 'audio_refresh_sources',
            listenDesktopLabel: 'capture_desktop',
            listenMicrophoneLabel: 'capture_microphone',
            listenMixLabel: 'capture_mix',
            listenMixHint: 'capture_mix_hint',
            listenMicLabel: 'microphone_device',
            listenRememberLabel: 'capture_remember',
            listenEngineCardTitle: 'settings_card_recognition_engine',
            listenCustomizeBtnLabel: 'tier_customize_btn',
            listenResetCustomizeBtn: 'tier_reset_defaults',
            listenProviderSonioxTitle: 'tier_premium',
            listenProviderGeminiTitle: 'tier_standard',
            listenProviderLocalTitle: 'tier_local',
            listenTierTagPremium: 'tier_tag_payg',
            listenTierTagStandard: 'tier_tag_sub',
            listenTierTagLocal: 'tier_tag_free',
            listenSonioxDesc: 'tier_listen_premium_desc',
            listenGeminiDesc: 'tier_listen_standard_desc',
            listenLocalDesc: 'tier_listen_local_desc',
            listenModelSelectLabel: 'provider_model',
            listenLangCardTitle: 'settings_card_translation_flow',
            listenLangModeNoneBtn: 'translate_mode_none',
            listenLangModeOneWayBtn: 'translate_mode_one_way',
            listenLangModeTwoWayBtn: 'translate_mode_two_way',
            listenTargetLangLabel: 'target_language',
            listenTargetLang1Label: 'language_a',
            listenTargetLang2Label: 'language_b',
            listenTranslationModeLabel: 'translation_mode_setting',
            localTranslationModeLabel: 'local_translation_mode_label',
            localTranslationModeHint: 'local_translation_mode_hint',
            optSegPunct: 'segment_mode_punctuation',
            optSegEndpoint: 'segment_mode_endpoint',
            optSegTrans: 'segment_mode_translation',
            listenDisplayCardTitle: 'settings_card_display_chatbox',
            listenSpeakerLabelsLabel: 'speaker_labels_setting',
            listenFlowDirLabel: 'subtitle_flow_setting',
            listenFlowUpBtn: 'subtitle_flow_option_up',
            listenFlowDownBtn: 'subtitle_flow_option_down',
            listenOscLabel: 'listen_send_to_chatbox',

            listenSegmentModeLabel: 'segment_mode_setting',
            listenInterruptRepairLabel: 'interrupt_repair_setting',
            listenSleepSilenceLabel: 'auto_sleep_setting',
            listenAutoRestartLabel: 'auto_restart_setting',
            listenUsageProtectionTitle: 'settings_card_usage_protection',
            listenUsageProtectionDesc: 'usage_protection_desc',
            listenMaxSessionDurationLabel: 'usage_protection_max_session_label',
            listenMaxSessionDurationHint: 'usage_protection_max_session_hint',
            listenMaxSameLangDurationLabel: 'usage_protection_max_same_lang_label',
            listenMaxSameLangDurationHint: 'usage_protection_max_same_lang_hint',

            speakPageTitle: 'settings_nav_speak',
            speakMasterLabel: 'settings_enabled',
            speakInputCardTitle: 'speak_mic_device_label',
            speakRefreshMicsBtn: 'audio_refresh_sources',
            speakEngineCardTitle: 'settings_card_recognition_engine',
            speakAsrQwenTitle: 'tier_premium',
            speakAsrGeminiTitle: 'tier_standard',
            speakAsrSelfHostedTitle: 'tier_local',
            speakTierTagPremium: 'tier_tag_payg',
            speakTierTagStandard: 'tier_tag_sub',
            speakTierTagLocal: 'tier_tag_free',
            speakQwenDesc: 'tier_speak_premium_desc',
            speakGeminiDesc: 'tier_speak_standard_desc',
            speakSelfHostedDesc: 'tier_speak_local_desc',
            speakModelLangCardTitle: 'settings_card_translation_flow',
            speakModeTranslateBtn: 'speak_mode_translate',
            speakModeAsrOnlyBtn: 'speak_mode_asr_only',
            speakSourceLangLabel: 'settings_speak_source_lang',
            speakTargetLangLabel: 'speak_target_lang_label',
            speakFallbackLangLabel: 'speak_fallback_lang_label',
            speakSecondaryLangLabel: 'speak_secondary_lang_label',
            speakDisplayCardTitle: 'settings_speak_display_card',
            speakShowSelfMainLabel: 'settings_speak_show_self_main',
            speakShowSelfOverlayLabel: 'settings_speak_show_self_overlay',
            speakShowSelfObsLabel: 'settings_speak_show_self_obs',
            speakChatboxCardTitle: 'settings_card_chatbox',
            speakShowOriginalLabel: 'settings_speak_show_original',
            speakFollowMuteLabel: 'settings_speak_follow_mute',
            sharedSensitiveFilterLabel: 'osc_sensitive_filter_setting',
            sharedSensitiveNoticeLabel: 'osc_sensitive_filter_notice_setting',
            speakMoreSummary: 'settings_more',
            speakVadEnabledLabel: 'settings_speak_vad_enabled',
            speakVadThresholdLabel: 'settings_speak_vad_threshold',
            speakVadSilenceLabel: 'local_vad_silence_duration',
            speakTailProtectionLabel: 'settings_speak_tail_protection',
            speakFormalityLabel: 'settings_speak_formality',
            speakFormalityLowBtn: 'speak_formality_low',
            speakFormalityMediumBtn: 'speak_formality_medium',
            speakFormalityHighBtn: 'speak_formality_high',
            speakHotwordsEnabledLabel: 'settings_speak_hotwords_enabled',
            speakRemoveTrailingPeriodLabel: 'settings_speak_remove_trailing_period',
            speakRemoveTrailingPeriodDesc: 'settings_speak_remove_trailing_period_desc',
            speakHotwordsLabel: 'settings_speak_hotwords',
            speakHotwordsHint: 'settings_speak_hotwords_hint',
            speakSleepSilenceLabel: 'auto_sleep_setting',
            speakCustomizeBtnLabel: 'tier_customize_btn',
            speakResetCustomizeBtn: 'tier_reset_defaults',
            speakModelSelectLabel: 'provider_model',
            speakGeminiTransModeLabel: 'translation_mode_setting',

            outputPageTitle: 'settings_nav_output',
            outputMainWindowCardTitle: 'settings_card_appearance',
            outputThemeLightLabel: 'settings_theme_light',
            outputThemeDarkLabel: 'settings_theme_dark',
            outputThemeChromaLabel: 'settings_theme_chroma',
            outputAlwaysOnTopLabel: 'settings_always_on_top',
            outputCjkFontLabel: 'bundled_cjk_font',
            outputOverlayCardTitle: 'settings_card_overlays',
            outputListenOverlayLabel: 'settings_overlay_desktop',
            outputListenOverlayDesc: 'settings_overlay_desktop_desc',
            outputListenVrLabel: 'settings_overlay_vr',
            outputListenVrDesc: 'settings_overlay_vr_desc',
            optVrBody: 'vr_attach_body',
            optVrHead: 'vr_attach_head',
            optVrWorld: 'vr_attach_world',
            outputVrResetBtn: 'vr_reset_position',
            outputLearningTitle: 'learning_settings_section',

            obsPageTitle: 'obs_dialog_title',
            obsResetDefaultsBtn: 'obs_reset_defaults',
            obsSettingsPreviewLabel: 'obs_preview_label',
            obsSettingsGroupText: 'obs_group_text',
            obsSettingsDisplayContentLabel: 'obs_display_content',
            obsOptDisplayBoth: 'obs_display_both',
            obsOptDisplayOriginal: 'obs_display_original',
            obsOptDisplayTranslation: 'obs_display_translation',
            obsSettingsFontFamilyLabel: 'obs_font_family',
            obsOptFontSystem: 'obs_font_system',
            obsOptFontYahei: 'obs_font_microsoft_yahei',
            obsOptFontSimhei: 'obs_font_simhei',
            obsOptFontSimsun: 'obs_font_simsun',
            obsOptFontKaiti: 'obs_font_kaiti',
            obsOptFontNoto: 'obs_font_noto_sans_cjk',
            obsSettingsFontSizeLabel: 'obs_font_size',
            obsSettingsTransScaleLabel: 'obs_translation_scale',
            obsSettingsBoldLabel: 'obs_bold',
            obsSettingsLangTagLabel: 'obs_show_lang_tag',
            obsSettingsGroupColor: 'obs_group_color',
            obsSettingsOriginalColorLabel: 'obs_original_color',
            obsSettingsTransColorLabel: 'obs_translation_color',
            obsSettingsOutlineColorLabel: 'obs_outline_color',
            obsSettingsShadowLabel: 'obs_drop_shadow',
            obsSettingsOutlineWidthLabel: 'obs_outline_width',
            obsSettingsGroupBg: 'obs_group_background',
            obsSettingsBgModeLabel: 'obs_bg_mode',
            obsOptBgNone: 'obs_bg_mode_none',
            obsOptBgStrip: 'obs_bg_mode_strip',
            obsOptBgBlock: 'obs_bg_mode_block',
            obsSettingsBgColorLabel: 'obs_bg_color',
            obsSettingsBgOpacityLabel: 'obs_bg_opacity',
            obsSettingsGroupLayout: 'obs_group_layout',
            obsSettingsFlowLabel: 'subtitle_flow_setting',
            obsOptFlowDown: 'subtitle_flow_option_down',
            obsOptFlowUp: 'subtitle_flow_option_up',
            obsSettingsAlignLabel: 'obs_alignment',
            obsOptAlignLeft: 'obs_alignment_left',
            obsOptAlignCenter: 'obs_alignment_center',
            obsOptAlignRight: 'obs_alignment_right',
            obsSettingsMaxSentLabel: 'obs_max_sentences',
            obsSettingsAutoHideLabel: 'obs_auto_hide',

            transcriptPageTitle: 'transcript_settings_section',
            outputTranscriptAutoSaveLabel: 'transcript_auto_save',
            outputTranscriptFormatLabel: 'transcript_format',
            outputTranscriptFolderLabel: 'transcript_folder',
            outputTranscriptChangeFolder: 'transcript_change_folder',
            outputTranscriptOpenFolder: 'transcript_open_folder',

            accountPageTitle: 'settings_nav_account',
            accountHostedTitle: 'account',
            accountRedeemLabel: 'account_redeem_label',
            redeemButton: 'account_redeem',
            redeemPasteButton: 'login_paste',
            copyInviteButton: 'account_invite_copy',
            openUserWebButton: 'account_open_web',
            reLoginButton: 'account_relogin',
            logoutButton: 'account_logout',
            accountConnCardTitle: 'conn_mode',
            accountModeRelayTitle: 'conn_mode_relay',
            accountModeRelayDesc: 'conn_mode_relay_desc',
            accountModeDirectTitle: 'conn_mode_direct',
            accountModeDirectDesc: 'conn_mode_direct_desc',
            accountByokEnvNote: 'byok_env_fallback_note',
            byokSonioxKeyLabel: 'byok_soniox_key_label',
            byokSonioxRegionLabel: 'soniox_region',
            byokGeminiKeyLabel: 'byok_gemini_key_label',
            byokDashscopeTitle: 'byok_dashscope_title',
            byokDashscopeKeyLabel: 'byok_dashscope_key_label',
            byokDashscopeModelLabel: 'byok_dashscope_model_label',
            byokDashscopeWsUrlLabel: 'byok_dashscope_ws_url_label',
            byokDashscopeIntlLabel: 'settings_speak_intl',
            byokLlmTitle: 'byok_llm_title',
            byokLlmBaseUrlLabel: 'byok_llm_base_url_label',
            byokLlmKeyLabel: 'byok_llm_key_label',
            byokLlmModelLabel: 'byok_llm_model_label',
            byokLlmTemperatureLabel: 'byok_llm_temperature_label',
            byokLlmPromptSuffixLabel: 'byok_llm_prompt_suffix_label',
            byokLlmHeadersLabel: 'byok_llm_headers_label',
            byokLlmExtraJsonLabel: 'byok_llm_extra_json_label',
            byokSonioxTestBtn: 'byok_test_btn',
            byokGeminiTestBtn: 'byok_test_btn',
            byokDashscopeTestBtn: 'byok_test_btn',
            byokLlmTestBtn: 'byok_test_btn',

            announcementsPageTitle: 'settings_nav_announcements',
            announcementsRefreshBtn: 'audio_refresh_sources',

            aboutPageTitle: 'settings_nav_about',
            aboutInfoCardTitle: 'settings_card_application',
            aboutVersionLabel: 'settings_version_label',
            otherVrchatToolsTitle: 'settings_card_vrchat_tools',
            otherDoubleMuteClearLabel: 'settings_double_mute_clear_label',
            otherDoubleMuteClearDesc: 'settings_double_mute_clear_desc',
            otherArabicReshaperLabel: 'settings_arabic_reshaper_label',
            otherArabicReshaperDesc: 'settings_arabic_reshaper_desc',
            otherOscUdpFallbackLabel: 'settings_osc_udp_fallback_label',
            otherOscUdpFallbackDesc: 'settings_osc_udp_fallback_desc',
            otherEnvChecksTitle: 'settings_card_env_checks',
            envCheckVrchatRunningLabel: 'env_check_vrchat_running_label',
            envCheckUdpPortConflictLabel: 'env_check_udp_port_conflict_label',
            envCheckVrchatOscLabel: 'env_check_vrchat_osc_label',
            envCheckAcceleratorLabel: 'env_check_accelerator_label',
            aboutResetLabel: 'reset_all',
            aboutResetHint: 'settings_reset_hint',
            aboutResetBtn: 'reset_all',

            localMissingTitle: 'speak_local_missing_title',
            localMissingCancelBtn: 'cancel',
            localMissingDownloadBtn: 'local_dialog_download',

            unsavedBarText: 'settings_unsaved_banner',
            unsavedDiscardBtn: 'settings_discard_changes',
            unsavedSaveBtn: 'save',
            unsavedConfirmBtn: 'settings_confirm_btn',
            unsavedCloseTitle: 'settings_close_unsaved_title',
            unsavedCloseDesc: 'settings_unsaved_confirm',
            unsavedCloseBackBtn: 'settings_close_unsaved_back',
            unsavedCloseDiscardBtn: 'settings_close_unsaved_discard',
            unsavedCloseSaveBtn: 'save',
        };
        Object.entries(map).forEach(([id, key]) => {
            const el = $(id);
            if (!el) return;
            const text = t(key);
            if (text && text !== key) el.textContent = text;
        });
        const uiLangSelect = $('outputUiLangSelect');
        if (uiLangSelect) {
            const uiLangAria = t('settings_ui_language');
            uiLangSelect.setAttribute('aria-label', uiLangAria);
            uiLangSelect.title = uiLangAria;
            uiLangSelect.value = loadStoredUiLang();
        }
        const optUiLangAuto = $('optUiLangAuto');
        if (optUiLangAuto) {
            const autoLang = (window.I18N && window.I18N.autoLang) || 'en';
            optUiLangAuto.textContent = t('settings_ui_language_auto', { lang: uiLangDisplayName(autoLang) });
        }
        document.title = `${t('settings')} - Realtime Subtitle`;
        syncAllEnhancedSelects();
    }

    // ── Announcements inline tab ─────────────────────────────────────

    function updateAnnouncementsUnreadDot() {
        const dot = $('navAnnouncementsDot');
        if (!dot || !announcements) return;
        dot.hidden = !announcements.hasUnread();
    }

    async function loadAnnouncementsTab({ force = false } = {}) {
        const list = $('announcementsList');
        if (!announcements || !list) return;
        announcements.renderInto(list, { loading: !announcementsLoadedOnce || force, markRead: false });
        const refreshBtn = $('announcementsRefreshBtn');
        if (refreshBtn) refreshBtn.disabled = true;
        await announcements.check({ autoPopup: false, force });
        announcementsLoadedOnce = true;
        if (refreshBtn) refreshBtn.disabled = false;
        announcements.renderInto(list, {
            loading: false,
            markRead: true,
            onRetry: () => { void loadAnnouncementsTab({ force: true }); },
        });
        updateAnnouncementsUnreadDot();
    }

    // ── OBS Preview & Rendering ──────────────────────────────────────

    function updateObsPreviewScale() {
        const box = $('obsSettingsPreviewBox');
        const frame = $('obsSettingsPreviewFrame');
        if (!box || !frame) return;
        const width = box.clientWidth || 560;
        const scale = width / OBS_PREVIEW_VIRTUAL_WIDTH;
        frame.style.width = `${OBS_PREVIEW_VIRTUAL_WIDTH}px`;
        frame.style.height = `${OBS_PREVIEW_VIRTUAL_HEIGHT}px`;
        frame.style.transform = `scale(${scale})`;
    }

    function postObsPreviewUpdate() {
        const frame = $('obsSettingsPreviewFrame');
        if (!frame || !frame.contentWindow || !draft?.obs) return;
        try {
            frame.contentWindow.postMessage({
                type: 'obs_preview_update',
                settings: { ...draft.obs },
                lang: String((window.I18N && window.I18N.lang) || 'en'),
            }, '*');
        } catch (_) {}
    }

    function ensureObsPreviewLoaded() {
        const frame = $('obsSettingsPreviewFrame');
        if (!frame) return;
        const lang = encodeURIComponent(String((window.I18N && window.I18N.lang) || 'en'));
        const targetSrc = `/obs?preview=1&lang=${lang}`;
        if (obsPreviewLoadedUrl !== targetSrc) {
            obsPreviewLoadedUrl = targetSrc;
            frame.setAttribute('src', targetSrc);
        }
        updateObsPreviewScale();
        postObsPreviewUpdate();
    }

    function renderObsSection() {
        if (!draft) return;
        const obsOn = !!draft.packs.obs;
        $('navObs').hidden = !obsOn;
        if (!obsOn && $('pageObs').classList.contains('active')) {
            selectSection('listen');
        }
        const o = draft.obs;
        if (!o) return;
        $('obsDisplayContentSelect').value = o.displayContent || 'both';
        $('obsFontFamilySelect').value = o.fontFamily || 'system';
        $('obsSettingsFontSize').value = String(o.fontSize);
        $('obsSettingsFontSizeVal').textContent = t('obs_font_size_value', { value: o.fontSize });
        $('obsSettingsTransScale').value = String(o.translationFontScale);
        $('obsSettingsTransScaleVal').textContent = `${o.translationFontScale}%`;
        $('obsSettingsBoldToggle').checked = !!o.bold;
        $('obsSettingsLangTagToggle').checked = !!o.showLangTag;

        $('obsSettingsOriginalColor').value = o.originalColor;
        $('obsSettingsOriginalColorVal').textContent = o.originalColor;
        $('obsSettingsTransColor').value = o.translationColor;
        $('obsSettingsTransColorVal').textContent = o.translationColor;
        $('obsSettingsOutlineColor').value = o.outlineColor;
        $('obsSettingsOutlineColorVal').textContent = o.outlineColor;
        $('obsSettingsShadowToggle').checked = !!o.dropShadow;
        $('obsSettingsOutlineWidth').value = String(o.outlineWidth);
        $('obsSettingsOutlineWidthVal').textContent = t('obs_font_size_value', { value: o.outlineWidth });

        $('obsBgModeSelect').value = o.bgMode || 'strip';
        $('obsSettingsBgColor').value = o.bgColor;
        $('obsSettingsBgColorVal').textContent = o.bgColor;
        $('obsSettingsBgOpacity').value = String(o.bgOpacity);
        $('obsSettingsBgOpacityVal').textContent = `${o.bgOpacity}%`;

        $('obsFlowDirSelect').value = o.flowDirection || 'down';
        $('obsAlignmentSelect').value = o.alignment || 'left';
        const maxSentSlider = o.maxSentences === 0 ? OBS_MAX_SENTENCES_SLIDER_MAX : o.maxSentences;
        $('obsSettingsMaxSent').value = String(maxSentSlider);
        $('obsSettingsMaxSentVal').textContent = o.maxSentences === 0
            ? t('obs_max_sentences_unlimited')
            : String(o.maxSentences);
        $('obsSettingsAutoHide').value = String(o.autoHideSeconds);
        $('obsSettingsAutoHideVal').textContent = o.autoHideSeconds === 0
            ? t('obs_auto_hide_off')
            : t('local_seconds_value', { value: o.autoHideSeconds });

        if ($('pageObs').classList.contains('active')) {
            postObsPreviewUpdate();
        }
        syncAllEnhancedSelects();
    }

    // ── Renderers (always render from `draft`) ───────────────────────

    function populateDevicePicker(el, data, selected, kind) {
        const entries = [
            {
                value: '',
                label: data.default?.name
                    ? t(kind + '_device_default', { name: data.default.name })
                    : t(kind + '_device_default_unknown'),
            },
            ...(data.devices || []).map((device) => ({ value: device.id, label: device.name })),
        ];
        if (selected && !entries.some((item) => item.value === selected)) {
            entries.push({ value: selected, label: t('audio_device_missing') });
        }
        populateSelect(el, entries, selected);
        el.disabled = data.available === false;
        el.title = el.disabled ? t('audio_sources_load_failed') : (el.selectedOptions[0]?.textContent || '');
        if (el._customSelect && typeof el._customSelect.sync === 'function') el._customSelect.sync();
    }

    function renderListenSourcePicker() {
        if (!draft) return;
        const split = draft.packs.vrchat;
        const dl = draft.listen;
        const source = split ? 'system' : dl.input;
        const title = t(split ? 'settings_nav_listen' : 'settings_nav_audio');
        $('navListenLabel').textContent = title;
        $('listenPageTitle').textContent = title;
        const icon = { system: 'volume-2', microphone: 'mic', mix: 'blend' }[source];
        document.querySelectorAll('#navListen use, #pageListen .page-title-badge use')
            .forEach((el) => el.setAttribute('href', 'icons/lucide-sprite.svg#' + icon));
        $('listenInputSeg').hidden = split;
        setSegActive('listenInputSeg', source);
        $('listenDesktopField').hidden = source === 'microphone';
        $('listenMicField').hidden = source === 'system';
        $('listenMixHint').hidden = source !== 'mix';
        $('listenRememberRow').hidden = split;
        $('listenRememberToggle').checked = dl.remember;
        populateDevicePicker($('listenMicSelect'), state.microphones, dl.microphone_device_id, 'microphone');

        const mode = dl.desktop_mode;
        setSegActive('listenSourceModeSeg', mode);
        $('listenSourceSelect').setAttribute('aria-labelledby', mode === 'output' ? 'listenModeOutputBtn' : 'listenModeWindowBtn');
        setButtonDisabledState(
            $('listenModeWindowBtn'),
            state.windows.available === false,
            t('audio_window_unsupported'),
        );
        if (mode === 'output') {
            populateDevicePicker($('listenSourceSelect'), state.outputs, dl.output_device_id, 'output');
        } else {
            $('listenSourceSelect').disabled = state.windows.available === false;
            const wins = state.windows.windows || [];
            const entries = [
                { value: '', label: t('audio_choose_window') },
                ...wins.map((w, idx) => {
                    const exe = String(w.executable || '').split(/[\\/]/).pop();
                    return { value: String(idx), label: `[${exe}] ${w.title}` };
                }),
            ];
            const idx = wins.findIndex((w) => w.hwnd === dl.window?.hwnd && w.created === dl.window?.created);
            const missing = idx < 0 && dl.window;
            if (missing) entries.push({ value: 'missing', label: t('audio_window_missing') });
            const select = $('listenSourceSelect');
            populateSelect(select, entries, missing ? 'missing' : idx >= 0 ? String(idx) : '');
            select.title = select.disabled ? t('audio_window_unsupported') : select.selectedOptions[0]?.textContent || '';
        }
    }

    function buildTranslationModeOptions() {
        const cfg = state.uiConfig || {};
        const isOffline = !!cfg.offline_mode;
        const isDirect = draft.account.mode !== 'relay';
        const ready = computeByokReady();
        const llmReady = isOffline ? false : (isDirect ? ready.llm : !!cfg.llm_refine_available);
        const keyReason = t('disabled_reason_configure_key_in_account');
        const offlineReason = t('disabled_reason_offline_mode');
        return [
            {
                value: 'fast',
                label: t('translation_mode_fast'),
                hidden: isOffline && !cfg.offline_models?.translation,
                disabled: false,
            },
            {
                value: 'hybrid',
                label: t('translation_mode_hybrid'),
                hidden: isOffline,
                disabled: isDirect && !llmReady,
                disabledReason: isOffline ? offlineReason : keyReason,
            },
            {
                value: 'accurate',
                label: t('translation_mode_accurate'),
                hidden: isOffline,
                disabled: isDirect && !llmReady,
                disabledReason: isOffline ? offlineReason : keyReason,
            },
            {
                value: 'off',
                label: t('translation_mode_off'),
                hidden: false,
                disabled: false,
            },
        ];
    }

    function renderListenTranslationModePicker() {
        const host = $('listenTranslationModeHost');
        if (!host || !draft) return;
        const hadFocus = host.contains(document.activeElement);
        const modes = buildTranslationModeOptions();
        if (listenTransModePicker && typeof listenTransModePicker.close === 'function') {
            listenTransModePicker.close();
        }
        host.replaceChildren();
        listenTransModePicker = settingsUi.buildCustomSelect(modes, {
            value: ['fast', 'hybrid', 'accurate', 'off'].includes(draft.listen.translation_mode)
                ? draft.listen.translation_mode
                : 'hybrid',
            ariaLabelledBy: 'listenTranslationModeLabel',
            onChange: (val) => {
                draft.listen.translation_mode = val;
                renderListenCustomizeState();
                renderListenLocalStatus();
                syncDirtyState();
            },
        });
        host.appendChild(listenTransModePicker);
        if (hadFocus && listenTransModePicker.trigger && !listenTransModePicker.trigger.disabled) {
            try { listenTransModePicker.trigger.focus({ preventScroll: true }); } catch (_) { listenTransModePicker.trigger.focus(); }
        }
    }

    function renderLocalTranslationModePicker() {
        const host = $('localTranslationModeHost');
        if (!host || !draft) return;
        const hadFocus = host.contains(document.activeElement);
        const modes = buildTranslationModeOptions();
        if (localTransModePicker && typeof localTransModePicker.close === 'function') {
            localTransModePicker.close();
        }
        host.replaceChildren();
        const currentVal = draft.listen.provider === 'local'
            ? draft.listen.translation_mode
            : (draft.listen.local_translation_mode || 'hybrid');
        localTransModePicker = settingsUi.buildCustomSelect(modes, {
            value: ['fast', 'hybrid', 'accurate', 'off'].includes(currentVal) ? currentVal : 'hybrid',
            ariaLabelledBy: 'localTranslationModeLabel',
            onChange: (val) => {
                draft.listen.local_translation_mode = val;
                if (draft.listen.provider === 'local') {
                    draft.listen.translation_mode = val;
                    renderListenLocalStatus();
                }
                renderSpeakSection();
                syncDirtyState();
            },
        });
        host.appendChild(localTransModePicker);
        if (hadFocus && localTransModePicker.trigger && !localTransModePicker.trigger.disabled) {
            try { localTransModePicker.trigger.focus({ preventScroll: true }); } catch (_) { localTransModePicker.trigger.focus(); }
        }
    }

    function renderSpeakGeminiTransModePicker() {
        const host = $('speakGeminiTransModeHost');
        if (!host || !draft) return;
        const hadFocus = host.contains(document.activeElement);
        const modes = buildTranslationModeOptions().filter((opt) => opt.value !== 'off');
        if (speakTransModePicker && typeof speakTransModePicker.close === 'function') {
            speakTransModePicker.close();
        }
        host.replaceChildren();
        speakTransModePicker = settingsUi.buildCustomSelect(modes, {
            value: ['fast', 'hybrid', 'accurate'].includes(draft.speak.gemini_translation_mode)
                ? draft.speak.gemini_translation_mode
                : 'fast',
            ariaLabelledBy: 'speakGeminiTransModeLabel',
            disabled: draft.speak.mode === 'asr_only',
            onChange: (val) => {
                draft.speak.gemini_translation_mode = val;
                renderSpeakCustomizeState();
                syncDirtyState();
            },
        });
        host.appendChild(speakTransModePicker);
        if (hadFocus && speakTransModePicker.trigger && !speakTransModePicker.trigger.disabled) {
            try { speakTransModePicker.trigger.focus({ preventScroll: true }); } catch (_) { speakTransModePicker.trigger.focus(); }
        }
    }

    function renderSpeakCustomizeState() {
        if (!draft) return;
        const isGemini = draft.speak.asr_provider === 'gemini';
        const customized = isCurrentSpeakCustomized();
        const btn = $('speakCustomizeBtn');
        if (btn) {
            btn.hidden = !isGemini;
            btn.classList.toggle('active', isGemini && speakCustomizeExpanded);
            btn.setAttribute('aria-expanded', String(isGemini && speakCustomizeExpanded));
        }
        const dot = $('speakCustomizedDot');
        if (dot) dot.hidden = !isGemini || !customized;
        const subfields = $('speakCloudSubfields');
        if (subfields) subfields.hidden = !isGemini || !speakCustomizeExpanded;
        const footer = $('speakCustomizeFooter');
        if (footer) footer.hidden = !isGemini || !customized;
        renderTierBadges();
    }

    function renderListenCustomizeState() {
        if (!draft) return;
        const provider = draft.listen.provider || 'soniox';
        const isCloud = provider !== 'local';
        const customized = isCurrentListenCustomized();
        const btn = $('listenCustomizeBtn');
        if (btn) {
            btn.hidden = !isCloud;
            btn.classList.toggle('active', isCloud && listenCustomizeExpanded);
            btn.setAttribute('aria-expanded', String(isCloud && listenCustomizeExpanded));
        }
        const dot = $('listenCustomizedDot');
        if (dot) dot.hidden = !isCloud || !customized;
        const subfields = $('listenCloudSubfields');
        if (subfields) subfields.hidden = !isCloud || !listenCustomizeExpanded;
        const footer = $('listenCustomizeFooter');
        if (footer) footer.hidden = !isCloud || !customized;
        renderTierBadges();
    }

    function renderListenSection() {
        if (!draft) return;
        const cfg = state.uiConfig || {};
        const dl = draft.listen;
        const vrchatOn = !!draft.packs.vrchat;

        // Unified mode (VRChat pack off) has no on/off switch — always active.
        $('listenMasterPill').hidden = !vrchatOn;
        $('listenEnabledToggle').checked = !!dl.enabled;
        $('listenMasterLabel').textContent = dl.enabled ? t('settings_enabled') : t('settings_disabled');
        const listenEffectiveOn = !vrchatOn || dl.enabled;
        $('navListenDot').className = `nav-status-dot ${listenEffectiveOn && !cfg.recognition_paused ? 'on' : ''}`;

        const provider = dl.provider || 'soniox';
        setSegActive('listenProviderSeg', provider);

        const isRelay = draft.account.mode === 'relay';
        const isOffline = !!cfg.offline_mode;
        const ready = computeByokReady();
        const keyReason = t('disabled_reason_configure_key_in_account');
        const offlineReason = t('disabled_reason_offline_mode');

        setButtonDisabledState(
            $('listenProviderSonioxBtn'),
            isOffline || (!isRelay && !ready.soniox),
            isOffline ? offlineReason : keyReason,
        );
        setButtonDisabledState(
            $('listenProviderGeminiBtn'),
            isOffline || (!isRelay && !ready.gemini),
            isOffline ? offlineReason : keyReason,
        );
        setButtonDisabledState($('listenProviderLocalBtn'), false, '');

        renderDeploymentTag();
        renderListenLocalStatus();

        const modelInfo = (cfg.provider_models || {})[provider];
        const modelOptions = modelInfo && Array.isArray(modelInfo.options) ? modelInfo.options : [];
        const showModel = provider !== 'local' && modelOptions.length > 1;
        $('listenModelRow').hidden = !showModel;
        if (showModel) {
            const selectedModel = modelOptions.some((m) => m.id === dl.model)
                ? dl.model
                : (modelInfo.current || SettingsPolicy.defaultProviderModel(cfg.provider_models, provider) || modelOptions[0].id);
            populateSelect(
                $('listenModelSelect'),
                modelOptions.map((m) => ({
                    value: m.id,
                    label: SettingsPolicy.formatProviderModelLabel(m, {
                        t,
                        lang: (window.I18N && window.I18N.lang) || 'en',
                    }),
                })),
                selectedModel,
            );
        }

        const languages = cfg.provider_languages?.[provider] || cfg.languages;
        if (langCatalog) langCatalog.setCodes(languages);
        const twoWaySupported = provider !== 'gemini'
            && (provider !== cfg.provider || cfg.capabilities?.two_way_translation !== false);
        const twoWayBtn = $('listenLangModeTwoWayBtn');
        if (twoWayBtn) twoWayBtn.hidden = !twoWaySupported;
        const effectiveLangMode = (dl.lang_mode === 'two_way' && !twoWaySupported)
            ? 'one_way'
            : (dl.lang_mode || 'one_way');
        setSegActive('listenLangModeSeg', effectiveLangMode);
        const oneWayRow = $('listenOneWayLangRow');
        const twoWayRow = $('listenTwoWayLangRow');
        if (oneWayRow) oneWayRow.hidden = effectiveLangMode !== 'one_way';
        if (twoWayRow) twoWayRow.hidden = effectiveLangMode !== 'two_way';
        mountStarredLangPicker('listenTargetLangHost', dl.target_lang || 'zh', {
            fallback: 'zh',
            onChange: (lang) => {
                draft.listen.target_lang = lang;
                syncDirtyState();
            },
        });
        mountStarredLangPicker('listenTargetLang1Host', dl.target_lang_1 || 'en', {
            fallback: 'en',
            onChange: (lang) => {
                draft.listen.target_lang_1 = lang;
                syncDirtyState();
            },
        });
        mountStarredLangPicker('listenTargetLang2Host', dl.target_lang_2 || 'zh', {
            fallback: 'zh',
            onChange: (lang) => {
                draft.listen.target_lang_2 = lang;
                syncDirtyState();
            },
        });

        renderListenTranslationModePicker();
        renderLocalTranslationModePicker();
        renderListenCustomizeState();

        const labelsSupported = provider === 'soniox' && (cfg.provider === provider
            ? cfg.speaker_diarization_enabled !== false : cfg.soniox_diarization_available !== false);
        const speakerReason = provider !== 'soniox'
            ? t('disabled_reason_speaker_labels_soniox')
            : t('disabled_reason_speaker_labels_env');
        setTileDisabledState(
            $('listenSpeakerLabelsTile'),
            $('listenSpeakerLabelsToggle'),
            !labelsSupported,
            speakerReason,
        );
        $('listenSpeakerLabelsToggle').checked = labelsSupported && !!dl.speaker_labels;
        setSegActive('listenFlowDirSeg', dl.flow_dir || 'up');

        $('listenSegmentModeRow').hidden = provider !== 'soniox'
            || (provider === cfg.provider && cfg.capabilities?.segment_mode === false);
        $('listenSegmentModeSelect').value = dl.segment_mode || 'punctuation';
        $('listenInterruptRepairRow').hidden = !labelsSupported
            || (provider === cfg.provider && !cfg.interrupt_repair_supported);
        $('listenInterruptRepairToggle').checked = !!dl.interrupt_repair;

        setTileDisabledState(
            $('listenSleepSilenceTile'),
            $('listenSleepSilenceRange'),
            provider === 'local',
            t('disabled_reason_sleep_local'),
        );
        const listenSleepSeconds = provider === 'local'
            ? 0
            : (dl.sleep_on_silence ? normalizeSleepIdleSeconds(dl.sleep_idle_seconds, LISTEN_SLEEP_DEFAULT_SECONDS) : 0);
        renderSleepIdleSlider(
            $('listenSleepSilenceRange'),
            $('listenSleepSilenceOut'),
            $('listenSleepSilenceDefaultMark'),
            listenSleepSeconds,
            LISTEN_SLEEP_DEFAULT_SECONDS,
        );
        $('listenAutoRestartToggle').checked = !!dl.auto_restart;
        const usageCard = $('listenUsageProtectionCard');
        if (usageCard) {
            usageCard.hidden = provider !== 'soniox';
        }
        const maxSessionSec = normalizeUsageLimitSeconds(
            dl.max_session_seconds,
            USAGE_MAX_SESSION_DEFAULT_SECONDS,
        );
        const maxSameLangSec = normalizeUsageLimitSeconds(
            dl.max_same_lang_seconds,
            USAGE_MAX_SAME_LANG_DEFAULT_SECONDS,
        );
        renderUsageLimitSlider(
            $('listenMaxSessionDurationRange'),
            $('listenMaxSessionDurationOut'),
            $('listenMaxSessionDurationDefaultMark'),
            maxSessionSec,
            USAGE_MAX_SESSION_DEFAULT_SECONDS,
        );
        renderUsageLimitSlider(
            $('listenMaxSameLangDurationRange'),
            $('listenMaxSameLangDurationOut'),
            $('listenMaxSameLangDurationDefaultMark'),
            maxSameLangSec,
            USAGE_MAX_SAME_LANG_DEFAULT_SECONDS,
        );
        if (provider === 'soniox' && pendingFocusKey && FOCUS_TARGET_ELEMENT_IDS[pendingFocusKey]) {
            const key = pendingFocusKey;
            if (applySettingFocusHighlight(key)) {
                pendingFocusKey = '';
            }
        }
        $('listenOscToggle').checked = !!dl.osc_enabled;
        $('listenOscRow').hidden = !vrchatOn;
        const listenDisplayCard = $('listenDisplayCard');
        if (listenDisplayCard) listenDisplayCard.hidden = !vrchatOn;
        const displayCardTitle = $('listenDisplayCardTitle');
        if (displayCardTitle) {
            if (vrchatOn) {
                displayCardTitle.textContent = t('settings_card_display_chatbox');
            } else {
                const translated = t('settings_card_display');
                displayCardTitle.textContent = (translated && translated !== 'settings_card_display')
                    ? translated
                    : ((window.I18N && window.I18N.lang === 'zh') ? '显示' : 'Display');
            }
        }

        renderListenSourcePicker();
        syncAllEnhancedSelects();
    }

    function syncVadControls() {
        const c = draft?.speak || {};
        const provider = c.asr_provider || 'qwen';
        const isGemini = provider === 'gemini';
        const isQwen = provider === 'qwen';
        const isSelf = isSelfHosted(provider);

        // VAD toggle is fixed per engine (always OFF for Gemini, always ON for Qwen & self-hosted).
        const vadToggle = $('speakVadEnabledToggle');
        if (vadToggle) {
            vadToggle.checked = !isGemini;
            vadToggle.disabled = true;
        }
        const vadTile = $('speakVadEnabledTile');
        const vadToggleReason = isGemini
            ? t('disabled_reason_vad_gemini')
            : t('disabled_reason_vad_fixed_on');
        if (vadTile) {
            vadTile.classList.add('is-mode-disabled');
            vadTile.setAttribute('aria-disabled', 'true');
            vadTile.title = vadToggleReason;
        }

        const vadParamsDisabled = !isQwen;
        const vadParamsReason = isGemini
            ? t('disabled_reason_vad_gemini')
            : (isSelf ? t('disabled_reason_vad_self_hosted') : '');
        const silenceRange = $('speakVadSilenceRange');
        const silenceCard = $('speakVadSilenceCard');
        if (silenceRange) silenceRange.disabled = vadParamsDisabled;
        if (silenceCard) {
            silenceCard.classList.toggle('is-mode-disabled', vadParamsDisabled);
            silenceCard.setAttribute('aria-disabled', String(vadParamsDisabled));
            silenceCard.title = vadParamsReason;
        }
        const thresholdRange = $('speakVadThresholdRange');
        const thresholdCard = $('speakVadThresholdCard');
        if (thresholdRange) thresholdRange.disabled = vadParamsDisabled;
        if (thresholdCard) {
            thresholdCard.classList.toggle('is-mode-disabled', vadParamsDisabled);
            thresholdCard.setAttribute('aria-disabled', String(vadParamsDisabled));
            thresholdCard.title = vadParamsReason;
        }

        // Tail protection is needed and editable across ALL engines.
        const tailRange = $('speakTailProtectionRange');
        const tailCard = $('speakTailProtectionCard');
        if (tailRange) tailRange.disabled = false;
        if (tailCard) {
            tailCard.classList.remove('is-mode-disabled');
            tailCard.setAttribute('aria-disabled', 'false');
            tailCard.title = '';
        }

        // Hotwords only apply to Qwen.
        const hotwordsDisabled = !isQwen;
        const hotwordsReason = hotwordsDisabled ? t('disabled_reason_qwen_only') : '';
        const hwToggle = $('speakHotwordsEnabledToggle');
        const hwTile = $('speakHotwordsEnabledTile');
        const hwInput = $('speakHotwordsInput');
        const hwCard = $('speakHotwordsCard');
        if (hwToggle) hwToggle.disabled = hotwordsDisabled;
        if (hwTile) {
            hwTile.classList.toggle('is-mode-disabled', hotwordsDisabled);
            hwTile.setAttribute('aria-disabled', String(hotwordsDisabled));
            hwTile.title = hotwordsReason;
        }
        if (hwInput) hwInput.disabled = hotwordsDisabled;
        if (hwCard) {
            hwCard.classList.toggle('is-mode-disabled', hotwordsDisabled);
            hwCard.setAttribute('aria-disabled', String(hotwordsDisabled));
            hwCard.title = hotwordsReason;
        }
    }

    function renderSpeakStatus() {
        const c = draft.speak;
        const st = state.speak?.status || {};
        let dotClass = '';
        if (st.state === 'error' && st.error) dotClass = 'error';
        else if (c.enabled && st.muted_by_vrchat) dotClass = 'muted';
        else if (c.enabled && !st.paused) dotClass = 'on';
        $('navSpeakDot').className = `nav-status-dot ${dotClass}`;
    }

    function renderSpeakSection() {
        if (!draft) return;
        const vrchatOn = !!draft.packs.vrchat;
        $('navSpeak').hidden = !vrchatOn;
        if (!vrchatOn && $('pageSpeak').classList.contains('active')) {
            selectSection('listen');
        }

        const c = draft.speak;
        $('speakEnabledToggle').checked = !!c.enabled;
        $('speakMasterLabel').textContent = c.enabled ? t('settings_enabled') : t('settings_disabled');
        renderSpeakStatus();

        populateDevicePicker($('speakMicSelect'), state.microphones, c.microphone_device_id, 'microphone');

        const provider = c.asr_provider || 'qwen';
        const isAsrOnly = c.mode === 'asr_only';
        const isRelay = draft.account.mode === 'relay';
        const isOffline = !!state.uiConfig?.offline_mode;
        const ready = computeByokReady();
        const keyReason = t('disabled_reason_configure_key_in_account');
        const offlineReason = t('disabled_reason_offline_mode');

        const qwenNeedsLlm = !isAsrOnly;
        const byokKnown = byokLoaded && uiConfigLoaded;
        const qwenDisabled = isOffline || (byokKnown && !isRelay && (!ready.dashscope || (qwenNeedsLlm && !ready.llm)));
        const geminiDisabled = isOffline || (byokKnown && !isRelay && !ready.gemini);
        setButtonDisabledState($('speakAsrQwenBtn'), qwenDisabled, isOffline ? offlineReason : keyReason);
        setButtonDisabledState($('speakAsrGeminiBtn'), geminiDisabled, isOffline ? offlineReason : keyReason);
        setButtonDisabledState($('speakAsrSelfHostedBtn'), false, '');

        setSegActive('speakAsrProviderSeg', isSelfHosted(provider) ? 'self_hosted' : provider);
        renderDeploymentTag();
        renderTierBadges();
        $('speakMoreDetails').hidden = false;

        const speakPills = $('speakSelfHostedPills');
        if (isSelfHosted(provider)) {
            const localMode = draft.listen.local_translation_mode || 'hybrid';
            const llmAvailable = isRelay ? !!state.uiConfig?.llm_refine_available : ready.llm;
            const speakMtNeeded = !isAsrOnly
                && localMode !== 'off'
                && !(localMode === 'accurate' && llmAvailable);
            renderModelStatus(speakPills, true, !speakMtNeeded);
        } else if (!isRelay && !isOffline && byokLoaded && uiConfigLoaded) {
            const missing = [];
            if (provider === 'qwen') {
                if (!ready.dashscope) missing.push('DashScope');
                if (qwenNeedsLlm && !ready.llm) missing.push('LLM');
            } else if (provider === 'gemini' && !ready.gemini) {
                missing.push('Gemini');
            }
            renderByokMissingStatus(speakPills, missing);
        } else if (speakPills) {
            speakPills.hidden = true;
            speakPills.replaceChildren();
        }

        setSegActive('speakModeSeg', c.mode || 'translate');

        const activeSpeakLangList = (typeof LanguageCatalog !== 'undefined' && typeof LanguageCatalog.getSpeakLanguages === 'function')
            ? LanguageCatalog.getSpeakLanguages(provider, state.uiConfig?.provider_languages)
            : speakLangList;

        mountStarredLangPicker('speakSourceLangHost', c.source_language || 'auto', {
            customLanguages: activeSpeakLangList,
            fallback: 'auto',
            specialOptions: [{ value: 'auto', label: t('speak_lang_auto') }],
            onChange: (val) => { draft.speak.source_language = val; syncDirtyState(); },
        });

        const primaryVal = c.smart_target_primary ? SMART_VALUE : (c.target_language || 'en');
        mountStarredLangPicker('speakTargetLangHost', primaryVal, {
            customLanguages: activeSpeakLangList,
            fallback: 'en',
            specialOptions: [{
                value: SMART_VALUE,
                label: `✨ ${t('speak_lang_smart_primary')}`,
                desc: t('speak_lang_smart_primary_desc'),
            }],
            onChange: (val) => {
                if (val === SMART_VALUE) {
                    draft.speak.smart_target_primary = true;
                } else {
                    draft.speak.smart_target_primary = false;
                    draft.speak.target_language = val;
                }
                renderSpeakSection();
                syncDirtyState();
            },
        });
        const primaryNote = $('speakSmartPrimaryNote');
        if (primaryNote) {
            primaryNote.hidden = !c.smart_target_primary;
            if (c.smart_target_primary) {
                primaryNote.textContent = t('speak_lang_smart_hint', { lang: formatSpeakLangName('en') });
            }
        }

        $('speakFallbackLangLabel').textContent = LanguageCatalog.fallbackLabel(c, t);
        mountStarredLangPicker('speakFallbackLangHost', c.fallback_language || '', {
            customLanguages: activeSpeakLangList,
            fallback: '',
            specialOptions: [{ value: '', label: t('speak_fallback_none') }],
            onChange: (val) => { draft.speak.fallback_language = val; renderSpeakSection(); syncDirtyState(); },
        });

        const secondaryVal = c.smart_target_secondary ? SMART_VALUE : (c.secondary_target_language || '');
        mountStarredLangPicker('speakSecondaryLangHost', secondaryVal, {
            customLanguages: activeSpeakLangList,
            fallback: '',
            specialOptions: [
                { value: '', label: t('speak_lang_none') },
                {
                    value: SMART_VALUE,
                    label: `✨ ${t('speak_lang_smart_secondary')}`,
                    desc: t('speak_lang_smart_secondary_desc'),
                },
            ],
            onChange: (val) => {
                if (val === SMART_VALUE) {
                    draft.speak.smart_target_secondary = true;
                } else {
                    draft.speak.smart_target_secondary = false;
                    draft.speak.secondary_target_language = val;
                }
                renderSpeakSection();
                syncDirtyState();
            },
        });
        const secondaryNote = $('speakSmartSecondaryNote');
        if (secondaryNote) {
            secondaryNote.hidden = !c.smart_target_secondary;
            if (c.smart_target_secondary) {
                secondaryNote.textContent = t('speak_lang_smart_secondary_hint');
            }
        }

        $('speakShowSelfMainToggle').checked = c.show_self_in_main !== false;
        $('speakShowSelfOverlayToggle').checked = c.show_self_in_overlay !== false;
        $('speakShowSelfObsToggle').checked = !!c.show_self_in_obs;
        $('speakShowOriginalToggle').checked = !!c.show_original_in_chatbox;
        $('speakFollowMuteToggle').checked = !!c.follow_vrchat_mute;
        $('sharedSensitiveFilterToggle').checked = !!draft.shared.sensitive_filter;
        $('sharedSensitiveNoticeToggle').checked = !!draft.shared.sensitive_notice_disabled;

        $('speakVadEnabledToggle').checked = provider !== 'gemini';
        $('speakHotwordsEnabledToggle').checked = c.hotwords_enabled !== false;
        $('speakRemoveTrailingPeriodToggle').checked = !!c.remove_trailing_period;
        syncVadControls();
        renderLinearRangeSlider(
            $('speakVadThresholdRange'),
            $('speakVadThresholdOut'),
            $('speakVadThresholdDefaultMark'),
            c.vad_threshold ?? 0.5,
            (v) => v.toFixed(2),
        );
        renderLinearRangeSlider(
            $('speakVadSilenceRange'),
            $('speakVadSilenceOut'),
            $('speakVadSilenceDefaultMark'),
            c.vad_silence_duration ?? 0.8,
            (v) => `${v.toFixed(1)} s`,
        );
        renderLinearRangeSlider(
            $('speakTailProtectionRange'),
            $('speakTailProtectionOut'),
            $('speakTailProtectionDefaultMark'),
            c.tail_protection_ms ?? 200,
            (v) => `${v} ms`,
        );
        setSegActive('speakFormalitySeg', c.formality || 'medium');
        const cfg = state.uiConfig || {};
        const geminiModelInfo = (cfg.provider_models || {}).gemini;
        const geminiModelOptions = geminiModelInfo && Array.isArray(geminiModelInfo.options)
            ? geminiModelInfo.options
            : [];
        const showSpeakModel = provider === 'gemini' && geminiModelOptions.length > 1;
        const speakModelRow = $('speakModelRow');
        if (speakModelRow) speakModelRow.hidden = !showSpeakModel;
        if (showSpeakModel) {
            const selectedSpeakModel = geminiModelOptions.some((m) => m.id === c.gemini_model)
                ? c.gemini_model
                : (geminiModelInfo.current || SettingsPolicy.defaultProviderModel(cfg.provider_models, 'gemini') || geminiModelOptions[0].id);
            populateSelect(
                $('speakModelSelect'),
                geminiModelOptions.map((m) => ({
                    value: m.id,
                    label: SettingsPolicy.formatProviderModelLabel(m, {
                        t,
                        lang: (window.I18N && window.I18N.lang) || 'en',
                    }),
                })),
                selectedSpeakModel,
            );
        }
        renderSpeakGeminiTransModePicker();
        renderSpeakCustomizeState();
        const speakSleepDisabled = isSelfHosted(provider);
        setTileDisabledState(
            $('speakSleepSilenceTile'),
            $('speakSleepSilenceRange'),
            speakSleepDisabled,
            t('disabled_reason_sleep_local'),
        );
        renderSleepIdleSlider(
            $('speakSleepSilenceRange'),
            $('speakSleepSilenceOut'),
            $('speakSleepSilenceDefaultMark'),
            speakSleepDisabled
                ? 0
                : normalizeSleepIdleSeconds(c.sleep_idle_seconds, SPEAK_SLEEP_DEFAULT_SECONDS),
            SPEAK_SLEEP_DEFAULT_SECONDS,
        );
        if (document.activeElement !== $('speakHotwordsInput')) {
            $('speakHotwordsInput').value = c.hotwords || '';
        }

        const asrOnlyReason = t('disabled_reason_asr_only');
        const isQwen = provider === 'qwen';
        const isSelf = isSelfHosted(provider);
        const geminiUsesLlm = provider === 'gemini' && (c.gemini_translation_mode === 'hybrid' || c.gemini_translation_mode === 'accurate');
        const selfUsesLlm = isSelf && (draft.listen.local_translation_mode === 'hybrid' || draft.listen.local_translation_mode === 'accurate');
        const formalityUsesLlm = isQwen || geminiUsesLlm || selfUsesLlm;
        document.querySelectorAll('.speak-translate-only').forEach((el) => {
            el.hidden = false;
            const isFormalityCard = el.id === 'speakFormalityCard';
            const disabled = isAsrOnly || (isFormalityCard && !formalityUsesLlm);
            const reason = isAsrOnly
                ? asrOnlyReason
                : (isFormalityCard && !formalityUsesLlm ? t('disabled_reason_tone_llm_only') : '');
            el.classList.toggle('is-mode-disabled', disabled);
            el.setAttribute('aria-disabled', String(disabled));
            el.title = reason;
            el.querySelectorAll('button, input, select, textarea').forEach((ctrl) => {
                ctrl.disabled = disabled;
            });
        });
        syncVadControls();
        syncAllEnhancedSelects();
    }

    function renderOutputSection() {
        if (!draft) return;
        const cfg = state.uiConfig || {};
        const out = draft.output;
        $('outputThemeChromaBtn').hidden = !cfg.enable_chroma_theme;
        applyThemeVisual(out.theme);
        $('outputAlwaysOnTopToggle').checked = !!out.always_on_top;
        $('outputCjkFontToggle').checked = !!out.cjk_font;
        setTileDisabledState($('outputCjkFontTile'), $('outputCjkFontToggle'), false, '');
        const uiLangSelect = $('outputUiLangSelect');
        if (uiLangSelect) uiLangSelect.value = loadStoredUiLang();

        $('outputListenOverlayToggle').checked = !!out.listen_overlay;
        setTileDisabledState(
            $('outputDesktopOverlayCard'),
            $('outputListenOverlayToggle'),
            !state.overlayAvailable,
            t('disabled_reason_overlay_unavailable'),
        );

        $('outputListenVrToggle').checked = !!out.vr_overlay;
        setTileDisabledState(
            $('outputVrRow'),
            $('outputListenVrToggle'),
            !state.vrOverlayAvailable,
            t('disabled_reason_vr_overlay_unavailable'),
        );
        $('outputVrAttachSelect').value = out.vr_attach_mode || 'body';
        $('outputVrAttachSelect').disabled = !state.vrOverlayAvailable;
        $('outputVrResetBtn').disabled = !state.vrOverlayAvailable;

        const vrchatOn = !!draft.packs.vrchat;
        $('outputVrRow').hidden = !vrchatOn;

        $('outputLearningCard').hidden = !draft.packs.learning;
        const languageList = $('outputLearningLanguages');
        languageList.replaceChildren();
        for (const { code, labelKey } of LearningLanguages.LANGUAGES) {
            const label = document.createElement('label');
            label.className = 'toggle-tile';
            const title = document.createElement('span');
            title.className = 'tile-text';
            const titleInner = document.createElement('span');
            titleInner.className = 'tile-label';
            titleInner.textContent = t(labelKey);
            title.appendChild(titleInner);
            const input = document.createElement('input');
            input.type = 'checkbox';
            input.className = 'switch-input';
            input.dataset.learningLang = code;
            input.checked = draft.learning[code];
            input.addEventListener('change', () => {
                draft.learning[code] = input.checked;
                syncDirtyState();
            });
            label.append(title, input);
            languageList.append(label);
        }
        syncAllEnhancedSelects();
    }

    function renderTranscriptSection() {
        if (!draft) return;
        const cfg = state.uiConfig || {};
        const out = draft.output;
        const transcriptOn = !!draft.packs.transcript;
        $('navTranscript').hidden = !transcriptOn;
        if (!transcriptOn && $('pageTranscript').classList.contains('active')) {
            selectSection('listen');
        }
        $('outputTranscriptAutoSaveToggle').checked = !!out.transcript_auto_save;
        $('outputTranscriptFormatSelect').value = out.transcript_format || 'srt';
        const transcriptDir = cfg.transcript_settings?.directory || '';
        $('outputTranscriptFolder').textContent = transcriptDir;
        $('outputTranscriptFolderActions').hidden = !cfg.transcript_desktop_available;
        $('outputTranscriptFolderField').hidden = !transcriptDir && !cfg.transcript_desktop_available;
        syncAllEnhancedSelects();
    }

    function refreshVisibleBalance() {
        hostedBalance.showAccountBalance(!state.uiConfig?.offline_mode
            && draft?.account.mode === 'relay' && hostedAccount.isSignedIn());
    }

    function renderByokStatusBadge(hostId, ready, hasUiOverride, hasEnv) {
        const host = $(hostId);
        if (!host) return;
        host.replaceChildren();
        let labelKey = 'status_not_configured';
        let variant = 'missing';
        if (ready) {
            variant = 'ok';
            labelKey = hasUiOverride ? 'api_key_source_local' : (hasEnv ? 'api_key_source_env' : 'status_ready');
        }
        host.appendChild(createStatusPill(t(labelKey), variant));
    }

    function setInputIfIdle(id, value, placeholder = null) {
        const el = $(id);
        if (!el) return;
        if (document.activeElement !== el) {
            el.value = value == null ? '' : String(value);
        }
        if (placeholder !== null) {
            el.placeholder = placeholder;
        }
    }

    function renderAccountSection() {
        if (!draft) return;
        const cfg = state.uiConfig || {};
        const relayAvail = !!cfg.relay_available;
        const offlineHint = $('accountOfflineHint');
        if (offlineHint) {
            offlineHint.hidden = !cfg.offline_mode;
            offlineHint.textContent = cfg.offline_mode ? t('offline_api_locked_hint') : '';
        }
        $('accountModeCard').hidden = !relayAvail || !!cfg.offline_mode;
        setSegActive('accountModeSeg', draft.account.mode || 'direct');
        renderAnnouncementsNav();
        $('accountHostedCard').hidden = !relayAvail || draft.account.mode !== 'relay' || !!cfg.offline_mode;
        const signedIn = hostedAccount.isSignedIn();
        for (const id of ['accountRedeemRow', 'copyInviteButton', 'openUserWebButton', 'logoutButton']) {
            $(id).hidden = !signedIn;
        }
        document.querySelector('.account-usage').hidden = !signedIn;
        hostedAccount.updateSection();

        const byokSection = $('accountByokSection');
        byokSection.hidden = !!cfg.offline_mode || draft.account.mode === 'relay';
        if (byokSection.hidden) return;
        const dashscopeCard = $('byokDashscopeTitle')?.closest('.byok-group-card');
        if (dashscopeCard) dashscopeCard.hidden = !draft.packs.vrchat;

        const b = draft.byok;
        const env = state.byok?.env || {};
        const ready = computeByokReady();

        renderByokStatusBadge('byokSonioxStatus', ready.soniox, !!b.soniox_api_key.trim(), !!env.soniox_api_key_present);
        renderByokStatusBadge('byokGeminiStatus', ready.gemini, !!b.gemini_api_key.trim(), !!env.gemini_api_key_present);
        renderByokStatusBadge('byokDashscopeStatus', ready.dashscope, !!b.dashscope_api_key.trim(), !!env.dashscope_api_key_present);
        renderByokStatusBadge('byokLlmStatus', ready.llm, !!(b.llm_api_key.trim() || b.llm_base_url.trim() || b.llm_model.trim()), !!(env.llm_api_key_present && env.llm_base_url && env.llm_model));

        setInputIfIdle(
            'byokSonioxKey',
            b.soniox_api_key,
            t(env.soniox_api_key_present ? 'api_key_placeholder_env_configured' : 'api_key_placeholder_env_missing', { provider: 'Soniox' }),
        );
        $('byokSonioxRegionField').hidden = !!cfg.soniox_custom_url;
        $('byokSonioxRegion').value = b.soniox_region || 'us';

        setInputIfIdle(
            'byokGeminiKey',
            b.gemini_api_key,
            t(env.gemini_api_key_present ? 'api_key_placeholder_env_configured' : 'api_key_placeholder_env_missing', { provider: 'Gemini' }),
        );

        setInputIfIdle(
            'byokDashscopeKey',
            b.dashscope_api_key,
            t(env.dashscope_api_key_present ? 'api_key_placeholder_env_configured' : 'api_key_placeholder_env_missing', { provider: 'DashScope' }),
        );
        setInputIfIdle(
            'byokDashscopeModel',
            b.dashscope_model,
            env.dashscope_model || 'qwen-audio-3.1-asr-flash-streaming',
        );
        setInputIfIdle(
            'byokDashscopeWsUrl',
            b.dashscope_ws_url,
            env.dashscope_ws_url || t('byok_optional_env_placeholder'),
        );
        $('byokDashscopeIntlToggle').checked = !!draft.speak.use_international_endpoint;

        setInputIfIdle(
            'byokLlmBaseUrl',
            b.llm_base_url,
            env.llm_base_url || 'https://openrouter.ai/api/v1',
        );
        setInputIfIdle(
            'byokLlmKey',
            b.llm_api_key,
            t(env.llm_api_key_present ? 'api_key_placeholder_env_configured' : 'api_key_placeholder_env_missing', { provider: 'LLM' }),
        );
        setInputIfIdle(
            'byokLlmModel',
            b.llm_model,
            env.llm_model || 'openai/gpt-oss-120b:google-vertex',
        );
        setInputIfIdle(
            'byokLlmTemperature',
            b.llm_temperature,
            env.llm_temperature || '0.2',
        );
        setInputIfIdle(
            'byokLlmPromptSuffix',
            b.llm_prompt_suffix,
            env.llm_prompt_suffix || '/no_think',
        );
        setInputIfIdle(
            'byokLlmHeaders',
            b.llm_extra_headers,
            env.llm_extra_headers || '{"X-Custom-Header": "value"}',
        );
        setInputIfIdle(
            'byokLlmExtraJson',
            b.llm_extra_json,
            env.llm_extra_json || '{"provider": {"order": ["google-vertex"]}}',
        );
        syncAllEnhancedSelects();
    }

    async function runByokTest(service) {
        const resultIds = {
            soniox: 'byokSonioxTestResult',
            gemini: 'byokGeminiTestResult',
            dashscope: 'byokDashscopeTestResult',
            llm: 'byokLlmTestResult',
        };
        const btnIds = {
            soniox: 'byokSonioxTestBtn',
            gemini: 'byokGeminiTestBtn',
            dashscope: 'byokDashscopeTestBtn',
            llm: 'byokLlmTestBtn',
        };
        const resultEl = $(resultIds[service]);
        const btn = $(btnIds[service]);
        if (!resultEl || !btn || !draft) return;

        const b = draft.byok;
        const payload = { service };
        if (service === 'soniox') {
            payload.api_key = b.soniox_api_key.trim();
            payload.soniox_region = b.soniox_region;
        } else if (service === 'gemini') {
            payload.api_key = b.gemini_api_key.trim();
        } else if (service === 'dashscope') {
            payload.api_key = b.dashscope_api_key.trim();
            payload.use_international = !!draft.speak.use_international_endpoint;
            payload.ws_url = b.dashscope_ws_url.trim();
            payload.model = b.dashscope_model.trim();
        } else if (service === 'llm') {
            payload.api_key = b.llm_api_key.trim();
            payload.base_url = b.llm_base_url.trim();
            payload.model = b.llm_model.trim();
            payload.extra_headers = b.llm_extra_headers.trim();
            payload.extra_json = b.llm_extra_json.trim();
        }

        btn.disabled = true;
        resultEl.hidden = false;
        resultEl.className = 'byok-test-result testing';
        resultEl.textContent = t('byok_testing');
        try {
            const res = await apiJson('/api/test-key', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload),
            });
            resultEl.className = 'byok-test-result ok';
            resultEl.textContent = t('byok_test_ok', { ms: res.latency_ms ?? 0 });
        } catch (err) {
            resultEl.className = 'byok-test-result error';
            resultEl.textContent = t('byok_test_failed', { error: err.message || String(err) });
        } finally {
            btn.disabled = false;
        }
    }

    function syncOtherVrchatCards() {
        if (!draft) return;
        const vrchatOn = !!draft.packs.vrchat;
        const toolsCard = $('otherVrchatToolsCard');
        const envCard = $('otherEnvChecksCard');
        if (toolsCard) toolsCard.hidden = !vrchatOn;
        if (envCard) envCard.hidden = !vrchatOn;
    }

    function renderAboutSection() {
        if (!draft) return;
        const cfg = state.uiConfig || {};
        $('aboutVersionValue').textContent = cfg.client_version || '—';
        syncOtherVrchatCards();
        const other = draft.other || {};
        const setChk = (id, val) => { const el = $(id); if (el) el.checked = val !== false; };
        setChk('otherDoubleMuteClearToggle', other.double_mute_clear_enabled);
        setChk('otherArabicReshaperToggle', other.enable_arabic_reshaper);
        setChk('otherOscUdpFallbackToggle', other.osc_udp_fallback_enabled);
        setChk('envCheckVrchatRunningToggle', other.env_check_vrchat_running);
        setChk('envCheckUdpPortConflictToggle', other.env_check_udp_port_conflict);
        setChk('envCheckVrchatOscToggle', other.env_check_vrchat_osc);
        setChk('envCheckAcceleratorToggle', other.env_check_accelerator);
        if (pendingFocusKey && FOCUS_TARGET_ELEMENT_IDS[pendingFocusKey]) {
            if (applySettingFocusHighlight(pendingFocusKey)) {
                pendingFocusKey = '';
            }
        }

        const packDefs = [
            { id: 'vrchat', nameKey: 'pack_vrchat_name', descKey: 'pack_vrchat_desc' },
            { id: 'learning', nameKey: 'pack_learning_name', descKey: 'pack_learning_desc' },
            { id: 'obs', nameKey: 'pack_obs_name', descKey: 'pack_obs_desc' },
            { id: 'transcript', nameKey: 'pack_transcript_name', descKey: 'pack_transcript_desc' },
        ];
        const host = $('aboutPacksList');
        host.replaceChildren();
        packDefs.forEach((p) => {
            const tile = document.createElement('label');
            tile.className = 'toggle-tile';
            const textWrap = document.createElement('span');
            textWrap.className = 'tile-text';
            const title = document.createElement('span');
            title.className = 'tile-label';
            title.textContent = t(p.nameKey);
            const desc = document.createElement('span');
            desc.className = 'tile-desc';
            desc.textContent = t(p.descKey);
            textWrap.append(title, desc);
            const toggle = document.createElement('input');
            toggle.type = 'checkbox';
            toggle.className = 'switch-input';
            toggle.checked = !!draft.packs[p.id];
            toggle.addEventListener('change', () => {
                draft.packs[p.id] = toggle.checked;
                renderListenSection();
                renderSpeakSection();
                renderOutputSection();
                renderObsSection();
                renderTranscriptSection();
                renderAccountSection();
                syncOtherVrchatCards();
                syncDirtyState();
            });
            tile.append(textWrap, toggle);
            host.appendChild(tile);
        });
    }

    function renderAllSections() {
        renderListenSection();
        renderSpeakSection();
        renderOutputSection();
        renderObsSection();
        renderTranscriptSection();
        renderAccountSection();
        renderAboutSection();
    }

    // ── Data loading & synchronous initial hydration ─────────────────

    function hydrateFromInitialData() {
        const init = window.__INITIAL_SETTINGS_DATA__;
        if (!init || typeof init !== 'object') return false;
        if (init.uiConfig) {
            state.uiConfig = init.uiConfig;
            uiConfigLoaded = true;
        }
        if (init.audioSource) state.audioSource = init.audioSource;
        if (init.speak) state.speak = init.speak;
        if (init.packs) state.packs = init.packs;
        if (typeof init.oscEnabled === 'boolean') state.oscEnabled = init.oscEnabled;
        if (init.overlay) {
            state.overlayOpen = !!init.overlay.open;
            state.overlayAvailable = !!init.overlay.available;
        }
        if (init.vrOverlay) {
            state.vrOverlayOpen = !!init.vrOverlay.open;
            state.vrOverlayAvailable = !!init.vrOverlay.available;
            if (init.vrOverlay.attach_mode) state.vrAttachMode = init.vrOverlay.attach_mode;
        }
        if (init.learning && init.learning.initialized) {
            state.learning = init.learning.languages;
        }
        if (init.byok) {
            state.byok = init.byok;
            byokLoaded = true;
        }

        baseline = buildSnapshotFromState();
        draft = deepClone(baseline);
        renderAllSections();
        syncDirtyState();
        return true;
    }

    async function loadLocalConfig() {
        if (!draft) return;
        const before = draft.listen.local_config;
        if (await localInference.refreshLocalInferenceStatus() && draft) {
            const config = localInference.getDraft().localConfig;
            if (draft.listen.local_config !== before) return;
            if (before && JSON.stringify(before) !== JSON.stringify(baseline.listen.local_config)) return;
            draft.listen.local_config = config;
            baseline.listen.local_config = deepClone(config);
            renderListenLocalStatus();
            renderSpeakSection();
            syncDirtyState();
        }
    }

    async function loadAll({ preserveDraftIfDirty = false } = {}) {
        const results = await Promise.allSettled([
            apiJson('/ui-config', { cache: 'no-store' }),
            apiJson('/audio-source', { cache: 'no-store' }),
            apiJson('/output-devices', { cache: 'no-store' }),
            apiJson('/audio-windows', { cache: 'no-store' }),
            apiJson('/microphones', { cache: 'no-store' }),
            apiJson('/speak/config', { cache: 'no-store' }),
            apiJson('/feature-packs', { cache: 'no-store' }),
            apiJson('/osc-translation', { cache: 'no-store' }),
            apiJson('/overlay', { cache: 'no-store' }),
            apiJson('/vr-overlay', { cache: 'no-store' }),
            apiJson('/learning-languages', { cache: 'no-store' }),
            apiJson('/byok-config', { cache: 'no-store' }),
        ]);

        if (results[0].status === 'fulfilled') {
            state.uiConfig = results[0].value;
            uiConfigLoaded = true;
        }
        if (results[1].status === 'fulfilled') state.audioSource = results[1].value;
        if (results[2].status === 'fulfilled') state.outputs = results[2].value;
        if (results[3].status === 'fulfilled') state.windows = results[3].value;
        if (results[4].status === 'fulfilled') state.microphones = results[4].value;
        if (results[5].status === 'fulfilled') state.speak = results[5].value;
        if (results[6].status === 'fulfilled') state.packs = results[6].value.packs || {};
        if (results[7].status === 'fulfilled') state.oscEnabled = !!results[7].value.enabled;
        if (results[8].status === 'fulfilled') {
            state.overlayOpen = !!results[8].value.open;
            state.overlayAvailable = !!results[8].value.available;
        }
        if (results[9].status === 'fulfilled') {
            state.vrOverlayOpen = !!results[9].value.open;
            state.vrOverlayAvailable = !!results[9].value.available;
            if (results[9].value.attach_mode) state.vrAttachMode = results[9].value.attach_mode;
        }
        if (results[10].status === 'fulfilled' && results[10].value.initialized) {
            state.learning = results[10].value.languages;
        }
        if (results[11].status === 'fulfilled') {
            state.byok = results[11].value;
            byokLoaded = true;
        }

        const wasDirty = isDirty();
        baseline = buildSnapshotFromState();
        if (!draft || !(preserveDraftIfDirty && wasDirty)) {
            draft = deepClone(baseline);
        }

        renderAllSections();
        syncDirtyState();
        revealShell();
        if (
            $('pageAccount').classList.contains('active')
            || $('pageListen').classList.contains('active')
            || $('pageSpeak').classList.contains('active')
        ) refreshVisibleBalance();
        if (!draft.listen.local_config) void loadLocalConfig();
        if (announcements && shouldShowAnnouncementsTab() && !announcementsLoadedOnce) {
            void announcements.check({ autoPopup: false }).then(() => {
                announcementsLoadedOnce = true;
                updateAnnouncementsUnreadDot();
                if ($('pageAnnouncements').classList.contains('active')) {
                    announcements.renderInto($('announcementsList'), {
                        loading: false,
                        markRead: true,
                        onRetry: () => { void loadAnnouncementsTab({ force: true }); },
                    });
                    updateAnnouncementsUnreadDot();
                }
            });
        }
    }

    function revealShell() {
        const shell = $('settingsShell');
        if (shell) shell.classList.remove('settings-loading');
        postHostMessage('ready');
    }

    // ── Event wiring (draft-only mutations; save happens on Confirm) ─

    function bindEvents() {
        document.querySelectorAll('.nav-item').forEach((btn) => {
            btn.addEventListener('click', () => selectSection(btn.dataset.section));
        });

        const navList = document.querySelector('.settings-nav-list');
        if (navList) {
            navList.addEventListener('keydown', (ev) => {
                if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(ev.key)) return;
                const tabs = Array.from(navList.querySelectorAll('.nav-item')).filter((btn) => !btn.hidden);
                if (!tabs.length) return;
                const idx = tabs.indexOf(document.activeElement);
                if (idx < 0) return;
                ev.preventDefault();
                let nextIdx = idx;
                if (ev.key === 'ArrowDown') nextIdx = (idx + 1) % tabs.length;
                else if (ev.key === 'ArrowUp') nextIdx = (idx - 1 + tabs.length) % tabs.length;
                else if (ev.key === 'Home') nextIdx = 0;
                else if (ev.key === 'End') nextIdx = tabs.length - 1;
                const targetTab = tabs[nextIdx];
                selectSection(targetTab.dataset.section);
                targetTab.focus();
            });
        }

        document.addEventListener('mousedown', (ev) => {
            if (!ev.target.closest('.custom-select') && !ev.target.closest('.custom-select-menu')) {
                if (languageUi) languageUi.closeSelectMenu();
            }
        }, true);

        const hasOpenModal = () => {
            const localModal = $('localMissingModal');
            if (localModal && !localModal.hidden) return true;
            const fontModal = $('fontDownloadModal');
            if (fontModal && !fontModal.hidden) return true;
            const closeModal = $('unsavedCloseModal');
            if (closeModal && !closeModal.hidden) return true;
            if (document.querySelector('.local-model-dialog, .announcement-backdrop')) return true;
            return false;
        };

        document.addEventListener('keydown', (ev) => {
            if ((ev.ctrlKey || ev.metaKey) && !ev.altKey && String(ev.key || '').toLowerCase() === 's') {
                if (!hasOpenModal() && isDirty() && !saving) {
                    ev.preventDefault();
                    void saveAllChanges({ closeOnSuccess: false });
                }
                return;
            }
            if (ev.key !== 'Escape') return;
            if (ev.defaultPrevented) return;
            const localModal = $('localMissingModal');
            if (localModal && !localModal.hidden) return;
            const fontModal = $('fontDownloadModal');
            if (fontModal && !fontModal.hidden) {
                const cancelBtn = $('fontDownloadCancelBtn');
                if (cancelBtn && !cancelBtn.disabled) cancelBtn.click();
                return;
            }
            const closeModal = $('unsavedCloseModal');
            if (closeModal && !closeModal.hidden) {
                closeUnsavedCloseModal();
                return;
            }
            if (document.querySelector('.local-model-dialog, .announcement-backdrop')) return;
            if (document.querySelector('.custom-select-menu:not([hidden])')) {
                if (languageUi) languageUi.closeSelectMenu({ restoreFocus: true });
                closeAllEnhancedSelects({ restoreFocus: true });
                return;
            }
            requestClose();
        });

        // Bottom unsaved bar
        $('unsavedDiscardBtn').addEventListener('click', () => discardChanges());
        $('unsavedSaveBtn').addEventListener('click', () => { void saveAllChanges({ closeOnSuccess: false }); });
        $('unsavedConfirmBtn').addEventListener('click', () => { void saveAllChanges({ closeOnSuccess: true }); });

        // Unsaved close modal
        $('unsavedCloseBackBtn').addEventListener('click', () => closeUnsavedCloseModal());
        $('unsavedCloseDiscardBtn').addEventListener('click', () => {
            closeUnsavedCloseModal();
            discardChanges();
            closeWindowNow();
        });
        $('unsavedCloseSaveBtn').addEventListener('click', async () => {
            const ok = await saveAllChanges({ closeOnSuccess: true });
            if (!ok) closeUnsavedCloseModal();
        });

        // Listen
        $('listenEnabledToggle').addEventListener('change', (e) => {
            if (!draft) return;
            draft.listen.enabled = e.target.checked;
            renderListenSection();
            syncDirtyState();
        });

        bindSeg('listenInputSeg', (source) => {
            if (!draft || draft.packs.vrchat) return;
            draft.listen.input = source;
            renderListenSourcePicker();
            syncDirtyState();
        });
        $('listenSourceCard').addEventListener('change', (e) => {
            if (e.target.matches('select')) e.target.title = e.target.selectedOptions[0]?.textContent || '';
        });
        $('listenMicSelect').addEventListener('change', (e) => {
            if (!draft) return;
            draft.listen.microphone_device_id = e.target.value;
            syncDirtyState();
        });
        $('listenRememberToggle').addEventListener('change', (e) => {
            if (!draft) return;
            draft.listen.remember = e.target.checked;
            syncDirtyState();
        });

        bindSeg('listenSourceModeSeg', (mode) => {
            if (!draft) return;
            draft.listen.desktop_mode = mode;
            renderListenSourcePicker();
            syncDirtyState();
        });

        $('listenSourceSelect').addEventListener('change', (e) => {
            if (!draft) return;
            if (draft.listen.desktop_mode === 'window') {
                if (e.target.value === 'missing') return;
                const idx = Number(e.target.value);
                const winObj = Number.isInteger(idx) && e.target.value !== '' ? (state.windows.windows || [])[idx] : null;
                draft.listen.window = normalizeWindowRef(winObj);
            } else {
                draft.listen.output_device_id = e.target.value;
            }
            syncDirtyState();
        });

        $('listenRefreshSourcesBtn').addEventListener('click', async () => {
            $('listenRefreshSourcesBtn').disabled = true;
            const [o, w, m] = await Promise.allSettled([
                apiJson('/output-devices', { cache: 'no-store' }),
                apiJson('/audio-windows', { cache: 'no-store' }),
                apiJson('/microphones', { cache: 'no-store' }),
            ]);
            $('listenRefreshSourcesBtn').disabled = false;
            if (m.status === 'fulfilled') {
                state.microphones = m.value;
                populateDevicePicker($('speakMicSelect'), state.microphones, draft.speak.microphone_device_id, 'microphone');
            }
            if ([o, w, m].some((r) => r.status === 'rejected')) showToast(t('audio_sources_load_failed'), true);
            if (o.status === 'fulfilled') state.outputs = o.value;
            if (w.status === 'fulfilled') state.windows = w.value;
            renderListenSourcePicker();
        });

        bindSeg('listenProviderSeg', (provider) => {
            if (!draft || draft.listen.provider === provider) return;
            draft.listen.provider = provider;
            listenCustomizeExpanded = false;
            if (provider === 'local') {
                draft.listen.translation_mode = draft.listen.local_translation_mode || 'hybrid';
            } else if (typeof TierPolicy !== 'undefined') {
                draft.listen.translation_mode = TierPolicy.defaultTranslationModeForListenProvider(provider);
            } else {
                draft.listen.translation_mode = provider === 'gemini' ? 'fast' : 'hybrid';
            }
            if (provider === 'gemini' && draft.listen.lang_mode === 'two_way') {
                draft.listen.lang_mode = 'one_way';
            }
            const codes = state.uiConfig?.provider_languages?.[provider];
            if (codes?.length) {
                const coerceForProvider = (current, original) => {
                    const base = String(current || '').split('-')[0];
                    return [current, String(original || '').split('-')[0] === base && original,
                        base, codes.find((code) => code.startsWith(base + '-')), 'en'].find((code) => codes.includes(code)) || codes[0];
                };
                draft.listen.target_lang = coerceForProvider(draft.listen.target_lang, baseline.listen.target_lang);
                draft.listen.target_lang_1 = coerceForProvider(draft.listen.target_lang_1, baseline.listen.target_lang_1);
                draft.listen.target_lang_2 = coerceForProvider(draft.listen.target_lang_2, baseline.listen.target_lang_2);
            }
            const modelInfo = (state.uiConfig?.provider_models || {})[provider];
            const opts = modelInfo && Array.isArray(modelInfo.options) ? modelInfo.options : [];
            draft.listen.model = opts.length > 0
                ? (modelInfo.current || SettingsPolicy.defaultProviderModel(state.uiConfig?.provider_models, provider) || opts[0].id)
                : '';
            renderListenSection();
            renderOutputSection();
            renderSpeakSection();
            syncDirtyState();
            if (provider === 'local' && !draft.listen.local_config) void loadLocalConfig();
        });

        bindSeg('listenLangModeSeg', (mode) => {
            if (!draft) return;
            const cfg = state.uiConfig || {};
            const provider = draft.listen.provider || 'soniox';
            const twoWaySupported = provider !== 'gemini'
                && (provider !== cfg.provider || cfg.capabilities?.two_way_translation !== false);
            if (mode === 'two_way' && !twoWaySupported) return;
            draft.listen.lang_mode = mode;
            renderListenSection();
            syncDirtyState();
        });

        $('listenCustomizeBtn').addEventListener('click', () => {
            if (!draft || draft.listen.provider === 'local') return;
            listenCustomizeExpanded = !listenCustomizeExpanded;
            renderListenCustomizeState();
        });

        $('listenResetCustomizeBtn').addEventListener('click', () => {
            if (!draft || draft.listen.provider === 'local') return;
            const provider = draft.listen.provider;
            draft.listen.translation_mode = typeof TierPolicy !== 'undefined'
                ? TierPolicy.defaultTranslationModeForListenProvider(provider)
                : (provider === 'gemini' ? 'fast' : 'hybrid');
            const defaultModel = SettingsPolicy.defaultProviderModel(state.uiConfig?.provider_models, provider);
            if (defaultModel) draft.listen.model = defaultModel;
            renderListenSection();
            syncDirtyState();
        });

        $('listenModelSelect').addEventListener('change', (e) => {
            if (!draft) return;
            draft.listen.model = e.target.value;
            renderListenCustomizeState();
            syncDirtyState();
        });

        $('listenSpeakerLabelsToggle').addEventListener('change', (e) => {
            if (!draft) return;
            draft.listen.speaker_labels = e.target.checked;
            syncDirtyState();
        });

        bindSeg('listenFlowDirSeg', (dir) => {
            if (!draft) return;
            draft.listen.flow_dir = dir;
            syncDirtyState();
        });

        $('listenOscToggle').addEventListener('change', (e) => {
            if (!draft) return;
            draft.listen.osc_enabled = e.target.checked;
            syncDirtyState();
        });

        $('listenSegmentModeSelect').addEventListener('change', (e) => {
            if (!draft) return;
            draft.listen.segment_mode = e.target.value;
            syncDirtyState();
        });

        $('listenInterruptRepairToggle').addEventListener('change', (e) => {
            if (!draft) return;
            draft.listen.interrupt_repair = e.target.checked;
            syncDirtyState();
        });

        $('listenSleepSilenceRange').addEventListener('input', (e) => {
            if (!draft) return;
            const idx = Math.max(0, Math.min(SLEEP_IDLE_STOPS.length - 1, Math.round(Number(e.target.value))));
            const seconds = SLEEP_IDLE_STOPS[idx];
            draft.listen.sleep_idle_seconds = seconds;
            draft.listen.sleep_on_silence = seconds > 0;
            renderSleepIdleSlider(
                e.target,
                $('listenSleepSilenceOut'),
                $('listenSleepSilenceDefaultMark'),
                seconds,
                LISTEN_SLEEP_DEFAULT_SECONDS,
            );
            syncDirtyState();
        });

        $('listenAutoRestartToggle').addEventListener('change', (e) => {
            if (!draft) return;
            draft.listen.auto_restart = e.target.checked;
            syncDirtyState();
        });

        window.addEventListener('keydown', (e) => {
            if (e.key === 'Control' || e.ctrlKey) isCtrlKeyHeld = true;
        });
        window.addEventListener('keyup', (e) => {
            if (e.key === 'Control' || !e.ctrlKey) isCtrlKeyHeld = !!e.ctrlKey && e.key !== 'Control';
        });
        window.addEventListener('blur', () => { isCtrlKeyHeld = false; });

        function bindUsageLimitSlider(rangeId, outId, markId, draftKey, defaultSeconds) {
            const slider = $(rangeId);
            if (!slider) return;
            const syncModifier = (e) => {
                if (typeof e.ctrlKey === 'boolean') isCtrlKeyHeld = e.ctrlKey;
            };
            slider.addEventListener('pointerdown', syncModifier);
            slider.addEventListener('pointermove', syncModifier);
            slider.addEventListener('mousedown', syncModifier);
            slider.addEventListener('mousemove', syncModifier);
            slider.addEventListener('input', (e) => {
                if (!draft) return;
                const fine = isCtrlKeyHeld || !!e.ctrlKey;
                const secs = sliderPosToUsageLimitSeconds(e.target.value, { fine });
                draft.listen[draftKey] = secs;
                renderUsageLimitSlider(e.target, $(outId), $(markId), secs, defaultSeconds);
                syncDirtyState();
            });
            slider.addEventListener('keydown', (e) => {
                if (!draft) return;
                if (!['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', 'Home', 'End', 'PageUp', 'PageDown'].includes(e.key)) return;
                e.preventDefault();
                let secs = draft.listen[draftKey];
                if (e.key === 'Home') {
                    secs = sliderPosToUsageLimitSeconds(slider.min || 0, { fine: false });
                } else if (e.key === 'End') {
                    secs = sliderPosToUsageLimitSeconds(slider.max || 1350, { fine: false });
                } else {
                    const dir = (e.key === 'ArrowRight' || e.key === 'ArrowUp' || e.key === 'PageUp') ? 1 : -1;
                    const fine = !!(e.ctrlKey || isCtrlKeyHeld);
                    const steps = (e.key === 'PageUp' || e.key === 'PageDown') ? 3 : 1;
                    for (let i = 0; i < steps; i += 1) {
                        secs = stepUsageLimitSeconds(secs, dir, { fine });
                    }
                }
                draft.listen[draftKey] = secs;
                renderUsageLimitSlider(slider, $(outId), $(markId), secs, defaultSeconds);
                syncDirtyState();
            });
        }

        bindUsageLimitSlider(
            'listenMaxSessionDurationRange',
            'listenMaxSessionDurationOut',
            'listenMaxSessionDurationDefaultMark',
            'max_session_seconds',
            USAGE_MAX_SESSION_DEFAULT_SECONDS,
        );
        bindUsageLimitSlider(
            'listenMaxSameLangDurationRange',
            'listenMaxSameLangDurationOut',
            'listenMaxSameLangDurationDefaultMark',
            'max_same_lang_seconds',
            USAGE_MAX_SAME_LANG_DEFAULT_SECONDS,
        );

        // Speak
        $('speakEnabledToggle').addEventListener('change', (e) => {
            if (!draft) return;
            draft.speak.enabled = e.target.checked;
            renderSpeakSection();
            syncDirtyState();
        });
        $('speakMicSelect').addEventListener('change', (e) => {
            if (!draft) return;
            draft.speak.microphone_device_id = e.target.value;
            syncDirtyState();
        });
        $('speakRefreshMicsBtn').addEventListener('click', async () => {
            try {
                state.microphones = await apiJson('/microphones', { cache: 'no-store' });
                renderListenSourcePicker();
                renderSpeakSection();
            } catch (_) {}
        });

        bindSeg('speakAsrProviderSeg', (val) => {
            if (!draft) return;
            const nextProvider = val === 'self_hosted' ? deployment() : val;
            if (draft.speak.asr_provider !== nextProvider) {
                speakCustomizeExpanded = false;
            }
            draft.speak.asr_provider = nextProvider;
            renderSpeakSection();
            syncDirtyState();
        });
        $('speakCustomizeBtn').addEventListener('click', () => {
            if (!draft || draft.speak.asr_provider !== 'gemini') return;
            speakCustomizeExpanded = !speakCustomizeExpanded;
            renderSpeakCustomizeState();
        });
        $('speakResetCustomizeBtn').addEventListener('click', () => {
            if (!draft || draft.speak.asr_provider !== 'gemini') return;
            draft.speak.gemini_translation_mode = 'fast';
            const defaultModel = SettingsPolicy.defaultProviderModel(state.uiConfig?.provider_models, 'gemini');
            draft.speak.gemini_model = defaultModel || '';
            renderSpeakSection();
            syncDirtyState();
        });
        $('speakModelSelect').addEventListener('change', (e) => {
            if (!draft) return;
            draft.speak.gemini_model = e.target.value;
            renderSpeakCustomizeState();
            syncDirtyState();
        });

        bindSeg('speakModeSeg', (val) => {
            if (!draft) return;
            draft.speak.mode = val;
            renderSpeakSection();
            syncDirtyState();
        });
        $('speakShowSelfMainToggle').addEventListener('change', (e) => {
            if (!draft) return;
            draft.speak.show_self_in_main = e.target.checked;
            syncDirtyState();
        });
        $('speakShowSelfOverlayToggle').addEventListener('change', (e) => {
            if (!draft) return;
            draft.speak.show_self_in_overlay = e.target.checked;
            syncDirtyState();
        });
        $('speakShowSelfObsToggle').addEventListener('change', (e) => {
            if (!draft) return;
            draft.speak.show_self_in_obs = e.target.checked;
            syncDirtyState();
        });
        $('speakShowOriginalToggle').addEventListener('change', (e) => {
            if (!draft) return;
            draft.speak.show_original_in_chatbox = e.target.checked;
            syncDirtyState();
        });
        $('speakFollowMuteToggle').addEventListener('change', (e) => {
            if (!draft) return;
            draft.speak.follow_vrchat_mute = e.target.checked;
            syncDirtyState();
        });
        $('speakVadEnabledToggle').addEventListener('change', (e) => {
            if (!draft) return;
            draft.speak.vad_enabled = e.target.checked;
            syncVadControls();
            syncDirtyState();
        });
        $('speakVadThresholdRange').addEventListener('input', (e) => {
            if (!draft) return;
            const v = Number(e.target.value);
            renderLinearRangeSlider(
                e.target,
                $('speakVadThresholdOut'),
                $('speakVadThresholdDefaultMark'),
                v,
                (val) => val.toFixed(2),
            );
            draft.speak.vad_threshold = v;
            syncDirtyState();
        });
        $('speakVadSilenceRange').addEventListener('input', (e) => {
            if (!draft) return;
            const v = Number(e.target.value);
            renderLinearRangeSlider(
                e.target,
                $('speakVadSilenceOut'),
                $('speakVadSilenceDefaultMark'),
                v,
                (val) => `${val.toFixed(1)} s`,
            );
            draft.speak.vad_silence_duration = v;
            syncDirtyState();
        });
        $('speakTailProtectionRange').addEventListener('input', (e) => {
            if (!draft) return;
            const v = Number(e.target.value);
            renderLinearRangeSlider(
                e.target,
                $('speakTailProtectionOut'),
                $('speakTailProtectionDefaultMark'),
                v,
                (val) => `${val} ms`,
            );
            draft.speak.tail_protection_ms = v;
            syncDirtyState();
        });
        bindSeg('speakFormalitySeg', (val) => {
            if (!draft) return;
            draft.speak.formality = val;
            syncDirtyState();
        });
        $('speakSleepSilenceRange').addEventListener('input', (e) => {
            if (!draft) return;
            const idx = Math.max(0, Math.min(SLEEP_IDLE_STOPS.length - 1, Math.round(Number(e.target.value))));
            const seconds = SLEEP_IDLE_STOPS[idx];
            draft.speak.sleep_idle_seconds = seconds;
            renderSleepIdleSlider(
                e.target,
                $('speakSleepSilenceOut'),
                $('speakSleepSilenceDefaultMark'),
                seconds,
                SPEAK_SLEEP_DEFAULT_SECONDS,
            );
            syncDirtyState();
        });
        $('speakHotwordsEnabledToggle').addEventListener('change', (e) => {
            if (!draft) return;
            draft.speak.hotwords_enabled = !!e.target.checked;
            syncDirtyState();
        });
        $('speakRemoveTrailingPeriodToggle').addEventListener('change', (e) => {
            if (!draft) return;
            draft.speak.remove_trailing_period = !!e.target.checked;
            syncDirtyState();
        });
        $('speakHotwordsInput').addEventListener('input', (e) => {
            if (!draft) return;
            draft.speak.hotwords = e.target.value;
            syncDirtyState();
        });

        // Shared OSC sensitive filter
        $('sharedSensitiveFilterToggle').addEventListener('change', (e) => {
            if (!draft) return;
            draft.shared.sensitive_filter = e.target.checked;
            syncDirtyState();
        });
        $('sharedSensitiveNoticeToggle').addEventListener('change', (e) => {
            if (!draft) return;
            draft.shared.sensitive_notice_disabled = e.target.checked;
            syncDirtyState();
        });

        // Display & Appearance
        bindSeg('outputThemeSeg', (theme) => {
            if (!draft) return;
            draft.output.theme = theme;
            applyThemeVisual(theme);
            syncDirtyState();
        });
        $('outputAlwaysOnTopToggle').addEventListener('change', (e) => {
            if (!draft) return;
            draft.output.always_on_top = e.target.checked;
            syncDirtyState();
        });
        const uiLangSelect = $('outputUiLangSelect');
        if (uiLangSelect) {
            uiLangSelect.addEventListener('change', (e) => {
                const nextLang = normalizeUiLangPref(e.target.value);
                const prevResolved = (window.I18N && window.I18N.lang) || 'en';
                const autoLang = (window.I18N && window.I18N.autoLang) || 'en';
                const nextResolved = nextLang === 'auto' ? autoLang : nextLang;
                try {
                    localStorage.setItem(UI_LANG_STORAGE_KEY, nextLang);
                } catch (_) {}
                void (async () => {
                    try {
                        await apiJson('/ui-language', {
                            method: 'POST',
                            headers: { 'Content-Type': 'application/json' },
                            body: JSON.stringify({ language: nextLang }),
                        });
                    } catch (_) {}
                    if (nextResolved !== prevResolved) {
                        const activeNav = document.querySelector('.nav-item.active');
                        const activeSection = (activeNav && activeNav.dataset && activeNav.dataset.section) || 'listen';
                        try { window.location.hash = `#${activeSection}`; } catch (_) {}
                        try {
                            if (window.location && typeof window.location.reload === 'function') {
                                window.location.reload();
                            }
                        } catch (_) {}
                    }
                })();
            });
        }
        $('outputCjkFontToggle').addEventListener('change', (e) => {
            if (!draft) return;
            const checked = !!e.target.checked;
            if (!checked) {
                draft.output.cjk_font = false;
                syncDirtyState();
                return;
            }
            if (state.uiConfig && state.uiConfig.custom_font_available) {
                draft.output.cjk_font = true;
                syncDirtyState();
                return;
            }
            e.target.checked = false;
            draft.output.cjk_font = false;
            syncDirtyState();
            void (async () => {
                const downloaded = await confirmAndDownloadFont();
                if (!draft || !downloaded) return;
                state.uiConfig = { ...(state.uiConfig || {}), custom_font_available: true };
                draft.output.cjk_font = true;
                const toggle = $('outputCjkFontToggle');
                if (toggle) toggle.checked = true;
                syncDirtyState();
                showToast(t('font_download_done'));
            })();
        });
        const fontDownloadConfirmBtn = $('fontDownloadConfirmBtn');
        if (fontDownloadConfirmBtn) {
            fontDownloadConfirmBtn.addEventListener('click', () => {
                if (!fontDownloadFlow || fontDownloadFlow.phase === 'downloading') return;
                startFontDownloadFromPrompt();
            });
        }
        const fontDownloadCancelBtn = $('fontDownloadCancelBtn');
        if (fontDownloadCancelBtn) {
            fontDownloadCancelBtn.addEventListener('click', () => {
                const flow = fontDownloadFlow;
                if (!flow) return;
                flow.cancelled = true;
                if (flow.phase === 'downloading') {
                    void fetch('/subtitle-font/download/cancel', { method: 'POST' }).catch(() => {});
                }
                finishFontDownloadPrompt(false);
            });
        }
        $('outputListenOverlayToggle').addEventListener('change', (e) => {
            if (!draft) return;
            draft.output.listen_overlay = e.target.checked;
            syncDirtyState();
        });
        $('outputListenVrToggle').addEventListener('change', (e) => {
            if (!draft) return;
            draft.output.vr_overlay = e.target.checked;
            syncDirtyState();
        });
        $('outputVrAttachSelect').addEventListener('change', (e) => {
            if (!draft) return;
            draft.output.vr_attach_mode = e.target.value;
            syncDirtyState();
        });
        $('outputVrResetBtn').addEventListener('click', async () => {
            try {
                await apiJson('/vr-overlay', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ action: 'reset_position' }),
                });
                showToast(t('vr_reset_position'));
            } catch (error) { showToast(error.message, true); }
        });

        // OBS Settings tab
        const mutateObs = (key, val) => {
            if (!draft?.obs) return;
            draft.obs = ObsSettings.normalizeSettings({ ...draft.obs, [key]: val });
            renderObsSection();
            syncDirtyState();
        };
        $('obsDisplayContentSelect').addEventListener('change', (e) => mutateObs('displayContent', e.target.value));
        $('obsFontFamilySelect').addEventListener('change', (e) => mutateObs('fontFamily', e.target.value));
        $('obsSettingsFontSize').addEventListener('input', (e) => mutateObs('fontSize', Number(e.target.value)));
        $('obsSettingsTransScale').addEventListener('input', (e) => mutateObs('translationFontScale', Number(e.target.value)));
        $('obsSettingsBoldToggle').addEventListener('change', (e) => mutateObs('bold', e.target.checked));
        $('obsSettingsLangTagToggle').addEventListener('change', (e) => mutateObs('showLangTag', e.target.checked));
        $('obsSettingsOriginalColor').addEventListener('input', (e) => mutateObs('originalColor', e.target.value));
        $('obsSettingsTransColor').addEventListener('input', (e) => mutateObs('translationColor', e.target.value));
        $('obsSettingsOutlineColor').addEventListener('input', (e) => mutateObs('outlineColor', e.target.value));
        $('obsSettingsShadowToggle').addEventListener('change', (e) => mutateObs('dropShadow', e.target.checked));
        $('obsSettingsOutlineWidth').addEventListener('input', (e) => mutateObs('outlineWidth', Number(e.target.value)));
        $('obsBgModeSelect').addEventListener('change', (e) => mutateObs('bgMode', e.target.value));
        $('obsSettingsBgColor').addEventListener('input', (e) => mutateObs('bgColor', e.target.value));
        $('obsSettingsBgOpacity').addEventListener('input', (e) => mutateObs('bgOpacity', Number(e.target.value)));
        $('obsFlowDirSelect').addEventListener('change', (e) => mutateObs('flowDirection', e.target.value));
        $('obsAlignmentSelect').addEventListener('change', (e) => mutateObs('alignment', e.target.value));
        $('obsSettingsMaxSent').addEventListener('input', (e) => {
            const raw = Number(e.target.value);
            mutateObs('maxSentences', raw >= OBS_MAX_SENTENCES_SLIDER_MAX ? 0 : raw);
        });
        $('obsSettingsAutoHide').addEventListener('input', (e) => mutateObs('autoHideSeconds', Number(e.target.value)));
        $('obsResetDefaultsBtn').addEventListener('click', () => {
            if (!draft || typeof ObsSettings === 'undefined') return;
            draft.obs = { ...ObsSettings.DEFAULT_SETTINGS };
            renderObsSection();
            syncDirtyState();
        });
        const obsPreviewFrame = $('obsSettingsPreviewFrame');
        if (obsPreviewFrame) {
            obsPreviewFrame.addEventListener('load', () => {
                updateObsPreviewScale();
                postObsPreviewUpdate();
            });
        }
        const obsPreviewBox = $('obsSettingsPreviewBox');
        if (obsPreviewBox && typeof ResizeObserver === 'function') {
            obsPreviewObserver = new ResizeObserver(() => updateObsPreviewScale());
            obsPreviewObserver.observe(obsPreviewBox);
        }

        // Transcript Settings tab
        $('outputTranscriptAutoSaveToggle').addEventListener('change', (e) => {
            if (!draft) return;
            draft.output.transcript_auto_save = e.target.checked;
            syncDirtyState();
        });
        $('outputTranscriptFormatSelect').addEventListener('change', (e) => {
            if (!draft) return;
            draft.output.transcript_format = e.target.value;
            syncDirtyState();
        });
        $('outputTranscriptChangeFolder').addEventListener('click', async () => {
            try {
                const result = await apiJson('/transcript/folder', { method: 'POST' });
                if (!result.cancelled && result.settings) {
                    state.uiConfig.transcript_settings = result.settings;
                    $('outputTranscriptFolder').textContent = result.settings.directory || '';
                }
            } catch (error) { showToast(error.message, true); }
        });
        $('outputTranscriptOpenFolder').addEventListener('click', async () => {
            try {
                await apiJson('/transcript/open-folder', { method: 'POST' });
            } catch (error) { showToast(error.message, true); }
        });

        // Account mode & centralized BYOK fields
        bindSeg('accountModeSeg', (mode) => {
            if (!draft) return;
            draft.account.mode = mode;
            renderListenSection();
            renderSpeakSection();
            renderAccountSection();
            refreshVisibleBalance();
            syncDirtyState();
        });

        const bindByokField = (id, key, eventName = 'input') => {
            const el = $(id);
            if (!el) return;
            el.addEventListener(eventName, (e) => {
                if (!draft) return;
                draft.byok[key] = e.target.value;
                renderAccountSection();
                renderListenSection();
                renderSpeakSection();
                syncDirtyState();
            });
        };
        bindByokField('byokSonioxKey', 'soniox_api_key');
        bindByokField('byokSonioxRegion', 'soniox_region', 'change');
        bindByokField('byokGeminiKey', 'gemini_api_key');
        bindByokField('byokDashscopeKey', 'dashscope_api_key');
        bindByokField('byokDashscopeModel', 'dashscope_model');
        bindByokField('byokDashscopeWsUrl', 'dashscope_ws_url');
        bindByokField('byokLlmBaseUrl', 'llm_base_url');
        bindByokField('byokLlmKey', 'llm_api_key');
        bindByokField('byokLlmModel', 'llm_model');
        bindByokField('byokLlmTemperature', 'llm_temperature');
        bindByokField('byokLlmPromptSuffix', 'llm_prompt_suffix');
        bindByokField('byokLlmHeaders', 'llm_extra_headers');
        bindByokField('byokLlmExtraJson', 'llm_extra_json');

        $('byokDashscopeIntlToggle').addEventListener('change', (e) => {
            if (!draft) return;
            draft.speak.use_international_endpoint = e.target.checked;
            syncDirtyState();
        });

        $('byokSonioxTestBtn').addEventListener('click', () => { void runByokTest('soniox'); });
        $('byokGeminiTestBtn').addEventListener('click', () => { void runByokTest('gemini'); });
        $('byokDashscopeTestBtn').addEventListener('click', () => { void runByokTest('dashscope'); });
        $('byokLlmTestBtn').addEventListener('click', () => { void runByokTest('llm'); });

        // Announcements tab
        $('announcementsRefreshBtn').addEventListener('click', () => {
            void loadAnnouncementsTab({ force: true });
        });

        // Other / VRChat utilities & environment check toggles
        [
            ['otherDoubleMuteClearToggle', 'double_mute_clear_enabled'],
            ['otherArabicReshaperToggle', 'enable_arabic_reshaper'],
            ['otherOscUdpFallbackToggle', 'osc_udp_fallback_enabled'],
            ['envCheckVrchatRunningToggle', 'env_check_vrchat_running'],
            ['envCheckUdpPortConflictToggle', 'env_check_udp_port_conflict'],
            ['envCheckVrchatOscToggle', 'env_check_vrchat_osc'],
            ['envCheckAcceleratorToggle', 'env_check_accelerator'],
        ].forEach(([id, key]) => {
            const el = $(id);
            if (!el) return;
            el.addEventListener('change', (e) => {
                if (!draft) return;
                draft.other[key] = e.target.checked;
                syncDirtyState();
            });
        });

        // About reset
        $('aboutResetBtn').addEventListener('click', async () => {
            if (!window.confirm(t('reset_all_confirm'))) return;
            try {
                localStorage.clear();
                sessionStorage.clear();
            } catch (_) {}
            try {
                await fetch('/shutdown', { method: 'POST' });
            } catch (_) {}
            closeWindowNow();
        });

        window.addEventListener('beforeunload', (ev) => {
            if (window.pywebview?.api?.settings_message || window.chrome?.webview) return;
            if (isDirty()) {
                ev.preventDefault();
                ev.returnValue = '';
            }
        });

        window.addEventListener('storage', (ev) => {
            if (!ev.key) return;
            if (ev.key === 'theme' && !isDirty()) {
                const nextTheme = localStorage.getItem('theme') || 'dark';
                if (baseline) baseline.output.theme = nextTheme;
                if (draft) draft.output.theme = nextTheme;
                applyThemeVisual(nextTheme);
            }
            if (ev.key === UI_LANG_STORAGE_KEY) {
                const nextLang = loadStoredUiLang();
                const uiLangSelect = $('outputUiLangSelect');
                if (uiLangSelect) uiLangSelect.value = nextLang;
                syncAllEnhancedSelects();
            }
            if ((ev.key === 'speakSettings.v1' || ev.key === 'listenEnabled') && !isDirty()) {
                void loadAll({ preserveDraftIfDirty: true });
            }
            if (ev.key === 'featurePacks.v1') {
                try {
                    const parsed = JSON.parse(ev.newValue || localStorage.getItem('featurePacks.v1') || '{}');
                    const nextPacks = parsed && (parsed.enabled || parsed.packs);
                    if (nextPacks && typeof nextPacks === 'object') {
                        syncFeaturePacksFromExternal(nextPacks);
                    }
                } catch (_) {}
            }
        });
        window.addEventListener('hashchange', () => {
            const parsed = parseSettingsHash(window.location.hash);
            if (parsed.section) selectSection(parsed.section, parsed.focus ? { focus: parsed.focus } : {});
        });
        window.addEventListener('pywebviewready', syncDirtyState);
    }

    async function syncCaptureFromBackend() {
        const data = await apiJson('/audio-source', { cache: 'no-store' });
        if (!draft || saving) return;
        const edited = JSON.stringify(captureSettings(draft)) !== JSON.stringify(captureSettings(baseline));
        state.audioSource = data;
        const next = captureDraft(data);
        Object.assign(baseline.listen, next);
        if (!edited) {
            Object.assign(draft.listen, next);
            renderListenSourcePicker();
        }
        syncDirtyState();
    }

    function syncFeaturePacksFromExternal(nextPacks) {
        if (!nextPacks || typeof nextPacks !== 'object') return;
        const normalized = {
            vrchat: !!nextPacks.vrchat,
            learning: !!nextPacks.learning,
            obs: !!nextPacks.obs,
            transcript: !!nextPacks.transcript,
        };
        state.packs = normalized;
        if (!baseline || !draft) return;
        const packsEdited = JSON.stringify(draft.packs) !== JSON.stringify(baseline.packs);
        baseline.packs = { ...normalized };
        if (!packsEdited) {
            draft.packs = { ...normalized };
            renderAllSections();
            renderPacksSection();
            const activePage = document.querySelector('.settings-page.active');
            const currentSection = activePage && activePage.dataset ? activePage.dataset.page : null;
            if (currentSection) selectSection(currentSection);
        }
        syncDirtyState();
    }

    function connectWs() {
        try {
            const proto = window.location.protocol === 'https:' ? 'wss' : 'ws';
            const ws = new WebSocket(`${proto}://${window.location.host}/ws?client=settings`);
            ws.onmessage = (ev) => {
                try {
                    const frame = JSON.parse(ev.data);
                    if (frame.type === 'settings_navigate' && frame.section) {
                        selectSection(frame.section, frame.focus ? { focus: frame.focus } : {});
                        return;
                    }
                    if (frame.type === 'announcement_reads_updated' && typeof frame.key === 'string' && announcements) {
                        const nextVal = String(frame.value ?? '');
                        try {
                            if (localStorage.getItem(frame.key) !== nextVal) {
                                localStorage.setItem(frame.key, nextVal);
                            }
                        } catch (_) {}
                        announcements.refreshRead();
                        updateAnnouncementsUnreadDot();
                        return;
                    }
                    if (frame.type === 'feature_packs' && frame.packs && !saving) {
                        syncFeaturePacksFromExternal(frame.packs);
                        return;
                    }
                    if (frame.type === 'audio_source_changed' && !saving) {
                        void syncCaptureFromBackend().catch(() => showToast(t('audio_sources_load_failed'), true));
                        return;
                    }
                    if (frame.type === 'speak_status' && state.speak && draft) {
                        state.speak.status = { ...state.speak.status, ...frame };
                        if (typeof frame.enabled === 'boolean' && frame.enabled !== baseline.speak.enabled && !isDirty()) {
                            state.speak.config = { ...state.speak.config, enabled: frame.enabled };
                            baseline.speak.enabled = draft.speak.enabled = frame.enabled;
                            $('speakEnabledToggle').checked = frame.enabled;
                            $('speakMasterLabel').textContent = t(frame.enabled ? 'settings_enabled' : 'settings_disabled');
                            renderDeploymentTag();
                        }
                        renderSpeakStatus();
                        return;
                    }
                    if (frame.type === 'recognition_paused' && state.uiConfig && draft) {
                        state.uiConfig.recognition_paused = !!frame.paused;
                        const listenActive = !draft.packs.vrchat || draft.listen.enabled;
                        $('navListenDot').classList.toggle('on', listenActive && !frame.paused);
                        return;
                    }
                    if (isDirty()) return;
                    if (frame.type === 'speak_config' && state.speak) {
                        state.speak.config = { ...state.speak.config, ...frame.config };
                        baseline = buildSnapshotFromState();
                        draft = deepClone(baseline);
                        renderSpeakSection();
                    } else if (frame.type === 'listen_enabled' && state.uiConfig) {
                        state.uiConfig.listen_enabled = !!frame.enabled;
                        if (typeof frame.paused === 'boolean') state.uiConfig.recognition_paused = frame.paused;
                        baseline = buildSnapshotFromState();
                        draft = deepClone(baseline);
                        renderListenSection();
                    } else if (frame.type === 'overlay_visibility') {
                        state.overlayOpen = !!frame.visible;
                        baseline = buildSnapshotFromState();
                        draft = deepClone(baseline);
                        renderOutputSection();
                    } else if (frame.type === 'vr_overlay_visibility') {
                        state.vrOverlayOpen = !!frame.visible;
                        if (!state.vrOverlayOpen) {
                            try { localStorage.setItem('vrOverlayEnabled', 'false'); } catch (_) {}
                        }
                        baseline = buildSnapshotFromState();
                        draft = deepClone(baseline);
                        renderOutputSection();
                    } else if (frame.type === 'window_on_top' && state.uiConfig) {
                        state.uiConfig.window_on_top = !!frame.on_top;
                        baseline = buildSnapshotFromState();
                        draft = deepClone(baseline);
                        renderOutputSection();
                    }
                } catch (_) {}
            };
            ws.onclose = () => { setTimeout(connectWs, 3000); };
        } catch (_) {}
    }

    window.SettingsApp = {
        selectSection,
        loadAll,
        isDirty,
        requestClose,
    };

    document.addEventListener('DOMContentLoaded', () => {
        if (customTooltip) customTooltip.init();
        hostedAccount.init();
        window.addEventListener('pagehide', () => hostedBalance.showAccountBalance(false));
        localInference.init();
        localInference.applyI18n();
        applyThemeVisual(localStorage.getItem('theme') || 'dark');
        applyStaticI18n();
        enhanceAllNativeSelects();
        bindEvents();
        const hydrated = hydrateFromInitialData();
        const initialNav = parseSettingsHash(window.location.hash);
        selectSection(initialNav.section || 'listen', initialNav.focus ? { focus: initialNav.focus } : {});
        if (hydrated) revealShell();
        void loadAll();
        connectWs();
    });
})();
