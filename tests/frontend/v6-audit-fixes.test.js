const { JSDOM } = require('jsdom');
const HostedLogin = require('../../static/js/hosted-login');
const Hosted = require('../../static/js/hosted');
const HostedBalance = require('../../static/js/hosted-balance');
const TierPolicy = require('../../static/js/tier-policy');
const FeaturePacks = require('../../static/js/feature-packs');
const OwnKeyDialog = require('../../static/js/own-key-dialog');
const SettingsPolicy = require('../../static/js/settings-policy');
const SettingsSave = require('../../static/js/settings-save');
const SettingsPanel = require('../../static/js/settings-panel');
const AppShellController = require('../../static/js/app-shell-controller');
const {
    createPageHarness,
    defaultFetchResponse,
} = require('./helpers/page-harness');

function makeJsonResponse(data, { ok = true, status = 200 } = {}) {
    return { ok, status, json: vi.fn().mockResolvedValue(data) };
}

describe('v6 audit fixes — Group 1: HostedLogin', () => {
    function createLoginHarness(overrides = {}) {
        const dom = new JSDOM(`<!doctype html><body>
            <div id="loginOverlay" hidden></div><section id="loginPanel" hidden>
                <h2 id="loginTitle"></h2><span id="loginServerHint"></span><span id="loginCodeHint"></span>
                <div id="loginStepInput"><label id="loginUserInputLabel"></label></div>
                <div id="loginStepMethod"></div><div id="loginStepChallenge"></div>
                <form id="loginForm"><input id="loginUserInput"><button id="loginPrimaryButton"></button></form>
                <button id="loginModeBackButton"></button><button id="loginBackButton"></button>
                <button id="loginPasteButton"></button><button id="loginCodeLink"></button>
                <button id="loginManualToggle"></button><div id="loginManualField" hidden></div>
                <div id="loginWaitingHint" hidden></div><div id="loginError"></div>
                <button id="loginCloseButton"></button>
                <section id="loginBonusSection"><span id="loginThresholdHint"></span></section>
            </section>
        </body>`, { url: 'http://localhost:8000/' });
        const doc = dom.window.document;
        dom.window.open = vi.fn();
        dom.window.I18N = { lang: overrides.lang || 'en' };
        let timerId = 1;
        const timers = new Map();
        const setTimeoutFn = vi.fn((cb, ms) => {
            const id = timerId++;
            timers.set(id, { cb, ms });
            return id;
        });
        const clearTimeoutFn = vi.fn((id) => timers.delete(id));
        const actions = {
            showToast: vi.fn(),
            updateBalanceBarVisibility: vi.fn(),
            fetchBalance: vi.fn(),
            clearSubtitleState: vi.fn(),
            setTranslationModeSynced: vi.fn(),
            pushSetup: vi.fn().mockResolvedValue({ ok: true }),
            maybeShowFeaturePacksPicker: vi.fn().mockResolvedValue(false),
            maybeShowV6MigrationCard: vi.fn().mockResolvedValue(false),
            ...overrides.actions,
        };
        const controller = HostedLogin.create({
            document: doc,
            window: dom.window,
            fetch: overrides.fetch || vi.fn().mockResolvedValue(makeJsonResponse({ state: 'state-1' })),
            t: (key) => key,
            getRuntimeState: () => ({
                lockManualControls: false,
                relayAvailable: true,
                relayServerUrl: 'https://relay.example',
                translationProvider: 'soniox',
            }),
            loadServerSettings: () => ({}),
            saveServerSettings: vi.fn(),
            loadProviderSettings: () => overrides.providerSettings || {},
            setTimeout: setTimeoutFn,
            clearTimeout: clearTimeoutFn,
            actions,
            elements: {
                overlay: doc.getElementById('loginOverlay'),
                panel: doc.getElementById('loginPanel'),
                form: doc.getElementById('loginForm'),
                closeButton: doc.getElementById('loginCloseButton'),
                userInput: doc.getElementById('loginUserInput'),
                primaryButton: doc.getElementById('loginPrimaryButton'),
                modeBackButton: doc.getElementById('loginModeBackButton'),
                backButton: doc.getElementById('loginBackButton'),
                pasteButton: doc.getElementById('loginPasteButton'),
                codeLink: doc.getElementById('loginCodeLink'),
                errorElement: doc.getElementById('loginError'),
                manualToggle: doc.getElementById('loginManualToggle'),
            },
        });
        return { dom, doc, controller, actions, timers, clearTimeoutFn };
    }

    it('clears waitingForBrowser and stops polling when setManualShown(true) is called', async () => {
        const page = createLoginHarness();
        try {
            page.controller.open();
            await page.controller.startHostedLogin();
            expect(page.controller.getDebugState().waitingForBrowser).toBe(true);
            expect(page.controller.getDebugState().pollState).toBe('state-1');

            page.controller.setManualShown(true);
            expect(page.controller.getDebugState().waitingForBrowser).toBe(false);
            expect(page.controller.getDebugState().pollState).toBeNull();
            expect(page.clearTimeoutFn).toHaveBeenCalled();

            page.doc.getElementById('loginUserInput').value = 'MANUAL-CODE-123';
            page.controller.updateSubmitState();
            expect(page.doc.getElementById('loginPrimaryButton').disabled).toBe(false);
        } finally {
            page.dom.window.close();
        }
    });

    it('provides localized VRChat trust rank labels for ru, es, pt, and ko', () => {
        const ranks = ['visitor', 'new_user', 'user', 'known_user', 'trusted_user'];
        const enDefaults = {
            visitor: 'Visitor',
            new_user: 'New User',
            user: 'User',
            known_user: 'Known User',
            trusted_user: 'Trusted User',
        };
        for (const lang of ['ru', 'es', 'pt', 'ko']) {
            const page = createLoginHarness({ lang });
            try {
                for (const rank of ranks) {
                    const label = page.controller.rankLabel(rank);
                    expect(label).toBeTruthy();
                    expect(label).not.toBe(enDefaults[rank]);
                }
            } finally {
                page.dom.window.close();
            }
        }
    });

    it('forwards settings.sonioxRegion to pushSetup and calls maybeShowV6MigrationCard on login success', async () => {
        const page = createLoginHarness({
            providerSettings: { providerOverride: 'soniox', sonioxRegion: 'jp' },
        });
        try {
            await page.controller.onLoginSuccess({
                api_key: 'relay-key-1',
                display_name: 'Tester',
                trust_rank: 'user',
            });
            expect(page.actions.pushSetup).toHaveBeenCalledWith('soniox', null, expect.objectContaining({
                silent: true,
                mode: 'relay',
                token: 'relay-key-1',
                region: 'jp',
            }));
            expect(page.actions.maybeShowV6MigrationCard).toHaveBeenCalledOnce();
        } finally {
            page.dom.window.close();
        }
    });
});

