import { describe, expect, it, vi } from 'vitest';
import { createRequire } from 'module';

const require = createRequire(import.meta.url);
const { createPageHarness, defaultFetchResponse } = require('./helpers/page-harness');
const RuntimeFrameController = require('../../static/js/runtime-frame-controller.js');
const UiFeedbackController = require('../../static/js/ui-feedback-controller.js');

describe('VRChat env warning toast and Other tab', () => {
    it('shows persistent yellow warning toast with clickable blue action opening Other tab', () => {
        const showToast = vi.fn();
        const openSettings = vi.fn();
        const controller = RuntimeFrameController.create({
            t: (key, params = {}) => `${key}:${params.port || ''}`,
            actions: { showToast, openSettings },
        });
        controller.handle({
            type: 'vrchat_env_warning',
            warnings: [{
                code: 'vrchat_not_running',
                message_key: 'env_warn_vrchat_not_running',
                params: { port: 9000 },
                focus_key: 'env_check_vrchat_running',
            }],
        });
        expect(showToast).toHaveBeenCalledTimes(1);
        const [msg, isError, opts] = showToast.mock.calls[0];
        expect(msg).toBe('env_warn_vrchat_not_running:9000');
        expect(isError).toBe(false);
        expect(opts.variant).toBe('warning');
        expect(opts.persistent).toBe(true);
        expect(opts.actionLabel).toBe('env_warn_dont_show_again:');
        opts.onAction();
        expect(openSettings).toHaveBeenCalledWith('about', { focus: 'env_check_vrchat_running' });
    });

    it('applies warning class to toast element', async () => {
        const page = await createPageHarness({ page: 'index' });
        try {
            const toastHost = page.document.getElementById('toast');
            const ui = UiFeedbackController.create({
                document: page.document,
                toast: toastHost,
                t: (k) => k,
            });
            ui.showToast('Warning message', false, { variant: 'warning', persistent: true, actionLabel: '不再提示', onAction: () => {} });
            const el = toastHost.querySelector('.toast.warning');
            expect(el).not.toBeNull();
            expect(el.querySelector('.toast-action').textContent).toBe('不再提示');
            expect(el.querySelector('.toast-close')).not.toBeNull();
        } finally {
            page.close();
        }
    });

    it('hides VRChat utility and env check cards when VRChat pack is off and saves toggles when on', async () => {
        const uiConfigOff = {
            vrchat_other_settings: {
                double_mute_clear_enabled: true,
                enable_arabic_reshaper: true,
                osc_udp_fallback_enabled: true,
                env_check_vrchat_running: true,
                env_check_udp_port_conflict: true,
                env_check_vrchat_osc: true,
                env_check_accelerator: true,
            },
        };
        const page = await createPageHarness({
            page: 'settings',
            featurePacks: { vrchat: false },
            uiConfig: uiConfigOff,
            fetch: async (url, req = {}) => defaultFetchResponse(url, {
                ...req,
                uiConfig: uiConfigOff,
                featurePacks: { vrchat: false },
            }),
        });
        try {
            const doc = page.document;
            expect(doc.getElementById('otherVrchatToolsCard').hidden).toBe(true);
            expect(doc.getElementById('otherEnvChecksCard').hidden).toBe(true);
        } finally {
            page.close();
        }

        const uiConfigOn = { ...uiConfigOff };
        const pageOn = await createPageHarness({
            page: 'settings',
            featurePacks: { vrchat: true },
            uiConfig: uiConfigOn,
            fetch: async (url, req = {}) => defaultFetchResponse(url, {
                ...req,
                uiConfig: uiConfigOn,
                featurePacks: { vrchat: true },
            }),
        });
        try {
            const doc = pageOn.document;
            expect(doc.getElementById('otherVrchatToolsCard').hidden).toBe(false);
            expect(doc.getElementById('otherEnvChecksCard').hidden).toBe(false);
            const accToggle = doc.getElementById('envCheckAcceleratorToggle');
            const fbToggle = doc.getElementById('otherOscUdpFallbackToggle');
            expect(accToggle.checked).toBe(true);
            expect(fbToggle.checked).toBe(true);
            accToggle.click();
            fbToggle.click();
            doc.getElementById('unsavedConfirmBtn').click();
            await pageOn.flush(12);
            const post = pageOn.fetchCalls.find(([url, req]) => url === '/vrchat-other-settings' && req?.method === 'POST');
            expect(post).toBeTruthy();
            expect(JSON.parse(post[1].body).env_check_accelerator).toBe(false);
            expect(JSON.parse(post[1].body).osc_udp_fallback_enabled).toBe(false);
        } finally {
            pageOn.close();
        }
    });
});
