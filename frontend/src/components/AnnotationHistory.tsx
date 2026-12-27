import { memo, useEffect, useEffectEvent, useState } from 'react';
import { Alert, Button, Pagination, Select, Space, Spin, Tag } from 'antd';
import { annotationReviewStatus, getAnnotation, historyError, historyPageSize, readAnnotationHistory, type Annotation } from '../api/annotations';
import JsonView from './JsonView';

type Props = {
  latest?: Annotation;
  viewed?: Annotation;
  disabled?: boolean;
  onSelect?: (version: Annotation) => void;
};

// Keyed by the current annotation in each workspace. A save or image switch cancels the old read.
export default memo(function AnnotationHistory({latest, viewed, disabled, onSelect}: Props) {
  const [open, setOpen] = useState(false);
  const [page, setPage] = useState(0);
  const [result, setResult] = useState<{items: Annotation[]; total: number}>();
  const [error, setError] = useState('');
  const [retry, setRetry] = useState(0);
  const [requested, setRequested] = useState<Annotation>();
  const [detail, setDetail] = useState<Annotation>();
  const [detailError, setDetailError] = useState('');
  const assetId = latest?.asset_id;
  const latestId = latest?.id;
  const changePage = (next:number) => {
    if (next === page) return;
    setResult(undefined);
    setRequested(undefined);
    setDetail(undefined);
    setDetailError('');
    setError('');
    setPage(next);
  };
  const show = () => { if (!page && latest && (onSelect || latest.version > 1)) changePage(1); };

  useEffect(() => {
    if (!page || !assetId) return;
    const controller = new AbortController();
    readAnnotationHistory(assetId, controller.signal, page).then(data => {
      if (controller.signal.aborted) return;
      if (data.items.some(row => row.asset_id !== assetId || (row.is_latest && row.id !== latestId) || (row.id === latestId && !row.is_latest))) {
        setError('标注已更新，请保存本地修改并重新加载图片。');
      } else setResult(data);
    }).catch(cause => { if (!controller.signal.aborted) setError(historyError(cause, '历史版本')); });
    return () => controller.abort();
  }, [assetId, latestId, page, retry]);

  // Consult the current editor state even if a user starts editing during a slow detail read.
  const showDetail = useEffectEvent((annotation: Annotation) => {
    if (disabled) return;
    if (onSelect) onSelect(annotation);
    else setDetail(annotation);
  });

  useEffect(() => {
    if (!requested) return;
    const controller = new AbortController();
    getAnnotation(requested.id, controller.signal).then(data => {
      if (controller.signal.aborted) return;
      if (data.id !== requested.id || data.asset_id !== assetId || data.version !== requested.version || data.is_latest) {
        setDetailError('版本信息已变化，请重新加载图片。');
      } else showDetail(data);
    }).catch(cause => {
      if (!controller.signal.aborted) setDetailError(historyError(cause,'历史标注'));
    }).finally(() => {if (!controller.signal.aborted) setRequested(undefined);});
    return () => controller.abort();
  }, [requested,assetId]);

  const select = (row: Annotation) => {
    setDetailError('');
    if (row.id === latestId && latest) onSelect?.(latest);
    else setRequested(row);
  };
  const rows = result?.items.map(row => latest && row.id === latest.id ? latest : row) ?? (latest ? [latest] : []);
  const loading = page > 0 && !result && !error;
  const total = result?.total ?? (latest && latest.version > 1 ? undefined : rows.length);
  const pager = error ? <Alert type="warning" title={error}
    action={<Button size="small" onClick={() => {setError('');setRetry(n => n+1);}}>重试</Button>}/> :
    total && total > historyPageSize ? <Space wrap>
      <Pagination simple current={page} pageSize={historyPageSize} total={total} onChange={changePage} showSizeChanger={false}/>
      <Button size="small" disabled={page===Math.ceil(total/historyPageSize)} onClick={() => changePage(Math.ceil(total/historyPageSize))}>最早一页</Button>
    </Space> : null;

  if (!onSelect) return <details onToggle={event => {
    setOpen(event.currentTarget.open);
    if (event.currentTarget.open) show();
  }}>
    <summary>历史版本{total !== undefined && `（${total}）`}</summary>
    {open && <>{pager}{detailError && <Alert type="warning" title={detailError}/>}
      {loading ? <Spin size="small"/> : rows.map(ann => {
        const full = ann.id === latestId ? latest : ann.id === detail?.id ? detail : undefined;
        return <div key={ann.id}><Tag>v{ann.version}</Tag>{new Date(ann.created_at).toLocaleString('zh-CN')}
          {full ? <JsonView label={`标注历史 v${ann.version}`} value={full.annotation_data}/> :
            <Button type="link" size="small" loading={ann.id===requested?.id} onClick={() => select(ann)}>查看 v{ann.version}</Button>}
        </div>;
      })}</>}
  </details>;

  const options = viewed && !rows.some(row => row.id === viewed.id) ? [viewed, ...rows] : rows;
  return <>
    <Select virtual={false} disabled={disabled || !!requested} loading={loading || !!requested} aria-label="标注历史版本" style={{width:'100%'}} value={viewed?.id}
      onOpenChange={visible => {if (visible) show();}}
      onChange={id => {const target=options.find(row => row.id===id); if (target) select(target);}}
      options={options.map(a => ({ value: a.id, label: `v${a.version} · ${{pending:'待审核',approved:'已通过',rejected:'已驳回'}[annotationReviewStatus(a,'detection')]}${a.is_latest ? ' · 最新' : ''}` }))}/>
    {detailError && <Alert type="warning" title={detailError}/>}
    {pager}
  </>;
});
