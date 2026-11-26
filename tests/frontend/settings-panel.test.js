const { JSDOM } = require('jsdom');
const SettingsPanel = require('../../static/js/settings-panel');
const SettingsPolicy = require('../../static/js/settings-policy');

function response(data, { ok = true } = {}) {
    return { ok, json: vi.fn().mockResolvedValue(data) };
}

function setup(overrides = {}) {
    const dom = new JSDOM(`<!doctype html><body>
        <button id="settingsButton"></button><button id="overlayButton"></button>
        <div id="settingsOverlay" hidden></div><aside id="settingsPanel" hidden>
            <form id="settingsForm">
                <input type="radio" name="provider" value="soniox">
                <input type="radio" name="provider" value="gemini">
                <input type="radio" name="provider" value="local">
                <input type="radio" name="connmode" value="relay">
                <input type="radio" name="connmode" value="direct">
                <section id="modeSection"></section><section id="accountSection"></section>
                <section id="apiKeySection"></section><span id="modeDescription"></span>
                <section id="localInferenceSection">
                    <select id="localInferenceBackend"><option value="local">Local</option><option value="remote">Remote</option></select>
                    <div id="localNativeControls"></div><div id="localRemoteControls"></div>
                    <input id="localRemoteServerUrl"><input id="localRemoteTimeoutSeconds">
                    <span id="localRemoteStatus"></span><button id="localRemoteProbeButton"></button>
                    <span id="localAsrStatus"></span><span id="localTranslationStatus"></span>
                    <select id="localTranslationModel">
                        <option value="hymt3-7b">Hy-MT3 7B (StreamRevise)</option>
                        <option value="hymt3-1.8b">Hy-MT3 1.8B (StreamRevise)</option>
                        <option value="index-translate">Index-Translate 2B (StreamRevise)</option>
                        <option value="hymt2">Hy-MT2 1.8B</option>
                    </select>
                    <span id="localAsrPath"></span><span id="localTranslationPath"></span>
                    <button id="localAsrDownloadButton"></button>
                    <button id="localTranslationDownloadButton" hidden></button>
                    <select id="localAsrDevice"></select><select id="localEncoderDevice"><option value="auto">Auto</option></select>
                    <select id="localTranslationDevice"></select>
                </section>
                <label id="apiKeyLabel"></label><input id="apiKeyInput">
                <span id="apiKeySourceHint"></span><span id="providerDescription"></span>
                <p><a id="apiKeyGetLink"></a></p>
                <section id="sonioxRegionSection"><div id="sonioxRegionPicker"></div></section>
                <div id="settingsError"></div>
                <button id="settingsSaveButton"></button><button id="settingsCancelButton"></button>
                <button id="settingsFeaturePacksButton"></button><button id="resetAllButton"></button>
                <button id="settingsCloseButton"></button><button id="redeemPasteButton"></button>
            </form>
            <span id="settingsVersion"></span>
        </aside>
        <span id="settingsTitle"></span><span id="modeLabel"></span>
        <span id="providerSonioxLabel"></span><span id="providerGeminiLabel"></span>
        <span id="bundledCjkFontHint"></span>
    </body>`, { url: 'http://localhost/' });
    const document = dom.window.document;
    const state = {
        lockManualControls: false,
        relayAvailable: true,
        connectionMode: 'direct',
        translationProvider: 'soniox',
        backendSonioxRegion: 'us',
        backendSonioxCustomUrl: false,
        envKeyPresent: { soniox: false, gemini: false },
        setupRequired: false,
        clientVersion: '1.2.3',
        canRefreshBalance: false,
        ...overrides.state,
    };
    let providerSettings = {
        providerOverride: null,
        sonioxRegion: 'jp',
        keys: {},
        ...overrides.providerSettings,
    };
    const saveProviderSettings = vi.fn((value) => { providerSettings = value; });
    const fetch = overrides.fetch || vi.fn().mockResolvedValue(response({ pricing: {} }));
    const selectCalls = [];
    const buildCustomSelect = vi.fn((selectOptions, config = {}) => {
        const picker = document.createElement('div');
        picker.className = 'fake-picker';
        picker.value = config.value;
        picker.disabled = !!config.disabled;
        picker.selectOptions = selectOptions;
        selectCalls.push({ selectOptions, config, picker });
        return picker;
    });
    const actionNames = [
        'renderMicrophoneDevicePicker', 'renderRuntimeSettingsPickers',
        'renderBundledCjkFontPicker', 'renderTranslationModePicker',
        'fetchMicrophoneDevices', 'fetchBalance', 'updateAccountSection',
    ];
    const actions = Object.fromEntries(actionNames.map((name) => [name, vi.fn()]));
    Object.assign(actions, overrides.actions);
    const freePoolsSummary = overrides.freePoolsSummary || vi.fn(() => '');
    const t = (key, vars = {}) => [key, ...Object.entries(vars).map(
        ([name, value]) => `${name}=${value}`,
    )].join('|');
    const controller = SettingsPanel.create({
        policy: SettingsPolicy,
        billing: { formatRate: (value) => `R${value}` },
        document,
        fetch,
        t,
        buildCustomSelect,
        loadProviderSettings: () => ({
            ...providerSettings,
            keys: { ...(providerSettings.keys || {}) },
        }),
        saveProviderSettings,
        freePoolsSummary,
        getState: () => state,
        actions,
        elements: {
            settingsButton: document.getElementById('settingsButton'),
            overlayButton: document.getElementById('overlayButton'),
            overlay: document.getElementById('settingsOverlay'),
            panel: document.getElementById('settingsPanel'),
            form: document.getElementById('settingsForm'),
            closeButton: document.getElementById('settingsCloseButton'),
            cancelButton: document.getElementById('settingsCancelButton'),
            saveButton: document.getElementById('settingsSaveButton'),
            featurePacksButton: document.getElementById('settingsFeaturePacksButton'),
            resetButton: document.getElementById('resetAllButton'),
            errorElement: document.getElementById('settingsError'),
            apiKeyLabel: document.getElementById('apiKeyLabel'),
            apiKeyInput: document.getElementById('apiKeyInput'),
            apiKeySourceHint: document.getElementById('apiKeySourceHint'),
            providerDescription: document.getElementById('providerDescription'),
            apiKeyGetLink: document.getElementById('apiKeyGetLink'),
            sonioxRegionSection: document.getElementById('sonioxRegionSection'),
            sonioxRegionPickerHost: document.getElementById('sonioxRegionPicker'),
            modeSection: document.getElementById('modeSection'),
            accountSection: document.getElementById('accountSection'),
            apiKeySection: document.getElementById('apiKeySection'),
            localInferenceSection: document.getElementById('localInferenceSection'),
            localInferenceBackend: document.getElementById('localInferenceBackend'),
            localNativeControls: document.getElementById('localNativeControls'),
            localRemoteControls: document.getElementById('localRemoteControls'),
            localRemoteServerUrl: document.getElementById('localRemoteServerUrl'),
            localRemoteTimeoutSeconds: document.getElementById('localRemoteTimeoutSeconds'),
            localRemoteStatus: document.getElementById('localRemoteStatus'),
            localRemoteProbeButton: document.getElementById('localRemoteProbeButton'),
            localAsrStatus: document.getElementById('localAsrStatus'),
            localAsrPath: document.getElementById('localAsrPath'),
            localAsrDownloadButton: document.getElementById('localAsrDownloadButton'),
            localTranslationModel: document.getElementById('localTranslationModel'),
            localTranslationStatus: document.getElementById('localTranslationStatus'),
            localTranslationPath: document.getElementById('localTranslationPath'),
            localTranslationDownloadButton: document.getElementById('localTranslationDownloadButton'),
            localAsrDevice: document.getElementById('localAsrDevice'),
            localEncoderDevice: document.getElementById('localEncoderDevice'),
            localTranslationDevice: document.getElementById('localTranslationDevice'),
            modeDescription: document.getElementById('modeDescription'),
            redeemPasteButton: document.getElementById('redeemPasteButton'),
            versionElement: document.getElementById('settingsVersion'),
        },
    });
    return {
        actions,
        buildCustomSelect,
        controller,
        document,
        dom,
        fetch,
        freePoolsSummary,
        selectCalls,
        saveProviderSettings,
        setProviderSettings(value) { providerSettings = value; },
        state,
    };
}

