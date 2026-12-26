import { createContext, useContext } from 'react';
import { matchPath } from 'react-router-dom';
import type { User } from '../api/auth';

export const CurrentUser = createContext<User | null>(null);
export const useCurrentUser = () => useContext(CurrentUser);

export const memberRoute = (pathname: string) =>
  ['/annotations', '/annotate/:assetId', '/annotate/project/:projectId'].some(path => matchPath(path, pathname));
