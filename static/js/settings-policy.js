(function (root) {
    'use strict';

    const SONIOX_REGIONS = Object.freeze(['us', 'eu', 'jp']);
    // Providers whose recognition model the user can pick.
    const MODEL_PROVIDERS = Object.freeze(['soniox', 'gemini']);

    function providerModelInfo(providerModels, provider) {
        const info = providerModels && typeof providerModels === 'object'
            ? providerModels[provider]
            : null;
        return info && typeof info === 'object' ? info : null;
    }

    function providerModelOptions(providerModels, provider) {
        const info = providerModelInfo(providerModels, provider);
        return info && Array.isArray(info.options)
            ? info.options.filter((option) => option && typeof option.id === 'string' && option.id)
            : [];
    }

    function backendProviderModel(providerModels, provider) {
        const info = providerModelInfo(providerModels, provider);
        return info && typeof info.current === 'string' ? info.current : null;
    }

    // The model saved for `provider`, if the user picked one and the backend
    // still offers it. No saved pick means "follow the newest model".
    function savedProviderModel(providerSettings, provider, providerModels = null) {
        const models = providerSettings && providerSettings.models;
        const saved = models && typeof models === 'object' ? models[provider] : null;
        if (typeof saved !== 'string' || !saved) return null;
        if (providerModels) {
            const options = providerModelOptions(providerModels, provider);
            if (options.length && !options.some((option) => option.id === saved)) return null;
        }
        return saved;
    }

    function latestProviderModel(providerModels, provider) {
        const options = providerModelOptions(providerModels, provider);
        const latest = options.find((option) => option.latest) || options[0];
        return latest ? latest.id : null;
    }

    function defaultProviderModel(providerModels, provider) {
        const info = providerModelInfo(providerModels, provider);
        const options = providerModelOptions(providerModels, provider);
        if (info && typeof info.default === 'string' && info.default) {
            if (!options.length || options.some((option) => option.id === info.default)) {
                return info.default;
            }
        }
        const flagged = options.find((option) => option.default);
        if (flagged) return flagged.id;
        return latestProviderModel(providerModels, provider);
    }

    function formatModelSunsetDate(isoDate, lang = 'en') {
        const text = String(isoDate || '').trim();
        const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(text);
        if (!match) return text;
        const year = Number(match[1]);
        const month = Number(match[2]);
        const day = Number(match[3]);
        const normalizedLang = String(lang || 'en').toLowerCase();
        if (normalizedLang.startsWith('zh') || normalizedLang.startsWith('ja')) {
            return `${year}年${month}月${day}日`;
        }
        try {
            const dt = new Date(Date.UTC(year, month - 1, day));
            return new Intl.DateTimeFormat(lang || 'en', {
                year: 'numeric',
                month: 'long',
                day: 'numeric',
                timeZone: 'UTC',
            }).format(dt);
        } catch (_) {
            return text;
        }
    }

    function formatProviderModelLabel(option, { t = null, lang = 'en' } = {}) {
        if (!option || typeof option !== 'object') return '';
        const base = option.label || option.id || '';
        const translate = typeof t === 'function' ? t : null;
        if (option.sunset_date) {
            const formattedDate = formatModelSunsetDate(option.sunset_date, lang);
            return translate
                ? translate('provider_model_sunset', { model: base, date: formattedDate })
                : `${base} (${formattedDate})`;
        }
        if (option.latest) {
            return translate
                ? translate('provider_model_latest', { model: base })
                : `${base} (latest)`;
        }
        return base;
    }

    function hasExplicitConnectionMode(settings) {
        if (!settings || typeof settings !== 'object') {
            return false;
        }
        if (settings.modeChosen === true) {
            return true;
        }
        // Preserve the legacy migration rules from app.js: direct mode was an
        // explicit choice even before modeChosen existed, as was a logged-in
        // relay mode with a saved token.
        if (settings.mode === 'direct') {
            return true;
        }
        return settings.mode === 'relay' && !!settings.token;
    }

    function resolveConnectionMode({ relayAvailable, serverSettings } = {}) {
        if (!relayAvailable) {
            return 'direct';
        }
        const settings = serverSettings || {};
        if (
            (settings.mode === 'relay' || settings.mode === 'direct')
            && hasExplicitConnectionMode(settings)
        ) {
            return settings.mode;
        }
        return null;
    }

    function normalizeSonioxRegion(region, supportedRegions = SONIOX_REGIONS) {
        const normalized = String(region || '').trim().toLowerCase();
        return supportedRegions.includes(normalized) ? normalized : 'us';
    }

    function buildSetupBody(provider, apiKey, {
        region = null,
        mode = null,
        token = null,
        sleepOnSilence = null,
        localConfig = null,
        model = null,
    } = {}) {
        const body = { provider };
        if (mode) {
            body.mode = mode;
        }
        if (mode === 'relay') {
            if (token) {
                body.token = token;
            }
        } else if (apiKey) {
            body.api_key = apiKey;
        }
        if (provider === 'soniox' && region) {
            body.soniox_region = region;
        }
        if (model && MODEL_PROVIDERS.includes(provider)) {
            body.model = model;
        }
        if (provider === 'local' && localConfig && typeof localConfig === 'object') {
            body.local_config = localConfig;
        }
        if (typeof sleepOnSilence === 'boolean') {
            body.sleep_on_silence = sleepOnSilence;
        }
        return body;
    }

    function directSettingsNeedSetup({
        provider,
        region,
        apiKeyToPush,
        previousKey,
        translationProvider,
        backendMode,
        backendSonioxCustomUrl,
        backendSonioxRegion,
        backendKeySource,
        setupRequired,
        model = null,
        providerModels = null,
    } = {}) {
        const desiredKeySource = apiKeyToPush ? 'localstorage' : 'env';
        const keyChanged = String(previousKey || '') !== String(apiKeyToPush || '');
        const providerMismatch = provider !== translationProvider;
        const modeMismatch = backendMode !== 'direct';
        const regionMismatch = !backendSonioxCustomUrl
            && provider === 'soniox'
            && region
            && normalizeSonioxRegion(region) !== backendSonioxRegion;
        const keySourceMismatch = backendKeySource !== desiredKeySource;
        const modelMismatch = !!model && model !== backendProviderModel(providerModels, provider);

        return !!(
            setupRequired
            || providerMismatch
            || modeMismatch
            || regionMismatch
            || keyChanged
            || keySourceMismatch
            || modelMismatch
        );
    }

    function relaySettingsNeedSetup({
        provider,
        token,
        translationProvider,
        backendMode,
        backendLoggedIn,
        setupRequired,
        model = null,
        providerModels = null,
    } = {}) {
        const providerMismatch = provider !== translationProvider;
        const modeMismatch = backendMode !== 'relay';
        const needsLoginPush = !!token && !backendLoggedIn;
        const modelMismatch = !!model && model !== backendProviderModel(providerModels, provider);

        return !!(setupRequired || providerMismatch || modeMismatch || needsLoginPush || modelMismatch);
    }

    // Return the exact pushSetup invocation needed by syncProviderFromStorage,
    // or null when the current backend already matches persisted preferences.
    function buildProviderSyncPlan({
        lockManualControls,
        providerSettings,
        translationProvider,
        backendSonioxCustomUrl,
        backendSonioxRegion,
        connectionMode,
        serverSettings,
        backendMode,
        backendLoggedIn,
        backendKeySource,
        pushedOverrideBootId,
        backendBootId,
        providerModels = null,
    } = {}) {
        if (lockManualControls) {
            return null;
        }

        const settings = providerSettings || {};
        const desiredProvider = settings.providerOverride || translationProvider || 'soniox';
        const desiredRegion = backendSonioxCustomUrl
            ? null
            : normalizeSonioxRegion(settings.sonioxRegion || backendSonioxRegion || 'us');
        const providerMismatch = settings.providerOverride
            && desiredProvider !== translationProvider;
        const desiredModel = savedProviderModel(settings, desiredProvider, providerModels);
        const modelMismatch = !!desiredModel
            && desiredModel !== backendProviderModel(providerModels, desiredProvider);

        if (connectionMode === 'relay') {
            const server = serverSettings || {};
            const token = server.token || '';
            if (!token) {
                return null;
            }
            const modeMismatch = backendMode !== 'relay';
            const needTokenPush = token && !backendLoggedIn;
            const needLocalPush = desiredProvider === 'local' && settings.localConfig;
            if (!providerMismatch && !modeMismatch && !needTokenPush && !needLocalPush && !modelMismatch) {
                return null;
            }
            if (pushedOverrideBootId === backendBootId) {
                return null;
            }
            return {
                provider: desiredProvider,
                apiKey: null,
                options: {
                    silent: true,
                    mode: 'relay',
                    token,
                    region: desiredRegion,
                    ...(desiredModel ? { model: desiredModel } : {}),
                    ...(needLocalPush ? { localConfig: settings.localConfig } : {}),
                },
            };
        }

        if (connectionMode === 'direct') {
            const overrideKey = settings.keys && settings.keys[desiredProvider];
            const needKeyPush = overrideKey && backendKeySource !== 'localstorage';
            const regionMismatch = !backendSonioxCustomUrl
                && desiredProvider === 'soniox'
                && settings.sonioxRegion
                && desiredRegion !== backendSonioxRegion;
            const modeMismatch = backendMode !== 'direct';
            const needLocalPush = desiredProvider === 'local' && settings.localConfig;
            if (!providerMismatch && !needKeyPush && !regionMismatch && !modeMismatch && !needLocalPush
                && !modelMismatch) {
                return null;
            }
            if (pushedOverrideBootId === backendBootId) {
                return null;
            }
            return {
                provider: desiredProvider,
                apiKey: overrideKey || null,
                options: {
                    silent: true,
                    mode: 'direct',
                    region: desiredRegion,
                    ...(desiredModel ? { model: desiredModel } : {}),
                    ...(desiredProvider === 'local' && settings.localConfig
                        ? { localConfig: settings.localConfig } : {}),
                },
            };
        }

        return null;
    }

    function resolveForceOpenAction({
        lockManualControls,
        connectionMode,
        serverSettings,
        setupRequired,
    } = {}) {
        if (lockManualControls) {
            return null;
        }
        if (connectionMode === 'relay') {
            const hasToken = !!(serverSettings && serverSettings.token);
            return (!hasToken || setupRequired) ? 'login' : null;
        }
        if (connectionMode === 'direct' && setupRequired) {
            return 'settings';
        }
        return null;
    }

    function shouldPreopenHostedLogin({
        lockManualControls,
        relayAvailable,
        relayServerUrl,
        serverSettings,
    } = {}) {
        if (lockManualControls || !relayAvailable || !relayServerUrl) {
            return false;
        }
        const server = serverSettings || {};
        if (server.token) {
            return false;
        }
        if (server.mode === 'direct' && hasExplicitConnectionMode(server)) {
            return false;
        }
        return server.mode === 'relay' || !hasExplicitConnectionMode(server);
    }

    const api = {
        SONIOX_REGIONS,
        MODEL_PROVIDERS,
        providerModelOptions,
        backendProviderModel,
        savedProviderModel,
        latestProviderModel,
        defaultProviderModel,
        formatModelSunsetDate,
        formatProviderModelLabel,
        hasExplicitConnectionMode,
        resolveConnectionMode,
        normalizeSonioxRegion,
        buildSetupBody,
        directSettingsNeedSetup,
        relaySettingsNeedSetup,
        buildProviderSyncPlan,
        resolveForceOpenAction,
        shouldPreopenHostedLogin,
    };

    root.SettingsPolicy = api;
    if (typeof module !== 'undefined') module.exports = api;
})(typeof window !== 'undefined' ? window : globalThis);
