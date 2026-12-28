import { getUsers } from '../api/users';
import type { User } from '../api/auth';
import UndoReview from '../components/UndoReview';
import { lazy, Suspense, useEffect, useImperativeHandle, useRef, useState, type Ref } from 'react';
import { workflowTime } from '../utils/workflowTime';
import { Link, useLocation, useSearchParams } from 'react-router-dom';
import { Alert, Button, Card, Col, Empty, Grid, Input, Modal, Pagination, Row, Select, Space, Statistic, Table, Tabs, Tag } from 'antd';
import { Spin, Typography } from 'antd';
import type { TableColumnsType } from 'antd';
import { annotationReviewStatus, getAnnotation, getAnnotations } from '../api/annotations';
import type { Annotation } from '../api/annotations';
import { getCachedProject, getProject, getProjects, datasetScope, getPreannotationBatches, missingLabels, type PreannotationBatch } from '../api/projects';
import type { Project } from '../api/projects';
import { getAsset, preloadWorkspaceAsset } from '../api/assets';
import { routeLoaders } from '../routePreload';
import type { WorkflowHistoryConfig } from '../api/projectWork';
import AssetImage from '../components/AssetImage';
import { ReviewProgress } from '../components/ReviewQueue';
import ContinueAnnotation from '../components/ContinueAnnotation';
import AnnotationLabelFilter from '../components/AnnotationLabelFilter';
import JsonView from '../components/JsonView';
import ProjectWorkflow from '../components/ProjectWorkflow';
import DatasetScopeBar from '../components/DatasetScopeBar';
import ProjectAnnotationTools from '../components/ProjectAnnotationTools';
import ProjectAnnotationScope from '../components/ProjectAnnotationScope';
const AnnotationQueueManager=lazy(()=>import('../components/AnnotationQueueManager'));
const ProjectProcessingWorkflow = lazy(() => import('../components/ProjectProcessingWorkflow'));
import { ProjectAttributeConfigDialog } from '../components/ObjectAttributes';
import MatchReviews from '../components/MatchReviews';
import { useCurrentUser } from '../components/currentUser';
const AutomationPage=lazy(()=>import('./AutomationPage'));

type ReviewRow = Annotation & { display_name: string };
const preloadWorkspace = () => { void routeLoaders.AnnotationWorkspace().catch(() => {}); };
const statuses = [
  { label: '待审核', value: 'pending' }, { label: '已通过', value: 'approved' }, { label: '已驳回', value: 'rejected' },
];
const sourceOptions = [
  { label: '手动标注', value: 'manual' },
  { label: '模型自动', value: 'auto' },
  { label: 'YOLO导入', value: 'import_yolo' },
  { label: 'JSON 导入', value: 'import_json' },
  { label: '项目复用', value: 'reuse' },
];
const annotationContent=(data:ReviewRow['annotation_data'],taskType?:Project['task_type'])=>[
  taskType==='detection'?((data.box_count??data.boxes?.length)?`${data.box_count??data.boxes.length} 个目标`:'检测负样本'):undefined,
  taskType==='classification'?data.labels?.join('、'):undefined,
  ...(taskType==='detection'||taskType==='classification'?[]:[data.description,data.attribute_schema?.fields?.map((field:{name:string})=>field.name).join('、')]),
  data.skipped?'描述与属性已跳过':undefined,
].filter(Boolean).join(' · ')||'—';

export default function AnnotationsPage() {
  const [params] = useSearchParams();
  return <ProjectAnnotations key={params.get('project_id')} />;
}

