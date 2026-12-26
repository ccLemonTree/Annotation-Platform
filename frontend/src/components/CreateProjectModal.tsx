import { useId, useRef, useState } from 'react';
import { Alert, Button, Form, Input, Modal, Select, Space } from 'antd';
import { isAxiosError } from 'axios';
import { createProject, type Project, type TaskType } from '../api/projects';
import { appMessage } from '../ui/appFeedback';

export interface CreateProjectModalProps {
  open: boolean;
  onCancel: () => void;
  onSuccess: (project: Project) => void;
}

interface CreateProjectFormValues {
  project_name: string;
  task_type: TaskType;
  labels?: string[];
  classification_mode?: 'single' | 'multi';
}

const TASK_TYPE_OPTIONS: { value: TaskType; label: string; disabled?: boolean }[] = [
  { value: 'detection', label: '目标检测' },
  { value: 'caption', label: '图片描述与属性' },
  { value: 'classification', label: '图片分类' },
  { value: 'vector', label: '向量匹配' },
  { value: 'segmentation', label: '图像分割（暂不支持）', disabled: true },
];

export function CreateProjectModal({ open, onCancel, onSuccess }: CreateProjectModalProps) {
  const formId = useId();
  const [form] = Form.useForm<CreateProjectFormValues>();
  const task = Form.useWatch('task_type', form) ?? 'detection';
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState('');
  const saving = useRef(false);

  const handleClose = () => {
    if (saving.current) return;
    form.resetFields();
    setError('');
    onCancel();
  };

  const handleSubmit = async (values: CreateProjectFormValues) => {
    if (saving.current) return;
    saving.current = true;
    setSubmitting(true);
    setError('');
    try {
      const schema: Record<string, unknown> = { labels: values.labels?.map(label => label.trim()) ?? [] };
      if (['classification', 'caption', 'vector'].includes(values.task_type)) {
        schema.classification_mode = values.task_type === 'classification' && values.classification_mode === 'multi' ? 'multi' : 'single';
      }
      const created = await createProject({
        project_name: values.project_name.trim(),
        task_type: values.task_type,
        label_schema: schema,
      });
      form.resetFields();
      setError('');
      appMessage.success('项目创建成功');
      onSuccess(created);
    } catch (cause) {
      const detail = isAxiosError(cause) ? cause.response?.data?.detail : undefined;
      setError(typeof detail === 'string' ? detail : '创建项目失败，请重试');
    } finally {
      saving.current = false;
      setSubmitting(false);
    }
  };

  return (
    <Modal
      title="新建项目"
      open={open}
      afterOpenChange={visible => {
        if (visible && !document.getElementById(formId)?.contains(document.activeElement)) form.focusField('project_name');
      }}
      destroyOnHidden
      onCancel={handleClose}
      closable={!submitting}
      mask={{ closable: !submitting }}
      width={520}
      footer={
        <Space>
          <Button disabled={submitting} onClick={handleClose}>
            取消
          </Button>
          <Button type="primary" htmlType="submit" form={formId} loading={submitting}>
            创建项目
          </Button>
        </Space>
      }
    >
      <Form id={formId} form={form} layout="vertical" onFinish={handleSubmit}
        disabled={submitting} preserve={false} initialValues={{ task_type: 'detection', classification_mode: 'single' }}>
        <Form.Item
          name="project_name"
          label="项目名称"
          rules={[
            { required: true, whitespace: true, message: '请输入项目名称' },
            { max: 200, message: '项目名称不能超过200个字符' },
          ]}
        >
          <Input aria-label="项目名称" maxLength={200} />
        </Form.Item>

        <Form.Item
          name="task_type"
          label="任务类型"
          tooltip="已有标注、处理结果或关联任务后，无法更改任务类型。"
          rules={[{ required: true, message: '请选择任务类型' }]}
        >
          <Select aria-label="任务类型" options={TASK_TYPE_OPTIONS} />
        </Form.Item>

        {task === 'classification' &&
          <Form.Item name="classification_mode" label="分类方式">
            <Select aria-label="分类方式" options={[{ value: 'single', label: '单选分类' }, { value: 'multi', label: '多标签分类' }]} />
          </Form.Item>}
        {(task === 'classification' || task === 'detection') &&
          <Form.Item name="labels" label="标注类别（选填）" extra="按回车添加类别，也可在上传后通过项目设置补充。"
            rules={[{ validator: (_, labels: string[] = []) => {
              const names = labels.map(label => label.trim());
              return names.every(Boolean) && new Set(names).size === names.length
                ? Promise.resolve() : Promise.reject(new Error('类别不能空白或重复'));
            } }]}>
            <Select aria-label="项目标注类别" mode="tags" open={false} suffixIcon={null} tokenSeparators={[',', '，', '、']} placeholder="例如：汽车、行人" />
          </Form.Item>}

        {error && <Alert type="error" showIcon title={error} />}
      </Form>
    </Modal>
  );
}

export default CreateProjectModal;
