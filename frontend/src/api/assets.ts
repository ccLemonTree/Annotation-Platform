// 资产管理API
import apiClient from './client';
import { preloadImageBlob } from '../utils/imageBlobCache';
import type {AttributeFilters} from './objectAttributes';
import type { AnnotationKind } from './annotations';
export type AssetAttributeFilters=Pick<AttributeFilters,'attribute_key'|'attribute_value'|'attribute_state'>;
export const annotationFilters = {
  all:'全部状态', unannotated:'未标注', unannotated_or_ai_empty:'未标注 + AI 未检出', ai_empty:'AI 未检出（待审核）',
  annotated:'已标注', pending:'待审核', approved:'已通过', rejected:'已驳回', negative:'负样本',
};
export type AnnotationFilter = keyof typeof annotationFilters;
export const readAnnotationFilter=(value:string|null):AnnotationFilter =>
  value && Object.hasOwn(annotationFilters,value)?value as AnnotationFilter:'all';
export const canSupplement=(value:AnnotationFilter)=>['unannotated','unannotated_or_ai_empty','ai_empty'].includes(value);
export const noBoxes=(value:AnnotationFilter)=>canSupplement(value)||value==='negative';
export type KeypointStatus = 'all' | 'with_keypoints' | 'missing_keypoints';
export const readKeypointStatus = (value: string | null): KeypointStatus =>
  value === 'with_keypoints' || value === 'missing_keypoints' ? value : 'all';
export type AssetImageKind = 'all'|'originals'|'crops';
export const readAssetImageKind=(value:string|null):AssetImageKind=>value==='originals'||value==='crops'?value:'all';
export const defaultAnnotationImageKind=(kind:AnnotationKind):AssetImageKind=>kind==='image'?'crops':'originals';
export const assetImageKind=(asset:Asset):AssetImageKind=>asset.source_type==='model_crop'?'crops':'originals';

export interface Asset {
  id: string;
  project_id: string;
  image_id: string | null;
  batch_id?: string | null;
  original_name: string;
  blob_path: string;
  content_hash: string;
  file_size: number;
  format: string | null;
  width?: number;
  height?: number;
  annotation_status: 'pending' | 'annotating' | 'completed' | 'reviewed';
  source_type: string;
  device_info?: Record<string, unknown> | null;
  scene_labels?:string[];scene_status?:string;scene_error?:string|null;scene_metadata?:Record<string,unknown>|null;
  created_at: string;
  updated_at: string;
}

export interface PaginatedResponse<T> {
  items: T[];
  total: number;
  page: number;
  page_size: number;
}

export interface AssetUploadResponse {
  asset_id: string;
  original_name: string;
  blob_path: string;
  file_size: number;
}

// 获取资产列表
type AssetQuery = {
  reviewer_id?: number;
  project_id?: string;
  annotation_status?: string;
  annotation_source?: string;
  annotation_filter?: AnnotationFilter;
  review_status?: 'pending'|'approved'|'rejected';
  annotation_kind?: 'detection'|'image';
  keypoint_status?: KeypointStatus;
  ai_pending?: boolean;
  collection_id?: string;
  label?: string;
  crop_label?: string[];
  scene?: string;
  q?: string;
  scope?: 'all' | 'annotation';
  image_kind?: 'all' | 'originals' | 'crops';
  crop_depth?:number;
  crop_job_id?:string;
  work_job_id?:string;
  platform_name?:string;device_name?:string;
  page?: number;
  page_size?: number;
}&AssetAttributeFilters;

