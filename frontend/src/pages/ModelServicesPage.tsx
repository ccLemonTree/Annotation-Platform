import { useEffect, useRef, useState } from 'react';
import { Link,useSearchParams } from 'react-router-dom';
import { Alert, App, Button, Card, Checkbox, Collapse, Form, Input, InputNumber, Modal, Popconfirm, Select, Space, Table, Tag, Tooltip, Typography } from 'antd';
import { PlusOutlined } from '@ant-design/icons';
import { getCurrentUser } from '../api/auth';
import { DEFAULT_DETECTION_CONFIDENCE, addDefaultModelServices, createModelService, deleteModelService, getCaptchaModel, getModelServices, getPromptDefaults, getWorkflowModel, predictModelService, saveCaptchaModel, saveWorkflowModel, supportsModelPrompt, testModelService, updateModelService } from '../api/modelServices';
import type { ModelKind, ModelProtocol, ModelService, ModelServiceConfig, ModelServiceWrite, PredictionResult, PromptDefaults } from '../api/modelServices';
import { PredictionResultView } from '../components/ModelPrediction';
import JsonInput from '../components/JsonInput';
import TrialImagePicker from '../components/TrialImagePicker';
import { DefaultPromptPreview } from '../components/PromptEditor';

const kinds: Record<ModelKind, string> = { detection: '目标检测', caption: '图像描述', llm: '文本 / 编排', embedding: 'Embedding', reranker: '重排序' };
const protocols: Record<ModelProtocol, ModelKind[]> = { model_service: ['detection', 'caption'], openai_chat: ['caption', 'llm'], openai_embedding: ['embedding'], openai_rerank: ['reranker'], jev_decide: ['caption'] };
const defaults: ModelServiceConfig = { key: '', name: '', base_url: '', endpoint: '/detect', protocol: 'model_service', kind: 'detection', model_name: '',
  enabled: true, timeout_seconds: 60, confidence: DEFAULT_DETECTION_CONFIDENCE, iou: .45, labels: [], label_mapping: {}, api_key_env: '' };
const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
type ModelForm = Omit<ModelServiceWrite, 'label_mapping'> & { label_mapping_text: string };
type TrialForm = { source: 'image_id' | 'asset_id'; reference_id: string; prompt?: string };

