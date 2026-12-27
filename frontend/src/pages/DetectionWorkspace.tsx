import {canSupplement, annotationFilters, readAnnotationFilter, noBoxes, type AnnotationFilter} from '../api/assets';
import {preloadWorkspaceAsset,queueSearch} from '../api/assets';
import { useEffect, useMemo, useRef, useState } from 'react';
import { isAxiosError } from 'axios';
import { Link, useNavigate, useParams, useBlocker, useSearchParams } from 'react-router-dom';
import { Alert, App, Button, Card, Checkbox, Input, InputNumber, Select, Space, Tag, Modal, Radio } from 'antd';
import DetectionCanvas from '../components/DetectionCanvas';
import AnnotationLabelFilter from '../components/AnnotationLabelFilter';
import { AnnotationCropLabelSelect, AnnotationImageKindSelect, AnnotationSourceViewer, FullImageStatus, ImagePreviewError } from '../components/AnnotationImageViewer';
import useAnnotationImage,{useImageReadiness} from '../components/useAnnotationImage';
import type {ImageView} from '../components/useAnnotationImageView';
import useFittedImageColumn from '../components/useFittedImageColumn';
import { draftHistory, changeDraft, undoDraft, redoDraft, duplicatePairs, hasPlateNumber, plateCorners, fitPlateBox, prefillPlate, detectionLabel, labelColor, translateKeypoints, nextMissingKeypoint } from '../components/detectionEditor';
import type { Box, Draft, DetectionTool } from '../components/detectionEditor';
import apiClient from '../api/client';
import { getAssetNeighbors, getAssetAt, getProjectAssetCollections, readAssetImageKind, readKeypointStatus } from '../api/assets';
import type { Asset, AssetImageKind, AssetNeighbors, KeypointStatus } from '../api/assets';
import { addProjectLabels, getProject, getYoloMappingBatches, mapYoloClasses, updateProject } from '../api/projects';
import type { Project, YoloMappingBatch } from '../api/projects';
import { useReviewQueue } from '../components/ReviewQueue';
import { annotationAccessError, createAnnotation, readAnnotationHistory, historyError, annotationReviewStatus, reviewAnnotation, updateAnnotation, previewProjectLabelRemoval, removeProjectLabel } from '../api/annotations';
import type { Annotation, LabelRemovalPreview } from '../api/annotations';
import { rememberAnnotationProgress } from '../components/annotationProgress';
import ModelPrediction from '../components/ModelPrediction';
import WorkActivityTracker, {type FinishWork} from '../components/WorkActivityTracker';
import {AnnotationFullscreenButton,AnnotationToolbar} from '../components/AnnotationStage';
import { useCurrentUser } from '../components/currentUser';

type Event = { id: string; action: string; user_id: number; username?: string | null; created_at: string; detail: { version?: number; source?: string; comment?: string } };

function eventTitle(event: Event) {
  const { action, detail } = event;
  if (detail.source === 'bulk_label_delete') return '批量删除类别框';
  if (action === 'ai_review') return 'AI 审核';
  const operation = {create:'创建标注',update:'修改标注',approve:'审核通过',reject:'驳回',delete:'删除标注'}[action] || action;
  const prefix = detail.source === 'ai' ? 'AI ' : detail.source === 'auto' ? '自动' : '';
  return prefix + operation;
}

