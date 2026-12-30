(function () {
    // Graph of the orbits of the moons in time and the view of the planet at the chosen time.
    // Data come from app/commons/planet_moon_events.py: positions in equatorial radii of the planet,
    // x to the west (right), y to the north; times in minutes from data.start.

    const script = document.currentScript;
    const data = JSON.parse(document.getElementById('pm-data').textContent);
    const lang = (script.dataset.lang || 'en').replace('_', '-');

    const THEMES = {
        dark: {
            moons: ['#338ced', '#e76624', '#00a888', '#d28e05', '#e24d8b'],
            surface: '#191919', night: '#2c3345', disk: '#8d8069', shadow: '#000000',
            grid: '#3a3a3a', ink: '#efefef', muted: '#9c9c9c', sky: '#0b0d12', planet: ['#d9c7a3', '#a98a66'],
        },
        light: {
            moons: ['#257de0', '#f47230', '#00b894', '#f2a600', '#ee7fac'],
            surface: '#ffffff', night: '#dfe5f2', disk: '#d9ccb2', shadow: '#000000',
            grid: '#dddddd', ink: '#1c1c1c', muted: '#666666', sky: '#0b0d12', planet: ['#d9c7a3', '#a98a66'],
        },
        // Red only, the moons differ in the dash pattern as well.
        night: {
            moons: ['#ff6a6a', '#c04040', '#ff9a9a', '#a03030', '#e05050'],
            surface: '#140808', night: '#351414', disk: '#6b3030', shadow: '#000000',
            grid: '#3a1c1c', ink: '#dc9c9c', muted: '#a06464', sky: '#0a0303', planet: ['#a04a4a', '#6e2e2e'],
        },
    };
    const NIGHT_DASHES = [[], [7, 3], [2, 2], [10, 3, 2, 3], [4, 4]];
    const isNightTheme = script.dataset.theme === 'night';
    const theme = THEMES[script.dataset.theme] || THEMES.dark;
    const SKY_INK = isNightTheme ? '#dc9c9c' : '#dddddd';

    // Outer and inner radii of the rings A and B of Saturn (C is too faint), the same as on the map
    const RINGS = data.planet === 'saturn' ? [[2.28, 2.04], [1.95, 1.53]] : null;
    const LIMB_DARKENING = 0.4;
    const AXIS_WIDTH = 54;
    const TOP = 22;
    const PLAY_MINUTES_PER_SECOND = 60;

    const graph = document.getElementById('pm-graph');
    const planetCanvas = document.getElementById('pm-planet');
    const systemCanvas = document.getElementById('pm-system');
    const slider = document.getElementById('pm-slider');
    const tip = document.getElementById('pm-tip');

    const pxPerHour = data.minutes <= 1440 ? 20 : data.minutes <= 3 * 1440 ? 8 : data.minutes <= 7 * 1440 ? 4 : 2.4;
    const graphHeight = Math.round(data.minutes / 60 * pxPerHour);
    const extent = Math.max(...data.moons.map((moon) => Math.max(...moon.x.map(Math.abs)))) * 1.04;

    // Orbits and rings inclined to the line of sight need a higher view of the whole system.
    const SYSTEM_MIN_HEIGHT = 70;
    const SYSTEM_MAX_HEIGHT = 230;
    const extentY = Math.max(RINGS ? RINGS[0][0] * Math.abs(Math.sin(data.tilt)) : 0,
        ...data.moons.map((moon) => Math.max(...moon.y.map(Math.abs)))) * 1.1 + 0.3;

    let current = 0;
    let isPlaying = false;

    const toDate = (minutes) => new Date(data.start + minutes * 60000);
    const formatter = (options) => {
        const format = new Intl.DateTimeFormat(lang, options);
        return (minutes) => format.format(toDate(minutes));
    };
    const formatDay = formatter({ day: 'numeric', month: 'numeric' });
    const formatFull = formatter({
        weekday: 'short', day: 'numeric', month: 'numeric', year: 'numeric', hour: '2-digit', minute: '2-digit',
    });
    const formatShort = formatter({ weekday: 'short', day: 'numeric', month: 'numeric', hour: '2-digit', minute: '2-digit' });

    function interpolate(values, position) {
        const index = Math.max(0, Math.min(values.length - 2, Math.floor(position)));
        return values[index] + (values[index + 1] - values[index]) * (position - index);
    }

    const startOf = (event) => (event.start === null ? 0 : event.start);
    const endOf = (event) => (event.end === null ? data.minutes : event.end);

    function findEvent(moonIndex, types, minutes) {
        return data.events.find((event) => event.moon === moonIndex && types.includes(event.type)
            && startOf(event) <= minutes && minutes <= endOf(event));
    }

    function getMoonState(index, minutes) {
        const moon = data.moons[index];
        const shadowEvent = findEvent(index, ['shadow'], minutes);
        let shadow = null;
        if (shadowEvent) {
            const length = endOf(shadowEvent) - startOf(shadowEvent);
            const position = length ? (minutes - startOf(shadowEvent)) / length * (shadowEvent.track[0].length - 1) : 0;
            shadow = shadowEvent.track.map((values) => interpolate(values, position));
        }
        return {
            x: interpolate(moon.x, minutes / data.step),
            y: interpolate(moon.y, minutes / data.step),
            isHidden: !!findEvent(index, ['occultation', 'eclipse'], minutes),
            shadow: shadow,
        };
    }

    function prepareCanvas(canvas, height) {
        const width = canvas.clientWidth;
        const ratio = window.devicePixelRatio || 1;
        canvas.style.height = height + 'px';
        canvas.width = Math.round(width * ratio);
        canvas.height = Math.round(height * ratio);
        const ctx = canvas.getContext('2d');
        ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
        ctx.font = '12px Inter, sans-serif';
        return { ctx, width, height };
    }

    // Graph

    const graphY = (minutes) => TOP + minutes / 60 * pxPerHour;
    const graphX = (x, width) => AXIS_WIDTH + (width - AXIS_WIDTH) * (0.5 + x / (2 * extent));
    let graphImage = null;  // the graph without the line of the chosen time

    function getLocalTicks(stepHours) {
        const ticks = [];
        const day = toDate(0);
        day.setHours(0, 0, 0, 0);
        for (; day.getTime() <= data.start + data.minutes * 60000; day.setDate(day.getDate() + 1)) {
            for (let hour = 0; hour < 24; hour += stepHours) {
                const tick = new Date(day);
                tick.setHours(hour);
                const minutes = (tick.getTime() - data.start) / 60000;
                if (minutes >= 0 && minutes <= data.minutes) {
                    ticks.push({ minutes, hour });
                }
            }
        }
        return ticks;
    }

    function strokeMoon(ctx, moon, color, dash, width, from, to, lineWidth) {
        const step = data.step / 2;
        ctx.beginPath();
        for (let minutes = from; ; minutes = Math.min(to, minutes + step)) {
            const x = graphX(interpolate(moon.x, minutes / data.step), width);
            if (minutes === from) ctx.moveTo(x, graphY(minutes));
            else ctx.lineTo(x, graphY(minutes));
            if (minutes >= to) break;
        }
        ctx.strokeStyle = color;
        ctx.lineWidth = lineWidth;
        ctx.setLineDash(dash);
        ctx.stroke();
        ctx.setLineDash([]);
    }

    function drawGraph() {
        const { ctx, width, height } = prepareCanvas(graph, graphHeight + TOP + 8);
        ctx.fillStyle = theme.surface;
        ctx.fillRect(0, 0, width, height);
        ctx.fillStyle = theme.night;
        data.nights.forEach(([from, to]) => ctx.fillRect(AXIS_WIDTH, graphY(from), width - AXIS_WIDTH, graphY(to) - graphY(from)));

        ctx.textBaseline = 'middle';
        ctx.textAlign = 'right';
        const stepHours = pxPerHour >= 20 ? 2 : pxPerHour >= 8 ? 6 : 12;
        getLocalTicks(stepHours).forEach(({ minutes, hour }) => {
            const y = Math.round(graphY(minutes)) + 0.5;
            ctx.strokeStyle = theme.grid;
            ctx.lineWidth = hour === 0 ? 1.5 : 0.5;
            ctx.beginPath();
            ctx.moveTo(AXIS_WIDTH, y);
            ctx.lineTo(width, y);
            ctx.stroke();
            ctx.fillStyle = hour === 0 ? theme.ink : theme.muted;
            ctx.fillText(hour === 0 ? formatDay(minutes) : hour + ':00', AXIS_WIDTH - 6, y);
        });

        ctx.fillStyle = theme.disk;
        ctx.fillRect(graphX(-1, width), TOP, graphX(1, width) - graphX(-1, width), graphHeight);

        data.moons.forEach((moon, index) => {
            const color = theme.moons[index];
            const dash = isNightTheme ? NIGHT_DASHES[index] : [];
            const hidden = data.events
                .filter((event) => event.moon === index && (event.type === 'occultation' || event.type === 'eclipse'))
                .map((event) => [startOf(event), endOf(event)])
                .sort((a, b) => a[0] - b[0]);
            let from = 0;
            hidden.concat([[data.minutes, data.minutes]]).forEach(([hideFrom, hideTo]) => {
                if (hideFrom > from) {
                    strokeMoon(ctx, moon, color, dash, width, from, hideFrom, 2);
                }
                from = Math.max(from, hideTo);
            });
        });
        data.events.forEach((event) => {
            if (event.type === 'transit') {
                strokeMoon(ctx, data.moons[event.moon], theme.surface, [], width, startOf(event), endOf(event), 6);
                strokeMoon(ctx, data.moons[event.moon], theme.moons[event.moon], [], width, startOf(event), endOf(event), 4);
            }
        });
        data.events.filter((event) => event.type === 'shadow').forEach((event) => {
            const count = event.track[0].length - 1;
            ctx.beginPath();
            event.track[0].forEach((x, i) => ctx.lineTo(graphX(x, width),
                graphY(startOf(event) + (endOf(event) - startOf(event)) * i / count)));
            ctx.strokeStyle = theme.shadow;
            ctx.lineWidth = 3;
            ctx.stroke();
        });

        ctx.fillStyle = theme.ink;
        ctx.textAlign = 'left';
        ctx.fillText(script.dataset.east, AXIS_WIDTH + 4, TOP / 2);
        ctx.textAlign = 'right';
        ctx.fillText(script.dataset.west, width - 4, TOP / 2);

        const now = (Date.now() - data.start) / 60000;
        if (now >= 0 && now <= data.minutes) {
            ctx.strokeStyle = theme.muted;
            ctx.lineWidth = 1;
            ctx.setLineDash([4, 4]);
            ctx.beginPath();
            ctx.moveTo(AXIS_WIDTH, graphY(now));
            ctx.lineTo(width, graphY(now));
            ctx.stroke();
            ctx.setLineDash([]);
            ctx.fillStyle = theme.ink;
            ctx.fillText(script.dataset.now, width - 4, graphY(now) + (graphY(now) < height - 20 ? 9 : -9));
        }
        graphImage = document.createElement('canvas');
        graphImage.width = graph.width;
        graphImage.height = graph.height;
        if (graph.width) graphImage.getContext('2d').drawImage(graph, 0, 0);
    }

    function drawGraphCursor() {
        if (!graph.width) return;
        const ctx = graph.getContext('2d');
        ctx.save();
        ctx.setTransform(1, 0, 0, 1, 0, 0);
        ctx.drawImage(graphImage, 0, 0);
        ctx.restore();
        const width = graph.clientWidth;
        ctx.strokeStyle = theme.ink;
        ctx.lineWidth = 1.5;
        ctx.beginPath();
        ctx.moveTo(AXIS_WIDTH, graphY(current));
        ctx.lineTo(width, graphY(current));
        ctx.stroke();
        data.moons.forEach((moon, index) => {
            const state = getMoonState(index, current);
            if (state.isHidden) return;
            ctx.beginPath();
            ctx.arc(graphX(state.x, width), graphY(current), 4.5, 0, 2 * Math.PI);
            ctx.fillStyle = theme.moons[index];
            ctx.fill();
            ctx.strokeStyle = theme.surface;
            ctx.lineWidth = 2;
            ctx.stroke();
        });
    }

    // Globe of the planet

    let texture = null;  // pixels of the map of the surface, the image of the planet used by the sky map
    let globe = null;

    function loadTexture() {
        const image = new Image();
        image.onload = function () {
            const canvas = document.createElement('canvas');
            canvas.width = image.width;
            canvas.height = image.height;
            const ctx = canvas.getContext('2d');
            ctx.drawImage(image, 0, 0);
            texture = ctx.getImageData(0, 0, image.width, image.height);
            if (isNightTheme) {
                const pixels = texture.data;
                for (let i = 0; i < pixels.length; i += 4) {
                    const light = 0.3 * pixels[i] + 0.59 * pixels[i + 1] + 0.11 * pixels[i + 2];
                    pixels[i] = light;
                    pixels[i + 1] = pixels[i + 2] = 0.35 * light;
                }
            }
            setTime(current);
        };
        image.src = script.dataset.texture;
    }

    // Position in the texture and brightness of the pixels of the globe. The rotation only shifts the texture
    // horizontally, so this is computed once.
    function createGlobe(size) {
        const canvas = document.createElement('canvas');
        canvas.width = canvas.height = size;
        const ctx = canvas.getContext('2d');
        const columns = new Float32Array(size * size);
        const rows = new Float32Array(size * size);
        const lights = new Float32Array(size * size);
        const sinTilt = Math.sin(data.tilt);
        const cosTilt = Math.cos(data.tilt);
        for (let row = 0, i = 0; row < size; row++) {
            for (let column = 0; column < size; column++, i++) {
                let x = (column + 0.5) / size * 2 - 1;
                let y = 1 - (row + 0.5) / size * 2;
                const distance = Math.hypot(x, y);
                if (distance > 1) {  // the corners continue the limb, they are clipped
                    x /= distance;
                    y /= distance;
                }
                const z = Math.sqrt(Math.max(0, 1 - x * x - y * y));
                const latitude = Math.asin(Math.max(-1, Math.min(1, y * cosTilt + z * sinTilt)));
                const longitude = Math.atan2(x, z * cosTilt - y * sinTilt);
                columns[i] = (0.5 + longitude / (2 * Math.PI)) * texture.width;
                rows[i] = Math.max(0, Math.min(texture.height - 1.001, (0.5 - latitude / Math.PI) * texture.height - 0.5));
                lights[i] = 1 - LIMB_DARKENING * (1 - z);
            }
        }
        return { size, canvas, ctx, columns, rows, lights, image: ctx.createImageData(size, size), rotation: null };
    }

    function getGlobe() {
        const size = Math.round(planetCanvas.width / planetCanvas.clientWidth * 2 * planetRadius(planetCanvas));
        if (!globe || globe.size !== size) {
            globe = createGlobe(size);
        }
        const [first, last] = data.rotation;
        const rotation = first + (last - first) * current / data.minutes;
        if (globe.rotation === rotation) {
            return globe.canvas;
        }
        globe.rotation = rotation;
        const width = texture.width;
        const source = texture.data;
        const target = globe.image.data;
        const shift = rotation / (2 * Math.PI) * width;
        for (let i = 0; i < globe.columns.length; i++) {
            let column = (globe.columns[i] - shift - 0.5) % width;
            if (column < 0) column += width;
            const left = Math.floor(column) % width;
            const right = (left + 1) % width;
            const top = Math.floor(globe.rows[i]);
            const fx = column - Math.floor(column);
            const fy = globe.rows[i] - top;
            for (let channel = 0; channel < 3; channel++) {
                const at = (x, y) => source[(y * width + x) * 4 + channel];
                target[i * 4 + channel] = globe.lights[i] * (
                    (at(left, top) * (1 - fx) + at(right, top) * fx) * (1 - fy)
                    + (at(left, top + 1) * (1 - fx) + at(right, top + 1) * fx) * fy);
            }
            target[i * 4 + 3] = 255;
        }
        globe.ctx.putImageData(globe.image, 0, 0);
        return globe.canvas;
    }

    // View of the planet

    const PLANET_VIEW = { height: 230, halfWidth: 4, halfHeight: 1.5 };

    function planetRadius(canvas) {
        return Math.min(canvas.clientWidth / (2 * PLANET_VIEW.halfWidth), PLANET_VIEW.height / (2 * PLANET_VIEW.halfHeight));
    }

    function drawRings(ctx, cx, cy, radius, isFront) {
        const flattening = Math.sin(data.tilt);
        // The near half is on the south side when the north pole is turned to the Earth.
        const isSouthHalf = isFront === (flattening >= 0);
        const [from, to] = isSouthHalf ? [0, Math.PI] : [Math.PI, 2 * Math.PI];
        ctx.fillStyle = theme.planet[1];
        RINGS.forEach(([outer, inner]) => {
            ctx.beginPath();
            ctx.ellipse(cx, cy, outer * radius, outer * radius * Math.abs(flattening), 0, from, to);
            ctx.ellipse(cx, cy, inner * radius, inner * radius * Math.abs(flattening), 0, to, from, true);
            ctx.closePath();
            ctx.fill();
        });
    }

    function drawDisk(ctx, cx, cy, radius) {
        if (RINGS) drawRings(ctx, cx, cy, radius, false);
        ctx.save();
        ctx.beginPath();
        ctx.ellipse(cx, cy, radius, radius * data.polar, 0, 0, 2 * Math.PI);
        ctx.fillStyle = theme.planet[0];
        ctx.fill();
        if (texture) {
            ctx.clip();
            ctx.drawImage(getGlobe(), cx - radius, cy - radius * data.polar, 2 * radius, 2 * radius * data.polar);
        }
        ctx.restore();
        if (RINGS) drawRings(ctx, cx, cy, radius, true);
    }

    function drawView(canvas, height, getRadius, hasLabels) {
        const { ctx, width } = prepareCanvas(canvas, height);
        const radius = getRadius(canvas);
        const cx = width / 2;
        const cy = height / 2;
        ctx.fillStyle = theme.sky;
        ctx.fillRect(0, 0, width, height);
        const states = data.moons.map((moon, index) => getMoonState(index, current));
        drawDisk(ctx, cx, cy, radius);
        states.forEach((state) => {
            if (!state.shadow) return;
            ctx.beginPath();
            ctx.arc(cx + state.shadow[0] * radius, cy - state.shadow[1] * radius, hasLabels ? 4 : 1.5, 0, 2 * Math.PI);
            ctx.fillStyle = theme.shadow;
            ctx.fill();
        });
        states.forEach((state, index) => {
            const x = cx + state.x * radius;
            const y = cy - state.y * radius;
            if (state.isHidden || x < -10 || x > width + 10) return;
            ctx.beginPath();
            ctx.arc(x, y, hasLabels ? 4 : 3, 0, 2 * Math.PI);
            ctx.fillStyle = theme.moons[index];
            ctx.fill();
            ctx.strokeStyle = theme.sky;
            ctx.lineWidth = 1;
            ctx.stroke();
            if (hasLabels) {
                ctx.textAlign = x < 40 ? 'left' : x > width - 40 ? 'right' : 'center';
                const isAtTop = y < 24;
                const labelY = isAtTop ? y + 7 : y - 7;
                ctx.textBaseline = isAtTop ? 'top' : 'bottom';
                // The outline keeps the name readable over the disk.
                ctx.strokeStyle = theme.sky;
                ctx.lineWidth = 3;
                ctx.strokeText(data.moons[index].name, x, labelY);
                ctx.fillStyle = SKY_INK;
                ctx.fillText(data.moons[index].name, x, labelY);
            }
        });
        ctx.fillStyle = SKY_INK;
        ctx.textBaseline = 'top';
        ctx.textAlign = 'left';
        ctx.fillText(script.dataset.east, 6, 5);
        ctx.textAlign = 'right';
        ctx.fillText(script.dataset.west, width - 6, 5);
    }

    function setTime(minutes) {
        current = Math.max(0, Math.min(data.minutes, minutes));
        slider.value = Math.round(current);
        document.getElementById('pm-now').textContent = formatFull(current);
        drawView(planetCanvas, PLANET_VIEW.height, planetRadius, true);
        const systemRadius = Math.min(systemCanvas.clientWidth / (2 * extent), SYSTEM_MAX_HEIGHT / (2 * extentY));
        drawView(systemCanvas, Math.max(SYSTEM_MIN_HEIGHT, 2 * extentY * systemRadius), () => systemRadius, false);
        drawGraphCursor();
    }

    // Controls

    function setPlaying(value) {
        isPlaying = value;
        document.querySelector('#pm-play i').className = (value ? 'pause' : 'play') + ' icon';
        if (!value) return;
        if (current >= data.minutes) current = 0;
        let last = performance.now();
        requestAnimationFrame(function tick(time) {
            if (!isPlaying) return;
            const next = current + Math.max(0, time - last) / 1000 * PLAY_MINUTES_PER_SECOND;
            last = time;
            setTime(next);
            if (next >= data.minutes) setPlaying(false);
            else requestAnimationFrame(tick);
        });
    }

    function minutesAt(event) {
        const y = event.clientY - graph.getBoundingClientRect().top;
        return Math.max(0, Math.min(data.minutes, (y - TOP) / pxPerHour * 60));
    }

    function chooseTime(minutes) {
        setPlaying(false);
        setTime(minutes);
    }

    document.getElementById('pm-play').addEventListener('click', () => setPlaying(!isPlaying));
    slider.addEventListener('input', () => chooseTime(Number(slider.value)));
    graph.addEventListener('click', (event) => chooseTime(minutesAt(event)));
    graph.addEventListener('mousemove', function (event) {
        const minutes = minutesAt(event);
        if (event.buttons === 1) {
            chooseTime(minutes);
        }
        const x = event.clientX - graph.getBoundingClientRect().left;
        let nearest = null;
        let distance = 12;
        data.moons.forEach((moon, index) => {
            const offset = Math.abs(graphX(getMoonState(index, minutes).x, graph.clientWidth) - x);
            if (offset < distance) {
                distance = offset;
                nearest = moon.name;
            }
        });
        tip.textContent = formatShort(minutes) + (nearest ? ' · ' + nearest : '');
        tip.style.display = 'block';
        tip.style.left = Math.min(event.clientX + 14, window.innerWidth - tip.offsetWidth - 4) + 'px';
        tip.style.top = (event.clientY + 14) + 'px';
    });
    graph.addEventListener('mouseleave', () => { tip.style.display = 'none'; });

    const table = document.getElementById('pm-table');
    if (table) {
        const onlyVisible = document.getElementById('pm-only-visible');
        const rows = Array.from(table.querySelectorAll('tr[data-event]'));
        const updateFilter = function () {
            table.classList.toggle('pm-only-visible', onlyVisible.checked);
            const isEmpty = !rows.some((row) => !onlyVisible.checked || row.dataset.visible === '1');
            document.getElementById('pm-no-events').style.display = isEmpty ? '' : 'none';
        };
        onlyVisible.addEventListener('change', updateFilter);
        updateFilter();
        rows.forEach(function (row) {
            const show = () => chooseTime(data.events[Number(row.dataset.event)].view);
            row.addEventListener('click', (event) => { if (!event.target.closest('a')) show(); });
            row.addEventListener('keydown', (event) => { if (event.key === 'Enter' && event.target === row) show(); });
        });
        table.querySelectorAll('time.pm-time').forEach(function (element) {
            const text = formatShort((new Date(element.getAttribute('datetime')).getTime() - data.start) / 60000);
            // Wrap only before the time, not inside the date.
            element.textContent = text.replace(/ (?=.* )/g, '\u00a0');
        });
    }

    document.querySelectorAll('.pm-key').forEach(function (key) {
        const index = key.dataset.moon;
        key.style.borderTopColor = index !== undefined ? theme.moons[Number(index)] : theme[key.dataset.key];
        if (index !== undefined && isNightTheme) {
            key.style.borderTopStyle = ['solid', 'dashed', 'dotted', 'dashed', 'dashed'][Number(index)];
        }
    });

    function redraw() {
        drawGraph();
        setTime(current);
    }

    const now = (Date.now() - data.start) / 60000;
    current = now >= 0 && now <= data.minutes ? now : 0;
    redraw();
    loadTexture();
    let lastWidth = graph.clientWidth;
    window.addEventListener('resize', function () {
        if (graph.clientWidth !== lastWidth) {
            lastWidth = graph.clientWidth;
            redraw();
        }
    });
})();
