async (page) => {
  const project='22222222-2222-4222-8222-222222222222',checks=[];
  const targetProject={id:project,project_name:'test-img',task_type:'detection',label_schema:{labels:['car']},total_assets:6};
  const image={id:'image-one',original_name:'20260417170218_25223_1840.jpg',source_type:'upload',width:64,height:48,file_size:80,created_at:'2026-11-06T00:00:00Z'};
  const assets=Array.from({length:6},(_,i)=>({...image,id:'asset-'+i,project_id:project,original_name:'file-'+i+'.jpg'}));
  let association,upload,batch,offline=true,shrunk=false;
  const api='http://localhost:3000/api/**';
  const png=Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==','base64');
  await page.addInitScript(()=>{if(location.origin==='http://localhost:3000')localStorage.setItem('token','isolated-library');});
  await page.route(api,route=>{
    const req=route.request(),url=new URL(req.url()),path=url.pathname,method=req.method();
    const json=data=>route.fulfill({json:data});
    if(path==='/api/auth/me')return json({id:1,tenant_id:1,role:'admin',username:'验收'});
    if(path==='/api/projects')return json({items:[targetProject],total:1});
    if(path==='/api/projects/'+project)return json(targetProject);
    if(path.endsWith('/content'))return route.fulfill({contentType:'image/png',body:png});
    if(path.endsWith('/collections')||path.endsWith('/crop-labels'))return json([]);
    if(path==='/api/images/ingest-settings')return json({min_long_edge:0,classification_enabled:false,scenes:[]});
    if(path==='/api/assets')return json({items:assets,total:assets.length});
    if(path==='/api/images'){
      if(url.searchParams.get('q')==='batch'){
        if(url.searchParams.get('page')==='2'){shrunk=true;return json({items:[],total:20});}
        const items=Array.from({length:20},(_,i)=>({...image,id:'image-'+i,original_name:'batch-'+i+'.jpg'}));
        return json({items,total:shrunk?20:21});
      }
      if(url.searchParams.get('q')==='25223'&&offline){
        offline=false;
        return route.fulfill({status:503,json:{detail:'隔离列表故障'}});
      }
      const items=[image].filter(item=>item.original_name.includes(url.searchParams.get('q')||''));
      return json({items,total:items.length});
    }
    if(path==='/api/images/associate'&&method==='POST'){
      association=req.postDataJSON();
      return json({added_count:association.image_ids.length,asset_ids:[]});
    }
    if(path==='/api/image-uploads/config')return json({chunk_size:1024,max_file_size:100000,max_image_size:100000,max_expanded_size:100000,max_entries:100,retention_days:1});
    if(path==='/api/image-uploads/batches'){
      if(method==='POST'){
        const body=req.postDataJSON();
        if(body.project_id||body.file_keys.length!==1)throw Error('图片库上传批次错误');
        batch={...body,id:'local-batch',total:1,created_at:'2026-11-06T00:00:00Z'};
        return json({id:batch.id,completed_keys:[]});
      }
      const done=upload?.status==='completed';
      return json(batch?[{...batch,remaining:done?0:1,completed:done?1:0,failed:0,pending:done?0:1,processing:0}]:[]);
    }
    if(path==='/api/image-uploads/batches/local-batch/files'){
      if(upload.batch_id!==batch.id||upload.file_key!==batch.file_keys[0])throw Error('文件与批次不匹配');
      return json([{file_key:upload.file_key,status:upload.status,upload_id:upload.id,result:upload.result}]);
    }
    if(path==='/api/image-uploads'&&method==='POST'){
      upload={...req.postDataJSON(),id:'fixture-upload',status:'completed',uploaded_parts:[],result:{imported:1,duplicates:0,filtered:0,invalid:0,errors:[]}};
      return json(upload);
    }
    if(path==='/api/image-uploads')return json([]);
    return route.fulfill({status:599,json:{detail:'未配置的隔离接口'}});
  });
  try {
    await page.setViewportSize({width:1440,height:1000});
    await page.goto('http://localhost:3000/assets');
    await page.getByRole('region',{name:'共享数据源',exact:true}).waitFor();
    await page.locator('.page-toolbar-actions').getByRole('button',{name:'上传到图片库'}).waitFor();
    await page.getByRole('row').filter({hasText:'20260417170218_25223_1840.jpg'}).waitFor();
    if(await page.getByRole('link',{name:'标注 / 审核',exact:true}).count())throw Error('Library unexpectedly bound to a project');
    checks.push('default library shows uploaded originals without choosing project');
    const search=page.getByLabel('筛选图片名称',{exact:true});
    await search.fill('batch');await search.press('Enter');
    const firstRow=page.getByRole('row').filter({hasText:'batch-0.jpg'});
    await firstRow.waitFor();
    await Promise.all([
      page.waitForResponse(r=>{
        const u=new URL(r.url());
        return shrunk&&u.pathname==='/api/images'&&u.searchParams.get('page')==='1'&&u.searchParams.get('q')==='batch';
      }),
      page.locator('.ant-pagination-next').click(),
    ]);
    await firstRow.waitFor();
    checks.push('末页数据减少后自动返回最后一个有效页');
    await search.fill('25223');await search.press('Enter');
    const error=page.getByRole('alert').filter({hasText:'图片列表读取失败，请重试'});
    await error.waitFor();
    if(await firstRow.count()||await page.getByRole('button',{name:'删除',exact:true}).count())throw Error('筛选失败后仍可操作上一次查询的图片');
    await error.getByRole('button',{name:/^重\s*试$/}).click();
    await page.getByRole('row').filter({hasText:image.original_name}).waitFor();
    checks.push('筛选失败时移除旧图片，重试按当前条件恢复');
    await search.fill('codex-no-image');
    await search.press('Enter');
    await page.getByText('没有符合条件的图片',{exact:false}).waitFor();
    checks.push('filename filter operates without project');
    await search.fill('20260417170218');
    await search.press('Enter');
    await page.getByRole('row').filter({hasText:'20260417170218_25223_1840.jpg'}).waitFor();
    await page.getByRole('row').filter({hasText:'20260417170218_25223_1840.jpg'}).getByRole('checkbox').check();
    await page.getByRole('button',{name:'添加到标注项目（1）',exact:true}).click();
    const modal=page.getByRole('dialog',{name:'添加到标注项目',exact:true});
    const target=modal.getByRole('combobox',{name:'图片添加到的项目'});
    await target.click();await target.fill('test-img');
    await page.locator('.ant-select-dropdown:visible .ant-select-item-option-content').getByText('test-img',{exact:true}).click();
    await modal.getByRole('button',{name:'添加图片',exact:true}).click();
    await modal.waitFor({state:'hidden'});
    if(association?.project_id!==project||JSON.stringify(association.image_ids)!==JSON.stringify([image.id]))throw Error('Selected image association failed');
    checks.push('selected catalog image is explicitly added to project');
    await page.locator('.page-toolbar-actions').getByRole('button',{name:'上传到图片库'}).click();
    const uploadDialog=page.getByRole('dialog',{name:'上传到图片库',exact:true});
    await uploadDialog.getByLabel('上传图片集名称').fill('验收图片集');
    await uploadDialog.getByLabel('上传图片或压缩包').setInputFiles({name:'fixture.png',mimeType:'image/png',buffer:png});
    await uploadDialog.getByRole('button',{name:'开始 / 继续上传',exact:true}).click();
    await uploadDialog.getByText(/图片库新增 1 张/).waitFor();
    await uploadDialog.getByRole('button',{name:'关闭',exact:true}).click();
    await uploadDialog.waitFor({state:'hidden'});
    if(!upload||upload.project_id||upload.filename!=='fixture.png'||batch.collection_name!=='验收图片集')throw Error('Upload requires a project or lost its target collection');
    checks.push('upload posts directly to library without project');
    await page.goto('http://localhost:3000/assets?project_id='+project);
    await page.getByRole('region',{name:'项目图片',exact:true}).waitFor();
    await page.getByRole('link',{name:'标注 / 审核',exact:true}).first().waitFor();
    if(await page.getByRole('link',{name:'标注 / 审核',exact:true}).count()!==6)throw Error('Existing project uses changed');
    checks.push('legacy project references retain annotation entry points');
    await page.getByRole('button',{name:'复用已有数据',exact:true}).click();
    const picker=page.getByRole('dialog',{name:'复用已有数据到 test-img',exact:true});
    await picker.waitFor();
    await picker.getByRole('button',{name:'取消选图',exact:true}).click();
    await picker.waitFor({state:'hidden'});
    if(new URL(page.url()).pathname!=='/projects/'+project+'/images')throw Error('Cancelling selection lost project');
    await page.goto('http://localhost:3000/assets');
    await page.getByRole('region',{name:'共享数据源'}).waitFor();
    checks.push('project picks another batch without leaving project');
    await page.setViewportSize({width:390,height:844});
    await page.waitForFunction(()=>parseInt(getComputedStyle(document.querySelector('.platform-main')).marginLeft)===0);
    if(await page.locator('html').evaluate(el=>el.scrollWidth>el.clientWidth+1))throw Error('Narrow library overflows');
    checks.push('library controls fit narrow viewport');
    await page.screenshot({path:'output/playwright/image-library-mobile.png'});
    await page.setViewportSize({width:1440,height:1000});
    await page.waitForFunction(()=>parseInt(getComputedStyle(document.querySelector('.platform-main')).marginLeft)===216);
    await page.screenshot({path:'output/playwright/image-library-desktop.png'});
    return {checks,scope:'local catalog, project, upload and association fixtures'};
  }finally{await page.unroute(api);}
}
