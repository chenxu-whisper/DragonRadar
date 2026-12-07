import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { expect, it } from 'vitest';
import { StrategyResults, FactorValues } from '../../src/features/strategies/Results';
import { parseState } from '../../src/state';
import Strategies from '../../src/pages/Strategies';

it('renders all 31 real cards without fabricated runs or win rates', () => {
  const state = parseState('?view=strategies', false, true).state;
  const html = renderToStaticMarkup(createElement(Strategies, { state, patch: () => true, refreshToken: 0, open: () => {}, asOf: '', version: '' }));
  expect(html.match(/data-strategy-id=/g)).toHaveLength(31);
  expect(html).toContain('ST31');
  expect(html).toContain('未归档');
  expect(html).not.toContain('98.96');
});
it('hidden results remain usable and accessible and preserve precise unavailable factors', () => {
  const row = { security_id: 'S1', code: '000001', name: '测试股', score: null, change_pct: '0.1',
    amount: null, volume_ratio: null, rsi14: null, momentum_60d: null, continuity_boards: null,
    signal_tags: [], concept_tags: [], industry: null };
  const html = renderToStaticMarkup(createElement(StrategyResults, {
    rows: [row], density: 'hidden', selected: [], onSelect: () => {}, onOpen: () => {}, selectable: true,
    selection: { strategy: 'builtin_01', run: 'run_01', snapshot: 'snap', date: '2026-09-18', page: 1, density: 'hidden', q: '' },
  }));
  expect(html).toContain('000001');
  expect(html).toContain('测试股');
  expect(html).toContain('+10.00%');
  expect(html).toContain('评分');
  expect(html).not.toContain('成交额');
  expect(html).toContain('aria-expanded="false"');
  const factors = renderToStaticMarkup(createElement(FactorValues, { factors: [
    { factor: 'FAC-M01', value: null, unit: 'fraction', status: 'input_unavailable', reason: 'source_missing' },
    { factor: 'amount', value: '9007199254740993.1234', unit: 'currency', status: 'available' },
  ] }));
  expect(factors).toContain('source_missing');
  expect(factors).toContain('9007199254740993.1234');
});
