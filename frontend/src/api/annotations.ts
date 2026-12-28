import { isAxiosError } from 'axios';
import {invalidateProject} from './projects';
// 标注管理API
import apiClient from './client';
export type AnnotationKind = 'detection'|'image';

export interface LabelRemovalPreview {
  project_id:string;project_name:string;label:string;scope:'all'|'crops';total_images:number;
  affected_images:number;removed_boxes:number;empty_images:number;reviewed_images:number;preview_token:string;
}
export const previewProjectLabelRemoval=async(projectId:string,label:string):Promise<LabelRemovalPreview>=>
  (await apiClient.post(`/api/projects/${projectId}/annotations/remove-label/preview`,{label})).data;
export const removeProjectLabel=async(projectId:string,preview:LabelRemovalPreview):Promise<LabelRemovalPreview>=>{
  const result=(await apiClient.post(`/api/projects/${projectId}/annotations/remove-label`,{label:preview.label,preview_token:preview.preview_token},{timeout:300000})).data;
  invalidateProject(projectId);
  return result;
};

export interface Annotation {
  id: string;
  asset_id: string;
  asset_original_name?: string | null;
  asset_source_type?: string | null;
  annotator_id: number | null;
  reviewer_id: number | null;
  annotation_source: string | null;
  annotation_data: any;
  version: number;
  is_latest: boolean;
  review_status: 'pending' | 'approved' | 'rejected';
  review_by_kind?: Partial<Record<AnnotationKind, Annotation['review_status']>> | null;
  review_comment?: string;
  reviewed_at?: string;
  created_at: string;
  updated_at: string;
}

interface ReviewGuard {
  work_session?: import('./analytics').WorkSession;
  claim_token?: string;
  expected_status?: Annotation['review_status'];
}

export interface AnnotationCreate extends ReviewGuard {
  asset_id: string;
  annotation_data: any;
  base_version?: number;
  kind?: AnnotationKind;
}

export interface AnnotationUpdate extends ReviewGuard {
  annotation_data: any;
  base_version: number;
  kind?: AnnotationKind;
}

export type Reservation = {asset_id:string; verified_job_id?:string; token:string; preview_id?:string|null; history?:Annotation[]};
export type NextClaim = Reservation | {asset_id:null};
export interface AnnotationReview extends ReviewGuard {
  next_queue?: Record<string,unknown>;
  pending_only?: boolean;
  approved: boolean;
  review_comment?: string;
  kind?: AnnotationKind;
}

export const annotationReviewStatus=(annotation:Annotation,kind?:AnnotationKind)=>kind?annotation.review_by_kind?.[kind]??annotation.review_status:annotation.review_status;

export interface PaginatedResponse<T> {
  items: T[];
  total: number;
  page: number;
  page_size: number;
}

// 获取标注列表
export const getAnnotations = async (params?: {
  asset_id?: string;
  project_id?: string;
  scope?: 'all' | 'annotation';
  latest_only?: boolean;
  summary_only?: boolean;
  after_id?: string;
  review_status?: string;
  reviewer_id?: number;
  q?: string;
  label?: string;
  annotation_source?: string;
  kind?: AnnotationKind|'all';
  ai_pending?: boolean;
  work_job_id?: string;
  image_kind?: 'all'|'originals'|'crops';
  page?: number;
  page_size?: number;
}, signal?: AbortSignal): Promise<PaginatedResponse<Annotation>> => {
  const response = await apiClient.get('/api/annotations', { params, signal });
  return response.data;
};

// Only replay reads. A lost response to a save or review may already have committed.
export const historyPageSize = 20;
export async function readAnnotationHistory(assetId: string, signal?: AbortSignal, page?:number) {
  const request = () => apiClient.get<PaginatedResponse<Annotation>>('/api/annotations', {
    params: { asset_id: assetId, latest_only: !page, summary_only: page ? true : undefined, page, page_size: page ? historyPageSize : 1 },
    signal, timeout: 10000, skipErrorToast: true,
  });
  try {
    return (await request()).data;
  } catch (error) {
    if (signal?.aborted || !isAxiosError(error) || error.code === 'ERR_CANCELED') throw error;
    const status = error.response?.status;
    if (status && status !== 408 && status < 500) throw error;
    await new Promise(resolve => setTimeout(resolve, 600));
    signal?.throwIfAborted();
    return (await request()).data;
  }
}

export function annotationAccessError(error: unknown) {
  if (!isAxiosError(error)) return;
  if (error.response?.status === 404)
    return '无法访问图片或标注。请确认图片仍在项目中，并联系管理员检查项目分配。';
  if (error.response?.status === 403) {
    const detail = error.response.data?.detail;
    return typeof detail === 'string' && detail ? detail : '当前账号无权执行此操作，请联系管理员确认权限。';
  }
}

export function historyError(error: unknown, subject = '标注') {
  const access = annotationAccessError(error);
  if (access) return access;
  if (isAxiosError(error)) {
    const status = error.response?.status;
    if (error.code === 'ECONNABORTED' || error.code === 'ETIMEDOUT' || status === 408 || status === 504)
      return `${subject}读取超时，请重试。`;
    if (status === 422) return '图片链接无效，请返回标注项目重新选择图片。';
    if (status) return `${subject}读取失败（HTTP ${status}），请重试。`;
  }
  return `${subject}读取失败，请检查网络后重试。`;
}

// 创建标注
export const createAnnotation = async (
  data: AnnotationCreate
): Promise<Annotation> => {
  const response = await apiClient.post('/api/annotations', data);
  return response.data;
};

// 获取标注详情
export const getAnnotation = async (annotationId: string, signal?:AbortSignal): Promise<Annotation> => {
  const response = await apiClient.get(`/api/annotations/${annotationId}`, {signal});
  return response.data;
};

// 更新标注
export const updateAnnotation = async (
  annotationId: string,
  data: AnnotationUpdate
): Promise<Annotation> => {
  const response = await apiClient.put(`/api/annotations/${annotationId}`, data);
  return response.data;
};

// 删除标注
export const deleteAnnotation = async (annotationId: string): Promise<void> => {
  await apiClient.delete(`/api/annotations/${annotationId}`);
};

// 审核标注
export const reviewAnnotation = async (
  annotationId: string,
  data: AnnotationReview
): Promise<Annotation & {next_claim?: NextClaim}> => {
  const response = await apiClient.post(
    `/api/annotations/${annotationId}/review`,
    data
  );
  return response.data;
};

export type LastDecision = {
  event_id: string; annotation_id: string; asset_id: string; name: string;
  action: 'approve' | 'reject'; reviewed_at: string; restore: 'pending' | 'approved' | 'rejected';
};

export async function lastDecision(projectId: string) {
  return (await apiClient.get<LastDecision | null>('/api/annotations/review/last', {
    params: {project_id: projectId},
  })).data;
}

export async function undoDecision(projectId: string, decision: LastDecision) {
  await apiClient.post(`/api/annotations/${decision.annotation_id}/undo-review`, null, {
    params: {event_id: decision.event_id},
  });
  invalidateProject(projectId);
}

// 批量审核标注
export const batchReviewAnnotations = async (data: {
  annotation_ids: string[];
  review_status: string;
  review_comment?: string;
}): Promise<{ success: boolean; affected_count: number; message: string }> => {
  const action = data.review_status === 'approved' ? 'approve' : 'reject';
  const response = await apiClient.post(`/api/batch/annotations/${action}`, data.annotation_ids, { params: { reason: data.review_comment } });
  return response.data;
};