async function assetPage(params?: AssetQuery & {include_total?: false}, signal?: AbortSignal) {
  const response = await apiClient.get('/api/assets', { params,paramsSerializer:{indexes:null},signal,skipErrorToast:!!signal });
  // Older backends ignore unknown query parameters; never present an unfiltered queue as filtered.
  if(params?.annotation_filter && params.annotation_filter!=='all' && response.headers['x-annotation-input-filter']!=='1')throw Error('后台尚未启用标注筛选');
  if(params?.annotation_source&&response.headers['x-annotation-source-filter']!=='1')throw Error('后台尚未启用标注来源筛选');
  if(params?.label&&response.headers['x-annotation-label-filter']!=='1')throw Error('后台尚未启用标签筛选');
  if(params?.crop_label?.length&&response.headers['x-asset-crop-label-filter']!=='1')throw Error('后台尚未启用切图标签筛选');
  if(params?.scene&&response.headers['x-asset-scene-filter']!=='1')throw Error('后台尚未启用场景筛选');
  if(params?.q&&response.headers['x-asset-filename-filter']!=='1')throw Error('后台尚未启用文件名搜索');
  if(params?.review_status&&response.headers['x-annotation-review-filter']!=='1')throw Error('后台尚未启用审核状态筛选');
  if(params?.collection_id&&response.headers['x-asset-collection-filter']!=='1')throw Error('后台尚未启用图片集筛选');
  if(params?.attribute_key&&response.headers['x-asset-attribute-filter']!=='1')throw Error('后台尚未启用目标属性筛选');
  if((params?.platform_name!==undefined||params?.device_name)&&response.headers['x-asset-source-filter']!=='1')throw Error('后台尚未启用平台和设备筛选');
  if(params?.crop_depth!==undefined&&response.headers['x-asset-crop-depth-filter']!=='1')throw Error('后台尚未启用切图轮次筛选');
  if(params?.work_job_id&&response.headers['x-asset-work-filter']!=='1')throw Error('后台尚未启用处理结果筛选');
  if(params?.crop_job_id&&response.headers['x-asset-crop-batch-filter']!=='1')throw Error('后台尚未启用切图批次筛选');
  return response.data;
}

export const getAssets = (params?: AssetQuery, signal?: AbortSignal): Promise<PaginatedResponse<Asset>> =>
  assetPage(params, signal);

export async function getAssetAt(params: AssetQuery, signal?: AbortSignal): Promise<Asset | undefined> {
  const token=globalThis.localStorage?.getItem('token');
  const {items}=await assetPage({...params, page_size:1, include_total:false}, signal);
  const asset: Asset | undefined=items[0];
  if (asset && !signal?.aborted && token===globalThis.localStorage?.getItem('token')) preloadAsset(asset.id,asset);
  return asset;
}

export function queueSearch(params:URLSearchParams) {
  const status=params.get('review_status');
  return {
    reviewer_id:status==='approved'||status==='rejected'?Number(params.get('reviewer_id'))||undefined:undefined,
    q:params.get('q')?.trim()||undefined,annotation_source:params.get('annotation_source')||undefined,
    scene:params.get('scene')||undefined,device_name:params.get('device_name')||undefined,
    platform_name:params.get('platform_name')??undefined,
  };
}

export async function firstAnnotationImage(projectId:string,search:URLSearchParams,imageKind:AssetImageKind,signal?:AbortSignal){
  const status=search.get('review_status');
  const attributeState=search.get('attribute_state');
  const attributes=search.get('kind')==='image'&&search.has('attribute_key')?{
    attribute_key:search.get('attribute_key')||undefined,attribute_value:search.get('attribute_value')||undefined,
    attribute_state:attributeState as AssetAttributeFilters['attribute_state']||undefined,
  }:{};
  return getAssetAt({...queueSearch(search),project_id:projectId,scope:'annotation',
    ai_pending:search.get('ai_pending')==='1'||undefined,annotation_kind:search.get('kind')==='detection'?'detection':'image',image_kind:imageKind,work_job_id:search.get('work_job_id')||undefined,
    collection_id:search.get('collection_id')||undefined,label:search.get('label')||undefined,crop_label:search.getAll('crop_label'),
    annotation_filter:readAnnotationFilter(search.get('annotation_filter')),keypoint_status:readKeypointStatus(search.get('keypoint_status')),
    review_status:status==='pending'||status==='approved'||status==='rejected'?status:undefined,...attributes,page:1},signal);
}

// 上传单个文件
export const uploadAsset = async (
  projectId: string,
  file: File
): Promise<AssetUploadResponse> => {
  const formData = new FormData();
  formData.append('file', file);

  const response = await apiClient.post(
    `/api/assets/upload?project_id=${projectId}`,
    formData,
    {
      headers: {
        'Content-Type': 'multipart/form-data',
      },
    }
  );
  return response.data;
};

