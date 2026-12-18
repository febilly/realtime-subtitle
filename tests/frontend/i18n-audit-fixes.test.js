const fs = require('node:fs');
const path = require('node:path');
const { loadMessages } = require('../../scripts/check-i18n');

const ROOT = path.resolve(__dirname, '../..');
const ALL_LANGS = ['en', 'zh', 'ja', 'ko', 'ru', 'es', 'pt'];
const NON_EN_LANGS = ['zh', 'ja', 'ko', 'ru', 'es', 'pt'];

function readCatalog() {
    return loadMessages(fs.readFileSync(path.join(ROOT, 'static/i18n.js'), 'utf8'));
}

describe('v6 audit i18n and HTML fixes', () => {
    it('localizes #ipcStatusButton title via data-i18n-title instead of hardcoded Chinese', () => {
        const html = fs.readFileSync(path.join(ROOT, 'static/index.html'), 'utf8');
        const match = html.match(/<button\b[^>]*id="ipcStatusButton"[^>]*>/);
        expect(match).not.toBeNull();
        expect(match[0]).toContain('data-i18n-title="ipc_status_connected"');
        expect(match[0]).not.toMatch(/[\u4e00-\u9fff]/);

        const catalog = readCatalog();
        for (const lang of ALL_LANGS) {
            expect(typeof catalog[lang].ipc_status_connected).toBe('string');
            expect(catalog[lang].ipc_status_connected.trim().length).toBeGreaterThan(0);
        }
    });

    it('provides settings_card_display in all 7 languages without chatbox wording', () => {
        const catalog = readCatalog();
        const forbidden = /(聊天框|chatbox|チャットボックス|채팅박스|\bchat\b|чат)/i;
        for (const lang of ALL_LANGS) {
            const value = catalog[lang].settings_card_display;
            expect(typeof value).toBe('string');
            expect(value.trim().length).toBeGreaterThan(0);
            expect(value).not.toMatch(forbidden);
        }
    });

    it('uses computing-device wording instead of output-device wording in ru error_suggestion_local', () => {
        const catalog = readCatalog();
        expect(catalog.ru.error_suggestion_local).not.toContain('устройства вывода');
        expect(catalog.ru.error_suggestion_local).toContain('вычислительного устройства');
    });

    it('uses consistent tier terminology across ja, ko, es, and pt subscription switch copy', () => {
        const catalog = readCatalog();
        for (const key of ['v6_sub_switch_body', 'v6_sub_switch_body_both', 'v6_sub_switch_confirm']) {
            expect(catalog.ja[key]).toContain('スタンダード');
            expect(catalog.ja[key]).not.toContain('標準');
            expect(catalog.ko[key]).toContain('스탠다드');
            expect(catalog.ko[key]).not.toContain('표준');
        }
        expect(catalog.es.v6_sub_switch_keep).toBe('Mantener Avanzado');
        expect(catalog.pt.v6_sub_switch_keep).toBe('Manter Avançado');
    });

    it('removes untranslated English credits/Credits copy from all 6 non-English languages', () => {
        const catalog = readCatalog();
        for (const lang of NON_EN_LANGS) {
            for (const [key, value] of Object.entries(catalog[lang])) {
                const withoutPlaceholders = String(value).replace(/\{[^}]+\}/g, '');
                expect(
                    withoutPlaceholders,
                    `[${lang}] ${key} should not contain untranslated English "credits"`,
                ).not.toMatch(/\bcredits?\b/i);
            }
        }
    });

    it('removes untranslated English endpoint copy from ru, es, and pt segmentation keys', () => {
        const catalog = readCatalog();
        const segKeys = [
            'segment_translation',
            'segment_endpoint',
            'segment_endpoint_no_translation',
            'segment_punctuation_no_translation',
            'segment_mode_endpoint',
        ];
        for (const lang of ['ru', 'es', 'pt']) {
            for (const key of segKeys) {
                expect(
                    catalog[lang][key],
                    `[${lang}] ${key} should not contain untranslated "endpoint"`,
                ).not.toMatch(/\bendpoint\b/i);
            }
        }
    });
});
