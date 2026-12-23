const { createPageHarness } = require('./helpers/page-harness');

describe('standalone settings controls', () => {
    it('discards unsaved connection mode and provider changes', async () => {
        const page = await createPageHarness({
            page: 'settings',
            uiConfig: {
                relay_available: true,
                provider: 'soniox',
                mode: 'direct',
                env_key_present: { soniox: true, gemini: true },
            },
        });
        try {
            const doc = page.document;
            doc.querySelector('#accountModeSeg [data-val="relay"]').click();
            doc.querySelector('#listenProviderSeg [data-val="gemini"]').click();
            expect(doc.getElementById('accountByokSection').hidden).toBe(true);
            doc.getElementById('unsavedDiscardBtn').click();
            expect(doc.querySelector('#accountModeSeg .active').dataset.val).toBe('direct');
            expect(doc.querySelector('#listenProviderSeg .active').dataset.val).toBe('soniox');
            expect(doc.getElementById('accountByokSection').hidden).toBe(false);
        } finally {
            page.close();
        }
    });

    it('renders the local model pickers and resets an unsaved GPU/CPU device choice', async () => {
        const page = await createPageHarness({
            page: 'settings',
            uiConfig: { provider: 'local', mode: 'direct' },
        });
        try {
            const doc = page.document;
            const picker = doc.getElementById('localAsrDevice');
            expect(doc.getElementById('localInferenceSection').hidden).toBe(false);
            for (const id of ['localInferenceBackend', 'localAsrDevice', 'localEncoderDevice', 'localTranslationDevice']) {
                expect(doc.querySelector(`#${id} .custom-select-button`)).not.toBeNull();
            }
            picker.querySelector('.custom-select-button').click();
            const cpu = [...doc.querySelectorAll('body > .custom-select-menu .custom-select-option')]
                .find((option) => option.textContent === 'CPU');
            cpu.click();
            expect(picker.value).toBe('cpu');
            expect(page.window.SettingsApp.isDirty()).toBe(true);
            doc.getElementById('unsavedDiscardBtn').click();
            expect(picker.value).toBe('auto');
            expect(page.window.SettingsApp.isDirty()).toBe(false);
        } finally {
            page.close();
        }
    });
});
