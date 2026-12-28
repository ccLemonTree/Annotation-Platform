import {useState} from 'react';
import {App, Button, Modal, Typography} from 'antd';
import {lastDecision, undoDecision, type LastDecision} from '../api/annotations';
import AssetImage from './AssetImage';

const states = {pending:'待审核', approved:'已通过', rejected:'已驳回'};

export default function UndoReview({projectId, disabled, onDone}: {
  projectId: string; disabled?: boolean; onDone: (assetId: string) => void;
}) {
  const {message} = App.useApp();
  const [decision, setDecision] = useState<LastDecision>();
  const [busy, setBusy] = useState(false);
  async function open() {
    setBusy(true);
    try {
      const recent = await lastDecision(projectId);
      if (recent) setDecision(recent);
      else message.info('本项目没有可撤销的最近审核');
    } catch { /* API client reports the error. */ }
    finally { setBusy(false); }
  }
  async function confirm() {
    if (!decision || busy || disabled) return;
    setBusy(true);
    try {
      await undoDecision(projectId, decision);
      message.success('已恢复为' + states[decision.restore]);
      onDone(decision.asset_id);
    } catch { /* A changed decision requires a fresh preview. */ }
    finally { setDecision(undefined); setBusy(false); }
  }
  return <>
    <Button disabled={disabled} loading={busy && !decision} onClick={open}>撤销上一次审核</Button>
    {decision && <Modal open title="撤销我在本项目的上一次审核" okText="确认撤销" cancelText="取消"
      onOk={confirm} onCancel={()=>setDecision(undefined)} confirmLoading={busy}
      okButtonProps={{disabled}} closable={!busy} keyboard={!busy} mask={{closable:false}}>
      <AssetImage assetId={decision.asset_id} alt={decision.name} preview={false} width="100%" height={220} style={{objectFit:'contain'}} />
      <Typography.Paragraph style={{overflowWrap:'anywhere'}}>{decision.name}</Typography.Paragraph>
      <p>{new Date(decision.reviewed_at).toLocaleString('zh-CN')} · {decision.action==='approve'?'审核通过':'驳回'}</p>
      <p>将恢复为「{states[decision.restore]}」，保留已保存的标注和审核历史。</p>
    </Modal>}
  </>;
}
