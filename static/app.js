const INITIAL_UI_CONFIG = (window.__INITIAL_UI_CONFIG__ && typeof window.__INITIAL_UI_CONFIG__ === 'object')
    ? window.__INITIAL_UI_CONFIG__
    : {};

const customTooltip = CustomTooltip.create({ document, window });
customTooltip.init();

const subtitleContainer = document.getElementById('subtitleContainer');
const subtitleScroll = SubtitleScroll.create({ container: subtitleContainer, window });
subtitleScroll.init();
let subtitleFlowDirection = 'up';
const themeToggle = document.getElementById('themeToggle');
const themeIcon = document.getElementById('themeIcon');
const restartButton = document.getElementById('restartButton');
const pauseButton = document.getElementById('pauseButton');
const pauseIcon = document.getElementById('pauseIcon');
const autoRestartButton = document.getElementById('autoRestartButton');
const autoRestartIcon = document.getElementById('autoRestartIcon');
const audioSourceButton = document.getElementById('audioSourceButton');
const audioSourceIcon = document.getElementById('audioSourceIcon');
const speakButton = document.getElementById('speakButton');
const speakBar = document.getElementById('speakBar');
const overlayButton = document.getElementById('overlayButton');
const overlayIcon = document.getElementById('overlayIcon');
const vrOverlayButton = document.getElementById('vrOverlayButton');
let overlayOpen = !!INITIAL_UI_CONFIG.overlay_open;  // 原生字幕悬浮窗当前是否打开
const segmentModeButton = document.getElementById('segmentModeButton');
const segmentModeText = document.getElementById('segmentModeText');
const displayModeButton = document.getElementById('displayModeButton');
const displayModeText = document.getElementById('displayModeText');
const oscTranslationButton = document.getElementById('oscTranslationButton');
const oscTranslationIcon = document.getElementById('oscTranslationIcon');
const furiganaButton = document.getElementById('furiganaButton');
const furiganaIcon = document.getElementById('furiganaIcon');
const translationLangButton = document.getElementById('translationLangButton');
const translationLangIcon = document.getElementById('translationLangIcon');
const bottomSafeAreaButton = document.getElementById('bottomSafeAreaButton');
const bottomSafeAreaIcon = document.getElementById('bottomSafeAreaIcon');
const toastContainer = document.getElementById('toast');
const t = (key, vars) => {
    try {
        if (window.I18N && typeof window.I18N.t === 'function') {
            return window.I18N.t(key, vars);
        }
    } catch (error) {
        // ignore
    }
    return key;
};
const escapeHtml = RenderHtml.createEscapeHtml(document);

const baseBackendLocalizer = BackendMessage.createLocalizer({ t });
const localizeBackendMessage = (message) => window.ContentI18n.serverMessage(baseBackendLocalizer(message), I18N.lang);

// 由后端下发：锁定“手动控制”相关 UI
let lockManualControls = !!INITIAL_UI_CONFIG.lock_manual_controls;
let isRemoteClient = !!INITIAL_UI_CONFIG.is_remote_client;
let settingsWindowAvailable = INITIAL_UI_CONFIG.settings_window_available;

function applyRemoteReadonlyMode(remote) {
    isRemoteClient = !!remote;
    document.body.classList.toggle('remote-readonly', isRemoteClient);
}
if (isRemoteClient) applyRemoteReadonlyMode(true);

let settingsPopupRef = null;

if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
    window.addEventListener('beforeunload', () => {
        try {
            if (settingsPopupRef && !settingsPopupRef.closed) settingsPopupRef.close();
        } catch (_) {}
    });
}

function formatSettingsHash(section = 'listen', focus = '') {
    const sec = encodeURIComponent(String(section || 'listen'));
    const foc = String(focus || '').trim().toLowerCase();
    return foc ? `${sec}?focus=${encodeURIComponent(foc)}` : sec;
}

function openSettingsPopupSync(section = 'listen', options = {}) {
    if (typeof window === 'undefined' || typeof window.open !== 'function') return false;
    const focus = options && options.focus ? String(options.focus).trim().toLowerCase() : '';
    const hashFragment = formatSettingsHash(section, focus);
    try {
        if (settingsPopupRef && !settingsPopupRef.closed) {
            try {
                if (settingsPopupRef.SettingsApp && typeof settingsPopupRef.SettingsApp.selectSection === 'function') {
                    settingsPopupRef.SettingsApp.selectSection(section, focus ? { focus } : {});
                } else {
                    settingsPopupRef.location.hash = hashFragment;
                }
            } catch (_) {}
            try { settingsPopupRef.focus(); } catch (_) {}
            return true;
        }
    } catch (_) {
        settingsPopupRef = null;
    }
    const w = 860;
    const h = 620;
    const availW = (window.screen && window.screen.availWidth) || 1280;
    const availH = (window.screen && window.screen.availHeight) || 800;
    const availL = (window.screen && window.screen.availLeft) || 0;
    const availT = (window.screen && window.screen.availTop) || 0;
    const left = Math.max(availL, Math.round(availL + (availW - w) / 2));
    const top = Math.max(availT, Math.round(availT + (availH - h) / 2));
    const features = `popup=yes,width=${w},height=${h},left=${left},top=${top},resizable=yes,scrollbars=yes`;
    const popup = window.open(`/settings#${hashFragment}`, 'realtime-subtitle-settings', features);
    if (popup) {
        settingsPopupRef = popup;
        try { popup.focus(); } catch (_) {}
        return true;
    }
    return false;
}

async function openDedicatedSettingsWindow(section = 'listen', options = {}) {
    if (lockManualControls || isRemoteClient) return;
    const focus = options && options.focus ? String(options.focus).trim().toLowerCase() : '';
    if (settingsWindowAvailable !== false) {
        try {
            const body = focus ? { section, focus } : { section };
            const response = await fetch('/open-settings', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(body),
            });
            if (response.status === 403) return;
            if (response.ok && (await response.json()).opened) return;
        } catch (_) {
            // A local browser can still open the standalone page directly.
        }
    }
    if (!openSettingsPopupSync(section, { focus })) {
        // Automatic opens can be blocked by a browser's popup policy.
        showToast(t('settings'), false, {
            actionLabel: t('open_settings'),
            onAction: () => openSettingsPopupSync(section, { focus }),
        });
    }
}

function maybeOpenRequiredSettings() {
    if (isRemoteClient) return;
    const action = SettingsPolicy.resolveForceOpenAction({
        lockManualControls,
        connectionMode: settingsPorts.getConnectionMode(),
        serverSettings: settingsPorts.loadServerSettings(),
        setupRequired,
    });
    if (action === 'login') hostedPorts.openLogin({ forced: true });
    if (action === 'settings') void openDedicatedSettingsWindow('listen');
    return action;
}

// 由后端下发：当前 provider 及能力（segment_mode 等）。
let translationProvider = 'soniox';
let segmentModeSupported = true;
let twoWaySupported = true;

const settingsButton = document.getElementById('settingsButton');
const confirmOverlay = document.getElementById('confirmOverlay');
const confirmDialog = document.getElementById('confirmDialog');
const confirmMessageEl = document.getElementById('confirmMessage');
const confirmOkButton = document.getElementById('confirmOkButton');
const confirmAltButton = document.getElementById('confirmAltButton');
const confirmCancelButton = document.getElementById('confirmCancelButton');
const confirmController = ConfirmDialog.create({
    document,
    window,
    t,
    elements: {
        overlay: confirmOverlay,
        dialog: confirmDialog,
        message: confirmMessageEl,
        okButton: confirmOkButton,
        altButton: confirmAltButton,
        cancelButton: confirmCancelButton,
    },
});
confirmController.init();
const localModelDialog = LocalModelDialog.create({
    document,
    fetch,
    storage: localStorage,
    t,
    showConfirm: confirmController.show,
    showToast: (...args) => showToast(...args),
    onModelsChanged: (data = {}) => {
        if (data && data.config && (data.config.asr_model || data.config.translation_model)) {
            const saved = settingsPorts.loadProviderSettings();
            saved.localConfig = {
                ...(saved.localConfig || {}),
                ...(data.config.asr_model ? { asr_model: data.config.asr_model } : {}),
                ...(data.config.translation_model ? { translation_model: data.config.translation_model } : {}),
            };
            settingsPorts.saveProviderSettings(saved);
        }
    },
});
const uiFeedbackController = UiFeedbackController.create({
    document,
    fetch,
    subtitleContainer,
    toast: toastContainer,
    t,
    localizeBackendMessage,
    escapeHtml,
    getErrorContext: () => {
        const providerSettings = settingsPorts.loadProviderSettings();
        const localBackend = (providerSettings.localConfig && providerSettings.localConfig.backend) || 'local';
        return {
            provider: translationProvider,
            mode: settingsPorts.getConnectionMode(),
            localBackend,
        };
    },
    console,
});
const {
    displayErrorMessage,
    fetchApiKeyStatus,
} = uiFeedbackController;

function showToast(...args) {
    return uiFeedbackController.showToast(...args);
}

async function quitAfterUpdate() {
    // Give the browser a moment to hand the download page off before we exit.
    await new Promise((resolve) => setTimeout(resolve, 500));
    try {
        await fetch('/shutdown', { method: 'POST' });
    } catch (_) {
        // The server may close the connection while shutting down.
    }
    try {
        window.close();
    } catch (_) {}
    const color = document.body.classList.contains('dark-theme') ? '#e5e7eb' : '#1f2937';
    document.body.innerHTML = '';
    const message = document.createElement('div');
    message.style.cssText = 'display:flex;align-items:center;justify-content:center;height:100vh;'
        + 'font-size:15px;opacity:0.7;text-align:center;padding:24px;color:' + color + ';';
    message.textContent = t('client_update_quitting');
    document.body.append(message);
}

// The update dialog is created further down; until then nothing is showing.
function updateDialogShowing() {
    try {
        return hostedUpdate.isShowing();
    } catch (error) {
        return false;
    }
}

const timedNotifications = TimedNotifications.create({
    fetch, t, showToast, renderServerNotice,
    isSuppressed: updateDialogShowing,
    canRenderServerNotice: (notice) => !!(notice && SERVER_NOTICE_MESSAGE_KEYS[notice.id])
        && settingsPorts.getConnectionMode() === 'relay',
});

const BUNDLED_CJK_FONT_STORAGE_KEY = 'useBundledCjkFont';

let backendBootId = '';
let setupRequired = false;
let backendKeySource = 'env';
let backendSonioxRegion = 'us';
// True when the backend pins a custom Soniox endpoint; region is not selectable.
let backendSonioxCustomUrl = false;
let envKeyPresent = { soniox: false, gemini: false };
// Recognition model per provider from /ui-config:
// { soniox: { current, options: [{ id, label, latest }] }, gemini: {...} }.
let providerModels = {};
let backendTranslationMode = 'one_way';
let backendTargetLang1 = 'en';
let backendTargetLang2 = 'ja';
let suppressTranslationDisplay = false;
// How refine edits are visualized (backend LLM_REFINE_DIFF_MODE): off | additions | additions_deletions | two_lines
let llmRefineDiffMode = 'off';
let pushedOverrideBootId = null;
let useBundledCjkFont = localStorage.getItem(BUNDLED_CJK_FONT_STORAGE_KEY) === 'true';
let customFontAvailable = false;
let offlineMode = false;
let hostedReachable;
let offlineModels = {};

const controlPorts = {
    applySpeakerLabelVisibility: () => speakerLabelController.applyVisibility(),
    isLlmTranslateMode: () => translationModeController.isTranslateMode(),
    enforceTranslateSegmentMode: () => segmentModeController.enforceTranslateMode(),
    getSegmentModes: () => segmentModeController.getAvailableModes(),
    updatePauseButtonUi: () => { runtimeControls.updatePauseButtonUi(); },
    updateSegmentModeButton: () => segmentModeController.updateButton(),
    updateDisplayModeButton: () => { runtimeControls.updateDisplayModeButton(); },
    updateOscTranslationButton: () => oscTranslationController.updateButton(),
    updateBottomSafeAreaButton: () => mobileSafeAreaController.updateButton(),
    applyBottomSafeArea: () => mobileSafeAreaController.apply(),
    updateAutoRestartButton: () => { recognitionControls.updateAutoRestartButton(); },
    updateAudioSourceButton: () => { runtimeControls.updateAudioSourceButton(); },
    refreshAudioSourceView: () => { audioSourceUi.refreshView(); },
    setTranslationUiMode: (mode, options = {}) => translationModeController.setTranslationUiMode(mode, options),
    updateFuriganaButton: () => furiganaToggleController.updateButton(),
    restartRecognition: (options = {}) => recognitionControls.restartRecognition(options),
    triggerAutoRestart: () => recognitionControls.triggerAutoRestart(),
    refreshOverlayState: () => runtimeControls.refreshOverlayState(),
    fetchOscTranslationStatus: () => oscTranslationController.fetchStatus(),
};

