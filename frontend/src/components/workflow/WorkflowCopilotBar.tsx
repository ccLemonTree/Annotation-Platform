import { useEffect, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { Alert, Button, Input, Select, Space, Typography } from 'antd';
import { ThunderboltOutlined, UndoOutlined } from '@ant-design/icons';
import { isAxiosError } from 'axios';
import { getWorkflowModel, isModelOffline, type ModelService } from '../../api/modelServices';
import {
  aiChatWorkflow,
  type WorkflowAiChatMessage,
  type WorkflowAiChatMode,
  type WorkflowAiPlan,
  type WorkflowConfig,
} from '../../api/projectWork';

const QUICK_PROMPTS = [
  '生成流程：只对未标注的裁剪图换一个检测模型补标，保留已有标注和已审核负样本。',
  '裁剪后识别关键点和原图识别有什么区别？帮我写一段人员关键点提示词。',
  '生成流程：检测并裁剪人员，将原图已有标注映射到切图，至少保留框面积的 80%。',
  '生成流程：检测并裁剪人员，按已戴安全帽、未戴安全帽标注头部框，再由 AI 独立审核类别和框。',
  '生成流程：检测并裁剪人员，分析是否佩戴安全帽，二次复核佩戴属性。',
  '生成流程：预标注原图中的人员检测框，清除贴边小框，再执行裁剪后关键点预标注。',
  '生成流程：过滤过暗和模糊的图片，按项目类别做分类预标注，再按类别分流。',
];

const errorText = (error: unknown) =>
  isAxiosError(error) && typeof error.response?.data?.detail === 'string'
    ? error.response.data.detail
    : 'AI 编排请求失败，请检查编排模型状态或稍后重试';

export default function WorkflowCopilotBar({
  projectId,
  models,
  currentWorkflow,
  disabled,
  canUndo,
  onApply,
  onUndo,
}: {
  projectId?: string;
  models: ModelService[];
  currentWorkflow: WorkflowConfig & {image_kind?:string};
  disabled?: boolean;
  canUndo?: boolean;
  onApply: (result: WorkflowAiPlan) => void;
  onUndo?: () => void;
}) {
  const llmOptions = useMemo(
    () => models.filter(m => m.enabled !== false && m.protocol === 'openai_chat' && ['llm', 'caption'].includes(m.kind)),
    [models],
  );
  const [selectedModelId, setSelectedModelId] = useState<string>();
  const [prompt, setPrompt] = useState('');
  const [mode, setMode] = useState<WorkflowAiChatMode>('auto');
  const [expanded, setExpanded] = useState(true);
  const [messages, setMessages] = useState<(WorkflowAiChatMessage & { workflow?: WorkflowAiPlan })[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const logRef = useRef<HTMLDivElement>(null);
  const requestRef = useRef<AbortController | null>(null);
  const applyRef = useRef(onApply);
  const hasOnlineModel = llmOptions.some(m => !isModelOffline(m));

  useEffect(() => {
    applyRef.current = onApply;
  }, [onApply]);

  useEffect(() => () => requestRef.current?.abort(), []);

  useEffect(() => {
    const log = logRef.current;
    if (expanded && log) log.scrollTop = log.scrollHeight;
  }, [messages, busy, expanded]);

  useEffect(() => {
    let active = true;
    getWorkflowModel()
      .then(savedId => {
        if (!active) return;
        if (savedId && llmOptions.some(m => m.id === savedId && !isModelOffline(m))) {
          setSelectedModelId(savedId);
        } else {
          const preferred =
            llmOptions.find(m => m.kind === 'llm' && !isModelOffline(m)) ||
            llmOptions.find(m => !isModelOffline(m));
          if (preferred) setSelectedModelId(preferred.id);
        }
      })
      .catch(() => {
        if (!active) return;
        const preferred = llmOptions.find(m => !isModelOffline(m));
        if (preferred) setSelectedModelId(preferred.id);
      });
    return () => { active = false; };
  }, [llmOptions]);

  const send = async () => {
    const trimmed = prompt.trim();
    if (disabled || !trimmed || requestRef.current || !hasOnlineModel) return;
    const userMessage = { role: 'user', content: trimmed } as const;
    const controller = new AbortController();
    requestRef.current = controller;
    setBusy(true);
    setError('');
    try {
      const res = await aiChatWorkflow(projectId, {
        messages: [...messages.slice(-18).map(({ role, content }) => ({ role, content: content.slice(0, 4000) })), userMessage],
        model_id: selectedModelId || null,
        current_workflow: currentWorkflow,
        mode,
      }, controller.signal);
      if (controller.signal.aborted) return;
      const workflow = res.action === 'apply_workflow' ? res.workflow : undefined;
      if (workflow) applyRef.current(workflow);
      setMessages(history => [...history, userMessage, { role: 'assistant', content: res.reply, workflow }]);
      setPrompt('');
    } catch (cause) {
      if (!controller.signal.aborted) setError(errorText(cause));
    } finally {
      requestRef.current = null;
      if (!controller.signal.aborted) setBusy(false);
    }
  };

  return (
    <section className="wf-copilot-bar" aria-label="AI 助手">
      <div className="wf-copilot-header">
        <div className="wf-copilot-badge">
          <ThunderboltOutlined />
          <span>AI 助手</span>
          <Typography.Text type="secondary">多轮对话 · 咨询方案 / 自动生成工作流</Typography.Text>
        </div>
        <Space wrap size="small">
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>编排模型：</Typography.Text>
          {llmOptions.length > 0 ? (
            <Select
              size="small"
              aria-label="选择 AI 编排模型"
              style={{ width: 220 }}
              value={selectedModelId}
              disabled={disabled || busy}
              onChange={setSelectedModelId}
              options={llmOptions.map(m => ({
                value: m.id,
                disabled: isModelOffline(m),
                label: `${m.name}${m.kind === 'llm' ? ' · 文本/代码' : ' · 视觉对话'}${isModelOffline(m) ? '（离线）' : ''}`,
              }))}
            />
          ) : (
            <Typography.Text type="warning" style={{ fontSize: 12 }}>
              未配置可用编排模型，<Link to={projectId ? `/models?project_id=${projectId}` : '/models'}>前往模型管理添加 →</Link>
            </Typography.Text>
          )}
          <Select
            size="small"
            aria-label="AI 编排模式"
            style={{ width: 230 }}
            value={mode}
            disabled={disabled || busy}
            onChange={setMode}
            options={[
              { value: 'auto', label: '智能对话（自动判断聊天或生成）' },
              { value: 'generate', label: '全新生成整图' },
              { value: 'refine', label: '在当前图上修改' },
            ]}
          />
          {canUndo && onUndo && (
            <Button size="small" icon={<UndoOutlined />} disabled={disabled || busy} onClick={onUndo}>
              撤回 AI 修改
            </Button>
          )}
          <Button size="small" disabled={busy || (!messages.length && !error)} onClick={() => {
            setMessages([]);
            setPrompt('');
            setError('');
          }}>
            清空对话
          </Button>
          <Button size="small" aria-expanded={expanded} onClick={() => setExpanded(value => !value)}>
            {expanded ? '折叠对话' : '展开对话'}
          </Button>
        </Space>
      </div>

      {expanded && <>
        {(messages.length > 0 || busy) && (
          <div className="wf-copilot-log" role="log" aria-label="对话消息" ref={logRef}>
            {messages.map(({ role, content, workflow }, index) => (
              <div key={index} className={`wf-copilot-message wf-copilot-message-${role}`}>
                <Typography.Text strong>{role === 'user' ? '你' : 'AI 助手'}</Typography.Text>
                <div className="wf-copilot-reply">{content}</div>
                {workflow && (
                  <div className="wf-copilot-plan">
                    <Typography.Text strong>{workflow.name} · {workflow.steps.length} 个节点</Typography.Text>
                    <div className="wf-copilot-reply">{workflow.summary}</div>
                    {workflow.warnings.length > 0 && (
                      <ul className="wf-copilot-warnings">
                        {workflow.warnings.map((warning, i) => <li key={i}>{warning}</li>)}
                      </ul>
                    )}
                    <Button size="small" disabled={disabled || busy} onClick={() => onApply(workflow)}>
                      再次应用此方案
                    </Button>
                  </div>
                )}
              </div>
            ))}
            {busy && (
              <>
                <div className="wf-copilot-message wf-copilot-message-user">
                  <Typography.Text strong>你</Typography.Text>
                  <div className="wf-copilot-reply">{prompt.trim()}</div>
                </div>
                <div className="wf-copilot-message">AI 助手正在回复…</div>
              </>
            )}
          </div>
        )}
        <Space.Compact style={{ width: '100%' }}>
          <Input.TextArea
            aria-label="向 AI 助手提问或描述工作流需求"
            value={prompt}
            maxLength={4000}
            disabled={disabled || busy}
            onChange={e => setPrompt(e.target.value)}
            onKeyDown={e => {
              if (!e.nativeEvent.isComposing && (e.ctrlKey || e.metaKey) && e.key === 'Enter') {
                e.preventDefault();
                void send();
              }
            }}
            placeholder="询问节点参数、讨论数据清洗，或描述要生成和调整的流程（Ctrl + Enter 发送）"
            autoSize={{ minRows: 2, maxRows: 4 }}
            style={{ borderTopRightRadius: 0, borderBottomRightRadius: 0 }}
          />
          <Button
            type="primary"
            loading={busy}
            disabled={disabled || !prompt.trim() || !hasOnlineModel}
            onClick={() => void send()}
            style={{ height: 'auto', minWidth: 112 }}
          >
            发送
          </Button>
        </Space.Compact>

        <div className="wf-copilot-prompts">
          <Typography.Text type="secondary" style={{ fontSize: 12, lineHeight: '24px' }}>试试这些</Typography.Text>
          {QUICK_PROMPTS.map(sample => (
            <button
              key={sample}
              type="button"
              className="wf-prompt-chip"
              title={sample}
              disabled={disabled || busy}
              onClick={() => setPrompt(sample)}
            >
              {sample.length > 30 ? sample.slice(0, 30) + '…' : sample}
            </button>
          ))}
        </div>

        {error && <Alert type="error" showIcon title={error} closable onClose={() => setError('')} style={{ marginTop: 10 }} />}
      </>}
    </section>
  );
}
