(function () {
    'use strict';

    const $ = (id) => document.getElementById(id);
    const t = (key, vars) => (window.I18N && typeof window.I18N.t === 'function' ? window.I18N.t(key, vars) : key);

    const SPEAK_LANGS = [
        'zh', 'zh-Hant', 'en', 'ja', 'ko',
        'fr', 'de', 'es', 'ru', 'pt', 'it',
        'th', 'vi', 'id', 'ar', 'tr', 'nl', 'pl', 'uk',
    ];

    const state = {
        uiConfig: null,
        audioSource: null,
        outputs: { available: true, default: null, devices: [] },
        windows: { available: false, windows: [] },
        microphones: { available: true, default: null, devices: [] },
        speak: null,
        packs: { vrchat: true, learning: false, obs: false, transcript: false },
    };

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
                currentTranslationTargetLang: state.uiConfig?.translation_target_lang || 'zh',
                defaultTranslationTargetLang: 'zh',
                backendTargetLang1: 'en',
                backendTargetLang2: 'ja',
                twoWaySupported: !!state.uiConfig?.capabilities?.two_way,
            }),
        })
        : null;

    let toastTimer = null;
    function showToast(message, isError = false) {
        const el = $('settingsPageToast');
        if (!el || !message) return;
        el.textContent = message;
        el.classList.toggle('is-error', !!isError);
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

    function applyThemeFromStorage() {
        const theme = localStorage.getItem('theme') || 'dark';
        document.body.classList.toggle('dark-theme', theme === 'dark');
        setSegActive('outputThemeSeg', theme);
    }

    function setSegActive(segId, value) {
        const seg = $(segId);
        if (!seg) return;
        seg.querySelectorAll('.seg-btn').forEach((btn) => {
            btn.classList.toggle('active', btn.dataset.val === String(value));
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

    function mountStarredLangPicker(hostId, currentValue, { customLanguages = null, fallback = 'zh', emptyOption = null, onChange }) {
        const host = $(hostId);
        if (!host) return null;
        host.replaceChildren();
        if (languageUi && typeof languageUi.buildPicker === 'function') {
            const picker = languageUi.buildPicker(currentValue, fallback, {
                customLanguages,
                emptyOption,
            });
            picker.addEventListener('change', () => onChange(picker.value));
            host.appendChild(picker);
            return picker;
        }
        const sel = document.createElement('select');
        sel.className = 'select-input';
        const list = customLanguages || speakLangList;
        const opts = [];
        if (emptyOption) opts.push(emptyOption);
        list.forEach((l) => opts.push({ value: l.code, label: l.native && l.en && l.native !== l.en ? `${l.native} · ${l.en}` : (l.native || l.code) }));
        populateSelect(sel, opts, currentValue);
        sel.addEventListener('change', (e) => onChange(e.target.value));
        host.appendChild(sel);
        return sel;
    }

    // ── Section Navigation ───────────────────────────────────────────

    function selectSection(section) {
        const vrchatOn = !!state.packs.vrchat;
        const valid = vrchatOn ? ['listen', 'speak', 'output', 'account', 'about'] : ['listen', 'output', 'account', 'about'];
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
    }

    function applyStaticI18n() {
        const map = {
            navAppTitle: 'settings',
            navListenLabel: 'settings_nav_listen',
            navSpeakLabel: 'settings_nav_speak',
            navOutputLabel: 'settings_nav_output',
            navAccountLabel: 'settings_nav_account',
            navAboutLabel: 'settings_nav_about',

            listenPageTitle: 'settings_nav_listen',
            listenMasterLabel: 'settings_enabled',
            listenSourceCardTitle: 'settings_card_audio_source',
            listenSourceModeLabel: 'settings_capture_mode',
            listenModeOutputBtn: 'audio_output_mode',
            listenModeWindowBtn: 'audio_window_mode',
            listenDeviceSelectLabel: 'settings_device_or_window',
            listenRefreshSourcesBtn: 'audio_refresh_sources',
            listenModelCardTitle: 'settings_card_models',
            listenProviderLabel: 'provider',
            listenProviderLocalBtn: 'provider_local',
            listenModelSelectLabel: 'provider_model',
            listenApiKeyLabel: 'api_key',
            listenApplyProviderBtn: 'apply',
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
            listenMoreSummary: 'settings_more',
            listenSegmentModeLabel: 'segment_mode_setting',
            listenInterruptRepairLabel: 'interrupt_repair_setting',
            listenSleepSilenceLabel: 'sleep_on_silence_setting',
            listenAutoRestartLabel: 'auto_restart_setting',

            speakPageTitle: 'settings_nav_speak',
            speakMasterLabel: 'settings_enabled',
            speakInputCardTitle: 'settings_card_audio_source',
            speakMicSelectLabel: 'speak_mic_device_label',
            speakRefreshMicsBtn: 'audio_refresh_sources',
            speakModelLangCardTitle: 'settings_card_models',
            speakAsrProviderLabel: 'speak_model_label',
            speakAsrQwenBtn: 'speak_asr_qwen',
            speakAsrLocalBtn: 'provider_local',
            speakModeLabel: 'settings_speak_mode_label',
            speakModeTranslateBtn: 'speak_mode_translate',
            speakModeAsrOnlyBtn: 'speak_mode_asr_only',
            speakSourceLangLabel: 'settings_speak_source_lang',
            speakTargetLangLabel: 'speak_target_lang_label',
            speakFallbackLangLabel: 'speak_fallback_lang_label',
            speakSecondaryLangLabel: 'speak_secondary_lang_label',
            speakSmartPrimaryLabel: 'speak_smart_target_label',
            speakSmartSecondaryLabel: 'speak_smart_secondary',
            speakChatboxCardTitle: 'settings_card_chatbox',
            speakShowOriginalLabel: 'settings_speak_show_original',
            speakSendPartialLabel: 'settings_speak_send_partial',
            speakSendPartialHint: 'settings_speak_send_partial_hint',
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
            speakSaveHotwordsBtn: 'save',

            outputPageTitle: 'settings_nav_output',
            outputMainWindowCardTitle: 'settings_card_main_window',
            outputThemeLabel: 'settings_theme_label',
            outputThemeLightBtn: 'settings_theme_light',
            outputThemeDarkBtn: 'settings_theme_dark',
            outputThemeChromaBtn: 'settings_theme_chroma',
            outputAlwaysOnTopLabel: 'settings_always_on_top',
            outputCjkFontLabel: 'bundled_cjk_font',
            outputOverlayCardTitle: 'settings_card_overlays',
            outputListenOverlayLabel: 'settings_overlay_desktop',
            outputListenVrLabel: 'settings_overlay_vr',
            outputVrAttachLabel: 'vr_attach_mode_setting',
            optVrBody: 'vr_attach_body',
            optVrHead: 'vr_attach_head',
            optVrWorld: 'vr_attach_world',
            outputVrResetBtn: 'vr_reset_position',
            outputObsCardTitle: 'obs_dialog_title',
            outputCopyObsUrlBtn: 'obs_copy_link_btn',
            outputTranscriptCardTitle: 'transcript_settings_section',
            outputTranscriptAutoSaveLabel: 'transcript_auto_save',
            outputTranscriptFormatLabel: 'transcript_format',

            accountPageTitle: 'settings_nav_account',
            accountPageDesc: 'settings_account_desc',
            accountConnCardTitle: 'conn_mode',
            accountModeLabel: 'conn_mode',
            accountModeRelayBtn: 'conn_mode_relay',
            accountModeDirectBtn: 'conn_mode_direct',
            accountMoreSummary: 'settings_byok_env_summary',
            accountEnvHint: 'settings_byok_env_hint',

            aboutPageTitle: 'settings_nav_about',
            aboutPageDesc: 'settings_about_desc',
            aboutPacksCardTitle: 'feature_packs_section',
            aboutInfoCardTitle: 'settings_card_application',
            aboutVersionLabel: 'settings_version_label',
            aboutResetLabel: 'reset_all',
            aboutResetHint: 'settings_reset_hint',
            aboutResetBtn: 'reset_all',

            localMissingTitle: 'speak_local_missing_title',
            localMissingCancelBtn: 'cancel',
            localMissingDownloadBtn: 'local_dialog_download',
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
            $('localMissingProgressText').textContent = t('local_downloading');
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
                            showToast(prog.error || t('local_download_failed'), true);
                        }
                    } catch (_) {}
                }, 800);
            } catch (err) {
                dlBtn.disabled = false;
                showToast(err.message, true);
            }
        };
    }

    // ── Renderers ────────────────────────────────────────────────────

    function renderListenSourcePicker() {
        const settings = state.audioSource?.settings || { desktop_mode: 'output', output_device_id: '', window: null };
        const mode = settings.desktop_mode === 'window' ? 'window' : 'output';
        setSegActive('listenSourceModeSeg', mode);
        if (mode === 'output') {
            const entries = [
                {
                    value: '',
                    label: state.outputs.default?.name
                        ? t('microphone_device_default', { name: state.outputs.default.name })
                        : t('microphone_device_default_unknown'),
                },
                ...(state.outputs.devices || []).map((d) => ({ value: d.id, label: d.name })),
            ];
            populateSelect($('listenSourceSelect'), entries, settings.output_device_id || '');
        } else {
            const wins = state.windows.windows || [];
            const entries = [
                { value: '', label: t('audio_choose_window') },
                ...wins.map((w, idx) => {
                    const exe = String(w.executable || '').split(/[\\/]/).pop();
                    return { value: String(idx), label: `[${exe}] ${w.title}` };
                }),
            ];
            const idx = wins.findIndex((w) => w.hwnd === settings.window?.hwnd && w.created === settings.window?.created);
            populateSelect($('listenSourceSelect'), entries, idx >= 0 ? String(idx) : '');
        }
    }

    function renderListenSection() {
        const cfg = state.uiConfig || {};
        const listenOn = cfg.listen_enabled !== false;
        $('listenEnabledToggle').checked = listenOn;
        $('navListenDot').className = `nav-status-dot ${listenOn && !cfg.recognition_paused ? 'on' : ''}`;

        const provider = cfg.provider || 'soniox';
        setSegActive('listenProviderSeg', provider);
        const providerDescEl = $('listenProviderDesc');
        if (providerDescEl) providerDescEl.textContent = '';

        const isRelay = cfg.mode === 'relay';
        $('listenApiKeyRow').hidden = isRelay || provider === 'local';
        $('listenLocalStatusBanner').hidden = provider !== 'local';
        if (provider === 'local') {
            const env = state.speak?.env || {};
            $('listenLocalStatusText').textContent = `${t('local_asr_label')}: ${env.local_asr_ready ? '✓' : '✗'} · ${t('local_translation_label')}: ${env.local_mt_ready ? '✓' : '✗'}`;
        }

        const keySource = cfg.key_source || 'none';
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
        }

        const modelInfo = (cfg.provider_models || {})[provider];
        const modelOptions = modelInfo && Array.isArray(modelInfo.options) ? modelInfo.options : [];
        $('listenModelRow').hidden = modelOptions.length === 0;
        if (modelOptions.length > 0) {
            populateSelect(
                $('listenModelSelect'),
                modelOptions.map((m) => ({ value: m.id, label: m.label || m.id })),
                modelInfo.current || modelOptions[0].id,
            );
        }

        if (langCatalog && Array.isArray(cfg.languages) && cfg.languages.length) {
            langCatalog.setCodes(cfg.languages);
        }
        mountStarredLangPicker('listenTargetLangHost', cfg.translation_target_lang || 'zh', {
            fallback: 'zh',
            onChange: async (lang) => {
                try {
                    await apiJson('/translation-lang', {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ target_lang: lang }),
                    });
                    if (state.uiConfig) state.uiConfig.translation_target_lang = lang;
                    showToast(t('settings_saved'));
                } catch (err) { showToast(err.message, true); }
            },
        });

        $('listenTranslationModeSelect').value = cfg.translation_ui_mode || 'hybrid';
        $('listenSpeakerLabelsToggle').checked = !cfg.hide_speaker_labels;
        const flow = localStorage.getItem('subtitleFlowDirection') === 'down' ? 'down' : 'up';
        setSegActive('listenFlowDirSeg', flow);

        $('listenSegmentModeRow').hidden = !cfg.capabilities?.segment_mode;
        if (cfg.segment_mode) $('listenSegmentModeSelect').value = cfg.segment_mode;
        $('listenInterruptRepairRow').hidden = !cfg.interrupt_repair_supported;
        $('listenInterruptRepairToggle').checked = !!cfg.interrupt_repair_enabled;
        $('listenSleepSilenceToggle').checked = !!cfg.sleep_on_silence_enabled;
        $('listenAutoRestartToggle').checked = localStorage.getItem('autoRestartEnabled') !== 'false';
        $('listenOscRow').hidden = !state.packs.vrchat;

        renderListenSourcePicker();
    }

    function renderSpeakSection() {
        const vrchatOn = !!state.packs.vrchat;
        $('navSpeak').hidden = !vrchatOn;
        if (!vrchatOn && $('pageSpeak').classList.contains('active')) {
            selectSection('listen');
        }

        const sp = state.speak;
        if (!sp || !sp.config) return;
        const c = sp.config;
        const st = sp.status || {};
        const env = sp.env || {};

        $('speakEnabledToggle').checked = !!c.enabled;
        let dotClass = '';
        if (st.state === 'error' && st.error) dotClass = 'error';
        else if (c.enabled && st.muted_by_vrchat) dotClass = 'muted';
        else if (c.enabled && !st.paused) dotClass = 'on';
        $('navSpeakDot').className = `nav-status-dot ${dotClass}`;

        const micEntries = [
            {
                value: '',
                label: state.microphones.default?.name
                    ? t('microphone_device_default', { name: state.microphones.default.name })
                    : t('microphone_device_default_unknown'),
            },
            ...(state.microphones.devices || []).map((d) => ({ value: d.id, label: d.name })),
        ];
        populateSelect($('speakMicSelect'), micEntries, c.microphone_device_id || '');

        setSegActive('speakAsrProviderSeg', c.asr_provider || 'qwen');
        $('speakIntlRow').hidden = c.asr_provider !== 'qwen';

        // Compact env / local readiness pills (reusing existing LLM_*, no DEEPSEEK_API_KEY)
        const pillHost = $('speakEnvStatusRow');
        pillHost.replaceChildren();
        const addPill = (label, ok) => {
            const el = document.createElement('span');
            el.className = `env-pill ${ok ? 'ok' : 'missing'}`;
            el.textContent = `${ok ? '✓' : '!'} ${label}`;
            pillHost.appendChild(el);
        };
        if (c.asr_provider === 'qwen') {
            addPill('DASHSCOPE_API_KEY', !!env.dashscope_env_present);
            if (c.mode !== 'asr_only') {
                addPill(env.llm_model ? `LLM (${env.llm_model})` : 'LLM_API_KEY / LLM_BASE_URL', !!env.llm_env_present);
            }
        } else {
            addPill('Qwen3-ASR', !!env.local_asr_ready);
            if (c.mode !== 'asr_only') {
                addPill('Hy-MT', !!env.local_mt_ready);
            }
        }

        setSegActive('speakModeSeg', c.mode || 'translate');
        document.querySelectorAll('.speak-translate-only').forEach((el) => {
            el.hidden = c.mode === 'asr_only';
        });

        mountStarredLangPicker('speakSourceLangHost', c.source_language || 'auto', {
            customLanguages: speakLangList,
            fallback: 'auto',
            emptyOption: { value: 'auto', label: t('speak_lang_auto') },
            onChange: (val) => { void patchSpeak({ source_language: val }); },
        });
        mountStarredLangPicker('speakTargetLangHost', c.target_language || 'ja', {
            customLanguages: speakLangList,
            fallback: 'ja',
            onChange: (val) => { void patchSpeak({ target_language: val }); },
        });
        mountStarredLangPicker('speakFallbackLangHost', c.fallback_language || '', {
            customLanguages: speakLangList,
            fallback: '',
            emptyOption: { value: '', label: t('speak_fallback_none') },
            onChange: (val) => { void patchSpeak({ fallback_language: val }); },
        });
        mountStarredLangPicker('speakSecondaryLangHost', c.secondary_target_language || '', {
            customLanguages: speakLangList,
            fallback: '',
            emptyOption: { value: '', label: t('speak_lang_none') },
            onChange: (val) => { void patchSpeak({ secondary_target_language: val }); },
        });

        $('speakSmartPrimaryToggle').checked = !!c.smart_target_primary;
        $('speakSmartSecondaryToggle').checked = !!c.smart_target_secondary;
        $('speakShowOriginalToggle').checked = !!c.show_original_in_chatbox;
        $('speakSendPartialToggle').checked = !!c.send_partial_to_chatbox;
        $('speakFollowMuteToggle').checked = !!c.follow_vrchat_mute;
        $('speakVadEnabledToggle').checked = !!c.vad_enabled;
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
    }

    function renderOutputSection() {
        const cfg = state.uiConfig || {};
        $('outputThemeChromaBtn').hidden = !cfg.enable_chroma_theme;
        applyThemeFromStorage();
        $('outputAlwaysOnTopToggle').checked = !!cfg.window_on_top;
        $('outputCjkFontToggle').checked = localStorage.getItem('useBundledCjkFont') === 'true';
        $('outputCjkFontToggle').disabled = !cfg.custom_font_available;

        const vrchatOn = !!state.packs.vrchat;
        $('outputVrRow').hidden = !vrchatOn;
        $('outputVrAttachRow').hidden = !vrchatOn;
        $('outputObsCard').hidden = !state.packs.obs;
        $('outputObsUrlValue').textContent = cfg.obs_url || '';
        $('outputTranscriptCard').hidden = !state.packs.transcript;
        if (cfg.transcript_settings) {
            $('outputTranscriptAutoSaveToggle').checked = !!cfg.transcript_settings.auto_save;
            $('outputTranscriptFormatSelect').value = cfg.transcript_settings.format || 'srt';
        }
    }

    function renderAccountSection() {
        const cfg = state.uiConfig || {};
        const relayAvail = !!cfg.relay_available;
        $('accountModeCard').hidden = !relayAvail;
        setSegActive('accountModeSeg', cfg.mode || 'direct');
        $('accountModeHint').textContent = cfg.mode === 'relay' ? t('conn_mode_relay_desc') : t('conn_mode_direct_desc');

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
            const badge = document.createElement('span');
            badge.className = `env-pill ${ok ? 'ok' : 'missing'}`;
            badge.textContent = ok ? t('settings_env_detected') : t('settings_env_missing');
            box.append(label, badge);
            grid.appendChild(box);
        });
    }

    function renderAboutSection() {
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
        packDefs.forEach((p) => {
            const row = document.createElement('label');
            row.className = 'field-row toggle-row';
            const info = document.createElement('div');
            info.className = 'field-info';
            const title = document.createElement('div');
            title.className = 'field-label';
            title.textContent = t(p.nameKey);
            const desc = document.createElement('div');
            desc.className = 'field-hint';
            desc.textContent = t(p.descKey);
            info.append(title, desc);
            const toggle = document.createElement('input');
            toggle.type = 'checkbox';
            toggle.className = 'switch-input';
            toggle.checked = !!state.packs[p.id];
            toggle.addEventListener('change', async () => {
                const next = { ...state.packs, [p.id]: toggle.checked };
                try {
                    const res = await apiJson('/feature-packs', {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ packs: next }),
                    });
                    state.packs = res.packs || next;
                    try {
                        const raw = JSON.parse(localStorage.getItem('featurePacks.v1') || '{}');
                        raw.version = 1;
                        raw.confirmed = true;
                        raw.enabled = state.packs;
                        localStorage.setItem('featurePacks.v1', JSON.stringify(raw));
                    } catch (_) {}
                    renderListenSection();
                    renderSpeakSection();
                    renderOutputSection();
                } catch (err) {
                    toggle.checked = !toggle.checked;
                    showToast(err.message, true);
                }
            });
            row.append(info, toggle);
            host.appendChild(row);
        });
    }

    // ── Data loading ─────────────────────────────────────────────────

    async function loadAll() {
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
        ]);

        if (results[0].status === 'fulfilled') state.uiConfig = results[0].value;
        if (results[1].status === 'fulfilled') state.audioSource = results[1].value;
        if (results[2].status === 'fulfilled') state.outputs = results[2].value;
        if (results[3].status === 'fulfilled') state.windows = results[3].value;
        if (results[4].status === 'fulfilled') state.microphones = results[4].value;
        if (results[5].status === 'fulfilled') state.speak = results[5].value;
        if (results[6].status === 'fulfilled') state.packs = results[6].value.packs || {};
        if (results[7].status === 'fulfilled') $('listenOscToggle').checked = !!results[7].value.enabled;
        if (results[8].status === 'fulfilled') {
            $('outputListenOverlayToggle').checked = !!results[8].value.open;
            $('outputListenOverlayToggle').disabled = !results[8].value.available;
        }
        if (results[9].status === 'fulfilled') {
            $('outputListenVrToggle').checked = !!results[9].value.open;
            $('outputListenVrToggle').disabled = !results[9].value.available;
            if (results[9].value.attach_mode) $('outputVrAttachSelect').value = results[9].value.attach_mode;
        }

        if (state.uiConfig) {
            $('sharedSensitiveFilterToggle').checked = !!state.uiConfig.osc_sensitive_filter_enabled;
            $('sharedSensitiveNoticeToggle').checked = !!state.uiConfig.osc_sensitive_filter_notice_disabled;
        }

        renderListenSection();
        renderSpeakSection();
        renderOutputSection();
        renderAccountSection();
        renderAboutSection();
    }

    async function patchSpeak(patch) {
        try {
            const res = await apiJson('/speak/config', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(patch),
            });
            state.speak = res;
            try {
                localStorage.setItem('speakSettings.v1', JSON.stringify(res.config || {}));
            } catch (_) {}
            renderSpeakSection();
            renderAccountSection();
        } catch (err) {
            showToast(err.message, true);
            renderSpeakSection();
        }
    }

    async function pushListenSource(nextSettings) {
        try {
            const res = await apiJson('/audio-source', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ settings: nextSettings }),
            });
            state.audioSource = res;
            renderListenSourcePicker();
            showToast(t('settings_saved'));
        } catch (err) {
            showToast(err.message, true);
        }
    }

    // ── Event wiring ─────────────────────────────────────────────────

    function bindEvents() {
        document.querySelectorAll('.nav-item').forEach((btn) => {
            btn.addEventListener('click', () => selectSection(btn.dataset.section));
        });

        document.addEventListener('mousedown', (ev) => {
            if (!ev.target.closest('.custom-select') && !ev.target.closest('.custom-select-menu')) {
                if (languageUi) languageUi.closeSelectMenu();
            }
        }, true);

        // Listen
        $('listenEnabledToggle').addEventListener('change', async (e) => {
            try {
                const res = await apiJson('/listen/enabled', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ enabled: e.target.checked }),
                });
                if (state.uiConfig) state.uiConfig.listen_enabled = !!res.enabled;
                localStorage.setItem('listenEnabled', res.enabled ? 'true' : 'false');
                renderListenSection();
            } catch (err) {
                e.target.checked = !e.target.checked;
                showToast(err.message, true);
            }
        });

        bindSeg('listenSourceModeSeg', (mode) => {
            const current = { ...(state.audioSource?.settings || {}), desktop_enabled: true, microphone_enabled: false, desktop_mode: mode };
            if (state.audioSource) state.audioSource.settings = current;
            renderListenSourcePicker();
            if (mode === 'output') void pushListenSource(current);
        });

        $('listenSourceSelect').addEventListener('change', (e) => {
            const current = { ...(state.audioSource?.settings || {}), desktop_enabled: true, microphone_enabled: false };
            if (current.desktop_mode === 'window') {
                const idx = Number(e.target.value);
                current.window = Number.isInteger(idx) && e.target.value !== '' ? (state.windows.windows || [])[idx] : null;
                if (!current.window) return;
            } else {
                current.output_device_id = e.target.value;
            }
            void pushListenSource(current);
        });

        $('listenRefreshSourcesBtn').addEventListener('click', async () => {
            const [o, w] = await Promise.allSettled([
                apiJson('/output-devices', { cache: 'no-store' }),
                apiJson('/audio-windows', { cache: 'no-store' }),
            ]);
            if (o.status === 'fulfilled') state.outputs = o.value;
            if (w.status === 'fulfilled') state.windows = w.value;
            renderListenSourcePicker();
        });

        bindSeg('listenProviderSeg', async (provider) => {
            if (state.uiConfig) state.uiConfig.provider = provider;
            renderListenSection();
            if (provider === 'local' || state.uiConfig?.mode === 'relay') {
                try {
                    await apiJson('/setup', {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ provider, mode: state.uiConfig?.mode || 'direct' }),
                    });
                    await loadAll();
                    showToast(t('settings_saved'));
                } catch (err) {
                    showToast(err.message, true);
                }
            }
        });

        $('listenApplyProviderBtn').addEventListener('click', async () => {
            const provider = document.querySelector('#listenProviderSeg .seg-btn.active')?.dataset.val || 'soniox';
            const apiKey = $('listenApiKeyInput').value.trim();
            const model = $('listenModelRow').hidden ? undefined : $('listenModelSelect').value;
            try {
                await apiJson('/setup', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        provider,
                        api_key: apiKey || null,
                        use_env: !apiKey,
                        model,
                        mode: state.uiConfig?.mode || 'direct',
                    }),
                });
                $('listenApiKeyInput').value = '';
                await loadAll();
                showToast(t('settings_saved'));
            } catch (err) {
                showToast(err.message, true);
            }
        });

        $('listenTranslationModeSelect').addEventListener('change', async (e) => {
            try {
                await apiJson('/translation-mode', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ mode: e.target.value }),
                });
                localStorage.setItem('translationUiMode', e.target.value);
                showToast(t('settings_saved'));
            } catch (err) { showToast(err.message, true); }
        });

        $('listenSpeakerLabelsToggle').addEventListener('change', async (e) => {
            try {
                await apiJson('/speaker-labels', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ hide: !e.target.checked }),
                });
            } catch (err) { showToast(err.message, true); }
        });

        bindSeg('listenFlowDirSeg', (dir) => {
            localStorage.setItem('subtitleFlowDirection', dir);
        });

        $('listenOscToggle').addEventListener('change', async (e) => {
            try {
                await apiJson('/osc-translation', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ enabled: e.target.checked }),
                });
            } catch (err) {
                e.target.checked = !e.target.checked;
                showToast(err.message, true);
            }
        });

        $('listenSegmentModeSelect').addEventListener('change', async (e) => {
            try {
                await apiJson('/segment-mode', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ mode: e.target.value }),
                });
                localStorage.setItem('segmentMode', e.target.value);
            } catch (err) { showToast(err.message, true); }
        });

        $('listenInterruptRepairToggle').addEventListener('change', async (e) => {
            try {
                await apiJson('/interrupt-repair', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ enabled: e.target.checked }),
                });
                localStorage.setItem('interruptRepairEnabled', String(e.target.checked));
            } catch (err) { showToast(err.message, true); }
        });

        $('listenSleepSilenceToggle').addEventListener('change', async (e) => {
            try {
                await apiJson('/sleep-on-silence', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ enabled: e.target.checked }),
                });
                localStorage.setItem('sleepOnSilenceEnabled', String(e.target.checked));
            } catch (err) { showToast(err.message, true); }
        });

        $('listenAutoRestartToggle').addEventListener('change', (e) => {
            localStorage.setItem('autoRestartEnabled', String(e.target.checked));
        });

        // Speak
        $('speakEnabledToggle').addEventListener('change', (e) => { void patchSpeak({ enabled: e.target.checked }); });
        $('speakMicSelect').addEventListener('change', (e) => { void patchSpeak({ microphone_device_id: e.target.value }); });
        $('speakRefreshMicsBtn').addEventListener('click', async () => {
            try {
                state.microphones = await apiJson('/microphones', { cache: 'no-store' });
                renderSpeakSection();
            } catch (_) {}
        });

        // Model switch: Local checks both ASR + MT models and prompts download if missing; Cancel reverts to Qwen
        bindSeg('speakAsrProviderSeg', async (val) => {
            if (val === 'local') {
                let env = state.speak?.env || {};
                try {
                    const fresh = await apiJson('/speak/config', { cache: 'no-store' });
                    if (fresh && fresh.env) env = fresh.env;
                } catch (_) {}
                const missing = [];
                if (!env.local_asr_ready) missing.push('Qwen3-ASR');
                if (!env.local_mt_ready) missing.push('Hy-MT');
                if (missing.length > 0) {
                    openLocalMissingModal(
                        missing,
                        async () => {
                            await patchSpeak({ asr_provider: 'local' });
                            await loadAll();
                        },
                        () => {
                            setSegActive('speakAsrProviderSeg', 'qwen');
                        },
                    );
                    return;
                }
            }
            void patchSpeak({ asr_provider: val });
        });

        bindSeg('speakModeSeg', (val) => { void patchSpeak({ mode: val }); });
        $('speakSmartPrimaryToggle').addEventListener('change', (e) => { void patchSpeak({ smart_target_primary: e.target.checked }); });
        $('speakSmartSecondaryToggle').addEventListener('change', (e) => { void patchSpeak({ smart_target_secondary: e.target.checked }); });
        $('speakShowOriginalToggle').addEventListener('change', (e) => { void patchSpeak({ show_original_in_chatbox: e.target.checked }); });
        $('speakSendPartialToggle').addEventListener('change', (e) => { void patchSpeak({ send_partial_to_chatbox: e.target.checked }); });
        $('speakFollowMuteToggle').addEventListener('change', (e) => { void patchSpeak({ follow_vrchat_mute: e.target.checked }); });
        $('speakVadEnabledToggle').addEventListener('change', (e) => { void patchSpeak({ vad_enabled: e.target.checked }); });

        $('speakVadThresholdRange').addEventListener('input', (e) => {
            $('speakVadThresholdOut').textContent = Number(e.target.value).toFixed(2);
        });
        $('speakVadThresholdRange').addEventListener('change', (e) => {
            void patchSpeak({ vad_threshold: Number(e.target.value) });
        });
        $('speakVadSilenceRange').addEventListener('input', (e) => {
            $('speakVadSilenceOut').textContent = `${Number(e.target.value).toFixed(1)} s`;
        });
        $('speakVadSilenceRange').addEventListener('change', (e) => {
            void patchSpeak({ vad_silence_duration: Number(e.target.value) });
        });
        $('speakTailProtectionRange').addEventListener('input', (e) => {
            $('speakTailProtectionOut').textContent = `${Number(e.target.value)} ms`;
        });
        $('speakTailProtectionRange').addEventListener('change', (e) => {
            void patchSpeak({ tail_protection_ms: Number(e.target.value) });
        });
        bindSeg('speakFormalitySeg', (val) => { void patchSpeak({ formality: val }); });
        $('speakIntlToggle').addEventListener('change', (e) => { void patchSpeak({ use_international_endpoint: e.target.checked }); });
        $('speakSaveHotwordsBtn').addEventListener('click', async () => {
            await patchSpeak({ hotwords: $('speakHotwordsInput').value });
            showToast(t('settings_saved'));
        });

        // Shared OSC sensitive filter
        $('sharedSensitiveFilterToggle').addEventListener('change', async (e) => {
            try {
                await apiJson('/osc-sensitive-filter', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ enabled: e.target.checked }),
                });
                localStorage.setItem('oscSensitiveFilterEnabled', String(e.target.checked));
            } catch (err) { showToast(err.message, true); }
        });
        $('sharedSensitiveNoticeToggle').addEventListener('change', async (e) => {
            try {
                await apiJson('/osc-sensitive-filter-notice', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ disabled: e.target.checked }),
                });
                localStorage.setItem('oscSensitiveFilterNoticeDisabled', String(e.target.checked));
            } catch (err) { showToast(err.message, true); }
        });

        // Output
        bindSeg('outputThemeSeg', (theme) => {
            localStorage.setItem('theme', theme);
            applyThemeFromStorage();
        });
        $('outputAlwaysOnTopToggle').addEventListener('change', async (e) => {
            localStorage.setItem('windowAlwaysOnTop', String(e.target.checked));
            try {
                await apiJson('/window-on-top', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ on_top: e.target.checked }),
                });
            } catch (err) { showToast(err.message, true); }
        });
        $('outputCjkFontToggle').addEventListener('change', async (e) => {
            localStorage.setItem('useBundledCjkFont', String(e.target.checked));
            try {
                await apiJson('/subtitle-font', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ use_bundled_cjk_fonts: e.target.checked }),
                });
            } catch (err) { showToast(err.message, true); }
        });

        $('outputListenOverlayToggle').addEventListener('change', async (e) => {
            try {
                await apiJson('/overlay', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ action: e.target.checked ? 'open' : 'close' }),
                });
            } catch (err) { e.target.checked = !e.target.checked; showToast(err.message, true); }
        });
        $('outputListenVrToggle').addEventListener('change', async (e) => {
            try {
                await apiJson('/vr-overlay', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ action: e.target.checked ? 'open' : 'close' }),
                });
            } catch (err) { e.target.checked = !e.target.checked; showToast(err.message, true); }
        });
        $('outputVrAttachSelect').addEventListener('change', async (e) => {
            await fetch('/vr-overlay', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ action: 'config', attach_mode: e.target.value }),
            }).catch(() => {});
        });
        $('outputVrResetBtn').addEventListener('click', async () => {
            await fetch('/vr-overlay', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ action: 'reset_position' }),
            }).catch(() => {});
            showToast(t('vr_reset_position'));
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

        $('outputTranscriptAutoSaveToggle').addEventListener('change', async (e) => {
            try {
                await apiJson('/transcript/settings', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ auto_save: e.target.checked }),
                });
            } catch (err) { showToast(err.message, true); }
        });
        $('outputTranscriptFormatSelect').addEventListener('change', async (e) => {
            try {
                await apiJson('/transcript/settings', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ format: e.target.value }),
                });
            } catch (err) { showToast(err.message, true); }
        });

        // Account mode
        bindSeg('accountModeSeg', async (mode) => {
            try {
                await apiJson('/setup', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ provider: state.uiConfig?.provider || 'soniox', mode }),
                });
                await loadAll();
                showToast(t('settings_saved'));
            } catch (err) { showToast(err.message, true); }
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
            window.close();
        });

        // Live cross-window sync
        window.addEventListener('storage', (ev) => {
            if (ev.key === 'theme') applyThemeFromStorage();
            if (ev.key === 'speakSettings.v1' || ev.key === 'listenEnabled') void loadAll();
        });
        window.addEventListener('hashchange', () => {
            const hash = window.location.hash.replace(/^#/, '');
            if (hash) selectSection(hash);
        });
    }

    function connectWs() {
        try {
            const proto = window.location.protocol === 'https:' ? 'wss' : 'ws';
            const ws = new WebSocket(`${proto}://${window.location.host}/ws?client=settings`);
            ws.onmessage = (ev) => {
                try {
                    const frame = JSON.parse(ev.data);
                    if (frame.type === 'speak_config' && state.speak) {
                        state.speak.config = { ...state.speak.config, ...frame.config };
                        renderSpeakSection();
                    } else if (frame.type === 'speak_status' && state.speak) {
                        state.speak.status = { ...state.speak.status, ...frame };
                        if (typeof frame.enabled === 'boolean') state.speak.config.enabled = frame.enabled;
                        renderSpeakSection();
                    } else if (frame.type === 'listen_enabled' && state.uiConfig) {
                        state.uiConfig.listen_enabled = !!frame.enabled;
                        renderListenSection();
                    } else if (frame.type === 'recognition_paused' && state.uiConfig) {
                        state.uiConfig.recognition_paused = !!frame.paused;
                        renderListenSection();
                    } else if (frame.type === 'overlay_visibility') {
                        $('outputListenOverlayToggle').checked = !!frame.visible;
                    } else if (frame.type === 'vr_overlay_visibility') {
                        $('outputListenVrToggle').checked = !!frame.visible;
                    } else if (frame.type === 'window_on_top') {
                        $('outputAlwaysOnTopToggle').checked = !!frame.on_top;
                    } else if (frame.type === 'settings_navigate' && frame.section) {
                        selectSection(frame.section);
                    }
                } catch (_) {}
            };
            ws.onclose = () => { setTimeout(connectWs, 3000); };
        } catch (_) {}
    }

    window.SettingsApp = {
        selectSection,
        loadAll,
    };

    document.addEventListener('DOMContentLoaded', () => {
        applyThemeFromStorage();
        applyStaticI18n();
        bindEvents();
        const initialHash = window.location.hash.replace(/^#/, '');
        selectSection(initialHash || 'listen');
        void loadAll();
        connectWs();
    });
})();
