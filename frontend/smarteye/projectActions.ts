export function openProjectAutomation(projectId:string){
  if(window.parent!==window)window.parent.postMessage({type:'smarteye:open-automation',projectId},location.origin);
  else window.location.assign(`/detection-query?${new URLSearchParams({project_id:projectId,automation:'1'})}`);
}
