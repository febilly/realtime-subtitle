const { createPageHarness, defaultFetchResponse } = require('./helpers/page-harness');

function json(data) {
    return { ok: true, status: 200, json: async () => data };
}

function missingModels() {
    return {
        status: 'ok',
        models: {
            asr: {
                'qwen3-asr': {
                    ready: false, estimated_bytes: 1.5e9, estimated_vram_bytes: 2e9,
                },
            },
            translation: {
                hymt2: {
                    ready: false, model_ready: false,
                    estimated_bytes: 1.1e9, estimated_vram_bytes: 1.5e9,
                },
            },
        },
        devices: [],
        selected_device: null,
    };
}

it.each([
    { mode: 'off', buttonCount: 3, needsTranslationModel: false },
    { mode: 'fast', buttonCount: 4, needsTranslationModel: true },
])('returns to Soniox hybrid with settings open when startup local models are declined ($mode)', async ({
    mode, buttonCount, needsTranslationModel,
}) => {
    let provider = 'local';
    const setupBodies = [];
    const fetch = async (url, options = {}) => {
        const path = new URL(String(url), 'http://localhost/').pathname;
        if (path === '/local-inference/status') return json(missingModels());
        if (path === '/setup') {
            const body = options.body ? JSON.parse(options.body) : {};
            setupBodies.push(body);
            provider = body.provider || provider;
            return json({
                status: 'ok', provider, boot_id: 'boot-local-fallback',
                setup_required: false, mode: body.mode || 'direct',
            });
        }
        return defaultFetchResponse(url, {
            translationUiMode: mode,
            uiConfig: { provider, relay_available: false, lock_manual_controls: false },
        });
    };

    const page = await createPageHarness({
        initialUiConfig: { provider: 'local' },
        uiConfig: { provider: 'local' },
        translationUiMode: mode,
        localStorage: {
            'providerSettings.v1': JSON.stringify({
                providerOverride: 'local',
                localConfig: { backend: 'local' },
                keys: {},
            }),
        },
        fetch,
    });

    try {
        await vi.waitFor(() => {
            expect(page.document.querySelector('.local-model-dialog')).not.toBeNull();
        });
        const firstDialogText = page.document.querySelector('.local-model-dialog').textContent;
        expect(firstDialogText).toContain('Qwen3-ASR');
        if (needsTranslationModel) {
            expect(firstDialogText).toContain('Hy-MT2');
        } else {
            expect(firstDialogText).not.toContain('Hy-MT2');
        }
        const dialogButtons = [...page.document.querySelectorAll('.local-model-dialog-actions button')];
        expect(dialogButtons).toHaveLength(buttonCount);
        dialogButtons[0].click();

        await vi.waitFor(() => {
            expect(page.document.getElementById('settingsPanel').hidden).toBe(false);
        });
        const selected = page.document.querySelector('input[name="provider"]:checked');
        expect(selected && selected.value).toBe('soniox');
        expect(setupBodies.at(-1)).toMatchObject({
            provider: 'soniox', mode: 'direct', start_paused: true,
        });
        const translationModeCall = page.fetchCalls.find(([url, options]) => (
            new URL(String(url), 'http://localhost/').pathname === '/translation-mode'
            && options && options.body
            && JSON.parse(options.body).mode === 'hybrid'
        ));
        expect(translationModeCall).toBeTruthy();
        expect(JSON.parse(translationModeCall[1].body)).toMatchObject({
            mode: 'hybrid', provider: 'soniox',
        });
        expect(page.window.localStorage.getItem('translationUiMode')).toBe('hybrid');
        expect(page.fetchCalls.some(([url]) => String(url).endsWith('/resume'))).toBe(false);
    } finally {
        page.close();
    }
});

