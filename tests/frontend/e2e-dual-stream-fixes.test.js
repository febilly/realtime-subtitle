const { JSDOM } = require('jsdom');
const { createPageHarness } = require('./helpers/page-harness');
const SettingsUI = require('../../static/js/settings-ui.js');
const SpeakUI = require('../../static/js/speak-ui.js');

function getRenderedSubtitleTexts(document) {
    return [...document.querySelectorAll('#subtitleContainer .subtitle-line')]
        .map((el) => el.textContent.trim())
        .filter(Boolean);
}

describe('cross-window storage synchronization in main app', () => {
    it('re-renders subtitle order and resets scroll without error when subtitleFlowDirection changes via storage event', async () => {
        const page = await createPageHarness({
            localStorage: { subtitleFlowDirection: 'up' },
        });
        const uncaughtErrors = [];
        page.window.addEventListener('error', (event) => {
            uncaughtErrors.push(event.error || event.message);
            event.preventDefault();
        });

        try {
            const container = page.document.getElementById('subtitleContainer');
            Object.defineProperty(container, 'scrollHeight', { configurable: true, value: 600 });
            Object.defineProperty(container, 'clientHeight', { configurable: true, value: 200 });

            await page.emitFrame({
                type: 'speak_update',
                utterance_id: 'utt-1',
                source: 'First line.',
                source_language: 'en',
                is_final: true,
            });
            await page.emitFrame({
                type: 'speak_update',
                utterance_id: 'utt-2',
                source: 'Second line.',
                source_language: 'en',
                is_final: true,
            });

            const upOrder = getRenderedSubtitleTexts(page.document);
            expect(upOrder.findIndex((t) => t.includes('First line.'))).toBeLessThan(
                upOrder.findIndex((t) => t.includes('Second line.'))
            );

            // Simulate another window persisting 'down' and broadcasting a storage event
            page.window.localStorage.setItem('subtitleFlowDirection', 'down');
            container.scrollTop = 300;
            page.window.dispatchEvent(new page.window.StorageEvent('storage', {
                key: 'subtitleFlowDirection',
                oldValue: 'up',
                newValue: 'down',
            }));
            await page.flush();

            expect(uncaughtErrors).toEqual([]);
            const downOrder = getRenderedSubtitleTexts(page.document);
            expect(downOrder.findIndex((t) => t.includes('Second line.'))).toBeLessThan(
                downOrder.findIndex((t) => t.includes('First line.'))
            );
            expect(container.scrollTop).toBe(0);

            // Switch back to 'up' via storage event
            page.window.localStorage.setItem('subtitleFlowDirection', 'up');
            container.scrollTop = 0;
            page.window.dispatchEvent(new page.window.StorageEvent('storage', {
                key: 'subtitleFlowDirection',
                oldValue: 'down',
                newValue: 'up',
            }));
            await page.flush();

            expect(uncaughtErrors).toEqual([]);
            const restoredUpOrder = getRenderedSubtitleTexts(page.document);
            expect(restoredUpOrder.findIndex((t) => t.includes('First line.'))).toBeLessThan(
                restoredUpOrder.findIndex((t) => t.includes('Second line.'))
            );
            expect(container.scrollTop).toBe(600);
        } finally {
            page.close();
        }
    });

    it('applies useBundledCjkFont preference via storage event without throwing or syncing back to backend', async () => {
        const page = await createPageHarness({
            localStorage: { useBundledCjkFont: 'false' },
        });
        const uncaughtErrors = [];
        page.window.addEventListener('error', (event) => {
            uncaughtErrors.push(event.error || event.message);
            event.preventDefault();
        });

        try {
            const countFontSyncCalls = () => page.fetchCalls.filter(([url]) => url === '/subtitle-font').length;
            expect(page.document.body.classList.contains('use-bundled-cjk-fonts')).toBe(false);
            const initialFontSyncCount = countFontSyncCalls();

            page.window.localStorage.setItem('useBundledCjkFont', 'true');
            page.window.dispatchEvent(new page.window.StorageEvent('storage', {
                key: 'useBundledCjkFont',
                oldValue: 'false',
                newValue: 'true',
            }));
            await page.flush();

            expect(uncaughtErrors).toEqual([]);
            expect(page.document.body.classList.contains('use-bundled-cjk-fonts')).toBe(true);
            expect(countFontSyncCalls()).toBe(initialFontSyncCount);

            page.window.localStorage.setItem('useBundledCjkFont', 'false');
            page.window.dispatchEvent(new page.window.StorageEvent('storage', {
                key: 'useBundledCjkFont',
                oldValue: 'true',
                newValue: 'false',
            }));
            await page.flush();

            expect(uncaughtErrors).toEqual([]);
            expect(page.document.body.classList.contains('use-bundled-cjk-fonts')).toBe(false);
            expect(countFontSyncCalls()).toBe(initialFontSyncCount);
        } finally {
            page.close();
        }
    });
});

