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
            expect(toggle.closest('[hidden]')).not.toBeNull();
            expect(input.closest('[hidden]')).not.toBeNull();

            doc.getElementById('speakAsrGeminiBtn').click();
            expect(doc.getElementById('speakMoreDetails').hidden).toBe(true);
            expect(toggle.closest('[hidden]')).not.toBeNull();

            doc.getElementById('speakAsrQwenBtn').click();
            expect(doc.getElementById('speakMoreDetails').hidden).toBe(false);
            expect(toggle.closest('[hidden]')).toBeNull();
            expect(input.closest('[hidden]')).toBeNull();

            toggle.click();
            expect(toggle.checked).toBe(false);
            doc.getElementById('unsavedConfirmBtn').click();
            await page.flush(12);
            const posts = page.fetchCalls.filter(([, req]) => req?.method === 'POST');
            const speakPost = posts.find(([url]) => url === '/speak/config');
            expect(speakPost).toBeTruthy();
            const body = JSON.parse(speakPost[1].body);
            expect(body.hotwords_enabled).toBe(false);
        } finally {
            page.close();
        }
    });
});
