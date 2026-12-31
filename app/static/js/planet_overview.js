(function () {
    // Times and graphs of the list of planets and of the planet overview, see templates/macros/planet_macros.html.

    const lang = (document.currentScript.dataset.lang || 'en').replace('_', '-');
    const DAY = 86400000;

    function formatTimes(selector, options) {
        const format = new Intl.DateTimeFormat(lang, options);
        document.querySelectorAll(selector).forEach((el) => { el.textContent = format.format(new Date(el.dateTime)); });
    }

    formatTimes('.po-time', { hour: '2-digit', minute: '2-digit' });
    formatTimes('.po-date', { day: 'numeric', month: 'numeric', year: 'numeric' });
    formatTimes('.po-datetime', { day: 'numeric', month: 'numeric', year: 'numeric', hour: '2-digit', minute: '2-digit' });

    function addLabel(parent, position, text) {
        const label = document.createElement('span');
        label.style.left = (position * 100).toFixed(1) + '%';
        label.textContent = text;
        parent.appendChild(label);
    }

    // Every third hour of the local time
    document.querySelectorAll('.po-hours').forEach((el) => {
        const from = Date.parse(el.dataset.from);
        const to = Date.parse(el.dataset.to);
        const tick = new Date(from);
        tick.setMinutes(0, 0, 0);
        for (; tick.getTime() <= to; tick.setHours(tick.getHours() + 1)) {
            const position = (tick.getTime() - from) / (to - from);
            if (tick.getHours() % 3 === 0 && position > 0.02 && position < 0.98) {
                addLabel(el, position, tick.getHours());
            }
        }
    });

    const course = document.getElementById('po-course');
    if (!course) {
        return;
    }
    const data = JSON.parse(document.getElementById('po-course-data').textContent);
    const start = Date.parse(data.start);
    const days = data.mag.length - 1;
    const charts = course.querySelectorAll('.po-chart');
    const cursors = course.querySelectorAll('.po-cursor');
    const readout = course.querySelector('.po-readout');
    const dateFormat = new Intl.DateTimeFormat(lang, { day: 'numeric', month: 'numeric', year: 'numeric', timeZone: 'UTC' });
    const monthFormat = new Intl.DateTimeFormat(lang, { month: 'numeric', year: 'numeric', timeZone: 'UTC' });

    // First days of months, about five labels fit to a phone
    const months = [];
    const first = new Date(start);
    for (let i = 1; ; i++) {
        const month = Date.UTC(first.getUTCFullYear(), first.getUTCMonth() + i, 1);
        if (month > start + days * DAY) {
            break;
        }
        months.push(month);
    }
    const monthStep = Math.ceil(months.length / 5);
    months.forEach((month, index) => {
        const position = (month - start) / DAY / days;
        if (index % monthStep === 0 && position > 0.04 && position < 0.96) {
            addLabel(course.querySelector('.po-months'), position, monthFormat.format(month));
        }
    });

    const body = document.querySelector('#po-course-table tbody');
    [start, ...months].forEach((time) => {
        const day = Math.round((time - start) / DAY);
        const row = body.insertRow();
        const texts = [dateFormat.format(time), data.mag[day].toFixed(1)];
        if (data.diameter) {
            texts.push(data.diameter[day].toFixed(1));
        }
        if (data.shifted && data.shifted.length) {
            const shifted = data.shifted[day - data.shifted_from];
            texts.push(shifted !== undefined ? shifted.toFixed(1) : '–');
        }
        texts.forEach((text) => {
            row.insertCell().textContent = text;
        });
    });

    function showDay(day) {
        cursors.forEach((cursor) => {
            cursor.style.display = 'block';
            cursor.style.left = (day / days * 100) + '%';
        });
        const shifted = data.shifted ? data.shifted[day - data.shifted_from] : undefined;
        readout.textContent = dateFormat.format(start + day * DAY) + ' · '
            + (data.mag_label ? data.mag_label + ' ' : '') + data.mag[day].toFixed(1) + ' mag'
            + (shifted !== undefined ? ' · ' + data.shifted_label + ' ' + shifted.toFixed(1) + ' mag' : '')
            + (data.diameter ? ' · ⌀ ' + data.diameter[day].toFixed(1) + '″' : '');
    }

    charts.forEach((chart) => {
        const onPoint = (event) => {
            const rect = chart.getBoundingClientRect();
            showDay(Math.max(0, Math.min(days, Math.round((event.clientX - rect.left) / rect.width * days))));
        };
        chart.addEventListener('pointermove', onPoint);
        chart.addEventListener('pointerdown', onPoint);
    });
    showDay(data.now || 0);
})();
