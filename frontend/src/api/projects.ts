// 项目管理API
import apiClient from './client';

export interface PreannotationBatch {
  id: string;
  name: string | null;
  operation: 'preannotate' | 'preannotate_keypoints' | 'plate_ocr';
  created_at: string;
}

export async function getPreannotationBatches(projectId: string) {
  return (await apiClient.get<PreannotationBatch[]>(`/api/projects/${projectId}/preannotation-batches`)).data;
}

export type TaskType = 'detection' | 'classification' | 'segmentation' | 'caption' | 'vector';
export type ProjectStatus = 'draft' | 'active' | 'completed' | 'archived';

export type ProjectLabelSchema = Record<string, unknown> & { keypoints?: string[] };

export interface Project {
  id: string;
  tenant_id: number;
  project_name: string;
  task_type: TaskType;
  description: string | null;
  label_schema: ProjectLabelSchema | null;
  status: ProjectStatus;
  total_assets: number;
  annotated_count: number;
  reviewed_count: number;
  queue_counts?: { total_assets: number; annotated_count: number; reviewed_count: number; excluded_count: number };
  created_at: string;
  updated_at: string;
}
export const missingLabels = (project: Project) => ['detection', 'classification'].includes(project.task_type)
  && !(Array.isArray(project.label_schema?.labels) && project.label_schema.labels.some(Boolean));

// Background refreshes return JSON. Compare the whole row because actions also read the label schema.
export function reuseProjectRows(previous: Project[], incoming: Project[]) {
  const rows = incoming.map((item, i) => {
    const old = previous[i];
    return old?.id === item.id && JSON.stringify(old) === JSON.stringify(item) ? old : item;
  });
  return rows.length === previous.length && rows.every((row, i) => row === previous[i]) ? previous : rows;
}

export interface ProjectCreate {
  project_name: string;
  task_type?: TaskType;
  description?: string;
  label_schema?: ProjectLabelSchema;
}
export interface ProjectUpdate {
  convert_plate_ocr?: boolean;
  project_name?: string;
  task_type?: TaskType;
  description?: string;
  label_schema?: ProjectLabelSchema | null;
  status?: ProjectStatus;
  label_renames?: Record<string, string>;
  base_label_schema?: ProjectLabelSchema | null;
}
export interface PaginatedResponse<T> {
  items: T[];
  total: number;
  page: number;
  page_size: number;
}
export const getProjects = async (params?: {page?: number; page_size?: number; task_type?: TaskType; status?: ProjectStatus; q?: string; include_queue_counts?: boolean},signal?:AbortSignal): Promise<PaginatedResponse<Project>> => {
  return (await apiClient.get('/api/projects', {params,signal})).data;
};
export const createProject = async (data: ProjectCreate): Promise<Project> => (await apiClient.post('/api/projects', data)).data;
const projectCache=new Map<string,{project?:Project;expires:number;request:Promise<Project>}>();
const projectKey=(id:string)=>`${globalThis.localStorage?.getItem('token')??''}:${id}`;

export function invalidateProject(id:string) {
  projectCache.delete(projectKey(id));
}

export function getCachedProject(id:string) {
  const entry=projectCache.get(projectKey(id));
  return entry&&entry.expires>Date.now()?entry.project:undefined;
}

export function getProject(id:string):Promise<Project> {
  const key=projectKey(id), cached=projectCache.get(key);
  if(cached&&cached.expires>Date.now())return cached.request;
  const entry:{project?:Project;expires:number;request:Promise<Project>}={expires:Infinity,
    request:apiClient.get<Project>(`/api/projects/${id}`).then(({data})=>{
      entry.project=data;entry.expires=Date.now()+15000;
      return data;
    }).catch(error=>{if(projectCache.get(key)===entry)projectCache.delete(key);throw error;})};
  projectCache.delete(key);
  projectCache.set(key,entry);
  if(projectCache.size>40)projectCache.delete(projectCache.keys().next().value!);
  return entry.request;
}

