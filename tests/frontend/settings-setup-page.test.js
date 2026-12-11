const { createPageHarness } = require('./helpers/page-harness');

describe('full-page setup wiring', () => {
    it('pushes an exact direct setup payload for a changed Soniox region', async () => {
        const page = await createPageHarness({
            page: 'settings',
            uiConfig: {
                env_key_present: { soniox: true, gemini: false },
                key_source: 'env',
                mode: 'direct',
                soniox_region: 'us',
                setup_required: false,
            },
        });
        try {
            const region = page.document.getElementById('listenSonioxRegion');
            region.value = 'eu';
            region.dispatchEvent(new page.window.Event('change'));
            const close = vi.spyOn(page.window, 'close').mockImplementation(() => {});
            const beforeSave = page.fetchCalls.length;
            page.document.getElementById('unsavedConfirmBtn').click();
            await page.flush(12);

            const setupCall = page.fetchCalls.slice(beforeSave).find(([url]) => (
                new URL(String(url), 'http://localhost/').pathname === '/setup'
            ));
            expect(setupCall).toBeDefined();
            expect(JSON.parse(setupCall[1].body)).toEqual({
                provider: 'soniox',
                mode: 'direct',
                soniox_region: 'eu',
            });
            expect(close).toHaveBeenCalledOnce();
            close.mockRestore();
        } finally {
            page.close();
        }
    });
});
