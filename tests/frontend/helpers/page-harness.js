const fs = require('node:fs');
const path = require('node:path');
const { JSDOM, VirtualConsole } = require('jsdom');

const REPO_ROOT = path.resolve(__dirname, '..', '..', '..');
const STATIC_ROOT = path.join(REPO_ROOT, 'static');

class FakeWebSocket {
    static CONNECTING = 0;
    static OPEN = 1;
    static CLOSING = 2;
    static CLOSED = 3;
    static instances = [];

    constructor(url) {
        this.url = url;
        this.readyState = FakeWebSocket.OPEN;
        this.sent = [];
        FakeWebSocket.instances.push(this);
        queueMicrotask(() => this.onopen && this.onopen());
    }

    send(value) {
        this.sent.push(value);
    }

    close() {
        this.readyState = FakeWebSocket.CLOSED;
        if (this.onclose) this.onclose();
    }
}

class FakeXMLHttpRequest {
    open(method, url) {
        this.method = method;
        this.url = url;
    }

    setRequestHeader() {}

    send() {
        this.status = 200;
        this.responseText = this.url === '/local-store' ? '{"store":{}}' : '{}';
        if (this.onload) this.onload();
    }
}

function normalizeTranslationUiMode(value) {
    const mode = String(value || 'hybrid').trim().toLowerCase();
    if (!['fast', 'hybrid', 'accurate', 'off'].includes(mode)) {
        throw new Error(`Unsupported harness translationUiMode: ${value}`);
    }
    return mode;
}

function llmModeForTranslationUiMode(mode) {
    if (mode === 'accurate') return 'translate';
    return mode === 'hybrid' ? 'refine' : 'off';
}

function defaultFetchResponse(url, options = {}) {
    const translationUiMode = normalizeTranslationUiMode(options.translationUiMode);
    const llmMode = llmModeForTranslationUiMode(translationUiMode);
    const pathname = new URL(String(url), 'http://localhost/').pathname;
    const uiConfig = {
        provider: 'soniox',
        segment_mode: 'punctuation',
        translation_mode: 'one_way',
        translation_ui_mode: translationUiMode,
        llm_refine_available: true,
        llm_refine_default_mode: llmMode,
        languages: ['en', 'zh', 'ja'],
        relay_available: false,
        lock_manual_controls: false,
        interrupt_repair_supported: true,
        interrupt_repair_enabled: true,
        ...(options.uiConfig || {}),
    };
    const payloads = {
        '/timed-notifications': options.method === 'POST'
            ? { shown: true, retry_after_seconds: 14400, star_shown_count: 1 }
            : { notices: [], star_mode: 'auto', usage_days: 0, retry_after_seconds: 0 },
        '/local-store': { store: {} },
        '/local-inference/status': {
            status: 'ok',
            models: {
                asr: { 'qwen3-asr': { ready: true } },
                translation: { hymt2: { ready: true, model_ready: true } },
            },
            devices: [],
            selected_device: null,
        },
        '/ui-config': uiConfig,
        '/api-key-status': { status: 'ok' },
        '/open-settings': { status: 'ok', opened: true },
        '/feature-packs': { packs: options.featurePacks || {} },
        '/osc-translation': { enabled: false },
        '/audio-source': { source: 'system' },
        '/microphones': { available: false, devices: [] },
        '/account/balance': options.balancePayload || {},
        '/account/login-code': options.loginCodePayload || {},
        '/llm-refine': { mode: llmMode },
        '/translation-mode': {
            mode: options.method === 'POST' && options.body ? JSON.parse(options.body).mode : translationUiMode,
            needs_restart: false,
        },
    };
    const body = payloads[pathname] || {};
    return {
        ok: true,
        status: 200,
        statusText: 'OK',
        json: async () => body,
        text: async () => JSON.stringify(body),
    };
}

function installBrowserStubs(window, fetchImpl, options) {
    FakeWebSocket.instances = [];
    window.WebSocket = FakeWebSocket;
    window.XMLHttpRequest = FakeXMLHttpRequest;
    const fetchCalls = [];
    const resolvedFetch = fetchImpl || (async (url, request = {}) => defaultFetchResponse(url, { ...options, ...request }));
    window.fetch = async (...args) => {
        fetchCalls.push(args);
        return resolvedFetch(...args);
    };
    window.open = () => null;
    window.scrollTo = () => {};
    window.matchMedia = () => ({ matches: false, addListener() {}, removeListener() {} });
    window.kuromoji = {
        builder: () => ({
            build: (callback) => callback(null, { tokenize: () => [] }),
        }),
    };
    return fetchCalls;
}