function AnnotationSearch({ query, projects, onSearch, ref }: {
  query?: string; projects?: boolean; onSearch: (value?: string) => void; ref?: Ref<() => void>;
}) {
  const entry = useLocation();
  const [draft, setDraft] = useState<{ entry: typeof entry; value: string }>();
  useImperativeHandle(ref, () => () => setDraft({ entry, value: '' }), [entry]);
  return <Input.Search aria-label={projects ? '搜索项目名称' : '搜索标注图片文件名'}
    placeholder={projects ? '按项目名称搜索' : '按图片文件名搜索'} allowClear maxLength={projects ? 200 : 255}
    style={{ width: projects ? 320 : 240, maxWidth: '100%', marginBottom: projects ? 16 : undefined }}
    value={draft?.entry === entry ? draft.value : query || ''} onChange={event => {
      setDraft({ entry, value: event.target.value });
      if (!event.target.value && event.type === 'change') onSearch();
    }}
    onSearch={value => onSearch(value.trim() || undefined)} enterButton="搜索" />;
}

function ImportDetails({id}:{id:string}) {
  const [record,setRecord]=useState<Annotation>();
  const [failed,setFailed]=useState(false);
  const [retry,setRetry]=useState(0);
  useEffect(()=>{
    const controller=new AbortController();
    getAnnotation(id,controller.signal).then(item=>{if(!controller.signal.aborted)setRecord(item);})
      .catch(()=>{if(!controller.signal.aborted)setFailed(true);});
    return ()=>controller.abort();
  },[id,retry]);
  return failed?<Alert type="error" title="导入标注读取失败" action={<Button onClick={()=>{setFailed(false);setRetry(n=>n+1);}}>重试</Button>}/>
    :record?<JsonView value={record.annotation_data} label="导入标注详情"/>:<Spin/>;
}

