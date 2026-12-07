import { useEffect, useRef, useState } from 'react';
import { ApiError } from '../../api';
import { useAccess } from '../../hooks/useResource';
import { useSession } from '../review/SessionContext';
import { readMonitoring } from './client';
import { monitoringContext } from './context';
import { createPolling } from './polling';
import type { ArchiveResponse, Query } from './types';

export interface Selection { snapshot: string; date: string; publicationAsOf?: string; refreshToken: number }
type RequestBase = Omit<Query, 'as_of' | 'page' | 'batch_id'>;
export function useMonitoring(base: RequestBase | null, selection: Selection, latest: boolean) {
  const { denied, revoke, epoch } = useAccess();
  const { enabled, store } = useSession();
  const sessionEpoch = enabled ? store.epoch : 0;
  const barrier = useRef<{ access?: number; session?: number }>({});
  const blocked = denied || (enabled && store.locked)
    || barrier.current.access === epoch || barrier.current.session === sessionEpoch;
  const key = JSON.stringify([base, selection.snapshot, selection.date, selection.publicationAsOf, latest, epoch, sessionEpoch]);
  const [paging, setPaging] = useState<{ key: string; page: number; batch_id: string; as_of: string }>();
  const [state, setState] = useState<{
    key: string; page: number; response?: ArchiveResponse; asOf?: string; live?: boolean; loading: boolean; error?: string;
  }>({ key: '', page: 1, loading: false });
  const [paused, setPaused] = useState(false);
  const pin = useRef<{ key: string; batch_id: string; as_of: string } | undefined>(undefined);
  const page = paging?.key === key ? paging.page : 1;
  const pagePin = page > 1 && paging?.key === key ? paging : undefined;
  const [, tick] = useState(0);
  useEffect(() => {
    if (blocked || !base || page !== 1 || !monitoringContext(selection.date, selection.publicationAsOf, latest)?.live) return;
    // Display age advances even offline; this clock never issues a read.
    const update = () => tick(value => value + 1);
    const timer = setInterval(update, 1000);
    document.addEventListener('visibilitychange', update);
    return () => { clearInterval(timer); document.removeEventListener('visibilitychange', update); };
    // key includes source, date, publication and mode.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, page, blocked]);
  useEffect(() => {
    const initialContext = monitoringContext(selection.date, selection.publicationAsOf, latest);
    setState({ key, page, loading: Boolean(!blocked && base && initialContext) });
    if (blocked) { pin.current = undefined; setPaging(undefined); return; }
    if (!base || !initialContext) return;
    const clear = () => {
      poll.dispose();
      pin.current = undefined;
      setPaging(undefined);
      setState({ key, page: 1, loading: false });
    };
    // Events invalidate sibling requests synchronously, before provider rerenders.
    const sourceRevoked = () => { barrier.current.access = epoch; clear(); };
    const sessionLocked = () => { barrier.current.session = sessionEpoch; clear(); };
    const poll = createPolling({
      interval: initialContext.live && page === 1 ? (base.kind === 'overseas' ? 300000 : 30000) : null,
      load: async signal => {
        const context = monitoringContext(selection.date, selection.publicationAsOf, latest);
        if (!context) throw new Error('Publication unavailable');
        const historyPin = pin.current?.key === key && pin.current.as_of === selection.publicationAsOf ? pin.current : undefined;
        const bound = pagePin && (context.live || pagePin.as_of === selection.publicationAsOf)
          ? pagePin : !context.live ? historyPin : undefined;
        const query: Query = { ...base, as_of: bound?.as_of ?? context.as_of, page,
          ...(bound ? { batch_id: bound.batch_id } : {}) };
        return { response: await readMonitoring(query, signal), asOf: query.as_of, live: context.live && !bound };
      },
      accept: ({ response, asOf, live }) => {
        if (response.data) pin.current = { key, batch_id: response.data.batch_id, as_of: asOf };
        setState({ key, page, response, asOf, live, loading: false });
      },
      reject: error => {
        if (error instanceof DOMException && error.name === 'AbortError') return;
        if (error instanceof ApiError) {
          if (enabled && error.status === 401) {
            window.dispatchEvent(new Event('private-session-lock'));
            return;
          }
          if (error.status === 403 && (!enabled || error.code === 'source_forbidden' || !error.code)) {
            revoke();
            window.dispatchEvent(new Event('private-source-revoked'));
            return;
          }
          if (error.status === 403) poll.dispose();
        }
        setState({ key, page, loading: false, error: error instanceof ApiError ? error.message : '监测读取失败，已清除旧内容。' });
      },
    });
    const sync = () => {
      const unavailable = document.visibilityState === 'hidden' || !navigator.onLine;
      setPaused(unavailable);
      if (unavailable) poll.pause(); else poll.resume();
    };
    document.addEventListener('visibilitychange', sync);
    window.addEventListener('private-source-revoked', sourceRevoked);
    window.addEventListener('private-session-lock', sessionLocked);
    window.addEventListener('online', sync); window.addEventListener('offline', sync);
    sync();
    return () => {
      poll.dispose();
      document.removeEventListener('visibilitychange', sync);
      window.removeEventListener('private-source-revoked', sourceRevoked);
      window.removeEventListener('private-session-lock', sessionLocked);
      window.removeEventListener('online', sync); window.removeEventListener('offline', sync);
    };
    // key captures the complete request and publication identity.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, page, pagePin?.batch_id, pagePin?.as_of, selection.refreshToken, blocked, revoke, enabled]);
  const current = !blocked && state.key === key && state.page === page ? state : { key, page, loading: Boolean(base && !blocked) };
  return {
    ...current, paused, page,
    freshnessAsOf: current.live && page === 1 ? new Date().toISOString() : current.asOf,
    changePage(next: number) {
      const data = current.response?.data;
      if (!data || !current.asOf || next < 1 || next > Math.ceil(data.total / data.page_size)) return;
      setPaging({ key, page: next, batch_id: data.batch_id, as_of: current.asOf });
    },
  };
}
