// Fixture-only review hand-off. Deliberately delay neighbors past the time to the next review.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

async function verify(page,origin) {
  assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
  const errors=[],checks=[],reviews=[],claims=[],reads=[],images=[],times=[];
  const user={id:1,username:'fixture',role:'annotator',tenant_id:1};
  const project={id:'p1',project_name:'协同审核',task_type:'detection',label_schema:{labels:['smoke']}};
  const asset=id=>({id,project_id:'p1',source_type:'upload',original_name:id+'.png',width:64,height:48,format:'PNG'});
  const annotation=id=>({id:'version-'+id,asset_id:id,version:1,is_latest:true,review_status:'pending',annotation_source:'auto',
    annotation_data:{boxes:id==='a2'?[]:[{x:3,y:4,width:10,height:8,label:'smoke'}],negative:id==='a2'}});
  const sleep=ms=>new Promise(r=>setTimeout(r,ms));
  page.on('pageerror',e=>errors.push(e.message));
  page.setDefaultTimeout(5500);
  await page.addInitScript(user=>{
    localStorage.setItem('user',JSON.stringify(user));localStorage.setItem('token','fixture');
  },user);
  await page.route('**/api/**',async route=>{
    const req=route.request(),u=new URL(req.url()),p=u.pathname,id=p.split('/')[3];
    let json=[];
    if(p==='/api/auth/me')json=user;
    else if(p==='/api/projects/p1')json=project;
    else if(p.endsWith('/acquire')){
      claims.push(req.postDataJSON());
      json={asset_id:'a1',token:'claim1',preview_id:'a2'};
    }else if(p.endsWith('/review')){
      reviews.push({path:p,...req.postDataJSON()});
      const n=reviews.length;
      await sleep(70);
      json={...annotation('a'+n),review_status:'approved',next_claim:n===3?{asset_id:null}:{
        asset_id:'a'+(n+1),token:'claim'+(n+1),history:[annotation('a'+(n+1))],preview_id:n===1?'a3':null}};
    }else if(p.endsWith('/progress'))json={remaining:3,claimed:1,reviewers:[]};
    else if(p==='/api/annotations'){
      reads.push(u.searchParams.get('asset_id'));
      json={items:[annotation(reads.at(-1))],total:1};
    }else if(p.endsWith('/content')){
      images.push(id);
      return route.fulfill({contentType:'image/png',body:Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a9WQAAAAASUVORK5CYII=','base64')});
    }else if(p.endsWith('/neighbors')){
      await sleep(1800);
      json={position:1,total:3,matched:true,previous_id:null,next_id:null};
    }else if(p.startsWith('/api/assets/a'))json=asset(id);
    else if(p.endsWith('/activity'))json={accepted_seconds:1,duplicate:false};
    else if(req.method()!=='GET'&&!p.endsWith('/release'))errors.push('unexpected write '+p);
    return route.fulfill({json,headers:{'X-Annotation-Review-Filter':'1','X-Annotation-Label-Filter':'1'}});
  });
  try {
    await page.goto(origin+'/annotate/a1?from=annotation&review_status=pending&label=smoke&image_kind=originals');
    const button=page.getByRole('button',{name:'审核通过',exact:true});
    const ready=async id=>{
      await page.getByText(new RegExp(id+'[.]png')).first().waitFor();
      await page.getByText(/自动计时中/).waitFor();
      assert.equal(await button.isEnabled(),true);
    };
    await ready('a1');
    for(const id of ['a2','a3']){
      assert.ok(images.includes(id),'next preview must already be requested');
      const start=Date.now();
      await page.keyboard.press('r');
      await ready(id);
      times.push(Date.now()-start);
      assert.ok(times.at(-1)<1700,'the slow neighbor count blocked approval');
    }
    await page.keyboard.press('r');
    await page.getByText(/暂无可领取/).waitFor();
    assert.deepEqual(reads,['a1']);
    assert.equal(claims.length,1);
    assert.equal(reviews.length,3);
    for(const [i,review] of reviews.entries()){
      assert.equal(review.claim_token,'claim'+(i+1));
      assert.equal(review.path,'/api/annotations/version-a'+(i+1)+'/review');
      assert.equal(review.next_queue.project_id,'p1');
      assert.equal(review.next_queue.image_kind,'originals');
      assert.equal(review.next_queue.label,'smoke');
    }
    checks.push('preloaded images, scoped review tokens, bundled annotation history, empty queue, no duplicate claims');
    return {checks,errors,times};
  }catch(e){ console.error((await page.locator('body').innerText()).slice(-520),errors);throw e; }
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
      fs.writeFileSync(path.resolve(__dirname, '../output/playwright/review-handoff-verification.json'), JSON.stringify(result, null, 2));
      console.log(JSON.stringify(result, null, 2));
    } finally { await browser.close(); }
  })().catch(error => { console.error(error); process.exitCode = 1; });
}
