async (page) => {
  const original = '44444444-4444-4444-8444-444444444444', projectId = '33333333-3333-4333-8333-333333333333';
  const pattern = 'http://localhost:3000/api/annotations**';
  let failure = 0, writes = 0, current;
  const checks = [];
  const projectRoute='http://localhost:3000/api/**';
  const previous='22222222-2222-4222-8222-222222222222';
  await page.addInitScript(()=>{if(location.origin==='http://localhost:3000')localStorage.setItem('token','local-canvas');});
  await page.route(projectRoute,route=>{
    const path=new URL(route.request().url()).pathname;
    const json=data=>route.fulfill({json:data});
    if(path==='/api/auth/me')return json({id:1,tenant_id:1,role:'admin',username:'隔离验收'});
    if(path==='/api/projects/'+projectId)return json({id:projectId,project_name:'画框验收',task_type:'detection',total_assets:2,label_schema:{labels:['person']}});
    if(path==='/api/analytics/activity')return json({duplicate:false,accepted_seconds:1});
    if(path==='/api/model-services'||path.endsWith('/crop-labels')||path.endsWith('/preannotation-batches'))return json([]);
    const asset=path.split('/')[3];
    if(!path.startsWith('/api/assets/')||![original,previous].includes(asset))return route.fulfill({status:599,json:{detail:'未配置的隔离接口'}});
    if(path.endsWith('/content'))return route.fulfill({contentType:'image/svg+xml',body:'<svg xmlns="http://www.w3.org/2000/svg" width="1280" height="800"><rect width="1280" height="800" fill="#a5b3c1"/></svg>'});
    if(path.endsWith('/neighbors'))return json({previous_id:asset===previous?null:previous,next_id:asset===previous?original:null,position:asset===previous?1:2,total:2});
    if(path==='/api/assets/'+asset)return json({id:asset,project_id:projectId,original_name:'fixture.svg',width:1280,height:800,source_type:'upload'});
    return route.fulfill({status:599,json:{detail:'未配置的隔离接口'}});
  });
  await page.route(pattern, async route => {
    const request = route.request(), url = new URL(request.url());
    if (url.pathname.endsWith('/events')) { await route.fulfill({json:[]});return; }
    if (request.method()==='GET') { await route.fulfill({json:{items:current && url.searchParams.get('asset_id')===current.asset_id ? [current]:[],total:current && url.searchParams.get('asset_id')===current.asset_id ? 1:0,page:1,page_size:100}});return; }
    writes++;
    if(failure) { await route.fulfill({status:failure,json:{detail:'autosave fixture failure'}});return; }
    current={id:'11111111-1111-4111-8111-111111111111',asset_id:original,annotation_data:request.postDataJSON().annotation_data,version:1,is_latest:true,review_status:'pending'};
    await route.fulfill({json:current});
  });
  try {
    await page.goto('http://localhost:3000/annotate/'+original);
    const canvas=page.getByRole('img',{name:'检测画框区域'});
    await canvas.waitFor();
    const rectangle=async()=> {
      const points=await canvas.evaluate(svg=>{
        const start=svg.createSVGPoint();start.x=200;start.y=200;
        const end=svg.createSVGPoint();end.x=350;end.y=350;
        const matrix=svg.getScreenCTM();const a=start.matrixTransform(matrix),b=end.matrixTransform(matrix);return {a:{x:a.x,y:a.y},b:{x:b.x,y:b.y}};
      });
      await page.mouse.move(points.a.x,points.a.y);await page.mouse.down();
      await page.mouse.move(points.b.x,points.b.y,{steps:3});await page.mouse.up();
    };
    await rectangle();
    await page.getByRole('button',{name:'上一张',exact:true}).click();
    await page.waitForURL(url=>url.pathname.startsWith('/annotate/')&&!url.pathname.endsWith(original));
    if(writes!==1) throw Error('Auto-save duplicated or missing');
    checks.push('previous button saves once before navigation');
    current=undefined;
    await page.goto('http://localhost:3000/annotate/'+original);await canvas.waitFor();
    for(const status of [500,409]) {
      failure=status; await rectangle();
      await canvas.focus();
      const [completed]=await Promise.all([
        page.waitForResponse(response=>response.url().startsWith('http://localhost:3000/api/annotations')&&['POST','PUT'].includes(response.request().method())),
        page.keyboard.press('a'),
      ]);
      if(completed.status()!==status)throw Error('Unexpected save response');
      await page.getByText('保存失败。如遇版本冲突，请先记录当前修改，再重新加载最新版本',{exact:true}).waitFor();
      if(!page.url().endsWith(original)||await canvas.locator('g > rect:first-of-type').count()!==1) throw Error('Failed save lost image/draft');
      await page.waitForFunction(()=>[...document.querySelectorAll('button')].some(button=>button.textContent.replace(/\s/g,'')==='上一张'&&!button.disabled));
      checks.push(status+' stays on original image with draft');
      await canvas.focus();await page.keyboard.press('Control+z');
    }
    failure=0;
    await canvas.focus();await page.keyboard.press('a');
    await page.waitForURL(url=>url.pathname.startsWith('/annotate/')&&!url.pathname.endsWith(original));
    if(writes!==3)throw Error('Unchanged navigation created a version');
    checks.push('unchanged navigation does not write annotation');
    current={id:'11111111-1111-4111-8111-111111111111',asset_id:original,
      annotation_data:{boxes:[{label:'person',x:200,y:200,width:150,height:150}]},version:1,is_latest:true,review_status:'pending'};
    await page.goto('http://localhost:3000/annotate/'+original);await canvas.waitFor();
    await page.getByRole('button',{name:'1 · person',exact:true}).click();
    await canvas.focus();await page.keyboard.press('Delete');await page.keyboard.press('a');
    await page.getByText('无框时请先确认此图没有项目中的目标，自动保存未完成',{exact:true}).waitFor();
    if(!page.url().endsWith(original)||writes!==3)throw Error('Empty draft saved without negative confirmation');
    checks.push('deleting last box requires negative confirmation before navigation');
    await page.getByRole('checkbox',{name:'此图没有项目中的目标（负样本）'}).check();
    await canvas.focus();await page.keyboard.press('a');
    await page.waitForURL(url=>url.pathname.startsWith('/annotate/')&&!url.pathname.endsWith(original));
    if(writes!==4||current.annotation_data.boxes.length!==0)throw Error('Confirmed negative not saved');
    checks.push('confirmed negative auto-saves before navigation');
    return {checks,scope:'local fixtures for image, project and annotations'};
  } finally {await page.unroute(pattern);await page.unroute(projectRoute);}
}
