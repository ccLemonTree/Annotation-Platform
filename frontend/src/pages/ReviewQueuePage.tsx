import {useEffect,useState} from 'react';
import {Link,useSearchParams} from 'react-router-dom';
import ProjectSearchSelect from '../components/ProjectSearchSelect';
import {Alert,Space} from 'antd';
import {getProject,type Project} from '../api/projects';
import ProjectWorkflow from '../components/ProjectWorkflow';
import AutomationReviewQueue from '../components/automation/AutomationReviewQueue';

export default function ReviewQueuePage(){
  const [params,setParams]=useSearchParams(),[selected,setSelected]=useState<Project>(),[error,setError]=useState('');
  const projectId=params.get('project_id')||undefined;
  useEffect(()=>{
    setError('');
    if(!projectId)return;
    let active=true;
    getProject(projectId).then(p=>{if(active)setSelected(p);}).catch(()=>{if(active)setError('项目读取失败，请刷新重试');});
    return ()=>{active=false;};
  },[projectId]);
  const project=selected?.id===projectId?selected:undefined;
  return <Space orientation="vertical" size="middle" style={{width:'100%',minWidth:0}}>
    {project&&<ProjectWorkflow project={project} active="review"/>}
    {error&&<Alert type="error" title={error}/>}
    <Space wrap><ProjectSearchSelect taskType="detection" aria-label="待审队列项目" prefix="项目" placeholder="全部项目" allowClear style={{width:240,maxWidth:'100%'}} value={projectId} onChange={id=>{const next=new URLSearchParams(params);if(id)next.set('project_id',id);else next.delete('project_id');setParams(next);}}/>
      {projectId&&<Link to={`/annotations?project_id=${projectId}`}>查看项目普通审核</Link>}
      <Link to={`/automation${projectId?`?project_id=${projectId}`:''}`}>预标注与AI审核任务</Link>
    </Space>
    <AutomationReviewQueue key={projectId||'all'} projectId={projectId}/>
  </Space>;
}
