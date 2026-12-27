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
    let admin=false,manual=false,unblock,acquired,holdImage,task='detection';
    const metadata=new Promise(resolve=>{unblock=resolve;});
    let body, failSave=false, failRead=false, denied=false;
    await page.addInitScript(()=>localStorage.setItem('token','synthetic-ui-only'));
    await page.route('**/*',async route=>{
      const url=new URL(route.request().url()),p=url.pathname;
      if(url.origin!==origin)return route.abort();
      if(!p.startsWith('/api/'))return route.fulfill({path:path.join(__dirname,'../dist',
        p.startsWith('/annotate/')||p==='/annotations'?'index.html':p)});
      requests.push(p);
      const json=data=>route.fulfill({json:data});
      if(p==='/api/auth/me')return json({id:1,tenant_id:1,username:'test',role:admin?'admin':'user'});
      if(p==='/api/model-services')return json(['DetectorA','SmokeYOLO26'].map(name=>({name,id:name,kind:'detection',enabled:true})));
      if(p==='/api/projects/p')return json({id:'p',project_name:'测试',task_type:task,label_schema:{labels:['car']}});
      if(p.endsWith('/content')&&holdImage)await holdImage;
      if(p.endsWith('/content'))return route.fulfill({contentType:'image/svg+xml',body:'<svg xmlns="http://www.w3.org/2000/svg" width="640" height="360"/>'});
      if(failRead&&p==='/api/assets/a')return route.fulfill({status:503,json:{detail:'暂时不可用'}});
      if(manual&&p==='/api/assets/a')await metadata;
      if(manual&&p.endsWith('/neighbors')){
        const quick=url.searchParams.get('quick')==='true';
        return route.fulfill({headers:{'X-Asset-Work-Filter':'1'},json:{matched:true,position:quick?null:1,
          total:quick?null:2,next_id:p.includes('/a/')?'b':null,previous_id:null}});
      }
      if(p.endsWith('/neighbors'))return; // A stalled location request must not block a valid claim.
      if(p==='/api/assets/a'||p==='/api/assets/b')return json({id:p.at(-1),project_id:'p',original_name:p.at(-1)+'.png',width:640,height:360});
      if(p.endsWith('/acquire')){acquired=route.request().postDataJSON();return json(claim('a'));}
      if(denied&&p.endsWith('/review'))return route.fulfill({status:404,json:{detail:'标注不存在'}});
      if(p.endsWith('/review')){body=route.request().postDataJSON();return json({...ann('a'),next_claim:claim('b')});}
      if(p==='/api/annotations'&&route.request().method()==='POST'){
        body=route.request().postDataJSON();
        if(failSave)return route.fulfill({status:409,json:{detail:'版本已变化'}});
        return json({...ann(body.asset_id),annotation_data:body.annotation_data});
      }
      if(p==='/api/annotations'&&holdImage)return json({items:[{...ann('a'),
        annotation_data:task==='detection'?ann('a').annotation_data:{labels:['car'],description:'汽车'}}],total:1});
      if(p==='/api/annotations')return json({items:[],total:0});
      if(p.endsWith('/progress'))return json({remaining:2,claimed:1,reviewers:[]});
      if(p.endsWith('/annotation-scopes'))return json([{id:'step',name:'车牌',title:'OCR',operation:'plate_ocr',step:0,created_at:'2026-12-01'}]);
      if(p.endsWith('/annotation-queue/list'))return json({items:[{id:'b',original_name:'b.png'}],total:1});
      if(p.endsWith('/annotation-queue/preview'))return json({total:1,allowed:1,manual:0,claimed:0,processing:0,other_hit:0,preview_token:'test'});
      if(p.endsWith('/annotation-queue/apply')){body=route.request().postDataJSON();return json({affected:1});}
      return json([]);
    });
    await page.goto(origin+'/annotate/a?project_id=p&review_status=pending&work_job_id=step&kind=detection&annotation_filter=annotated');
    const reject=page.getByRole('button',{name:/驳回（X）/});
    await reject.click();
    await page.waitForURL('**/annotate/b?**');
    await reject.waitFor();
    assert.equal(body.claim_token,'claim-a');
    assert.equal(acquired.annotation_filter,'annotated');
    assert.equal(acquired.latest_only,true);
    assert.equal(body.next_queue.latest_only,true);
    assert.equal(body.next_queue.annotation_filter,'annotated');
    assert.equal(body.next_queue.preferred_id,'b');
    assert.equal(requests.filter(p=>p.endsWith('/acquire')).length,1);
    assert.equal(requests.filter(p=>p.endsWith('/neighbors')).length,0);
    assert.equal(requests.filter(p=>p.endsWith('/collections')).length,0);
    assert.equal(requests.filter(p=>p==='/api/annotations').length,0);
    assert.equal(requests.filter(p=>p==='/api/assets/b/content').length,1);
    await page.route('**/api/annotations/annb/review',route=>route.fulfill({json:{...ann('b'),review_status:'approved',next_claim:{asset_id:null}}}));
    await page.getByRole('button',{name:'审核通过',exact:true}).click();
    await page.locator('.ant-alert-success').getByText(/审核结果已提交.*暂无可领取/).waitFor();
    assert.equal(requests.filter(p=>p.endsWith('/acquire')).length,1);
    await page.route('**/api/annotations/review-claims/acquire',route=>route.fulfill({json:{asset_id:null}}),{times:1});
    await page.getByRole('button',{name:'重新领取'}).click();
    await page.locator('.ant-alert-info').getByText(/暂无可领取/).waitFor();
    assert.equal(await page.getByText(/审核结果已提交/).count(),0);
    const back=new URL(await page.getByRole('link',{name:'返回待审核列表'}).getAttribute('href'),origin);
    assert.equal(back.searchParams.get('work_job_id'),'step');
    assert.equal(back.searchParams.get('annotation_filter'),'annotated');
    admin=true;manual=true;
    const history=page.waitForRequest(r=>r.url().includes('annotations?asset_id=a'));
    await page.goto(origin+'/annotate/a?project_id=p&kind=detection&work_job_id=step');
    const initialSearch=new URL((await history).url()).searchParams;
    assert.equal(initialSearch.get('latest_only'),'true');
    assert.equal(initialSearch.get('page_size'),'1');
    unblock();
    await page.getByRole('button',{name:'定位并跳转图片'}).waitFor();
    await page.getByText(/自动计时中/).waitFor();
    failSave=true;
    await page.keyboard.press('n');
    await page.getByText('未保存',{exact:true}).waitFor();
    await page.keyboard.press('d');
    await page.getByText(/保存失败.*版本冲突/).waitFor();
    assert.equal(new URL(page.url()).pathname,'/annotate/a');
    assert.equal(body.annotation_data.negative,true);
    failSave=false;
    const reads=[];
    page.on('request',req=>{
      const u=new URL(req.url());
      if(req.method()==='GET'&&u.pathname==='/api/annotations')reads.push(u.searchParams.get('asset_id'));
    });
    const nextHistory=page.waitForResponse(r=>r.url().includes('/api/annotations?asset_id=b'));
    await page.getByRole('button',{name:'下一张',exact:true}).click();
    await page.waitForURL('**/annotate/b?**');
    await nextHistory;
    await page.getByText(/自动计时中/).waitFor();
    assert.deepEqual(reads,['b']);
    await page.goto(origin+'/annotate/a?project_id=p&kind=detection');
    await page.getByText(/自动计时中/).waitFor();
    const activity=[];
    page.on('request',r=>{
      if(new URL(r.url()).pathname==='/api/analytics/activity')activity.push(r.postDataJSON());
    });
    await page.keyboard.press('n');
    await page.getByText('未保存',{exact:true}).waitFor();
    await page.keyboard.press('d');
    await page.waitForURL('**/annotate/b?**');
    await page.getByText(/测试 · b.png/).waitFor();
    await page.getByText(/自动计时中/).waitFor();
    assert.equal(activity.filter(x=>x.asset_id==='a').length,1);
    assert.equal(body.work_session.session_id,activity[0].session_id);
    await page.getByRole('button',{name:'定位并跳转图片'}).click();
    await page.getByLabel('跳转图片序号').waitFor();
    assert.equal(requests.filter(p=>p.endsWith('/acquire')).length,1);
    const picker=page.getByRole('combobox',{name:'预测模型'});
    await picker.click();
    await page.locator('.ant-select-item-option-content').filter({hasText:'DetectorA'}).waitFor();
    await picker.fill('yolo');
    await page.locator('.ant-select-item-option-content').filter({hasText:'DetectorA'}).waitFor({state:'hidden'});
    await page.locator('.ant-select-item-option-content').filter({hasText:'SmokeYOLO26'}).waitFor();
    const imported=page.waitForRequest(r=>new URL(r.url()).pathname==='/api/annotations' &&
      new URL(r.url()).searchParams.get('annotation_source')==='import_json');
    await page.goto(origin+'/annotations?project_id=p&annotation_source=import_json');
    assert.equal(new URL((await imported).url()).searchParams.get('scope'),'annotation');
    await page.goto(origin+'/annotations?project_id=p&manage_queue=1&queue_step=step');
    await page.getByText('b.png',{exact:true}).waitFor();
    await page.getByRole('combobox',{name:'步骤结果'}).click();
    await page.getByText('未检测到车牌',{exact:true}).first().click();
    await page.getByRole('button',{name:/预览移出队列/}).click();
    await page.getByRole('button',{name:'移出队列',exact:true}).click();
    await page.getByText(/移出队列完成/).waitFor();
    assert.deepEqual([body.job_id,body.outcome,body.preview_token,body.ids],['step','miss','test',undefined]);
    for (task of ['detection','classification','caption']) {
      let release;
      holdImage=new Promise(resolve=>{release=resolve;});
      const before=requests.filter(path=>path.endsWith('/review')).length;
      await page.goto(origin+'/annotate/a?project_id=p');
      await page.getByText(/v1 · 待审核/).first().waitFor();
      const approve=page.getByRole('button',{name:/审核通过|保存并通过|^通过$/}).first();
      assert.equal(await approve.isDisabled(),true,task);
      await page.keyboard.press('r');
      await page.keyboard.press('x');
      release();
      await page.getByText(/自动计时中/).waitFor();
      assert.equal(await approve.isEnabled(),true,task);
      assert.equal(requests.filter(path=>path.endsWith('/review')).length,before,task);
      if(task==='caption'){
        const toggle=page.locator('summary').filter({hasText:'历史版本（1）'});
        const version=page.locator('[aria-label="标注历史 v1"]');
        await toggle.waitFor();
        assert.equal(await version.count(),0,'收起时不生成历史版本 JSON');
        await toggle.click();
        await version.waitFor();
        assert.match(await version.innerText(),/汽车/);
        await toggle.click();
        await version.waitFor({state:'detached'});
      }
    }
    task='caption';holdImage=undefined;
    await page.goto(origin+'/annotate/a?project_id=p');
    await page.getByText(/自动计时中/).waitFor();
    const reviews=requests.filter(path=>path.endsWith('/review')).length;
    const text=page.locator('#image-annotation-description');
    const filter=page.getByRole('combobox',{name:'筛选标注标签'});
    assert(await filter.isEnabled());
    await text.fill('蓝色方框');
    assert(await filter.isDisabled());
    failSave=true;
    await text.press('Control+Enter');
    await page.getByText('版本已变化',{exact:true}).first().waitFor();
    assert.equal(await text.inputValue(),'蓝色方框');
    assert.equal(new URL(page.url()).pathname,'/annotate/a');
    failSave=false;
    await text.press('Control+Enter');
    await page.waitForURL('**/annotate/b?**');
    assert.equal(body.annotation_data.description,'蓝色方框');
    assert.equal(requests.filter(path=>path.endsWith('/review')).length,reviews);
    failRead=true;
    await page.goto(origin+'/annotate/a?project_id=p');
    await page.getByText(/图片或项目读取失败/).first().waitFor();
    failRead=false;
    await page.getByRole('button',{name:'重新加载图片'}).click();
    await page.getByText(/自动计时中/).waitFor();
    assert.equal(new URL(page.url()).pathname,'/annotate/a');
    task='detection';holdImage=Promise.resolve();await page.setViewportSize({width:1024,height:768});
    await page.goto(origin+'/annotate/a?project_id=p&kind=detection');
    await page.getByText(/自动计时中/).waitFor();
    const buttonY=async name=>(await page.getByRole('button',{name,exact:true}).first().boundingBox()).y;
    assert.equal(await buttonY('上一张'),await buttonY('下一张'));
    assert.equal(await buttonY('审核通过'),await buttonY(/驳回/));
    assert.ok((await page.locator('.workspace-image-column').boundingBox()).width>480);
    await page.getByRole('button',{name:'全屏标注'}).click();
    await page.getByRole('button',{name:'退出全屏'}).waitFor();
    await page.keyboard.press('Escape');
    await page.getByRole('button',{name:'全屏标注'}).waitFor();
    await page.setViewportSize({width:390,height:844});
    const filters=page.locator('summary').filter({hasText:'队列筛选'});
    await filters.waitFor();
    const collection=page.getByRole('combobox',{name:'筛选图片集'});
    assert.equal(await collection.count(),0);
    assert.ok((await page.locator('.workspace-image-column svg[role="img"]').first().boundingBox()).y<650);
    await filters.click();
    await collection.waitFor();
    await filters.click();
    assert.ok(await page.getByRole('button',{name:'审核通过',exact:true}).isVisible());
    await page.setViewportSize({width:1024,height:768});
    await collection.waitFor();
    denied=true;
    await page.getByRole('button',{name:'审核通过',exact:true}).click();
    await page.getByText(/请确认图片仍在项目中/).waitFor();
    assert.equal(new URL(page.url()).pathname,'/annotate/a');
    const before=requests.filter(path=>path.endsWith('/acquire')).length;
    await page.route('**/api/assets/other',async route=>{
      await new Promise(resolve=>setTimeout(resolve,180));
      await route.fulfill({status:404,json:{detail:'图片不存在'}});
    });
    await page.evaluate(()=>{
      history.pushState(history.state,'','/annotate/other?project_id=q&review_status=pending');
      dispatchEvent(new PopStateEvent('popstate',{state:history.state}));
    });
    await page.getByRole('button',{name:'重新加载图片'}).waitFor();
    await page.getByText(/请确认图片仍在项目中/).waitFor();
    assert.equal(requests.filter(path=>path.endsWith('/acquire')).length,before);
    admin=false; manual=false; denied=false; task='detection'; holdImage=undefined;
    const projectList=origin+'/annotations?project_id=p';
    await page.route('**/api/projects/p/preannotation-batches',route=>route.fulfill({json:[
      {id:'step',name:'第一批',operation:'preannotate',created_at:'2026-12-01'},
      {id:'next',name:'第二批',operation:'preannotate',created_at:'2026-12-02'},
    ]}));
    await page.route('**/api/annotations?*',route=>{
      const params=new URL(route.request().url()).searchParams;
      if(params.get('project_id')!=='p')return route.fallback();
      const id=params.get('work_job_id')==='next'?'b':'a';
      const items=params.get('review_status')==='approved'||(params.has('q')&&!id.includes(params.get('q')))
        ?[]:[{...ann(id),asset_original_name:id+'.png',annotation_source:'auto'}];
      return route.fulfill({json:{items,total:items.length}});
    });
    const narrowed='&image_kind=originals&review_status=pending&label=car&q=a&annotation_source=auto&page_size=50';
    await page.goto(projectList+'&work_job_id=step'+narrowed);
    await page.getByText('a.png',{exact:true}).waitFor();
    const desktop=page.viewportSize();
    for(const width of [320,390]){
      await page.setViewportSize({width,height:844});
      const sizes=await page.evaluate(()=>[document.documentElement.clientWidth,document.documentElement.scrollWidth]);
      assert.equal(sizes[0],sizes[1],'批次和筛选不应撑宽审核列表');
      const open=page.getByRole('link',{name:'打开标注 / 审核',exact:true});
      await page.getByText('打开',{exact:true}).waitFor();
      const file=await page.getByText('a.png',{exact:true}).boundingBox();
      const action=await open.boundingBox();
      assert(file&&action&&action.x-file.x>=100,'窄屏操作按钮不应挡住文件名');
      for(const name of ['项目审核状态','筛选标注来源']){
        const box=page.getByRole('combobox',{name,exact:true});
        assert(await box.evaluate(el=>el.closest('.ant-select').clientWidth>=146),name+'应能看清当前选择');
      }
    }
    await page.setViewportSize(desktop);
    const byRow=page.getByRole('link',{name:'打开标注 / 审核',exact:true});
    const blocked=page.waitForRequest(req=>req.url().endsWith('/acquire'));
    await page.route('**/api/annotations/review-claims/acquire',route=>route.fulfill({json:claim('b')}),{times:1});
    await byRow.click();
    assert.equal((await blocked).postDataJSON().exact,true,'逐行打开只能领取所选图片');
    await page.getByText(/未打开其他图片/).waitFor();
    assert.equal(new URL(page.url()).pathname,'/annotate/a');
    assert.equal(await reject.count(),0);
    const fallback=page.waitForRequest(req=>req.url().endsWith('/acquire'));
    await page.getByRole('button',{name:'领取其他图片'}).click();
    assert.equal((await fallback).postDataJSON().exact,false);
    await page.getByRole('link',{name:'返回待审核列表'}).click();
    const continuous=page.waitForRequest(req=>req.url().endsWith('/acquire'));
    await page.getByRole('button',{name:'开始审核本批'}).click();
    assert.equal((await continuous).postDataJSON().exact,false);
    await page.getByRole('link',{name:'返回待审核列表'}).click();
    await page.getByText('a.png',{exact:true}).waitFor();
    const batchSelect=page.getByRole('combobox',{name:'AI 预标注批次'});
    await batchSelect.click();
    const changed=page.waitForRequest(r=>new URL(r.url()).pathname==='/api/annotations'&&new URL(r.url()).searchParams.get('work_job_id')==='next');
    await page.locator('.ant-select-dropdown:visible .ant-select-item-option-content').filter({hasText:'第二批'}).click();
    const afterChange=new URL((await changed).url()).searchParams;
    for(const [k,v] of new URLSearchParams(narrowed)){
      assert.equal(afterChange.get(k),v,'batch change API '+k);
      assert.equal(new URL(page.url()).searchParams.get(k),v,'batch change URL '+k);
    }
    await page.getByText('当前筛选 0 张',{exact:true}).waitFor();
    assert.equal(await page.getByRole('button',{name:'开始审核本批'}).count(),0);
    await page.getByRole('button',{name:'清除列表筛选'}).click();
    await page.getByText('b.png',{exact:true}).waitFor();
    const afterClear=new URL(page.url()).searchParams;
    for(const k of ['q','label','annotation_source'])assert(!afterClear.has(k));
    for(const k of ['work_job_id','image_kind','review_status','page_size'])assert.equal(afterClear.get(k),afterChange.get(k));

    const assetId='00000000-0000-4000-8000-0000000000aa',bookmark='annotation-progress:1:1:p';
    await page.evaluate(([key,assetId])=>localStorage.setItem(key,JSON.stringify({assetId,name:'saved.png'})),[bookmark,assetId]);
    const approvedHeaders={'X-Annotation-Review-Filter':'1'};
    await page.route('**/api/assets/'+assetId,route=>route.fulfill({json:{id:assetId,project_id:'p'}}));
    await page.route('**/api/assets/'+assetId+'/neighbors?*',route=>route.fulfill({headers:approvedHeaders,json:{matched:false}}));
    let unblockLookup;
    const blockedLookup=new Promise(resolve=>{unblockLookup=resolve;});
    await page.route('**/api/assets?*',async route=>{
      const params=new URL(route.request().url()).searchParams;
      if(params.get('review_status')==='approved')return route.fulfill({headers:approvedHeaders,json:{items:[],total:0}});
      await blockedLookup;
      await route.fulfill({json:{items:[{id:'a',project_id:'p',original_name:'a.png'}],total:1}});
    });
    await page.goto(projectList+'&review_status=approved');
    await page.getByRole('button',{name:'继续标注'}).click();
    await page.getByText(/当前筛选条件下没有可标注的图片/).waitFor();
    assert(await page.evaluate(key=>!!localStorage.getItem(key),bookmark));
    await page.route('**/api/assets/'+assetId,route=>route.fulfill({status:404,json:{detail:'图片已移除'}}));
    const missing=page.waitForResponse(r=>new URL(r.url()).pathname==='/api/assets/'+assetId&&r.status()===404);
    await page.getByRole('button',{name:'继续标注'}).click();
    await missing;
    await page.getByRole('button',{name:'开始标注'}).waitFor();
    assert.equal(await page.evaluate(key=>localStorage.getItem(key),bookmark),null);
    await page.goto(projectList);
    const lookup=page.waitForRequest(r=>new URL(r.url()).pathname==='/api/assets');
    await page.getByRole('button',{name:'开始标注'}).click();
    const pendingLookup=await lookup;
    await page.getByRole('link',{name:/查看待审核/}).click();
    await page.waitForURL(u=>u.searchParams.get('review_status')==='pending');
    unblockLookup();
    await pendingLookup.response();
    await page.getByRole('button',{name:'开始协同审核'}).waitFor();
    assert.equal(new URL(page.url()).pathname,'/annotations');

    const compactIds=[];
    await page.route('**/api/annotations?*',route=>{
      const query=new URL(route.request().url()).searchParams;
      compactIds.push([query.get('summary_only'),query.get('after_id')]);
      const second=query.get('page')==='2';
      const row={...ann(second?'b':'a'),asset_original_name:second?'b.jpg':'a.jpg',
        annotation_source:second?'import_json':'manual',annotation_data:{box_count:48}};
      return route.fulfill({json:{items:[row],total:21}});
    },{times:2});
    await page.route('**/api/annotations/annb',route=>route.fulfill({json:ann('b')}),{times:1});
    await page.goto(projectList);
    await page.getByText('48 个目标',{exact:true}).waitFor();
    await page.locator('.ant-table-pagination .ant-pagination-next button').click();
    await page.getByRole('button',{name:'查看导入标注'}).click();
    await page.locator('[aria-label="导入标注详情"]').getByText(/car/).first().waitFor();
    assert.deepEqual(compactIds,[['true',null],['true','anna']]);
    const previews=[], listQueries=[];
    const items=Array.from({length:100},(_,i)=>({...ann('thumb-'+i),asset_original_name:`thumb-${i}.jpg`}));
    await page.route('**/api/annotations?*',route=>{
      listQueries.push(new URL(route.request().url()).searchParams.get('q'));
      return route.fulfill({json:{items,total:items.length}});
    });
    await page.route('**/api/assets/thumb-*/content*',route=>{
      const url=new URL(route.request().url());
      previews.push(url);
      const width=url.searchParams.has('thumbnail')?256:1280;
      return route.fulfill({contentType:'image/svg+xml',body:`<svg xmlns="http://www.w3.org/2000/svg" width="${width}" height="128"/>`});
    });
    await page.goto(projectList+'&page_size=100');
    await page.waitForFunction(()=>document.querySelector('img[alt="thumb-0.jpg"]')?.naturalWidth===256);
    assert(previews.length>0&&previews.length<items.length,'只读取首屏附近的缩略图');
    assert(previews.every(url=>url.searchParams.get('thumbnail')==='true'));
    const draft=page.getByPlaceholder('按图片文件名搜索');
    const beforeTyping=listQueries.length;
    await draft.pressSequentially('abc');
    assert.equal(await draft.inputValue(),'abc');
    assert.equal(listQueries.length,beforeTyping);
    await page.locator('tbody tr[data-row-key]').last().scrollIntoViewIfNeeded();
    await page.waitForFunction(()=>document.querySelector('img[alt="thumb-99.jpg"]')?.naturalWidth===256);
    await page.locator('.ant-image').filter({has:page.locator('img[alt="thumb-99.jpg"]')}).click();
    await page.waitForFunction(()=>Array.from(document.images).some(img=>img.naturalWidth===1280));
    assert.deepEqual(previews.filter(url=>!url.searchParams.has('thumbnail')).map(url=>url.pathname),['/api/assets/thumb-99/content']);
    assert(previews.every(url=>url.searchParams.get('preview')==='true'),'列表点击预览不应下载原图');
    await page.keyboard.press('Escape');
    const submitted=page.waitForRequest(r=>new URL(r.url()).pathname==='/api/annotations'&&new URL(r.url()).searchParams.get('q')==='abc');
    await draft.press('Enter');
    await submitted;
    await page.getByText('当前筛选 100 张',{exact:true}).waitFor();
    assert.deepEqual(listQueries.slice(beforeTyping),['abc']);
    await draft.fill('临时输入');
    await page.getByRole('button',{name:'清除列表筛选'}).click();
    assert.equal(await draft.inputValue(),'');
    await page.waitForURL(url=>!url.searchParams.has('q'));
    await page.goBack();
    await page.waitForFunction(()=>document.querySelector('input[aria-label="搜索标注图片文件名"]')?.value==='abc');
    const pages=[],details=[];
    await page.route('**/api/annotations/v*',route=>{
      const id=new URL(route.request().url()).pathname.split('/').at(-1);
      details.push(id);
      return route.fulfill({json:{...ann('a'),id,version:Number(id.slice(1)),is_latest:false}});
    });
    await page.route('**/api/annotations?asset_id=a*',route=>{
      const params=new URL(route.request().url()).searchParams;
      const latest=params.get('latest_only')==='true',n=Number(params.get('page')||1);
      const history=Array.from({length:120},(_,i)=>({...ann('a'),id:'v'+(120-i),version:120-i,is_latest:i===0}));
      if(!latest)pages.push([n,params.get('summary_only')]);
      return route.fulfill({json:{total:latest?1:120,items:latest?history.slice(0,1):
        history.slice((n-1)*20,n*20).map(row=>({...row,annotation_data:{}}))}});
    });
    task='detection';
    await page.goto(origin+'/annotate/a?project_id=p&kind=detection');
    await page.getByText(/v120 · 待审核/).first().waitFor();
    assert.deepEqual(pages,[]);
    await page.getByLabel('标注历史版本').click();
    await page.getByText('v119 · 待审核',{exact:true}).first().waitFor();
    await page.keyboard.press('Escape');
    await page.getByRole('button',{name:'最早一页'}).click();
    await page.getByLabel('标注历史版本').click();
    assert.deepEqual(details,[]);
    await page.getByText('v1 · 待审核',{exact:true}).first().click();
    await page.getByRole('button',{name:'返回最新版本'}).click();
    assert.deepEqual(pages,[[1,'true'],[6,'true']]);
    assert.deepEqual(details,['v1']);
    admin=true;
    await page.route('**/api/projects?*',route=>{
      assert.equal(new URL(route.request().url()).searchParams.get('include_queue_counts'),'true');
      return route.fulfill({json:{items:[{id:'p',project_name:'已排除裁剪图',task_type:'detection',
        label_schema:{labels:['car'],annotation_scope:'crops'},total_assets:112,annotated_count:0,reviewed_count:0,
        queue_counts:{total_assets:0,annotated_count:0,reviewed_count:0,excluded_count:12}}],total:1}});
    });
    await page.goto(origin+'/annotations');
    const card=page.getByRole('region',{name:'标注项目 已排除裁剪图'});
    await card.getByText('标注范围内的图片均已移出队列').waitFor();
    assert.equal(await card.getByText('112',{exact:true}).count(),1);
    assert.equal(await card.getByText('0',{exact:true}).count(),3);
    assert.equal(await card.getByRole('button',{name:'开始标注'}).count(),0);
    const restoring=page.waitForRequest(req=>req.url().endsWith('/annotation-queue/list'));
    await card.getByRole('link',{name:'管理标注队列'}).click();
    assert.equal((await restoring).postDataJSON().state,'excluded');
    console.log('Queue handoff, queue manager, image readiness, save-next, batch filters, resume and lazy thumbnails passed');
  }finally{await browser.close();}
})();
