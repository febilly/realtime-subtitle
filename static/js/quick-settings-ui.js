(function (root) {
    'use strict';

    function create(options = {}) {
        const documentRef = options.document || root.document;
        const windowRef = options.window || root;
        const t = typeof options.t === 'function' ? options.t : (key) => key;
        const ui = (options.settingsUI || root.SettingsUI).create({ document: documentRef, window: windowRef });
        const tierPolicy = options.tierPolicy || root.TierPolicy;
        const button = options.button || null;
        const isLocked = typeof options.isLocked === 'function' ? options.isLocked : () => false;
        const getState = typeof options.getState === 'function' ? options.getState : () => ({});
        const onSelectListenTier = typeof options.onSelectListenTier === 'function' ? options.onSelectListenTier : null;
        const onSelectSpeakTier = typeof options.onSelectSpeakTier === 'function' ? options.onSelectSpeakTier : null;
        const onSelectDisplayMode = typeof options.onSelectDisplayMode === 'function' ? options.onSelectDisplayMode : null;
        const onSelectTheme = typeof options.onSelectTheme === 'function' ? options.onSelectTheme : null;
        const onOpenMoreSettings = typeof options.onOpenMoreSettings === 'function' ? options.onOpenMoreSettings : null;

        let popover = null;
        let busy = false;

        function node(tag, className, text) {
            const el = documentRef.createElement(tag);
            if (className) el.className = className;
            if (text !== undefined && text !== null) el.textContent = text;
            return el;
        }

        function hide() {
            if (busy) return false;
            if (popover) popover.remove();
            popover = null;
            documentRef.removeEventListener('mousedown', onOutsideClick, true);
            documentRef.removeEventListener('keydown', onEscapeKey, true);
            windowRef.removeEventListener('resize', positionPopover, true);
            if (button) button.setAttribute('aria-expanded', 'false');
            return true;
        }

        function onOutsideClick(event) {
            if (!popover) return;
            if (popover.contains(event.target)) return;
            if (button && button.contains(event.target)) return;
            hide();
        }

        function onEscapeKey(event) {
            if (event.key === 'Escape') hide();
        }

        function positionPopover() {
            if (!popover) return;
            ui.positionPopoverAtBaseline(popover, () => {}, { verticalRatio: 0.14, minTop: 12 });
        }

        function tierOptions() {
            return [
                { val: 'premium', label: t('tier_premium'), tag: t('tier_tag_payg') },
                { val: 'standard', label: t('tier_standard'), tag: t('tier_tag_sub') },
                { val: 'local', label: t('tier_local'), tag: t('tier_tag_free') },
            ];
        }

        function buildTierRow(titleText, currentTier, { customized = false, offline = false, onSelect } = {}) {
            const card = node('section', 'settings-card quick-settings-card');
            const labelRow = node('div', 'quick-settings-label-row');
            labelRow.appendChild(node('div', 'speak-field-label', titleText));
            if (customized) {
                labelRow.appendChild(node('span', 'quick-settings-custom-badge', t('tier_customized_badge')));
            }
            card.appendChild(labelRow);

            const grid = node('div', 'quick-tier-grid');
            for (const item of tierOptions()) {
                const btn = node('button', 'quick-tier-btn');
                btn.type = 'button';
                btn.dataset.tier = item.val;
                const active = currentTier === item.val;
                btn.classList.toggle('selected', active);
                btn.setAttribute('aria-pressed', String(active));
                btn.disabled = busy || (offline && item.val !== 'local');
                btn.appendChild(node('span', 'quick-tier-name', item.label));
                btn.appendChild(node('span', 'quick-tier-tag', item.tag));
                btn.addEventListener('click', async () => {
                    if (busy || active || !onSelect) return;
                    busy = true;
                    render();
                    try {
                        await onSelect(item.val);
                    } finally {
                        busy = false;
                        if (popover) render();
                    }
                });
                grid.appendChild(btn);
            }
            card.appendChild(grid);
            return card;
        }

        function buildSegCard(titleText, entries, currentValue, onSelect) {
            const card = node('section', 'settings-card quick-settings-card');
            card.appendChild(node('div', 'speak-field-label', titleText));
            const seg = node('div', 'segmented-control');
            for (const entry of entries) {
                const btn = node('button', 'segmented-option', entry.label);
                btn.type = 'button';
                const active = currentValue === entry.val;
                btn.classList.toggle('selected', active);
                btn.setAttribute('aria-pressed', String(active));
                btn.disabled = busy;
                btn.addEventListener('click', () => {
                    if (busy || active || !onSelect) return;
                    onSelect(entry.val);
                    if (popover) render();
                });
                seg.appendChild(btn);
            }
            card.appendChild(seg);
            return card;
        }

        function render() {
            if (!popover) return;
            const st = getState() || {};
            const vrchatOn = !!st.vrchatPackEnabled;
            const offline = !!st.offlineMode;
            const listenTier = tierPolicy
                ? tierPolicy.tierForListenProvider(st.listenProvider || 'soniox')
                : 'premium';
            const speakTier = tierPolicy
                ? tierPolicy.tierForSpeakProvider(st.speakProvider || 'qwen')
                : 'premium';
            const customized = tierPolicy
                ? tierPolicy.isListenCustomized({
                    provider: st.listenProvider || 'soniox',
                    translationMode: st.translationUiMode || 'hybrid',
                    model: st.currentModel || '',
                    latestModel: st.latestModel || '',
                })
                : false;

            popover.replaceChildren();

            const header = node('div', 'popover-header-row');
            header.appendChild(node('h2', 'lang-popover-title', t('quick_settings_title')));
            popover.appendChild(header);

            const body = node('div', 'popover-scroll-body');
            body.appendChild(buildTierRow(
                t(vrchatOn ? 'quick_settings_listen_tier' : 'quick_settings_tier'),
                listenTier,
                {
                    customized,
                    offline,
                    onSelect: onSelectListenTier,
                },
            ));

            if (vrchatOn) {
                body.appendChild(buildTierRow(
                    t('quick_settings_speak_tier'),
                    speakTier,
                    {
                        offline,
                        onSelect: onSelectSpeakTier,
                    },
                ));
            }

            body.appendChild(buildSegCard(
                t('quick_settings_display'),
                [
                    { val: 'both', label: t('quick_display_both') },
                    { val: 'original', label: t('quick_display_original') },
                    { val: 'translation', label: t('quick_display_translation') },
                ],
                st.displayMode || 'both',
                onSelectDisplayMode,
            ));

            body.appendChild(buildSegCard(
                t('quick_settings_theme'),
                [
                    { val: 'light', label: t('settings_theme_light') },
                    { val: 'dark', label: t('settings_theme_dark') },
                ],
                st.theme === 'light' ? 'light' : 'dark',
                onSelectTheme,
            ));

            popover.appendChild(body);

            if (onOpenMoreSettings) {
                const footer = node('div', 'popover-sticky-footer');
                const moreRow = node('div', 'popover-more-row');
                const moreBtn = node('button', 'link-button popover-more-button', t('popover_more_settings'));
                moreBtn.type = 'button';
                moreBtn.id = 'quickSettingsMoreButton';
                moreBtn.addEventListener('click', () => {
                    hide();
                    onOpenMoreSettings('listen');
                });
                moreRow.appendChild(moreBtn);
                footer.appendChild(moreRow);
                popover.appendChild(footer);
            }
        }

        function show() {
            if (isLocked()) return false;
            if (popover) return hide();
            documentRef.querySelectorAll('.custom-tooltip.visible').forEach((el) => el.classList.remove('visible'));
            popover = node('div', 'lang-popover quick-settings-popover popover-flex-dialog');
            popover.id = 'quickSettingsPopover';
            popover.setAttribute('role', 'dialog');
            popover.setAttribute('aria-label', t('quick_settings_title'));
            documentRef.body.appendChild(popover);
            render();
            positionPopover();
            if (button) button.setAttribute('aria-expanded', 'true');
            documentRef.addEventListener('mousedown', onOutsideClick, true);
            documentRef.addEventListener('keydown', onEscapeKey, true);
            windowRef.addEventListener('resize', positionPopover, true);
            return true;
        }

        function refresh() {
            if (popover) render();
        }

        function init() {
            if (button) {
                button.title = t('quick_settings_title');
                button.addEventListener('click', () => { show(); });
            }
        }

        return {
            init,
            show,
            hide,
            refresh,
            isOpen: () => !!popover,
        };
    }

    const api = { create };
    root.QuickSettingsUI = api;
    if (typeof module !== 'undefined') module.exports = api;
})(typeof window !== 'undefined' ? window : globalThis);
