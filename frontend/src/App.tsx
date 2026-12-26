// 路由配置和应用入口
import { lazy, type ComponentType } from 'react';
import { Alert, Button, Space, Spin } from 'antd';
import { createBrowserRouter, createRoutesFromElements, RouterProvider, Route, Navigate, NavLink, Outlet, useSearchParams, useParams } from 'react-router-dom';
import PlatformProvider from './ui/PlatformProvider';
import LoginPage from './pages/LoginPage';
import MainLayout from './layouts/MainLayout';
import ProjectsPage from './pages/ProjectsPage';
import PrivateRoute from './components/PrivateRoute';
import { startSessionCheck } from './api/auth';
import { authWindow, loginUrl } from './utils/authNavigation';
import { useCurrentUser } from './components/currentUser';
import {routeLoaders} from './routePreload';
const WorkflowTemplatesPage = lazy(routeLoaders.WorkflowTemplatesPage);
const ProjectWorkflowPage = lazy(routeLoaders.ProjectWorkflowPage);

function page(load: () => Promise<{ default: ComponentType }>) {
  return async () => ({ Component: (await load()).default });
}

function LegacyValidationRoute(){
  const [params]=useSearchParams();const next=new URLSearchParams(params);next.set('view','validation');
  return <Navigate replace to={`/model-preview?${next}`}/>;
}

function ProjectPreparationRoute() {
  const {projectId}=useParams();
  const [params]=useSearchParams();
  const next=new URLSearchParams(params);next.set('project_id',projectId!);next.set('prepare','1');
  if(next.get('tool')==='attributes')next.delete('tool');
  return <Navigate replace to={`/annotations?${next}`}/>;
}

function LegacyTrainingRoute() {
  const [params]=useSearchParams();
  const projectId=params.get('project_id');
  return <Navigate replace to={projectId?`/projects/${encodeURIComponent(projectId)}/deliver?${params}`:'/projects'}/>;
}

function ImageLibraryRoute() {
  const [params] = useSearchParams();
  const projectId = params.get('project_id');
  return <Navigate replace to={projectId?`/projects/${encodeURIComponent(projectId)}/images`:'/projects/data-sources'} />;
}

function ProjectManagementRoute() {
  const admin=useCurrentUser()?.role==='admin';
  return <>
    <nav className="project-management-tabs" aria-label="项目管理">
      <NavLink to="/projects" end>项目列表</NavLink>
      <NavLink to="/projects/data-sources">共享数据源</NavLink>
      {admin&&<NavLink to="/projects/workflow-templates">工作流模板</NavLink>}
    </nav>
    <Outlet />
  </>;
}

function WorkflowTemplateManagementRoute() {
  return useCurrentUser()?.role==='admin'?<WorkflowTemplatesPage/>:<Navigate replace to="/annotations"/>;
}

// Anonymous deep links should not download the protected page before login.
if (!/^\/login\/?$/i.test(location.pathname) && authWindow() === window && !localStorage.getItem('token')) {
  window.history.replaceState(window.history.state, '', loginUrl());
}

const router = createBrowserRouter(createRoutesFromElements(
<>
          {/* 登录页 */}
          <Route path="/login" element={<LoginPage />} />

          {/* 主应用路由 */}
          <Route
            path="/"
            loader={startSessionCheck}
            shouldRevalidate={() => false}
            hydrateFallbackElement={<div role="status"><Spin /> 正在加载页面…</div>}
            errorElement={<div style={{padding:24}}><Alert type="error" showIcon title="页面加载失败" description="请重新加载页面；仍无法打开时，可以返回项目列表。" action={<Space wrap><Button onClick={()=>window.location.reload()}>重新加载页面</Button><Button href="/projects">返回项目列表</Button></Space>}/></div>}
            element={
              <PrivateRoute>
                <MainLayout />
              </PrivateRoute>
            }
          >
            <Route index lazy={page(routeLoaders.DashboardPage)} />
            <Route path="detection-query" lazy={page(routeLoaders.SmartEyePage)} />
            <Route path="projects" element={<ProjectManagementRoute />}>
              <Route index element={<ProjectsPage />} />
              <Route path="data-sources" lazy={page(routeLoaders.AssetsPage)} />
              <Route path="workflow-templates" element={<WorkflowTemplateManagementRoute />} />
            </Route>
            <Route path="assets" element={<ImageLibraryRoute />} />
            <Route path="projects/:projectId/images" lazy={page(routeLoaders.AssetsPage)} />
            <Route path="projects/:projectId/capture" element={<ProjectWorkflowPage stage="capture" />} />
            <Route path="projects/:projectId/automation" element={<ProjectWorkflowPage stage="automation" />} />
            <Route path="projects/:projectId/review" element={<ProjectWorkflowPage stage="review" />} />
            <Route path="projects/:projectId/prepare" element={<ProjectPreparationRoute />} />
            <Route path="projects/:projectId/settings" element={<ProjectsPage />} />
            <Route path="projects/:projectId/attributes" element={<ProjectPreparationRoute />} />
            <Route path="projects/:projectId/deliver" element={<ProjectWorkflowPage stage="deliver" />} />
            <Route path="projects/:projectId/test" element={<ProjectWorkflowPage stage="test" />} />
            <Route path="annotations" lazy={page(routeLoaders.AnnotationsPage)} />
            <Route path="annotate/:assetId" lazy={page(routeLoaders.AnnotationWorkspace)} />
            <Route path="annotate/project/:projectId" lazy={page(routeLoaders.VectorAnnotationWorkspace)} />
            <Route path="models" lazy={page(routeLoaders.ModelServicesPage)} />
            <Route path="model-preview" lazy={page(routeLoaders.ModelPreviewPage)} />
            <Route path="vector-test" element={<Navigate replace to="/model-preview?view=vector-test" />} />
            <Route path="automation" lazy={page(routeLoaders.AutomationPage)} />
            <Route path="review-queue" lazy={page(routeLoaders.ReviewQueuePage)} />
            <Route path="image-semantics" element={<Navigate to="/annotations" replace />} />
            <Route path="image-semantics/history" lazy={page(routeLoaders.ImageSemanticsPage)} />
            <Route path="analytics" lazy={page(routeLoaders.AnalyticsPage)} />
            <Route path="validation" element={<LegacyValidationRoute />} />
            <Route path="storage-maintenance" lazy={page(routeLoaders.StorageMaintenancePage)} />
            <Route path="gpu-resources" lazy={page(routeLoaders.GpuResourcesPage)} />
            <Route path="gpu-servers" lazy={page(routeLoaders.GpuServersPage)} />
            <Route path="training" element={<LegacyTrainingRoute />} />
            <Route path="model-deployments" lazy={page(routeLoaders.ModelDeploymentsPage)} />
            <Route path="model-repository" lazy={page(routeLoaders.ModelRepositoryPage)} />
            <Route path="gpu-terminal" lazy={page(routeLoaders.GpuTerminalPage)} />
            <Route path="smarteye" lazy={page(routeLoaders.SmartEyePage)} />
          </Route>

          {/* 404 重定向 */}
          <Route path="*" element={<Navigate to="/" replace />} />
</>
));

function App() {
  return (
    <PlatformProvider>
      <RouterProvider router={router} />
    </PlatformProvider>
  );
}

export default App;
