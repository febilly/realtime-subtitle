const { JSDOM } = require('jsdom');
const CustomTooltip = require('../../static/js/custom-tooltip');

function setup(overrides = {}) {
    const dom = new JSDOM(`<!doctype html><body>
        <button id="target" title="Initial tooltip"><span id="child">Child</span></button>
        <div id="plain"></div>
    </body>`, { pretendToBeVisual: true });
    const { document } = dom.window;
    const target = document.getElementById('target');
    target.getBoundingClientRect = vi.fn(() => ({
        left: 100,
        right: 140,
        top: 50,
        bottom: 70,
        width: 40,
        height: 20,
    }));
    const original = {
        setAttribute: dom.window.Element.prototype.setAttribute,
        getAttribute: dom.window.Element.prototype.getAttribute,
        removeAttribute: dom.window.Element.prototype.removeAttribute,
        title: Object.getOwnPropertyDescriptor(dom.window.HTMLElement.prototype, 'title'),
    };
    const controller = CustomTooltip.create({
        document,
        window: dom.window,
        ...overrides,
    });
    return { controller, document, dom, original, target };
}

describe('CustomTooltip title hooks', () => {
    it('migrates initial titles and keeps property and attribute APIs synchronized', () => {
        const page = setup();
        page.controller.init();

        expect(page.target.hasAttribute('title')).toBe(false);
        expect(page.target.getAttribute('data-custom-title')).toBe('Initial tooltip');
        expect(page.target.getAttribute('title')).toBe('Initial tooltip');
        expect(page.target.title).toBe('Initial tooltip');

        page.target.setAttribute('TITLE', 'Attribute update');
        expect(page.target.title).toBe('Attribute update');
        expect(page.target.hasAttribute('title')).toBe(false);
        page.target.title = 'Property update';
        expect(page.target.getAttribute('title')).toBe('Property update');
        page.target.removeAttribute('title');
        expect(page.target.title).toBe('');
        expect(page.target.hasAttribute('data-custom-title')).toBe(false);

        page.controller.destroy();
        page.dom.window.close();
    });

    it('initializes once and restores DOM prototypes on destroy', () => {
        const page = setup();
        expect(page.controller.init()).toBe(true);
        expect(page.controller.init()).toBe(false);
        expect(page.dom.window.Element.prototype.setAttribute).not.toBe(page.original.setAttribute);

        expect(page.controller.destroy()).toBe(true);
        expect(page.controller.destroy()).toBe(false);
        expect(page.dom.window.Element.prototype.setAttribute).toBe(page.original.setAttribute);
        expect(page.dom.window.Element.prototype.getAttribute).toBe(page.original.getAttribute);
        expect(page.dom.window.Element.prototype.removeAttribute).toBe(page.original.removeAttribute);
        expect(Object.getOwnPropertyDescriptor(page.dom.window.HTMLElement.prototype, 'title'))
            .toEqual(page.original.title);
        expect(page.document.querySelector('.custom-tooltip')).toBeNull();
        page.dom.window.close();
    });
});

