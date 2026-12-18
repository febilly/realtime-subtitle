const SettingsSave = require('../../static/js/settings-save');

function setup(overrides = {}) {
    const draft = {
        provider: 'soniox',
        region: 'us',
        mode: 'direct',
        apiKey: ' new-key ',
        ...overrides.draft,
    };
    const state = {
        envKeyPresent: { soniox: false, gemini: false },
        ...overrides.state,
    };
    let providerSettings = {
        providerOverride: null,
        sonioxRegion: 'eu',
        keys: { soniox: 'old-key' },
        ...overrides.providerSettings,
    };
    let serverSettings = {
        mode: 'direct',
        modeChosen: true,
        token: 'relay-token',
        ...overrides.serverSettings,
    };
    const runtime = {
        applyBundledCjkFontDraft: vi.fn(),
        writeProviderSettingsDraft: vi.fn(),
        applyRuntimeControlSettings: vi.fn().mockResolvedValue({ ok: true }),
        saveMicrophoneDeviceSelection: vi.fn().mockResolvedValue({ ok: true }),
        ...overrides.runtime,
    };
    const setupController = {
        directNeedsSetup: vi.fn(() => true),
        relayNeedsSetup: vi.fn(() => true),
        push: vi.fn().mockResolvedValue({ ok: true, data: {} }),
        ...overrides.setup,
    };
    const actionNames = [
        'setSaving', 'setError', 'refreshProviderFields', 'hideSettingsPanel',
        'openLogin', 'finishHotSettingsSave', 'clearSubtitleState', 'populateSettingsForm',
    ];
    const actions = Object.fromEntries(actionNames.map((name) => [name, vi.fn()]));
    Object.assign(actions, overrides.actions);
    const saveProviderSettings = vi.fn((value) => {
        providerSettings = { ...value, keys: { ...(value.keys || {}) } };
    });
    const saveServerSettings = vi.fn((value) => { serverSettings = { ...value }; });
    const ensureHostedVersionAllowed = overrides.ensureHostedVersionAllowed
        || vi.fn().mockResolvedValue(true);
    const controller = SettingsSave.create({
        runtime,
        setup: setupController,
        t: (key) => `t:${key}`,
        localizeBackendMessage: (message) => `localized:${message}`,
        getDraft: () => ({ ...draft }),
        getState: () => state,
        loadProviderSettings: () => ({
            ...providerSettings,
            keys: { ...(providerSettings.keys || {}) },
        }),
        saveProviderSettings,
        loadServerSettings: () => ({ ...serverSettings }),
        saveServerSettings,
        ensureHostedVersionAllowed,
        actions,
    });
    return {
        actions,
        controller,
        draft,
        ensureHostedVersionAllowed,
        getProviderSettings: () => providerSettings,
        getServerSettings: () => serverSettings,
        runtime,
        saveProviderSettings,
        saveServerSettings,
        setup: setupController,
        state,
    };
}

