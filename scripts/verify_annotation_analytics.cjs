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
  const secondId = 'a0000000-0000-4000-8000-000000000002';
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
    return {review:{...metric(2,15,5),approved:1,rejected:1},combined:{...metric(1,0,10),approved:1},annotation:metric(6,45,20)};
  };
  const historyRows=[
    {username:'成员 A',count:2819,images:2817,estimated_count:2811,estimated_seconds:16768.308064},
    {username:'成员 B',count:83,images:83,estimated_count:78,estimated_seconds:858.313817},
  ].map(({username,...stats},index)=>({
    user_id:index+1,username,processed_images:stats.images,operations:{combined:{...stats,approved:stats.count,rejected:0,
      measured_count:0,measured_seconds:0,untracked:stats.count-stats.estimated_count}},
  }));
  const charts=(member)=>{
    const query=queries.at(-1);
    const day=i=>new Date(Date.parse(query.start)+8*3600000+i*86400000).toISOString().slice(0,10);
    const summary=(images,count,measured_count,measured_seconds,estimated_count,estimated_seconds)=>
      ({images,count,measured_count,measured_seconds,estimated_count,estimated_seconds});
    if(!query.project_id) return {
      by_project:{[projectId]:summary(4,6,0,0,2,15),[secondId]:summary(2,3,0,0,1,20)},
      by_date:{[day(0)]:summary(6,9,0,0,3,35)},
    };
    if(historical){
      const counts=[[301,493,327,514,356,447,381],[13,17,0,11,12,16,14]];
      const times=[[1980,2530,2150,3108,1900,2860,2240.308064],[130,166,0,142,110,151,159.313817]];
      const series=historyRows.map((row,i)=>counts[i].map((n,j)=>summary(
        n-(!i&&j===6?2:0),n,0,0,Math.max(0,n-(i?Number(j<6):1+Number(j===6))),times[i][j])));
      const total=member?member.operations.combined:summary(2900,2902,0,0,2889,17626.621881);
      const daily=member?series[member.user_id-1]:series[0].map((a,j)=>Object.fromEntries(
        Object.keys(a).map(k=>[k,a[k]+series[1][j][k]])));
      return {by_project:{[projectId]:total},by_date:Object.fromEntries(daily.flatMap((d,i)=>d.count?[[day(i),d]]:[]))};
    }
    const total=summary(6,9,2,60,3,35);
    const daily=[
      summary(1,1,0,0,1,5),summary(2,2,0,0,1,10),summary(1,1,0,0,1,20),null,
      summary(1,1,0,0,0,0),summary(2,2,1,45,0,0),summary(2,2,1,15,0,0)];
    return {by_project:{[projectId]:total},by_date:Date.parse(query.end)-Date.parse(query.start)===7*86400000
      ? Object.fromEntries(daily.flatMap((data,i)=>data?[[day(i),data]]:[])):{[day(0)]:total}};
  };
  const fixture = () => ({
    quality: { total: 3, approved: 1, rejected: 1, pending: 1, negative_samples: 1,
      sources: { manual: 2, model: 1, unknown: 0 }, review_origins: { human: 1, automatic: 1, unknown: 0 },
      process_pass_rate: .5, categories: [{ label: '人', boxes: 5, assets: 2 }] },
    workload: historical ? {human_processed_images:2900,human_annotation_images:2900,human_review_images:2900,human_annotation_events:2902,
      automatic_annotation_events:0,human_review_events:2902,automatic_review_events:0,rework_events:0,unknown_events:0,import_events:0,batch_events:0}
      : { human_processed_images: 6, human_annotation_images: 6, human_review_images: 2, import_events: 5, batch_events: 4, human_annotation_events: 7, automatic_annotation_events: 12, human_review_events: 3,
      automatic_review_events: 9, rework_events: 2, unknown_events: 0 },
    efficiency: { ...charts(), operations: operations(), timing_status: timed ? 'collected' : 'not_collected', active_seconds: timed ? 60 : null,
      annotation_seconds: timed ? 45 : null, review_seconds: timed ? 15 : null,
      timed_annotation_events: timed ? 1 : 0, timed_review_events: timed ? 1 : 0,
      annotation_per_hour: timed ? 80 : null, review_per_hour: timed ? 240 : null,
      users: historical ? historyRows.map(row=>({...row,...charts(row),operations:{...operations(),...row.operations}})) : [{ ...charts(),operations:operations(), processed_images:6, user_id: 1, approved_events: 2, rejected_events: 1, annotation_images: 6, review_images: 2, username: 'fixture', active_seconds: 60, annotation_seconds: 45, review_seconds: 15,
        annotation_events: 7, review_events: 3, timed_annotation_events: 1, timed_review_events: 1,
        annotation_per_hour: 80, review_per_hour: 240 }] },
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
    if (p === '/api/projects') return route.fulfill({ json: { items: [project,{...project,id:secondId,project_name:'第二个统计测试项目'}], total: 2 } });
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
    const chart=page.getByRole('group',{name:/项目统计图/});
    const panel=page.locator('.ant-card').filter({has:page.getByText('项目工作量与效率',{exact:true})});
    await panel.locator('strong').filter({hasText:'分析验收项目'}).waitFor();
    await chart.locator('svg').first().locator('rect[fill="transparent"]').last().click();
    await panel.locator('strong').filter({hasText:'第二个统计测试项目'}).waitFor();
    await chart.getByText('180.0',{exact:true}).waitFor();
    fs.mkdirSync(path.resolve(__dirname, '../output/playwright'), {recursive:true});
    await panel.screenshot({path:path.resolve(__dirname,'../output/playwright/analytics-projects.png')});
    checks.push('single day compares projects and reveals full project names and historical rates');
    assert.equal(await page.getByText('最新标注状态').count(),0);
    await page.getByText('标注质量',{exact:true}).click();
    await page.getByText('最新标注状态').waitFor();
    assert.equal(queries.at(-1).section,'quality');
    checks.push('administrator nav, today by default, workload and quality requested separately');
    timed=true;
    await page.goto(`${origin}/analytics?project_id=${projectId}`);
    await page.getByText('成员效率',{exact:true}).waitFor();
    assert.equal(queries.at(-1).project_id,projectId);
    const stat=title=>page.locator('.ant-statistic').filter({hasText:title}).locator('.ant-statistic-content').innerText();
    assert.equal(await stat('实际处理图片（张）'),'6');
    assert.equal(await stat('总操作次数'),'9');
    assert.equal(await page.getByLabel('效率类型').count(),0);
    assert.doesNotMatch(await page.locator('body').innerText(),/笔|未计时/);
    const cells=()=>page.locator('tbody tr[data-row-key]').first().locator('td').allTextContents();
    assert.deepEqual(await cells(),['fixture','6','9','2','1','2','00:01:00','120.0 次/小时','3','00:00:35','308.6 次/小时']);
    checks.push('combined row uses distinct images and weighted rates for measured and estimated time');
    await page.getByPlaceholder('不限开始日期').click();
    await page.getByText('近 7 天',{exact:true}).click();
    await page.getByRole('cell',{name:'120.0 次/小时',exact:true}).waitFor();
    const days=Date.parse(queries.at(-1).end)-Date.parse(queries.at(-1).start);
    assert.equal(days,7*86400000);
    assert.equal(queries.at(-1).utc_offset_minutes,'480');
    assert.equal(await chart.locator('svg').count(),4);
    assert.equal(await chart.locator('svg').first().locator('g[fill] rect').count(),7);
    assert.equal(await chart.locator('svg').last().locator('circle').count(),5);
    await chart.press('ArrowLeft');
    await chart.getByText('00:00:45',{exact:true}).waitFor();
    await chart.getByText('80.0',{exact:true}).waitFor();
    await chart.locator('svg').first().locator('rect[fill="transparent"]').nth(6).hover();
    await chart.getByText('240.0',{exact:true}).waitFor();
    checks.push('daily bars and lines share a keyboard and pointer selection, missing hours stay empty');
    await page.waitForTimeout(400);
    await chart.blur();
    await panel.screenshot({path:path.resolve(__dirname,'../output/playwright/analytics-daily.png')});
    await page.evaluate(()=>window.scrollTo(0,0));
    await page.screenshot({path:path.resolve(__dirname,'../output/playwright/annotation-analytics.png'),fullPage:true});
    const requests=queries.length;
    await page.getByText('按项目',{exact:true}).click();
    await chart.getByText('120.0',{exact:true}).waitFor();
    await chart.getByText('308.6',{exact:true}).waitFor();
    assert.equal(await chart.locator('svg').first().locator('g[fill] rect').count(),1);
    assert.equal(queries.length,requests);
    checks.push('project comparison uses range-wide distinct images and weighted rates without fetching again');
    await page.setViewportSize({width:815,height:950});
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
    await page.setViewportSize({width:1440,height:1100});
    checks.push('project/date filters, coverage and per-user rates');
    failAnalytics=true;
    await page.getByRole('button',{name:'刷新统计'}).click();
    await page.getByText('统计读取失败，请重试',{exact:true}).waitFor();
    assert.equal(await page.getByRole('cell',{name:'120.0 次/小时',exact:true}).count(),0);
    failAnalytics=false;
    historical=true;
    await page.getByRole('button',{name:/^重\s*试$/}).click();
    await page.getByRole('cell',{name:'603.5 次/小时',exact:true}).waitFor();
    assert.deepEqual(await cells(),['成员 A','2,817','2,819','2,819','0','0','—','—','2,811','04:39:28','603.5 次/小时']);
    assert.doesNotMatch(await page.locator('body').innerText(),/未计时/);
    await page.getByRole('cell',{name:'00:14:18',exact:true}).waitFor();
    await page.getByRole('cell',{name:'327.2 次/小时',exact:true}).waitFor();
    assert.equal(await panel.getByRole('combobox').count(),0);
    const colors=async svg=>svg.locator('g[fill]').evaluateAll(groups=>groups.map(g=>g.getAttribute('fill')));
    const bars=chart.locator('svg').first(), curves=chart.locator('svg').last();
    assert.equal(await bars.locator('g[fill] rect').count(),14);
    assert.equal(new Set(await colors(bars)).size,2);
    assert.deepEqual(await colors(bars),await colors(curves));
    assert.equal(await curves.locator('path[stroke-dasharray]').count(),2);
    assert.equal(await curves.locator('circle').count(),13);
    await chart.getByText('00:02:39',{exact:true}).waitFor();
    await chart.getByText('00:37:20',{exact:true}).waitFor();
    await panel.getByText(/全员去重 393 张/).waitFor();
    await panel.screenshot({path:path.resolve(__dirname,'../output/playwright/analytics-members.png')});
    checks.push('members share the same date axis and consistent colors without a member selector');
    await page.waitForTimeout(350);
    await page.screenshot({path:path.resolve(__dirname,'../output/playwright/analytics-estimated.png'),fullPage:true});
    await page.getByText('按项目',{exact:true}).click();
    await chart.getByText('603.5',{exact:true}).waitFor();
    await chart.getByText('327.2',{exact:true}).waitFor();
    assert.equal(await bars.locator('g[fill] rect').count(),2);
    await page.setViewportSize({width:815,height:950});
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
    await page.setViewportSize({width:1440,height:1100});
    checks.push('project bars compare both member rates with range-wide deduplication');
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
