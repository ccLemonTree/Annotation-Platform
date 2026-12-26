import {useCallback,useEffect,useMemo,useState,type SyntheticEvent} from 'react';
import {acquireImageBlob} from '../utils/imageBlobCache';

export function useImageReadiness(assetId:string,view:'crop'|'source'){
  // Returning to the same ID still needs a fresh load event from the visible SVG.
  const image=useMemo(()=>({assetId,view}),[assetId,view]);
  const [loaded,setLoaded]=useState<typeof image>();
  const onImage=(event:SyntheticEvent)=>{
    if(event.target instanceof SVGImageElement)setLoaded(event.type==='load'?image:undefined);
  };
  return {imageReady:loaded===image,imageEvents:{onLoadCapture:onImage,onErrorCapture:onImage}};
}

export function useImageBlob(url?:string,attempt=0){
  const [result,setResult]=useState<{url:string;attempt:number;src?:string;error?:unknown}>();
  useEffect(()=>{
    if(!url)return;
    let active=true;
    const image=acquireImageBlob(url);
    image.promise.then(src=>{if(active)setResult({url,attempt,src});})
      .catch(error=>{if(active)setResult({url,attempt,error});});
    return()=>{active=false;image.release();};
  },[url,attempt]);
  return result?.url===url&&result?.attempt===attempt?result:undefined;
}

export default function useAnnotationImage(url?:string){
  const [request,setRequest]=useState<{url:string;attempt:number}>();
  const requested=!!url&&request?.url===url;
  const preview=useImageBlob(url?`${url}${url.includes('?')?'&':'?'}preview=true`:undefined);
  const full=useImageBlob(requested?url:undefined,request?.attempt);
  const loadFull=useCallback(()=>{
    if(url&&(!requested||full?.error))setRequest({url,attempt:(request?.attempt??0)+1});
  },[url,requested,full?.error,request?.attempt]);
  return {src:full?.src||preview?.src,previewError:!!preview?.error,fullError:!!full?.error,
    fullLoading:requested&&!full,loadFull};
}
