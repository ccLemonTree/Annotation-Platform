/* Run against Vite; every API request is intercepted before it can reach a backend. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');

(async () => {
  const base = new URL(process.env.P2_FRONTEND_URL || 'http://127.0.0.1:3184');
  assert(['127.0.0.1', 'localhost'].includes(base.hostname), 'Use an isolated local frontend');
  const browser = await chromium.launch({ headless: true,
    ...(process.env.P2_BROWSER_EXECUTABLE ? { executablePath: process.env.P2_BROWSER_EXECUTABLE } : { channel: 'msedge' }) });
  const context = await browser.newContext({ serviceWorkers: 'block', viewport: { width: 1440, height: 1200 } });
  const page = await context.newPage();
  const unexpected = [], errors = [], requests = [];
  page.on('pageerror', error => errors.push(error.message));
  const projectId = 'p2-dataset-synthetic';
  const root = `/api/export/projects/${projectId}`;
  const stamp = '2026-10-15T00:00:00Z';
  const zip = Buffer.from('504b0506000000000000000000000000000000000000', 'hex');
  const snapshots = [{ id: 'legacy', format: 'coco', created_at: stamp, asset_count: 1, version_label:'历史版本' }];
  const labels = ['目标', '次类'];
  const jobs = [];
  let empty = false, preview = 0;
  page.setDefaultTimeout(7500);
  await context.addInitScript(() => localStorage.setItem('token', 'synthetic-ui-only'));
  await context.route('**/*', async route => {
    const request = route.request(), url = new URL(request.url()), pathname = url.pathname;
    const method = request.method();
    if (url.origin !== base.origin) {
      unexpected.push(url.hostname);
      return route.abort();
    }
    if (!pathname.startsWith('/api/')) return route.continue();
    const body = request.postDataJSON();
    requests.push({ pathname, method, body });
    const json = data => route.fulfill({ json:data });
    if (pathname === '/api/auth/me') return json({ id:1, role:'admin', username:'test' });
    if (pathname === '/api/projects/'+projectId) return json({ id:projectId, task_type:'detection',
      project_name:'导出项目', label_schema:empty ? null : { labels }, total_assets:3, annotated_count:3, reviewed_count:3 });
    if (pathname === '/api/projects/'+projectId+'/stats') return json({ total_assets:3, annotated_count:empty?0:3,
      reviewed_count:empty?0:3, pending_count:0, rejected_count:0, image_kind:'all' });
    if (['/api/training/trainers','/api/training/servers','/api/projects/'+projectId+'/annotation-scopes'].includes(pathname)) return json([]);
    if (pathname === '/api/training/catalog') return json({});
    if (pathname === '/api/training/runs') return json({ items:[], total:0 });
    if (pathname === root+'/summary') {
      const counts = empty ? { images:0, images_by_label:{} } : { images:3, images_by_label:{ 目标:2, 次类:1 } };
      return json({ labels:empty?['人']:labels, all:counts, approved:counts });
    }
    if (pathname === root+'/snapshots') return json(snapshots);
    if (pathname === root+'/snapshot-jobs') return json(jobs);
    if (pathname === root+'/splits/preview' && method === 'POST') {
      preview++;
      return json({ preview_token:'bound-'+preview, images_by_split:{ train:1, val:1, test:1 },
        can_freeze:preview>1, failure_reason:preview===1?'缺少独立来源':null });
    }
    if (pathname === root+'/snapshots/jobs' && method === 'POST') {
      const job = { id:'fresh', format:body.format, status:'completed', version_label:body.version_label, total:3, packed:3 };
      jobs.push(job);
      snapshots.unshift({ ...job, asset_count:3, created_at:stamp });
      return json(job);
    }
    if (['legacy','fresh'].some(id=>pathname==='/api/export/snapshots/'+id+'/browser-download')) {
      if (method === 'POST') return route.fulfill({ status:204 });
      return route.fulfill({ headers:{'content-disposition':'attachment; filename=dataset.zip'}, contentType:'application/zip', body:zip });
    }
    unexpected.push(method+' '+pathname);
    return route.abort();
  });
  const checkDisabled = async (locator, expected) => {
    await page.waitForFunction(({ label, value }) => [...document.querySelectorAll('button')]
      .some(button => button.textContent === label && button.disabled === value), { label: '冻结并下载', value: expected });
    assert.equal(await locator.isDisabled(), expected);
  };
  const downloadBytes = async button => {
    const [download] = await Promise.all([page.waitForEvent('download'), button.click()]);
    const stream = await download.createReadStream();
    const chunks = [];
    for await (const chunk of stream) chunks.push(chunk);
    return Buffer.concat(chunks);
  };
  const output = path.resolve(process.env.P2_BROWSER_ARTIFACT_DIR || path.join(__dirname, '../../docs/testing/p2-04-browser'));
  try {
    await page.goto(new URL('/projects/'+projectId+'/deliver', base).href);
    const open = page.getByRole('button', { name:'导出 / 冻结数据集', exact:true });
    const oldDownload = page.getByRole('row').filter({hasText:'历史版本'}).getByRole('button',{name:/下\s*载/});
    assert.deepEqual(await downloadBytes(oldDownload), zip);
    await open.click();
    const modal = page.getByRole('dialog',{ name:'检测数据导出' });
    const freeze = modal.getByRole('button', { name:'冻结并下载', exact:true });
    const check = modal.getByRole('button', { name:'预览当前划分', exact:true });
    await checkDisabled(freeze, true);
    await check.click();
    await modal.getByText('缺少独立来源').waitFor();
    await checkDisabled(freeze, true);
    await modal.getByText('相似图片自动分组后划分', {exact:true}).click();
    await check.click();
    await checkDisabled(freeze, false);
    const budget = modal.getByLabel('目标 每类训练图片预算');
    await budget.fill('2');
    await budget.press('Tab');
    await checkDisabled(freeze, true);
    await check.click();
    await checkDisabled(freeze, false);
    await modal.locator('summary').filter({hasText:'相似图片规则'}).click();
    const distance = modal.locator('details input[role=spinbutton]').first();
    await distance.fill('1');
    await distance.press('Tab');
    await checkDisabled(freeze, true);
    await modal.getByText('来源缺失禁止冻结', {exact:true}).click();
    await check.click();
    await checkDisabled(freeze, false);
    await modal.getByLabel('冻结版本标签').fill('导出回归');
    assert.deepEqual(await downloadBytes(freeze), zip);
    const frozen = requests.find(r=>r.pathname===root+'/snapshots/jobs').body;
    assert.equal(frozen.preview_token,'bound-4');
    assert.equal(frozen.version_label,'导出回归');
    assert.equal(frozen.image_kind,'all');
    assert.equal(frozen.approved_only,true);
    assert.deepEqual(frozen.labels,labels);
    assert.deepEqual(frozen.selection.budgets,{目标:2,次类:null});
    assert.equal(frozen.selection.phash_distance,1);
    assert.equal(frozen.selection.require_source,true);
    assert.equal(frozen.selection.group_similar,true);
    await page.getByRole('row').filter({hasText:'导出回归'}).waitFor();
    assert.deepEqual(await downloadBytes(oldDownload), zip);
    assert.deepEqual(requests.filter(r=>r.pathname.endsWith('/browser-download')).map(r=>r.method),
      ['POST','GET','POST','GET','POST','GET']);
    fs.mkdirSync(output, {recursive:true});
    await page.screenshot({path:path.join(output,'project-export.png'), fullPage:true});
    empty = true;
    await page.reload();
    await open.click();
    await modal.getByText(/当前范围没有可导出的标注/).waitFor();
    assert(await check.isDisabled());
    await checkDisabled(freeze, true);
    assert.deepEqual(unexpected, [], 'Unexpected API/external request was blocked');
    assert.deepEqual(errors, [], 'Browser runtime errors');
    const result = { passed:true, fixture_only:true, backend_requests_forwarded:0,
      checks:['project delivery entry','failed preview blocks freeze','budget and threshold invalidate preview',
        'freeze payload and preview token','asynchronous freeze download','legacy downloads','empty project guidance'],
      intercepted_api_requests:requests.length, unexpected, browser_errors:errors };
    fs.writeFileSync(path.join(output, 'result.json'), JSON.stringify(result, null, 2));
    console.log(JSON.stringify(result, null, 2));
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
