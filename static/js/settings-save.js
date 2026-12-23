(function (root) {
    'use strict';

    function create(options = {}) {
        const runtime = options.runtime;
        const setup = options.setup;
        if (!runtime) throw new TypeError('SettingsSave.create requires SettingsRuntime');
        if (!setup) throw new TypeError('SettingsSave.create requires SettingsSetup');
        const t = typeof options.t === 'function' ? options.t : (key) => key;
        const localizeBackendMessage = typeof options.localizeBackendMessage === 'function'
            ? options.localizeBackendMessage
            : (message) => String(message || '');
        const getDraft = typeof options.getDraft === 'function' ? options.getDraft : () => ({});
        const getState = typeof options.getState === 'function' ? options.getState : () => ({});
        const loadProviderSettings = options.loadProviderSettings || (() => ({}));
        const saveProviderSettings = options.saveProviderSettings || (() => {});
        const loadServerSettings = options.loadServerSettings || (() => ({}));
        const saveServerSettings = options.saveServerSettings || (() => {});
        const ensureHostedVersionAllowed = options.ensureHostedVersionAllowed || (async () => true);
        const actions = options.actions || {};

        function state() {
            const value = getState();
            return value && typeof value === 'object' ? value : {};
        }

        function call(name, ...args) {
            return typeof actions[name] === 'function' ? actions[name](...args) : undefined;
        }

        function setSaving(saving) {
            call('setSaving', !!saving);
        }

        function setError(message) {
            call('setError', message || '');
        }

        async function handleSubmit(event) {
            if (event) event.preventDefault();
            runtime.applyBundledCjkFontDraft();
            const draft = getDraft() || {};
            const provider = draft.provider || 'soniox';
            const region = draft.region || null;
            const mode = draft.mode === 'relay' ? 'relay' : 'direct';
            const settings = loadProviderSettings();
            const previousProviderKey = settings.keys && settings.keys[provider]
                ? String(settings.keys[provider])
                : '';
            settings.providerOverride = provider;
            if (provider === 'local' && draft.localConfig) {
                settings.localConfig = { ...(settings.localConfig || {}), ...draft.localConfig };
            }
            if (region) settings.sonioxRegion = region;
            // Picking the newest model saves nothing, so the user keeps
            // following the newest one when a later version adds another.
            const model = draft.model || null;
            if (model) {
                const models = { ...(settings.models || {}) };
                if (draft.modelIsLatest) delete models[provider];
                else models[provider] = model;
                settings.models = models;
            }
            settings.keys = settings.keys || {};
            runtime.writeProviderSettingsDraft(settings, provider);

            if (mode === 'relay') {
                const allowed = await ensureHostedVersionAllowed({ candidateMode: 'relay' });
                if (!allowed) {
                    call('refreshProviderFields', provider);
                    return { status: 'version_blocked', mode, provider };
                }
            }

            let effectiveLocalConfig = draft.localConfig ? { ...draft.localConfig } : null;
            const localBackend = String(
                (effectiveLocalConfig && effectiveLocalConfig.backend)
                || (settings.localConfig && settings.localConfig.backend)
                || 'local',
            ).toLowerCase();
            if (provider === 'local' && localBackend !== 'remote'
                && typeof actions.confirmLocalProvider === 'function') {
                const confirmResult = await actions.confirmLocalProvider();
                if (!confirmResult || !confirmResult.ok) {
                    return { status: 'local_models_cancelled', mode, provider };
                }
                if (confirmResult.remoteServerUrl) {
                    effectiveLocalConfig = {
                        ...(effectiveLocalConfig || {}),
                        backend: 'remote',
                        server_url: confirmResult.remoteServerUrl,
                    };
                    settings.localConfig = {
                        ...(settings.localConfig || {}),
                        ...effectiveLocalConfig,
                    };
                    call('applyRemoteServerSelection', {
                        serverUrl: confirmResult.remoteServerUrl,
                        remoteStatus: confirmResult.remoteStatus || null,
                    });
                } else {
                    call('refreshLocalInferenceStatus');
                }
            }

            const server = loadServerSettings();
            server.mode = mode;
            server.modeChosen = true;

            const runtimeResult = await runtime.applyRuntimeControlSettings();
            if (!runtimeResult.ok) {
                setError(runtimeResult.message || t('backend_segment_mode_disabled'));
                return { status: 'runtime_error', mode, provider };
            }

            if (mode === 'relay') {
                return saveRelay({
                    provider, region, model, settings, server, localConfig: effectiveLocalConfig,
                });
            }
            return saveDirect({
                provider,
                region,
                model,
                settings,
                server,
                previousProviderKey,
                apiKey: String(draft.apiKey || '').trim(),
                localConfig: effectiveLocalConfig,
            });
        }

        async function saveRelay({ provider, region, model = null, settings, server, localConfig = null }) {
            if (!server.token) {
                saveServerSettings(server);
                saveProviderSettings(settings);
                call('hideSettingsPanel');
                call('openLogin', { forced: false });
                return { status: 'login_required', mode: 'relay', provider };
            }

            setSaving(true);
            setError('');
            const microphoneResult = await runtime.saveMicrophoneDeviceSelection();
            if (!microphoneResult.ok) {
                setSaving(false);
                setError(microphoneResult.message || t('validation_error'));
                return { status: 'microphone_error', mode: 'relay', provider };
            }

            // Local settings (backend, devices) apply only through a setup push.
            if (provider !== 'local' && !setup.relayNeedsSetup({ provider, token: server.token, model })) {
                saveServerSettings(server);
                saveProviderSettings(settings);
                setSaving(false);
                call('finishHotSettingsSave');
                return { status: 'hot_saved', mode: 'relay', provider };
            }

            const result = await setup.push(provider, null, {
                silent: false,
                mode: 'relay',
                token: server.token,
                region,
                model,
                ...(provider === 'local' && localConfig ? { localConfig } : {}),
            });
            setSaving(false);
            if (!result.ok) {
                const message = result.data && result.data.message;
                const fallbackKey = provider === 'local' ? 'local_model_missing' : 'validation_api_key';
                setError(localizeBackendMessage(message || t(fallbackKey)));
                return { status: 'setup_error', mode: 'relay', provider };
            }
            if (result.data && result.data.setup_required) {
                call('hideSettingsPanel');
                call('openLogin', { forced: true });
                return { status: 'login_required', mode: 'relay', provider, forced: true };
            }
            saveServerSettings(server);
            saveProviderSettings(settings);
            call('hideSettingsPanel');
            call('clearSubtitleState');
            return { status: 'saved', mode: 'relay', provider };
        }

        async function saveDirect({
            provider,
            region,
            model = null,
            settings,
            server = null,
            previousProviderKey,
            apiKey,
            localConfig,
        }) {
            const apiKeyToPush = apiKey || null;
            const hasOverride = !!apiKeyToPush;
            const envKeyPresent = state().envKeyPresent || {};
            if (provider !== 'local' && !hasOverride && !envKeyPresent[provider]) {
                setError(t('api_key_required'));
                return { status: 'api_key_required', mode: 'direct', provider };
            }

            const commitDirectSettings = () => {
                if (apiKey) {
                    settings.keys[provider] = apiKey;
                } else {
                    delete settings.keys[provider];
                }
                if (server) saveServerSettings(server);
                saveProviderSettings(settings);
            };

            setSaving(true);
            setError('');
            const microphoneResult = await runtime.saveMicrophoneDeviceSelection();
            if (!microphoneResult.ok) {
                setSaving(false);
                setError(microphoneResult.message || t('validation_error'));
                return { status: 'microphone_error', mode: 'direct', provider };
            }

            if (provider === 'local') {
                const result = await setup.push('local', null, {
                    silent: false,
                    mode: 'direct',
                    localConfig,
                });
                setSaving(false);
                if (!result.ok) {
                    const message = result.data && result.data.message;
                    setError(localizeBackendMessage(message || t('local_model_missing')));
                    return { status: 'setup_error', mode: 'direct', provider };
                }
                commitDirectSettings();
                call('hideSettingsPanel');
                call('clearSubtitleState');
                return { status: 'saved', mode: 'direct', provider };
            }
            if (!setup.directNeedsSetup({
                provider,
                region,
                model,
                apiKeyToPush,
                previousKey: previousProviderKey,
            })) {
                commitDirectSettings();
                setSaving(false);
                call('finishHotSettingsSave');
                return { status: 'hot_saved', mode: 'direct', provider };
            }

            const result = await setup.push(provider, apiKeyToPush, {
                silent: false,
                region,
                model,
                mode: 'direct',
            });
            setSaving(false);
            if (!result.ok) {
                const message = result.data && result.data.message;
                setError(localizeBackendMessage(message || t('validation_api_key')));
                return { status: 'setup_error', mode: 'direct', provider };
            }
            if (result.data && result.data.setup_required) {
                setError(t('setup_required_hint'));
                call('populateSettingsForm');
                return { status: 'setup_required', mode: 'direct', provider };
            }
            commitDirectSettings();
            call('hideSettingsPanel');
            call('clearSubtitleState');
            return { status: 'saved', mode: 'direct', provider };
        }

        return {
            handleSubmit,
            saveDirect,
            saveRelay,
        };
    }

    const api = { create };
    root.SettingsSave = api;
    if (typeof module !== 'undefined') module.exports = api;
})(typeof window !== 'undefined' ? window : globalThis);
