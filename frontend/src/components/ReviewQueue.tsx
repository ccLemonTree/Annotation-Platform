import UndoReview from './UndoReview';
import { createContext, useContext, useEffect, useRef, useState, type ReactNode } from 'react';
import { Alert, Button, Space, Spin, Tag, Typography } from 'antd';
import { Link, useNavigate, useSearchParams } from 'react-router-dom';
import apiClient, { API_BASE_URL } from '../api/client';

import { annotationAccessError, type Annotation, type NextClaim, type Reservation } from '../api/annotations';
import { datasetScope } from '../api/projects';
import { preloadWorkspaceAsset, queueSearch } from '../api/assets';

const url = '/api/annotations/review-claims';
type Progress = { remaining: number; claimed: number; reviewers: { username: string; count: number }[] };
const Session = createContext<{
  token?:string; verifiedJobId?:string; paused?:boolean; history?:Annotation[];
  nextQueue?:Record<string,unknown>; next?:(claim?:NextClaim)=>void;
}>({});
export const useReviewQueue = () => useContext(Session);

export function ReviewProgress({projectId}: {projectId: string}) {
  const [params]=useSearchParams();
  const {work_job_id,image_kind}=datasetScope(params);
  const scoped=!!work_job_id||image_kind!=='all';
  const [progress,setProgress] = useState<Progress>();
  useEffect(() => {
    let active = true;
    let timer: number;
    const refresh = async () => {
      try {
        const result = await apiClient.get<Progress>(url + '/progress', { params: { project_id: projectId,work_job_id,image_kind }, skipErrorToast:true });
        if (active) setProgress(result.data);
      } catch {
        if (active) setProgress(undefined);
      } finally {
        if (active) timer = window.setTimeout(refresh, 15000);
      }
    };
    timer = window.setTimeout(refresh, 250);
    return () => { active=false; clearTimeout(timer); };
  }, [projectId,work_job_id,image_kind]);
  return progress ? <Space wrap size="small" aria-label="项目协同审核进度">
    <Typography.Text strong>{scoped?'范围待审':'项目待审'} {progress.remaining}</Typography.Text>
    <Typography.Text type="secondary">已领取 {progress.claimed}</Typography.Text>
    {progress.reviewers.map(row => <Tag key={row.username}>{row.username} 已审 {row.count}</Tag>)}
  </Space> : null;
}

function release(claim: Reservation) {
  const auth=localStorage.getItem('token');
  if (!auth) return;
  void fetch(API_BASE_URL + url + '/release', { method:'POST', keepalive:true,
    headers:{ 'Content-Type':'application/json', Authorization:'Bearer ' + auth },
    body: JSON.stringify({asset_id:claim.asset_id,token:claim.token}) }).catch(() => {});
}

function filters(search: string) {
  const params=new URLSearchParams(search);
  const scope: Record<string,unknown> = {...queueSearch(params),ai_pending:params.get('ai_pending')==='1',crop_label:params.getAll('crop_label')};
  for (const key of ['image_kind','collection_id','work_job_id','label','annotation_filter','keypoint_status','attribute_key',
    'attribute_value','attribute_state']) {
    const value=params.get(key);
    if (value) scope[key]=value;
  }
  return scope;
}


