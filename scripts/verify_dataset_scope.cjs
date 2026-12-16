// Local production build and fixtures only. Never create an actual snapshot.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

async function verify(page,origin){
  assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
  const user={id:1,role:'admin',username:'fixture',tenant_id:1};
  const project={id:'a0000000-0000-4000-8000-000000000001',project_name:'安全帽优化',task_type:'detection',
    total_assets:13331,annotated_count:10077,reviewed_count:3102,label_schema:{labels:['已戴安全帽','未戴安全帽']}};
  const job='7c674872-0000-4000-8000-000000000001';
  const reads=[],writes=[],errors=[],checks=[];
  const root=path.resolve(__dirname,'../output/playwright');
  fs.mkdirSync(root,{recursive:true});
  page.setDefaultTimeout(6500);
  page.on('pageerror',e=>errors.push(e.message));
  await page.addInitScript(u=>{localStorage.setItem('token','fixture');localStorage.setItem('user',JSON.stringify(u));},user);
  await page.route('**/api/**',async route=>{
    const req=route.request(),url=new URL(req.url()),p=url.pathname,q=Object.fromEntries(url.searchParams);
    if(req.method()==='GET')reads.push({p,q});else writes.push({p,body:req.postDataJSON()});
    let json=[];
    if(p==='/api/auth/me')json=user;
    else if(p==='/api/projects')json={items:[project],total:1};
    else if(p==='/api/projects/'+project.id)json=project;
    else if(p.endsWith('/annotation-scopes'))json=[{name:'批量处理',id:job,operation:'img_filter',title:'图像基础规则过滤',step:0}];
    else if(p.endsWith('/stats')){
      if(q.work_job_id==='bad')return route.fulfill({status:404,json:{detail:'无效任务'}});
      const stats=q.work_job_id?{total_assets:6130,annotated_count:6130,reviewed_count:2361,pending_count:3769,unmapped_count:4,unmapped_asset_id:'crop-one'}:
        {total_assets:13331,annotated_count:10077,reviewed_count:3102,pending_count:6975};
      json={...stats,work_job_id:q.work_job_id,image_kind:q.image_kind,rejected_count:0};
    }
    else if(p==='/api/annotations')json={items:[],total:0};
    else if(p.endsWith('/progress'))json={remaining:3769,reviewers:[],claimed:0};
    else if(p.endsWith('/summary'))json={labels:project.label_schema.labels,all:{images:6130,images_by_label:{}},approved:{images:2361,images_by_label:{'已戴安全帽':1987,'未戴安全帽':374}}};
    else if(p.endsWith('/splits/preview'))json={scope_total:6130,excluded_counts:{pending:3769},review_counts:{approved:2361},
      images_by_split:{train:1889,val:236,test:236},labels_by_split:{train:{'已戴安全帽':1589,'未戴安全帽':300},val:{'已戴安全帽':199,'未戴安全帽':37},test:{'已戴安全帽':199,'未戴安全帽':37}},excluded_asset_ids:Array(3769).fill('fixture'),preview_token:'fixture',can_freeze:true};
    else if(p.endsWith('/snapshots/jobs')&&req.method()==='POST')json={id:'fixture'};
    else if(p.endsWith('/catalog'))json={};
    else if(p.endsWith('/runs')||p.includes('repository'))json={items:[],total:0};
    return route.fulfill({json});
  });
  const scope=page.getByRole('region',{name:'标注与冻结范围'});
  const button=name=>page.getByRole('button',{name,exact:true});
  const stage=name=>page.getByRole('navigation',{name:'项目导航'}).getByRole('link',{name});
  const params=new URLSearchParams({project_id:project.id,work_job_id:job,image_kind:'crops',label:'已戴安全帽',
    annotation_source:'manual',q:'abc',review_status:'pending',kind:'detection'});
  try{
    await page.setViewportSize({width:1500,height:950});
    await page.goto(origin+'/annotations?'+params);
    await scope.getByText('2,361',{exact:true}).waitFor();
    assert.equal(await scope.getByText('6,130',{exact:true}).count(),2);
    assert.equal(await scope.getByText('13,331').count(),0);
    const stats=reads.find(r=>r.p.endsWith('/stats')).q;
    assert.deepEqual(stats,{scope:'annotation',work_job_id:job,image_kind:'crops'});
    const list=reads.find(r=>r.p==='/api/annotations').q;
    assert.equal(list.q,'abc');assert.equal(list.work_job_id,job);assert.equal(list.image_kind,'crops');
    await page.getByText(/范围待审/).waitFor();
    assert.equal(reads.find(r=>r.p.endsWith('/progress')).q.work_job_id,job);
    await page.screenshot({path:path.join(root,'scope-review.png')});
    checks.push('scoped annotation and progress counters, temporary filters only on the list');
    await stage('导出与训练').click();
    await button('导出 / 冻结数据集').waitFor();
    const expected={work_job_id:job,image_kind:'crops'};
    assert.deepEqual(Object.fromEntries(new URL(page.url()).searchParams),expected);
    await scope.getByText('2,361',{exact:true}).waitFor();
    await scope.getByText(/4 张图片的 YOLO 类别未映射/).waitFor();
    await scope.getByText(/含待审核且类别已映射 6,126 张/).waitFor();
    const fix=new URL(await scope.getByRole('link',{name:'查看图片并设置类别'}).getAttribute('href'),origin);
    assert.equal(fix.pathname,'/annotate/crop-one');
    assert.equal(fix.searchParams.get('work_job_id'),job);
    assert.equal(fix.searchParams.get('image_kind'),'crops');
    await button('导出 / 冻结数据集').click();
    await page.getByText(/按审核条件可用 2,361 张/).waitFor();
    assert.deepEqual(reads.find(r=>r.p.endsWith('/summary')).q,expected);
    await button('预览当前划分').click();
    await page.getByText(/纳入 2,361 张 · 排除 3,769 张/).waitFor();
    await page.getByRole('dialog').screenshot({path:path.join(root,'scope-preview.png')});
    await button('仅冻结').click();
    await page.getByRole('dialog').waitFor({state:'hidden'});
    for(const suffix of ['/splits/preview','/snapshots/jobs']){
      const body=writes.find(r=>r.p.endsWith(suffix)).body;
      assert.equal(body.approved_only,true);assert.equal(body.work_job_id,job);assert.equal(body.image_kind,'crops');
      for(const key of ['review_status','annotation_source','q','label','kind'])assert.ok(!(key in body));
    }
    assert.equal(writes.at(-1).body.preview_token,'fixture');
    checks.push('freeze preview and snapshot submission have identical scope and only approved by default');
    await stage('标注与审核').click();
    await scope.getByText('2,361',{exact:true}).waitFor();
    await button('切换到全部项目图片').click();
    await scope.getByText('13,331',{exact:true}).waitFor();
    assert.equal(await scope.getByText(/类别未映射/).count(),0);
    assert.equal(new URL(page.url()).searchParams.has('work_job_id'),false);
    await page.getByRole('combobox',{name:'图片范围',exact:true}).click();
    await page.locator('.ant-select-dropdown:visible .ant-select-item-option-content').filter({hasText:'图像基础规则过滤'}).click();
    await scope.getByText('2,361',{exact:true}).waitFor();
    await page.setViewportSize({width:815,height:950});
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
    await page.goto(origin+'/annotations?project_id='+project.id+'&work_job_id=bad');
    await page.getByText(/当前范围统计读取失败/).waitFor();
    assert.equal(await scope.getByText('13,331').count(),0);
    checks.push('round trip, switching scopes, narrow width and no whole-project fallback on invalid job');
    return {checks,errors};
  }catch(e){
    console.error(errors,(await page.locator('body').innerText()).slice(0,540));
    await page.screenshot({path:path.join(root,'scope-error.png')});
    throw e;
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
      fs.writeFileSync(path.resolve(__dirname, '../output/playwright/dataset-scope-verification.json'), JSON.stringify(result, null, 2));
      console.log(JSON.stringify(result, null, 2));
    } finally { await browser.close(); }
  })().catch(error => { console.error(error); process.exitCode = 1; });
}
