const fs = require('node:fs');
const path = require('node:path');
const { JSDOM, VirtualConsole } = require('jsdom');
const { createPageHarness, defaultFetchResponse, flushTasks } = require('./helpers/page-harness');

const REPO_ROOT = path.resolve(__dirname, '..', '..');
const STATIC_ROOT = path.join(REPO_ROOT, 'static');

async function createCleanFreshPage(options = {}) {
    const html = fs.readFileSync(path.join(STATIC_ROOT, 'index.html'), 'utf8');
    const dom = new JSDOM(html, {
        url: 'http://localhost/',
        runScripts: 'outside-only',
        pretendToBeVisual: true,
        virtualConsole: new VirtualConsole(),
    });
    const sockets = [];
    class StubSocket {
        constructor(url) {
            this.url = url;
            this.readyState = 1;
            sockets.push(this);
            queueMicrotask(() => this.onopen && this.onopen());
        }
        send() {}
        close() { this.readyState = 3; }
    }
    StubSocket.OPEN = 1;
    StubSocket.CLOSED = 3;
    dom.window.WebSocket = StubSocket;
    dom.window.XMLHttpRequest = class {
        open() {}
        setRequestHeader() {}
        send() {
            this.status = 200;
            this.responseText = '{"store":{}}';
            if (this.onload) this.onload();
        }
    };
    const fetchCalls = [];
    dom.window.fetch = async (url, req = {}) => {
        fetchCalls.push([url, req]);
        return defaultFetchResponse(url, { ...options, ...req });
    };
    dom.window.open = () => null;
    dom.window.scrollTo = () => {};
    dom.window.matchMedia = () => ({ matches: false, addListener() {}, removeListener() {} });
    dom.window.kuromoji = {
        builder: () => ({ build: (cb) => cb(null, { tokenize: () => [] }) }),
    };
    dom.window.__INITIAL_UI_CONFIG__ = options.initialUiConfig || {};
    for (const script of dom.window.document.querySelectorAll('script[src]')) {
        const src = script.getAttribute('src');
        if (!src || src.includes('kuromoji/kuromoji.js')) continue;
        const filename = path.join(STATIC_ROOT, src.replace(/^\//, ''));
        const source = fs.readFileSync(filename, 'utf8');
        dom.window.eval(`${source}\n//# sourceURL=${filename.replace(/\\/g, '/')}`);
    }
    await flushTasks(15);
    return {
        dom,
        window: dom.window,
        document: dom.window.document,
        fetchCalls,
        sockets,
        flush: flushTasks,
        close() {
            for (const s of sockets) s.onclose = null;
            dom.window.close();
        },
    };
}

describe('full-page feature packs wiring', () => {
    it('shows empty picker on brand-new open-source startup and hides disabled packs until selected', async () => {
        const page = await createCleanFreshPage();
        try {
            const doc = page.document;
            expect(doc.getElementById('featurePackDialog').hidden).toBe(false);
            expect(doc.getElementById('featurePackOverlay').hidden).toBe(false);

            const checkboxes = [...doc.querySelectorAll('#featurePackList .feature-pack-checkbox')];
            expect(checkboxes.map((cb) => cb.value)).toEqual(['vrchat', 'learning', 'obs', 'transcript']);
            expect(checkboxes.every((cb) => !cb.checked)).toBe(true);

            expect(doc.getElementById('oscTranslationButton').hidden).toBe(true);
            expect(doc.getElementById('vrOverlayButton').hidden).toBe(true);
            expect(doc.getElementById('furiganaButton').hidden).toBe(true);

            // Confirm without checking anything
            doc.getElementById('featurePackConfirmButton').click();
            await page.flush(10);
            expect(doc.getElementById('featurePackDialog').hidden).toBe(true);
            expect(JSON.parse(page.window.localStorage.getItem('featurePacks.v1'))).toMatchObject({
                version: 1,
                confirmed: true,
                isUpgrade: false,
                enabled: { vrchat: false, learning: false, obs: false, transcript: false },
            });
        } finally {
            page.close();
        }
    });

    it('pre-ticks upgrade packs and preserves main-window preferences when packs are toggled in standalone settings', async () => {
        const page = await createPageHarness({
            localStorage: {
                vrOverlayEnabled: 'true',
            },
            sessionStorage: {
                furiganaEnabled: 'true',
            },
        });
        try {
            const doc = page.document;
            // Upgrade detected via createPageHarness localStorage keys -> picker opens pre-ticked
            expect(doc.getElementById('featurePackDialog').hidden).toBe(false);
            const checked = Object.fromEntries(
                [...doc.querySelectorAll('#featurePackList .feature-pack-checkbox')].map((cb) => [cb.value, cb.checked]),
            );
            expect(checked).toEqual({
                vrchat: true,
                learning: true,
                obs: false,
                transcript: false,
            });
            expect(doc.getElementById('oscTranslationButton').hidden).toBe(false);
            expect(doc.getElementById('furiganaButton').hidden).toBe(false);
            expect(doc.getElementById('furiganaButton').classList.contains('active')).toBe(true);

            // Confirm with default upgrade selection
            doc.getElementById('featurePackConfirmButton').click();
            await page.flush(10);
            expect(doc.getElementById('featurePackDialog').hidden).toBe(true);

            const settings = await createPageHarness({
                page: 'settings',
                url: 'http://localhost/settings#about',
                featurePacks: checked,
            });
            const closeSettings = vi.spyOn(settings.window, 'close').mockImplementation(() => {});
            const settingsDoc = settings.document;
            const learningBox = () => settingsDoc.querySelectorAll('#aboutPacksList input')[1];
            try {
                learningBox().click();
                settingsDoc.getElementById('unsavedDiscardBtn').click();
                expect(settings.window.SettingsApp.isDirty()).toBe(false);

                const setPack = async (id, enabled) => {
                    const index = ['vrchat', 'learning', 'obs', 'transcript'].indexOf(id);
                    const box = settingsDoc.querySelectorAll('#aboutPacksList input')[index];
                    expect(box.checked).toBe(!enabled);
                    box.click();
                    settingsDoc.getElementById('unsavedConfirmBtn').click();
                    await settings.flush();
                    const last = settings.fetchCalls.filter(([url, init]) => url === '/feature-packs' && init?.method === 'POST').at(-1);
                    await page.emitFrame({ type: 'feature_packs', ...JSON.parse(last[1].body) });
                };

                // Turn Learning off -> hides furiganaButton, preserves sessionStorage
                await setPack('learning', false);
                expect(doc.getElementById('furiganaButton').hidden).toBe(true);
                expect(doc.getElementById('furiganaButton').classList.contains('active')).toBe(false);
                expect(page.window.sessionStorage.getItem('furiganaEnabled')).toBe('true');

                // Re-enable Learning -> restores furiganaButton & active state
                await setPack('learning', true);
                expect(doc.getElementById('furiganaButton').hidden).toBe(false);
                expect(doc.getElementById('furiganaButton').classList.contains('active')).toBe(true);

                // Turn VRChat off -> hides VRChat UI & sends stop requests without wiping vrOverlayEnabled
                await setPack('vrchat', false);
                expect(doc.getElementById('oscTranslationButton').hidden).toBe(true);
                expect(doc.getElementById('vrOverlayButton').hidden).toBe(true);
                expect(page.window.localStorage.getItem('vrOverlayEnabled')).toBe('true');

                const packPosts = settings.fetchCalls.filter(([url, opts]) => (
                    new URL(String(url), 'http://localhost/').pathname === '/feature-packs'
                    && opts && opts.method === 'POST'
                ));
                expect(packPosts.length).toBeGreaterThanOrEqual(2);
                const lastBody = JSON.parse(packPosts.at(-1)[1].body);
                expect(lastBody).toEqual({
                    packs: { vrchat: false, learning: true, obs: false, transcript: false },
                });
            } finally {
                closeSettings.mockRestore();
                settings.close();
            }
        } finally {
            page.close();
        }
    });

    it('in hosted mode waits until login before showing feature packs picker', async () => {
        const hostedConfig = {
            relay_available: true,
            server_url: 'https://relay.example',
            mode: 'relay',
            logged_in: false,
            setup_required: true,
        };
        const page = await createPageHarness({
            initialUiConfig: hostedConfig,
            uiConfig: hostedConfig,
            loginCodePayload: {
                success: true,
                api_key: 'relay-token',
                display_name: 'Test User',
                trust_rank: 'user',
            },
        });
        try {
            const doc = page.document;
            expect(doc.getElementById('loginPanel').hidden).toBe(false);
            expect(doc.getElementById('featurePackDialog').hidden).toBe(true);

            doc.getElementById('loginManualToggle').click();
            const input = doc.getElementById('loginUserInput');
            input.value = 'one-time-code';
            input.dispatchEvent(new page.window.Event('input', { bubbles: true }));
            doc.getElementById('loginPrimaryButton').click();
            await page.flush(20);

            expect(doc.getElementById('loginPanel').hidden).toBe(true);
            expect(doc.getElementById('featurePackDialog').hidden).toBe(false);
        } finally {
            page.close();
        }
    });

    it('in hosted mode shows feature packs picker once when switching to own-key/direct mode', async () => {
        const hostedConfig = {
            relay_available: true,
            server_url: 'https://relay.example',
            mode: 'relay',
            logged_in: false,
            setup_required: true,
        };
        const page = await createPageHarness({
            initialUiConfig: hostedConfig,
            uiConfig: hostedConfig,
        });
        try {
            const doc = page.document;
            expect(doc.getElementById('featurePackDialog').hidden).toBe(true);

            doc.getElementById('loginModeBackButton').click();
            await page.flush(15);
            expect(doc.getElementById('ownKeyDialog').hidden).toBe(false);
            expect(doc.getElementById('featurePackDialog').hidden).toBe(true);

            doc.getElementById('ownKeyApiKeyInput').value = 'sk-test-key';
            doc.getElementById('ownKeyConfirmButton').click();
            await page.flush(20);
            expect(doc.getElementById('featurePackDialog').hidden).toBe(false);
        } finally {
            page.close();
        }
    });
});