describe('SettingsSave direct mode', () => {
    it('persists remote location and endpoint with the provider settings', async () => {
        const localConfig = { backend: 'remote', server_url: 'ws://127.0.0.1:18775', remote_timeout_seconds: 60 };
        const confirmLocalProvider = vi.fn().mockResolvedValue({ ok: false });
        const page = setup({
            draft: { provider: 'local', apiKey: '', localConfig },
            actions: { confirmLocalProvider },
        });
        await page.controller.handleSubmit();
        expect(confirmLocalProvider).not.toHaveBeenCalled();
        expect(page.getProviderSettings().localConfig).toEqual(localConfig);
        expect(page.setup.push).toHaveBeenCalledWith('local', null, expect.objectContaining({ localConfig }));
    });
    it('aborts saving on-device local settings when local model confirmation is declined', async () => {
        const localConfig = { backend: 'local' };
        const confirmLocalProvider = vi.fn().mockResolvedValue({ ok: false });
        const page = setup({
            draft: { provider: 'local', apiKey: '', localConfig },
            actions: { confirmLocalProvider },
        });
        await expect(page.controller.handleSubmit()).resolves.toEqual({
            status: 'local_models_cancelled', mode: 'direct', provider: 'local',
        });
        expect(confirmLocalProvider).toHaveBeenCalledOnce();
        expect(page.saveProviderSettings).not.toHaveBeenCalled();
        expect(page.setup.push).not.toHaveBeenCalled();
        expect(page.actions.hideSettingsPanel).not.toHaveBeenCalled();
    });
    it('switches to remote server immediately when confirmLocalProvider returns a verified remote URL', async () => {
        const localConfig = { backend: 'local' };
        const confirmLocalProvider = vi.fn().mockResolvedValue({
            ok: true,
            skippedTranslation: false,
            remoteServerUrl: 'wss://colab.trycloudflare.com/s/tok',
            remoteStatus: { ready: true },
        });
        const applyRemoteServerSelection = vi.fn();
        const page = setup({
            draft: { provider: 'local', apiKey: '', localConfig },
            actions: { confirmLocalProvider, applyRemoteServerSelection },
        });
        await expect(page.controller.handleSubmit()).resolves.toEqual({
            status: 'saved', mode: 'direct', provider: 'local',
        });
        expect(applyRemoteServerSelection).toHaveBeenCalledWith({
            serverUrl: 'wss://colab.trycloudflare.com/s/tok',
            remoteStatus: { ready: true },
        });
        expect(page.getProviderSettings().localConfig).toMatchObject({
            backend: 'remote',
            server_url: 'wss://colab.trycloudflare.com/s/tok',
        });
        expect(page.setup.push).toHaveBeenCalledWith('local', null, expect.objectContaining({
            localConfig: expect.objectContaining({
                backend: 'remote',
                server_url: 'wss://colab.trycloudflare.com/s/tok',
            }),
        }));
    });
    it('starts the local provider without requiring an API key', async () => {
        const localConfig = {
            asr_device: 'vulkan:0', encoder_device: 'gpu', translation_device: 'cpu',
        };
        const page = setup({
            draft: { provider: 'local', apiKey: '', localConfig },
            providerSettings: { keys: {} },
        });

        await expect(page.controller.handleSubmit()).resolves.toEqual({
            status: 'saved', mode: 'direct', provider: 'local',
        });

        expect(page.setup.directNeedsSetup).not.toHaveBeenCalled();
        expect(page.setup.push).toHaveBeenCalledWith('local', null, {
            silent: false, mode: 'direct', localConfig,
        });
        expect(page.actions.hideSettingsPanel).toHaveBeenCalledOnce();
        expect(page.actions.clearSubtitleState).toHaveBeenCalledOnce();
    });

    it('persists a trimmed key and pushes the exact direct setup request', async () => {
        const page = setup();
        const event = { preventDefault: vi.fn() };

        await expect(page.controller.handleSubmit(event)).resolves.toEqual({
            status: 'saved', mode: 'direct', provider: 'soniox',
        });

        expect(event.preventDefault).toHaveBeenCalledOnce();
        expect(page.runtime.applyBundledCjkFontDraft).toHaveBeenCalledOnce();
        expect(page.runtime.writeProviderSettingsDraft).toHaveBeenCalledWith(
            expect.objectContaining({ providerOverride: 'soniox', sonioxRegion: 'us' }),
            'soniox',
        );
        expect(page.getServerSettings()).toMatchObject({ mode: 'direct', modeChosen: true });
        expect(page.getProviderSettings().keys.soniox).toBe('new-key');
        expect(page.setup.directNeedsSetup).toHaveBeenCalledWith({
            provider: 'soniox', region: 'us', model: null, apiKeyToPush: 'new-key', previousKey: 'old-key',
        });
        expect(page.setup.push).toHaveBeenCalledWith('soniox', 'new-key', {
            silent: false, region: 'us', model: null, mode: 'direct',
        });
        expect(page.actions.setSaving.mock.calls).toEqual([[true], [false]]);
        expect(page.actions.hideSettingsPanel).toHaveBeenCalledOnce();
        expect(page.actions.clearSubtitleState).toHaveBeenCalledOnce();
    });

    it('saves an older model pick and pushes it with the setup request', async () => {
        const page = setup({ draft: { model: 'stt-rt-v5', modelIsLatest: false } });

        await expect(page.controller.handleSubmit()).resolves.toMatchObject({ status: 'saved' });

        expect(page.getProviderSettings().models).toEqual({ soniox: 'stt-rt-v5' });
        expect(page.setup.directNeedsSetup).toHaveBeenCalledWith(expect.objectContaining({ model: 'stt-rt-v5' }));
        expect(page.setup.push).toHaveBeenCalledWith('soniox', 'new-key', expect.objectContaining({
            model: 'stt-rt-v5',
        }));
    });

    it('picking the newest model drops the saved pick so later versions are followed', async () => {
        const page = setup({
            draft: { model: 'stt-rt-v6', modelIsLatest: true },
            providerSettings: { keys: { soniox: 'old-key' }, models: { soniox: 'stt-rt-v5', gemini: 'old-gemini' } },
        });

        await expect(page.controller.handleSubmit()).resolves.toMatchObject({ status: 'saved' });

        expect(page.getProviderSettings().models).toEqual({ gemini: 'old-gemini' });
        expect(page.setup.push).toHaveBeenCalledWith('soniox', 'new-key', expect.objectContaining({
            model: 'stt-rt-v6',
        }));
    });

    it('rejects a missing direct key without persisting connection mode or provider settings', async () => {
        const page = setup({
            draft: { apiKey: '' },
            providerSettings: { keys: {} },
        });

        await expect(page.controller.handleSubmit()).resolves.toMatchObject({
            status: 'api_key_required', mode: 'direct',
        });

        expect(page.saveServerSettings).not.toHaveBeenCalled();
        expect(page.runtime.applyRuntimeControlSettings).toHaveBeenCalledOnce();
        expect(page.saveProviderSettings).not.toHaveBeenCalled();
        expect(page.runtime.saveMicrophoneDeviceSelection).not.toHaveBeenCalled();
        expect(page.setup.push).not.toHaveBeenCalled();
        expect(page.actions.setError).toHaveBeenCalledWith('t:api_key_required');
    });

    it('clears an override and hot-saves when an env key remains available', async () => {
        const page = setup({
            draft: { apiKey: '' },
            state: { envKeyPresent: { soniox: true, gemini: false } },
            setup: { directNeedsSetup: vi.fn(() => false) },
        });

        await expect(page.controller.handleSubmit()).resolves.toMatchObject({ status: 'hot_saved' });

        expect(page.getProviderSettings().keys).not.toHaveProperty('soniox');
        expect(page.setup.directNeedsSetup).toHaveBeenCalledWith({
            provider: 'soniox', region: 'us', model: null, apiKeyToPush: null, previousKey: 'old-key',
        });
        expect(page.setup.push).not.toHaveBeenCalled();
        expect(page.actions.finishHotSettingsSave).toHaveBeenCalledOnce();
    });

    it('stops after runtime failure without saving server or provider settings', async () => {
        const page = setup({
            runtime: {
                applyRuntimeControlSettings: vi.fn().mockResolvedValue({ ok: false, message: 'runtime bad' }),
            },
        });

        await expect(page.controller.handleSubmit()).resolves.toMatchObject({ status: 'runtime_error' });

        expect(page.saveServerSettings).not.toHaveBeenCalled();
        expect(page.saveProviderSettings).not.toHaveBeenCalled();
        expect(page.runtime.saveMicrophoneDeviceSelection).not.toHaveBeenCalled();
        expect(page.actions.setError).toHaveBeenCalledWith('runtime bad');
    });

    it('does not persist provider settings when microphone save fails', async () => {
        const page = setup({
            runtime: {
                saveMicrophoneDeviceSelection: vi.fn().mockResolvedValue({ ok: false, message: 'mic bad' }),
            },
        });

        await expect(page.controller.handleSubmit()).resolves.toMatchObject({
            status: 'microphone_error', mode: 'direct',
        });

        expect(page.saveServerSettings).not.toHaveBeenCalled();
        expect(page.saveProviderSettings).not.toHaveBeenCalled();
        expect(page.setup.push).not.toHaveBeenCalled();
        expect(page.actions.setSaving.mock.calls).toEqual([[true], [false]]);
        expect(page.actions.setError).toHaveBeenLastCalledWith('mic bad');
    });

    it('localizes setup failures and leaves the panel open', async () => {
        const page = setup({
            setup: { push: vi.fn().mockResolvedValue({ ok: false, data: { message: 'bad key' } }) },
        });

        await expect(page.controller.handleSubmit()).resolves.toMatchObject({ status: 'setup_error' });

        expect(page.actions.setError).toHaveBeenLastCalledWith('localized:bad key');
        expect(page.actions.hideSettingsPanel).not.toHaveBeenCalled();
        expect(page.actions.clearSubtitleState).not.toHaveBeenCalled();
    });

    it('repopulates the panel when direct setup still reports setup_required', async () => {
        const page = setup({
            setup: {
                push: vi.fn().mockResolvedValue({ ok: true, data: { setup_required: true } }),
            },
        });

        await expect(page.controller.handleSubmit()).resolves.toMatchObject({ status: 'setup_required' });

        expect(page.actions.setError).toHaveBeenLastCalledWith('t:setup_required_hint');
        expect(page.actions.populateSettingsForm).toHaveBeenCalledOnce();
        expect(page.actions.hideSettingsPanel).not.toHaveBeenCalled();
    });
});

