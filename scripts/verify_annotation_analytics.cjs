/* All API reads are fixtures and every write is intercepted before reaching a backend. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

async function verify(page, origin = 'http://127.0.0.1:5178') {
  const checks = [], heartbeats = [], unexpectedWrites = [], queries = [], errors = [];
  page.setDefaultTimeout(12000);
  page.on('pageerror', error => errors.push(error.message));
  const networkErrors = [];
  page.on('requestfailed', req => networkErrors.push(`${req.url()} ${req.failure()?.errorText}`));
  page.on('response', res => { if (res.status() >= 400) networkErrors.push(`${res.status()} ${res.url()}`); });
  const projectId = 'a0000000-0000-4000-8000-000000000001';
  const assetId = 'b0000000-0000-4000-8000-000000000001';
  let role = 'admin', timed = false, failAnalytics = false, historical = false;
  const project = { id: projectId, project_name: '分析验收项目', tenant_id: 1,
    task_type: 'detection', status: 'active', label_schema: { labels: ['人'] } };
  const asset = { id: assetId, project_id: projectId, original_name: 'fixture.png', width: 64, height: 48,
    annotation_status: 'completed', blob_path: 'fixture.png', format: 'PNG' };
  const latest = { id: 'c0000000-0000-4000-8000-000000000002', asset_id: assetId, version: 2,
    is_latest: true, review_status: 'pending', annotation_source: 'manual', annotation_data: { boxes: [] } };
  const old = { ...latest, id: 'c0000000-0000-4000-8000-000000000001', version: 1, is_latest: false, review_status: 'rejected' };
  const submissions=[];
  const operations=()=>{
    const metric=(count,measured,estimated)=>({count,images:Math.max(1,count-1),approved:0,rejected:0,measured_count:timed&&measured?1:0,
      measured_seconds:timed?measured:0,estimated_count:1,estimated_seconds:estimated,untracked:count-(timed&&measured?2:1)});
    if(historical){
      const empty={count:0,images:0,approved:0,rejected:0,measured_count:0,measured_seconds:0,estimated_count:0,estimated_seconds:0,untracked:0};
      const combined={...empty};
      for(const row of historyRows)for(const key of Object.keys(combined))combined[key]+=row.operations.combined[key];
      return {review:empty,combined,annotation:empty};
    }
    return {review:metric(2,15,5),combined:metric(1,0,10),annotation:metric(6,45,20)};
  };
  const historyRows=[
    {username:'成员 A',count:2819,images:2817,estimated_count:2811,estimated_seconds:16768.308064},
    {username:'成员 B',count:83,images:83,estimated_count:78,estimated_seconds:858.313817},
  ].map(({username,...stats},index)=>({
    user_id:index+1,username,operations:{combined:{...stats,approved:stats.count,rejected:0,
      measured_count:0,measured_seconds:0,untracked:stats.count-stats.estimated_count}},
  }));
  const fixture = () => ({
    quality: { total: 3, approved: 1, rejected: 1, pending: 1, negative_samples: 1,
      sources: { manual: 2, model: 1, unknown: 0 }, review_origins: { human: 1, automatic: 1, unknown: 0 },
      process_pass_rate: .5, categories: [{ label: '人', boxes: 5, assets: 2 }] },
    workload: historical ? {human_processed_images:2900,human_annotation_images:2900,human_review_images:2900,human_annotation_events:2902,
      automatic_annotation_events:0,human_review_events:2902,automatic_review_events:0,rework_events:0,unknown_events:0,import_events:0,batch_events:0}
      : { human_processed_images: 7, human_annotation_images: 6, human_review_images: 2, import_events: 5, batch_events: 4, human_annotation_events: 7, automatic_annotation_events: 12, human_review_events: 3,
      automatic_review_events: 9, rework_events: 2, unknown_events: 0 },
    efficiency: { operations: operations(), timing_status: timed ? 'collected' : 'not_collected', active_seconds: timed ? 60 : null,
      annotation_seconds: timed ? 45 : null, review_seconds: timed ? 15 : null,
      timed_annotation_events: timed ? 1 : 0, timed_review_events: timed ? 1 : 0,
      annotation_per_hour: timed ? 80 : null, review_per_hour: timed ? 240 : null,
      users: historical ? historyRows.map(row=>({...row,operations:{...operations(),...row.operations}})) : timed ? [{ operations:operations(), user_id: 1, approved_events: 2, rejected_events: 1, annotation_images: 6, review_images: 2, username: 'fixture', active_seconds: 60, annotation_seconds: 45, review_seconds: 15,
        annotation_events: 7, review_events: 3, timed_annotation_events: 1, timed_review_events: 1,
        annotation_per_hour: 80, review_per_hour: 240 }] : [] },
    definitions: { quality: '当前流程不是独立测试集准确率。', workload: '人工与自动事件分别计数。',
      timing: '同一用户跨标签页按区间并集，模式时长不可相加。', efficiency: '只有计时内人工事件进入每小时效率。' },
  });
  const handler = async route => {
    const req = route.request(), url = new URL(req.url()), method = req.method(), p = url.pathname;
    if (!p.startsWith('/api/')) return route.continue();
    if (p === '/api/analytics/activity' && method === 'POST') {
      heartbeats.push(req.postDataJSON());
      return route.fulfill({ json: { duplicate: false, accepted_seconds: 15 } });
    }
    if (p.endsWith('/review-claims/acquire')) return route.fulfill({ json: { asset_id: assetId, token: 'fixture' } });
    if (p.endsWith('/review-claims/progress')) return route.fulfill({ json: {remaining:1,claimed:1,reviewers:[]} });
    if (p.endsWith('/review-claims/release')) return route.fulfill({ json: { released:true } });
    if (method==='PUT' && p==='/api/annotations/'+latest.id) {
      submissions.push(req.postDataJSON());
      return route.fulfill({json:{...latest,id:'saved',version:3,annotation_data:req.postDataJSON().annotation_data}});
    }
    if (method==='POST' && p==='/api/annotations/saved/review') {
      submissions.push(req.postDataJSON());
      return route.fulfill({json:{...latest,id:'saved',version:3,review_status:'approved'}});
    }
    if (!['GET', 'HEAD', 'OPTIONS'].includes(method)) {
      unexpectedWrites.push(`${method} ${p}`); return route.abort();
    }
    if (p === '/api/analytics') {
      queries.push(Object.fromEntries(url.searchParams));
      return route.fulfill(failAnalytics ? { status: 503, json: { detail: 'fixture unavailable' } } : { json: url.searchParams.get('section') === 'quality'
        ? { quality: fixture().quality, definitions: fixture().definitions }
        : { workload: fixture().workload, efficiency: fixture().efficiency, definitions: fixture().definitions } });
    }
    if (p === '/api/auth/me') return route.fulfill({ json: { id: 1, tenant_id: 1, username: 'fixture', role } });
    if (p === '/api/projects') return route.fulfill({ json: { items: [project], total: 1 } });
    if (p === `/api/projects/${projectId}`) return route.fulfill({ json: project });
    if (p === `/api/assets/${assetId}`) return route.fulfill({ json: asset });
    if (p === `/api/assets/${assetId}/neighbors`) return route.fulfill({ json: { position: 1, total: 1, previous_id: null, next_id: null } });
    if (p === `/api/assets/${assetId}/content`) return route.fulfill({ contentType: 'image/png',
      body: Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a9WQAAAAASUVORK5CYII=', 'base64') });
    if (p === '/api/annotations') return route.fulfill({ json: { items: [latest, old], total: 2 } });
    if (p.endsWith('/crop-labels') || p.endsWith('/collections') || p.endsWith('/events') || p === '/api/model-services') return route.fulfill({ json: [] });
    return route.fulfill({ status: 404, json: { detail: `Unmocked read ${p}` } });
  };
  await page.route('**/api/**', handler);
  await page.addInitScript(() => {
    if (!['http:', 'https:'].includes(location.protocol)) return;
    if (!localStorage.getItem('token')) {
      localStorage.setItem('token', 'fixture-only');
      localStorage.setItem('user', JSON.stringify({ id: 1, tenant_id: 1, username: 'fixture', role: 'admin' }));
    }
  });
  await page.setViewportSize({ width: 1440, height: 1100 });
  try {
    await page.goto(`${origin}/analytics`);
    await page.getByText('人工工作量', {exact:true}).waitFor();
    assert.equal(queries.at(-1).section,'workload');
    assert(!queries.at(-1).project_id && queries.at(-1).start && queries.at(-1).end);
    await page.getByRole('menuitem',{name:/质量与效率分析/}).waitFor();
    await page.getByText('模型生成 12 次').waitFor();
    assert.equal(await page.getByText('最新标注状态').count(),0);
    await page.getByText('标注质量',{exact:true}).click();
    await page.getByText('最新标注状态').waitFor();
    assert.equal(queries.at(-1).section,'quality');
    checks.push('administrator nav, today by default, workload and quality requested separately');
    timed=true;
    await page.goto(`${origin}/analytics?project_id=${projectId}`);
    await page.getByRole('cell',{name:'240.0 次/小时',exact:true}).waitFor();
    assert.equal(queries.at(-1).project_id,projectId);
    const stat=title=>page.locator('.ant-statistic').filter({hasText:title}).locator('.ant-statistic-content').innerText();
    assert.equal(await stat('实际处理图片（张）'),'7');
    assert.equal(await stat('总操作次数'),'9');
    assert.equal(await stat('本类处理图片（张）'),'1');
    assert.deepEqual((await page.locator('tbody tr[data-row-key]').first().locator('td').allTextContents()).slice(0,3),['fixture','1','2']);
    assert(!((await page.locator('body').innerText()).includes('笔')));
    const cells=()=>page.locator('tbody tr[data-row-key]').first().locator('td').allTextContents();
    assert.ok((await cells()).includes('00:00:15'), 'short measured duration should use HH:mm:ss');
    assert.ok((await cells()).includes('00:00:05'), 'estimated duration must use the same format');
    checks.push('distinct images and operation counts appear separately for the scope and each reviewer');
    await page.getByPlaceholder('不限开始日期').click();
    await page.getByText('近 7 天',{exact:true}).click();
    await page.waitForFunction(()=>document.body.innerText.includes('240.0 次/小时'));
    const days=Date.parse(queries.at(-1).end)-Date.parse(queries.at(-1).start);
    assert.equal(days,7*86400000);
    await page.getByText('标注并审核',{exact:true}).click();
    await page.getByRole('cell',{name:'360.0 次/小时',exact:true}).waitFor();
    await page.getByText('单独标注',{exact:true}).click();
    await page.getByRole('cell',{name:'80.0 次/小时',exact:true}).waitFor();
    assert.equal(await stat('本类处理图片（张）'),'5');
    await page.getByText('纯审核',{exact:true}).click();
    await page.getByRole('cell',{name:'240.0 次/小时',exact:true}).waitFor();
    await page.waitForTimeout(400);
    fs.mkdirSync(path.resolve(__dirname, '../output/playwright'), {recursive:true});
    await page.screenshot({path:path.resolve(__dirname,'../output/playwright/annotation-analytics.png'),fullPage:true});
    await page.setViewportSize({width:815,height:950});
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
    await page.setViewportSize({width:1440,height:1100});
    checks.push('project/date filters, coverage and per-user rates');
    failAnalytics=true;
    await page.getByRole('button',{name:'刷新统计'}).click();
    await page.getByText('统计读取失败，请重试',{exact:true}).waitFor();
    assert.equal(await page.getByRole('cell',{name:'240.0 次/小时',exact:true}).count(),0);
    failAnalytics=false;
    historical=true;
    await page.getByRole('button',{name:/^重\s*试$/}).click();
    await page.getByText('标注并审核',{exact:true}).click();
    await page.getByRole('cell',{name:'603.5 次/小时',exact:true}).waitFor();
    assert.deepEqual((await cells()).slice(-7),['0','—','—','2,811','04:39:28','603.5 次/小时','8']);
    await page.getByText(/此类操作暂无实测工时/).waitFor();
    await page.getByRole('cell',{name:'00:14:18',exact:true}).waitFor();
    await page.getByRole('cell',{name:'327.2 次/小时',exact:true}).waitFor();
    await page.waitForTimeout(350);
    await page.screenshot({path:path.resolve(__dirname,'../output/playwright/analytics-estimated.png'),fullPage:true});
    checks.push('historical hours, absent samples and exact rate denominator');
    role='annotator';
    await page.goto(`${origin}/annotate/${assetId}?from=annotation&review_status=pending`);
    await page.getByText(/自动计时中/).waitFor();
    assert.equal(await page.getByRole('menuitem',{name:/质量与效率分析/}).count(),0);
    checks.push('assigned member in pending mode starts in review mode without admin navigation');
    await page.goto(`${origin}/annotate/${assetId}`);
    await page.clock.install();
    await page.reload();
    await page.bringToFront();
    await page.getByRole('img', { name: '检测画框区域' }).waitFor();
    assert.equal(await page.getByRole('button', { name: '审核通过', exact: true }).isEnabled(), true);
    checks.push('assigned reviewer retains negative-sample review actions');

    await page.getByText(/自动计时中/).waitFor();
    const canvas = page.getByRole('img', { name: '检测画框区域' });
    const receipt = page.waitForResponse(r=>new URL(r.url()).pathname==='/api/analytics/activity');
    await page.clock.fastForward(15000);
    await receipt;
    const beat=heartbeats.at(-1);
    assert.ok(Date.parse(beat.ended_at)-Date.parse(beat.started_at)>=14000);
    checks.push('automatic timing begins on visible image load, without a click');

    await page.evaluate(() => {
      Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'hidden' });
      document.dispatchEvent(new Event('visibilitychange'));
    });
    await page.clock.fastForward(1000);
    const hiddenCount = heartbeats.length;
    await page.clock.fastForward(90000);
    assert.equal(heartbeats.length, hiddenCount);
    await page.evaluate(() => {
      delete document.visibilityState; document.dispatchEvent(new Event('visibilitychange'));
    });
    checks.push('hidden workbench stops accumulating activity');
    await page.getByLabel('标注历史版本').click();
    await page.getByText('v1 · 已驳回', { exact: true }).click();
    await page.getByText('当前为历史版本，只读。', { exact: false }).waitFor();
    await page.clock.fastForward(1000);
    const historyCount = heartbeats.length;
    await canvas.focus(); await page.keyboard.press('Escape');
    await page.clock.fastForward(90000);
    assert.equal(heartbeats.length, historyCount);
    checks.push('historical read-only version never records activity');
    await page.getByText('返回最新版本',{exact:true}).click();
    await page.getByText(/自动计时中/).waitFor();
    await page.clock.fastForward(3000);
    await page.getByRole('button',{name:'新增框'}).click();
    await page.clock.fastForward(2200);
    const accepted=page.waitForResponse(r=>new URL(r.url()).pathname==='/api/annotations/saved/review');
    await page.getByRole('button',{name:'审核通过',exact:true}).click();
    await accepted;
    assert.equal(submissions.length,2);
    const stamp=submissions[0].work_session;
    assert.ok(stamp?.sequence>0);
    assert.deepEqual(stamp,submissions[1].work_session);
    const measured=heartbeats.filter(b=>b.session_id===stamp.session_id);
    assert.equal(measured.length,stamp.sequence);
    assert.ok(measured.reduce((t,b)=>t+Date.parse(b.ended_at)-Date.parse(b.started_at),0)>=5000);
    checks.push('save and approve share one clock including viewing and editing');
    assert.deepEqual(unexpectedWrites, []);
    assert.deepEqual(errors, []);
    return { checks, heartbeats: heartbeats.length, scope: 'all API responses mocked; zero business writes', errors };
  } catch (error) {
    console.error(JSON.stringify({ browserErrors: errors, networkErrors:networkErrors.slice(-4), url: page.url(), body: (await page.locator('body').innerText()).slice(0,440) }));
    throw error;
  } finally {
    // Stop tracker while the write guard is still installed.
    await page.goto('about:blank');
    await page.unroute('**/api/**', handler);
  }
}

module.exports = verify;
if (require.main === module) {
  const bundled = path.join(process.env.USERPROFILE || '', '.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright');
  let playwright;
  try { playwright = require('playwright'); } catch { playwright = require(bundled); }
  (async () => {
    const browser = await playwright.chromium.launch({ channel: 'msedge', headless: true });
    try {
      const context = await browser.newContext({ timezoneId: 'Asia/Shanghai', serviceWorkers: 'block' });
      const result = await verify(await context.newPage(), process.argv[2]);
      assert.deepEqual(result.errors, []);
      fs.writeFileSync(path.resolve(__dirname, '../output/playwright/annotation-analytics-verification.json'), JSON.stringify(result, null, 2));
      console.log(JSON.stringify(result, null, 2));
    } finally { await browser.close(); }
  })().catch(error => { console.error(error); process.exitCode = 1; });
}