describe('SettingsPanel provider and mode drafts', () => {
    it('restores remote settings after restart and preserves edits against late status', async () => {
        let resolveStatus;
        const fetch = vi.fn(() => new Promise((resolve) => { resolveStatus = resolve; }));
        const page = setup({ fetch, providerSettings: { providerOverride: 'local',
            localConfig: { backend: 'remote', server_url: 'ws://saved:18775' } } });
        page.controller.init();
        page.controller.populate();
        expect(page.document.getElementById('localRemoteServerUrl').value).toBe('ws://saved:18775');
        const input = page.document.getElementById('localRemoteServerUrl');
        input.value = 'ws://edited:18775';
        input.dispatchEvent(new page.dom.window.Event('input'));
        resolveStatus(response({ config: { backend: 'local', server_url: 'ws://default:18775' } }));
        await new Promise((resolve) => setTimeout(resolve, 0));
        expect(input.value).toBe('ws://edited:18775');
        page.dom.window.close();
    });
    it('renders remote inference controls without requiring local models and saves the remote draft', async () => {
        const fetch = vi.fn()
            .mockResolvedValueOnce(response({
                config: {
                    backend: 'remote', server_url: 'ws://gpu.example:18775',
                    remote_timeout_seconds: 45,
                },
                remote_status: { ready: false, error: 'not connected yet' },
                models: { asr: {}, translation: {} }, devices: [],
            }))
            .mockResolvedValueOnce(response({
                status: 'ok', remote_status: { ready: true, health: 'healthy' },
            }));
        const page = setup({ fetch });
        page.controller.setProvider('local');

        await expect(page.controller.refreshLocalInferenceStatus()).resolves.toBe(true);
        expect(page.document.getElementById('localInferenceBackend').value).toBe('remote');
        expect(page.document.getElementById('localNativeControls').hidden).toBe(true);
        expect(page.document.getElementById('localRemoteControls').hidden).toBe(false);
        expect(page.document.getElementById('localRemoteServerUrl').value).toBe('ws://gpu.example:18775');
        expect(page.document.getElementById('localRemoteStatus').textContent).toBe('not connected yet');

        const draft = page.controller.getDraft();
        expect(draft.localConfig).toMatchObject({
            backend: 'remote', server_url: 'ws://gpu.example:18775', remote_timeout_seconds: 45,
        });
        expect(page.saveProviderSettings).not.toHaveBeenCalled();

        await expect(page.controller.probeRemoteInference()).resolves.toBe(true);
        expect(fetch).toHaveBeenLastCalledWith('/local-inference/probe', expect.objectContaining({
            method: 'POST', body: JSON.stringify({ server_url: 'ws://gpu.example:18775' }),
        }));
        expect(page.document.getElementById('localRemoteStatus').textContent)
            .toBe('local_remote_ready');
        page.dom.window.close();
    });

    it('populates persisted provider, mode, key, region, and setup warning', () => {
        const page = setup({
            providerSettings: {
                providerOverride: 'soniox', sonioxRegion: 'eu', keys: { soniox: 'saved-key' },
            },
            state: { connectionMode: 'direct', setupRequired: true },
        });
        page.controller.populate();

        expect(page.controller.getSelectedProvider()).toBe('soniox');
        expect(page.controller.getMode()).toBe('direct');
        expect(page.controller.getSelectedSonioxRegion()).toBe('eu');
        expect(page.document.getElementById('apiKeyInput').value).toBe('saved-key');
        expect(page.document.getElementById('apiKeyInput').placeholder).toBe('');
        expect(page.document.getElementById('settingsError').textContent).toBe('setup_required_hint');
        expect(page.actions.renderRuntimeSettingsPickers).toHaveBeenCalledOnce();
        expect(page.actions.updateAccountSection).toHaveBeenCalledOnce();
        page.dom.window.close();
    });

    it('falls back to the backend provider and forces direct when relay is unavailable', () => {
        const page = setup({
            providerSettings: { providerOverride: null, keys: {} },
            state: { translationProvider: 'gemini', relayAvailable: false, connectionMode: 'relay' },
        });
        page.controller.populate();

        expect(page.controller.getSelectedProvider()).toBe('gemini');
        expect(page.controller.getMode()).toBe('direct');
        expect(page.document.getElementById('modeSection').hidden).toBe(true);
        expect(page.document.getElementById('accountSection').hidden).toBe(true);
        expect(page.document.getElementById('apiKeySection').hidden).toBe(false);
        page.dom.window.close();
    });

    it('shows override, env-configured, and missing-key states with provider links', () => {
        const page = setup({
            providerSettings: { keys: { soniox: 'override' } },
            state: { envKeyPresent: { soniox: true, gemini: true } },
        });

        page.controller.updateApiKeyField('soniox');
        expect(page.document.getElementById('apiKeyInput').value).toBe('override');
        expect(page.document.getElementById('apiKeyInput').placeholder).toBe('');
        expect(page.document.getElementById('apiKeyGetLink').href)
            .toBe('https://console.soniox.com/api-keys');

        page.setProviderSettings({ keys: {} });
        page.controller.updateApiKeyField('gemini');
        expect(page.document.getElementById('apiKeyInput').placeholder)
            .toBe('api_key_placeholder_env_configured|provider=provider_gemini');
        page.state.envKeyPresent.gemini = false;
        page.controller.updateApiKeyField('gemini');
        expect(page.document.getElementById('apiKeyInput').placeholder)
            .toBe('api_key_placeholder_env_missing|provider=provider_gemini');
        expect(page.document.getElementById('apiKeyGetLink').href)
            .toBe('https://aistudio.google.com/apikey');
        page.dom.window.close();
    });

    it('shows region only for direct Soniox and renders custom endpoints disabled', () => {
        const page = setup();
        page.controller.setMode('direct');
        page.controller.updateSonioxRegion('soniox');
        expect(page.document.getElementById('sonioxRegionSection').hidden).toBe(false);
        expect(page.selectCalls.at(-1).config).toMatchObject({ value: 'jp' });

        page.controller.updateSonioxRegion('gemini');
        expect(page.document.getElementById('sonioxRegionSection').hidden).toBe(true);
        page.controller.setMode('relay');
        page.controller.updateSonioxRegion('soniox');
        expect(page.document.getElementById('sonioxRegionSection').hidden).toBe(true);

        page.state.backendSonioxCustomUrl = true;
        page.controller.renderSonioxRegionPicker(null);
        expect(page.selectCalls.at(-1).config).toEqual({ value: 'custom', disabled: true });
        expect(page.controller.getSelectedSonioxRegion()).toBeNull();
        page.dom.window.close();
    });

    it('owns the complete untrimmed save draft from its form controls', () => {
        const page = setup();
        page.controller.setProvider('soniox');
        page.controller.setMode('direct');
        page.controller.renderSonioxRegionPicker('eu');
        page.document.getElementById('apiKeyInput').value = '  draft-key  ';

        expect(page.controller.getDraft()).toEqual({
            provider: 'soniox',
            region: 'eu',
            mode: 'direct',
            apiKey: '  draft-key  ',
        });
        page.dom.window.close();
    });
});

