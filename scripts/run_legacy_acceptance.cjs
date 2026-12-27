// Each listed verify_*.cjs is a trusted Playwright CLI "async page => ..." script.
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const assert = require('node:assert/strict');

const root = path.resolve(__dirname, '..');
const dist = path.join(root, 'frontend', 'dist');
const origin = 'http://localhost:3000';

// Only these HTTP failures are injected deliberately to exercise recovery.
const cases = new Map([
  ['dashboard_layout', /^503 \/api\/(images|stats\/dashboard|validation\/runs)$/],
  ['navigation_context'],
  ['navigation_workspaces', /^404 \/api\/projects\/not-found$/],
  ['platform_navigation'],
  ['project_category_ui'],
  ['project_permissions_ui', /^500 \/api\/projects\/[^/]+\/assignments$/],
  ['label_rename_ui'],
  ['project_workspace_ui', /^503 \/api\/projects$/],
  ['project_review_flow_ui'],
  ['project_filename'],
  ['delete_all_ui', /^409 \/api\/assets\/selection\/delete$/],
  ['projects_inline_ui'],
  ['projects_existing_collection_ui', /^503 \/api\/images(?:\/(collections|associate))?$/],
  ['project_reuse_ui', /^503 \/api\/images\/associate$/],
  ['image_library_ui', /^503 \/api\/images$/],
  ['device_capture_ui'],
  ['annotation_access', /^(404 \/api\/projects\/missing|503 \/api\/auth\/me)$/],
  ['annotation_interactions', /^409 \/api\/annotations\/[^/]+$/],
  ['autosave_navigation', /^(409|500) \/api\/annotations$/],
  ['multimodal_ui', /^400 \/api\/export\/projects\/[^/]+\/export$/],
  ['project_training_ui', /^503 \/api\/export\/projects\/[^/]+\/snapshots$/],
  ['platform_training_review_ui', /^(409 \/api\/projects\/[^/]+\/matches\/[^/]+\/review|400 \/api\/export\/projects\/[^/]+\/annotation-snapshots\/preview)$/],
  ['import_training_ui', /^(405 \/api\/training\/runs\/[^/]+\/artifacts\/browser-download|409 \/api\/training\/runs\/[^/]+)$/],
  ['training_freeze_defaults_ui'],
  ['training_hardening_ui', /^503 \/api\/training\/runs\/[^/]+\/(logs|artifacts)$/],
]);

// A thrown Playwright route callback otherwise exits Node before the remaining cases run.
function guardRoutes(target, errors) {
  const { route, unroute } = target;
  const wrapped = new WeakMap();
  target.route = (pattern, handler, options) => {
    if (!wrapped.has(handler)) wrapped.set(handler, async (intercept, request) => {
      try {
        await handler(intercept, request);
      } catch (error) {
        errors.add(request.method() + ' ' + new URL(request.url()).pathname + ' ' + error);
        await intercept.abort().catch(() => {}); // The route may already have been handled.
      }
    });
    return route.call(target, pattern, wrapped.get(handler), options);
  };
  target.unroute = (pattern, handler) => unroute.call(target, pattern, wrapped.get(handler) || handler);
}

async function run(browser, name) {
  const filename = path.join(__dirname, 'verify_' + name + '.cjs');
  const verify = vm.runInThisContext(fs.readFileSync(filename, 'utf8'), { filename });
  const context = await browser.newContext({ serviceWorkers: 'block', viewport: { width: 1500, height: 990 } });
  const errors = new Set();
  let checkCount;
  try {
    guardRoutes(context, errors);
    // Page fixtures have priority. Nothing left unmatched may reach a real server.
    await context.route('**/*', route => {
      const request = route.request();
      const url = new URL(request.url());
      const p = url.pathname;
      if (url.origin === origin && request.method() === 'GET' && !p.startsWith('/api/')) {
        const document = request.resourceType() === 'document' && p !== '/smarteye/index.html';
        const file = path.resolve(dist, document ? 'index.html' : p.slice(1));
        if (file.startsWith(dist + path.sep) && fs.statSync(file, { throwIfNoEntry: false })?.isFile()) {
          return route.fulfill({ path: file });
        }
      }
      errors.add('未配置本地响应 ' + request.method() + ' ' + p);
      return route.abort();
    });
    context.on('weberror', event => errors.add(event.error().message));
    context.on('console', msg => {
      if (msg.type() === 'error' && !msg.text().startsWith('Failed to load resource')) errors.add(msg.text());
    });
    context.on('response', response => {
      if (response.status() < 400) return;
      const failure = response.status() + ' ' + new URL(response.url()).pathname;
      if (!cases.get(name)?.test(failure)) errors.add('非预期响应 ' + failure);
    });
    const page = await context.newPage();
    guardRoutes(page, errors);
    page.setDefaultTimeout(12000);
    const result = await verify(page);
    assert(Array.isArray(result?.checks) && result.checks.length > 0, '缺少验收结果');
    for (const key of ['errors', 'runtimeErrors', 'pageErrors', 'unexpected', 'layoutFailures']) {
      assert(!result[key]?.length, key + ' ' + result[key]);
    }
    checkCount = result.checks.length;
  } catch (error) {
    errors.add(error.stack || String(error));
  } finally {
    await context.close();
  }
  if (errors.size) throw new Error([...errors].join('\n'));
  return checkCount;
}

async function main() {
  process.chdir(root);
  const selected = process.argv.slice(2);
  const queue = selected.length ? selected : [...cases.keys()];
  for (const name of queue) assert(cases.has(name), '未知验收脚本 ' + name);
  assert.equal(new Set(queue).size, queue.length, '请勿重复指定相同脚本');
  assert(fs.existsSync(path.join(dist, 'index.html')), '请先在 frontend 目录运行 npm run build');
  const { chromium } = require(process.env.PLAYWRIGHT_MODULE ||
    require.resolve('playwright', { paths: [path.join(root, 'frontend')] }));
  const browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL || 'msedge',
    args: ['--disable-background-networking', '--proxy-server=http://127.0.0.1:1', '--proxy-bypass-list=<-loopback>'] });
  const total = queue.length;
  let passed = 0, checks = 0;
  async function worker() {
    while (queue.length) {
      const name = queue.shift();
      try {
        const count = await run(browser, name);
        checks += count;
        passed++;
        console.log('PASS', name, count);
      } catch (error) {
        console.error('FAIL', name, error.stack || error);
      }
    }
  }
  try {
    await Promise.all([worker(), worker()]);
  } finally {
    await browser.close();
  }
  console.log(passed + '/' + total + ' 个脚本通过，共 ' + checks + ' 项检查');
  if (passed !== total) process.exitCode = 1;
}

main().catch(error => {
  console.error(error.message);
  process.exitCode = 1;
});