export default function ReviewQueue({assetId,projectId,ready,children}: {assetId:string;projectId:string;ready:boolean;children:ReactNode}) {
  const [params]=useSearchParams();
  const search=params.toString();
  const navigate=useNavigate();
  const current=useRef<Reservation | null>(null);
  const handoff=useRef<NextClaim|undefined>(undefined);
  const [claim,setClaim]=useState<Reservation | null>(null);
  const [message,setMessage]=useState<{title:string;type:'success'|'info'|'warning'}>();
  const [paused,setPaused]=useState(false);
  const reclaim=useRef(false);
  const submitted=useRef<string|undefined>(undefined);
  const [reload,setReload]=useState(0);
  const back=new URLSearchParams(search);
  back.delete('from');
  back.delete('review_target');
  back.set('project_id',projectId);
  const nextSearch=new URLSearchParams(search);
  nextSearch.delete('review_target');
  const automatic=nextSearch.toString();
  const target=params.get('review_target');

  useEffect(() => {
    const leave=() => {
      if (current.current) release(current.current);
      if (handoff.current?.asset_id) release(handoff.current);
      handoff.current=undefined;
      current.current=null;
    };
    const hide=() => { leave(); setPaused(true); };
    window.addEventListener('pagehide',hide);
    return () => { window.removeEventListener('pagehide',hide); leave(); };
  }, []);

  useEffect(() => {
    // The previous project's metadata can still be mounted while the destination loads.
    if (!ready || current.current?.asset_id===assetId) return;
    if (current.current) release(current.current);
    current.current=null;
    let active=true;
    const acquire=async () => {
      setMessage(undefined);
      const exact=reclaim.current || (target===assetId && submitted.current!==assetId);
      try {
        // Consume a hand-off only after the previous editor (and dirty-draft blocker) has unmounted.
        const reserved=handoff.current;
        handoff.current=undefined;
        const data=reserved ?? (await apiClient.post<NextClaim>(url+'/acquire',
          {...filters(search), project_id:projectId, preferred_id:assetId, exact, preview:true, latest_only:true}, {skipErrorToast:true})).data;
        if (!active) {
          if (data.asset_id) release(data);
          return;
        }
        if (!data.asset_id || (!reserved && exact && data.asset_id!==assetId)) {
          if (data.asset_id) release(data);
          if (reserved) setMessage({type:'success',title:'审核结果已提交，当前筛选暂无可领取的图片。'});
          else if (reclaim.current) setMessage({type:'warning',title:'该图片已被领取或已审核，请保留本地修改后返回列表。'});
          else if (exact) setMessage({type:'warning',title:'所选图片已被领取、已审核或不符合当前筛选。未打开其他图片。'});
          else setMessage({type:'info',title:'当前筛选暂无可领取的图片，可返回列表调整筛选或稍后重新领取。'});
          return;
        }
        current.current=data;
        submitted.current=undefined;
        setClaim(data);
        reclaim.current=false;
        setPaused(false);
        if (data.asset_id!==assetId) void navigate('/annotate/'+data.asset_id+'?'+automatic,{replace:true});
      } catch (cause) {
        if (active) setMessage({type:'warning',title:annotationAccessError(cause) ?? '领取失败，请重试或返回待审核列表。'});
      }
    };
    if (handoff.current) { void acquire(); return; }
    const timer=window.setTimeout(acquire,0);
    return () => { active=false; clearTimeout(timer); };
  },[assetId,projectId,ready,search,navigate,reload,automatic,target]);

  useEffect(() => {
    if (!claim || paused || claim.asset_id!==assetId) return;
    let lastActivity=Date.now();
    let lastRenewal=lastActivity;
    let renewing=false;
    const touch=() => {
      if (Date.now()-lastActivity>=300000) pause();
      else lastActivity=Date.now();
    };
    const events=['pointerdown','keydown','wheel','touchstart','scroll'];
    events.forEach(event=>window.addEventListener(event,touch,{passive:true}));
    const pause=() => {
      if (current.current!==claim) return;
      current.current=null;
      release(claim);
      setPaused(true);
    };
    const timer=window.setInterval(async () => {
      if (current.current!==claim || renewing) return;
      if (Date.now()-lastActivity>=300000) { pause(); return; }
      if (Date.now()-lastRenewal<60000 || lastActivity<=lastRenewal) return;
      renewing=true;
      try {
        await apiClient.post(url+'/renew',{asset_id:claim.asset_id,token:claim.token},{skipErrorToast:true});
        lastRenewal=Date.now();
      } catch { pause(); }
      finally { renewing=false; }
    },5000);
    return () => { clearInterval(timer); events.forEach(event=>window.removeEventListener(event,touch)); };
  },[assetId,claim,paused]);

  useEffect(()=>{
    const id=claim?.preview_id;
    if(!id||paused)return;
    preloadWorkspaceAsset(id);
  },[claim,paused]);

  const next=(reserved?:NextClaim) => {
    if(current.current!==claim){
      if(reserved?.asset_id)release(reserved);
      return;
    }
    handoff.current=reserved;
    submitted.current=assetId;
    current.current=null;
    setClaim(null);
    setReload(n=>n+1);
  };
  return <>
    <Space wrap style={{marginBottom:8}}>
      <Tag color="blue">协同审核</Tag>
      <ReviewProgress projectId={projectId} key={paused ? 'paused' : message ? 'stopped' : 'active'}/>
      <Typography.Text type="secondary">空闲 5 分钟自动释放</Typography.Text>
      {message&&!claim&&<UndoReview key={projectId} projectId={projectId} onDone={()=>setReload(n=>n+1)} />}
      <Link to={'/annotations?'+back}>返回待审核列表</Link>
    </Space>
    {(paused || message) && <Alert type={message?.type||'warning'} showIcon title={message?.title || '审核占用已失效，重新领取后可继续。'}
      action={<Space wrap>
        <Button size="small" onClick={()=>{reclaim.current=paused;setReload(n=>n+1);}}>重新领取</Button>
        {!paused && target===assetId && !claim && message?.type==='warning' &&
          <Button size="small" onClick={()=>void navigate({search:automatic},{replace:true})}>领取其他图片</Button>}
      </Space>} />}
    {claim?.asset_id===assetId
      ? <Session.Provider value={{token:claim.token,paused,next,history:claim.history,verifiedJobId:claim.verified_job_id,
        nextQueue:{...filters(search),project_id:projectId,preferred_id:claim.preview_id??undefined,preview:true,latest_only:true}}}>{children}</Session.Provider>
      : !message && <Spin tip="正在领取待审核图片"><div style={{minHeight:120}}/></Spin>}
  </>;
}