describe('SettingsPanel local model confirmation', () => {
    function switchToLocal(page) {
        const local = page.document.querySelector('input[name="provider"][value="local"]');
        local.checked = true;
        local.dispatchEvent(new page.dom.window.Event('change', { bubbles: true }));
    }

    function checkedProvider(page) {
        return page.document.querySelector('input[name="provider"]:checked').value;
    }

    it('switches the radio back when the local download is declined', async () => {
        const confirmLocalProvider = vi.fn().mockResolvedValue({ ok: false });
        const page = setup({ actions: { confirmLocalProvider } });
        page.controller.init();
        page.controller.populate();
        switchToLocal(page);
        await vi.waitFor(() => expect(checkedProvider(page)).toBe('soniox'));
        expect(confirmLocalProvider).toHaveBeenCalledOnce();
        expect(page.document.getElementById('localInferenceSection').hidden).toBe(true);
        page.dom.window.close();
    });

    it('keeps local selected once the models are there', async () => {
        const confirmLocalProvider = vi.fn().mockResolvedValue({ ok: true, skippedTranslation: false });
        const page = setup({ actions: { confirmLocalProvider } });
        page.controller.init();
        page.controller.populate();
        switchToLocal(page);
        await vi.waitFor(() => expect(confirmLocalProvider).toHaveBeenCalledOnce());
        await Promise.resolve();
        expect(checkedProvider(page)).toBe('local');
        expect(page.document.getElementById('localInferenceSection').hidden).toBe(false);
        page.dom.window.close();
    });

    it('does not ask when the models run on a remote inference server', async () => {
        const confirmLocalProvider = vi.fn().mockResolvedValue({ ok: false });
        const page = setup({ actions: { confirmLocalProvider } });
        page.controller.init();
        page.controller.populate();
        page.document.getElementById('localInferenceBackend').value = 'remote';
        switchToLocal(page);
        await Promise.resolve();
        expect(confirmLocalProvider).not.toHaveBeenCalled();
        expect(checkedProvider(page)).toBe('local');
        page.dom.window.close();
    });

    it('normalizes the translation mode when leaving local mode', () => {
        const normalizeProviderTranslationMode = vi.fn();
        const page = setup({
            providerSettings: { providerOverride: 'local', keys: {} },
            actions: { normalizeProviderTranslationMode },
        });
        page.controller.init();
        page.controller.populate();

        const soniox = page.document.querySelector('input[name="provider"][value="soniox"]');
        soniox.checked = true;
        soniox.dispatchEvent(new page.dom.window.Event('change', { bubbles: true }));

        expect(normalizeProviderTranslationMode).toHaveBeenCalledWith('soniox', 'local');
        page.dom.window.close();
    });
});

