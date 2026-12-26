import { useEffect, useRef, useState } from 'react';
import { Image } from 'antd';
import type { ImageProps } from 'antd';
import { useImageBlob } from './useAnnotationImage';

export interface AssetImageSourceOptions {
  assetId?: string;
  imageId?: string;
  contentUrl?: string;
  fullSize?: boolean;
}

export function resolveAssetContentUrl({ assetId, imageId, contentUrl, fullSize, thumbnail }: AssetImageSourceOptions & { thumbnail?: boolean }): string {
  if (contentUrl) return contentUrl;
  const query = fullSize ? '' : thumbnail ? '?preview=true&thumbnail=true' : '?preview=true';
  if (imageId) return `/api/images/${encodeURIComponent(imageId)}/content${query}`;
  return `/api/assets/${encodeURIComponent(assetId || '')}/content${query}`;
}

export function useAssetImageUrl({ assetId, imageId, contentUrl, fullSize = false }: AssetImageSourceOptions) {
  const result = useImageBlob(contentUrl || imageId || assetId ? resolveAssetContentUrl({assetId,imageId,contentUrl,fullSize}) : undefined);
  return {source:result?.src,failed:!!result?.error};
}

const waiting = new WeakMap<Element, () => void>();
const visibility = typeof IntersectionObserver === 'undefined' ? undefined :
  new IntersectionObserver((entries, observer) => {
    for (const { target, isIntersecting } of entries) {
      if (!isIntersecting) continue;
      observer.unobserve(target);
      waiting.get(target)?.();
      waiting.delete(target);
    }
  }, { rootMargin: '240px 0px' });

function Thumbnail({ assetId, imageId, ...props }: ImageProps & AssetImageSourceOptions) {
  const placeholder = useRef<HTMLSpanElement>(null);
  const [visible, setVisible] = useState(!visibility);
  const [open, setOpen] = useState(false);
  useEffect(() => {
    const target = placeholder.current;
    if (!visibility || !target) return;
    waiting.set(target, () => setVisible(true));
    visibility.observe(target);
    return () => {
      visibility.unobserve(target);
      waiting.delete(target);
    };
  }, []);

  const small = useImageBlob(visible ? resolveAssetContentUrl({ assetId, imageId, thumbnail: true }) : undefined);
  const detail = useImageBlob(open ? resolveAssetContentUrl({ assetId, imageId }) : undefined);
  if (!visible) return <span ref={placeholder} style={{ display: 'inline-block', width: props.width, height: props.height }} />;
  if (small?.error) return <span>图片加载失败</span>;
  return <Image {...props} src={small?.src}
    preview={props.preview === false ? false : { src: detail?.src ?? small?.src, onOpenChange: setOpen }} />;
}

function PreviewImage({ assetId, imageId, contentUrl, fullSize, ...props }: ImageProps & AssetImageSourceOptions) {
  const { source, failed } = useAssetImageUrl({ assetId, imageId, contentUrl, fullSize });
  return failed ? <span>图片加载失败</span> : <Image {...props} src={source} />;
}

export default function AssetImage({ assetId, imageId, contentUrl, fullSize, ...props }: ImageProps & AssetImageSourceOptions) {
  const thumbnail = !fullSize && !contentUrl && (assetId || imageId) && typeof props.preview !== 'object'
    && typeof props.width === 'number' && props.width <= 100 && typeof props.height === 'number' && props.height <= 100;
  if (thumbnail) return <Thumbnail key={imageId || assetId} assetId={assetId} imageId={imageId} {...props} />;
  return <PreviewImage assetId={assetId} imageId={imageId} contentUrl={contentUrl} fullSize={fullSize} {...props} />;
}