describe('SettingsSave relay mode', () => {
    it('honors the version gate before saving server or runtime settings', async () => {
        const ensureHostedVersionAllowed = vi.fn().mockResolvedValue(false);
        const page = setup({
            draft: { mode: 'relay' },
            ensureHostedVersionAllowed,
        });

        await expect(page.controller.handleSubmit()).resolves.toMatchObject({ status: 'version_blocked' });

        expect(ensureHostedVersionAllowed).toHaveBeenCalledWith({ candidateMode: 'relay' });
        expect(page.actions.refreshProviderFields).toHaveBeenCalledWith('soniox');
        expect(page.saveServerSettings).not.toHaveBeenCalled();
        expect(page.runtime.applyRuntimeControlSettings).not.toHaveBeenCalled();
    });

    it('saves provider drafts and opens normal login when no token exists', async () => {
        const page = setup({
            draft: { mode: 'relay' },
            serverSettings: { token: '' },
        });

        await expect(page.controller.handleSubmit()).resolves.toMatchObject({ status: 'login_required' });

        expect(page.saveProviderSettings).toHaveBeenCalledOnce();
        expect(page.runtime.saveMicrophoneDeviceSelection).not.toHaveBeenCalled();
        expect(page.setup.push).not.toHaveBeenCalled();
        expect(page.actions.hideSettingsPanel).toHaveBeenCalledOnce();
        expect(page.actions.openLogin).toHaveBeenCalledWith({ forced: false });
    });

    it('does not persist relay provider settings when microphone save fails', async () => {
        const page = setup({
            draft: { mode: 'relay' },
            runtime: {
                saveMicrophoneDeviceSelection: vi.fn().mockResolvedValue({ ok: false }),
            },
        });

        await expect(page.controller.handleSubmit()).resolves.toMatchObject({
            status: 'microphone_error', mode: 'relay',
        });

        expect(page.saveProviderSettings).not.toHaveBeenCalled();
        expect(page.actions.setError).toHaveBeenLastCalledWith('t:validation_error');
        expect(page.setup.push).not.toHaveBeenCalled();
    });

    it('hot-saves an already synchronized relay session', async () => {
        const page = setup({
            draft: { mode: 'relay' },
            setup: { relayNeedsSetup: vi.fn(() => false) },
        });

        await expect(page.controller.handleSubmit()).resolves.toMatchObject({ status: 'hot_saved' });

        expect(page.saveProviderSettings).toHaveBeenCalledOnce();
        expect(page.setup.push).not.toHaveBeenCalled();
        expect(page.actions.finishHotSettingsSave).toHaveBeenCalledOnce();
    });

    it('pushes relay token and region without a provider API key', async () => {
        const page = setup({ draft: { mode: 'relay', provider: 'gemini', region: null } });

        await expect(page.controller.handleSubmit()).resolves.toMatchObject({
            status: 'saved', mode: 'relay', provider: 'gemini',
        });

        expect(page.setup.relayNeedsSetup).toHaveBeenCalledWith({
            provider: 'gemini', token: 'relay-token', model: null,
        });
        expect(page.setup.push).toHaveBeenCalledWith('gemini', null, {
            silent: false, mode: 'relay', token: 'relay-token', region: null, model: null,
        });
        expect(page.actions.hideSettingsPanel).toHaveBeenCalledOnce();
        expect(page.actions.clearSubtitleState).toHaveBeenCalledOnce();
    });

    it('localizes relay setup failures without clearing subtitles', async () => {
        const page = setup({
            draft: { mode: 'relay' },
            setup: { push: vi.fn().mockResolvedValue({ ok: false, data: {} }) },
        });

        await expect(page.controller.handleSubmit()).resolves.toMatchObject({ status: 'setup_error' });

        expect(page.actions.setError).toHaveBeenLastCalledWith('localized:t:validation_api_key');
        expect(page.actions.hideSettingsPanel).not.toHaveBeenCalled();
        expect(page.actions.clearSubtitleState).not.toHaveBeenCalled();
    });

    it('forces login when relay setup still requires authentication', async () => {
        const page = setup({
            draft: { mode: 'relay' },
            setup: {
                push: vi.fn().mockResolvedValue({ ok: true, data: { setup_required: true } }),
            },
        });

        await expect(page.controller.handleSubmit()).resolves.toMatchObject({
            status: 'login_required', forced: true,
        });

        expect(page.actions.hideSettingsPanel).toHaveBeenCalledOnce();
        expect(page.actions.openLogin).toHaveBeenCalledWith({ forced: true });
        expect(page.actions.clearSubtitleState).not.toHaveBeenCalled();
    });
});
