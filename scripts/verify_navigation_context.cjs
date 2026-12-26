async page => {
  await page.unrouteAll();page.setDefaultTimeout(8000);
  const pid='33333333-3333-4333-8333-333333333333',aid='55555555-5555-4555-8555-555555555555',next='55555555-5555-4555-8555-555555555556';
  const project={id:pid,project_name:'导航验收',task_type:'caption',label_schema:{labels:[]},total_assets:2,annotated_count:0,reviewed_count:0};
  await page.route(/^http:\/\/localhost:3000\/api\//,route=>{
    const path=new URL(route.request().url()).pathname;
    const json=body=>route.fulfill({json:body});
    if(path.endsWith('/review-claims/acquire')){
      const id=route.request().postDataJSON().preferred_id;
      if(![aid,next].includes(id))throw Error('领取图片不在当前项目');
      return json({asset_id:id,token:'local-'+id,history:[{id:'ann-'+id,asset_id:id,version:1,is_latest:true,review_status:'pending',annotation_data:{description:'示例'}}]});
    }
    if(path.endsWith('/review-claims/release')||path==='/api/analytics/activity')return json({});
    if(path.endsWith('/review-claims/progress'))return json({remaining:2,claimed:1,reviewers:[]});
    if(path.endsWith('/preannotation-batches'))return json([]);
    if(route.request().method()!=='GET')throw Error('Unexpected write');
    if(path==='/api/auth/me')return json({id:1,tenant_id:1,role:'admin',username:'验收'});
    if(path==='/api/projects/'+pid)return json(project);
    if(path.endsWith('/neighbors')){
      const first=path.includes(aid);
      return route.fulfill({headers:{'X-Annotation-Review-Filter':'1'},json:{previous_id:first?null:aid,next_id:first?next:null,position:first?1:2,total:2}});
    }
    if(path==='/api/assets/collections'||path.endsWith('/crop-labels'))return json([]);
    if(path==='/api/assets/'+aid||path==='/api/assets/'+next)return json({id:path.split('/').at(-1),project_id:pid,original_name:'test.png',source_type:'model_crop',width:50,height:100});
    if(path==='/api/annotations')return json({items:[],total:0});
    if(path.endsWith('/content'))return route.fulfill({contentType:'image/png',body:Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aC+sAAAAASUVORK5CYII=','base64')});
    if(path==='/api/auth/public-config')return json({allow_public_register:false});
    return route.fulfill({status:599,json:{detail:'未配置的隔离接口'}});
  });
  await page.goto('http://localhost:3000/login');await page.evaluate(()=>{localStorage.setItem('token','test');localStorage.setItem('user',JSON.stringify({role:'admin',username:'验收'}));});
  await page.goto(`http://localhost:3000/annotate/${aid}?from=review&project_id=${pid}&review_status=pending&page=2`);
  await page.getByRole('button',{name:'定位并跳转图片'}).click();
  await page.getByRole('link',{name:'下一张',exact:true}).click();
  await page.waitForURL(url=>url.pathname===`/annotate/${next}`);
  if(!page.url().includes('from=review')||!page.url().includes('page=2'))throw Error('下一张丢失审核来源及页码');
  await page.getByRole('link',{name:'返回审核列表',exact:true}).click();
  await page.waitForURL(url=>url.pathname==='/annotations');
  if(!page.url().includes('review_status=pending')||!page.url().includes('page=2')||page.url().includes('from=review'))throw Error('返回未恢复审核筛选');
  return {checks:['单图下一张保留审核来源','返回审核列表恢复状态与页码'],businessWrites:0};
}
