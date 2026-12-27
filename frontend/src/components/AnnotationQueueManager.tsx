import { useEffect, useState } from 'react';
import { Alert, App, Button, Drawer, Input, Modal, Segmented, Select, Space, Table, Tag, Typography } from 'antd';
import { isAxiosError } from 'axios';
import apiClient from '../api/client';
import { getAnnotationScopes, type Project, type ScopeStep } from '../api/projects';
import { workflowTime } from '../utils/workflowTime';
import { getProjectAssetCollections } from '../api/assets';
import type { WorkflowInputFilter } from '../api/projectWork';
import WorkflowInputFields from './workflow/WorkflowInputFields';
import AssetImage from './AssetImage';

type Filter = {
  state:'active'|'excluded'|'all'; page:number; job_id?:string; outcome?:string;
  image_kind?:string; collection_id?:string; q?:string; batch_id?:string;
  input?:WorkflowInputFilter;
};
type Row={id:string;original_name:string;source_type:string;batch_id?:string;created_at?:string;reason?:string};
type Preview={total:number;allowed:number;manual:number;processing:number;claimed:number;other_hit:number;preview_token:string};

const names:Record<string,string>={
  all:'全部输入',output:'本步输出',hit:'命中（输入图片）',miss:'未命中（输入图片）',failed:'执行失败',waiting:'执行中或等待',
  cancelled:'已取消',skipped:'跳过或保留已有标注',accepted:'车牌识别正常',review:'疑似车牌',empty_text:'号码为空',
};
function errorText(e:unknown){
  const detail=isAxiosError(e)&&e.response?.data?.detail;
  return typeof detail==='string'?detail:'操作失败，请刷新并检查筛选条件';
}

