import WorkflowInputFields from './workflow/WorkflowInputFields';
import { workflowTime } from '../utils/workflowTime';
import WorkflowModelSelect from './workflow/WorkflowModelSelect';
import { canSupplement, getAssets, readAnnotationFilter, readAssetImageKind } from '../api/assets';
import { inputDescription, inputQuery, type WorkflowInputFilter } from '../api/projectWork';
import { useEffect, useMemo, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { detectionLabel } from './detectionEditor';
import CursorPager from './CursorPager';
import {
  Alert,
  App,
  Button,
  Card,
  Checkbox,
  Descriptions,
  Input,
  Modal,
  Popconfirm,
  Select,
  Space,
  Table,
  Tag,
  Typography,
} from 'antd';
import { ExperimentOutlined, PlayCircleOutlined } from '@ant-design/icons';
import { isAxiosError } from 'axios';
import { getModelServices, getPromptDefaults, isModelOffline, type ModelService } from '../api/modelServices';
import type { Project } from '../api/projects';
import { attributeTargets, type AttributeSchema } from '../api/objectAttributes';
import { operations } from './WorkflowStepsFields';
import AttributeProbabilities from './AttributeProbabilities';
import WorkflowGraphBuilder from './workflow/WorkflowGraphBuilder';
import WorkflowCanvas from './workflow/WorkflowCanvas';
import WorkflowDryRunModal from './workflow/WorkflowDryRunModal';
import {
  MODEL_OPERATIONS,
  createDefaultStep,
  workflowModels,
  normalizeGraph,
} from './workflow/workflowGraph';
import {
  cancelWorkflow,
  createWorkflow,
  deleteWorkflow,
  followWorkUploads,
  getWork,
  getWorkflowHistoryConfig,
  getWorkflowOutlines,
  type WorkflowOutline,
  getWorkflows,
  getWorkflowSources,
  type WorkflowSource,
  getWorkflowTemplates,
  saveWorkflowTemplate,
  workAction,
  type WorkDetail,
  type WorkJob,
  type WorkflowDryRunNodeReport,
  type WorkflowEdge,
  type WorkflowHistoryConfig,
  type WorkflowOperation,
  type WorkflowRun,
  type WorkflowStep,
  type WorkflowTemplate,
} from '../api/projectWork';

const errorText = (error: unknown) =>
  isAxiosError(error) && typeof error.response?.data?.detail === 'string'
    ? error.response.data.detail
    : '操作失败，请重试';
const stopped = (job: WorkJob) => !!job.workflow_cancelled && !job.follow_uploads && !!job.counts.pending;
const running = (job: WorkJob) => !!job.counts.running || (!stopped(job) && !!(job.counts.pending || job.retrying_count));
const needsManualRetry = (job: WorkJob) => (job.counts.failed || 0) > (job.retrying_count || 0) || !!job.counts.cancelled;
const waitingToStart = (job: WorkJob) => job.workflow_started === false && !job.workflow_cancelled;
const completedResults = (job: WorkJob) => (job.counts.completed || 0) - (job.attribute_skipped_count || 0);
function progressRate(job:WorkJob, perMinute:number) {
  if(!perMinute||!running(job))return null;
  const left=(job.counts.pending||0)+(job.counts.running||0)+(job.retrying_count||0);
  const seconds=Math.ceil(left*60/perMinute);
  const eta=seconds<60?`${seconds} 秒`:seconds<3600?`${Math.ceil(seconds/60)} 分钟`:`${(seconds/3600).toFixed(1)} 小时`;
  return <div className="workspace-help" title="按最近两次刷新间完成的图片数估算，不含后续新增图片">
    {perMinute.toFixed(1)} 张/分钟 · 当前队列预计剩余 {eta}
  </div>;
}
const resultCount = (job: WorkJob) =>
  job.operation === 'quality'
    ? job.passed_count || 0
    : ['detect', 'filter', 'img_filter', 'box_clean'].includes(job.operation) && job.passed_count !== undefined
      ? job.passed_count
      : completedResults(job);
const resultKind = (operation?: WorkJob['operation']) =>
  operation === 'attributes' || operation === 'caption' || operation === 'classify'
    ? 'image'
    : operation === 'preannotate' || operation === 'preannotate_keypoints' || operation === 'ai_review' || operation === 'box_clean'
      ? 'detection'
      : undefined;
const canFollow = (source?: string) => source === 'originals' || source === 'crops' || source === 'all' || source === 'uploads';
const imageKinds = { originals: '项目原图', crops: '项目裁剪图', all: '全部项目图片', uploads: '仅接收新上传及抓图' };

function upstreamCropLabels(steps: WorkflowStep[], stepIndex: number, models: ModelService[], fallback: string[] = []): string[] {
  const crop = steps.slice(0, stepIndex).findLast(s => s.operation === 'crop');
  if (crop?.labels?.length) return crop.labels;
  if (crop?.model_id) return models.find(m => m.id === crop.model_id)?.labels ?? fallback;
  return fallback;
}

function HistoryConfig({ config }: { config: WorkflowHistoryConfig }) {
  const [selected,setSelected]=useState<string>();
  const [current,setCurrent]=useState<ModelService[]>();
  const [comparisonError,setComparisonError]=useState('');
  const cropEntry = config.steps.findIndex(step => step.id === config.uploaded_crop_job_id);
  const source = config.source_job_id
    ? `已有任务输出 · ${config.source_job_id}`
    : config.image_kind
      ? imageKinds[config.image_kind]
      : '未记录';
  const normalized = normalizeGraph(
    config.steps.map((s, idx) => ({ ...s, node_key: s.node_key || `step_${idx}` })),
    config.edges,
  );
  const summaries=new Map(normalized.steps.flatMap((node,index)=>{
    const s=config.steps[index];
    if(!MODEL_OPERATIONS.has(s.operation) && s.operation!=='plate_ocr')return [];
    const detail=s.operation==='preannotate_keypoints' ? s.keypoint_mode==='full_image'?'整图':s.keypoint_mode==='crop_first'?'先裁剪':''
      : ['crop','detect','preannotate'].includes(s.operation)&&s.confidence!=null?'置信度 '+s.confidence:s.prompt?.slice(0,24);
    return [[node.node_key!,{subtitle:[s.model_name||'模型未记录',s.model_revision==null?'':'V'+s.model_revision,detail].filter(Boolean).join(' · ')}] as const];
  }));
  return (
    <Space orientation="vertical" style={{ width: '100%' }} size="middle">
      <Descriptions
        size="small"
        column={1}
        items={[
          { key: 'time', label: '创建时间', children: workflowTime(config.created_at) },
          { key: 'source', label: '输入图片', children: <>{source}{inputDescription(config.input_filter) && ' · '+inputDescription(config.input_filter)}{config.source_job_id === undefined && config.image_kind && '（旧记录未保存来源任务 ID）'}</> },
          { key: 'follow', label: '创建时自动接收新图', children: config.follow_uploads == null ? '未记录' : config.follow_uploads ? '开启' : '关闭' },
          ...(cropEntry < 0 ? [] : [{ key: 'entry', label: '新上传裁剪图的起始步骤', children: `第 ${cropEntry + 1} 步 · ${operations[config.steps[cropEntry].operation]}` }]),
        ]}
      />
      <Space wrap>
        <Typography.Text type="secondary">运行时配置 · 点击节点查看参数</Typography.Text>
        <Button size="small" onClick={()=>getModelServices({enabled:true}).then(rows=>{setCurrent(rows);setComparisonError('');})
          .catch(e=>setComparisonError(errorText(e)))}>对比当前模型版本</Button>
        {comparisonError&&<Typography.Text type="danger">{comparisonError}</Typography.Text>}
      </Space>
      <WorkflowCanvas steps={normalized.steps} edges={normalized.edges} models={[]} inputLabel={source} readonly
        summaries={summaries} selectedKey={selected} onSelectNode={key=>{
          setSelected(key);
          document.getElementById('history-'+config.steps[normalized.steps.findIndex(n=>n.node_key===key)].id)?.scrollIntoView({block:'nearest'});
        }}/>
      {config.steps.map((step, index) => {
        const live=current?.find(m=>m.id===step.model_id);
        const detection = ['crop', 'detect', 'preannotate'].includes(step.operation);
        const review = step.operation === 'ai_review';
        const classify = step.operation === 'classify';
        const isModel = MODEL_OPERATIONS.has(step.operation);
        const promptLabel = classify ? '分类提示词' : review
          ? '补充审核要求'
          : step.operation === 'quality'
            ? '图片质量要求'
            : step.operation === 'filter'
              ? '筛选提示词'
              : step.operation === 'caption'
                ? '描述提示词'
                : step.operation === 'attributes'
                  ? '属性补充提示词'
                  : '检测提示词';
        const attributes =
          step.attribute_templates?.map(template => ({ name: template.name, config: template.config })) ??
          (step.attribute_schema ? [{ name: '统一使用一套属性', config: step.attribute_schema }] : []);
        return (
          <Card key={step.id} id={'history-'+step.id} size="small"
            style={{borderColor:selected===normalized.steps[index].node_key?'var(--ui-primary)':undefined}} title={`${index + 1}. ${step.title || operations[step.operation]}`}>
            <Descriptions
              size="small"
              column={1}
              items={[
                {
                  key: 'exec',
                  label: isModel ? '模型' : '执行引擎',
                  children: isModel
                    ? `${step.model_name || '未记录'}${step.model_revision == null ? '' : ` · 配置版本 ${step.model_revision}`}`
                    : step.model_name || operations[step.operation],
                },
                ...(current&&isModel?[{key:'live',label:'当前模型',children:live?
                  live.name+' · V'+live.revision+(live.revision===step.model_revision?'（版本一致）':'（版本已变更）'):'不可用或旧记录缺少模型 ID'}]:[]),
                ...(step.operation==='preannotate_keypoints'?[
                  {key:'mode',label:'识别模式',children:step.keypoint_mode==='full_image'?'整图':step.keypoint_mode==='crop_first'?'先裁剪':'未记录'},
                  {key:'pad',label:'外扩比例',children:step.keypoint_expansion==null?'未记录':Math.round(step.keypoint_expansion*10000)/100+'%'},
                  {key:'overwrite',label:'覆盖已有关键点',children:step.overwrite_keypoints==null?'未记录':step.overwrite_keypoints?'是':'否'},
                ]:[]),
                ...(['preannotate_keypoints','plate_ocr'].includes(step.operation)?[
                  {key:'points',label:'关键点',children:step.keypoint_names?.join('、')||step.resolved_keypoints?.join('、')||'未记录'},
                  {key:'targets',label:'目标类别',children:step.labels?.join('、')||'项目默认'},
                ]:[]),
                ...(detection || review ? [{ key: 'labels', label: review ? '审核类别' : '检测类别', children: step.labels?.map(detectionLabel).join('、') || (review ? '全部项目类别' : '模型默认类别') }] : []),
                ...(classify ? [
                  {key:'labels',label:'分类类别',children:step.labels?.join('、')||'全部项目类别'},
                  {key:'overwrite',label:'已有标注',children:step.overwrite_classification?'覆盖后重新审核':'保留'},
                ] : []),
                ...(detection ? [{ key: 'confidence', label: '置信度', children: step.confidence ?? '未记录' }] : []),
                ...(review ? [{ key: 'review', label: '模型框自动通过置信度', children: step.auto_approve_confidence ?? '未记录' }] : []),
                ...(step.operation === 'crop'
                  ? [
                      { key: 'expansion', label: '每侧外扩比例', children: step.expansion == null ? '未记录' : `${Math.round(step.expansion * 10000) / 100}%` },
                      { key: 'min', label: '裁剪图最小长边', children: step.min_crop_long_edge == null ? '未记录' : `${step.min_crop_long_edge} px` },
                      { key: 'inherit', label: '继承原图标注', children: step.inherit_boxes ? `中心在切图内，保留面积 ≥ ${Math.round((step.min_box_retention ?? .8)*100)}%` : '关闭' },
                      { key: 'boxes', label: '检测框映射到切图前的图片', children: step.save_input_boxes == null ? '未记录' : step.save_input_boxes ? '开启' : '关闭' },
                    ]
                  : []),
                ...(isModel && step.default_prompt && !(step.operation === 'caption' && step.prompt)
                  ? [{ key: 'default', label: '模型默认提示词', children: <span style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{step.default_prompt}</span> }]
                  : []),
                ...(isModel && (step.prompt || !detection)
                  ? [{ key: 'prompt', label: promptLabel, children: <span style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{step.prompt || (step.operation === 'caption' ? '使用模型默认设置' : '未填写')}</span> }]
                  : []),
                ...(step.review_attributes ? [{key:'review-attributes',label:'属性复核',children:'同一视觉模型独立判断两次'}] : []),
                ...(step.operation === 'attributes'
                  ? [{ key: 'attribute-prompt', label: '属性核心提示词', children: <span style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{step.attribute_prompt || '使用系统默认提示词'}</span> }]
                  : []),
                ...(step.branch_config
                  ? [{ key: 'branches', label: '分流分支', children: step.branch_config.branches.map(b => b.name).join('、') + ' + 默认兜底' }]
                  : []),
                ...(step.img_filter_config
                  ? [{ key: 'img-filter', label: '图像过滤配置', children: JSON.stringify(step.img_filter_config) }]
                  : []),
                ...(step.box_clean_config
                  ? [{ key: 'box-clean', label: '框清洗配置', children: JSON.stringify(step.box_clean_config) }]
                  : []),
                ...(step.img_transform_config
                  ? [{ key: 'img-transform', label: '图像变换配置', children: JSON.stringify(step.img_transform_config) }]
                  : []),
              ]}
            />
            {step.script_config?.code && (
              <pre style={{ marginTop: 8, padding: 10, background: 'var(--ui-code-bg, var(--ui-background))', border: '1px solid var(--ui-border)', borderRadius: 6, fontSize: 12, overflowX: 'auto' }}>
                {step.script_config.code}
              </pre>
            )}
            {attributes.map(({ name, config: attrCfg }, position) => (
              <details key={position}>
                <summary>{name} · {attributeTargets(attrCfg).join('、')}</summary>
                <ul>
                  {attrCfg.fields.map(field => (
                    <li key={field.key}>
                      <strong>{field.name}</strong> {field.instruction}{field.options.length > 0 && `（可选值 ${field.options.join('、')}）`}
                    </li>
                  ))}
                </ul>
              </details>
            ))}
          </Card>
        );
      })}
    </Space>
  );
}

export default function ProjectProcessingWorkflow({
  project,
  history = false,
  visible = true,
  loadedHistory,
  onLoadHistory,
  onConfigureAttributes,
  attributeRevision,
  onNavigate,
}: {
  project: Project;
  history?: boolean;
  visible?: boolean;
  loadedHistory?: { config: WorkflowHistoryConfig; seq: number };
  onLoadHistory?: (config: WorkflowHistoryConfig) => void;
  onConfigureAttributes: (labels?: string[]) => void;
  attributeRevision?: number;
  onNavigate: (tab: 'workflow' | 'history', sourceJobId?: string) => void;
}) {
  const { message } = App.useApp();
  const projectId = project.id;
  const [params] = useSearchParams();
  const selectedSource = params.get('source_job_id');
  const [previousSource,setPreviousSource]=useState(selectedSource);
  const requested=readAnnotationFilter(params.get('supplement'));
  const supplement=project.task_type==='detection' && canSupplement(requested);

  const [workflowName, setWorkflowName] = useState(supplement?'换模型补标':'批量处理');
  const [source, setSource] = useState<string>(selectedSource || (supplement?readAssetImageKind(params.get('image_kind')):'originals'));
  const [inputFilter,setInputFilter] = useState<WorkflowInputFilter>(supplement?{status:requested}:{});
  const [count,setCount] = useState<{key:string;value:number|'error'}>();
  const [followUploads, setFollowUploads] = useState(false);
  const supplementMode=project.task_type==='detection' && canSupplement(inputFilter.status??'all');
  // Only the untouched starter follows the filter. Editing or loading a graph pins its steps.
  const [configuredSteps,setSteps]=useState<WorkflowStep[]>();
  const [edges,setEdges]=useState<WorkflowEdge[]>([]);
  const steps=useMemo(()=>configuredSteps??[createDefaultStep(
    project.task_type==='classification'?'classify':supplementMode?'preannotate':'crop',[],
  )],[configuredSteps,project.task_type,supplementMode]);
  const targets=steps.filter(step=>step.operation==='preannotate' &&
    !edges.some(edge=>edge.target===step.node_key && edge.source!=='__input__'));
  const supplementStep=supplementMode && targets.length===1 ? targets[0] : undefined;

  const [templates, setTemplates] = useState<WorkflowTemplate[]>([]);
  const [templateId, setTemplateId] = useState<string>();
  const [templateAttributes, setTemplateAttributes] = useState<AttributeSchema>();
  const [draftBeforeTemplate, setDraftBeforeTemplate] = useState<{
    name: string;
    steps?: WorkflowStep[];
    edges: WorkflowEdge[];
    attributes?: AttributeSchema;
    inputFilter:WorkflowInputFilter;
  }>();
  const attributes = templateAttributes ?? (project.label_schema?.object_attributes as AttributeSchema | undefined);

  const [models, setModels] = useState<ModelService[]>([]);
  const [attributeDefault, setAttributeDefault] = useState<string>();
  const [qualityDefault, setQualityDefault] = useState<string>();
  const sourceJobId=canFollow(source)?undefined:source;
  const [sourceOpen,setSourceOpen]=useState(false);
  const [sourceQuery,setSourceQuery]=useState('');
  const [sourcePage,setSourcePage]=useState(1);
  const [sources,setSources]=useState<WorkflowSource[]>([]);
  const [pinned,setPinned]=useState<WorkflowSource|null>(null);
  const [moreSources,setMoreSources]=useState(false);
  const [sourceLoading,setSourceLoading]=useState(false);
  const [sourceError,setSourceError]=useState('');
  const [menuError,setMenuError]=useState('');
  type SourcePage=Awaited<ReturnType<typeof getWorkflowSources>>;
  const sourceCache=useRef(new Map<string,{expires:number;result:SourcePage;counts?:Promise<SourcePage>}>());
  const needsSource = !!sourceJobId && pinned?.id!==sourceJobId;
  const [progress, setProgress] = useState<WorkflowRun[]>();
  const [rates,setRates]=useState<Record<string,number>>({});
  const runs=progress??[];
  const [historyQuery,setHistoryQuery]=useState('');
  const [outlines,setOutlines]=useState<WorkflowOutline[]>();
  const [progressError,setProgressError]=useState('');
  const [page, setPage] = useState(1);
  const [revision, setRevision] = useState(0);
  const [configRun, setConfigRun] = useState<Pick<WorkflowRun,'id'|'name'>>();
  const [historyConfig, setHistoryConfig] = useState<WorkflowHistoryConfig>();
  const [configError, setConfigError] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [confirmQuality, setConfirmQuality] = useState(false);
  const [openJob, setOpenJob] = useState<string>();
  const [details, setDetails] = useState<WorkDetail>();
  const [detailPage, setDetailPage] = useState(1);
  const [dryRunOpen, setDryRunOpen] = useState(false);
  const [dryRunByNode, setDryRunByNode] = useState<Map<string, WorkflowDryRunNodeReport>>();
  const lastLoadedSeq = useRef(0);
  const startAttempt = useRef<{ draft: string; id: string } | undefined>(undefined);
  const [copiedModels,setCopiedModels]=useState<WorkflowHistoryConfig['steps']>([]);
  const pendingModelNames = useRef<Map<string, string>>(new Map());

  const applyHistoryConfig = (config: WorkflowHistoryConfig) => {
    setCopiedModels(config.steps.filter(s=>MODEL_OPERATIONS.has(s.operation)));
    const modelNameMap = new Map<string, string>();
    let extractedSchema: AttributeSchema | undefined;
    const mappedSteps: WorkflowStep[] = config.steps.map((s, idx) => {
      const nodeKey = s.node_key || `step_${idx}`;
      const matchedModelId =
        s.model_id ||
        (s.model_name ? models.find(m => m.name === s.model_name)?.id : undefined) ||
        null;
      if (!matchedModelId && s.model_name) modelNameMap.set(nodeKey, s.model_name);
      if (s.attribute_schema && !s.attribute_templates && !extractedSchema) extractedSchema = s.attribute_schema;
      return {
        node_key: nodeKey,
        title: s.title,
        operation: s.operation,
        model_id: matchedModelId,
        prompt: s.prompt,
        attribute_prompt: s.attribute_prompt,
        review_attributes: s.review_attributes,
        labels: s.labels ? [...s.labels] : undefined,
        confidence: s.confidence,
        expansion: s.expansion,
        min_crop_long_edge: s.min_crop_long_edge,
        save_input_boxes: s.save_input_boxes,
        inherit_boxes: s.inherit_boxes,
        min_box_retention: s.min_box_retention,
        keypoint_mode:s.keypoint_mode,
        keypoint_expansion:s.keypoint_expansion,
        keypoint_names:s.keypoint_names?.slice(),
        overwrite_keypoints:s.overwrite_keypoints,
        overwrite_classification: s.overwrite_classification,
        auto_approve_confidence: s.auto_approve_confidence,
        attribute_templates: s.attribute_templates ? structuredClone(s.attribute_templates) : undefined,
        branch_config: s.branch_config ? structuredClone(s.branch_config) : undefined,
        img_filter_config: s.img_filter_config ? structuredClone(s.img_filter_config) : undefined,
        box_clean_config: s.box_clean_config ? structuredClone(s.box_clean_config) : undefined,
        img_transform_config: s.img_transform_config ? structuredClone(s.img_transform_config) : undefined,
        script_config: s.script_config ? structuredClone(s.script_config) : undefined,
      };
    });
    pendingModelNames.current = modelNameMap;
    const norm = normalizeGraph(mappedSteps, config.edges ? structuredClone(config.edges) : undefined);
    setWorkflowName(config.name || '批量处理');
    setSteps(norm.steps);
    setEdges(norm.edges);
    setInputFilter(config.input_filter??{});
    if (config.source_job_id) {
      setSource(config.source_job_id);
      setFollowUploads(false);
    } else if (config.image_kind) {
      setSource(config.image_kind);
      setFollowUploads(config.image_kind === 'uploads' ? true : !!config.follow_uploads);
    }
    setTemplateAttributes(extractedSchema);
    setTemplateId(undefined);
    setDryRunByNode(undefined);
    setError('');
    message.success('已载入历史工作流配置，请核对模型与输入范围后启动');
  };

  useEffect(() => {
    if (history || !loadedHistory || loadedHistory.seq === lastLoadedSeq.current) return;
    lastLoadedSeq.current = loadedHistory.seq;
    applyHistoryConfig(loadedHistory.config);
  }, [history, loadedHistory]);

  useEffect(() => {
    if (history || !models.length || !pendingModelNames.current.size) return;
    setSteps(prev =>
      prev?.map(step => {
        if (step.model_id || !step.node_key) return step;
        const wantedName = pendingModelNames.current.get(step.node_key);
        const found = wantedName ? models.find(m => m.name === wantedName) : undefined;
        if (found) {
          pendingModelNames.current.delete(step.node_key);
          return { ...step, model_id: found.id };
        }
        return step;
      }),
    );
  }, [history, models]);

  const selectedOutput = pinned?.id===source ? pinned : sources.find(job=>job.id===source);
  const blockedSource = !!sourceJobId && (needsSource || !!selectedOutput?.disabled_reason || !!sourceError);

  useEffect(() => {
    if (history) return;
    let active = true;
    getWorkflowTemplates()
      .then(rows => { if (active) setTemplates(rows); })
      .catch(cause => { if (active) setError(errorText(cause)); });
    return () => { active = false; };
  }, [projectId, history]);

  useEffect(() => {
    if (history) return;
    let active = true;
    getModelServices({ enabled: true })
      .then(rows => { if (active) setModels(rows); })
      .catch(cause => { if (active) setError(errorText(cause)); });
    getPromptDefaults()
      .then(defaults => {
        if (active) {
          setAttributeDefault(defaults.attributes);
          setQualityDefault(defaults.quality);
        }
      })
      .catch(() => { if (active) setError('读取默认提示词失败，请刷新任务与模型后重试。'); });
    return () => { active = false; };
  }, [revision, history]);

  if(previousSource!==selectedSource){
    setPreviousSource(selectedSource);
    if(!history && selectedSource){
      setSource(selectedSource);
      setFollowUploads(false);
      setDryRunByNode(undefined);
    }
  }

  useEffect(() => {
    if (history || !sourceJobId || !needsSource) return;
    const controller=new AbortController();
    setSourceError('');
    getWorkflowSources(projectId,1,'',sourceJobId,controller.signal)
      .then(({selected})=>{
        if(controller.signal.aborted)return;
        setPinned(selected);
        if(!selected)setSourceError('来源任务已删除或不可用，请重新选择输入图片。');
      })
      .catch(cause=>{if(!controller.signal.aborted)setSourceError(errorText(cause));});
    return ()=>controller.abort();
  },[history,projectId,sourceJobId,needsSource,revision]);

  useEffect(() => {
    if (history || !sourceOpen) return;
    const controller=new AbortController();
    const query=sourceQuery.trim();
    const key=JSON.stringify([projectId,revision,query,sourcePage]);
    const cache=sourceCache.current;
    let statsTimer:ReturnType<typeof setTimeout>|undefined;
    setMenuError('');
    const timer=setTimeout(async ()=>{
      setSourceLoading(true);
      try {
        const cached=cache.get(key);
        const result=cached && cached.expires>Date.now()?cached.result:
          await getWorkflowSources(projectId,sourcePage,query,undefined,controller.signal);
        if (controller.signal.aborted) return;
        if(result!==cached?.result){
          if(cache.size>=20)cache.clear();
          cache.set(key,{result,expires:Date.now()+60000});
        }
        setSources(prev=>sourcePage===1?result.items:
          [...new Map([...prev,...result.items].map(row=>[row.id,row])).values()]);
        setMoreSources(result.has_more);
        // Share the slow count across reopens. It must never block or replace a selected source.
        const entry=cache.get(key);
        if(entry && result.items.some(row=>row.output_count==null)){
          statsTimer=setTimeout(async ()=>{
            try {
              entry.counts??=getWorkflowSources(projectId,sourcePage,query,undefined,undefined,false);
              const stats=await entry.counts;
              const byId=new Map(stats.items.map(row=>[row.id,row]));
              const enrich=(rows:WorkflowSource[])=>rows.map(row=>byId.get(row.id)??row);
              entry.result={...result,items:enrich(result.items)};
              if(!controller.signal.aborted)setSources(enrich);
            } catch {
              // Keep the lightweight menu usable. The selected scope has its own count.
              entry.counts=undefined;
            }
          },800);
        }
      } catch (cause) {
        if(!controller.signal.aborted)setMenuError(errorText(cause));
      } finally {
        if(!controller.signal.aborted)setSourceLoading(false);
      }
    },sourceQuery && sourcePage===1?250:0);
    return ()=>{clearTimeout(timer);clearTimeout(statsTimer);controller.abort();};
  },[projectId,sourceOpen,sourcePage,sourceQuery,history,revision]);

  useEffect(() => { if (history && visible) setPage(1); }, [history, visible]);

  useEffect(()=>{
    if(!history||!visible)return;
    const controller=new AbortController();
    setProgress(undefined);
    setOutlines(undefined);
    setProgressError('');
    getWorkflowOutlines(projectId,page,controller.signal,historyQuery)
      .then(rows=>{if(!controller.signal.aborted)setOutlines(rows);})
      .catch(()=>{/* The full history request also supplies the list and handles errors. */});
    return ()=>controller.abort();
  },[projectId,page,history,visible,historyQuery]);

  useEffect(() => {
    if (!history || !visible) return;
    const controller=new AbortController();
    let active = true, pending = false, shouldPoll = true;
    let previous: Map<string,number>|undefined;
    let sampledAt=0;
    let lastRows:WorkflowRun[]=[];
    let refreshCount=0;
    const changing=(run:WorkflowRun)=>run.steps.some(job=>running(job)||job.follow_uploads)||
      (run.steps.some(waitingToStart)&&!run.steps.some(job=>job.counts.failed||job.counts.cancelled));
    const read = async () => {
      if (pending) return;
      pending = true;
      try {
        const updating=lastRows.filter(changing);
        const partial=updating.length>0&&updating.length<lastRows.length&&++refreshCount%10!==0;
        const includeDetails=openJob&&(!partial||updating.some(run=>run.steps.some(job=>job.id===openJob)));
        const fresh=await getWorkflows(projectId,page,controller.signal,historyQuery,partial?updating.map(run=>run.id):undefined,
          includeDetails?{detail_job_id:openJob,detail_page:detailPage}:undefined);
        const rows=partial?lastRows.map(old=>fresh.find(row=>row.id===old.id)??old):fresh;
        lastRows=rows;
        if (!active)return;
        const now=performance.now();
        const elapsed=now-sampledAt;
        const current=new Map<string,number>();
        const speeds:Record<string,number>={};
        for(const run of rows)for(const job of run.steps){
          const done=job.counts.completed||0;
          const before=previous?.get(job.id);
          if(before!==undefined&&done>before&&elapsed>=1000&&elapsed<120000)
            speeds[job.id]=(done-before)*60000/elapsed;
          current.set(job.id,done);
        }
        previous=current;
        sampledAt=now;
        setRates(speeds);
        setProgress(rows);
        setProgressError('');
        shouldPoll = rows.some(changing);
        if (includeDetails) {
          const detail=fresh.flatMap(run=>run.steps).find((job):job is WorkDetail =>
            job.id===openJob && 'items' in job && Array.isArray(job.items));
          // Older servers return only summaries, and an open job may have moved off this page.
          const current=detail??await getWork(projectId,openJob,detailPage,controller.signal);
          if (active) setDetails(current);
          shouldPoll ||= running(current)||!!current.follow_uploads||waitingToStart(current);
        }
      } catch (cause) {
        if (active) setProgressError(errorText(cause));
      } finally {
        pending = false;
      }
    };
    void read();
    const timer = setInterval(() => { if (shouldPoll && !document.hidden) void read(); }, 3500);
    return () => { active = false; controller.abort(); clearInterval(timer); };
  }, [projectId, page, revision, history, visible, historyQuery, openJob, detailPage]);

  useEffect(() => {
    if (!configRun) return;
    let active = true;
    getWorkflowHistoryConfig(projectId, configRun.id)
      .then(config => { if (active) setHistoryConfig(config); })
      .catch(cause => { if (active) setConfigError(errorText(cause)); });
    return () => { active = false; };
  }, [projectId, configRun]);

  const validateBeforeSaveOrRun = (): boolean => {
    if (!workflowName.trim()) {
      setError('请填写工作流名称。');
      return false;
    }
    const invalidModelIdx = steps.findIndex(
      step =>
        MODEL_OPERATIONS.has(step.operation) &&
        !models.some(m => m.id === step.model_id && m.enabled !== false && !isModelOffline(m)),
    );
    if (invalidModelIdx >= 0) {
      setError(`第 ${invalidModelIdx + 1} 步「${steps[invalidModelIdx].title || operations[steps[invalidModelIdx].operation]}」尚未选择可用在线模型。`);
      return false;
    }
    if (steps.some(step => step.operation === 'preannotate_keypoints') &&
        (project.task_type !== 'detection' || !project.label_schema?.keypoints?.length)) {
      setError('请先在检测工作台设置项目关键点。');
      return false;
    }
    if (steps.some(step => step.operation === 'attributes' && step.attribute_templates == null) && !attributes) {
      setError('请先保存目标与属性配置。');
      return false;
    }
    return true;
  };

  const submit = async (confirmed = false) => {
    if (busy || blockedSource || (matched === 0 && !followUploads) || !validateBeforeSaveOrRun()) return;
    if (!confirmed && steps.some(step => step.operation === 'quality')) {
      setConfirmQuality(true);
      return;
    }
    const kind = (['originals', 'crops', 'all', 'uploads'] as const).find(value => value === source);
    const input = {
      name: workflowName.trim(),
      image_kind: kind || 'all' as const,
      source_job_id: kind ? undefined : source,
      input_filter:inputFilter,
      follow_uploads: canFollow(kind) && !!followUploads,
      attribute_schema: templateAttributes,
      steps,
      edges,
    };
    const draft = JSON.stringify([projectId, input]);
    if (startAttempt.current?.draft !== draft) {
      const id = Array.from(crypto.getRandomValues(new Uint32Array(4)), value => value.toString(16).padStart(8, '0')).join('');
      startAttempt.current = { draft, id };
    }
    const requestId = startAttempt.current.id;
    setBusy(true);
    setError('');
    try {
      await createWorkflow(projectId, { ...input, request_id: requestId });
      startAttempt.current = undefined;
      onNavigate('history');
    } catch (cause) {
      const status = isAxiosError(cause) ? cause.response?.status : undefined;
      if (status && status >= 400 && status < 500 && status !== 408) {
        startAttempt.current = undefined;
        setError(errorText(cause));
      } else {
        setError('暂时无法确认启动结果。请查看工作流历史，或用当前配置再次点击启动以核对本次请求。');
      }
    } finally {
      setBusy(false);
    }
  };

  const loadTemplate = (id: string) => {
    const template = templates.find(row => row.id === id);
    if (!template) return;
    if (!draftBeforeTemplate) {
      setDraftBeforeTemplate({
        name: workflowName,
        steps: structuredClone(configuredSteps),
        edges: structuredClone(edges),
        attributes: templateAttributes, inputFilter,
      });
    }
    const norm = normalizeGraph(structuredClone(template.steps), template.edges ? structuredClone(template.edges) : undefined);
    setWorkflowName(template.name);
    setSteps(norm.steps);
    setEdges(norm.edges);
    setDryRunByNode(undefined);
    setTemplateId(id);
    setInputFilter(template.input_filter??{});
    setTemplateAttributes(template.attribute_schema ?? undefined);
  };

  const undoTemplate = () => {
    setTemplateId(undefined);
    if (!draftBeforeTemplate) return;
    setInputFilter(draftBeforeTemplate.inputFilter);
    setWorkflowName(draftBeforeTemplate.name);
    setSteps(draftBeforeTemplate.steps);
    setEdges(draftBeforeTemplate.edges);
    setTemplateAttributes(draftBeforeTemplate.attributes);
    setDraftBeforeTemplate(undefined);
    setDryRunByNode(undefined);
  };

  const saveTemplate = async () => {
    if (!validateBeforeSaveOrRun()) return;
    const needsAttributes = steps.some(step => step.operation === 'attributes' && step.attribute_templates == null);
    setBusy(true);
    setError('');
    try {
      const saved = await saveWorkflowTemplate({
        name: workflowName.trim(), input_filter:inputFilter,
        steps,
        edges,
        attribute_schema: needsAttributes ? attributes : undefined,
      });
      setTemplates(rows => [...rows.filter(r => r.id !== saved.id), saved]);
      setTemplateId(saved.id);
      message.success(`已保存工作流模板「${saved.name}」`);
    } catch (cause) {
      setError(errorText(cause));
    } finally {
      setBusy(false);
    }
  };

  const act = async (action: () => Promise<unknown>) => {
    setBusy(true);
    setError('');
    try {
      await action();
      setRevision(value => value + 1);
    } catch (cause) {
      setError(errorText(cause));
    } finally {
      setBusy(false);
    }
  };

  const inspect = (id: string) => {
    if(openJob===id && detailPage===1)return;
    setOpenJob(id);
    setDetails(undefined);
    setDetailPage(1);
  };

  const resultLink = (job: WorkJob) => {
    const search = new URLSearchParams({ work_job_id: job.id });
    const kind = job.operation === 'plate_ocr' ? (project.task_type === 'detection' ? 'detection' : 'image') : resultKind(job.operation);
    if (kind) search.set('kind', kind);
    if (job.operation === 'crop' || job.operation === 'img_transform') search.set('image_kind', 'crops');
    return `/projects/${projectId}/images?${search}`;
  };

  const sourceGroups = new Map<string, {label:string;options:{value:string;label:string;disabled:boolean}[]}>();
  const stepName=(job:WorkflowSource)=>job.step==null?job.title:`第 ${job.step+1} 步 · ${job.title}`;
  for (const job of sources) {
    const key=job.workflow_id||'standalone';
    const group=sourceGroups.get(key)??{label:job.workflow_id?
      `已有任务输出 · ${job.workflow_name||'工作流'} · ${workflowTime(job.created_at)}`:'已有任务输出 · 单项任务',options:[]};
    group.options.push({value:job.id,label:stepName(job),disabled:!!job.disabled_reason});
    sourceGroups.set(key,group);
  }
  const projectImages=Object.entries(imageKinds).filter(([,label])=>label.includes(sourceQuery.trim()))
    .map(([value,label])=>({value,label,disabled:false}));
  const sourceOptions=[...(projectImages.length?[{label:'项目图片',options:projectImages}]:[]),...sourceGroups.values()];
  const refreshSources=()=>{
    setPinned(null);
    setMenuError('');
    sourceCache.current.clear();
    setSourcePage(1);
    setSourceError('');
    setRevision(v=>v+1);
  };
  const currentSourceLabel = !sourceJobId ? imageKinds[source as keyof typeof imageKinds]
    : selectedOutput ? [selectedOutput.workflow_name,stepName(selectedOutput)].filter(Boolean).join(' · ')
    : `任务输出 · ${source.slice(0,8)}`;
  const searchSources=(q:string)=>{
    if(q===sourceQuery && sourcePage===1)return;
    setSourceLoading(true);
    setSourceQuery(q);
    setSourcePage(1);
    setMoreSources(false);
    setSources([]);
  };

  const dryRunImageKind: 'originals' | 'crops' | 'all' =
    source === 'crops' ? 'crops' : source === 'originals' ? 'originals' : 'all';
  const description=inputDescription(inputFilter);
  const countKey=JSON.stringify([projectId,source,inputFilter,revision]);
  const matched=count?.key===countKey?count.value:'loading';
  useEffect(()=>{
    if(history || source==='uploads')return;
    const controller=new AbortController();
    const timer=setTimeout(()=>{
      getAssets({project_id:projectId,image_kind:dryRunImageKind,work_job_id:sourceJobId,
        ...inputQuery(inputFilter),page:1,page_size:1},controller.signal)
        .then(result=>{if(!controller.signal.aborted)setCount({key:countKey,value:result.total});})
        .catch(()=>{if(!controller.signal.aborted)setCount({key:countKey,value:'error'});});
    },200);
    return ()=>{clearTimeout(timer);controller.abort();};
  },[projectId,history,source,dryRunImageKind,sourceJobId,inputFilter,countKey]);


  return (
    <Space orientation="vertical" size="middle" style={{ width: '100%' }}>
      {error && <Alert showIcon type="error" title={error} closable onClose={() => setError('')} />}

      {!history && (
        <Card title="新建处理工作流" size="small">
          <p className="workspace-help">
            支持通过自然语言由 AI 自动编排，也可在下方流程图中混排「AI 模型 + 免模型规则 + 条件分流 + Python 安全脚本」。每张图片完成后即时流向下游节点。
          </p>

          <Space wrap style={{ marginBottom: 14 }}>
            <Select
              aria-label="载入工作流模板"
              placeholder="载入工作流模板"
              value={templateId}
              allowClear
              showSearch
              optionFilterProp="label"
              style={{ width: 230 }}
              disabled={busy}
              options={templates.map(row => ({ value: row.id, label: row.name }))}
              onSelect={loadTemplate}
              onClear={undoTemplate}
            />
            {draftBeforeTemplate && <Button disabled={busy} onClick={undoTemplate}>撤回载入</Button>}
            <Button disabled={busy} onClick={() => void saveTemplate()}>保存为模板</Button>
            <Link to="/projects/workflow-templates">管理模板</Link>
            <Typography.Text type="secondary">模板跨项目共享，载入后可继续用 AI 或点击节点微调。</Typography.Text>
          </Space>

          <Space wrap align="start" style={{ marginBottom: 8, width: '100%' }}>
            <div>
              <label htmlFor="wf-name-input" style={{ display: 'block', marginBottom: 4, color: 'var(--ui-muted)', fontSize: 13 }}>
                * 工作流名称
              </label>
              <Input
                id="wf-name-input"
                aria-label="工作流名称"
                style={{ width: 220 }}
                maxLength={100}
                disabled={busy}
                value={workflowName}
                onChange={e => setWorkflowName(e.target.value)}
              />
            </div>
            <div>
              <label htmlFor="wf-source-select" style={{ display: 'block', marginBottom: 4, color: 'var(--ui-muted)', fontSize: 13 }}>
                * 输入图片
              </label>
              <Select
                id="wf-source-select"
                aria-label="输入图片"
                showSearch={{filterOption:false,onSearch:searchSources}}
                style={{width:'min(460px, 72vw)'}}
                popupMatchSelectWidth={false}
                styles={{popup:{root:{width:'min(560px, 90vw)'}}}}
                virtual={false}
                listHeight={490}
                disabled={busy}
                open={sourceOpen}
                loading={sourceLoading||(needsSource&&!sourceError)}
                value={source}
                options={sourceOptions}
                labelRender={()=>selectedOutput?
                  `${currentSourceLabel} · ${workflowTime(selectedOutput.created_at)}`:currentSourceLabel}
                notFoundContent={sourceLoading||menuError?null:'未找到匹配的工作流或步骤'}
                popupRender={menu=><>{menu}{(sourceLoading||menuError)&&
                  <div style={{padding:8}}>{sourceLoading?'正在读取历史工作流…':menuError}</div>}</>}
                onOpenChange={open=>{
                  setSourceOpen(open);
                  if(open)setSourceLoading(true);
                  if(!open){setSourceLoading(false);setSourceQuery('');setSourcePage(1);setSources([]);}
                }}
                onPopupScroll={event=>{
                  const list=event.currentTarget;
                  if(moreSources&&!sourceLoading&&list.scrollTop+list.clientHeight>=list.scrollHeight-32){
                    setMoreSources(false);setSourcePage(n=>n+1);
                  }
                }}
                optionRender={option=>{
                  const job=sources.find(item=>item.id===option.value);
                  if(!job)return option.label;
                  const detail=[!job.workflow_id&&workflowTime(job.created_at),job.target_labels?.join('、'),
                    job.disabled_reason||(job.partial?'部分完成':'')].filter(Boolean).join(' · ');
                  return <div style={{whiteSpace:'normal'}}>
                    <div style={{display:'flex',gap:12,justifyContent:'space-between'}}>
                      <strong>{stepName(job)}</strong>
                      {job.output_count!=null&&<span style={{whiteSpace:'nowrap'}}>输出 {job.output_count.toLocaleString('zh-CN')} 张</span>}
                    </div>
                    {detail&&<Typography.Text type="secondary" style={{fontSize:12}}>{detail}</Typography.Text>}
                  </div>;
                }}
                onChange={val=>{
                  setSource(val);
                  setPinned(sources.find(row=>row.id===val)??null);
                  setSourceError('');
                  setDryRunByNode(undefined);
                  if (val==='uploads'||!canFollow(val))setFollowUploads(val==='uploads');
                }}
              />
              <div className="workspace-help">{needsSource&&!sourceError?'正在核对所选步骤…':'可搜索工作流名称、步骤名称或目标类别'}</div>
            </div>
            <div style={{paddingTop:24}}>
              <Button onClick={refreshSources} disabled={busy}>
                刷新任务与模型
              </Button>
            </div>
          </Space>

          <div style={{marginBottom:12}}>
            <WorkflowInputFields project={project} value={inputFilter} disabled={busy}
              showingModelPicker={!!supplementStep}
              onChange={value=>{setInputFilter(value);setDryRunByNode(undefined);}}>
              {source!=='uploads' && <Typography.Text type={matched==='error'||matched===0?'warning':'secondary'}>
                {matched==='loading'?'正在统计…':matched==='error'?'匹配数读取失败，请检查筛选或刷新':`匹配 ${matched.toLocaleString('zh-CN')} 张`}
              </Typography.Text>}
              {supplementStep && <WorkflowModelSelect inline step={supplementStep} disabled={busy}
                candidates={workflowModels('preannotate',models)}
                onChange={updated=>{
                  setSteps(steps.map(step=>step===supplementStep?updated:step));
                  setDryRunByNode(undefined);
                }}/>}
            </WorkflowInputFields>
          </div>
          <div style={{ marginBottom: 14 }}>
            <Checkbox
              disabled={busy || !canFollow(source) || source === 'uploads'}
              checked={followUploads}
              onChange={e => setFollowUploads(e.target.checked)}
            >
              自动加入新上传及抓图
            </Checkbox>
            <Typography.Text type="secondary" style={{ fontSize: 12, marginInlineStart: 8 }}>
              {canFollow(source)
                ? '勾选后，符合输入类型的新上传图片和抓图也会实时流入此工作流。'
                : '使用已有任务输出时，以选中的任务结果为输入。'}
            </Typography.Text>
          </div>

          {(sourceError||selectedOutput?.disabled_reason) && <Alert type="warning" showIcon style={{marginBottom:14}}
            title={sourceError||selectedOutput?.disabled_reason}
            action={<Button size="small" onClick={()=>{refreshSources();setSourceOpen(true);}}>重试读取</Button>}/>}
          {selectedOutput?.partial && (
            <Alert
              type="warning"
              showIcon
              style={{ marginBottom: 14 }}
              title="此来源有失败或取消项，本次仅使用已生成的结果。"
            />
          )}

          {copiedModels.some(s=>models.some(m=>m.id===s.model_id&&m.revision!==s.model_revision)||!s.model_id)&&
            <Alert type="warning" showIcon title="历史模型版本已变化或缺少模型 ID，启动前请核对当前配置"
              description={copiedModels.map(s=>{
                const live=models.find(m=>m.id===s.model_id);
                return !s.model_id||live&&live.revision!==s.model_revision?
                  <div key={s.id}>{s.model_name} · V{s.model_revision??'未知'} → {live?'V'+live.revision:'按名称匹配，请核对'}</div>:null;
              })} closable onClose={()=>setCopiedModels([])}/>}
          <WorkflowGraphBuilder
            projectKeypoints={project.label_schema?.keypoints}
            classificationLabels={project.task_type==='classification'?(project.label_schema?.labels as string[]|undefined)??[]:undefined}
            projectId={projectId}
            workflowName={workflowName}
            steps={steps}
            edges={edges}
            models={models}
            inputLabel={[currentSourceLabel,description].filter(Boolean).join(' · ')}
            inputFilter={inputFilter} inputSource={source} followUploads={followUploads}
            attributeDefault={attributeDefault}
            qualityDefault={qualityDefault}
            attributes={attributes}
            attributeLabel={templateAttributes ? '模板' : '项目'}
            attributeRevision={attributeRevision}
            dryRunByNode={dryRunByNode}
            disabled={busy}
            onChangeGraph={next => {
              if (next.name !== undefined) setWorkflowName(next.name);
              if(next.inputFilter)setInputFilter(next.inputFilter);
              if(next.inputSource && next.inputSource!==source){
                setSource(next.inputSource);
                setFollowUploads(next.followUploads??(next.inputSource==='uploads'));
              }
              setSteps(next.steps);
              setEdges(next.edges);
              setDryRunByNode(undefined);
            }}
            attributeAction={(idx, category) =>
              !category && templateAttributes ? (
                <Button onClick={() => setTemplateAttributes(undefined)}>改用项目属性</Button>
              ) : (
                <Button
                  onClick={() =>
                    onConfigureAttributes(
                      upstreamCropLabels(steps, idx, models, selectedOutput?.target_labels),
                    )
                  }
                >
                  {category ? '管理属性模板' : '配置目标与属性'}
                </Button>
              )
            }
          />

          <Modal title="确认启动含质量检查的工作流？" open={confirmQuality}
            okText="确认启动" cancelText="取消" okButtonProps={{ danger: true }}
            onCancel={() => setConfirmQuality(false)}
            onOk={() => { setConfirmQuality(false); void submit(true); }}>
            <p>「{project.project_name}」中，质量检查判为不合格的图片及其标注会从本项目删除，无法通过恢复标注队列撤销。</p>
            <p>输入范围为{currentSourceLabel}{typeof matched === 'number' && source !== 'uploads' ? `，当前匹配 ${matched} 张` : ''}。实际检查范围取决于上游步骤。</p>
            {canFollow(source) && followUploads && <p>后续自动接收的新图片也会按此规则处理。</p>}
          </Modal>
          <Space wrap style={{ marginTop: 16 }}>
            <Button
              type="primary"
              icon={<PlayCircleOutlined />}
              loading={busy}
              disabled={blockedSource||(matched===0&&!followUploads)}
              onClick={() => void submit()}
            >
              启动工作流
            </Button>
            <Button
              icon={<ExperimentOutlined />}
              disabled={busy || blockedSource || source === 'uploads' || matched===0}
              onClick={() => {
                if (validateBeforeSaveOrRun()) setDryRunOpen(true);
              }}
            >
              样本试运行（不落库）
            </Button>
          </Space>

          <WorkflowDryRunModal key={JSON.stringify([source,inputFilter])}
            open={dryRunOpen}
            projectId={projectId}
            workflow={{ name: workflowName, steps, edges, input_filter:inputFilter, attribute_schema: templateAttributes }}
            imageKind={dryRunImageKind}
            sourceJobId={sourceJobId}
            onClose={() => setDryRunOpen(false)}
            onResult={res => setDryRunByNode(new Map(res.nodes.map(n => [n.node_key, n])))}
          />
        </Card>
      )}

      {history && (
        <Card
          title="工作流记录"
          extra={<Input.Search aria-label="搜索工作流" placeholder="工作流、步骤、模型或任务 ID" allowClear maxLength={150}
            style={{width:'min(310px,45vw)'}} onSearch={v=>{setHistoryQuery(v.trim());setPage(1);}}/>}
          size="small"
        >
          {progressError&&<Alert type="warning" showIcon title={`工作流进度读取失败：${progressError}`}
            action={<Button size="small" onClick={()=>setRevision(v=>v+1)}>重试</Button>}/>}
          {progress===undefined&&!progressError&&<p className="workspace-help">
            {outlines?.length?'正在统计各步骤进度…':'正在读取工作流记录…'}
          </p>}
          {progress?.length===0&&<p className="workspace-help">暂无工作流记录</p>}
          <Space orientation="vertical" style={{ width: '100%' }}>
            {progress===undefined&&outlines?.map(run=>(
              <Card key={run.id} size="small" extra={workflowTime(run.created_at)}
                title={<Button type="link" size="small" style={{paddingInline:0}} onClick={()=>{
                  setHistoryConfig(undefined);setConfigError('');setConfigRun(run);
                }}>{run.name}</Button>}>
                {run.steps.join(' → ')}
              </Card>
            ))}
            {runs.map(run => (
              <Card
                key={run.id}
                size="small"
                title={
                  <Button
                    type="link"
                    size="small"
                    style={{ paddingInline: 0 }}
                    title="查看工作流流程图与配置"
                    onClick={() => {
                      setHistoryConfig(undefined);
                      setConfigError('');
                      setConfigRun(run);
                    }}
                  >
                    {run.name}
                  </Button>
                }
                extra={
                  <Space wrap>
                    {run.steps[0]?.created_at && (
                      <Typography.Text type="secondary">{workflowTime(run.steps[0].created_at)}</Typography.Text>
                    )}
                    {(run.steps[0]?.workflow_can_follow ?? run.steps[0]?.workflow_streaming) && (
                      <Button
                        size="small"
                        disabled={busy}
                        onClick={() => void act(() => followWorkUploads(projectId, run.steps[0].id, !run.steps[0].follow_uploads))}
                      >
                        {run.steps[0].follow_uploads ? '停止接收新图' : '继续接收新图'}
                      </Button>
                    )}
                    {run.steps[0]?.workflow_can_route_uploaded_crops && (
                      <Select
                        size="small"
                        aria-label="新上传裁剪图的起始步骤"
                        prefix="新上传裁剪图的起始步骤："
                        placeholder="按输入范围处理"
                        allowClear
                        style={{ minWidth: 300 }}
                        disabled={busy}
                        value={run.steps[0].uploaded_crop_job_id ?? undefined}
                        options={run.steps.map((step, index) => ({
                          value: step.id,
                          label: `${index + 1}. ${step.title || operations[step.operation as WorkflowOperation]}`,
                          disabled: step.workflow_cancelled,
                        }))}
                        onChange={value =>
                          void act(() => followWorkUploads(projectId, run.steps[0].id, !!run.steps[0].follow_uploads, value ?? null))
                        }
                      />
                    )}
                    {run.steps.some(job => running(job) || job.follow_uploads || waitingToStart(job)) && (
                      <Popconfirm
                        title="取消整个工作流？"
                        description="停止所有步骤及自动接收新图，已完成的结果会保留。"
                        okText="确认取消"
                        cancelText="继续运行"
                        onConfirm={() => act(() => cancelWorkflow(projectId, run.id))}
                      >
                        <Button size="small" danger disabled={busy}>取消整个工作流</Button>
                      </Popconfirm>
                    )}
                    {!run.steps.some(job => running(job) || job.follow_uploads || waitingToStart(job)) && (
                      <Popconfirm
                        title="删除这条工作流记录？"
                        description="已生成的裁剪图和标注会保留。"
                        okText="删除记录"
                        cancelText="取消"
                        okButtonProps={{ danger: true }}
                        onConfirm={() =>
                          act(async () => {
                            await deleteWorkflow(projectId, run.id);
                            if (run.steps.some(job => job.id === openJob)) setOpenJob(undefined);
                            if (runs.length === 1 && page > 1) setPage(page - 1);
                          })
                        }
                      >
                        <Button size="small" danger disabled={busy}>删除工作流</Button>
                      </Popconfirm>
                    )}
                  </Space>
                }
              >
                <Table
                  size="small"
                  rowKey="id"
                  dataSource={run.steps}
                  pagination={false}
                  scroll={{ x: 780 }}
                  columns={[
                    {
                      title: '步骤',
                      render: (_, job, index) => `${index + 1}. ${job.title || operations[job.operation as WorkflowOperation] || job.operation}`,
                    },
                    {
                      title: '模型 / 引擎',
                      render: (_, job) => job.model_name || operations[job.operation as WorkflowOperation] || '—',
                    },
                    {
                      title: '状态',
                      render: (_, job, index) => {
                        const active = running(job);
                        const needsRetry = needsManualRetry(job);
                        const cancelled = job.workflow_cancelled && !job.follow_uploads && (job.counts.cancelled > 0 || !job.total);
                        const waiting =
                          !job.workflow_cancelled &&
                          (waitingToStart(job) || run.steps.slice(0, index).some(step => running(step) || step.follow_uploads));
                        const status = active
                          ? job.counts.running ? '执行中' : job.counts.pending ? '排队中' : '等待自动重试'
                          : stopped(job) ? '已停止' : cancelled
                            ? '已取消'
                            : needsRetry
                              ? '需重试'
                              : waitingToStart(job)
                                ? '准备图片队列'
                                : job.follow_uploads
                                  ? '等待新图片'
                                  : waiting
                                    ? '等待上游结果'
                                    : '已完成';
                        return (
                          <Space wrap>
                            <Tag color={active ? 'processing' : cancelled || stopped(job) ? 'default' : needsRetry ? 'error' : waiting || job.follow_uploads ? 'processing' : 'success'}>
                              {status}
                            </Tag>
                            <div>
                              完成 {completedResults(job)} / {job.total}
                              {job.counts.running ? ` · 执行中 ${job.counts.running}` : ''}
                              {job.counts.pending ? ` · ${stopped(job) ? '保留队列' : '排队'} ${job.counts.pending}` : ''}
                              {job.attribute_skipped_count ? ` · 跳过 ${job.attribute_skipped_count}` : ''}
                              {job.quality_counts
                                ? ` · 合格 ${job.quality_counts.passed} · 已删除 ${job.quality_counts.deleted}`
                                : job.passed_count !== undefined
                                  ? ` · 命中 ${job.passed_count}`
                                  : ''}
                              {job.retrying_count ? ` · 待自动重试 ${job.retrying_count}` : ''}
                              {(job.counts.failed || 0) > (job.retrying_count || 0)
                                ? ` · 失败 ${(job.counts.failed || 0) - (job.retrying_count || 0)}`
                                : ''}
                              {progressRate(job,rates[job.id])}
                            </div>
                          </Space>
                        );
                      },
                    },
                    {
                      title: '操作',
                      render: (_, job) => (
                        <Space size="small" wrap>
                          <Link to={'/annotations?project_id='+projectId+'&manage_queue=1&queue_step='+job.id}>管理标注数据</Link>
                          {!!job.total && <Button type="link" size="small" onClick={() => inspect(job.id)}>查看明细</Button>}
                          {resultCount(job) > 0 && <Link to={resultLink(job)}>查看结果图片</Link>}
                          {job.operation === 'quality' && resultCount(job) > 0 && (
                            <Link to={`/annotations?project_id=${projectId}&work_job_id=${job.id}`}>标注合格图片</Link>
                          )}
                          {resultCount(job) > 0 && <Link to={resultLink(job).replace('/images?', '/deliver?')}>冻结本步结果</Link>}
                          {resultCount(job) > 0 && !running(job) && !job.follow_uploads && (
                            <Button type="link" size="small" onClick={() => onNavigate('workflow', job.id)}>作为新流程输入</Button>
                          )}
                          {running(job) && (
                            <Popconfirm
                              title="取消这一步？"
                              description={job.workflow_streaming ? '已完成的结果保留，下游步骤可继续处理已收到的图片。' : '已完成的结果保留。'}
                              onConfirm={() => act(() => workAction(projectId, job.id, 'cancel'))}
                              okText="取消处理"
                              cancelText="继续处理"
                            >
                              <Button type="link" size="small" danger disabled={busy}>取消处理</Button>
                            </Popconfirm>
                          )}
                          {needsManualRetry(job) && !stopped(job) && (
                            <Button type="link" size="small" disabled={busy} onClick={() => void act(() => workAction(projectId, job.id, 'retry'))}>
                              重试
                            </Button>
                          )}
                        </Space>
                      ),
                    },
                  ]}
                />
              </Card>
            ))}
          </Space>
          <CursorPager page={page} hasMore={(progress?.length??outlines?.length??0) >= 10}
            onPrev={() => setPage(value => value - 1)} onNext={() => setPage(value => value + 1)} />
        </Card>
      )}

      {history && openJob && (
        <Card size="small" title="步骤明细" extra={<Button size="small" onClick={() => { setOpenJob(undefined); setDetails(undefined); }}>关闭明细</Button>}>
          {details?.quality_requirement && (
            <Alert type="info" showIcon title="本步图片质量要求" description={details.quality_requirement} style={{ marginBottom: 12 }} />
          )}
          <Table
            size="small"
            rowKey="id"
            loading={!details}
            dataSource={details?.items || []}
            scroll={{ x: 620 }}
            pagination={{ current: detailPage, pageSize: 20, total: details?.total || 0, onChange: page=>{setDetails(undefined);setDetailPage(page);}, showSizeChanger: false }}
            columns={[
              {
                title: '图片',
                dataIndex: 'original_name',
                render: (name, item) => {
                  const kind = details?.operation === 'plate_ocr' ? (project.task_type === 'detection' ? 'detection' : 'image') : resultKind(details?.operation);
                  if (!item.asset_id || !kind || !details || item.result?.attribute_skipped || (kind === 'image' && item.status !== 'completed')) {
                    return name;
                  }
                  const search = new URLSearchParams({ kind });
                  if (item.status === 'completed') search.set('work_job_id', details.id);
                  return <Link to={`/annotate/${item.asset_id}?${search}`}>{name || '打开标注'}</Link>;
                },
              },
              {
                title: '状态',
                render: (_, item) =>
                  item.status === 'completed'
                    ? item.result?.deleted
                      ? '不合格 · 已删除'
                      : details?.operation === 'quality'
                        ? '合格'
                        : item.result?.attribute_skipped
                          ? '已跳过'
                          : item.result?.passed === false
                            ? '未命中 / 拦截'
                            : '已完成'
                    : item.auto_retry
                      ? '待自动重试'
                      : ({ pending: '等待', running: '处理中', failed: '失败', cancelled: '已取消' } as Record<string, string>)[item.status],
              },
              {
                title: '结果',
                render: (_, item) => {
                  const template = details?.attribute_templates?.find(row => row.id === item.result?.attribute_template_id);
                  const schema = template?.config || details?.attribute_schema;
                  if (item.error) return item.error;
                  if (item.result?.attributes && schema) {
                    return (
                      <Space wrap>
                        {template && <Tag color="blue">{template.name}</Tag>}
                        {item.result.attribute_review === 'manual' && <Tag color="orange">需人工复核</Tag>}
                        {item.result.attribute_review === 'agreed' && <Tag color="green">AI 复核一致</Tag>}
                        {schema.fields.map(field => {
                          const value = item.result?.attributes?.[field.key];
                          return (
                            <Space key={field.key} orientation="vertical">
                              <Tag title={value?.reason}>{field.name}：{value?.value ?? '无法判断'}</Tag>
                              <AttributeProbabilities probabilities={value?.probabilities} />
                            </Space>
                          );
                        })}
                      </Space>
                    );
                  }
                  return (
                    item.result?.description ||
                    item.result?.reason ||
                    (item.result?.detected_count === undefined
                      ? '—'
                      : details?.operation === 'crop' || details?.operation === 'img_transform'
                        ? `生成 ${item.result.detected_count} 张衍生图${item.result.source_annotation_id ? ' · 输入图已保存检测框' : item.result.source_annotation_preserved ? ' · 保留输入图已有检测标注' : ''}`
                        : `处理后 ${item.result.detected_count} 个目标`)
                  );
                },
              },
            ]}
          />
        </Card>
      )}

      {history && (
        <Modal
          title={`工作流配置 · ${configRun?.name || ''}`}
          open={visible && !!configRun}
          width='min(1180px, 96vw)'
          onCancel={() => setConfigRun(undefined)}
          footer={
            <Space>
              <Button onClick={() => setConfigRun(undefined)}>关闭</Button>
              {historyConfig && (
                <Button
                  type="primary"
                  onClick={() => {
                    const cfg = historyConfig;
                    setConfigRun(undefined);
                    if (onLoadHistory) onLoadHistory(cfg);
                    else applyHistoryConfig(cfg);
                  }}
                >
                  载入到新建工作流
                </Button>
              )}
            </Space>
          }
          styles={{ body: { maxHeight: '70vh', overflowY: 'auto' } }}
          loading={!historyConfig && !configError}
        >
          {configError ? <Alert type="error" showIcon title={configError} /> : historyConfig && <HistoryConfig key={configRun?.id} config={historyConfig} />}
        </Modal>
      )}
    </Space>
  );
}
