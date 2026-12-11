const { createPageHarness } = require('./helpers/page-harness');

describe('full-page settings and controls smoke', () => {
    it('opens standalone settings and uses the main window controls', async () => {
        const page = await createPageHarness({ autoRestartEnabled: false });
        try {
            page.document.getElementById('settingsButton').click();
            expect(page.openedSettings()).toEqual(['listen']);
            expect(page.document.getElementById('settingsPanel')).toBeNull();

            const translationButton = page.document.getElementById('translationLangButton');
            translationButton.click();
            const languagePopover = page.document.querySelector('.lang-popover');
            expect(languagePopover).not.toBeNull();
            expect(languagePopover.style.display).toBe('block');
            expect(languagePopover.querySelectorAll('.translation-mode-control .segmented-option')).toHaveLength(3);
            languagePopover.querySelector('.custom-select[data-role="target"] .custom-select-button').click();
            const providerLanguages = [...page.document.querySelectorAll(
                '.custom-select-menu .custom-select-option[data-section="all"]',
            )].map((row) => row.dataset.code);
            expect(providerLanguages).toEqual(['en', 'zh', 'ja']);
            translationButton.click();
            expect(languagePopover.style.display).toBe('none');

            expect(page.document.body.classList.contains('dark-theme')).toBe(true);
            page.document.getElementById('themeToggle').click();
            expect(page.document.body.classList.contains('dark-theme')).toBe(false);
            expect(page.window.localStorage.getItem('theme')).toBe('light');

            page.document.getElementById('displayModeButton').click();
            expect(page.window.localStorage.getItem('displayMode')).toBe('original');

            const furiganaButton = page.document.getElementById('furiganaButton');
            furiganaButton.click();
            expect(furiganaButton.classList.contains('active')).toBe(true);
            expect(page.window.sessionStorage.getItem('furiganaEnabled')).toBe('true');
        } finally {
            page.close();
        }
    });
});
