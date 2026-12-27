(function () {
    // Map home page side of the panel, see panel_page.js for the pages inside it.
    // The address keeps the panel page in the "panel" parameter, so reload and bookmarks work.

    const HOME_URL = '/?embed=panel';

    function panelFrame() {
        return document.getElementById('fcIframe');
    }

    function open(url) {
        const scene = window.skyScene;
        const frame = panelFrame();
        if (!frame) {
            return false;
        }
        frame.contentWindow.location.href = url;
        if (scene && !scene.isInSplitView()) {
            scene.toggleSplitView();
        }
        return true;
    }

    window.PanelShell = {
        open: open,

        openHome: function () {
            return open(HOME_URL);
        },

        openWithoutMap: function () {
            const path = new URLSearchParams(window.location.search).get('panel');
            const isLocal = path && /^\/[^\/\\]/.test(path);
            window.location.replace(isLocal ? path : '/?menu=true');
        },

        onPanelLoad: function (path, title, needsWidePanel) {
            const params = new URLSearchParams(window.location.search);
            if (path === '/') {
                params.delete('panel');
            } else {
                params.set('panel', path);
            }
            const qs = params.toString();
            history.replaceState(null, '', window.location.pathname + (qs ? '?' + qs : '') + window.location.hash);
            if (title) {
                document.title = title;
            }
            FullscreenShell.notifyUrl();
            if (window.skyScene) {
                window.skyScene.setPanelAutoWide(needsWidePanel);
            }
        },

        pinObject: function (label, ra, dec) {
            const scene = window.skyScene;
            if (!scene) {
                return;
            }
            scene.panelObject = { id: label, target: { ra: ra, dec: dec } };
            scene.centerOnPanelObject(null);
        },
    };
})();
