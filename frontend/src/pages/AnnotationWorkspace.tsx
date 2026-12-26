import { useEffect,useState } from 'react';
import type {ReactNode} from 'react';
import { Link,useParams,useSearchParams } from 'react-router-dom';
import { Alert,Button,Space,Spin } from 'antd';
import { getWorkspaceAsset,type Asset } from '../api/assets';
import { getCachedProject,getProject,type Project } from '../api/projects';
import {historyError,readAnnotationHistory} from '../api/annotations';
import ReviewQueue from '../components/ReviewQueue';
import DetectionWorkspace from './DetectionWorkspace';
import type { DetectionTool } from '../components/detectionEditor';
import ImageAnnotationWorkspace from './ImageAnnotationWorkspace';
import ProjectWorkflow from '../components/ProjectWorkflow';
import { useCurrentUser } from '../components/currentUser';
import {getAttributeOptions,getCropLabels} from '../api/objectAttributes';
import AnnotationStage,{AnnotationFullscreenButton} from '../components/AnnotationStage';
import { preloadImageBlob } from '../utils/imageBlobCache';
import useAnnotationImageView from '../components/useAnnotationImageView';

export default function AnnotationWorkspace(){
  const [params]=useSearchParams();
  const admin=useCurrentUser()?.role==='admin';
  const [imageView,setImageView]=useAnnotationImageView(),[detectionView,setDetectionView]=useAnnotationImageView();
  const {assetId}=useParams();const [data,setData]=useState<{asset:Asset;project:Project;initialHistory?:ReturnType<typeof readAnnotationHistory>}>(),[error,setError]=useState<{id:string;message:string}>();
  const [options,setOptions]=useState<{projectId:string;values:Record<string,string[]>;error?:string}>(),[optionsReload,setOptionsReload]=useState(0);
  const [cropCategories,setCropCategories]=useState<{projectId:string;labels:string[]}>();
  const [reload,setReload]=useState(0);
  const projectId=data?.project.id,attributeSchema=JSON.stringify(data?.project.label_schema?.object_attributes);
  // ReviewQueue unmounts the editor while reserving the next image.
  const [detectionMode,setTool]=useState<DetectionTool | 'focus'>('draw');
  const [pointName,setPointName]=useState<string>();
  useEffect(()=>{setTool('draw');setPointName(undefined);},[projectId]);
  const taskType=data?.project.task_type;
  const mode=taskType==='detection'?'detection':'image';
  const cropLabels=cropCategories?.projectId===projectId?cropCategories?.labels||[]:[];
  useEffect(()=>{
    if(!projectId||taskType==='segmentation')return;
    let active=true;
    getCropLabels(projectId).then(labels=>{
      if(active)setCropCategories({projectId,labels:[...new Set(labels.map(label=>label.toLowerCase().replace(/^sam3_/,'')))].filter(Boolean).sort()});
    }).catch(()=>{if(active)setCropCategories({projectId,labels:[]});});
    return()=>{active=false;};
  },[projectId,taskType]);
  useEffect(()=>{
    if(!projectId||!attributeSchema||taskType==='detection'||taskType==='classification')return;
    let active=true;
    getAttributeOptions(projectId).then(values=>{if(active)setOptions({projectId,values});})
      .catch(()=>{if(active)setOptions({projectId,values:{},error:'候选值读取失败，仍可手动填写。请点击更新候选值重试。'});});
    return()=>{active=false;};
  },[projectId,taskType,attributeSchema,optionsReload]);
  const claiming=params.get('review_status')==='pending';
  useEffect(()=>{let active=true;
    if(!assetId)return;
    const controller=new AbortController();
    const initialHistory=claiming?undefined:readAnnotationHistory(assetId,controller.signal);
    // The editor handles errors once asset metadata is ready.
    void initialHistory?.catch(()=>{});
    preloadImageBlob(`/api/assets/${assetId}/content?preview=true`);
    getWorkspaceAsset(assetId).then(async asset=>({asset,initialHistory,project:getCachedProject(asset.project_id)??await getProject(asset.project_id)}))
      .then(result=>{if(active){setError(undefined);setData(result);}})
      .catch(cause=>{if(active)setError({id:assetId,message:historyError(cause,'图片或项目')});});
    return()=>{active=false;controller.abort();};
  },[assetId,claiming,reload]);
  let content:ReactNode;
  if(error&&error.id===assetId)content=<div className="annotation-stage-status"><Alert type="error" title={error.message} action={<Space wrap>
    <Button size="small" onClick={()=>{setData(undefined);setError(undefined);setReload(n=>n+1);}}>重新加载图片</Button>
    <Link to="/annotations">返回标注项目</Link></Space>}/><AnnotationFullscreenButton/></div>;
  else if(!data)content=<div className="annotation-stage-status"><Spin/><AnnotationFullscreenButton/></div>;
  else if(data.asset.id===assetId&&data.project.label_schema?.annotation_scope==='crops'&&data.asset.source_type!=='model_crop')content=<div className="annotation-stage-status"><Alert type="info" title="此项目仅标注裁剪图，原图不在标注队列中" action={<Link to={admin?`/projects/${data.project.id}/images`:'/annotations'}>{admin?'选择项目裁剪图':'返回标注项目'}</Link>}/><AnnotationFullscreenButton/></div>;
  else if(taskType==='segmentation')content=<Alert type="info" title="图像分割标注暂不支持"/>;
  else content=<><ProjectWorkflow project={data.project} active="annotate"/>
    {mode==='image'?<ImageAnnotationWorkspace {...data} routeAssetId={assetId} cropLabels={cropLabels} imageView={imageView} setImageView={setImageView} suggestions={options?.projectId===projectId?options?.values:{}} suggestionsError={options?.projectId===projectId?options?.error:undefined} onRefreshSuggestions={()=>setOptionsReload(v=>v+1)}/>:
      <DetectionWorkspace initial={data} cropLabels={cropLabels} imageView={detectionView} setImageView={setDetectionView}
        mode={detectionMode} setTool={setTool} pointName={pointName} setPointName={setPointName}/>}</>;
  if (data && assetId && params.get('review_status')==='pending' && taskType!=='segmentation' && error?.id!==assetId) {
    const ready=data.asset.id===assetId;
    content=<ReviewQueue assetId={assetId} projectId={data.project.id} ready={ready}>{ready?content:<Spin/>}</ReviewQueue>;
  }
  return <AnnotationStage>{content}</AnnotationStage>;
}
