import { useEffect, useState } from 'react';
import { ApiError } from '../../api';
import { useAccess, type Resource } from '../../hooks/useResource';
import { useSession } from '../review/SessionContext';
import { requestRealtime } from './client';
import { createPolling } from '../monitoring/polling';

export function useRealtimeResource<T>(
  path: string | null,
  refreshToken = 0,
  interval: number | null = null,
  expiresAt?: number,
): Resource<T> {
  const { denied, revoke, epoch } = useAccess();
  const { enabled, store } = useSession();
  const sessionEpoch = enabled ? store.epoch : 0;
  const locked = enabled && store.locked;
  const [count, setCount] = useState(0);
  const [result, setResult] = useState<{
    key: string | null;
    data?: T;
    error?: ApiError;
    loading: boolean;
  }>({ key: null, loading: false });
  const key = path && !denied && !locked ? `${epoch}:${sessionEpoch}:${path}` : null;

  useEffect(() => {
    if (!key || !path) {
      setResult({ key: null, loading: false });
      return;
    }
    setResult(previous => ({
      key,
      data: previous.key === key ? previous.data : undefined,
      error: previous.key === key ? previous.error : undefined,
      loading: true,
    }));
    const expired = () => expiresAt !== undefined && Date.now() >= expiresAt;
    const expire = () => {
      poll.dispose();
      setResult({ key: null, loading: false });
    };
    const poll = createPolling({
      interval,
      load: async signal => {
        await Promise.resolve();
        if (signal.aborted) throw new DOMException('请求已取消', 'AbortError');
        if (expired()) {
          expire();
          throw new DOMException('请求已过期', 'AbortError');
        }
        return requestRealtime<T>(path, { signal });
      },
      accept: data => {
        if (expired()) expire();
        else setResult({ key, data, loading: false });
      },
      reject: (error: unknown) => {
        if (error instanceof DOMException && error.name === 'AbortError') return;
        const failure = error instanceof ApiError ? error : new ApiError(0);
        if (enabled && failure.status === 401) {
          poll.dispose();
          window.dispatchEvent(new Event('private-session-lock'));
          setResult({ key: null, loading: false });
          return;
        }
        if (failure.status === 403 && failure.code === 'FORBIDDEN') {
          poll.dispose();
          setResult({ key, error: failure, loading: false });
          return;
        }
        if (failure.status === 403
          && (!enabled || failure.code === 'source_forbidden' || !failure.code)) {
          poll.dispose();
          revoke();
          if (enabled) window.dispatchEvent(new Event('private-source-revoked'));
          setResult({ key: null, loading: false });
          return;
        }
        const retain = failure.code !== 'malformed_response'
          && (failure.status === 0 || failure.status === 408 || failure.status >= 500);
        setResult(previous => ({
          key,
          data: retain && previous.key === key ? previous.data : undefined,
          error: failure,
          loading: false,
        }));
      },
    });
    const sync = () => {
      if (expired()) expire();
      else if (document.visibilityState === 'hidden' || !navigator.onLine) poll.pause();
      else poll.resume();
    };
    const expiryTimer = expiresAt === undefined ? undefined
      : setTimeout(expire, Math.max(0, expiresAt - Date.now()));
    if (interval !== null) {
      document.addEventListener('visibilitychange', sync);
      window.addEventListener('online', sync);
      window.addEventListener('offline', sync);
      sync();
    } else poll.resume();
    return () => {
      clearTimeout(expiryTimer);
      poll.dispose();
      if (interval !== null) {
        document.removeEventListener('visibilitychange', sync);
        window.removeEventListener('online', sync);
        window.removeEventListener('offline', sync);
      }
    };
  }, [path, key, count, refreshToken, revoke, enabled, interval, expiresAt]);

  const current = result.key === key && key !== null && !denied && !locked;
  return {
    data: current ? result.data : undefined,
    error: current ? result.error : undefined,
    loading: Boolean(key) && (!current || result.loading),
    refresh: () => setCount(value => value + 1),
  };
}