// 批量上传文件
export const uploadAssetsBatch = async (
  projectId: string,
  files: File[]
): Promise<AssetUploadResponse[]> => {
  const formData = new FormData();
  files.forEach((file) => {
    formData.append('files', file);
  });

  const response = await apiClient.post(
    `/api/assets/batch-upload?project_id=${projectId}`,
    formData,
    {
      headers: {
        'Content-Type': 'multipart/form-data',
      },
    }
  );
  return response.data;
};

// Keep only recently prefetched metadata. Regular detail reads can refresh after edits.
const prefetchedAssets = new Map<string, { expires: number; request: Promise<Asset> }>();
const assetCacheKey = (assetId: string) => `${globalThis.localStorage?.getItem('token') ?? ''}:${assetId}`;
export const getAsset = async (assetId: string, skipErrorToast=false, signal?: AbortSignal): Promise<Asset> =>
  (await apiClient.get(`/api/assets/${assetId}`, {skipErrorToast,signal})).data;

export function preloadAsset(assetId: string, known?: Asset) {
  const key = assetCacheKey(assetId);
  const cached=prefetchedAssets.get(key);
  if (!known && cached && cached.expires>Date.now()) return cached;
  const entry = {expires:Date.now()+30000, request:known ? Promise.resolve(known) : getAsset(assetId,true)};
  prefetchedAssets.set(key,entry);
  if (prefetchedAssets.size>12) prefetchedAssets.delete(prefetchedAssets.keys().next().value!);
  void entry.request.catch(()=>{if(prefetchedAssets.get(key)===entry)prefetchedAssets.delete(key);});
  return entry;
}

export function preloadWorkspaceAsset(assetId: string, known?: Asset) {
  preloadImageBlob(`/api/assets/${assetId}/content?preview=true`);
  preloadAsset(assetId, known);
}

// Only reuse display metadata during navigation. Always read annotation versions separately.
export async function getWorkspaceAsset(assetId: string) {
  const pending = prefetchedAssets.get(assetCacheKey(assetId));
  if (pending && pending.expires>Date.now()) {
    try { return await pending.request; } catch { /* Retry failed prefetch on demand. */ }
  }
  return preloadAsset(assetId).request;
}

export interface AssetNeighbors {
  position: number|null;
  total: number|null;
  previous_id: string | null;
  next_id: string | null;
  matched?:boolean;
}

export const getAssetNeighbors = async (assetId: string,label?:string,review_status?:'pending'|'approved'|'rejected',collection_id?:string,attributes:AssetAttributeFilters&Partial<ReturnType<typeof queueSearch>>&{quick?:boolean;annotation_filter?:AnnotationFilter;work_job_id?:string;image_kind?:AssetImageKind;annotation_kind?:'detection'|'image';ai_pending?:boolean;crop_label?:string[];keypoint_status?:KeypointStatus}={},signal?:AbortSignal): Promise<AssetNeighbors> => {
  const response=await apiClient.get(`/api/assets/${assetId}/neighbors`,{params:{label,review_status,collection_id,...attributes},paramsSerializer:{indexes:null},signal,skipErrorToast:!!signal});
  if(attributes.q&&response.headers['x-asset-filename-filter']!=='1')throw Error('后台尚未启用文件名搜索');
  if(attributes.annotation_source&&response.headers['x-annotation-source-filter']!=='1')throw Error('后台尚未启用标注来源筛选');
  if(attributes.scene&&response.headers['x-asset-scene-filter']!=='1')throw Error('后台尚未启用场景筛选');
  if((attributes.device_name||attributes.platform_name!==undefined)&&response.headers['x-asset-source-filter']!=='1')throw Error('后台尚未启用平台和设备筛选');
  if(attributes.annotation_filter&&attributes.annotation_filter!=='all'&&response.headers['x-annotation-input-filter']!=='1')throw Error('后台尚未启用标注筛选');
  if(review_status&&response.headers['x-annotation-review-filter']!=='1')throw Error('后台尚未启用审核状态筛选');
  if(collection_id&&response.headers['x-asset-collection-filter']!=='1')throw Error('后台尚未启用图片集筛选');
  if(attributes.work_job_id&&response.headers['x-asset-work-filter']!=='1')throw Error('后台尚未启用处理结果筛选');
  if(attributes.attribute_key&&response.headers['x-asset-attribute-filter']!=='1')throw Error('后台尚未启用目标属性筛选');
  if(attributes.crop_label?.length&&response.headers['x-asset-crop-label-filter']!=='1')throw Error('后台尚未启用切图标签筛选');
  return response.data;
};

