const { JSDOM } = require('jsdom');
const LocalModelDialog = require('../../static/js/local-model-dialog');

function response(data, { ok = true } = {}) {
    return { ok, json: vi.fn().mockResolvedValue(data) };
}

const GIB = 1024 ** 3;

function status({
    asrReady = false, mtReady = false, diskFree = 500e9, totalGib = 24, freeGib = 6.4,
} = {}) {
    const gpu = { index: 0, description: 'RTX 3080', total_bytes: totalGib * GIB, free_bytes: freeGib * GIB };
    return {
        status: 'ok',
        models: {
            models_dir: 'D:/models',
            disk_free_bytes: diskFree,
            asr: { 'qwen3-asr': { ready: asrReady, estimated_bytes: 1.5e9, estimated_vram_bytes: 2e9 } },
            translation: { hymt2: { ready: mtReady, model_ready: mtReady, estimated_bytes: 1.1e9, estimated_vram_bytes: 1.5e9 } },
        },
        devices: [gpu],
        selected_device: gpu,
    };
}

async function openedText(page, start) {
    const pending = start();
    await vi.waitFor(() => expect(page.dialog.isOpen()).toBe(true));
    const text = page.document.querySelector('.local-model-dialog').textContent;
    const warnings = [...page.document.querySelectorAll('.local-model-dialog-warning')]
        .map((node) => node.textContent.split('|')[0]);
    buttons(page.document)[0].click();
    await pending;
    page.dom.window.close();
    return { text, warnings };
}

function setup(routes, options = {}) {
    const dom = new JSDOM('<!doctype html><body></body>', { url: 'http://localhost/' });
    const document = dom.window.document;
    const calls = [];
    const fetch = vi.fn(async (url, init = {}) => {
        const body = init.body ? JSON.parse(init.body) : null;
        calls.push({ url, body });
        const route = routes[url];
        const result = typeof route === 'function' ? await route(body) : route;
        return result || response({});
    });
    const t = (key, vars = {}) => [key, ...Object.entries(vars).map(
        ([name, value]) => `${name}=${value}`,
    )].join('|');
    const dialog = LocalModelDialog.create({
        document, fetch, t, setTimeout: () => 1, clearTimeout: () => {}, ...options,
    });
    return { calls, dialog, document, dom };
}

function buttons(document) {
    return [...document.querySelectorAll('.local-model-dialog-actions button')];
}

async function clickButton(document, prefix) {
    await vi.waitFor(() => {
        expect(buttons(document).some((button) => button.textContent.startsWith(prefix))).toBe(true);
    });
    buttons(document).find((button) => button.textContent.startsWith(prefix)).click();
}

