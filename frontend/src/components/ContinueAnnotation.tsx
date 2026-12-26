import { useEffect, useRef, useState } from 'react';
import { Link,useNavigate } from 'react-router-dom';
import { Button, message } from 'antd';
import { isAxiosError } from 'axios';
import { assetImageKind, queueSearch, readKeypointStatus, defaultAnnotationImageKind, firstAnnotationImage, getAsset, getAssetNeighbors, preloadWorkspaceAsset, readAssetImageKind } from '../api/assets';
import { routeLoaders } from '../routePreload';
import { readAnnotationProgress, clearAnnotationProgress } from './annotationProgress';
import type { TaskType } from '../api/projects';
import { useCurrentUser } from './currentUser';

export default function ContinueAnnotation({ projectId, taskType, reviewSearch = '' }: { projectId: string; taskType?: TaskType; reviewSearch?: string }) {
  const navigate = useNavigate();
  const admin=useCurrentUser()?.role==='admin';
  const [notice, context] = message.useMessage();
  const [busy, setBusy] = useState(false);
  const request = useRef<AbortController | null>(null);
  useEffect(() => () => request.current?.abort(), [projectId,taskType,reviewSearch]);
  const progress = readAnnotationProgress(projectId);
  if(taskType==='vector')return <Button aria-label={progress?'继续标注':'开始标注'} onClick={()=>navigate(`/annotate/project/${projectId}`)}>{progress?'继续标注':'开始标注'}</Button>;
  const resume = async () => {
    request.current?.abort();
    request.current = new AbortController();
    const {signal} = request.current;
    // The browser URL can change before React commits the next screen.
    const startUrl = window.location.href;
    const token = localStorage.getItem('token');
    const stale = () => signal.aborted || window.location.href !== startUrl || localStorage.getItem('token') !== token;
    void routeLoaders.AnnotationWorkspace().catch(() => {});
    setBusy(true);
    try {
      const search=new URLSearchParams(reviewSearch);
      const mode=taskType==='detection'?'detection':'image';
      search.set('kind',mode);
      const workJobId=search.get('work_job_id')||undefined;
      const explicit=search.has('image_kind');
      const preferred=explicit?readAssetImageKind(search.get('image_kind')):defaultAnnotationImageKind(mode);
      let asset;
      if(progress&&!search.has('annotation_filter')&&!search.has('attribute_key')){
        const previous=await getAsset(progress.assetId,true,signal).catch(error=>{
          if(isAxiosError(error)&&error.response?.status===404)return undefined;
          throw error;
        });
        if(stale())return;
        if(previous?.project_id===projectId){
          const status=search.get('review_status');
          const neighbors=await getAssetNeighbors(previous.id,search.get('label')||undefined,
            status==='pending'||status==='approved'||status==='rejected'?status:undefined,search.get('collection_id')||undefined,
            {...queueSearch(search),work_job_id:workJobId,image_kind:explicit?preferred:'all',annotation_kind:mode,
              ai_pending:search.get('ai_pending')==='1'||undefined,crop_label:search.getAll('crop_label'),
              keypoint_status:readKeypointStatus(search.get('keypoint_status')),quick:true},signal)
            .catch(error=>{
              if(isAxiosError(error)&&[404,409].includes(error.response?.status||0))return undefined;
              throw error;
            });
          if(neighbors&&neighbors.matched!==false)asset=previous;
        }else clearAnnotationProgress(projectId);
      }
      if(!asset||preferred!=='all'&&assetImageKind(asset)!==preferred){
        const first=await firstAnnotationImage(projectId,search,preferred,signal);
        asset=first||(explicit?undefined:asset||await firstAnnotationImage(projectId,search,'all',signal));
      }
      if(stale())return;
      if(!asset){
        const filtered=workJobId||(explicit&&preferred!=='all')||['q','label','annotation_source','review_status','ai_pending','collection_id','crop_label',
          'attribute_key','annotation_filter','keypoint_status','scene','platform_name','device_name'].some(key=>search.has(key));
        if(filtered)notice.info('当前筛选条件下没有可标注的图片，请调整筛选条件。');
        else notice.info(admin?<span>当前标注范围内暂无图片，请添加图片或完成检测切图。<Link to={`/projects/${projectId}/prepare`}>前往批量处理 →</Link></span>:'当前标注范围内暂无图片，请联系管理员添加图片或完成检测切图。');
        return;
      }
      if(!explicit)search.set('image_kind',assetImageKind(asset));
      if (reviewSearch) search.set('from',search.get('stage')==='annotate'?'annotation':'review');
      preloadWorkspaceAsset(asset.id, asset);
      await navigate(`/annotate/${asset.id}${search.size ? `?${search}` : ''}`);
    } catch (error) {
      if(stale())return;
      if (isAxiosError(error) && error.response?.status === 404) {
        notice.warning('当前图片范围已失效，请刷新后重新选择');
      } else notice.error('继续位置读取失败，请重试');
    } finally { if(request.current?.signal===signal)setBusy(false); }
  };
  return <>{context}<Button aria-label={progress?'继续标注':'开始标注'} title={progress?`上次打开：${progress.name}`:undefined} disabled={busy} loading={busy} onClick={resume}>{progress?'继续标注':'开始标注'}</Button></>;
}
