import apiClient, { API_BASE_URL } from './client';

export type WorkActivity = 'annotation' | 'review';
export interface WorkSession {session_id:string; sequence:number}
export interface ActivityHeartbeat extends WorkSession {
  project_id: string; asset_id: string; activity: WorkActivity;
  started_at: string; ended_at: string;
}
export interface ActivityReceipt { duplicate: boolean; accepted_seconds: number }
export type OperationKind = 'review'|'combined'|'annotation';
export interface Effort {
  count:number; images:number; approved:number; rejected:number; untracked:number;
  measured_count:number; measured_seconds:number; estimated_count:number; estimated_seconds:number;
}
export type Operations = Record<OperationKind,Effort>;
export type ChartEffort = Omit<Effort,'approved'|'rejected'|'untracked'>;
interface ChartSeries {
  by_date: Record<string,ChartEffort>;
  by_project: Record<string,ChartEffort>;
}
export interface EfficiencyUser extends ChartSeries {
  operations: Operations | null;
  processed_images: number;
  user_id: number; username: string; active_seconds: number | null;
  annotation_seconds: number | null; review_seconds: number | null;
  annotation_images: number; review_images: number; annotation_events: number; review_events: number;
  approved_events: number; rejected_events: number;
  timed_annotation_events: number; timed_review_events: number;
  annotation_per_hour: number | null; review_per_hour: number | null;
}
export interface Analytics {
  quality: {
    total: number; approved: number; rejected: number; pending: number; negative_samples: number;
    sources: { manual: number; model: number; unknown: number; imported?: number; batch?: number; reuse?: number };
    review_origins: { human: number; automatic: number; imported?: number; unknown: number };
    process_pass_rate: number | null;
    categories: { label: string; boxes: number; assets: number }[];
  };
  workload: {
    human_processed_images: number; human_annotation_images: number; human_review_images: number; human_annotation_events: number; automatic_annotation_events: number;
    human_review_events: number; automatic_review_events: number; rework_events: number; unknown_events: number; import_events: number; batch_events: number;
  };
  efficiency: ChartSeries & {
    project_names?: Record<string,string>;
    operations: Operations;
    timing_status: 'collected' | 'not_collected'; active_seconds: number | null;
    annotation_seconds: number | null; review_seconds: number | null;
    timed_annotation_events: number; timed_review_events: number;
    annotation_per_hour: number | null; review_per_hour: number | null; users: EfficiencyUser[];
  };
  definitions: { quality: string; workload: string; timing: string; efficiency: string };
}
export interface AnalyticsFilters { section?: 'quality'|'workload'; project_id?: string; start?: string; end?: string; utc_offset_minutes?:number }

export async function getAnalytics(params: AnalyticsFilters, signal?: AbortSignal): Promise<Partial<Analytics>> {
  return (await apiClient.get('/api/analytics', { params, signal, timeout:60000, skipErrorToast:true })).data;
}

export async function postActivity(data: ActivityHeartbeat): Promise<ActivityReceipt> {
  // keepalive also delivers the final short interval on navigation/pagehide.
  const response = await fetch(`${API_BASE_URL}/api/analytics/activity`, {
    method: 'POST', keepalive: true,
    headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${localStorage.getItem('token') || ''}` },
    body: JSON.stringify(data),
  });
  if (!response.ok) throw new Error('活跃计时未保存');
  return response.json();
}
