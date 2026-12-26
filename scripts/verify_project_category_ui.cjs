async (page) => {
  const id = 'e251de70-5c16-46f4-9cd9-d90a2262539e';
  const checks = []; let changed;
  const project = { id, project_name: 'test-img', task_type: 'detection', status: 'active', description: '',
    label_schema: { labels: ['人'], retained_metadata: 'preserve' }, created_at: '2026-10-13T00:00:00Z', total_assets: 6 };
  const api = 'http://localhost:3000/api/**', asset='01ba049a-bc58-4749-848e-c3ce35979269';
  await page.addInitScript(()=>{if(location.origin==='http://localhost:3000')localStorage.setItem('token','category-fixture');});
  await page.route(api, async route => {
    const request=route.request(), path=new URL(request.url()).pathname;
    const json=data=>route.fulfill({json:data});
    if (path==='/api/auth/me') return json({id:1,role:'admin',username:'fixture'});
    if (path==='/api/projects/'+id) {
      if (request.method()==='PUT') { changed=request.postDataJSON(); Object.assign(project,changed); }
      return json(project);
    }
    if (path==='/api/model-services') return json([]);
    if (path==='/api/projects/'+id+'/used-labels') return json({labels:['人']});
    if (path==='/api/projects/'+id+'/crop-labels'||path.endsWith('/events')) return json([]);
    if (path==='/api/assets/'+asset) return json({id:asset,project_id:id,width:640,height:360,original_name:'test.jpg'});
    if (path==='/api/assets/'+asset+'/content') return route.fulfill({contentType:'image/svg+xml',body:'<svg xmlns="http://www.w3.org/2000/svg" width="640" height="360"/>'});
    if (path.endsWith('/neighbors')) return json({position:1,total:1,matched:true});
    if (path==='/api/annotations'&&request.method()==='GET') return json({items:[],total:0});
    return route.fulfill({status:599,json:{detail:'未配置的隔离接口'}});
  });
  try {
    await page.goto('http://localhost:3000/projects/'+id+'/settings');
    await page.getByRole('button', { name: '编辑名称与类别' }).click();
    const dialog = page.getByRole('dialog', { name: '编辑项目', exact: true });
    const labels = dialog.getByRole('combobox', { name: '项目标注类别', exact: true });
    await labels.fill('车'); await labels.press('Enter'); await labels.press('Escape');
    await dialog.getByRole('button', { name: '保存设置', exact: true }).click();
    await dialog.waitFor({ state: 'hidden' });
    if (JSON.stringify(changed.label_schema.labels) !== JSON.stringify(['人', '车']) || changed.label_schema.retained_metadata !== 'preserve') throw new Error('label config request loses metadata');
    checks.push('project edit exposes labels and preserves schema metadata');
    // Unconfigured legacy project must not silently become a person-detection project.
    project.label_schema = { labels: [] };
    await page.goto('http://localhost:3000/annotate/'+asset);
    await page.getByText('添加标注类别后即可画框。', { exact: true }).waitFor();
    if (!await page.getByRole('button', { name: '保存标注', exact: true }).isDisabled()) throw new Error('Unconfigured project can save');
    checks.push('unconfigured project prompts configuration instead of defaulting to person');
    return { checks, scope: 'project writes intercepted; no real project settings changed' };
  } finally { await page.unroute(api); }
}