describe('SpeakUI #speakBar state cleanup when hidden', () => {
    function createSpeakBarHarness() {
        const dom = new JSDOM(`<!doctype html><html><body>
            <button id="speakBar" class="speak-bar" type="button" hidden>
                <span class="speak-bar-status-dot"></span>
                <span id="speakBarStatusText"></span>
            </button>
            <button id="speakButton" type="button"></button>
        </body></html>`, { url: 'http://127.0.0.1:8080/' });
        const { document } = dom.window;
        const speakBar = document.getElementById('speakBar');
        const statusText = document.getElementById('speakBarStatusText');
        const ui = SpeakUI.create({
            document,
            window: dom.window,
            storage: dom.window.localStorage,
            settingsUI: SettingsUI,
            button: document.getElementById('speakButton'),
            speakBar,
            t: (key, params) => (params && params.error ? `${key}:${params.error}` : key),
        });
        return { dom, speakBar, statusText, ui };
    }

    it('clears stale error/state classes and status text when hiding #speakBar after an error', () => {
        const { dom, speakBar, statusText, ui } = createSpeakBarHarness();
        try {
            // Enter error state while disabled -> bar becomes visible with is-error and error text
            ui.handleWsFrame({
                type: 'speak_status',
                state: 'error',
                error: 'Mic disconnected',
            });
            expect(speakBar.hidden).toBe(false);
            expect(speakBar.classList.contains('is-error')).toBe(true);
            expect(statusText.textContent).toContain('Mic disconnected');

            // Simulate additional transient state classes before hiding
            speakBar.classList.add('is-speaking', 'is-listening', 'is-paused', 'is-muted', 'is-sending');

            // Clear error while speak is disabled -> bar hides
            ui.handleWsFrame({
                type: 'speak_status',
                state: 'idle',
                error: '',
            });

            expect(speakBar.hidden).toBe(true);
            for (const cls of ['is-error', 'is-speaking', 'is-listening', 'is-paused', 'is-muted', 'is-sending']) {
                expect(speakBar.classList.contains(cls)).toBe(false);
            }
            expect(statusText.textContent).toBe('');

            // Re-enable speak -> bar shows cleanly without stale error class or text
            ui.handleWsFrame({ type: 'speak_config', config: { enabled: true } });
            expect(speakBar.hidden).toBe(false);
            expect(speakBar.classList.contains('is-error')).toBe(false);
            expect(statusText.textContent).not.toContain('Mic disconnected');
        } finally {
            dom.window.close();
        }
    });

    it('clears stale error class and text when VRChat pack disables #speakBar', () => {
        const { dom, speakBar, statusText, ui } = createSpeakBarHarness();
        try {
            ui.handleWsFrame({
                type: 'speak_error',
                code: 'device_lost',
                message: 'Audio device lost',
            });
            expect(speakBar.hidden).toBe(false);
            expect(speakBar.classList.contains('is-error')).toBe(true);
            expect(statusText.textContent).toContain('Audio device lost');

            ui.setVrchatPackEnabled(false);

            expect(speakBar.hidden).toBe(true);
            expect(speakBar.classList.contains('is-error')).toBe(false);
            expect(statusText.textContent).toBe('');
        } finally {
            dom.window.close();
        }
    });
});