describe('v6 audit fixes — Group 2: BYOK/Hosted save order, env key, and remote inference', () => {
    it('SettingsSave does not persist server mode or provider keys when validation or /setup fails', async () => {
        let providerSettings = { providerOverride: 'soniox', keys: { soniox: 'old-key' } };
        let serverSettings = { mode: 'relay', modeChosen: true, token: 'tok' };
        const saveProviderSettings = vi.fn((val) => { providerSettings = val; });
        const saveServerSettings = vi.fn((val) => { serverSettings = val; });

        // Case 1: missing direct API key
        const controllerMissing = SettingsSave.create({
            runtime: {
                applyBundledCjkFontDraft: vi.fn(),
                writeProviderSettingsDraft: vi.fn(),
                applyRuntimeControlSettings: vi.fn().mockResolvedValue({ ok: true }),
                saveMicrophoneDeviceSelection: vi.fn().mockResolvedValue({ ok: true }),
            },
            setup: {
                directNeedsSetup: vi.fn(() => true),
                relayNeedsSetup: vi.fn(() => true),
                push: vi.fn().mockResolvedValue({ ok: true, data: {} }),
            },
            getDraft: () => ({ provider: 'soniox', region: 'us', mode: 'direct', apiKey: '' }),
            getState: () => ({ envKeyPresent: { soniox: false, gemini: false } }),
            loadProviderSettings: () => ({ ...providerSettings, keys: { ...providerSettings.keys } }),
            saveProviderSettings,
            loadServerSettings: () => ({ ...serverSettings }),
            saveServerSettings,
            actions: { setSaving: vi.fn(), setError: vi.fn() },
        });
        const resMissing = await controllerMissing.handleSubmit();
        expect(resMissing.status).toBe('api_key_required');
        expect(saveServerSettings).not.toHaveBeenCalled();
        expect(saveProviderSettings).not.toHaveBeenCalled();

        // Case 2: /setup returns error
        const controllerFailed = SettingsSave.create({
            runtime: {
                applyBundledCjkFontDraft: vi.fn(),
                writeProviderSettingsDraft: vi.fn(),
                applyRuntimeControlSettings: vi.fn().mockResolvedValue({ ok: true }),
                saveMicrophoneDeviceSelection: vi.fn().mockResolvedValue({ ok: true }),
            },
            setup: {
                directNeedsSetup: vi.fn(() => true),
                relayNeedsSetup: vi.fn(() => true),
                push: vi.fn().mockResolvedValue({ ok: false, data: { message: 'invalid key' } }),
            },
            getDraft: () => ({ provider: 'soniox', region: 'us', mode: 'direct', apiKey: 'bad-key' }),
            getState: () => ({ envKeyPresent: { soniox: false, gemini: false } }),
            loadProviderSettings: () => ({ ...providerSettings, keys: { ...providerSettings.keys } }),
            saveProviderSettings,
            loadServerSettings: () => ({ ...serverSettings }),
            saveServerSettings,
            actions: { setSaving: vi.fn(), setError: vi.fn() },
        });
        const resFailed = await controllerFailed.handleSubmit();
        expect(resFailed.status).toBe('setup_error');
        expect(saveServerSettings).not.toHaveBeenCalled();
        expect(saveProviderSettings).not.toHaveBeenCalled();
        expect(providerSettings.keys.soniox).toBe('old-key');
        expect(serverSettings.mode).toBe('relay');
    });

    it('OwnKeyDialog allows empty input when envKeyPresent[provider] is true', async () => {
        const dom = new JSDOM(`<!doctype html><body>
            <div id="overlay" hidden></div>
            <div id="dialog" hidden>
                <form id="form">
                    <fieldset id="fieldset">
                        <input type="radio" name="ownKeyProvider" value="soniox" checked>
                        <input type="radio" name="ownKeyProvider" value="gemini">
                    </fieldset>
                    <div id="regionSection"><div id="regionHost"></div></div>
                    <input id="apiKeyInput" value="">
                    <div id="errorEl"></div>
                    <button id="backBtn" type="button"></button>
                    <button id="confirmBtn" type="submit"></button>
                </form>
            </div>
        </body>`, { url: 'http://localhost/' });
        const doc = dom.window.document;
        const pushSetup = vi.fn().mockResolvedValue({ ok: true });
        const switchToOwnKeyMode = vi.fn().mockResolvedValue(true);
        const saveProviderSettings = vi.fn();
        const dialog = OwnKeyDialog.create({
            policy: SettingsPolicy,
            document: doc,
            window: dom.window,
            t: (k) => k,
            buildCustomSelect: (opts, { value }) => {
                const el = doc.createElement('div');
                el.value = value;
                return el;
            },
            getState: () => ({
                lockManualControls: false,
                relayAvailable: true,
                translationProvider: 'soniox',
                envKeyPresent: { soniox: true, gemini: false },
            }),
            loadProviderSettings: () => ({ keys: {} }),
            saveProviderSettings,
            actions: { pushSetup, switchToOwnKeyMode },
            elements: {
                overlay: doc.getElementById('overlay'),
                dialog: doc.getElementById('dialog'),
                form: doc.getElementById('form'),
                providerFieldset: doc.getElementById('fieldset'),
                regionSection: doc.getElementById('regionSection'),
                regionPickerHost: doc.getElementById('regionHost'),
                apiKeyInput: doc.getElementById('apiKeyInput'),
                errorElement: doc.getElementById('errorEl'),
                backButton: doc.getElementById('backBtn'),
                confirmButton: doc.getElementById('confirmBtn'),
            },
        });
        try {
            dialog.open();
            doc.getElementById('apiKeyInput').value = '';
            const res = await dialog.handleSubmit();
            expect(res.ok).toBe(true);
            expect(pushSetup).toHaveBeenCalledWith('soniox', null, expect.objectContaining({
                mode: 'direct',
            }));
            expect(switchToOwnKeyMode).toHaveBeenCalledOnce();
        } finally {
            dom.window.close();
        }
    });

    it('SettingsPanel probeRemoteInference catch branch ignores stale rejections after URL changes', async () => {
        const dom = new JSDOM(`<!doctype html><body>
            <input id="localRemoteServerUrl" value="ws://old-host:18775">
            <span id="localRemoteStatus"></span>
            <button id="localRemoteProbeButton" type="button"></button>
        </body>`, { url: 'http://localhost/' });
        const doc = dom.window.document;
        let rejectOld;
        let resolveNew;
        const fetchMock = vi.fn()
            .mockImplementationOnce(() => new Promise((_, rej) => { rejectOld = rej; }))
            .mockImplementationOnce(() => new Promise((res) => { resolveNew = res; }));
        const panel = SettingsPanel.create({
            policy: SettingsPolicy,
            billing: Hosted.Billing,
            document: doc,
            fetch: fetchMock,
            t: (k) => k,
            buildCustomSelect: (opts, { value }) => {
                const el = doc.createElement('div');
                el.value = value;
                return el;
            },
            elements: {
                localRemoteServerUrl: doc.getElementById('localRemoteServerUrl'),
                localRemoteStatus: doc.getElementById('localRemoteStatus'),
                localRemoteProbeButton: doc.getElementById('localRemoteProbeButton'),
            },
        });
        try {
            const firstProbe = panel.probeRemoteInference();
            doc.getElementById('localRemoteServerUrl').value = 'ws://new-host:18775';
            const secondProbe = panel.probeRemoteInference();
            resolveNew(makeJsonResponse({ remote_status: { ready: true } }));
            await secondProbe;
            expect(doc.getElementById('localRemoteStatus').classList.contains('ready')).toBe(true);

            // Old request now times out/rejects — must NOT overwrite new ready status
            rejectOld(new Error('timeout'));
            await firstProbe;
            expect(doc.getElementById('localRemoteStatus').classList.contains('ready')).toBe(true);
            expect(doc.getElementById('localRemoteStatus').classList.contains('missing')).toBe(false);
        } finally {
            dom.window.close();
        }
    });

    it('settings-page saveAllChanges skips /byok-config in relay mode and blocks /byok-config + storage writes when /setup fails', async () => {
        const calls = [];
        let failSetup = true;
        const page = await createPageHarness({
            page: 'settings',
            uiConfig: {
                relay_available: true,
                mode: 'direct',
                provider: 'soniox',
                env_key_present: { soniox: false, gemini: false },
            },
            fetch: async (url, req = {}) => {
                const parsed = new URL(String(url), 'http://localhost/');
                const method = (req.method || 'GET').toUpperCase();
                calls.push({ path: parsed.pathname, method });
                if (parsed.pathname === '/setup' && method === 'POST' && failSetup) {
                    return makeJsonResponse({ status: 'error', message: 'Invalid API key' }, { ok: false, status: 400 });
                }
                if (parsed.pathname === '/byok-config' && method === 'POST') {
                    return makeJsonResponse({ overrides: {}, env: {}, ready: {} });
                }
                return defaultFetchResponse(url, {
                    ...req,
                    uiConfig: {
                        relay_available: true,
                        mode: 'direct',
                        provider: 'soniox',
                        env_key_present: { soniox: false, gemini: false },
                    },
                });
            },
        });
        try {
            const doc = page.document;
            // Edit Soniox BYOK key and try to save — /setup fails, so /byok-config and localStorage must not be written
            const keyInput = doc.getElementById('byokSonioxKey');
            keyInput.value = 'sk-bad-key';
            keyInput.dispatchEvent(new page.window.Event('input', { bubbles: true }));
            doc.getElementById('unsavedConfirmBtn').click();
            await page.flush(8);

            expect(calls.some((c) => c.path === '/setup' && c.method === 'POST')).toBe(true);
            expect(calls.some((c) => c.path === '/byok-config' && c.method === 'POST')).toBe(false);
            expect(page.window.localStorage.getItem('byokConfig.v1')).toBeNull();
            expect(page.window.localStorage.getItem('providerSettings.v1')).toBeNull();

            // Now switch to relay mode (with token) and save — /byok-config must NOT be pushed in relay mode
            calls.length = 0;
            failSetup = false;
            page.window.localStorage.setItem('subtitleServer.v1', JSON.stringify({
                mode: 'relay', modeChosen: true, token: 'relay-tok',
            }));
            const relayBtn = doc.querySelector('#accountModeSeg .seg-btn[data-val="relay"]');
            relayBtn.click();
            doc.getElementById('unsavedConfirmBtn').click();
            await page.flush(8);

            expect(calls.some((c) => c.path === '/setup' && c.method === 'POST')).toBe(true);
            expect(calls.some((c) => c.path === '/byok-config' && c.method === 'POST')).toBe(false);
        } finally {
            page.close();
        }
    });

    it('settings-page resolveRemoteAsrHost enforces ws:/wss: and renderModelStatus reflects failed probe', async () => {
        const page = await createPageHarness({
            page: 'settings',
            uiConfig: {
                mode: 'direct',
                provider: 'local',
            },
            fetch: async (url, req = {}) => {
                const parsed = new URL(String(url), 'http://localhost/');
                if (parsed.pathname === '/local-inference/status') {
                    return makeJsonResponse({
                        config: { backend: 'remote', server_url: 'http://not-ws.example:18775' },
                        remote_status: { ready: false, error: 'connection refused' },
                        models: {},
                        devices: [],
                    });
                }
                if (parsed.pathname === '/local-inference/probe') {
                    return makeJsonResponse({ remote_status: { ready: false, error: 'connection refused' } });
                }
                return defaultFetchResponse(url, { ...req, uiConfig: { mode: 'direct', provider: 'local' } });
            },
        });
        try {
            const doc = page.document;
            const banner = doc.getElementById('listenLocalStatusBanner');
            // http:// protocol must be rejected as not configured
            expect(banner.querySelector('.env-pill.missing')).not.toBeNull();
            expect(banner.textContent).not.toContain('not-ws.example');

            // Valid ws:// URL with failed probe (ready: false) must still show missing / not ready
            const urlInput = doc.getElementById('localRemoteServerUrl');
            urlInput.value = 'ws://127.0.0.1:18775';
            urlInput.dispatchEvent(new page.window.Event('input', { bubbles: true }));
            await page.flush(4);

            // Simulate probe failure via button click
            const probeBtn = doc.getElementById('localRemoteProbeButton');
            probeBtn.click();
            await page.flush(6);
            expect(banner.querySelector('.env-pill.missing')).not.toBeNull();
            expect(banner.querySelector('.env-pill-action-btn')).not.toBeNull();
        } finally {
            page.close();
        }
    });
});

