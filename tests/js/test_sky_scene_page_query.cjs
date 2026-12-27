const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../../app/static/js/sky_scene_utils.js'), 'utf8');

function pageQueryString(query, isHome) {
    const window = isHome ? { PanelShell: {} } : {};
    vm.runInNewContext(source, { window, URLSearchParams });
    return window.SkySceneUtils.pageQueryString(new URLSearchParams(query));
}

test('home page address starts with a readable panel path and omits the default split view', () => {
    assert.equal(pageQueryString('fsz=12&splitview=true&panel=%2Fdeepskyobject%2FM32%2Finfo', true),
        '?panel=/deepskyobject/M32/info&fsz=12');
    assert.equal(pageQueryString('splitview=true', true), '');
});

test('list of the object is written as plain parameters', () => {
    const query = new URLSearchParams({ fsz: '180', panel: '/deepskyobject/VIC2/info?back=dso_list&back_id=6' });
    const address = '?panel=/deepskyobject/VIC2/info&back=dso_list&back_id=6&fsz=180';
    assert.equal(pageQueryString(query, true), address);
    assert.equal(pageQueryString(address, true), address);
});

test('other map pages keep the split view', () => {
    assert.equal(pageQueryString('ra=1&splitview=true', false), '?ra=1&splitview=true');
});

test('values survive the readable form', () => {
    const query = new URLSearchParams({ panel: '/search?q=a+b&page=x%2By%2F', dt: '2026-01-01T00:00:00+01:00' });
    const parsed = new URLSearchParams(pageQueryString(query, true));
    assert.deepEqual(Object.fromEntries(parsed), Object.fromEntries(query));
});
