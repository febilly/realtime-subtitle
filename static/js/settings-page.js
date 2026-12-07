(function (root) {
    'use strict';

    const t = (key, vars) => {
        try {
            if (root.I18N && typeof root.I18N.t === 'function') {
                return root.I18N.t(key, vars);
            }
        } catch (_) {}
        return key;
    };

    const SPEAK_LANGS = ['ja', 'en', 'zh', 'zh-Hant', 'ko', 'fr', 'de', 'es', 'ru', 'pt', 'it', 'th', 'vi', 'id'];

    const state = {
        uiConfig: null,
        audioSource: null,
        outputs: { available: false, default: null, devices: [] },
        windows: { available: false, windows: [] },
        microphones: { available: false, default: null, devices: [] },
        speak: null,
        packs: {},
        toastTimer: null,
    };

    const $ = (id) => document.getElementById(id);

    function showToast(msg, isError = false) {
        const el = $('settingsPageToast');
        if (!el) return;
        el.textContent = msg;
        el.classList.toggle('error', !!isError);
        el.hidden = false;
        if (state.toastTimer) clearTimeout(state.toastTimer);
        state.toastTimer = setTimeout(() => { el.hidden = true; }, 2600);
    }

    async function apiJson(url, init) {
        const resp = await fetch(url, init);
        const data = await resp.json();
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

    function langLabel(code) {
        if (!code) return t('speak_lang_none');
        if (code === 'auto') return t('speak_lang_auto');
        const key = `lang_${String(code).toLowerCase().replace(/-/g, '_')}`;
        const localized = t(key);
        return (localized && localized !== key) ? localized : code.toUpperCase();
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

    // ── Section Navigation ───────────────────────────────────────────

    function selectSection(section) {
        const valid = ['listen', 'speak', 'output', 'account', 'about'];
        const target = valid.includes(section) ? section : 'listen';
        document.querySelectorAll('.nav-item').forEach((btn) => {
            const active = btn.dataset.section === target;
            btn.classList.toggle('active', active);
            btn.setAttribute('aria-selected', String(active));
        });
        document.querySelectorAll('.settings-page').forEach((page) => {
            page.classList.toggle('active', page.dataset.page === target);
        });
        if (window.location.hash !== `#${target}`) {
            try { history.replaceState(null, '', `#${target}`); } catch (_) {}
        }
    }

    function applyStaticI18n() {
        const map = {
            navAppTitle: 'settings',
            navListenLabel: 'settings_nav_listen',
            navListenSub: 'settings_nav_listen_sub',
            navSpeakLabel: 'settings_nav_speak',
            navSpeakSub: 'settings_nav_speak_sub',
            navOutputLabel: 'settings_nav_output',
            navOutputSub: 'settings_nav_output_sub',
            navAccountLabel: 'settings_nav_account',
            navAccountSub: 'settings_nav_account_sub',
            navAboutLabel: 'settings_nav_about',
            navAboutSub: 'settings_nav_about_sub',
            listenPageTitle: 'settings_nav_listen',
            listenPageDesc: 'settings_listen_desc',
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
            listenOscLabel: 'settings_listen_osc_label',
            listenOscHint: 'settings_listen_osc_hint',
            listenMoreSummary: 'settings_more',
            listenSegmentModeLabel: 'segment_mode_setting',
            listenInterruptRepairLabel: 'interrupt_repair_setting',
            listenSleepSilenceLabel: 'sleep_on_silence_setting',
            listenAutoRestartLabel: 'auto_restart_setting',

            speakPageTitle: 'settings_nav_speak',
            speakPageDesc: 'settings_speak_desc',
            speakMasterLabel: 'settings_enabled',
            speakInputCardTitle: 'settings_card_speak_input',
            speakMicSelectLabel: 'speak_mic_device_label',
            speakRefreshMicsBtn: 'audio_refresh_sources',
            speakAsrProviderLabel: 'settings_speak_asr_label',
            speakAsrQwenBtn: 'speak_asr_qwen',
            speakAsrLocalBtn: 'provider_local',
            speakLocalMtLabel: 'settings_speak_local_mt_label',
            speakLocalMtHint: 'settings_speak_local_mt_hint',
            speakMtLocalBtn: 'provider_local',
            speakMtCloudBtn: 'speak_mt_cloud',
            speakLangCardTitle: 'settings_card_languages',
            speakModeLabel: 'settings_speak_mode_label',
            speakModeTranslateBtn: 'speak_mode_translate',
            speakModeAsrOnlyBtn: 'speak_mode_asr_only',
            speakSourceLangLabel: 'settings_speak_source_lang',
            speakTargetLangLabel: 'speak_target_lang_label',
            speakSecondaryLangLabel: 'speak_secondary_lang_label',
            speakSecondaryLangHint: 'settings_speak_secondary_hint',
            speakFallbackLangLabel: 'speak_fallback_lang_label',
            speakFallbackLangHint: 'settings_speak_fallback_hint',
            speakSmartPrimaryLabel: 'speak_smart_target_label',
            speakSmartPrimaryHint: 'settings_speak_smart_hint',
            speakSmartSecondaryLabel: 'settings_speak_smart_secondary',
            speakChatboxCardTitle: 'settings_card_chatbox',
            speakChatboxInfoBanner: 'settings_speak_chatbox_info',
            speakShowOriginalLabel: 'settings_speak_show_original',
            speakSendPartialLabel: 'settings_speak_send_partial',
            sharedSensitiveFilterLabel: 'osc_sensitive_filter_setting',
            sharedSensitiveNoticeLabel: 'osc_sensitive_filter_notice_setting',
            speakMoreSummary: 'settings_more',
            speakFollowMuteLabel: 'settings_speak_follow_mute',
            speakFollowMuteHint: 'settings_speak_follow_mute_hint',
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
            outputPageDesc: 'settings_output_desc',
            outputMainWindowCardTitle: 'settings_card_main_window',
            outputThemeLabel: 'settings_theme_label',
            outputThemeLightBtn: 'settings_theme_light',
            outputThemeDarkBtn: 'settings_theme_dark',
            outputThemeChromaBtn: 'settings_theme_chroma',
            outputAlwaysOnTopLabel: 'settings_always_on_top',
            outputAlwaysOnTopHint: 'settings_always_on_top_hint',
            outputCjkFontLabel: 'bundled_cjk_font',
            outputSelfTimelineLabel: 'settings_self_timeline',
            outputSelfTimelineHint: 'settings_self_timeline_hint',
            outputDesktopOverlayCardTitle: 'settings_card_desktop_overlays',
            outputListenOverlayLabel: 'settings_overlay_others',
            outputListenOverlayHint: 'settings_overlay_others_hint',
            outputSpeakOverlayLabel: 'settings_overlay_self',
            outputSpeakOverlayHint: 'settings_overlay_self_hint',
            outputVrOverlayCardTitle: 'settings_card_vr_overlays',
            outputListenVrLabel: 'settings_vr_overlay_others',
            outputSpeakVrLabel: 'settings_vr_overlay_self',
            outputVrAttachLabel: 'vr_attach_mode_setting',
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
        };
        Object.entries(map).forEach(([id, key]) => {
            const el = $(id);
            if (!el) return;
            const text = t(key);
            if (text && text !== key) el.textContent = text;
        });
        document.title = `${t('settings')} - Realtime Subtitle`;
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
        const paused = !!cfg.recognition_paused;
        $('listenEnabledToggle').checked = !paused;
        $('navListenDot').className = `nav-status-dot ${paused ? '' : 'on'}`;

        const provider = cfg.provider || 'soniox';
        setSegActive('listenProviderSeg', provider);
        $('listenProviderDesc').textContent = t(`provider_${provider}_desc`);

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

        const langs = Array.isArray(cfg.languages) && cfg.languages.length ? cfg.languages : SPEAK_LANGS;
        populateSelect(
            $('listenTargetLangSelect'),
            langs.map((code) => ({ value: code, label: langLabel(code) })),
            cfg.translation_target_lang || 'zh',
        );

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
        const sp = state.speak;
        if (!sp || !sp.config) return;
        const c = sp.config;
        const st = sp.status || {};
        const env = sp.env || {};

        $('speakEnabledToggle').checked = !!c.enabled;
        let dotClass = '';
        if (st.state === 'error' && st.error) dotClass = 'error';
        else if (c.enabled && st.muted_by_vrchat) dotClass = 'muted';
        else if (c.enabled) dotClass = 'on';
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
        $('speakAsrProviderHint').textContent = c.asr_provider === 'local'
            ? t('speak_asr_local_hint')
            : t('speak_asr_qwen_hint');
        $('speakLocalMtRow').hidden = c.asr_provider !== 'local';
        setSegActive('speakLocalMtSeg', c.local_translation_model || 'local');
        $('speakIntlRow').hidden = c.asr_provider !== 'qwen';

        // Env / local readiness pills
        const pillHost = $('speakEnvStatusRow');
        pillHost.replaceChildren();
        const addPill = (label, ok) => {
            const el = document.createElement('span');
            el.className = `env-pill ${ok ? 'ok' : 'missing'}`;
            el.textContent = `${ok ? '✓' : '!' } ${label}`;
            pillHost.appendChild(el);
        };
        if (c.asr_provider === 'qwen') {
            addPill('DASHSCOPE_API_KEY', !!env.dashscope_env_present);
            if (c.mode !== 'asr_only') {
                addPill(env.deepseek_env_source || 'DEEPSEEK_API_KEY', !!env.deepseek_env_present);
            }
        } else {
            addPill('Qwen3-ASR (Local)', !!env.local_asr_ready);
            if (c.mode !== 'asr_only') {
                if (c.local_translation_model === 'cloud') {
                    addPill(env.deepseek_env_source || 'DEEPSEEK_API_KEY', !!env.deepseek_env_present);
                } else {
                    addPill('Hy-MT (Local)', !!env.local_mt_ready);
                }
            }
        }

        setSegActive('speakModeSeg', c.mode || 'translate');
        document.querySelectorAll('.speak-translate-only').forEach((el) => {
            el.hidden = c.mode === 'asr_only';
        });

        const langOpts = SPEAK_LANGS.map((code) => ({ value: code, label: langLabel(code) }));
        populateSelect($('speakSourceLangSelect'), [{ value: 'auto', label: t('speak_lang_auto') }, ...langOpts], c.source_language || 'auto');
        populateSelect($('speakTargetLangSelect'), langOpts, c.target_language || 'ja');
        populateSelect($('speakSecondaryLangSelect'), [{ value: '', label: t('speak_lang_none') }, ...langOpts], c.secondary_target_language || '');
        populateSelect($('speakFallbackLangSelect'), [{ value: '', label: t('speak_lang_none') }, ...langOpts], c.fallback_language || '');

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
        $('outputSelfTimelineToggle').checked = localStorage.getItem('showSelfInTimeline') !== 'false';

        $('outputVrCard').hidden = !state.packs.vrchat;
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
            [env.deepseek_env_source || 'DEEPSEEK_API_KEY', !!env.deepseek_env_present],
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
            apiJson('/speak-overlay', { cache: 'no-store' }),
            apiJson('/vr-overlay', { cache: 'no-store' }),
            apiJson('/speak-vr-overlay', { cache: 'no-store' }),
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
            $('outputSpeakOverlayToggle').checked = !!results[9].value.open;
            $('outputSpeakOverlayToggle').disabled = !results[9].value.available;
        }
        if (results[10].status === 'fulfilled') {
            $('outputListenVrToggle').checked = !!results[10].value.open;
            $('outputListenVrToggle').disabled = !results[10].value.available;
            if (results[10].value.attach_mode) $('outputVrAttachSelect').value = results[10].value.attach_mode;
        }
        if (results[11].status === 'fulfilled') {
            $('outputSpeakVrToggle').checked = !!results[11].value.open;
            $('outputSpeakVrToggle').disabled = !results[11].value.available;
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

        // Listen
        $('listenEnabledToggle').addEventListener('change', async (e) => {
            const endpoint = e.target.checked ? '/resume' : '/pause';
            try {
                await apiJson(endpoint, { method: 'POST' });
                if (state.uiConfig) state.uiConfig.recognition_paused = !e.target.checked;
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

        $('listenTargetLangSelect').addEventListener('change', async (e) => {
            try {
                await apiJson('/translation-lang', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ target_lang: e.target.value }),
                });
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
            } catch (err) {
                showToast(err.message, true);
            }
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
        bindSeg('speakAsrProviderSeg', (val) => { void patchSpeak({ asr_provider: val }); });
        bindSeg('speakLocalMtSeg', (val) => { void patchSpeak({ local_translation_model: val }); });
        bindSeg('speakModeSeg', (val) => { void patchSpeak({ mode: val }); });
        $('speakSourceLangSelect').addEventListener('change', (e) => { void patchSpeak({ source_language: e.target.value }); });
        $('speakTargetLangSelect').addEventListener('change', (e) => { void patchSpeak({ target_language: e.target.value }); });
        $('speakSecondaryLangSelect').addEventListener('change', (e) => { void patchSpeak({ secondary_target_language: e.target.value }); });
        $('speakFallbackLangSelect').addEventListener('change', (e) => { void patchSpeak({ fallback_language: e.target.value }); });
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
        $('outputSelfTimelineToggle').addEventListener('change', (e) => {
            localStorage.setItem('showSelfInTimeline', String(e.target.checked));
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
        $('outputSpeakOverlayToggle').addEventListener('change', async (e) => {
            try {
                await apiJson('/speak-overlay', {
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
        $('outputSpeakVrToggle').addEventListener('change', async (e) => {
            try {
                await apiJson('/speak-vr-overlay', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ action: e.target.checked ? 'open' : 'close' }),
                });
            } catch (err) { e.target.checked = !e.target.checked; showToast(err.message, true); }
        });
        $('outputVrAttachSelect').addEventListener('change', async (e) => {
            const payload = JSON.stringify({ action: 'config', attach_mode: e.target.value });
            await Promise.allSettled([
                fetch('/vr-overlay', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: payload }),
                fetch('/speak-vr-overlay', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: payload }),
            ]);
        });
        $('outputVrResetBtn').addEventListener('click', async () => {
            const payload = JSON.stringify({ action: 'reset_position' });
            await Promise.allSettled([
                fetch('/vr-overlay', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: payload }),
                fetch('/speak-vr-overlay', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: payload }),
            ]);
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
            if (ev.key === 'speakSettings.v1') void loadAll();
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
                    } else if (frame.type === 'recognition_paused' && state.uiConfig) {
                        state.uiConfig.recognition_paused = !!frame.paused;
                        renderListenSection();
                    } else if (frame.type === 'overlay_visibility') {
                        $('outputListenOverlayToggle').checked = !!frame.visible;
                    } else if (frame.type === 'speak_overlay_visibility') {
                        $('outputSpeakOverlayToggle').checked = !!frame.visible;
                    } else if (frame.type === 'vr_overlay_visibility') {
                        $('outputListenVrToggle').checked = !!frame.visible;
                    } else if (frame.type === 'speak_vr_overlay_visibility') {
                        $('outputSpeakVrToggle').checked = !!frame.visible;
                    } else if (frame.type === 'window_on_top') {
                        $('outputAlwaysOnTopToggle').checked = !!frame.on_top;
                    }
                } catch (_) {}
            };
            ws.onclose = () => { setTimeout(connectWs, 3000); };
        } catch (_) {}
    }

    document.addEventListener('DOMContentLoaded', () => {
        applyThemeFromStorage();
        applyStaticI18n();
        bindEvents();
        const initialSection = window.location.hash.replace(/^#/, '') || 'listen';
        selectSection(initialSection);
        void loadAll();
        connectWs();
    });

    root.SettingsApp = { selectSection, loadAll };
})(typeof window !== 'undefined' ? window : globalThis);
