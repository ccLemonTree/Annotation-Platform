import { useState } from 'react';
import { Card, Col, Empty, Pagination, Row, Segmented, Space, Typography, theme } from 'antd';
import dayjs from 'dayjs';
import type { Analytics, ChartEffort } from '../api/analytics';
import type { Project } from '../api/projects';
import { duration, hourlyRate } from '../utils/workEffort';

const empty:ChartEffort = {images:0,count:0,measured_count:0,measured_seconds:0,estimated_count:0,estimated_seconds:0};
type Metric = 'images'|'count'|'hours'|'rate';
const titles = {images:'处理图片（张）',count:'操作次数（次）',hours:'工时',rate:'效率（次/小时）'};
const metrics = ['images','count','hours','rate'] as const;
type Point = {label:string; data:ChartEffort};

function Plot({metric,points,daily,active,select}:{
  metric:Metric; points:Point[]; daily:boolean; active:number; select:(index:number)=>void;
}) {
  const {token}=theme.useToken();
  const timed=metric==='hours'||metric==='rate';
  const lines=daily && timed && points.length>1;
  const series = (['measured','estimated'] as const).slice(0,timed?2:1).map((source,i)=>({
    color:i?'#ecae56':metric==='count'?'#44c9b4':'#609bff',
    title:timed?(i?'历史估算':'实测'):'',
    values:points.map(({data})=>{
      if (metric==='images'||metric==='count') return data[metric];
      const seconds=data[`${source}_seconds`];
      if (!seconds) return null;
      return metric==='hours'?seconds:hourlyRate(data[`${source}_count`],seconds);
    }),
  }));
  const peak=Math.max(0,...series.flatMap(s=>s.values.map(v=>v??0)));
  const step=metric==='hours'?(peak>=3600?3600:peak>=60?60:1):1;
  const unit=metric==='hours'?(step===3600?'（小时）':step===60?'（分钟）':'（秒）'):'';
  const tick=Math.max(1,10**Math.floor(Math.log10(peak/step/4 || 1)));
  const top=Math.max(4,Math.ceil(peak/step/4/tick)*tick*4);
  const gap=440/points.length, x=(i:number)=>60+gap*(i+.5);
  const y=(v:number)=>150-136*v/step/top;
  const bar=Math.min(34,gap*.68/series.length);
  const labelEvery=daily?Math.ceil(points.length/7):1;
  const maxChars=Math.floor((gap-10)/12);
  const format=(v:number|null)=>v===null?'—':metric==='hours'?duration(v):metric==='rate'?v.toFixed(1):v.toLocaleString('zh-CN');
  return <div style={{padding:14,borderRadius:token.borderRadiusLG,background:token.colorFillQuaternary}}>
    <Space wrap style={{width:'100%',justifyContent:'space-between',fontVariantNumeric:'tabular-nums'}}>
      <Typography.Text strong>{titles[metric]}{unit}</Typography.Text>
      <Space size={14}>{series.map(s=><span key={s.color}>
        <span style={{color:s.color}}>●</span> {s.title} <strong>{format(s.values[active])}</strong>
      </span>)}</Space>
    </Space>
    <svg role="img" aria-label={titles[metric]} viewBox="0 0 510 184" style={{width:'100%',display:'block',marginTop:10}}>
      {[0,1,2,3,4].map(i=><g key={i}>
        <line x1="60" x2="500" y1={150-i*34} y2={150-i*34} stroke={token.colorBorderSecondary} strokeDasharray={i?'4 4':undefined}/>
        <text x="51" y={154-i*34} textAnchor="end" fill={token.colorTextSecondary} fontSize="12">{(top*i/4).toLocaleString('zh-CN')}</text>
      </g>)}
      {points.length>1 && <rect x={x(active)-gap/2+1} width={gap-2} y="10" height="140" fill={token.colorPrimary} opacity=".08" rx="4"/>}
      {timed && !peak && <text x="280" y="86" textAnchor="middle" fill={token.colorTextSecondary}>暂无工时记录</text>}
      {series.map(({values,color},s)=><g key={color} fill={color}>
        {lines && <path d={values.map((v,i)=>v===null?'':`${values[i-1]==null?'M':'L'}${x(i)} ${y(v)}`).join(' ')}
          stroke={color} strokeWidth="2.4" strokeDasharray={s?'6 3':undefined} fill="none"/>}
        {values.map((v,i)=>v===null?null:lines
          ? <circle key={i} cx={x(i)} cy={y(v)} r={i===active?4.8:3} stroke={token.colorBgContainer} strokeWidth="1.2"/>
          : <rect key={i} x={x(i)+(s-series.length/2)*bar+1} y={y(v)} width={bar-2} height={150-y(v)} rx="2"/>)}
      </g>)}
      {points.map(({label},i)=><g key={i}>
        {i%labelEvery===0 && <text x={x(i)} y="171" textAnchor="middle" fontSize="12" fill={i===active?token.colorText:token.colorTextSecondary}>
          {daily?label.slice(5):label.length>maxChars?label.slice(0,maxChars-1)+'…':label}
        </text>}
        <rect x={60+gap*i} y="6" width={gap} height="176" fill="transparent" onPointerEnter={()=>select(i)} onClick={()=>select(i)}>
          <title>{label} · {series.map(s=>s.title+' '+format(s.values[i])).join(' / ')}</title>
        </rect>
      </g>)}
    </svg>
  </div>;
}

