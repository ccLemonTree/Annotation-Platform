/* Run against a local Vite server or build. API requests use synthetic data. */
const assert = require('node:assert/strict');
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');

(async () => {
  const base = new URL(process.env.PROJECT_IMAGES_FRONTEND_URL || 'http://127.0.0.1:3184');
  assert(['127.0.0.1', 'localhost'].includes(base.hostname));
  const browser = await chromium.launch({ headless: true, channel: 'msedge' });
  try {
    const context = await browser.newContext({ serviceWorkers: 'block' });
    const page = await context.newPage();
    const requests = [];
    const confirms = [];
    const failed = [];
    const optionUrls = ['/api/assets/collections', '/api/images/collections',
      '/api/images/source-platforms', '/api/images/ingest-settings'];
    const listRequests = () => requests.filter(url => url.pathname === '/api/assets');
    page.on('requestfailed', req => failed.push(new URL(req.url())));
    await context.addInitScript(() => { localStorage.setItem('token', 'synthetic-ui-only'); });
    await context.route('**/*', route => {
      const url = new URL(route.request().url());
      if (url.origin !== base.origin) return route.abort();
      if (!url.pathname.startsWith('/api/')) return route.continue();
      requests.push(url);
      const json = (data, headers) => route.fulfill({ json: data, headers });
      if (url.pathname === '/api/auth/me') return json({ id: 1, username: 'test', role: 'admin' });
      if (url.pathname === '/api/projects/synthetic')
        return json({ id: 'synthetic', project_name: '隔离项目', task_type: 'detection' });
      if (url.pathname === '/api/projects') {
        const items = [
          { id: 'synthetic', project_name: '隔离项目', task_type: 'detection' },
          { id: 'other', project_name: '来源分类项目', task_type: 'classification' }
        ].filter(item => !url.searchParams.has('task_type') || item.task_type === url.searchParams.get('task_type'));
        return json({ items, total: items.length });
      }
      if (url.pathname === '/api/images') return json({ items: [], total: 0 });
      if (url.pathname === '/api/assets/selection') {
        assert.equal(url.searchParams.get('preview'),'true');
        assert.equal(url.searchParams.get('q'),'filtered');
        const keep=url.searchParams.getAll('keep_ids');
        return json({total:100000-keep.length,preview_token:(keep.length?'b':'a').repeat(64)},
          {'x-asset-filename-filter':'1','x-asset-keep-filter':'1'});
      }
      if (url.pathname === '/api/assets/selection/delete') {
        confirms.push([url.searchParams.get('q'),url.searchParams.getAll('keep_ids'),route.request().postDataJSON()]);
        return route.fulfill({status:409,json:{detail:'范围已变化，请重新预览'}});
      }
      if (url.pathname === '/api/assets') {
        if (url.searchParams.get('page') === '2') return;
        const name = url.searchParams.has('q') ? 'filtered.png' : 'first.png';
        return json({ items: [{ id: name, original_name: name, source_type: 'upload',
          file_size: 1, created_at: '2026-10-15T00:00:00Z' }], total: 100, page: 1, page_size: 20 },
        { 'x-asset-filename-filter': '1' });
      }
      if (url.pathname === '/api/images/source-platforms') return json(['平台 A']);
      if (url.pathname === '/api/images/ingest-settings') return json({ scenes: [] });
      return json([]);
    });
    await page.goto(new URL('/projects/synthetic/images', base).href);
    await page.getByText('first.png', { exact: true }).waitFor();
    const panel = page.getByRole('button', { name: '筛选与批量管理' });
    await panel.waitFor();
    assert.equal(listRequests().length, 1);
    assert.equal(requests.filter(url => optionUrls.includes(url.pathname)).length, 0);

    await panel.click();
    const platform = page.getByRole('combobox', { name: '图片来源平台' });
    const option = page.locator('.ant-select-dropdown:visible .ant-select-item-option-content').getByText('平台 A', { exact: true });
    await platform.click();
    await option.waitFor();
    await platform.press('Escape');
    await platform.click();
    await option.waitFor();
    assert.equal(requests.filter(url => url.pathname === '/api/images/source-platforms').length, 1);
    await platform.press('Escape');

    const second = page.waitForRequest(req => new URL(req.url()).searchParams.get('page') === '2');
    await page.locator('.ant-pagination-next').click();
    await second;
    const query = page.getByRole('searchbox', { name: '项目图片文件名' });
    await query.fill('filtered');
    await query.press('Enter');
    await page.getByText('filtered.png', { exact: true }).waitFor();
    assert(failed.some(url => url.pathname === '/api/assets' && url.searchParams.get('page') === '2'));
    assert.deepEqual(listRequests().map(url => url.searchParams.get('page')), ['1', '2', '1']);
    await page.getByRole('row').filter({hasText:'filtered.png'}).getByRole('checkbox').check();
    await page.getByRole('button',{name:'删除筛选结果图片'}).click();
    const confirm=page.getByRole('dialog').getByRole('button',{name:'确认删除全部图片'});
    await page.getByText(/共 100000 张图片/).waitFor();
    assert.deepEqual(confirms,[]);
    await page.getByRole('dialog').getByRole('checkbox',{name:/保留已勾选/}).check();
    await page.getByText(/共 99999 张图片/).waitFor();
    await confirm.click();
    await page.getByRole('dialog').getByText(/范围已变化/).waitFor();
    assert.deepEqual(confirms,[['filtered',['filtered.png'],{preview_token:'b'.repeat(64)}]]);
    assert(await confirm.isDisabled());
    await page.getByRole('button',{name:'重新读取范围'}).click();
    await page.getByText(/共 99999 张图片/).waitFor();
    await page.getByRole('dialog').getByRole('button',{name:/取\s*消/}).click();
    await page.getByRole('dialog').waitFor({state:'hidden'});
    assert.equal(confirms.length,1);
    const projectQueries = () => requests.filter(url => url.pathname === '/api/projects');
    await page.getByText('复用已有数据', { exact: true }).click();
    const source = page.getByRole('combobox', { name: '复用来源项目' });
    await source.waitFor();
    assert.equal(projectQueries().length, 0);
    await source.click();
    await page.getByText('没有匹配的项目', { exact: true }).waitFor();
    assert.equal(projectQueries()[0].searchParams.get('task_type'), 'detection');
    await page.keyboard.press('Escape');
    await page.getByText('仅复用图片', { exact: true }).click();
    await source.fill('分类');
    await page.getByText('来源分类项目', { exact: true }).first().click();
    assert.equal(projectQueries().at(-1).searchParams.get('q'), '分类');
    assert.equal(projectQueries().at(-1).searchParams.has('task_type'), false);
    await page.getByText('来源项目最新标注', { exact: true }).click();
    await page.getByText('选择来源项目', { exact: true }).waitFor();
    console.log('project images: lazy filters and source search, project reuse and page reset passed');
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
