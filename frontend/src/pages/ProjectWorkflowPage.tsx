import { lazy, Suspense, useEffect, useState } from 'react';
import { Link, useParams, useSearchParams } from 'react-router-dom';
import { Alert, Button, Card, Space, Spin } from 'antd';
import { getCachedProject, getProject, datasetScope, type Project } from '../api/projects';
import ProjectWorkflow from '../components/ProjectWorkflow';
import ProjectExport from '../components/ProjectExport';
import DatasetScopeBar from '../components/DatasetScopeBar';
import ImageAnnotationExport from '../components/ImageAnnotationExport';
import FrozenDatasetList from '../components/FrozenDatasetList';
import type { AttributeSchema } from '../api/objectAttributes';
const TrainingPage = lazy(() => import('./TrainingPage'));
const ModelPreviewPage = lazy(() => import('./ModelPreviewPage'));
const SmartEyePage = lazy(() => import('./SmartEyePage'));
const AutomationPage = lazy(() => import('./AutomationPage'));
const AutomationReviewQueue = lazy(() => import('../components/automation/AutomationReviewQueue'));

export default function ProjectWorkflowPage({stage}:{stage:'deliver'|'test'|'capture'|'automation'|'review'}) {
  const {projectId}=useParams();
  const [params]=useSearchParams();
  const scope=datasetScope(params);
  const scopeKey=JSON.stringify([projectId,scope]);
  const [result,setResult]=useState<{id:string;project?:Project;failed?:boolean} | undefined>(()=>{
    const project=projectId?getCachedProject(projectId):undefined;
    return project?{id:project.id,project}:undefined;
  }),[revision,setRevision]=useState(0);
  const [snapshotRevision,setSnapshotRevision]=useState(0);
  const [downloads,setDownloads]=useState<string[]>([]);
  const snapshotsChanged=()=>setSnapshotRevision(n=>n+1);
  const freezeQueued=(downloadJobId?:string)=>{
    if(downloadJobId)setDownloads(ids=>ids.includes(downloadJobId)?ids:[...ids,downloadJobId]);
    snapshotsChanged();
  };
  useEffect(()=>{let active=true;
    getProject(projectId!).then(project=>{if(active)setResult({id:projectId!,project});}).catch(()=>{if(active)setResult({id:projectId!,failed:true});});
    return()=>{active=false;};
  },[projectId,revision]);
  if(result&&result.id===projectId&&result.failed)return <Alert type="error" title="读取项目失败，请重试或返回项目列表" action={<Space><Button onClick={()=>{setResult(undefined);setRevision(n=>n+1);}}>重试</Button><Link to="/projects">全部项目</Link></Space>}/>;
  const project=result&&result.id===projectId?result.project:undefined;
  if(!project||project.id!==projectId)return <Spin/>;
  if(stage==='test')return <>
    <ProjectWorkflow project={project} active="test"/>
    {project.task_type==='classification'&&<Alert type="info" showIcon title="图片分类项目仅提供向量检索测试"
      description="这里使用单独上传或采集的测试图片，无法计算分类准确率。"
      action={<Link to={`/projects/${project.id}/deliver`}>返回导出与训练</Link>} style={{marginBottom:16}}/>}
    <Suspense fallback={<div role="status"><Spin /> 正在加载测试与评估…</div>}><ModelPreviewPage key={project.id} embeddedProject={project}/></Suspense>
  </>;
  return <>
    <ProjectWorkflow project={project} active={stage==='capture'?'images':stage==='deliver'?'deliver':stage==='review'?'review':'prepare'}/>
    <Suspense fallback={<div role="status"><Spin /> 正在加载项目内容…</div>}>{stage==='capture'?<SmartEyePage embeddedProject={project}/>:stage==='automation'?<AutomationPage embeddedProject={project}/>:stage==='review'?<AutomationReviewQueue projectId={project.id}/>:<Space orientation="vertical" size="middle" style={{width:'100%'}}>
      <Card title="导出与冻结数据" id="freeze-data"><p className="workspace-help">先确认图片范围和标注版本，再冻结数据。移出人工队列的图片仍按原有导出规则参与冻结。</p>
        <DatasetScopeBar forExport key={project.id} project={project} refresh={snapshotRevision}/>
        <Space wrap>{project.task_type==='detection'?<ProjectExport key={scopeKey} projectId={project.id} scope={scope} hasKeypoints={!!project.label_schema?.keypoints?.length} onFrozen={freezeQueued}/>:
          project.task_type!=='segmentation'&&<ImageAnnotationExport key={scopeKey} projectId={project.id} taskType={project.task_type} scope={scope}
            onFrozen={snapshotsChanged} classificationMode={project.label_schema?.classification_mode}
            attributeSchema={project.task_type==='classification'?undefined:project.label_schema?.object_attributes as AttributeSchema|undefined}/>}</Space></Card>
      <FrozenDatasetList key={`snapshots-${project.id}`} projectId={project.id} revision={snapshotRevision} onDeleted={snapshotsChanged}
        downloads={downloads} onDownloadHandled={id=>setDownloads(ids=>ids.filter(jobId=>jobId!==id))}/>
      <TrainingPage key={project.id} embeddedProject={project}/>
      <Card title="检查数据与模型"><Space wrap>
        {['detection','caption','vector'].includes(project.task_type)&&<Link to={`/projects/${project.id}/test?view=validation`}>模型测试与评估</Link>}
        <Link to={`/annotations?project_id=${project.id}${params.size?'&'+params:''}`}>返回审核</Link></Space></Card>
    </Space>}</Suspense>
  </>;
}
