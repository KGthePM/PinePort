// test_crossplatform.py supplies the gesture code from the rendered dashboard.
const assert = require('node:assert/strict');
const vm = require('node:vm');
const source = require('node:fs').readFileSync(0, 'utf8');

function page(matches) {
  const events = {}, status = {}, style = {
    setProperty(k, v) { this[k] = v; },
    removeProperty(k) { delete this[k]; }
  };
  const body = {style, dataset: {}, classList: {add() {}, remove() {}}};
  const document = {
    body, documentElement: {classList: body.classList},
    addEventListener(type, fn) { events[type] = fn; },
    querySelector: () => status
  };
  const context = {
    document, mobile: {matches}, window: {scrollY: 0}, reloadAddons() {},
    setTimeout(fn) { fn(); }, clearTimeout() {},
    reads: 0, refresh() { context.reads++; return context.result; }
  };
  vm.runInNewContext(source, context);
  const finger = (clientY, clientX = 0) => ({clientY, clientX});
  const start = (control = false) => events.touchstart({
    touches: [finger(0)], target: {closest: () => control}
  });
  const move = (y, x) => events.touchmove({
    touches: [finger(y, x)], cancelable: true, preventDefault() {}
  });
  const release = y => events.touchend({touches: [], changedTouches: [finger(y)]});
  return {events, context, status, start, move, release, body};
}

async function test() {
  assert.equal(page(false).events.touchstart, undefined);
  const {events, context, status, start, move, release, body} = page(true);
  for (const gesture of [
    () => start(true),
    () => { context.window.scrollY = 20; start(); context.window.scrollY = 0; },
    () => { start(); move(20, 60); },
    () => { start(); move(150); events.touchcancel(); }
  ]) {
    gesture();
    move(150);
    await release(150);
  }
  start();
  move(60);
  assert.equal(body.style['--remaining'], '50');
  await release(60);
  start();
  move(130);
  await release(119); // A retreat can arrive only on touchend.
  assert.equal(context.reads, 0);

  let finish;
  context.result = new Promise(resolve => { finish = resolve; });
  start();
  move(120);
  assert.equal(body.dataset.pull, 'ready');
  const pending = release(120);
  assert.equal(body.dataset.pull, 'loading');
  start();
  move(140);
  await release(140);
  assert.equal(context.reads, 1);
  finish(true);
  await pending;
  assert.equal(status.textContent, 'Refresh complete');
  assert.equal(body.dataset.pull, undefined);

  context.result = false;
  start();
  move(140);
  await release(140);
  assert.equal(status.textContent, 'Refresh unavailable');
  assert.equal(body.dataset.pull, undefined);
}
test().catch(error => { console.error(error); process.exitCode = 1; });
