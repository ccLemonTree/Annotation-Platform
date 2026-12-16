import { useState } from 'react';
import { Button, Checkbox, Input, Modal, Select, Space, Table, Typography } from 'antd';
import type { LabelMapping, ReusePreview } from '../api/images';
import { addProjectLabels } from '../api/projects';
import { useCurrentUser } from './currentUser';
import { detectionLabel } from './detectionEditor';

export default function ReuseLabelMapping({preview,sourceName,projectId,projectName,detection,total,onCancel,onConfirm}:{
  preview:ReusePreview;sourceName:string;projectId:string;projectName:string;detection:boolean;total:number;
  onCancel:()=>void;onConfirm:(mapping:LabelMapping,ids:string[],includeEmpty:boolean)=>void;
}){
  const admin=useCurrentUser()?.role==='admin';
  const [targets,setTargets]=useState(preview.target_labels);
  const [name,setName]=useState('');
  const [saving,setSaving]=useState(false);
  const [includeEmpty,setIncludeEmpty]=useState(false);
  const [mapping,setMapping]=useState<LabelMapping>(()=>Object.fromEntries(
    preview.labels.filter(row=>!row.batch&&targets.includes(row.label)).map(row=>[row.key,row.label])));
  const remaining=preview.labels.length-Object.keys(mapping).length;
  const ignored=preview.labels.filter(row=>mapping[row.key]===null).reduce((sum,row)=>sum+row.count,0);
  const selected=new Set<string>(includeEmpty?preview.empty_ids:[]);
  for(const row of preview.labels){
    if(Object.hasOwn(mapping,row.key)&&mapping[row.key])for(const id of row.image_ids)selected.add(id);
  }
  const display=(label:string)=>detection&&detectionLabel(label)!==label?`${detectionLabel(label)}（${label}）`:label;
  const options=[...targets.map(value=>({value,label:display(value)})),{value:'',label:'忽略此标签'}];
  const create=async()=>{
    setSaving(true);
    try{
      const project=await addProjectLabels(projectId,[name.trim()]);
      setTargets(project.label_schema?.labels as string[]);
      setName('');
    }catch{ /* API client displays the error */ }
    finally{setSaving(false);}
  };
  return <Modal open width={720} title="映射来源标签" onCancel={onCancel} closable={!saving} maskClosable={!saving}
    okText="确认复用" cancelText="返回选图" okButtonProps={{disabled:!!remaining||saving||!selected.size}} cancelButtonProps={{disabled:saving}}
    onOk={()=>onConfirm(mapping,[...selected],includeEmpty)}>
    <p>{sourceName} → {projectName} · 已选 {total} 张，保留已有标注 {preview.conflicts} 张，无可用标注 {preview.missing} 张，空标注 {preview.empty} 张。</p>
    <p>同名标签已自动匹配，可将多个来源标签映射到同一目标。改名或忽略后，复制的标注需重新审核。</p>
    <Table size="small" rowKey="key" pagination={false} scroll={{x:540,y:'36vh'}} dataSource={preview.labels}
      locale={{emptyText:'没有需要映射的标签'}} columns={[
        {title:'来源标签',render:(_,row)=><>{display(row.label)}{row.batch&&<div style={{overflowWrap:'anywhere'}}>批次 {row.batch}</div>}</>},
        {title:'图片数',dataIndex:'images',width:80},
        ...(detection?[{title:'框数',dataIndex:'count',width:80}]:[]),
        {title:'目标标签',width:245,render:(_,row)=><Select aria-label={`映射 ${row.label}${row.batch?' 批次 '+row.batch:''}`} style={{width:'100%'}}
          placeholder="选择目标标签或忽略" showSearch optionFilterProp="label" options={options}
          value={Object.hasOwn(mapping,row.key)?mapping[row.key]??'':undefined}
          onChange={value=>setMapping({...mapping,[row.key]:value||null})}/>},
      ]}/>
    {admin&&<Space wrap style={{marginTop:12}}>
      <Input aria-label="新目标标签" placeholder="输入新目标标签" maxLength={100} value={name} onChange={e=>setName(e.target.value)}/>
      <Button loading={saving} disabled={!name.trim()||targets.includes(name.trim())} onClick={create}>立即新增到目标项目</Button>
    </Space>}
    {preview.empty>0&&<div style={{marginTop:12}}><Checkbox checked={includeEmpty} onChange={e=>setIncludeEmpty(e.target.checked)}>
      同时复用原有空标注（{preview.empty} 张，可能含模型漏检）
    </Checkbox></div>}
    <p><Typography.Text type={remaining||ignored?'warning':'secondary'}>
      待选择 {remaining} 类 · 忽略 {ignored} {detection?'个框':'个分类'}。无可用标注、目标已有标注或所有标签均被忽略的图片将跳过。
    </Typography.Text></p>
    <strong role="status">{remaining?'当前已匹配':'确认复用'} {selected.size} 张（已去重）{!remaining&&`，跳过 ${total-selected.size} 张`}</strong>
  </Modal>;
}
