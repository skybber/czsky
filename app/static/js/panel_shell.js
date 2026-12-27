(function () {
    // Map home page side of the panel, see panel_page.js for the pages inside it.
    // The address keeps the panel page in the "panel" parameter, so reload and bookmarks work.

    const HOME_URL = '/?embed=panel';

    // The address had a position when the page was opened (reload, bookmark): do not move the first view.
    const initialParams = new URLSearchParams(window.location.search);
    let keepView = initialParams.has('ra') || initialParams.has('az');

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

        // page: { path, title, isForm, isWide, mapContext }
        onPanelLoad: function (page) {
            const params = new URLSearchParams(window.location.search);
            if (page.path === '/') {
                params.delete('panel');
            } else {
                params.set('panel', page.path);
            }
            const qs = params.toString();
            history.replaceState(null, '', window.location.pathname + (qs ? '?' + qs : '') + window.location.hash);
            if (page.title) {
                document.title = page.title;
            }
            FullscreenShell.notifyUrl();

            const scene = window.skyScene;
            if (!scene) {
                return;
            }
            scene.setPanelAutoWide(page.isWide);
            // A form belongs to what was open before it, keep that on the map.
            if (!page.isForm) {
                scene.setSceneContext(page.mapContext, !keepView && !scene.openedFromMap);
            }
            keepView = false;
            scene.openedFromMap = false;
        },

        centerObject: function () {
            return !!window.skyScene && window.skyScene.centerOnContextObject();
        },
    };
})();
