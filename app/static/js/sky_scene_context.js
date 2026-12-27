(function () {
    const U = window.SkySceneUtils;

    // Scene context: a list or an object shown by the map instead of its own scene, switched at
    // runtime by the page in the side panel (see app/commons/panel_map_context.py). Contexts differ
    // in the path and a few parameters of the scene URL, the chart parameters stay.

    // Part of the field from its center in which an object counts as visible.
    const VISIBLE_FIELD_PART = 0.4;
    const MAX_FAILURES = 2;

    function parse(url) {
        return new URL(url, window.location.origin);
    }

    SkyScene.prototype._withSceneContext = function (url) {
        if (this.sceneContext === undefined || !url) return url;
        const result = parse(url);
        if (!this.baseScenePath) {
            this.baseScenePath = result.pathname;
        }
        (this.sceneContextKeys || []).forEach((key) => result.searchParams.delete(key));
        this.sceneContextKeys = [];
        result.pathname = this.baseScenePath;
        if (this.sceneContext) {
            const target = parse(this.sceneContext.scene);
            result.pathname = target.pathname;
            target.searchParams.forEach((value, key) => {
                result.searchParams.set(key, value);
                this.sceneContextKeys.push(key);
            });
        }
        return result.pathname + result.search + result.hash;
    };

    SkyScene.prototype.contextPdfUrl = function (url) {
        if (!this.sceneContext || !this.sceneContext.pdf || !url) return url;
        const result = parse(url);
        result.pathname = this.sceneContext.pdf;
        parse(this.sceneContext.scene).searchParams.forEach((value, key) => result.searchParams.set(key, value));
        return result.pathname + result.search;
    };

    // focus: move the view to the context's object unless it is already visible.
    SkyScene.prototype.setSceneContext = function (context, focus) {
        context = context || null;
        const previousUrl = this.sceneUrl;
        const previousObject = JSON.stringify(this.sceneContext && this.sceneContext.object || null);
        this.sceneContext = context;
        this.sceneContextFailures = 0;
        this.sceneUrl = this._withSceneContext(this.sceneUrl);

        if (this.baseSearchUrl === undefined) {
            this.baseSearchUrl = this.searchUrl;
        }
        this.searchUrl = this.baseSearchUrl + (context && context.search ? '&' + context.search : '');

        this.pinnedHighlight = context && context.object
            ? this._buildPinnedHighlight(context.object.label, context.object) : null;
        this.contextFocusPending = !!(focus && context && context.isObject);
        this.contextTarget = null;
        this.hasObject = false;
        if (context && context.object) {
            this._setContextTarget(context.object);
        }
        if (this.sceneUrl !== previousUrl || previousObject !== JSON.stringify(context && context.object || null)) {
            this.forceReloadImage();
        }
    };

    SkyScene.prototype._setContextTarget = function (target) {
        this.contextTarget = { ra: target.ra, dec: target.dec };
        this.obj_ra = target.ra;
        this.obj_dec = target.dec;
        this.hasObject = true;
        if (this.contextFocusPending) {
            this.contextFocusPending = false;
            if (!this._isTargetVisible(target)) {
                this._centerOnTarget(this.contextTarget, false);
            }
        }
    };

    SkyScene.prototype._isTargetVisible = function (target) {
        const center = this._viewCenterToEquatorial(this.viewCenter.phi, this.viewCenter.theta);
        if (!center) return true;
        const cos = Math.sin(center.dec) * Math.sin(target.dec)
            + Math.cos(center.dec) * Math.cos(target.dec) * Math.cos(center.ra - target.ra);
        const distance = Math.acos(U.clamp(cos, -1, 1)) * 180 / Math.PI;
        return distance < this.fieldSizes[this.fldSizeIndex] * VISIBLE_FIELD_PART;
    };

    // Called with every loaded scene before it is drawn.
    SkyScene.prototype._applySceneContext = function (scene) {
        const context = this.sceneContext;
        if (!context) return;
        this.sceneContextFailures = 0;
        const objects = scene.objects || (scene.objects = {});
        const highlights = Array.isArray(objects.highlights) ? objects.highlights : [];
        if (!context.isObject) {
            // Nothing is selected in the list, drop the leading cross which marks its first object by default.
            const normalizedId = (hl) => String(hl && hl.id).replace(/ /g, '');
            const isMarkedTwice = highlights.length > 1 && !('dashed' in highlights[0])
                && highlights.slice(1).some((hl) => normalizedId(hl) === normalizedId(highlights[0]));
            objects.highlights = isMarkedTwice ? highlights.slice(1) : highlights;
        } else if (!context.object) {
            const position = scene.meta && scene.meta.object_context;
            const target = position && Number.isFinite(position.ra) && Number.isFinite(position.dec)
                ? position : highlights.find((hl) => hl && hl.shape === 'cross');
            if (target) {
                this._setContextTarget(target);
            }
        }
    };

    // A context which cannot be loaded (deleted or foreign list) must not disable the map.
    SkyScene.prototype._handleSceneContextFailure = function () {
        if (!this.sceneContext) return;
        this.sceneContextFailures += 1;
        if (this.sceneContextFailures >= MAX_FAILURES) {
            this.setSceneContext(this.sceneContext.fallback, false);
        }
    };

    SkyScene.prototype.centerOnContextObject = function () {
        if (!this.contextTarget) return false;
        this._centerOnTarget(this.contextTarget, true);
        return true;
    };
})();
