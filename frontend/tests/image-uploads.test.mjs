import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import ts from 'typescript';

test('resumable upload only sends the direct parent for annotated folder images', async () => {
  const exports = {};
  const requests = [];
  const { outputText } = ts.transpileModule(
    readFileSync(new URL('../src/api/imageUploads.ts', import.meta.url), 'utf8'),
    { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, esModuleInterop: true } },
  );
  vm.runInNewContext(outputText, {
    exports,
    require: path => path === './client'
      ? { post: async (url, payload) => {
        assert.equal(url, '/api/image-uploads');
        requests.push(payload.classification_label);
        return { data: { status: 'completed' } };
      } }
      : { sha256: async () => '0'.repeat(64) },
  });
  const config = { chunk_size: 1024, max_file_size: 1024, max_image_size: 1024 };
  const classification = { annotation_format: 'classification', trust_annotations: false };
  for (const [name, relative, options] of [
    ['image.png', 'dataset/train/hp/image.png', classification],
    ['dataset.zip', '', classification],
    ['image.png', 'dataset/hp/image.png', undefined],
    ['image.png', '', classification],
  ]) {
    const file = Object.assign(new Blob(['fixture']), { name, webkitRelativePath: relative });
    await exports.uploadResumable(file, 'fixture', 0, config, new AbortController().signal, () => {}, options);
  }
  assert.deepEqual(requests, ['hp', undefined, undefined, undefined]);
});
