import { useCallback, useEffect, useRef, useState } from 'react';
import { Button, Image, Space } from 'antd';
import apiClient from '../api/client';
import { resolveAssetContentUrl } from './AssetImage';
import { preloadImageBlob } from '../utils/imageBlobCache';
import useAnnotationImage from './useAnnotationImage';
import {getAssets, type AssetSelectionParams, type PaginatedResponse} from '../api/assets';
import type { ImageFilters } from '../api/images';

type PreviewRow = { id: string; original_name: string };
export default function PagedAssetPreview({ rows, index, page, pageSize, total, projectQuery, filters, onClose }: {
  rows: PreviewRow[]; index: number; page: number; pageSize: number; total: number;
  projectQuery?: AssetSelectionParams; filters: ImageFilters; onClose: () => void;
}) {
  const projectId=projectQuery?.project_id;
  const [current, setCurrent] = useState({ rows, index: (page - 1) * pageSize + index, page, total });
  const [pending, setPending] = useState(false);
  const [error, setError] = useState('');
  const request = useRef<AbortController | null>(null);
  const row = current.rows[current.index % pageSize];

  useEffect(() => () => { request.current?.abort(); }, []);
  const content = useAnnotationImage(resolveAssetContentUrl(projectId?{assetId:row.id,fullSize:true}:{imageId:row.id,fullSize:true}));
  const prefetched = useRef<{page:number;data:Promise<PaginatedResponse<PreviewRow>>} | undefined>(undefined);
  const loadPage=useCallback(async (nextPage:number,signal:AbortSignal) => {
    if(projectQuery)return getAssets({...projectQuery,page:nextPage,page_size:pageSize},signal);
    return (await apiClient.get<PaginatedResponse<PreviewRow>>('/api/images', {
      params:{...filters,page:nextPage,page_size:pageSize},signal,skipErrorToast:true,
    })).data;
  },[filters,pageSize,projectQuery]);
  useEffect(()=>{
    prefetched.current=undefined;
    const controller=new AbortController();
    const warm=(neighbor:PreviewRow)=>preloadImageBlob(resolveAssetContentUrl(projectId?{assetId:neighbor.id}:{imageId:neighbor.id}));
    for(const offset of [-1,1]){
      const next=current.index+offset;
      if(next<0||next>=current.total)continue;
      const nextPage=Math.floor(next/pageSize)+1;
      if(nextPage===current.page){
        const neighbor=current.rows[next%pageSize];
        if(neighbor)warm(neighbor);
      }else{
        const data=loadPage(nextPage,controller.signal);
        const entry={page:nextPage,data};
        prefetched.current=entry;
        void data.then(page=>{
          const neighbor=page.items[next%pageSize];
          if(!controller.signal.aborted&&neighbor)warm(neighbor);
        }).catch(()=>{if(prefetched.current===entry)prefetched.current=undefined;});
      }
    }
    return()=>controller.abort();
  },[current,loadPage,projectId,pageSize]);

  const move = useCallback(async (offset: number) => {
    const next = current.index + offset;
    if (request.current || next < 0 || next >= current.total) return;
    setError('');
    const nextPage = Math.floor(next / pageSize) + 1;
    if (nextPage === current.page) {
      setCurrent({ ...current, index: next });
      return;
    }
    const controller = new AbortController();
    request.current = controller;
    setPending(true);
    try {
      const warm=prefetched.current;
      const data=await (warm?.page===nextPage?warm.data:loadPage(nextPage,controller.signal));
      if(controller.signal.aborted)return;
      if (!data.items[next % pageSize] || next >= data.total) {
        setError('图片列表已变化，请关闭预览后刷新列表');
        return;
      }
      setCurrent({ rows: data.items, index: next, page: nextPage, total: data.total });
    } catch {
      if (!controller.signal.aborted) setError('图片列表读取失败，请重试');
    } finally {
      if (!controller.signal.aborted) { request.current = null; setPending(false); }
    }
  }, [current, pageSize, loadPage]);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.isComposing || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
      if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
      const target = event.target;
      if (target instanceof Element && target.closest('input,textarea,select,[contenteditable]:not([contenteditable="false"]),[role="textbox"],[role="combobox"]')) return;
      const otherDialog = [...document.querySelectorAll('[role="dialog"][aria-modal="true"]')]
        .some(dialog => !dialog.classList.contains('asset-paged-preview') && dialog.getClientRects().length > 0 && getComputedStyle(dialog).visibility !== 'hidden');
      if (otherDialog) return;
      event.preventDefault();
      void move(event.key === 'ArrowLeft' ? -1 : 1);
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [move]);

  return <Image src={content.src} alt={row.original_name} styles={{ root: { display: 'none' } }}
    classNames={{ popup: { root: 'asset-paged-preview' } }} preview={{
      open: true,
      onOpenChange: open => { if (!open) onClose(); },
      imageRender: node => content.src ? node : <span style={{ color: 'white' }} role="status">{content.previewError ? '图片加载失败，可切换其他图片' : '图片加载中…'}</span>,
      actionsRender: node => <Space orientation="vertical" style={{ color: 'white', textAlign: 'center' }}>
        <span>{row.original_name}</span>
        <Space>
          <Button aria-label="上一张" disabled={pending || current.index === 0} onClick={() => void move(-1)}>上一张</Button>
          <span aria-live="polite">{current.index + 1} / {current.total}</span>
          <Button aria-label="下一张" disabled={pending || current.index >= current.total - 1} onClick={() => void move(1)}>下一张</Button>
        </Space>
        <Button size="small" loading={content.fullLoading} onClick={content.loadFull}>加载原图</Button>
        {content.fullError&&<span role="alert">原图读取失败，请重试</span>}
        {error && <span role="alert">{error}</span>}
        {node}
      </Space>,
    }} />;
}
