export const routeLoaders = {
  WorkflowTemplatesPage: () => import('./pages/WorkflowTemplatesPage'),
  ProjectWorkflowPage: () => import('./pages/ProjectWorkflowPage'),
  DashboardPage: () => import('./pages/DashboardPage'),
  AssetsPage: () => import('./pages/AssetsPage'),
  AnnotationsPage: () => import('./pages/AnnotationsPage'),
  AnnotationWorkspace: () => import('./pages/AnnotationWorkspace'),
  VectorAnnotationWorkspace: () => import('./pages/VectorAnnotationWorkspace'),
  SmartEyePage: () => import('./pages/SmartEyePage'),
  ModelServicesPage: () => import('./pages/ModelServicesPage'),
  ModelPreviewPage: () => import('./pages/ModelPreviewPage'),
  StorageMaintenancePage: () => import('./pages/StorageMaintenancePage'),
  AutomationPage: () => import('./pages/AutomationPage'),
  ReviewQueuePage: () => import('./pages/ReviewQueuePage'),
  ImageSemanticsPage: () => import('./pages/ImageSemanticsPage'),
  AnalyticsPage: () => import('./pages/AnalyticsPage'),
  GpuResourcesPage: () => import('./pages/GpuResourcesPage'),
  ModelDeploymentsPage: () => import('./pages/ModelDeploymentsPage'),
  ModelRepositoryPage: () => import('./pages/ModelRepositoryPage'),
  GpuTerminalPage: () => import('./pages/GpuTerminalPage'),
  GpuServersPage: () => import('./pages/GpuServersPage'),
};

const routes: Record<string,() => Promise<unknown>> = {
  '/':routeLoaders.DashboardPage,
  '/projects/data-sources':routeLoaders.AssetsPage,
  '/projects/workflow-templates':routeLoaders.WorkflowTemplatesPage,
  '/annotations':routeLoaders.AnnotationsPage,
  '/smarteye':routeLoaders.SmartEyePage,
  '/detection-query':routeLoaders.SmartEyePage,
  '/data-sources':routeLoaders.AssetsPage,
  '/models':routeLoaders.ModelServicesPage,
  '/model-preview':routeLoaders.ModelPreviewPage,
  '/automation':routeLoaders.AutomationPage,
  '/review-queue':routeLoaders.ReviewQueuePage,
  '/image-semantics/history':routeLoaders.ImageSemanticsPage,
  '/analytics':routeLoaders.AnalyticsPage,
  '/storage-maintenance':routeLoaders.StorageMaintenancePage,
  '/gpu-resources':routeLoaders.GpuResourcesPage,
  '/gpu-servers':routeLoaders.GpuServersPage,
  '/gpu-terminal':routeLoaders.GpuTerminalPage,
  '/model-deployments':routeLoaders.ModelDeploymentsPage,
  '/model-repository':routeLoaders.ModelRepositoryPage,
};

export function preloadRoute(path:string) {
  const pathname=path.split('?')[0];
  const stage=/^\/projects\/[^/]+\/([^/]+)$/.exec(pathname)?.[1];
  const load=routes[pathname] ?? (stage==='prepare'?routeLoaders.AnnotationsPage:stage==='images'?routeLoaders.AssetsPage:stage?routeLoaders.ProjectWorkflowPage:undefined);
  if(load)void load().catch(()=>{});
}
