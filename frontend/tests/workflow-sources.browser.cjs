// Run after npm run build. No network requests leave the browser.
const assert = require('node:assert/strict');
const path = require('node:path');
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');

(async () => {
  const browser = await chromium.launch({ channel: 'msedge', headless: true });
  try {
    const page = await browser.newPage({ serviceWorkers: 'block' });
    page.setDefaultTimeout(6000);
    const source = { id: '4f171d23-039b-43ad-b2ef-8e86c6aa6340', title: '筛选结果',
      workflow_id: 'flow', workflow_name: '历史工作流', step: 1, created_at: '2026-12-20T00:00:00Z',
      output_count: null, target_labels: [] };
    let menus = 0, counts = 0, selected = 0;
    let pendingProgress, poll = 0;
    await page.addInitScript(() => localStorage.setItem('token', 'synthetic-ui-only'));
    await page.route('**/*', route => {
      const { origin, pathname, searchParams } = new URL(route.request().url());
      if (origin !== 'http://127.0.0.1:3184') return route.abort();
      if (!pathname.startsWith('/api/')) return route.fulfill({
        path: path.join(__dirname, '../dist', pathname === '/annotations' ? 'index.html' : pathname)
      });
      const json = data => route.fulfill({ json: data });
      if (pathname === '/api/auth/me') return json({ id: 1, username: 'test', role: 'admin' });
      if (pathname === '/api/workflow-templates')
        return json([{ id: 'plate', name: '车牌测试模板', steps: [{ operation: 'plate_ocr' }] }]);
      if (pathname.endsWith('/work/workflows') && route.request().method() === 'POST')
        return json({ id: 'synthetic-run' });
      if (pathname.endsWith('/work/workflows')) {
        if (searchParams.get('lightweight') === 'true')
          return json([{ id: 'synthetic-run', name: '新建车牌任务', created_at: source.created_at, steps: ['四角点识别'] }]);
        if (poll++ > 0) {
          const detail=searchParams.get('detail_job_id')==='plate' ? {
            page:1,items:[{id:'fixture',original_name:'fixture-plate.jpg',status:'pending',attempt:0}]
          } : {};
          const counts = poll === 2 ? { pending: 6082 } : { completed: 10, running: 2, pending: 6070 };
          return json([{ id: 'synthetic-run', name: '新建车牌任务', steps: [{
            id: 'plate', operation: 'plate_ocr', total: 6082, counts, ...detail, created_at: source.created_at
          }, {
            id: 'stopped', operation: 'filter', total: 100, counts: { completed: 20, pending: 80 },
            workflow_cancelled: true, created_at: source.created_at
          }] }]);
        }
        pendingProgress = route;
        return;
      }
      if (pathname.endsWith('/work/workflows/synthetic-run')) return json({
        name:'新建车牌任务', created_at:source.created_at, image_kind:'originals',
        steps:[{id:'keypoints',operation:'preannotate_keypoints',model_name:'旧模型',model_revision:3,
          keypoint_names:['根部'],keypoint_mode:'full_image',keypoint_expansion:.33,overwrite_keypoints:true}]
      });
      if (pathname === '/api/projects/synthetic')
        return json({ id: 'synthetic', project_name: '隔离项目', task_type: 'detection' });
      if (pathname === '/api/assets') return route.fulfill({
        json: { items: [], total: 6082 }, headers: { 'x-asset-work-filter': '1' }
      });
      if (pathname.endsWith('/input-sources')) {
        if (searchParams.get('lightweight') !== 'true') {
          counts++;
          return; // Keep all-output counts pending for the entire test.
        }
        if (searchParams.get('selected_id') === source.id) {
          selected++;
          return json({ items: [], selected: source, has_more: false });
        }
        menus++;
        return json({ items: [source], selected: null, has_more: false });
      }
      return json([]);
    });
    await page.goto('http://127.0.0.1:3184/annotations?project_id=synthetic&prepare=1&source_job_id=' + source.id);
    await page.getByText('匹配 6,082 张').waitFor();
    const start = page.getByRole('button', { name: '启动工作流' });
    const trial = page.getByRole('button', { name: /样本试运行/ });
    await page.getByText(/历史工作流 · 第 2 步/).first().waitFor();
    assert.equal(selected, 1);
    assert.equal(menus, 0);
    for (let i = 0; i < 2; i++) {
      await page.locator('#wf-source-select').click();
      await page.getByText('第 2 步 · 筛选结果', { exact: true }).first().waitFor();
      await page.waitForTimeout(1000);
      await page.keyboard.press('Escape');
      assert(await start.isEnabled() && await trial.isEnabled());
    }
    assert.equal(menus, 1);
    assert.equal(counts, 1);
    assert.equal(selected, 1);
    await page.getByRole('combobox', { name: '载入工作流模板' }).click();
    await page.getByText('车牌测试模板', { exact: true }).click();
    const submitted = page.waitForRequest(req => req.method() === 'POST' && req.url().endsWith('/work/workflows'));
    await start.click();
    const body = (await submitted).postDataJSON();
    assert.equal(body.source_job_id, source.id);
    assert.equal(body.steps[0].operation, 'plate_ocr');
    await page.getByText('新建车牌任务').waitFor();
    await page.getByText('四角点识别').waitFor();
    assert.equal(await page.getByText('暂无工作流记录').count(), 0);
    await pendingProgress.fulfill({ status: 503, json: { detail: '模拟统计失败' } });
    await page.getByText(/工作流进度读取失败/).waitFor();
    assert(await page.getByText('新建车牌任务').isVisible());
    assert.equal(await page.getByText('暂无工作流记录').count(), 0);
    await page.getByRole('button', { name: /重\s*试/ }).first().click();
    await page.getByText('排队中', { exact: true }).waitFor();
    await page.getByText('已停止', { exact: true }).waitFor();
    await page.getByText(/保留队列 80/).waitFor();
    await page.getByText('执行中', { exact: true }).waitFor();
    await page.getByText(/张.*分钟.*当前队列预计剩余/).first().waitFor();
    let duplicates=0;
    page.on('request',req=>{if(new URL(req.url()).pathname.endsWith('/work/jobs/plate'))duplicates++;});
    await page.getByRole('button',{name:'查看明细',exact:true}).first().click();
    await page.getByText('fixture-plate.jpg',{exact:true}).waitFor();
    await page.waitForRequest(req=>new URL(req.url()).searchParams.get('detail_job_id')==='plate');
    assert.equal(duplicates,0,'列表与明细共用一次刷新');
    await page.getByRole('button',{name:'关闭明细'}).click();
    await page.getByText('新建车牌任务',{exact:true}).first().click();
    const dialog = page.getByRole('dialog');
    const node = dialog.getByRole('button',{name:/步骤 1/});
    assert.match(await node.innerText(),/旧模型.*V3/);
    assert.doesNotMatch(await dialog.innerText(),/待配置模型/);
    await node.click();
    await dialog.getByText('根部',{exact:true}).first().waitFor();
    await dialog.getByText('整图',{exact:true}).first().waitFor();
  } finally {
    await browser.close();
  }
})();
