import { expect, it } from 'vitest';
import { filterLadderRows } from '../../src/features/market/ladder';
import type { LadderHistoryRow } from '../../src/features/roles/types';

const selection = { snapshot: 'archive', date: '2026-11-25' };
const stock = (security_id: string) => ({ security_id, name: security_id, roles: [], sector_id: 's' });
const common = { rule_version: 'rule', status: 'available' as const, reasons: [], coverage: null };
const rows: LadderHistoryRow[] = [
  { ...common, trade_date: selection.date, snapshot_id: selection.snapshot, columns: [1, 5, 6], total: 4,
    cells: [{ boards: 1, count: 1, stocks: [stock('a')] },
      { boards: 5, count: 2, stocks: [stock('b'), stock('c')] },
      { boards: 6, count: 1, stocks: [stock('d')] }] },
  { ...common, trade_date: '2026-11-24', snapshot_id: 'older', columns: [1], total: 1,
    cells: [{ boards: 1, count: 1, stocks: [stock('b')] }] },
];
it('filters by archived security membership including 5+, preserving cell/member order', () => {
  const before = structuredClone(rows);
  const result = filterLadderRows(rows, selection, ['d', 'c', 'b']);
  expect(result).toHaveLength(1);
  expect(result[0].cells?.flatMap(cell => cell.stocks.map(item => item.security_id))).toEqual(['b', 'c', 'd']);
  expect(rows).toEqual(before);
});
it('does not apply the membership to a different snapshot or historical date', () => {
  expect(filterLadderRows(rows, { ...selection, snapshot: 'wrong' }, ['a'])).toEqual([]);
  expect(filterLadderRows(rows, { ...selection, date: '2026-11-24' }, ['b'])).toEqual([]);
});
it('keeps an empty bucket empty and restores original rows when cleared', () => {
  expect(filterLadderRows(rows, selection, [])[0].cells?.flatMap(cell => cell.stocks)).toEqual([]);
  expect(filterLadderRows(rows, selection, null)).toBe(rows);
});