describe('v6 audit fixes — Group 3: v6MigrationDialog trigger, serialization, and Escape', () => {
    it('does not show v6MigrationDialog for brand-new 6.0 users even if startup writes subtitleServer.v1', async () => {
        const page = await createPageHarness({
            uiConfig: {
                relay_available: false,
                mode: 'direct',
                provider: 'soniox',
            },
            // Empty localStorage -> brand-new user
            localStorage: {},
        });
        try {
            expect(page.document.getElementById('v6MigrationDialog').hidden).toBe(true);
        } finally {
            page.close();
        }
    });

    it('does not show v6MigrationDialog for brand-new 6.0 users even if they enable the VRChat pack in the startup picker', async () => {
        const page = await createPageHarness({
            uiConfig: {
                relay_available: false,
                mode: 'direct',
                provider: 'soniox',
            },
            // Empty localStorage -> brand-new user
            localStorage: {},
        });
        try {
            const doc = page.document;
            const vrchatCheckbox = doc.querySelector('#featurePackList input[value="vrchat"]');
            if (vrchatCheckbox && !vrchatCheckbox.checked) {
                vrchatCheckbox.checked = true;
                vrchatCheckbox.dispatchEvent(new page.window.Event('change', { bubbles: true }));
            }
            doc.getElementById('featurePackConfirmButton').click();
            await page.flush(4);
            expect(doc.getElementById('v6MigrationDialog').hidden).toBe(true);
            expect(page.window.localStorage.getItem(TierPolicy.MIGRATION_NOTICE_KEY)).toBe('1');
        } finally {
            page.close();
        }
    });

    it('does not show v6MigrationDialog for existing users whose VRChat feature pack is disabled', async () => {
        const page = await createPageHarness({
            uiConfig: {
                relay_available: false,
                mode: 'direct',
                provider: 'soniox',
            },
            featurePacks: { vrchat: false },
            localStorage: {
                'providerSettings.v1': JSON.stringify({ providerOverride: 'soniox', keys: { soniox: 'sk-1' } }),
                'featurePacks.v1': JSON.stringify({ version: 1, confirmed: true, isUpgrade: true, enabled: { vrchat: false } }),
            },
        });
        try {
            expect(page.document.getElementById('featurePackDialog').hidden).toBe(true);
            expect(page.document.getElementById('v6MigrationDialog').hidden).toBe(true);
            expect(page.window.localStorage.getItem(TierPolicy.MIGRATION_NOTICE_KEY)).toBe('1');
        } finally {
            page.close();
        }
    });

    it('shows v6MigrationDialog for existing users whose VRChat feature pack is already enabled', async () => {
        const page = await createPageHarness({
            uiConfig: {
                relay_available: false,
                mode: 'direct',
                provider: 'soniox',
            },
            featurePacks: { vrchat: true },
            localStorage: {
                'providerSettings.v1': JSON.stringify({ providerOverride: 'soniox', keys: { soniox: 'sk-1' } }),
                'featurePacks.v1': JSON.stringify({ version: 1, confirmed: true, isUpgrade: true, enabled: { vrchat: true } }),
            },
        });
        try {
            expect(page.document.getElementById('featurePackDialog').hidden).toBe(true);
            expect(page.document.getElementById('v6MigrationDialog').hidden).toBe(false);
        } finally {
            page.close();
        }
    });

    it('does not show v6MigrationDialog if an upgrading user unchecks the VRChat pack in the startup picker', async () => {
        const page = await createPageHarness({
            uiConfig: {
                relay_available: false,
                mode: 'direct',
                provider: 'soniox',
            },
            localStorage: {
                'providerSettings.v1': JSON.stringify({ providerOverride: 'soniox', keys: { soniox: 'sk-1' } }),
            },
        });
        try {
            const doc = page.document;
            expect(doc.getElementById('featurePackDialog').hidden).toBe(false);
            const vrchatCheckbox = doc.querySelector('#featurePackList input[value="vrchat"]');
            expect(vrchatCheckbox).not.toBeNull();
            vrchatCheckbox.checked = false;
            vrchatCheckbox.dispatchEvent(new page.window.Event('change', { bubbles: true }));
            doc.getElementById('featurePackConfirmButton').click();
            await page.flush(4);
            expect(doc.getElementById('featurePackDialog').hidden).toBe(true);
            expect(doc.getElementById('v6MigrationDialog').hidden).toBe(true);
            expect(page.window.localStorage.getItem(TierPolicy.MIGRATION_NOTICE_KEY)).toBe('1');
        } finally {
            page.close();
        }
    });

    it('serializes featurePackDialog and v6MigrationDialog on startup, and supports Escape dismissal', async () => {
        const page = await createPageHarness({
            uiConfig: {
                relay_available: false,
                mode: 'direct',
                provider: 'soniox',
            },
            // Existing 5.x user who has not confirmed featurePacks.v1 yet
            localStorage: {
                'providerSettings.v1': JSON.stringify({ providerOverride: 'soniox', keys: { soniox: 'sk-1' } }),
            },
        });
        try {
            const doc = page.document;
            // Feature packs picker opens first; migration dialog must wait (not overlap)
            expect(doc.getElementById('featurePackDialog').hidden).toBe(false);
            expect(doc.getElementById('v6MigrationDialog').hidden).toBe(true);

            // Non-cancellable startup picker must NOT close on Escape
            doc.dispatchEvent(new page.window.KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
            expect(doc.getElementById('featurePackDialog').hidden).toBe(false);

            // Confirming feature packs picker triggers migration dialog next
            doc.getElementById('featurePackConfirmButton').click();
            await page.flush(4);
            expect(doc.getElementById('featurePackDialog').hidden).toBe(true);
            expect(doc.getElementById('v6MigrationDialog').hidden).toBe(false);

            // Escape closes v6MigrationDialog and marks it shown
            doc.dispatchEvent(new page.window.KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
            expect(doc.getElementById('v6MigrationDialog').hidden).toBe(true);
            expect(page.window.localStorage.getItem(TierPolicy.MIGRATION_NOTICE_KEY)).toBe('1');
        } finally {
            page.close();
        }
    });

    it('FeaturePacks openPicker({ cancellable: true }) closes on Escape and resolves null', async () => {
        const dom = new JSDOM(`<!doctype html><body>
            <div id="featurePackOverlay" hidden></div>
            <div id="featurePackDialog" hidden>
                <h2 id="featurePackTitle"></h2>
                <p id="featurePackHint"></p>
                <div id="featurePackList"></div>
                <button id="featurePackConfirmButton" type="button"></button>
                <button id="featurePackCancelButton" type="button"></button>
            </div>
        </body>`, { url: 'http://localhost/' });
        const doc = dom.window.document;
        const packs = FeaturePacks.create({ document: doc, storage: dom.window.localStorage, t: (k) => k });
        try {
            const promise = packs.openPicker({ cancellable: true });
            expect(doc.getElementById('featurePackDialog').hidden).toBe(false);
            doc.dispatchEvent(new dom.window.KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
            await expect(promise).resolves.toBeNull();
            expect(doc.getElementById('featurePackDialog').hidden).toBe(true);
        } finally {
            dom.window.close();
        }
    });
});

describe('v6 audit fixes — Group 4: Feature packs sync, cleanup, and manual lock policy', () => {
    it('FeaturePacks applyBackendPacks never reverts confirmed:true and only invokes hooks for changed packs', () => {
        const dom = new JSDOM(`<!doctype html><body></body>`, { url: 'http://localhost/' });
        const storage = dom.window.localStorage;
        const vrchatHook = { onEnable: vi.fn(), onDisable: vi.fn() };
        const obsHook = { onEnable: vi.fn(), onDisable: vi.fn() };
        // Start unconfirmed in memory
        const packs = FeaturePacks.create({
            document: dom.window.document,
            storage,
            hooks: { vrchat: vrchatHook, obs: obsHook },
        });
        expect(packs.isConfirmed()).toBe(false);

        // Simulate standalone settings window persisting confirmed: true
        storage.setItem(FeaturePacks.STORAGE_KEY, JSON.stringify({
            version: 1,
            confirmed: true,
            isUpgrade: false,
            enabled: { vrchat: false, learning: false, obs: true, transcript: false },
        }));

        packs.applyBackendPacks({ vrchat: false, learning: false, obs: true, transcript: false });
        const stored = JSON.parse(storage.getItem(FeaturePacks.STORAGE_KEY));
        expect(stored.confirmed).toBe(true);
        expect(packs.isConfirmed()).toBe(true);
        // Only obs changed (false -> true); vrchat stayed false so its hook must NOT be called
        expect(obsHook.onEnable).toHaveBeenCalledOnce();
        expect(vrchatHook.onDisable).not.toHaveBeenCalled();
        expect(vrchatHook.onEnable).not.toHaveBeenCalled();
        dom.window.close();
    });

    it('settings-page syncs feature_packs via WS & storage, falls back to listen, hides DashScope card, updates display title, and persists vrOverlayEnabled=false', async () => {
        const page = await createPageHarness({
            page: 'settings',
            setupWindow: (w) => { w.close = vi.fn(); },
            uiConfig: { mode: 'direct', provider: 'soniox' },
            featurePacks: { vrchat: true, learning: false, obs: false, transcript: false },
            localStorage: { vrOverlayEnabled: 'true' },
            fetch: async (url, req = {}) => {
                const parsed = new URL(String(url), 'http://localhost/');
                if (parsed.pathname === '/vr-overlay') {
                    return makeJsonResponse({ open: true, available: true, attach_mode: 'body' });
                }
                return defaultFetchResponse(url, {
                    ...req,
                    uiConfig: { mode: 'direct', provider: 'soniox' },
                    featurePacks: { vrchat: true, learning: false, obs: false, transcript: false },
                });
            },
        });
        try {
            const doc = page.document;
            // Navigate to Speak tab while vrchat is enabled
            page.window.SettingsApp.selectSection('speak');
            expect(doc.getElementById('pageSpeak').classList.contains('active')).toBe(true);

            // Receive WS feature_packs frame disabling vrchat
            const ws = page.sockets[page.sockets.length - 1];
            ws.onmessage({
                data: JSON.stringify({
                    type: 'feature_packs',
                    packs: { vrchat: false, learning: false, obs: false, transcript: false },
                }),
            });
            await page.flush(4);

            // Must fall back to listen tab
            expect(doc.getElementById('pageListen').classList.contains('active')).toBe(true);
            // Display card title should no longer say chatbox
            const titleText = doc.getElementById('listenDisplayCardTitle').textContent;
            expect(titleText.toLowerCase()).not.toContain('chatbox');
            expect(titleText).not.toContain('聊天框');
            // Qwen (DashScope) card under BYOK must be hidden when vrchat is off
            const dashscopeCard = doc.getElementById('byokDashscopeTitle').closest('.byok-group-card');
            expect(dashscopeCard.hidden).toBe(true);

            // Storage event re-enabling vrchat should also sync
            const nextPayload = JSON.stringify({
                version: 1,
                confirmed: true,
                enabled: { vrchat: true, learning: false, obs: false, transcript: false },
            });
            page.window.localStorage.setItem('featurePacks.v1', nextPayload);
            page.window.dispatchEvent(new page.window.StorageEvent('storage', {
                key: 'featurePacks.v1',
                newValue: nextPayload,
            }));
            await page.flush(4);
            expect(dashscopeCard.hidden).toBe(false);

            // Turning off VR overlay in output section and saving updates localStorage['vrOverlayEnabled']
            const vrToggle = doc.getElementById('outputListenVrToggle');
            vrToggle.checked = false;
            vrToggle.dispatchEvent(new page.window.Event('change', { bubbles: true }));
            doc.getElementById('unsavedConfirmBtn').click();
            await page.flush(6);
            expect(page.window.localStorage.getItem('vrOverlayEnabled')).toBe('false');
        } finally {
            page.close();
        }
    });

    it('AppShellController applyManualControlPolicy hides speak, obs, transcript, and furigana buttons when locked', () => {
        const dom = new JSDOM(`<!doctype html><body>
            <button id="speakButton"></button>
            <button id="obsCopyLinkButton"></button>
            <button id="exportTranscriptButton"></button>
            <button id="furiganaButton"></button>
        </body>`);
        const doc = dom.window.document;
        const controller = AppShellController.create({
            document: doc,
            window: dom.window,
            elements: {
                speakButton: doc.getElementById('speakButton'),
                obsCopyLinkButton: doc.getElementById('obsCopyLinkButton'),
                exportTranscriptButton: doc.getElementById('exportTranscriptButton'),
                furiganaButton: doc.getElementById('furiganaButton'),
            },
            getState: () => ({ lockManualControls: true }),
        });
        controller.applyManualControlPolicy();
        expect(doc.getElementById('speakButton').style.display).toBe('none');
        expect(doc.getElementById('obsCopyLinkButton').style.display).toBe('none');
        expect(doc.getElementById('exportTranscriptButton').style.display).toBe('none');
        expect(doc.getElementById('furiganaButton').style.display).toBe('none');
        dom.window.close();
    });
});

describe('v6 audit fixes — Group 5: Subscription switch prompt and balanceBar collapse', () => {
    it('detectSubscriptionSwitchPrompt requires unlimited or remaining > 0', () => {
        const nowMs = Date.parse('2026-12-18T00:00:00Z');
        const exhausted = TierPolicy.detectSubscriptionSwitchPrompt({
            balance: {
                gemini_summary: {
                    price_per_second: 0.25,
                    subscriptions: [{
                        subscription_id: 1,
                        period: 'daily',
                        remaining_credits: 0,
                        quota_credits: 7200,
                        expires_at: '2027-01-18T00:00:00Z',
                    }],
                },
            },
            listenProvider: 'soniox',
            nowMs,
        });
        expect(exhausted.shouldPrompt).toBe(false);

        const unlimited = TierPolicy.detectSubscriptionSwitchPrompt({
            balance: {
                gemini_summary: {
                    price_per_second: 0.25,
                    subscriptions: [{
                        subscription_id: 2,
                        period: 'daily',
                        remaining_credits: null,
                        quota_credits: -1,
                        expires_at: '2027-01-18T00:00:00Z',
                    }],
                },
            },
            listenProvider: 'soniox',
            nowMs,
        });
        expect(unlimited.shouldPrompt).toBe(true);
    });

    it('detectSubscriptionSwitchPrompt suppresses the blue prompt when prepaid credits are exhausted', () => {
        const nowMs = Date.parse('2026-12-18T00:00:00Z');
        const sub = {
            subscription_id: 3,
            period: 'daily',
            remaining_credits: 7200,
            quota_credits: 7200,
            expires_at: '2027-01-18T00:00:00Z',
        };
        const zeroPrepaid = TierPolicy.detectSubscriptionSwitchPrompt({
            balance: {
                prepaid_balance: 0,
                gemini_summary: { price_per_second: 0.25, subscriptions: [sub] },
            },
            listenProvider: 'soniox',
            nowMs,
        });
        expect(zeroPrepaid.shouldPrompt).toBe(false);

        const positivePrepaid = TierPolicy.detectSubscriptionSwitchPrompt({
            balance: {
                prepaid_balance: 50,
                gemini_summary: { price_per_second: 0.25, subscriptions: [sub] },
            },
            listenProvider: 'soniox',
            nowMs,
        });
        expect(positivePrepaid.shouldPrompt).toBe(true);
    });

    it('dismisses an existing subscription switch toast when premium credits are exhausted without marking seen', async () => {
        const hostedConfig = {
            provider: 'soniox',
            translation_ui_mode: 'hybrid',
            relay_available: true,
            server_url: 'https://relay.example',
            mode: 'relay',
            logged_in: true,
            credits_purchase_url: 'https://relay.example/topup',
        };
        const geminiSubBalance = {
            provider: 'gemini',
            prepaid_balance: 0,
            price_per_second: 0.25,
            subscriptions: [{
                subscription_id: 9,
                period: 'daily',
                plan_name: 'Gemini Medium',
                remaining_credits: 7170,
                quota_credits: 7200,
                expires_at: '2027-01-18T00:00:00Z',
            }],
        };
        const page = await createPageHarness({
            initialUiConfig: hostedConfig,
            uiConfig: hostedConfig,
            featurePacks: { vrchat: false },
            localStorage: {
                'subtitleServer.v1': JSON.stringify({ mode: 'relay', modeChosen: true, token: 'tok' }),
                'featurePacks.v1': JSON.stringify({ version: 1, confirmed: true, enabled: { vrchat: false } }),
                [TierPolicy.MIGRATION_NOTICE_KEY]: '1',
            },
            fetch: async (url, req = {}) => {
                const parsed = new URL(String(url), 'http://localhost/');
                if (parsed.pathname === '/account/balance') {
                    if (parsed.searchParams.get('provider') === 'gemini') {
                        return makeJsonResponse(geminiSubBalance);
                    }
                    return makeJsonResponse({
                        provider: 'soniox',
                        prepaid_balance: 10,
                        price_per_second: 1,
                        subscriptions: [],
                        free: { pools: [] },
                        gemini_summary: {
                            price_per_second: 0.25,
                            subscriptions: geminiSubBalance.subscriptions,
                        },
                    });
                }
                return defaultFetchResponse(url, { ...req, uiConfig: hostedConfig, featurePacks: { vrchat: false } });
            },
        });
        try {
            const doc = page.document;
            await page.flush(8);
            expect(doc.querySelectorAll('#toast .toast')).toHaveLength(1);
            expect(doc.querySelector('#toast .toast.error')).toBeNull();

            // Now prepaid credits hit zero and exhaustion frame arrives.
            await page.emitFrame({ type: 'session_disconnected', code: 'billing_exhausted', relay_terminal: true });
            await page.flush(8);
            const toasts = doc.querySelectorAll('#toast .toast');
            expect(toasts).toHaveLength(1);
            expect(toasts[0].classList.contains('error')).toBe(true);
            expect(page.window.localStorage.getItem(TierPolicy.SUB_SWITCH_SEEN_KEY)).toBeNull();
        } finally {
            page.close();
        }
    });

    it('subscription switch toast does not mark seen on popup, marks seen on Keep/Switch, and skips Speak when vrchat pack is off', async () => {
        const speakPatchCalls = [];
        const hostedConfig = {
            provider: 'soniox',
            translation_ui_mode: 'hybrid',
            relay_available: true,
            server_url: 'https://relay.example',
            mode: 'relay',
            logged_in: true,
        };
        const page = await createPageHarness({
            initialUiConfig: hostedConfig,
            uiConfig: hostedConfig,
            featurePacks: { vrchat: false },
            localStorage: {
                'subtitleServer.v1': JSON.stringify({ mode: 'relay', modeChosen: true, token: 'tok' }),
                'featurePacks.v1': JSON.stringify({ version: 1, confirmed: true, enabled: { vrchat: false } }),
                [TierPolicy.MIGRATION_NOTICE_KEY]: '1',
            },
            fetch: async (url, req = {}) => {
                const parsed = new URL(String(url), 'http://localhost/');
                const method = (req.method || 'GET').toUpperCase();
                if (parsed.pathname === '/speak/config' && method === 'POST') {
                    speakPatchCalls.push(req.body);
                }
                if (parsed.pathname === '/account/balance') {
                    return makeJsonResponse({
                        provider: 'soniox',
                        prepaid_balance: 500,
                        price_per_second: 1,
                        subscriptions: [],
                        free: { pools: [] },
                        gemini_summary: {
                            price_per_second: 0.25,
                            subscriptions: [{
                                subscription_id: 77,
                                period: 'daily',
                                plan_name: 'Gemini Medium Plan',
                                remaining_credits: 7200,
                                quota_credits: 7200,
                                expires_at: '2027-01-18T00:00:00Z',
                            }],
                        },
                    });
                }
                return defaultFetchResponse(url, { ...req, uiConfig: hostedConfig, featurePacks: { vrchat: false } });
            },
        });
        try {
            const doc = page.document;
            await page.flush(8);
            const toast = doc.querySelector('#toast .toast');
            expect(toast).not.toBeNull();
            // Must NOT be marked seen immediately upon popup
            expect(page.window.localStorage.getItem(TierPolicy.SUB_SWITCH_SEEN_KEY)).toBeNull();

            // Clicking confirm switches Listen to standard, skips Speak (vrchat off), and marks seen
            const confirmBtn = toast.querySelectorAll('.toast-action')[0];
            confirmBtn.click();
            await page.flush(8);
            expect(speakPatchCalls).toHaveLength(0);
            expect(page.window.localStorage.getItem(TierPolicy.SUB_SWITCH_SEEN_KEY)).toBe('77:2027-01-18T00:00:00Z');
        } finally {
            page.close();
        }
    });

    it('HostedBalance keeps #balanceItem visible when collapsed', () => {
        const dom = new JSDOM(`<!doctype html><body>
            <div id="balanceBar">
                <span id="balanceItem" class="balance-item"><span id="balanceLabel"></span><span id="balanceValue"></span></span>
                <span id="sessionItem" class="balance-item" hidden><span id="sessionLabel"></span><span id="sessionValue"></span></span>
                <div id="freePools"></div>
                <div id="subscriptionPools"></div>
                <div id="llmSubscriptionPools"></div>
                <div id="balanceActionItem" hidden></div>
                <button id="balanceToggle" type="button"></button>
            </div>
        </body>`, { url: 'http://localhost/' });
        const doc = dom.window.document;
        const controller = HostedBalance.create({
            Billing: Hosted.Billing,
            document: doc,
            fetch: vi.fn(),
            t: (k) => k,
            getRuntimeState: () => ({ connectionMode: 'relay', backendLoggedIn: true }),
            elements: {
                balanceBar: doc.getElementById('balanceBar'),
                balanceToggle: doc.getElementById('balanceToggle'),
                balanceActionItem: doc.getElementById('balanceActionItem'),
            },
        });
        try {
            controller.init();
            // Click toggle to collapse
            doc.getElementById('balanceToggle').click();
            expect(doc.getElementById('balanceBar').classList.contains('is-collapsed')).toBe(true);
            expect(doc.getElementById('balanceItem').hidden).toBe(false);
            expect(doc.getElementById('freePools').hidden).toBe(true);
            expect(doc.getElementById('subscriptionPools').hidden).toBe(true);
            expect(doc.getElementById('llmSubscriptionPools').hidden).toBe(true);
        } finally {
            controller.destroy();
            dom.window.close();
        }
    });

    it('settings-page folds target_lang and translation_mode into /setup without firing a follow-up /restart', async () => {
        const calls = [];
        const hostedConfig = {
            relay_available: true,
            server_url: 'https://relay.example',
            mode: 'relay',
            logged_in: true,
            provider: 'soniox',
            target_lang: 'zh',
            translation_mode: 'hybrid',
            setup_required: false,
            env_key_present: { soniox: false, gemini: false },
        };
        const page = await createPageHarness({
            page: 'settings',
            initialUiConfig: hostedConfig,
            uiConfig: hostedConfig,
            localStorage: {
                'subtitleServer.v1': JSON.stringify({ mode: 'relay', modeChosen: true, token: 'relay-tok' }),
            },
            fetch: async (url, req = {}) => {
                const parsed = new URL(String(url), 'http://localhost/');
                const method = (req.method || 'GET').toUpperCase();
                let body = null;
                if (req.body) {
                    try { body = JSON.parse(req.body); } catch (_) { body = req.body; }
                }
                calls.push({ path: parsed.pathname, method, body });
                if (parsed.pathname === '/setup' && method === 'POST') {
                    return makeJsonResponse({
                        status: 'ok',
                        provider: body.provider,
                        mode: body.mode,
                        logged_in: true,
                        setup_required: false,
                    });
                }
                if (parsed.pathname === '/translation-mode' && method === 'POST') {
                    return makeJsonResponse({ status: 'ok', mode: body.mode, needs_restart: true });
                }
                return defaultFetchResponse(url, {
                    ...req,
                    uiConfig: hostedConfig,
                });
            },
        });
        try {
            const doc = page.document;
            // Switch provider to Gemini AND change target language AND translation mode.
            const geminiBtn = doc.querySelector('#listenProviderSeg [data-val="gemini"]');
            expect(geminiBtn).toBeTruthy();
            geminiBtn.click();
            await page.flush(4);

            const langTrigger = doc.querySelector('#listenTargetLangHost .lang-picker-trigger, #listenTargetLangHost button');
            if (langTrigger) langTrigger.click();
            await page.flush(2);
            const enOption = doc.querySelector('.lang-picker-option[data-value="en"], #listenTargetLangHost [data-val="en"], #listenTargetLangHost [data-value="en"], #listenTargetLangHost [data-code="en"]');
            if (enOption) enOption.click();

            await page.flush(4);
            calls.length = 0;
            doc.getElementById('unsavedConfirmBtn').click();
            await page.flush(10);

            const setupCall = calls.find((c) => c.path === '/setup' && c.method === 'POST');
            expect(setupCall).toBeTruthy();
            expect(setupCall.body.provider).toBe('gemini');
            expect(setupCall.body.ui_translation_mode).toBe('fast');
            if (enOption) expect(setupCall.body.target_lang).toBe('en');
            expect(calls.some((c) => c.path === '/restart' && c.method === 'POST')).toBe(false);
            expect(calls.some((c) => c.path === '/translation-mode' && c.method === 'POST')).toBe(false);
        } finally {
            page.close();
        }
    });
});
