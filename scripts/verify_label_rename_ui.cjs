async (page) => {
  const id='e251de70-5c16-46f4-9cd9-d90a2262539e';
  const project={id,project_name:'test-img',task_type:'detection',status:'active',description:'',label_schema:{labels:['person']},created_at:'2026-10-13T00:00:00Z'};
  const detail='http://localhost:3000/api/projects/'+id, used=detail+'/used-labels';
  let payload;
  await page.addInitScript(()=>{if(location.origin==='http://localhost:3000')localStorage.setItem('token','rename-fixture');});
  await page.route('**/api/auth/me',route=>route.fulfill({json:{id:1,role:'admin',username:'fixture'}}));
  await page.route(detail,async route=>{
    if(route.request().method()==='PUT')payload=route.request().postDataJSON();
    await route.fulfill({json:{...project,...payload}});
  });
  await page.route(used,route=>route.fulfill({json:{labels:['人']}}));
  try {
    await page.goto('http://localhost:3000/projects/'+id+'/settings');
    await page.getByRole('button',{name:'编辑名称与类别'}).click();
    const modal=page.getByRole('dialog',{name:'编辑项目',exact:true});
    await modal.getByRole('combobox',{name:'类别映射 人',exact:true}).waitFor();
    await modal.getByRole('combobox',{name:'类别映射 人',exact:true}).click();
    await page.locator('.ant-select-dropdown:visible .ant-select-item-option-content').getByText('person',{exact:true}).click();
    await modal.getByRole('button',{name:'保存设置',exact:true}).click();
    await modal.waitFor({state:'hidden'});
    if(payload.label_renames['人']!=='person'||payload.base_label_schema.labels[0]!=='person')throw Error('Rename mapping/base config omitted');
    return {checks:['legacy used label appears in mapping','explicit source-to-target mapping submitted','base schema submitted'],scope:'browser-only project update'};
  } finally {await page.unroute('**/api/auth/me');await page.unroute(detail);await page.unroute(used);}
}
