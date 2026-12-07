import type { LadderHistoryRow } from '../roles/types';
import type { PublicationSelection } from './model';

export function filterLadderRows(
  rows: LadderHistoryRow[], selection: PublicationSelection, securityIds: readonly string[] | null,
): LadderHistoryRow[] {
  if (securityIds === null) return rows;
  const members = new Set(securityIds);
  return rows.filter(row => row.snapshot_id === selection.snapshot && row.trade_date === selection.date)
    .map(row => ({
      ...row,
      cells: row.cells?.map(cell => {
        const stocks = cell.stocks.filter(stock => members.has(stock.security_id));
        return { ...cell, stocks, count: stocks.length };
      }) ?? null,
    }));
}
