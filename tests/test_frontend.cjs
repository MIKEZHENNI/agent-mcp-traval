// Offline checks of actual frontend functions. These do not replace browser QA.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const root = path.resolve(__dirname, '..');
const script = fs.readFileSync(path.join(root, 'frontend', 'app.js'), 'utf8');
const html = fs.readFileSync(path.join(root, 'frontend', 'index.html'), 'utf8');

function functions(fetch = () => { throw new Error('Unexpected network attempt'); }, document = {}) {
  const marker = '\ndocument.querySelectorAll("[data-prompt]")';
  assert.ok(script.includes(marker));
  const context = vm.createContext({URL, FormData, fetch, document});
  vm.runInContext(script.slice(0, script.indexOf(marker)) + '\nthis.check = {safeURL, markdown, state, refreshDocuments, refreshFiles, selectSession};', context);
  return context.check;
}

test('all fixed DOM IDs used by the application exist in the HTML', () => {
  const ids = new Set([...html.matchAll(/\bid="([^"]+)"/g)].map(match => match[1]));
  for (const match of script.matchAll(/\$\("#([A-Za-z0-9_-]+)"\)/g)) {
    assert.ok(ids.has(match[1]), `Missing DOM ID: ${match[1]}`);
  }
});

test('Markdown escapes HTML and rejects executable link protocols', () => {
  const api = functions();
  const rendered = api.markdown('<script>alert(1)</script>\n<img src=x onerror=alert(1)>');
  assert.ok(!rendered.includes('<script') && !rendered.includes('<img'));
  assert.ok(rendered.includes('&lt;script&gt;'));
  for (const url of ['javascript:alert(1)', 'data:text/html,hello', 'file:///C:/secret', '//example.com/path']) {
    assert.equal(api.safeURL(url), null);
  }
  assert.equal(api.safeURL('https://example.com/'), 'https://example.com/');
  assert.equal(api.safeURL('/api/files/12345678-1234-1234-1234-123456789abc/trip.md'), '/api/files/12345678-1234-1234-1234-123456789abc/trip.md');
  assert.ok(!api.markdown('[click](javascript:alert(1))').includes('href='));
});

test('late document and file responses cannot render into another session', async () => {
  for (const name of ['refreshDocuments', 'refreshFiles']) {
    let finish;
    const pending = new Promise(resolve => { finish = resolve; });
    const api = functions(() => pending, {querySelector() { throw new Error('Stale response touched the DOM'); }});
    api.state.sessionId = 'session-a';
    const action = api[name]();
    api.state.sessionId = 'session-b';
    finish({ok: true, json: async () => ({documents: [], files: []})});
    await action;
  }
});

test('an older session selection cannot override a newer selection', async () => {
  const responses = [];
  const api = functions(() => new Promise(resolve => responses.push(resolve)), {querySelector() { throw new Error('Stale selection touched the DOM'); }});
  api.state.sessionId = 'initial';
  const first = api.selectSession('session-a');
  const second = api.selectSession('session-b');
  responses[0]({ok: true, json: async () => ({id: 'session-a', messages: [], title: 'A'})});
  await first;
  assert.equal(api.state.sessionId, 'initial');
  api.state.busy = true;
  responses[1]({ok: true, json: async () => ({id: 'session-b', messages: [], title: 'B'})});
  await second;
});
