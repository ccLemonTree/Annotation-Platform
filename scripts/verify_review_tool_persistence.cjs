async page => {
  const origin='http://127.0.0.1:17964';
  const project={id:'smoke',project_name:'高位烟火',task_type:'detection',label_schema:{labels:['smoke'],keypoints:['烟雾根部','烟雾顶部']}};
  const assets=[0,1,2,3].map(n=>({id:'photo-'+n,project_id:project.id,original_name:'image-'+n+'.jpg',
    source_type:'upload',width:960,height:540,annotation_status:'completed'}));
  const annotation=n=>({id:'mark-'+n,asset_id:assets[n].id,version:1,is_latest:true,review_status:'pending',
    annotation_data:{boxes:[{x:100+n*10,y:110,width:200,height:150,label:'smoke'}]}});
  const reviewed=new Set();
  await page.addInitScript(()=>localStorage.setItem('token','fixture-only'));
  const pattern='**/api/**';
  await page.route(pattern,async route=>{
    const req=route.request(), url=new URL(req.url()), path=url.pathname;
    const send=json=>route.fulfill({json});
    if(path.endsWith('/review-claims/acquire')){
      const id=req.postDataJSON().preferred_id;
      const asset=assets.find(a=>a.id===id&&!reviewed.has(id))||assets.find(a=>!reviewed.has(a.id));
      return send({asset_id:asset?.id,token:'fixture-'+asset?.id});
    }
    if(path.endsWith('/review-claims/progress'))return send({remaining:4-reviewed.size,claimed:1,reviewers:[]});
    if(path.endsWith('/review')){
      const record=annotation(Number(path.split('/')[3].split('-')[1]));
      if(req.postDataJSON().claim_token!=='fixture-'+record.asset_id)throw Error('Wrong review claim');
      reviewed.add(record.asset_id);
      return send({...record,review_status:'approved'});
    }
    if(req.method()!=='GET')return send({});
    if(path==='/api/auth/me')return send({id:2,username:'fixture',tenant_id:1,role:'user',is_active:true});
    if(path==='/api/projects/smoke')return send(project);
    if(path==='/api/annotations'){
      const n=assets.findIndex(a=>a.id===url.searchParams.get('asset_id'));
      return send({items:[annotation(n)],total:1,page:1,page_size:100});
    }
    const n=assets.findIndex(asset=>asset.id===path.split('/')[3]);
    if(path.endsWith('/neighbors'))return route.fulfill({headers:{'x-annotation-review-filter':'1'},
      json:{position:n+1,total:assets.length,matched:true,next_id:assets[n+1]?.id,previous_id:assets[n-1]?.id}});
    if(path.endsWith('/content'))return route.fulfill({contentType:'image/svg+xml',body:'<svg xmlns="http://www.w3.org/2000/svg" width="960" height="540"><rect width="100%" height="100%" fill="#405060"/></svg>'});
    if(path.startsWith('/api/assets/')&&n>=0)return send(assets[n]);
    return send([]);
  });
  page.setDefaultTimeout(5000);
  const button=name=>page.getByRole('button',{name,exact:true});
  const ready=async n=>{
    await page.waitForURL(url=>url.pathname==='/annotate/photo-'+n);
    await page.getByText('高位烟火 · image-'+n+'.jpg',{exact:true}).waitFor();
    await page.getByRole('img',{name:'检测画框区域'}).waitFor();
  };
  const choose=async (field,value)=>{
    await page.getByRole('combobox',{name:field}).click();
    await page.locator('.ant-select-item-option-content').getByText(value,{exact:true}).click();
  };
  const check=async n=>{
    await ready(n);
    const text=await page.locator('body').innerText();
    if(!text.includes('标注关键点（K）')||!text.includes('烟雾顶部'))throw Error('Tool or point reset on photo '+n+': '+text.slice(0,300));
  };
  try {
    await page.goto(origin+'/annotate/photo-0?from=review&project_id=smoke&review_status=pending&image_kind=originals');
    await ready(0);
    await choose('绘图工具','标注关键点（K）');
    await choose('当前关键点','烟雾顶部');
    await button('下一张').click();
    await check(1);
    await button('上一张').click();
    await check(0);
    await button('审核通过').click();
    await check(1);
    await button('连续聚焦标注关键点').click();
    await button('下一张').click();
    await ready(2);
    await button('退出连续聚焦').waitFor();
    await page.keyboard.press('b');
    await button('下一张').click();
    await ready(3);
    await page.getByText('绘制矩形',{exact:true}).first().waitFor();
    return {tool:true,point:true,automatic:true,focus:true,manualSwitch:true};
  } finally {await page.goto('about:blank');await page.unroute(pattern);}
}
