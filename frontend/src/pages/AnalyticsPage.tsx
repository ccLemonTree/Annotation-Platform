import { useEffect, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { Alert, Button, Card, Col, DatePicker, Popover, Row, Segmented, Select, Space, Statistic, Table, Typography } from 'antd';
import { isAxiosError } from 'axios';
import dayjs from 'dayjs';
import { getAnalytics } from '../api/analytics';
import type { Analytics, AnalyticsFilters, EfficiencyUser, WorkActivity } from '../api/analytics';
import { getProjects, type Project } from '../api/projects';

const duration = (seconds: number | null) => {
  if (seconds == null) return '未采集';
  if (seconds < 1) return '不足 1 秒';
  if (seconds < 60) return Math.round(seconds) + ' 秒';
  const minutes = Math.round(seconds / 60);
  return minutes < 60 ? (seconds/60).toFixed(1) + ' 分钟' : Math.floor(minutes / 60) + ' 小时 ' + minutes % 60 + ' 分';
};
const rate = (value: number | null) => value == null ? '—' : value.toFixed(1) + ' 次/小时';
const coverage = (matched: number, total: number) => total ? `${matched} / ${total}（${(matched*100/total).toFixed(1)}%）` : '—';

function Workload({workload:w, efficiency:e}: Pick<Analytics, 'workload'|'efficiency'>) {
  const [mode,setMode]=useState<WorkActivity>('review');
  const review=mode==='review';
  const label=review?'审核':'标注';
  const count=review?w.human_review_events:w.human_annotation_events;
  const timed=e[`timed_${mode}_events`];
  return <Space orientation="vertical" size="middle" style={{width:'100%'}}>
    <Card title="人工工作量">
      <Row gutter={[16,16]}>
        <Col xs={12} lg={6}><Statistic title="人工审核（去重图片）" value={w.human_review_images}/></Col>
        <Col xs={12} lg={6}><Statistic title="人工标注（去重图片）" value={w.human_annotation_images}/></Col>
        <Col xs={12} lg={6}><Statistic title="人工返工（次）" value={w.rework_events}/></Col>
        <Col xs={12} lg={6}><Statistic title="去重活跃时长" value={duration(e.active_seconds)}/></Col>
      </Row>
      <Typography.Paragraph type="secondary" style={{margin:'18px 0 0'}}>
        保存标注 {w.human_annotation_events} 次 · 提交审核 {w.human_review_events} 次。同图多次操作只算一张，跨成员重复图片在总数中去重。
      </Typography.Paragraph>
    </Card>
    <Card>
      <Space wrap style={{width:'100%',justifyContent:'space-between',marginBottom:18}}>
        <Typography.Title level={5} style={{margin:0}}>成员效率</Typography.Title>
        <Segmented aria-label="效率类型" value={mode} options={[{label:'审核',value:'review'},{label:'标注',value:'annotation'}]}
          onChange={value=>setMode(value as WorkActivity)}/>
      </Space>
      <Row gutter={[16,16]} style={{marginBottom:16}}>
        <Col xs={24} md={8}><Statistic title={label+'活跃时长'} value={duration(e[`${mode}_seconds`])}/></Col>
        <Col xs={24} md={8}><Statistic title="计时覆盖（匹配次数 / 总次数）" value={coverage(timed,count)}/></Col>
        <Col xs={24} md={8}><Statistic title={'每小时'+label+'次数'} value={rate(e[`${mode}_per_hour`])}/></Col>
      </Row>
      {count>timed && <Alert showIcon type="warning" style={{marginBottom:16}}
        title={`有 ${count-timed} 次${label}没有匹配到计时记录，已计入工作量，不计入效率。`}
        description="短时间内连续操作、旧版计时缺失或模式不匹配都会影响效率估算。请结合计时覆盖率查看。"/>}
      <Table<EfficiencyUser> key={mode} size="small" rowKey="user_id" dataSource={e.users} scroll={{x:review?990:790}} pagination={{pageSize:10,hideOnSinglePage:true}}
        locale={{emptyText:'当前范围没有人工操作或活跃时间'}} columns={[
          {title:'成员',dataIndex:'username',fixed:'start',width:120},
          {title:label+'图片（张）',dataIndex:mode+'_images',sorter:(a,b)=>a[`${mode}_images`]-b[`${mode}_images`],defaultSortOrder:'descend'},
          {title:label+'操作（次）',dataIndex:mode+'_events'},
          ...(review?[{title:'通过（次）',dataIndex:'approved_events'},{title:'驳回（次）',dataIndex:'rejected_events'}]:[]),
          {title:'活跃时长',dataIndex:mode+'_seconds',render:duration},
          {title:'计时覆盖',render:(_,row)=>coverage(row[`timed_${mode}_events`],row[`${mode}_events`])},
          {title:label+'效率',dataIndex:mode+'_per_hour',render:rate},
        ]}/>
      <Typography.Paragraph type="secondary" style={{margin:'12px 0 0'}}>
        工作台自动计时，空闲 60 秒或切到后台暂停。效率只用有计时记录的人工操作计算。通过和驳回仅统计图片审核，匹配审核另计入审核总次数。
      </Typography.Paragraph>
    </Card>
    <Card title="模型与其他操作" size="small">
      <Space wrap size="large">
        <span>模型生成 {w.automatic_annotation_events} 次</span><span>自动审核结论 {w.automatic_review_events} 次</span>
        <span>导入 {w.import_events} 次</span><span>批处理 {w.batch_events} 次</span><span>来源未知 {w.unknown_events} 次</span>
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