const settingsPorts = {
    applyBundledCjkFontPreference: (enabled, { persist = false, sync = false } = {}) => (
        settingsRuntime.applyBundledCjkFontPreference(enabled, { persist, sync })
    ),
    loadServerSettings: () => offlineMode
        ? { ...settingsStore.loadServerSettings(), mode: 'direct', modeChosen: true, token: '' }
        : settingsStore.loadServerSettings(),
    saveServerSettings: (settings) => { if (!offlineMode) settingsStore.saveServerSettings(settings); },
    getConnectionMode: () => offlineMode ? 'direct' : SettingsPolicy.resolveConnectionMode({
        relayAvailable,
        serverSettings: settingsStore.loadServerSettings(),
    }),
    loadProviderSettings: () => {
        const saved = settingsStore.loadProviderSettings();
        return offlineMode ? { ...saved, providerOverride: 'local', localConfig: { ...saved.localConfig, backend: 'local' } } : saved;
    },
    saveProviderSettings: (settings) => {
        if (offlineMode) {
            const saved = settingsStore.loadProviderSettings();
            settings = { ...settings, providerOverride: saved.providerOverride,
                localConfig: { ...settings.localConfig, backend: saved.localConfig && saved.localConfig.backend } };
        }
        settingsStore.saveProviderSettings(settings);
    },
    buildCustomSelect: (options, config = {}) => settingsUi.buildCustomSelect(options, config),
    buildToggleSwitch: (config = {}) => settingsUi.buildToggleSwitch(config),
    pushSetup: (provider, apiKey, options = {}) => settingsSetup.push(provider, apiKey, options),
    syncProviderFromStorage: async (options) => { if (!offlineMode) await settingsSetup.syncFromStorage(options); },
    fetchUiConfig: () => uiConfigController.fetch(),
    fetchLlmRefineStatus: () => translationModeController.fetchLlmRefineStatus(),
};

let featurePacks = null;
let learningLanguages = null;
let transcriptController = null;
let obsController = null;

const settingsRuntime = SettingsRuntime.create({
    document,
    storage: localStorage,
    fetch,
    t,
    getState: () => ({ providerSettings: settingsPorts.loadProviderSettings() }),
    updateState: (patch) => { useBundledCjkFont = patch.useBundledCjkFont; },
});

settingsPorts.applyBundledCjkFontPreference(useBundledCjkFont, { sync: true });

// ---- Subtitle-server relay (hosted mode) state ----
let relayAvailable = !!INITIAL_UI_CONFIG.relay_available;
let relayServerUrl = (typeof INITIAL_UI_CONFIG.server_official_url === 'string' && INITIAL_UI_CONFIG.server_official_url)
    ? INITIAL_UI_CONFIG.server_official_url
    : (typeof INITIAL_UI_CONFIG.server_url === 'string' ? INITIAL_UI_CONFIG.server_url : '');
const settingsStore = SettingsStore.create({
    storage: localStorage,
    // Saved sign-ins are keyed by the official site, so they survive picking
    // a relay mirror for this launch.
    getRelayServerUrl: () => INITIAL_UI_CONFIG.server_official_url || relayServerUrl,
});
subtitleFlowDirection = settingsStore.loadSubtitleFlowDirection();
subtitleScroll.setFlowDirection(subtitleFlowDirection);
const signedInAtLaunch = !!settingsStore.loadServerSettings().token;
let creditsPurchaseUrl = '';
let clientVersion = '0.1.0';
let clientLatestVersion = '';
let clientMinimumVersion = '';
let clientUpdateUrl = '';
let clientUpdateNotes = '';
let backendMode = 'direct';
let backendLoggedIn = false;
// STT billing factor for soniox 准确 mode (built-in translation off), delivered by
// the server via /ui-config. 1 = no discount; applied to the live cost estimate.
let sonioxNoTranslationFactor = 1;
let systemHour12 = null;
let hostedAccount = null;

const hostedPorts = {
    updateAccountSection: () => { if (hostedAccount) hostedAccount.updateSection(); },
    updateAccountBalance: () => { if (hostedAccount) hostedAccount.updateBalance(); },
    ensureHostedVersionAllowed: (options = {}) => hostedUpdate.ensure(options),
    switchToDirectMode: () => hostedMode.switchToDirectMode(),
    switchToOwnKeyMode: (options = {}) => hostedMode.switchToOwnKeyMode(options),
    maybeRunFirstLaunchFlow: () => hostedMode.maybeRunFirstLaunchFlow(),
    preopenHostedLoginIfNeeded: () => hostedMode.preopenHostedLoginIfNeeded(),
    refreshPreopenedHostedLogin: () => hostedMode.refreshPreopenedHostedLogin(),
    applyLoginI18n: () => hostedLogin.applyI18n(),
    updateLoginSubmitState: () => hostedLogin.updateSubmitState(),
    openLogin: (options = {}) => hostedLogin.open(options),
    hideLogin: () => hostedLogin.hide(),
    updateBalanceBarVisibility: () => hostedBalance.updateBalanceBarVisibility(),
    renderBalanceView: () => hostedBalance.renderBalanceView(),
    fetchBalance: (options = {}) => hostedBalance.fetchBalance(options),
    freePoolsSummary: (pools) => hostedBalance.freePoolsSummary(pools),
    sessionCostResume: (frame) => hostedBalance.sessionCostResume(frame),
    sessionCostPause: (frame) => hostedBalance.sessionCostPause(frame),
    sessionCostReset: () => hostedBalance.sessionCostReset(),
};
const { safeHttpUrl } = SettingsStore;

let uiTranslationMode = null;

const speakerLabelController = SpeakerLabelController.create({
    fetch,
    container: subtitleContainer,
    console,
    getRuntimeState: () => ({ lockManualControls, translationProvider }),
    getStoredPreference: () => settingsRuntime.getStoredHideSpeakerLabelsSetting(),
    renderSubtitles: () => subtitleRuntimeController.render(),
});
const oscTranslationController = OscTranslationController.create({
    fetch,
    button: oscTranslationButton,
    icon: oscTranslationIcon,
    t,
    console,
    isPackEnabled: () => (featurePacks ? featurePacks.isEnabled('vrchat') : true),
});
oscTranslationController.init();
const mobileSafeAreaController = MobileSafeAreaController.create({
    settingsStore,
    storage: localStorage,
    button: bottomSafeAreaButton,
    icon: bottomSafeAreaIcon,
    container: subtitleContainer,
    userAgent: navigator.userAgent,
    t,
    setControlIcon: ControlIcon.set,
    console,
});
mobileSafeAreaController.init();
const furiganaToggleController = FuriganaToggleController.create({
    storage: sessionStorage,
    button: furiganaButton,
    icon: furiganaIcon,
    t,
    getUiLanguage: () => (window.I18N && window.I18N.lang) || 'en',
    getEnabledLanguages: () => (learningLanguages ? learningLanguages.getEnabledMap() : null),
    console,
    onChange: (enabled) => {
        furiganaService.setEnabled(enabled);
        subtitleRenderer.invalidateSentences();
        subtitleRuntimeController.render();
    },
});
furiganaToggleController.init();
const segmentModeController = SegmentModeController.create({
    fetch,
    storage: localStorage,
    settingsStore,
    button: segmentModeButton,
    t,
    console,
    getRuntimeState: () => ({ lockManualControls, segmentModeSupported }),
    isTranslateMode: () => translationModeController.isTranslateMode(),
});
segmentModeController.init();
const translationModeController = TranslationModeController.create({
    fetch,
    storage: localStorage,
    settingsStore,
    console,
    getSession: () => subtitleSession,
    getRuntimeState: () => ({
        lockManualControls, offlineMode,
        offlineTranslationAvailable: !!offlineModels.translation,
        connectionMode: settingsPorts.getConnectionMode(),
    }),
    actions: {
        enforceTranslateSegmentMode: segmentModeController.enforceTranslateMode,
        updateSegmentModeButton: segmentModeController.updateButton,
        renderSubtitles: () => subtitleRuntimeController.render(),
        restartRecognition: controlPorts.restartRecognition,
        updateLanguageControl: () => {
            languageUi.updateAvailability();
            controlPorts.updateAudioSourceButton();
            controlPorts.refreshAudioSourceView();
        },
    },
});
const subtitleSession = SubtitleSession.create({
    TokenStream,
    RenderModel,
    RefineState,
    translateMode: translationModeController.isTranslateMode(),
    translationUiMode: translationModeController.getTranslationUiMode(),
});

// 由后端下发：默认翻译目标语言（ISO 639-1）
let defaultTranslationTargetLang = 'en';
let currentTranslationTargetLang = 'en';
let providerLanguages = null;

// Language metadata and transient selector UI live outside the application
// coordinator. The backend remains authoritative for the provider-specific list.
const languageCatalog = LanguageCatalog.create();

const languageUi = LanguageUI.create({
    document,
    window,
    storage: localStorage,
    t,
    button: translationLangButton,
    catalog: languageCatalog,
    getState: () => ({
        uiTranslationMode,
        backendTranslationMode,
        twoWaySupported,
        currentTranslationTargetLang,
        defaultTranslationTargetLang,
        backendTargetLang1,
        backendTargetLang2,
        suppressTranslationDisplay,
        translationProvider,
        lockManualControls,
        setupRequired,
        backendBootId,
        translationDisabled: translationProvider === 'local' && translationModeController.getTranslationUiMode() === 'off',
        speakTranslationDisabled: !!(offlineMode && offlineModels && offlineModels.translation === false),
    }),
    updateState: (patch) => {
        if (Object.prototype.hasOwnProperty.call(patch, 'currentTranslationTargetLang')) {
            currentTranslationTargetLang = patch.currentTranslationTargetLang;
        }
        if (Object.prototype.hasOwnProperty.call(patch, 'backendTranslationMode')) {
            backendTranslationMode = patch.backendTranslationMode;
        }
        if (Object.prototype.hasOwnProperty.call(patch, 'backendTargetLang1')) {
            backendTargetLang1 = patch.backendTargetLang1;
        }
        if (Object.prototype.hasOwnProperty.call(patch, 'backendTargetLang2')) {
            backendTargetLang2 = patch.backendTargetLang2;
        }
    },
    setUiTranslationMode,
    restartRecognition: controlPorts.restartRecognition,
    renderSubtitles: () => subtitleRuntimeController.render(),
    isVrchatPackEnabled: () => isVrchatPackOn(),
    getSpeakConfig: () => (typeof speakUi !== 'undefined' && speakUi && typeof speakUi.getConfig === 'function'
        ? speakUi.getConfig()
        : null),
    getSpeakLanguages: (provider) => LanguageCatalog.getSpeakLanguages(provider, providerLanguages),
    applySpeakPatch: (patch) => (typeof speakUi !== 'undefined' && speakUi && typeof speakUi.pushPatch === 'function'
        ? speakUi.pushPatch(patch)
        : Promise.resolve(null)),
});
languageUi.init();

// 显示模式: 'both', 'original', 'translation'
let displayMode = settingsStore.loadDisplayMode();

// 自动重启识别开关（默认开启；已有保存值优先）
let autoRestartEnabled = settingsStore.loadAutoRestartEnabled();
let sleepOnSilenceEnabled = settingsStore.loadSleepOnSilenceEnabled();
let interruptRepairEnabled = settingsStore.loadInterruptRepairEnabled();
let oscSensitiveFilterEnabled = settingsStore.loadOscSensitiveFilterEnabled();
let oscSensitiveFilterNoticeDisabled = settingsStore.loadOscSensitiveFilterNoticeDisabled();
let interruptRepairSupported = translationProvider === 'soniox';

async function setOscSensitiveFilterEnabled(enabled) {
    try {
        const response = await fetch('/osc-sensitive-filter', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ enabled: !!enabled }),
        });
        if (!response.ok) return false;
        const data = await response.json().catch(() => ({}));
        oscSensitiveFilterEnabled = typeof data.enabled === 'boolean' ? data.enabled : !!enabled;
        settingsStore.saveOscSensitiveFilterEnabled(oscSensitiveFilterEnabled);
        return true;
    } catch (error) {
        console.error('Error setting OSC sensitive word filter:', error);
        return false;
    }
}

function applyOscSensitiveFilterConfig(data = {}) {
    if (typeof data.osc_sensitive_filter_enabled !== 'boolean') return;
    const stored = settingsStore.readOscSensitiveFilterEnabled();
    oscSensitiveFilterEnabled = stored === null ? data.osc_sensitive_filter_enabled : stored;
    if (
        stored !== null
        && !lockManualControls
        && stored !== data.osc_sensitive_filter_enabled
    ) {
        void setOscSensitiveFilterEnabled(stored);
    }
}

async function setOscSensitiveFilterNoticeDisabled(disabled) {
    try {
        const response = await fetch('/osc-sensitive-filter-notice', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ disabled: !!disabled }),
        });
        if (!response.ok) return false;
        const data = await response.json().catch(() => ({}));
        oscSensitiveFilterNoticeDisabled = typeof data.disabled === 'boolean'
            ? data.disabled
            : !!disabled;
        settingsStore.saveOscSensitiveFilterNoticeDisabled(oscSensitiveFilterNoticeDisabled);
        return true;
    } catch (error) {
        console.error('Error setting OSC sensitive word filter notice:', error);
        return false;
    }
}

function applyOscSensitiveFilterNoticeConfig(data = {}) {
    if (typeof data.osc_sensitive_filter_notice_disabled !== 'boolean') return;
    const stored = settingsStore.readOscSensitiveFilterNoticeDisabled();
    oscSensitiveFilterNoticeDisabled = stored === null
        ? data.osc_sensitive_filter_notice_disabled
        : stored;
    if (
        stored !== null
        && !lockManualControls
        && stored !== data.osc_sensitive_filter_notice_disabled
    ) {
        void setOscSensitiveFilterNoticeDisabled(stored);
    }
}

async function setSleepOnSilenceEnabled(enabled, idleSeconds = null) {
    try {
        const body = { enabled: !!enabled };
        if (typeof idleSeconds === 'number' && Number.isFinite(idleSeconds) && idleSeconds > 0) {
            body.idle_seconds = Math.round(idleSeconds);
        }
        const response = await fetch('/sleep-on-silence', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body),
        });
        if (!response.ok) return false;
        const data = await response.json().catch(() => ({}));
        sleepOnSilenceEnabled = typeof data.enabled === 'boolean' ? data.enabled : !!enabled;
        settingsStore.saveSleepOnSilenceEnabled(sleepOnSilenceEnabled);
        return true;
    } catch (error) {
        console.error('Error setting automatic sleep:', error);
        return false;
    }
}