function ProjectAnnotations() {
  const narrow=Grid.useBreakpoint().xs;
  const user=useCurrentUser();
  const admin=user?.role==='admin';
  const [params, setParams] = useSearchParams();
  const projectId = params.get('project_id') || undefined;
  const preparing = !!projectId && admin && params.get('prepare')==='1';
  const processingTab=params.get('tool')==='history'||params.get('tool')==='single'||params.get('operation')?'history':'workflow';
  const historySource=params.get('history_source')||'workflow';
  const [editingAttributes,setEditingAttributes]=useState(false);
  const [attributeCropLabels,setAttributeCropLabels]=useState<string[]>([]);
  const [attributeRevision,setAttributeRevision]=useState(0);
  const [loadedWorkflow, setLoadedWorkflow] = useState<{ config: WorkflowHistoryConfig; seq: number }>();
  const configureAttributes=(labels:string[]=[])=>{setAttributeCropLabels(labels);setEditingAttributes(true);};
  const closeAttributes=()=>{
    setEditingAttributes(false);
    if(params.has('configure'))setParams(previous=>{
      const next=new URLSearchParams(previous);next.delete('configure');return next;
    },{replace:true,preventScrollReset:true});
  };
  const showProcessing=(tool:string,sourceJobId?:string)=>{
    const next=new URLSearchParams(params);
    next.delete('operation');next.delete('configure');
    if(tool==='workflow')next.delete('tool');else next.set('tool',tool);
    if(tool!=='workflow')next.delete('source_job_id');
    else if(sourceJobId)next.set('source_job_id',sourceJobId);
    setParams(next);
  };
  const reviewing = !preparing;
  const aiPending=params.get('ai_pending')==='1';
  const {work_job_id:workJobId,image_kind:kindFilter}=datasetScope(params);
  const imageKind=kindFilter==='all'?undefined:kindFilter;
  const annotationSearch = new URLSearchParams(params);
  annotationSearch.set('stage','annotate');
  annotationSearch.set('image_kind',kindFilter);
  const status = statuses.some(item => item.value === params.get('review_status')) ? params.get('review_status')! : undefined;
  const reviewed = status==='approved'||status==='rejected';
  const reviewerId = reviewed && admin ? Number(params.get('reviewer_id')) || undefined : undefined;
  const [reviewers, setReviewers] = useState<User[]>([]);
  useEffect(() => {
    if (!reviewing || !reviewed || !admin || !projectId) return;
    let active = true;
    async function loadReviewers() {
      const users: User[] = [];
      for (let page = 1; active; page++) {
        const result = await getUsers(page);
        users.push(...result.items);
        if (!result.items.length || users.length >= result.total) break;
      }
      if (active) setReviewers(users);
    }
    void loadReviewers().catch(() => { /* API client reports errors. */ });
    return () => { active = false; };
  }, [admin, projectId, reviewed, reviewing]);
  const q = params.get('q')?.trim() || undefined;
  const label = params.get('label') || undefined;
  const annotationSource = sourceOptions.some(item => item.value === params.get('annotation_source')) ? params.get('annotation_source')! : undefined;
  const clearSearch = useRef<() => void>(null);
  const page = Math.max(1, parseInt(params.get('page') || '1', 10) || 1);
  const requestedSize = Number(params.get('page_size'));
  const pageSize = projectId ? ([20, 50, 100].includes(requestedSize) ? requestedSize : 20) : 12;
  const [projects, setProjects] = useState<Project[]>([]);
  const [project, setProject] = useState<Project | undefined>(()=>projectId?getCachedProject(projectId):undefined);
  const kind=project?.task_type==='detection'?'detection':project?'image':undefined;
  const unconfiguredLabels = !!project && missingLabels(project);
  const [rows, setRows] = useState<ReviewRow[]>([]);
  const lastPage=useRef<{key:string;page:number;last?:string} | null>(null);
  const [importDetails, setImportDetails] = useState<ReviewRow>();
  const [total, setTotal] = useState(0), [loading, setLoading] = useState(true);
  const [error, setError] = useState(''), [reload, setReload] = useState(0);
  const [batches, setBatches] = useState<PreannotationBatch[]>([]);
  const [batchError, setBatchError] = useState(false);
  useEffect(() => {
    let active = true;
    setBatches([]); setBatchError(false);
    if (!projectId || !reviewing || !kind) return;
    getPreannotationBatches(projectId).then(items => { if (active) setBatches(items); })
      .catch(() => { if (active) setBatchError(true); });
    return () => { active = false; };
  }, [projectId, reviewing, kind, reload]);
  const selectedBatch = batches.find(batch => batch.id === workJobId);
  useEffect(() => {
    let active = true;
    const controller=new AbortController();
    const key=JSON.stringify([projectId,status,reviewerId,q,label,annotationSource,aiPending,workJobId,imageKind,pageSize,reload]);
    const prev=lastPage.current;
    setLoading(true); setError(''); setRows([]); setProject(previous=>projectId?getCachedProject(projectId)??(previous?.id===projectId?previous:undefined):undefined); setProjects([]); setTotal(0);
    const acceptPage = (count: number) => {
      if (!active) return false;
      const last = Math.max(1, Math.ceil(count / pageSize));
      if (page <= last) return true;
      setParams(previous => {
        const next = new URLSearchParams(previous);
        next.set('page', String(last));
        return next;
      }, { replace: true });
      return false;
    };
    (async () => {
      if (!projectId) {
        const result = await getProjects({ page, page_size: pageSize, q, include_queue_counts: true },controller.signal);
        if (acceptPage(result.total)) { setProjects(result.items); setTotal(result.total); }
        return;
      }
      const [current, annotations] = await Promise.all([
        getProject(projectId),
        reviewing ? getAnnotations({
          project_id: projectId,
          scope: 'annotation',
          latest_only: true, summary_only:true,
          after_id: prev?.key===key && prev.page+1===page ? prev.last : undefined,
          review_status: status, reviewer_id: reviewerId,
          q,
          label,
          annotation_source: annotationSource,
          ai_pending: aiPending || undefined,
          work_job_id: workJobId,
          image_kind: imageKind,
          page,
          page_size: pageSize,
        },controller.signal) : undefined,
      ]);
      if (annotations && !acceptPage(annotations.total)) return;
      const items = await Promise.all((annotations?.items || []).map(async annotation => {
        if (annotation.asset_original_name) {
          return { ...annotation, display_name: annotation.asset_original_name };
        }
        const asset = await getAsset(annotation.asset_id).catch(() => undefined);
        if (asset && asset.project_id !== projectId) throw Error('图片不属于当前项目');
        return { ...annotation, display_name: asset?.original_name || annotation.asset_id.slice(0, 8) };
      }));
      if (active) {
        lastPage.current=annotations ? {key,page,last:items.at(-1)?.id} : null;
        setProject(current); setRows(items); setTotal(annotations?.total || 0);
      }
    })().catch(() => { if (active) setError('读取失败，请重试或返回标注项目重新选择'); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; controller.abort(); };
  }, [projectId, reviewing, status, reviewerId, q, label, annotationSource, aiPending, workJobId, imageKind, page, pageSize, reload, setParams]);
  const update = (next: { page?: number; page_size?: number; review_status?: string; reviewer_id?: number; q?: string; label?: string; annotation_source?: string; kind?: string; work_job_id?: string }) => {
    const search = new URLSearchParams(params);
    for (const [key, value] of Object.entries(next)) {
      if (value === undefined || value === '') search.delete(key); else search.set(key, String(value));
    }
    if ('review_status' in next && !['approved','rejected'].includes(next.review_status || '')) search.delete('reviewer_id');
    setParams(search);
  };
  const chooseBatch = (id?: string) => {
    if (projectId && kind) update({kind, work_job_id:id, review_status:'pending', page:undefined});
  };
  const reviewUrl = (row: ReviewRow, continuous = false) => {
    const search = new URLSearchParams(params);
    search.set('from','review');
    if (!reviewerId) search.delete('reviewer_id');
    search.delete('review_target');
    if (annotationReviewStatus(row,kind)==='pending') {
      search.set('review_status','pending');
      if (!continuous) search.set('review_target',row.asset_id);
    }
    search.set('kind',kind || (row.annotation_data.boxes ? 'detection' : 'image'));
    return `/annotate/${row.asset_id}?${search}`;
  };
  const columns: TableColumnsType<ReviewRow> = [
    { title: '预览', width: 88, shouldCellUpdate: (row, prev) => row.asset_id !== prev.asset_id || row.display_name !== prev.display_name,
      render: (_, row) => <AssetImage assetId={row.asset_id} alt={row.display_name} width={56} height={56} style={{ objectFit: 'cover', borderRadius: 4 }} /> },
    { title: '图片名称', width: 260, ellipsis: true, render: (_, row) => row.display_name },
    { title: '标注内容', width: 240, ellipsis:true, render: (_, row) => row.annotation_source==='import_json'
      ? <Button type="link" style={{padding:0}} onClick={()=>setImportDetails(row)}>查看导入标注</Button>
      : annotationContent(row.annotation_data,project?.task_type) },
    { title: '版本', width: 80, render: (_, row) => <Tag>v{row.version}</Tag> },
    { title: '审核状态', width: 190, render: (_, row) => {
      const tag=(state:Annotation['review_status'],label='')=><Tag color={state==='approved'?'success':state==='rejected'?'error':'default'}>{label}{statuses.find(item=>item.value===state)?.label||state}</Tag>;
      return !kind&&row.review_by_kind?.detection&&row.review_by_kind.image
        ?<Space wrap size={2}>{tag(row.review_by_kind.detection,'检测 ')}{tag(row.review_by_kind.image,'描述／属性 ')}</Space>
        :tag(annotationReviewStatus(row,kind));
    }},
    { title: '标注来源', width: 100, render: (_, row) => row.annotation_source === 'manual' ? '手动' : row.annotation_source === 'auto' ? '自动' : sourceOptions.find(item=>item.value===row.annotation_source)?.label || row.annotation_source || '—' },
    { title: reviewed?'审核时间 ↓':'更新时间', width: 180, render: (_, row) => {
      const time=reviewed?row.reviewed_at:row.updated_at;
      return time ? new Date(time).toLocaleString('zh-CN') : '—';
    }},
    { title: '操作', width: narrow ? 64 : 150, fixed: 'right', render: (_, row) => {
      if (kind==='detection' && row.annotation_source==='import_json' && row.annotation_data.box_count==null && !Array.isArray(row.annotation_data.boxes))
        return <Typography.Text type="secondary">仅整图标注</Typography.Text>;
      return <Link to={reviewUrl(row)} aria-label="打开标注 / 审核"
        onMouseEnter={preloadWorkspace} onFocus={preloadWorkspace}
        onClick={event=>{if (!event.ctrlKey && !event.metaKey && !event.shiftKey) preloadWorkspaceAsset(row.asset_id);}}>
        {narrow?'打开':'打开标注 / 审核'}
      </Link>;
    }},
  ];
  const reviewLink=(ai:boolean)=>{
    const query=new URLSearchParams(params);
    query.delete('page');query.set('review_status','pending');
    if(ai){query.set('ai_pending','1');query.set('kind','detection');}
    else query.delete('ai_pending');
    return `/annotations?${query}`;
  };
  const hasProjectImages = (project?.total_assets ?? 0) > 0;
  const listFiltered = !!(q || label || annotationSource);
  let emptyRecords = '暂无已保存的标注';
  if (error) emptyRecords = '读取失败，请重试';
  else if (listFiltered) emptyRecords = '当前范围和审核状态下没有符合筛选条件的标注';
  else if (status === 'pending') emptyRecords = aiPending ? '当前范围暂无 AI 转交待审的标注' : '当前范围暂无待审核标注';
  else if (status || workJobId || imageKind) emptyRecords = '没有符合条件的标注';
  else if (project?.task_type === 'segmentation') emptyRecords = '暂无已保存的分割标注记录';
  else if (project?.task_type === 'vector') emptyRecords = '暂无图片描述或分类标注；检索匹配标注见上方审核区';
  else if (project && !project.total_assets) emptyRecords = '当前标注范围暂无图片';
  const counts = (item: Project) => {
    const queue=item.queue_counts??item;
    return <Row gutter={[12, 12]}>
    {[['图片', item.total_assets], [item.task_type==='vector'?'待描述 / 分类':'待标注', Math.max(0, queue.total_assets - queue.annotated_count)],
      [item.task_type==='vector'?'已描述 / 分类':'已标注', queue.annotated_count], [item.task_type==='vector'?'描述 / 分类已通过':'已通过', queue.reviewed_count]].map(([title, value]) =>
      <Col span={6} key={title}><Statistic title={title} value={value} styles={{ content: { fontSize: 22 } }} /></Col>)}
    </Row>;
  };

  const loadError = error && <Alert type="error" showIcon title={error} style={{ marginBottom: 16 }} action={<Space wrap>
    <Button size="small" onClick={()=>setReload(n=>n+1)}>重试读取</Button>
    {projectId&&!project&&<Link to={admin?'/projects':'/annotations'}>{admin?'全部项目':'标注项目'}</Link>}
  </Space>}/>;

  if (preparing) return <>
    {project&&<ProjectWorkflow project={project} active="prepare"/>}
    <Card title="批量处理" loading={loading&&!project}>
      {loadError}
      {project&&<>
        <ProjectAnnotationScope project={project} onSaved={updated=>{
          setProject(current=>current?.id===updated.id?updated:current);
          setReload(value=>value+1);
        }}/>
        <Suspense fallback={<Spin/>}><Tabs activeKey={processingTab} onChange={key=>showProcessing(key)} items={[
          {key:'workflow',label:'处理工作流',children:<ProjectProcessingWorkflow key={project.id} project={project} loadedHistory={loadedWorkflow} attributeRevision={attributeRevision} onConfigureAttributes={configureAttributes} onNavigate={showProcessing}/>},
          {key:'history',label:'历史任务',children:processingTab==='history'&&<Space orientation="vertical" size="middle" style={{width:'100%'}}>
            <Space><label htmlFor="processing-history-source">记录来源</label><Select id="processing-history-source" value={historySource} style={{width:210}}
              options={[{value:'workflow',label:'工作流'},{value:'single',label:'历史单项处理'},{value:'automation',label:'历史预标注与审核'}]}
              onChange={value=>{const next=new URLSearchParams(params);next.set('history_source',value);setParams(next);}}/></Space>
            {historySource==='single'?<ProjectAnnotationTools key={project.id} project={project} onRefresh={()=>setReload(n=>n+1)}/>
              :historySource==='automation'?<Suspense fallback={<p>正在读取历史记录…</p>}><AutomationPage key={project.id} embeddedProject={project}/></Suspense>
              :<ProjectProcessingWorkflow key={project.id} project={project} history onLoadHistory={cfg => {
                setLoadedWorkflow(prev => ({ config: cfg, seq: (prev?.seq || 0) + 1 }));
                showProcessing('workflow', cfg.source_job_id || undefined);
              }} onConfigureAttributes={configureAttributes} onNavigate={showProcessing}/>}
          </Space>},
        ]}/>
        </Suspense>
        <ProjectAttributeConfigDialog key={project.id+JSON.stringify(project.label_schema?.object_attributes)} project={project}
          cropLabels={attributeCropLabels} onTemplateSaved={()=>setAttributeRevision(value=>value+1)}
          open={editingAttributes||params.get('configure')==='1'} onClose={closeAttributes}
          onSaved={updated=>setProject(current=>current?.id===updated.id?updated:current)}/>
      </>}
    </Card>
  </>;

  return <>
    {project&&<ProjectWorkflow project={project} active="review"/>}
    <Card title={projectId ? undefined : '标注项目'}
      extra={!projectId&&admin&&<Link to="/image-semantics/history">旧图片库生成批次</Link>}>
    {loadError}
    {projectId ? <>
      {project && <DatasetScopeBar key={project.id} project={project} refresh={reload} jobName={selectedBatch?.name}/>}
      {unconfiguredLabels && <Alert type="warning" showIcon style={{ marginBottom: 16 }}
        title={admin?(hasProjectImages?'请先设置标注类别':'标注前请添加图片并设置类别'):'请联系管理员设置标注类别'}
        action={admin && <Link to={`/projects/${project.id}/settings?edit=1`}><Button size="small" type="primary">设置标注类别</Button></Link>} />}
      {reviewing&&project?.task_type==='vector'&&<MatchReviews key={project.id+String(project.label_schema?.annotation_scope)} projectId={project.id}/>}
      {project&&<>
        <div className="page-toolbar">
          <div className="page-toolbar-actions" style={{minWidth:0}}>
            {admin&&<Button onClick={()=>{const next=new URLSearchParams(params);next.set('manage_queue','1');setParams(next);}}>标注数据管理</Button>}
            {admin&&['1','excluded'].includes(params.get('manage_queue')||'')&&<Suspense fallback={<Spin/>}><AnnotationQueueManager key={project.id} project={project}
              excluded={params.get('manage_queue')==='excluded'}
              jobId={params.get('queue_step')||workJobId} onChange={()=>setReload(n=>n+1)}
              onClose={()=>{const next=new URLSearchParams(params);next.delete('manage_queue');next.delete('queue_step');setParams(next);}}/></Suspense>}
            {reviewing && status === 'pending'
              ? rows.length > 0 && <Link to={reviewUrl(rows[0],true)}><Button type="primary">{selectedBatch?'开始审核本批':'开始协同审核'}</Button></Link>
              : (!unconfiguredLabels || admin) && <ContinueAnnotation projectId={project.id} taskType={project.task_type} reviewSearch={annotationSearch.toString()}/>}
            {project.task_type==='vector'&&<Link to={`/annotate/project/${project.id}`}>向量匹配标注</Link>}
            {status!=='pending'&&<Link to={reviewLink(false)}>查看待审核 →</Link>}
            {reviewing&&kind==='detection'&&<Link to={reviewLink(!aiPending)}>{aiPending?'返回全部待审核':'AI转交待审'}</Link>}
            {reviewing && (kind === 'detection' || batches.length > 0 || batchError) && <>
              <Select aria-label="AI 预标注批次" placeholder="选择 AI 预标注批次" allowClear showSearch
                optionFilterProp="label" style={{width:320,maxWidth:'100%'}} value={selectedBatch?.id}
                onChange={chooseBatch} notFoundContent="暂无 AI 预标注批次"
                options={batches.map(batch => ({value:batch.id,label:[
                  batch.name, batch.operation==='plate_ocr'?'车牌识别':batch.operation==='preannotate_keypoints'?'关键点预标注':'检测预标注',
                  workflowTime(batch.created_at),
                ].filter(Boolean).join(' · ')}))} />
              <Button loading={loading} onClick={() => setReload(n=>n+1)}>刷新结果</Button>
            </>}
          </div>
        </div>
      </>}
      {reviewing && status==='pending' && <ReviewProgress key={JSON.stringify([projectId,workJobId,imageKind])} projectId={projectId}/>}
      {reviewing&&<>
      <div className="page-toolbar">
        <div className="page-toolbar-fields project-review-filters">
          {projectId&&<UndoReview key={projectId} projectId={projectId} onDone={()=>setReload(n=>n+1)}/>}
          <Select id="project-review-status" aria-label="项目审核状态" prefix="审核：" showSearch optionFilterProp="label" allowClear disabled={aiPending}
            placeholder="全部状态" value={status} options={statuses} style={{ width: 165, maxWidth: '100%' }}
            onChange={review_status => update({ review_status, page: 1 })} />
          {reviewed && (admin ? <Select<number> aria-label="筛选审核人" prefix="审核人：" allowClear
            showSearch optionFilterProp="label" placeholder="全部审核人" value={reviewerId}
            style={{width:220,maxWidth:'100%'}} onChange={reviewer_id=>update({reviewer_id,page:1})}
            options={[{value:user.id,label:'只看我审核的'}, ...reviewers.filter(item=>item.id!==user.id)
              .map(item=>({value:item.id,label:item.full_name?item.full_name+'（'+item.username+'）':item.username}))]} />
            : <Tag color="blue">只看我审核的</Tag>)}
          <AnnotationLabelFilter schema={project?.label_schema} value={label}
            onChange={nextLabel => update({ label: nextLabel, page: 1 })}/>
          <Select aria-label="筛选标注来源" prefix="来源：" allowClear placeholder="全部来源" value={annotationSource}
            options={sourceOptions} style={{ width: 165, maxWidth: '100%' }}
            onChange={annotation_source => update({ annotation_source, page: 1 })} />
          <AnnotationSearch ref={clearSearch} query={q} onSearch={q => update({ q, page: 1 })} />
        </div>
        {listFiltered && <Space wrap>
          {!loading && !error && <span role="status">当前筛选 {total} 张</span>}
          <Button title="清除文件名、标签和标注来源，保留图片范围和审核状态"
            onClick={() => { clearSearch.current?.(); update({q:undefined, label:undefined, annotation_source:undefined, page:1}); }}>清除列表筛选</Button>
        </Space>}
      </div>
      {batchError && <Alert type="warning" title="预标注批次读取失败，请刷新结果" />}
      {selectedBatch && status === 'pending' && !aiPending && rows.length > 0 && <p>可直接审核本批已生成的标注。点击「刷新结果」查看新增图片。</p>}
      {admin && <p className="workspace-help">文件名、标注标签、来源和审核状态仅筛选列表。冻结沿用上方图片范围，默认仅纳入已通过的最新标注。</p>}
      <Table columns={columns} dataSource={rows} rowKey="id" loading={loading} scroll={{ x: 1080 }}
        locale={{ emptyText: emptyRecords }}
        pagination={{ current: page, pageSize, total, showSizeChanger: true, pageSizeOptions: [20, 50, 100],
          showTotal: count => `共 ${count} 张已标注图片`, onChange: (page, page_size) => update({ page, page_size }) }} />
      </>}
    </> : <>
      <AnnotationSearch projects query={q} onSearch={q => update({ q, page: 1 })} />
      <Card loading={loading} styles={{ body: { padding: 0 } }} variant="borderless">
        {!loading && !projects.length && <Empty description={error ? '项目读取失败，请重试' : q ? '没有符合条件的项目' : admin ? '暂无标注项目' : '暂无分配给你的项目，请联系管理员分配项目'}
          image={Empty.PRESENTED_IMAGE_SIMPLE}>{!error && (q ? <Button onClick={()=>update({q:undefined,page:1})}>清除筛选</Button>
            : admin&&<Link to="/projects">前往项目管理创建项目</Link>)}</Empty>}
        <Row gutter={[16, 16]}>
          {projects.map(item => <Col xs={24} md={12} xl={8} key={item.id}>
            <section aria-label={`标注项目 ${item.project_name}`}>
              <Card title={item.project_name}>
                {item.description&&<p className="review-project-description" title={item.description}>{item.description}</p>}
                {counts(item)}
                {item.queue_counts && <Typography.Text type="secondary">
                  {!item.total_assets ? '尚未添加图片' : !item.queue_counts.total_assets ?
                    (item.queue_counts.excluded_count ? '标注范围内的图片均已移出队列' : '暂无可标注的裁剪图') :
                    item.queue_counts.annotated_count===item.queue_counts.total_assets ? '当前队列已全部标注' :
                    `当前队列 ${item.queue_counts.total_assets} 张`}
                </Typography.Text>}
                <Space wrap style={{ marginTop: 20 }}>
                  {item.task_type==='segmentation'?<Tag>图像分割标注暂不支持</Tag>
                    : missingLabels(item) ? admin ? <Link to={`/projects/${item.id}/settings?edit=1`}>设置标注类别</Link> : <Tag>请联系管理员设置标注类别</Tag>
                    : item.queue_counts?.total_assets===0
                      ? admin && !!item.queue_counts.excluded_count && <Link to={`/annotations?project_id=${item.id}&manage_queue=excluded`}>管理标注队列</Link>
                      : <ContinueAnnotation projectId={item.id} taskType={item.task_type} reviewSearch={`project_id=${item.id}`}/>}
                  {admin&&<Link to={`/projects/${item.id}/prepare`}>批量处理 / 检测切图</Link>}
                  <Link to={`/annotations?project_id=${item.id}`}>标注与审核</Link>
                  {admin&&<Link to={`/projects/${item.id}/images`}>项目图片</Link>}
                </Space>
              </Card>
            </section>
          </Col>)}
        </Row>
      </Card>
      <div style={{ marginTop: 20, display: 'flex', justifyContent: 'flex-end' }}>
        <Pagination current={page} pageSize={pageSize} total={total} showSizeChanger={false}
          showTotal={count => `共 ${count} 个项目`} onChange={page => update({ page })} />
      </div>
    </>}
  </Card>
    <Modal open={!!importDetails} title={importDetails?.display_name} onCancel={()=>setImportDetails(undefined)} footer={null}>
      {importDetails&&<ImportDetails key={importDetails.id} id={importDetails.id}/>}
    </Modal>
  </>;
}
