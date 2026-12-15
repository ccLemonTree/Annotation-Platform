import { useEffect, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { Alert, Button, Card, Col, DatePicker, Popover, Row, Segmented, Select, Space, Statistic, Table, Typography } from 'antd';
import { isAxiosError } from 'axios';
import dayjs from 'dayjs';
import { getAnalytics } from '../api/analytics';
import type { Analytics, AnalyticsFilters, Effort, OperationKind } from '../api/analytics';
import { getProjects, type Project } from '../api/projects';

const countText = (value:number) => value.toLocaleString('zh-CN');
const duration = (seconds:number) => {
  if (!seconds) return '—';
  if (seconds < 1) return '< 00:00:01';
  const total = Math.round(seconds);
  return [Math.floor(total/3600), Math.floor(total/60)%60, total%60]
    .map(part=>String(part).padStart(2,'0')).join(':');
};
const operationNames = {review:'纯审核', combined:'标注并审核', annotation:'单独标注'};
const kinds = ['review','combined','annotation'] as const;
const rate = (count:number, seconds:number) => count && seconds ? (count*3600/seconds).toFixed(1)+' 次/小时' : '—';

function Workload({workload:w, efficiency:e}: Pick<Analytics, 'workload'|'efficiency'>) {
  const [mode,setMode]=useState<OperationKind>('review');
  const totals=e.operations;
  const current=totals[mode];
  const tableWidth=mode==='annotation'?970:1100;
  const measured=kinds.reduce((sum,key)=>sum+totals[key].measured_seconds,0);
  const estimated=kinds.reduce((sum,key)=>sum+totals[key].estimated_seconds,0);
  const rows=e.users.flatMap(user=>user.operations && user.operations[mode].count
    ? [{user_id:user.user_id,username:user.username,...user.operations[mode]}] : []);
  return <Space orientation="vertical" size="middle" style={{width:'100%'}}>
    <Card title="人工工作量">
      <Row gutter={[16,16]}>
        <Col xs={12} md={8} xl={4}><Statistic title="实际处理图片（张）" value={w.human_processed_images}/></Col>
        <Col xs={12} md={8} xl={4}><Statistic title="总操作次数" value={kinds.reduce((sum,key)=>sum+totals[key].count,0)}/></Col>
        {kinds.map(key=><Col key={key} xs={12} md={8} xl={4}><Statistic title={operationNames[key]+'（次）'} value={totals[key].count}/></Col>)}
        <Col xs={12} md={8} xl={4}><Statistic title="人工返工（次）" value={w.rework_events}/></Col>
      </Row>
      <Typography.Paragraph style={{margin:'18px 0 6px'}}>
        实测工时 <strong>{duration(measured)}</strong>　历史估算工时 <strong>{duration(estimated)}</strong>（时:分:秒）
      </Typography.Paragraph>
      <Typography.Text type="secondary">
        人工保存 {countText(w.human_annotation_events)} 次（{countText(w.human_annotation_images)} 张），审核 {countText(w.human_review_events)} 次（{countText(w.human_review_images)} 张）。
        保存并审核只计一次操作。同一张图片由多人处理或重复提交，实际处理图片总数只计一张。
      </Typography.Text>
    </Card>
    <Card>
      <Space wrap style={{width:'100%',justifyContent:'space-between',marginBottom:18}}>
        <Typography.Title level={5} style={{margin:0}}>成员效率</Typography.Title>
        <Segmented aria-label="效率类型" value={mode} options={kinds.map(key=>({label:operationNames[key],value:key}))}
          onChange={value=>setMode(value as OperationKind)}/>
      </Space>
      <Row gutter={[16,16]} style={{marginBottom:16}}>
        <Col xs={12} md={8} xl={5}><Statistic title="本类处理图片（张）" value={current.images}/></Col>
        <Col xs={12} md={8} xl={5}><Statistic title={operationNames[mode]+'（次）'} value={current.count}/></Col>
        <Col xs={12} md={8} xl={5}><Statistic title="实测次数" value={current.measured_count}/></Col>
        <Col xs={12} md={8} xl={5}><Statistic title="估算次数" value={current.estimated_count}/></Col>
        <Col xs={12} md={8} xl={4}><Statistic title="未计时（次）" value={current.untracked}/></Col>
      </Row>
      {current.count>0 && current.measured_count===0 && <Alert showIcon type="info" style={{marginBottom:12}}
        title="此类操作暂无实测工时，实测效率显示为“—”。未计时的操作只计次数。"/>}
      <Table key={mode} size="small" rowKey="user_id" dataSource={rows} scroll={{x:tableWidth}} pagination={{pageSize:10,hideOnSinglePage:true}}
        locale={{emptyText:'当前范围没有'+operationNames[mode]+'记录'}} columns={[
          {title:'成员',dataIndex:'username',fixed:'start',width:96},
          {title:'处理图片（张）',dataIndex:'images',align:'right',width:130,render:countText,sorter:(a,b)=>a.images-b.images},
          {title:'总次数',dataIndex:'count',align:'right',width:92,render:countText,sorter:(a,b)=>a.count-b.count,defaultSortOrder:'descend'},
          ...(mode==='annotation'?[]:[
            {title:'通过',dataIndex:'approved',width:65,align:'right' as const,render:countText},
            {title:'驳回',dataIndex:'rejected',width:65,align:'right' as const,render:countText},
          ]),
          ...(['measured','estimated'] as const).map(source=>({
            title:source==='measured'?'实测':'历史估算',align:'center' as const,
            children:[
              {title:'次数',dataIndex:source+'_count',width:68,align:'right' as const,render:countText},
              {title:'工时',dataIndex:source+'_seconds',width:94,align:'right' as const,render:duration},
              {title:'效率',width:120,align:'right' as const,
                render:(_:unknown,r:Effort)=>rate(r[`${source}_count`],r[`${source}_seconds`])},
            ],
          })),
          {title:'未计时',dataIndex:'untracked',width:75,align:'right',render:countText},
        ]}/>
      <Typography.Paragraph type="secondary" style={{margin:'14px 0 0'}}>
        工时统一显示为时、分、秒。实测效率 = 实测次数 × 3,600 ÷ 实测总秒数。历史估算用同一公式，只用可估算的次数和秒数。
        <br/>实测从图片就绪到提交，切到后台或空闲 60 秒暂停。历史按同一成员在同一项目的相邻操作间隔估算，可能包含加载等待。
      </Typography.Paragraph>
    </Card>
    <Card title="模型与其他操作" size="small">
      <Space wrap size="large">
        <span>模型生成 {countText(w.automatic_annotation_events)} 次</span><span>自动审核结论 {countText(w.automatic_review_events)} 次</span>
        <span>导入 {countText(w.import_events)} 次</span><span>批处理 {countText(w.batch_events)} 次</span><span>来源未知 {countText(w.unknown_events)} 次</span>
      </Space>
    </Card>
  </Space>;
}
function Quality({quality:q}: Pick<Analytics,'quality'>) {
  return <Card title="最新标注状态">
    <Row gutter={[16,16]}>{[
      ['标注图片',q.total],['审核通过',q.approved],['已驳回',q.rejected],['待审核',q.pending],['检测负样本',q.negative_samples],
      ['流程通过率',q.process_pass_rate===null?'—':(q.process_pass_rate*100).toFixed(1)+'%'],
    ].map(([title,value])=><Col key={title} xs={12} md={8} xl={4}><Statistic title={title} value={value}/></Col>)}</Row>
    <Typography.Paragraph style={{marginTop:16}}>最新版本来源 · 人工 {q.sources.manual} · 模型 {q.sources.model} · 导入 {q.sources.imported??0} · 批处理 {q.sources.batch??0} · 复用 {q.sources.reuse??0} · 未知 {q.sources.unknown}</Typography.Paragraph>
    <Typography.Paragraph>审核来源 · 人工 {q.review_origins.human} · 自动 {q.review_origins.automatic} · 导入 {q.review_origins.imported??0} · 未知 {q.review_origins.unknown}</Typography.Paragraph>
    <Table size="small" rowKey="label" dataSource={q.categories} pagination={{pageSize:10,hideOnSinglePage:true}} locale={{emptyText:'暂无检测框类别'}}
      columns={[{title:'检测类别',dataIndex:'label'},{title:'框数',dataIndex:'boxes'},{title:'涉及图片数',dataIndex:'assets'}]}/>
  </Card>;
}

export default function AnalyticsPage() {
  const [params,setParams]=useSearchParams();
  const [projects,setProjects]=useState<Project[]>([]);
  const projectId=params.get('project_id')||undefined;
  const [section,setSection]=useState<'workload'|'quality'>('workload');
  const [range,setRange]=useState<[dayjs.Dayjs,dayjs.Dayjs]|null>(()=>[dayjs(),dayjs()]);
  const [data,setData]=useState<Partial<Analytics>>();
  const [loading,setLoading]=useState(true);
  const [error,setError]=useState('');
  const [projectError,setProjectError]=useState('');
  const [reload,setReload]=useState(0);
  useEffect(()=>{
    let active=true;
    (async()=>{
      const items:Project[]=[];
      let page=1,total=1;
      while(items.length<total){
        const result=await getProjects({page:page++,page_size:100});
        items.push(...result.items);total=result.total;
        if(!result.items.length||!active)break;
      }
      if(active)setProjects(items);
    })().catch(()=>{if(active)setProjectError('项目列表读取失败，请刷新重试');});
    return ()=>{active=false;};
  },[]);
  useEffect(()=>{
    const controller=new AbortController();
    setLoading(true);setError('');setData(undefined);
    const filters:AnalyticsFilters={project_id:projectId,section,start:range?.[0].startOf('day').toISOString(),
      end:range?.[1].add(1,'day').startOf('day').toISOString()};
    const timer=window.setTimeout(()=>{
      getAnalytics(filters,controller.signal).then(result=>{if(!controller.signal.aborted)setData(result);})
        .catch(cause=>{
          if(!controller.signal.aborted)setError(isAxiosError(cause)&&cause.code==='ECONNABORTED'
            ?'查询超时，请缩短日期范围或选择单个项目。':'统计读取失败，请重试');
        }).finally(()=>{if(!controller.signal.aborted)setLoading(false);});
    },200);
    return ()=>{window.clearTimeout(timer);controller.abort();};
  },[range,projectId,section,reload]);
  const today=dayjs();
  return <Space orientation="vertical" size="middle" style={{width:'100%'}}>
    <Card size="small">
      <Space wrap>
        <Segmented aria-label="分析内容" options={[{value:'workload',label:'人工效率'},{value:'quality',label:'标注质量'}]}
          value={section} onChange={value=>setSection(value as 'quality'|'workload')}/>
        <Select aria-label="统计项目" allowClear showSearch optionFilterProp="label" placeholder="全部项目" style={{width:220}} value={projectId}
          onChange={id=>{const next=new URLSearchParams(params);if(id)next.set('project_id',id);else next.delete('project_id');setParams(next);}}
          options={projects.map(p=>({value:p.id,label:p.project_name}))}/>
        <DatePicker.RangePicker style={{maxWidth:'100%'}} aria-label="统计日期" allowClear value={range} placeholder={['不限开始日期','不限结束日期']}
          presets={[{label:'今天',value:[today,today]},{label:'近 7 天',value:[today.subtract(6,'day'),today]},
            {label:'近 30 天',value:[today.subtract(29,'day'),today]}]}
          onChange={dates=>setRange(dates?.[0]&&dates[1]?[dates[0],dates[1]]:null)}/>
        <Button type="primary" loading={loading} onClick={()=>setReload(n=>n+1)}>刷新统计</Button>
        <Popover trigger="click" content={<div style={{maxWidth:'min(380px,75vw)'}}>
          <p>按本地时区统计，包含结束当天。清空日期可查全部历史。</p>
          {data?.definitions && Object.values(data.definitions).map(text=><p key={text}>{text}</p>)}
        </div>}><Button type="text">统计口径</Button></Popover>
      </Space>
      <div style={{marginTop:10}}><Typography.Text type="secondary">
        {range ? range[0].format('YYYY-MM-DD')+(range[0].isSame(range[1],'day')?'':' 至 '+range[1].format('YYYY-MM-DD')) : '全部历史'}
        {section==='workload'?' · 按操作时间统计，自动生成和导入不计入人工工作量。':' · 按最新标注的创建日期筛选。流程通过率反映已审核图片的通过比例，不能用于评估模型准确率。'}
      </Typography.Text></div>
    </Card>
    {projectError&&<Alert type="warning" showIcon title={projectError}/>}
    {error&&<Alert type="error" showIcon title={error} action={<Button onClick={()=>setReload(n=>n+1)}>重试</Button>}/>}
    {loading&&<Card loading/>}
    {!loading && section==='workload' && data?.workload && data.efficiency && <Workload workload={data.workload} efficiency={data.efficiency}/>}
    {!loading && section==='quality' && data?.quality && <Quality quality={data.quality}/>}
  </Space>;
}
