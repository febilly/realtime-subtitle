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
    };

    let baseline = null;
    let draft = null;
    let saving = false;
    const isSelfHosted = (value) => value === 'local' || value === 'remote';
    function deployment() {
        if (state.uiConfig?.offline_mode) return 'local';
        return draft.listen.local_config?.backend || settingsStore.loadProviderSettings().localConfig?.backend
            || (draft.speak.asr_provider === 'remote' ? 'remote' : 'local');
    }

    function renderDeploymentTag() {
        if (!draft) return;
        const used = (draft.listen.enabled && draft.listen.provider === 'local')
            || (draft.packs.vrchat && draft.speak.enabled && isSelfHosted(draft.speak.asr_provider));
        const tag = $('deploymentTag');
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
        onModelsChanged: async ({ config } = {}) => {
            if (config?.translation_model) {
                const settings = settingsStore.loadProviderSettings();
                settings.localConfig = { ...settings.localConfig, translation_model: config.translation_model };
                settingsStore.saveProviderSettings(settings);
            }
            await loadLocalConfig();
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
        t,
        getRuntimeState: () => ({
            connectionMode: state.uiConfig?.mode,
            hasToken: !!settingsStore.loadServerSettings().token,
            backendLoggedIn: !!state.uiConfig?.logged_in,
            translationProvider: state.uiConfig?.provider,
        }),
        onAccountSectionChanged: () => hostedAccount.updateSection(),
        onAccountBalanceChanged: () => hostedAccount.updateBalance(),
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
            setBackendLoggedIn: (value) => { state.uiConfig.logged_in = value; },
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

    async function apiJson(url, init) {
        const resp = await fetch(url, init);
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok || data.status === 'error') {
            throw new Error(data.message || `HTTP ${resp.status}`);
        }
        return data;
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

    function bindSeg(segId, onChange) {
        const seg = $(segId);
        if (!seg) return;
        seg.querySelectorAll('.seg-btn').forEach((btn) => {
            btn.addEventListener('click', () => {
                const val = btn.dataset.val;
                setSegActive(segId, val);
                onChange(val);
            });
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
        const url = draft?.listen?.local_config?.server_url;
        if (url) {
            try {
                const parsed = new URL(url);
                if (parsed.host) return parsed.host;
            } catch (_) {}
        }
        return state.speak?.env?.remote_asr_host || '';
    }

    function renderListenLocalStatus() {
        const banner = $('listenLocalStatusBanner');
        if (!banner || !draft) return;
        renderModelStatus(banner, draft.listen.provider === 'local', draft.listen.translation_mode === 'off');
    }

    function renderModelStatus(banner, show, asrOnly = false) {
        banner.hidden = !show;
        if (!show) return;
        const env = state.speak?.env || {};
        const offline = state.uiConfig?.offline_mode && state.uiConfig.offline_models;
        const asrReady = offline ? offline.asr : env.local_asr_ready;
        const mtReady = offline ? offline.translation : env.local_mt_ready;
        const isRemote = deployment() === 'remote';
        const remoteHost = resolveRemoteAsrHost();
        banner.replaceChildren();
        if (isRemote) {
            banner.appendChild(createStatusPill(
                remoteHost
                    ? `${t('local_inference_remote')} · ${remoteHost}`
                    : t('speak_remote_not_configured'),
                remoteHost ? 'info' : 'missing',
                { icon: remoteHost ? 'server' : 'alert', title: remoteHost },
            ));
            return;
        } else {
            banner.appendChild(createStatusPill(
                `${t('local_asr_label')} · ${asrReady ? t('status_ready') : t('status_not_ready')}`,
                asrReady ? 'ok' : 'missing',
            ));
        }
        if (asrOnly) return;
        banner.appendChild(createStatusPill(
            `${t('local_translation_label')} · ${mtReady ? t('status_ready') : t('status_not_ready')}`,
            mtReady ? 'ok' : 'missing',
        ));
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
        if (host.querySelector('.custom-select.open')) languageUi?.closeSelectMenu();
        host.replaceChildren();
        if (languageUi && typeof languageUi.buildPicker === 'function') {
            const picker = languageUi.buildPicker(currentValue, fallback, {
                customLanguages,
                emptyOption,
                specialOptions,
            });
            picker.addEventListener('change', () => onChange(picker.value));
            host.appendChild(picker);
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
        return sel;
    }

    // ── Baseline / Draft / Dirty tracking ────────────────────────────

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

    function buildSnapshotFromState() {
        const cfg = state.uiConfig || {};
        const provider = cfg.provider || 'soniox';
        const modelInfo = (cfg.provider_models || {})[provider];
        const modelOptions = modelInfo && Array.isArray(modelInfo.options) ? modelInfo.options : [];
        const currentModel = modelOptions.length > 0 ? (modelInfo.current || modelOptions[0].id) : '';
        const sp = state.speak?.config || {};

        return {
            geminiKey: settingsStore.loadProviderSettings().keys.gemini || '',
            listen: {
                enabled: cfg.listen_enabled !== false,
                ...captureDraft(state.audioSource),
                provider,
                model: currentModel,
                soniox_region: SettingsPolicy.normalizeSonioxRegion(cfg.soniox_region) || 'us',
                api_key: cfg.mode === 'relay' || provider === 'local'
                    ? '' : (settingsStore.loadProviderSettings().keys[provider] || ''),
                local_config: baseline?.listen.local_config || null,
                target_lang: cfg.translation_target_lang || 'zh',
                translation_mode: cfg.translation_ui_mode || 'hybrid',
                speaker_labels: !cfg.hide_speaker_labels,
                flow_dir: localStorage.getItem('subtitleFlowDirection') === 'down' ? 'down' : 'up',
                osc_enabled: !!state.oscEnabled,
                segment_mode: cfg.segment_mode || 'punctuation',
                interrupt_repair: !!cfg.interrupt_repair_enabled,
                sleep_on_silence: !!cfg.sleep_on_silence_enabled,
                auto_restart: localStorage.getItem('autoRestartEnabled') !== 'false',
            },
            speak: {
                enabled: !!sp.enabled,
                microphone_device_id: sp.microphone_device_id || '',
                asr_provider: cfg.offline_mode ? 'local' : (sp.asr_provider || 'qwen'),
                mode: sp.mode || 'translate',
                source_language: sp.source_language || 'auto',
                target_language: sp.target_language || 'ja',
                fallback_language: sp.fallback_language || '',
                secondary_target_language: sp.secondary_target_language || '',
                smart_target_primary: !!sp.smart_target_primary,
                smart_target_secondary: !!sp.smart_target_secondary,
                show_original_in_chatbox: sp.show_original_in_chatbox !== false,
                follow_vrchat_mute: sp.follow_vrchat_mute !== false,
                vad_enabled: sp.vad_enabled !== false,
                vad_threshold: Number(sp.vad_threshold ?? 0.5),
                vad_silence_duration: Number(sp.vad_silence_duration ?? 0.8),
                tail_protection_ms: Number(sp.tail_protection_ms ?? 200),
                formality: sp.formality || 'medium',
                use_international_endpoint: !!sp.use_international_endpoint,
                hotwords: sp.hotwords || '',
            },
            shared: {
                sensitive_filter: !!cfg.osc_sensitive_filter_enabled,
                sensitive_notice_disabled: !!cfg.osc_sensitive_filter_notice_disabled,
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
            account: {
                mode: cfg.mode || 'direct',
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
        ['unsavedDiscardBtn', 'unsavedConfirmBtn', 'unsavedCloseBackBtn', 'unsavedCloseDiscardBtn', 'unsavedCloseSaveBtn'].forEach((id) => {
            const btn = $(id);
            if (btn) btn.disabled = saving;
        });
    }

    async function saveAllChanges({ closeOnSuccess = true } = {}) {
        if (!baseline || !draft || saving) return false;
        if (!isDirty()) {
            if (closeOnSuccess) closeWindowNow();
            return true;
        }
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
        let localChanged = JSON.stringify(d.listen.local_config) !== JSON.stringify(b.listen.local_config);
        const connectionChanged = d.account.mode !== b.account.mode;
        const geminiChanged = d.geminiKey !== b.geminiKey;
        let setupChanged = (
            d.listen.provider !== b.listen.provider
            || d.listen.model !== b.listen.model
            || (d.listen.provider === 'soniox' && d.listen.soniox_region !== b.listen.soniox_region)
            || d.listen.api_key.trim() !== b.listen.api_key.trim()
            || d.account.mode !== b.account.mode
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
        if ((checkListenModels || checkMicModels)
            && deployment() !== 'remote') {
            const llmAvailable = !!state.uiConfig?.llm_refine_available;
            const result = await localModelDialog.confirmLocalProvider({
                llmAvailable,
                needsTranslation: (localMic && d.speak.mode !== 'asr_only')
                    || (checkListenModels && LocalModelDialog.needsMachineTranslation({
                        uiTranslationMode: 'one_way',
                        translationUiMode: d.listen.translation_mode,
                        llmAvailable,
                    })),
                modelId: d.listen.local_config?.translation_model,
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

        // Stop before applying changes. Start only after the new provider,
        // device and language are ready, so the old input never opens briefly.
        const applyListenSwitch = (enabled) => runStep(async () => {
            const res = await apiJson('/listen/enabled', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ enabled }),
            });
            b.listen.enabled = enabled;
            state.uiConfig.listen_enabled = enabled;
            localStorage.setItem('listenEnabled', enabled ? 'true' : 'false');
        });
        // Never feed a newly selected input to the old provider during a switch.
        if (b.listen.enabled && (!d.listen.enabled || (sourceChanged && setupChanged))) {
            await applyListenSwitch(false);
        }

        // Remove mixed mic capture before exposing an independent Speak stream.
        // In the opposite direction, stop Speak before opening the shared mic.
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

        // 4. Listen provider / model / api key / account mode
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
                const apiKey = provider === 'local' ? '' : d.listen.api_key.trim();
                if (d.account.mode === 'direct' && provider !== 'local' && !apiKey
                    && !state.uiConfig?.env_key_present?.[provider]) {
                    throw new Error(t('api_key_required'));
                }
                const result = await apiJson('/setup', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(SettingsPolicy.buildSetupBody(provider, apiKey, {
                        region: state.uiConfig?.soniox_custom_url ? null : d.listen.soniox_region,
                        model: d.listen.model || null,
                        mode: d.account.mode,
                        token: account.token,
                        localConfig: d.listen.local_config || saved.localConfig,
                    })),
                });
                if (result.setup_required) throw new Error(t('setup_required_hint'));
                if (!state.uiConfig?.offline_mode) {
                    const models = { ...saved.models };
                    if (d.listen.model && d.listen.model !== SettingsPolicy.latestProviderModel(state.uiConfig?.provider_models, provider)) {
                        models[provider] = d.listen.model;
                    } else {
                        delete models[provider];
                    }
                    if (d.account.mode === 'direct' && provider !== 'local') {
                        if (apiKey) saved.keys[provider] = apiKey;
                        else delete saved.keys[provider];
                    }
                    if (provider === 'soniox') saved.sonioxRegion = d.listen.soniox_region;
                    if (provider === 'local') saved.localConfig = d.listen.local_config || saved.localConfig;
                    settingsStore.saveProviderSettings({ ...saved, providerOverride: provider, models });
                    settingsStore.saveServerSettings({ ...account, mode: d.account.mode, modeChosen: true });
                }
                b.listen.provider = provider;
                b.listen.model = d.listen.model;
                b.listen.soniox_region = d.listen.soniox_region;
                b.listen.local_config = deepClone(d.listen.local_config);
                b.account.mode = d.account.mode;
                d.listen.api_key = d.account.mode === 'direct' ? apiKey : '';
                b.listen.api_key = d.listen.api_key;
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

        // 5. Listen target language & display options
        if (d.listen.target_lang !== b.listen.target_lang) {
            await runStep(() => apiJson('/restart', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ target_lang: d.listen.target_lang, auto: true }),
            }));
        }
        if (d.listen.translation_mode !== b.listen.translation_mode) {
            await runStep(async () => {
                const result = await apiJson('/translation-mode', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ mode: d.listen.translation_mode }),
                });
                settingsStore.saveTranslationUiMode(result.mode || d.listen.translation_mode);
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
        if (d.listen.provider !== 'local' && d.listen.sleep_on_silence !== b.listen.sleep_on_silence) {
            await runStep(async () => {
                await apiJson('/sleep-on-silence', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ enabled: d.listen.sleep_on_silence }),
                });
                localStorage.setItem('sleepOnSilenceEnabled', String(d.listen.sleep_on_silence));
            });
        }
        if (d.listen.auto_restart !== b.listen.auto_restart) {
            localStorage.setItem('autoRestartEnabled', String(d.listen.auto_restart));
        }

        if (d.listen.enabled && !b.listen.enabled && !errors.length) await applyListenSwitch(true);

        // 6. Speak config (batched into one POST /speak/config with changed keys)
        const speakPatch = {};
        if (isSelfHosted(d.speak.asr_provider)) {
            d.speak.asr_provider = deployment();
            if (localChanged && d.speak.enabled) speakPatch.restart_stream = true;
        }
        if (d.speak.asr_provider === 'gemini') {
            if (connectionChanged || geminiChanged) speakPatch.restart_stream = true;
            if (geminiChanged && d.account.mode === 'direct' && d.listen.provider !== 'gemini') {
                speakPatch.gemini_api_key = d.geminiKey.trim();
            }
        }
        Object.keys(d.speak).forEach((key) => {
            if (d.speak[key] !== b.speak[key]) {
                speakPatch[key] = d.speak[key];
            }
        });
        // A draft may have enabled Speak before the user turned off its pack.
        // The pack change itself stops an existing session on the server.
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
                if ('gemini_api_key' in speakPatch) {
                    const saved = settingsStore.loadProviderSettings();
                    if (speakPatch.gemini_api_key) saved.keys.gemini = speakPatch.gemini_api_key;
                    else delete saved.keys.gemini;
                    settingsStore.saveProviderSettings(saved);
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

        // 7. Shared OSC sensitive filter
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

        // 8. Output settings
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
            await runStep(() => apiJson('/vr-overlay', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ action: d.output.vr_overlay ? 'open' : 'close' }),
            }));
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

        setSavingUi(false);

        if (errors.length > 0) {
            showToast(errors[0], true);
            return false;
        }

        if (!d.packs.vrchat) {
            d.speak.enabled = false;
            d.listen.osc_enabled = false;
            d.output.vr_overlay = false;
        }
        baseline = deepClone(d);
        draft = deepClone(d);
        syncDirtyState();

        if (closeOnSuccess) {
            closeWindowNow();
        } else {
            showToast(t('settings_saved'));
        }
        return true;
    }

    // ── Unsaved close confirmation modal ─────────────────────────────

    function openUnsavedCloseModal() {
        const modal = $('unsavedCloseModal');
        if (modal) modal.hidden = false;
    }

    function closeUnsavedCloseModal() {
        const modal = $('unsavedCloseModal');
        if (modal) modal.hidden = true;
    }

    function requestClose() {
        if (saving) return;
        if (!isDirty()) {
            closeWindowNow();
            return;
        }
        openUnsavedCloseModal();
    }

    // ── Section Navigation ───────────────────────────────────────────

    function selectSection(section) {
        const vrchatOn = draft ? !!draft.packs.vrchat : !!state.packs.vrchat;
        const valid = ['listen', 'output', 'models', 'packs', 'account', 'about'];
        if (vrchatOn) valid.push('speak');
        const target = valid.includes(section) ? section : 'listen';
        if (languageUi) languageUi.closeSelectMenu();
        document.querySelectorAll('.nav-item').forEach((btn) => {
            const active = btn.dataset.section === target;
            btn.classList.toggle('active', active);
            btn.setAttribute('aria-selected', String(active));
        });
        document.querySelectorAll('.settings-page').forEach((page) => {
            page.classList.toggle('active', page.dataset.page === target);
        });
        document.querySelector('.settings-content').scrollTop = 0;
        if (target === 'account') refreshVisibleBalance();
    }

    function applyStaticI18n() {
        const map = {
            navAppTitle: 'settings',
            navModelsLabel: 'settings_nav_models',
            modelsPageTitle: 'settings_nav_models',
            navPacksLabel: 'feature_packs_section',
            packsPageTitle: 'feature_packs_section',
            speakGeminiDesc: 'listen_engine_gemini_desc',
            speakGeminiHint: 'speak_gemini_extra',
            speakGeminiKeyLabel: 'api_key',
            navListenLabel: 'settings_nav_listen',
            navSpeakLabel: 'settings_nav_speak',
            navOutputLabel: 'settings_nav_output',
            navAccountLabel: 'settings_nav_account',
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
            listenProviderLocalTitle: 'speak_asr_self_hosted',
            listenSonioxDesc: 'listen_engine_soniox_desc',
            listenGeminiDesc: 'listen_engine_gemini_desc',
            listenLocalDesc: 'speak_engine_self_hosted_desc',
            listenModelSelectLabel: 'provider_model',
            listenApiKeyLabel: 'api_key',
            listenSonioxRegionLabel: 'soniox_region',
            listenLangCardTitle: 'settings_card_translation_flow',
            listenTargetLangLabel: 'target_language',
            listenTranslationModeLabel: 'translation_mode_setting',
            optModeFast: 'translation_mode_fast',
            optModeHybrid: 'translation_mode_hybrid',
            optModeAccurate: 'translation_mode_accurate',
            optModeOff: 'translation_mode_off',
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

            speakPageTitle: 'settings_nav_speak',
            speakMasterLabel: 'settings_enabled',
            speakInputCardTitle: 'speak_mic_device_label',
            speakRefreshMicsBtn: 'audio_refresh_sources',
            speakEngineCardTitle: 'settings_card_recognition_engine',
            speakAsrQwenTitle: 'speak_asr_qwen',
            speakAsrSelfHostedTitle: 'speak_asr_self_hosted',
            speakQwenDesc: 'speak_engine_qwen_desc',
            speakSelfHostedDesc: 'speak_engine_self_hosted_desc',
            speakModelLangCardTitle: 'settings_card_translation_flow',
            speakModeTranslateBtn: 'speak_mode_translate',
            speakModeAsrOnlyBtn: 'speak_mode_asr_only',
            speakSourceLangLabel: 'settings_speak_source_lang',
            speakTargetLangLabel: 'speak_target_lang_label',
            speakFallbackLangLabel: 'speak_fallback_lang_label',
            speakSecondaryLangLabel: 'speak_secondary_lang_label',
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
            speakIntlLabel: 'settings_speak_intl',
            speakHotwordsLabel: 'settings_speak_hotwords',
            speakHotwordsHint: 'settings_speak_hotwords_hint',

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
            outputObsCardTitle: 'obs_dialog_title',
            outputCopyObsUrlBtn: 'obs_copy_link_btn',
            outputTranscriptCardTitle: 'transcript_settings_section',
            outputTranscriptAutoSaveLabel: 'transcript_auto_save',
            outputTranscriptFormatLabel: 'transcript_format',
            outputTranscriptFolderLabel: 'transcript_folder',
            outputTranscriptChangeFolder: 'transcript_change_folder',
            outputTranscriptOpenFolder: 'transcript_open_folder',
            outputLearningTitle: 'learning_settings_section',

            accountPageTitle: 'settings_nav_account',
            accountPageDesc: 'settings_account_desc',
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
            accountMoreSummary: 'settings_byok_env_summary',
            accountEnvHint: 'settings_byok_env_hint',

            aboutPageTitle: 'settings_nav_about',
            aboutPageDesc: 'settings_about_desc',

            aboutInfoCardTitle: 'settings_card_application',
            aboutVersionLabel: 'settings_version_label',
            aboutResetLabel: 'reset_all',
            aboutResetHint: 'settings_reset_hint',
            aboutResetBtn: 'reset_all',

            localMissingTitle: 'speak_local_missing_title',
            localMissingCancelBtn: 'cancel',
            localMissingDownloadBtn: 'local_dialog_download',

            unsavedBarText: 'settings_unsaved_banner',
            unsavedDiscardBtn: 'settings_discard_changes',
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
        document.title = `${t('settings')} - Realtime Subtitle`;
    }

    // ── Missing local model modal ────────────────────────────────────

    let downloadPollTimer = null;
    function stopDownloadPoll() {
        if (downloadPollTimer) {
            clearInterval(downloadPollTimer);
            downloadPollTimer = null;
        }
    }

    function openLocalMissingModal(missingNames, onDownloaded, onCancelled) {
        const modal = $('localMissingModal');
        if (!modal) return;
        $('localMissingDesc').textContent = t('speak_local_missing_desc', { models: missingNames.join(' / ') });
        $('localMissingProgress').hidden = true;
        $('localMissingDownloadBtn').disabled = false;
        modal.hidden = false;

        const cancelBtn = $('localMissingCancelBtn');
        const dlBtn = $('localMissingDownloadBtn');
        const cleanup = () => {
            stopDownloadPoll();
            modal.hidden = true;
            cancelBtn.onclick = null;
            dlBtn.onclick = null;
        };
        cancelBtn.onclick = async () => {
            try { await fetch('/local-inference/download/cancel', { method: 'POST' }); } catch (_) {}
            cleanup();
            if (onCancelled) onCancelled();
        };
        dlBtn.onclick = async () => {
            dlBtn.disabled = true;
            $('localMissingProgress').hidden = false;
            $('localMissingProgressFill').style.width = '5%';
            $('localMissingProgressText').textContent = t('local_model_downloading');
            try {
                await apiJson('/local-inference/download', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ targets: ['asr', 'translation'] }),
                });
                downloadPollTimer = setInterval(async () => {
                    try {
                        const prog = await apiJson('/local-inference/download/progress', { cache: 'no-store' });
                        const pct = Math.max(0, Math.min(100, Math.round((prog.progress || 0) * 100)));
                        $('localMissingProgressFill').style.width = `${pct}%`;
                        $('localMissingProgressText').textContent = prog.message || `${pct}%`;
                        if (prog.status === 'done' || prog.done) {
                            cleanup();
                            if (onDownloaded) onDownloaded();
                        } else if (prog.status === 'error' || prog.error) {
                            stopDownloadPoll();
                            dlBtn.disabled = false;
                            showToast(prog.error || t('local_dialog_failed', { error: '' }), true);
                        }
                    } catch (_) {}
                }, 800);
            } catch (err) {
                dlBtn.disabled = false;
                showToast(err.message, true);
            }
        };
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
        if (selected && !entries.some(item => item.value === selected)) {
            entries.push({ value: selected, label: t('audio_device_missing') });
        }
        populateSelect(el, entries, selected);
        el.disabled = data.available === false;
        el.title = el.selectedOptions[0]?.textContent || '';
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
            .forEach(el => el.setAttribute('href', 'icons/lucide-sprite.svg#' + icon));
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
        $('listenModeWindowBtn').disabled = state.windows.available === false;
        $('listenModeWindowBtn').title = state.windows.available === false ? t('audio_window_unsupported') : '';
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

    function renderListenSection() {
        if (!draft) return;
        const cfg = state.uiConfig || {};
        const dl = draft.listen;
        $('listenEnabledToggle').checked = !!dl.enabled;
        $('listenMasterLabel').textContent = dl.enabled ? t('settings_enabled') : t('settings_disabled');
        $('navListenDot').className = `nav-status-dot ${dl.enabled && !cfg.recognition_paused ? 'on' : ''}`;

        const provider = dl.provider || 'soniox';
        setSegActive('listenProviderSeg', provider);

        const isRelay = draft.account.mode === 'relay';
        const showApiKey = !isRelay && provider !== 'local';
        const showRegion = provider === 'soniox' && !cfg.soniox_custom_url;
        $('listenProviderSeg').querySelectorAll('button').forEach((button) => {
            button.disabled = !!cfg.offline_mode;
        });
        $('listenApiKeyRow').hidden = !showApiKey;
        $('listenSonioxRegionRow').hidden = !showRegion;
        $('listenSonioxRegion').value = dl.soniox_region;
        renderDeploymentTag();
        renderListenLocalStatus();

        const keySource = provider === cfg.provider ? cfg.key_source
            : dl.api_key ? 'localstorage' : cfg.env_key_present?.[provider] ? 'env' : 'none';
        $('listenApiKeyHint').textContent = keySource === 'env'
            ? t('api_key_source_env')
            : (keySource === 'localstorage' ? t('api_key_source_local') : t('api_key_source_env_missing'));
        const apiKeyInput = $('listenApiKeyInput');
        if (apiKeyInput) {
            const provName = provider === 'gemini' ? 'Gemini' : 'Soniox';
            apiKeyInput.placeholder = t(
                keySource === 'env' ? 'api_key_placeholder_env_configured' : 'api_key_placeholder_env_missing',
                { provider: provName },
            );
            if (document.activeElement !== apiKeyInput) {
                apiKeyInput.value = dl.api_key || '';
            }
        }

        const modelInfo = (cfg.provider_models || {})[provider];
        const modelOptions = modelInfo && Array.isArray(modelInfo.options) ? modelInfo.options : [];
        const showModel = modelOptions.length > 0;
        $('listenModelRow').hidden = !showModel;
        $('listenCloudSubfields').hidden = !showModel && !showApiKey && !showRegion;
        if (showModel) {
            const selectedModel = modelOptions.some((m) => m.id === dl.model)
                ? dl.model
                : (modelInfo.current || modelOptions[0].id);
            populateSelect(
                $('listenModelSelect'),
                modelOptions.map((m) => ({ value: m.id, label: m.label || m.id })),
                selectedModel,
            );
        }

        const languages = cfg.provider_languages?.[provider] || cfg.languages;
        if (langCatalog) langCatalog.setCodes(languages);
        mountStarredLangPicker('listenTargetLangHost', dl.target_lang || 'zh', {
            fallback: 'zh',
            onChange: (lang) => {
                draft.listen.target_lang = lang;
                syncDirtyState();
            },
        });

        const translationMode = $('listenTranslationModeSelect');
        for (const option of translationMode.options) {
            option.hidden = !!cfg.offline_mode && option.value !== 'off'
                && !(option.value === 'fast' && cfg.offline_models?.translation);
            option.disabled = option.hidden;
        }
        translationMode.value = dl.translation_mode || 'hybrid';
        const labelsSupported = provider === 'soniox' && (cfg.provider === provider
            ? cfg.speaker_diarization_enabled !== false : cfg.soniox_diarization_available !== false);
        $('listenSpeakerLabelsToggle').disabled = !labelsSupported;
        $('listenSpeakerLabelsToggle').checked = labelsSupported && !!dl.speaker_labels;
        setSegActive('listenFlowDirSeg', dl.flow_dir || 'up');

        $('listenSegmentModeRow').hidden = provider !== 'soniox'
            || (provider === cfg.provider && cfg.capabilities?.segment_mode === false);
        $('listenSegmentModeSelect').value = dl.segment_mode || 'punctuation';
        $('listenInterruptRepairRow').hidden = !labelsSupported
            || (provider === cfg.provider && !cfg.interrupt_repair_supported);
        $('listenInterruptRepairToggle').checked = !!dl.interrupt_repair;
        $('listenSleepSilenceToggle').disabled = provider === 'local';
        $('listenSleepSilenceToggle').checked = provider !== 'local' && !!dl.sleep_on_silence;
        $('listenAutoRestartToggle').checked = !!dl.auto_restart;
        $('listenOscToggle').checked = !!dl.osc_enabled;
        $('listenOscRow').hidden = !draft.packs.vrchat;

        renderListenSourcePicker();
    }

    function syncVadControls() {
        $('speakVadThresholdRange').disabled = !draft.speak.vad_enabled;
        $('speakTailProtectionRange').disabled = !draft.speak.vad_enabled;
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
        const env = state.speak?.env || {};

        $('speakEnabledToggle').checked = !!c.enabled;
        $('speakMasterLabel').textContent = c.enabled ? t('settings_enabled') : t('settings_disabled');
        renderSpeakStatus();

        populateDevicePicker($('speakMicSelect'), state.microphones, c.microphone_device_id, 'microphone');

        const provider = c.asr_provider || 'qwen';
        const isAsrOnly = c.mode === 'asr_only';
        const isRelay = draft.account.mode === 'relay';
        $('speakAsrProviderSeg').querySelectorAll('button').forEach((button) => {
            button.disabled = !!state.uiConfig?.offline_mode;
        });
        setSegActive('speakAsrProviderSeg', isSelfHosted(provider) ? 'self_hosted' : provider);
        renderDeploymentTag();
        $('speakIntlRow').hidden = provider !== 'qwen';
        $('speakGeminiHint').hidden = provider !== 'gemini' || isRelay || isAsrOnly
            || !(c.smart_target_primary || c.smart_target_secondary || c.secondary_target_language || c.fallback_language);
        $('speakGeminiKeyRow').hidden = provider !== 'gemini' || isRelay || draft.listen.provider === 'gemini';
        $('speakGeminiKey').value = draft.geminiKey;
        $('speakGeminiKey').placeholder = t(state.uiConfig?.env_key_present?.gemini
            ? 'api_key_placeholder_env_configured' : 'api_key_placeholder_env_missing', { provider: 'Gemini' });
        $('speakMoreDetails').hidden = provider === 'gemini';

        const qwenPills = $('speakQwenPills');
        qwenPills.hidden = provider !== 'qwen' || isRelay;
        if (!qwenPills.hidden) {
            qwenPills.replaceChildren();
            qwenPills.appendChild(createStatusPill('DASHSCOPE_API_KEY', env.dashscope_env_present ? 'ok' : 'missing'));
            const llmLabel = env.llm_model ? `LLM (${env.llm_model})` : 'LLM_API_KEY';
            qwenPills.appendChild(createStatusPill(
                llmLabel,
                isAsrOnly ? 'muted' : (env.llm_env_present ? 'ok' : 'missing'),
            ));
        }

        renderModelStatus($('speakSelfHostedPills'), isSelfHosted(provider), isAsrOnly);

        setSegActive('speakModeSeg', c.mode || 'translate');

        // Spoken language
        mountStarredLangPicker('speakSourceLangHost', c.source_language || 'auto', {
            customLanguages: speakLangList,
            fallback: 'auto',
            specialOptions: [{ value: 'auto', label: t('speak_lang_auto') }],
            onChange: (val) => { draft.speak.source_language = val; syncDirtyState(); },
        });

        // Target language with fused Smart mode option
        const primaryVal = c.smart_target_primary ? SMART_VALUE : (c.target_language || 'ja');
        mountStarredLangPicker('speakTargetLangHost', primaryVal, {
            customLanguages: speakLangList,
            fallback: 'ja',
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
                primaryNote.textContent = t('speak_lang_smart_hint', { lang: formatSpeakLangName(c.target_language || 'ja') });
            }
        }

        $('speakFallbackLangLabel').textContent = LanguageCatalog.fallbackLabel(c, t);
        // Fallback language
        mountStarredLangPicker('speakFallbackLangHost', c.fallback_language || '', {
            customLanguages: speakLangList,
            fallback: '',
            specialOptions: [{ value: '', label: t('speak_fallback_none') }],
            onChange: (val) => { draft.speak.fallback_language = val; renderSpeakSection(); syncDirtyState(); },
        });

        // Secondary output language with fused Smart mode option
        const secondaryVal = c.smart_target_secondary ? SMART_VALUE : (c.secondary_target_language || '');
        mountStarredLangPicker('speakSecondaryLangHost', secondaryVal, {
            customLanguages: speakLangList,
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

        $('speakShowOriginalToggle').checked = !!c.show_original_in_chatbox;
        $('speakFollowMuteToggle').checked = !!c.follow_vrchat_mute;
        $('sharedSensitiveFilterToggle').checked = !!draft.shared.sensitive_filter;
        $('sharedSensitiveNoticeToggle').checked = !!draft.shared.sensitive_notice_disabled;

        $('speakVadEnabledToggle').checked = !!c.vad_enabled;
        syncVadControls();
        $('speakVadThresholdRange').value = String(c.vad_threshold ?? 0.5);
        $('speakVadThresholdOut').textContent = Number(c.vad_threshold ?? 0.5).toFixed(2);
        $('speakVadSilenceRange').value = String(c.vad_silence_duration ?? 0.8);
        $('speakVadSilenceOut').textContent = `${Number(c.vad_silence_duration ?? 0.8).toFixed(1)} s`;
        $('speakTailProtectionRange').value = String(c.tail_protection_ms ?? 200);
        $('speakTailProtectionOut').textContent = `${Number(c.tail_protection_ms ?? 200)} ms`;
        setSegActive('speakFormalitySeg', c.formality || 'medium');
        $('speakIntlToggle').checked = !!c.use_international_endpoint;
        if (document.activeElement !== $('speakHotwordsInput')) {
            $('speakHotwordsInput').value = c.hotwords || '';
        }

        document.querySelectorAll('.speak-translate-only').forEach((el) => {
            el.hidden = false;
            el.classList.toggle('is-mode-disabled', isAsrOnly);
            el.setAttribute('aria-disabled', String(isAsrOnly));
            el.querySelectorAll('button, input, select, textarea').forEach((ctrl) => {
                ctrl.disabled = isAsrOnly;
            });
        });
        document.querySelectorAll('#speakMoreDetails .qwen-only').forEach((el) => {
            el.hidden = provider !== 'qwen';
        });
    }

    function renderOutputSection() {
        if (!draft) return;
        const cfg = state.uiConfig || {};
        const out = draft.output;
        $('outputThemeChromaBtn').hidden = !cfg.enable_chroma_theme;
        applyThemeVisual(out.theme);
        $('outputAlwaysOnTopToggle').checked = !!out.always_on_top;
        $('outputCjkFontToggle').checked = !!out.cjk_font;
        $('outputCjkFontToggle').disabled = !cfg.custom_font_available;

        $('outputListenOverlayToggle').checked = !!out.listen_overlay;
        $('outputListenOverlayToggle').disabled = !state.overlayAvailable;
        $('outputListenVrToggle').checked = !!out.vr_overlay;
        $('outputListenVrToggle').disabled = !state.vrOverlayAvailable;
        $('outputVrAttachSelect').value = out.vr_attach_mode || 'body';
        $('outputVrAttachSelect').disabled = !state.vrOverlayAvailable;
        $('outputVrResetBtn').disabled = !state.vrOverlayAvailable;

        const vrchatOn = !!draft.packs.vrchat;
        $('outputVrRow').hidden = !vrchatOn;
        $('outputObsCard').hidden = !draft.packs.obs;
        $('outputObsUrlValue').textContent = cfg.obs_url || '';
        $('outputTranscriptCard').hidden = !draft.packs.transcript;
        $('outputTranscriptAutoSaveToggle').checked = !!out.transcript_auto_save;
        $('outputTranscriptFormatSelect').value = out.transcript_format || 'srt';
        $('outputTranscriptFolder').textContent = cfg.transcript_settings?.directory || '';
        $('outputTranscriptFolderActions').hidden = !cfg.transcript_desktop_available;
        $('outputLearningCard').hidden = !draft.packs.learning;
        const languageList = $('outputLearningLanguages');
        languageList.replaceChildren();
        for (const { code, labelKey } of LearningLanguages.LANGUAGES) {
            const label = document.createElement('label');
            label.className = 'toggle-tile';
            const title = document.createElement('span');
            title.textContent = t(labelKey);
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
    }

    function refreshVisibleBalance() {
        if (!state.uiConfig?.offline_mode && draft?.account.mode === 'relay' && hostedAccount.isSignedIn()) {
            void hostedBalance.fetchBalance({ force: true });
        }
    }

    function renderAccountSection() {
        if (!draft) return;
        const cfg = state.uiConfig || {};
        const relayAvail = !!cfg.relay_available;
        $('accountPageDesc').textContent = t(cfg.offline_mode ? 'offline_api_locked_hint' : 'settings_account_desc');
        $('accountModeCard').hidden = !relayAvail || !!cfg.offline_mode;
        setSegActive('accountModeSeg', draft.account.mode || 'direct');
        $('accountHostedCard').hidden = !relayAvail || draft.account.mode !== 'relay' || !!cfg.offline_mode;
        const signedIn = hostedAccount.isSignedIn();
        for (const id of ['accountRedeemRow', 'copyInviteButton', 'openUserWebButton', 'logoutButton']) {
            $(id).hidden = !signedIn;
        }
        document.querySelector('.account-usage').hidden = !signedIn;
        hostedAccount.updateSection();

        $('accountMoreDetails').hidden = !!cfg.offline_mode || draft.account.mode === 'relay';
        if ($('accountMoreDetails').hidden) return;
        const env = state.speak?.env || {};
        const listenEnv = cfg.env_key_present || {};
        const items = [
            ['SONIOX_API_KEY', !!listenEnv.soniox],
            ['GEMINI_API_KEY', !!listenEnv.gemini],
            ['DASHSCOPE_API_KEY', !!env.dashscope_env_present],
            ['LLM_API_KEY', !!env.llm_env_present],
        ];
        const grid = $('accountEnvDiagGrid');
        grid.replaceChildren();
        items.forEach(([name, ok]) => {
            const box = document.createElement('div');
            box.className = 'env-diag-item';
            const label = document.createElement('span');
            label.className = 'mono-text';
            label.textContent = name;
            const badge = createStatusPill(
                ok ? t('settings_env_detected') : t('settings_env_missing'),
                ok ? 'ok' : 'missing',
            );
            box.append(label, badge);
            grid.appendChild(box);
        });
    }

    function renderAboutSection() {
        if (!draft) return;
        const cfg = state.uiConfig || {};
        $('aboutVersionValue').textContent = cfg.client_version || '—';

        const packDefs = [
            { id: 'vrchat', nameKey: 'pack_vrchat_name', descKey: 'pack_vrchat_desc' },
            { id: 'learning', nameKey: 'pack_learning_name', descKey: 'pack_learning_desc' },
            { id: 'obs', nameKey: 'pack_obs_name', descKey: 'pack_obs_desc' },
            { id: 'transcript', nameKey: 'pack_transcript_name', descKey: 'pack_transcript_desc' },
        ];
        const host = $('aboutPacksList');
        host.replaceChildren();
        let micOnlyEnabled = null;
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
                if (p.id === 'vrchat' && draft.listen.input === 'microphone') {
                    // Switching to separate streams must not start capturing
                    // desktop audio the user wasn't already sharing.
                    if (toggle.checked) {
                        micOnlyEnabled = draft.listen.enabled;
                        draft.listen.enabled = false;
                    } else if (micOnlyEnabled !== null) {
                        draft.listen.enabled = micOnlyEnabled;
                    }
                }
                renderListenSection();
                renderSpeakSection();
                renderOutputSection();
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
        renderAccountSection();
        renderAboutSection();
    }

    // ── Data loading ─────────────────────────────────────────────────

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
        ]);

        if (results[0].status === 'fulfilled') state.uiConfig = results[0].value;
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

        const wasDirty = isDirty();
        baseline = buildSnapshotFromState();
        if (!draft || !(preserveDraftIfDirty && wasDirty)) {
            draft = deepClone(baseline);
        }

        renderAllSections();
        syncDirtyState();
        if ($('pageAccount').classList.contains('active')) refreshVisibleBalance();
        if (!draft.listen.local_config) void loadLocalConfig();
    }

    // ── Event wiring (draft-only mutations; save happens on Confirm) ─

    function bindEvents() {
        document.querySelectorAll('.nav-item').forEach((btn) => {
            btn.addEventListener('click', () => selectSection(btn.dataset.section));
        });

        document.addEventListener('mousedown', (ev) => {
            if (!ev.target.closest('.custom-select') && !ev.target.closest('.custom-select-menu')) {
                if (languageUi) languageUi.closeSelectMenu();
            }
        }, true);

        document.addEventListener('keydown', (ev) => {
            if (ev.key !== 'Escape') return;
            const localModal = $('localMissingModal');
            if (localModal && !localModal.hidden) return;
            const closeModal = $('unsavedCloseModal');
            if (closeModal && !closeModal.hidden) {
                closeUnsavedCloseModal();
                return;
            }
            if (document.querySelector('.custom-select-menu:not([hidden])')) {
                if (languageUi) languageUi.closeSelectMenu();
                return;
            }
            requestClose();
        });

        // Bottom unsaved bar
        $('unsavedDiscardBtn').addEventListener('click', () => discardChanges());
        $('unsavedConfirmBtn').addEventListener('click', () => { void saveAllChanges({ closeOnSuccess: true }); });

        // Unsaved close modal (Return / Discard / Save)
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

        // Listen (all drafted)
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
            if ([o, w, m].some(r => r.status === 'rejected')) showToast(t('audio_sources_load_failed'), true);
            if (o.status === 'fulfilled') state.outputs = o.value;
            if (w.status === 'fulfilled') state.windows = w.value;
            renderListenSourcePicker();
        });

        bindSeg('listenProviderSeg', (provider) => {
            if (!draft || draft.listen.provider === provider) return;
            draft.listen.provider = provider;
            const codes = state.uiConfig?.provider_languages?.[provider];
            if (codes?.length) {
                // Keep variants when possible, e.g. zh-hans → zh → zh-hans.
                const current = draft.listen.target_lang;
                const base = current.split('-')[0];
                const original = baseline.listen.target_lang;
                draft.listen.target_lang = [current, original.split('-')[0] === base && original,
                    base, codes.find(code => code.startsWith(base + '-')), 'en'].find(code => codes.includes(code)) || codes[0];
            }
            draft.listen.api_key = provider === 'gemini' ? draft.geminiKey
                : (provider === 'local' ? '' : (settingsStore.loadProviderSettings().keys[provider] || ''));
            const modelInfo = (state.uiConfig?.provider_models || {})[provider];
            const opts = modelInfo && Array.isArray(modelInfo.options) ? modelInfo.options : [];
            draft.listen.model = opts.length > 0 ? (modelInfo.current || opts[0].id) : '';
            renderListenSection();
            renderSpeakSection();
            syncDirtyState();
            if (provider === 'local' && !draft.listen.local_config) void loadLocalConfig();
        });

        $('listenModelSelect').addEventListener('change', (e) => {
            if (!draft) return;
            draft.listen.model = e.target.value;
            syncDirtyState();
        });

        $('listenApiKeyInput').addEventListener('input', (e) => {
            if (!draft) return;
            draft.listen.api_key = e.target.value;
            if (draft.listen.provider === 'gemini') draft.geminiKey = e.target.value;
            syncDirtyState();
        });
        $('listenSonioxRegion').addEventListener('change', (e) => {
            if (!draft) return;
            draft.listen.soniox_region = e.target.value;
            syncDirtyState();
        });

        $('listenTranslationModeSelect').addEventListener('change', (e) => {
            if (!draft) return;
            draft.listen.translation_mode = e.target.value;
            renderListenLocalStatus();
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

        $('listenSleepSilenceToggle').addEventListener('change', (e) => {
            if (!draft) return;
            draft.listen.sleep_on_silence = e.target.checked;
            syncDirtyState();
        });

        $('listenAutoRestartToggle').addEventListener('change', (e) => {
            if (!draft) return;
            draft.listen.auto_restart = e.target.checked;
            syncDirtyState();
        });

        // Speak (all drafted)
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
            draft.speak.asr_provider = val === 'self_hosted' ? deployment() : val;
            renderSpeakSection();
            syncDirtyState();
        });

        $('speakGeminiKey').addEventListener('input', (event) => {
            draft.geminiKey = event.target.value;
            syncDirtyState();
        });

        bindSeg('speakModeSeg', (val) => {
            if (!draft) return;
            draft.speak.mode = val;
            renderSpeakSection();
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
            $('speakVadThresholdOut').textContent = v.toFixed(2);
            draft.speak.vad_threshold = v;
            syncDirtyState();
        });
        $('speakVadSilenceRange').addEventListener('input', (e) => {
            if (!draft) return;
            const v = Number(e.target.value);
            $('speakVadSilenceOut').textContent = `${v.toFixed(1)} s`;
            draft.speak.vad_silence_duration = v;
            syncDirtyState();
        });
        $('speakTailProtectionRange').addEventListener('input', (e) => {
            if (!draft) return;
            const v = Number(e.target.value);
            $('speakTailProtectionOut').textContent = `${v} ms`;
            draft.speak.tail_protection_ms = v;
            syncDirtyState();
        });
        bindSeg('speakFormalitySeg', (val) => {
            if (!draft) return;
            draft.speak.formality = val;
            syncDirtyState();
        });
        $('speakIntlToggle').addEventListener('change', (e) => {
            if (!draft) return;
            draft.speak.use_international_endpoint = e.target.checked;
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

        // Output (all drafted)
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
        $('outputCjkFontToggle').addEventListener('change', (e) => {
            if (!draft) return;
            draft.output.cjk_font = e.target.checked;
            syncDirtyState();
        });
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

        $('outputCopyObsUrlBtn').addEventListener('click', async () => {
            const url = $('outputObsUrlValue').textContent;
            if (!url) return;
            try {
                if (navigator.clipboard && navigator.clipboard.writeText) {
                    await navigator.clipboard.writeText(url);
                } else {
                    await apiJson('/clipboard', {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ text: url }),
                    });
                }
                showToast(t('obs_link_copied'));
            } catch (_) {}
        });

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

        // Account mode (drafted)
        bindSeg('accountModeSeg', (mode) => {
            if (!draft) return;
            draft.account.mode = mode;
            if (mode === 'direct' && baseline.account.mode === 'relay' && !draft.listen.api_key) {
                draft.listen.api_key = settingsStore.loadProviderSettings().keys[draft.listen.provider] || '';
            }
            renderListenSection();
            renderSpeakSection();
            renderAccountSection();
            refreshVisibleBalance();
            syncDirtyState();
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
            if ((ev.key === 'speakSettings.v1' || ev.key === 'listenEnabled') && !isDirty()) {
                void loadAll({ preserveDraftIfDirty: true });
            }
        });
        window.addEventListener('hashchange', () => {
            const hash = window.location.hash.replace(/^#/, '');
            if (hash) selectSection(hash);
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

    function connectWs() {
        try {
            const proto = window.location.protocol === 'https:' ? 'wss' : 'ws';
            const ws = new WebSocket(`${proto}://${window.location.host}/ws?client=settings`);
            ws.onmessage = (ev) => {
                try {
                    const frame = JSON.parse(ev.data);
                    if (frame.type === 'settings_navigate' && frame.section) {
                        selectSection(frame.section);
                        return;
                    }
                    if (frame.type === 'audio_source_changed' && !saving) {
                        void syncCaptureFromBackend().catch(() => showToast(t('audio_sources_load_failed'), true));
                        return;
                    }
                    // Meter, mute, pause and speech events must not replace a
                    // focused language picker or discard a pending edit.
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
                        $('navListenDot').classList.toggle('on', draft.listen.enabled && !frame.paused);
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
        hostedAccount.init();
        localInference.init();
        localInference.applyI18n();
        applyThemeVisual(localStorage.getItem('theme') || 'dark');
        applyStaticI18n();
        bindEvents();
        const initialHash = window.location.hash.replace(/^#/, '');
        selectSection(initialHash || 'listen');
        void loadAll();
        connectWs();
    });
})();
