const { createPageHarness, defaultFetchResponse } = require('./helpers/page-harness');

async function createSettingsPage(uiConfig, options = {}) {
    const featurePacks = options.featurePacks || { vrchat: true };
    return createPageHarness({
        page: 'settings',
        featurePacks,
        uiConfig,
        fetch: async (url, req = {}) => defaultFetchResponse(url, {
            ...req,
            uiConfig,
            featurePacks,
        }),
    });
}

describe('BYOK provider tags and Speak hotwords toggle', () => {
    const cloudTags = [
        'listenTierTagPremium', 'listenTierTagStandard',
        'speakTierTagPremium', 'speakTierTagStandard',
    ];
    const localTags = ['listenTierTagLocal', 'speakTierTagLocal'];

    it('hides payg/subscription tags in BYOK direct mode and keeps only the local tag', async () => {
        const page = await createSettingsPage({
            provider: 'soniox',
            mode: 'direct',
            relay_available: true,
            env_key_present: { soniox: true, gemini: true },
        });
        try {
            const doc = page.document;
            for (const id of cloudTags) expect(doc.getElementById(id).hidden).toBe(true);
            for (const id of localTags) expect(doc.getElementById(id).hidden).toBe(false);
        } finally {
            page.close();
        }
    });

    it('hides cloud tags when no relay server URL is configured, even if a relay mode is stored', async () => {
        const page = await createSettingsPage({
            provider: 'soniox',
            mode: 'relay',
            relay_available: false,
            server_url: '',
        });
        try {
            const doc = page.document;
            for (const id of cloudTags) expect(doc.getElementById(id).hidden).toBe(true);
            for (const id of localTags) expect(doc.getElementById(id).hidden).toBe(false);
        } finally {
            page.close();
        }
    });

    it('keeps all billing tags in hosted relay mode', async () => {
        const page = await createSettingsPage({
            provider: 'soniox',
            mode: 'relay',
            relay_available: true,
            server_url: 'https://relay.example',
            logged_in: true,
        });
        try {
            const doc = page.document;
            for (const id of [...cloudTags, ...localTags]) {
                expect(doc.getElementById(id).hidden).toBe(false);
            }
        } finally {
            page.close();
        }
    });

    it('shows the hotwords toggle only for the Qwen provider and defaults to enabled', async () => {
        const page = await createSettingsPage({
            provider: 'soniox',
            mode: 'relay',
            relay_available: true,
            server_url: 'https://relay.example',
            logged_in: true,
        });
        try {
            const doc = page.document;
            const toggle = doc.getElementById('speakHotwordsEnabledToggle');
            const input = doc.getElementById('speakHotwordsInput');
            expect(toggle.checked).toBe(true);
            expect(toggle.closest('[hidden]')).toBeNull();
            expect(input.closest('[hidden]')).toBeNull();

            doc.getElementById('speakAsrSelfHostedBtn').click();
            expect(doc.getElementById('speakMoreDetails').hidden).toBe(false);
            expect(toggle.closest('[hidden]')).toBeNull();
            expect(input.closest('[hidden]')).toBeNull();
            expect(toggle.disabled).toBe(true);
            expect(input.disabled).toBe(true);
            expect(doc.getElementById('speakTailProtectionRange').disabled).toBe(false);

            doc.getElementById('speakAsrGeminiBtn').click();
            expect(doc.getElementById('speakMoreDetails').hidden).toBe(false);
            expect(toggle.disabled).toBe(true);
            expect(input.disabled).toBe(true);
            expect(doc.getElementById('speakVadEnabledToggle').checked).toBe(false);
            expect(doc.getElementById('speakVadEnabledToggle').disabled).toBe(true);
            expect(doc.getElementById('speakVadSilenceRange').disabled).toBe(true);
            expect(doc.getElementById('speakVadThresholdRange').disabled).toBe(true);
            expect(doc.getElementById('speakTailProtectionRange').disabled).toBe(false);
            const periodToggle = doc.getElementById('speakRemoveTrailingPeriodToggle');
            expect(periodToggle).toBeTruthy();
            expect(periodToggle.checked).toBe(false);
            expect(periodToggle.disabled).toBe(false);

            doc.getElementById('speakAsrQwenBtn').click();
            expect(doc.getElementById('speakMoreDetails').hidden).toBe(false);
            expect(toggle.disabled).toBe(false);
            expect(input.disabled).toBe(false);
            expect(doc.getElementById('speakVadEnabledToggle').checked).toBe(true);
            expect(doc.getElementById('speakVadEnabledToggle').disabled).toBe(true);
            expect(periodToggle.disabled).toBe(false);

            toggle.click();
            expect(toggle.checked).toBe(false);
            periodToggle.click();
            expect(periodToggle.checked).toBe(true);
            doc.getElementById('unsavedConfirmBtn').click();
            await page.flush(12);
            const posts = page.fetchCalls.filter(([, req]) => req?.method === 'POST');
            const speakPost = posts.find(([url]) => url === '/speak/config');
            expect(speakPost).toBeTruthy();
            const body = JSON.parse(speakPost[1].body);
            expect(body.hotwords_enabled).toBe(false);
            expect(body.remove_trailing_period).toBe(true);
        } finally {
            page.close();
        }
    });

    it('shows engine cost hints only in hosted mode, with quota prefix and qwen/local copy', async () => {
        const directPage = await createSettingsPage({
            provider: 'soniox',
            mode: 'direct',
            relay_available: true,
            env_key_present: { soniox: true, gemini: true },
        });
        try {
            expect(directPage.document.getElementById('listenEngineCostHint').hidden).toBe(true);
            expect(directPage.document.getElementById('speakEngineCostHint').hidden).toBe(true);
        } finally {
            directPage.close();
        }

        const balancePayload = {
            prepaid_balance: 500,
            provider: 'soniox',
            provider_summaries: {
                soniox: { provider: 'soniox', price_per_second: 1.2, subscriptions: [], free: null },
                gemini: {
                    provider: 'gemini',
                    price_per_second: 0.3,
                    subscriptions: [],
                    free: { pools: [{ period: 'daily', remaining: 100, max_credits: 300 }] },
                },
                qwen: {
                    provider: 'qwen',
                    price_per_second: 0.5,
                    subscriptions: [{ period: 'monthly', remaining_credits: 100, quota_credits: 500 }],
                    free: null,
                },
            },
        };
        const hostedPage = await createPageHarness({
            page: 'settings',
            featurePacks: { vrchat: true },
            balancePayload,
            localStorage: {
                'subtitleServer.v1': JSON.stringify({ mode: 'relay', modeChosen: true, token: 'tok' }),
            },
            uiConfig: {
                provider: 'soniox',
                mode: 'relay',
                relay_available: true,
                server_url: 'https://relay.example',
                logged_in: true,
            },
            fetch: async (url, req = {}) => defaultFetchResponse(url, {
                ...req,
                balancePayload,
                featurePacks: { vrchat: true },
                uiConfig: {
                    provider: 'soniox',
                    mode: 'relay',
                    relay_available: true,
                    server_url: 'https://relay.example',
                    logged_in: true,
                },
            }),
        });
        try {
            await hostedPage.flush(8);
            const doc = hostedPage.document;
            const listenHint = doc.getElementById('listenEngineCostHint');
            const speakHint = doc.getElementById('speakEngineCostHint');
            expect(listenHint.hidden).toBe(false);
            expect(speakHint.hidden).toBe(false);

            // Soniox uses live server price (1.2/s = 72/min, no periodic quota)
            expect(listenHint.textContent).toBe('Uses about 72 credits per minute');
            // Qwen uses live server price + 15/min for LLM (0.5/s = 30 + 15 = 45/min, has subscription quota)
            expect(speakHint.textContent).toBe(
                'Billed only while speaking; silence uses no credits. Uses your plan quota first; after it runs out, uses about 45 credits per minute',
            );

            // Switch Listen to Gemini (0.3/s = 18/min, has free pool -> quota prefix + 18)
            doc.getElementById('listenProviderGeminiBtn').click();
            expect(listenHint.textContent).toBe(
                'Uses your plan quota first; after it runs out, uses about 18 credits per minute',
            );

            // Switch Listen & Speak to Local and verify clickable translation mode link
            doc.getElementById('listenProviderLocalBtn').click();
            expect(listenHint.textContent).toBe(
                'Speech recognition uses no credits. Depending on your translation mode, cloud LLM usage may consume a small amount of credits.',
            );
            doc.getElementById('speakAsrSelfHostedBtn').click();
            expect(speakHint.textContent).toBe(listenHint.textContent);

            const modeLink = listenHint.querySelector('.engine-cost-link');
            expect(modeLink).not.toBeNull();
            expect(modeLink.textContent).toBe('translation mode');
            modeLink.click();
            expect(doc.getElementById('pageModels').classList.contains('active')).toBe(true);
            expect(doc.getElementById('localTranslationModeField').classList.contains('setting-highlight-flash')).toBe(true);
        } finally {
            hostedPage.close();
        }
    });
});
