const assert = require('node:assert/strict');
const { test } = require('node:test');
const fs = require('node:fs');
const path = require('node:path');
const ts = require('../frontend/node_modules/typescript');

function readSource(relativePath) {
  const file = path.join(__dirname, '../frontend/src', relativePath);
  return ts.createSourceFile(file, fs.readFileSync(file, 'utf8'), ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
}
const tree = readSource('pages/TrainingPage.tsx');
function find(predicate, node = tree) {
  if (predicate(node)) return node;
  return ts.forEachChild(node, child => find(predicate, child));
}
function compile(expression, scope) {
  const code = ts.transpileModule(`const callback = ${expression};`, { compilerOptions: { target: ts.ScriptTarget.ES2022 } }).outputText;
  return new Function(...Object.keys(scope), `${code}; return callback;`)(...Object.values(scope));
}
function compileFunction(name, scope = {}, file = tree) {
  const node = find(n => (ts.isFunctionDeclaration(n) || ts.isVariableDeclaration(n)) && n.name?.getText(file) === name, file);
  assert.ok(node, `Missing ${name} in ${file.fileName}`);
  const expression = ts.isVariableDeclaration(node) ? node.initializer : node;
  return compile(expression.getText(file).replace(/^export\s+/, ''), scope);
}
const errorText = compileFunction('errorText');
const snapshotSummary = compileFunction('snapshotSummary');
const parseTrainingParameters = compileFunction('parseTrainingParameters', {}, readSource('components/TrainingTrainerManager.tsx'));
function snapshot(train = 8, val = 2) {
  return { id: 'snapshot-a', format: 'coco', manifest: { labels: ['ele', 'bike'], approved_only: true,
    split_summary: { counts: { train, val, test: 0 }, invalid: 0, pending: 0, rejected: 0, unknown: 0 } } };
}
const values = { name: '烟火训练', kind: 'rfdetr_2xlarge', server_id: 'server-a', project_id: 'project-a',
  snapshot_id: 'snapshot-a', selected_labels: ['bike'], gpu_uuids: ['GPU-a', 'GPU-b'], shm_size_gb: 128,
  parameters: { epochs: 50, batch_size: 10 }, environment: { CUDA_VISIBLE_DEVICES: '0,1' } };
function harness({ editing, fail, snapshots = [snapshot()], trainer, fields = structuredClone(values) } = {}) {
  const state = { open: true, saving: [] }, requests = [];
  const set = key => value => { state[key] = value; };
  const send = async (id, input) => {
    requests.push({ id, input });
    if (fail) throw fail;
    return { id: id || 'new-run', config: input };
  };
  const save = compileFunction('save', {
    setSaving: value => state.saving.push(value), setSaveError: set('saveError'),
    catalog: { [values.kind]: { defaults: { epochs: 100, batch_size: 1 }, environment: { CUDA_VISIBLE_DEVICES: '' },
      schema: { properties: { epochs: {}, batch_size: {} } } } },
    kind: trainer?.id || values.kind, backend: 'docker', swift: false, editing,
    snapshots, snapshotSummary, trainer, parseTrainingParameters, form: { getFieldValue: key => fields[key] },
    createTrainingRun: input => send(undefined, input), updateTrainingRun: send,
    setOpen: set('open'), inspect: set('selected'), setReload: () => {}, errorText,
  });
  return { state, requests, save, set };
}

test('invalid form reports why saving was blocked and enables locating the field', () => {
  const form = find(node => ts.isJsxOpeningElement(node) && node.tagName.getText(tree) === 'Form');
  const attr = name => form.attributes.properties.find(p => p.name?.getText(tree) === name);
  assert.ok(attr('onFinishFailed'), 'Missing feedback for blocked form submission');
  let message, frame, advanced, config = [];
  const scrolls = [];
  const handler = compile(attr('onFinishFailed').initializer.expression.getText(tree), {
    setSaveError: value => { message = value; },
    setAdvancedKeys: keys => { advanced = keys; }, setConfigKeys: update => { config = update(config); },
    requestAnimationFrame: callback => { frame = callback; },
    form: { scrollToField: (name, options) => scrolls.push([name, options.focus]) },
  });
  const gpu = { name: ['gpu_uuids'], errors: ['请选择至少一张物理GPU'] };
  const env = { name: ['environment', 'CUDA_VISIBLE_DEVICES'], errors: ['请检查环境变量'] };
  handler({ errorFields: [gpu, env] });
  assert.match(message, /物理GPU/);
  assert.match(message, /环境变量/);
  frame();
  assert.deepEqual(scrolls, [[gpu.name, true]]);
  handler({ errorFields: [env] });
  assert.deepEqual(advanced, ['advanced']);
  assert.deepEqual(config, ['env']);
  frame();
  assert.deepEqual(scrolls[1], [env.name, true]);
});

test('saving requires a loaded snapshot with both training and validation data', async () => {
  for (const [snapshots, reason] of [
    [[], /冻结版本尚未加载/],
    [[{ ...snapshot(), id: 'different-snapshot' }], /冻结版本尚未加载/],
    [[snapshot(0, 10)], /缺少训练集/],
    [[snapshot(10, 0)], /缺少验证集/],
  ]) {
    const h = harness({ snapshots });
    await h.save(values);
    assert.match(h.state.saveError, reason);
    assert.deepEqual(h.state.saving, []);
    assert.equal(h.requests.length, 0);
  }
});

test('request preparation failure releases saving state and remains visible', async () => {
  const trainer = { id: 'custom-a', dataset_format: 'coco' };
  const fields = { ...values, kind: trainer.id, trainer_parameters: '[]' };
  const h = harness({ trainer, fields });
  await h.save(fields);
  assert.deepEqual(h.state.saving, [true, false]);
  assert.match(h.state.saveError, /训练参数须为 JSON 对象/);
  assert.equal(h.requests.length, 0);
});

test('API failure uses independent save feedback that list refresh cannot clear', async () => {
  const h = harness({ fail: { response: { data: { detail: '服务器连接已停用' } } } });
  await h.save(values);
  assert.deepEqual(h.state.saving, [true, false]);
  assert.equal(h.requests.length, 1);
  assert.equal(h.state.open, true);
  assert.equal(h.state.saveError, '服务器连接已停用');
  const load = find(node => ts.isVariableDeclaration(node) && node.name.getText(tree) === 'load'
    && node.initializer?.getText(tree).includes('getTrainingRuns('));
  assert.ok(load, 'Missing training list refresh');
  const refresh = compile(load.initializer.getText(tree), {
    pending: false, document: { hidden: false }, controller: new AbortController(), page: 1, contextId: values.project_id,
    getTrainingRuns: async () => ({ items: [], total: 0 }), errorText,
    setRuns: h.set('runs'), setTotal: h.set('total'), setLoading: h.set('loading'),
    setError: h.set('pageError'), setSaveError: h.set('saveError'),
  });
  await refresh();
  assert.deepEqual(h.state.runs, []);
  assert.equal(h.state.pageError, '');
  assert.equal(h.state.saveError, '服务器连接已停用');
  const alert = find(node => ts.isJsxSelfClosingElement(node) && node.tagName.getText(tree) === 'Alert'
    && node.attributes.properties.some(p => p.name?.getText(tree) === 'title' && p.initializer?.getText(tree) === '{saveError}'));
  assert.ok(alert, 'Missing dedicated save feedback in the form');
});

test('backend field validation errors are readable', () => {
  assert.match(errorText({ response: { data: { detail: [{ loc: ['body', 'dataset_path'], msg: '数据路径无效' }] } } }), /数据路径无效/);
});

for (const editing of [undefined, 'existing-run']) {
  test(`valid ${editing ? 'edit' : 'create'} preserves the supplied configuration`, async () => {
    const h = harness({ editing });
    // Collapsed fields are retained by the form even when absent from onFinish.
    await h.save({ ...structuredClone(values), parameters: undefined, environment: undefined });
    assert.deepEqual(h.state.saving, [true, false]);
    assert.equal(h.state.saveError, '');
    assert.equal(h.state.open, false);
    assert.equal(h.state.selected.id, editing || 'new-run');
    assert.equal(h.requests.length, 1);
    const { id, input } = h.requests[0];
    assert.equal(id, editing);
    for (const key of ['parameters', 'environment', 'shm_size_gb', 'gpu_uuids', 'snapshot_id', 'selected_labels'])
      assert.deepEqual(input[key], values[key], key);
    assert.equal(input.execution_backend, 'docker');
    assert.equal(input.dataset_path, '');
    assert.ok(!('project_id' in input));
  });
}

test('copying a canceled run prefills a create form and preserves the original configuration', () => {
  const state={editing:'previous-run'},set=key=>value=>{state[key]=value;};
  const form={resetFields:()=>{},setFieldsValue:set('values'),setFieldValue:(key,value)=>{state.values[key]=value;}};
  const showEdit=compileFunction('showEdit',{
    setAdvancedKeys:set('advanced'),setConfigKeys:set('config'),setRestoring:set('restoring'),setBackend:set('backend'),
    trainingServers:[{id:'server-a'}],trainers:[],setSavedTrainer:set('savedTrainer'),context:undefined,
    isJsonlTrainer:compileFunction('isJsonlTrainer'),loadSnapshots:(project,kind)=>{state.reload=[project,kind];},
    setSaveError:set('saveError'),setEditing:set('editing'),setError:set('error'),setKind:set('kind'),setServerId:set('server'),
    setGpuLoading:set('gpuLoading'),setGpuError:set('gpuError'),setGpus:set('gpus'),setSnapshots:set('snapshots'),
    setDatasetLabels:set('labels'),form,setOpen:set('open'),
  });
  const original={id:'canceled-id',name:'原训练',kind:'rfdetr_2xlarge',status:'canceled',server:{id:'server-a'},
    source:{kind:'snapshot',id:'snapshot-a',project_id:'project-a',labels:['ele','bike']},
    config:{name:'原训练',kind:'rfdetr_2xlarge',snapshot_id:'snapshot-a',selected_labels:['bike'],model_path:'/models/base.pth',
      gpu_uuids:['GPU-a','GPU-b'],parameters:{epochs:50,batch_size:64},environment:{CUDA_VISIBLE_DEVICES:'0,1'},mounts:[],
      output_root:'/runs/custom',output_subdir:'train',adapter_version:1,runtime_dataset:'/output/dataset/rfdetr'}};
  const before=JSON.stringify(original);
  showEdit(original,true);
  assert.equal(state.editing,undefined);
  assert.equal(state.values.name,'原训练 副本');
  assert.deepEqual(state.reload,[original.source.project_id,original.kind]);
  assert.deepEqual(state.labels,original.source.labels);
  assert.equal(state.values.dataset_path,'');assert.equal(state.open,true);
  for(const key of ['snapshot_id','selected_labels','model_path','gpu_uuids','parameters','environment','mounts','output_root'])
    assert.deepEqual(state.values[key],original.config[key],key);
  assert.equal(state.values.server_id,'server-a');assert.equal(state.values.project_id,'project-a');
  assert.ok(!('adapter_version' in state.values)&&!('runtime_dataset' in state.values));
  state.values.parameters.epochs=999;state.values.gpu_uuids.push('GPU-c');
  assert.equal(JSON.stringify(original),before);
});
