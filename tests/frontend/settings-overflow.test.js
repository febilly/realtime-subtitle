const fs = require('fs');
const path = require('path');

const STATIC_DIR = path.resolve(__dirname, '..', '..', 'static');
const settingsCss = fs.readFileSync(path.join(STATIC_DIR, 'settings.css'), 'utf8');
const stylesCss = fs.readFileSync(path.join(STATIC_DIR, 'styles.css'), 'utf8');

function ruleBody(css, selector) {
    const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    const re = new RegExp(`${escaped}\\s*\\{([^}]*)\\}`, 's');
    const match = css.match(re);
    return match ? match[1] : '';
}

describe('Settings window text-overflow guards', () => {
    it('wraps account quota rows instead of inheriting top balance-bar nowrap', () => {
        const accountUsageItem = ruleBody(settingsCss, '.account-usage .balance-item');
        expect(accountUsageItem).toMatch(/white-space:\s*normal/);
        expect(accountUsageItem).toMatch(/overflow-wrap:\s*anywhere/);
        expect(accountUsageItem).toMatch(/flex-wrap:\s*wrap/);
        expect(accountUsageItem).toMatch(/min-width:\s*0/);

        const accountPoolsWrap = ruleBody(settingsCss, '.account-usage > div');
        expect(accountPoolsWrap).toMatch(/flex-direction:\s*column/);
        expect(accountPoolsWrap).toMatch(/min-width:\s*0/);

        const inlinePoolsItem = ruleBody(stylesCss, '.account-free-pools .balance-item');
        expect(inlinePoolsItem).toMatch(/white-space:\s*normal/);
        expect(inlinePoolsItem).toMatch(/overflow-wrap:\s*anywhere/);
        expect(inlinePoolsItem).toMatch(/flex-wrap:\s*wrap/);
    });

    it('keeps the main window top balance-bar item inline and nowrap', () => {
        const barItem = ruleBody(stylesCss, '.balance-item');
        expect(barItem).toMatch(/display:\s*inline-flex/);
        expect(barItem).toMatch(/white-space:\s*nowrap/);
    });

    it('allows long dynamic text in models, announcements, modals, and toasts to wrap', () => {
        expect(ruleBody(settingsCss, '#localInferenceSection .local-model-status')).toMatch(/white-space:\s*normal/);
        expect(ruleBody(settingsCss, '#localInferenceSection .local-model-status')).toMatch(/overflow-wrap:\s*anywhere/);
        expect(ruleBody(settingsCss, '#localInferenceSection .local-model-header')).toMatch(/flex-wrap:\s*wrap/);
        expect(ruleBody(settingsCss, '#localInferenceSection .local-model-summary-row')).toMatch(/flex-wrap:\s*wrap/);

        expect(ruleBody(settingsCss, '.announcement-card-title')).toMatch(/overflow-wrap:\s*anywhere/);
        expect(ruleBody(settingsCss, '.modal-title')).toMatch(/overflow-wrap:\s*anywhere/);
        expect(ruleBody(settingsCss, '.modal-body')).toMatch(/overflow-wrap:\s*anywhere/);
        expect(ruleBody(settingsCss, '.modal-progress-text')).toMatch(/overflow-wrap:\s*anywhere/);

        const toast = ruleBody(settingsCss, '.settings-toast');
        expect(toast).toMatch(/max-width:\s*calc\(100vw\s*-\s*44px\)/);
        expect(toast).toMatch(/overflow-wrap:\s*anywhere/);
    });

    it('prevents narrow-container badges, titles, headers, and action strips from overflowing', () => {
        expect(ruleBody(settingsCss, '.choice-card-title')).toMatch(/white-space:\s*normal/);
        expect(ruleBody(settingsCss, '.choice-card-title')).not.toMatch(/white-space:\s*nowrap/);
        expect(ruleBody(settingsCss, '.deployment-tag')).toMatch(/white-space:\s*normal/);
        expect(ruleBody(settingsCss, '.nav-tier-badge')).toMatch(/white-space:\s*normal/);
        expect(ruleBody(settingsCss, '.tier-billing-tag')).toMatch(/white-space:\s*normal/);

        expect(ruleBody(settingsCss, '.overlay-card-sub')).toMatch(/flex-wrap:\s*wrap/);
        expect(ruleBody(settingsCss, '.info-kv-box')).toMatch(/flex-wrap:\s*wrap/);
        expect(ruleBody(settingsCss, '.danger-strip')).toMatch(/flex-wrap:\s*wrap/);
        expect(ruleBody(settingsCss, '.range-field .range-field-header')).toMatch(/flex-wrap:\s*wrap/);
        expect(ruleBody(settingsCss, '.unsaved-bar')).toMatch(/flex-wrap:\s*wrap/);
        expect(ruleBody(settingsCss, '.unsaved-bar')).toMatch(/min-height:\s*54px/);

        expect(ruleBody(stylesCss, '.local-model-dialog-row-head')).toMatch(/flex-wrap:\s*wrap/);
        expect(ruleBody(stylesCss, '.local-model-badge')).toMatch(/white-space:\s*normal/);
    });
});
