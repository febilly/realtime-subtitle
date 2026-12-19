const { JSDOM } = require('jsdom');
const SettingsUI = require('../../static/js/settings-ui');
const ThemeController = require('../../static/js/theme-controller');

const pages = [];

function callsTo(fetch, path) {
    return fetch.mock.calls.filter(([url]) => String(url) === path);
}

function createHarness(options = {}) {
    const dom = new JSDOM('<!doctype html><body><button id="toggle"><svg id="icon"><use></use></svg></button></body>');
    pages.push(dom);
    const { document } = dom.window;
    const values = new Map();
    if (options.savedTheme !== undefined) values.set('theme', options.savedTheme);
    const storage = {
        getItem: vi.fn((key) => values.get(key) ?? null),
        setItem: vi.fn((key, value) => values.set(key, String(value))),
    };
    const fetch = options.fetch || vi.fn(async () => ({ ok: true }));
    const setControlIcon = vi.fn();
    const settingsUi = SettingsUI.create({
        document,
        window: dom.window,
        storage,
    });
    const controller = ThemeController.create({
        settingsUi,
        fetch,
        storage,
        toggle: document.getElementById('toggle'),
        themeIcon: document.getElementById('icon'),
        setControlIcon,
    });
    return {
        controller,
        document,
        dom,
        fetch,
        setControlIcon,
        settingsUi,
        storage,
        toggle: document.getElementById('toggle'),
        values,
    };
}

afterEach(() => {
    while (pages.length) pages.pop().window.close();
});

describe('ThemeController lifecycle and theme cycling', () => {
    it('validates its orchestration dependencies and allows an optional toggle', () => {
        expect(() => ThemeController.create()).toThrow(
            'ThemeController.create requires settingsUi',
        );
        const headless = ThemeController.create({
            settingsUi: { getAvailableThemes: () => ['dark', 'light'], applyTheme: () => 'dark' },
            fetch: vi.fn(),
            storage: { getItem: () => null, setItem() {} },
        });
        expect(headless.init()).toBe(true);
        expect(headless.getCurrentTheme()).toBe('dark');
        expect(headless.destroy()).toBe(true);
    });

    it('initializes once, cycles dark/light, and removes its listener on destroy', () => {
        const page = createHarness({ savedTheme: 'light' });

        expect(page.controller.init()).toBe(true);
        expect(page.controller.init()).toBe(false);
        expect(page.controller.getCurrentTheme()).toBe('light');
        expect(page.document.body.classList.contains('dark-theme')).toBe(false);
        expect(page.setControlIcon).toHaveBeenLastCalledWith(
            page.document.getElementById('icon'), 'sun',
        );

        page.toggle.click();
        expect(page.controller.getCurrentTheme()).toBe('dark');
        expect(page.document.body.classList.contains('dark-theme')).toBe(true);
        expect(page.values.get('theme')).toBe('dark');

        expect(page.controller.destroy()).toBe(true);
        expect(page.controller.destroy()).toBe(false);
        page.toggle.click();
        expect(page.controller.getCurrentTheme()).toBe('dark');
    });

    it('preserves the existing disabled-chroma normalization at startup', () => {
        const page = createHarness({ savedTheme: 'chroma' });

        page.controller.init();
        expect(page.controller.getCurrentTheme()).toBe('dark');
        expect(page.values.get('theme')).toBe('dark');
        expect(callsTo(page.fetch, '/window-on-top')).toHaveLength(0);
        expect(JSON.parse(callsTo(page.fetch, '/window-theme')[0][1].body)).toEqual({ dark: true });
    });
});

describe('ThemeController chroma and window-on-top synchronization', () => {
    it('adds chroma to the cycle and de-duplicates identical window state', () => {
        const page = createHarness({ savedTheme: 'dark' });
        page.controller.init();
        page.fetch.mockClear();

        expect(page.controller.setChromaEnabled(true)).toBe('dark');
        expect(page.controller.getAvailableThemes()).toEqual(['dark', 'light', 'chroma']);
        expect(callsTo(page.fetch, '/window-on-top')).toHaveLength(1);
        expect(JSON.parse(callsTo(page.fetch, '/window-on-top')[0][1].body)).toEqual({ on_top: true });

        page.toggle.click();
        expect(page.controller.getCurrentTheme()).toBe('light');
        expect(callsTo(page.fetch, '/window-on-top')).toHaveLength(1);
        expect(JSON.parse(callsTo(page.fetch, '/window-theme').at(-1)[1].body)).toEqual({ dark: false });

        page.toggle.click();
        expect(page.controller.getCurrentTheme()).toBe('chroma');
        expect(page.document.body.classList.contains('chroma-theme')).toBe(true);
        expect(callsTo(page.fetch, '/window-on-top')).toHaveLength(2);
        expect(JSON.parse(callsTo(page.fetch, '/window-on-top')[1][1].body)).toEqual({ on_top: false });
        expect(JSON.parse(callsTo(page.fetch, '/window-theme').at(-1)[1].body)).toEqual({ dark: true });

        page.controller.setChromaEnabled(true);
        expect(callsTo(page.fetch, '/window-on-top')).toHaveLength(2);
    });

    it('restores a saved chroma choice when the capability first becomes available', () => {
        const page = createHarness({ savedTheme: 'dark' });
        page.controller.init();
        page.values.set('theme', 'chroma');
        page.fetch.mockClear();

        expect(page.controller.setChromaEnabled(true)).toBe('chroma');
        expect(page.document.body.classList.contains('chroma-theme')).toBe(true);
        expect(callsTo(page.fetch, '/window-on-top')).toHaveLength(1);
        expect(JSON.parse(callsTo(page.fetch, '/window-on-top')[0][1].body)).toEqual({ on_top: false });
    });

    it('falls back to dark when chroma is disabled with the existing sync semantics', () => {
        const page = createHarness({ savedTheme: 'dark' });
        page.controller.init();
        page.controller.setChromaEnabled(true);
        page.controller.apply('chroma');
        page.fetch.mockClear();

        expect(page.controller.setChromaEnabled(false)).toBe('dark');
        expect(page.document.body.classList.contains('dark-theme')).toBe(true);
        expect(page.controller.getAvailableThemes()).toEqual(['dark', 'light']);
        expect(callsTo(page.fetch, '/window-on-top')).toHaveLength(0);
        expect(callsTo(page.fetch, '/window-theme')).toHaveLength(0);
    });

    it('swallows endpoint failures after recording the requested state', async () => {
        const failure = new Error('not supported');
        const page = createHarness({
            fetch: vi.fn(async () => { throw failure; }),
        });
        page.controller.init();

        await expect(page.controller.syncWindowOnTop('chroma')).resolves.toBe(true);
        await expect(page.controller.syncWindowOnTop('chroma')).resolves.toBe(false);
        expect(callsTo(page.fetch, '/window-on-top')).toHaveLength(1);
        expect(page.controller.getDebugState().lastWindowOnTopState).toBe(false);
    });
});
