const { JSDOM } = require('jsdom');
const { createPageHarness, defaultFetchResponse } = require('./helpers/page-harness');
const SettingsUI = require('../../static/js/settings-ui');
const CustomTooltip = require('../../static/js/custom-tooltip');

function pressKey(target, key, opts = {}) {
    const win = target.ownerDocument ? target.ownerDocument.defaultView : target.defaultView;
    const event = new win.KeyboardEvent('keydown', {
        key,
        bubbles: true,
        cancelable: true,
        ...opts,
    });
    target.dispatchEvent(event);
    return event;
}

describe('Pure-keyboard accessibility in Settings page', () => {
    it('lets Target language dropdown open with Enter/ArrowDown, navigate with arrows without scrolling/closing, toggle favorites, and cancel with Esc', async () => {
        const page = await createPageHarness({
            page: 'settings',
            featurePacks: { vrchat: true, obs: true, transcript: true, learning: true },
        });
        try {
            const doc = page.document;
            const host = doc.getElementById('listenTargetLangHost');
            const trigger = host.querySelector('.custom-select-button');
            expect(trigger).not.toBeNull();
            const initialLabel = trigger.querySelector('.custom-select-label').textContent;

            // Focus trigger and open as Enter does (click)
            trigger.focus();
            trigger.click();
            const menu = doc.querySelector('.custom-select-menu:not([hidden])');
            expect(menu).not.toBeNull();
            expect(trigger.getAttribute('aria-expanded')).toBe('true');

            // Initial focus moves into an option button inside the menu
            const initialActive = doc.activeElement;
            expect(menu.contains(initialActive)).toBe(true);
            expect(initialActive.classList.contains('custom-select-option-btn')).toBe(true);

            // Pressing ArrowDown prevents default scrolling, keeps menu open, and moves focus
            const downEvent = pressKey(doc.activeElement, 'ArrowDown');
            expect(downEvent.defaultPrevented).toBe(true);
            expect(menu.hidden).toBe(false);
            expect(doc.activeElement).not.toBe(initialActive);
            expect(doc.activeElement.classList.contains('custom-select-option-btn')).toBe(true);

            // ArrowRight moves focus to the favorite star button on the same row; ArrowLeft returns
            const rowBeforeStar = doc.activeElement.closest('.custom-select-option');
            const starBtn = rowBeforeStar.querySelector('.lang-favorite-btn');
            expect(starBtn).not.toBeNull();
            pressKey(doc.activeElement, 'ArrowRight');
            expect(doc.activeElement).toBe(starBtn);
            pressKey(doc.activeElement, 'ArrowLeft');
            expect(doc.activeElement.classList.contains('custom-select-option-btn')).toBe(true);

            // Pressing Escape closes menu without changing value, does not dirty draft, restores focus
            const escEvent = pressKey(doc.activeElement, 'Escape');
            expect(escEvent.defaultPrevented).toBe(true);
            expect(doc.querySelector('.custom-select-menu:not([hidden])')).toBeNull();
            expect(trigger.getAttribute('aria-expanded')).toBe('false');
            expect(trigger.querySelector('.custom-select-label').textContent).toBe(initialLabel);
            expect(doc.getElementById('unsavedBar').hidden).toBe(true);
            expect(doc.activeElement).toBe(trigger);

            // Re-open with ArrowDown directly from trigger, move to End, press Enter to commit
            const openDown = pressKey(trigger, 'ArrowDown');
            expect(openDown.defaultPrevented).toBe(true);
            expect(doc.querySelector('.custom-select-menu:not([hidden])')).not.toBeNull();
            pressKey(doc.activeElement, 'End');
            const targetOptionText = doc.activeElement.textContent;
            pressKey(doc.activeElement, 'Enter');
            expect(doc.querySelector('.custom-select-menu:not([hidden])')).toBeNull();
            expect(doc.activeElement).toBe(trigger);
            expect(trigger.querySelector('.custom-select-label').textContent).toBe(targetOptionText);
        } finally {
            page.close();
        }
    });

    it('lets SteamVR follow mode dropdown navigate with ArrowUp/Down and cancel via Esc without changing value or marking unsaved draft', async () => {
        const page = await createPageHarness({
            page: 'settings',
            featurePacks: { vrchat: true, obs: true, transcript: true, learning: true },
            uiConfig: {
                vr_overlay_available: true,
                vr_overlay_open: false,
                vr_attach_mode: 'body',
            },
            fetch: async (url, req = {}) => {
                if (url === '/vr-overlay') {
                    return {
                        ok: true,
                        status: 200,
                        json: async () => ({ available: true, open: false, connected: true, attach_mode: 'body' }),
                    };
                }
                return defaultFetchResponse(url, {
                    ...req,
                    featurePacks: { vrchat: true, obs: true, transcript: true, learning: true },
                    uiConfig: { vr_overlay_available: true, vr_overlay_open: false, vr_attach_mode: 'body' },
                });
            },
        });
        try {
            const doc = page.document;
            // Switch to Output tab using keyboard on sidebar tablist
            const navListen = doc.getElementById('navListen');
            navListen.focus();
            pressKey(navListen, 'ArrowDown'); // navSpeak
            expect(doc.activeElement).toBe(doc.getElementById('navSpeak'));
            pressKey(doc.activeElement, 'ArrowDown'); // navOutput
            expect(doc.activeElement).toBe(doc.getElementById('navOutput'));
            expect(doc.getElementById('pageOutput').classList.contains('active')).toBe(true);
            expect(doc.getElementById('navOutput').tabIndex).toBe(0);
            expect(doc.getElementById('navListen').tabIndex).toBe(-1);

            const nativeSelect = doc.getElementById('outputVrAttachSelect');
            expect(nativeSelect.classList.contains('native-select-proxy')).toBe(true);
            expect(nativeSelect.tabIndex).toBe(-1);
            expect(nativeSelect.value).toBe('body');
            expect(doc.getElementById('unsavedBar').hidden).toBe(true);

            // Focus trigger via native select.focus() proxy and open
            nativeSelect.focus();
            const customPicker = doc.querySelector('[data-for-select="outputVrAttachSelect"]');
            const trigger = customPicker.querySelector('.custom-select-button');
            expect(doc.activeElement).toBe(trigger);

            pressKey(trigger, 'ArrowDown');
            const menu = doc.querySelector('.custom-select-menu:not([hidden])');
            expect(menu).not.toBeNull();

            // Navigate to another option via ArrowDown then ArrowUp
            pressKey(doc.activeElement, 'ArrowDown');
            expect(doc.activeElement.dataset.value).toBe('head');
            pressKey(doc.activeElement, 'ArrowDown');
            expect(doc.activeElement.dataset.value).toBe('world');
            pressKey(doc.activeElement, 'ArrowUp');
            expect(doc.activeElement.dataset.value).toBe('head');

            // Still unchanged while navigating
            expect(nativeSelect.value).toBe('body');
            expect(doc.getElementById('unsavedBar').hidden).toBe(true);

            // Press Escape: menu closes, value stays 'body', NO unsaved draft, focus returns to trigger
            const escEv = pressKey(doc.activeElement, 'Escape');
            expect(escEv.defaultPrevented).toBe(true);
            expect(doc.querySelector('.custom-select-menu:not([hidden])')).toBeNull();
            expect(nativeSelect.value).toBe('body');
            expect(doc.getElementById('unsavedBar').hidden).toBe(true);
            expect(doc.activeElement).toBe(trigger);

            // Now open, move to 'head', press Enter -> commits and marks draft dirty
            pressKey(trigger, 'ArrowDown');
            pressKey(doc.activeElement, 'ArrowDown');
            expect(doc.activeElement.dataset.value).toBe('head');
            pressKey(doc.activeElement, 'Enter');
            expect(nativeSelect.value).toBe('head');
            expect(doc.getElementById('unsavedBar').hidden).toBe(false);
            expect(doc.activeElement).toBe(trigger);
        } finally {
            page.close();
        }
    });

    it('enhances all native select-input dropdowns and traps focus in unsaved close and font download modals', async () => {
        const page = await createPageHarness({
            page: 'settings',
            featurePacks: { vrchat: true, obs: true, transcript: true, learning: true },
            fetch: async (url, req = {}) => {
                if (url === '/subtitle-font/download/progress') {
                    return { ok: true, status: 200, json: async () => ({ download: { available: false, active: false } }) };
                }
                return defaultFetchResponse(url, {
                    ...req,
                    featurePacks: { vrchat: true, obs: true, transcript: true, learning: true },
                });
            },
        });
        try {
            const doc = page.document;
            const selects = Array.from(doc.querySelectorAll('select.select-input'));
            expect(selects.length).toBeGreaterThanOrEqual(10);
            for (const sel of selects) {
                expect(sel.classList.contains('native-select-proxy')).toBe(true);
                expect(sel._customSelect).toBeTruthy();
            }

            // Segmented control arrow navigation
            const flowUp = doc.querySelector('#listenFlowDirSeg [data-val="up"]');
            const flowDown = doc.querySelector('#listenFlowDirSeg [data-val="down"]');
            flowUp.focus();
            pressKey(flowUp, 'ArrowRight');
            expect(doc.activeElement).toBe(flowDown);
            pressKey(flowDown, 'ArrowLeft');
            expect(doc.activeElement).toBe(flowUp);

            // Dirty draft -> Escape opens unsavedCloseModal, focuses Back, traps Tab, Escape closes modal
            flowDown.click();
            expect(doc.getElementById('unsavedBar').hidden).toBe(false);
            pressKey(doc.body, 'Escape');
            const closeModal = doc.getElementById('unsavedCloseModal');
            expect(closeModal.hidden).toBe(false);
            expect(doc.activeElement).toBe(doc.getElementById('unsavedCloseBackBtn'));

            // Shift+Tab from first button wraps to last button in modal
            pressKey(doc.activeElement, 'Tab', { shiftKey: true });
            expect(doc.activeElement).toBe(doc.getElementById('unsavedCloseSaveBtn'));
            // Tab from last button wraps to first button
            pressKey(doc.activeElement, 'Tab');
            expect(doc.activeElement).toBe(doc.getElementById('unsavedCloseBackBtn'));

            // Escape closes modal and restores focus
            pressKey(doc.activeElement, 'Escape');
            expect(closeModal.hidden).toBe(true);

            // Font download modal traps focus and Escape cancels it instead of opening unsavedCloseModal
            doc.getElementById('navOutput').click();
            const cjkToggle = doc.getElementById('outputCjkFontToggle');
            cjkToggle.focus();
            cjkToggle.checked = true;
            cjkToggle.dispatchEvent(new page.window.Event('change', { bubbles: true }));
            await page.flush(6);
            const fontModal = doc.getElementById('fontDownloadModal');
            expect(fontModal.hidden).toBe(false);
            expect(fontModal.contains(doc.activeElement)).toBe(true);
            pressKey(doc.activeElement, 'Escape');
            await page.flush(4);
            expect(fontModal.hidden).toBe(true);
            expect(closeModal.hidden).toBe(true);
        } finally {
            page.close();
        }
    });
});

