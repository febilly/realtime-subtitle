const TierPolicy = require('../../static/js/tier-policy.js');
const { createPageHarness, defaultFetchResponse } = require('./helpers/page-harness');

describe('TierPolicy 6.0.0 core logic', () => {
    it('shows the funded weekly pool once daily credits run out', () => {
        const view = {
            provider: 'gemini', price_per_second: 0.25,
            subscriptions: [
                { period: 'daily', remaining_credits: 0, quota_credits: 100 },
                { period: 'weekly', remaining_credits: 40, quota_credits: 50 },
            ],
        };
        const active = () => TierPolicy.resolveActiveTopBarQuotas(view).entries[0].quota;
        expect(active()).toMatchObject({ period: 'weekly', remaining: 40 });
        view.subscriptions[0].remaining_credits = null;
        expect(active()).toMatchObject({ period: 'daily', unlimited: true });
        view.subscriptions = [];
        view.free = { pools: [{ period: 'daily', remaining: 0 }, { period: 'weekly', remaining: 20 }] };
        expect(active()).toMatchObject({ period: 'weekly', remaining: 20 });
    });

    it('maps Listen & Speak providers to unified tiers and tracks cloud customization', () => {
        expect(TierPolicy.tierForListenProvider('soniox')).toBe('premium');
        expect(TierPolicy.tierForListenProvider('gemini')).toBe('standard');
        expect(TierPolicy.tierForListenProvider('local')).toBe('local');
        expect(TierPolicy.tierForSpeakProvider('qwen')).toBe('premium');
        expect(TierPolicy.tierForSpeakProvider('gemini')).toBe('standard');
        expect(TierPolicy.tierForSpeakProvider('remote')).toBe('local');

        expect(TierPolicy.isListenCustomized({ provider: 'soniox', translationMode: 'hybrid' })).toBe(false);
        expect(TierPolicy.isListenCustomized({ provider: 'soniox', translationMode: 'accurate' })).toBe(true);
        expect(TierPolicy.isListenCustomized({ provider: 'gemini', translationMode: 'fast' })).toBe(false);
        expect(TierPolicy.isListenCustomized({ provider: 'gemini', translationMode: 'hybrid' })).toBe(true);
        expect(TierPolicy.isListenCustomized({ provider: 'local', translationMode: 'off' })).toBe(false);
    });

    it('formats whole integer credits and quota durations including unlimited null remaining', () => {
        expect(TierPolicy.formatWholeCredits(8240.99)).toBe('8,240');
        expect(TierPolicy.formatWholeCredits(0)).toBe('0');
        expect(TierPolicy.formatWholeCredits(null)).toBe('—');

        // 0.25 credits/sec = 15 credits/min
        expect(TierPolicy.formatQuotaDuration(6975, 0.25)).toBe('7h 45m');
        expect(TierPolicy.formatQuotaDuration(7200, 0.25)).toBe('8h');
        expect(TierPolicy.formatQuotaDuration(450, 0.25)).toBe('30m');
        expect(TierPolicy.formatQuotaDuration(5, 0.25)).toBe('<1m');
        expect(TierPolicy.formatQuotaDuration(0, 0.25)).toBe('0m');
        expect(TierPolicy.formatQuotaDuration(null, 0.25, { unlimited: true, unlimitedLabel: 'Unlimited' })).toBe('Unlimited');

        // Localized short duration units (zh, ja)
        const i18n = require('../../static/i18n.js');
        const makeT = (lang) => (key, vars = {}) => {
            let text = i18n.MESSAGES[lang][key] || key;
            for (const [k, v] of Object.entries(vars)) text = text.replace(`{${k}}`, String(v));
            return text;
        };
        const tZh = makeT('zh');
        expect(TierPolicy.formatQuotaDuration(6975, 0.25, { t: tZh })).toBe('7小时45分');
        expect(TierPolicy.formatQuotaDuration(7200, 0.25, { t: tZh })).toBe('8小时');
        expect(TierPolicy.formatQuotaDuration(450, 0.25, { t: tZh })).toBe('30分');
        expect(TierPolicy.formatQuotaDuration(5, 0.25, { t: tZh })).toBe('不到1分');
        expect(TierPolicy.formatQuotaDuration(0, 0.25, { t: tZh })).toBe('0分');
        expect(TierPolicy.formatQuotaDuration(6975, 0.25, { t: makeT('ja') })).toBe('7時間45分');

        // Exact-to-second tooltip formatting (zero minutes/seconds always written, never omitted)
        expect(TierPolicy.formatQuotaDuration(100, 0.25, { includeSeconds: true })).toBe('6m 40s');
        expect(TierPolicy.formatQuotaDuration(0, 0.25, { includeSeconds: true })).toBe('0m 0s');
        expect(TierPolicy.formatQuotaDuration(5, 0.25, { includeSeconds: true })).toBe('0m 20s');
        expect(TierPolicy.formatQuotaDuration(75, 0.25, { includeSeconds: true })).toBe('5m 0s');
        expect(TierPolicy.formatQuotaDuration(900, 0.25, { includeSeconds: true })).toBe('1h 0m 0s');
        expect(TierPolicy.formatQuotaDuration(905, 0.25, { includeSeconds: true })).toBe('1h 0m 20s');
        expect(TierPolicy.formatQuotaDuration(1050, 0.25, { includeSeconds: true })).toBe('1h 10m 0s');
        expect(TierPolicy.formatQuotaDuration(100, 0.25, { t: tZh, includeSeconds: true })).toBe('6分40秒');
        expect(TierPolicy.formatQuotaDuration(0, 0.25, { t: tZh, includeSeconds: true })).toBe('0分0秒');
        expect(TierPolicy.formatQuotaDuration(5, 0.25, { t: tZh, includeSeconds: true })).toBe('0分20秒');
        expect(TierPolicy.formatQuotaDuration(75, 0.25, { t: tZh, includeSeconds: true })).toBe('5分0秒');
        expect(TierPolicy.formatQuotaDuration(900, 0.25, { t: tZh, includeSeconds: true })).toBe('1小时0分0秒');
        expect(TierPolicy.formatQuotaDuration(99.99999999999994, 1.0, { t: tZh, includeSeconds: true })).toBe('1分40秒');

        // Unified top-bar top-two-units formatting (x小时x分 / x分钟x秒 / x秒)
        expect(TierPolicy.formatQuotaDuration(6975, 0.25, { t: tZh, topTwoUnits: true })).toBe('7小时45分');
        expect(TierPolicy.formatQuotaDuration(7200, 0.25, { t: tZh, topTwoUnits: true })).toBe('8小时0分');
        expect(TierPolicy.formatQuotaDuration(100, 0.25, { t: tZh, topTwoUnits: true })).toBe('6分钟40秒');
        expect(TierPolicy.formatQuotaDuration(75, 0.25, { t: tZh, topTwoUnits: true })).toBe('5分钟0秒');
        expect(TierPolicy.formatQuotaDuration(40, 1.0, { t: tZh, topTwoUnits: true })).toBe('40秒');
        expect(TierPolicy.formatQuotaDuration(0, 1.0, { t: tZh, topTwoUnits: true })).toBe('0秒');
        expect(TierPolicy.formatQuotaDuration(6975, 0.25, { topTwoUnits: true })).toBe('7h 45m');
        expect(TierPolicy.formatQuotaDuration(100, 0.25, { topTwoUnits: true })).toBe('6m 40s');
        expect(TierPolicy.formatQuotaDuration(40, 1.0, { topTwoUnits: true })).toBe('40s');
        expect(TierPolicy.formatQuotaDuration(0, 1.0, { topTwoUnits: true })).toBe('0s');

        // Ring ratio & subscription days left
        expect(TierPolicy.computeQuotaRingRatio({ remaining: 3600, quota: 7200, unlimited: false })).toBe(0.5);
        expect(TierPolicy.computeQuotaRingRatio({ remaining: null, quota: null, unlimited: true })).toBe(1);
        expect(TierPolicy.computeSubscriptionDaysLeft('2026-12-27T00:00:00Z', Date.parse('2026-12-17T00:00:00Z'))).toBe(10);
        expect(TierPolicy.computeSubscriptionDaysLeft('2026-12-16T00:00:00Z', Date.parse('2026-12-17T00:00:00Z'))).toBe(0);
    });

    it('resolves 0, 1, or 2 active top-bar quotas based on Listen and Speak active providers', () => {
        const balanceView = {
            provider: 'soniox',
            prepaid_balance: 5000,
            price_per_second: 1,
            provider_summaries: {
                soniox: {
                    provider: 'soniox',
                    price_per_second: 1,
                    subscriptions: [],
                    free: { pools: [{ period: 'daily', unlimited: false, max_credits: 100, remaining: 40 }] },
                },
                gemini: {
                    provider: 'gemini',
                    price_per_second: 0.25,
                    subscriptions: [{
                        plan_name: 'Gemini Medium Plan',
                        period: 'daily',
                        quota_credits: 7200,
                        remaining_credits: 6975,
                        expires_at: '2027-01-15T00:00:00Z',
                    }],
                    free: { pools: [{ period: 'daily', unlimited: false, max_credits: 100, remaining: 100 }] },
                },
                qwen: { provider: 'qwen', price_per_second: 0.5, subscriptions: [], free: null },
                local: { provider: 'local', price_per_second: 0, subscriptions: [], free: null },
            },
        };

        // Neither Listen nor Speak uses an API with subscription/free pools -> none
        expect(TierPolicy.resolveActiveTopBarQuotas(balanceView, {
            listenEnabled: true, listenProvider: 'local', speakEnabled: true, speakProvider: 'qwen',
        })).toEqual({ mode: 'none', entries: [] });

        // Only Listen uses an API with free pool -> single (soniox)
        const onlyListen = TierPolicy.resolveActiveTopBarQuotas(balanceView, {
            listenEnabled: true, listenProvider: 'soniox', speakEnabled: true, speakProvider: 'qwen',
        });
        expect(onlyListen.mode).toBe('single');
        expect(onlyListen.entries).toHaveLength(1);
        expect(onlyListen.entries[0].quota.provider).toBe('soniox');

        // Only Speak uses an API with subscription -> single (gemini)
        const onlySpeak = TierPolicy.resolveActiveTopBarQuotas(balanceView, {
            listenEnabled: true, listenProvider: 'local', speakEnabled: true, speakProvider: 'gemini',
        });
        expect(onlySpeak.mode).toBe('single');
        expect(onlySpeak.entries).toHaveLength(1);
        expect(onlySpeak.entries[0].quota.provider).toBe('gemini');
        expect(onlySpeak.entries[0].quota.kind).toBe('subscription');

        // Both use the same API (gemini) -> single shared entry
        const bothSame = TierPolicy.resolveActiveTopBarQuotas(balanceView, {
            listenEnabled: true, listenProvider: 'gemini', speakEnabled: true, speakProvider: 'gemini',
        });
        expect(bothSame.mode).toBe('single');
        expect(bothSame.entries).toHaveLength(1);
        expect(bothSame.entries[0].role).toBe('shared');
        expect(bothSame.entries[0].quota.provider).toBe('gemini');

        // Both use different APIs with quotas (soniox + gemini) -> dual
        const bothDiff = TierPolicy.resolveActiveTopBarQuotas(balanceView, {
            listenEnabled: true, listenProvider: 'soniox', speakEnabled: true, speakProvider: 'gemini',
        });
        expect(bothDiff.mode).toBe('dual');
        expect(bothDiff.entries.map((e) => [e.role, e.quota.provider])).toEqual([
            ['listen', 'soniox'],
            ['speak', 'gemini'],
        ]);
    });

    it('detects active Gemini subscription while on Premium tier and deduplicates per subscription cycle', () => {
        const mem = new Map();
        const storage = { getItem: (k) => (mem.has(k) ? mem.get(k) : null), setItem: (k, v) => mem.set(k, v) };
        const nowMs = Date.parse('2026-12-17T00:00:00Z');
        const balance = {
            prepaid_balance: 500,
            gemini_summary: {
                price_per_second: 0.25,
                subscriptions: [{
                    subscription_id: 99,
                    period: 'daily',
                    plan_name: 'Gemini Medium Plan',
                    remaining_credits: 7200,
                    quota_credits: 7200,
                    expires_at: '2027-01-16T00:00:00Z',
                }],
            },
        };
        const first = TierPolicy.detectSubscriptionSwitchPrompt({
            balance, listenProvider: 'soniox', speakProvider: 'qwen', speakEnabled: true, storage, nowMs,
        });
        expect(first.shouldPrompt).toBe(true);
        expect(first.listenIsPremium).toBe(true);
        expect(first.speakIsPremium).toBe(true);

        TierPolicy.markSubscriptionSwitchSeen(storage, first.subKey);
        const second = TierPolicy.detectSubscriptionSwitchPrompt({
            balance, listenProvider: 'soniox', speakProvider: 'qwen', speakEnabled: true, storage, nowMs,
        });
        expect(second.shouldPrompt).toBe(false);

        // Already on Standard -> no prompt
        const onStandard = TierPolicy.detectSubscriptionSwitchPrompt({
            balance, listenProvider: 'gemini', speakProvider: 'gemini', speakEnabled: true, storage: null, nowMs,
        });
        expect(onStandard.shouldPrompt).toBe(false);
    });

    it('builds exhaustion funnels for Premium and Standard (Free/Medium/Large) and never recommends Local', () => {
        const prem = TierPolicy.buildExhaustionPlan({
            exhaustedTier: 'premium',
            hasPurchaseUrl: true,
            hasInvite: true,
        });
        expect(prem.actions.map((a) => a.id)).toEqual(['switch_standard', 'top_up']);

        const freePlan = TierPolicy.buildExhaustionPlan({
            exhaustedTier: 'standard',
            geminiBalance: { subscriptions: [], free: { pools: [{ period: 'daily', remaining: 0 }] } },
            hasPurchaseUrl: true,
            hasInvite: true,
        });
        expect(freePlan.geminiPlan).toBe('free');
        expect(freePlan.actions.map((a) => a.id)).toEqual(['subscribe_gemini', 'invite']);

        const medPlan = TierPolicy.buildExhaustionPlan({
            exhaustedTier: 'standard',
            geminiBalance: { subscriptions: [{ period: 'daily', upgrade_tier: 1, quota_credits: 7200, remaining_credits: 0 }] },
            hasPurchaseUrl: true,
            hasInvite: true,
        });
        expect(medPlan.geminiPlan).toBe('medium');
        expect(medPlan.actions.map((a) => a.id)).toEqual(['upgrade_large', 'top_up', 'invite']);

        const largePlan = TierPolicy.buildExhaustionPlan({
            exhaustedTier: 'standard',
            geminiBalance: { subscriptions: [{ period: 'daily', upgrade_tier: 2, quota_credits: 14400, remaining_credits: 0 }] },
            hasPurchaseUrl: true,
            hasInvite: true,
        });
        expect(largePlan.geminiPlan).toBe('large');
        expect(largePlan.actions.map((a) => a.id)).toEqual(['top_up', 'invite']);

        for (const plan of [prem, freePlan, medPlan, largePlan]) {
            expect(plan.actions.some((a) => a.id.includes('local'))).toBe(false);
        }
    });

    it('formats Soniox v5 sunset notice in parentheses across zh and en locales', () => {
        const SettingsPolicy = require('../../static/js/settings-policy.js');
        const i18n = require('../../static/i18n.js');
        const makeT = (lang) => (key, vars = {}) => {
            let text = i18n.MESSAGES[lang][key] || key;
            for (const [k, v] of Object.entries(vars)) text = text.replace(`{${k}}`, String(v));
            return text;
        };
        const v5 = { id: 'stt-rt-v5', label: 'Soniox STT v5', latest: false, sunset_date: '2027-01-31' };
        expect(SettingsPolicy.formatProviderModelLabel(v5, { t: makeT('zh'), lang: 'zh' }))
            .toBe('Soniox STT v5（将于2027年1月31日下线）');
        expect(SettingsPolicy.formatProviderModelLabel(v5, { t: makeT('en'), lang: 'en' }))
            .toBe('Soniox STT v5 (retiring January 31, 2027)');
        expect(SettingsPolicy.defaultProviderModel({
            soniox: {
                current: 'stt-rt-v5',
                default: 'stt-rt-v5',
                options: [
                    { id: 'stt-rt-v6', label: 'Soniox STT v6', latest: true },
                    v5,
                ],
            },
        }, 'soniox')).toBe('stt-rt-v5');
    });
});

