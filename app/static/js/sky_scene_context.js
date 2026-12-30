(function () {
    // Scene context: a list or an object shown by the map instead of its own scene, switched at
    // runtime by the page in the side panel (see app/commons/panel_map_context.py). Contexts differ
    // in the path and a few parameters of the scene URL, the chart parameters stay.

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

    // Interval of the trajectory of a comet or a minor planet. The server sends the default one, the
    // one set by the user is kept for the object, so that its tabs and a page reload do not lose it.
    const INTERVAL_KEY = 'trajectoryInterval';

    function toIsoDate(date) {
        const pad = (n) => String(n).padStart(2, '0');
        return date.getFullYear() + '-' + pad(date.getMonth() + 1) + '-' + pad(date.getDate());
    }

    function fromIsoDate(text) {
        const parts = String(text).split('-').map(Number);
        return new Date(parts[0], parts[1] - 1, parts[2]);
    }

    function withInterval(context, from, to) {
        const url = parse(context.scene);
        url.searchParams.set('traj_from', from);
        url.searchParams.set('traj_to', to);
        return Object.assign({}, context, { scene: url.pathname + url.search });
    }

    SkyScene.prototype._withStoredInterval = function (context) {
        if (!context || !parse(context.scene).searchParams.has('traj_from')) return context;
        let stored = null;
        try {
            stored = JSON.parse(sessionStorage.getItem(INTERVAL_KEY));
        } catch (e) {
            // Storage not available, use the default interval
        }
        return stored && stored.path === parse(context.scene).pathname
            ? withInterval(context, stored.from, stored.to) : context;
    };

    // Dates { from, to }, null if the context has no trajectory.
    SkyScene.prototype.getTrajectoryInterval = function () {
        const params = this.sceneContext ? parse(this.sceneContext.scene).searchParams : null;
        if (!params || !params.has('traj_from') || !params.has('traj_to')) return null;
        return { from: fromIsoDate(params.get('traj_from')), to: fromIsoDate(params.get('traj_to')) };
    };

    SkyScene.prototype.setTrajectoryInterval = function (from, to) {
        if (!this.getTrajectoryInterval()) return;
        const context = withInterval(this.sceneContext, toIsoDate(from), toIsoDate(to));
        if (context.scene === this.sceneContext.scene) return;
        try {
            sessionStorage.setItem(INTERVAL_KEY, JSON.stringify({
                path: parse(context.scene).pathname, from: toIsoDate(from), to: toIsoDate(to),
            }));
        } catch (e) {
            // Storage not available, the interval is kept until the panel changes
        }
        this.sceneContext = context;
        this.sceneUrl = this._withSceneContext(this.sceneUrl);
        this.forceReloadImage();
    };

    SkyScene.prototype.onTrajectoryInterval = function (callback) {
        this.onTrajectoryIntervalCallback = callback;
        callback(this.getTrajectoryInterval());
    };

    // Identifies what the context shows; tabs of one object share it.
    function contextKey(context) {
        return context ? parse(context.scene).pathname + '|' + JSON.stringify(context.object || null) : '';
    }

    function hasTrajectory(context) {
        return !!context && parse(context.scene).searchParams.has('traj_from');
    }

    // An object picked on the map with a trajectory of a comet or a minor planet is only marked, the
    // trajectory stays. So it does while the panel shows the tabs of that object.
    // picked: { id, target } of the object clicked on the map, null if the page was opened in the panel.
    SkyScene.prototype._keepTrajectory = function (context, picked) {
        const previous = this.pickedOverTrajectory;
        this.pickedOverTrajectory = null;
        if (!hasTrajectory(this.sceneContext) || !context || !context.isObject || hasTrajectory(context)) return false;
        const key = contextKey(context);
        // The map does not know the position of all objects (large nebulae), the page of some (planets)
        const target = picked ? (context.object || context.position || picked.target) : null;
        if (target) {
            this.pickedOverTrajectory = { key: key };
        } else if (previous && previous.key === key) {
            this.pickedOverTrajectory = previous;
            return true;
        }
        if (!this.pickedOverTrajectory) return false;
        this.pinnedHighlight = this._buildPinnedHighlight(picked.id, target);
        this.contextFocusPending = false;
        this._setContextTarget(target);
        this.forceReloadImage();
        return true;
    };

    // focus: center the view on the context's object, unless the object is already the shown one.
    SkyScene.prototype.setSceneContext = function (context, focus, picked) {
        context = this._withStoredInterval(context || null);
        const wasPicked = !!this.pickedOverTrajectory;
        if (this._keepTrajectory(context, picked)) return;
        const previousUrl = this.sceneUrl;
        const isChanged = contextKey(context) !== contextKey(this.sceneContext);
        this.sceneContext = context;
        this.sceneContextFailures = 0;
        this.sceneUrl = this._withSceneContext(this.sceneUrl);

        if (this.baseSearchUrl === undefined) {
            this.baseSearchUrl = this.searchUrl;
        }
        this.searchUrl = this.baseSearchUrl + (context && context.search ? '&' + context.search : '');

        this.pinnedHighlight = context && context.object
            ? this._buildPinnedHighlight(context.object.label, context.object) : null;
        this.contextFocusPending = !!(focus && isChanged && context && context.isObject);
        this.listFocusPending = !!(focus && isChanged && context && !context.isObject);
        this.contextTarget = null;
        this.hasObject = false;
        // Centering loads the scene as well
        if (this.onTrajectoryIntervalCallback) {
            this.onTrajectoryIntervalCallback(this.getTrajectoryInterval());
        }
        const isCentered = !!(context && context.object) && this._setContextTarget(context.object);
        if (!isCentered && (isChanged || wasPicked || this.sceneUrl !== previousUrl)) {
            this.forceReloadImage();
        }
    };

    // Returns true if the view was centered on the target.
    SkyScene.prototype._setContextTarget = function (target) {
        this.contextTarget = { ra: target.ra, dec: target.dec };
        this.obj_ra = target.ra;
        this.obj_dec = target.dec;
        this.hasObject = true;
        if (!this.contextFocusPending) return false;
        this.contextFocusPending = false;
        this._centerOnTarget(this.contextTarget, true);
        return true;
    };

    // Part of the field from its center in which an object counts as visible
    const VISIBLE_FIELD_PART = 0.4;

    function toVector(pos) {
        return [Math.cos(pos.dec) * Math.cos(pos.ra), Math.cos(pos.dec) * Math.sin(pos.ra), Math.sin(pos.dec)];
    }

    function angularDistanceDeg(a, b) {
        const u = toVector(a);
        const v = toVector(b);
        const cos = u[0] * v[0] + u[1] * v[1] + u[2] * v[2];
        return Math.acos(Math.max(-1, Math.min(1, cos))) * 180 / Math.PI;
    }

    // A short list (session plan, wishlist) can have all its objects outside of the view, it would look
    // as if the map did not show it. Move to their middle then, otherwise the view stays.
    SkyScene.prototype._focusList = function (highlights) {
        if (!this.listFocusPending) return;
        this.listFocusPending = false;
        const items = highlights.filter((hl) => hl && Number.isFinite(hl.ra) && Number.isFinite(hl.dec));
        const center = this._viewCenterToEquatorial(this.viewCenter.phi, this.viewCenter.theta);
        if (!items.length || !center) return;
        const radius = this.fieldSizes[this.fldSizeIndex] * VISIBLE_FIELD_PART;
        const isAnyVisible = (from) => items.some((item) => angularDistanceDeg(from, item) < radius);
        if (isAnyVisible(center)) return;

        const sum = items.map(toVector).reduce((a, b) => [a[0] + b[0], a[1] + b[1], a[2] + b[2]]);
        const middle = {
            ra: (Math.atan2(sum[1], sum[0]) + 2 * Math.PI) % (2 * Math.PI),
            dec: Math.atan2(sum[2], Math.hypot(sum[0], sum[1])),
        };
        const nearest = items.reduce((best, item) =>
            (angularDistanceDeg(center, item) < angularDistanceDeg(center, best) ? item : best));
        // The middle of objects scattered over the sky can be empty
        const target = isAnyVisible(middle) ? middle : { ra: nearest.ra, dec: nearest.dec };
        this._centerOnTarget(target, false);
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
            this._focusList(objects.highlights);
        } else if (this.pickedOverTrajectory) {
            // The green cross belongs to the picked object, the comet gets the one of list objects.
            objects.highlights = highlights.map((hl) => (hl && hl.shape === 'cross' && !('dashed' in hl)
                ? Object.assign({}, hl, {
                    dashed: false,
                    size: 0.75,
                    line_width: 0.3,
                    show_label: true,
                    color: this.theme === 'night' ? [0.8, 0.12, 0.04]
                        : (this.theme === 'light' ? [0.1, 0.2, 0.4] : [0.3, 0.7, 1.0]),
                }) : hl));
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

    SkyScene.prototype._isCenteredOnContextObject = function () {
        const target = this.contextTarget;
        const lock = this.zoomLockTarget;
        return !!target && !!lock && lock.ra === target.ra && lock.dec === target.dec
            && this._isViewCenteredOnLockTarget();
    };

    SkyScene.prototype.centerOnContextObject = function () {
        if (!this.contextTarget) return false;
        this._centerOnTarget(this.contextTarget, true);
        return true;
    };
})();
