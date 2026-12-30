// test_fleet.py supplies esc(), meter() and the card code from the rendered dashboard.
const assert = require('node:assert/strict');
const vm = require('node:vm');
const source = require('node:fs').readFileSync(0, 'utf8');
const {pcCard, cleanMember, ago, pcTrouble, killMessage} = vm.runInNewContext(
  source + '\n;({pcCard, cleanMember, ago, pcTrouble, killMessage})');

const evil = '<img src=x onerror=alert(1)>"\'';
const now = '2026-12-31T15:10:00Z';
const online = {id: 'a41c9e02d7f3', name: 'studio-tower', status: 'online', last_seen: now,
  stats: {cpu_pct: 23.4, ram_pct: 91, disk_pct: 48}, new_ports: 2};

let html = pcCard(online, now);
assert.equal(html.match(/class="meter/g).length, 3);
assert.match(html, /23%/);
assert.match(html, /class="meter crit"/);
assert.match(html, /2 new/);
assert.doesNotMatch(html, /last seen/);

html = pcCard({...online, name: evil}, now);
assert.doesNotMatch(html, /<img/);
assert.match(html, /&lt;img/);

// Values another PC controls: wrong types never reach the markup.
html = pcCard({...online, new_ports: evil, stats: {cpu_pct: evil, ram_pct: null, disk_pct: -5}}, now);
assert.doesNotMatch(html, /<img|NaN|null|-5|new</);
assert.match(html, /–/);

html = pcCard({...online, status: 'offline', stats: null, last_seen: '2026-12-31T15:06:00Z'}, now);
assert.doesNotMatch(html, /meter|2 new/);
assert.match(html, /Offline/);
assert.match(html, /last seen 4 min ago/);
assert.doesNotMatch(pcCard({...online, status: 'offline', stats: null, last_seen: null}, now), /last seen/);
for (const [status, words] of [['key_refused', /Key refused/], ['cert_changed', /Certificate changed/],
  ['error', /can’t read/], ['constructor', /can’t read/]]) {
  html = pcCard({...online, status, stats: null}, now);
  assert.match(html, words);
  assert.doesNotMatch(html, /meter/);
}
// Only another PC can be removed from the strip.
assert.match(pcCard(online, now), /class=pc-x/);
assert.doesNotMatch(pcCard({...online, local: true}, now), /class=pc-x/);
assert.equal(ago('2026-12-29T15:10:00Z', now), '2 d ago');
assert.equal(ago(evil, now), '');

const clean = cleanMember({total: evil, hub: {allow_kill: false, addons: []},
  stats: {cpu_pct: evil, ram_pct: 5, uptime: 7},
  services: [
    {name: evil, process: 5, cmd: [], pid: evil, rss: '9', ports: [80, evil, 70000, 1.5], links: evil, new: [80, null]},
    {name: 'node', process: 'node', pid: '412', rss: 10.5, ports: [3000], links: [3000]}]});
assert.deepEqual(JSON.parse(JSON.stringify(clean.services)), [
  {name: evil, pid: '?', rss: null, ports: [80], links: [], new: [80]},
  {name: 'node', process: 'node', pid: '412', rss: 10.5, ports: [3000], links: [3000], new: []}]);
assert.equal(clean.stats.cpu_pct, null);
assert.equal(clean.stats.ram_pct, 5);
assert.equal(clean.stats.uptime, '–');
assert.equal(clean.total, 0);

// A kill is answered with plain text by this PC and with JSON for another one.
assert.equal(killMessage(200, 'sent SIGTERM to node', undefined), 'sent SIGTERM to node');
assert.equal(killMessage(200, '{"result":"stopped x"}', 'studio'), 'studio: stopped x');
assert.equal(killMessage(403, '{"error":"remote kill is off on studio","kind":"kill_off"}', 'studio'),
  'remote kill is off on studio');
assert.match(killMessage(403, 'not authorized', 'studio'), /signed out/);
for (const text of ['', 'null', '{}', '{"error":""}', '{"error":[1]}', '<html>'])
  assert.equal(killMessage(502, text, 'studio'), 'The kill request failed.');
