import type { LocalRepository, LocalWatch } from '../../repositories/local/repository';

const read = <T,>(request: IDBRequest<T>) => new Promise<T>((resolve, reject) => {
  request.onsuccess = () => resolve(request.result); request.onerror = () => reject(request.error);
});
export async function bulkWatch(repo: LocalRepository, items: { security_id: string; name: string | null }[],
  snapshot: string, date: string, key: string): Promise<void> {
  if (!items.length || items.length > 50 || !snapshot || !key || items.some(row => !row.security_id)
    || new Set(items.map(row => row.security_id)).size !== items.length) throw new Error('批量自选参数无效');
  const profile = await repo.profile(), db = await repo.connect();
  const payload = JSON.stringify([items, snapshot, date]);
  const tx = db.transaction(['watchlist', 'commands'], 'readwrite');
  const done = new Promise<void>((resolve, reject) => {
    tx.oncomplete = () => resolve(); tx.onabort = () => reject(tx.error || new Error('本地事务失败，未保存'));
    tx.onerror = () => {};
  });
  const rows: LocalWatch[] = [];
  try {
    const commands = tx.objectStore('commands'), store = tx.objectStore('watchlist');
    const previous = await read(commands.get([profile, `strategy-bulk:${key}`]));
    if (previous) {
      if (previous.payload !== payload) throw new Error('幂等键冲突，保留选择');
      rows.push(...previous.result);
    } else {
      for (const item of items) {
        const current = await read(store.get([profile, item.security_id])) as LocalWatch | undefined;
        const now = new Date().toISOString();
        const next: LocalWatch = current?.active ? current : {
          ...current, local_profile_id: profile, security_id: item.security_id,
          snapshot_id: current?.snapshot_id ?? snapshot, active: true,
          revision: (current?.revision ?? 0) + 1, added_at: current?.added_at ?? now, updated_at: now,
          watch_id: current?.watch_id ?? `local:${item.security_id}`,
          context: current?.context ?? { trade_date: date, security_name: item.name, sector_id: null, sector_name: null },
        };
        store.put(next); rows.push(next);
      }
      commands.add({ local_profile_id: profile, key: `strategy-bulk:${key}`, payload, result: rows });
    }
    await done;
  } catch (error) {
    try { tx.abort(); } catch { /* transaction already settled */ }
    await done.catch(() => {}); throw error;
  }
  const saved = await repo.listWatchlist();
  if (rows.some(row => !saved.some(actual => actual.security_id === row.security_id
    && actual.revision === row.revision && actual.active && actual.snapshot_id === row.snapshot_id))) {
    throw new Error('提交后回读不一致，请保留选择并重试原命令');
  }
  if (typeof BroadcastChannel !== 'undefined') {
    const channel = new BroadcastChannel(`dr-sync:${db.name}`);
    channel.postMessage({ store: 'watchlist', key, revision: 1 }); channel.close();
  }
}
