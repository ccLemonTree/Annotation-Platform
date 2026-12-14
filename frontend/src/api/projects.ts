// 项目管理API
import apiClient from './client';

export interface PreannotationBatch {
  id: string;
  name: string | null;
  operation: 'preannotate' | 'preannotate_keypoints';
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
  created_at: string;
  updated_at: string;
}
export interface ProjectCreate {
  project_name: string;
  task_type?: TaskType;
  description?: string;
  label_schema?: ProjectLabelSchema;
}
export interface ProjectUpdate {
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
export const getProjects = async (params?: {page?: number; page_size?: number; task_type?: TaskType; status?: ProjectStatus; q?: string}): Promise<PaginatedResponse<Project>> => {
  return (await apiClient.get('/api/projects', {params})).data;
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
export const getAnnotationStats = async (id:string):Promise<Pick<Project,'total_assets'|'annotated_count'|'reviewed_count'>> =>
  (await apiClient.get(`/api/projects/${id}/stats`,{params:{scope:'annotation'}})).data;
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