export default function WorkloadCharts({efficiency,projects,range}:{
  efficiency:Analytics['efficiency']; projects:Project[]; range:[dayjs.Dayjs,dayjs.Dayjs]|null;
}) {
  const dates=efficiency.by_date??{}, totals=efficiency.by_project??{};
  const days=Object.keys(dates).sort();
  const start=range?.[0]??dayjs(days[0]), end=range?.[1]??dayjs(days.at(-1));
  const length=days.length?end.startOf('day').diff(start.startOf('day'),'day')+1:0;
  const [daily,setDaily]=useState(length>1);
  const [page,setPage]=useState(1);
  const [selected,select]=useState<number>();
  const pageSize=daily?31:6;
  const projectIds=Object.keys(totals).sort((a,b)=>totals[b].count-totals[a].count);
  const names=new Map(projects.map(p=>[p.id,p.project_name]));
  const total=daily?length:projectIds.length;
  const offset=(page-1)*pageSize;
  const points=Array.from({length:Math.min(total-offset,pageSize)},(_,i)=>{
    if(daily){
      const label=start.add(offset+i,'day').format('YYYY-MM-DD');
      return {label,data:dates[label]??empty};
    }
    const id=projectIds[offset+i];
    return {label:names.get(id)??id,data:totals[id]};
  });
  const active=selected??(daily?points.length-1:0);
  const turn=(n:number)=>{setPage(n);select(undefined);};
  return <Card title="项目工作量与效率" extra={<Segmented aria-label="图表维度" value={daily?'date':'project'}
    options={[{label:'按日期',value:'date'},{label:'按项目',value:'project'}]}
    onChange={value=>{setDaily(value==='date');turn(1);}}/>}>
    {!points.length?<Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="当前范围没有人工操作记录"/>:<>
      <Space wrap style={{width:'100%',justifyContent:'space-between',marginBottom:12}}>
        <Typography.Text strong>{points[active].label}</Typography.Text>
        {total>pageSize && <Pagination size="small" current={page} total={total} pageSize={pageSize}
          showSizeChanger={false} onChange={turn}/>}
      </Space>
      <Row gutter={[16,16]} role="group" aria-label="项目统计图，左右方向键切换数据" tabIndex={0}
        onKeyDown={event=>{
          if(event.key!=='ArrowLeft'&&event.key!=='ArrowRight')return;
          event.preventDefault();
          select(Math.max(0,Math.min(points.length-1,active+(event.key==='ArrowRight'?1:-1))));
        }}>
        {metrics.map(metric=><Col key={metric} xs={24} xl={12}>
          <Plot metric={metric} points={points} daily={daily} active={active} select={select}/>
        </Col>)}
      </Row>
      <Typography.Paragraph type="secondary" style={{margin:'14px 0 0'}}>
        {daily?'按提交日期统计，每天独立去重。选择上方项目可查看单个项目的趋势。':'按所选日期范围统计，每个项目内的图片跨天去重。'}
        悬停或点选图表查看对应数值。
      </Typography.Paragraph>
    </>}
  </Card>;
}