describe('CustomTooltip interactions', () => {
    it.each([50, 630])('places wide-control hints above or below within a narrow viewport (top %i)', (top) => {
        const page = setup();
        Object.defineProperty(page.dom.window, 'innerWidth', { value: 380 });
        Object.defineProperty(page.dom.window, 'innerHeight', { value: 700 });
        page.target.getBoundingClientRect.mockReturnValue({ left: 25, right: 355, top, bottom: top + 40, width: 330, height: 40 });
        page.controller.init();
        page.target.dispatchEvent(new page.dom.window.MouseEvent('mouseover', { bubbles: true }));
        const tooltip = page.document.querySelector('.custom-tooltip');
        Object.defineProperty(tooltip, 'offsetWidth', { value: 350 });
        Object.defineProperty(tooltip, 'offsetHeight', { value: 64 });
        page.target.title = '离线模式下无法更换API。重启软件以退出离线模式';
        expect(tooltip.style.maxWidth).toBe('350px');
        expect(Number.parseFloat(tooltip.style.left)).toBe(15);
        const tooltipTop = Number.parseFloat(tooltip.style.top);
        expect(tooltipTop).toBeGreaterThanOrEqual(8);
        expect(tooltipTop + 64).toBeLessThanOrEqual(692);
        expect(tooltipTop >= top + 40 || tooltipTop + 64 <= top).toBe(true);
        page.controller.destroy();
        page.dom.window.close();
    });
    it('hides after five seconds without reopening until the pointer leaves and returns', () => {
        vi.useFakeTimers();
        const page = setup({ setTimeout, clearTimeout });
        try {
            page.controller.init();
            const child = page.document.getElementById('child');
            const tooltip = () => page.document.querySelector('.custom-tooltip');
            child.dispatchEvent(new page.dom.window.MouseEvent('mouseover', { bubbles: true }));

            vi.advanceTimersByTime(4999);
            expect(tooltip().classList.contains('visible')).toBe(true);
            vi.advanceTimersByTime(1);
            expect(tooltip().classList.contains('visible')).toBe(false);

            child.dispatchEvent(new page.dom.window.MouseEvent('mouseover', { bubbles: true }));
            expect(tooltip().classList.contains('visible')).toBe(false);
            child.dispatchEvent(new page.dom.window.MouseEvent('mouseout', {
                bubbles: true,
                relatedTarget: page.document.getElementById('plain'),
            }));
            child.dispatchEvent(new page.dom.window.MouseEvent('mouseover', { bubbles: true }));
            expect(tooltip().classList.contains('visible')).toBe(true);
        } finally {
            page.controller.destroy();
            page.dom.window.close();
            vi.useRealTimers();
        }
    });

    it('shows the closest titled ancestor on hover and hides after leaving it', () => {
        const page = setup();
        page.controller.init();
        const child = page.document.getElementById('child');
        child.dispatchEvent(new page.dom.window.MouseEvent('mouseover', { bubbles: true }));

        const tooltip = page.document.querySelector('.custom-tooltip');
        expect(tooltip.textContent).toBe('Initial tooltip');
        expect(tooltip.classList.contains('visible')).toBe(true);
        expect(tooltip.style.maxWidth).toBe('350px');
        expect(page.controller.getDebugState().activeTarget).toBe(page.target);

        child.dispatchEvent(new page.dom.window.MouseEvent('mouseout', {
            bubbles: true,
            relatedTarget: page.document.getElementById('plain'),
        }));
        expect(tooltip.classList.contains('visible')).toBe(false);
        expect(page.controller.getDebugState().activeTarget).toBeNull();
        page.controller.destroy();
        page.dom.window.close();
    });

    it('updates an active tooltip through title setters and hides on empty text', () => {
        const page = setup();
        page.controller.init();
        page.target.dispatchEvent(new page.dom.window.MouseEvent('mouseover', { bubbles: true }));
        const tooltip = page.document.querySelector('.custom-tooltip');

        page.target.title = 'Updated tooltip';
        expect(tooltip.textContent).toBe('Updated tooltip');
        expect(tooltip.classList.contains('visible')).toBe(true);
        page.target.setAttribute('title', 'Attribute tooltip');
        expect(tooltip.textContent).toBe('Attribute tooltip');
        page.target.title = '';
        expect(tooltip.classList.contains('visible')).toBe(false);
        expect(page.controller.getDebugState().activeTarget).toBeNull();
        page.controller.destroy();
        page.dom.window.close();
    });

    it('rechecks visibility after click-driven DOM updates', () => {
        let scheduled = null;
        const clearTimeout = vi.fn();
        const page = setup({
            setTimeout(callback, delay) {
                if (delay === 0) scheduled = callback;
                return delay === 0 ? 7 : 8;
            },
            clearTimeout,
        });
        page.controller.init();
        page.target.dispatchEvent(new page.dom.window.MouseEvent('mouseover', { bubbles: true }));
        page.target.dispatchEvent(new page.dom.window.MouseEvent('click', { bubbles: true }));
        expect(scheduled).toBeTypeOf('function');

        page.target.remove();
        scheduled();
        expect(page.document.querySelector('.custom-tooltip').classList.contains('visible')).toBe(false);
        expect(page.controller.getDebugState().activeTarget).toBeNull();
        page.controller.destroy();
        expect(clearTimeout).toHaveBeenCalledWith(8);
        page.dom.window.close();
    });

    it('clears pending click checks during destroy', () => {
        const clearTimeout = vi.fn();
        const page = setup({ setTimeout: vi.fn((_, delay) => delay === 0 ? 11 : 12), clearTimeout });
        page.controller.init();
        page.target.dispatchEvent(new page.dom.window.MouseEvent('mouseover', { bubbles: true }));
        page.target.dispatchEvent(new page.dom.window.MouseEvent('click', { bubbles: true }));
        page.controller.destroy();
        expect(clearTimeout).toHaveBeenCalledWith(11);
        expect(clearTimeout).toHaveBeenCalledWith(12);
        page.dom.window.close();
    });

    it('keeps data-tooltip-persist tooltips open indefinitely until mouseout', () => {
        vi.useFakeTimers();
        const page = setup({ setTimeout, clearTimeout });
        try {
            page.target.setAttribute('data-tooltip-persist', '');
            page.controller.init();
            const tooltip = () => page.document.querySelector('.custom-tooltip');

            page.target.dispatchEvent(new page.dom.window.MouseEvent('mouseover', { bubbles: true }));
            expect(tooltip().classList.contains('visible')).toBe(true);

            vi.advanceTimersByTime(60000);
            expect(tooltip().classList.contains('visible')).toBe(true);

            page.target.dispatchEvent(new page.dom.window.MouseEvent('mouseout', {
                bubbles: true,
                relatedTarget: page.document.getElementById('plain'),
            }));
            expect(tooltip().classList.contains('visible')).toBe(false);
        } finally {
            page.controller.destroy();
            page.dom.window.close();
            vi.useRealTimers();
        }
    });
});
