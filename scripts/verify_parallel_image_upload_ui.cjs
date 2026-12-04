async page => {
  const origin = process.env.UPLOAD_TEST_ORIGIN || 'http://127.0.0.1:3000';
  page.setDefaultTimeout(9000);
  const source = await (await page.request.get(origin + '/src/components/ImageUploadDialog.tsx')).text();
  const react = source.match(/["'](\/node_modules\/\.vite\/deps\/react\.js\?[^"']+)["']/)[1];
  const router = source.match(/["'](\/node_modules\/\.vite\/deps\/react-router-dom\.js\?[^"']+)["']/)[1];
  const jobs = new Map();
  const associated = new Set();
  const errors = [];
  let requests = 0, allowImport = false, allowRetry = false, collectionCreated = false, settingsSaved = false;
  let individualPolls = 0, batchPolls = 0, manifest = [];
  let overcountProcessing = false;
  const finalParts = [];
  let releasePart;
  const partGate = new Promise(resolve=>{releasePart=resolve;});
  const policy = {classification_enabled:true,min_long_edge:720,base_url:'http://fixture/v1',model:'fixture',
    scene_prompt:'识别场景',scenes:['街道'],scene_groups:[{name:'室外',scenes:['街道']}]};
  await page.addInitScript(() => {
    Object.defineProperty(crypto, 'subtle', { value: undefined });
    localStorage.setItem('user', JSON.stringify({role:'admin'}));
  });
  page.on('pageerror', error => errors.push(error.message));
  await page.route('**/src/App.tsx*', route => route.fulfill({contentType:'application/javascript',
    body:`import React from '${react}';import {MemoryRouter} from '${router}';import Provider from '/src/ui/PlatformProvider.tsx';import Dialog from '/src/components/ImageUploadDialog.tsx';export default function App(){return React.createElement(MemoryRouter,null,React.createElement(Provider,null,React.createElement(Dialog,{open:true,initialName:'上传夹具',collections:[],projectId:'fixture',projectName:'批量夹具',taskType:'detection',onImported:()=>{},onClose:()=>{},onViewCollection:()=>{}})));}`}));
  await page.route('**/api/**', async route => {
    const req = route.request(), path = new URL(req.url()).pathname, method = req.method();
    if (!path.startsWith('/api/')) return route.continue();
    if (path === '/api/image-uploads/config') return route.fulfill({json:{chunk_size:256,max_file_size:10*1024**3,max_image_size:100*1024**2,max_expanded_size:20*1024**3,max_entries:200000,retention_days:7}});
    if (path === '/api/images/collections' && method === 'POST') {
      const {name} = req.postDataJSON();
      if (name !== '上传夹具') throw Error('Wrong collection selected from upload');
      collectionCreated = true;
      return route.fulfill({json:{id:'upload-collection',name}});
    }
    if (path === '/api/images/ingest-settings') {
      if (method === 'PUT') {
        const collection = new URL(req.url()).searchParams.get('collection_id'), values = req.postDataJSON();
        if (collection !== 'upload-collection' || values.classification_enabled) throw Error('Wrong rule saved');
        settingsSaved = true;
        return route.fulfill({json:values});
      }
      return route.fulfill({json:policy});
    }
    if (path === '/api/model-services') return route.fulfill({json:[]});
    if (path === '/api/model-services/prompt-defaults') return route.fulfill({json:{scene:policy.scene_prompt}});
    if (path === '/api/images/associate') {
      req.postDataJSON().image_ids.forEach(id => associated.add(id));
      return route.fulfill({json:{added_count:1,conflicts:0}});
    }
    const refreshJobs = () => {
      if (!allowImport) return;
      for (const job of jobs.values()) {
        if (!['pending', 'processing'].includes(job.status)) continue;
        job.status = job.id === 'fixture-0.jpg' && !allowRetry ? 'failed' : 'completed';
        job.error = job.status === 'failed' ? '夹具入库失败' : null;
      }
    };
    if (path === '/api/image-uploads/batches' && method === 'POST') {
      manifest = req.postDataJSON().file_keys;
      return route.fulfill({status:201,json:{id:'fixture-batch',completed_keys:[...jobs.values()].filter(job=>job.status==='completed').map(job=>job.file_key)}});
    }
    if (path === '/api/image-uploads/batches' && method === 'GET') {
      batchPolls++;
      refreshJobs();
      const count = status => [...jobs.values()].filter(job=>job.status===status).length;
      return route.fulfill({json:manifest.length?[{id:'fixture-batch',created_at:'2026-12-04T09:19:24Z',image_kind:'originals',
        total:manifest.length,completed:count('completed'),failed:count('failed'),
        processing:overcountProcessing?manifest.length+1:count('processing'),
        archive_progress:count('processing')?{processed:15,total:40}:null,
        pending:count('pending'),remaining:manifest.length-count('completed')-count('failed')}]:[]});
    }
    if (path === '/api/image-uploads/batches/fixture-batch/files') {
      return route.fulfill({json:[...jobs.values()].map(job=>({...job,upload_id:job.id}))});
    }
    if (path === '/api/image-uploads') {
      if (method === 'GET') return route.fulfill({json:[]});
      requests++;
      const payload = req.postDataJSON(), id = payload.filename;
      if (!/^[a-f0-9]{64}$/.test(payload.chunk_hashes[0])) throw Error('Hash missing on HTTP');
      if (jobs.has(id)) return route.fulfill({json:jobs.get(id)});
      const job = {id, filename:id, size:payload.size, file_key:payload.file_key, collection_id:'fixture', status:'uploading',
        uploaded_parts:[], uploaded_bytes:0, cursor:0, error:null,
        result:{imported:1,duplicates:0,filtered:0,invalid:0,ignored:0,errors:[]}};
      jobs.set(id, job);
      return route.fulfill({json:job});
    }
    const id = path.split('/')[3], job = jobs.get(id);
    if (path.includes('/parts/')) {
      const index=Number(path.split('/').pop());
      if(id==='fixture-17.jpg'){
        finalParts.push(index);
        if(finalParts.join(',')==='0,1'){
          await partGate;
          return route.abort().catch(()=>{});
        }
      }
      job.uploaded_parts.push(index);
      job.uploaded_bytes+=req.postDataBuffer().length;
      return route.fulfill({json:{received:job.uploaded_bytes}});
    }
    if (path.endsWith('/complete')) {
      job.status = id === 'fixture-1.zip' ? 'processing' : 'pending';
      return route.fulfill({json:job});
    }
    if (path.endsWith('/images')) return route.fulfill({json:{image_ids:[id],page_size:1000,total:1}});
    individualPolls++;
    refreshJobs();
    return route.fulfill({json:job});
  });
  await page.goto(origin);
  await page.getByRole('button',{name:'创建图片集并设置',exact:true}).click();
  const settings = page.getByRole('dialog',{name:'图片集入库与场景设置'});
  await settings.getByRole('checkbox',{name:'启用自动场景分类'}).uncheck();
  await settings.getByRole('button',{name:'保存设置',exact:true}).click();
  await settings.waitFor({state:'hidden'});
  if (!collectionCreated || !settingsSaved) throw Error('Upload settings did not save for the target collection');
  await page.getByLabel('上传图片或压缩包',{exact:true}).setInputFiles(Array.from({length:18}, (_,i)=>({
    name:`fixture-${i}.${i===1||i===2?'zip':'jpg'}`,buffer:i===17?Buffer.alloc(520,65):Buffer.from(`fixture-${i}`)})));
  const start = page.getByRole('button',{name:'开始 / 继续上传',exact:true});
  await start.click();
  try{
    for(let i=0;i<60&&finalParts.length<2;i++)await page.waitForTimeout(100);
    if(finalParts.join(',')!=='0,1')throw Error(`Transfer slots stayed occupied while waiting for import: jobs=${jobs.size}`);
    await page.getByRole('button',{name:'暂停上传',exact:true}).click();
    await page.getByText(/已暂停传输/).waitFor();
  }finally{releasePart();}
  await start.click();
  await page.getByText(/已完成 0 \/ 18 个文件 · 处理中 1 · 待处理 17 · 失败 0/).waitFor({timeout:7000});
  const transfer = page.getByRole('progressbar',{name:'文件传输进度'});
  await transfer.and(page.locator('[aria-valuenow="100"]')).waitFor();
  if (await transfer.getAttribute('aria-valuenow') !== '100' || jobs.size !== 18 || associated.size !== 0 || individualPolls) {
    throw Error(`Transmission waited for import: jobs=${jobs.size}, single polls=${individualPolls}`);
  }
  if(finalParts.join(',')!=='0,1,1,2')throw Error(`Resume sent an acknowledged part again: ${finalParts}`);
  const importProgress = page.getByRole('progressbar',{name:'本批入库进度'});
  await importProgress.getByText('37.5%',{exact:true}).waitFor();
  overcountProcessing = true;
  await page.getByText(/已完成 0 \/ 18 个文件 · 处理中 19 · 待处理 0 · 失败 0/).waitFor({timeout:6000});
  overcountProcessing = false;
  allowImport = true;
  await page.getByText('本批 1 个文件失败',{exact:true}).waitFor({timeout:9000});
  await page.getByText('已完成 17 / 18 个文件 · 处理中 0 · 待处理 0 · 失败 1',{exact:true}).waitFor();
  const retry = page.getByRole('button',{name:'重试失败 / 继续上传',exact:true});
  await retry.waitFor();
  if (jobs.size !== 18 || associated.size !== 17) throw Error('A failed file blocked the other files');
  allowRetry = true;
  const beforeRetry = requests;
  await retry.click();
  await page.getByText('所选文件已处理完成，可继续添加文件或关闭窗口').waitFor({timeout:9000});
  await page.getByText('已完成 18 / 18 个文件 · 处理中 0 · 待处理 0 · 失败 0',{exact:true}).waitFor();
  if (requests !== beforeRetry+1 || associated.size !== 18 || individualPolls || batchPolls>15 || errors.length) {
    throw Error(JSON.stringify({requests,associated:associated.size,individualPolls,batchPolls,errors}));
  }
  return {transfersBeforeImport:18,completed:18,individualPolls,batchPolls,failedFileRetried:true,
    multiArchiveProgress:37.5,nonnegativeWaiting:true,
    pauseAndResume:true,httpHashFallback:true,settingsSavedFromUpload:true};
}