it('downloads ASR only and turns translation off when restoring local mode', async () => {
    let provider = 'local';
    const setupBodies = [];
    const fetch = async (url, options = {}) => {
        const path = new URL(String(url), 'http://localhost/').pathname;
        if (path === '/local-inference/status') return json(missingModels());
        if (path === '/local-inference/download') return json({ status: 'ok' });
        if (path === '/setup') {
            const body = options.body ? JSON.parse(options.body) : {};
            setupBodies.push(body);
            provider = body.provider || provider;
            return json({
                status: 'ok', provider, boot_id: 'boot-local-asr-only',
                setup_required: false, mode: body.mode || 'direct',
            });
        }
        return defaultFetchResponse(url, {
            translationUiMode: 'fast',
            uiConfig: { provider, relay_available: false, lock_manual_controls: false },
        });
    };

    const page = await createPageHarness({
        initialUiConfig: { provider: 'local' },
        uiConfig: { provider: 'local' },
        translationUiMode: 'fast',
        localStorage: {
            'providerSettings.v1': JSON.stringify({
                providerOverride: 'local',
                localConfig: { backend: 'local' },
                keys: {},
            }),
        },
        fetch,
    });

    try {
        await vi.waitFor(() => {
            expect(page.document.querySelector('.local-model-dialog')).not.toBeNull();
        });
        const dialogButtons = [...page.document.querySelectorAll('.local-model-dialog-actions button')];
        expect(dialogButtons).toHaveLength(4);
        dialogButtons[2].click();

        await vi.waitFor(() => {
            const call = page.fetchCalls.find(([url, options]) => (
                new URL(String(url), 'http://localhost/').pathname === '/translation-mode'
                && options && options.body
                && JSON.parse(options.body).mode === 'off'
            ));
            expect(call).toBeTruthy();
        });
        expect(setupBodies).toHaveLength(1);
        expect(setupBodies[0]).toMatchObject({
            provider: 'local', mode: 'direct', start_paused: true,
        });
        expect(page.window.localStorage.getItem('translationUiMode')).toBe('off');
        expect(page.fetchCalls.some(([url]) => String(url).endsWith('/resume'))).toBe(false);
    } finally {
        page.close();
    }
});

it('prompts existing Hy-MT2 user once on startup to upgrade to Hy-MT3 and pushes updated selection', async () => {
    let selectedMt = 'hymt2';
    let hymt3Ready = false;
    const setupBodies = [];
    const buildStatus = () => ({
        status: 'ok',
        config: { translation_model: selectedMt },
        models: {
            models_dir: 'D:/models',
            disk_free_bytes: 200e9,
            default_translation_model: 'hymt3-1.8b',
            asr: {
                'qwen3-asr': {
                    ready: true, model_ready: true, estimated_bytes: 2e9, estimated_vram_bytes: 2.1e9,
                },
            },
            translation: {
                hymt2: {
                    engine: 'hymt2', display_name: 'Hy-MT2 1.8B', ready: true, model_ready: true, downloadable: true,
                    estimated_bytes: 1.1e9, estimated_vram_bytes: 1.3e9,
                },
                'hymt3-1.8b': {
                    engine: 'hymt3-1.8b', display_name: 'Hy-MT3 1.8B (StreamRevise)',
                    ready: hymt3Ready, model_ready: hymt3Ready, downloadable: true,
                    estimated_bytes: 1.13e9, estimated_vram_bytes: 1.35e9,
                },
            },
            translation_selected: { engine: selectedMt },
        },
        devices: [],
        selected_device: null,
    });

    const fetch = async (url, options = {}) => {
        const pathname = new URL(String(url), 'http://localhost/').pathname;
        if (pathname === '/local-inference/status') return json(buildStatus());
        if (pathname === '/local-inference/download') {
            hymt3Ready = true;
            return json({ status: 'ok', ...buildStatus() });
        }
        if (pathname === '/local-inference/models/select') {
            const body = options.body ? JSON.parse(options.body) : {};
            selectedMt = body.translation_model || selectedMt;
            return json({ status: 'ok', ...buildStatus() });
        }
        if (pathname === '/setup') {
            const body = options.body ? JSON.parse(options.body) : {};
            setupBodies.push(body);
            return json({
                status: 'ok', provider: 'local', boot_id: 'boot-local-hymt3-upgrade',
                setup_required: false, mode: body.mode || 'direct',
            });
        }
        return defaultFetchResponse(url, {
            translationUiMode: 'fast',
            uiConfig: { provider: 'local', relay_available: false, lock_manual_controls: false },
        });
    };

    const page = await createPageHarness({
        initialUiConfig: { provider: 'local' },
        uiConfig: { provider: 'local' },
        translationUiMode: 'fast',
        localStorage: {
            'providerSettings.v1': JSON.stringify({
                providerOverride: 'local',
                localConfig: { backend: 'local' },
                keys: {},
            }),
        },
        fetch,
    });

    try {
        await vi.waitFor(() => {
            expect(page.document.querySelector('.local-model-dialog')).not.toBeNull();
        });
        const dialogText = page.document.querySelector('.local-model-dialog').textContent;
        expect(dialogText).toContain('Hy-MT3 1.8B (StreamRevise)');
        const dialogButtons = [...page.document.querySelectorAll('.local-model-dialog-actions button')];
        expect(dialogButtons).toHaveLength(2);
        dialogButtons[1].click();

        await vi.waitFor(() => {
            expect(setupBodies.length).toBe(1);
        });
        expect(setupBodies[0]).toMatchObject({
            provider: 'local',
            local_config: { backend: 'local', translation_model: 'hymt3-1.8b' },
        });
        expect(page.window.localStorage.getItem('hymt3UpgradePromptShown')).toBe('true');
        const saved = JSON.parse(page.window.localStorage.getItem('providerSettings.v1'));
        expect(saved.localConfig.translation_model).toBe('hymt3-1.8b');
    } finally {
        page.close();
    }
});

