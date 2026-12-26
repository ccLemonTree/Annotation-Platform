import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import ts from 'typescript';

function imageCache(get, localStorage) {
  const revoked=[], exports={};
  const {outputText}=ts.transpileModule(
    readFileSync(new URL('../src/utils/imageBlobCache.ts',import.meta.url),'utf8'),
    {compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022,esModuleInterop:true}},
  );
  vm.runInNewContext(outputText,{
    exports, AbortController, localStorage,
    require:()=>({__esModule:true,default:{get}}),
    URL:{createObjectURL:data=>`blob:${data.name}`,revokeObjectURL:url=>revoked.push(url)},
  });
  return { ...exports, revoked };
}

test('deduplicates image requests and releases an evicted URL after its last reader', async () => {
  let requests=0;
  const exports=imageCache(async name=>{requests++;return {data:{name,size:100}};});
  const {revoked}=exports;
  const first=exports.acquireImageBlob('first'), second=exports.acquireImageBlob('first');
  assert.equal(await first.promise,'blob:first');
  assert.equal(await second.promise,'blob:first');
  assert.equal(requests,1);
  for(let index=0;index<80;index++){
    const image=exports.acquireImageBlob(String(index));
    await image.promise;
    image.release();
  }
  first.release();
  assert.deepEqual(revoked,[]);
  second.release();
  assert.deepEqual(revoked,['blob:first']);
});

test('large images respect the byte budget without revoking active previews or flushing unrelated thumbnails', async () => {
  const sizes={thumb:5000, a:36*1024**2, b:32*1024**2, huge:70*1024**2};
  const {acquireImageBlob,clearImageBlobCache,revoked}=imageCache(async name=>({data:{name,size:sizes[name]}}));
  const first=acquireImageBlob('a'), reader=acquireImageBlob('a');
  await first.promise;
  first.release();
  const thumb=acquireImageBlob('thumb'), second=acquireImageBlob('b');
  await Promise.all([thumb.promise,second.promise]);
  thumb.release();
  second.release();
  assert.deepEqual(revoked,[]);
  reader.release();
  assert.deepEqual(revoked,['blob:a']);
  const huge=acquireImageBlob('huge');
  await huge.promise;
  huge.release();
  assert.deepEqual(revoked,['blob:a','blob:huge']);
  clearImageBlobCache();
  assert.deepEqual(revoked,['blob:a','blob:huge','blob:thumb','blob:b']);
});

test('leaving a large image cancels only the last outstanding read and permits immediate retry', async () => {
  let signal;
  const {acquireImageBlob}=imageCache((name,options)=>{
    if (signal) return Promise.resolve({data:{name,size:1024}});
    signal=options.signal;
    return new Promise((_,reject)=>signal?.addEventListener('abort',()=>reject(signal.reason)));
  });
  const a=acquireImageBlob('original'), b=acquireImageBlob('original');
  a.release();
  assert.equal(signal?.aborted,false);
  b.release();
  assert.equal(signal.aborted,true);
  const retry=acquireImageBlob('original');
  await assert.rejects(a.promise,{name:'AbortError'});
  assert.equal(await retry.promise,'blob:original');
  retry.release();
});

test('a late response from the previous session cannot replace a new image at the same URL', async () => {
  let token='first', finish, requests=0;
  const {acquireImageBlob,revoked}=imageCache(() => {
    requests++;
    if(requests===1)return new Promise(resolve=>{finish=resolve;});
    return Promise.resolve({data:{name:'current',size:100}});
  }, {getItem:()=>token});
  const stale=acquireImageBlob('shared');
  const rejected=assert.rejects(stale.promise,{name:'AbortError'});
  token='second';
  const fresh=acquireImageBlob('shared');
  assert.equal(await fresh.promise,'blob:current');
  finish({data:{name:'old',size:100}});
  await rejected;
  stale.release();
  const again=acquireImageBlob('shared');
  assert.equal(await again.promise,'blob:current');
  assert.equal(requests,2);
  assert.deepEqual(revoked,['blob:old']);
  fresh.release();
  again.release();
});
