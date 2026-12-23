const { JSDOM } = require('jsdom');
const SettingsPanel = require('../../static/js/settings-panel');
const SettingsPolicy = require('../../static/js/settings-policy');

const PROVIDER_MODELS = {
    soniox: {
        current: 'stt-rt-v6',
        options: [
            { id: 'stt-rt-v6', label: 'Soniox STT v6', latest: true },
            { id: 'stt-rt-v5', label: 'Soniox STT v5', latest: false },
        ],
    },
    gemini: {
        current: 'gemini-4-live-translate',
        options: [
            { id: 'gemini-4-live-translate', label: 'Gemini 4 Live Translate', latest: true },
            { id: 'gemini-3.5-live-translate-preview', label: 'Gemini 3.5 Live Translate', latest: false },
        ],
    },
};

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
                    <strong id="localAsrName"></strong><span id="localAsrStatus"></span>
                    <strong id="localTranslationName"></strong><span id="localTranslationStatus"></span>
                    <button id="localManageModelsButton" type="button"></button>
                    <select id="localAsrDevice"></select><select id="localEncoderDevice"><option value="auto">Auto</option></select>
                    <select id="localTranslationDevice"></select>
                </section>
                <label id="apiKeyLabel"></label><input id="apiKeyInput">
                <span id="apiKeySourceHint"></span><span id="providerDescription"></span>
                <p><a id="apiKeyGetLink"></a></p>
                <section id="sonioxRegionSection"><div id="sonioxRegionPicker"></div></section>
                <section id="providerModelSection" hidden><div id="providerModelPicker"></div></section>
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
        showConfirm: overrides.showConfirm,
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
            providerModelSection: document.getElementById('providerModelSection'),
            providerModelPickerHost: document.getElementById('providerModelPicker'),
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
            localAsrName: document.getElementById('localAsrName'),
            localAsrStatus: document.getElementById('localAsrStatus'),
            localTranslationName: document.getElementById('localTranslationName'),
            localTranslationStatus: document.getElementById('localTranslationStatus'),
            localManageModelsButton: document.getElementById('localManageModelsButton'),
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

    it('switches to remote backend and fills verified URL when confirmLocalProvider returns a remote server', async () => {
        const confirmLocalProvider = vi.fn().mockResolvedValue({
            ok: true,
            skippedTranslation: false,
            remoteServerUrl: 'wss://colab.trycloudflare.com/s/secret',
            remoteStatus: { ready: true },
        });
        const page = setup({
            providerSettings: { providerOverride: 'soniox', keys: { soniox: 'k' } },
            actions: { confirmLocalProvider },
        });
        page.controller.init();
        page.controller.populate();

        const localRadio = page.document.querySelector('input[name="provider"][value="local"]');
        localRadio.checked = true;
        localRadio.dispatchEvent(new page.dom.window.Event('change'));

        await vi.waitFor(() => expect(confirmLocalProvider).toHaveBeenCalledOnce());
        await vi.waitFor(() => {
            expect(page.document.getElementById('localInferenceBackend').value).toBe('remote');
        });
        expect(page.controller.getSelectedProvider()).toBe('local');
        expect(page.document.getElementById('localRemoteControls').hidden).toBe(false);
        expect(page.document.getElementById('localNativeControls').hidden).toBe(true);
        expect(page.document.getElementById('localRemoteServerUrl').value)
            .toBe('wss://colab.trycloudflare.com/s/secret');
        expect(page.document.getElementById('localRemoteStatus').textContent)
            .toBe('local_remote_ready');
        expect(page.controller.getDraft().localConfig).toMatchObject({
            backend: 'remote',
            server_url: 'wss://colab.trycloudflare.com/s/secret',
        });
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
            model: null,
            modelIsLatest: false,
            mode: 'direct',
            apiKey: '  draft-key  ',
        });
        page.dom.window.close();
    });
});