export const getProjectAssetCollections = async(projectId:string,includeSourceCollections?:boolean,signal?:AbortSignal):Promise<{id:string;name:string}[]> =>
  (await apiClient.get('/api/assets/collections',{params:{project_id:projectId,include_source_collections:includeSourceCollections},signal,skipErrorToast:!!signal})).data;

// 删除资产
export const deleteAsset = async (assetId: string): Promise<void> => {
  await apiClient.delete(`/api/assets/${assetId}`);
};

export const deleteAssets = async (assetIds:string[],negativeProjectId?:string):Promise<{affected_count:number}> =>
  (await apiClient.post('/api/batch/assets/delete',assetIds,{params:{negative_project_id:negativeProjectId},timeout:120000})).data;

export type AssetSelectionParams = AssetAttributeFilters & {
  project_id:string; scope?:'all'|'annotation'; image_kind?:AssetImageKind;
  crop_depth?:number; crop_job_id?:string; work_job_id?:string; platform_name?:string; device_name?:string;
  label?:string; scene?:string; q?:string; collection_id?:string; review_status?:'pending'|'approved'|'rejected';
  annotation_filter?:AnnotationFilter;
};
export interface AssetDeletionPreview { params:AssetSelectionParams & {keep_ids?:string[]}; total:number; preview_token:string }
export const previewAssetDeletion = async (params:AssetSelectionParams,keep_ids?:string[]):Promise<AssetDeletionPreview> => {
  const response=await apiClient.get('/api/assets/selection',{params:{...params,keep_ids,preview:true},paramsSerializer:{indexes:null},timeout:120000});
  if(keep_ids?.length && response.headers['x-asset-keep-filter']!=='1')throw Error('后台未确认保留图片');
  if(params.annotation_filter && params.annotation_filter!=='all' && response.headers['x-annotation-input-filter']!=='1')throw Error('后台尚未启用标注筛选');
  if(params.q&&response.headers['x-asset-filename-filter']!=='1')throw Error('后台尚未启用文件名搜索');
  if(params.collection_id&&response.headers['x-asset-collection-filter']!=='1')throw Error('后台尚未启用图片集筛选');
  if(params.review_status&&response.headers['x-annotation-review-filter']!=='1')throw Error('后台尚未启用审核状态筛选');
  if(params.label&&response.headers['x-annotation-label-filter']!=='1')throw Error('后台尚未启用标签筛选');
  if(params.scene&&response.headers['x-asset-scene-filter']!=='1')throw Error('后台尚未启用场景筛选');
  if(params.attribute_key&&response.headers['x-asset-attribute-filter']!=='1')throw Error('后台尚未启用目标属性筛选');
  if((params.platform_name!==undefined||params.device_name)&&response.headers['x-asset-source-filter']!=='1')throw Error('后台尚未启用平台和设备筛选');
  if(params.crop_depth!==undefined&&response.headers['x-asset-crop-depth-filter']!=='1')throw Error('后台尚未启用切图轮次筛选');
  if(params.work_job_id&&response.headers['x-asset-work-filter']!=='1')throw Error('后台尚未启用处理结果筛选');
  if(params.crop_job_id&&response.headers['x-asset-crop-batch-filter']!=='1')throw Error('后台尚未启用切图批次筛选');
  const {total,preview_token}=response.data;
  if(!Number.isSafeInteger(total)||total<0||typeof preview_token!=='string'||!/^[0-9a-f]{64}$/.test(preview_token))
    throw Error('后台尚未确认筛选范围');
  return {params:{...params,keep_ids},total,preview_token};
};

export const deleteAssetSelection = async ({params,preview_token}:AssetDeletionPreview):Promise<{affected_count:number}> =>
  (await apiClient.post('/api/assets/selection/delete',{preview_token},{params,paramsSerializer:{indexes:null},timeout:120000})).data;

// 批量更新资产状态
export const updateAssetsStatus = async (data: {
  asset_ids: string[];
  annotation_status: string;
}): Promise<{ success: boolean; affected_count: number; message: string }> => {
  const response = await apiClient.post('/api/batch/assets/update-status', data.asset_ids, { params: { new_status: data.annotation_status } });
  return response.data;
};