describe('SettingsPanel pricing and lifecycle', () => {
    it('owns save progress, error text, and provider-field refresh rendering', () => {
        const page = setup();
        const saveButton = page.document.getElementById('settingsSaveButton');
        const errorElement = page.document.getElementById('settingsError');

        page.controller.setSaving(true);
        expect(saveButton.disabled).toBe(true);
        expect(saveButton.textContent).toBe('saving');
        page.controller.setSaving(false);
        expect(saveButton.disabled).toBe(false);
        expect(saveButton.textContent).toBe('save');

        page.controller.setError('bad settings');
        expect(errorElement.textContent).toBe('bad settings');
        page.controller.setError(null);
        expect(errorElement.textContent).toBe('');

        page.controller.setMode('direct');
        page.controller.refreshProviderFields('gemini');
        expect(page.document.getElementById('apiKeyInput').placeholder)
            .toBe('api_key_placeholder_env_missing|provider=provider_gemini');
        expect(page.document.getElementById('sonioxRegionSection').hidden).toBe(true);
        expect(page.actions.renderRuntimeSettingsPickers).not.toHaveBeenCalled();
        page.dom.window.close();
    });

    it('renders relay loading, free-pool, and paid pricing descriptions', async () => {
        const fetch = vi.fn().mockResolvedValue(response({
            pricing: {
                soniox: { price_per_second: 0, free_pools: [{ period: 'daily' }] },
                gemini: { price_per_second: 0.25, free_pools: [] },
            },
        }));
        const freePoolsSummary = vi.fn((pools) => pools.length ? '日 100' : '');
        const page = setup({
            fetch,
            freePoolsSummary,
            state: { connectionMode: 'relay' },
        });
        page.controller.setMode('relay');
        expect(page.controller.getProviderDescription('soniox')).toBe('provider_relay_desc_loading');

        await expect(page.controller.fetchRelayPricing()).resolves.toBe(true);
        expect(page.controller.getProviderDescription('soniox'))
            .toBe('provider_relay_desc_free (日 100)');
        expect(page.controller.getProviderDescription('gemini'))
            .toBe('provider_relay_desc|price=R0.25|minutePrice=R15');
        // Local recognition runs on this computer, not through the relay.
        expect(page.controller.getProviderDescription('local')).toBe('provider_local_desc');
        page.dom.window.close();
    });

    it('treats pricing HTTP and network failures as non-fatal', async () => {
        const fetch = vi.fn()
            .mockResolvedValueOnce(response({}, { ok: false }))
            .mockRejectedValueOnce(new Error('offline'));
        const page = setup({ fetch });
        await expect(page.controller.fetchRelayPricing()).resolves.toBe(false);
        await expect(page.controller.fetchRelayPricing()).resolves.toBe(false);
        page.dom.window.close();
    });

    it('blocks manual open while locked and enforces forced-panel close rules', () => {
        const page = setup();
        page.state.lockManualControls = true;
        expect(page.controller.open()).toBe(false);
        expect(page.document.getElementById('settingsPanel').hidden).toBe(true);
        page.controller.updateButtonVisibility();
        expect(page.document.getElementById('settingsButton').style.display).toBe('none');

        page.state.lockManualControls = false;
        expect(page.controller.open({ forced: true })).toBe(true);
        expect(page.document.getElementById('settingsPanel').hidden).toBe(false);
        expect(page.document.getElementById('settingsCloseButton').style.display).toBe('none');
        expect(page.document.getElementById('settingsCancelButton').style.display).toBe('none');
        expect(page.controller.close()).toBe(false);
        expect(page.document.getElementById('settingsPanel').hidden).toBe(false);
        page.controller.hide();
        expect(page.document.getElementById('settingsPanel').hidden).toBe(true);
        page.dom.window.close();
    });

    it('scrolls the settings form back to the top when requested', () => {
        const page = setup();
        const form = page.document.getElementById('settingsForm');
        form.scrollTop = 240;

        expect(page.controller.open({ scrollTop: true })).toBe(true);
        expect(form.scrollTop).toBe(0);
        page.dom.window.close();
    });

    it('rebuilds localized region choices without losing the current draft', () => {
        const page = setup();
        page.controller.renderSonioxRegionPicker('eu');
        page.controller.applyI18n();

        expect(page.selectCalls.at(-1).config.value).toBe('eu');
        expect(page.document.getElementById('settingsTitle').textContent).toBe('settings');
        expect(page.document.getElementById('settingsVersion').textContent)
            .toBe('client_version|version=1.2.3');
        expect(page.document.getElementById('redeemPasteButton').getAttribute('aria-label'))
            .toBe('login_paste');
        page.dom.window.close();
    });

    it('binds provider and mode changes once, refreshes balance, and destroys cleanly', async () => {
        const page = setup({ state: { canRefreshBalance: true } });
        expect(page.controller.init()).toBe(true);
        expect(page.controller.init()).toBe(false);
        const gemini = page.document.querySelector('input[name="provider"][value="gemini"]');
        gemini.checked = true;
        gemini.dispatchEvent(new page.dom.window.Event('change', { bubbles: true }));
        expect(page.actions.fetchBalance).toHaveBeenCalledWith({ provider: 'gemini', force: true });
        expect(page.actions.renderRuntimeSettingsPickers).toHaveBeenCalledOnce();

        const relay = page.document.querySelector('input[name="connmode"][value="relay"]');
        relay.checked = true;
        relay.dispatchEvent(new page.dom.window.Event('change', { bubbles: true }));
        await Promise.resolve();
        expect(page.actions.updateAccountSection).toHaveBeenCalledOnce();
        expect(page.fetch).toHaveBeenCalledWith('/account/pricing');
        expect(page.actions.fetchBalance).toHaveBeenLastCalledWith({ provider: 'gemini', force: true });

        page.controller.destroy();
        gemini.dispatchEvent(new page.dom.window.Event('change', { bubbles: true }));
        expect(page.actions.renderRuntimeSettingsPickers).toHaveBeenCalledOnce();
        page.dom.window.close();
    });

    it('switches translation models, updates status/path, and hides download for local-only models', async () => {
        const fetch = vi.fn().mockResolvedValueOnce(response({
            config: { backend: 'local', translation_model: 'hymt3-7b' },
            models: {
                models_dir: 'D:/models',
                asr: { 'qwen3-asr': { ready: true, model_path: 'D:/models/qwen3-asr' } },
                translation: {
                    'hymt3-7b': {
                        engine: 'hymt3-7b',
                        display_name: 'Hy-MT3 7B (StreamRevise)',
                        ready: true,
                        model_path: 'D:/models/hymt3-7b/7b.gguf',
                        install_dir: 'D:/models/hymt3-7b',
                        downloadable: false,
                    },
                    'hymt3-1.8b': {
                        engine: 'hymt3-1.8b',
                        display_name: 'Hy-MT3 1.8B (StreamRevise)',
                        ready: false,
                        model_path: null,
                        install_dir: 'D:/models/hymt3-1.8b',
                        downloadable: false,
                    },
                    'index-translate': {
                        engine: 'index-translate',
                        display_name: 'Index-Translate 2B (StreamRevise)',
                        ready: false,
                        model_path: null,
                        install_dir: 'D:/models/index-translate',
                        downloadable: false,
                    },
                    hymt2: {
                        engine: 'hymt2',
                        display_name: 'Hy-MT2 1.8B',
                        ready: false,
                        model_path: null,
                        install_dir: 'D:/models/hymt2',
                        downloadable: true,
                    },
                },
            },
            devices: [],
        }));
        const page = setup({ fetch });
        page.controller.init();
        page.controller.setProvider('local');
        await expect(page.controller.refreshLocalInferenceStatus()).resolves.toBe(true);

        const select = page.document.getElementById('localTranslationModel');
        const statusEl = page.document.getElementById('localTranslationStatus');
        const pathEl = page.document.getElementById('localTranslationPath');
        const dlBtn = page.document.getElementById('localTranslationDownloadButton');

        expect(select.value).toBe('hymt3-7b');
        expect(statusEl.textContent).toBe('local_model_ready');
        expect(pathEl.textContent).toBe('D:/models/hymt3-7b/7b.gguf');
        expect(dlBtn.hidden).toBe(true);

        select.value = 'hymt3-1.8b';
        select.dispatchEvent(new page.dom.window.Event('change'));
        expect(statusEl.textContent).toBe('local_model_missing');
        expect(pathEl.textContent).toBe('local_translation_manual_path|path=D:/models/hymt3-1.8b');
        expect(dlBtn.hidden).toBe(true);

        select.value = 'hymt2';
        select.dispatchEvent(new page.dom.window.Event('change'));
        expect(statusEl.textContent).toBe('local_model_missing');
        expect(pathEl.textContent).toBe('local_hymt_install_path|path=D:/models/hymt2');
        expect(dlBtn.hidden).toBe(false);
        expect(page.controller.getDraft().localConfig.translation_model).toBe('hymt2');
        page.dom.window.close();
    });
});