function applySleepOnSilenceConfig(data = {}) {
    if (typeof data.sleep_on_silence_enabled !== 'boolean') return;
    const stored = settingsStore.readSleepOnSilenceEnabled();
    let storedIdle = null;
    try {
        const raw = localStorage.getItem('sleepIdleSeconds');
        if (raw !== null) {
            const parsed = Number(raw);
            if (Number.isFinite(parsed) && parsed > 0) storedIdle = Math.round(parsed);
        }
    } catch (_) {}
    sleepOnSilenceEnabled = stored === null ? data.sleep_on_silence_enabled : stored;
    const needsSync = stored !== null && stored !== data.sleep_on_silence_enabled;
    const needsIdleSync = storedIdle !== null && storedIdle !== Number(data.sleep_idle_seconds || 30);
    if (!lockManualControls && (needsSync || needsIdleSync)) {
        void setSleepOnSilenceEnabled(sleepOnSilenceEnabled, storedIdle);
    }
}

async function setInterruptRepairEnabled(enabled) {
    try {
        const response = await fetch('/interrupt-repair', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ enabled: !!enabled }),
        });
        if (!response.ok) return false;
        const data = await response.json().catch(() => ({}));
        interruptRepairEnabled = typeof data.enabled === 'boolean'
            ? data.enabled
            : !!enabled;
        settingsStore.saveInterruptRepairEnabled(interruptRepairEnabled);
        return true;
    } catch (error) {
        console.error('Error setting interrupted sentence repair:', error);
        return false;
    }
}

function applyInterruptRepairConfig(data = {}) {
    if (typeof data.interrupt_repair_supported === 'boolean') {
        interruptRepairSupported = data.interrupt_repair_supported;
    }
    if (typeof data.interrupt_repair_enabled !== 'boolean') return;
    const stored = settingsStore.readInterruptRepairEnabled();
    interruptRepairEnabled = stored === null ? data.interrupt_repair_enabled : stored;
    if (
        stored !== null
        && interruptRepairSupported
        && !lockManualControls
        && stored !== data.interrupt_repair_enabled
    ) {
        void setInterruptRepairEnabled(stored);
    }
}

const furiganaService = Furigana.createService({
    kuromoji: window.kuromoji,
    pinyinPro: window.pinyinPro,
    koroman: window.koroman,
    escapeHtml,
    onReady: () => subtitleRuntimeController.render(),
});
furiganaService.setEnabled(furiganaToggleController.isEnabled(), { clearState: false });

// 原生半透明悬浮窗（独立进程）自己不带分词/注音词典，改为经 server 调用这里已加载的
// kuromoji / pinyin-pro / koroman。与网页版共用同一套规则，注音结果完全一致。
// 首个日语请求会触发词典异步加载；未就绪时返回 ready:false，悬浮窗先显示纯文本并稍后重试。
// 不受网页版假名开关或各语言开关影响。
window.__overlayFurigana = function (text, lang = 'ja') {
    try {
        const plain = String(text == null ? '' : text);
        const requestedLang = (lang == null || lang === '') ? 'ja' : lang;
        const normLang = Furigana.normalizeLanguage(requestedLang);
        if (!normLang) return { ready: true, pairs: [] };
        if (normLang === 'zh') {
            return { ready: true, pairs: Furigana.buildPinyinPairs(plain, window.pinyinPro) };
        }
        if (normLang === 'ko') {
            return { ready: true, pairs: Furigana.buildKoreanRomanizationPairs(plain, window.koroman) };
        }
        furiganaService.getTokenizer(); // 幂等：确保词典开始加载
        const tokenizer = furiganaService.getReadyTokenizer();
        if (!tokenizer) return { ready: false, pairs: [] };
        const tokens = tokenizer.tokenize(plain) || [];
        return { ready: true, pairs: Furigana.buildFuriganaPairs(tokens) };
    } catch (error) {
        return { ready: true, pairs: [] };
    }
};
const translationDiff = TranslationDiff.create({ escapeHtml });
const READING_LANG_TO_FEATURE = Object.freeze({
    ja: 'furigana_ja',
    zh: 'pinyin',
    ko: 'ko_roman',
});
const reportedReadingFeatures = new Set();

function reportReadingAnnotationRendered(readingLang) {
    const feature = READING_LANG_TO_FEATURE[readingLang];
    if (!feature || reportedReadingFeatures.has(feature)) return;
    const socket = typeof webSocketController !== 'undefined' && webSocketController
        ? webSocketController.getSocket()
        : null;
    if (!socket || socket.readyState !== 1) return;
    try {
        socket.send(JSON.stringify({ type: 'feature_used', feature }));
        reportedReadingFeatures.add(feature);
    } catch (e) {
        // Ignore transient WebSocket send failure so future renders can retry.
    }
}

const subtitleRenderer = SubtitleRenderer.create({
    document,
    container: subtitleContainer,
    session: subtitleSession,
    scroll: subtitleScroll,
    furiganaService,
    RenderModel,
    RenderHtml,
    Segmentation,
    t,
    escapeHtml,
    TranslationDiff: translationDiff,
    onReadingAnnotationRendered: reportReadingAnnotationRendered,
    onOpenListen: () => {
        if (typeof speakUi !== 'undefined' && speakUi && speakUi.isOpen()) {
            speakUi.hidePopover();
        }
        if (typeof audioSourceUi !== 'undefined' && audioSourceUi) {
            void audioSourceUi.show();
        }
    },
    onOpenSpeak: () => {
        if (typeof audioSourceUi !== 'undefined' && audioSourceUi && audioSourceUi.isOpen()) {
            audioSourceUi.hide();
        }
        if (typeof speakUi !== 'undefined' && speakUi) {
            void speakUi.showPopover();
        }
    },
    getViewState: () => ({
        translationProvider,
        isPaused,
        displayMode,
        suppressTranslationDisplay,
        translateMode: controlPorts.isLlmTranslateMode(),
        translationUiMode: translationModeController.getEffectiveTranslationUiMode(),
        llmRefineDiffMode,
        currentTranslationTargetLang,
        furiganaEnabled: furiganaToggleController.isEnabled(),
        learningLanguages: learningLanguages ? learningLanguages.getEnabledMap() : undefined,
        speakerDiarizationEnabled: speakerLabelController.isDiarizationEnabled(),
        hideSpeakerLabels: speakerLabelController.isHidden(),
        flowDirection: subtitleFlowDirection,
        bothSwitchesOff: isBothSwitchesOff(),
        listenTranslationEnabled: isListenTranslationEnabled(),
        speakTranslationEnabled: !(typeof speakUi !== 'undefined' && speakUi && speakUi.getConfig().mode === 'asr_only')
            && !(offlineMode && offlineModels && offlineModels.translation === false),
        controlsLocked: lockManualControls || isRemoteClient,
    }),
});
const subtitleRuntimeController = SubtitleRuntimeController.create({
    session: subtitleSession,
    renderer: subtitleRenderer,
    getState: () => ({
        translateMode: controlPorts.isLlmTranslateMode(),
        translationUiMode: translationModeController.getEffectiveTranslationUiMode(),
    }),
});

function setSubtitleFlowDirection(direction, { persist = false, render = false } = {}) {
    subtitleFlowDirection = direction === 'down' ? 'down' : 'up';
    subtitleScroll.setFlowDirection(subtitleFlowDirection);
    if (persist) settingsStore.saveSubtitleFlowDirection(subtitleFlowDirection);
    if (render) {
        subtitleRenderer.invalidateAll({ dom: true });
        subtitleRuntimeController.render();
    }
}

const subtitleFrameController = SubtitleFrameController.create({
    session: subtitleSession,
    renderer: subtitleRenderer,
    console,
    getState: () => ({ translateMode: controlPorts.isLlmTranslateMode() }),
    renderSubtitles: subtitleRuntimeController.render,
    finalizeCurrentNonFinalTokens: subtitleRuntimeController.finalize,
    clearSubtitleState: subtitleRuntimeController.clear,
});

// 控制标志
let shouldReconnect = true;  // 是否应该自动重连
let isRestarting = false;    // 是否正在重启中
let isPaused = false;        // 是否暂停中
let listenEnabled = typeof INITIAL_UI_CONFIG.listen_enabled === 'boolean'
    ? INITIAL_UI_CONFIG.listen_enabled
    : localStorage.getItem('listenEnabled') !== 'false';
let audioSource = 'system';  // 音频输入来源

function isVrchatPackOn() {
    return featurePacks ? featurePacks.isEnabled('vrchat') : true;
}

function isListenTranslationEnabled() {
    if (uiTranslationMode === 'none') return false;
    if (translationModeController.getTranslationUiMode() === 'off') return false;
    return true;
}

function isBothSwitchesOff() {
    if (!isVrchatPackOn()) return false;
    const speakOn = !!(speakUi && speakUi.getConfig().enabled);
    return !listenEnabled && !speakOn;
}

let hostedBalance = null;

function syncSwitchIndicators() {
    const vrchatOn = isVrchatPackOn();
    if (audioSourceButton) {
        audioSourceButton.classList.toggle('listen-active', vrchatOn && listenEnabled);
        audioSourceButton.classList.toggle('is-paused', !!isPaused && (!vrchatOn || listenEnabled));
    }
    runtimeControls.updateAudioSourceButton();
    const bothOff = isBothSwitchesOff();
    if (pauseButton) {
        pauseButton.disabled = bothOff || lockManualControls;
        pauseButton.classList.toggle('is-disabled', bothOff);
        pauseButton.title = bothOff ? t('pause_disabled_both_off') : t(isPaused ? 'resume' : 'pause');
    }
    if (subtitleSession.buildRenderTokens().length === 0) {
        subtitleRuntimeController.render();
    }
    if (typeof hostedBalance !== 'undefined' && hostedBalance && typeof hostedBalance.renderBalanceView === 'function') {
        hostedBalance.renderBalanceView();
    }
}

async function setListenEnabled(enabled) {
    const next = !!enabled;
    const resp = await fetch('/listen/enabled', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ enabled: next }),
    });
    const data = await resp.json();
    if (!resp.ok || data.enabled !== next) throw new Error(data.message || t('audio_apply_failed'));
    listenEnabled = next;
    localStorage.setItem('listenEnabled', String(next));
    syncSwitchIndicators();
    return listenEnabled;
}

const webSocketController = WebSocketController.create({
    window,
    wsClient: WsClient,
    logger: console,
    getState: () => ({ autoRestartEnabled, shouldReconnect, isRestarting }),
    onFrame: handleMessageFrame,
    onAutoRestart: controlPorts.triggerAutoRestart,
});

const runtimeControls = RuntimeControls.create({
    showAudioSource: () => audioSourceUi.show(),
    overlayAvailable: INITIAL_UI_CONFIG.overlay_available,
    vrOverlayAvailable: INITIAL_UI_CONFIG.vr_overlay_available,
    vrOverlayOpen: INITIAL_UI_CONFIG.vr_overlay_open,
    vrOverlayConnected: INITIAL_UI_CONFIG.vr_overlay_connected,
    elements: {
        displayModeButton,
        displayModeIcon: displayModeText,
        pauseButton,
        pauseIcon,
        audioSourceButton,
        audioSourceIcon,
        overlayButton,
        vrOverlayButton,
    },
    fetch,
    storage: localStorage,
    t,
    setControlIcon: ControlIcon.set,
    renderSubtitles: subtitleRuntimeController.render,
    sessionCostPause: hostedPorts.sessionCostPause,
    console,
    getState: () => ({
        displayMode,
        isPaused,
        audioSource,
        overlayOpen,
        listenEnabled,
        listenTranslationEnabled: isListenTranslationEnabled(),
        lockManualControls,
        vrchatPackEnabled: featurePacks ? featurePacks.isEnabled('vrchat') : true,
    }),
    updateState: (patch) => {
        if (Object.prototype.hasOwnProperty.call(patch, 'displayMode')) displayMode = patch.displayMode;
        if (Object.prototype.hasOwnProperty.call(patch, 'isPaused')) isPaused = patch.isPaused;
        if (Object.prototype.hasOwnProperty.call(patch, 'audioSource')) audioSource = patch.audioSource;
        if (Object.prototype.hasOwnProperty.call(patch, 'overlayOpen')) overlayOpen = patch.overlayOpen;
    },
});

const audioSourceUi = AudioSourceUI.create({
    document, window, fetch, t, button: audioSourceButton,
    listenOnly: !!speakButton,
    languageUI: languageUi,
    getLanguageState: () => ({
        translationDisabled: translationModeController.getTranslationUiMode() === 'off',
        twoWaySupported: !!twoWaySupported,
        defaultTranslationTargetLang: currentTranslationTargetLang || 'zh',
    }),
    getOscEnabled: () => !!(oscTranslationButton && oscTranslationButton.classList.contains('active')),
    setOscEnabled: async (enabled) => {
        try {
            await fetch('/osc-translation', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ enabled: !!enabled }),
            });
            await oscTranslationController.fetchStatus();
        } catch (_) {}
    },
    isLocked: () => lockManualControls || isRemoteClient,
    isVrchatPackEnabled: () => isVrchatPackOn(),
    isListenTranslationEnabled: () => isListenTranslationEnabled(),
    isListenActive: () => listenEnabled,
    onListenOptimistic: (pendingEnabled) => {
        if (!audioSourceButton) return;
        const vrchatOn = isVrchatPackOn();
        const effective = pendingEnabled === null ? listenEnabled : !!pendingEnabled;
        audioSourceButton.classList.toggle('listen-active', vrchatOn && effective);
        audioSourceButton.classList.toggle('is-paused', !!isPaused && (!vrchatOn || effective));
    },
    onToggleListen: async (enabled) => {
        await setListenEnabled(enabled);
    },
    onOpenMoreSettings: (section) => { void openDedicatedSettingsWindow(section || 'listen'); },
    onApplied: (source) => {
        audioSource = source;
        runtimeControls.updateAudioSourceButton();
    },
});