describe('Settings 6.0.0 UI/UX redesign', () => {
    it('shows 3-tier cards, nav tier badges, Customize toggle, and puts local translation mode in Self-hosted models tab', async () => {
        const page = await createPageHarness({
            page: 'settings',
            uiConfig: {
                provider: 'soniox',
                mode: 'relay',
                relay_available: true,
                logged_in: true,
                translation_ui_mode: 'accurate',
            },
            fetch: async (url, req = {}) => {
                if (url === '/speak/config') {
                    return {
                        ok: true,
                        status: 200,
                        json: async () => ({
                            config: { enabled: true, asr_provider: 'qwen', mode: 'translate' },
                            status: { state: 'idle' },
                            env: { local_asr_ready: false, local_mt_ready: false },
                        }),
                    };
                }
                return defaultFetchResponse(url, {
                    ...req,
                    uiConfig: {
                        provider: 'soniox',
                        mode: 'relay',
                        relay_available: true,
                        logged_in: true,
                        translation_ui_mode: 'accurate',
                    },
                });
            },
        });
        try {
            const doc = page.document;
            // Nav tier badges & customized dot (accurate != soniox default hybrid)
            expect(doc.getElementById('navListenTierBadge').textContent).toBe('Premium');
            expect(doc.getElementById('navListenTierBadge').classList.contains('is-customized')).toBe(true);
            expect(doc.getElementById('listenCustomizedDot').hidden).toBe(false);

            // Cloud subfields collapsed until Customize is clicked; hosted mode NEVER shows missing-key pill
            expect(doc.getElementById('listenCloudSubfields').hidden).toBe(true);
            expect(doc.getElementById('listenLocalStatusBanner').hidden).toBe(true);
            doc.getElementById('listenCustomizeBtn').click();
            expect(doc.getElementById('listenCloudSubfields').hidden).toBe(false);

            // Switch to Local -> Customize hides, Local status banner shows Not ready + one-click jump to Self-hosted models tab
            doc.querySelector('#listenProviderSeg [data-val="local"]').click();
            expect(doc.getElementById('listenCustomizeBtn').hidden).toBe(true);
            expect(doc.getElementById('listenCloudSubfields').hidden).toBe(true);
            expect(doc.getElementById('navListenTierBadge').textContent).toBe('Local');
            const banner = doc.getElementById('listenLocalStatusBanner');
            expect(banner.hidden).toBe(false);
            const jumpBtn = banner.querySelector('.env-pill-action-btn');
            expect(jumpBtn).not.toBeNull();
            jumpBtn.click();
            expect(doc.getElementById('pageModels').classList.contains('active')).toBe(true);
            // Local translation mode lives inside Self-hosted models tab
            expect(doc.querySelector('#pageModels #localTranslationModeHost .custom-select')).not.toBeNull();
        } finally {
            page.close();
        }
    });

    it('shows BYOK missing-key pill with jump to Account ONLY in direct mode, never in relay mode', async () => {
        const page = await createPageHarness({
            page: 'settings',
            uiConfig: {
                provider: 'soniox',
                mode: 'direct',
                relay_available: true,
                env_key_present: { soniox: false, gemini: false },
            },
            fetch: async (url, req = {}) => defaultFetchResponse(url, {
                ...req,
                uiConfig: {
                    provider: 'soniox',
                    mode: 'direct',
                    relay_available: true,
                    env_key_present: { soniox: false, gemini: false },
                },
            }),
        });
        try {
            const doc = page.document;
            const banner = doc.getElementById('listenLocalStatusBanner');
            expect(banner.hidden).toBe(false);
            expect(banner.textContent).toContain('Soniox');
            const jumpBtn = banner.querySelector('.env-pill-action-btn');
            expect(jumpBtn).not.toBeNull();
            jumpBtn.click();
            expect(doc.getElementById('pageAccount').classList.contains('active')).toBe(true);
        } finally {
            page.close();
        }
    });
});

