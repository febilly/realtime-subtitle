const { createPageHarness } = require('./helpers/page-harness');

describe('full-page reset-all controller wiring', () => {
    it('confirms, clears browser state, requests shutdown, and closes standalone settings', async () => {
        const page = await createPageHarness({ page: 'settings' });
        const realWindowClose = page.window.close.bind(page.window);
        const closeSpy = vi.fn();
        page.window.close = closeSpy;
        try {
            page.window.localStorage.setItem('reset-test', 'local');
            page.window.sessionStorage.setItem('reset-test', 'session');

            const confirm = vi.spyOn(page.window, 'confirm').mockReturnValue(true);
            page.document.getElementById('aboutResetBtn').click();
            expect(confirm).toHaveBeenCalledWith(expect.stringContaining('clear all settings'));
            await page.flush(12);

            expect(page.window.localStorage.getItem('reset-test')).toBeNull();
            expect(page.window.sessionStorage.getItem('reset-test')).toBeNull();
            expect(page.fetchCalls.some(([url, options]) => (
                new URL(String(url), 'http://localhost/').pathname === '/shutdown'
                && options.method === 'POST'
            ))).toBe(true);
            expect(closeSpy).toHaveBeenCalledOnce();
        } finally {
            page.window.close = realWindowClose;
            page.close();
        }
    });
});
