async page => {
  const origin = 'http://127.0.0.1:17964';
  const project = {id:'fixture',project_name:'图片切换测试',task_type:'detection',label_schema:{labels:['smoke']}};
  const hits = [0,0,0,0,0], writes = [];
  const assets = hits.map((_,n)=>({id:'photo-'+n,project_id:project.id,original_name:'smoke-'+n+'.jpg',
    source_type:'upload',width:960,height:540,annotation_status:'completed'}));
  await page.addInitScript(()=>localStorage.setItem('token','fixture-only'));
  const pattern='**/api/**';
  await page.route(pattern,async route=>{
    const request=route.request(), url=new URL(request.url()), path=url.pathname;
    const send=json=>route.fulfill({json});
    if(request.method()!=='GET'){
      if(!path.includes('/activity')) writes.push(path);
      return send({});
    }
    if(path==='/api/auth/me')return send({id:2,username:'fixture',tenant_id:1,role:'user',is_active:true});
    if(path==='/api/projects/fixture')return send(project);
    if(path==='/api/annotations'){
      const id=url.searchParams.get('asset_id'), n=assets.findIndex(asset=>asset.id===id);
      hits[n]++;
      if(n===1 && hits[n]<=2)return route.fulfill({status:503,json:{detail:'temporary failure'}});
      if(n===2 && hits[n]===1)return route.abort('timedout');
      if(n===4 && hits[n]===1){
        await page.waitForTimeout(11500);
        return send({items:[],total:0}).catch(()=>{});
      }
      if(n===3)return route.fulfill({status:403,json:{detail:'forbidden'}});
      return send({items:[{id:'ann-'+n,asset_id:id,version:3+n,is_latest:true,review_status:n?'pending':'approved',
        annotation_data:{boxes:[{x:10,y:10,width:60,height:80,label:'smoke'}]}}],total:1,page:1,page_size:100});
    }
    const n=assets.findIndex(asset=>asset.id===path.split('/')[3]);
    if(path.endsWith('/neighbors'))return send({position:n+1,total:assets.length,matched:true,next_id:assets[n+1]?.id,previous_id:assets[n-1]?.id});
    if(path.endsWith('/content'))return route.fulfill({contentType:'image/svg+xml',body:'<svg xmlns="http://www.w3.org/2000/svg" width="960" height="540"><rect width="100%" height="100%" fill="#aabbcc"/></svg>'});
    if(path.startsWith('/api/assets/') && n>=0)return send(assets[n]);
    return send([]);
  });
  page.setDefaultTimeout(5000);
  const next=page.getByRole('button',{name:'下一张',exact:true});
  const approve=page.getByRole('button',{name:'审核通过',exact:true});
  const canvas=page.getByRole('img',{name:'检测画框区域',exact:true});
  try {
    await page.goto(origin+'/annotate/photo-0?from=annotation');
    await canvas.waitFor();
    await next.click();
    await page.getByText(/工作台读取失败|标注读取失败/).first().waitFor();
    const text=await page.locator('body').innerText();
    if(text.includes('正在加载标注')||text.includes('v3 · 已通过')||!text.includes('smoke-1.jpg')||await approve.isEnabled())
      throw Error('Stale state after failure: '+text.slice(0,340));
    await page.getByRole('button',{name:'重试读取标注'}).click();
    await canvas.waitFor();
    await page.getByText('v4 · 待审核',{exact:true}).waitFor();
    await next.click();
    await page.getByText('v5 · 待审核',{exact:true}).waitFor();
    await next.click();
    await page.getByRole('button',{name:'重试读取标注'}).waitFor();
    if(hits.join()!=='1,3,2,1,0'||writes.length||await approve.isEnabled())throw Error(JSON.stringify({hits,writes}));
    await next.click();
    await page.getByText('v7 · 待审核',{exact:true}).waitFor({timeout:15000});
    await page.waitForTimeout(1500);
    if(hits[4]!==2||!await canvas.isVisible()||!await approve.isEnabled()||writes.length) throw Error('late response overwrote current state');
    return {hits,writes,passed:true};
  } finally { await page.unroute(pattern); }
}