export default function ModelServicesPage() {
  const [params]=useSearchParams();
  const { message: notice } = App.useApp();
  const [models, setModels] = useState<ModelService[]>([]), [admin, setAdmin] = useState(false);
  const [captchaSaved, setCaptchaSaved] = useState<string | null>();
  const [captchaDraft, setCaptchaDraft] = useState<string | null>(null);
  const [captchaBusy, setCaptchaBusy] = useState(false);
  const [workflowSaved, setWorkflowSaved] = useState<string | null>();
  const [workflowDraft, setWorkflowDraft] = useState<string | null>(null);
  const [workflowBusy, setWorkflowBusy] = useState(false);
  const [loading, setLoading] = useState(false), [working, setWorking] = useState(false), [error, setError] = useState('');
  const [editing, setEditing] = useState<ModelService | null>(), [editorOpen, setEditorOpen] = useState(false), [editorError, setEditorError] = useState('');
  const [defaultsOpen, setDefaultsOpen] = useState(false);
  const [promptDefaults, setPromptDefaults] = useState<PromptDefaults>();
  const [connection, setConnection] = useState<{ ok: boolean; detail: string; models?: string[] }>();
  const [checking, setChecking] = useState<Set<string>>(new Set());
  const [trial, setTrial] = useState<ModelService>(), [trialBusy, setTrialBusy] = useState(false), [trialError, setTrialError] = useState('');
  const [trialResult, setTrialResult] = useState<{ result: PredictionResult; source: TrialForm['source']; id: string }>();
  const trialRequest = useRef(0), trialController = useRef<AbortController | null>(null);
  const [form] = Form.useForm<ModelForm>(), [trialForm] = Form.useForm<TrialForm>();
  const kind = Form.useWatch('kind', form) || 'detection';
  const protocol = Form.useWatch('protocol', form) || 'model_service';
  const clearApiKey = Form.useWatch('clear_api_key', form);
  const source = Form.useWatch('source', trialForm) || 'image_id';
  const referenceId = Form.useWatch('reference_id', trialForm);
  const load = async () => {
    setLoading(true); setError('');
    try { setModels(await getModelServices()); }
    catch { setError('模型列表读取失败，请重试'); }
    finally { setLoading(false); }
  };
  useEffect(() => { void load(); getCurrentUser().then(user => setAdmin(user.role === 'admin')).catch(() => setAdmin(false));
    getPromptDefaults().then(setPromptDefaults).catch(() => setPromptDefaults(undefined));
    return () => { trialRequest.current++; trialController.current?.abort(); };
  }, []);
  useEffect(() => {
    if (!admin) return;
    let active = true;
    getCaptchaModel().then(value => {
      if (active) { setCaptchaSaved(value); setCaptchaDraft(value); }
    }).catch(() => { if (active) setError('读取验证码识别模型失败'); });
    getWorkflowModel().then(value => {
      if (active) { setWorkflowSaved(value); setWorkflowDraft(value); }
    }).catch(() => { if (active) setError('读取工作流编排模型失败'); });
    return () => { active = false; };
  }, [admin]);
  const saveCaptcha = async () => {
    setCaptchaBusy(true);
    try {
      setCaptchaSaved(await saveCaptchaModel(captchaDraft));
      notice.success('验证码识别模型已更新');
    } finally {
      setCaptchaBusy(false);
    }
  };
  const saveWorkflow = async () => {
    setWorkflowBusy(true);
    try {
      setWorkflowSaved(await saveWorkflowModel(workflowDraft));
      notice.success('默认工作流编排模型已更新');
    } finally {
      setWorkflowBusy(false);
    }
  };
  const edit = (model?: ModelService) => {
    setEditing(model || null); setEditorError(''); form.resetFields();
    form.setFieldsValue({ ...defaults, ...model, label_mapping_text: JSON.stringify(model?.label_mapping || {}, null, 2),
      chat_prompts: {caption:promptDefaults?.caption||'',review:promptDefaults?.review||'',match_review:promptDefaults?.match_review||'',training_analysis:promptDefaults?.training_analysis||'',...model?.chat_prompts} });
    setEditorOpen(true);
  };
  const save = async () => {
    let values: ModelForm;
    try { values = await form.validateFields(); } catch { return; }
    if (!admin || working) return;
    const config: ModelServiceWrite = {
      key: values.key.trim(), name: values.name.trim(), base_url: values.base_url.trim(), endpoint: values.endpoint.trim(),
      protocol: values.protocol, kind: values.kind, model_name: values.model_name?.trim() || '', enabled: values.enabled,
      timeout_seconds: values.timeout_seconds, confidence: values.confidence, iou: values.iou,
      labels: values.labels || [], label_mapping: JSON.parse(values.label_mapping_text), api_key_env: values.api_key_env?.trim() || '',
      api_key: values.clear_api_key ? undefined : values.api_key,
      clear_api_key: values.clear_api_key,
      ...(values.protocol === 'openai_chat' && values.kind === 'caption' ? { chat_prompts: values.chat_prompts } : editing?.chat_prompts ? { chat_prompts: editing.chat_prompts } : {}),
    };
    setWorking(true); setEditorError('');
    try { if (editing) await updateModelService(editing.id, config); else await createModelService(config);
      form.resetFields(['api_key', 'clear_api_key']);
      setEditorOpen(false); notice.success(editing ? '模型已更新' : '模型已创建'); await load();
    } catch { setEditorError('保存失败，请检查模型配置；当前输入已保留'); }
    finally { setWorking(false); }
  };
  const toggle = async (model: ModelService) => {
    if (!admin || working) return;
    const { id, revision: _revision, connection_check: _connectionCheck, has_api_key: _hasApiKey, ...config } = model;
    setWorking(true); setError('');
    try { await updateModelService(id, { ...config, enabled: !model.enabled }); await load(); }
    catch { setError('启停失败，请重试'); }
    finally { setWorking(false); }
  };
  const remove = async (id: string) => {
    if (!admin || working) return;
    setWorking(true); setError('');
    try { await deleteModelService(id); await load(); notice.success('模型已删除'); }
    catch { setError('删除失败，请重试'); }
    finally { setWorking(false); }
  };
  const addDefaults = async () => {
    if (!admin || working) return;
    setWorking(true); setError('');
    try { setModels(await addDefaultModelServices()); setDefaultsOpen(false); notice.success('默认模型已补充，已有配置保留'); }
    catch { setError('添加默认模型失败，请重试'); }
    finally { setWorking(false); }
  };
  const test = async (model: ModelService) => {
    if (!admin || working) return;
    setWorking(true); setError('');
    try { setConnection(await testModelService(model.id)); }
    catch { setConnection({ ok: false, detail: '连接测试失败，请核对地址、模型 ID 或服务鉴权' }); }
    finally { setWorking(false); await load(); }
  };
  const autoCheckedRef = useRef<Set<string>>(new Set());
  const modelVersions = models.map(model => `${model.id}:${model.revision}:${model.enabled}:${model.connection_check?.checked_revision ?? ''}`).join(',');
  useEffect(() => {
    if (!admin || !models.length) return;
    const targets = models.filter(
      model =>
        model.enabled &&
        model.connection_check?.checked_revision !== model.revision &&
        !autoCheckedRef.current.has(`${model.id}:${model.revision}`),
    );
    if (!targets.length) return;
    for (const model of targets) autoCheckedRef.current.add(`${model.id}:${model.revision}`);
    let active = true, next = 0;
    setChecking(previous => new Set([...previous, ...targets.map(model => model.id)]));
    const check = async () => {
      while (active && next < targets.length) {
        const model = targets[next++];
        try { await testModelService(model.id); }
        catch { /* The server retains the offline result for the list. */ }
        finally { if (active) setChecking(previous => { const remaining = new Set(previous); remaining.delete(model.id); return remaining; }); }
      }
    };
    void Promise.all(Array.from({ length: Math.min(3, targets.length) }, check)).then(() => { if (active) void load(); });
    return () => { active = false; };
  }, [admin, modelVersions]);
  const clearTrialResult = () => { trialRequest.current++; trialController.current?.abort(); setTrialResult(undefined); setTrialError(''); setTrialBusy(false); };
  const openTrial = (model: ModelService) => {
    if (model.kind === 'reranker') return;
    clearTrialResult(); trialForm.resetFields();
    trialForm.setFieldsValue({ source: 'image_id', reference_id: '', prompt: model.kind === 'llm' ? '请用一句话介绍你的工作流编排与 Python 脚本生成能力。' : '' });
    setTrial(model);
  };
  const runTrial = async () => {
    let values: TrialForm;
    try { values = await trialForm.validateFields(); } catch { return; }
    if (!trial || trialBusy || !trial.enabled) return;
    const current = ++trialRequest.current;
    trialController.current?.abort(); trialController.current = new AbortController();
    setTrialBusy(true); setTrialError(''); setTrialResult(undefined);
    const isLlm = trial.kind === 'llm';
    const input = isLlm ? { prompt: values.prompt!.trim() } : values.source === 'asset_id' ? { asset_id: values.reference_id.trim() } : { image_id: values.reference_id.trim() };
    try {
      const result = await predictModelService(trial.id, isLlm ? input : { ...input, ...(supportsModelPrompt(trial) && values.prompt?.trim() ? { prompt: values.prompt.trim() } : {}) }, trialController.current.signal);
      if (current === trialRequest.current) setTrialResult({ result, source: values.source, id: isLlm ? '' : values.reference_id.trim() });
    } catch { if (current === trialRequest.current) setTrialError(isLlm ? '试运行失败，请检查模型配置或服务连通性' : '试运行失败，请检查图片 ID、权限和模型配置；不会写入标注'); }
    finally { if (current === trialRequest.current) setTrialBusy(false); }
  };
  const closeTrial = () => { clearTrialResult(); setTrial(undefined); };

  return <>
    {params.get('project_id')&&<div className="platform-related" style={{marginBottom:12}}><Link to={`/projects/${encodeURIComponent(params.get('project_id')!)}/prepare`}>← 返回当前项目的标注准备</Link></div>}
    <Card>
      <div className="page-toolbar">
        <Typography.Title level={4} style={{ margin: 0 }}>模型服务</Typography.Title>
        <Space wrap>
          <Link to="/model-preview">预览检测效果</Link>
          <Button aria-label="刷新" onClick={load} loading={loading} disabled={working || loading}>刷新</Button>
          {admin && <>
            <Button onClick={() => setDefaultsOpen(true)} disabled={working}>添加默认模型</Button>
            <Button aria-label="添加模型" type="primary" icon={<PlusOutlined />} onClick={() => edit()} disabled={working}>添加模型</Button>
          </>}
        </Space>
      </div>
      {admin && captchaSaved && !loading && !models.some(row=>row.id===captchaSaved&&row.enabled&&row.kind==='caption'&&row.protocol==='openai_chat') &&
        <Alert type="warning" showIcon title="当前验证码识别模型不可用，请在默认模型配置中重新选择" style={{marginBottom:12}}/>}
      {admin && workflowSaved && !loading && !models.some(row=>row.id===workflowSaved&&row.enabled&&['llm','caption'].includes(row.kind)&&row.protocol==='openai_chat') &&
        <Alert type="warning" showIcon title="当前工作流编排模型不可用，请在默认模型配置中重新选择" style={{marginBottom:12}}/>}
      {admin && <Collapse size="small" style={{marginBottom:16}} items={[{ key:'defaults', label:'默认模型配置', children:<Form layout="vertical">
        <Form.Item label="验证码识别模型" extra="用于抓图和数据拉取。留空沿用原配置。">
          <Space wrap>
            <Select aria-label="验证码识别模型" allowClear showSearch optionFilterProp="label"
              style={{width:240,maxWidth:'100%'}} placeholder="选择后保存"
              value={captchaDraft ?? undefined} onChange={value=>setCaptchaDraft(value ?? null)}
              disabled={captchaSaved === undefined || captchaBusy}
              options={models.filter(row=>row.enabled&&row.kind==='caption'&&row.protocol==='openai_chat')
                .map(row=>({value:row.id,label:row.name}))}/>
            <Button loading={captchaBusy} disabled={captchaSaved===undefined||captchaSaved===captchaDraft}
              onClick={()=>void saveCaptcha().catch(()=>{})}>保存识别模型</Button>
          </Space>
        </Form.Item>
        <Form.Item label="默认工作流 AI 编排模型" extra="用于编排项目工作流和生成 Python 脚本。">
          <Space wrap>
            <Select aria-label="默认工作流 AI 编排模型" allowClear showSearch optionFilterProp="label"
              style={{width:240,maxWidth:'100%'}} placeholder="选择后保存"
              value={workflowDraft ?? undefined} onChange={value=>setWorkflowDraft(value ?? null)}
              disabled={workflowSaved === undefined || workflowBusy}
              options={models.filter(row=>row.enabled&&['llm','caption'].includes(row.kind)&&row.protocol==='openai_chat')
                .map(row=>({value:row.id,label:`${row.name}（${kinds[row.kind]}）`}))}/>
            <Button loading={workflowBusy} disabled={workflowSaved===undefined||workflowSaved===workflowDraft}
              onClick={()=>void saveWorkflow().catch(()=>{})}>保存编排模型</Button>
          </Space>
        </Form.Item>
      </Form> }]}/>}
      {error && <Alert type="error" showIcon title={error} style={{ marginBottom: 16 }} />}
      <Table<ModelService> rowKey="id" loading={loading} dataSource={models} pagination={{ pageSize: 10, showSizeChanger: true }} scroll={{ x: 1085 }} columns={[
        { title: 'ID', dataIndex: 'id', width: 80, render: value => <Typography.Text title={value} copyable={{ text: value }} style={{ fontSize: 12, whiteSpace: 'nowrap' }}>{value.slice(0, 5)}</Typography.Text> },
        { title: '模型标识', dataIndex: 'key', width: 130, ellipsis: true }, { title: '名称', dataIndex: 'name', width: 140 },
        { title: 'URL', dataIndex: 'base_url', width: 190, ellipsis: true }, { title: 'ENDPOINT', dataIndex: 'endpoint', width: 175, ellipsis: true },
        { title: '类型', dataIndex: 'kind', width: 110, render: (value: ModelKind, record) => <><Tag>{kinds[value]}</Tag><Typography.Text type="secondary" style={{ fontSize: 12 }}>{record.protocol}</Typography.Text></> },
        { title: '启用状态', dataIndex: 'enabled', width: 90, render: value => <Tag color={value ? 'success' : 'default'}>{value ? '已启用' : '已停用'}</Tag> },
        { title: '连接状态', width: 180, render: (_, model) => {
          const check = model.connection_check?.checked_revision === model.revision ? model.connection_check : undefined;
          return <Space orientation="vertical" size={0}><Tag color={checking.has(model.id) ? 'processing' : check?.status === 'online' ? 'success' : check?.status === 'offline' ? 'error' : 'default'}>{checking.has(model.id) ? '检测中' : check?.status === 'online' ? '在线' : check?.status === 'offline' ? '离线' : '未检测'}</Tag>
            {check && <><small>{new Date(check.checked_at).toLocaleString('zh-CN')}</small>{check.status === 'offline' && <span>{check.detail}</span>}</>}
          </Space>;
        } },
        { title: '操作', key: 'actions', width: admin ? 180 : 90, fixed: 'right', render: (_, record) => <Space size="small" wrap>
          <Tooltip title={record.protocol === 'jev_decide' ? '请在项目的目标属性分析中配置属性和可选值后使用' : record.kind === 'reranker' ? '仅保存配置，部署后接入推理' : undefined}><span>
            <Button size="small" onClick={() => openTrial(record)} disabled={!record.enabled || working || record.kind === 'reranker' || record.protocol === 'jev_decide'}>试运行</Button>
          </span></Tooltip>
          {admin && <><Button aria-label="编辑" size="small" onClick={() => edit(record)} disabled={working}>编辑</Button>
            <Button aria-label={record.enabled ? '停用' : '启用'} size="small" onClick={() => toggle(record)} disabled={working}>{record.enabled ? '停用' : '启用'}</Button>
            <Button size="small" onClick={() => test(record)} disabled={working}>连接测试</Button>
            <Popconfirm title="确认删除此模型配置？" description="删除后将无法继续使用该配置预测。" okText="确认删除" cancelText="取消" onConfirm={() => remove(record.id)}>
              <Button aria-label="删除" size="small" danger disabled={working}>删除</Button>
            </Popconfirm></>}
        </Space> },
      ]} />
    </Card>
    <Modal title={editing ? '编辑模型' : '添加模型'} open={editorOpen} forceRender width={680} okText="保存模型" cancelText="取消" confirmLoading={working}
      onOk={save} onCancel={() => {
        if (!working) { form.resetFields(['api_key', 'clear_api_key']); setEditorOpen(false); }
      }} okButtonProps={{ disabled: !admin || working, 'aria-label': '保存模型' }} styles={{ body: { maxHeight: '65vh', overflowY: 'auto' } }}>
      {editorError && <Alert type="error" showIcon title={editorError} style={{ marginBottom: 16 }} />}
      <Form form={form} layout="vertical" disabled={working}>
        <Form.Item label="模型标识" name="key" extra="例如 qwen-vision" rules={[{ required: true, pattern: /^[a-zA-Z0-9_-]+$/, message: '使用字母、数字、下划线或连字符' }]}><Input aria-label="模型标识" maxLength={80} /></Form.Item>
        <Form.Item label="名称" name="name" rules={[{ required: true, whitespace: true }]}><Input aria-label="名称" maxLength={200} /></Form.Item>
        <Form.Item label="URL" name="base_url" rules={[{ required: true }, { validator: (_, value) => {
          try { const url = new URL(value); if (['http:', 'https:'].includes(url.protocol) && !url.username && !url.password && !url.search && !url.hash) return Promise.resolve(); } catch { /* invalid URL */ }
          return Promise.reject(new Error('请输入 HTTP(S) 服务地址，不含凭据、查询或片段'));
        } }]}><Input aria-label="URL" maxLength={500} placeholder="http://服务器:端口/v1" /></Form.Item>
        <Form.Item label="ENDPOINT" name="endpoint" rules={[{ required: true }, { validator: (_, value) => /^\/[A-Za-z0-9_/-]+$/.test(value) && !value.includes('//') && !value.includes('..') ? Promise.resolve() : Promise.reject(new Error('请输入以 / 开头的接口路径，不含域名、查询或跳级')) }]}><Input aria-label="ENDPOINT" maxLength={200} /></Form.Item>
        <Form.Item label="类型" name="kind" rules={[{ required: true }]}><Select aria-label="模型类型" options={Object.entries(kinds).map(([value, label]) => ({ value, label }))}
          onChange={(value: ModelKind) => {
            if (!protocols[protocol].includes(value)) form.setFieldValue('protocol', Object.keys(protocols).find(key => protocols[key as ModelProtocol].includes(value)));
            if (!editing && value === 'reranker') form.setFieldValue('enabled', false);
            if (!editing && value === 'llm' && form.getFieldValue('endpoint') === '/detect') form.setFieldValue('endpoint', '/chat/completions');
          }} /></Form.Item>
        <Form.Item label="协议" name="protocol" rules={[{ required: true }]}><Select aria-label="模型协议" onChange={value=>{if(value==='jev_decide')form.setFieldValue('endpoint','/decide');}} options={Object.entries(protocols).filter(([, values]) => values.includes(kind)).map(([value]) => ({ value, label: value==='jev_decide'?'jev_decide · JEV属性选择':value }))} /></Form.Item>
        {protocol === 'jev_decide' && <Alert type="info" showIcon title="JEV 目标属性选择" description="URL 填服务地址（含 /v1），ENDPOINT 填 /decide，模型 ID 可留空。请在项目目标属性分析中为每项属性填写可选值；不支持自由文本和正确范例，结果需人工审核。" style={{marginBottom:16}}/>}
        <Form.Item label="模型 ID" name="model_name" rules={[{ required: protocol.startsWith('openai_'), whitespace: true }]} extra="OpenAI 协议填写服务返回的准确模型 ID；JEV choice 不发送模型 ID。"><Input aria-label="模型 ID" maxLength={200} /></Form.Item>
        {protocol === 'openai_chat' && kind === 'caption' && <>
          <Typography.Title level={5}>Qwen / 视觉对话提示词</Typography.Title>
          <Typography.Paragraph type="secondary">此模型的完整核心指令。保存后对后续请求生效；已有批次使用配置快照，配置版本变化时需新建批次。恢复默认只修改当前输入，保存后生效。</Typography.Paragraph>
          {!promptDefaults && <Alert type="info" showIcon title="默认提示词暂不可用，可继续手动编辑。" action={<Button onClick={() => { getPromptDefaults().then(setPromptDefaults).catch(() => setPromptDefaults(undefined)); }}>重新读取默认提示词</Button>} />}
          <Form.Item label="描述核心提示词" name={['chat_prompts', 'caption']} rules={[{ required: true, whitespace: true, max: 8000, message: '请输入1–8000字符' }]} extra="用于单图预测和批量图片描述；单次/本批填写的提示词优先于此默认值。">
            <Input.TextArea aria-label="描述核心提示词" maxLength={8000} autoSize={{ minRows: 3, maxRows: 10 }} />
          </Form.Item>
          <DefaultPromptPreview value={promptDefaults?.caption} label="查看平台默认描述提示词" expanded={false}/>
          <Button disabled={!promptDefaults} onClick={() => form.setFieldValue(['chat_prompts', 'caption'], promptDefaults!.caption)} style={{ marginBottom: 16 }}>恢复默认描述提示词</Button>
          <Form.Item label="审核核心提示词" name={['chat_prompts', 'review']} rules={[{ required: true, whitespace: true, max: 8000, message: '请输入1–8000字符' }]} extra="用于预标注后的 AI 审核及已有标注审核。系统追加项目类别、框编号、本轮编号和 JSON 输出约束；任务中的补充审核要求也会追加。解析失败转人工，负样本和置信度规则仍由平台校验。">
            <Input.TextArea aria-label="审核核心提示词" maxLength={8000} autoSize={{ minRows: 6, maxRows: 14 }} />
          </Form.Item>
          <DefaultPromptPreview value={promptDefaults?.review} label="查看平台默认审核提示词" expanded={false}/>
          <Button disabled={!promptDefaults} onClick={() => form.setFieldValue(['chat_prompts', 'review'], promptDefaults!.review)} style={{ marginBottom: 16 }}>恢复默认审核提示词</Button>
          <Form.Item label="检索匹配审核提示词" name={['chat_prompts','match_review']} rules={[{required:true,whitespace:true,max:8000}]} extra="独立判断查询与候选图是否匹配；不向模型提供人工判定或检索分数。一致自动通过，分歧、无法判断或请求失败转人工复核。">
            <Input.TextArea aria-label="检索匹配审核提示词" maxLength={8000} autoSize={{minRows:4,maxRows:12}}/>
          </Form.Item>
          <DefaultPromptPreview value={promptDefaults?.match_review} label="查看平台默认匹配审核提示词" expanded={false}/>
          <Button disabled={!promptDefaults} onClick={()=>form.setFieldValue(['chat_prompts','match_review'],promptDefaults!.match_review)} style={{marginBottom:16}}>恢复默认匹配审核提示词</Button>
          <Form.Item label="训练效果分析提示词" name={['chat_prompts','training_analysis']} rules={[{required:true,whitespace:true,max:8000}]} extra="用于训练指标分析与历史模型对比。平台会追加原始指标、数据一致性警告及证据约束；每次分析也可单独修改提示词。">
            <Input.TextArea aria-label="训练效果分析提示词" maxLength={8000} autoSize={{minRows:4,maxRows:10}}/>
          </Form.Item>
          <DefaultPromptPreview value={promptDefaults?.training_analysis} label="查看平台默认训练分析提示词" expanded={false}/>
          <Button disabled={!promptDefaults} onClick={()=>form.setFieldValue(['chat_prompts','training_analysis'],promptDefaults!.training_analysis)} style={{marginBottom:16}}>恢复默认训练分析提示词</Button>
        </>}
        <Form.Item label="API Key（可选）" name="api_key" extra={editing?.has_api_key ? '已配置，留空保持不变' : '两项密钥设置均留空时，无需鉴权'}>
          <Input.Password aria-label="API Key" autoComplete="new-password" maxLength={4096} disabled={working || clearApiKey} />
        </Form.Item>
        {editing?.has_api_key && <Form.Item name="clear_api_key" valuePropName="checked">
          <Checkbox>清除已保存的 API Key</Checkbox>
        </Form.Item>}
        <Form.Item label="密钥环境变量名（兼容选项）" name="api_key_env" extra="未保存 API Key 时才读取此环境变量。只填写变量名，留空跳过。" rules={[{ validator: (_, value) => !value || /^(QWEN_API_KEY|EMBEDDING_API_KEY|RERANKER_API_KEY|MODEL_API_KEY_[A-Z0-9_]+)$/.test(value) ? Promise.resolve() : Promise.reject(new Error('只允许指定环境变量或 MODEL_API_KEY_ 开头的名称')) }]}>
          <Input aria-label="密钥环境变量名" maxLength={100} placeholder="QWEN_API_KEY / EMBEDDING_API_KEY / MODEL_API_KEY_…" />
        </Form.Item>
        <Space wrap align="start">
          <Form.Item label="超时（秒）" name="timeout_seconds" rules={[{ required: true }]}><InputNumber aria-label="超时秒数" min={1} max={180} precision={0} /></Form.Item>
          <Form.Item label="置信度" name="confidence" rules={[{ required: true }]}><InputNumber aria-label="置信度" min={0} max={1} step={.05} /></Form.Item>
          <Form.Item label="IoU" name="iou" rules={[{ required: true }]}><InputNumber aria-label="IoU" min={0} max={1} step={.05} /></Form.Item>
        </Space>
        <Form.Item label="类别 / SAM3 检测提示" name="labels" extra="SAM3 使用此列表作为检测提示，每项输入后回车。"><Select aria-label="模型类别列表" mode="tags" tokenSeparators={[',', '，']} maxCount={100} /></Form.Item>
        <Form.Item label="类别映射（JSON）" name="label_mapping_text" rules={[{ required: true }, { validator: (_, value) => {
          try { const parsed = JSON.parse(value); if (parsed && typeof parsed === 'object' && !Array.isArray(parsed) && Object.keys(parsed).length <= 100 && Object.entries(parsed).every(([key, target]) => key.trim() && key.length <= 100 && typeof target === 'string' && target.trim() && target.length <= 100)) return Promise.resolve(); } catch { /* invalid JSON */ }
          return Promise.reject(new Error('请输入类别到类别的 JSON 对象，例如 {"smoke":"烟雾"}'));
        } }]}><JsonInput aria-label="类别映射" autoSize={{ minRows: 2, maxRows: 6 }} /></Form.Item>
        <Form.Item name="enabled" valuePropName="checked"><Checkbox>启用模型</Checkbox></Form.Item>
      </Form>
    </Modal>
    <Modal title="添加默认模型" open={defaultsOpen} onCancel={() => { if (!working) setDefaultsOpen(false); }} onOk={addDefaults} confirmLoading={working} okText="确认添加" cancelText="取消" okButtonProps={{ 'aria-label': '确认添加', disabled: working }}>
      <Alert type="info" showIcon title="幂等补充已知默认模型，不会覆盖已有配置。" />
    </Modal>
    <Modal title="连接测试" open={!!connection} onCancel={() => setConnection(undefined)} footer={<Button aria-label="关闭" onClick={() => setConnection(undefined)}>关闭</Button>}>
      {connection && <><Alert type={connection.ok ? 'success' : 'error'} showIcon title={connection.detail} />
        {!!connection.models?.length && <Typography.Paragraph style={{ marginTop: 16 }}>可用模型：{connection.models.join('、')}</Typography.Paragraph>}</>}
    </Modal>
    <Modal title={`模型试运行 · ${trial?.name || ''}`} open={!!trial} forceRender width={760} onCancel={closeTrial} styles={{ body: { maxHeight: '65vh', overflowY: 'auto' } }}
      footer={<Space><Button aria-label="关闭" onClick={closeTrial}>关闭</Button><Button aria-label="开始试运行" type="primary" loading={trialBusy} onClick={runTrial} disabled={!trial?.enabled || trialBusy}>开始试运行</Button></Space>}>
      <Typography.Paragraph type="secondary">{trial?.kind === 'llm' ? '输入文本指令验证对话与代码生成连通性，不涉及图片与标注。' : '使用图片库或项目图片试运行，仅预览，不写入标注。'}</Typography.Paragraph>
      <Form form={trialForm} layout="vertical" onValuesChange={clearTrialResult}>
        {trial?.kind !== 'llm' && <>
          <Form.Item label="图片来源" name="source"><Select aria-label="图片来源" options={[{ value: 'image_id', label: '图片库图片 ID' }, { value: 'asset_id', label: '项目图片 asset ID' }]}
            onChange={() => trialForm.setFieldValue('reference_id', '')} /></Form.Item>
          {trial && source === 'image_id' && <Form.Item label="从图片库选择" extra="按入库时间筛选；切换筛选或翻页会清除已选图片。">
            <TrialImagePicker value={referenceId} onChange={value => { clearTrialResult(); trialForm.setFieldValue('reference_id', value || ''); }} />
          </Form.Item>}
          <Form.Item label="图片 ID" name="reference_id" rules={[{ required: true, pattern: uuid, message: '请输入有效的 UUID 图片 ID' }]}><Input aria-label="图片 ID" /></Form.Item>
        </>}
        {trial?.kind !== 'llm' && supportsModelPrompt(trial)&&<DefaultPromptPreview value={trial?.kind==='detection'?trial.labels?.join('；'):trial?.chat_prompts?.caption}
          label={trial?.kind==='detection'?'模型默认检测类别':'模型默认描述提示词'}/>}
        <Form.Item label={trial?.kind === 'llm' ? '试运行提示词' : '检测类别 / 描述文本（可选）'} name="prompt"
          rules={trial?.kind === 'llm' ? [{ required: true, whitespace: true, message: '请输入文本提示词' }] : undefined}
          extra={trial?.kind === 'llm' ? '发送纯文本对话请求检查模型响应。' : 'VLX-Seek、GroundingPI 可填写检测类别，用分号分隔，留空使用模型配置类别；Qwen 留空使用默认描述提示词。'}>
          <Input.TextArea aria-label="试运行提示词" disabled={!supportsModelPrompt(trial)} maxLength={2000} autoSize={{ minRows: 1, maxRows: 4 }} />
        </Form.Item>
      </Form>
      {trialError && <Alert type="error" showIcon title={trialError} />}
      {trialResult && <PredictionResultView key={`${trialResult.source}-${trialResult.id||'llm'}`} result={trialResult.result}
        {...(trialResult.id ? (trialResult.source === 'asset_id' ? { assetId: trialResult.id } : { imageId: trialResult.id }) : {})} />}
    </Modal>
  </>;
}
