const fs = require('node:fs');
const path = require('node:path');
const { JSDOM } = require('jsdom');

describe('frontend i18n', () => {
    it('provides Portuguese copy for interrupted sentence repair', () => {
        const dom = new JSDOM('', { runScripts: 'outside-only' });
        Object.defineProperty(dom.window.navigator, 'languages', {
            configurable: true,
            value: ['pt-BR'],
        });
        const source = fs.readFileSync(
            path.resolve(__dirname, '..', '..', 'static', 'i18n.js'),
            'utf8',
        );

        dom.window.eval(source);

        expect(dom.window.I18N.lang).toBe('pt');
        expect(dom.window.I18N.t('interrupt_repair_setting')).toBe('Reconectar frases interrompidas');
        expect(dom.window.I18N.t('interrupt_repair_enabled')).toBe('Ativada');
        expect(dom.window.I18N.t('interrupt_repair_disabled')).toBe('Desativada');
        expect(dom.window.I18N.t('backend_interrupt_repair_disabled')).toContain('configuração do servidor');
        dom.window.close();
    });

    it('defaults to auto-detected browser language and exposes autoLang/preferredLang', () => {
        const dom = new JSDOM('', { runScripts: 'outside-only', url: 'http://localhost/' });
        Object.defineProperty(dom.window.navigator, 'languages', {
            configurable: true,
            value: ['zh-CN'],
        });
        const source = fs.readFileSync(
            path.resolve(__dirname, '..', '..', 'static', 'i18n.js'),
            'utf8',
        );

        dom.window.eval(source);

        expect(dom.window.I18N.preferredLang).toBe('auto');
        expect(dom.window.I18N.autoLang).toBe('zh');
        expect(dom.window.I18N.lang).toBe('zh');
        expect(dom.window.document.documentElement.lang).toBe('zh');
        expect(dom.window.I18N.t('settings_ui_language')).toBe('程序界面语言');
        expect(dom.window.I18N.t('settings_ui_language_auto', { lang: '中文' })).toBe('自动（当前为中文）');
        dom.window.close();
    });

    it('respects stored uiLanguage override and falls back to auto on invalid values', () => {
        const source = fs.readFileSync(
            path.resolve(__dirname, '..', '..', 'static', 'i18n.js'),
            'utf8',
        );

        const domOverride = new JSDOM('', { runScripts: 'outside-only', url: 'http://localhost/' });
        Object.defineProperty(domOverride.window.navigator, 'languages', {
            configurable: true,
            value: ['zh-CN'],
        });
        domOverride.window.localStorage.setItem('uiLanguage', 'ja');
        domOverride.window.eval(source);

        expect(domOverride.window.I18N.preferredLang).toBe('ja');
        expect(domOverride.window.I18N.autoLang).toBe('zh');
        expect(domOverride.window.I18N.lang).toBe('ja');
        expect(domOverride.window.document.documentElement.lang).toBe('ja');
        expect(domOverride.window.I18N.t('settings_ui_language')).toBe('インターフェース言語');
        domOverride.window.close();

        const domInvalid = new JSDOM('', { runScripts: 'outside-only', url: 'http://localhost/' });
        Object.defineProperty(domInvalid.window.navigator, 'languages', {
            configurable: true,
            value: ['en-US'],
        });
        domInvalid.window.localStorage.setItem('uiLanguage', 'xx-unknown');
        domInvalid.window.eval(source);

        expect(domInvalid.window.I18N.preferredLang).toBe('auto');
        expect(domInvalid.window.I18N.lang).toBe('en');
        domInvalid.window.close();
    });

    it('uses the light theme accent blue for the second light swatch line', () => {
        const css = fs.readFileSync(
            path.resolve(__dirname, '..', '..', 'static', 'settings.css'),
            'utf8',
        );
        expect(css).toMatch(/\.theme-swatch--light\s+\.swatch-line-w2\s*\{[^}]*background:\s*#2563eb\s*;/);
        expect(css).toMatch(/\.custom-select-chevron\s*\{[^}]*width:\s*7px;[^}]*height:\s*7px;[^}]*flex:\s*0\s+0\s+7px;/);
    });
});
