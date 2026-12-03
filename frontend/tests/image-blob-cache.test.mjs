import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import ts from 'typescript';

test('deduplicates image requests and releases an evicted URL after its last reader', async () => {
  let requests=0;
  const revoked=[], exports={};
  const {outputText}=ts.transpileModule(
    readFileSync(new URL('../src/utils/imageBlobCache.ts',import.meta.url),'utf8'),
    {compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022,esModuleInterop:true}},
  );
  vm.runInNewContext(outputText,{
    exports,
    require:()=>({__esModule:true,default:{get:async url=>{requests++;return {data:url};}}}),
    URL:{createObjectURL:data=>`blob:${data}`,revokeObjectURL:url=>revoked.push(url)},
  });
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
