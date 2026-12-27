// Local build only. All API requests are intercepted, including the delete preview.
const assert = require('node:assert/strict');
const path = require('node:path');
const fs = require('node:fs');
const origin = process.argv[2];
assert.match(origin, /^http:\/\/127\.0\.0\.1:\d+$/);
let chromium;
try { ({chromium}=require('playwright')); }
catch { ({chromium}=require(path.join(process.env.USERPROFILE,'.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright'))); }

async function verify(page) {
  const reads=[], errors=[], checks=[], deletes=[];
  let confirmScope=true;
  page.setDefaultTimeout(5000);
  page.on('pageerror',e=>errors.push(e.message));
  await page.addInitScript(()=>{localStorage.setItem('token','fixture');localStorage.setItem('user',JSON.stringify({id:1,role:'admin',username:'fixture'}));});
  await page.route('**/api/**', async route=>{
    const req=route.request(), url=new URL(req.url()), p=url.pathname, q=Object.fromEntries(url.searchParams);
    if(req.method()==='POST'&&p==='/api/assets/selection/delete'){
      deletes.push({q,confirmation:req.postDataJSON()});
      return route.fulfill({json:{affected_count:21}});
    }
    if(req.method()==='POST'&&p==='/api/batch/assets/delete'){
      deletes.push({q,ids:req.postDataJSON()});
      return route.fulfill({json:{affected_count:req.postDataJSON().length}});
    }
    if(req.method()!=='GET'){errors.push('unexpected write '+p);return route.abort();}
    const headers={'X-Annotation-Label-Filter':'1','X-Asset-Work-Filter':'1','X-Asset-Source-Filter':'1'};
    if(confirmScope)headers['X-Annotation-Input-Filter']='1';
    let json=[];
    if(p==='/api/auth/me')json={id:1,role:'admin',username:'fixture'};
    if(p.startsWith('/api/projects/'))json={id:p.split('/')[3],project_name:'检测项目',task_type:p.endsWith('/cls')?'classification':'detection',label_schema:{labels:['person']}};
    if(p.endsWith('/content'))return route.fulfill({contentType:'image/svg+xml',body:'<svg xmlns="http://www.w3.org/2000/svg" width="64" height="48"><rect width="64" height="48" fill="teal"/></svg>'});
    if(p==='/api/assets'||p==='/api/assets/selection'){
      reads.push({p,q});
      const negative=q.annotation_filter==='negative', total=negative?21:43;
      const ids=Array.from({length:total},(_,i)=>(negative?'negative':'regular')+'-'+(i+1));
      const offset=(Number(q.page||1)-1)*20;
      json=p.endsWith('/selection')?{preview_token:'a'.repeat(64),total}:{total,items:ids.slice(offset,offset+20).map(id=>({
        id,project_id:'demo',source_type:'model_crop',original_name:id+'.svg',width:64,height:48,
        created_at:'2026-12-15T00:00:00Z',annotation_status:'reviewed',file_size:100,
      }))};
    }
    await route.fulfill({headers,json}).catch(()=>{});
  });
  await page.setViewportSize({width:1480,height:950});
  await page.goto(origin+'/projects/demo/images?work_job_id=job1&image_kind=crops');
  await page.getByText('筛选与批量管理',{exact:true}).click();
  const toggle=page.getByRole('checkbox',{name:'仅负样本',exact:true});
  assert.equal(await toggle.count(),1,'missing negative filter');
  const label=page.getByRole('combobox',{name:'筛选标注标签'});
  await label.click();
  await page.locator('.ant-select-dropdown:visible .ant-select-item-option-content').filter({hasText:'person'}).click();
  const device=page.getByLabel('图片来源设备');
  await device.fill('cam-A');await device.press('Enter');
  await page.locator('.ant-pagination-item-2').click();
  await page.getByText('regular-21.svg',{exact:true}).waitFor();
  await page.locator('tr[data-row-key="regular-21"] .ant-checkbox-input').check();
  await page.getByRole('button',{name:'删除选中图片（1）'}).waitFor();
  await toggle.check();
  await page.getByText('negative-1.svg',{exact:true}).waitFor();
  assert.equal(await label.isDisabled(),true);
  assert.equal(await page.getByRole('button',{name:'删除选中负样本（0）'}).isDisabled(),true);
  const link=await page.getByRole('link',{name:'标注 / 审核'}).first().getAttribute('href');
  assert.ok(link.includes('annotation_filter=negative')&&link.includes('work_job_id=job1')&&link.includes('image_kind=crops'));
  checks.push('filter resets page, clears selection and conflicting label, links into negative queue');
  fs.mkdirSync('output/playwright',{recursive:true});
  await page.evaluate(()=>window.scrollTo(0,0));
  await page.screenshot({path:'output/playwright/project-negative-filter.png',animations:'disabled'});
  await page.locator('tr[data-row-key="negative-20"]').scrollIntoViewIfNeeded();
  await page.getByRole('button',{name:'预览 negative-20.svg',exact:true}).click();
  await page.getByText('20 / 21',{exact:true}).waitFor();
  await page.keyboard.press('ArrowRight');
  await page.getByText('21 / 21',{exact:true}).waitFor();
  await page.keyboard.press('Escape');
  await page.getByText('21 / 21',{exact:true}).waitFor({state:'hidden'});
  const filterDelete=page.getByRole('button',{name:'删除筛选出的负样本',exact:true});
  await filterDelete.click();
  const modal=page.getByRole('dialog');
  await modal.getByText(/共 21 张图片/).waitFor();
  assert.match(await modal.innerText(),/负样本/);
  await modal.getByRole('button',{name:/取\s*消/}).click();
  await modal.waitFor({state:'hidden'});
  const requests=reads.slice(reads.findIndex(r=>r.q.annotation_filter==='negative'));
  assert.ok(requests.some(r=>r.q.page==='2')&&requests.some(r=>r.p.endsWith('/selection')));
  for(const {q} of requests){
    assert.equal(q.annotation_filter,'negative');assert.equal(q.label,undefined);
    assert.equal(q.image_kind,'crops');assert.equal(q.work_job_id,'job1');assert.equal(q.device_name,'cam-A');
  }
  checks.push('preview across pages and selection use exactly the same filter');
  await page.locator('tr[data-row-key="negative-1"] .ant-checkbox-input').check();
  await page.getByRole('button',{name:'删除选中负样本（1）'}).click();
  await modal.getByRole('button',{name:'确认批量删除'}).click();
  await modal.waitFor({state:'hidden'});
  await filterDelete.click();
  await modal.getByRole('button',{name:'确认删除筛选出的负样本'}).click();
  await modal.waitFor({state:'hidden'});
  const q={negative_project_id:'demo'};
  await page.locator('tr[data-row-key="negative-2"]').getByRole('button',{name:'删除负样本'}).click();
  await modal.getByRole('button',{name:/确\s*认/}).click();
  await modal.waitFor({state:'hidden'});
  const range={...requests.find(r=>r.p.endsWith('/selection')).q};
  assert.equal(range.preview,'true');
  delete range.preview;
  assert.deepEqual(deletes,[{q,ids:['negative-1']},{q:range,confirmation:{preview_token:'a'.repeat(64)}},{q,ids:['negative-2']}]);
  checks.push('selected and cross-page negative deletion payloads');
  confirmScope=false;
  await filterDelete.click();
  await modal.getByText(/读取全部图片失败/).waitFor();
  assert.ok(await modal.getByRole('button',{name:'确认删除筛选出的负样本'}).isDisabled());
  await modal.getByRole('button',{name:/取\s*消/}).click();
  await modal.waitFor({state:'hidden'});
  await toggle.uncheck();
  await page.getByText('regular-1.svg',{exact:true}).waitFor();
  assert.equal(reads.at(-1).q.annotation_filter,undefined);
  await toggle.check();
  await page.getByText(/图片列表读取失败/).waitFor();
  assert.equal(await page.getByText('regular-1.svg',{exact:true}).count(),0);
  checks.push('unconfirmed lists and batch ranges fail closed');
  await page.goto(origin+'/projects/cls/images');
  await page.getByText('筛选与批量管理',{exact:true}).click();
  assert.equal(await toggle.count(),0);
  assert.deepEqual(errors,[]);
  checks.push('detection only, mocked writes only');
  console.log(checks);
}
(async()=>{
  const browser=await chromium.launch({channel:'msedge',headless:true});
  try { await verify(await browser.newPage()); }
  finally { await browser.close(); }
})().catch(e=>{console.error(e);process.exitCode=1;});