describe('Main window 6.0.0 Quick Settings, Dual-Stream Debounce & Migration Card', () => {
    it('opens Quick Settings popover and debounces simultaneous Listen + Speak Gemini exhaustion into one toast', async () => {
        const hostedConfig = {
            provider: 'gemini',
            translation_ui_mode: 'fast',
            relay_available: true,
            server_url: 'https://relay.example',
            mode: 'relay',
            logged_in: true,
            credits_purchase_url: 'https://shop.example/store',
        };
        const page = await createPageHarness({
            initialUiConfig: hostedConfig,
            uiConfig: hostedConfig,
            featurePacks: { vrchat: true },
            localStorage: {
                'subtitleServer.v1': JSON.stringify({ mode: 'relay', modeChosen: true, token: 'relay-token' }),
                'featurePacks.v1': JSON.stringify({ version: 1, confirmed: true, enabled: { vrchat: true } }),
            },
            fetch: async (url, req = {}) => {
                const parsed = new URL(String(url), 'http://localhost/');
                if (parsed.pathname === '/account/balance') {
                    return {
                        ok: true,
                        status: 200,
                        json: async () => ({
                            provider: 'gemini',
                            prepaid_balance: 0,
                            price_per_second: 0.25,
                            subscriptions: [{
                                period: 'daily',
                                upgrade_tier: 1,
                                plan_name: 'Gemini Medium Plan',
                                remaining_credits: 0,
                                quota_credits: 7200,
                            }],
                            free: { pools: [] },
                        }),
                    };
                }
                return defaultFetchResponse(url, { ...req, uiConfig: hostedConfig, featurePacks: { vrchat: true } });
            },
        });
        try {
            const doc = page.document;
            // 5.x -> 6.0.0 migration card shown for existing user (had subtitleServer.v1)
            expect(doc.getElementById('v6MigrationDialog').hidden).toBe(false);
            doc.getElementById('v6MigrationOkBtn').click();
            expect(doc.getElementById('v6MigrationDialog').hidden).toBe(true);
            expect(page.window.localStorage.getItem(TierPolicy.MIGRATION_NOTICE_KEY)).toBe('1');

            // Quick settings button has been removed from the main sidebar
            expect(doc.getElementById('quickSettingsButton')).toBeNull();

            // Emit simultaneous Listen + Speak exhaustion on Standard (Gemini Medium)
            await page.emitFrame({ type: 'session_disconnected', code: 'billing_exhausted', relay_terminal: true });
            await page.emitFrame({ type: 'speak_billing_exhausted', provider: 'gemini', message: 'Quota exhausted' });
            await page.flush(8);

            const toasts = doc.querySelectorAll('#toast .toast');
            expect(toasts).toHaveLength(1);
            expect(toasts[0].textContent).toContain('Medium plan daily quota used up');
            expect(toasts[0].textContent).toContain('Upgrade to Large (16h/day)');
            expect(toasts[0].textContent).not.toContain('Local');
        } finally {
            page.close();
        }
    });

    it('shows Speak Customize button only for Gemini and places sleep sliders cleanly', async () => {
        const page = await createPageHarness({
            page: 'settings',
            featurePacks: { vrchat: true },
            uiConfig: {
                provider: 'gemini',
                mode: 'relay',
                relay_available: true,
                llm_refine_available: true,
                provider_models: {
                    gemini: {
                        current: 'gemini-a',
                        default: 'gemini-a',
                        options: [
                            { id: 'gemini-a', label: 'Gemini A' },
                            { id: 'gemini-b', label: 'Gemini B' },
                        ],
                    },
                },
            },
        });
        try {
            const doc = page.document;

            // Listen sleep slider shares the same tile-grid row as auto-restart
            const listenTileGrid = doc.getElementById('listenAutoRestartToggle').closest('.tile-grid');
            expect(listenTileGrid).not.toBeNull();
            expect(listenTileGrid.contains(doc.getElementById('listenSleepSilenceTile'))).toBe(true);

            // Speak sleep slider sits in the VRChat Chatbox card right after its 2x2 tile-grid
            const speakChatboxCard = doc.getElementById('speakChatboxCardTitle').closest('.card');
            expect(speakChatboxCard).not.toBeNull();
            const speakSleepTile = doc.getElementById('speakSleepSilenceTile');
            expect(speakChatboxCard.contains(speakSleepTile)).toBe(true);
            expect(speakSleepTile.closest('.tile-grid')).toBeNull();

            // Speak Customize button is hidden on Qwen and Self-hosted, shown ONLY on Gemini
            const customizeBtn = doc.getElementById('speakCustomizeBtn');
            const subfields = doc.getElementById('speakCloudSubfields');
            expect(customizeBtn.hidden).toBe(true);
            expect(subfields.hidden).toBe(true);

            doc.getElementById('speakAsrGeminiBtn').click();
            expect(customizeBtn.hidden).toBe(false);
            expect(subfields.hidden).toBe(true);

            customizeBtn.click();
            expect(subfields.hidden).toBe(false);
            expect(doc.getElementById('speakGeminiTransModeHost').children.length).toBeGreaterThan(0);
            expect(doc.getElementById('speakModelRow').hidden).toBe(false);

            doc.getElementById('speakAsrSelfHostedBtn').click();
            expect(customizeBtn.hidden).toBe(true);
            expect(subfields.hidden).toBe(true);
        } finally {
            page.close();
        }
    });

    it('never flashes BYOK missing-key pills on hosted startup while mode is still settling', async () => {
        const page = await createPageHarness({
            page: 'settings',
            featurePacks: { vrchat: true },
            localStorage: {
                'subtitleServer.v1': JSON.stringify({
                    mode: 'relay',
                    modeChosen: true,
                    servers: { 'https://relay.example': { token: 'ss_tok' } },
                }),
            },
            uiConfig: {
                provider: 'soniox',
                mode: 'direct', // backend initial default before startup /setup settles
                relay_available: true,
                server_url: 'https://relay.example',
                server_official_url: 'https://relay.example',
                logged_in: false,
            },
        });
        try {
            const doc = page.document;
            expect(doc.getElementById('speakSelfHostedPills').hidden).toBe(true);
            expect(doc.getElementById('listenLocalStatusBanner').hidden).toBe(true);
            expect(doc.getElementById('accountByokSection').hidden).toBe(true);
        } finally {
            page.close();
        }
    });

    it('renders full Listen translation language controls, moves display options to Output, and restores Soniox features after switching back from Gemini', async () => {
        let serverProvider = 'soniox';
        const makeUiConfig = (provider) => ({
            provider,
            mode: 'relay',
            relay_available: true,
            logged_in: true,
            translation_mode: provider === 'gemini' ? 'one_way' : 'one_way',
            translation_target_lang: 'zh',
            target_lang_1: 'en',
            target_lang_2: 'zh',
            soniox_diarization_available: true,
            speaker_diarization_enabled: provider === 'soniox',
            interrupt_repair_supported: provider === 'soniox',
            capabilities: {
                segment_mode: provider === 'soniox',
                speaker_diarization: provider === 'soniox',
                two_way_translation: provider !== 'gemini',
            },
            provider_languages: {
                soniox: ['en', 'zh', 'ja'],
                gemini: ['en', 'zh', 'ja'],
            },
        });
        const page = await createPageHarness({
            page: 'settings',
            featurePacks: { vrchat: true },
            uiConfig: makeUiConfig('soniox'),
            localStorage: {
                'subtitleServer.v1': JSON.stringify({
                    mode: 'relay',
                    modeChosen: true,
                    token: 'ss_tok',
                }),
            },
            fetch: async (url, req = {}) => {
                if (url === '/setup' && req.method === 'POST') {
                    const body = JSON.parse(req.body || '{}');
                    serverProvider = body.provider || serverProvider;
                    return {
                        ok: true,
                        status: 200,
                        json: async () => ({ status: 'ok', provider: serverProvider }),
                    };
                }
                if (url === '/ui-config') {
                    return {
                        ok: true,
                        status: 200,
                        json: async () => makeUiConfig(serverProvider),
                    };
                }
                return defaultFetchResponse(url, { ...req, uiConfig: makeUiConfig(serverProvider), featurePacks: { vrchat: true } });
            },
        });
        try {
            const doc = page.document;

            // 1. Subtitle flow & Speaker labels live in Output tab ("Display & appearance"), NOT Listen tab
            const pageOutput = doc.getElementById('pageOutput');
            const pageListen = doc.getElementById('pageListen');
            expect(pageOutput.contains(doc.getElementById('listenFlowDirSeg'))).toBe(true);
            expect(pageOutput.contains(doc.getElementById('listenSpeakerLabelsTile'))).toBe(true);
            expect(pageListen.contains(doc.getElementById('listenFlowDirSeg'))).toBe(false);
            expect(pageListen.contains(doc.getElementById('listenSpeakerLabelsTile'))).toBe(false);

            // 2. Full Listen translation language controls: none / one_way / two_way
            expect(doc.getElementById('listenLangModeTwoWayBtn').hidden).toBe(false);
            expect(doc.getElementById('listenOneWayLangRow').hidden).toBe(false);
            expect(doc.getElementById('listenTwoWayLangRow').hidden).toBe(true);
            doc.getElementById('listenLangModeTwoWayBtn').click();
            expect(doc.getElementById('listenOneWayLangRow').hidden).toBe(true);
            expect(doc.getElementById('listenTwoWayLangRow').hidden).toBe(false);
            expect(doc.querySelector('#listenTargetLang1Host .custom-select')).not.toBeNull();
            expect(doc.querySelector('#listenTargetLang2Host .custom-select')).not.toBeNull();

            // 3. Switch Soniox -> Gemini and save (updates serverProvider + uiConfig to Gemini)
            doc.getElementById('listenProviderGeminiBtn').click();
            expect(doc.getElementById('listenLangModeTwoWayBtn').hidden).toBe(true);
            expect(doc.getElementById('listenSegmentModeRow').hidden).toBe(true);
            expect(doc.getElementById('listenInterruptRepairRow').hidden).toBe(true);
            expect(doc.getElementById('listenSpeakerLabelsToggle').disabled).toBe(true);
            doc.getElementById('unsavedSaveBtn').click();
            await page.flush(10);
            expect(serverProvider).toBe('gemini');

            // 4. Switch Gemini -> Soniox and save -> refreshed /ui-config MUST restore all Soniox-only features
            doc.getElementById('listenProviderSonioxBtn').click();
            doc.getElementById('unsavedSaveBtn').click();
            await page.flush(10);
            expect(serverProvider).toBe('soniox');
            expect(doc.getElementById('listenSpeakerLabelsToggle').disabled).toBe(false);
            expect(doc.getElementById('listenSegmentModeRow').hidden).toBe(false);
            expect(doc.getElementById('listenInterruptRepairRow').hidden).toBe(false);
            expect(doc.getElementById('listenLangModeTwoWayBtn').hidden).toBe(false);
        } finally {
            page.close();
        }
    });
});
