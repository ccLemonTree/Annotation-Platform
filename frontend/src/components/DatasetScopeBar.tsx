import { useEffect, useState } from 'react';
import { Alert, Button, Col, Row, Select, Space, Spin, Statistic, Tag, Typography } from 'antd';
import { Link, useSearchParams } from 'react-router-dom';
import { datasetScope, getAnnotationScopes, getAnnotationStats, type AnnotationStats, type Project, type ScopeStep } from '../api/projects';
import { useCurrentUser } from './currentUser';

export default function DatasetScopeBar({project,refresh=0,forExport=false,jobName}: {project:Project; jobName?:string|null; forExport?:boolean; refresh?:number}) {
  const [params,setParams]=useSearchParams();
  const {work_job_id:job,image_kind:kind}=datasetScope(params);
  const admin=useCurrentUser()?.role==='admin';
  const crops=project.label_schema?.annotation_scope==='crops';
  const [steps,setSteps]=useState<ScopeStep[]>([]);
  const [failed,setFailed]=useState(false);
  const [retry,setRetry]=useState(0);
  const key=JSON.stringify([project.id,job,kind,crops,refresh,retry,forExport]);
  const [loaded,setLoaded]=useState<{key:string;stats?:AnnotationStats}>();
  const stats=loaded?.key===key?loaded.stats:undefined;
  useEffect(()=>{
    if(!admin)return;
    const controller=new AbortController();
    getAnnotationScopes(project.id,controller.signal).then(rows=>{
      if(!controller.signal.aborted){setSteps(rows);setFailed(false);}
    }).catch(()=>{if(!controller.signal.aborted)setFailed(true);});
    return ()=>controller.abort();
  },[project.id,admin,refresh,retry]);
  useEffect(()=>{
    const controller=new AbortController();
    getAnnotationStats(project.id,{work_job_id:job,image_kind:kind},controller.signal,forExport)
      .then(stats=>{if(!controller.signal.aborted)setLoaded({key,stats});})
      .catch(()=>{if(!controller.signal.aborted)setLoaded({key});});
    return ()=>controller.abort();
  },[key,job,kind,project.id,forExport]);
  const change=(id?:string,imageKind=kind)=>{
    const next=new URLSearchParams(params);
    if(id)next.set('work_job_id',id);else next.delete('work_job_id');
    if(imageKind==='all')next.delete('image_kind');else next.set('image_kind',imageKind);
    next.delete('page');
    setParams(next);
  };
  const options=steps.map(step=>({value:step.id,label:[
    step.name||'工作流',step.step==null?'':`第 ${step.step+1} 步`,
    step.title||step.operation,step.id.slice(0,8),
  ].filter(Boolean).join(' · ')}));
  if(job&&!steps.some(step=>step.id===job))options.unshift({value:job,label:(jobName||'工作流结果')+' · '+job.slice(0,8)});
  const vector=project.task_type==='vector';
  return <section aria-label="标注与冻结范围" style={{marginBottom:18}}>
    <Space wrap style={{marginBottom:14,maxWidth:'100%'}}>
      <Typography.Text strong>图片范围</Typography.Text>
      {job&&<Tag color="blue">工作流结果</Tag>}
      <Select aria-label="图片范围" value={job||''} showSearch optionFilterProp="label" style={{width:'min(370px, 68vw)'}}
        options={[{value:'',label:'全部项目图片'},...options]} onChange={id=>change(id)}/>
      <Select aria-label="范围图片类型" value={crops&&kind==='all'?'crops':kind} style={{width:158}}
        options={crops?[{value:'crops',label:'仅裁剪图'},...(kind==='originals'?[{value:'originals',label:'仅原图（范围外）',disabled:true}]:[])]
          :[{value:'all',label:'原图与裁剪图'},{value:'originals',label:'仅原图'},{value:'crops',label:'仅裁剪图'}]}
        onChange={value=>change(job,value)}/>
      {(job||kind!=='all')&&<Button type="link" onClick={()=>change(undefined,'all')}>切换到全部项目图片</Button>}
      {failed&&<Button type="link" onClick={()=>setRetry(n=>n+1)}>重新加载工作流步骤</Button>}
    </Space>
    {loaded?.key!==key?<Spin size="small"/>:!stats?
      <Alert type="warning" showIcon title="当前范围统计读取失败，请重试或检查工作流步骤"
        action={<Button size="small" onClick={()=>setRetry(n=>n+1)}>重试</Button>}/>:
      <Row gutter={[12,12]}>
        {[
          [forExport?'范围内图片':'可标注图片',stats.total_assets],[vector?'待描述 / 分类':'待标注',stats.total_assets-stats.annotated_count],
          [vector?'已描述 / 分类':'已标注',stats.annotated_count],['待审核',stats.pending_count],
          [vector?'描述 / 分类已通过':'已通过',stats.reviewed_count],['已驳回',stats.rejected_count],
        ].map(([title,value])=><Col xs={8} lg={4} key={title}><Statistic title={title} value={value??'—'} styles={{content:{fontSize:22}}}/></Col>)}
      </Row>}
    {admin&&stats?.unmapped_count&&stats.unmapped_asset_id?
      <Alert type="warning" showIcon style={{marginTop:12}}
        title={`有 ${stats.unmapped_count.toLocaleString('zh-CN')} 张图片的 YOLO 类别未映射，冻结时将跳过`}
        description={`含待审核且类别已映射 ${(stats.reviewed_count+stats.pending_count-stats.unmapped_count).toLocaleString('zh-CN')} 张，最终数量以划分预览为准。打开图片后点击「设置类别」处理对应批次，已冻结版本不变。`}
        action={<Space wrap><Link to={`/annotate/${stats.unmapped_asset_id}?kind=detection&from=review&project_id=${project.id}&image_kind=${kind}${job?'&work_job_id='+job:''}`}>查看图片并设置类别</Link>
          <Button size="small" onClick={()=>setRetry(n=>n+1)}>刷新统计</Button></Space>}/>:null}
    {!forExport&&stats?.total_assets===0&&!!stats.excluded_count&&
      <Alert type="info" showIcon title="当前范围内的图片均已移出标注队列"
        description={admin?'可在标注数据管理的「已排除」中预览并恢复。':'请联系管理员确认标注范围。'}/>}
    {crops&&!job&&kind!=='originals'&&project.total_assets>0&&stats?.total_assets===0&&!stats.excluded_count&&
      <Alert type="info" showIcon title={`项目已有 ${project.total_assets.toLocaleString('zh-CN')} 张图片，当前仅标注裁剪图`}
        description={admin?<span>先在<Link to={`/projects/${project.id}/prepare`}>批量处理</Link>中切图，或把标注范围改为「原图与裁剪图」。</span>:'请联系管理员生成裁剪图或调整项目标注范围。'}/>}
  </section>;
}
