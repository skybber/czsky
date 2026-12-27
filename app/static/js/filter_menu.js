(function () {
    // Filter row above the lists. On narrow pages (phone, side panel of the map) only the search and
    // a toggle stay visible, the active filters are listed below; see .czsky-filter-menu in app.scss.

    const EMPTY_VALUES = ['', 'all', 'none'];

    function storageKey() {
        return 'filterMenuOpen:' + window.location.pathname;
    }

    function isOpenStored() {
        try {
            return sessionStorage.getItem(storageKey()) === '1';
        } catch (e) {
            return false;
        }
    }

    function storeOpen(open) {
        try {
            sessionStorage.setItem(storageKey(), open ? '1' : '0');
        } catch (e) {
            // Storage not available, the state is just not kept
        }
    }

    // Text describing the filter of the item, empty if it does not restrict anything.
    function describe(item) {
        const labelEl = item.querySelector('.floating.label:not(.red), label');
        const label = labelEl ? labelEl.textContent.trim() : '';
        const checkbox = item.querySelector('input[type=checkbox]');
        if (checkbox) {
            return checkbox.checked ? label : '';
        }
        const field = item.querySelector('select, input');
        if (!field || EMPTY_VALUES.includes(String(field.value).trim().toLowerCase())) {
            return '';
        }
        let value = field.value;
        if (field.tagName === 'SELECT') {
            value = field.options[field.selectedIndex].text;
        } else if (field.type === 'hidden') {
            const choice = Array.from(item.querySelectorAll('.menu .item[data-value]'))
                .find((el) => el.getAttribute('data-value') === field.value);
            value = choice ? choice.textContent.trim() : value;
        }
        return label ? label + ': ' + value : value;
    }

    function setup(menu, title) {
        const items = Array.from(menu.children).filter((el) => el.classList.contains('item'));
        const filters = items.filter((el) => !el.classList.contains('search'));
        if (!filters.length || (filters.length === 1 && filters.length === items.length)) {
            return;
        }
        filters.forEach((el) => el.classList.add('czsky-filter-item'));
        const active = filters.map(describe).filter(Boolean);

        const toggle = document.createElement('a');
        toggle.className = 'item czsky-filter-toggle';
        toggle.setAttribute('role', 'button');
        toggle.tabIndex = 0;
        $(toggle).append('<i class="filter icon"></i>', document.createTextNode(title));
        if (active.length) {
            $('<span class="ui tiny circular label"></span>').text(active.length).appendTo(toggle);
        }
        menu.insertBefore(toggle, menu.firstChild);

        const chips = document.createElement('div');
        chips.className = 'czsky-filter-chips';
        active.forEach((text) => $('<span class="ui tiny label"></span>').text(text).appendTo(chips));
        menu.insertAdjacentElement('afterend', chips);

        function setOpen(open) {
            menu.classList.toggle('czsky-filter-open', open);
            toggle.setAttribute('aria-expanded', open ? 'true' : 'false');
        }

        function toggleOpen() {
            const open = !menu.classList.contains('czsky-filter-open');
            setOpen(open);
            storeOpen(open);
        }

        toggle.addEventListener('click', toggleOpen);
        toggle.addEventListener('keydown', function (e) {
            if (e.key === 'Enter' || e.key === ' ') {
                e.preventDefault();
                toggleOpen();
            }
        });
        chips.addEventListener('click', toggleOpen);

        menu.classList.add('czsky-filter-menu');
        setOpen(isOpenStored() || !!menu.querySelector('.red.pointing.label'));
    }

    const title = document.currentScript.getAttribute('data-title');
    document.addEventListener('DOMContentLoaded', function () {
        document.querySelectorAll('form[name=search] > .ui.menu').forEach((menu) => setup(menu, title));
    });
})();
