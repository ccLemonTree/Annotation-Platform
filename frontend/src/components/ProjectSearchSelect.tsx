import { useEffect, useEffectEvent, useState } from 'react';
import { Select, Spin } from 'antd';
import type { SelectProps } from 'antd';
import { getProject, getProjects, type Project } from '../api/projects';

export default function ProjectSearchSelect({value,locked,taskType,excludeId,onChange,onProject,...props}:
  Omit<SelectProps<string>,'onChange'> & {locked?:Project;taskType?:Project['task_type'];excludeId?:string;
    onChange?:(id:string)=>void;onProject?:(project?:Project)=>void}){
  const [query,setQuery]=useState('');
  const [page,setPage]=useState(1);
  const [open,setOpen]=useState(false);
  const [rows,setRows]=useState<Project[]>([]);
  const [selected,setSelected]=useState<Project>();
  const [more,setMore]=useState(false);
  const [loading,setLoading]=useState(false);
  const [failed,setFailed]=useState(false);
  const resolveProject=useEffectEvent((project:Project)=>onProject?.(project));
  useEffect(()=>{
    if(locked||!value||selected?.id===value)return;
    let active=true;
    getProject(value).then(p=>{
      if(!active)return;
      if(taskType&&p.task_type!==taskType){setFailed(true);return;}
      setFailed(false);setSelected(p);resolveProject(p);
    })
      .catch(()=>{if(active)setFailed(true);});
    return ()=>{active=false;};
  },[locked,value,selected?.id,taskType]);
  useEffect(()=>{
    if(!open||locked)return;
    const c=new AbortController();
    setLoading(true);setFailed(false);
    const timer=setTimeout(()=>{
      getProjects({page,page_size:30,task_type:taskType,q:query||undefined},c.signal).then(result=>{
        if(c.signal.aborted)return;
        setRows(prev=>page===1?result.items:[...prev,...result.items]);
        setMore(result.items.length>0&&page*30<result.total);
      }).catch(()=>{if(!c.signal.aborted)setFailed(true);})
        .finally(()=>{if(!c.signal.aborted)setLoading(false);});
    },query&&page===1?300:0);
    return ()=>{clearTimeout(timer);c.abort();};
  },[open,locked,page,query,taskType]);
  const choices=locked?[locked]:rows.filter(p=>p.id!==excludeId&&(!taskType||taskType===p.task_type));
  const pinned=locked||(selected?.id===value?selected:undefined);
  return <Select<string> {...props} value={value} disabled={!!locked||props.disabled}
    loading={loading} status={failed?'error':undefined}
    notFoundContent={failed?'读取失败，请重新打开':loading?<Spin size="small"/>:'没有匹配的项目'}
    labelRender={item=>pinned?.project_name||item.label||item.value}
    showSearch={{filterOption:false,onSearch:text=>{if(text.trim()===query)return;setRows([]);setMore(false);setPage(1);setQuery(text.trim());}}}
    onOpenChange={next=>{setOpen(next);if(!next){setQuery('');setPage(1);setLoading(false);setRows([]);setMore(false);}}}
    onPopupScroll={e=>{const el=e.currentTarget;if(more&&!loading&&el.scrollHeight-el.scrollTop-el.clientHeight<48)setPage(n=>n+1);}}
    options={choices.map(p=>({label:p.project_name,value:p.id}))}
    onChange={id=>{const p=choices.find(row=>row.id===id);setSelected(p);onChange?.(id);onProject?.(p);}}/>;
}