const speakUi = (typeof SpeakUI !== 'undefined' && speakButton)
    ? SpeakUI.create({
        isOffline: () => offlineMode,
        isHosted: () => settingsPorts.getConnectionMode() === 'relay',
        document,
        window,
        fetch,
        storage: localStorage,
        t,
        settingsUI: SettingsUI,
        languageUI: languageUi,
        button: speakButton,
        speakBar,
        isLocked: () => lockManualControls || isRemoteClient,
        isVrchatPackEnabled: () => isVrchatPackOn(),
        isTranslationDisabled: () => !!(offlineMode && offlineModels && offlineModels.translation === false),
        onOpenMoreSettings: (section) => { void openDedicatedSettingsWindow(section || 'speak'); },
        onSpeakUpdate: (frame) => {
            if (subtitleSession.applySpeakUpdate(frame).changed) {
                subtitleRuntimeController.render();
            }
        },
        onSpeakBillingState: (frame) => {
            if (hostedBalance && typeof hostedBalance.handleSpeakBillingState === 'function') {
                hostedBalance.handleSpeakBillingState(frame);
            }
        },
        onSpeakBillingExhausted: (frame) => {
            void handleBillingExhausted(frame, { stream: 'speak' });
        },
        onStateChanged: (nextState) => {
            if (subtitleContainer && nextState && nextState.config) {
                subtitleContainer.classList.toggle('hide-self-subtitles', nextState.config.show_self_in_main === false);
            }
            syncSwitchIndicators();
        },
        onToast: (msg, type) => showToast(msg, type === 'error'),
    })
    : null;
if (speakUi) {
    speakUi.init();
    speakUi.setVrchatPackEnabled(isVrchatPackOn());
    if (subtitleContainer && typeof speakUi.getConfig === 'function') {
        subtitleContainer.classList.toggle('hide-self-subtitles', speakUi.getConfig().show_self_in_main === false);
    }
    if (INITIAL_UI_CONFIG.speak_enabled) {
        speakUi.applyFullState({ config: { enabled: true } });
    }
}

const recognitionControls = RecognitionControls.create({
    elements: {
        restartButton,
        autoRestartButton,
        autoRestartIcon,
        subtitleContainer,
    },
    fetch,
    storage: localStorage,
    t,
    escapeHtml,
    logger: console,
    getState: () => ({
        autoRestartEnabled,
        currentTranslationTargetLang,
        isPaused,
        isRestarting,
        lockManualControls,
        segmentModeSupported,
        shouldReconnect,
    }),
    updateState: (patch) => {
        if (Object.prototype.hasOwnProperty.call(patch, 'autoRestartEnabled')) autoRestartEnabled = patch.autoRestartEnabled;
        if (Object.prototype.hasOwnProperty.call(patch, 'isPaused')) isPaused = patch.isPaused;
        if (Object.prototype.hasOwnProperty.call(patch, 'isRestarting')) isRestarting = patch.isRestarting;
        if (Object.prototype.hasOwnProperty.call(patch, 'shouldReconnect')) shouldReconnect = patch.shouldReconnect;
    },
    closeSocket: webSocketController.close,
    finalizeCurrentNonFinalTokens: subtitleRuntimeController.finalize,
    clearSubtitleState: subtitleRuntimeController.clear,
    sessionCostReset: hostedPorts.sessionCostReset,
    updatePauseButtonUi: () => runtimeControls.updatePauseButtonUi(),
    hasUsableWebSocket: webSocketController.isUsable,
    connect: webSocketController.connect,
});

const appShellController = AppShellController.create({
    document,
    window,
    t,
    elements: {
        themeToggle,
        restartButton,
        pauseButton,
        audioSourceButton,
        overlayButton,
        vrOverlayButton,
        settingsButton,
        translationLangButton,
        segmentModeButton,
        oscTranslationButton,
        speakButton,
        obsCopyLinkButton: document.getElementById('obsCopyLinkButton'),
        exportTranscriptButton: document.getElementById('exportTranscriptButton'),
        furiganaButton,
        subtitleContainer,
        ipcStatusButton: document.getElementById('ipcStatusButton'),
    },
    getState: () => ({ lockManualControls, segmentModeSupported }),
    updateState: (patch) => {
        if (Object.prototype.hasOwnProperty.call(patch, 'autoRestartEnabled')) {
            autoRestartEnabled = patch.autoRestartEnabled;
        }
    },
    actions: {
        updatePauseButtonUi: runtimeControls.updatePauseButtonUi,
        updateLanguageControl: () => {
            languageUi.updateAvailability();
            controlPorts.updateAudioSourceButton();
            controlPorts.refreshAudioSourceView();
        },
        updateOverlayButton: runtimeControls.updateOverlayButton,
        updateVrOverlayButton: runtimeControls.updateVrOverlayButton,
        updateAutoRestartButton: recognitionControls.updateAutoRestartButton,
    },
});

let checkingAlternativeQuota = false;
let handlingTemporaryKeySessionExpiry = false;
const TEMPORARY_KEY_SESSION_LIMIT_TEXT = 'temporary api key session duration limit exceeded';
const MINIMUM_RECOVERY_CREDITS = 20;

function isTemporaryKeySessionLimit(frame = {}) {
    const detail = `${frame.message || ''} ${frame.reason || ''}`.toLowerCase();
    return detail.includes(TEMPORARY_KEY_SESSION_LIMIT_TEXT);
}

async function recoverFromTemporaryKeySessionExpiry() {
    if (handlingTemporaryKeySessionExpiry) return;
    handlingTemporaryKeySessionExpiry = true;
    try {
        const balance = await hostedBalance.fetchProviderBalance(translationProvider);
        if (!balance) {
            showToast(t('connection_error_try_again'), true);
            return;
        }
        if (!Hosted.Billing.hasAtLeastCredits(balance, MINIMUM_RECOVERY_CREDITS)) {
            showToast(t('voice_model_balance_insufficient', {
                minimum: MINIMUM_RECOVERY_CREDITS,
            }), true);
            return;
        }

        const fastModeApplied = await translationModeController.setTranslationUiMode('fast', {
            restartIfNeeded: false,
        });
        if (!fastModeApplied) {
            showToast(t('connection_error_try_again'), true);
            return;
        }

        showToast(t('translation_mode_fallback_toast'), false);
        const restarted = await controlPorts.restartRecognition({ auto: true });
        if (!restarted) showToast(t('connection_error_try_again'), true);
    } finally {
        handlingTemporaryKeySessionExpiry = false;
    }
}

function handleApiKeyFailure(frame) {
    if (
        settingsPorts.getConnectionMode() !== 'relay'
        || !isTemporaryKeySessionLimit(frame)
    ) {
        return false;
    }
    void recoverFromTemporaryKeySessionExpiry();
    return true;
}

function openCreditsPurchasePage() {
    if (!creditsPurchaseUrl) return;
    window.open(creditsPurchaseUrl, '_blank', 'noopener,noreferrer');
}

function openInviteRewardsPage() {
    if (!hostedAccount) return;
    void hostedAccount.openUserWeb('/invite');
}

const PROVIDER_LABELS = Object.freeze({ soniox: 'Soniox', gemini: 'Gemini' });

function billingExhaustedActions(switchTo) {
    const actions = [];
    if (switchTo) {
        actions.push({
            label: t('billing_switch_to', { provider: PROVIDER_LABELS[switchTo] }),
            onAction: () => { void switchHostedProvider(switchTo); },
        });
    }
    if (creditsPurchaseUrl) {
        actions.push({ label: t('get_more_credits'), onAction: openCreditsPurchasePage });
        actions.push({ label: t('invite_friends_for_rewards'), onAction: openInviteRewardsPage });
    } else if (!switchTo) {
        actions.push({ label: t('open_settings'), onAction: () => openDedicatedSettingsWindow('account') });
    }
    return actions;
}

function showStandardBillingExhaustedToast() {
    showToast(t('billing_exhausted_body'), true, {
        title: t('billing_exhausted_title'),
        actions: billingExhaustedActions(null),
    });
}

/**
 * When an exhausted stream was living on a daily free pool, the useful thing
 * to say is when it comes back: the next UTC midnight, in the user's own clock
 * and named as today or tomorrow by the user's own calendar.
 */
function dailyFreeResetText(balance, nowDate = new Date()) {
    const pools = balance && balance.free && Array.isArray(balance.free.pools) ? balance.free.pools : [];
    const daily = pools.find((pool) => pool.period === 'daily' && !pool.unlimited);
    if (!daily || Number(daily.remaining || 0) > 0) return null;
    const reset = new Date(Date.UTC(nowDate.getUTCFullYear(), nowDate.getUTCMonth(), nowDate.getUTCDate() + 1));
    const sameLocalDay = reset.getFullYear() === nowDate.getFullYear()
        && reset.getMonth() === nowDate.getMonth()
        && reset.getDate() === nowDate.getDate();
    const time = Hosted.Billing.formatDailyResetTime({
        nowMs: nowDate.getTime(),
        lang: I18N.lang,
        hour12: systemHour12,
    });
    return t('billing_daily_reset', {
        day: t(sameLocalDay ? 'billing_reset_today' : 'billing_reset_tomorrow'),
        time,
    });
}

function providerIsUsable(balance) {
    // A subscription funds a provider just as well as its free pool does.
    // Prepaid credits are deliberately left out: the offer only ever proposes
    // quota the account has already paid for or been given.
    return !!balance
        && (Hosted.Billing.hasUsableFreePool(balance.free)
            || Hosted.Billing.hasUsableSubscription(balance.subscriptions));
}

async function switchHostedProvider(provider) {
    const server = settingsPorts.loadServerSettings();
    if (!server.token) {
        showStandardBillingExhaustedToast();
        return false;
    }
    // Gemini only offers the fast translation mode.
    if (provider === 'gemini') {
        const fastModeApplied = await translationModeController.setTranslationUiMode('fast', {
            restartIfNeeded: false,
            provider,
        });
        if (!fastModeApplied) {
            showToast(t('connection_error_try_again'), true);
            return false;
        }
    } else if (translationModeController.getTranslationUiMode() === 'off') {
        const hybridModeApplied = await translationModeController.setTranslationUiMode('hybrid', {
            restartIfNeeded: false,
            provider,
        });
        if (!hybridModeApplied) {
            showToast(t('connection_error_try_again'), true);
            return false;
        }
    }
    subtitleRuntimeController.clear();
    const result = await settingsSetup.push(provider, null, {
        silent: true,
        mode: 'relay',
        token: server.token,
    });
    if (!result || !result.ok || (result.data && result.data.setup_required)) {
        showToast(t('connection_error_try_again'), true);
        return false;
    }
    const providerSettings = settingsPorts.loadProviderSettings();
    providerSettings.providerOverride = provider;
    settingsPorts.saveProviderSettings(providerSettings);
    return true;
}

// The server decides when a notice is due; its wording is ours, keyed by id.
const SERVER_NOTICE_MESSAGE_KEYS = Object.freeze({
    soniox_quota: 'notice_soniox_quota',
});
const SERVER_NOTICE_PERIODS = Object.freeze(['daily', 'weekly', 'monthly']);

function showServerNotice(notice, noticeId) {
    // The backend retains blocked notices; the next poll retries them.
    if (noticeId) void timedNotifications.serverNotice(notice, noticeId).catch(() => {});
    else void timedNotifications.prepare();
}

function renderServerNotice(notice) {
    const messageKey = notice && SERVER_NOTICE_MESSAGE_KEYS[notice.id];
    if (!messageKey) return;
    if (settingsPorts.getConnectionMode() !== 'relay') return;
    const toastOptions = {};
    const timeoutMs = Number(notice.timeout_ms);
    if (Number.isFinite(timeoutMs) && timeoutMs > 0) toastOptions.timeoutMs = timeoutMs;
    const action = notice.action;
    if (action && action.type === 'switch_provider'
        && PROVIDER_LABELS[action.provider]
        && action.provider !== translationProvider) {
        toastOptions.actionLabel = t('billing_switch_to', { provider: PROVIDER_LABELS[action.provider] });
        toastOptions.onAction = () => { void switchHostedProvider(action.provider); };
    }
    // The wording names the free pool's period; older servers send none (weekly).
    const period = SERVER_NOTICE_PERIODS.includes(notice.period) ? notice.period : 'weekly';
    showToast(t(`${messageKey}_${period}`), false, toastOptions);
}

const EXHAUSTION_DEBOUNCE_MS = 1500;
let exhaustionMergeWindowUntil = 0;
let lastExhaustedTier = null;
const pendingExhaustedStreams = new Set();

function resolveExhaustionActionLabel(actionId) {
    switch (actionId) {
        case 'switch_standard': return t('v6_exhausted_switch_standard');
        case 'top_up': return t('v6_exhausted_top_up');
        case 'subscribe_gemini': return t('v6_exhausted_subscribe');
        case 'upgrade_large': return t('v6_exhausted_upgrade_large');
        case 'invite': return t('invite_friends_for_rewards');
        default: return t('open_settings');
    }
}

async function switchExhaustedStreamsToStandard() {
    const switchListen = pendingExhaustedStreams.has('listen')
        || TierPolicy.tierForListenProvider(translationProvider) === 'premium';
    const switchSpeak = pendingExhaustedStreams.has('speak')
        && speakUi && isVrchatPackOn() && !offlineMode;
    if (switchListen) {
        await switchHostedProvider('gemini');
    }
    if (switchSpeak) {
        await speakUi.pushPatch({ asr_provider: 'gemini', enabled: true });
    }
    pendingExhaustedStreams.clear();
}

