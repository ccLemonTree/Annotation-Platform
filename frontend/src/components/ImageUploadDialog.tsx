import { useCallback,useEffect,useRef,useState } from 'react';
import { Alert,AutoComplete,Button,Checkbox,Input,InputNumber,Modal,Progress,Radio,Select,Space,Spin,Table,Tag } from 'antd';
import { isAxiosError } from 'axios';
import { Link } from 'react-router-dom';
import { appMessage } from '../ui/appFeedback';
import type { ImageCollection } from '../api/images';
import { getUploadConfig,getUploadBatches,getUploadBatchFiles,getUploadImages,listUploads,deleteUpload,markUploadBatchFailure,saveUploadBatch,uploadResumable,waitForUploadBatch } from '../api/imageUploads';
import {associateImages} from '../api/images';
import type { ArchiveImportProgress,UploadBatch,UploadConfig,UploadImageKind,UploadJob,UploadResult } from '../api/imageUploads';
import {sha256} from '../utils/sha256';
import ImageIngestSettings from './ImageIngestSettings';
import ProjectYoloLabelUpload from './ProjectYoloLabelUpload';
import ProjectDescriptionUpload from './ProjectDescriptionUpload';

type Row={file:File;key:string;transferred:number;prepared?:number;preparing?:boolean;done?:boolean;active?:boolean;failed?:boolean;result?:UploadResult};
const archiveExtensions=['.zip','.tar','.tar.gz','.tgz'];
const imageExtensions=['.jpg','.jpeg','.png','.bmp','.webp'];
const parallelFiles=16;
const completionPercent=(completed:number,total:number)=>total?Math.floor(completed*1000/total)/10:0;
function ArchiveProgress({progress}:{progress:ArchiveImportProgress}){
  const {processed,total}=progress;
  return <>
    {total?<Progress aria-label="压缩包入库进度" size="small" status="active" percent={completionPercent(processed,total)}/>:null}
    <Space size="small" className="workspace-help" role="status">
      {!total&&<Spin size="small"/>}
      {total?`压缩包入库中 · 已处理 ${processed} / ${total} 项`:
        processed?`压缩包入库中 · 已处理 ${processed} 项，正在确认总数`:'正在准备压缩包入库'}
    </Space>
  </>;
}
export default function ImageUploadDialog({open,initialName,collections,onClose,onImported,onViewCollection,projectId,projectName,taskType,onBusyChange}:{
  open:boolean;initialName:string;collections:ImageCollection[];onClose:()=>void;onImported:(name:string)=>void|Promise<void>;onViewCollection?:(id:string)=>void;
  projectId?:string;projectName?:string;taskType?:string;
  onBusyChange?:(busy:boolean)=>void;
}){
  const [name,setName]=useState(initialName),[minimum,setMinimum]=useState<number>();
  const [imageKind,setImageKind]=useState<UploadImageKind>('originals');
  const [config,setConfig]=useState<UploadConfig>();
  const [rows,setRows]=useState<Row[]>([]),[records,setRecords]=useState<UploadJob[]>([]);
  const [historyError,setHistoryError]=useState(false),[historyOpen,setHistoryOpen]=useState(false);
  const [batches,setBatches]=useState<UploadBatch[]>([]),[summaryError,setSummaryError]=useState(false);
  const [batchId,setBatchId]=useState<string>(),[viewBatchId,setViewBatchId]=useState<string>();
  const [busy,setBusy]=useState(false),[error,setError]=useState(''),[notice,setNotice]=useState('');
  useEffect(()=>{onBusyChange?.(busy);return()=>onBusyChange?.(false);},[busy,onBusyChange]);
  const [annotated,setAnnotated]=useState(false),[trust,setTrust]=useState(false);
  const classification=taskType==='classification'&&!!projectId;
  const annotation=annotated
    ?{annotation_format:classification?'classification' as const:'yolo' as const,trust_annotations:!classification&&trust}:undefined;
  const [admin]=useState(()=>{try{return JSON.parse(localStorage.getItem('user')||'null')?.role==='admin';}catch{return false;}});
  const abort=useRef<AbortController|null>(null),picker=useRef<HTMLInputElement>(null),folder=useRef<HTMLInputElement>(null);
  const history=useRef<HTMLElement>(null);
  const wasOpen=useRef(false),wasBusy=useRef(false);
  const recordRequest=useRef(0);
  const refresh=useCallback(async()=>{
    const request=++recordRequest.current;
    const [summary,details]=await Promise.allSettled([getUploadBatches(projectId),
      historyOpen?listUploads(projectId):Promise.resolve(undefined)]);
    if(request!==recordRequest.current)return;
    setSummaryError(summary.status==='rejected');
    if(summary.status==='fulfilled')setBatches(summary.value);
    setHistoryError(details.status==='rejected');
    if(details.status==='fulfilled'&&details.value)setRecords(details.value);
  },[projectId,historyOpen]);
  useEffect(()=>{
    const opening=open&&!wasOpen.current;wasOpen.current=open;
    if(opening&&!rows.length){setName(initialName);setMinimum(undefined);setError('');setNotice('');}
  },[open,initialName,rows.length]);
  // shortcut: transfers live on this page; an app-level queue is needed to survive navigation.
  useEffect(()=>()=>abort.current?.abort(),[]);
  useEffect(()=>{
    if(!open)return;
    let active=true;
    getUploadConfig().then(config=>{
      if(active)setConfig(config);
    }).catch(()=>{if(active)setError('上传配置或续传记录读取失败，请关闭后重试');});
    return ()=>{active=false;};
  },[open]);
  useEffect(()=>{
    if(!open||busy)return;
    let active=true,timer:ReturnType<typeof setTimeout>;
    const poll=async()=>{await refresh();if(active)timer=setTimeout(poll,4000);};
    void poll();
    return()=>{active=false;recordRequest.current++;clearTimeout(timer);};
  },[open,busy,refresh]);
  const resetRows=()=>{setBatchId(undefined);setRows(current=>current.map(({file,key})=>({file,key,transferred:0})));};
  const uploadExtensions=annotated?archiveExtensions:[...imageExtensions,...archiveExtensions];
  const add=(files:File[])=>{
    const valid=files.filter(file=>(annotated&&classification&&file.webkitRelativePath?imageExtensions:uploadExtensions)
      .some(ext=>file.name.toLowerCase().endsWith(ext)));
    if(valid.length<files.length)setNotice(`已忽略 ${files.length-valid.length} 个不支持的文件`);
    const names=new Set(valid.map(file=>file.webkitRelativePath||file.name));
    const newBatch=rows.length>0&&rows.every(row=>row.done);
    if(newBatch)setBatchId(undefined);
    setRows(current=>{
      if(newBatch)current=[];
      const previous=new Map(current.filter(row=>!names.has(row.file.webkitRelativePath||row.file.name)).map(row=>[row.key,row]));
      for(const file of valid){const key=[file.webkitRelativePath||file.name,file.size,file.lastModified].join(':');
        previous.set(key,{file,key,transferred:0});}
      return [...previous.values()];
    });
    if(valid.length)setError('');
  };
  const start=async()=>{
    if(abort.current)return;
    if(!config||!name.trim()||!rows.length){setError('请填写图片集名称并选择文件');return;}
    const collection=name.trim();
    try{localStorage.setItem('image-upload-collection',collection);}catch{/* Remembering the last target is optional. */}
    const controller=new AbortController();abort.current=controller;setBusy(true);setError('');
    setNotice('');
    let savedBatchId:string,fileKeys:string[],savedCompleted:Set<string>;
    try{
      fileKeys=await Promise.all(rows.map(row=>sha256(new TextEncoder().encode(row.key).buffer)));
      const batch=await saveUploadBatch({project_id:projectId,batch_id:batchId,collection_name:collection,
        image_kind:projectId?imageKind:'originals',file_keys:fileKeys,min_long_edge:minimum,
        ...annotation},controller.signal);
      savedBatchId=batch.id;setBatchId(batch.id);setViewBatchId(batch.id);
      savedCompleted=new Set(batch.completed_keys);
    }catch(error){
      const detail=isAxiosError(error)?error.response?.data?.detail:undefined;
      if(controller.signal.aborted)setNotice('已暂停传输。已收到的分片保留，后台入库任务继续执行');
      else setError(typeof detail==='string'?detail:'上传批次保存失败，请重试');
      setBusy(false);abort.current=null;return;
    }
    let changes=new Map<number,Partial<Row>>(),frame=0;
    const flush=()=>{
      cancelAnimationFrame(frame);frame=0;
      const updates=changes;changes=new Map();
      if(updates.size)setRows(current=>current.map((row,index)=>updates.has(index)?{...row,...updates.get(index)}:row));
    };
    const update=(index:number,values:Partial<Row>)=>{
      changes.set(index,{...changes.get(index),...values});
      if(!frame)frame=requestAnimationFrame(flush);
    };
    const refreshImages=async()=>{
      try{await onImported(collection);}
      catch{setNotice('上传结果已保存，可以手动刷新图片列表');}
    };
    const failures=new Map<number,string>();
    const recordFailure=(index:number,error:unknown)=>{
      const body=isAxiosError(error)?error.response?.data:undefined;
      const summary=typeof body?.detail==='string'?body.detail:body?.message||(error instanceof Error?error.message:'上传中断，可继续上传');
      const {file}=rows[index];
      failures.set(index,`${file.webkitRelativePath||file.name}：${summary}`);
      update(index,{active:false,failed:true});
    };
    let cursor=0,transfersFinished=false;
    const worker=async()=>{
      while(!controller.signal.aborted&&cursor<rows.length){
        const index=cursor++,row=rows[index];
        if(row.done||savedCompleted.has(fileKeys[index])){
          update(index,{failed:false,transferred:row.file.size});
          continue;
        }
        update(index,{active:true,failed:false,preparing:true,prepared:0});
        try{
          await uploadResumable(row.file,collection,minimum,config,controller.signal,
            (bytes,phase)=>{
              if(!controller.signal.aborted)update(index,phase==='preparing'?{prepared:bytes}:{preparing:false,transferred:bytes});
            },annotation,projectId,projectId?imageKind:undefined,
            {batch_id:savedBatchId,file_key:fileKeys[index]});
        }catch(error){
          if(controller.signal.aborted)return;
          recordFailure(index,error);
          try{await markUploadBatchFailure(savedBatchId,fileKeys[index],controller.signal);}catch{/* A later resume can sync the receipt. */}
        }finally{update(index,{active:false});}
      }
    };
    try{
      const transfers=Promise.all(Array.from({length:Math.min(rows.length,parallelFiles)},worker)).finally(()=>{
        transfersFinished=true;flush();
      });
      let lastCompleted=0;
      const tracking=waitForUploadBatch(savedBatchId,projectId,controller.signal,()=>transfersFinished,batch=>{
        setBatches(current=>[batch,...current.filter(item=>item.id!==batch.id)]);
        if(batch.completed>lastCompleted&&batch.remaining>0)void refreshImages();
        lastCompleted=batch.completed;
      });
      const results=await Promise.allSettled([transfers,tracking]);
      for(const result of results)if(result.status==='rejected')throw result.reason;
      const indices=new Map(fileKeys.map((key,index)=>[key,index]));
      const pageSize=1000;
      for(let page=1;(page-1)*pageSize<rows.length;page++){
        const files=await getUploadBatchFiles(savedBatchId,page,pageSize,controller.signal);
        for(const file of files){
          const index=indices.get(file.file_key);
          if(index===undefined)continue;
          indices.delete(file.file_key);
          if(rows[index].done)continue;
          if(file.status!=='completed'){
            if(!failures.has(index))recordFailure(index,Error(file.error||'上传或入库未完成，请继续上传'));
            continue;
          }
          if(file.upload_id&&!file.result){
            recordFailure(index,Error('未收到文件处理结果，请重试'));
            continue;
          }
          try{
            let result=file.result??undefined;
            if(projectId&&file.upload_id&&result&&!result.project_association_complete)
              result=await attachUpload({id:file.upload_id,annotation_format:file.annotation_format,result},controller.signal);
            failures.delete(index);
            update(index,{done:true,failed:false,transferred:rows[index].file.size,result});
          }catch(error){
            controller.signal.throwIfAborted();
            recordFailure(index,error);
          }
        }
      }
      for(const index of indices.values()){
        if(!rows[index].done&&!failures.has(index))recordFailure(index,Error('未收到文件处理结果，请重试'));
      }
      if(failures.size)setError(failures.values().next().value??'');
      else setNotice('所选文件已处理完成，可继续添加文件或关闭窗口');
      await refreshImages();
    }catch(error){
      if(controller.signal.aborted)setNotice('已暂停传输。已收到的分片保留，后台入库任务继续执行');
      else setError(error instanceof Error?error.message:'上传结果读取失败，可继续上传');
    }finally{flush();setBusy(false);abort.current=null;}
  };
  const attachUpload=async(job:Pick<UploadJob,'id'|'annotation_format'|'result'>,signal?:AbortSignal)=>{
    if(!projectId)return job.result;
    let added=0,duplicates=0,conflicts=0,annotated=0,queued=0,warning='';
    for(let page=1;;page++){
      signal?.throwIfAborted();
      const data=await getUploadImages(job.id,page,signal);
      if(data.image_ids.length){
        const result=await associateImages(projectId,data.image_ids,undefined,job.annotation_format==='yolo'&&taskType==='detection',undefined,job.id);
        added+=result.added_count;duplicates+=result.skipped_count;conflicts+=result.conflicts;annotated+=result.annotated;
        queued+=result.preannotation_queued;warning ||= result.preannotation_warning||'';
      }
      if(page*data.page_size>=data.total||!data.image_ids.length)break;
    }
    return {...job.result,added_count:added,project_duplicates:duplicates,project_conflicts:conflicts,project_annotated:annotated,
      queued_count:queued,queue_warning:warning};
  };
  const projectResult=(job:UploadJob)=>`；项目新增 ${job.result.added_count||0} 张，已存在 ${job.result.project_duplicates||0} 张，冲突 ${job.result.project_conflicts||0} 张`+
    (job.annotation_format==='yolo'?`；带入项目标注 ${job.result.project_annotated||0} 张`:'')+
    (job.result.queued_count?`；${job.result.queued_count} 张已加入自动处理`:'')+
    (job.result.queue_warning?`；${job.result.queue_warning}`:'');
  const selectedCollection=collections.find(group=>group.name===name.trim());
  let completed=0,unavailable=0,failed=0,imported=0,duplicates=0,filtered=0,invalid=0,added=0,queued=0,annotatedCount=0;
  let totalBytes=0,preparedBytes=0,transferredBytes=0,preparing=false;
  let queueWarning='',importWarning='';
  for(const row of rows){
    if(row.done){
      completed++;
      // Completed batch entries survive expiry of the detailed upload record.
      if(!row.result)unavailable++;
    }else if(row.failed)failed++;
    totalBytes+=row.file.size;
    preparedBytes+=row.done?row.file.size:row.prepared??0;
    transferredBytes+=row.transferred;
    if(row.active&&row.preparing)preparing=true;
    if(row.result){
      imported+=row.result.imported;duplicates+=row.result.duplicates;filtered+=row.result.filtered;invalid+=row.result.invalid;
      added+=row.result.added_count||0;queued+=row.result.queued_count||0;annotatedCount+=row.result.annotations?.imported??row.result.annotated??0;
      const issue=row.result.annotations?.errors[0];
      queueWarning ||=row.result.queue_warning||'';importWarning ||=row.result.errors[0]||(issue?`${issue.filename}：${issue.message||issue.status}`:'');
    }
  }
  useEffect(()=>{
    if(wasBusy.current&&!busy&&!open&&rows.length){
      const target=projectName||name;
      if(error||failed||unavailable||queueWarning||importWarning||invalid||completed<rows.length)
        appMessage.warning(`${target} 上传结果需要确认，请重新打开上传窗口查看`,6);
      else appMessage.info(`${target} 上传已处理，${projectId?'项目新增 '+added:'图片库新增 '+imported} 张`);
    }
    wasBusy.current=busy;
  },[busy,open,rows.length,projectId,projectName,name,error,failed,unavailable,queueWarning,importWarning,invalid,completed,added,imported]);
  const visibleBatch=batches.find(batch=>batch.id===viewBatchId)??batches[0];
  const localBatch=rows.length>0&&visibleBatch?.id===batchId;
  // Once reconciliation finishes, local failures include missing receipts and failed project associations.
  const failedLocally=!busy&&failed>0&&completed+failed===rows.length;
  const savedBatch=failedLocally?undefined:batches.find(batch=>batch.id===batchId&&batch.total===rows.length);
  const progressCompleted=savedBatch?.completed??completed;
  const progressFailed=savedBatch?.failed??failed;
  const processing=savedBatch?.processing??0;
  const archiveProgress=savedBatch?.archive_progress;
  const importPercent=archiveProgress?.total
    ?completionPercent(archiveProgress.processed,archiveProgress.total)
    :completionPercent(progressCompleted,rows.length);
  const batchLabel=(batch:UploadBatch)=>`${new Date(batch.created_at).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false})} · ${batch.image_kind==='crops'?'裁剪图':'原图'} · ${batch.total} 个文件`;
  return <Modal title={projectId?`上传到项目 ${projectName}`:'上传到图片库'} open={open} width={900} style={{top:24}}
    styles={{body:{maxHeight:'calc(100dvh - 200px)',overflowY:'auto',paddingRight:8}}} onCancel={onClose}
    footer={<Space wrap><Button onClick={onClose}>关闭</Button>
      {busy?<Button onClick={()=>abort.current?.abort()}>暂停上传</Button>:<Button type="primary" onClick={start} disabled={!config||completed===rows.length}>{failed?'重试失败 / 继续上传':'开始 / 继续上传'}</Button>}</Space>}>
    <Space wrap style={{marginBottom:8}}>
      <Button type="link" style={{paddingInline:0}} onClick={()=>{setHistoryOpen(!historyOpen);if(!historyOpen)history.current?.scrollIntoView({block:'start'});}}>
        {historyOpen?'收起旧记录':'续传与旧记录'}</Button>
      {projectId&&<Link to={`/projects/${projectId}/prepare`} target="_blank" rel="noopener">在新标签页批量处理 ↗</Link>}
    </Space>
    <section aria-label="上传批次记录" style={{marginBottom:12}}>
      {summaryError&&<Alert type="error" showIcon title="上传批次读取失败"
        action={<Button size="small" onClick={refresh}>刷新记录</Button>}/>}
      {!summaryError&&visibleBatch&&<>
        <Space wrap><strong>上传批次</strong>
          <Select aria-label="查看上传批次" showSearch={{optionFilterProp:'label'}} value={visibleBatch.id} onChange={setViewBatchId}
            options={batches.map(batch=>({value:batch.id,label:batchLabel(batch)}))} style={{minWidth:255}}/>
          {visibleBatch.can_resume&&!visibleBatch.archive_progress&&(visibleBatch.failed>0||visibleBatch.remaining>0)&&<Button size="small" disabled={busy||!!rows.length||batchId===visibleBatch.id}
            onClick={()=>{setBatchId(visibleBatch.id);setName(visibleBatch.collection_name);setImageKind(visibleBatch.image_kind);
              setMinimum(visibleBatch.min_long_edge??undefined);setAnnotated(!!visibleBatch.annotation_format);
              setTrust(visibleBatch.trust_annotations);setError('');}}>
            {batchId===visibleBatch.id?'已选择此批续传':'选择此批续传'}</Button>}
          {batchId&&!rows.length&&<Button size="small" disabled={busy} onClick={()=>setBatchId(undefined)}>改为新建批次</Button>}
        </Space>
        {!localBatch&&!rows.length&&<>
          {visibleBatch.archive_progress?<ArchiveProgress progress={visibleBatch.archive_progress}/>:
            <Progress aria-label="批次入库进度" percent={completionPercent(visibleBatch.completed,visibleBatch.total)}
              size="small" status={visibleBatch.failed?'exception':undefined}/>}
          <p className="workspace-help" role="status">总数 {visibleBatch.total} · 已完成 {visibleBatch.completed} · 失败 {visibleBatch.failed} · 剩余 {visibleBatch.remaining}</p>
        </>}
      </>}
    </section>
    {error&&!failed&&<Alert type="error" title={error} showIcon style={{marginBottom:12}}/>}
    {notice&&<Alert type="info" title={notice} showIcon style={{marginBottom:12}}/>}
    {projectId&&<div style={{marginBottom:12}}><Space wrap><span>本次上传类型</span><Radio.Group aria-label="本次上传类型" value={imageKind} disabled={busy}
      options={[{value:'originals',label:'原图'},{value:'crops',label:'裁剪图'}]}
      onChange={event=>{setImageKind(event.target.value);resetRows();}}/></Space>
    </div>}
    <Space wrap>
      <Checkbox checked={annotated} disabled={busy||(classification?!admin:!!projectId&&taskType!=='detection')} onChange={event=>{setAnnotated(event.target.checked);setBatchId(undefined);setRows([]);setError('');setNotice('');}}>
        {classification?'同时导入分类标注':'同时导入 YOLO 标注（ZIP/TAR）'}
      </Checkbox>
      {projectId&&taskType==='detection'&&<ProjectYoloLabelUpload key={projectId} projectId={projectId} disabled={busy} onImported={()=>void onImported(name.trim())}/>}
      {projectId&&<ProjectDescriptionUpload key={`annotations-${projectId}`} projectId={projectId} classification={classification} disabled={busy||classification&&!admin} onImported={()=>void onImported(name.trim())}/>}
      {projectId&&taskType==='caption'&&<ProjectDescriptionUpload key={`descriptions-${projectId}`} projectId={projectId} disabled={busy} reviewedDescriptions onImported={()=>void onImported(name.trim())}/>}
    </Space>
    {annotated&&classification&&<p>点击「选择文件夹」，按每张图片的直接上级文件夹名分类。也可以选择 ZIP/TAR 压缩包，支持平台分类导出包、含 annotations.json 的图片包和类别目录。类别须已在项目中配置，导入后待审核，已有标注会保留。</p>}
    {annotated&&!classification&&<Space orientation="vertical" style={{width:'100%',margin:'12px 0'}}>
      <Checkbox checked={trust} disabled={busy||!admin} onChange={event=>{setTrust(event.target.checked);resetRows();}}>信任已有标注，直接用于训练/验证（管理员）</Checkbox>
    </Space>}
    <label htmlFor="upload-collection">目标图片集</label>
    <AutoComplete value={name} onChange={value=>{if(value!==name){setName(value);setMinimum(undefined);resetRows();}}} disabled={busy}
      style={{width:'100%',marginBottom:12}} options={collections.map(group=>({value:group.name}))}>
      <Input id="upload-collection" aria-label="上传图片集名称" maxLength={200}/>
    </AutoComplete>
    <Space wrap style={{marginBottom:12}}>
      {admin&&<ImageIngestSettings key={name.trim()} collectionId={selectedCollection?.id} collectionName={name.trim()}
        createNamed disabled={busy||!name.trim()}/>}
    </Space>
    <Space wrap style={{marginBottom:16}}><span>{projectId&&imageKind==='crops'?'本次裁剪图长边阈值':'本次上传长边阈值'}</span>
      <InputNumber aria-label="本次上传长边阈值" placeholder={projectId&&imageKind==='crops'?'默认不限制':'按图片集规则'} min={0} max={32768} precision={0} value={minimum} disabled={busy}
        onChange={value=>{if((value??undefined)!==minimum){setMinimum(value??undefined);resetRows();}}}/>
    </Space>
    <input type="file" multiple hidden ref={picker} accept={uploadExtensions.join(',')} aria-label="上传图片或压缩包"
      onChange={event=>{add(Array.from(event.target.files||[]));event.target.value='';}}/>
    <input type="file" multiple hidden ref={element=>{folder.current=element;element?.setAttribute('webkitdirectory','');}} aria-label="上传图片文件夹"
      onChange={event=>{add(Array.from(event.target.files||[]));event.target.value='';}}/>
    <Space wrap style={{marginBottom:12}}><Button disabled={busy} onClick={()=>picker.current?.click()}>{annotated?'选择压缩包':'选择图片或压缩包'}</Button>
      {(!annotated||classification)&&<Button disabled={busy} onClick={()=>folder.current?.click()}>选择文件夹</Button>}
      <Button disabled={busy} onClick={()=>{setRows([]);setBatchId(undefined);setNotice('');}}>清空所选</Button><span>已选择 {rows.length} 个文件</span></Space>
    <div onDragOver={event=>event.preventDefault()} onDrop={event=>{event.preventDefault();if(!busy)add(Array.from(event.dataTransfer.files));}}
      style={{padding:12,border:'1px dashed var(--ui-border)',borderRadius:8,marginBottom:12}}>{annotated?'拖拽压缩包到此处':'拖拽图片或压缩包到此处'}</div>
    {!!rows.length&&<section aria-label="本批上传进度">
      {busy&&preparing&&<div>
        <strong>正在校验文件</strong>
        <Progress aria-label="文件校验进度" percent={completionPercent(preparedBytes,totalBytes)} status="active"/>
      </div>}
      {(busy||transferredBytes>0)&&<div>
        <strong>文件传输</strong>
        <Progress aria-label="文件传输进度" percent={completionPercent(transferredBytes,totalBytes)}/>
      </div>}
      <strong>本批入库进度</strong>
      <Progress aria-label="本批入库进度" percent={importPercent}
        status={progressFailed?'exception':busy?'active':undefined}/>
      <p className="workspace-help" role="status">已完成 {progressCompleted} / {rows.length} 个文件 · 处理中 {processing} · 待处理 {Math.max(0,rows.length-progressCompleted-processing-progressFailed)} · 失败 {progressFailed}
        {archiveProgress&&` · 包内已处理 ${archiveProgress.processed}${archiveProgress.total===null?'':` / ${archiveProgress.total}`} 项`}
      </p>
      {unavailable>0&&<Alert type="warning" showIcon title={`${unavailable} 个文件已完成，但处理明细不可用`}
        description={`统计只包含有明细的文件，请到${projectId?'项目图片':'图片库'}核对后再决定是否重新上传。`}/>}
      {completed>unavailable&&<p className="workspace-help">
        {projectId?`项目新增 ${added} 张 · 已入工作流 ${queued} 张`:`图片库新增 ${imported} 张`} · 重复 {duplicates} 张 · 尺寸过滤 {filtered} 张 · 无效 {invalid} 张
        {annotated?` · 导入标注 ${annotatedCount} 张`:''}
      </p>}
      {failed>0&&error&&<Alert type="error" showIcon title={`本批 ${failed} 个文件失败`} description={error}/>}
      {(queueWarning||importWarning)&&<Alert type="warning" showIcon title={queueWarning||importWarning}/>}
      {!busy&&completed>0&&!unavailable&&!imported&&!duplicates&&<Alert type="warning" showIcon title="本批未入库图片"
        description="请查看本批的尺寸过滤和无效数量。若因尺寸不足被过滤，可将本次长边阈值设为 0 后重新上传。"/>}
    </section>}
    <section ref={history} aria-label={projectId?'当前项目上传记录':'图片库上传记录'}>
    {historyOpen&&<>
    <Space style={{marginBottom:8}}><strong>{projectId?'当前项目上传记录':'最近上传与续传记录'}</strong><Button size="small" onClick={refresh}>刷新记录</Button></Space>
    {historyError&&<Alert type="error" showIcon title="上传记录读取失败，请刷新记录"/>}
    <Table rowKey="id" size="small" dataSource={records} pagination={{pageSize:5}} scroll={{x:710}}
      locale={{emptyText:historyError?'读取失败':projectId?'暂无按项目保存的上传记录。旧记录可从图片库查看，重选原文件继续上传后会归入当前项目。':'暂无上传记录'}}
      columns={[{title:'文件',render:(_,job:UploadJob)=><>{job.filename}{job.project_id&&<Tag>{job.image_kind==='crops'?'裁剪图':'原图'}</Tag>}{job.annotation_format&&<Tag>{job.annotation_format==='classification'?'分类':'YOLO'} · {job.trust_annotations?'直接可用':'待审核'}</Tag>}<div className="workspace-help">图片集：{collections.find(group=>group.id===job.collection_id)?.name||'读取中'}</div></>},{title:'状态',render:(_,job:UploadJob)=><Tag color={job.status==='completed'&&!job.result.imported&&!job.result.duplicates?'warning':undefined}>{job.status==='completed'&&!job.result.imported&&!job.result.duplicates?'无图片入库':({uploading:'传输未完成',pending:'等待处理',processing:'正在处理',completed:'已完成',failed:'失败，可重试'} as Record<string,string>)[job.status]}</Tag>},
        {title:'大小',width:92,render:(_,job:UploadJob)=>`${(job.size/1024**2).toFixed(1)} MiB`},
        {title:'传输进度',width:132,render:(_,job:UploadJob)=><Progress percent={Math.round(job.uploaded_bytes/job.size*100)} size="small"/>},
        {title:'入库结果',render:(_,job:UploadJob)=><>
          <div>入库 {job.result.imported} 张；已存在 {job.result.duplicates} 张；尺寸过滤 {job.result.filtered} 张；无效 {job.result.invalid} 张；忽略 {job.result.ignored} 项</div>
          {job.annotation_format==='yolo'&&<div>标注 {job.result.annotated||0}；已有相同标注 {job.result.annotation_skipped||0}；冲突 {job.result.conflicts||0}</div>}
          {job.result.annotations&&<div>待审核 {job.result.annotations.imported}；相同 {job.result.annotations.unchanged}；缺图 {job.result.annotations.missing}；冲突 {job.result.annotations.conflict}；无效 {job.result.annotations.invalid}
            {job.result.annotations.errors.map((item,index)=><div key={index}>{item.filename} · {item.message||item.status}</div>)}
          </div>}
          {job.result.added_count!==undefined&&<div>{projectResult(job).slice(1)}</div>}
          {job.result.errors.map((text,index)=><div key={index}>{text}</div>)}
          {job.error&&<div>{job.error}</div>}
        </>},
        {title:'操作',render:(_,job:UploadJob)=>job.can_manage===false?'仅查看':<Space orientation="vertical">
          {job.status==='completed'&&projectId&&!job.result.project_association_complete&&<Button size="small" disabled={busy} onClick={async()=>{setBusy(true);setError('');try{setNotice(projectResult({...job,result:await attachUpload(job)}).slice(1));await onImported(name.trim());}catch(error){setError(error instanceof Error?error.message:'关联项目失败，可重试');}finally{setBusy(false);}}}>添加到当前项目</Button>}
          {job.status==='completed'&&!projectId&&onViewCollection&&<Button size="small" onClick={()=>{onViewCollection(job.collection_id);onClose();}}>查看图片集</Button>}
          <Button disabled={busy||['pending','processing'].includes(job.status)} danger size="small" onClick={async()=>{try{await deleteUpload(job.id);await refresh();}catch{setError('清除记录失败，请重试');}}}>清除记录</Button>
        </Space>}]} />
    </>}
    </section>
  </Modal>;
}