it('switches to a verified remote server from the startup missing-models dialog without downloading', async () => {
    const setupBodies = [];
    const fetch = async (url, options = {}) => {
        const pathname = new URL(String(url), 'http://localhost/').pathname;
        if (pathname === '/local-inference/status') return json(missingModels());
        if (pathname === '/local-inference/probe') {
            return json({
                status: 'ok',
                server_url: 'wss://colab-demo.trycloudflare.com/s/tok',
                remote_status: { ready: true, translation_model: 'hymt3-1.8b' },
            });
        }
        if (pathname === '/setup') {
            const body = options.body ? JSON.parse(options.body) : {};
            setupBodies.push(body);
            return json({
                status: 'ok', provider: 'local', boot_id: 'boot-local-remote',
                setup_required: false, mode: body.mode || 'direct',
            });
        }
        return defaultFetchResponse(url, {
            translationUiMode: 'fast',
            uiConfig: { provider: 'local', relay_available: false, lock_manual_controls: false },
        });
    };

    const page = await createPageHarness({
        initialUiConfig: { provider: 'local' },
        uiConfig: { provider: 'local' },
        translationUiMode: 'fast',
        localStorage: {
            'providerSettings.v1': JSON.stringify({
                providerOverride: 'local',
                localConfig: { backend: 'local' },
                keys: {},
            }),
        },
        fetch,
    });

    try {
        await vi.waitFor(() => {
            expect(page.document.querySelector('.local-model-dialog')).not.toBeNull();
        });
        const dialogButtons = [...page.document.querySelectorAll('.local-model-dialog-actions button')];
        // Index 1 is "Use remote server"
        dialogButtons[1].click();

        await vi.waitFor(() => {
            expect(page.document.querySelector('.local-remote-prompt-dialog')).not.toBeNull();
        });
        const remoteDialog = page.document.querySelector('.local-remote-prompt-dialog');
        const input = remoteDialog.querySelector('input');
        input.value = 'wss://colab-demo.trycloudflare.com/s/tok';
        const remoteButtons = [...remoteDialog.querySelectorAll('.local-model-dialog-actions button')];
        remoteButtons[1].click();

        await vi.waitFor(() => {
            expect(setupBodies.length).toBe(1);
        });
        expect(setupBodies[0]).toMatchObject({
            provider: 'local',
            local_config: {
                backend: 'remote',
                server_url: 'wss://colab-demo.trycloudflare.com/s/tok',
            },
        });
        const saved = JSON.parse(page.window.localStorage.getItem('providerSettings.v1'));
        expect(saved.localConfig).toMatchObject({
            backend: 'remote',
            server_url: 'wss://colab-demo.trycloudflare.com/s/tok',
        });
        expect(page.fetchCalls.some(([url]) => String(url).includes('/local-inference/download'))).toBe(false);
    } finally {
        page.close();
    }
});