describe('SettingsPanel recognition model picker', () => {
    function pickerFor(page) {
        return page.document.querySelector('#providerModelPicker .fake-picker');
    }

    it('defaults to the newest model, labelled as newest, for users who never picked one', () => {
        const page = setup({ state: { providerModels: PROVIDER_MODELS } });
        page.controller.init();
        page.controller.populate();

        expect(page.document.getElementById('providerModelSection').hidden).toBe(false);
        const picker = pickerFor(page);
        expect(picker.value).toBe('stt-rt-v6');
        expect(picker.selectOptions).toEqual([
            { value: 'stt-rt-v6', label: 'provider_model_latest|model=Soniox STT v6' },
            { value: 'stt-rt-v5', label: 'Soniox STT v5' },
        ]);
        expect(page.controller.getDraft()).toMatchObject({ model: 'stt-rt-v6', modelIsLatest: true });
        page.dom.window.close();
    });

    it('shows the saved pick and lists the models of the selected provider', () => {
        const page = setup({
            state: { providerModels: PROVIDER_MODELS },
            providerSettings: { models: { gemini: 'gemini-3.5-live-translate-preview' } },
        });
        page.controller.init();
        page.controller.populate();
        const gemini = page.document.querySelector('input[name="provider"][value="gemini"]');
        gemini.checked = true;
        gemini.dispatchEvent(new page.dom.window.Event('change', { bubbles: true }));

        const picker = pickerFor(page);
        expect(picker.value).toBe('gemini-3.5-live-translate-preview');
        expect(picker.selectOptions.map((option) => option.value)).toEqual([
            'gemini-4-live-translate', 'gemini-3.5-live-translate-preview',
        ]);
        expect(page.controller.getDraft()).toMatchObject({
            provider: 'gemini', model: 'gemini-3.5-live-translate-preview', modelIsLatest: false,
        });
        page.dom.window.close();
    });

    it('counts a changed model as an unsaved change', () => {
        const page = setup({ state: { providerModels: PROVIDER_MODELS } });
        page.controller.init();
        page.controller.open();
        expect(page.controller.hasUnsavedChanges()).toBe(false);
        pickerFor(page).value = 'stt-rt-v5';
        expect(page.controller.hasUnsavedChanges()).toBe(true);
        page.dom.window.close();
    });

    it('hides the picker for local recognition', () => {
        const page = setup({
            state: { providerModels: PROVIDER_MODELS },
            providerSettings: { providerOverride: 'local' },
        });
        page.controller.init();
        page.controller.populate();

        expect(page.document.getElementById('providerModelSection').hidden).toBe(true);
        expect(page.controller.getDraft().model).toBeNull();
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

    it('confirms local models and reverts backend to remote when switching remote -> local is declined', async () => {
        const confirmLocalProvider = vi.fn().mockResolvedValue({ ok: false });
        const page = setup({
            providerSettings: {
                providerOverride: 'local',
                keys: {},
                localConfig: { backend: 'remote' },
            },
            actions: { confirmLocalProvider },
        });
        page.controller.init();
        page.controller.populate();

        const backend = page.document.getElementById('localInferenceBackend');
        expect(backend.value).toBe('remote');
        backend.value = 'local';
        backend.dispatchEvent(new page.dom.window.Event('change', { bubbles: true }));

        await vi.waitFor(() => expect(backend.value).toBe('remote'));
        expect(confirmLocalProvider).toHaveBeenCalledOnce();
        expect(page.document.getElementById('localNativeControls').hidden).toBe(true);
        expect(page.document.getElementById('localRemoteControls').hidden).toBe(false);
        page.dom.window.close();
    });

    it('keeps local backend selected when switching remote -> local is confirmed', async () => {
        const confirmLocalProvider = vi.fn().mockResolvedValue({ ok: true, skippedTranslation: false });
        const page = setup({
            providerSettings: {
                providerOverride: 'local',
                keys: {},
                localConfig: { backend: 'remote' },
            },
            actions: { confirmLocalProvider },
        });
        page.controller.init();
        page.controller.populate();

        const backend = page.document.getElementById('localInferenceBackend');
        backend.value = 'local';
        backend.dispatchEvent(new page.dom.window.Event('change', { bubbles: true }));

        await vi.waitFor(() => expect(confirmLocalProvider).toHaveBeenCalledOnce());
        await Promise.resolve();
        expect(backend.value).toBe('local');
        expect(page.document.getElementById('localNativeControls').hidden).toBe(false);
        expect(page.document.getElementById('localRemoteControls').hidden).toBe(true);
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
        // The self-hosted option shares its description with the microphone engine.
        expect(page.controller.getProviderDescription('local')).toBe('speak_engine_self_hosted_desc');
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

    it('renders active local models summary and opens model manager', async () => {
        const statusPayload = {
            config: { backend: 'local', translation_model: 'hymt3-7b' },
            models: {
                models_dir: 'D:/models',
                asr: {
                    'qwen3-asr': {
                        display_name: 'Qwen3-ASR 1.7B',
                        ready: true,
                        model_path: 'D:/models/qwen3-asr-gguf',
                    },
                },
                translation: {
                    'hymt3-7b': {
                        engine: 'hymt3-7b',
                        display_name: 'Hy-MT3 7B (StreamRevise)',
                        ready: true,
                        model_path: 'D:/models/hymt3-7b/7b.gguf',
                        install_dir: 'D:/models/hymt3-7b',
                        downloadable: false,
                    },
                },
            },
            devices: [],
        };
        const fetch = vi.fn().mockResolvedValueOnce(response(statusPayload));
        const openLocalModelManager = vi.fn();
        const page = setup({
            fetch,
            actions: { openLocalModelManager },
        });
        page.controller.init();
        page.controller.setProvider('local');
        await expect(page.controller.refreshLocalInferenceStatus()).resolves.toBe(true);

        expect(page.document.getElementById('localAsrName').textContent).toBe('Qwen3-ASR 1.7B');
        expect(page.document.getElementById('localAsrStatus').textContent).toBe('local_model_ready');
        expect(page.document.getElementById('localTranslationName').textContent).toBe('Hy-MT3 7B (StreamRevise)');
        expect(page.document.getElementById('localTranslationStatus').textContent).toBe('local_model_ready');
        expect(page.controller.getDraft().localConfig.translation_model).toBe('hymt3-7b');

        // Manage models button opens the dedicated manager dialog.
        page.document.getElementById('localManageModelsButton').click();
        expect(openLocalModelManager).toHaveBeenCalledOnce();
        page.dom.window.close();
    });
});
