(function () {
    // Map home page side of the panel, see panel_page.js for the pages inside it.
    // The address keeps the panel page in the "panel" parameter, so reload and bookmarks work.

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

    // A download announces leaving the page as well, but nothing is loaded into the panel then.
    const MAX_LOADING_MS = 8000;
    let loadingTimer = null;

    window.PanelShell = {
        open: open,

        // Progress stripe at the top of the panel; the pages show themselves when they are finished.
        setLoading: function (isLoading) {
            const frame = panelFrame();
            let stripe = document.getElementById('panel-loading-stripe');
            clearTimeout(loadingTimer);
            if (!isLoading || !frame) {
                if (stripe) stripe.style.display = 'none';
                return;
            }
            if (!stripe) {
                stripe = document.createElement('div');
                stripe.id = 'panel-loading-stripe';
                frame.parentNode.appendChild(stripe);
            }
            stripe.style.width = frame.offsetWidth + 'px';
            stripe.style.display = 'block';
            loadingTimer = setTimeout(() => window.PanelShell.setLoading(false), MAX_LOADING_MS);
        },

        openWithoutMap: function () {
            const params = new URLSearchParams(window.location.search);
            const path = params.get('panel');
            if (!path || !/^\/[^\/\\]/.test(path)) {
                window.location.replace('/?menu=true');
                return;
            }
            const url = new URL(path, window.location.origin);
            SkySceneUtils.PANEL_LIST_PARAMS.forEach((key) => {
                if (params.has(key) && !url.searchParams.has(key)) {
                    url.searchParams.set(key, params.get(key));
                }
            });
            // Not back to the map, see _redirect_to_map_home()
            url.searchParams.set('nomap', 'true');
            window.location.replace(url.pathname + url.search);
        },

        // page: { path, title, isForm, isWide, mapContext }
        onPanelLoad: function (page) {
            const params = new URLSearchParams(window.location.search);
            SkySceneUtils.PANEL_LIST_PARAMS.forEach((key) => params.delete(key));
            if (page.path === '/') {
                params.delete('panel');
            } else {
                params.set('panel', page.path);
            }
            history.replaceState(null, '', window.location.pathname
                + SkySceneUtils.pageQueryString(params) + window.location.hash);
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
                scene.setSceneContext(page.mapContext, !keepView && !scene.openedFromMap,
                    scene.openedFromMap ? scene.panelObject : null);
            }
            keepView = false;
            scene.openedFromMap = false;
        },

        centerObject: function () {
            return !!window.skyScene && window.skyScene.centerOnContextObject();
        },
    };
})();
