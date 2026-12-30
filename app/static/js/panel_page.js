(function () {
    // Runs in every page. Active in pages loaded in the side panel of the map home page
    // (see app/commons/panel_utils.py), where it hands over what concerns the whole window.

    const PANEL_EMBED = 'panel';
    // Two tables side by side, not usable in the panel.
    const FULL_PAGE_PATH = /^\/session-plan\/[^/]+\/schedule$/;

    // The panel gets wider for forms and for long texts with pictures.
    const TEXT_PAGE_PATH = /^\/constellation\/[^/]+/;
    const FORM_PATH = /^\/new-|\/(items-)?edit$/;

    const script = document.currentScript;
    // What the map shows for this page, see app/commons/panel_map_context.py
    const mapContext = JSON.parse(script.dataset.mapContext || 'null');

    function withoutEmbed(loc) {
        const params = new URLSearchParams(loc.search);
        params.delete('embed');
        const qs = params.toString();
        return loc.pathname + (qs ? '?' + qs : '') + (loc.hash || '');
    }

    function findShell() {
        try {
            return window !== top && window.frameElement && window.frameElement.id === 'fcIframe'
                ? (window.parent.PanelShell || null) : null;
        } catch (e) {
            return null;
        }
    }

    const isPanelUrl = new URLSearchParams(window.location.search).get('embed') === PANEL_EMBED;

    if (window === top) {
        // Panel link opened in a new tab: show it next to the map again.
        if (isPanelUrl) {
            window.location.replace('/?panel=' + encodeURIComponent(withoutEmbed(window.location)));
        }
        return;
    }

    // The page is put together by scripts and its icons are a font. Show it when it is finished,
    // not step by step; MAX_* are for slow connections and broken pages.
    const MAX_FONT_WAIT_MS = 1000;
    const MAX_HIDDEN_MS = 4000;

    function revealWhenReady(onReady) {
        const root = document.documentElement;
        let isDone = false;
        const reveal = function () {
            if (isDone) return;
            isDone = true;
            root.classList.remove('panel-loading');
            onReady();
        };
        root.classList.add('panel-loading');
        setTimeout(reveal, MAX_HIDDEN_MS);
        document.addEventListener('DOMContentLoaded', function () {
            const fonts = document.fonts
                ? Promise.all(['Icons', 'brand-icons', 'Inter'].map((name) => document.fonts.load('1em ' + name))).catch(() => null)
                : Promise.resolve();
            const timeout = new Promise((resolve) => setTimeout(resolve, MAX_FONT_WAIT_MS));
            Promise.race([fonts, timeout]).then(() => setTimeout(reveal, 0));
        });
    }

    const isPanelFrame = !!window.frameElement && window.frameElement.id === 'fcIframe';
    const shell = findShell();
    if (isPanelFrame) {
        revealWhenReady(() => shell && shell.setLoading(false));
    }
    if (!shell) {
        return;
    }
    window.addEventListener('beforeunload', () => shell.setLoading(true));

    if (FULL_PAGE_PATH.test(window.location.pathname)) {
        const navigation = window.parent.performance.getEntriesByType('navigation')[0];
        if (navigation && navigation.type === 'back_forward') {
            // Returned from the full page, do not open it again.
            window.location.replace('/?embed=' + PANEL_EMBED);
        } else {
            window.parent.location.href = withoutEmbed(window.location);
        }
        return;
    }

    shell.onPanelLoad({
        path: withoutEmbed(window.location),
        title: document.title,
        isForm: FORM_PATH.test(window.location.pathname),
        isWide: FORM_PATH.test(window.location.pathname) || TEXT_PAGE_PATH.test(window.location.pathname),
        mapContext: mapContext,
    });

    // Button centering the map on the object of the page.
    function addPinButton() {
        const title = document.querySelector('.ui.breadcrumb .active.section:last-of-type');
        if (!title || document.getElementById('bpin')) {
            return;
        }
        $('<a id="bpin" style="cursor: pointer; margin-left: 0.5em;" data-variation="mini" data-inverted="" data-position="bottom left"><i class="crosshairs link icon"></i></a>')
            .attr('data-tooltip', script.dataset.pinTitle)
            .on('click', () => shell.centerObject())
            .insertAfter(title);
    }

    document.addEventListener('DOMContentLoaded', function () {
        // The narrow panel gets the phone layout; what depends on the window size is corrected here.
        if (window.parent.innerWidth >= 768) {
            $('.panel-wide-window').removeClass('mobile tablet computer only hidden');
            $('.panel-small-window').hide();
        }
        if (mapContext && mapContext.isObject) {
            addPinButton();
        }
    });

    // Capturing, so that the row's own onclick does not load the page into the panel first.
    document.addEventListener('click', function (e) {
        const row = e.target.closest && e.target.closest('[data-full-page-url]');
        if (row && e.button === 0) {
            e.preventDefault();
            e.stopPropagation();
            window.parent.location.href = withoutEmbed(new URL(row.dataset.fullPageUrl, window.location.href));
        }
    }, true);

    document.addEventListener('click', function (e) {
        if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) {
            return;
        }
        const link = e.target.closest && e.target.closest('a[href]');
        if (!link || (link.target && link.target !== '_self') || link.hasAttribute('download')) {
            return;
        }
        const url = new URL(link.href, window.location.href);
        if (url.protocol !== 'http:' && url.protocol !== 'https:') {
            return;
        }
        if (url.origin !== window.location.origin) {
            // Other sites usually refuse to be framed.
            e.preventDefault();
            window.open(url.href, '_blank', 'noopener');
            return;
        }
        if (/^\/theme_/.test(url.pathname)) {
            // The map has to change its theme as well.
            e.preventDefault();
            fetch(url.href, { credentials: 'same-origin' }).finally(function () {
                window.parent.location.reload();
            });
            return;
        }
        if (FULL_PAGE_PATH.test(url.pathname)) {
            e.preventDefault();
            window.parent.location.href = withoutEmbed(url);
            return;
        }
        if (/^\/account\/(login|logout|register)$/.test(url.pathname)) {
            e.preventDefault();
            window.parent.location.href = url.href;
            return;
        }
        if (/\/chart$/.test(url.pathname) && url.pathname !== '/chart') {
            // Map of a list or an object, it has its own page with a map.
            e.preventDefault();
            url.searchParams.delete('embed');
            url.searchParams.set('splitview', 'true');
            window.parent.location.href = url.href;
        }
    });

    // Submitting a GET form drops the query of its action.
    function keepEmbed(form) {
        if (form.method === 'get' && !form.elements.embed) {
            $('<input type="hidden" name="embed">').val(PANEL_EMBED).appendTo(form);
        }
    }

    // form.submit() called by the filters does not fire the submit event, so do not wait for it.
    document.addEventListener('DOMContentLoaded', () => Array.from(document.forms).forEach(keepEmbed));
    // Forms added later
    document.addEventListener('submit', (e) => keepEmbed(e.target), true);
})();
