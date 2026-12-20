(function (root) {
    'use strict';

    const ALL_THEMES = ['dark', 'light', 'chroma'];
    const THEME_ICONS = { dark: 'moon', light: 'sun', chroma: 'sparkles' };

    function create(options = {}) {
        const documentRef = options.document || root.document;
        const windowRef = options.window || root;
        const storage = options.storage || root.localStorage;
        const actions = options.actions || {};
        const listeners = [];
        let initialized = false;

        function getAvailableThemes(enableChromaTheme = false) {
            return enableChromaTheme ? [...ALL_THEMES] : ['dark', 'light'];
        }

        function applyTheme(theme, applyOptions = {}) {
            const available = getAvailableThemes(!!applyOptions.enableChromaTheme);
            const normalized = available.includes(theme) ? theme : 'dark';
            documentRef.body.classList.remove('dark-theme', 'chroma-theme');
            if (normalized === 'dark') documentRef.body.classList.add('dark-theme');
            if (normalized === 'chroma') documentRef.body.classList.add('chroma-theme');
            if (applyOptions.themeIcon && typeof applyOptions.setControlIcon === 'function') {
                applyOptions.setControlIcon(applyOptions.themeIcon, THEME_ICONS[normalized]);
            }
            if (applyOptions.persist !== false) {
                try { storage.setItem('theme', normalized); } catch (error) { /* ignore */ }
            }
            if (typeof applyOptions.onApplied === 'function') applyOptions.onApplied(normalized);
            return normalized;
        }

        function setPanelOpen(panel, overlay, open) {
            if (panel) {
                panel.hidden = !open;
                panel.setAttribute('aria-hidden', open ? 'false' : 'true');
            }
            if (overlay) overlay.hidden = !open;
        }

        function positionPopoverAtBaseline(panel, prepareBaseline, { verticalRatio = 0.5, minTop = 18 } = {}) {
            // Measure the reference state without changing the live draft or
            // moving the panel when its visible contents expand/collapse.
            const baseline = panel.cloneNode(true);
            baseline.removeAttribute('id');
            baseline.querySelectorAll('[id]').forEach((element) => element.removeAttribute('id'));
            baseline.setAttribute('aria-hidden', 'true');
            baseline.inert = true;
            Object.assign(baseline.style, {
                display: 'block', visibility: 'hidden', pointerEvents: 'none',
                top: '0px', maxHeight: 'none', height: 'auto', overflow: 'visible',
            });
            prepareBaseline(baseline);
            documentRef.body.appendChild(baseline);
            try {
                const top = Math.max(minTop, Math.round((windowRef.innerHeight - baseline.getBoundingClientRect().height) * verticalRatio));
                panel.style.setProperty('--lang-popover-top', `${top}px`);
            } finally {
                baseline.remove();
            }
        }

        function positionDropdownMenu(trigger, menu) {
            const rect = trigger.getBoundingClientRect();
            const gap = 6;
            const viewportPadding = 8;
            const menuWidth = Math.max(rect.width, 180);
            menu.style.maxHeight = '';
            const naturalHeight = menu.offsetHeight;
            const maxHeight = Math.min(260, Math.max(160, windowRef.innerHeight - 2 * viewportPadding));
            const spaceBelow = windowRef.innerHeight - rect.bottom - viewportPadding;
            const spaceAbove = rect.top - viewportPadding;
            const openUp = spaceBelow < 170 && spaceAbove > spaceBelow;
            const menuHeight = Math.min(
                maxHeight,
                openUp ? Math.max(120, spaceAbove - gap) : Math.max(120, spaceBelow - gap),
            );
            const actualHeight = Math.min(menuHeight, naturalHeight);
            const left = Math.min(
                Math.max(viewportPadding, rect.left),
                Math.max(viewportPadding, windowRef.innerWidth - viewportPadding - menuWidth),
            );
            const top = openUp
                ? Math.max(viewportPadding, rect.top - gap - actualHeight)
                : Math.min(windowRef.innerHeight - viewportPadding - actualHeight, rect.bottom + gap);
            menu.style.left = `${Math.round(left)}px`;
            menu.style.top = `${Math.round(top)}px`;
            menu.style.width = `${Math.round(menuWidth)}px`;
            menu.style.maxHeight = `${Math.round(menuHeight)}px`;
        }

        const FOCUSABLE_SELECTOR = [
            'button:not(:disabled)',
            'a[href]',
            'input:not(:disabled):not([type="hidden"])',
            'select:not(:disabled)',
            'textarea:not(:disabled)',
            'summary',
            '[tabindex]:not([tabindex="-1"])',
        ].join(', ');

        function isElementVisibleForFocus(element) {
            if (!element || element.hidden) return false;
            if (typeof element.closest === 'function' && element.closest('[hidden], [aria-hidden="true"]')) {
                return false;
            }
            if (element.classList && element.classList.contains('native-select-proxy')) return false;
            if (element.style && (element.style.display === 'none' || element.style.visibility === 'hidden')) {
                return false;
            }
            if (typeof windowRef.getComputedStyle === 'function') {
                try {
                    const style = windowRef.getComputedStyle(element);
                    if (style && (style.display === 'none' || style.visibility === 'hidden')) return false;
                } catch (_) {
                    // ignore style read errors in synthetic environments
                }
            }
            return true;
        }

        function getFocusableElements(container) {
            if (!container || typeof container.querySelectorAll !== 'function') return [];
            const candidates = Array.from(container.querySelectorAll(FOCUSABLE_SELECTOR));
            return candidates.filter((el) => {
                if (el.disabled) return false;
                if (el.getAttribute && el.getAttribute('tabindex') === '-1') return false;
                return isElementVisibleForFocus(el);
            });
        }

        function focusFirstInContainer(container, preferred = null) {
            if (!container) return false;
            if (preferred && container.contains(preferred) && !preferred.disabled && isElementVisibleForFocus(preferred)) {
                preferred.focus();
                return true;
            }
            const focusables = getFocusableElements(container);
            if (focusables.length) {
                focusables[0].focus();
                return true;
            }
            if (typeof container.focus === 'function') {
                if (!container.hasAttribute('tabindex')) container.setAttribute('tabindex', '-1');
                container.focus();
                return true;
            }
            return false;
        }

        function trapFocusInContainer(container, event) {
            if (!container || !event || event.key !== 'Tab') return false;
            const focusables = getFocusableElements(container);
            if (!focusables.length) {
                event.preventDefault();
                if (typeof container.focus === 'function') {
                    if (!container.hasAttribute('tabindex')) container.setAttribute('tabindex', '-1');
                    container.focus();
                }
                return true;
            }
            const first = focusables[0];
            const last = focusables[focusables.length - 1];
            const active = documentRef.activeElement;
            if (event.shiftKey) {
                if (!container.contains(active) || active === first || active === container) {
                    event.preventDefault();
                    last.focus();
                    return true;
                }
            } else if (!container.contains(active) || active === last || active === container) {
                event.preventDefault();
                first.focus();
                return true;
            }
            return false;
        }

        function restoreFocus(element) {
            if (!element || !element.isConnected || element.disabled) return false;
            if (!isElementVisibleForFocus(element)) return false;
            if (typeof element.focus === 'function') {
                element.focus();
                return true;
            }
            return false;
        }

        function buildCustomSelect(selectOptions, {
            value = null,
            onChange = null,
            disabled = false,
            getOptions = null,
            ariaLabel = '',
            ariaLabelledBy = '',
        } = {}) {
            const picker = documentRef.createElement('div');
            picker.className = 'custom-select';
            let currentValue = value;
            let isDisabled = !!disabled;
            let menu = null;
            let typeaheadBuffer = '';
            let typeaheadTimer = null;
            const resolveOptions = () => {
                const list = typeof getOptions === 'function' ? getOptions() : selectOptions;
                return Array.isArray(list) ? list : [];
            };

            const trigger = documentRef.createElement('button');
            trigger.type = 'button';
            trigger.className = 'custom-select-button';
            trigger.setAttribute('aria-haspopup', 'listbox');
            trigger.setAttribute('aria-expanded', 'false');
            if (ariaLabel) trigger.setAttribute('aria-label', ariaLabel);
            if (ariaLabelledBy) trigger.setAttribute('aria-labelledby', ariaLabelledBy);
            if (isDisabled) {
                trigger.disabled = true;
                picker.classList.add('disabled');
            }
            const label = documentRef.createElement('span');
            label.className = 'custom-select-label';
            const chevron = documentRef.createElement('span');
            chevron.className = 'custom-select-chevron';
            chevron.setAttribute('aria-hidden', 'true');
            trigger.append(label, chevron);
            picker.appendChild(trigger);

            const clearTypeahead = () => {
                typeaheadBuffer = '';
                if (typeaheadTimer !== null) {
                    windowRef.clearTimeout(typeaheadTimer);
                    typeaheadTimer = null;
                }
            };

            const renderLabel = () => {
                const match = resolveOptions().find((entry) => entry.value === currentValue);
                label.textContent = match ? match.label : '';
            };
            const reposition = () => { if (menu) positionDropdownMenu(trigger, menu); };
            const onScroll = (event) => {
                if (menu && event.target && (event.target === menu || menu.contains(event.target))) return;
                const target = event.target;
                if (
                    target === windowRef || target === documentRef || target === documentRef.body
                    || target === documentRef.documentElement
                    || (target && typeof target.contains === 'function' && target.contains(picker))
                ) reposition();
            };
            const onMouseDown = (event) => {
                if (!picker.contains(event.target) && !(menu && menu.contains(event.target))) {
                    close({ restoreFocus: false });
                }
            };

            const getEnabledOptionButtons = () => {
                if (!menu) return [];
                return Array.from(menu.querySelectorAll('.custom-select-option'))
                    .filter((btn) => btn.getAttribute('aria-disabled') !== 'true');
            };

            const focusOptionButton = (btn) => {
                if (!btn) return;
                try {
                    btn.focus({ preventScroll: true });
                } catch (_) {
                    btn.focus();
                }
                if (typeof btn.scrollIntoView === 'function') {
                    btn.scrollIntoView({ block: 'nearest' });
                }
            };

            const commitOptionButton = (btn) => {
                if (!btn || btn.getAttribute('aria-disabled') === 'true') return;
                const entry = btn._selectEntry;
                const nextVal = entry ? entry.value : btn.dataset.value;
                const changed = currentValue !== nextVal;
                currentValue = nextVal;
                renderLabel();
                close({ restoreFocus: true });
                if (changed && typeof onChange === 'function') onChange(nextVal);
            };

            const onKeyDown = (event) => {
                if (!menu) return;
                const key = event.key;
                if (key === 'Escape') {
                    event.preventDefault();
                    event.stopPropagation();
                    if (typeof event.stopImmediatePropagation === 'function') {
                        event.stopImmediatePropagation();
                    }
                    close({ restoreFocus: true });
                    return;
                }
                if (key === 'Tab') {
                    close({ restoreFocus: true });
                    return;
                }
                const enabled = getEnabledOptionButtons();
                if (!enabled.length) return;
                const active = documentRef.activeElement;
                const currentIdx = enabled.indexOf(active);

                if (key === 'ArrowDown') {
                    event.preventDefault();
                    event.stopPropagation();
                    const nextIdx = currentIdx < 0 ? 0 : Math.min(enabled.length - 1, currentIdx + 1);
                    focusOptionButton(enabled[nextIdx]);
                    return;
                }
                if (key === 'ArrowUp') {
                    event.preventDefault();
                    event.stopPropagation();
                    const nextIdx = currentIdx < 0 ? enabled.length - 1 : Math.max(0, currentIdx - 1);
                    focusOptionButton(enabled[nextIdx]);
                    return;
                }
                if (key === 'Home') {
                    event.preventDefault();
                    event.stopPropagation();
                    focusOptionButton(enabled[0]);
                    return;
                }
                if (key === 'End') {
                    event.preventDefault();
                    event.stopPropagation();
                    focusOptionButton(enabled[enabled.length - 1]);
                    return;
                }
                if (key === 'PageDown') {
                    event.preventDefault();
                    event.stopPropagation();
                    const nextIdx = Math.min(enabled.length - 1, Math.max(0, currentIdx) + 8);
                    focusOptionButton(enabled[nextIdx]);
                    return;
                }
                if (key === 'PageUp') {
                    event.preventDefault();
                    event.stopPropagation();
                    const nextIdx = Math.max(0, (currentIdx < 0 ? 0 : currentIdx) - 8);
                    focusOptionButton(enabled[nextIdx]);
                    return;
                }
                if (key === 'Enter' || key === ' ') {
                    event.preventDefault();
                    event.stopPropagation();
                    if (active && menu.contains(active) && active.classList.contains('custom-select-option')) {
                        commitOptionButton(active);
                    } else {
                        close({ restoreFocus: true });
                    }
                    return;
                }
                if (key.length === 1 && !event.ctrlKey && !event.altKey && !event.metaKey) {
                    const ch = key.toLowerCase();
                    const repeated = typeaheadBuffer.length === 1 && typeaheadBuffer === ch;
                    if (!repeated) typeaheadBuffer += ch;
                    if (typeaheadTimer !== null) windowRef.clearTimeout(typeaheadTimer);
                    typeaheadTimer = windowRef.setTimeout(() => {
                        typeaheadBuffer = '';
                        typeaheadTimer = null;
                    }, 600);
                    const start = repeated ? currentIdx + 1 : Math.max(0, currentIdx);
                    const query = repeated ? ch : typeaheadBuffer;
                    for (let offset = 0; offset < enabled.length; offset += 1) {
                        const candidate = enabled[(start + offset) % enabled.length];
                        const text = String(candidate.textContent || '').trim().toLowerCase();
                        if (text.startsWith(query)) {
                            event.preventDefault();
                            event.stopPropagation();
                            focusOptionButton(candidate);
                            return;
                        }
                    }
                }
            };

            const close = ({ restoreFocus: shouldRestoreFocus = false } = {}) => {
                clearTypeahead();
                if (!menu) return;
                menu.remove();
                menu = null;
                picker.classList.remove('open');
                trigger.setAttribute('aria-expanded', 'false');
                documentRef.removeEventListener('mousedown', onMouseDown, true);
                documentRef.removeEventListener('keydown', onKeyDown, true);
                windowRef.removeEventListener('resize', reposition, true);
                windowRef.removeEventListener('scroll', onScroll, true);
                if (shouldRestoreFocus && !isDisabled && !trigger.disabled && trigger.isConnected) {
                    try {
                        trigger.focus({ preventScroll: true });
                    } catch (_) {
                        trigger.focus();
                    }
                }
            };

            const open = ({ focusTarget = 'selected' } = {}) => {
                if (menu || isDisabled || trigger.disabled) return;
                clearTypeahead();
                const entries = resolveOptions();
                menu = documentRef.createElement('div');
                menu.className = 'custom-select-menu';
                menu.setAttribute('role', 'listbox');
                menu.tabIndex = -1;
                for (const entry of entries) {
                    if (entry.hidden) continue;
                    const option = documentRef.createElement('button');
                    option.type = 'button';
                    option.tabIndex = -1;
                    option.className = 'custom-select-option';
                    option.setAttribute('role', 'option');
                    option.dataset.value = String(entry.value);
                    option._selectEntry = entry;
                    option.textContent = entry.label;
                    const selected = entry.value === currentValue;
                    option.classList.toggle('selected', selected);
                    option.setAttribute('aria-selected', selected ? 'true' : 'false');
                    if (entry.disabled) {
                        option.classList.add('is-disabled');
                        option.setAttribute('aria-disabled', 'true');
                        if (entry.disabledReason) option.title = entry.disabledReason;
                    }
                    option.addEventListener('click', () => {
                        commitOptionButton(option);
                    });
                    menu.appendChild(option);
                }
                documentRef.body.appendChild(menu);
                picker.classList.add('open');
                trigger.setAttribute('aria-expanded', 'true');
                positionDropdownMenu(trigger, menu);
                const enabled = getEnabledOptionButtons();
                let initial = null;
                if (focusTarget === 'first') {
                    initial = enabled[0] || null;
                } else if (focusTarget === 'last') {
                    initial = enabled[enabled.length - 1] || null;
                } else {
                    const selectedBtn = menu.querySelector('.custom-select-option.selected');
                    initial = (selectedBtn && selectedBtn.getAttribute('aria-disabled') !== 'true')
                        ? selectedBtn
                        : (enabled[0] || null);
                }
                if (initial) {
                    focusOptionButton(initial);
                }
                documentRef.addEventListener('mousedown', onMouseDown, true);
                documentRef.addEventListener('keydown', onKeyDown, true);
                windowRef.addEventListener('resize', reposition, true);
                windowRef.addEventListener('scroll', onScroll, true);
            };

            trigger.addEventListener('click', () => { if (menu) close({ restoreFocus: true }); else open(); });
            trigger.addEventListener('keydown', (event) => {
                if (menu || isDisabled || trigger.disabled) return;
                if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
                    event.preventDefault();
                    event.stopPropagation();
                    open({ focusTarget: 'selected' });
                } else if (event.key === 'Home') {
                    event.preventDefault();
                    event.stopPropagation();
                    open({ focusTarget: 'first' });
                } else if (event.key === 'End') {
                    event.preventDefault();
                    event.stopPropagation();
                    open({ focusTarget: 'last' });
                }
            });

            Object.defineProperty(picker, 'value', {
                get: () => currentValue,
                set: (next) => { currentValue = next; renderLabel(); },
            });
            Object.defineProperty(picker, 'disabled', {
                get: () => isDisabled,
                set: (next) => {
                    isDisabled = !!next;
                    trigger.disabled = isDisabled;
                    picker.classList.toggle('disabled', isDisabled);
                    if (isDisabled) close({ restoreFocus: false });
                },
            });
            picker.close = close;
            picker.open = open;
            picker.sync = renderLabel;
            picker.trigger = trigger;
            renderLabel();
            return picker;
        }

        // Wraps a native <select> with a keyboard-accessible custom listbox
        // while keeping the underlying <select> API (.value, .disabled,
        // .options, change events, populateSelect, <label for=...>) intact.
        function enhanceNativeSelect(selectEl) {
            if (!selectEl || String(selectEl.tagName || '').toUpperCase() !== 'SELECT') return null;
            if (selectEl._customSelect) {
                selectEl._customSelect.sync();
                return selectEl._customSelect;
            }
            const nativeFocus = typeof selectEl.focus === 'function' ? selectEl.focus.bind(selectEl) : null;

            const getOptions = () => Array.from(selectEl.options || []).map((opt) => ({
                value: opt.value,
                label: opt.textContent || '',
                disabled: !!opt.disabled,
                hidden: !!opt.hidden,
            }));

            let ariaLabel = selectEl.getAttribute('aria-label') || '';
            let ariaLabelledBy = selectEl.getAttribute('aria-labelledby') || '';
            let associatedLabel = null;
            if (!ariaLabel && !ariaLabelledBy && selectEl.id && documentRef && typeof documentRef.querySelector === 'function') {
                associatedLabel = documentRef.querySelector(`label[for="${selectEl.id}"]`);
                if (associatedLabel) {
                    if (!associatedLabel.id) associatedLabel.id = `${selectEl.id}__label`;
                    ariaLabelledBy = associatedLabel.id;
                }
            }

            const picker = buildCustomSelect([], {
                value: selectEl.value,
                disabled: !!selectEl.disabled,
                getOptions,
                ariaLabel,
                ariaLabelledBy,
                onChange: (nextVal) => {
                    selectEl.value = nextVal;
                    selectEl.dispatchEvent(new windowRef.Event('change', { bubbles: true }));
                    syncTitle();
                },
            });
            if (selectEl.classList.contains('select-input-flex')) {
                picker.classList.add('select-input-flex');
            }
            if (selectEl.id) picker.dataset.forSelect = selectEl.id;

            const trigger = picker.trigger;
            const origOpen = picker.open;
            picker.open = (openOpts) => {
                sync();
                return origOpen(openOpts);
            };
            const syncTitle = () => {
                const titleText = selectEl.getAttribute('data-custom-title') || selectEl.title || '';
                if (titleText) trigger.title = titleText;
                else trigger.removeAttribute('title');
            };
            const sync = () => {
                const nextLabel = selectEl.getAttribute('aria-label') || '';
                if (nextLabel) trigger.setAttribute('aria-label', nextLabel);
                picker.hidden = !!selectEl.hidden;
                picker.disabled = !!selectEl.disabled;
                picker.value = selectEl.value;
                picker.sync();
                syncTitle();
            };

            selectEl.classList.add('native-select-proxy');
            selectEl.tabIndex = -1;
            selectEl.setAttribute('aria-hidden', 'true');
            if (selectEl.parentNode) {
                selectEl.parentNode.insertBefore(picker, selectEl.nextSibling);
            }

            if (associatedLabel) {
                associatedLabel.addEventListener('click', (event) => {
                    event.preventDefault();
                    sync();
                    if (!picker.disabled) trigger.focus();
                });
            }

            try {
                selectEl.focus = function focusEnhancedSelect(focusOpts) {
                    sync();
                    if (!picker.disabled && trigger && trigger.isConnected) {
                        try {
                            trigger.focus(focusOpts);
                        } catch (_) {
                            trigger.focus();
                        }
                        return;
                    }
                    if (nativeFocus) nativeFocus(focusOpts);
                };
            } catch (_) {
                // ignore if host environment forbids shadowing focus
            }

            selectEl.addEventListener('change', sync);

            let observer = null;
            if (typeof windowRef.MutationObserver === 'function') {
                observer = new windowRef.MutationObserver(() => {
                    sync();
                });
                observer.observe(selectEl, {
                    childList: true,
                    subtree: true,
                    characterData: true,
                    attributes: true,
                    attributeFilter: ['disabled', 'hidden', 'aria-label', 'title', 'data-custom-title'],
                });
            }

            const handle = {
                picker,
                trigger,
                sync,
                close: (opts) => picker.close(opts),
                disconnect: () => {
                    if (observer) observer.disconnect();
                    picker.close({ restoreFocus: false });
                },
            };
            selectEl._customSelect = handle;
            sync();
            return handle;
        }

        // Binary on/off control with the same `.value` contract as buildCustomSelect,
        // so draft/save code reads it like any other picker.
        function buildToggleSwitch({
            value = null, onValue = 'true', offValue = 'false', onChange = null, disabled = false,
        } = {}) {
            const toggle = documentRef.createElement('button');
            toggle.type = 'button';
            toggle.className = 'settings-switch';
            toggle.setAttribute('role', 'switch');
            toggle.disabled = !!disabled;
            let currentValue = value === onValue ? onValue : offValue;
            const render = () => {
                toggle.setAttribute('aria-checked', currentValue === onValue ? 'true' : 'false');
            };
            toggle.addEventListener('click', () => {
                if (toggle.disabled) return;
                currentValue = currentValue === onValue ? offValue : onValue;
                render();
                if (typeof onChange === 'function') onChange(currentValue);
            });
            Object.defineProperty(toggle, 'value', {
                get: () => currentValue,
                set: (next) => { currentValue = next === onValue ? onValue : offValue; render(); },
            });
            render();
            return toggle;
        }

        function bind(target, event, handler) {
            if (!target || typeof handler !== 'function') return;
            target.addEventListener(event, handler);
            listeners.push([target, event, handler]);
        }

        function init(elements = {}) {
            if (initialized) return false;
            initialized = true;
            bind(elements.settingsButton, 'click', actions.openSettings);
            bind(elements.closeButton, 'click', actions.closeSettings);
            bind(elements.cancelButton, 'click', actions.cancelSettings || actions.closeSettings);
            bind(elements.featurePacksButton, 'click', actions.openFeaturePacks);
            bind(elements.resetButton, 'click', actions.handleResetAll);
            bind(elements.overlay, 'click', actions.closeSettings);
            bind(elements.form, 'submit', actions.handleSettingsSave);
            return true;
        }

        function destroy() {
            while (listeners.length) {
                const [target, event, handler] = listeners.pop();
                target.removeEventListener(event, handler);
            }
            initialized = false;
        }

        return {
            getAvailableThemes,
            applyTheme,
            setPanelOpen,
            positionPopoverAtBaseline,
            positionDropdownMenu,
            getFocusableElements,
            focusFirstInContainer,
            trapFocusInContainer,
            restoreFocus,
            buildCustomSelect,
            enhanceNativeSelect,
            buildToggleSwitch,
            init,
            destroy,
        };
    }

    function bindDialogFocus({
        documentRef,
        windowRef,
        container,
        preferred = null,
        onEscape = null,
        capture = false,
    } = {}) {
        const doc = documentRef || (container && container.ownerDocument) || root.document;
        const win = windowRef || (doc && doc.defaultView) || root;
        const helpers = create({ document: doc, window: win });
        const previous = doc ? doc.activeElement : null;
        helpers.focusFirstInContainer(container, preferred);
        const onKeyDown = (event) => {
            if (!event) return;
            if (event.key === 'Tab') {
                helpers.trapFocusInContainer(container, event);
                return;
            }
            if (event.key === 'Escape' && typeof onEscape === 'function') {
                onEscape(event);
            }
        };
        if (doc) doc.addEventListener('keydown', onKeyDown, capture);
        return () => {
            if (doc) doc.removeEventListener('keydown', onKeyDown, capture);
            helpers.restoreFocus(previous);
        };
    }

    const api = { ALL_THEMES, THEME_ICONS, create, bindDialogFocus };
    root.SettingsUI = api;
    if (typeof module !== 'undefined') module.exports = api;
})(typeof window !== 'undefined' ? window : globalThis);
