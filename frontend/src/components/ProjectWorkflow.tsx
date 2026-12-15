import {preloadRoute} from '../routePreload';
import { Link, useSearchParams } from 'react-router-dom';
import { datasetScope, type Project } from '../api/projects';
import { useCurrentUser } from './currentUser';

export default function ProjectWorkflow({project,active}:{project:Project;active:'images'|'prepare'|'annotate'|'review'|'deliver'|'test'|'settings'}) {
  const base=`/projects/${project.id}`;
  const admin=useCurrentUser()?.role==='admin';
  const [params]=useSearchParams();
  const scope=new URLSearchParams();
  const {work_job_id,image_kind}=datasetScope(params);
  if(work_job_id)scope.set('work_job_id',work_job_id);
  if(image_kind!=='all')scope.set('image_kind',image_kind);
  const annotation=`/annotations?project_id=${project.id}${scope.size?'&'+scope:''}`;
  const stages=[
    {key:'images',label:'接入数据',to:`${base}/images`},
    {key:'prepare',label:'批量处理',to:`${base}/prepare`},
    {key:'review',label:'标注与审核',to:annotation},
    {key:'deliver',label:'导出与训练',to:`${base}/deliver${scope.size?'?'+scope:''}`},
    {key:'test',label:'测试与评估',to:`${base}/test`},
  ].filter(item=>admin||item.key==='review');
  return <section className="project-workflow" aria-label="项目工作流程">
    <div className="project-workflow-heading"><strong>{project.project_name}</strong>
      <div className="project-workflow-links">{admin&&<Link to={`${base}/settings`} aria-current={active==='settings'?'page':undefined}>项目设置</Link>}
        <Link to={admin?'/projects':'/annotations'}>{admin?'全部项目':'标注项目'}</Link></div>
    </div>
    <nav aria-label="项目导航">
      {stages.map(item=><Link key={item.key} to={item.to} onMouseEnter={()=>preloadRoute(item.to)} onFocus={()=>preloadRoute(item.to)} aria-current={(active==='annotate'?'review':active)===item.key?'page':undefined}>
        {item.label}
      </Link>)}
    </nav>
  </section>;
}
