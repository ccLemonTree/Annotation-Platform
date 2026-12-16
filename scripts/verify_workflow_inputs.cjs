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
  models.push({...models[0],id:'offline',name:'离线检测模型',revision:1,connection_check:{status:'offline',checked_revision:1}});
  const outputs=[
    ['批量处理','图像基础规则过滤',6130,'img_filter'],
    ['安全帽佩戴状态标注与审核','检测并裁剪人员',10077,'crop'],
    ['安全帽佩戴状态标注与审核','头部框预标注',10077,'preannotate'],
    ['安全帽佩戴状态标注与审核','AI 审核佩戴状态',10077,'ai_review'],
  ].map(([workflow_name,title,output_count,operation],i)=>({
    id:'step'+i,workflow_id:i?'run1':'run0',workflow_name,title,step:i?i-1:0,operation,output_count,
    target_labels:i===1?['person']:[],created_at:i?'2026-12-14T10:04:05Z':'2026-12-15T09:31:16Z',
    disabled_reason:i===3?'请等待来源任务完成':null,
  }));
  const older=Array.from({length:21},(_,i)=>({...outputs[0],id:'older'+i,workflow_id:'old-run'+i,output_count:i+1,
    workflow_name:'历史清洗',title:'早期步骤'+i,created_at:new Date(Date.UTC(2026,10,30-i)).toISOString()}));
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
    else if(p==='/api/workflow-templates')json=[{id:'custom',name:'自定义流程',steps:[
      {node_key:'custom1',operation:'crop',title:'自定义裁剪',confidence:.72},
      {node_key:'custom2',operation:'img_filter',title:'图片筛选',img_filter_config:{min_width:64}},
    ]}];
    else if(p.endsWith('/workflow-model'))json={model_id:'model2'};
    else if(p.endsWith('/work/input-sources')){
      const all=[...outputs,...older];
      const matches=all.filter(row=>(row.workflow_name+row.title).includes(q.q||''));
      const offset=(Number(q.page)-1)*20;
      json={items:matches.slice(offset,offset+20),has_more:matches.length>offset+20,
        selected:all.find(row=>row.id===q.selected_id)||null};
    }
    else if(p==='/api/assets')json={items:[asset(2)],total:q.work_job_id==='step0'?
      (q.annotation_filter==='unannotated_or_ai_empty'?2870:6130):
      q.annotation_filter==='unannotated'?3:q.annotation_filter==='unannotated_or_ai_empty'?5:12};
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
    const editor=origin+'/annotations?project_id='+projectId+'&prepare=1';
    await page.goto(editor);
    const source=page.getByRole('combobox',{name:'输入图片',exact:true});
    const dropdown=page.locator('.ant-select-dropdown:visible');
    await page.setViewportSize({width:1530,height:1160});
    await source.click();
    await dropdown.getByText('输出 6,130 张').waitFor();
    await dropdown.getByText(/安全帽佩戴状态标注与审核/).waitFor();
    await dropdown.getByText(/请等待来源任务完成/).waitFor();
    await dropdown.screenshot({path:path.resolve(__dirname,'../output/playwright/workflow-sources.png'),animations:'disabled'});
    await source.fill('历史清洗');
    await dropdown.getByText('第 1 步 · 早期步骤19',{exact:true}).waitFor();
    assert.equal(await dropdown.getByText(/已有任务输出 · 历史清洗/).count(),20);
    await dropdown.evaluate(el=>{
      const list=Array.from(el.querySelectorAll('*')).find(x=>x.scrollHeight>x.clientHeight+30 && ['auto','scroll'].includes(getComputedStyle(x).overflowY));
      if(!list)throw Error('missing scrollable menu');
      list.scrollTop=list.scrollHeight;
    });
    await dropdown.getByText('第 1 步 · 早期步骤20',{exact:true}).waitFor();
    checks.push('pagination loads older steps and keeps separate runs with identical names');
    await source.fill('安全帽佩戴');
    await dropdown.getByText('输出 6,130 张').waitFor({state:'hidden'});
    await dropdown.getByText(/头部框预标注/).waitFor();
    await source.fill('规则过滤');
    await dropdown.getByText(/图像基础规则过滤/).click();
    await page.getByText('匹配 6,130 张',{exact:true}).waitFor();
    await choose('输入标注状态','未标注 + AI 未检出');
    const count=page.getByText('匹配 2,870 张',{exact:true});
    await count.waitFor();
    assert.equal(await button('改用目标检测预标注').count(),0);
    const picker=page.getByRole('combobox',{name:'补标模型',exact:true});
    const node=page.locator('.wf-node-card').filter({hasText:'目标检测预标注'});
    await node.getByText(/待配置模型/).waitFor();
    const rect=async loc=>loc.evaluate(el=>{
      const {left,right,top,bottom}= (el.closest('.ant-select')||el).getBoundingClientRect();
      return {left,right,top,bottom};
    });
    const statusBox=await rect(page.getByRole('combobox',{name:'输入标注状态'}));
    const countBox=await rect(count),modelBox=await rect(picker);
    assert.ok(countBox.left>=statusBox.right && countBox.left-statusBox.right<30);
    assert.ok(modelBox.left>=countBox.right && modelBox.left-countBox.right<30);
    assert.ok(Math.abs(statusBox.top-modelBox.top)<5);
    assert.ok((await rect(page.getByText(/处理未标注图片和待审核的 AI 空框/))).top>=modelBox.bottom);
    await picker.click();
    assert.equal(await dropdown.getByText('编排模型',{exact:true}).count(),0);
    await dropdown.locator('.ant-select-item-option-disabled').filter({hasText:'离线检测模型'}).waitFor();
    await dropdown.getByText('原检测模型',{exact:true}).click();
    await node.getByText(/原检测模型/).waitFor();
    await node.click();
    await choose('步骤推理模型','新检测模型');
    await page.locator('.ant-drawer-close').click();
    await page.getByRole('dialog').waitFor({state:'hidden'});
    await page.locator('.ant-select').filter({has:picker}).getByText('新检测模型',{exact:true}).first().waitFor();
    await node.getByText(/新检测模型/).waitFor();
    checks.push('automatic preannotation, aligned controls, offline model disabled and two-way model sync');
    await page.evaluate(()=>window.scrollTo(0,0));
    await page.waitForTimeout(300);
    await capture('workflow-supplement');
    await page.getByRole('button',{name:/样本试运行/}).click();
    await button('开始试运行').click();
    await page.getByText(/本次抽样/).waitFor();
    await page.getByRole('dialog').getByRole('button',{name:/^关\s*闭$/}).last().click();
    await page.getByRole('button',{name:/启动工作流/}).click();
    await page.waitForURL('**/*tool=history*');
    for(const suffix of ['/dry-run','/work/workflows']){
      const {body}=writes.findLast(r=>r.p.endsWith(suffix));
      assert.equal(body.source_job_id,'step0');
      assert.equal(body.steps[0].operation,'preannotate');
      assert.equal(body.input_filter.status,'unannotated_or_ai_empty');
      assert.equal(body.image_kind,'all');
    }
    checks.push('name and step search, output counts, filtered trial and launch share the selected source');
    await page.goto(editor+'&source_job_id=step0');
    await page.getByText('匹配 6,130 张',{exact:true}).waitFor();
    await page.getByText(/批量处理 · 第 1 步 · 图像基础规则过滤/).first().waitFor();
    await page.setViewportSize({width:850,height:920});
    await source.click();
    await dropdown.getByText('输出 6,130 张').waitFor();
    assert.ok(await dropdown.evaluate(el=>el.getBoundingClientRect().right<=innerWidth+1));
    checks.push('history link preserves the selected step on a narrow screen');
    await page.keyboard.press('Escape');
    await choose('输入标注状态','AI 未检出（待审核）');
    await picker.waitFor();
    assert.ok((await rect(picker)).right<=850);
    await choose('输入标注状态','全部状态');
    await page.locator('.wf-node-title').filter({hasText:'检测切图'}).click();
    const mapping=page.getByRole('checkbox',{name:'将原图已有标注映射到切图'});
    await mapping.check();
    const retention=page.getByRole('spinbutton',{name:/最小框保留面积/});
    assert.equal(await retention.inputValue(),'80');
    await retention.fill('90');
    await retention.blur();
    assert.equal(await page.getByRole('checkbox',{name:/将检测框同时映射/}).isChecked(),false);
    await page.getByLabel('节点显示名称').fill('自定义切图');
    await page.locator('.ant-drawer-close').click();
    await page.getByRole('dialog').waitFor({state:'hidden'});
    await choose('输入标注状态','未标注');
    await page.locator('.wf-node-title').filter({hasText:'自定义切图'}).click();
    assert.equal(await mapping.isChecked(),true);
    assert.equal(await retention.inputValue(),'90');
    await page.locator('.ant-drawer-close').click();
    await page.getByRole('dialog').waitFor({state:'hidden'});
    checks.push('inherited crop boxes retain threshold independently of source writeback');
    assert.equal(await picker.count(),0);
    await choose('载入工作流模板','自定义流程');
    await choose('输入标注状态','未标注 + AI 未检出');
    await page.locator('.wf-node-title').filter({hasText:'自定义裁剪'}).waitFor();
    await page.locator('.wf-node-title').filter({hasText:'图片筛选'}).waitFor();
    assert.equal(await picker.count(),0);
    checks.push('narrow layout and untouched default reset, custom nodes and templates stay intact');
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
