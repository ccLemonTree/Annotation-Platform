import type { ReactNode } from 'react';
import { Select, Space, Typography } from 'antd';
import { annotationFilters, noBoxes, type AnnotationFilter, type KeypointStatus } from '../../api/assets';
import type { WorkflowInputFilter } from '../../api/projectWork';
import type { Project } from '../../api/projects';
import AnnotationLabelFilter from '../AnnotationLabelFilter';

export default function WorkflowInputFields({project,value,onChange,disabled,children,showingModelPicker=false}:{
  children?:ReactNode; showingModelPicker?:boolean;
  project?:Project; value:WorkflowInputFilter; onChange:(filter:WorkflowInputFilter)=>void; disabled:boolean;
}) {
  const status=value.status??'all';
  const detection=!project || project.task_type==='detection';
  const retry=status==='ai_empty'||status==='unannotated_or_ai_empty';
  return <Space orientation="vertical" size={6} style={{width:'100%'}}>
    <Space wrap>
      <Select<AnnotationFilter> aria-label="输入标注状态" listHeight={340} prefix={<Typography.Text type="secondary" style={{marginRight:4}}>状态</Typography.Text>} value={status} disabled={disabled} style={{minWidth:220}}
        options={Object.entries(annotationFilters).filter(([key])=>detection||!['ai_empty','negative','unannotated_or_ai_empty'].includes(key))
          .map(([key,label])=>({value:key as AnnotationFilter,label}))}
        onChange={next=>onChange(noBoxes(next)?{status:next}:{...value,status:next})}/>
      {!noBoxes(status) && <>
        <AnnotationLabelFilter schema={project?.label_schema} value={value.label} disabled={disabled}
          onChange={label=>onChange({...value,label})}/>
        {(!project || !!project.label_schema?.keypoints?.length || value.keypoint_status && value.keypoint_status!=='all') &&
          <Select<KeypointStatus> aria-label="输入关键点状态" disabled={disabled} value={value.keypoint_status??'all'} style={{minWidth:155}}
            options={[{value:'all',label:'全部关键点状态'},{value:'with_keypoints',label:'关键点已标齐'},{value:'missing_keypoints',label:'缺少关键点'}]}
            onChange={keypoint_status=>onChange({...value,keypoint_status})}/>}
      </>}
      {children}
    </Space>
    {(retry||status==='unannotated') && <Typography.Text type="secondary">
      {status==='unannotated_or_ai_empty'?'处理未标注图片和待审核的 AI 空框，保留人工及已审核负样本。':
        retry?'只重试待审核的 AI 空框，保留人工及已审核负样本。':'仅处理尚无标注的图片，已有负样本不参与。'}
      {detection && !showingModelPicker && '如需补标，请在画布中配置「目标检测预标注」节点。'}
    </Typography.Text>}
  </Space>;
}
