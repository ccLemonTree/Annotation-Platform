import { useEffect, useState } from 'react';
import { Alert, Button, Modal, Select } from 'antd';
import { getCurrentUser } from '../../src/api/auth';
import { getCaptchaModel, getModelServices, saveCaptchaModel, type ModelService } from '../../src/api/modelServices';
import { appMessage } from '../../src/ui/appFeedback';

export default function CaptchaModelButton() {
  const [admin, setAdmin] = useState(false);
  const [open, setOpen] = useState(false);
  const [models, setModels] = useState<ModelService[]>([]);
  const [saved, setSaved] = useState<string | null>();
  const [selected, setSelected] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    getCurrentUser().then(user => setAdmin(user.role === 'admin')).catch(() => setAdmin(false));
  }, []);
  if (!admin) return null;

  const show = async () => {
    setBusy(true);
    try {
      const [rows, id] = await Promise.all([getModelServices({ kind: 'caption', enabled: true }), getCaptchaModel()]);
      setModels(rows.filter(row => row.enabled && row.kind === 'caption' && row.protocol === 'openai_chat'));
      setSaved(id);
      setSelected(id);
      setOpen(true);
    } finally { setBusy(false); }
  };
  const save = async () => {
    setBusy(true);
    try {
      await saveCaptchaModel(selected);
      setOpen(false);
      appMessage.success('已保存，下次平台登录时生效');
    } finally { setBusy(false); }
  };
  const unavailable = selected && !models.some(model => model.id === selected);
  return <>
    <Button loading={busy && !open} onClick={() => void show().catch(() => {})}>验证码模型</Button>
    <Modal title="验证码识别模型" open={open} okText="保存" cancelText="取消" confirmLoading={busy}
      okButtonProps={{ disabled: selected === saved || !!unavailable }} onCancel={() => !busy && setOpen(false)}
      onOk={() => void save().catch(() => {})}>
      <p>本租户所有平台登录共用此设置。清空后使用系统默认模型。</p>
      {unavailable && <Alert type="warning" showIcon title="原模型已停用或不可用，请重新选择或清空" />}
      <Select aria-label="验证码识别模型" style={{width:'100%'}} disabled={busy} allowClear showSearch
        optionFilterProp="label" placeholder="系统默认模型" value={selected}
        onChange={value => setSelected(value ?? null)}
        options={models.map(model => ({ value:model.id, label:model.name }))} />
      <p>如需添加模型或修改地址和密钥，请前往<a href="/models" target="_blank" rel="noopener noreferrer">模型管理</a>。</p>
    </Modal>
  </>;
}