describe('LocalModelDialog', () => {
    it('decides when the local provider runs Hy-MT2', () => {
        const needs = LocalModelDialog.needsMachineTranslation;
        expect(needs({ uiTranslationMode: 'none', translationUiMode: 'fast', llmAvailable: true })).toBe(false);
        expect(needs({ uiTranslationMode: 'one_way', translationUiMode: 'accurate', llmAvailable: true })).toBe(false);
        expect(needs({ uiTranslationMode: 'one_way', translationUiMode: 'accurate', llmAvailable: false })).toBe(true);
        expect(needs({ uiTranslationMode: 'one_way', translationUiMode: 'hybrid', llmAvailable: true })).toBe(true);
    });

    it('switches without asking when both models are downloaded', async () => {
        const page = setup({ '/local-inference/status': response(status({ asrReady: true, mtReady: true })) });
        const result = await page.dialog.confirmLocalProvider({ previousProvider: 'Soniox', llmAvailable: true });
        expect(result).toEqual({ ok: true, skippedTranslation: false });
        expect(page.dialog.isOpen()).toBe(false);
        page.dom.window.close();
    });

    it('lists both missing models in one prompt when restoring local mode', async () => {
        const page = setup({
            '/local-inference/status': response(status({ asrReady: false, mtReady: false })),
            '/local-inference/download': response({ status: 'ok' }),
        });
        const pending = page.dialog.confirmStartupModels({ needsTranslation: true });
        await vi.waitFor(() => expect(page.dialog.isOpen()).toBe(true));
        const text = page.document.querySelector('.local-model-dialog').textContent;
        expect(text).toContain('local_dialog_asr_name');
        expect(text).toContain('local_dialog_mt_name');
        expect(buttons(page.document).map((button) => button.textContent)).toEqual([
            'local_dialog_cancel',
            'local_dialog_use_remote',
            'local_dialog_download_asr',
            'local_dialog_download_both',
        ]);

        await clickButton(page.document, 'local_dialog_download_both');
        await expect(pending).resolves.toEqual({ ok: true, skippedTranslation: false });
        expect(page.calls.filter((call) => call.url === '/local-inference/download').map((call) => call.body))
            .toEqual([{ component: 'qwen3-asr' }, { component: 'hymt2' }]);
        expect(page.dialog.isOpen()).toBe(false);
        page.dom.window.close();
    });

    it('downloads ASR only and reports skipped translation when restoring local mode', async () => {
        const page = setup({
            '/local-inference/status': response(status({ asrReady: false, mtReady: false })),
            '/local-inference/download': response({ status: 'ok' }),
        });
        const pending = page.dialog.confirmStartupModels({ needsTranslation: true });
        await clickButton(page.document, 'local_dialog_download_asr');
        await expect(pending).resolves.toEqual({ ok: true, skippedTranslation: true });
        expect(page.calls.filter((call) => call.url === '/local-inference/download').map((call) => call.body))
            .toEqual([{ component: 'qwen3-asr' }]);
        expect(page.dialog.isOpen()).toBe(false);
        page.dom.window.close();
    });

    it('reports both models when the startup prompt is cancelled', async () => {
        const page = setup({
            '/local-inference/status': response(status({ asrReady: false, mtReady: false })),
        });
        const pending = page.dialog.confirmStartupModels({ needsTranslation: true });
        await clickButton(page.document, 'local_dialog_cancel');
        await expect(pending).resolves.toEqual({ ok: false, missing: 'both' });
        expect(page.calls.some((call) => call.url === '/local-inference/download')).toBe(false);
        page.dom.window.close();
    });

    it('prompts for Hy-MT2 only when restoring local mode without it', async () => {
        const page = setup({
            '/local-inference/status': response(status({ asrReady: true, mtReady: false })),
            '/local-inference/download': response({ status: 'ok' }),
        });
        const pending = page.dialog.confirmStartupModels({ needsTranslation: true });
        await vi.waitFor(() => expect(page.dialog.isOpen()).toBe(true));
        const text = page.document.querySelector('.local-model-dialog').textContent;
        expect(text).toContain('local_dialog_mt_name');
        expect(text).not.toContain('local_dialog_asr_name');
        expect(buttons(page.document).map((button) => button.textContent)).toEqual([
            'local_dialog_cancel',
            'local_dialog_use_remote',
            'local_dialog_skip_mt_no_llm',
            'local_dialog_download',
        ]);
        await clickButton(page.document, 'local_dialog_download');
        await expect(pending).resolves.toEqual({ ok: true, skippedTranslation: false });
        expect(page.calls.filter((call) => call.url === '/local-inference/download').map((call) => call.body))
            .toEqual([{ component: 'hymt2' }]);
        page.dom.window.close();
    });

    it('skips Hy-MT2 and reports skipped translation when restoring local mode', async () => {
        const page = setup({
            '/local-inference/status': response(status({ asrReady: true, mtReady: false })),
        });
        const pending = page.dialog.confirmStartupModels({ needsTranslation: true });
        await clickButton(page.document, 'local_dialog_skip_mt_no_llm');
        await expect(pending).resolves.toEqual({ ok: true, skippedTranslation: true });
        expect(page.calls.some((call) => call.url === '/local-inference/download')).toBe(false);
        page.dom.window.close();
    });

    it('skips the translation prompt when translation is off', async () => {
        const page = setup({
            '/local-inference/status': response(status({ asrReady: false, mtReady: false })),
        });
        const pending = page.dialog.confirmStartupModels({ needsTranslation: false });
        await vi.waitFor(() => expect(page.dialog.isOpen()).toBe(true));
        const text = page.document.querySelector('.local-model-dialog').textContent;
        expect(text).toContain('local_dialog_asr_name');
        expect(text).not.toContain('local_dialog_mt_name');
        await clickButton(page.document, 'local_dialog_cancel');
        await expect(pending).resolves.toEqual({ ok: false, missing: 'qwen3-asr' });
        page.dom.window.close();
    });

    it('does not block startup when the model status cannot be read', async () => {
        const page = setup({
            '/local-inference/status': () => { throw new Error('offline'); },
        });
        await expect(page.dialog.confirmStartupModels({ needsTranslation: true }))
            .resolves.toEqual({ ok: true, skippedTranslation: false });
        expect(page.dialog.isOpen()).toBe(false);
        page.dom.window.close();
    });

    it('lists sizes and VRAM, and cancel keeps the previous provider', async () => {
        const page = setup({ '/local-inference/status': response(status()) });
        const pending = page.dialog.confirmLocalProvider({ previousProvider: 'Soniox', llmAvailable: true });
        await vi.waitFor(() => expect(page.dialog.isOpen()).toBe(true));
        const text = page.document.querySelector('.local-model-dialog').textContent;
        expect(text).toContain('download=1.5 GB|vram=2.0 GB');
        expect(text).toContain('download=1.1 GB|vram=1.5 GB');
        expect(page.document.querySelectorAll('.local-model-dialog p')).toHaveLength(0);
        expect(buttons(page.document).map((button) => button.textContent)).toEqual([
            'local_dialog_cancel',
            'local_dialog_use_remote',
            'local_dialog_download_asr',
            'local_dialog_download_both',
        ]);
        await clickButton(page.document, 'local_dialog_cancel');
        await expect(pending).resolves.toEqual({ ok: false });
        expect(page.calls.some((call) => call.url === '/local-inference/download')).toBe(false);
        page.dom.window.close();
    });

    it('downloads both models in order before switching', async () => {
        const page = setup({
            '/local-inference/status': response(status()),
            '/local-inference/download': response({ status: 'ok' }),
        });
        const pending = page.dialog.confirmLocalProvider({ previousProvider: 'Soniox', llmAvailable: true });
        await clickButton(page.document, 'local_dialog_download_both');
        await expect(pending).resolves.toEqual({ ok: true, skippedTranslation: false });
        expect(page.calls.filter((call) => call.url === '/local-inference/download').map((call) => call.body))
            .toEqual([{ component: 'qwen3-asr' }, { component: 'hymt2' }]);
        expect(page.dialog.isOpen()).toBe(false);
        page.dom.window.close();
    });

    it('tells the caller when downloads end, so other status views refresh', async () => {
        const onDownloadsEnded = vi.fn();
        const page = setup({
            '/local-inference/status': response(status({ asrReady: true })),
            '/local-inference/download': response({ status: 'ok' }),
        }, { onDownloadsEnded });
        const pending = page.dialog.confirmTranslationModel();
        await clickButton(page.document, 'local_dialog_download');
        await expect(pending).resolves.toBe(true);
        expect(onDownloadsEnded).toHaveBeenCalledOnce();
        page.dom.window.close();
    });

    it('reports an ASR-only choice so the caller can pick the translation mode', async () => {
        const page = setup({
            '/local-inference/status': response(status()),
            '/local-inference/download': response({ status: 'ok' }),
        });
        const pending = page.dialog.confirmLocalProvider({ previousProvider: 'Soniox', llmAvailable: false });
        await clickButton(page.document, 'local_dialog_download_asr');
        await expect(pending).resolves.toEqual({ ok: true, skippedTranslation: true });
        page.dom.window.close();
    });

    it('stays on the previous provider when the download is cancelled', async () => {
        let finishDownload;
        const page = setup({
            '/local-inference/status': response(status({ asrReady: false, mtReady: true })),
            '/local-inference/download': () => new Promise((resolve) => { finishDownload = resolve; }),
            '/local-inference/download/cancel': () => {
                finishDownload(response({ code: 'download_cancelled' }, { ok: false }));
                return response({ cancelled: true });
            },
        });
        const pending = page.dialog.confirmLocalProvider({ previousProvider: 'Gemini', llmAvailable: true });
        await clickButton(page.document, 'local_dialog_download');
        await clickButton(page.document, 'local_dialog_cancel_download');
        await expect(pending).resolves.toEqual({ ok: false });
        page.dom.window.close();
    });

    it('offers retry after a failed download and fails closed on close', async () => {
        const page = setup({
            '/local-inference/status': response(status({ asrReady: true, mtReady: false })),
            '/local-inference/download': response({ message: 'all mirrors down' }, { ok: false }),
        });
        const pending = page.dialog.confirmTranslationModel();
        await vi.waitFor(() => expect(buttons(page.document).map((button) => button.textContent)).toEqual([
            'local_dialog_cancel',
            'local_dialog_download',
        ]));
        await clickButton(page.document, 'local_dialog_download');
        await vi.waitFor(() => expect(page.document.querySelector('.local-model-dialog-error').textContent)
            .toBe('local_dialog_failed|error=all mirrors down'));
        await clickButton(page.document, 'local_dialog_close');
        await expect(pending).resolves.toBe(false);
        page.dom.window.close();
    });

    it('shows no resource warning when disk and VRAM are enough', async () => {
        const page = setup({ '/local-inference/status': response(status()) });
        const { warnings } = await openedText(page, () => page.dialog.confirmLocalProvider({ previousProvider: 'Soniox' }));
        expect(warnings).toEqual([]);
    });

    it('warns when the download drive lacks space for what is missing', async () => {
        const page = setup({ '/local-inference/status': response(status({ diskFree: 2e9 })) });
        const { text, warnings } = await openedText(
            page, () => page.dialog.confirmLocalProvider({ previousProvider: 'Soniox' }),
        );
        expect(warnings).toEqual(['local_dialog_disk_low']);
        expect(text).toContain('local_dialog_disk_low|need=2.6 GB|free=2.0 GB');
        // Hy-MT2 alone (1.1 GB) fits in 2 GB.
        const mtOnly = setup({ '/local-inference/status': response(status({ asrReady: true, diskFree: 2e9 })) });
        const second = await openedText(mtOnly, () => mtOnly.dialog.confirmTranslationModel());
        expect(second.warnings).toEqual([]);
    });

    it('warns about low VRAM below 7.8 GB total or 3.8 GB free', async () => {
        for (const [gpu, expected] of [
            [{ totalGib: 6, freeGib: 5 }, ['local_dialog_vram_low']],
            [{ totalGib: 24, freeGib: 3.5 }, ['local_dialog_vram_low']],
            // A nominal 8 GB card that reports a little under 8 GiB.
            [{ totalGib: 7.9, freeGib: 6 }, ['local_dialog_vram_no_game']],
            [{ totalGib: 12, freeGib: 10 }, ['local_dialog_vram_no_game']],
            [{ totalGib: 15.9, freeGib: 12 }, []],
        ]) {
            const page = setup({ '/local-inference/status': response(status({ asrReady: true, ...gpu })) });
            const { warnings } = await openedText(page, () => page.dialog.confirmTranslationModel());
            expect(warnings).toEqual(expected);
        }
    });

    it('skips the VRAM check when the models run on the CPU', async () => {
        const cpu = { ...status({ totalGib: 4, freeGib: 1 }), selected_device: null };
        const page = setup({ '/local-inference/status': response(cpu) });
        const { text, warnings } = await openedText(
            page, () => page.dialog.confirmLocalProvider({ previousProvider: 'Soniox' }),
        );
        expect(warnings).toEqual([]);
        expect(text).not.toContain('local_dialog_vram');
    });

    it('skips the translation-model prompt when Hy-MT2 is already there', async () => {
        const page = setup({ '/local-inference/status': response(status({ asrReady: true, mtReady: true })) });
        await expect(page.dialog.confirmTranslationModel()).resolves.toBe(true);
        expect(page.dialog.isOpen()).toBe(false);
        page.dom.window.close();
    });

    it('hides download button and shows local path hint for non-downloadable translation models', async () => {
        const localOnlyStatus = {
            status: 'ok',
            config: { translation_model: 'hymt3-7b' },
            models: {
                models_dir: 'D:/models',
                disk_free_bytes: 500e9,
                asr: { 'qwen3-asr': { ready: true, estimated_bytes: 1.5e9, estimated_vram_bytes: 2e9 } },
                translation: {
                    'hymt3-7b': {
                        engine: 'hymt3-7b',
                        display_name: 'Hy-MT3 7B (StreamRevise)',
                        ready: false,
                        model_ready: false,
                        downloadable: false,
                        install_dir: 'D:/models/hymt3-7b',
                        estimated_bytes: 4.6e9,
                        estimated_vram_bytes: 4.7e9,
                    },
                },
            },
            devices: [],
            selected_device: null,
        };
        const page = setup({ '/local-inference/status': response(localOnlyStatus) });
        const pending = page.dialog.confirmLocalProvider({ llmAvailable: true });
        await vi.waitFor(() => expect(page.dialog.isOpen()).toBe(true));
        const text = page.document.querySelector('.local-model-dialog').textContent;
        expect(text).toContain('local_dialog_mt_named|name=Hy-MT3 7B (StreamRevise)');
        expect(text).toContain('D:/models/hymt3-7b');
        expect(buttons(page.document).map((button) => button.textContent)).toEqual([
            'local_dialog_cancel',
            'local_dialog_use_remote',
            'local_dialog_skip_mt_llm',
        ]);
        await clickButton(page.document, 'local_dialog_skip_mt_llm');
        await expect(pending).resolves.toEqual({ ok: true, skippedTranslation: true });
        expect(page.calls.some((call) => call.url === '/local-inference/download')).toBe(false);

        const confirmMt = page.dialog.confirmTranslationModel({ modelId: 'hymt3-7b' });
        await vi.waitFor(() => expect(page.dialog.isOpen()).toBe(true));
        expect(page.document.querySelector('.local-model-dialog').textContent)
            .toContain('local_dialog_mt_named|name=Hy-MT3 7B (StreamRevise)');
        expect(buttons(page.document).map((button) => button.textContent)).toEqual(['local_dialog_close']);
        await clickButton(page.document, 'local_dialog_close');
        await expect(confirmMt).resolves.toBe(false);
        expect(page.calls.some((call) => call.url === '/local-inference/download')).toBe(false);
        page.dom.window.close();
    });

    it('lets the user choose download directory only when no local models exist yet', async () => {
        let currentDir = 'C:/app/local_models';
        let modelsFoundInDir = false;
        const makeStatus = () => ({
            status: 'ok',
            desktop_folder_picker_available: true,
            config: { translation_model: 'hymt3-1.8b' },
            models: {
                models_dir: currentDir,
                has_any_models: modelsFoundInDir,
                models_dir_env_override: false,
                default_translation_model: 'hymt3-1.8b',
                disk_free_bytes: 500e9,
                asr: { 'qwen3-asr': { ready: modelsFoundInDir, model_ready: modelsFoundInDir, estimated_bytes: 2e9, estimated_vram_bytes: 2.1e9 } },
                translation: {
                    'hymt3-1.8b': {
                        engine: 'hymt3-1.8b',
                        display_name: 'Hy-MT3 1.8B (StreamRevise)',
                        ready: modelsFoundInDir,
                        model_ready: modelsFoundInDir,
                        downloadable: true,
                        estimated_bytes: 1.5e9,
                        estimated_vram_bytes: 1.6e9,
                    },
                },
            },
            devices: [],
            selected_device: null,
        });
        const page = setup({
            '/local-inference/status': () => response(makeStatus()),
            '/local-inference/models-dir/pick': () => response({ status: 'ok', cancelled: false, directory: 'D:/existing_models' }),
            '/local-inference/models-dir': (body) => {
                currentDir = body.directory;
                modelsFoundInDir = true;
                return response({ status: 'ok', models_dir: currentDir, models: makeStatus().models });
            },
        });
        const pending = page.dialog.confirmLocalProvider({ llmAvailable: true });
        await vi.waitFor(() => expect(page.dialog.isOpen()).toBe(true));

        const dirPicker = page.document.querySelector('.local-model-dir-picker');
        expect(dirPicker).not.toBeNull();
        expect(dirPicker.textContent).toContain('C:/app/local_models');

        // Choosing a directory that already contains the models completes immediately without downloading!
        dirPicker.querySelector('button').click();
        await expect(pending).resolves.toEqual({ ok: true, skippedTranslation: false });
        expect(page.calls.some((call) => call.url === '/local-inference/models-dir')).toBe(true);
        expect(page.calls.some((call) => call.url === '/local-inference/download')).toBe(false);
        page.dom.window.close();

        // When models already exist (e.g. ASR ready, MT missing), do NOT show the directory picker in download dialog.
        const pageWithAsr = setup({
            '/local-inference/status': response({
                ...makeStatus(),
                models: {
                    ...makeStatus().models,
                    has_any_models: true,
                    asr: { 'qwen3-asr': { ready: true, model_ready: true, estimated_bytes: 2e9, estimated_vram_bytes: 2.1e9 } },
                    translation: {
                        'hymt3-1.8b': {
                            engine: 'hymt3-1.8b',
                            display_name: 'Hy-MT3 1.8B (StreamRevise)',
                            ready: false,
                            model_ready: false,
                            downloadable: true,
                            estimated_bytes: 1.5e9,
                            estimated_vram_bytes: 1.6e9,
                        },
                    },
                },
            }),
        });
        const pending2 = pageWithAsr.dialog.confirmLocalProvider({ llmAvailable: true });
        await vi.waitFor(() => expect(pageWithAsr.dialog.isOpen()).toBe(true));
        expect(pageWithAsr.document.querySelector('.local-model-dir-picker')).toBeNull();
        await clickButton(pageWithAsr.document, 'local_dialog_cancel');
        await expect(pending2).resolves.toEqual({ ok: false });
        pageWithAsr.dom.window.close();
    });

    it('manages local models: lists, switches active model, downloads, deletes, moves directory, and cleans legacy files', async () => {
        let selectedMt = 'hymt3-1.8b';
        let hymt2Ready = false;
        let legacyCount = 2;
        let modelsDir = 'D:/models';
        const makeStatus = () => ({
            status: 'ok',
            desktop_folder_picker_available: true,
            config: { translation_model: selectedMt },
            models: {
                models_dir: modelsDir,
                has_movable_files: true,
                managed_bytes: 3.5e9,
                disk_free_bytes: 200e9,
                default_translation_model: 'hymt3-1.8b',
                translation_order: ['hymt3-1.8b', 'hymt2', 'hymt3-7b'],
                asr: {
                    'qwen3-asr': {
                        engine: 'qwen3-asr',
                        display_name: 'Qwen3-ASR 1.7B',
                        ready: true,
                        model_ready: true,
                        disk_bytes: 2e9,
                        estimated_bytes: 2e9,
                        estimated_vram_bytes: 2.1e9,
                    },
                },
                translation: {
                    'hymt3-1.8b': {
                        engine: 'hymt3-1.8b',
                        display_name: 'Hy-MT3 1.8B (StreamRevise)',
                        ready: true,
                        model_ready: true,
                        default: true,
                        downloadable: false,
                        disk_bytes: 1.5e9,
                        estimated_bytes: 1.5e9,
                        estimated_vram_bytes: 1.6e9,
                    },
                    hymt2: {
                        engine: 'hymt2',
                        display_name: 'Hy-MT2 1.8B',
                        ready: hymt2Ready,
                        model_ready: hymt2Ready,
                        default: false,
                        downloadable: true,
                        disk_bytes: hymt2Ready ? 1.1e9 : 0,
                        estimated_bytes: 1.1e9,
                        estimated_vram_bytes: 1.3e9,
                    },
                    'hymt3-7b': {
                        engine: 'hymt3-7b',
                        display_name: 'Hy-MT3 7B (StreamRevise)',
                        ready: false,
                        model_ready: false,
                        default: false,
                        downloadable: false,
                        disk_bytes: 0,
                        estimated_bytes: 4.6e9,
                        estimated_vram_bytes: 4.7e9,
                    },
                },
                legacy: { count: legacyCount, bytes: legacyCount ? 500e6 : 0, models_dir: modelsDir },
            },
        });
        const onModelsChanged = vi.fn();
        const showConfirm = vi.fn().mockResolvedValue(true);
        const showToast = vi.fn();
        const page = setup({
            '/local-inference/status': () => response(makeStatus()),
            '/local-inference/download': (body) => {
                if (body.component === 'hymt2') hymt2Ready = true;
                const s = makeStatus();
                return response({ status: 'ok', models: s.models, config: s.config });
            },
            '/local-inference/models/select': (body) => {
                selectedMt = body.translation_model;
                const s = makeStatus();
                return response({ status: 'ok', models: s.models, config: s.config });
            },
            '/local-inference/models/delete': (body) => {
                if (body.component === 'hymt2') hymt2Ready = false;
                if (body.component === 'legacy') legacyCount = 0;
                const s = makeStatus();
                return response({ status: 'ok', removed_bytes: 100, failed: [], models: s.models, config: s.config });
            },
            '/local-inference/models-dir/pick': () => response({ status: 'ok', cancelled: false, directory: 'E:/moved_models' }),
            '/local-inference/models-dir/move': (body) => {
                modelsDir = body.directory;
                const s = makeStatus();
                return response({ status: 'ok', models_dir: modelsDir, failed: [], models: s.models, config: s.config });
            },
            '/local-inference/models-dir/open': () => response({ status: 'ok' }),
        }, { onModelsChanged, showConfirm, showToast });

        const managerPromise = page.dialog.openManager();
        await vi.waitFor(() => expect(page.dialog.isOpen()).toBe(true));
        const closeBtn = page.document.querySelector('.local-model-dialog-header .panel-close-button');
        expect(closeBtn).not.toBeNull();
        expect(closeBtn.querySelector('svg.panel-close-icon')).not.toBeNull();
        expect(closeBtn.textContent).toBe('');

        // Move model directory inside manager
        const storage = () => page.document.querySelector('.local-model-manager-storage');
        expect(storage().textContent).toContain('D:/models');
        [...storage().querySelectorAll('button')].find((b) => b.textContent === 'local_models_dir_move').click();
        await vi.waitFor(() => {
            expect(storage().textContent).toContain('E:/moved_models');
        });
        expect(showToast).toHaveBeenCalled();

        // Open folder inside manager
        [...storage().querySelectorAll('button')].find((b) => b.textContent === 'local_models_dir_open').click();
        await vi.waitFor(() => {
            expect(page.calls.some((call) => call.url === '/local-inference/models-dir/open')).toBe(true);
        });

        // Non-downloadable model that is not installed locally is hidden; installed non-downloadable model stays visible
        expect(page.document.querySelector('[data-model-id="hymt3-7b"]')).toBeNull();
        expect(page.document.querySelector('[data-model-id="hymt3-1.8b"]')).not.toBeNull();

        // Download Hy-MT2 inside the manager
        const hymt2Item = () => page.document.querySelector('[data-model-id="hymt2"]');
        expect(hymt2Item()).not.toBeNull();
        [...hymt2Item().querySelectorAll('button')].find((b) => b.textContent === 'local_dialog_download').click();
        await vi.waitFor(() => {
            expect([...hymt2Item().querySelectorAll('button')].some((b) => b.textContent === 'local_manager_use')).toBe(true);
        });

        // Switch active translation model to Hy-MT2
        [...hymt2Item().querySelectorAll('button')].find((b) => b.textContent === 'local_manager_use').click();
        await vi.waitFor(() => {
            expect(hymt2Item().classList.contains('is-active')).toBe(true);
        });

        // Delete legacy files inside the manager
        const legacyItem = page.document.querySelector('[data-model-id="legacy"]');
        expect(legacyItem).not.toBeNull();
        legacyItem.querySelector('button').click();
        await vi.waitFor(() => {
            expect(page.document.querySelector('[data-model-id="legacy"]')).toBeNull();
        });

        // Delete Hy-MT2 inside the manager
        [...hymt2Item().querySelectorAll('button')].find((b) => b.textContent === 'local_manager_delete').click();
        await vi.waitFor(() => {
            expect([...hymt2Item().querySelectorAll('button')].some((b) => b.textContent === 'local_dialog_download')).toBe(true);
        });

        expect(showConfirm).toHaveBeenCalledTimes(3);
        expect(onModelsChanged).toHaveBeenCalled();

        // Close manager
        await clickButton(page.document, 'close');
        await expect(managerPromise).resolves.toBe(true);
        expect(page.dialog.isOpen()).toBe(false);
        page.dom.window.close();
    });

    it('prompts existing Hy-MT2 users once to upgrade to Hy-MT3 and switches active model after download', async () => {
        let selectedMt = 'hymt2';
        let hymt3Ready = false;
        const makeUpgradeStatus = () => ({
            status: 'ok',
            config: { translation_model: selectedMt },
            models: {
                models_dir: 'D:/models',
                disk_free_bytes: 200e9,
                default_translation_model: 'hymt3-1.8b',
                asr: { 'qwen3-asr': { ready: true, model_ready: true, estimated_bytes: 2e9, estimated_vram_bytes: 2.1e9 } },
                translation: {
                    hymt2: {
                        engine: 'hymt2',
                        display_name: 'Hy-MT2 1.8B',
                        ready: true,
                        model_ready: true,
                        downloadable: true,
                        estimated_bytes: 1.1e9,
                        estimated_vram_bytes: 1.3e9,
                    },
                    'hymt3-1.8b': {
                        engine: 'hymt3-1.8b',
                        display_name: 'Hy-MT3 1.8B (StreamRevise)',
                        ready: hymt3Ready,
                        model_ready: hymt3Ready,
                        downloadable: true,
                        estimated_bytes: 1.13e9,
                        estimated_vram_bytes: 1.35e9,
                    },
                },
                translation_selected: {
                    engine: selectedMt,
                },
            },
            devices: [],
            selected_device: null,
        });
        const onModelsChanged = vi.fn();
        const page = setup({
            '/local-inference/status': () => response(makeUpgradeStatus()),
            '/local-inference/download': (body) => {
                if (body.component === 'hymt3-1.8b') hymt3Ready = true;
                return response({ status: 'ok', models: makeUpgradeStatus().models, config: makeUpgradeStatus().config });
            },
            '/local-inference/models/select': (body) => {
                selectedMt = body.translation_model;
                return response({ status: 'ok', models: makeUpgradeStatus().models, config: makeUpgradeStatus().config });
            },
        }, { onModelsChanged });

        const pending = page.dialog.maybePromptHymt3Upgrade({ needsTranslation: true });
        await vi.waitFor(() => expect(page.dialog.isOpen()).toBe(true));
        const text = page.document.querySelector('.local-model-dialog').textContent;
        expect(text).toContain('local_dialog_hymt3_upgrade_title');
        expect(text).toContain('local_dialog_hymt3_upgrade_desc');
        expect(text).toContain('local_dialog_mt_named|name=Hy-MT3 1.8B (StreamRevise)');
        expect(buttons(page.document).map((b) => b.textContent)).toEqual([
            'local_dialog_hymt3_keep_hymt2',
            'local_dialog_hymt3_upgrade',
        ]);

        await clickButton(page.document, 'local_dialog_hymt3_upgrade');
        await expect(pending).resolves.toEqual({ prompted: true, upgraded: true });
        expect(page.calls.filter((c) => c.url === '/local-inference/download').map((c) => c.body))
            .toEqual([{ component: 'hymt3-1.8b' }]);
        expect(page.calls.filter((c) => c.url === '/local-inference/models/select').map((c) => c.body))
            .toEqual([{ translation_model: 'hymt3-1.8b' }]);
        expect(onModelsChanged).toHaveBeenCalledOnce();
        expect(page.dom.window.localStorage.getItem('hymt3UpgradePromptShown')).toBe('true');

        // Second call does not prompt again.
        await expect(page.dialog.maybePromptHymt3Upgrade({ needsTranslation: true }))
            .resolves.toEqual({ prompted: false, upgraded: false });
        expect(page.dialog.isOpen()).toBe(false);
        page.dom.window.close();
    });

    it('keeps Hy-MT2 and never prompts again after declining the one-time upgrade', async () => {
        const upgradeStatus = {
            status: 'ok',
            config: { translation_model: 'hymt2' },
            models: {
                models_dir: 'D:/models',
                disk_free_bytes: 200e9,
                asr: { 'qwen3-asr': { ready: true, model_ready: true, estimated_bytes: 2e9, estimated_vram_bytes: 2.1e9 } },
                translation: {
                    hymt2: { engine: 'hymt2', display_name: 'Hy-MT2 1.8B', ready: true, model_ready: true, downloadable: true },
                    'hymt3-1.8b': {
                        engine: 'hymt3-1.8b',
                        display_name: 'Hy-MT3 1.8B (StreamRevise)',
                        ready: false,
                        model_ready: false,
                        downloadable: true,
                        estimated_bytes: 1.13e9,
                        estimated_vram_bytes: 1.35e9,
                    },
                },
            },
            devices: [],
            selected_device: null,
        };
        const page = setup({ '/local-inference/status': () => response(upgradeStatus) });

        // Skips when translation is not needed, without burning the one-time flag.
        await expect(page.dialog.maybePromptHymt3Upgrade({ needsTranslation: false }))
            .resolves.toEqual({ prompted: false, upgraded: false });
        expect(page.dom.window.localStorage.getItem('hymt3UpgradePromptShown')).toBeNull();

        const pending = page.dialog.maybePromptHymt3Upgrade({ needsTranslation: true });
        await clickButton(page.document, 'local_dialog_hymt3_keep_hymt2');
        await expect(pending).resolves.toEqual({ prompted: true, upgraded: false });
        expect(page.calls.some((c) => c.url === '/local-inference/download')).toBe(false);
        expect(page.calls.some((c) => c.url === '/local-inference/models/select')).toBe(false);
        expect(page.dom.window.localStorage.getItem('hymt3UpgradePromptShown')).toBe('true');

        await expect(page.dialog.maybePromptHymt3Upgrade({ needsTranslation: true }))
            .resolves.toEqual({ prompted: false, upgraded: false });
        page.dom.window.close();
    });

    it('skips the Hy-MT3 upgrade prompt when Hy-MT3 is already downloaded or Hy-MT2 is not active', async () => {
        const alreadyInstalled = setup({
            '/local-inference/status': response({
                status: 'ok',
                config: { translation_model: 'hymt3-1.8b' },
                models: {
                    asr: { 'qwen3-asr': { ready: true, model_ready: true } },
                    translation: {
                        hymt2: { engine: 'hymt2', ready: true, model_ready: true },
                        'hymt3-1.8b': { engine: 'hymt3-1.8b', ready: true, model_ready: true, downloadable: true },
                    },
                },
            }),
        });
        await expect(alreadyInstalled.dialog.maybePromptHymt3Upgrade({ needsTranslation: true }))
            .resolves.toEqual({ prompted: false, upgraded: false });
        expect(alreadyInstalled.dialog.isOpen()).toBe(false);
        alreadyInstalled.dom.window.close();

        const noHymt2 = setup({
            '/local-inference/status': response({
                status: 'ok',
                config: { translation_model: 'hymt2' },
                models: {
                    asr: { 'qwen3-asr': { ready: true, model_ready: true } },
                    translation: {
                        hymt2: { engine: 'hymt2', ready: false, model_ready: false },
                        'hymt3-1.8b': { engine: 'hymt3-1.8b', ready: false, model_ready: false, downloadable: true },
                    },
                },
            }),
        });
        await expect(noHymt2.dialog.maybePromptHymt3Upgrade({ needsTranslation: true }))
            .resolves.toEqual({ prompted: false, upgraded: false });
        expect(noHymt2.dialog.isOpen()).toBe(false);
        noHymt2.dom.window.close();
    });

    it('shows a resuming status indicator while retrying after a network fluctuation', async () => {
        let finishDownload;
        let pollCallback = null;
        const page = setup({
            '/local-inference/status': response(status({ asrReady: true, mtReady: false })),
            '/local-inference/download': () => new Promise((resolve) => { finishDownload = resolve; }),
            '/local-inference/download/progress': () => response({
                status: 'ok',
                download: {
                    active: true,
                    stage: 'hymt2',
                    done: 500 * 1024 * 1024,
                    total: 1000 * 1024 * 1024,
                    retrying: true,
                    retry_attempt: 2,
                },
            }),
        }, {
            setTimeout: (fn) => {
                pollCallback = fn;
                return 1;
            },
        });
        const pending = page.dialog.confirmTranslationModel();
        await clickButton(page.document, 'local_dialog_download');
        await vi.waitFor(() => expect(typeof pollCallback).toBe('function'));
        await pollCallback();
        const text = page.document.querySelector('.local-model-dialog-progress').textContent;
        expect(text).toContain('local_download_stage_hymt2');
        expect(text).toContain('local_download_retrying');
        finishDownload(response({ status: 'ok' }));
        await expect(pending).resolves.toBe(true);
        page.dom.window.close();
    });

    it('opens remote server prompt from download dialog, returns to download dialog on cancel, and verifies URL before resolving', async () => {
        let probeAttempt = 0;
        const page = setup({
            '/local-inference/status': response(status({ asrReady: false, mtReady: false })),
            '/local-inference/probe': (body) => {
                probeAttempt += 1;
                if (probeAttempt === 1) {
                    return response({
                        status: 'ok',
                        server_url: body.server_url,
                        remote_status: { ready: false, error: 'connection refused' },
                    });
                }
                return response({
                    status: 'ok',
                    server_url: 'wss://demo.trycloudflare.com/s/tok',
                    remote_status: { ready: true, translation_model: 'hymt3-1.8b' },
                });
            },
        });
        const pending = page.dialog.confirmLocalProvider({ llmAvailable: true });
        await clickButton(page.document, 'local_dialog_use_remote');

        // Stacked remote-server modal appears over the download dialog
        await vi.waitFor(() => expect(page.document.querySelector('.local-remote-prompt-dialog')).not.toBeNull());
        const remoteDialog1 = page.document.querySelector('.local-remote-prompt-dialog');
        // Cancel returns to the download dialog intact
        [...remoteDialog1.querySelectorAll('button')].find((b) => b.textContent === 'cancel').click();
        await vi.waitFor(() => expect(page.document.querySelector('.local-remote-prompt-dialog')).toBeNull());
        expect(page.dialog.isOpen()).toBe(true);

        // Open remote-server modal again, test failed probe then verified probe
        await clickButton(page.document, 'local_dialog_use_remote');
        await vi.waitFor(() => expect(page.document.querySelector('.local-remote-prompt-dialog')).not.toBeNull());
        const remoteDialog2 = page.document.querySelector('.local-remote-prompt-dialog');
        const input = remoteDialog2.querySelector('input');
        const confirmBtn = [...remoteDialog2.querySelectorAll('button')].find((b) => b.textContent === 'confirm');

        // First probe fails: inline error shown, modal stays open
        input.value = 'ws://bad.local:18775';
        confirmBtn.click();
        await vi.waitFor(() => {
            const err = remoteDialog2.querySelector('.local-model-dialog-error');
            expect(err.hidden).toBe(false);
            expect(err.textContent).toContain('connection refused');
        });
        expect(page.document.querySelector('.local-remote-prompt-dialog')).not.toBeNull();

        // Second probe succeeds: both dialogs close and resolve with verified remote server URL
        input.value = 'https://demo.trycloudflare.com/s/tok';
        confirmBtn.click();
        await expect(pending).resolves.toEqual({
            ok: true,
            skippedTranslation: false,
            remoteServerUrl: 'wss://demo.trycloudflare.com/s/tok',
            remoteStatus: { ready: true, translation_model: 'hymt3-1.8b' },
        });
        expect(page.dialog.isOpen()).toBe(false);
        expect(page.document.querySelector('.local-remote-prompt-dialog')).toBeNull();
        expect(page.calls.some((call) => call.url === '/local-inference/download')).toBe(false);
        page.dom.window.close();
    });

    it('lists, downloads, switches, and deletes Cohere Transcribe 2.0 in the local model manager', async () => {
        let selectedAsr = 'qwen3-asr';
        let cohereReady = false;
        const makeStatus = () => ({
            status: 'ok',
            config: { asr_model: selectedAsr, translation_model: 'hymt3-1.8b' },
            models: {
                models_dir: 'D:/models',
                disk_free_bytes: 200e9,
                default_asr_model: 'qwen3-asr',
                asr_order: ['qwen3-asr', 'cohere-transcribe-2'],
                asr: {
                    'qwen3-asr': {
                        engine: 'qwen3-asr',
                        display_name: 'Qwen3-ASR 1.7B',
                        ready: true,
                        model_ready: true,
                        downloadable: true,
                        default: true,
                        disk_bytes: 2.0e9,
                        estimated_bytes: 2.03e9,
                        estimated_vram_bytes: 2.1e9,
                    },
                    'cohere-transcribe-2': {
                        engine: 'cohere-transcribe-2',
                        display_name: 'Cohere Transcribe 2.0 (Q5_K_M)',
                        ready: cohereReady,
                        model_ready: cohereReady,
                        downloadable: true,
                        default: false,
                        disk_bytes: cohereReady ? 1.66e9 : 0,
                        estimated_bytes: 1.66e9,
                        estimated_vram_bytes: 1.9e9,
                    },
                },
                asr_selected: { engine: selectedAsr },
                default_translation_model: 'hymt3-1.8b',
                translation_order: ['hymt3-1.8b'],
                translation: {
                    'hymt3-1.8b': {
                        engine: 'hymt3-1.8b',
                        display_name: 'Hy-MT3 1.8B (StreamRevise)',
                        ready: true,
                        model_ready: true,
                        downloadable: true,
                        default: true,
                        disk_bytes: 1.13e9,
                        estimated_bytes: 1.13e9,
                        estimated_vram_bytes: 1.35e9,
                    },
                },
                translation_selected: { engine: 'hymt3-1.8b' },
            },
            devices: [],
            selected_device: null,
        });
        const onModelsChanged = vi.fn();
        const showConfirm = vi.fn().mockResolvedValue(true);
        const page = setup({
            '/local-inference/status': () => response(makeStatus()),
            '/local-inference/download': (body) => {
                if (body.component === 'cohere-transcribe-2') cohereReady = true;
                return response({ status: 'ok', models: makeStatus().models, config: makeStatus().config });
            },
            '/local-inference/models/select': (body) => {
                if (body.asr_model) selectedAsr = body.asr_model;
                return response({ status: 'ok', models: makeStatus().models, config: makeStatus().config });
            },
            '/local-inference/models/delete': (body) => {
                if (body.component === 'cohere-transcribe-2') {
                    cohereReady = false;
                    if (selectedAsr === 'cohere-transcribe-2') selectedAsr = 'qwen3-asr';
                }
                return response({ status: 'ok', models: makeStatus().models, config: makeStatus().config });
            },
        }, { onModelsChanged, showConfirm });

        const managerPromise = page.dialog.openManager();
        const cohereItem = () => page.document.querySelector('[data-model-id="cohere-transcribe-2"]');
        await vi.waitFor(() => expect(cohereItem()).not.toBeNull());
        expect(cohereItem().textContent).toContain('Cohere Transcribe 2.0 (Q5_K_M)');

        // Download Cohere Transcribe 2.0
        [...cohereItem().querySelectorAll('button')].find((b) => b.textContent === 'local_dialog_download').click();
        await vi.waitFor(() => {
            expect([...cohereItem().querySelectorAll('button')].some((b) => b.textContent === 'local_manager_use')).toBe(true);
        });

        // Switch active ASR to Cohere Transcribe 2.0
        [...cohereItem().querySelectorAll('button')].find((b) => b.textContent === 'local_manager_use').click();
        await vi.waitFor(() => {
            expect(cohereItem().classList.contains('is-active')).toBe(true);
        });
        expect(page.calls.some((c) => c.url === '/local-inference/models/select' && c.body.asr_model === 'cohere-transcribe-2')).toBe(true);

        // Delete Cohere Transcribe 2.0
        [...cohereItem().querySelectorAll('button')].find((b) => b.textContent === 'local_manager_delete').click();
        await vi.waitFor(() => {
            expect([...cohereItem().querySelectorAll('button')].some((b) => b.textContent === 'local_dialog_download')).toBe(true);
        });

        await clickButton(page.document, 'close');
        await expect(managerPromise).resolves.toBe(true);
        page.dom.window.close();
    });

    it('downloads selected Cohere Transcribe 2.0 when missing in confirmLocalProvider', async () => {
        const page = setup({
            '/local-inference/status': response({
                status: 'ok',
                config: { asr_model: 'cohere-transcribe-2', translation_model: 'hymt2' },
                models: {
                    models_dir: 'D:/models',
                    disk_free_bytes: 500e9,
                    default_asr_model: 'qwen3-asr',
                    asr: {
                        'qwen3-asr': { engine: 'qwen3-asr', display_name: 'Qwen3-ASR 1.7B', ready: false, estimated_bytes: 2e9, estimated_vram_bytes: 2.1e9 },
                        'cohere-transcribe-2': {
                            engine: 'cohere-transcribe-2',
                            display_name: 'Cohere Transcribe 2.0 (Q5_K_M)',
                            ready: false,
                            estimated_bytes: 1.66e9,
                            estimated_vram_bytes: 1.9e9,
                        },
                    },
                    asr_selected: { engine: 'cohere-transcribe-2' },
                    translation: { hymt2: { engine: 'hymt2', ready: true, model_ready: true, estimated_bytes: 1.1e9, estimated_vram_bytes: 1.3e9 } },
                },
                devices: [],
                selected_device: null,
            }),
            '/local-inference/download': response({ status: 'ok' }),
        });

        const pending = page.dialog.confirmLocalProvider({ llmAvailable: true, asrId: 'cohere-transcribe-2' });
        await vi.waitFor(() => expect(page.dialog.isOpen()).toBe(true));
        expect(page.document.querySelector('.local-model-dialog').textContent)
            .toContain('local_dialog_asr_named|name=Cohere Transcribe 2.0 (Q5_K_M)');
        expect(page.document.querySelector('.local-model-dialog').textContent)
            .toContain('local_asr_badge_ja_strong');
        await clickButton(page.document, 'local_dialog_download');
        await expect(pending).resolves.toEqual({ ok: true, skippedTranslation: false });
        expect(page.calls.filter((c) => c.url === '/local-inference/download').map((c) => c.body))
            .toEqual([{ component: 'cohere-transcribe-2' }]);
        page.dom.window.close();
    });

    it('lets the user switch both ASR and MT models inside the two-model download prompt with language tags', async () => {
        const makeMultiStatus = () => ({
            status: 'ok',
            config: { asr_model: 'qwen3-asr', translation_model: 'hymt3-1.8b' },
            models: {
                models_dir: 'D:/models',
                disk_free_bytes: 500e9,
                default_asr_model: 'qwen3-asr',
                asr_order: ['qwen3-asr', 'cohere-transcribe-2'],
                asr: {
                    'qwen3-asr': {
                        engine: 'qwen3-asr',
                        display_name: 'Qwen3-ASR 1.7B',
                        ready: false,
                        model_ready: false,
                        downloadable: true,
                        default: true,
                        estimated_bytes: 2.0e9,
                        estimated_vram_bytes: 2.1e9,
                    },
                    'cohere-transcribe-2': {
                        engine: 'cohere-transcribe-2',
                        display_name: 'Cohere Transcribe 2.0 (Q5_K_M)',
                        ready: false,
                        model_ready: false,
                        downloadable: true,
                        default: false,
                        estimated_bytes: 1.66e9,
                        estimated_vram_bytes: 1.9e9,
                    },
                },
                default_translation_model: 'hymt3-1.8b',
                translation_order: ['hymt3-1.8b', 'hymt2'],
                translation: {
                    'hymt3-1.8b': {
                        engine: 'hymt3-1.8b',
                        display_name: 'Hy-MT3 1.8B (StreamRevise)',
                        ready: false,
                        model_ready: false,
                        downloadable: true,
                        default: true,
                        estimated_bytes: 1.13e9,
                        estimated_vram_bytes: 1.35e9,
                    },
                    hymt2: {
                        engine: 'hymt2',
                        display_name: 'Hy-MT2 1.8B',
                        ready: false,
                        model_ready: false,
                        downloadable: true,
                        default: false,
                        estimated_bytes: 1.1e9,
                        estimated_vram_bytes: 1.3e9,
                    },
                },
            },
            devices: [],
            selected_device: null,
        });
        const onModelsChanged = vi.fn();
        const page = setup({
            '/local-inference/status': () => response(makeMultiStatus()),
            '/local-inference/download': () => response({ status: 'ok' }),
            '/local-inference/models/select': (body) => response({ status: 'ok', config: body }),
        }, { onModelsChanged });

        const pending = page.dialog.confirmLocalProvider({ llmAvailable: true });
        await vi.waitFor(() => expect(page.dialog.isOpen()).toBe(true));

        // Initial ASR row shows Qwen with Chinese-accuracy badge and both rows have a Switch button
        const asrRow = () => page.document.querySelector('[data-model-kind="asr"]');
        const mtRow = () => page.document.querySelector('[data-model-kind="translation"]');
        expect(asrRow().textContent).toContain('local_asr_badge_zh_strong');
        expect(asrRow().querySelector('.local-model-switch-btn').textContent).toBe('local_dialog_change_model');
        expect(mtRow().querySelector('.local-model-switch-btn').textContent).toBe('local_dialog_change_model');

        // Open ASR switcher, verify both accuracy tags, and choose Cohere
        asrRow().querySelector('.local-model-switch-btn').click();
        const cohereOpt = page.document.querySelector('[data-option-model-id="cohere-transcribe-2"]');
        const qwenOpt = page.document.querySelector('[data-option-model-id="qwen3-asr"]');
        expect(qwenOpt.textContent).toContain('local_asr_badge_zh_strong');
        expect(cohereOpt.textContent).toContain('local_asr_badge_ja_strong');
        cohereOpt.click();

        expect(asrRow().dataset.modelId).toBe('cohere-transcribe-2');
        expect(asrRow().textContent).toContain('local_asr_badge_ja_strong');

        // Switch MT to Hy-MT2
        mtRow().querySelector('.local-model-switch-btn').click();
        page.document.querySelector('[data-option-model-id="hymt2"]').click();
        expect(mtRow().dataset.modelId).toBe('hymt2');

        // Download both downloads the newly chosen models and persists selection
        await clickButton(page.document, 'local_dialog_download_both');
        await expect(pending).resolves.toEqual({ ok: true, skippedTranslation: false });
        expect(page.calls.filter((c) => c.url === '/local-inference/download').map((c) => c.body))
            .toEqual([{ component: 'cohere-transcribe-2' }, { component: 'hymt2' }]);
        expect(page.calls.filter((c) => c.url === '/local-inference/models/select').map((c) => c.body))
            .toEqual([{ asr_model: 'cohere-transcribe-2', translation_model: 'hymt2' }]);
        expect(onModelsChanged).toHaveBeenCalledOnce();
        page.dom.window.close();
    });

    it('lets the user switch models in single-model prompts and skip download when switching to an installed model', async () => {
        const singleMtStatus = {
            status: 'ok',
            config: { asr_model: 'qwen3-asr', translation_model: 'hymt3-1.8b' },
            models: {
                models_dir: 'D:/models',
                disk_free_bytes: 500e9,
                default_asr_model: 'qwen3-asr',
                asr_order: ['qwen3-asr', 'cohere-transcribe-2'],
                asr: {
                    'qwen3-asr': { engine: 'qwen3-asr', display_name: 'Qwen3-ASR 1.7B', ready: false, downloadable: true, estimated_bytes: 2.0e9, estimated_vram_bytes: 2.1e9 },
                    'cohere-transcribe-2': { engine: 'cohere-transcribe-2', display_name: 'Cohere Transcribe 2.0 (Q5_K_M)', ready: true, model_ready: true, downloadable: true, disk_bytes: 1.66e9, estimated_bytes: 1.66e9, estimated_vram_bytes: 1.9e9 },
                },
                default_translation_model: 'hymt3-1.8b',
                translation_order: ['hymt3-1.8b', 'hymt2'],
                translation: {
                    'hymt3-1.8b': { engine: 'hymt3-1.8b', display_name: 'Hy-MT3 1.8B', ready: false, model_ready: false, downloadable: true, estimated_bytes: 1.13e9, estimated_vram_bytes: 1.35e9 },
                    hymt2: { engine: 'hymt2', display_name: 'Hy-MT2 1.8B', ready: true, model_ready: true, downloadable: true, disk_bytes: 1.1e9, estimated_bytes: 1.1e9, estimated_vram_bytes: 1.3e9 },
                },
            },
            devices: [],
            selected_device: null,
        };

        // 1) confirmTranslationModel: switch from missing Hy-MT3 to already-downloaded Hy-MT2
        const pageMt = setup({
            '/local-inference/status': () => response(singleMtStatus),
            '/local-inference/models/select': (body) => response({ status: 'ok', config: body }),
        });
        const pendingMt = pageMt.dialog.confirmTranslationModel();
        await vi.waitFor(() => expect(pageMt.dialog.isOpen()).toBe(true));
        pageMt.document.querySelector('[data-model-kind="translation"] .local-model-switch-btn').click();
        pageMt.document.querySelector('[data-option-model-id="hymt2"]').click();
        expect(pageMt.document.querySelector('[data-model-kind="translation"]').textContent)
            .toContain('local_manager_downloaded');
        await clickButton(pageMt.document, 'confirm');
        await expect(pendingMt).resolves.toBe(true);
        expect(pageMt.calls.some((c) => c.url === '/local-inference/download')).toBe(false);
        expect(pageMt.calls.filter((c) => c.url === '/local-inference/models/select').map((c) => c.body))
            .toEqual([{ translation_model: 'hymt2' }]);
        pageMt.dom.window.close();

        // 2) confirmLocalProvider (ASR only missing): switch missing Qwen to already-downloaded Cohere
        const pageAsr = setup({
            '/local-inference/status': () => response(singleMtStatus),
            '/local-inference/models/select': (body) => response({ status: 'ok', config: body }),
        });
        const pendingAsr = pageAsr.dialog.confirmLocalProvider({ needsTranslation: false, llmAvailable: true });
        await vi.waitFor(() => expect(pageAsr.dialog.isOpen()).toBe(true));
        pageAsr.document.querySelector('[data-model-kind="asr"] .local-model-switch-btn').click();
        pageAsr.document.querySelector('[data-option-model-id="cohere-transcribe-2"]').click();
        await clickButton(pageAsr.document, 'confirm');
        await expect(pendingAsr).resolves.toEqual({ ok: true, skippedTranslation: false });
        expect(pageAsr.calls.some((c) => c.url === '/local-inference/download')).toBe(false);
        expect(pageAsr.calls.filter((c) => c.url === '/local-inference/models/select').map((c) => c.body))
            .toEqual([{ asr_model: 'cohere-transcribe-2' }]);
        pageAsr.dom.window.close();
    });

    it('defers model switching to onSelectModels in openManager and reconciles deleted pending model', async () => {
        const backendConfig = { asr_model: 'qwen3-asr', translation_model: 'hymt3-1.8b' };
        let cohereReady = true;
        let hymt2Ready = true;
        const makeStatus = () => ({
            status: 'ok',
            config: { ...backendConfig },
            models: {
                models_dir: 'D:/models',
                disk_free_bytes: 200e9,
                default_asr_model: 'qwen3-asr',
                asr_order: ['qwen3-asr', 'cohere-transcribe-2'],
                asr: {
                    'qwen3-asr': {
                        engine: 'qwen3-asr',
                        display_name: 'Qwen3-ASR 1.7B',
                        ready: true,
                        model_ready: true,
                        downloadable: true,
                        default: true,
                        disk_bytes: 2.0e9,
                        estimated_bytes: 2.03e9,
                        estimated_vram_bytes: 2.1e9,
                    },
                    'cohere-transcribe-2': {
                        engine: 'cohere-transcribe-2',
                        display_name: 'Cohere Transcribe 2.0 (Q5_K_M)',
                        ready: cohereReady,
                        model_ready: cohereReady,
                        downloadable: true,
                        default: false,
                        disk_bytes: cohereReady ? 1.66e9 : 0,
                        estimated_bytes: 1.66e9,
                        estimated_vram_bytes: 1.9e9,
                    },
                },
                asr_selected: { engine: backendConfig.asr_model },
                default_translation_model: 'hymt3-1.8b',
                translation_order: ['hymt3-1.8b', 'hymt2'],
                translation: {
                    'hymt3-1.8b': {
                        engine: 'hymt3-1.8b',
                        display_name: 'Hy-MT3 1.8B',
                        ready: true,
                        model_ready: true,
                        downloadable: true,
                        default: true,
                        disk_bytes: 1.13e9,
                        estimated_bytes: 1.13e9,
                        estimated_vram_bytes: 1.35e9,
                    },
                    hymt2: {
                        engine: 'hymt2',
                        display_name: 'Hy-MT2 1.8B',
                        ready: hymt2Ready,
                        model_ready: hymt2Ready,
                        downloadable: true,
                        default: false,
                        disk_bytes: hymt2Ready ? 1.1e9 : 0,
                        estimated_bytes: 1.1e9,
                        estimated_vram_bytes: 1.3e9,
                    },
                },
                translation_selected: { engine: backendConfig.translation_model },
            },
            devices: [],
            selected_device: null,
        });

        let selected = { ...backendConfig };
        const onSelectModels = vi.fn((patch) => {
            if (patch.asr_model) selected.asr_model = patch.asr_model;
            if (patch.translation_model) selected.translation_model = patch.translation_model;
        });
        const onModelsChanged = vi.fn();
        const showConfirm = vi.fn().mockResolvedValue(true);
        const page = setup({
            '/local-inference/status': () => response(makeStatus()),
            '/local-inference/models/delete': (body) => {
                if (body.component === 'cohere-transcribe-2') cohereReady = false;
                if (body.component === 'hymt2') hymt2Ready = false;
                return response({ status: 'ok', models: makeStatus().models, config: makeStatus().config });
            },
        }, {
            getSelectedModels: () => ({ ...selected }),
            onSelectModels,
            onModelsChanged,
            showConfirm,
        });

        // Open manager and select Cohere + Hy-MT2 as pending changes
        let managerPromise = page.dialog.openManager();
        await vi.waitFor(() => expect(page.document.querySelector('[data-model-id="cohere-transcribe-2"]')).not.toBeNull());
        [...page.document.querySelector('[data-model-id="cohere-transcribe-2"]').querySelectorAll('button')]
            .find((b) => b.textContent === 'local_manager_use').click();
        [...page.document.querySelector('[data-model-id="hymt2"]').querySelectorAll('button')]
            .find((b) => b.textContent === 'local_manager_use').click();

        expect(page.calls.some((c) => c.url === '/local-inference/models/select')).toBe(false);
        expect(page.document.querySelector('[data-model-id="cohere-transcribe-2"]').classList.contains('is-active')).toBe(true);
        expect(page.document.querySelector('[data-model-id="hymt2"]').classList.contains('is-active')).toBe(true);
        expect(selected).toEqual({ asr_model: 'cohere-transcribe-2', translation_model: 'hymt2' });
        await clickButton(page.document, 'close');
        await managerPromise;

        // Reopen manager: pending choices are still shown as active
        managerPromise = page.dialog.openManager();
        await vi.waitFor(() => {
            expect(page.document.querySelector('[data-model-id="cohere-transcribe-2"]').classList.contains('is-active')).toBe(true);
            expect(page.document.querySelector('[data-model-id="hymt2"]').classList.contains('is-active')).toBe(true);
        });

        // Deleting the pending ASR model falls back to backend config
        [...page.document.querySelector('[data-model-id="cohere-transcribe-2"]').querySelectorAll('button')]
            .find((b) => b.textContent === 'local_manager_delete').click();
        await vi.waitFor(() => {
            expect(page.document.querySelector('[data-model-id="qwen3-asr"]').classList.contains('is-active')).toBe(true);
        });
        expect(selected.asr_model).toBe('qwen3-asr');
        expect(selected.translation_model).toBe('hymt2');
        await clickButton(page.document, 'close');
        await managerPromise;
        page.dom.window.close();
    });
});