function cacheUpdatedProject(id:string,project:Project) {
  const key=projectKey(id);
  projectCache.delete(key);
  projectCache.set(key,{project,expires:Date.now()+15000,request:Promise.resolve(project)});
  if(projectCache.size>40)projectCache.delete(projectCache.keys().next().value!);
  return project;
}
export type DatasetScope = {work_job_id?:string; image_kind:'all'|'originals'|'crops'};
export function datasetScope(params:URLSearchParams):DatasetScope {
  const kind=params.get('image_kind');
  return {work_job_id:params.get('work_job_id')||undefined,image_kind:kind==='originals'||kind==='crops'?kind:'all'};
}
export function datasetScopeParams(params:URLSearchParams) {
  const scope=new URLSearchParams();
  const {work_job_id,image_kind}=datasetScope(params);
  if(work_job_id)scope.set('work_job_id',work_job_id);
  if(image_kind!=='all')scope.set('image_kind',image_kind);
  return scope;
}
export function scopeDescription(scope:DatasetScope) {
  const source=scope.work_job_id?`工作流结果 · ${scope.work_job_id.slice(0,8)}`:'全部项目图片';
  return source+' · '+({all:'按项目标注范围',originals:'仅原图',crops:'仅裁剪图'}[scope.image_kind]);
}
export type AnnotationStats = Pick<Project,'total_assets'|'annotated_count'|'reviewed_count'> & {
  pending_count:number; rejected_count:number; excluded_count?:number; unmapped_count?:number; unmapped_asset_id?:string|null;
};
export async function getAnnotationStats(id:string,scope:DatasetScope,signal?:AbortSignal,forExport=false):Promise<AnnotationStats> {
  const {data}=await apiClient.get<AnnotationStats & Partial<DatasetScope>>(`/api/projects/${id}/stats`,
    {params:{scope:forExport?'export':'annotation',...scope},signal,skipErrorToast:true});
  if ((data.work_job_id||undefined)!==scope.work_job_id || (data.image_kind??'all')!==scope.image_kind)
    throw Error('图片范围不匹配');
  return data;
}
export type ScopeStep={id:string;workflow_id:string;intermediate:boolean;model_name?:string;name:string|null;operation:string;title:string|null;step:number|null;created_at:string};
export async function getAnnotationScopes(id:string,signal:AbortSignal) {
  return (await apiClient.get<ScopeStep[]>(`/api/projects/${id}/annotation-scopes`,{signal,skipErrorToast:true})).data;
}
export const updateProject = async (id:string,data:ProjectUpdate,config?:{timeout?:number;skipErrorToast?:boolean}):Promise<Project> =>
  cacheUpdatedProject(id,(await apiClient.put<Project>(`/api/projects/${id}`,data,config)).data);
export const addProjectLabels = async (id:string,labels:string[]):Promise<Project> =>
  cacheUpdatedProject(id,(await apiClient.post<Project>(`/api/projects/${id}/labels`,{labels},{skipErrorToast:true})).data);
export const getProjectUsedLabels = async (id: string): Promise<{ labels: string[] }> =>
  (await apiClient.get(`/api/projects/${id}/used-labels`, { skipErrorToast: true })).data;
export interface YoloMappingBatch { batch_id:string|null; images:number; latest_at:string; classes:{id:number;boxes:number}[] }
export const getYoloMappingBatches = async (id:string):Promise<YoloMappingBatch[]> =>
  (await apiClient.get(`/api/projects/${id}/yolo-class-mapping`,{skipErrorToast:true})).data;
export const mapYoloClasses = async (id:string,batchId:string|null,classLabels:Record<number,string>):Promise<{updated_images:number;updated_boxes:number}> => {
  const {data}=await apiClient.post(`/api/projects/${id}/yolo-class-mapping`,{batch_id:batchId,class_labels:classLabels},{skipErrorToast:true,timeout:0});
  invalidateProject(id);
  return data;
};
export const deleteProject = async (id: string): Promise<void> => { await apiClient.delete(`/api/projects/${id}`); invalidateProject(id); };

export interface ProjectAssignments { user_ids: number[] }
export const getProjectAssignments = async (id:string):Promise<ProjectAssignments> => (await apiClient.get(`/api/projects/${id}/assignments`)).data;
export const updateProjectAssignments = async (id:string,user_ids:number[]):Promise<ProjectAssignments> => (await apiClient.put(`/api/projects/${id}/assignments`,{user_ids})).data;

