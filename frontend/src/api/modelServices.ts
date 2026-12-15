import apiClient from './client';
import type { Box } from '../components/detectionEditor';

export const DEFAULT_DETECTION_CONFIDENCE = 0.85;
export const DEFAULT_WORKFLOW_APPROVAL_CONFIDENCE = 0.8;

export type ModelKind = 'detection' | 'caption' | 'llm' | 'embedding' | 'reranker';
export type ModelProtocol = 'model_service' | 'openai_chat' | 'openai_embedding' | 'openai_rerank' | 'jev_decide';
export interface ChatPrompts { caption: string; review: string; match_review?:string; training_analysis?:string }
export interface PromptDefaults extends ChatPrompts { scene: string; attributes?:string; quality?:string; detection_preannotation?:string }
export interface ModelServiceConfig {
  key: string;
  name: string;
  base_url: string;
  endpoint: string;
  protocol: ModelProtocol;
  kind: ModelKind;
  model_name: string;
  enabled: boolean;
  timeout_seconds: number;
  confidence: number;
  iou: number;
  labels: string[];
  label_mapping: Record<string, string>;
  api_key_env?: string;
  chat_prompts?: ChatPrompts;
}
export interface ModelService extends ModelServiceConfig {
  id: string; revision: number;
  has_api_key: boolean;
  connection_check?: {status:'online'|'offline';detail:string;checked_at:string;checked_revision:number}|null;
}
export interface ModelServiceWrite extends ModelServiceConfig {
  api_key?: string;
  clear_api_key?: boolean;
}
export const isModelOffline=(model?:Pick<ModelService,'revision'|'connection_check'>):boolean=>
  model?.connection_check?.status==='offline'&&model.connection_check.checked_revision===model.revision;
export const hasDetectionConfidence = (model?: ModelServiceConfig): boolean =>
  !(model?.protocol === 'model_service' && model.endpoint === '/detect/grounding');
export const hasDetectionNms = (model?: ModelServiceConfig): boolean =>
  hasDetectionConfidence(model) && !model?.endpoint?.endsWith('/sam3') && !model?.endpoint?.endsWith('_sahi');
export function supportsModelPrompt(model?: ModelServiceConfig): boolean {
  return !!model && (model.protocol !== 'model_service' || model.kind === 'detection' && model.endpoint === '/detect/grounding');
}
export interface PredictionResult {
  kind: ModelKind;
  boxes: (Box & { score?: number })[];
  caption?: string;
  embedding_dimensions?: number;
  embedding_preview?: number[];
  model_service_id: string;
  config_revision: number;
  warnings: string[];
}
export type KeypointMode = 'crop_first' | 'full_image';
export type KeypointPrediction = Omit<PredictionResult, 'kind'> & { kind: 'keypoints' };

export async function predictModelKeypoints(id: string, input: {asset_id: string; boxes: Box[]; mode: KeypointMode; prompt: string},
                                            signal?: AbortSignal): Promise<KeypointPrediction> {
  const {data} = await apiClient.post(`/api/model-services/${id}/predict-keypoints`, input, {signal, timeout:0, skipErrorToast:true});
  return {...data, kind:'keypoints'};
}

export type PredictionInput =
  | ({ asset_id: string; image_id?: never } & { prompt?: string })
  | ({ image_id: string; asset_id?: never } & { prompt?: string })
  | { prompt: string; asset_id?: never; image_id?: never };

export async function getModelServices(params?: { kind?: ModelKind; enabled?: boolean }): Promise<ModelService[]> {
  return (await apiClient.get('/api/model-services', { params })).data;
}

export async function getCaptchaModel(): Promise<string | null> {
  return (await apiClient.get('/api/model-services/captcha-model')).data.model_id;
}

export async function saveCaptchaModel(model_id: string | null): Promise<string | null> {
  return (await apiClient.put('/api/model-services/captcha-model', {model_id})).data.model_id;
}

export async function getWorkflowModel(): Promise<string | null> {
  return (await apiClient.get('/api/model-services/workflow-model')).data.model_id;
}

export async function saveWorkflowModel(model_id: string | null): Promise<string | null> {
  return (await apiClient.put('/api/model-services/workflow-model', { model_id })).data.model_id;
}
export async function getPromptDefaults(): Promise<PromptDefaults> {
  return (await apiClient.get('/api/model-services/prompt-defaults')).data;
}
export async function createModelService(config: ModelServiceWrite): Promise<ModelService> {
  return (await apiClient.post('/api/model-services', config)).data;
}
export async function updateModelService(id: string, config: ModelServiceWrite): Promise<ModelService> {
  return (await apiClient.put(`/api/model-services/${id}`, config)).data;
}
export async function deleteModelService(id: string): Promise<void> {
  await apiClient.delete(`/api/model-services/${id}`);
}
export async function addDefaultModelServices(): Promise<ModelService[]> {
  return (await apiClient.post('/api/model-services/defaults')).data;
}
export async function testModelService(id: string): Promise<{ ok: boolean; detail: string; models?: string[] }> {
  return (await apiClient.post(`/api/model-services/${id}/test`, undefined, { timeout: 185000, skipErrorToast: true })).data;
}
export async function predictModelService(id: string, input: PredictionInput, signal?: AbortSignal): Promise<PredictionResult> {
  if (input.asset_id && input.image_id) throw new Error('请选择且只选择一个图片 ID');
  if (!input.asset_id && !input.image_id && !input.prompt?.trim()) throw new Error('请选择图片或输入试运行提示词');
  return (await apiClient.post(`/api/model-services/${id}/predict`, input, { timeout: 185000, signal })).data;
}