function resolveScriptPath(src) {
    const relative = src.replace(/^\//, '');
    return path.join(STATIC_ROOT, relative);
}

function loadPageScripts(window) {
    const scripts = [...window.document.querySelectorAll('script[src]')];
    for (const script of scripts) {
        const src = script.getAttribute('src');
        if (!src || src.includes('kuromoji/kuromoji.js')) continue;
        const filename = resolveScriptPath(src);
        const source = fs.readFileSync(filename, 'utf8');
        window.eval(`${source}\n//# sourceURL=${filename.replace(/\\/g, '/')}`);
    }
}

async function flushTasks(turns = 12) {
    for (let index = 0; index < turns; index += 1) {
        await new Promise((resolve) => setImmediate(resolve));
    }
}

async function createPageHarness(options = {}) {
    const translationUiMode = normalizeTranslationUiMode(
        options.translationUiMode || (options.localStorage && options.localStorage.translationUiMode)
    );
    const settings = options.page === 'settings';
    const html = fs.readFileSync(path.join(STATIC_ROOT, settings ? 'settings.html' : 'index.html'), 'utf8');
    const virtualConsole = new VirtualConsole();
    if (options.forwardConsole) virtualConsole.sendTo(console);
    const dom = new JSDOM(html, {
        url: options.url || (settings ? 'http://localhost/settings' : 'http://localhost/'),
        runScripts: 'outside-only',
        pretendToBeVisual: true,
        virtualConsole,
    });
    if (options.userAgent) {
        Object.defineProperty(dom.window.navigator, 'userAgent', {
            configurable: true,
            value: String(options.userAgent),
        });
    }
    const fetchCalls = installBrowserStubs(dom.window, options.fetch, {
        translationUiMode,
        uiConfig: options.uiConfig,
        featurePacks: options.featurePacks,
        balancePayload: options.balancePayload,
        loginCodePayload: options.loginCodePayload,
    });
    const storedValues = Object.assign({
        autoRestartEnabled: String(options.autoRestartEnabled === true),
        translationUiMode,
    }, options.localStorage || {});
    if (options.translationUiMode) {
        storedValues.translationUiMode = translationUiMode;
    }
    for (const [key, value] of Object.entries(storedValues)) {
        dom.window.localStorage.setItem(key, String(value));
    }
    for (const [key, value] of Object.entries(options.sessionStorage || {})) {
        dom.window.sessionStorage.setItem(key, String(value));
    }
    dom.window.__INITIAL_UI_CONFIG__ = options.initialUiConfig || {};
    if (options.setupWindow) options.setupWindow(dom.window);
    loadPageScripts(dom.window);
    await flushTasks();
    const sockets = FakeWebSocket.instances;

    return {
        dom,
        window: dom.window,
        document: dom.window.document,
        sockets,
        fetchCalls,
        openedSettings() {
            return fetchCalls.filter(([url, request]) => url === '/open-settings' && request.method === 'POST')
                .map(([, request]) => JSON.parse(request.body).section);
        },
        translationUiMode,
        async emitFrame(frame) {
            const socket = sockets.at(-1);
            if (!socket || typeof socket.onmessage !== 'function') {
                throw new Error('The page has no active WebSocket');
            }
            socket.onmessage({ data: JSON.stringify(frame) });
            await flushTasks(2);
        },
        html() {
            return dom.window.document.getElementById('subtitleContainer').innerHTML;
        },
        async flush(turns) {
            await flushTasks(turns);
        },
        close() {
            for (const socket of sockets) {
                socket.onopen = null;
                socket.onmessage = null;
                socket.onerror = null;
                socket.onclose = null;
                socket.readyState = FakeWebSocket.CLOSED;
            }
            dom.window.close();
        },
    };
}

module.exports = {
    FakeWebSocket,
    createPageHarness,
    defaultFetchResponse,
    flushTasks,
    normalizeTranslationUiMode,
};