export default function AnnotationQueueManager({project,jobId,excluded,onClose,onChange}:{
  project:Project;jobId?:string;excluded?:boolean;onClose:()=>void;onChange:()=>void;
}){
  const {message}=App.useApp();
  const base='/api/projects/'+project.id+'/annotation-queue/';
  const initial:Filter={state:excluded?'excluded':'active',page:1,job_id:jobId,outcome:jobId?'output':'all'};
  const [filters,setFilters]=useState(initial);
  const [steps,setSteps]=useState<ScopeStep[]>([]);
  const [groups,setGroups]=useState<{id:string;name:string}[]>([]);
  const [rows,setRows]=useState<Row[]>([]);
  const [total,setTotal]=useState(0);
  const [selected,setSelected]=useState<string[]>([]);
  const [loading,setLoading]=useState(true);
  const [error,setError]=useState('');
  const [optionsError,setOptionsError]=useState('');
  const [busy,setBusy]=useState(false);
  const [preview,setPreview]=useState<Preview>();
  const [reason,setReason]=useState('');
  const [search,setSearch]=useState('');
  const restoring=filters.state==='excluded';
  const action=restoring?'恢复标注':'移出队列';
  const change=(patch:Partial<Filter>)=>{
    setSelected([]);setPreview(undefined);setRows([]);setLoading(true);
    setFilters(old=>({...old,page:1,...patch}));
  };
  const step=steps.find(s=>s.id===filters.job_id);
  const op=step?.operation;
  const outcomes=['all','output',...(['detect','preannotate','filter','quality','img_filter','box_clean','plate_ocr','crop','img_transform','detect_attributes'].includes(op||'')?['hit','miss']:[]),
    ...(op==='plate_ocr'?['accepted','review','empty_text']:[]),'skipped','failed','waiting','cancelled'];
  useEffect(()=>{
    const controller=new AbortController();
    const failed=()=>{if(!controller.signal.aborted)setOptionsError('步骤或图片集读取失败，请重新打开');};
    getAnnotationScopes(project.id,controller.signal).then(setSteps).catch(failed);
    getProjectAssetCollections(project.id,true,controller.signal).then(setGroups).catch(failed);
    return ()=>controller.abort();
  },[project.id]);
  useEffect(()=>{
    const controller=new AbortController();
    const {input,...query}=filters;
    setError('');
    apiClient.post(base+'list',{...query,...input},{signal:controller.signal,skipErrorToast:true})
      .then(({data})=>{if(!controller.signal.aborted){setRows(data.items);setTotal(data.total);}})
      .catch(e=>{if(!controller.signal.aborted){setError(errorText(e));setTotal(0);}})
      .finally(()=>{if(!controller.signal.aborted)setLoading(false);});
    return ()=>controller.abort();
  },[base,filters]);
  const submit=async()=>{
    const {input,...query}=filters;
    setBusy(true);setError('');
    try{
      const {data}=await apiClient.post(base+(preview?'apply':'preview'),{
        ...query,...input,ids:selected.length?selected:undefined,reason,preview_token:preview?.preview_token,
      },{skipErrorToast:true,timeout:120000});
      if(!preview){setPreview(data);return;}
      message.success(action+'完成，涉及 '+data.affected+' 张图片');
      setReason('');change({});onChange();
    }catch(e){setError(errorText(e));setPreview(undefined);}
    finally{setBusy(false);}
  };
  return <Drawer title="标注数据管理" open size="min(1100px, 96vw)" onClose={onClose}
    closable={!busy} mask={{closable:!busy}} keyboard={!busy}>
    <Space orientation="vertical" size="middle" style={{width:'100%'}}>
      <Alert type="info" showIcon title="移出仅影响人工标注与审核队列。图片、已有标注、工作流和导出范围保持不变。"/>
      <Segmented<Filter['state']> disabled={busy} value={filters.state} onChange={state=>change({state,batch_id:undefined})}
        options={[{value:'active',label:'参与标注'},{value:'excluded',label:'已排除'},{value:'all',label:'全部项目图片'}]}/>
      <Space wrap>
        <Select aria-label="工作流与步骤" placeholder="全部工作流与步骤" allowClear showSearch optionFilterProp="label" disabled={busy}
          style={{width:'min(520px,75vw)'}} value={filters.job_id} onChange={job_id=>change({job_id,outcome:job_id?'output':'all'})}
          options={steps.map(s=>({value:s.id,label:[s.name,workflowTime(s.created_at),s.intermediate?'中间步骤':'最终步骤',
            '第 '+((s.step??0)+1)+' 步',s.title||s.operation,s.model_name,s.id.slice(0,8)].filter(Boolean).join(' · ')}))}/>
        {filters.job_id&&<Select aria-label="步骤结果" style={{width:202}} disabled={busy} value={filters.outcome}
          options={outcomes.map(value=>({value,label:op==='plate_ocr'&&value==='miss'?'未检测到车牌':names[value]}))}
          onChange={outcome=>change({outcome})}/>}
        <Select aria-label="管理图片类型" disabled={busy} value={filters.image_kind||'all'} style={{width:145}}
          options={[{value:'all',label:'全部类型'},{value:'originals',label:'原图'},{value:'crops',label:'裁剪图'}]}
          onChange={image_kind=>change({image_kind})}/>
        <Select aria-label="管理图片集" allowClear showSearch optionFilterProp="label" placeholder="全部图片集" style={{width:200}} disabled={busy}
          value={filters.collection_id} options={groups.map(g=>({value:g.id,label:g.name}))} onChange={collection_id=>change({collection_id})}/>
        <Input.Search aria-label="管理图片文件名" placeholder="文件名关键词" maxLength={255} allowClear disabled={busy}
          style={{width:230}} value={search} onChange={e=>setSearch(e.target.value)} onSearch={q=>change({q:q.trim()})}/>
        <Button disabled={busy} onClick={()=>{setSearch('');setReason('');change({job_id:undefined,outcome:'all',input:undefined,
          q:'',collection_id:undefined,image_kind:'all',batch_id:undefined});}}>重置筛选</Button>
      </Space>
      <WorkflowInputFields project={project} value={filters.input||{}} onChange={input=>change({input})} disabled={busy} showingModelPicker/>
      {filters.batch_id&&<Tag closable={!busy} onClose={()=>change({batch_id:undefined})}>排除批次 {filters.batch_id.slice(0,8)}</Tag>}
      {optionsError&&<Alert type="warning" title={optionsError}/>}
      {error&&<Alert type="error" title={error} action={<Button onClick={()=>change({})}>刷新</Button>}/>}
      <Space wrap>
        <Typography.Text strong>{loading?'查询中…':'匹配 '+total.toLocaleString('zh-CN')+' 张'}</Typography.Text>
        {filters.state!=='all'&&<>
          {!restoring&&<Input placeholder="排除原因（可选）" aria-label="排除原因" maxLength={200} value={reason} disabled={busy} onChange={e=>setReason(e.target.value)}/>}
          <Button type="primary" disabled={loading||!rows.length||!!error||!!optionsError||!!filters.job_id&&!step||search.trim()!==(filters.q||'')}
            onClick={()=>void submit()} loading={busy&&!preview}>预览{action} · {selected.length?'选中 '+selected.length+' 张':'全部匹配'}</Button>
        </>}
      </Space>
      <Table<Row> rowKey="id" size="small" dataSource={rows} loading={loading} scroll={{x:640}}
        rowSelection={filters.state==='all'?undefined:{selectedRowKeys:selected,onChange:keys=>setSelected(keys.map(String)),getCheckboxProps:()=>({disabled:busy})}}
        pagination={{current:filters.page,pageSize:24,total,showSizeChanger:false,disabled:busy,onChange:page=>change({page})}}
        columns={[
          {title:'预览',width:100,render:(_,r)=><AssetImage assetId={r.id} width={76} height={52} style={{objectFit:'contain'}}/>},
          {title:'文件名',dataIndex:'original_name',ellipsis:true},
          {title:'类型',width:95,render:(_,r)=>r.source_type==='model_crop'?'裁剪图':'原图'},
          {title:'排除记录',width:275,render:(_,r)=>r.batch_id?<Space wrap>
            <Tag>{r.reason}</Tag>{r.created_at&&workflowTime(r.created_at+'Z')}
            <Button size="small" disabled={busy} onClick={()=>{setSearch('');change({state:'excluded',batch_id:r.batch_id,
              input:undefined,job_id:undefined,outcome:'all',image_kind:'all',q:'',collection_id:undefined});}}>整批查看 · {r.batch_id.slice(0,8)}</Button>
          </Space>:'—'},
        ]}/>
    </Space>
    <Modal open={!!preview} title={'确认'+action} okText={action} cancelText="取消" onCancel={()=>setPreview(undefined)}
      okButtonProps={{disabled:!preview?.allowed}} confirmLoading={busy} onOk={()=>void submit()}>
      {preview&&<>
        <p>{selected.length?'已选图片':'全部筛选结果'}共 {preview.total} 张，本次{action} <strong>{preview.allowed}</strong> 张。</p>
        {!restoring&&<p>已保护人工或已审 {preview.manual} 张、审核领取 {preview.claimed} 张、处理中 {preview.processing} 张、其他步骤命中 {preview.other_hit} 张。</p>}
        <p>不删除图片和标注。恢复后仍按项目标注范围展示。</p>
      </>}
    </Modal>
  </Drawer>;
}