function buildExhaustionToastActions(plan) {
    const actions = [];
    for (const item of (plan.actions || [])) {
        if (item.id === 'switch_standard') {
            actions.push({
                label: resolveExhaustionActionLabel(item.id),
                onAction: () => { void switchExhaustedStreamsToStandard(); },
            });
        } else if (item.id === 'top_up' || item.id === 'subscribe_gemini' || item.id === 'upgrade_large') {
            actions.push({
                label: resolveExhaustionActionLabel(item.id),
                onAction: openCreditsPurchasePage,
            });
        } else if (item.id === 'invite') {
            actions.push({
                label: resolveExhaustionActionLabel(item.id),
                onAction: openInviteRewardsPage,
            });
        }
    }
    if (!actions.length) {
        actions.push({ label: t('open_settings'), onAction: () => openDedicatedSettingsWindow('account') });
    }
    return actions;
}

async function handleBillingExhausted(frame = null, { stream = 'listen' } = {}) {
    hostedBalance.expand();
    const provider = stream === 'speak'
        ? ((frame && frame.provider) || (speakUi && speakUi.getConfig().asr_provider) || 'qwen')
        : ((frame && frame.provider) || translationProvider);
    const exhaustedTier = stream === 'speak'
        ? TierPolicy.tierForSpeakProvider(provider)
        : TierPolicy.tierForListenProvider(provider);

    if (exhaustedTier === 'local' || settingsPorts.getConnectionMode() !== 'relay') {
        showStandardBillingExhaustedToast();
        return;
    }

    const nowMs = Date.now();
    if (nowMs < exhaustionMergeWindowUntil && lastExhaustedTier === exhaustedTier) {
        pendingExhaustedStreams.add(stream);
        return;
    }
    exhaustionMergeWindowUntil = nowMs + EXHAUSTION_DEBOUNCE_MS;
    lastExhaustedTier = exhaustedTier;
    pendingExhaustedStreams.clear();
    pendingExhaustedStreams.add(stream);

    if (checkingAlternativeQuota) return;
    checkingAlternativeQuota = true;
    const geminiBalance = await hostedBalance.fetchProviderBalance('gemini');
    checkingAlternativeQuota = false;

    const plan = TierPolicy.buildExhaustionPlan({
        exhaustedTier,
        geminiBalance,
        hasPurchaseUrl: !!creditsPurchaseUrl,
        hasInvite: !!hostedAccount,
    });

    const lines = [];
    if (exhaustedTier === 'standard') {
        const resetText = dailyFreeResetText(geminiBalance);
        if (resetText) lines.push(resetText);
    }
    if (plan.hasActiveSubWithQuota && plan.subQuota) {
        const subTime = TierPolicy.formatQuotaDuration(
            plan.subQuota.remaining,
            plan.subQuota.pricePerSecond,
            { unlimited: plan.subQuota.unlimited, unlimitedLabel: t('balance_free_unlimited'), t },
        );
        lines.push(t(plan.bodyKey, { time: subTime }));
    } else {
        lines.push(t(plan.bodyKey));
    }

    if (exhaustedTier === 'premium') {
        dismissSubscriptionSwitchPrompt();
    }

    showToast(lines.join('\n'), true, {
        title: t(plan.titleKey),
        actions: buildExhaustionToastActions(plan),
    });
}

function handleUsageLimitPaused(frame = {}) {
    const focus = frame.limit_kind === 'max_same_lang' ? 'max_same_lang' : 'max_session';
    const canOpenSettings = !lockManualControls && !isRemoteClient;
    showToast(t('usage_protection_paused_notice'), false, {
        persistent: true,
        ...(canOpenSettings ? {
            actionLabel: t('usage_protection_paused_action'),
            onAction: () => { void openDedicatedSettingsWindow('listen', { focus }); },
        } : {}),
    });
}

function dismissUsageLimitToast() {
    if (typeof uiFeedbackController.dismissToast === 'function') {
        uiFeedbackController.dismissToast(t('usage_protection_paused_notice'));
    }
}

const sessionFrameController = SessionFrameController.create({
    t,
    console,
    getState: () => ({ lockManualControls, autoRestartEnabled, isRestarting }),
    updateState: (patch) => {
        if (Object.prototype.hasOwnProperty.call(patch, 'backendLoggedIn')) {
            backendLoggedIn = patch.backendLoggedIn;
        }
    },
    actions: {
        syncPauseState: runtimeControls.syncPauseState,
        handleHostedSessionFrame: (frame) => hostedController.handleSessionFrame(frame),
        handleUsageLimitPaused,
        dismissUsageLimitToast,
        showToast,
        openSettings: () => { void openDedicatedSettingsWindow(); },
        loadServerSettings: settingsPorts.loadServerSettings,
        saveServerSettings: settingsPorts.saveServerSettings,
        updateBalanceBarVisibility: hostedPorts.updateBalanceBarVisibility,
        openLogin: hostedPorts.openLogin,
        handleBillingExhausted,
        handleApiKeyFailure,
        resetAutoRestartBackoff: recognitionControls.resetAutoRestartBackoff,
        triggerAutoRestart: controlPorts.triggerAutoRestart,
    },
});
function applyUiLanguagePreference(rawLang, { persist = true } = {}) {
    if (!window.I18N || typeof window.I18N.normalizePreferredLang !== 'function') return;
    const key = window.I18N.storageKey || 'uiLanguage';
    const nextPref = window.I18N.normalizePreferredLang(rawLang);
    if (persist) {
        try {
            if (localStorage.getItem(key) !== nextPref) localStorage.setItem(key, nextPref);
        } catch (_) {}
    }
    const nextResolved = nextPref === 'auto' ? window.I18N.autoLang : nextPref;
    if (nextResolved && nextResolved !== window.I18N.lang) {
        try {
            if (window.location && typeof window.location.reload === 'function') {
                window.location.reload();
            }
        } catch (_) {}
    }
}

const runtimeFrameController = RuntimeFrameController.create({
    t,
    getState: () => ({ lockManualControls, oscSensitiveFilterNoticeDisabled }),
    actions: {
        applyBundledCjkFontPreference: settingsPorts.applyBundledCjkFontPreference,
        applyUiLanguagePreference,
        syncOverlayState: runtimeControls.syncOverlayState,
        syncVrOverlayState: runtimeControls.syncVrOverlayState,
        syncIpcStatus: appShellController.syncIpcStatus,
        displayErrorMessage,
        openSettings: (section, options) => {
            if (typeof section === 'string' && section) {
                void openDedicatedSettingsWindow(section, options);
            } else {
                void openDedicatedSettingsWindow();
            }
        },
        handleApiKeyFailure,
        addLlmCost: (credits, details) => hostedBalance.addLlmCost(credits, details),
        handleRelayStreamStarted: (frame) => hostedBalance.handleRelayStreamStarted(frame),
        handleRelayStreamEnded: (frame) => hostedBalance.handleRelayStreamEnded(frame),
        handleRelayBillingState: (frame) => hostedBalance.handleRelayBillingState(frame),
        setTranslationUiMode: controlPorts.setTranslationUiMode,
        showToast,
        showServerNotice,
        restartRecognition: controlPorts.restartRecognition,
        handleSegmentModeChanged: segmentModeController.handleBackendChanged,
        handleSpeakerLabelsChanged: speakerLabelController.handleBackendChanged,
    },
});

runtimeControls.init({ refreshOverlay: false });
recognitionControls.init();

const settingsSetup = SettingsSetup.create({
    policy: SettingsPolicy,
    fetch,
    t,
    getState: () => ({
        offlineMode,
        translationProvider,
        backendBootId,
        setupRequired,
        backendMode,
        backendLoggedIn,
        backendSonioxCustomUrl,
        backendSonioxRegion,
        providerModels,
        backendKeySource,
        pushedOverrideBootId,
        uiTranslationMode,
        lockManualControls,
        providerSettings: settingsPorts.loadProviderSettings(),
        connectionMode: settingsPorts.getConnectionMode(),
        serverSettings: settingsPorts.loadServerSettings(),
        sleepOnSilenceEnabled,
    }),
    updateState: (patch) => {
        if (Object.prototype.hasOwnProperty.call(patch, 'hostedReachable')) hostedReachable = patch.hostedReachable;
        if (Object.prototype.hasOwnProperty.call(patch, 'offlineModels')) offlineModels = patch.offlineModels;
        if (Object.prototype.hasOwnProperty.call(patch, 'translationProvider')) translationProvider = patch.translationProvider;
        if (Object.prototype.hasOwnProperty.call(patch, 'backendBootId')) backendBootId = patch.backendBootId;
        if (Object.prototype.hasOwnProperty.call(patch, 'setupRequired')) setupRequired = patch.setupRequired;
        if (Object.prototype.hasOwnProperty.call(patch, 'backendMode')) backendMode = patch.backendMode;
        if (Object.prototype.hasOwnProperty.call(patch, 'backendLoggedIn')) backendLoggedIn = patch.backendLoggedIn;
        if (Object.prototype.hasOwnProperty.call(patch, 'pushedOverrideBootId')) pushedOverrideBootId = patch.pushedOverrideBootId;
        if (Object.prototype.hasOwnProperty.call(patch, 'uiTranslationMode')) uiTranslationMode = patch.uiTranslationMode;
    },
    actions: {
        ensureStartupConnection: () => hostedMode.ensureStartupConnection(),
        sessionCostReset: hostedPorts.sessionCostReset,
        showToast,
        setUiTranslationMode,
        fetchUiConfig: settingsPorts.fetchUiConfig,
    },
});

// 初始化按钮文本
controlPorts.updateSegmentModeButton();
controlPorts.updateDisplayModeButton();
controlPorts.updatePauseButtonUi();
controlPorts.updateAudioSourceButton();
controlPorts.updateFuriganaButton();
controlPorts.updateOscTranslationButton();
controlPorts.updateAutoRestartButton();
controlPorts.updateBottomSafeAreaButton();
controlPorts.enforceTranslateSegmentMode();
controlPorts.applySpeakerLabelVisibility();
controlPorts.applyBottomSafeArea();
appShellController.applyManualControlPolicy();
appShellController.applyStaticText();

const settingsUi = SettingsUI.create({ document, window, storage: localStorage });
settingsButton.addEventListener('click', () => { void openDedicatedSettingsWindow(); });

async function quickSwitchListenTier(tier) {
    const provider = TierPolicy.listenProviderForTier(tier);
    if (provider === translationProvider) return true;
    const mode = settingsPorts.getConnectionMode() === 'relay' ? 'relay' : 'direct';
    const saved = settingsPorts.loadProviderSettings();
    const server = settingsPorts.loadServerSettings();

    if (provider === 'local') {
        const localConfig = saved.localConfig || {};
        if (localConfig.backend !== 'remote') {
            const localMode = localStorage.getItem(TierPolicy.LOCAL_TRANSLATION_MODE_KEY) || 'hybrid';
            const llmAvailable = translationModeController.isAvailable();
            const needsTranslation = LocalModelDialog.needsMachineTranslation({
                uiTranslationMode: 'one_way',
                translationUiMode: localMode,
                llmAvailable,
            });
            const check = await localModelDialog.confirmLocalProvider({
                llmAvailable,
                needsTranslation,
                modelId: localConfig.translation_model,
                asrId: localConfig.asr_model,
                allowRemote: !offlineMode,
                initialServerUrl: localConfig.server_url,
            });
            if (!check.ok) return false;
            const refreshedLocal = settingsPorts.loadProviderSettings().localConfig || localConfig;
            saved.localConfig = check.remoteServerUrl
                ? { ...refreshedLocal, backend: 'remote', server_url: check.remoteServerUrl }
                : refreshedLocal;
        }
        const localTransMode = localStorage.getItem(TierPolicy.LOCAL_TRANSLATION_MODE_KEY) || 'hybrid';
        await translationModeController.setTranslationUiMode(localTransMode, {
            restartIfNeeded: false,
            provider: 'local',
        });
        const result = await settingsSetup.push('local', null, {
            silent: true,
            mode,
            token: mode === 'relay' ? (server.token || null) : null,
            localConfig: saved.localConfig || {},
        });
        if (!result || !result.ok) {
            void openDedicatedSettingsWindow('models');
            return false;
        }
        saved.providerOverride = 'local';
        settingsPorts.saveProviderSettings(saved);
        return true;
    }

    const defaultMode = TierPolicy.defaultTranslationModeForListenProvider(provider);
    await translationModeController.setTranslationUiMode(defaultMode, {
        restartIfNeeded: false,
        provider,
    });
    const apiKey = mode === 'direct' ? (saved.keys && saved.keys[provider] ? saved.keys[provider] : null) : null;
    const result = await settingsSetup.push(provider, apiKey, {
        silent: true,
        mode,
        region: provider === 'soniox' ? (saved.sonioxRegion || null) : null,
        token: mode === 'relay' ? (server.token || null) : null,
    });
    if (!result || !result.ok || (result.data && result.data.setup_required)) {
        if (mode === 'direct') void openDedicatedSettingsWindow('account');
        else showToast(t('connection_error_try_again'), true);
        return false;
    }
    saved.providerOverride = provider;
    settingsPorts.saveProviderSettings(saved);
    return true;
}

async function quickSwitchSpeakTier(tier) {
    if (!speakUi) return false;
    const saved = settingsPorts.loadProviderSettings();
    const deploy = (saved.localConfig && saved.localConfig.backend === 'remote') ? 'remote' : 'local';
    const asrProvider = TierPolicy.speakProviderForTier(tier, deploy);
    const res = await speakUi.pushPatch({ asr_provider: asrProvider });
    return !!res;
}

let subSwitchPromptShownKey = null;
let activeSubSwitchToastMessage = null;

function dismissSubscriptionSwitchPrompt() {
    if (activeSubSwitchToastMessage !== null) {
        uiFeedbackController.dismissToast(activeSubSwitchToastMessage);
        activeSubSwitchToastMessage = null;
    }
    subSwitchPromptShownKey = null;
}

