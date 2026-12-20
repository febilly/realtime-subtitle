(function (root) {
    'use strict';

    const STAR_FILLED_SVG = '<svg class="star-icon filled" viewBox="0 0 24 24" width="14" height="14" stroke="currentColor" stroke-width="2" fill="currentColor"><polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2"></polygon></svg>';
    const STAR_EMPTY_SVG = '<svg class="star-icon empty" viewBox="0 0 24 24" width="14" height="14" stroke="currentColor" stroke-width="2" fill="none"><polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2"></polygon></svg>';

    function normalizeTranslationMode(mode) {
        const value = String(mode || '').trim().toLowerCase();
        return ['none', 'one_way', 'two_way'].includes(value) ? value : 'one_way';
    }

    const PREFERENCE_KEY = 'translationLanguagePreferences.v1';

    function create(options = {}) {
        const documentRef = options.document || root.document;
        const windowRef = options.window || root;
        const storage = options.storage || root.localStorage;
        const ui = (options.settingsUI || root.SettingsUI).create({ document: documentRef, window: windowRef, storage });
        const t = typeof options.t === 'function' ? options.t : (key) => key;
        const catalog = options.catalog;
        if (!catalog
            || typeof catalog.getLanguages !== 'function'
            || typeof catalog.displayName !== 'function'
            || typeof catalog.first !== 'function'
            || typeof catalog.coerce !== 'function'
            || typeof catalog.setCodes !== 'function') {
            throw new TypeError('LanguageUI.create requires a language catalog');
        }
        const getState = typeof options.getState === 'function' ? options.getState : () => ({});
        const updateState = typeof options.updateState === 'function' ? options.updateState : () => {};
        const isVrchatPackEnabled = typeof options.isVrchatPackEnabled === 'function' ? options.isVrchatPackEnabled : () => false;
        const getSpeakConfig = typeof options.getSpeakConfig === 'function' ? options.getSpeakConfig : () => null;
        const getSpeakLanguages = typeof options.getSpeakLanguages === 'function'
            ? options.getSpeakLanguages
            : (provider) => (root.LanguageCatalog?.getSpeakLanguages?.(provider) || []);
        const applySpeakPatch = typeof options.applySpeakPatch === 'function' ? options.applySpeakPatch : null;
        const button = options.button || null;
        let popover = null;
        let popoverDual = false;
        let popoverOpen = false;
        let popoverCleanup = null;
        let draft = null;
        let speakDraft = null;
        let selectMenu = null;
        let activePicker = null;
        let popoverPreviousFocus = null;
        let menuTypeahead = '';
        let menuTypeaheadTimer = null;
        let openingMenuGuard = false;
        let initialized = false;
        let buttonHandler = null;

        function formatProviderLabel(provider) {
            const key = String(provider || '').trim().toLowerCase();
            if (key === 'soniox') return 'Soniox';
            if (key === 'gemini') return 'Gemini';
            if (key === 'qwen') return 'Qwen';
            if (key === 'local' || key === 'remote') return t('provider_local');
            return key ? key.toUpperCase() : '';
        }

        function createSpeakDraft() {
            const c = getSpeakConfig() || {};
            return {
                asr_provider: c.asr_provider || 'qwen',
                mode: c.mode || 'translate',
                target_language: c.target_language || 'en',
                fallback_language: c.fallback_language || '',
                smart_target_primary: !!c.smart_target_primary,
            };
        }

        function savedPreferences() {
            try {
                const value = JSON.parse(storage.getItem(PREFERENCE_KEY));
                return value && value.remember === true ? value : null;
            } catch (_) { return null; }
        }

        function persistDraft() {
            try {
                if (currentDraft().remember) storage.setItem(PREFERENCE_KEY, JSON.stringify(currentDraft()));
                else storage.removeItem(PREFERENCE_KEY);
            } catch (error) {
                if (root.console) root.console.warn('Failed to save language preferences:', error);
            }
        }

        function languages() {
            const value = catalog.getLanguages();
            return Array.isArray(value) ? value : [];
        }

        function getLanguageDisplayName(code) {
            return catalog.displayName(code);
        }

        function coerceSupportedLanguageCode(code, fallback = 'en') {
            return catalog.coerce(code, fallback);
        }

        function twoWayLanguages(primary, secondary) {
            const first = coerceSupportedLanguageCode(primary, getState().backendTargetLang1 || 'en');
            const second = coerceSupportedLanguageCode(secondary, first === 'en' ? 'ja' : 'en');
            return [first, second];
        }

        function ensureSelectMenu() {
            if (selectMenu) return selectMenu;
            selectMenu = documentRef.createElement('div');
            selectMenu.className = 'custom-select-menu';
            selectMenu.hidden = true;
            selectMenu.setAttribute('role', 'listbox');
            documentRef.body.appendChild(selectMenu);
            return selectMenu;
        }

        function pickerLanguages(picker) {
            if (picker && Array.isArray(picker._customLanguages) && picker._customLanguages.length > 0) {
                return picker._customLanguages;
            }
            return languages();
        }

        function formatLangOptionLabel(lang) {
            if (!lang) return '';
            if (lang.en && lang.native && lang.native !== lang.en) {
                return `${lang.en} - ${lang.native}`;
            }
            return lang.en || lang.native || lang.code;
        }

        function getPickerSpecialOptions(picker) {
            if (!picker) return [];
            if (Array.isArray(picker._specialOptions) && picker._specialOptions.length > 0) {
                return picker._specialOptions;
            }
            if (picker._emptyOption) return [picker._emptyOption];
            return [];
        }

        function setPickerValue(picker, code) {
            if (!picker) return;
            const raw = code === null || code === undefined ? '' : String(code);
            const specials = getPickerSpecialOptions(picker);
            const specialMatch = specials.find((opt) => raw === String(opt.value));
            if (specialMatch) {
                picker.dataset.value = raw;
                const label = picker.querySelector('.custom-select-label');
                if (label) label.textContent = specialMatch.label;
                return;
            }
            const list = pickerLanguages(picker);
            if (picker._customLanguages) {
                const match = list.find((item) => String(item.code).toLowerCase() === raw.toLowerCase())
                    || list.find((item) => String(item.code).toLowerCase() === String(picker.dataset.fallback || '').toLowerCase())
                    || list[0];
                const resolved = match ? match.code : raw;
                picker.dataset.value = resolved;
                const label = picker.querySelector('.custom-select-label');
                if (label) label.textContent = match ? formatLangOptionLabel(match) : resolved;
                return;
            }
            const selected = coerceSupportedLanguageCode(code, picker.dataset.fallback || 'en');
            picker.dataset.value = selected;
            const label = picker.querySelector('.custom-select-label');
            if (label) label.textContent = getLanguageDisplayName(selected);
        }

        function positionSelectMenu(picker, menu) {
            const trigger = picker.querySelector('.custom-select-button') || picker;
            const rect = trigger.getBoundingClientRect();
            const gap = 6;
            const viewportPadding = 8;
            const menuWidth = Math.max(220, Math.round(rect.width));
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

        // Both pickers share the same simplified Chinese favorite.
        function favoriteCode(code) {
            const key = String(code).toLowerCase();
            return key === 'zh-hans' ? 'zh' : key;
        }

        function getFavoriteLanguages() {
            try {
                const stored = storage.getItem('favoriteLanguages');
                if (stored) {
                    const parsed = JSON.parse(stored);
                    if (Array.isArray(parsed)) {
                        if (!parsed.every((code) => typeof code === 'string')) {
                            throw new TypeError('Favorite language codes must be strings');
                        }
                        return [...new Set(parsed.map(favoriteCode))];
                    }
                }
            } catch (error) {
                if (root.console) root.console.warn('Failed to parse favorite languages:', error);
            }
            const available = new Set(languages().map((lang) => favoriteCode(lang.code)));
            return ['en', 'zh', 'ja', 'ko'].filter((code) => available.has(code));
        }

        function saveFavoriteLanguages(favorites) {
            try {
                storage.setItem('favoriteLanguages', JSON.stringify(favorites));
            } catch (error) {
                if (root.console) root.console.warn('Failed to save favorite languages:', error);
            }
        }

        function findOption(menu, normalizedCode, section) {
            if (!menu) return null;
            for (const row of menu.querySelectorAll('.custom-select-option[data-code]')) {
                if (String(row.dataset.code || '').toLowerCase() !== normalizedCode) continue;
                if (section && row.dataset.section !== section) continue;
                return row;
            }
            return null;
        }

        function toggleFavoriteLanguage(code, anchorRow = null, { restoreFocus = false } = {}) {
            const normalized = String(code).toLowerCase();
            const favorites = getFavoriteLanguages();
            const index = favorites.indexOf(favoriteCode(normalized));
            if (index >= 0) favorites.splice(index, 1);
            else favorites.push(favoriteCode(normalized));
            saveFavoriteLanguages(favorites);
            if (selectMenu && !selectMenu.hidden && activePicker) {
                const section = anchorRow ? anchorRow.dataset.section : null;
                const anchorTop = anchorRow ? anchorRow.getBoundingClientRect().top : null;
                renderSelectMenu(activePicker);
                const updated = findOption(selectMenu, normalized, section) || findOption(selectMenu, normalized);
                if (updated && anchorTop !== null) {
                    selectMenu.scrollTop += updated.getBoundingClientRect().top - anchorTop;
                }
                if (restoreFocus && updated) {
                    const favBtn = updated.querySelector('.lang-favorite-btn');
                    if (favBtn) {
                        try { favBtn.focus({ preventScroll: true }); } catch (_) { favBtn.focus(); }
                    }
                }
            }
        }

        function createOptionRow(lang, picker, section = 'all') {
            const selected = String(lang.code).toLowerCase() === String(picker.value || '').toLowerCase();
            const favorited = getFavoriteLanguages().includes(favoriteCode(lang.code));
            const option = documentRef.createElement('div');
            option.className = 'custom-select-option';
            option.dataset.code = lang.code;
            option.dataset.section = section;
            const selectButton = documentRef.createElement('button');
            selectButton.type = 'button';
            selectButton.tabIndex = -1;
            selectButton.className = 'custom-select-option-btn';
            selectButton.classList.toggle('selected', selected);
            selectButton.setAttribute('role', 'option');
            selectButton.setAttribute('aria-selected', selected ? 'true' : 'false');
            selectButton.textContent = formatLangOptionLabel(lang);
            selectButton.addEventListener('click', () => {
                setPickerValue(picker, lang.code);
                closeSelectMenu({ restoreFocus: true });
                picker.dispatchEvent(new windowRef.Event('change'));
            });
            const favoriteButton = documentRef.createElement('button');
            favoriteButton.type = 'button';
            favoriteButton.tabIndex = -1;
            favoriteButton.className = 'lang-favorite-btn';
            favoriteButton.innerHTML = favorited ? STAR_FILLED_SVG : STAR_EMPTY_SVG;
            const favLabel = favorited ? t('unfavorite') : t('favorite');
            favoriteButton.title = favLabel;
            favoriteButton.setAttribute('aria-label', favLabel);
            favoriteButton.setAttribute('aria-pressed', favorited ? 'true' : 'false');
            favoriteButton.addEventListener('click', (event) => {
                event.stopPropagation();
                toggleFavoriteLanguage(lang.code, option, { restoreFocus: true });
            });
            option.append(selectButton, favoriteButton);
            return option;
        }

        function renderSelectMenu(picker) {
            const menu = ensureSelectMenu();
            menu.innerHTML = '';
            menu.tabIndex = -1;
            const list = pickerLanguages(picker);
            const specials = getPickerSpecialOptions(picker);
            if (specials.length > 0) {
                specials.forEach((spOpt) => {
                    const spVal = String(spOpt.value);
                    const isSel = String(picker.value || '') === spVal;
                    const row = documentRef.createElement('div');
                    row.className = 'custom-select-option custom-select-option--special';
                    const btn = documentRef.createElement('button');
                    btn.type = 'button';
                    btn.tabIndex = -1;
                    btn.className = 'custom-select-option-btn';
                    btn.classList.toggle('selected', isSel);
                    btn.setAttribute('role', 'option');
                    btn.setAttribute('aria-selected', isSel ? 'true' : 'false');
                    if (spOpt.desc) {
                        const titleSpan = documentRef.createElement('span');
                        titleSpan.className = 'custom-select-special-title';
                        titleSpan.textContent = spOpt.label;
                        const descSpan = documentRef.createElement('span');
                        descSpan.className = 'custom-select-special-desc';
                        descSpan.textContent = spOpt.desc;
                        btn.classList.add('has-desc');
                        btn.append(titleSpan, descSpan);
                    } else {
                        btn.textContent = spOpt.label;
                    }
                    btn.addEventListener('click', () => {
                        setPickerValue(picker, spVal);
                        closeSelectMenu({ restoreFocus: true });
                        picker.dispatchEvent(new windowRef.Event('change'));
                    });
                    row.appendChild(btn);
                    menu.appendChild(row);
                });
                const sep = documentRef.createElement('div');
                sep.className = 'custom-select-divider';
                menu.appendChild(sep);
            }
            const favoriteCodes = getFavoriteLanguages();
            const favoriteLanguages = favoriteCodes.map((code) =>
                list.find((lang) => favoriteCode(lang.code) === code),
            ).filter(Boolean);
            if (favoriteLanguages.length) {
                const header = documentRef.createElement('div');
                header.className = 'custom-select-section-title';
                header.textContent = t('favorites_section_title');
                menu.appendChild(header);
                favoriteLanguages.forEach((lang) => menu.appendChild(createOptionRow(lang, picker, 'favorites')));
                const divider = documentRef.createElement('div');
                divider.className = 'custom-select-divider';
                menu.appendChild(divider);
                const allHeader = documentRef.createElement('div');
                allHeader.className = 'custom-select-section-title';
                allHeader.textContent = t('all_languages_section_title');
                menu.appendChild(allHeader);
            }
            list.forEach((lang) => menu.appendChild(createOptionRow(lang, picker, 'all')));
        }

        function clearMenuTypeahead() {
            menuTypeahead = '';
            if (menuTypeaheadTimer !== null) {
                windowRef.clearTimeout(menuTypeaheadTimer);
                menuTypeaheadTimer = null;
            }
        }

        function focusMenuButton(btn) {
            if (!btn) return;
            try {
                btn.focus({ preventScroll: true });
            } catch (_) {
                btn.focus();
            }
            if (typeof btn.scrollIntoView === 'function') {
                btn.scrollIntoView({ block: 'nearest' });
            }
        }

        function onMenuKeyDown(event) {
            if (!activePicker || !selectMenu || selectMenu.hidden) return;
            const key = event.key;
            if (key === 'Escape') {
                event.preventDefault();
                event.stopPropagation();
                if (typeof event.stopImmediatePropagation === 'function') {
                    event.stopImmediatePropagation();
                }
                closeSelectMenu({ restoreFocus: true });
                return;
            }
            if (key === 'Tab') {
                closeSelectMenu({ restoreFocus: true });
                return;
            }
            const options = Array.from(selectMenu.querySelectorAll('.custom-select-option-btn'));
            if (!options.length) return;
            const active = documentRef.activeElement;
            const activeRow = active && typeof active.closest === 'function'
                ? active.closest('.custom-select-option')
                : null;
            const activeOptBtn = active && active.classList && active.classList.contains('custom-select-option-btn')
                ? active
                : (activeRow ? activeRow.querySelector('.custom-select-option-btn') : null);
            const currentIdx = activeOptBtn ? options.indexOf(activeOptBtn) : -1;

            if (key === 'ArrowDown') {
                event.preventDefault();
                event.stopPropagation();
                const nextIdx = currentIdx < 0 ? 0 : Math.min(options.length - 1, currentIdx + 1);
                focusMenuButton(options[nextIdx]);
                return;
            }
            if (key === 'ArrowUp') {
                event.preventDefault();
                event.stopPropagation();
                const nextIdx = currentIdx < 0 ? options.length - 1 : Math.max(0, currentIdx - 1);
                focusMenuButton(options[nextIdx]);
                return;
            }
            if (key === 'Home') {
                event.preventDefault();
                event.stopPropagation();
                focusMenuButton(options[0]);
                return;
            }
            if (key === 'End') {
                event.preventDefault();
                event.stopPropagation();
                focusMenuButton(options[options.length - 1]);
                return;
            }
            if (key === 'PageDown') {
                event.preventDefault();
                event.stopPropagation();
                const nextIdx = Math.min(options.length - 1, Math.max(0, currentIdx) + 8);
                focusMenuButton(options[nextIdx]);
                return;
            }
            if (key === 'PageUp') {
                event.preventDefault();
                event.stopPropagation();
                const nextIdx = Math.max(0, (currentIdx < 0 ? 0 : currentIdx) - 8);
                focusMenuButton(options[nextIdx]);
                return;
            }
            if (key === 'ArrowRight' && active && active.classList && active.classList.contains('custom-select-option-btn') && activeRow) {
                const favBtn = activeRow.querySelector('.lang-favorite-btn');
                if (favBtn) {
                    event.preventDefault();
                    event.stopPropagation();
                    focusMenuButton(favBtn);
                }
                return;
            }
            if (key === 'ArrowLeft' && active && active.classList && active.classList.contains('lang-favorite-btn') && activeOptBtn) {
                event.preventDefault();
                event.stopPropagation();
                focusMenuButton(activeOptBtn);
                return;
            }
            if (key === 'Enter' || key === ' ') {
                event.preventDefault();
                event.stopPropagation();
                if (active && selectMenu.contains(active) && typeof active.click === 'function') {
                    active.click();
                } else {
                    closeSelectMenu({ restoreFocus: true });
                }
                return;
            }
            if (key.length === 1 && !event.ctrlKey && !event.altKey && !event.metaKey) {
                const ch = key.toLowerCase();
                const repeated = menuTypeahead.length === 1 && menuTypeahead === ch;
                if (!repeated) menuTypeahead += ch;
                if (menuTypeaheadTimer !== null) windowRef.clearTimeout(menuTypeaheadTimer);
                menuTypeaheadTimer = windowRef.setTimeout(() => {
                    menuTypeahead = '';
                    menuTypeaheadTimer = null;
                }, 600);
                const start = repeated ? currentIdx + 1 : Math.max(0, currentIdx);
                const query = repeated ? ch : menuTypeahead;
                for (let offset = 0; offset < options.length; offset += 1) {
                    const candidate = options[(start + offset) % options.length];
                    const row = candidate.closest('.custom-select-option');
                    const code = String((row && row.dataset.code) || '').toLowerCase();
                    const text = String(candidate.textContent || '').trim().toLowerCase();
                    if (text.startsWith(query) || code.startsWith(query)) {
                        event.preventDefault();
                        event.stopPropagation();
                        focusMenuButton(candidate);
                        return;
                    }
                }
            }
        }

        // The menu is attached to the body, outside the scrollable settings
        // page or popover. Scrolling the menu itself must keep it open.
        function onPickerScroll(event) {
            if (openingMenuGuard) return;
            if (selectMenu && (event.target === selectMenu || selectMenu.contains(event.target))) return;
            if (activePicker && event.target?.contains?.(activePicker)) closeSelectMenu();
        }

        function onPickerResize() {
            closeSelectMenu();
        }

        function openSelectMenu(picker, { focusTarget = 'selected' } = {}) {
            const trigger = picker && picker.querySelector('.custom-select-button');
            if (!picker || (trigger && trigger.disabled)) return;
            clearMenuTypeahead();
            const menu = ensureSelectMenu();
            activePicker = picker;
            openingMenuGuard = true;
            renderSelectMenu(picker);
            picker.classList.add('open');
            if (trigger) trigger.setAttribute('aria-expanded', 'true');
            menu.hidden = false;
            positionSelectMenu(picker, menu);
            windowRef.addEventListener('scroll', onPickerScroll, true);
            windowRef.addEventListener('resize', onPickerResize);
            documentRef.addEventListener('keydown', onMenuKeyDown, true);
            const optionButtons = Array.from(menu.querySelectorAll('.custom-select-option-btn'));
            let initial = null;
            if (focusTarget === 'first') {
                initial = optionButtons[0] || null;
            } else if (focusTarget === 'last') {
                initial = optionButtons[optionButtons.length - 1] || null;
            } else {
                initial = menu.querySelector('.custom-select-option-btn.selected') || optionButtons[0] || null;
            }
            if (initial) focusMenuButton(initial);
            openingMenuGuard = false;
        }

        function closeSelectMenu({ restoreFocus = false } = {}) {
            clearMenuTypeahead();
            let triggerToRestore = null;
            if (activePicker) {
                documentRef.removeEventListener('keydown', onMenuKeyDown, true);
                windowRef.removeEventListener('scroll', onPickerScroll, true);
                windowRef.removeEventListener('resize', onPickerResize);
                activePicker.classList.remove('open');
                const trigger = activePicker.querySelector('.custom-select-button');
                if (trigger) {
                    trigger.setAttribute('aria-expanded', 'false');
                    triggerToRestore = trigger;
                }
            }
            activePicker = null;
            if (selectMenu) {
                selectMenu.hidden = true;
                selectMenu.innerHTML = '';
            }
            if (restoreFocus && triggerToRestore && !triggerToRestore.disabled && triggerToRestore.isConnected) {
                try {
                    triggerToRestore.focus({ preventScroll: true });
                } catch (_) {
                    triggerToRestore.focus();
                }
            }
        }

        function buildPicker(selectedCode, fallbackCode = 'en', pickerOpts = {}) {
            const picker = documentRef.createElement('div');
            picker.className = 'custom-select';
            picker.dataset.fallback = fallbackCode;
            if (Array.isArray(pickerOpts.customLanguages) && pickerOpts.customLanguages.length > 0) {
                picker._customLanguages = pickerOpts.customLanguages;
            }
            if (Array.isArray(pickerOpts.specialOptions) && pickerOpts.specialOptions.length > 0) {
                picker._specialOptions = pickerOpts.specialOptions;
            } else if (pickerOpts.emptyOption) {
                picker._emptyOption = pickerOpts.emptyOption;
            }
            Object.defineProperty(picker, 'value', {
                get: () => picker.dataset.value || '',
                set: (value) => setPickerValue(picker, value),
            });
            const trigger = documentRef.createElement('button');
            trigger.type = 'button';
            trigger.className = 'custom-select-button';
            trigger.setAttribute('aria-haspopup', 'listbox');
            trigger.setAttribute('aria-expanded', 'false');
            const label = documentRef.createElement('span');
            label.className = 'custom-select-label';
            const chevron = documentRef.createElement('span');
            chevron.className = 'custom-select-chevron';
            chevron.setAttribute('aria-hidden', 'true');
            trigger.append(label, chevron);
            trigger.addEventListener('click', () => {
                if (activePicker === picker && selectMenu && !selectMenu.hidden) {
                    closeSelectMenu({ restoreFocus: true });
                } else {
                    closeSelectMenu();
                    openSelectMenu(picker);
                }
            });
            trigger.addEventListener('keydown', (event) => {
                if (trigger.disabled) return;
                if (activePicker === picker && selectMenu && !selectMenu.hidden) return;
                if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
                    event.preventDefault();
                    event.stopPropagation();
                    closeSelectMenu();
                    openSelectMenu(picker, { focusTarget: 'selected' });
                } else if (event.key === 'Home') {
                    event.preventDefault();
                    event.stopPropagation();
                    closeSelectMenu();
                    openSelectMenu(picker, { focusTarget: 'first' });
                } else if (event.key === 'End') {
                    event.preventDefault();
                    event.stopPropagation();
                    closeSelectMenu();
                    openSelectMenu(picker, { focusTarget: 'last' });
                }
            });
            picker.appendChild(trigger);
            setPickerValue(picker, selectedCode);
            return picker;
        }

        function createDraft() {
            const state = getState();
            const [first, second] = twoWayLanguages(state.backendTargetLang1, state.backendTargetLang2);
            let mode = normalizeTranslationMode(
                state.uiTranslationMode || state.backendTranslationMode || 'one_way',
            );
            if (mode === 'two_way' && !state.twoWaySupported) mode = 'one_way';
            return {
                mode,
                targetLang: coerceSupportedLanguageCode(
                    state.currentTranslationTargetLang,
                    state.defaultTranslationTargetLang,
                ),
                targetLang1: first,
                targetLang2: second,
                remember: !!savedPreferences(),
            };
        }

        function currentDraft() {
            if (!draft) draft = createDraft();
            return draft;
        }

        function selectMode(mode) {
            if (mode === 'two_way' && !getState().twoWaySupported) return;
            currentDraft().mode = normalizeTranslationMode(mode);
            updateSelection();
            refreshSections();
        }

        function refreshSections() {
            if (!popover) return;
            const state = getState();
            const value = currentDraft();
            const listenDisabled = !!state.translationDisabled;
            const listenCard = popover.querySelector('.listen-lang-section');
            if (listenCard) listenCard.classList.toggle('is-disabled', listenDisabled);
            const listenBadge = popover.querySelector('[data-role="listenProviderBadge"]');
            if (listenBadge) listenBadge.textContent = formatProviderLabel(state.translationProvider || 'soniox');
            const disabledHint = popover.querySelector('.lang-section-disabled-hint');
            if (disabledHint) disabledHint.hidden = !listenDisabled;
            for (const modeBtn of popover.querySelectorAll('.translation-mode-control .segmented-option')) {
                modeBtn.disabled = listenDisabled;
            }
            const twoWayOption = popover.querySelector('[data-mode="two_way"]');
            if (twoWayOption) twoWayOption.hidden = !state.twoWaySupported;
            const mode = value.mode === 'two_way' && !state.twoWaySupported ? 'one_way' : value.mode;
            const oneWayBox = popover.querySelector('.lang-popover-oneway');
            const twoWayBox = popover.querySelector('.lang-popover-twoway');
            if (oneWayBox) oneWayBox.hidden = mode !== 'one_way';
            if (twoWayBox) twoWayBox.hidden = mode !== 'two_way';
            const target = popover.querySelector('.custom-select[data-role="target"]');
            if (target) {
                target.value = coerceSupportedLanguageCode(value.targetLang, state.defaultTranslationTargetLang);
                const btn = target.querySelector('.custom-select-button');
                if (btn) btn.disabled = listenDisabled;
            }
            const first = popover.querySelector('.custom-select[data-role="langA"]');
            const [primary, secondary] = twoWayLanguages(value.targetLang1, value.targetLang2);
            if (first) {
                first.value = primary;
                const btn = first.querySelector('.custom-select-button');
                if (btn) btn.disabled = listenDisabled;
            }
            const second = popover.querySelector('.custom-select[data-role="langB"]');
            if (second) {
                second.value = secondary;
                const btn = second.querySelector('.custom-select-button');
                if (btn) btn.disabled = listenDisabled;
            }
        }

        function bindSegmentArrows(container) {
            if (!container) return;
            container.addEventListener('keydown', (event) => {
                if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
                const buttons = Array.from(container.querySelectorAll('button.segmented-option:not(:disabled)'))
                    .filter((btn) => !btn.hidden);
                if (!buttons.length) return;
                const idx = buttons.indexOf(documentRef.activeElement);
                if (idx < 0) return;
                event.preventDefault();
                let nextIdx = idx;
                if (event.key === 'ArrowRight') nextIdx = (idx + 1) % buttons.length;
                else if (event.key === 'ArrowLeft') nextIdx = (idx - 1 + buttons.length) % buttons.length;
                else if (event.key === 'Home') nextIdx = 0;
                else if (event.key === 'End') nextIdx = buttons.length - 1;
                buttons[nextIdx].focus();
            });
        }

        function renderSpeakSection() {
            if (!popover || !popoverDual || !speakDraft) return;
            const section = popover.querySelector('[data-role="speakSection"]');
            if (!section) return;
            const active = documentRef.activeElement;
            let focusHint = null;
            if (active && section.contains(active)) {
                if (active.dataset && active.dataset.speakMode) {
                    focusHint = { type: 'speakMode', value: active.dataset.speakMode };
                } else {
                    const pickerEl = active.closest && active.closest('.custom-select[data-role]');
                    if (pickerEl) focusHint = { type: 'picker', role: pickerEl.dataset.role };
                }
            }
            closeSelectMenu();
            section.replaceChildren();

            const provider = String(speakDraft.asr_provider || 'qwen').toLowerCase();
            const isGemini = provider === 'gemini';
            const langList = getSpeakLanguages(provider);

            const header = documentRef.createElement('div');
            header.className = 'lang-section-header';
            const label = documentRef.createElement('span');
            label.className = 'speak-field-label';
            label.textContent = t('settings_nav_speak');
            const badge = documentRef.createElement('span');
            badge.className = 'lang-provider-badge';
            badge.dataset.role = 'speakProviderBadge';
            badge.textContent = formatProviderLabel(provider);
            header.append(label, badge);
            section.appendChild(header);

            const modeSeg = documentRef.createElement('div');
            modeSeg.className = 'segmented-control speak-lang-mode-seg';
            for (const [mVal, mKey] of [['translate', 'speak_mode_translate'], ['asr_only', 'speak_mode_asr_only']]) {
                const btn = documentRef.createElement('button');
                btn.type = 'button';
                btn.className = 'segmented-option';
                btn.dataset.speakMode = mVal;
                btn.textContent = t(mKey);
                btn.classList.toggle('selected', speakDraft.mode === mVal);
                btn.setAttribute('aria-pressed', String(speakDraft.mode === mVal));
                btn.addEventListener('click', () => {
                    if (speakDraft.mode === mVal) return;
                    speakDraft.mode = mVal;
                    renderSpeakSection();
                });
                modeSeg.appendChild(btn);
            }
            bindSegmentArrows(modeSeg);
            section.appendChild(modeSeg);

            if (speakDraft.mode !== 'asr_only') {
                const targetWrap = documentRef.createElement('div');
                targetWrap.className = 'speak-field';
                const targetLabel = documentRef.createElement('div');
                targetLabel.className = 'speak-field-label';
                targetLabel.textContent = t('speak_target_lang_label');
                const targetVal = (!isGemini && speakDraft.smart_target_primary) ? '__smart__' : speakDraft.target_language;
                const targetPicker = buildPicker(targetVal, 'en', {
                    customLanguages: langList,
                    specialOptions: isGemini ? null : [{
                        value: '__smart__',
                        label: `✨ ${t('speak_lang_smart_primary')}`,
                        desc: t('speak_lang_smart_primary_desc'),
                    }],
                });
                targetPicker.id = 'speakTargetLangPicker';
                targetPicker.dataset.role = 'speakTarget';
                targetPicker.addEventListener('change', () => {
                    if (!isGemini && targetPicker.value === '__smart__') {
                        speakDraft.smart_target_primary = true;
                    } else {
                        speakDraft.smart_target_primary = false;
                        speakDraft.target_language = targetPicker.value;
                    }
                    renderSpeakSection();
                });
                targetWrap.append(targetLabel, targetPicker);
                section.appendChild(targetWrap);

                if (!isGemini) {
                    const fallbackWrap = documentRef.createElement('div');
                    fallbackWrap.className = 'speak-field';
                    const fallbackLabelEl = documentRef.createElement('div');
                    fallbackLabelEl.className = 'speak-field-label';
                    fallbackLabelEl.textContent = root.LanguageCatalog?.fallbackLabel?.(
                        { ...(getSpeakConfig() || {}), ...speakDraft },
                        t,
                    ) || t('speak_fallback_lang_label');
                    const fallbackPicker = buildPicker(speakDraft.fallback_language || '', '', {
                        customLanguages: langList,
                        emptyOption: { value: '', label: t('speak_fallback_none') },
                    });
                    fallbackPicker.id = 'speakFallbackLangPicker';
                    fallbackPicker.dataset.role = 'speakFallback';
                    fallbackPicker.addEventListener('change', () => {
                        speakDraft.fallback_language = fallbackPicker.value;
                    });
                    fallbackWrap.append(fallbackLabelEl, fallbackPicker);
                    section.appendChild(fallbackWrap);
                }
            }

            if (focusHint) {
                let targetEl = null;
                if (focusHint.type === 'speakMode') {
                    targetEl = section.querySelector(`[data-speak-mode="${focusHint.value}"]`);
                } else if (focusHint.type === 'picker') {
                    targetEl = section.querySelector(`.custom-select[data-role="${focusHint.role}"] .custom-select-button`);
                }
                if (targetEl && !targetEl.disabled) targetEl.focus();
            }
        }

        function ensurePopover(dual = false) {
            if (popover && popoverDual === dual) return popover;
            if (popover) {
                popover.remove();
                popover = null;
            }
            popoverDual = !!dual;
            const state = getState();
            popover = documentRef.createElement('div');
            popover.className = popoverDual
                ? 'lang-popover lang-popover--dual popover-flex-dialog'
                : 'lang-popover popover-flex-dialog';
            popover.setAttribute('role', 'dialog');
            popover.setAttribute('aria-label', t('translation_panel_title'));
            popover.style.display = 'none';
            const title = documentRef.createElement('h2');
            title.className = 'lang-popover-title';
            title.textContent = t('translation_panel_title');
            popover.appendChild(title);

            const modeControl = documentRef.createElement('div');
            modeControl.className = 'segmented-control translation-mode-control';
            [['none', 'translate_mode_none'], ['one_way', 'translate_mode_one_way'], ['two_way', 'translate_mode_two_way']]
                .forEach(([mode, labelKey]) => {
                    const option = documentRef.createElement('button');
                    option.type = 'button';
                    option.className = 'segmented-option';
                    option.dataset.mode = mode;
                    const label = documentRef.createElement('span');
                    label.textContent = t(labelKey);
                    option.appendChild(label);
                    option.addEventListener('click', () => selectMode(mode));
                    modeControl.appendChild(option);
                });
            bindSegmentArrows(modeControl);

            const oneWayBox = documentRef.createElement('div');
            oneWayBox.className = 'lang-popover-oneway';
            const targetField = documentRef.createElement('label');
            targetField.className = 'lang-twoway-field';
            const targetLabel = documentRef.createElement('span');
            targetLabel.textContent = t('target_language');
            const target = buildPicker(currentDraft().targetLang, state.defaultTranslationTargetLang);
            target.dataset.role = 'target';
            target.addEventListener('change', () => { currentDraft().targetLang = target.value; });
            targetField.append(targetLabel, target);
            oneWayBox.appendChild(targetField);

            const twoWayBox = documentRef.createElement('div');
            twoWayBox.className = 'lang-popover-twoway';
            const makeField = (labelKey, role, fallback, key) => {
                const field = documentRef.createElement('label');
                field.className = 'lang-twoway-field';
                const label = documentRef.createElement('span');
                label.textContent = t(labelKey);
                const picker = buildPicker(currentDraft()[key], fallback);
                picker.dataset.role = role;
                picker.addEventListener('change', () => { currentDraft()[key] = picker.value; });
                field.append(label, picker);
                return field;
            };
            const [primary, secondary] = twoWayLanguages(currentDraft().targetLang1, currentDraft().targetLang2);
            twoWayBox.append(
                makeField('language_a', 'langA', primary, 'targetLang1'),
                makeField('language_b', 'langB', secondary, 'targetLang2'),
            );

            const rememberLabel = documentRef.createElement('label');
            rememberLabel.className = 'settings-row popover-remember';
            const rememberText = documentRef.createElement('span');
            rememberText.className = 'settings-row-text';
            rememberText.id = 'rememberLanguageSettingsLabel';
            rememberText.textContent = t('remember_my_settings');
            const remember = ui.buildToggleSwitch({ value: String(currentDraft().remember),
                onChange: (value) => { currentDraft().remember = value === 'true'; } });
            remember.id = 'rememberLanguageSettings';
            remember.setAttribute('aria-labelledby', rememberText.id);
            rememberLabel.append(rememberText, remember);

            const actions = documentRef.createElement('div');
            actions.className = 'lang-popover-actions';
            const cancel = documentRef.createElement('button');
            cancel.type = 'button';
            cancel.className = 'secondary-button';
            cancel.textContent = t('cancel');
            cancel.addEventListener('click', hide);
            const apply = documentRef.createElement('button');
            apply.type = 'button';
            apply.className = 'primary-button';
            apply.textContent = t('apply');
            apply.addEventListener('click', applyDraft);
            actions.append(cancel, apply);

            const scrollBody = documentRef.createElement('div');
            scrollBody.className = 'popover-scroll-body';
            if (popoverDual) {
                const listenCard = documentRef.createElement('section');
                listenCard.className = 'settings-card lang-section-card listen-lang-section';
                const listenHeader = documentRef.createElement('div');
                listenHeader.className = 'lang-section-header';
                const listenLabel = documentRef.createElement('span');
                listenLabel.className = 'speak-field-label';
                listenLabel.textContent = t('settings_nav_listen');
                const listenBadge = documentRef.createElement('span');
                listenBadge.className = 'lang-provider-badge';
                listenBadge.dataset.role = 'listenProviderBadge';
                listenBadge.textContent = formatProviderLabel(state.translationProvider || 'soniox');
                listenHeader.append(listenLabel, listenBadge);
                const disabledHint = documentRef.createElement('p');
                disabledHint.className = 'field-hint lang-section-disabled-hint';
                disabledHint.textContent = t('translation_disabled_hint');
                disabledHint.hidden = true;
                listenCard.append(listenHeader, modeControl, oneWayBox, twoWayBox, disabledHint);

                const speakCard = documentRef.createElement('section');
                speakCard.className = 'settings-card lang-section-card speak-lang-section';
                speakCard.dataset.role = 'speakSection';

                scrollBody.append(listenCard, speakCard);
            } else {
                scrollBody.append(modeControl, oneWayBox, twoWayBox);
            }
            popover.appendChild(scrollBody);

            const stickyFooter = documentRef.createElement('div');
            stickyFooter.className = 'popover-sticky-footer';
            stickyFooter.append(rememberLabel, actions);
            popover.appendChild(stickyFooter);

            documentRef.body.appendChild(popover);
            return popover;
        }

        function updateSelection() {
            if (!popover) return;
            popover.querySelector('#rememberLanguageSettings').value = String(!!currentDraft().remember);
            for (const modeButton of popover.querySelectorAll('.translation-mode-control .segmented-option')) {
                const selected = modeButton.dataset.mode === currentDraft().mode;
                modeButton.classList.toggle('selected', selected);
                modeButton.setAttribute('aria-pressed', selected ? 'true' : 'false');
            }
            refreshSections();
        }

        // The backend session may run a different mode than the UI shows (it
        // boots with its env default while the UI mode is restored from
        // localStorage), so "unchanged" must also compare against the backend.
        function backendDiffers(state, mode) {
            return !!state.backendTranslationMode && state.backendTranslationMode !== mode;
        }

        // Optimistically records the backend state the restart will produce.
        // A restart that is refused (another one in flight) or fails leaves
        // the backend unchanged, so roll the record back; otherwise the next
        // Apply would compare against a mode the backend never ran and skip
        // the restart entirely.
        function restartWithMode(restartOptions, statePatch = {}) {
            const patch = { ...statePatch, backendTranslationMode: restartOptions.translationMode };
            const before = getState();
            const previous = {};
            for (const key of Object.keys(patch)) previous[key] = before[key];
            updateState(patch);
            return Promise.resolve(options.restartRecognition(restartOptions)).then((ok) => {
                if (ok !== false) return ok;
                const now = getState();
                if (Object.keys(patch).every((key) => now[key] === patch[key])) updateState(previous);
                return ok;
            });
        }

        function applySpeakDraftIfChanged() {
            if (!popoverDual || !speakDraft || !applySpeakPatch) return;
            const prev = getSpeakConfig() || {};
            const isGemini = String(speakDraft.asr_provider || 'qwen').toLowerCase() === 'gemini';
            const patch = {};
            if (speakDraft.mode !== (prev.mode || 'translate')) patch.mode = speakDraft.mode;
            if (speakDraft.target_language !== (prev.target_language || 'en')) {
                patch.target_language = speakDraft.target_language;
            }
            if (!isGemini) {
                if ((speakDraft.fallback_language || '') !== (prev.fallback_language || '')) {
                    patch.fallback_language = speakDraft.fallback_language || '';
                }
                if (!!speakDraft.smart_target_primary !== !!prev.smart_target_primary) {
                    patch.smart_target_primary = !!speakDraft.smart_target_primary;
                }
            }
            if (Object.keys(patch).length > 0) {
                void applySpeakPatch(patch);
            }
        }

        function applyDraft() {
            const value = currentDraft();
            const state = getState();
            if (popoverDual && state.translationDisabled) {
                applySpeakDraftIfChanged();
                hide();
                return true;
            }
            const nextMode = value.mode === 'two_way' && !state.twoWaySupported ? 'one_way' : value.mode;
            if (nextMode === 'none') {
                const changed = state.uiTranslationMode !== 'none'
                    || state.suppressTranslationDisplay
                    || backendDiffers(state, 'none');
                options.setUiTranslationMode('none');
                persistDraft();
                applySpeakDraftIfChanged();
                hide();
                if (state.translationProvider === 'gemini') options.renderSubtitles();
                else if (changed) void restartWithMode({ translationMode: 'none' });
                return true;
            }
            if (nextMode === 'two_way') {
                const [first, second] = twoWayLanguages(value.targetLang1, value.targetLang2);
                if (!first || !second || first === second) return false;
                const changed = state.uiTranslationMode !== 'two_way'
                    || state.suppressTranslationDisplay
                    || backendDiffers(state, 'two_way')
                    || first !== state.backendTargetLang1
                    || second !== state.backendTargetLang2;
                options.setUiTranslationMode('two_way');
                persistDraft();
                applySpeakDraftIfChanged();
                hide();
                if (changed) void restartWithMode({
                    translationMode: 'two_way', targetLang1: first, targetLang2: second,
                }, { backendTargetLang1: first, backendTargetLang2: second });
                return true;
            }
            const selected = coerceSupportedLanguageCode(value.targetLang, state.defaultTranslationTargetLang);
            const changed = state.uiTranslationMode !== 'one_way'
                || state.suppressTranslationDisplay
                || backendDiffers(state, 'one_way')
                || selected !== state.currentTranslationTargetLang;
            updateState({ currentTranslationTargetLang: selected });
            options.setUiTranslationMode('one_way');
            persistDraft();
            applySpeakDraftIfChanged();
            hide();
            if (changed) void restartWithMode({ translationMode: 'one_way', targetLang: selected });
            return true;
        }

        // Push the UI's saved translation mode to a backend that booted with a
        // different one (e.g. UI says 关闭 but the session still translates).
        // Soniox and local only: Gemini's 关闭 is display-only and never reaches the backend.
        let lastBackendSyncKey = '';
        let restoredFor = null;
        function syncBackendMode() {
            const state = getState();
            if (state.lockManualControls || state.setupRequired) return false;
            const restoreKey = `${state.backendBootId || ''}|${state.translationProvider}`;
            const saved = restoredFor !== restoreKey ? savedPreferences() : null;
            restoredFor = restoreKey;
            let restoreLanguages = false;
            if (saved) {
                const mode = saved.mode === 'two_way' && !state.twoWaySupported ? 'one_way' : normalizeTranslationMode(saved.mode);
                const target = coerceSupportedLanguageCode(saved.targetLang, state.defaultTranslationTargetLang);
                const [first, second] = twoWayLanguages(saved.targetLang1, saved.targetLang2);
                restoreLanguages = mode === 'one_way' ? target !== state.currentTranslationTargetLang
                    : mode === 'two_way' && (first !== state.backendTargetLang1 || second !== state.backendTargetLang2);
                updateState({ currentTranslationTargetLang: target, backendTargetLang1: first, backendTargetLang2: second });
                options.setUiTranslationMode(mode);
                if (state.translationProvider === 'gemini' && mode === 'none') options.renderSubtitles();
            }
            if (!['soniox', 'local', 'gemini'].includes(state.translationProvider)) return false;
            const mode = getState().uiTranslationMode;
            if (state.translationProvider === 'gemini' && (!saved || mode === 'none')) return false;
            if (!['none', 'one_way', 'two_way'].includes(mode)) return false;
            if (mode === 'two_way' && !state.twoWaySupported) return false;
            if (!backendDiffers(state, mode) && !restoreLanguages) return false;
            // One attempt per boot + mode, so a refused restart cannot loop.
            const key = `${restoreKey}|${mode}`;
            if (key === lastBackendSyncKey) return false;
            lastBackendSyncKey = key;
            const restartOptions = { auto: true, translationMode: mode };
            if (mode === 'two_way') {
                restartOptions.targetLang1 = getState().backendTargetLang1;
                restartOptions.targetLang2 = getState().backendTargetLang2;
            } else if (mode === 'one_way') {
                restartOptions.targetLang = getState().currentTranslationTargetLang;
            }
            void restartWithMode(restartOptions);
            return true;
        }

        function position() {
            if (!popoverOpen) return;
            if (popoverDual) {
                ui.positionPopoverAtBaseline(popover, () => {}, { verticalRatio: 0.12, minTop: 12 });
                return;
            }
            ui.positionPopoverAtBaseline(popover, (baseline) => {
                baseline.querySelector('.lang-popover-oneway').hidden = false;
                baseline.querySelector('.lang-popover-twoway').hidden = true;
            });
        }

        function show() {
            if (!button) return false;
            const dual = !!isVrchatPackEnabled();
            const state = getState();
            const allDisabled = dual
                ? (!!state.translationDisabled && !!state.speakTranslationDisabled)
                : !!state.translationDisabled;
            if (allDisabled) return false;
            if (popoverOpen) return true;
            const element = ensurePopover(dual);
            draft = createDraft();
            speakDraft = dual ? createSpeakDraft() : null;
            updateSelection();
            if (dual) renderSpeakSection();
            popoverPreviousFocus = documentRef.activeElement;
            element.style.display = 'flex';
            popoverOpen = true;
            if (button) button.setAttribute('aria-expanded', 'true');
            position();
            if (typeof ui.focusFirstInContainer === 'function') {
                ui.focusFirstInContainer(element);
            }
            const onMouseDown = (event) => {
                const target = event.target;
                if (!target || (popover && popover.contains(target))
                    || (selectMenu && selectMenu.contains(target)) || button.contains(target)) return;
                hide();
            };
            const onKeyDown = (event) => {
                if (event.key === 'Tab') {
                    if (selectMenu && !selectMenu.hidden) return;
                    if (typeof ui.trapFocusInContainer === 'function') {
                        ui.trapFocusInContainer(popover, event);
                    }
                    return;
                }
                if (event.key !== 'Escape') return;
                event.preventDefault();
                event.stopPropagation();
                if (selectMenu && !selectMenu.hidden) closeSelectMenu({ restoreFocus: true });
                else hide();
            };
            documentRef.addEventListener('mousedown', onMouseDown, true);
            documentRef.addEventListener('keydown', onKeyDown, true);
            windowRef.addEventListener('resize', position, true);
            popoverCleanup = () => {
                documentRef.removeEventListener('mousedown', onMouseDown, true);
                documentRef.removeEventListener('keydown', onKeyDown, true);
                windowRef.removeEventListener('resize', position, true);
            };
            return true;
        }

        function hide() {
            if (!popoverOpen) return false;
            popoverOpen = false;
            if (popover) popover.style.display = 'none';
            closeSelectMenu();
            draft = null;
            speakDraft = null;
            if (popoverCleanup) popoverCleanup();
            popoverCleanup = null;
            if (button) button.setAttribute('aria-expanded', 'false');
            const toRestore = popoverPreviousFocus || button;
            popoverPreviousFocus = null;
            if (typeof ui.restoreFocus === 'function') ui.restoreFocus(toRestore);
            else if (button && typeof button.focus === 'function') button.focus();
            return true;
        }

        function init() {
            if (initialized || !button) return false;
            initialized = true;
            button.setAttribute('aria-expanded', 'false');
            buttonHandler = () => {
                if (getState().lockManualControls) return;
                if (popoverOpen) hide();
                else show();
            };
            button.addEventListener('click', buttonHandler);
            return true;
        }

        function updateAvailability() {
            if (!button) return;
            const dual = !!isVrchatPackEnabled();
            const state = getState();
            const disabled = dual
                ? (!!state.translationDisabled && !!state.speakTranslationDisabled)
                : !!state.translationDisabled;
            button.setAttribute('aria-disabled', String(disabled));
            button.classList.toggle('translation-disabled', disabled);
            button.title = t(disabled ? 'translation_disabled_hint' : 'translation_language');
            if (disabled) hide();
        }

        function invalidate() {
            hide();
            closeSelectMenu();
            if (popover) popover.remove();
            if (selectMenu) selectMenu.remove();
            popover = null;
            selectMenu = null;
            draft = null;
        }

        function setLanguageCodes(codes) {
            if (!catalog.setCodes(codes)) return false;
            invalidate();
            return true;
        }

        function destroy() {
            invalidate();
            if (button && buttonHandler) button.removeEventListener('click', buttonHandler);
            buttonHandler = null;
            initialized = false;
        }

        function setDraft(value) {
            draft = { ...currentDraft(), ...value };
            if (popover) updateSelection();
        }

        return {
            init,
            destroy,
            invalidate,
            setLanguageCodes,
            show,
            hide,
            isOpen: () => popoverOpen,
            closeSelectMenu,
            buildPicker,
            getLanguageDisplayName,
            coerceSupportedLanguageCode,
            getFavoriteLanguages,
            toggleFavoriteLanguage,
            createDraft,
            getDraft: currentDraft,
            setDraft,
            applyDraft,
            syncBackendMode,
            updateAvailability,
        };
    }

    const api = { create, normalizeTranslationMode };
    root.LanguageUI = api;
    if (typeof module !== 'undefined') module.exports = api;
})(typeof window !== 'undefined' ? window : globalThis);
