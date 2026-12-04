import {useEffect,useRef,useState} from 'react';
import {Input,Select,Space,Typography} from 'antd';
import {getImageSourcePlatforms,type ImageFilters} from '../api/images';

type Props={value:ImageFilters;onChange:(filters:ImageFilters)=>void;disabled?:boolean;projectId?:string};

export default function ImageSourceFilters(props:Props){
  return <SourceFilters key={JSON.stringify([props.projectId,props.value.collection_id])} {...props}/>;
}

function SourceFilters({value,onChange,disabled,projectId}:Props){
  const [platforms,setPlatforms]=useState<string[]>([]),[loading,setLoading]=useState(false),[error,setError]=useState('');
  const [device,setDevice]=useState(value.device_name||'');
  const pending=useRef<AbortController|null>(null);
  const expiresAt=useRef(0);
  useEffect(()=>{setDevice(value.device_name||'');},[value.device_name]);
  useEffect(()=>()=>pending.current?.abort(),[]);
  const load=async()=>{
    if(pending.current||Date.now()<expiresAt.current)return;
    const request=new AbortController();pending.current=request;
    setLoading(true);setError('');
    try{
      const items=await getImageSourcePlatforms(value.collection_id,projectId,request.signal);
      if(!request.signal.aborted){setPlatforms(items);expiresAt.current=Date.now()+15000;}
    }
    catch{if(!request.signal.aborted)setError('平台列表读取失败，请重新展开重试');}
    finally{pending.current=null;if(!request.signal.aborted)setLoading(false);}
  };
  return <Space wrap>
    <Select aria-label="图片来源平台" placeholder="全部平台" allowClear showSearch optionFilterProp="label" style={{width:210}}
      value={value.platform_name} disabled={disabled} loading={loading} onOpenChange={open=>{if(open)void load();}}
      options={platforms.map(name=>({value:name,label:name==='@upload'?'本地上传 / 未记录平台':name}))}
      onChange={platform_name=>{setDevice('');onChange({...value,platform_name,device_name:undefined});}}/>
    <Input.Search aria-label="图片来源设备" placeholder="设备名称或 deviceId" allowClear value={device} disabled={disabled} maxLength={200} style={{width:230}}
      onChange={event=>{setDevice(event.target.value);if(!event.target.value)onChange({...value,device_name:undefined});}}
      onSearch={name=>onChange({...value,device_name:name.trim()||undefined})}/>
    {error&&<Typography.Text type="danger">{error}</Typography.Text>}
  </Space>;
}