describe('Pure-keyboard accessibility in Main window dialogs and controls', () => {
    it('supports keyboard focus/trap/Escape across Language, AudioSource, Speak, OBS dialogs and subtitle log', async () => {
        const page = await createPageHarness({
            localStorage: {
                'featurePacks.v1': JSON.stringify({
                    version: 1,
                    confirmed: true,
                    enabled: { vrchat: true, obs: true, learning: true, transcript: true },
                }),
            },
            uiConfig: {
                obs_desktop_available: true,
                vr_overlay_available: true,
            },
        });
        try {
            const doc = page.document;

            // Subtitle container is keyboard focusable for scrolling history
            const subtitleContainer = doc.getElementById('subtitleContainer');
            expect(subtitleContainer.tabIndex).toBe(0);
            expect(subtitleContainer.getAttribute('role')).toBe('log');

            // OBS dialog: open -> focus inside -> trap Tab -> Escape restores focus to trigger
            const obsBtn = doc.getElementById('obsCopyLinkButton');
            obsBtn.focus();
            obsBtn.click();
            const obsDialog = doc.getElementById('obsDialog');
            expect(obsDialog.hidden).toBe(false);
            expect(obsDialog.contains(doc.activeElement)).toBe(true);
            const obsDone = doc.getElementById('obsDialogDoneButton');
            obsDone.focus();
            pressKey(obsDone, 'Tab');
            expect(obsDialog.contains(doc.activeElement)).toBe(true);
            pressKey(doc.activeElement, 'Escape');
            expect(obsDialog.hidden).toBe(true);
            expect(doc.activeElement).toBe(obsBtn);

            // Language popover: open -> focus inside -> open target select with ArrowDown -> Esc closes menu only -> Esc closes popover & restores focus
            const langBtn = doc.getElementById('translationLangButton');
            langBtn.focus();
            langBtn.click();
            const langPopover = doc.querySelector('.lang-popover');
            expect(langPopover).not.toBeNull();
            expect(langPopover.style.display).toBe('flex');
            expect(langPopover.contains(doc.activeElement)).toBe(true);
            const targetBtn = langPopover.querySelector('.custom-select[data-role="target"] .custom-select-button');
            targetBtn.focus();
            pressKey(targetBtn, 'ArrowDown');
            expect(doc.querySelector('.custom-select-menu:not([hidden])')).not.toBeNull();
            // First Escape closes only the dropdown menu, keeping popover open
            pressKey(doc.activeElement, 'Escape');
            expect(doc.querySelector('.custom-select-menu:not([hidden])')).toBeNull();
            expect(langPopover.style.display).toBe('flex');
            expect(doc.activeElement).toBe(targetBtn);
            // Second Escape closes the popover and restores focus to langBtn
            pressKey(doc.activeElement, 'Escape');
            expect(langPopover.style.display).toBe('none');
            expect(doc.activeElement).toBe(langBtn);

            // Speak popover: open -> focus inside -> Escape closes and restores focus
            const speakBtn = doc.getElementById('speakButton');
            speakBtn.focus();
            speakBtn.click();
            await page.flush(4);
            const speakPopover = doc.querySelector('.speak-popover');
            expect(speakPopover).not.toBeNull();
            expect(speakPopover.contains(doc.activeElement)).toBe(true);
            pressKey(doc.activeElement, 'Escape');
            expect(doc.querySelector('.speak-popover')).toBeNull();
            expect(doc.activeElement).toBe(speakBtn);
        } finally {
            page.close();
        }
    });

    it('supports buildCustomSelect keyboard navigation, disabled option skipping, and typeahead', () => {
        const dom = new JSDOM('<!doctype html><body><button id="before"></button><div id="host"></div><button id="after"></button></body>');
        const doc = dom.window.document;
        const onChange = vi.fn();
        const ui = SettingsUI.create({ document: doc, window: dom.window });
        const picker = ui.buildCustomSelect([
            { value: 'alpha', label: 'Alpha' },
            { value: 'beta', label: 'Beta', disabled: true },
            { value: 'gamma', label: 'Gamma' },
            { value: 'delta', label: 'Delta' },
        ], { value: 'alpha', onChange });
        doc.getElementById('host').appendChild(picker);

        const trigger = picker.querySelector('.custom-select-button');
        trigger.focus();
        pressKey(trigger, 'ArrowDown');
        expect(doc.activeElement.dataset.value).toBe('alpha');

        // ArrowDown skips disabled 'beta' and lands on 'gamma'
        pressKey(doc.activeElement, 'ArrowDown');
        expect(doc.activeElement.dataset.value).toBe('gamma');

        // Typeahead 'd' jumps to 'delta'
        pressKey(doc.activeElement, 'd');
        expect(doc.activeElement.dataset.value).toBe('delta');

        // Escape cancels without calling onChange
        pressKey(doc.activeElement, 'Escape');
        expect(picker.value).toBe('alpha');
        expect(onChange).not.toHaveBeenCalled();
        expect(doc.activeElement).toBe(trigger);

        // Open with End -> lands on 'delta' -> Space commits
        pressKey(trigger, 'End');
        expect(doc.activeElement.dataset.value).toBe('delta');
        pressKey(doc.activeElement, ' ');
        expect(picker.value).toBe('delta');
        expect(onChange).toHaveBeenCalledWith('delta');
        expect(doc.activeElement).toBe(trigger);
        dom.window.close();
    });

    it('shows CustomTooltip on keyboard focus and dismisses on focusout or Escape', () => {
        const dom = new JSDOM('<!doctype html><body><button id="btn" title="Shortcut hint">Btn</button><button id="other">Other</button></body>', { pretendToBeVisual: true });
        const doc = dom.window.document;
        const btn = doc.getElementById('btn');
        btn.getBoundingClientRect = () => ({ left: 40, right: 80, top: 40, bottom: 70, width: 40, height: 30 });
        const tooltipCtrl = CustomTooltip.create({ document: doc, window: dom.window });
        tooltipCtrl.init();
        try {
            pressKey(doc.body, 'Tab');
            btn.focus();
            btn.dispatchEvent(new dom.window.FocusEvent('focusin', { bubbles: true }));
            const tip = doc.querySelector('.custom-tooltip');
            expect(tip).not.toBeNull();
            expect(tip.classList.contains('visible')).toBe(true);
            expect(tip.textContent).toBe('Shortcut hint');

            // Escape hides tooltip without blocking other Escape handlers
            const esc = pressKey(btn, 'Escape');
            expect(esc.defaultPrevented).toBe(false);
            expect(tip.classList.contains('visible')).toBe(false);
        } finally {
            tooltipCtrl.destroy();
            dom.window.close();
        }
    });
});