async function switchBothTiersToStandard() {
    let switched = false;
    if (translationProvider === 'soniox') {
        const ok = await quickSwitchListenTier('standard');
        if (ok) switched = true;
    }
    if (isVrchatPackOn() && speakUi) {
        const speakCfg = speakUi.getConfig();
        if (speakCfg && speakCfg.asr_provider === 'qwen') {
            const ok = await quickSwitchSpeakTier('standard');
            if (ok) switched = true;
        }
    }
    return switched;
}

function maybePromptSubscriptionSwitch() {
    if (lockManualControls || isRemoteClient || offlineMode || updateDialogShowing()) return false;
    if (loginPanel && !loginPanel.hidden) return false;
    const toastHost = document.getElementById('toast');
    if (toastHost && toastHost.querySelector('.toast.error')) return false;
    if (settingsPorts.getConnectionMode() !== 'relay' || !backendLoggedIn) return false;
    if (typeof TierPolicy === 'undefined' || typeof TierPolicy.detectSubscriptionSwitchPrompt !== 'function') return false;
    const balance = hostedBalance.currentBalanceView();
    if (!balance) return false;
    const speakCfg = speakUi ? speakUi.getConfig() : null;
    const speakEnabled = isVrchatPackOn() && !!(speakCfg && speakCfg.enabled);
    const speakProvider = (speakCfg && speakCfg.asr_provider) || 'qwen';
    const prompt = TierPolicy.detectSubscriptionSwitchPrompt({
        balance,
        listenProvider: translationProvider,
        speakProvider,
        speakEnabled,
        storage: localStorage,
    });
    if (!prompt.shouldPrompt) return false;
    if (subSwitchPromptShownKey === prompt.subKey) return false;
    subSwitchPromptShownKey = prompt.subKey;
    const timeText = TierPolicy.formatQuotaDuration(
        prompt.quota.remaining,
        prompt.quota.pricePerSecond,
        { unlimited: prompt.quota.unlimited, unlimitedLabel: t('balance_free_unlimited'), t },
    );
    const bodyKey = (prompt.listenIsPremium && (prompt.speakIsPremium || (isVrchatPackOn() && speakProvider === 'qwen')))
        ? 'v6_sub_switch_body_both'
        : 'v6_sub_switch_body';
    const message = t(bodyKey, { time: timeText });
    activeSubSwitchToastMessage = message;
    showToast(message, false, {
        title: t('v6_sub_switch_title'),
        onDismiss: () => {
            if (activeSubSwitchToastMessage === message) activeSubSwitchToastMessage = null;
            TierPolicy.markSubscriptionSwitchSeen(localStorage, prompt.subKey);
        },
        actions: [
            {
                label: t('v6_sub_switch_confirm'),
                onAction: async () => {
                    if (activeSubSwitchToastMessage === message) activeSubSwitchToastMessage = null;
                    const ok = await switchBothTiersToStandard();
                    if (ok) {
                        TierPolicy.markSubscriptionSwitchSeen(localStorage, prompt.subKey);
                    } else {
                        subSwitchPromptShownKey = null;
                    }
                },
            },
            {
                label: t('v6_sub_switch_keep'),
                onAction: () => {
                    if (activeSubSwitchToastMessage === message) activeSubSwitchToastMessage = null;
                    TierPolicy.markSubscriptionSwitchSeen(localStorage, prompt.subKey);
                },
            },
        ],
    });
    return true;
}

transcriptController = TranscriptController.create({
    document,
    storage: localStorage,
    fetch,
    t,
    showToast,
    desktopAvailable: !!INITIAL_UI_CONFIG.transcript_desktop_available,
    userAgent: navigator.userAgent,
    buildToggleSwitch: settingsPorts.buildToggleSwitch,
    buildCustomSelect: settingsPorts.buildCustomSelect,
    isPackEnabled: () => (featurePacks ? featurePacks.isEnabled('transcript') : false),
    console,
});
obsController = ObsController.create({
    document,
    window,
    storage: localStorage,
    fetch,
    navigator,
    t,
    getLang: () => (window.I18N && window.I18N.lang) || 'en',
    showToast,
    desktopAvailable: !!INITIAL_UI_CONFIG.obs_desktop_available,
    userAgent: navigator.userAgent,
    buildCustomSelect: settingsPorts.buildCustomSelect,
    buildToggleSwitch: settingsPorts.buildToggleSwitch,
    ControlIcon,
    isPackEnabled: () => (featurePacks ? featurePacks.isEnabled('obs') : false),
    console,
});
let featurePacksRuntimeActive = false;
featurePacks = FeaturePacks.create({
    document,
    storage: localStorage,
    fetch,
    t,
    getRuntimeState: () => ({
        lockManualControls,
        relayAvailable,
        backendLoggedIn,
        signedIn: !!settingsPorts.loadServerSettings().token,
        connectionMode: settingsPorts.getConnectionMode(),
    }),
    hooks: {
        vrchat: {
            onDisable: () => {
                if (featurePacksRuntimeActive) {
                    void oscTranslationController.disable();
                    void runtimeControls.closeVrOverlayForPack();
                }
                if (speakUi) speakUi.setVrchatPackEnabled(false);
                languageUi.invalidate();
                languageUi.updateAvailability();
                audioSourceUi.refreshView();
                runtimeControls.updateAudioSourceButton();
                syncSwitchIndicators();
            },
            onEnable: () => {
                oscTranslationController.updateButton();
                runtimeControls.updateVrOverlayButton();
                if (featurePacksRuntimeActive) {
                    void runtimeControls.restoreVrOverlayState();
                }
                if (speakUi) speakUi.setVrchatPackEnabled(true);
                languageUi.invalidate();
                languageUi.updateAvailability();
                audioSourceUi.refreshView();
                runtimeControls.updateAudioSourceButton();
                syncSwitchIndicators();
            },
        },
        learning: {
            onDisable: () => {
                furiganaToggleController.setPackEnabled(false);
                if (learningLanguages) learningLanguages.resetDraft();
            },
            onEnable: () => {
                furiganaToggleController.setPackEnabled(true);
            },
        },
        obs: {
            onDisable: () => {
                if (obsController) obsController.setPackEnabled(false);
            },
            onEnable: () => {
                if (obsController) obsController.setPackEnabled(true);
            },
        },
        transcript: {
            onDisable: () => {
                if (transcriptController) transcriptController.setPackEnabled(false);
            },
            onEnable: () => {
                if (transcriptController) transcriptController.setPackEnabled(true);
            },
        },
    },
});
featurePacks.applyAll({ sync: false });
featurePacks.applyI18n();
featurePacksRuntimeActive = true;
transcriptController.init();
obsController.init();
learningLanguages = LearningLanguages.create({
    document,
    storage: localStorage,
    fetch,
    t,
    getUiLanguage: () => (window.I18N && window.I18N.lang) || 'en',
    buildToggleSwitch: settingsPorts.buildToggleSwitch,
    onChange: () => {
        furiganaToggleController.updateButton();
        subtitleRenderer.invalidateSentences();
        subtitleRuntimeController.render();
    },
});
learningLanguages.renderSettingsSection();
furiganaToggleController.updateButton();
const themeController = ThemeController.create({
    settingsUi,
    fetch,
    storage: localStorage,
    toggle: themeToggle,
    themeIcon,
    setControlIcon: ControlIcon.set,
});
themeController.init();
syncSwitchIndicators();
const buttonBarEl = document.getElementById('buttonBar');
if (buttonBarEl) buttonBarEl.classList.remove('button-bar-pending');

function updateUiConfigState(patch) {
    if (Object.prototype.hasOwnProperty.call(patch, 'offlineMode')) offlineMode = patch.offlineMode;
    if (Object.prototype.hasOwnProperty.call(patch, 'hostedReachable')) hostedReachable = patch.hostedReachable;
    if (Object.prototype.hasOwnProperty.call(patch, 'offlineModels')) offlineModels = patch.offlineModels;
    for (const [key, value] of Object.entries(patch || {})) {
        switch (key) {
            case 'lockManualControls': lockManualControls = value; break;
            case 'sonioxNoTranslationFactor': sonioxNoTranslationFactor = value; break;
            case 'defaultTranslationTargetLang': defaultTranslationTargetLang = value; break;
            case 'currentTranslationTargetLang': currentTranslationTargetLang = value; break;
            case 'translationProvider': translationProvider = value; break;
            case 'providerLanguages': providerLanguages = value; break;
            case 'segmentModeSupported': segmentModeSupported = value; break;
            case 'interruptRepairSupported': interruptRepairSupported = value; break;
            case 'interruptRepairEnabled': interruptRepairEnabled = value; break;
            case 'oscSensitiveFilterEnabled': oscSensitiveFilterEnabled = value; break;
            case 'oscSensitiveFilterNoticeDisabled': oscSensitiveFilterNoticeDisabled = value; break;
            case 'twoWaySupported': twoWaySupported = value; break;
            case 'backendBootId': backendBootId = value; break;
            case 'setupRequired': setupRequired = value; break;
            case 'backendKeySource': backendKeySource = value; break;
            case 'backendSonioxRegion': backendSonioxRegion = value; break;
            case 'backendSonioxCustomUrl': backendSonioxCustomUrl = value; break;
            case 'envKeyPresent': envKeyPresent = value || { soniox: false, gemini: false }; break;
            case 'providerModels': providerModels = value; break;
            case 'relayAvailable': relayAvailable = value; break;
            case 'relayServerUrl': relayServerUrl = value; break;
            case 'creditsPurchaseUrl': creditsPurchaseUrl = value; break;
            case 'clientVersion': clientVersion = value; break;
            case 'clientLatestVersion': clientLatestVersion = value; break;
            case 'clientMinimumVersion': clientMinimumVersion = value; break;
            case 'clientUpdateUrl': clientUpdateUrl = value; break;
            case 'clientUpdateNotes': clientUpdateNotes = value; break;
            case 'backendMode': backendMode = value; break;
            case 'backendLoggedIn': backendLoggedIn = value; break;
            case 'backendTranslationMode': backendTranslationMode = value; break;
            case 'backendTargetLang1': backendTargetLang1 = value; break;
            case 'backendTargetLang2': backendTargetLang2 = value; break;
            case 'uiTranslationMode': uiTranslationMode = value; break;
            case 'suppressTranslationDisplay': suppressTranslationDisplay = value; break;
            case 'llmRefineDiffMode': llmRefineDiffMode = value; break;
            case 'customFontAvailable': customFontAvailable = value; break;
            case 'systemHour12': systemHour12 = value; break;
            default: break;
        }
    }
}

const uiConfigController = UiConfigController.create({
    fetch,
    safeHttpUrl,
    normalizeSonioxRegion: SettingsPolicy.normalizeSonioxRegion,
    translationModeController,
    segmentModeController,
    themeController,
    speakerLabelController,
    console,
    getState: () => ({
        backendBootId,
        translationProvider,
        backendTranslationMode,
        uiTranslationMode,
        lockManualControls,
        systemHour12,
    }),
    updateState: updateUiConfigState,
    actions: {
        syncPauseState: (paused) => runtimeControls.syncPauseState(paused),
        sessionCostReset: hostedPorts.sessionCostReset,
        setLanguageListFromCodes: languageUi.setLanguageCodes,
        resetFirstRedeemBonus: (value) => hostedBalance.resetFirstRedeemBonus(value),
        updateBalanceBarVisibility: hostedPorts.updateBalanceBarVisibility,
        renderBalanceView: hostedPorts.renderBalanceView,
        updateAccountSection: hostedPorts.updateAccountSection,
        applyBundledCjkFontPreference: settingsPorts.applyBundledCjkFontPreference,
        applySleepOnSilenceConfig,
        applyOscSensitiveFilterConfig,
        applyOscSensitiveFilterNoticeConfig,
        applyInterruptRepairConfig,
        applyLockPauseRestartControlsUI: appShellController.applyManualControlPolicy,
        enforceTranslateSegmentMode: controlPorts.enforceTranslateSegmentMode,
        syncTranslationModeWithBackend: () => { languageUi.updateAvailability(); return languageUi.syncBackendMode(); },
        applyTranscriptConfig: (data) => {
            if (transcriptController) transcriptController.applyConfig(data);
        },
        applyObsConfig: (data) => {
            if (obsController) obsController.applyConfig(data);
        },
        applyMergeClientConfig: (data) => {
            if (typeof data.is_remote_client === 'boolean') {
                applyRemoteReadonlyMode(data.is_remote_client);
            }
            if (typeof data.settings_window_available === 'boolean') {
                settingsWindowAvailable = data.settings_window_available;
            }
            if (typeof data.listen_enabled === 'boolean') {
                listenEnabled = data.listen_enabled;
            }
            if (speakUi) {
                speakUi.setVrchatPackEnabled(isVrchatPackOn());
                if (data.speak) speakUi.applyFullState(data.speak);
            }
            syncSwitchIndicators();
        },
    },
});

function setUiTranslationMode(mode, { persistOnly = false } = {}) {
    if (!['none', 'one_way', 'two_way'].includes(mode)) {
        return;
    }
    uiTranslationMode = mode;
    if (persistOnly) {
        return;
    }
    suppressTranslationDisplay = (translationProvider === 'gemini' && mode === 'none');
    controlPorts.updateAudioSourceButton();
    controlPorts.refreshAudioSourceView();
}