type ToolMode = DetectionTool | 'focus';
export default function DetectionWorkspace({initial,cropLabels,imageView,setImageView,mode,setTool,pointName,setPointName}:{
  initial:{asset:Asset;project:Project;initialHistory?:ReturnType<typeof readAnnotationHistory>};cropLabels:string[];imageView:ImageView;setImageView:(view:ImageView)=>void;
  mode:ToolMode;setTool:(mode:ToolMode)=>void;pointName?:string;setPointName:(name:string|undefined)=>void;
}) {
  const { message: notice, modal } = App.useApp();
  const { assetId = '' } = useParams();
  const navigate = useNavigate();
  const [params,setParams] = useSearchParams();
  const annotationFilter=readAnnotationFilter(params.get('annotation_filter'));
  const annotationLabel=params.get('label')||undefined;
  const cropLabel=useMemo(()=>params.getAll('crop_label'),[params]);
  const collectionId=params.get('collection_id')||undefined;
  const searchFilters=useMemo(()=>queueSearch(params),[params]);
  const workJobId=params.get('work_job_id')||undefined;
  const keypointStatus=readKeypointStatus(params.get('keypoint_status'));
  const reviewValue=params.get('review_status');
  const reviewStatus=annotationFilter==='all'&&['pending','approved','rejected'].includes(reviewValue||'')?reviewValue as Annotation['review_status']:undefined;
  const fromAutomationReview=params.get('from')==='automation-review';
  const aiPending=annotationFilter==='all'&&params.get('ai_pending')==='1';
  const fromReview = params.get('from') === 'review'||fromAutomationReview;
  const fromAnnotation = params.get('from') === 'annotation';
  const isAdmin = useCurrentUser()?.role === 'admin';
  const returnParams = new URLSearchParams(params);
  returnParams.delete('from');

  const [baseline, setBaseline] = useState<Draft>({ boxes: [], negative: false });
  const [asset, setAsset] = useState<Asset>();
  const [project, setProject] = useState<Project>();
  const imageKind=readAssetImageKind(params.get('image_kind'));
  const isCrop=asset?.source_type==='model_crop'&&!asset.device_info?.uploaded_crop;
  const showingSource=isCrop&&imageView==='source';
  const initialCrop=initial.asset.source_type==='model_crop'&&!initial.asset.device_info?.uploaded_crop;
  const imageState=useAnnotationImage(assetId&&!(initial.asset.id===assetId&&initialCrop&&imageView==='source')?`/api/assets/${assetId}/content`:undefined);
  const image=imageState.src||'';
  const [history, setHistory] = useState<Annotation[]>([]);
  const [latest, setLatest] = useState<Annotation>();
  const hasDetection=Array.isArray(latest?.annotation_data.boxes);
  const [viewed, setViewed] = useState<Annotation>();
  const [events, setEvents] = useState<Event[]>();
  const [auditError, setAuditError] = useState(false);
  const [draft, setDraft] = useState(() => draftHistory(baseline));
  const { boxes, negative } = draft.present;
  const [selectedIndex, setSelected] = useState(-1);
  const [label, setLabel] = useState('');
  const tool = mode === 'focus' ? 'keypoint' : mode;
  const [keypointInput,setKeypointInput]=useState<string[]>([]);
  const dirty = JSON.stringify(draft.present) !== JSON.stringify(baseline);
  const [drawing, setDrawing] = useState(false);
  const [showShortcuts, setShowShortcuts] = useState(false);
  const blocker = useBlocker(({ currentLocation, nextLocation }) => dirty && (
    currentLocation.pathname !== nextLocation.pathname ||
    new URLSearchParams(currentLocation.search).get('kind') !== new URLSearchParams(nextLocation.search).get('kind')));
  const [busy, setBusy] = useState(false);
  const [reviewDestination,setReviewDestination]=useState<{from:string;to:string}>();
  useEffect(()=>{
    if(reviewDestination?.from===assetId&&!dirty&&!busy)
      void navigate(`/annotate/${reviewDestination.to}${params.size?'?'+params:''}`);
  },[reviewDestination,assetId,dirty,busy,navigate,params]);
  const saving = useRef(false);
  const [error, setError] = useState('');
  const [labelsOpen,setLabelsOpen]=useState(false),[labelInput,setLabelInput]=useState('');
  const [labelsSaving,setLabelsSaving]=useState(false),[labelsError,setLabelsError]=useState('');
  const [yoloBatches,setYoloBatches]=useState<YoloMappingBatch[]>([]);
  const [yoloBatch,setYoloBatch]=useState<string|null>();
  const [yoloNames,setYoloNames]=useState<Record<number,string>>({});
  const [mergedYoloName,setMergedYoloName]=useState<string|null>(null);
  const [projectMerge,setProjectMerge]=useState<{source?:string;target?:string}>();
  const [batchesLoading,setBatchesLoading]=useState(false);
  const [removalOpen,setRemovalOpen]=useState(false),[removalLabel,setRemovalLabel]=useState('');
  const [removalPreview,setRemovalPreview]=useState<LabelRemovalPreview>(),[removalError,setRemovalError]=useState('');
  const [removalPhase,setRemovalPhase]=useState<'preview'|'delete'>();
  const [neighbors, setNeighbors] = useState<AssetNeighbors>();
  const [collections,setCollections]=useState<{id:string;name:string}[]>([]);
  const [collectionError,setCollectionError]=useState(''),[collectionReload,setCollectionReload]=useState(0);
  const [navigationError, setNavigationError] = useState('');
  const [navigationReload, setNavigationReload] = useState(0);
  const [jumpPosition, setJumpPosition] = useState<number | null>(null);
  const [jumping, setJumping] = useState(false);
  const jumpRequest = useRef(0);
  const [readError,setReadError]=useState('');
  const [readAttempt,setReadAttempt]=useState(0);
  const [loadedId,setLoadedId]=useState<string>();
  const loading=asset?.id!==assetId || (!readError && loadedId!==assetId);
  const retryRead=()=>setReadAttempt(n=>n+1);
  const historical=!!viewed&&!viewed.is_latest;
  const finishWork=useRef<FinishWork | null>(null);
  const {imageReady,imageEvents}=useImageReadiness(assetId,showingSource?'source':'crop');
  const session=useReviewQueue();
  const pendingBatch = !!workJobId && reviewStatus === 'pending';
  const [locatedAsset, setLocatedAsset] = useState<string>();
  // The server checks batch membership under the asset lock. Recheck after a version change.
  const verifyBatch = pendingBatch && (session.verifiedJobId!==workJobId ||
    !session.history?.some(a=>a.asset_id===assetId&&a.is_latest&&(!latest||a.id===latest.id)));
  const deferNavigation = !!session.token && !verifyBatch && locatedAsset !== assetId;
  const readonly = !!session.paused || !!readError || loading || historical || (pendingBatch && neighbors?.matched === false);
  const width = asset?.width || 1, height = asset?.height || 1;
  const canvasPanels=useFittedImageColumn();
  const keypoints = project?.label_schema?.keypoints ?? [];
  const focusing = mode === 'focus' && !!keypoints.length && !readonly;
  const automaticTarget = focusing && selectedIndex < 0 ? nextMissingKeypoint(boxes, keypoints) : undefined;
  const selected = automaticTarget?.index ?? selectedIndex;
  const activePoint = automaticTarget?.name ?? (pointName && keypoints.includes(pointName) ? pointName : keypoints[0]);
  const selectBox = (index: number) => {
    setSelected(index);
    if (!focusing) return;
    if (index < 0) setTool('keypoint');
    else setPointName(nextMissingKeypoint([boxes[index]], keypoints)?.name);
  };
  const toggleFocus = (enabled: boolean) => {
    setTool(enabled ? 'focus' : 'keypoint');
    if (enabled && !boxes[selected] && !nextMissingKeypoint(boxes, keypoints)) setSelected(0);
    if (enabled && boxes[selected]) setPointName(nextMissingKeypoint([boxes[selected]], keypoints)?.name);
  };
  const changeCanvas = (next: Box[], markedPoint?: string) => {
    if (readonly) return;
    setDraft(previous => changeDraft(previous, { boxes: next, negative: false }));
    if (!focusing || !markedPoint || selected < 0) return;
    if (boxes[selected].keypoints?.some(point => point.name === markedPoint && point.visibility)) return;
    const target = nextMissingKeypoint(next, keypoints, selected);
    setSelected(target?.index ?? selected);
    setPointName(target?.name ?? markedPoint);
  };
  const pointDefinitionsChanged = JSON.stringify(keypointInput) !== JSON.stringify(keypoints);
  const declared = project?.label_schema?.labels;
  const labels: string[] = Array.isArray(declared) ? declared.filter((label): label is string => typeof label === 'string' && !!label.trim()) : [];
  const duplicates = useMemo(() => duplicatePairs(boxes), [boxes]);
  const pendingCategories = boxes.some(box => box.yolo_class_id !== undefined);
  const invalidLabels = boxes.some(box => box.yolo_class_id === undefined && !labels.includes(box.label));
  const newLabels=labelInput.split(/[，,；;\n]+/).map(value=>value.trim()).filter(Boolean);
  const selectedBatch=yoloBatches.find(batch=>batch.batch_id===yoloBatch);
  const canMergeYolo=selectedBatch?.classes.length===2;
  const mergingYolo=canMergeYolo&&mergedYoloName!==null;
  const yoloMapping=Object.fromEntries((selectedBatch?.classes??[]).flatMap(({id})=>{
    const name=(mergingYolo?mergedYoloName:yoloNames[id])?.trim();
    return name?[[id,name]]:[];
  }));
  const submittedLabels=projectMerge?(projectMerge.source&&projectMerge.target?[projectMerge.target]:[]):
    selectedBatch?Object.values(yoloMapping):newLabels;
  const openLabels=async()=>{
    if(!project)return;
    setKeypointInput(keypoints);setLabelInput('');setLabelsError('');setYoloBatch(undefined);setYoloNames({});setMergedYoloName(null);
    setProjectMerge(undefined);setYoloBatches([]);setLabelsOpen(true);
    setBatchesLoading(true);
    try{
      const batches=await getYoloMappingBatches(project.id);
      setYoloBatches(batches);
      if(pendingCategories&&!historical){
        const currentBatch=latest?.annotation_data.import_source?.batch_id??null;
        if(batches.some(batch=>batch.batch_id===currentBatch))setYoloBatch(currentBatch);
      }
    }
    catch{setLabelsError('读取 YOLO 标签批次失败，请重新打开。');}
    finally{setBatchesLoading(false);}
  };
  const saveLabels=async()=>{
    if(!project||labelsSaving||(!submittedLabels.length && !pointDefinitionsChanged))return;
    setLabelsSaving(true);setLabelsError('');
    try{
      if(projectMerge?.source&&projectMerge.target){
        const {source,target}=projectMerge;
        const updated=await updateProject(project.id,{
          base_label_schema:project.label_schema,
          label_schema:{...project.label_schema,labels:labels.filter(name=>name!==source)},
          label_renames:{[source]:target},
        },{timeout:0,skipErrorToast:true});
        setProject(updated);
        await refresh().catch(()=>setError('类别已合并，当前图片读取失败，请重新加载。'));
        notice.success(`已将 ${source} 合并到 ${target}`);
      }else if(yoloBatch===undefined){
        if (pointDefinitionsChanged) {
          setProject(await updateProject(project.id, {
            base_label_schema: project.label_schema,
            label_schema: {...project.label_schema, labels: [...new Set([...labels, ...newLabels])], keypoints: keypointInput},
          }, {skipErrorToast:true}));
          if (!keypointInput.length && keypointStatus !== 'all') {
            const query = new URLSearchParams(params); query.delete('keypoint_status'); setParams(query);
          }
        } else setProject(await addProjectLabels(project.id,newLabels));
      }else{
        const result=await mapYoloClasses(project.id,yoloBatch,yoloMapping);
        await refresh().catch(()=>setError('类别已保存，当前图片读取失败，请重新加载。'));
        if(result.updated_boxes)notice.success(`已设置 ${result.updated_images} 张图片的 ${result.updated_boxes} 个框`);
        else notice.info('所选编号已无待设置框');
      }
      if (submittedLabels.length) setLabel(submittedLabels[0]);
     setTool('draw');setImageView('crop');
      setLabelsOpen(false);
    }catch(cause){
      const detail=isAxiosError(cause)?cause.response?.data?.detail:undefined;
      setLabelsError(typeof detail==='string'?detail:'保存类别失败，请重试。');
    }finally{setLabelsSaving(false);}
  };

  const accept = (annotation?: Annotation) => {
    setViewed(annotation);
    const fill = annotation?.annotation_source === 'auto' && annotationReviewStatus(annotation, 'detection') === 'pending';
    const initial = { boxes: annotation?.annotation_data.boxes?.map((box: Box) => fitPlateBox(fill ? prefillPlate(box) : box)) || [],
      negative: annotation?.annotation_data.boxes?.length === 0 };
    setBaseline(initial); setDraft(draftHistory(initial)); setSelected(-1);
  };
  const refreshController = useRef<AbortController | null>(null);
  const refresh = async () => {
    if (!asset||loading||readError) return;
    refreshController.current?.abort();
    const controller = new AbortController();
    refreshController.current = controller;
    const result = await Promise.all([
      readAnnotationHistory(assetId,controller.signal), getProject(asset.project_id),
    ]).catch(cause=>{
      if (!controller.signal.aborted) throw cause;
      return null;
    });
    if (!result || controller.signal.aborted) return;
    const [records, currentProject] = result;
    setProject(currentProject);
    const configured = Array.isArray(currentProject.label_schema?.labels) ? currentProject.label_schema.labels as string[] : [];
    setLabel(previous => configured.includes(previous) ? previous : configured[0] || '');
    const current = records.items.find(a => a.is_latest);
    setHistory(records.items); setLatest(current); accept(current);
    setNavigationReload(value=>value+1);
  };
  useEffect(() => {
    const controller = new AbortController();
    setEvents(undefined); setAuditError(false);
    // A fast pass through the queue should not load every image's audit log.
    const timer=window.setTimeout(()=>{
      apiClient.get<Event[]>(`/api/annotations/assets/${assetId}/events`, { signal:controller.signal, skipErrorToast:true })
        .then(({data}) => { if (!controller.signal.aborted) setEvents(data); })
        .catch(() => { if (!controller.signal.aborted) setAuditError(true); });
    },500);
    return () => { window.clearTimeout(timer); controller.abort(); };
  }, [assetId, navigationReload]);
  useEffect(() => {
    setLoadedId(undefined); setReadError(''); setHistory([]); setLatest(undefined); accept();
    setError(''); setReviewDestination(undefined);setDrawing(false);setRemovalOpen(false);setRemovalPreview(undefined);
    if(initial.asset.id!==assetId)return;
    const {asset:item,project:p}=initial;
    setAsset(item); setProject(p);
    const configured = Array.isArray(p.label_schema?.labels) ? p.label_schema.labels as string[] : [];
    setLabel(previous => configured.includes(previous) ? previous : configured[0] || '');
    const controller = new AbortController();
    const history=session.history;
    const initialRead=!readAttempt && history?.some(a=>a.asset_id===assetId && a.is_latest)
      ? Promise.resolve({items:history}) : !readAttempt&&initial.initialHistory||readAnnotationHistory(assetId,controller.signal);
    initialRead.then(records=>{
      if(controller.signal.aborted)return;
      const current=records.items.find(a=>a.is_latest);
      setHistory(records.items); setLatest(current); accept(current);
      setLoadedId(assetId);
    }).catch(cause=>{if(!controller.signal.aborted)setReadError(historyError(cause));});
    return ()=>{controller.abort();refreshController.current?.abort();};
  }, [assetId,initial,readAttempt]);
  useEffect(() => {
    if(!asset?.project_id||!collectionId&&!collectionReload)return;
    let active=true;setCollectionError('');
    getProjectAssetCollections(asset.project_id,true).then(result=>{if(active)setCollections(result);})
      .catch(()=>{if(active)setCollectionError('图片集读取失败，请重试');});
    return()=>{active=false;};
  },[asset?.project_id,collectionReload,collectionId]);
  useEffect(()=>{
    for(const id of [neighbors?.next_id,neighbors?.previous_id]){
      if(!id)continue;
      preloadWorkspaceAsset(id);
    }
  },[neighbors]);
  useEffect(() => {
    let active = true;
    setNeighbors(undefined); setNavigationError(''); setJumpPosition(null);
    if (deferNavigation) return;
    const timer=window.setTimeout(()=>{void getAssetNeighbors(assetId,annotationLabel,reviewStatus,collectionId,{...searchFilters,quick:locatedAsset!==assetId,work_job_id:workJobId,image_kind:imageKind,crop_label:cropLabel,annotation_kind:'detection',annotation_filter:annotationFilter,keypoint_status:keypointStatus,ai_pending:aiPending||undefined}).then(result => { if (active) { setNeighbors(result); setJumpPosition(result.matched===false?null:result.position); } })
      .catch(() => { if (active) setNavigationError(reviewStatus?'审核队列定位失败，请重试':'图片顺序读取失败，请重试'); });
    },0);
    return () => { active = false; clearTimeout(timer); };
  }, [assetId, locatedAsset, searchFilters, deferNavigation, annotationLabel, cropLabel, reviewStatus, collectionId, workJobId, imageKind, aiPending, annotationFilter, keypointStatus, navigationReload]);
  useEffect(() => {
    if (asset && !rememberAnnotationProgress(asset)) notice.warning('浏览器存储不可用，无法记住本次标注位置');
  }, [asset, notice]);
  useEffect(() => {
    return () => { jumpRequest.current++; };
  }, [assetId]);
  useEffect(() => {
    const prevent = (event: BeforeUnloadEvent) => { if (dirty) event.preventDefault(); };
    window.addEventListener('beforeunload', prevent);
    return () => window.removeEventListener('beforeunload', prevent);
  }, [dirty]);

  const change = (next: Draft) => {
    if (readonly || busy || drawing) return;
    setDraft(previous => changeDraft(previous, next));
  };
  const edit = (key: 'description'|'label'|'x'|'y'|'width'|'height', value: number | string | null, index = selected) => {
    if (value === null || index < 0) return;
    const box = boxes[index];
    if (!box) return;
    const edited = key === 'x' && typeof value === 'number'
      ? translateKeypoints(box, Math.min(width - box.width, Math.max(0, value)), box.y, width, height, keypoints)
      : key === 'y' && typeof value === 'number'
        ? translateKeypoints(box, box.x, Math.min(height - box.height, Math.max(0, value)), width, height, keypoints)
        : {...box, [key]: value};
    if (key === 'description' && typeof value === 'string' && value.trim()) delete edited.plate_review;
    if (key === 'label' && typeof value === 'string') {
      delete edited.yolo_class_id;
      if (edited.labels) edited.labels = [value, ...edited.labels.slice(1).filter(label => label !== value)];
    }
    change({ ...draft.present, boxes: boxes.map((b, i) => i === index ? edited : b) });
  };
  const editPoint = (name: string, visibility?: 1 | 2) => {
    change({...draft.present, boxes: boxes.map((box, index) => index === selected ? {
      ...box, keypoints: box.keypoints?.flatMap(point => point.name !== name ? [point] : visibility ? [{...point, visibility}] : []),
    } : box)});
  };
  const removeBox = () => {
    if (selected < 0 || readonly || busy || drawing) return;
    change({ boxes: boxes.filter((_, i) => i !== selected), negative: false });
    setSelected(Math.min(selected, boxes.length - 2));
  };
  const undo = () => { if (!readonly && !busy && !drawing) { setDraft(undoDraft); setSelected(-1); } };
  const redo = () => { if (!readonly && !busy && !drawing) { setDraft(redoDraft); setSelected(-1); } };
  const markNegative = () => {
    if (!asset || readonly || busy || drawing || jumping || !labels.length) return;
    change({ boxes: [], negative: true }); setSelected(-1);
  };
  async function save(navigating=false) {
    if (!asset || !labels.length || invalidLabels || readonly || busy || drawing || saving.current) {
      setError('无法自动保存：请检查项目类别或当前标注状态'); return false;
    }
    if (!boxes.length && !negative) { setError('无框时请先确认此图没有项目中的目标，自动保存未完成'); return false; }
    const work_session=finishWork.current?.();
    saving.current = true; setBusy(true); setError('');
    try {
      const data = {boxes:boxes.map(b=>({...b})),negative};
      const saved = latest
        ? await updateAnnotation(latest.id, { kind:'detection', annotation_data: data, base_version: latest.version, work_session, claim_token:session.token, expected_status:annotationReviewStatus(latest,'detection') })
        : await createAnnotation({ asset_id: assetId, kind:'detection', annotation_data: data, base_version: 0, work_session, claim_token:session.token });
      setLatest(saved);
      accept(saved);
      setHistory(prev => [saved, ...prev.map(a => ({ ...a, is_latest: false }))]);
      if (!navigating) setNavigationReload(value=>value+1);
      notice.success('标注已保存，等待审核'); return true;
    } catch (cause) { setError(annotationAccessError(cause) ?? '保存失败。如遇版本冲突，请先记录当前修改，再重新加载最新版本'); return false; }
    finally { saving.current = false; setBusy(false); }
  }
  const waitingForQueue = !imageReady ||
    (!neighbors && (session.token ? verifyBatch : !!(annotationLabel || reviewStatus || collectionId)));
  const canApprove = !readonly && !busy && !drawing && !jumping && !pendingCategories && !invalidLabels
    && !waitingForQueue
    && (dirty ? (!!asset && !!labels.length && (boxes.length > 0 || negative)) : (!!latest && hasDetection));
  // Run once for each blocked navigation; draft/progress renders must not resubmit.
  useEffect(() => {
    if (blocker.state !== 'blocked') return;
    if (blocker.location.pathname.startsWith('/annotate/')) {
      void save(true).then(success => { if (success) blocker.proceed(); else blocker.reset(); });
    } else {
      modal.confirm({
        title: '有未保存的标注',
        content: '还有未保存标注，确定离开吗？',
        okText: '放弃修改并离开',
        okButtonProps: { danger: true },
        cancelText: '继续编辑',
        onOk: () => blocker.proceed(),
        onCancel: () => blocker.reset(),
      });
    }
  }, [blocker.state]);

  const canReject = !!latest && hasDetection && !readonly && !busy && !drawing && !jumping && !waitingForQueue
    && (dirty ? canApprove : annotationReviewStatus(latest, 'detection') !== 'rejected');
  const review = async (approved: boolean) => {
    if (saving.current || waitingForQueue) return;
    if (approved ? !canApprove : !canReject) return;
    const work_session=finishWork.current?.();
    saving.current = true; setBusy(true); setError('');
    let savedAnn: Annotation | undefined;
    let reviewed = false;
    try {
      let target = latest;
      // Persist legacy OCR suggestions only on explicit approval or edit, never on navigation.
      const prefilled = latest?.annotation_source === 'auto' && annotationReviewStatus(latest, 'detection') === 'pending'
        && latest.annotation_data.boxes?.some((box: Box) => prefillPlate(box) !== box);
      if (dirty || (approved && prefilled)) {
        const data = { boxes: boxes.map(b => ({ ...b })), negative };
        target = latest
          ? await updateAnnotation(latest.id, { kind: 'detection', annotation_data: data, base_version: latest.version, work_session, claim_token:session.token, expected_status:annotationReviewStatus(latest,'detection') })
          : await createAnnotation({ asset_id: assetId, kind: 'detection', annotation_data: data, base_version: 0, work_session, claim_token:session.token });
        savedAnn = target;
      }
      if (!target) return;
      const comment = approved ? '人工核对通过' : undefined;
      const updated = await reviewAnnotation(target.id, { kind: 'detection', approved, review_comment: comment, pending_only: !!session.token, next_queue:session.nextQueue, work_session, claim_token:session.token, expected_status:annotationReviewStatus(target,'detection') });
      reviewed = true;
      setLatest(updated);
      setHistory(prev => savedAnn ? [updated, ...prev.map(a => ({ ...a, is_latest: false }))] : prev.map(a => a.id === updated.id ? updated : a));
      accept(updated);
      if (session.next) { session.next(updated.next_claim); return; }
      const shouldAdvance = approved || fromReview || !!reviewStatus;
      if (shouldAdvance) {
        try {
          const queue = neighbors && (!pendingBatch || neighbors.next_id) ? neighbors : await getAssetNeighbors(assetId, annotationLabel, reviewStatus, collectionId, { ...searchFilters,quick:true,work_job_id: workJobId, image_kind: imageKind, crop_label: cropLabel, annotation_kind: 'detection', annotation_filter:annotationFilter, keypoint_status:keypointStatus, ai_pending: aiPending || undefined });
          const destination = queue.next_id || (pendingBatch ? queue.previous_id : null);
          if (destination) { setReviewDestination({from:assetId,to:destination}); return; }
          notice.info(approved ? (savedAnn ? '标注已保存并通过审核，当前筛选没有下一张图片' : '审核已通过，当前筛选没有下一张图片') : '已驳回，当前筛选没有下一张图片');
        } catch {
          notice.warning(approved ? '审核已通过，但下一张读取失败，请手动切图或重新加载' : '已驳回，但下一张读取失败，请手动切图');
        }
      } else {
        notice.success('已驳回该标注');
      }
      await refresh();
    } catch (cause) {
      const access=annotationAccessError(cause);
      if (access && !reviewed) {
        if (savedAnn) await refresh().catch(() => {});
        setError(savedAnn ? '标注已保存，审核未提交。'+access : access);
      } else if (!savedAnn && !dirty && isAxiosError(cause) && cause.response?.status===409) {
        setError('标注或审核状态已变化，请重新加载最新版本');
        setNavigationReload(value=>value+1);
      } else if (savedAnn && !reviewed) {
        await refresh().catch(() => {});
        setError('标注已保存，但审核提交失败，请重试审核');
      } else {
        setError(reviewed ? '审核已完成，但页面刷新失败，请重新加载最新版本' : '保存或审核失败；若版本冲突，请重新加载最新版本');
      }
    } finally {
      saving.current = false; setBusy(false);
    }
  };
  const previewRemoval=async()=>{
    if(!project||!removalLabel||saving.current||dirty)return;
    saving.current=true;setBusy(true);setRemovalPhase('preview');setRemovalPreview(undefined);setRemovalError('');
    try{setRemovalPreview(await previewProjectLabelRemoval(project.id,removalLabel));}
    catch(cause){setRemovalError(isAxiosError(cause)&&typeof cause.response?.data?.detail==='string'?cause.response.data.detail:'预览读取失败，请重试');}
    finally{saving.current=false;setBusy(false);setRemovalPhase(undefined);}
  };
  const applyRemoval=async()=>{
    if(!project||!removalPreview||removalPreview.project_id!==project.id||!removalPreview.affected_images||saving.current||dirty)return;
    saving.current=true;setBusy(true);setRemovalPhase('delete');setRemovalError('');let applied=false;
    try{
      const result=await removeProjectLabel(project.id,removalPreview);applied=true;
      setRemovalOpen(false);setRemovalPreview(undefined);
      if(annotationLabel===result.label){const query=new URLSearchParams(params);query.delete('label');setParams(query);}
      await refresh();
      notice.success(`已从 ${result.affected_images} 张图片删除 ${result.removed_boxes} 个 ${result.label} 框，受影响标注已重新待审核`);
    }catch(cause){
      setRemovalPreview(undefined);
      if(applied){setRemovalOpen(false);setError('批量删除已完成，但工作台刷新失败，请重新加载最新版本');}
      else setRemovalError(isAxiosError(cause)&&typeof cause.response?.data?.detail==='string'?cause.response.data.detail:'执行结果尚未确认，请重新预览核对后再操作');
    }finally{saving.current=false;setBusy(false);setRemovalPhase(undefined);}
  };
  if (asset) returnParams.set('project_id', asset.project_id);
  const go = (id: string,query=params) => navigate(`/annotate/${id}${query.size ? `?${query.toString()}` : ''}`);
  const filterQueue=async(nextLabel?:string,nextReview?:Annotation['review_status'],nextCollection?:string,nextImageKind:AssetImageKind=imageKind,nextCropLabel=cropLabel,nextKeypointStatus:KeypointStatus=keypointStatus,nextFilter:AnnotationFilter=annotationFilter)=>{
    if(!asset||loading||dirty||busy||drawing||jumping)return;
    const query=new URLSearchParams(params);
    if(nextFilter!==annotationFilter)query.delete('page');
    if(nextFilter==='all')query.delete('annotation_filter');else query.set('annotation_filter',nextFilter);
    if(noBoxes(nextFilter)){nextLabel=undefined;nextKeypointStatus='all';}
    const cropCategory=nextImageKind==='originals'?[]:nextCropLabel;
    if(nextLabel!==annotationLabel||nextReview!==reviewStatus||nextCollection!==collectionId||nextImageKind!==imageKind||cropCategory!==cropLabel||nextKeypointStatus!==keypointStatus)query.delete('page');
    if(nextLabel)query.set('label',nextLabel);else query.delete('label');
    query.delete('crop_label');
    cropCategory.forEach(label=>query.append('crop_label',label));
    if(nextReview)query.set('review_status',nextReview);else query.delete('review_status');
    if(nextReview!=='pending')query.delete('ai_pending');
    if(nextCollection)query.set('collection_id',nextCollection);else query.delete('collection_id');
    if(nextKeypointStatus==='all')query.delete('keypoint_status');else query.set('keypoint_status',nextKeypointStatus);
    if(nextImageKind==='all')query.delete('image_kind');else query.set('image_kind',nextImageKind);
    if(nextFilter==='all'&&!nextLabel&&!cropCategory.length&&!nextReview&&!nextCollection&&nextImageKind==='all'&&nextKeypointStatus==='all'){setParams(query);return;}
    const request=++jumpRequest.current;setJumping(true);
    try{
      const result=await getAssetAt({...searchFilters,project_id:asset.project_id,work_job_id:workJobId,scope:'annotation', annotation_kind:'detection',annotation_filter:nextFilter,keypoint_status:nextKeypointStatus,ai_pending:query.get('ai_pending')==='1'||undefined,image_kind:nextImageKind,label:nextLabel,crop_label:cropCategory,review_status:nextReview,collection_id:nextCollection,page:1});
      if(request!==jumpRequest.current)return;
      if(!result){notice.info(nextFilter==='unannotated'?'没有未标注图片。若要换模型复查空框，请选择「AI 未检出（待审核）」。':nextCollection?'当前图片集与其他筛选条件没有匹配图片':'当前筛选没有匹配图片');return;}
      go(result.id,query);
    }catch{if(request===jumpRequest.current)notice.error('筛选失败，当前图片已保留，请重试并确认后台支持所选筛选');}
    finally{setJumping(false);}
  };
  const jump = async () => {
    if (!asset || loading || !neighbors || busy || drawing || jumping) return;
    if (jumpPosition === null || !Number.isInteger(jumpPosition) || jumpPosition < 1 || neighbors.total===null || jumpPosition > neighbors.total) {
      notice.warning(`请输入1到${neighbors.total}之间的整数`); return;
    }
    if (jumpPosition === neighbors.position) return;
    const request = ++jumpRequest.current;
    setJumpPosition(neighbors.position);
    setJumping(true);
    try {
      const result = await getAssetAt({ ...searchFilters,project_id: asset.project_id, work_job_id:workJobId, scope: 'annotation', annotation_kind:'detection', annotation_filter:annotationFilter, keypoint_status:keypointStatus, ai_pending:aiPending||undefined, image_kind:imageKind,label:annotationLabel,crop_label:cropLabel,review_status:reviewStatus,collection_id:collectionId,page: jumpPosition });
      if (request !== jumpRequest.current) return;
      if (!result) { notice.warning('此序号已不存在，请重试切图读取'); return; }
      go(result.id);
    } catch { if (request === jumpRequest.current) notice.error('跳转失败，当前图片与草稿已保留，请重试'); }
    finally { setJumping(false); }
  };
  useEffect(() => {
    const keyboard = (event: KeyboardEvent) => {
      const target = event.target as Element | null;
      if (event.repeat || event.isComposing || loading || drawing || busy || jumping || showShortcuts || removalOpen || labelsOpen || target?.closest('input, textarea, select, [contenteditable="true"], [role="combobox"], [role="dialog"], .ant-select, .ant-modal-wrap, .ant-drawer')) return;
      const key = event.key.toLowerCase(), modified = event.ctrlKey || event.metaKey;
      if (modified && key === 's') { event.preventDefault(); if (dirty) void save(); }
      else if (modified && key === 'z') { event.preventDefault(); if (event.shiftKey) redo(); else undo(); }
      else if (modified && key === 'y') { event.preventDefault(); redo(); }
      else if (!modified && !event.altKey) {
        if (key === 'delete' || key === 'backspace') { event.preventDefault(); removeBox(); }
        else if (key === 'k' && keypoints.length) setTool('keypoint');
        else if (key === 'b') setTool('draw');
        else if (key === 'v') setTool('select');
        else if (key === 'n') { event.preventDefault(); markNegative(); }
        else if (key === 'x') { event.preventDefault(); void review(false); }
        else if (key === 'r') { event.preventDefault(); void review(true); }
        else if (key === 'a' || key === 'arrowleft') { event.preventDefault(); if (asset && neighbors?.previous_id) go(neighbors.previous_id); }
        else if (key === 'd' || key === 'arrowright') { event.preventDefault(); if (asset && neighbors?.next_id) go(neighbors.next_id); }
        else if (/^[1-9]$/.test(key) && !readonly && labels[Number(key) - 1]) {
          const next = labels[Number(key) - 1]; setLabel(next); if (selected >= 0) edit('label', next);
        }
        else if (key === 'escape') selectBox(-1);
      }
    };
    window.addEventListener('keydown', keyboard);
    return () => window.removeEventListener('keydown', keyboard);
  });
  const viewSwitcher=isCrop&&<Radio.Group aria-label="图片视图" value={imageView} disabled={drawing} onChange={event=>setImageView(event.target.value)}>
    <Radio.Button value="crop">标注切图</Radio.Button><Radio.Button value="source">来源原图</Radio.Button>
  </Radio.Group>;
  return <Card className="detection-workspace" title={project && asset?.id===assetId ? `${project.project_name} · ${asset?.original_name || ''}` : '检测标注工作台'}
    extra={asset&&<Space wrap><Link to={fromAutomationReview?`/review-queue?project_id=${asset.project_id}`:(fromReview || fromAnnotation) ? `/annotations?${returnParams.toString()}` : isAdmin ? `/projects/${asset.project_id}/images${workJobId?`?work_job_id=${workJobId}`:''}` : `/annotations?project_id=${asset.project_id}`}>{fromAutomationReview?'返回管理员待审队列':`返回 ${project?.project_name || '当前项目'} ${fromAnnotation ? '人工标注' : fromReview || !isAdmin ? '标注与审核' : '项目图片'}`}</Link><AnnotationFullscreenButton/></Space>}>
    {asset && <WorkActivityTracker finishRef={finishWork} key={asset.id} projectId={asset.project_id} assetId={asset.id}
      enabled={imageReady && !error && !readonly && !busy && !jumping && !removalOpen && !!labels.length
        && !reviewDestination && (blocker.state==='unblocked'||dirty)}
      initialActivity={(fromReview || reviewStatus==='pending' || session.token) ? 'review' : 'annotation'} />}
    <div className="workspace-alerts">
    {(!labels.length || pendingCategories) && project && <Alert type="warning" showIcon title={pendingCategories?(labels.length?'请在框列表中为导入的框设置类别。':isAdmin?'请先添加类别，再为导入的框设置类别。':'请联系管理员添加类别，再为导入的框设置类别。'):isAdmin?'添加标注类别后即可画框。':'此项目尚未配置标注类别，请联系管理员设置。'}
      action={isAdmin&&<Button size="small" disabled={readonly||busy||drawing||dirty} onClick={()=>void openLabels()}>设置类别</Button>}
      style={{ marginBottom: 12 }} />}
    {invalidLabels && <Alert type="warning" showIcon title="部分框的类别已不在项目配置中，请修改或删除这些框后保存；历史版本和冻结包不会自动改名。" style={{ marginBottom: 12 }} />}
    {duplicates.length > 0 && <Alert type="warning" showIcon title={`可能重复的同类框：${duplicates.map(([a, b]) => `${a + 1} / ${b + 1}`).join('、')}。真实遮挡允许重叠，请自行核对，不会自动删框。`} style={{ marginBottom: 12 }} />}
    {readError && <Alert type="error" showIcon title={readError} style={{marginBottom:12}}
      action={<Button size="small" onClick={retryRead}>重试读取标注</Button>}/>}
    {error && <Alert type="error" showIcon title={error} style={{ marginBottom: 12 }} />}
    {pendingBatch && neighbors?.matched===false && <Alert type="info" showIcon title="当前图片已不在本批待审核范围内"
      action={<Button size="small" onClick={() => setNavigationReload(value => value + 1)}>刷新待审核队列</Button>} />}
    {navigationError && <Alert type="error" showIcon title={navigationError} style={{ marginBottom: 12 }}
      action={<Button size="small" onClick={() => setNavigationReload(value => value + 1)}>重试切图读取</Button>} />}
    {collectionError&&<Alert type="error" showIcon title={collectionError} style={{marginBottom:12}}
      action={<Button size="small" onClick={()=>setCollectionReload(value=>value+1)}>重试图片集读取</Button>}/>}
    {neighbors?.matched===false&&<Alert type="info" showIcon style={{marginBottom:12}} title={neighbors.total||neighbors.next_id||neighbors.previous_id?'当前图片已不符合筛选，上一张 / 下一张仍在筛选结果中切换':'当前筛选已无匹配图片，可清除筛选查看全部'}
      action={<Button size="small" disabled={dirty||busy||drawing||jumping} onClick={()=>void filterQueue(undefined,undefined,undefined,'all',[],'all')}>清除筛选</Button>}/>}
    </div>
    <AnnotationToolbar className="workspace-toolbar"
      filtered={!!(annotationLabel||collectionId||cropLabel.length||reviewStatus||imageKind!=='all'||annotationFilter!=='all'||keypointStatus!=='all')}
      filters={<>
      <AnnotationImageKindSelect value={imageKind} cropsOnly={project?.label_schema?.annotation_scope==='crops'}
        disabled={!asset||loading||dirty||busy||drawing||jumping} onChange={value=>void filterQueue(annotationLabel,reviewStatus,collectionId,value)}/>
      <AnnotationCropLabelSelect labels={cropLabels} value={cropLabel} disabled={!asset||loading||dirty||busy||drawing||jumping}
        onChange={value=>void filterQueue(annotationLabel,reviewStatus,collectionId,value.length&&imageKind==='originals'?'crops':imageKind,value)}/>
      <Select aria-label="筛选图片集" onOpenChange={open=>{if(open&&!collectionId&&!collectionReload)setCollectionReload(1);}} placeholder="全部图片集" allowClear showSearch optionFilterProp="label" value={collectionId}
        onChange={value=>void filterQueue(annotationLabel,reviewStatus,value)} options={collections.map(group=>({value:group.id,label:group.name}))} style={{minWidth:148}}
        disabled={!asset||loading||dirty||busy||drawing||jumping} title={dirty?'请先保存修改再筛选':'按当前项目关联的图片集筛选图片'}/>
      <AnnotationLabelFilter schema={project?.label_schema} value={annotationLabel}
        onChange={value=>void filterQueue(value,reviewStatus,collectionId)} disabled={noBoxes(annotationFilter)||!asset||loading||dirty||busy||drawing||jumping}/>
      <Select<AnnotationFilter> aria-label="筛选审核状态" prefix="标注：" value={reviewStatus||annotationFilter} style={{minWidth:160}} title="按最新标注与审核状态筛选"
        options={Object.entries(annotationFilters).map(([value,label])=>({value:value as AnnotationFilter,label}))}
        onChange={value=>{
          const review=value==='pending'||value==='approved'||value==='rejected'?value:undefined;
          void filterQueue(annotationLabel,review,collectionId,imageKind,cropLabel,keypointStatus,review?'all':value);
        }} disabled={!asset||loading||dirty||busy||drawing||jumping}/>
      {isAdmin && project && canSupplement(annotationFilter) && !workJobId && !collectionId && !cropLabel.length &&
        <Button disabled={dirty||drawing||busy||jumping||loading} onClick={()=>navigate('/annotations?'+new URLSearchParams({
          project_id:project.id,prepare:'1',supplement:annotationFilter,
          image_kind:project.label_schema?.annotation_scope==='crops'?'crops':imageKind,
        }))}>换模型补标</Button>}
      {!!keypoints.length && <Select aria-label="关键点标注状态" value={keypointStatus}
        options={[{value:'all',label:'全部关键点状态'},{value:'with_keypoints',label:'关键点已标齐'},
          {value:'missing_keypoints',label:'缺少关键点'}]} disabled={noBoxes(annotationFilter)||loading||dirty||busy||drawing||jumping}
        onChange={value=>void filterQueue(annotationLabel,reviewStatus,collectionId,imageKind,cropLabel,value)} />}
      </>}>
      {deferNavigation ? <Button onClick={() => setLocatedAsset(assetId)}>定位并跳转图片</Button> : <>
      <Space size={6}>
        <Button disabled={!asset || loading || !neighbors?.previous_id || busy || drawing || jumping} onClick={() => neighbors?.previous_id && go(neighbors.previous_id)}>上一张</Button>
        <Button disabled={!asset || loading || !neighbors?.next_id || busy || drawing || jumping} onClick={() => neighbors?.next_id && go(neighbors.next_id)}>下一张</Button>
      </Space>
      {neighbors?.total===null?<Button onClick={()=>setLocatedAsset(assetId)}>定位并跳转图片</Button>:neighbors ? <Space size={6}>
        <InputNumber aria-label="跳转图片序号" min={1} max={neighbors.total||1} precision={0} placeholder={neighbors.matched===false?'未匹配':''}
          value={jumpPosition} onChange={setJumpPosition} onPressEnter={() => void jump()}
          disabled={!asset || loading || busy || drawing || jumping||!neighbors.total} style={{ width: 82 }} title="输入图片序号，按回车跳转" />
        <span>/ {neighbors.total}</span>
      </Space> : <span>{navigationError ? '位置读取失败' : '定位中…'}</span>}
      </>}
      <Select aria-label="绘图工具" value={activePoint ? tool : tool === 'keypoint' ? 'select' : tool} onChange={setTool} disabled={drawing}
        options={[{ value: 'draw', label: '绘制矩形' }, { value: 'select', label: '选择 / 移动' },
          ...(keypoints.length ? [{value:'keypoint' as const,label:'标注关键点（K）'}] : [])]} />
      {tool === 'keypoint' && !!activePoint && <Select aria-label="当前关键点" value={activePoint} onChange={name => {setSelected(selected);setPointName(name);}}
        disabled={drawing || readonly} options={keypoints.map(name=>({value:name,label:name}))} />}
      <Select aria-label="框类别" value={label} onChange={setLabel} options={labels.map(l => ({ value: l, label: detectionLabel(l) }))} />
      {isAdmin&&!!labels.length&&!pendingCategories&&<Button disabled={!project||readonly||busy||drawing||dirty} onClick={()=>void openLabels()}>设置类别</Button>}
      <Button type={dirty ? 'default' : 'primary'} loading={busy} disabled={!asset || readonly || !dirty || drawing || !labels.length || invalidLabels} onClick={()=>void save()}>保存标注</Button>
      <Space size={6} wrap>
        <Button type={dirty && canApprove ? 'primary' : 'default'} aria-label="审核通过" aria-keyshortcuts="R" loading={busy && canApprove} disabled={!canApprove} onClick={() => void review(true)}>{dirty ? '保存并通过（R）' : '审核通过（R）'}</Button>
        <Button danger aria-keyshortcuts="X" disabled={!canReject} onClick={() => void review(false)}>
          {dirty ? '保存并驳回（X）' : '驳回（X）'}
        </Button>
      </Space>
      <Button aria-label="撤销标注操作" disabled={!draft.past.length || readonly || busy || drawing} onClick={undo}>撤销</Button>
      <Button aria-label="重做标注操作" disabled={!draft.future.length || readonly || busy || drawing} onClick={redo}>重做</Button>
      {historical ? <Tag color="warning">v{viewed.version} · 当前为历史版本，只读。</Tag> :
        <Tag>{loading ? '读取中' : readError ? '标注未加载' : dirty ? '未保存' : latest&&hasDetection ? `v${latest.version} · ${{pending:'待审核',approved:'已通过',rejected:'已驳回'}[annotationReviewStatus(latest,'detection')]}` : '待标注'}</Tag>}
    </AnnotationToolbar>
    <div className="workspace-grid" ref={canvasPanels}>
      <div className="workspace-image-column" {...imageEvents}>
        <div style={{position:'relative',display:'flex',flexDirection:'column',flex:1,minHeight:0}} aria-busy={loading}>
        {(loading||!showingSource&&!image&&!imageState.previewError)&&<div role="status" style={{position:'absolute',top:12,right:12,zIndex:1,padding:'6px 12px',background:'var(--ui-surface)',borderRadius:6}}>{loading&&image?'正在加载标注…':'正在加载图片…'}</div>}
        {loading || readError ? image && <img src={image} alt="当前图片预览" style={{position:'absolute',inset:0,width:'100%',height:'100%',maxHeight:'70dvh',objectFit:'contain'}}/> :
        showingSource&&asset?<AnnotationSourceViewer key={asset.id} asset={asset} toolbarExtra={viewSwitcher}/>:image&&asset?.id===assetId?<DetectionCanvas key={asset.id} image={image} width={width} height={height} boxes={boxes} labels={labels}
          toolbarExtra={<>{viewSwitcher}<FullImageStatus image={imageState}/></>} onZoomIn={imageState.loadFull}
          selected={selected} label={label} tool={activePoint ? tool : tool === 'keypoint' ? 'select' : tool}
          keypoint={activePoint} keypointNames={keypoints} focusKeypoints={focusing} onFocusKeypoints={activePoint ? toggleFocus : undefined} disabled={readonly || busy || !labels.length}
          onSelect={selectBox} onDragging={setDrawing}
          onChange={changeCanvas} />:imageState.previewError&&<>{viewSwitcher}<ImagePreviewError image={imageState}/></>}
        </div>
        <Space wrap><Button onClick={markNegative} disabled={!asset || readonly || busy || drawing || jumping || !labels.length || negative}
          title="清空当前框并标记负样本，可用Ctrl/Cmd+Z撤销">标记负样本（N）</Button>
        <Checkbox disabled={readonly || !!boxes.length || busy || drawing} checked={negative}
          onChange={e => change({ boxes, negative: e.target.checked })}>此图没有项目中的目标（负样本）</Checkbox>
        </Space>
      </div>
      <div className="workspace-inspector">
        <Space wrap size="small" style={{ marginBottom: 12 }}>
          <Button size="small" onClick={() => setShowShortcuts(true)}>快捷键说明</Button>
          <Button size="small" disabled={busy || drawing || !asset || loading} onClick={() => {
            if (readError) { retryRead(); return; }
            const reload=async()=>{
              setBusy(true);
              try { await refresh(); setError(''); }
              catch (cause) { setError(historyError(cause)); }
              finally { setBusy(false); }
            };
            if (!dirty) void reload();
            else modal.confirm({
              title: '放弃未保存修改？',
              content: '放弃当前未保存修改并重新加载最新标注吗？',
              okText: '放弃并重新加载',
              okButtonProps: { danger: true },
              cancelText: '取消',
              onOk: reload,
            });
          }}>重新加载</Button>
          {isAdmin && <Button size="small" danger disabled={!project || readonly || dirty || busy || drawing || jumping || !labels.length}
            title={dirty ? '请先保存当前修改' : '批量删除当前项目全部标注图片中的指定类别框'}
            onClick={() => {
              setRemovalLabel(annotationLabel || (labels.includes('person') ? 'person' : label || labels[0] || ''));
              setRemovalPreview(undefined); setRemovalError(''); setRemovalOpen(true);
            }}>批量删除类别框</Button>}
        </Space>
        {asset && isAdmin &&
          <ModelPrediction assetId={asset.id} projectId={asset.project_id} labels={labels}
          keypointBoxes={activePoint && !showingSource && boxes.some(box => box.yolo_class_id === undefined) ? boxes : undefined}
          disabled={readonly || busy || drawing || jumping}
          onApply={(next, updated) => { if(updated){setProject(updated);if(!label)setLabel(next[0].label);} change({ boxes: next, negative: false }); setSelected(-1); }} />}
        <h3>框列表（{boxes.length}）</h3>
        <Button disabled={!asset||readonly||busy||drawing||jumping||showingSource||!label||!labels.length} onClick={()=>{
          change({...draft.present,boxes:[...boxes,{x:0,y:0,width:Math.min(100,width),height:Math.min(100,height),label}],negative:false});
          setSelected(boxes.length);requestAnimationFrame(()=>document.getElementById('box-coordinate-x')?.focus());
        }} style={{marginBottom:8}}>新增框</Button>
        {boxes.map((b, i) => {
          const plate = hasPlateNumber(b);
          const marked = b.keypoints?.filter(point => point.visibility && keypoints.includes(point.name)).length ?? 0;
          return <div key={i} style={{display:'flex', alignItems:'center', gap:6, marginBottom:6}}>
            <Button style={{flex:plate ? '0 1 auto' : 1, whiteSpace:'normal', height:'auto', minHeight:36, overflowWrap:'anywhere'}}
              type={i === selected ? 'primary' : 'default'} onClick={() => selectBox(i)}>
              <span aria-hidden="true" style={{width:12,height:12,background:labelColor(b.label, labels),border:'1px solid #333'}}/>
              {i + 1} · {detectionLabel(b.label)}{!!keypoints.length && ` · ${marked}/${keypoints.length}${plate ? '' : ' 关键点'}`}
            </Button>
            {plate && <Input aria-label={`第${i + 1}框车牌号码`} placeholder="输入车牌号码" style={{flex:1,minWidth:140}}
              disabled={readonly || busy || drawing || jumping || showingSource}
              value={b.description ?? ''} onFocus={() => selectBox(i)}
              onChange={event => edit('description', event.target.value, i)}
              onPressEnter={event => { if (!event.nativeEvent.isComposing) event.currentTarget.blur(); }}
              suffix={<span style={{color:'#ffc46b',fontSize:12}}>{b.plate_review && '待复核'}</span>}/>}
          </div>;
        })}
        {selected >= 0 && boxes[selected] && <Space orientation="vertical">
          <Select aria-label="选中框类别" disabled={readonly} value={boxes[selected].yolo_class_id===undefined?boxes[selected].label:undefined} placeholder={boxes[selected].label} onChange={v => edit('label', v)} options={[...new Set([...labels, ...(boxes[selected].yolo_class_id===undefined?[boxes[selected].label]:[])])].map(l => ({ value: l, label: detectionLabel(l), disabled: !labels.includes(l) }))} />
          {(['x', 'y', 'width', 'height'] as const).map(k => <label key={k}>{{x:'X',y:'Y',width:'宽',height:'高'}[k]}（px） <InputNumber id={k==='x'?'box-coordinate-x':undefined} aria-label={`框${k}`} disabled={readonly || ((k === 'width' || k === 'height') && !!plateCorners(boxes[selected]))}
            value={boxes[selected][k]} min={k === 'x' || k === 'y' ? 0 : 1} onChange={v => edit(k, v)} /></label>)}
          {(boxes[selected].labels?.length ?? 0) > 1 && <div>标签 {boxes[selected].labels?.join('、')}</div>}
          {Object.entries(boxes[selected].attributes ?? {}).map(([name,value]) =>
            <div key={name} style={{overflowWrap:'anywhere'}}>{name} · {value || '未提供'}</div>)}
          {boxes[selected].plate_review && <Alert type="warning" showIcon
            title={boxes[selected].plate_review?.reason === 'boundary_clipped' ? '坐标已修正到图片边界，请复核车牌框、四角点和号码' : '号码待复核'}
            description={'请对照图片核对。候选号码为 '+(boxes[selected].plate_review?.candidates.join('、') || '无法辨认')}/>}
          {!hasPlateNumber(boxes[selected]) && boxes[selected].description &&
            <div style={{whiteSpace:'pre-wrap',overflowWrap:'anywhere'}}>{boxes[selected].description}</div>}
          {boxes[selected].keypoints?.map(point => <Space key={point.name} wrap>
            <span>{point.name} · {point.visibility ? `(${point.x.toFixed(1)}, ${point.y.toFixed(1)})` : '未标注'}</span>
            <Select aria-label={`${point.name} 可见性`} size="small" value={point.visibility} disabled={readonly||busy||drawing||!point.visibility||!keypoints.includes(point.name)}
              options={[{value:0,label:'未标注',disabled:true},{value:2,label:'可见'},{value:1,label:'遮挡'}]}
              onChange={value => { if (value) editPoint(point.name, value); }} />
            <Button size="small" danger disabled={readonly||busy||drawing} onClick={() => editPoint(point.name)}>删除点</Button>
          </Space>)}
          <Button danger disabled={readonly} onClick={removeBox}>删除选中框</Button>
        </Space>}
        <h3>标注历史</h3>
        <Select disabled={busy || drawing} aria-label="标注历史版本" style={{ width: '100%' }} value={viewed?.id}
          onChange={id => {
            const target = history.find(a => a.id === id);
            if (!dirty) accept(target);
            else modal.confirm({
              title: '放弃未保存修改？',
              content: '放弃当前未保存修改并查看历史版本吗？',
              okText: '查看历史',
              okButtonProps: { danger: true },
              cancelText: '取消',
              onOk: () => accept(target),
            });
          }}
          options={history.map(a => ({ value: a.id, label: `v${a.version} · ${{pending:'待审核',approved:'已通过',rejected:'已驳回'}[annotationReviewStatus(a,'detection')]}${a.is_latest ? ' · 最新' : ''}` }))} />
        {historical && <Button disabled={loading} onClick={() => accept(latest)}>返回最新版本</Button>}
        <h3>操作记录</h3>
        {auditError && <Button size="small" onClick={() => setNavigationReload(value=>value+1)}>重试读取操作记录</Button>}
        <div style={{ maxHeight: 180, overflow: 'auto', fontSize: 12, overflowWrap: 'anywhere' }}>
          {!events && !auditError && <span className="workspace-help">正在读取操作记录…</span>}
          {events?.map(e => <p key={e.id}>
            {eventTitle(e)} · <strong>{e.username || `用户${e.user_id}`}</strong>
            {e.username && `（ID ${e.user_id}）`} · v{e.detail.version || '-'}
            {e.detail.comment && ` · ${e.detail.comment}`}<br />
            {new Date(e.created_at).toLocaleString()}
          </p>)}
        </div>
      </div>
    </div>
    <Modal title="设置标注类别" open={labelsOpen} okText={projectMerge?'合并项目类别':yoloBatch===undefined?'保存类别':mergingYolo?'合并所选批次':'应用到所选批次'} cancelText="取消" confirmLoading={labelsSaving}
      okButtonProps={{disabled:batchesLoading||(!submittedLabels.length&&(!!projectMerge||yoloBatch!==undefined||!pointDefinitionsChanged))||submittedLabels.length>100||submittedLabels.some(value=>value.length>100)||keypointInput.some(name=>name.length>100)}}
      cancelButtonProps={{disabled:labelsSaving}} closable={!labelsSaving} keyboard={!labelsSaving} mask={{closable:!labelsSaving}}
      onCancel={()=>{if(!labelsSaving)setLabelsOpen(false);}} onOk={()=>void saveLabels()}>
      {(batchesLoading||yoloBatches.length>0||labels.length>=2)&&<Space orientation="vertical" style={{width:'100%',marginTop:12}}>
        <Select aria-label="类别设置范围" style={{width:'100%'}} value={projectMerge?'merge':yoloBatch===undefined?'none':yoloBatch??'legacy'}
          loading={batchesLoading} disabled={batchesLoading||labelsSaving}
          onChange={value=>{
            setProjectMerge(value==='merge'?{}:undefined);
            setYoloBatch(value==='none'||value==='merge'?undefined:value==='legacy'?null:value);
            setYoloNames({});setMergedYoloName(null);
          }}
          options={[{value:'none',label:'仅添加项目类别'},...(labels.length>=2?[{value:'merge',label:'合并已有项目类别'}]:[]),...yoloBatches.map(batch=>({value:batch.batch_id??'legacy',
            label:`${batch.batch_id?`${new Date(batch.latest_at).toLocaleString()} · ${batch.batch_id.slice(0,8)}`:'旧版上传（无批次号）'} · ${batch.classes.length} 个待设置类别`}))]}/>
      </Space>}
      {projectMerge?<Space orientation="vertical" style={{width:'100%',marginTop:12}}>
        <Select aria-label="要并入的类别" placeholder="选择要并入的类别" style={{width:'100%'}} disabled={labelsSaving}
          value={projectMerge.source} options={labels.map(name=>({value:name,label:name}))}
          onChange={source=>setProjectMerge({source,target:source===projectMerge.target?undefined:projectMerge.target})}/>
        <Select aria-label="要保留的类别" placeholder="选择要保留的类别" style={{width:'100%'}} disabled={labelsSaving||!projectMerge.source}
          value={projectMerge.target} options={labels.filter(name=>name!==projectMerge.source).map(name=>({value:name,label:name}))}
          onChange={target=>setProjectMerge({...projectMerge,target})}/>
        <Alert type="info" title="合并适用于整个项目。受影响的标注会生成待审核版本，重新导出的 YOLO 标签使用合并后的编号。"/>
      </Space>:selectedBatch?<Space orientation="vertical" style={{width:'100%',marginTop:12}}>
        <span>本批次有 {selectedBatch.classes.length} 个待设置类别，涉及 {selectedBatch.images.toLocaleString()} 张图片。{mergingYolo?'重新导出的 YOLO 标签会使用同一个编号。':'可只填写已确认的编号。'}</span>
        {canMergeYolo&&<Checkbox checked={mergingYolo} disabled={labelsSaving}
          onChange={event=>setMergedYoloName(event.target.checked?'':null)}>合并这两个编号为同一类别</Checkbox>}
        {mergingYolo?<div>
          <Space wrap>{selectedBatch.classes.map(({id,boxes:count})=><Tag key={id}>YOLO {id} · {count.toLocaleString()} 个框</Tag>)}</Space>
          <label htmlFor="merged-yolo-label" style={{display:'block',marginTop:8}}>合并后的类别名称</label>
          <Input id="merged-yolo-label" value={mergedYoloName??''} maxLength={100} disabled={labelsSaving}
            placeholder="输入已有或新的类别名称" onChange={event=>setMergedYoloName(event.target.value)}/>
        </div>:<div style={{maxHeight:320,overflowY:'auto'}}>
          {selectedBatch.classes.map(({id,boxes:count})=><div key={id} style={{marginBottom:8}}>
            <label htmlFor={`yolo-class-${id}`}>YOLO {id} · {count.toLocaleString()} 个框</label>
            <Input id={`yolo-class-${id}`} value={yoloNames[id]??''} maxLength={100} disabled={labelsSaving}
              placeholder="输入类别名称" onChange={event=>setYoloNames(previous=>({...previous,[id]:event.target.value}))}/>
          </div>)}
        </div>}
      </Space>:<div style={{marginTop:12}}>
        {!!yoloBatches.length&&<Alert type="warning" showIcon style={{marginBottom:12}}
          title="仅添加项目类别不会更新已导入的 YOLO 框"
          description="请在上方选择对应的导入批次，按类别表填写各编号的名称，再应用到所选批次。"/>}
        <label htmlFor="new-project-labels">输入类别名称，多个类别用逗号或换行分隔。</label>
        <Input.TextArea id="new-project-labels" aria-label="标注类别" value={labelInput} disabled={labelsSaving}
          placeholder="例如：人、车（用逗号分隔）" autoSize={{minRows:2,maxRows:6}} onChange={event=>setLabelInput(event.target.value)}/>
      </div>}
      {!projectMerge && yoloBatch === undefined && <div style={{marginTop:12}}>
        <label htmlFor="project-keypoints">关键点定义（可选）</label>
        <Select id="project-keypoints" mode="tags" value={keypointInput} maxCount={50} style={{width:'100%'}}
          tokenSeparators={[',','，']} placeholder="输入名称后按回车，例如烟雾根部" disabled={labelsSaving}
          onChange={values=>setKeypointInput([...new Set(values.map(name=>name.trim()).filter(Boolean))])} />
      </div>}
      {labelsError&&<Alert type="error" showIcon title={labelsError}/>}
    </Modal>
    <Modal title="批量删除项目类别框" open={removalOpen} okText="确认删除" cancelText="取消" confirmLoading={removalPhase==='delete'}
      style={{top:24}} styles={{body:{maxHeight:'calc(100dvh - 180px)',overflowY:'auto'}}}
      okButtonProps={{danger:true,disabled:busy||!removalPreview?.affected_images}} cancelButtonProps={{disabled:busy}} closable={!busy} maskClosable={!busy} keyboard={!busy}
      onCancel={()=>{if(!busy)setRemovalOpen(false);}} onOk={()=>void applyRemoval()}>
      <Alert type="warning" showIcon title={`范围：${project?.project_name} · ${project?.label_schema?.annotation_scope==='crops'?'全部参与标注的裁剪图':'全部标注图片'}`} description="按类别名称精确删除最新已保存标注中的框，忽略工作台当前图片筛选。"/>
      <Space wrap style={{marginTop:16}}><Select aria-label="待删除框类别" value={removalLabel} options={labels.map(value=>({value,label:value}))} style={{minWidth:180}} disabled={busy}
        onChange={value=>{setRemovalLabel(value);setRemovalPreview(undefined);setRemovalError('');}}/><Button disabled={busy||!removalLabel} loading={removalPhase==='preview'} onClick={()=>void previewRemoval()}>预览影响</Button></Space>
      {removalPreview&&<><p>将从 <strong>{removalPreview.affected_images}</strong> 张图片中删除 <strong>{removalPreview.removed_boxes}</strong> 个 <strong>{removalPreview.label}</strong> 框。</p>
        <p>其中 {removalPreview.empty_images} 张将变为空标注（负样本）；{removalPreview.reviewed_images} 张当前已通过审核。所有受影响图片会建立新版本并重新待审核，负样本须由人工审核。</p>
        {!removalPreview.affected_images&&<Alert type="info" title="当前项目没有此类别的框，无需删除"/>}</>}
      <p>图片、其他类别框、历史版本及冻结导出包保留；项目类别配置和图库原始导入标注不变。</p>
      {removalError&&<Alert type="error" showIcon title={removalError}/>}
    </Modal>
    <Modal title="标注快捷键" open={showShortcuts} onCancel={() => setShowShortcuts(false)} footer={null}
      styles={{body:{maxHeight:'65dvh',overflowY:'auto'}}}>
      <dl className="workspace-shortcuts">
        {[
          ['上一张 / 下一张', '← / → 或 A / D'],
          ['保存标注', 'Ctrl / ⌘ + S'],
          ['保存、审核通过并切到下一张', 'R'],
          ['直接驳回，有修改时先保存再驳回新版本', 'X'],
          ['清空框并标记负样本', 'N'],
          ['撤销', 'Ctrl / ⌘ + Z'],
          ['重做', 'Ctrl / ⌘ + Shift + Z 或 Ctrl + Y'],
          ['绘制 / 选择 / 标注关键点', 'B / V / K'],
          ['设置框类别', '1–9'],
          ['删除选中框', 'Delete / Backspace'],
          ['在画布上切换选中框', 'Tab / Shift + Tab'],
          ['取消拖动或选择', 'Esc'],
          ['缩放', '滚轮'],
          ['平移', 'Ctrl 或空格 + 拖动'],
          ['在已有框上画框', 'Shift + 拖动'],
          ['切换重叠框（默认选小框）', 'Alt + 点击'],
        ].map(([action, keys]) => <div key={action}><dt>{action}</dt><dd><kbd>{keys}</kbd></dd></div>)}
      </dl>
      <p className="workspace-help">切图前自动保存，保存失败时留在当前图片。审核负样本时，请确认整张图片都没有项目目标。</p>
      <p className="workspace-help">本地撤销保留最近 100 步；保存、重新加载、查看历史或切图会重置撤销记录。</p>
    </Modal>
  </Card>;
}
