(function (root) {
    'use strict';

    function create(options = {}) {
        const settingsUi = options.settingsUi;
        const fetchImpl = options.fetch || root.fetch;
        const storage = options.storage || root.localStorage;
        const toggle = options.toggle || null;
        const themeIcon = options.themeIcon || null;
        const setControlIcon = typeof options.setControlIcon === 'function'
            ? options.setControlIcon
            : () => {};

        if (
            !settingsUi
            || typeof settingsUi.getAvailableThemes !== 'function'
            || typeof settingsUi.applyTheme !== 'function'
        ) {
            throw new TypeError('ThemeController.create requires settingsUi');
        }
        if (typeof fetchImpl !== 'function') {
            throw new TypeError('ThemeController.create requires fetch');
        }
        if (!storage || typeof storage.getItem !== 'function') {
            throw new TypeError('ThemeController.create requires storage');
        }
        if (toggle && typeof toggle.addEventListener !== 'function') {
            throw new TypeError('ThemeController.create requires a valid theme toggle');
        }

        let currentTheme = 'dark';
        let lastWindowOnTopState = null;
        let lastWindowThemeDark = null;
        let chromaEnabled = false;
        let initialized = false;

        function getAvailableThemes() {
            return settingsUi.getAvailableThemes(chromaEnabled);
        }

        async function syncWindowOnTop(theme) {
            const prefRaw = storage.getItem('windowAlwaysOnTop');
            const prefOnTop = prefRaw === null ? true : prefRaw === 'true';
            const shouldOnTop = theme !== 'chroma' && prefOnTop;
            if (lastWindowOnTopState === shouldOnTop) return false;
            lastWindowOnTopState = shouldOnTop;
            try {
                await fetchImpl('/window-on-top', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ on_top: shouldOnTop }),
                });
            } catch (error) {
                // Browser mode and older backends may not expose this endpoint.
            }
            return true;
        }

        async function syncWindowTheme(theme) {
            const dark = theme !== 'light';
            if (lastWindowThemeDark === dark) return false;
            lastWindowThemeDark = dark;
            try {
                await fetchImpl('/window-theme', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ dark }),
                });
            } catch (error) {
                // Browser mode and older backends may not expose this endpoint.
            }
            return true;
        }

        function apply(theme) {
            currentTheme = settingsUi.applyTheme(theme, {
                enableChromaTheme: chromaEnabled,
                themeIcon,
                setControlIcon,
            });
            void syncWindowTheme(currentTheme);
            if (chromaEnabled) void syncWindowOnTop(currentTheme);
            return currentTheme;
        }

        function cycle() {
            const available = getAvailableThemes();
            const currentIndex = available.indexOf(currentTheme);
            const actualIndex = currentIndex >= 0 ? currentIndex : 0;
            return apply(available[(actualIndex + 1) % available.length]);
        }

        function setChromaEnabled(enabled) {
            const wasEnabled = chromaEnabled;
            chromaEnabled = !!enabled;
            if (chromaEnabled && !wasEnabled) {
                const savedTheme = storage.getItem('theme');
                if (savedTheme === 'chroma' && currentTheme !== 'chroma') {
                    apply('chroma');
                }
                void syncWindowOnTop(currentTheme);
            } else if (!chromaEnabled && wasEnabled) {
                if (currentTheme === 'chroma') apply('dark');
            } else if (chromaEnabled) {
                void syncWindowOnTop(currentTheme);
            }
            return currentTheme;
        }

        function onToggle() {
            cycle();
        }

        function init() {
            if (initialized) return false;
            initialized = true;
            apply(storage.getItem('theme'));
            if (toggle) toggle.addEventListener('click', onToggle);
            return true;
        }

        function destroy() {
            if (!initialized) return false;
            if (toggle) toggle.removeEventListener('click', onToggle);
            initialized = false;
            return true;
        }

        function getDebugState() {
            return { currentTheme, lastWindowOnTopState, lastWindowThemeDark, chromaEnabled, initialized };
        }

        return {
            apply,
            cycle,
            destroy,
            getAvailableThemes,
            getCurrentTheme: () => currentTheme,
            getDebugState,
            init,
            setChromaEnabled,
            syncWindowOnTop,
            syncWindowTheme,
        };
    }

    const api = { create };
    root.ThemeController = api;
    if (typeof module !== 'undefined') module.exports = api;
})(typeof window !== 'undefined' ? window : globalThis);
