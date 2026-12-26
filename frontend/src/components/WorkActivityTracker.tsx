import { memo, useEffect, useState } from 'react';
import type { RefObject } from 'react';
import { Typography } from 'antd';
import { postActivity } from '../api/analytics';
import type { ActivityHeartbeat, WorkActivity, WorkSession } from '../api/analytics';

export type FinishWork = () => WorkSession;

interface TrackingContext { projectId: string; assetId: string; activity: WorkActivity }

function startActivityTracking(context: TrackingContext, status: (value: string) => void) {
  // getRandomValues remains available on LAN HTTP, where randomUUID is unavailable.
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 0x0f) | 0x40;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;
  const hex = Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('');
  const sessionId = [hex.slice(0,8),hex.slice(8,12),hex.slice(12,16),hex.slice(16,20),hex.slice(20)].join('-');
  let sequence = 0, cursor: number | null = null, lastInput = 0, sending = false;
  const pending: ActivityHeartbeat[] = [];
  const eligible = () => document.visibilityState === 'visible' && document.hasFocus();
  let stopped = false;
  const resume = () => {
    if (stopped || !eligible() || cursor !== null) return;
    lastInput = cursor = Date.now();
    status('自动计时中');
  };
  const drain = async () => {
    if (sending) return;
    sending = true;
    try {
      while (pending.length) {
        if (Date.now()-Date.parse(pending[0].ended_at) > 120000) {
          pending.shift(); status('部分计时未保存（离线超过2分钟）'); continue;
        }
        await postActivity(pending[0]); pending.shift();
        status('活跃计时已保存；空闲60秒暂停');
      }
    } catch {
      status('计时保存失败，正在重试；请保持页面打开');
      if (stopped && pending.length) window.setTimeout(drain, 15000);
    }
    finally { sending = false; }
  };
  const flush = () => {
    if (cursor !== null) {
      const end = Math.min(Date.now(), lastInput+60000);
      while (end > cursor) {
        const until = Math.min(cursor+30000, end);
        pending.push({ project_id: context.projectId, asset_id: context.assetId,
          session_id: sessionId, sequence: ++sequence, activity: context.activity,
          started_at: new Date(cursor).toISOString(), ended_at: new Date(until).toISOString() });
        cursor = until;
      }
      cursor = end;
      if (Date.now() >= lastInput+60000) { cursor = null; status('空闲已暂停；操作后恢复'); }
    }
    void drain();
  };
  const input = (event: Event) => {
    if (!event.isTrusted || !eligible() || stopped) return;
    const now = Date.now();
    if (cursor !== null && now >= lastInput+60000) flush();
    resume();
    lastInput = now;
  };
  const pause = () => { flush(); cursor = null; status('计时已暂停，返回后恢复'); };
  const visibility = () => { if (eligible()) resume(); else pause(); };
  const events = ['pointerdown', 'pointermove', 'keydown', 'wheel'];
  // Capture before canvas shortcuts stop event propagation.
  events.forEach(name => window.addEventListener(name, input, { passive: true, capture: true }));
  window.addEventListener('focus', resume);
  window.addEventListener('blur', pause);
  window.addEventListener('pagehide', pause);
  document.addEventListener('visibilitychange', visibility);
  const timer = window.setInterval(() => { if (eligible()) flush(); else pause(); }, 15000);
  if (eligible()) resume();
  else status('计时已暂停，返回后恢复');
  return () => {
    if (stopped) return {session_id:sessionId,sequence};
    stopped = true;
    window.clearInterval(timer);
    events.forEach(name => window.removeEventListener(name, input, true));
    window.removeEventListener('focus', resume);
    window.removeEventListener('blur', pause);
    window.removeEventListener('pagehide', pause);
    document.removeEventListener('visibilitychange', visibility);
    flush();
    return {session_id:sessionId,sequence};
  };
}

function WorkActivityTracker({ projectId, assetId, enabled, initialActivity, finishRef }: {
  projectId: string; assetId: string; enabled: boolean; initialActivity: WorkActivity;
  finishRef: RefObject<FinishWork | null>;
}) {
  const [status, setStatus] = useState('等待图片就绪');
  useEffect(() => {
    if (!enabled) return;
    let mounted = true;
    const stop = startActivityTracking({ projectId, assetId, activity:initialActivity }, value => { if (mounted) setStatus(value); });
    finishRef.current = stop;
    return () => { mounted = false; stop(); finishRef.current = null; };
  }, [projectId, assetId, enabled, initialActivity, finishRef]);
  return <Typography.Text type="secondary" role="status">
    {enabled ? status : '计时暂停（只读、提交中或图片未就绪）'} · 按提交内容自动区分工作类型，空闲 60 秒暂停
  </Typography.Text>;
}

export default memo(WorkActivityTracker);