void controlPorts.refreshOverlayState();
void runtimeControls.restoreVrOverlayState();
function handleMessageFrame(data) {
    if (data && data.type === 'settings_open_login') {
        if (!lockManualControls && !isRemoteClient) {
            pushedOverrideBootId = null;
            hostedPorts.openLogin({ forced: false });
            void uiConfigController.fetch();
        }
        return;
    }
    if (data && data.type === 'settings_unsaved_discarded') {
        if (!isRemoteClient) {
            showToast(t('settings_unsaved_discarded_toast'), false);
        }
        return;
    }
    if (data && data.type === 'session_connected') {
        reportedReadingFeatures.clear();
    }
    if (data && data.type === 'feature_packs') {
        featurePacks.applyBackendPacks(data.packs);
        return;
    }
    if (data && data.type === 'learning_languages') {
        if (learningLanguages) {
            learningLanguages.applyBackendLanguages(data.languages, {
                initialized: data.initialized !== false,
            });
        }
        return;
    }
    if (data && data.type === 'transcript_status') {
        if (transcriptController) transcriptController.applyStatus(data);
        return;
    }
    if (data && (data.type === 'ticket_changed'
        || (data.type === 'ticket_notifications_ready' && data.connected))) {
        void hostedAccount.maybeShowTicketUnreadReminder();
        return;
    }
    if (data && data.type === 'announcement_reads_updated' && typeof data.key === 'string') {
        const nextVal = String(data.value ?? '');
        try {
            if (localStorage.getItem(data.key) !== nextVal) {
                localStorage.setItem(data.key, nextVal);
            }
        } catch (_) {}
        announcements.refreshRead();
        return;
    }
    if (data && data.type === 'audio_source_changed') {
        if (!isRemoteClient) void audioSourceUi.syncFromBackend();
        return;
    }
    if (data && data.type === 'listen_enabled' && typeof data.enabled === 'boolean') {
        listenEnabled = data.enabled;
        if (typeof data.paused === 'boolean') isPaused = data.paused;
        audioSourceUi.refreshView();
        syncSwitchIndicators();
        return;
    }
    if (data && data.type === 'recognition_paused') {
        if (typeof data.listen_enabled === 'boolean') listenEnabled = data.listen_enabled;
        syncSwitchIndicators();
    }
    if (speakUi && speakUi.handleWsFrame(data)) return;
    if (subtitleFrameController.handle(data)) return;
    if (sessionFrameController.handle(data)) return;
    runtimeFrameController.handle(data);
}

function shouldCheckStartupLocalModels() {
    if (lockManualControls || offlineMode) return false;
    const saved = settingsPorts.loadProviderSettings();
    if (saved.providerOverride) return saved.providerOverride === 'local';
    // No explicit override: the backend may have been seeded with local mode
    // from the environment.
    return translationProvider === 'local';
}

async function fallbackToSonioxAfterLocalStartupFailure() {
    const saved = settingsPorts.loadProviderSettings();
    saved.providerOverride = 'soniox';
    settingsPorts.saveProviderSettings(saved);

    // Local "off" has no equivalent on the other providers, and the other
    // modes may depend on a model the user declined to download. Land on
    // Soniox 混合 before the setup push and remember it for the rebuild.
    await translationModeController.setTranslationUiMode('hybrid', {
        restartIfNeeded: false,
        provider: 'soniox',
    });

    const mode = settingsPorts.getConnectionMode() === 'relay' ? 'relay' : 'direct';
    const serverSettings = settingsPorts.loadServerSettings();
    const apiKey = saved.keys && saved.keys.soniox ? saved.keys.soniox : null;
    const region = saved.sonioxRegion || null;
    const pushOptions = {
        silent: true,
        mode,
        region,
        token: serverSettings.token || null,
        startPaused: true,
    };
    let result = await settingsSetup.push('soniox', apiKey, pushOptions);
    if (!result.ok && mode === 'relay') {
        // The hosted token may be stale; the user asked for Soniox, so fall
        // back to direct mode rather than leaving the backend on local.
        result = await settingsSetup.push('soniox', apiKey, {
            ...pushOptions, mode: 'direct', token: null,
        });
    }

    // Show the provider selector at the top, and leave recognition paused.
    void openDedicatedSettingsWindow('listen');
}

// Startup restore: local mode must not silently proceed when its models are
// gone. One prompt covers whichever models are missing; ASR only turns
// translation off, and cancelling or failing returns to Soniox without
// starting recognition.
async function ensureStartupLocalModels() {
    if (!shouldCheckStartupLocalModels()) return true;

    const saved = settingsPorts.loadProviderSettings();
    const localConfig = saved.localConfig || {};
    if (localConfig.backend === 'remote') return true;

    const llmAvailable = translationModeController.isAvailable();
    const savedTranslationMode = settingsStore.readTranslationUiMode();
    // Mirror the local-provider normalization: accurate/hybrid without an
    // LLM lands on fast, which needs Hy-MT2. "off" never does.
    const effectiveSavedMode = (
        savedTranslationMode
        && !['fast', 'off'].includes(savedTranslationMode)
        && !llmAvailable
    ) ? 'fast' : savedTranslationMode;
    const needsTranslation = LocalModelDialog.needsMachineTranslation({
        uiTranslationMode: settingsStore.loadUiTranslationMode(),
        translationUiMode: effectiveSavedMode,
        llmAvailable,
    });
    const result = await localModelDialog.confirmStartupModels({
        needsTranslation,
        allowRemote: !offlineMode,
        initialServerUrl: localConfig.server_url || '',
    });
    if (result.ok) {
        if (result.remoteServerUrl) {
            const updatedSaved = settingsPorts.loadProviderSettings();
            updatedSaved.localConfig = {
                ...(updatedSaved.localConfig || {}),
                backend: 'remote',
                server_url: result.remoteServerUrl,
            };
            settingsPorts.saveProviderSettings(updatedSaved);
        } else if (!result.skippedTranslation && needsTranslation) {
            await localModelDialog.maybePromptHymt3Upgrade({ needsTranslation });
        }
        const latestLocalConfig = settingsPorts.loadProviderSettings().localConfig || localConfig;
        const connectionMode = settingsPorts.getConnectionMode();
        const serverSettings = settingsPorts.loadServerSettings();
        const pushed = await settingsSetup.push('local', null, {
            silent: true,
            mode: connectionMode === 'relay' ? 'relay' : 'direct',
            token: serverSettings.token || null,
            localConfig: latestLocalConfig,
            startPaused: true,
        });
        if (pushed.ok) {
            if (result.skippedTranslation) {
                await translationModeController.setTranslationUiMode('off', {
                    restartIfNeeded: false,
                    provider: 'local',
                });
            }
            return true;
        }
    }

    await fallbackToSonioxAfterLocalStartupFailure();
    return false;
}

// ===================== Relay (hosted) client: login / account / balance =====================

const clientUpdateOverlay = document.getElementById('clientUpdateOverlay');
const clientUpdateDialog = document.getElementById('clientUpdateDialog');
const clientUpdateTitle = document.getElementById('clientUpdateTitle');
const clientUpdateBody = document.getElementById('clientUpdateBody');
const clientUpdateCurrentLabel = document.getElementById('clientUpdateCurrentLabel');
const clientUpdateLatestLabel = document.getElementById('clientUpdateLatestLabel');
const clientUpdateMinimumLabel = document.getElementById('clientUpdateMinimumLabel');
const clientUpdateCurrent = document.getElementById('clientUpdateCurrent');
const clientUpdateLatest = document.getElementById('clientUpdateLatest');
const clientUpdateMinimum = document.getElementById('clientUpdateMinimum');
const clientUpdateNotesEl = document.getElementById('clientUpdateNotes');
const clientUpdateNoUrl = document.getElementById('clientUpdateNoUrl');
const clientUpdateDirectButton = document.getElementById('clientUpdateDirectButton');
const clientUpdateLaterButton = document.getElementById('clientUpdateLaterButton');
const clientUpdateButton = document.getElementById('clientUpdateButton');
const settingsAnnouncementDot = document.getElementById('settingsAnnouncementDot');
function shouldCheckAnnouncements() {
    return !!relayAvailable
        && settingsPorts.getConnectionMode() === 'relay'
        && !offlineMode
        && !isRemoteClient;
}
function updateSettingsAnnouncementDot(hasUnread) {
    const show = !!hasUnread && shouldCheckAnnouncements() && !lockManualControls;
    if (settingsAnnouncementDot) settingsAnnouncementDot.hidden = !show;
    if (settingsButton) {
        const baseTitle = t('settings');
        const label = show
            ? `${baseTitle} · ${announcements.getLabels().unread}`
            : baseTitle;
        settingsButton.title = label;
        settingsButton.setAttribute('aria-label', label);
    }
}
const announcements = SubtitleAnnouncements.create({
    endpoint: '/account/announcements',
    // Keyed by the official site so read state survives switching to a relay mirror.
    getStorageKey: () => 'announcementReads:v1:' + (INITIAL_UI_CONFIG.server_official_url || relayServerUrl),
    onUnreadChange: (hasUnread) => updateSettingsAnnouncementDot(hasUnread),
    onAutoPopup: () => {
        if (lockManualControls || isRemoteClient || offlineMode) return;
        void openDedicatedSettingsWindow('announcements');
    },
});
announcements.bind(document);
const hostedUpdate = HostedUpdate.create({
    timedNotifications,
    onChecked: () => {
        if (shouldCheckAnnouncements()) return announcements.check({ autoPopup: true });
    },
    // After "later" (or leaving for direct mode) the held-back reminders get their turn.
    onDismissed: () => {
        void timedNotifications.tick();
        if (hostedAccount) void hostedAccount.maybeShowTicketUnreadReminder();
    },
    // "Update" opens the download page and quits this version.
    onQuit: quitAfterUpdate,
    Billing: Hosted.Billing,
    window,
    storage: localStorage,
    t,
    showConfirm: confirmController.show,
    getState: () => ({
        relayAvailable,
        connectionMode: settingsPorts.getConnectionMode(),
        currentVersion: clientVersion,
        latestVersion: clientLatestVersion,
        minimumVersion: clientMinimumVersion,
        updateUrl: clientUpdateUrl,
        notes: clientUpdateNotes,
    }),
    onSwitchDirect: hostedPorts.switchToDirectMode,
    elements: {
        overlay: clientUpdateOverlay,
        dialog: clientUpdateDialog,
        title: clientUpdateTitle,
        body: clientUpdateBody,
        currentLabel: clientUpdateCurrentLabel,
        latestLabel: clientUpdateLatestLabel,
        minimumLabel: clientUpdateMinimumLabel,
        currentValue: clientUpdateCurrent,
        latestValue: clientUpdateLatest,
        minimumValue: clientUpdateMinimum,
        notes: clientUpdateNotesEl,
        noUrl: clientUpdateNoUrl,
        directButton: clientUpdateDirectButton,
        laterButton: clientUpdateLaterButton,
        updateButton: clientUpdateButton,
    },
});
const loginOverlay = document.getElementById('loginOverlay');
const loginPanel = document.getElementById('loginPanel');
const loginForm = document.getElementById('loginForm');
const loginCloseButton = document.getElementById('loginCloseButton');
const loginUserInput = document.getElementById('loginUserInput');
const loginPrimaryButton = document.getElementById('loginPrimaryButton');
const loginModeBackButton = document.getElementById('loginModeBackButton');
const loginBackButton = document.getElementById('loginBackButton');
const loginPasteButton = document.getElementById('loginPasteButton');
const loginCodeLink = document.getElementById('loginCodeLink');
const loginErrorEl = document.getElementById('loginError');
const hostedMode = HostedMode.create({
    policy: SettingsPolicy,
    document,
    t,
    loadServerSettings: settingsPorts.loadServerSettings,
    saveServerSettings: settingsPorts.saveServerSettings,
    getState: () => ({
        offlineMode,
        hostedReachable,
        offlineModels,
        lockManualControls,
        relayAvailable,
        relayServerUrl,
        connectionMode: settingsPorts.getConnectionMode(),
    }),
    actions: {
        fetchUiConfig: settingsPorts.fetchUiConfig,
        showConnectionDialog: confirmController.show,
        enterOfflineMode: async () => {
            const result = await settingsSetup.push('local', null, {
                silent: true, mode: 'direct', startPaused: true, offlineMode: true,
                localConfig: { ...settingsStore.loadProviderSettings().localConfig, backend: 'local' },
            });
            return result;
        },
        openLogin: hostedPorts.openLogin,
        hideLogin: hostedPorts.hideLogin,
        applyLoginI18n: hostedPorts.applyLoginI18n,
        updateLoginSubmitState: hostedPorts.updateLoginSubmitState,
        resetBootGuard: () => { pushedOverrideBootId = null; },
        ensureHostedVersionAllowed: hostedPorts.ensureHostedVersionAllowed,
        syncProviderFromStorage: settingsPorts.syncProviderFromStorage,
        maybeForceOpenSettings: maybeOpenRequiredSettings,
        updateBalanceBarVisibility: hostedPorts.updateBalanceBarVisibility,
        updateAccountSection: hostedPorts.updateAccountSection,
        openSettings: () => { void openDedicatedSettingsWindow(); },
        maybeShowFeaturePacksPicker: (mode) => featurePacks.maybeShowOnModeEnter(mode),
    },
});
const desktopShortcut = DesktopShortcut.create({
    document,
    fetch,
    t,
    showToast,
    elements: {
        targets: {
            login: {
                field: document.getElementById('loginDesktopShortcutField'),
                checkbox: document.getElementById('loginDesktopShortcutCheckbox'),
                label: document.getElementById('loginDesktopShortcutLabel'),
            },
            ownKey: {
                field: document.getElementById('ownKeyDesktopShortcutField'),
                checkbox: document.getElementById('ownKeyDesktopShortcutCheckbox'),
                label: document.getElementById('ownKeyDesktopShortcutLabel'),
            },
        },
    },
});
desktopShortcut.init();
const ownKeyDialog = OwnKeyDialog.create({
    policy: SettingsPolicy,
    document,
    window,
    t,
    buildCustomSelect: settingsPorts.buildCustomSelect,
    loadProviderSettings: settingsPorts.loadProviderSettings,
    saveProviderSettings: settingsPorts.saveProviderSettings,
    getState: () => ({
        lockManualControls,
        relayAvailable,
        translationProvider,
        backendSonioxRegion,
        backendSonioxCustomUrl,
        envKeyPresent,
    }),
    actions: {
        pushSetup: settingsPorts.pushSetup,
        switchToOwnKeyMode: hostedPorts.switchToOwnKeyMode,
        syncDesktopShortcutOption: desktopShortcut.syncOption,
        createDesktopShortcutIfRequested: desktopShortcut.createIfRequested,
    },
    elements: {
        overlay: document.getElementById('ownKeyOverlay'),
        dialog: document.getElementById('ownKeyDialog'),
        form: document.getElementById('ownKeyForm'),
        title: document.getElementById('ownKeyTitle'),
        providerLabel: document.getElementById('ownKeyProviderLabel'),
        providerFieldset: document.getElementById('ownKeyProviderFieldset'),
        providerSonioxLabel: document.getElementById('ownKeyProviderSonioxLabel'),
        providerGeminiLabel: document.getElementById('ownKeyProviderGeminiLabel'),
        regionSection: document.getElementById('ownKeyRegionSection'),
        regionLabel: document.getElementById('ownKeyRegionLabel'),
        regionPickerHost: document.getElementById('ownKeySonioxRegionPicker'),
        apiKeyLabel: document.getElementById('ownKeyApiKeyLabel'),
        apiKeyInput: document.getElementById('ownKeyApiKeyInput'),
        errorElement: document.getElementById('ownKeyError'),
        backButton: document.getElementById('ownKeyBackButton'),
        confirmButton: document.getElementById('ownKeyConfirmButton'),
    },
});
ownKeyDialog.init();
const hostedLogin = HostedLogin.create({
    document,
    window,
    navigator,
    fetch,
    t,
    localizeBackendMessage,
    getRuntimeState: () => ({
        lockManualControls,
        relayAvailable,
        relayServerUrl,
        translationProvider,
    }),
    loadServerSettings: settingsPorts.loadServerSettings,
    saveServerSettings: settingsPorts.saveServerSettings,
    loadProviderSettings: settingsPorts.loadProviderSettings,
    actions: {
        showToast,
        updateBalanceBarVisibility: hostedPorts.updateBalanceBarVisibility,
        fetchBalance: hostedPorts.fetchBalance,
        clearSubtitleState: subtitleRuntimeController.clear,
        setTranslationModeSynced: translationModeController.setTranslationModeSynced,
        pushSetup: settingsPorts.pushSetup,
        applyDesktopShortcutI18n: desktopShortcut.applyI18n,
        syncDesktopShortcutOption: desktopShortcut.syncOption,
        createDesktopShortcutIfRequested: desktopShortcut.createIfRequested,
        applyOwnKeyDialogI18n: ownKeyDialog.applyI18n,
        openOwnKeyDialog: ownKeyDialog.open,
        hideOwnKeyDialog: ownKeyDialog.hide,
        maybeShowFeaturePacksPicker: () => featurePacks.maybeShowAfterLogin(),
        maybeShowV6MigrationCard: () => maybeShowV6MigrationCard(),
    },
    elements: {
        overlay: loginOverlay,
        panel: loginPanel,
        form: loginForm,
        closeButton: loginCloseButton,
        userInput: loginUserInput,
        primaryButton: loginPrimaryButton,
        modeBackButton: loginModeBackButton,
        backButton: loginBackButton,
        pasteButton: loginPasteButton,
        codeLink: loginCodeLink,
        errorElement: loginErrorEl,
        manualToggle: document.getElementById('loginManualToggle'),
    },
});
hostedLogin.init();
const balanceBar = document.getElementById('balanceBar');
const balanceToggle = document.getElementById('balanceToggle');
const balanceActionItem = document.getElementById('balanceActionItem');
const balanceOpenSettingsButton = document.getElementById('balanceOpenSettingsButton');
hostedBalance = HostedBalance.create({
    balanceChannel: isRemoteClient ? null : HostedBalance.openBalanceChannel(),
    Billing: Hosted.Billing,
    document,
    fetch,
    t,
    getRuntimeState: () => ({
        connectionMode: settingsPorts.getConnectionMode(),
        backendLoggedIn,
        hasToken: !!settingsPorts.loadServerSettings().token,
        translationProvider,
        listenEnabled: !isVrchatPackOn() || listenEnabled,
        speakEnabled: isVrchatPackOn() && !!(typeof speakUi !== 'undefined' && speakUi && speakUi.getConfig().enabled),
        speakProvider: (typeof speakUi !== 'undefined' && speakUi && speakUi.getConfig().asr_provider) || 'qwen',
        uiTranslationMode,
        translationUiMode: translationModeController.getTranslationUiMode(),
        sonioxNoTranslationFactor,
        systemHour12,
        creditsPurchaseUrl,
        vrchatPackEnabled: isVrchatPackOn(),
    }),
    onAccountSectionChanged: hostedPorts.updateAccountSection,
    onAccountBalanceChanged: () => {
        hostedPorts.updateAccountBalance();
        maybePromptSubscriptionSwitch();
    },
    onOpenSettings: () => { void openDedicatedSettingsWindow('account'); },
    onPurchaseCredits: openCreditsPurchasePage,
    elements: {
        balanceBar,
        balanceToggle,
        balanceActionItem,
        balanceOpenSettingsButton,
    },
});
hostedBalance.init();
hostedAccount = HostedAccount.create({
    timedNotifications,
    isSuppressed: updateDialogShowing,
    document,
    window,
    navigator,
    storage: localStorage,
    signedInAtLaunch,
    fetch,
    t,
    localizeBackendMessage,
    showConfirm: confirmController.show,
    rankLabel: hostedLogin.rankLabel,
    getRuntimeState: () => ({
        backendLoggedIn,
        relayServerUrl,
        creditsPurchaseUrl,
    }),
    loadServerSettings: settingsPorts.loadServerSettings,
    saveServerSettings: settingsPorts.saveServerSettings,
    balance: hostedBalance,
    actions: { showToast },
});

