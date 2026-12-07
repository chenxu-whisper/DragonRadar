import { Children, createElement, isValidElement, type ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import { MarketColumns, LadderSummaryView } from '../../src/features/market/MarketDisplay';
import { CandidateCards } from '../../src/features/roles/CandidateCards';
import { FlowLedger } from '../../src/features/realtime/RealtimePanel';
import { validateSectorFlowResponse } from '../../src/features/realtime/client';
import type { FlowPoint } from '../../src/features/market/flow';
import { flowChartGroups } from '../../src/features/market/flow';
import { flowChartOption } from '../../src/features/market/FlowDisplay';
import { chartThemeColors } from '../../src/features/preferences/settings';

const selection = { date: '2026-11-24', snapshot: 'publication-a', sector: 'topic-a' };
const pool = { expected: 3, valid: 2, excluded: 0, missing: 1 };
describe('v21 market renderers', () => {
  it('bucket activation sends exact archived IDs and clearing removes the filter', () => {
    const bucket = { boards: 5, at_least: true, count: 2, security_ids: ['b', 'a'], ratio: 1 };
    const calls: unknown[] = [];
    const props = { selection, data: { rule_version: 'ladder-summary-v1' as const, trade_date: selection.date,
      denominator: 2, observed_limit_up_count: 2, reason: null, coverage: pool, buckets: [bucket] },
    onFilter: (value: unknown) => calls.push(value) };
    function buttons(node: ReactNode): { 'aria-label'?: string; children?: ReactNode; onClick?: () => void }[] {
      return Children.toArray(node).flatMap(child => {
        if (!isValidElement<{ children?: ReactNode; onClick?: () => void }>(child)) return [];
        return [...(child.type === 'button' ? [child.props] : []), ...buttons(child.props.children)];
      });
    }
    buttons(LadderSummaryView(props)).find(button => button['aria-label'] === '筛选5板及以上')!.onClick!();
    expect(calls).toEqual([bucket]);
    buttons(LadderSummaryView({ ...props, selectedBoards: 5 }))
      .find(button => button.children === '清除档位筛选')!.onClick!();
    expect(calls).toEqual([bucket, null]);
  });
  it('renders genuine proportional meters and selectable archived buckets', () => {
    const html = renderToStaticMarkup(createElement(LadderSummaryView, { selection, onFilter: () => {}, selectedBoards: 5, data: {
      rule_version: 'ladder-summary-v1', trade_date: selection.date, denominator: 3,
      observed_limit_up_count: 3, reason: null, coverage: { expected: 3, valid: 3, excluded: 0, missing: 0 },
      buckets: [5, 4, 3, 2, 1].map(boards => ({ boards, at_least: boards === 5,
        count: boards === 5 ? 2 : boards === 1 ? 1 : 0,
        security_ids: boards === 5 ? ['a', 'b'] : boards === 1 ? ['c'] : [],
        ratio: boards === 5 ? 2 / 3 : boards === 1 ? 1 / 3 : 0 })),
    } }));
    expect(html).toContain('role="meter"');
    expect(html).toContain('width:66.66666666666666%');
    expect(html).toContain('aria-label="筛选5板及以上" aria-pressed="true"');
    expect(html).toContain('清除档位筛选');
  });
  it.each([null, 0])('does not draw a ratio for denominator %s', denominator => {
    const html = renderToStaticMarkup(createElement(LadderSummaryView, { selection, data: {
      rule_version: 'ladder-summary-v1', trade_date: selection.date, denominator,
      observed_limit_up_count: 0, reason: denominator === 0 ? 'no_limit_up_members' : 'incomplete_limit_event_coverage',
      coverage: pool, buckets: [{ boards: 5, at_least: true, count: 0, security_ids: [], ratio: null }],
    } }));
    expect(html).not.toContain('role="meter"');
    expect(html).not.toContain('width:');
    expect(html).toContain('占比不可用');
  });
  it('renders two labelled sides with signed movement and publication-bound links', () => {
    const html = renderToStaticMarkup(createElement(MarketColumns, { selection, columns: {
      gainers: [{ sector_id: 'topic-a', name: '上涨题材', change_ratio: 0.2 }],
      losers: [{ sector_id: 'topic-b', name: '下跌题材', change_ratio: -0.1 }],
    } }));
    expect(html).toContain('领涨题材');
    expect(html).toContain('领跌题材');
    expect(html).toContain('+20.00%');
    expect(html).toContain('-10.00%');
    expect(html).toContain('snapshot=publication-a');
    expect(html).toContain('sector=topic-b');
  });
  it('makes old archives unavailable rather than a complete empty top ten', () => {
    const html = renderToStaticMarkup(createElement(MarketColumns, { selection, columns: null }));
    expect(html).toContain('归档不可用');
    expect(html).not.toContain('暂无正收益题材');
  });
  it('shows ladder coverage and unknown denominator with real member drilldown', () => {
    const html = renderToStaticMarkup(createElement(LadderSummaryView, { selection, data: {
      rule_version: 'ladder-summary-v1', trade_date: selection.date, denominator: null,
      observed_limit_up_count: 2, reason: 'incomplete_limit_event_coverage', coverage: pool,
      buckets: [5, 4, 3, 2, 1].map(boards => ({ boards, at_least: boards === 5, count: boards === 5 ? 2 : 0,
        security_ids: boards === 5 ? ['a', 'b'] : [], ratio: null })),
    } }));
    expect(html).toContain('完整分母未知');
    expect(html).toContain('有效 2/3');
    expect(html).toContain('缺失 1');
    expect(html).toContain('5板及以上');
    expect(html).toContain('security=a');
    expect(html).not.toContain('0.00%');
  });
  it('renders genuine candidates in order and labels missing slots without approving roles', () => {
    const candidates = ['b', 'a'].map(security_id => ({ security_id, name: security_id, rank: 1,
      sector_id: 'topic-a', boards: 2, evidence_status: 'candidate' as const }));
    const html = renderToStaticMarkup(createElement(CandidateCards, { candidates, display: null, selection, approved: true }));
    expect(html.indexOf('security=b')).toBeLessThan(html.indexOf('security=a'));
    expect(html).toContain('候选空缺');
    expect(html).toContain('并列');
    expect(html).toContain('展示分不可用');
    const unapproved = renderToStaticMarkup(createElement(CandidateCards, { candidates, display: null, selection, approved: false }));
    expect(unapproved).not.toContain('security=b');
    expect(unapproved).toContain('规则尚未批准');
  });
});

const flowPoint = {
  batch_id: 'batch-1', source_id: 'feed', source_version: 'v1', sector: 'topic-a',
  event_at: '2026-11-24T01:31:00Z', available_at: '2026-11-24T01:31:01Z',
  net_inflow: '100.25', unit: 'yuan', unavailable_reason: null, amount: '100.25',
  currency: 'CNY', basis: 'cumulative', interval_start_at: '2026-11-24T01:30:00Z',
  source_sequence: 2, session_id: 'am', counter_id: 'counter', continuity: 'contiguous',
  raw_unavailable_reason: null, interval_basis: 'interval', interval_net_inflow: '-4.75',
  interval_unavailable_reason: null,
} satisfies FlowPoint;
function flowResponse(point: Record<string, unknown> = flowPoint) {
  return { trade_date: selection.date, snapshot_id: null, as_of: '2026-11-24T02:00:00Z',
    source: 'feed', source_version: 'v1', rule_version: null, quality_flags: [],
    basis: { unit: 'yuan', currency: 'CNY', price_type: 'raw', benchmark: null },
    coverage: { expected: 1, valid: 1, excluded: 0, missing: 0 },
    data: { status: 'complete', points: [point] } };
}
describe('flow additive contract', () => {
  it.each(['0', '-0', '0.00'])('does not color a known zero interval %s as an inflow or outflow', value => {
    const response = validateSectorFlowResponse(flowResponse({ ...flowPoint, interval_net_inflow: value }),
      { date: selection.date, sectorId: 'topic-a' });
    const html = renderToStaticMarkup(createElement(FlowLedger, { response }));
    expect(html).not.toContain('data-label="区间净流入" class="positive"');
    expect(html).not.toContain('data-label="区间净流入" class="negative"');
  });
  it('renders zero-inclusive signed bars with no line series across gaps', () => {
    const groups = flowChartGroups([flowPoint, { ...flowPoint, event_at: '2026-11-24T01:32:00Z',
      interval_net_inflow: null, interval_unavailable_reason: 'stream_gap' }], 'interval');
    const colors = chartThemeColors(false);
    const option = flowChartOption(groups[0], colors);
    expect(option.yAxis).toMatchObject({ min: -4.75, max: 0 });
    expect(option.series).toMatchObject([{ type: 'bar', data: [
      { value: [Date.parse(flowPoint.event_at), -4.75], itemStyle: { color: colors.down } },
      { value: [Date.parse('2026-11-24T01:32:00Z'), null] },
    ] }]);
  });
  it('accepts explicit cumulative/interval metadata without altering original amounts', () => {
    const response = validateSectorFlowResponse(flowResponse(), { date: selection.date, sectorId: 'topic-a' });
    const point = response.data!.points[0] as FlowPoint;
    expect(point.net_inflow).toBe('100.25');
    expect(point.interval_net_inflow).toBe('-4.75');
    expect(point.currency).toBe('CNY');
    expect(point.basis).toBe('cumulative');
    const html = renderToStaticMarkup(createElement(FlowLedger, { response }));
    expect(html).toContain('累计净流入');
    expect(html).toContain('区间净流入');
    expect(html).toContain('-4.75');
    expect(html).toContain('零轴');
    expect(html).toContain('CNY');
  });
  it.each([
    { basis: 'turnover' }, { interval_basis: 'cumulative' }, { amount: '99' },
    { interval_net_inflow: null, interval_unavailable_reason: null },
    { currency: null }, { interval_start_at: '2026-11-24T01:32:00Z' },
  ])('rejects inconsistent semantics %j', change => {
    expect(() => validateSectorFlowResponse(flowResponse({ ...flowPoint, ...change }),
      { date: selection.date, sectorId: 'topic-a' })).toThrow();
  });
});
