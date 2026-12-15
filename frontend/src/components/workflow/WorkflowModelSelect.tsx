import { Select, Typography } from 'antd';
import { isModelOffline, type ModelService } from '../../api/modelServices';
import type { WorkflowStep } from '../../api/projectWork';

export default function WorkflowModelSelect({step,candidates,onChange,disabled,inline=false}:{
  step:WorkflowStep; candidates:ModelService[]; onChange:(step:WorkflowStep)=>void; disabled?:boolean; inline?:boolean;
}) {
  const requiresPrompt = step.operation==='filter' || step.operation==='quality';
  return <Select
    aria-label={inline?'补标模型':'步骤推理模型'}
    prefix={inline?<Typography.Text type="secondary" style={{marginRight:4}}>补标模型</Typography.Text>:undefined}
    showSearch={{optionFilterProp:'label'}}
    placeholder={inline?'选择检测模型':'请选择已启用的在线模型'}
    style={inline?{width:'min(280px, 68vw)'}:{width:'100%',marginTop:6}}
    disabled={disabled}
    value={step.model_id || undefined}
    notFoundContent={candidates.length?'没有匹配的模型':'暂无可用模型'}
    options={candidates.map(row=>({
      value:row.id, label:row.name+(isModelOffline(row)?' · 离线':''), disabled:isModelOffline(row),
    }))}
    onChange={id=>{
      const next=candidates.find(row=>row.id===id);
      if(!next || isModelOffline(next))return;
      const updated={...step,model_id:id};
      if(next.protocol!=='openai_chat' && next.endpoint!=='/detect/grounding' && !requiresPrompt)updated.prompt='';
      if(next.protocol==='jev_decide'){
        updated.attribute_prompt='';
        updated.review_attributes=false;
      }
      onChange(updated);
    }}
  />;
}
