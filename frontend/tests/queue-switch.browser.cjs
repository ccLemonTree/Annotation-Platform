// Run after npm run build. All resources and responses are local fixtures.
const assert=require('node:assert/strict');
const path=require('node:path');
const {chromium}=require(process.env.PLAYWRIGHT_MODULE||'playwright');

(async()=>{
  const browser=await chromium.launch({channel:'msedge',headless:true});
  try{
    const page=await browser.newPage({serviceWorkers:'block'});
    page.setDefaultTimeout(5000);
    const requests=[];
    const origin='http://127.0.0.1:3184';
    const ann=id=>({id:'ann'+id,asset_id:id,version:1,is_latest:true,review_status:'pending',
      annotation_data:{boxes:[{x:20,y:20,width:45,height:30,label:'car',description:id}],negative:false}});
    const claim=id=>({asset_id:id,verified_job_id:'step',token:'claim-'+id,preview_id:id==='a'?'b':null,history:[ann(id)]});
    let admin=false,manual=false,unblock;
    const metadata=new Promise(resolve=>{unblock=resolve;});
    let body;
    await page.addInitScript(()=>localStorage.setItem('token','synthetic-ui-only'));
    await page.route('**/*',async route=>{
      const url=new URL(route.request().url()),p=url.pathname;
      if(url.origin!==origin)return route.abort();
      if(!p.startsWith('/api/'))return route.fulfill({path:path.join(__dirname,'../dist',
        p.startsWith('/annotate/')||p==='/annotations'?'index.html':p)});
      requests.push(p);
      const json=data=>route.fulfill({json:data});
      if(p==='/api/auth/me')return json({id:1,username:'test',role:admin?'admin':'user'});
      if(p==='/api/model-services')return json(['DetectorA','SmokeYOLO26'].map(name=>({name,id:name,kind:'detection',enabled:true})));
      if(p==='/api/projects/p')return json({id:'p',project_name:'测试',task_type:'detection',label_schema:{labels:['car']}});
      if(p.endsWith('/content'))return route.fulfill({contentType:'image/svg+xml',body:'<svg xmlns="http://www.w3.org/2000/svg" width="640" height="360"/>'});
      if(manual&&p==='/api/assets/a')await metadata;
      if(manual&&p.endsWith('/neighbors')){
        const quick=url.searchParams.get('quick')==='true';
        return route.fulfill({headers:{'X-Asset-Work-Filter':'1'},json:{matched:true,position:quick?null:1,
          total:quick?null:2,next_id:p.includes('/a/')?'b':null,previous_id:null}});
      }
      if(p.endsWith('/neighbors'))return; // A stalled location request must not block a valid claim.
      if(p==='/api/assets/a'||p==='/api/assets/b')return json({id:p.at(-1),project_id:'p',original_name:p.at(-1)+'.png',width:640,height:360});
      if(p.endsWith('/acquire'))return json(claim('a'));
      if(p.endsWith('/review')){body=route.request().postDataJSON();return json({...ann('a'),next_claim:claim('b')});}
      if(p==='/api/annotations')return json({items:[],total:0});
      if(p.endsWith('/progress'))return json({remaining:2,claimed:1,reviewers:[]});
      if(p.endsWith('/annotation-scopes'))return json([{id:'step',name:'车牌',title:'OCR',operation:'plate_ocr',step:0,created_at:'2026-12-01'}]);
      if(p.endsWith('/annotation-queue/list'))return json({items:[{id:'b',original_name:'b.png'}],total:1});
      if(p.endsWith('/annotation-queue/preview'))return json({total:1,allowed:1,manual:0,claimed:0,processing:0,other_hit:0,preview_token:'test'});
      if(p.endsWith('/annotation-queue/apply')){body=route.request().postDataJSON();return json({affected:1});}
      return json([]);
    });
    await page.goto(origin+'/annotate/a?project_id=p&review_status=pending&work_job_id=step&kind=detection');
    const reject=page.getByRole('button',{name:/驳回（X）/});
    await reject.click();
    await page.waitForURL('**/annotate/b?**');
    await reject.waitFor();
    assert.equal(body.claim_token,'claim-a');
    assert.equal(body.next_queue.preferred_id,'b');
    assert.equal(requests.filter(p=>p.endsWith('/acquire')).length,1);
    assert.equal(requests.filter(p=>p.endsWith('/neighbors')).length,0);
    assert.equal(requests.filter(p=>p.endsWith('/collections')).length,0);
    assert.equal(requests.filter(p=>p==='/api/annotations').length,0);
    assert.equal(requests.filter(p=>p==='/api/assets/b/content').length,1);
    admin=true;manual=true;
    const history=page.waitForRequest(r=>r.url().includes('annotations?asset_id=a'));
    await page.goto(origin+'/annotate/a?project_id=p&kind=detection&work_job_id=step');
    await history;
    unblock();
    await page.getByRole('button',{name:'定位并跳转图片'}).waitFor();
    await page.getByRole('button',{name:'下一张',exact:true}).click();
    await page.waitForURL('**/annotate/b?**');
    await page.getByRole('button',{name:'定位并跳转图片'}).click();
    await page.getByLabel('跳转图片序号').waitFor();
    assert.equal(requests.filter(p=>p.endsWith('/acquire')).length,1);
    const picker=page.getByRole('combobox',{name:'预测模型'});
    await picker.click();
    await page.locator('.ant-select-item-option-content').filter({hasText:'DetectorA'}).waitFor();
    await picker.fill('yolo');
    await page.locator('.ant-select-item-option-content').filter({hasText:'DetectorA'}).waitFor({state:'hidden'});
    await page.locator('.ant-select-item-option-content').filter({hasText:'SmokeYOLO26'}).waitFor();
    await page.goto(origin+'/annotations?project_id=p&manage_queue=1&queue_step=step');
    await page.getByText('b.png',{exact:true}).waitFor();
    await page.getByRole('combobox',{name:'步骤结果'}).click();
    await page.getByText('未检测到车牌',{exact:true}).first().click();
    await page.getByRole('button',{name:/预览移出队列/}).click();
    await page.getByRole('button',{name:'移出队列',exact:true}).click();
    await page.getByText(/移出队列完成/).waitFor();
    assert.deepEqual([body.job_id,body.outcome,body.preview_token,body.ids],['step','miss','test',undefined]);
    console.log('Queue handoff and queue manager passed');
  }finally{await browser.close();}
})();
