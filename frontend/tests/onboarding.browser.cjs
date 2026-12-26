// Run after npm run build. The browser only sees the local build and synthetic data.
const assert = require('node:assert/strict');
const path = require('node:path');
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');

(async () => {
  const browser = await chromium.launch({ channel: 'msedge', headless: true });
  try {
    const page = await browser.newPage({ serviceWorkers: 'block' });
    page.setDefaultTimeout(5000);
    const origin = 'http://127.0.0.1:3184';
    const project = { id: 'p', project_name: '示例项目', task_type: 'detection',
      label_schema: { labels: [] }, total_assets: 1, annotated_count: 0, reviewed_count: 0 };
    let role = 'annotator', query, created, releaseStats, snapshots, evaluationSets;
    const delayedStats = new Promise(resolve => { releaseStats = resolve; });
    let releaseRegistration, allowRegistration = true;
    const delayedRegistration = new Promise(resolve => { releaseRegistration = resolve; });
    const deviceQueries = [];
    let accountChecks = 0;
    const chunks = [];
    let releaseOld;
    const oldDevices = new Promise(resolve => { releaseOld = resolve; });
    await page.route('**/*', route => {
      const req = route.request(), url = new URL(req.url()), p = url.pathname;
      if (url.origin !== origin) return route.abort();
      if (req.resourceType() === 'script') chunks.push(p);
      if (!p.startsWith('/api/')) return route.fulfill({ path: path.join(__dirname, '../dist',
        req.resourceType() === 'document' && p!=='/smarteye/index.html' ? 'index.html' : p) });
      const json = data => route.fulfill({ json: data });
      if (p === '/api/auth/public-config') return delayedRegistration.then(() => json({ allow_public_register: allowRegistration }));
      if (p === '/api/auth/login') return json({ access_token: 'test-only' });
      if (p === '/api/auth/me') { accountChecks++; return json({ id: 1, role, username: 'test' }); }
      if (p === '/api/users') return json({ items: [], total: 0 });
      if (p === '/api/projects/p/assignments') return json({ user_ids: [] });
      if (p === '/api/smarteye/devices') {
        const q = url.searchParams.get('q');
        deviceQueries.push(q);
        const reply = () => json({code:0,data:{items:[{plat_id:'1',platform_name:'测试平台',device_id:q||'cam',
          device_name:q+'摄像头',scene_labels:[],scene_status:'unclassified'}],total:1}});
        return q==='旧' ? oldDevices.then(reply) : reply();
      }
      if (p.startsWith('/api/smarteye/')) return json({code:0,data:p.endsWith('/config')?{scenes:[]}:[]});
      if (p === '/api/analytics') return json({});
      if (p === '/api/model-services') return json([]);
      if (p === '/api/stats/dashboard') return delayedStats.then(() =>
        json({assets_overview:{total:1,project_references:1},annotations_overview:{total:0,approved:0,pending_review:0}}));
      if (p === '/api/images' || p.endsWith('/jobs')) return json({ items: [], total: 0 });
      if (p === '/api/projects/p') return json(project);
      if (p.endsWith('/indexes')) return json({items:[],total:0});
      if (p === '/api/validation/sets' && evaluationSets) return json({items:evaluationSets,total:evaluationSets.length});
      if (p === '/api/validation/sets') return json({items:[{id:'set',project_id:'p',project_name:'关联项目',
        name:'评估样例', labels:['汽车'],total:1,created_at:'2026-12-01T02:00:00Z'}],total:1});
      if (p === '/api/validation/runs' || p === '/api/model-repository/groups') return json({items:[],total:0,version_total:0,gpu_models:[]});
      if (p.endsWith('/snapshots')) {
        snapshots = url.searchParams;
        return json([
          {id:'new-model',format:'yolo',version_label:'第一批',created_at:'2026-12-01T01:00:00Z',manifest:{split_summary:{counts:{train:10,val:2,test:0}}}},
          {id:'legacy',format:'coco',created_at:'2026-11-01T01:00:00Z',manifest:{assets:[{split:'test'}]}}
        ]);
      }
      if (p === '/api/projects' && req.method() === 'POST') {
        created = req.postDataJSON();
        return json({ ...project, ...created });
      }
      if (p === '/api/projects') {
        query = url.searchParams;
        return json(query.has('q') ? { total: 0, items: [] } : { total: 1, items: [project] });
      }
      if (p === '/api/annotations' || p === '/api/assets') return json({ total: 0, items: [] });
      return json([]);
    });
    const signIn = async (target, direct = false) => {
      await page.goto(origin + (direct ? target : '/login?next=' + encodeURIComponent(target)));
      await page.locator('#login_username').fill('test');
      if (direct) {
        assert.equal(new URL(page.url()).searchParams.get('next'), target);
        assert.equal(accountChecks, 0);
        assert(!chunks.some(p=>p.includes('AnnotationsPage-')), '未登录不应加载审核列表');
      }
      const password = page.locator('#login_password');
      await password.fill('local-only');
      const register = page.getByRole('tab', { name: '注册' });
      if (allowRegistration) {
        releaseRegistration();
        await register.waitFor();
        assert.equal(await page.locator('#login_username').inputValue(), 'test', '注册配置返回时应保留登录名');
        assert.equal(await password.inputValue(), 'local-only');
        assert(await password.evaluate(input => document.activeElement === input), '注册配置返回时不应让用户失去输入焦点');
        allowRegistration = false;
      } else {
        assert.equal(await register.count(), 0);
      }
      await page.locator('#login button[type=submit]').click();
      await page.waitForURL(url => url.pathname !== '/login');
    };
    const target = '/annotations?project_id=p&q=car#result';
    await signIn(target, true);
    assert.equal(page.url(), origin + target);
    await page.getByText('请联系管理员设置标注类别').waitFor();
    await signIn('/gpu-servers');
    await page.waitForURL(origin + '/annotations');
    await page.getByText('示例项目', { exact: true }).waitFor();
    await page.getByText('请联系管理员设置标注类别').waitFor();
    const search = page.getByPlaceholder('按项目名称搜索');
    await search.fill(' 新项目 ');
    const beforeSearch = accountChecks;
    await search.press('Enter');
    await page.getByText('没有符合条件的项目').waitFor();
    assert.equal(query.get('q'), '新项目');
    assert.equal(query.get('page'), '1');
    assert.equal(accountChecks, beforeSearch, '更改筛选无需重复校验账户');
    role = 'admin';
    await signIn('/');
    await page.locator('.dashboard-current').getByText('示例项目', { exact: true }).waitFor();
    assert.equal(await page.locator('.dashboard-primary-link').getAttribute('href'), '/projects/p/settings?edit=1');
    releaseStats();
    const checked = accountChecks;
    await page.goto(origin + '/projects');
    await page.getByRole('heading', { name: '示例项目' }).waitFor();
    assert.equal(accountChecks, checked + 1, '首开只校验一次账户');
    assert(!chunks.some(p => p.includes('CreateProjectModal-') || p.includes('ProjectAssignments-')));
    const projectSearch = page.getByPlaceholder('按项目名称搜索');
    await projectSearch.dispatchEvent('compositionstart');
    await projectSearch.fill('车牌');
    await page.waitForTimeout(320);
    assert(!query.get('q'), '拼音还在组合时不提交搜索');
    await projectSearch.dispatchEvent('compositionend');
    await page.getByText('未找到匹配的项目').waitFor();
    assert.equal(query.get('q'), '车牌');
    await page.getByRole('button',{name:'清除筛选'}).click();
    await page.getByRole('heading', { name: '示例项目' }).waitFor();
    assert.equal(await projectSearch.inputValue(), '');
    await page.getByText('新建项目', { exact: true }).click();
    await page.locator('#project_name').fill(' 新手练习 ');
    const labels = page.locator('#labels');
    await labels.fill('汽车、行人');
    await labels.press('Enter');
    let releaseImages;
    const heldImages = new Promise(resolve=>{releaseImages=resolve;});
    await page.route('**/assets/AssetsPage-*.js', async route=>{
      await heldImages;
      return route.fallback();
    },{times:1});
    await page.getByRole('button', { name: '创建项目' }).click();
    const loadingPage = page.getByRole('status',{name:'正在加载页面'});
    try { await loadingPage.waitFor(); } finally { releaseImages(); }
    await page.waitForURL(origin + '/projects/p/images');
    await loadingPage.waitFor({state:'hidden'});
    assert.equal(created.project_name, '新手练习');
    assert.deepEqual(created.label_schema.labels, ['汽车','行人']);
    await page.goto(origin + '/projects/p/settings');
    await page.getByRole('button',{name:'分配项目成员'}).click();
    await page.getByRole('combobox',{name:'项目成员'}).waitFor();
    await page.keyboard.press('Escape');
    await page.getByRole('dialog').waitFor({state:'hidden'});
    query = undefined;
    for (const [path, label] of [['/analytics','统计项目'],['/automation','筛选项目']]) {
      const ready = page.waitForResponse(res => res.url().includes(path === '/analytics' ? '/api/analytics' : '/jobs'));
      await page.goto(origin+path);
      await ready;
      assert.equal(query, undefined, '打开列表时不应拉取全部项目');
      await page.getByRole('combobox',{name:label}).click();
      await page.getByText('示例项目',{exact:true}).first().click();
      await page.waitForURL('**?project_id=p');
      assert.equal(query.get('page_size'),'30');
      query = undefined;
    }
    await page.goto(origin+'/model-preview?view=validation');
    await page.getByText('评估样例',{exact:true}).waitFor();
    await page.getByText('关联项目',{exact:true}).waitFor();
    await page.getByText('创建验证集',{exact:true}).click();
    assert.equal(query,undefined);
    await page.getByRole('combobox',{name:'验证项目'}).click();
    await page.getByText('示例项目',{exact:true}).first().click();
    assert.equal(query.get('task_type'),'detection');
    await page.goto(origin+'/projects/p/test?view=validation');
    await page.getByText('创建验证集',{exact:true}).click();
    await page.locator('#snapshot_id').click();
    await page.getByText(/第一批 · YOLO · 2 张/).first().click();
    assert.equal(snapshots.get('split_summary'),'true');
    assert.equal(snapshots.get('detection_only'),'true');
    await page.locator('#split').click();
    await page.locator('.ant-select-item-option-content').filter({hasText:'test（测试）'}).click();
    await page.locator('#snapshot_id').click();
    await page.getByText(/COCO · 1 张/).first().click();
    const targetValidation=origin+'/projects/p/test?view=validation&training_run_id=training';
    evaluationSets=[{id:'one',name:'第一组',project_id:'p',labels:['汽车'],total:3},{id:'two',name:'第二组',project_id:'p',labels:['汽车'],total:2}];
    await page.goto(targetValidation);
    await page.getByText('第二组',{exact:true}).waitFor();
    assert.equal(await page.getByRole('button',{name:'评估模型',exact:true}).count(),2);
    assert.equal(await page.getByRole('dialog',{name:'评估检测模型'}).count(),0,'有多个验证集时不能擅自指定第一个');
    evaluationSets=[];
    await page.goto(targetValidation);
    await page.getByText('暂无验证集，管理员可先创建验证集',{exact:true}).waitFor();
    assert.equal(await page.getByRole('button',{name:'创建验证集',exact:true}).count(),1);
    assert.equal(await page.getByRole('link',{name:'查看本项目标注'}).getAttribute('href'),'/annotations?project_id=p');
    project.task_type='classification';
    await page.goto(origin+'/projects/p/test?view=validation');
    await page.getByText('图片分类项目仅提供向量检索测试',{exact:true}).waitFor();
    await page.getByRole('tab',{name:'向量检索测试'}).waitFor();
    assert.equal(await page.getByRole('tab',{name:'数据集评估'}).count(),0);
    project.task_type='detection';
    evaluationSets=undefined;
    await page.goto(origin+'/model-repository');
    await page.getByText('上传模型',{exact:true}).click();
    await page.locator('input[type=file]').first().setInputFiles({name:'sample.pt',mimeType:'application/octet-stream',buffer:Buffer.from('demo')});
    await page.locator('.ant-select').filter({hasText:'sample.pt'}).waitFor();
    query=undefined;
    await page.goto(origin+'/projects/p/capture');
    const frame=page.frameLocator('iframe[title="SmartEye 数据拉取"]');
    await frame.getByRole('row').filter({hasText:'摄像头'}).first().waitFor();
    assert.equal(query,undefined);
    const deviceSearch=frame.getByLabel('搜索设备');
    const stale=page.waitForRequest(r=>new URL(r.url()).searchParams.get('q')==='旧');
    await deviceSearch.fill('旧');await deviceSearch.press('Enter');await stale;
    const finished=page.waitForResponse(r=>new URL(r.url()).searchParams.get('q')==='旧');
    await deviceSearch.fill('新');await deviceSearch.press('Enter');
    const fresh=frame.getByRole('row').filter({hasText:'新摄像头'}).first();
    await fresh.waitFor();
    releaseOld();await finished;
    await frame.locator('body').evaluate(()=>new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done))));
    assert.equal(await fresh.isVisible(),true,'旧查询不能覆盖当前筛选');
    assert.deepEqual(deviceQueries,['','旧','新']);
    let releaseAccount;
    const heldAccount = new Promise(resolve=>{releaseAccount=resolve;});
    const previousCheck = page.waitForRequest(r=>new URL(r.url()).pathname==='/api/auth/me');
    await page.route('**/api/auth/me',async route=>{
      await heldAccount;
      await route.fulfill({json:{id:1,role:'admin',username:'previous'}});
    },{times:1});
    query = undefined;
    await page.goto(origin+'/projects');
    const oldAccount = await previousCheck;
    await page.locator('.ant-spin').first().waitFor();
    assert.equal(query, undefined, '账户校验完成前不能加载项目数据');
    role='annotator';
    await page.evaluate(()=>{
      localStorage.setItem('token','second-test-only');
      dispatchEvent(new StorageEvent('storage',{key:'token',storageArea:localStorage,newValue:'second-test-only'}));
    });
    await page.waitForURL(origin+'/annotations');
    releaseAccount();
    await oldAccount.response();
    await page.getByText('请联系管理员设置标注类别').waitFor();
    assert.equal(await page.evaluate(()=>JSON.parse(localStorage.getItem('user')).role),'annotator');
    await page.route('**/api/auth/me',route=>route.fulfill({status:503,json:{detail:'服务忙'}}),{times:1});
    await page.goto(origin+'/annotations');
    await page.getByText('读取账户信息失败，请重新登录').waitFor();
    assert.equal(await page.getByText('示例项目',{exact:true}).count(),0);
    console.log('Member return path, role fallback, project search and project labels passed');
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
