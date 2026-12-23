const { createPageHarness } = require('./helpers/page-harness');

function pathOf(url) {
    return new URL(String(url), 'http://localhost/').pathname;
}

describe('full-page theme controller wiring', () => {
    it('defaults to dark theme without a sidebar toggle and synchronizes native window stacking via storage updates', async () => {
        const page = await createPageHarness({
            localStorage: { theme: 'dark' },
            uiConfig: { enable_chroma_theme: true },
        });
        try {
            const windowPosts = () => page.fetchCalls.filter(([url, options]) => (
                pathOf(url) === '/window-on-top' && options && options.method === 'POST'
            ));
            expect(page.document.getElementById('themeToggle')).toBeNull();
            expect(page.document.body.classList.contains('dark-theme')).toBe(true);
            expect(windowPosts()).toHaveLength(1);
            expect(JSON.parse(windowPosts()[0][1].body)).toEqual({ on_top: true });

            page.window.localStorage.setItem('theme', 'chroma');
            page.window.dispatchEvent(new page.window.StorageEvent('storage', {
                key: 'theme',
                newValue: 'chroma',
            }));
            expect(page.document.body.classList.contains('chroma-theme')).toBe(true);
            expect(windowPosts()).toHaveLength(2);
            expect(JSON.parse(windowPosts()[1][1].body)).toEqual({ on_top: false });
        } finally {
            page.close();
        }
    });
});
