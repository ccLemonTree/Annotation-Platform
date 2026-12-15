// Local production build, fixture API only. No writes reach the backend.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

async function verify(page, origin) {
  assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
  const projectId='a0000000-0000-4000-8000-000000000001';
  const project={id:projectId,project_name:'检测补标验收',task_type:'detection',status:'active',
    label_schema:{labels:['person'],keypoints:['nose'],annotation_scope:'crops'},total_assets:12};
  const user={id:1,tenant_id:1,username:'fixture',role:'admin'};
  const asset=i=>({id:'b0000000-0000-4000-8000-00000000000'+i,original_name:'crop'+i+'.png',project_id:projectId,
    source_type:'model_crop',device_info:{uploaded_crop:true},width:64,height:48,annotation_status:'pending'});
  const models=['原检测模型','新检测模型','编排模型'].map((name,i)=>({id:'model'+i,name,enabled:true,
    kind:i===2?'caption':'detection',protocol:i===2?'openai_chat':'model_service',endpoint:'/detect',labels:['person'],label_mapping:{}}));
  const checks=[],errors=[],reads=[],writes=[];
  page.on('pageerror',e=>errors.push(e.message));
  page.setDefaultTimeout(6500);
  await page.addInitScript(user=>{
    localStorage.setItem('token','fixture-only');
    localStorage.setItem('user',JSON.stringify(user));
  },user);
  await page.route('**/api/**',async route=>{
    const req=route.request(),u=new URL(req.url()),p=u.pathname,q=Object.fromEntries(u.searchParams);
    const headers={'X-Annotation-Input-Filter':'1','X-Annotation-Label-Filter':'1','X-Asset-Work-Filter':'1'};
    if(req.method()!=='GET')writes.push({p,body:req.postDataJSON()});else reads.push({p,q});
    let json=[];
    if(p==='/api/auth/me')json=user;
    else if(p==='/api/projects')json={items:[project],total:1};
    else if(p==='/api/projects/'+projectId)json=project;
    else if(p==='/api/model-services')json=models;
    else if(p.endsWith('/workflow-model'))json={model_id:'model2'};
    else if(p==='/api/assets')json={items:[asset(2)],total:q.annotation_filter==='unannotated'?3:q.annotation_filter==='unannotated_or_ai_empty'?5:12};
    else if(p.endsWith('/neighbors'))json={total:q.annotation_filter==='unannotated'?3:12,position:1,matched:true,next_id:asset(3).id};
    else if(p.endsWith('/content'))return route.fulfill({contentType:'image/png',body:Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a9WQAAAAASUVORK5CYII=','base64')});
    else if(p.startsWith('/api/assets/b0'))json=asset(p.slice(-1));
    else if(p==='/api/annotations')json={items:[],total:0};
    else if(p.endsWith('/ai/chat'))json={action:'apply_workflow',reply:'已选择模型补标',workflow:{
      name:'补标',summary:'补标候选',image_kind:'crops',input_filter:{status:'unannotated_or_ai_empty'},
      steps:[{node_key:'detect1',operation:'preannotate',model_id:'model1',title:'换模型预标注'}],edges:[],warnings:[]}};
    else if(p.endsWith('/dry-run'))json={sample_count:0,samples:[],nodes:[]};
    else if(p.endsWith('/work/workflows')&&req.method()==='POST')json={id:'new'};
    return route.fulfill({json,headers});
  });
  const button=name=>page.getByRole('button',{name,exact:true});
  const choose=async (name,label)=>{
    await page.getByRole('combobox',{name,exact:true}).click();
    await page.locator('.ant-select-dropdown:visible .ant-select-item-option-content').getByText(label,{exact:true}).or(
      page.locator('.ant-select-dropdown:visible .ant-select-item-option-content').filter({hasText:label})).first().click();
  };
  fs.mkdirSync(path.resolve(__dirname,'../output/playwright'),{recursive:true});
  const capture=async name=>page.screenshot({path:path.resolve(__dirname,'../output/playwright/'+name+'.png')});
  try {
    await page.setViewportSize({width:1600,height:950});
    await page.goto(origin+'/annotate/'+asset(1).id+'?image_kind=crops&label=person');
    await page.getByRole('img',{name:'检测画框区域'}).waitFor();
    await choose('筛选审核状态','未标注');
    await button('换模型补标').waitFor();
    await page.waitForURL('**/annotate/'+asset(2).id+'?**');
    const current=new URL(page.url()).searchParams;
    assert.equal(current.get('annotation_filter'),'unannotated');
    assert.equal(current.has('label'),false);
    assert.equal(current.get('image_kind'),'crops');
    await button('下一张').click();
    await page.waitForURL('**/annotate/'+asset(3).id+'?**');
    await page.getByRole('img',{name:'检测画框区域'}).waitFor();
    assert.ok(reads.some(r=>r.p.endsWith('/neighbors')&&r.q.annotation_filter==='unannotated'));
    checks.push('unannotated crop queue clears incompatible labels and retains filter on next');
    await capture('workflow-workbench-filter');
    await button('换模型补标').click();
    await page.getByText('匹配 3 张',{exact:true}).waitFor();
    await page.locator('.wf-node-title').getByText('目标检测预标注',{exact:true}).or(page.locator('.wf-node-title').filter({hasText:'目标检测预标注'})).first().waitFor();
    await page.locator('.wf-node-title').filter({hasText:'目标检测预标注'}).click();
    await choose('步骤推理模型','原检测模型');
    await page.locator('.ant-drawer-close').click();
    await page.getByRole('dialog').waitFor({state:'hidden'});
    await page.locator('.wf-node-card').filter({hasText:'原检测模型'}).first().waitFor();
    await choose('输入标注状态','未标注 + AI 未检出');
    await page.getByText('匹配 5 张',{exact:true}).waitFor();
    await choose('输入标注状态','未标注');
    await page.getByText('匹配 3 张',{exact:true}).waitFor();
    checks.push('manual status and detector selection refresh the count');
    const prompt=page.getByLabel('向 AI 助手提问或描述工作流需求');
    await prompt.fill('只对未标注和 AI 未检出的裁剪图换模型补标');
    await prompt.press('Control+Enter');
    await page.getByText('匹配 5 张',{exact:true}).waitFor();
    const chat=writes.find(r=>r.p.endsWith('/ai/chat')).body.current_workflow;
    assert.equal(chat.input_filter.status,'unannotated');
    assert.equal(chat.image_kind,'crops');
    assert.equal(chat.steps[0].model_id,'model0');
    await page.getByRole('button',{name:/撤回 AI 修改/}).click();
    await page.getByText('匹配 3 张',{exact:true}).waitFor();
    await button('再次应用此方案').click();
    await page.getByText('匹配 5 张',{exact:true}).waitFor();
    checks.push('AI receives input filters, undo and reapply refresh counts');
    await capture('workflow-inputs');
    await page.getByRole('button',{name:/样本试运行/}).click();
    await button('开始试运行').click();
    await page.getByText(/本次抽样/).waitFor();
    await page.getByRole('dialog').getByRole('button',{name:/^关\s*闭$/}).last().click();
    await page.getByRole('button',{name:/启动工作流/}).click();
    await page.waitForURL('**/*tool=history*');
    for(const suffix of ['/dry-run','/work/workflows']){
      const {body}=writes.find(r=>r.p.endsWith(suffix));
      assert.equal(body.input_filter.status,'unannotated_or_ai_empty');
      assert.equal(body.image_kind,'crops');
      assert.equal(body.steps[0].model_id,'model1');
    }
    checks.push('trial and launch use identical scope and selected replacement model');
    return {checks,errors};
  } catch(error){
    await capture('workflow-inputs-failed');
    console.error(page.url(),errors,(await page.locator('body').innerText()).slice(-450));
    throw error;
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
      fs.writeFileSync(path.resolve(__dirname, '../output/playwright/workflow-inputs-verification.json'), JSON.stringify(result, null, 2));
      console.log(JSON.stringify(result, null, 2));
    } finally { await browser.close(); }
  })().catch(error => { console.error(error); process.exitCode = 1; });
}
