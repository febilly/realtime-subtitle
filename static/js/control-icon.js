(function (root) {
    'use strict';

    const SPRITE_URL = 'icons/lucide-sprite.svg';
    const XLINK_NS = 'http://www.w3.org/1999/xlink';

    function set(iconElement, iconName) {
        if (!iconElement || !iconName) return false;
        const useElement = iconElement.querySelector('use');
        if (!useElement) return false;
        const href = `${SPRITE_URL}#${iconName}`;
        if (typeof useElement.getAttribute === 'function' && useElement.getAttribute('href') === href) {
            return true;
        }
        useElement.setAttribute('href', href);
        useElement.setAttributeNS(XLINK_NS, 'href', href);
        return true;
    }

    const api = { SPRITE_URL, set };
    root.ControlIcon = api;
    if (typeof module !== 'undefined') module.exports = api;
})(typeof window !== 'undefined' ? window : globalThis);