const hostedController = Hosted.createController({
    ensureStartupConnection: () => hostedMode.ensureStartupConnection(),
    prepareTimedNotifications: () => timedNotifications.prepare(),
    preopenHostedLoginIfNeeded: hostedPorts.preopenHostedLoginIfNeeded,
    fetchUiConfig: settingsPorts.fetchUiConfig,
    refreshPreopenedHostedLogin: hostedPorts.refreshPreopenedHostedLogin,
    maybeRunFirstLaunchFlow: hostedPorts.maybeRunFirstLaunchFlow,
    ensureHostedVersionAllowed: hostedPorts.ensureHostedVersionAllowed,
    ensureStartupLocalModels,
    syncProviderFromStorage: settingsPorts.syncProviderFromStorage,
    fetchLlmRefineStatus: settingsPorts.fetchLlmRefineStatus,
    fetchApiKeyStatus,
    fetchOscTranslationStatus: controlPorts.fetchOscTranslationStatus,
    maybeForceOpenSettings: maybeOpenRequiredSettings,
    updateBalanceBarVisibility: hostedPorts.updateBalanceBarVisibility,
    maybeShowInviteReminder: () => hostedAccount.maybeShowInviteReminder(),
    startTicketNotifications: () => hostedAccount.startTicketNotifications(),
    connect: webSocketController.connect,
    sessionCostResume: hostedPorts.sessionCostResume,
    sessionCostPause: hostedPorts.sessionCostPause,
    isPaused: () => isPaused,
});

let hadPriorSettingsAtStartup = null;

function maybeShowV6MigrationCard() {
    if (lockManualControls || isRemoteClient || updateDialogShowing()) return false;
    if (loginPanel && !loginPanel.hidden) return false;
    if (featurePacks && typeof featurePacks.isPickerOpen === 'function' && featurePacks.isPickerOpen()) return false;
    if (typeof TierPolicy === 'undefined') return false;
    const overlay = document.getElementById('v6MigrationOverlay');
    const dialog = document.getElementById('v6MigrationDialog');
    if (!overlay || !dialog || !dialog.hidden) return false;
    const latestModel = SettingsPolicy.defaultProviderModel(providerModels, translationProvider) || '';
    const currentModel = SettingsPolicy.backendProviderModel(providerModels, translationProvider) || '';
    const info = TierPolicy.detectV6Migration({
        storage: localStorage,
        hadPriorSettings: hadPriorSettingsAtStartup,
        vrchatPackEnabled: isVrchatPackOn(),
        currentListenProvider: translationProvider,
        currentTranslationMode: translationModeController.getTranslationUiMode(),
        currentModel,
        latestModel,
    });
    if (!info.shouldShow) return false;

    const set = (id, text) => {
        const el = document.getElementById(id);
        if (el) el.textContent = text;
    };
    set('v6MigrationTitle', t('v6_migration_title'));
    set('v6MigrationIntro', t('v6_migration_intro'));
    set('v6MigrationFeature1Title', t('v6_migration_feature_voice_title'));
    set('v6MigrationFeature1Desc', t('v6_migration_feature_voice_desc'));
    set('v6MigrationFeature2Title', t('v6_migration_feature_unified_title'));
    set('v6MigrationFeature2Desc', t('v6_migration_feature_unified_desc'));
    set('v6MigrationNote', t(info.customized ? 'v6_migration_note_custom' : 'v6_migration_note'));
    set('v6MigrationSettingsBtn', t('settings'));
    set('v6MigrationOkBtn', t('v6_migration_got_it'));

    const previousFocus = document.activeElement;
    const onKeyDown = (event) => {
        if (!event || dialog.hidden) return;
        if (event.key === 'Tab') {
            const focusables = Array.from(dialog.querySelectorAll('button:not(:disabled), a[href], [tabindex]:not([tabindex="-1"])'))
                .filter((el) => !el.hidden && !(el.closest && el.closest('[hidden]')));
            if (focusables.length) {
                const first = focusables[0];
                const last = focusables[focusables.length - 1];
                if (event.shiftKey) {
                    if (!dialog.contains(document.activeElement) || document.activeElement === first) {
                        event.preventDefault();
                        last.focus();
                    }
                } else if (!dialog.contains(document.activeElement) || document.activeElement === last) {
                    event.preventDefault();
                    first.focus();
                }
            }
            return;
        }
        if (event.key === 'Escape') {
            event.preventDefault();
            dismiss();
        }
    };
    const dismiss = () => {
        document.removeEventListener('keydown', onKeyDown);
        TierPolicy.markV6MigrationShown(localStorage);
        overlay.hidden = true;
        dialog.hidden = true;
        if (previousFocus && previousFocus.isConnected && !previousFocus.disabled && typeof previousFocus.focus === 'function') {
            previousFocus.focus();
        }
    };
    const okBtn = document.getElementById('v6MigrationOkBtn');
    const settingsBtn = document.getElementById('v6MigrationSettingsBtn');
    if (okBtn) okBtn.onclick = dismiss;
    if (settingsBtn) {
        settingsBtn.onclick = () => {
            dismiss();
            const targetTab = (featurePacks && typeof featurePacks.isEnabled === 'function' && featurePacks.isEnabled('vrchat'))
                ? 'speak'
                : 'listen';
            void openDedicatedSettingsWindow(targetTab);
        };
    }
    overlay.onclick = dismiss;
    document.addEventListener('keydown', onKeyDown);
    overlay.hidden = false;
    dialog.hidden = false;
    if (okBtn && typeof okBtn.focus === 'function') okBtn.focus();
    return true;
}

document.addEventListener('DOMContentLoaded', () => {
    hadPriorSettingsAtStartup = !!(
        localStorage.getItem('providerSettings.v1')
        || localStorage.getItem('subtitleServer.v1')
        || localStorage.getItem('speakSettings.v1')
    );
    void audioSourceUi.fetchState();
    audioSourceUi.startMonitoring();
    void featurePacks.syncToBackend();
    if (learningLanguages) void learningLanguages.syncToBackend();
    if (transcriptController) void transcriptController.syncToBackend();
    if (obsController) void obsController.syncToBackend();
    void hostedController.startup().then(async () => {
        timedNotifications.start();
        await featurePacks.maybeShowStartupPicker();
        maybeShowV6MigrationCard();
    });
});

timedNotifications.add('invite', () => hostedAccount.maybeShowInviteReminder());

window.addEventListener('storage', (event) => {
    if (!event || !event.key) return;
    if (event.key === 'theme' && event.newValue) {
        themeController.apply(event.newValue);
    } else if (event.key === 'subtitleFlowDirection' && event.newValue) {
        subtitleFlowDirection = settingsStore.loadSubtitleFlowDirection();
        setSubtitleFlowDirection(subtitleFlowDirection, { persist: false, render: true });
    } else if (event.key === 'autoRestartEnabled') {
        autoRestartEnabled = lockManualControls || settingsStore.loadAutoRestartEnabled();
        recognitionControls.updateAutoRestartButton();
    } else if (event.key === BUNDLED_CJK_FONT_STORAGE_KEY) {
        useBundledCjkFont = event.newValue === 'true';
        settingsPorts.applyBundledCjkFontPreference(useBundledCjkFont, { persist: false, sync: false });
    } else if (event.key === ((window.I18N && window.I18N.storageKey) || 'uiLanguage')) {
        applyUiLanguagePreference(event.newValue, { persist: false });
    } else if (event.key === 'providerSettings.v1' || event.key === 'translationUiMode' || event.key === 'subtitleServer.v1') {
        void uiConfigController.fetch();
        if (event.key === 'subtitleServer.v1') updateSettingsAnnouncementDot(announcements.hasUnread());
    } else if (event.key === 'featurePacks.v1' && featurePacks) {
        void fetch('/feature-packs').then((r) => r.json()).then((d) => {
            if (d && d.packs) featurePacks.applyBackendPacks(d.packs);
        }).catch(() => {});
    }
});
