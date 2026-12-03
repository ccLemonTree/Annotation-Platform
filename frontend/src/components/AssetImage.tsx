import { Image } from 'antd';
import type { ImageProps } from 'antd';
import { useImageBlob } from './useAnnotationImage';

export interface AssetImageSourceOptions {
  assetId?: string;
  imageId?: string;
  contentUrl?: string;
  fullSize?: boolean;
}

export function resolveAssetContentUrl({ assetId, imageId, contentUrl, fullSize = false }: AssetImageSourceOptions): string {
  if (contentUrl) return contentUrl;
  if (imageId) return `/api/images/${encodeURIComponent(imageId)}/content${fullSize ? '' : '?preview=true'}`;
  return `/api/assets/${encodeURIComponent(assetId || '')}/content${fullSize ? '' : '?preview=true'}`;
}

export function useAssetImageUrl({ assetId, imageId, contentUrl, fullSize = false }: AssetImageSourceOptions) {
  const result = useImageBlob(contentUrl || imageId || assetId ? resolveAssetContentUrl({assetId,imageId,contentUrl,fullSize}) : undefined);
  return {source:result?.src,failed:!!result?.error};
}

export default function AssetImage({
  assetId,
  imageId,
  contentUrl,
  fullSize = false,
  ...props
}: ImageProps & AssetImageSourceOptions) {
  const { source, failed } = useAssetImageUrl({ assetId, imageId, contentUrl, fullSize });
  return failed ? <span>图片加载失败</span> : <Image {...props} src={source} />;
}
