import 'fake-indexeddb/auto';
import { expect, it } from 'vitest';
import { LocalRepository } from '../../src/repositories/local/repository';
import { bulkWatch } from '../../src/features/strategies/watch';

it('bulk watch writes atomically, preserves original snapshots and replays the same command', async () => {
  const repo = new LocalRepository(`strategy-${crypto.randomUUID()}`);
  const items = [{ security_id: 'S1', name: 'One' }, { security_id: 'S2', name: 'Two' }];
  await bulkWatch(repo, items, 'snapshot-1', '2026-09-18', 'command-1');
  expect((await repo.listWatchlist()).length).toBe(2);
  await bulkWatch(repo, items, 'snapshot-1', '2026-09-18', 'command-1');
  await bulkWatch(repo, items, 'snapshot-2', '2026-09-19', 'command-2');
  expect((await repo.listWatchlist()).every(row => row.snapshot_id === 'snapshot-1' && row.revision === 1)).toBe(true);
  await expect(bulkWatch(repo, [{ security_id: 'S3', name: 'Three' }], 'snapshot-1', '2026-09-18', 'command-1')).rejects.toThrow();
  expect((await repo.listWatchlist()).length).toBe(2);
  repo.close();
});
