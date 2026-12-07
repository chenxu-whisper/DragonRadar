import Decimal from 'decimal.js';
import type { Condition } from './types';
export const FACTORS: Record<string, string> = {
  close: 'currency', turnover: 'fraction', amount: 'currency', volume_ratio: 'ratio',
  momentum20: 'fraction', rsi14: 'points', pe_ttm: 'ratio', pb: 'ratio',
  net_flow: 'currency', roe: 'fraction', drawdown60: 'fraction',
};
export const OPERATORS: Record<string, string> = { gt: '>', ge: '>=', lt: '<', le: '<=', eq: '=' };
export function validateConditions(input: unknown): Condition[] {
  const fail = () => { throw new Error('仅支持1–16个白名单 AND 条件；请检查因子、单位与有限数值范围。'); };
  if (!Array.isArray(input) || input.length < 1 || input.length > 16) return fail();
  return input.map(value => {
    if (!value || typeof value !== 'object' || Array.isArray(value)) return fail();
    const row = value as Condition;
    if (Object.keys(row).some(key => !['factor', 'operator', 'value', 'unit'].includes(key))
      || !Object.hasOwn(FACTORS, row.factor) || row.unit !== FACTORS[row.factor]
      || !Object.hasOwn(OPERATORS, row.operator) || typeof row.value !== 'string'
      || row.value.length > 80 || !/^-?\d+(?:\.\d+)?$/.test(row.value)) return fail();
    const number = new Decimal(row.value);
    if (!number.isFinite() || (!['momentum20', 'net_flow'].includes(row.factor) && number.lt(0))
      || (row.unit === 'fraction' && row.factor !== 'momentum20' && number.gt(1))
      || (row.factor === 'rsi14' && number.gt(100))) return fail();
    return { ...row };
  });
}
export function transportConditions(input: Condition[]) {
  return validateConditions(input).map(row => ({ factor: row.factor, op: OPERATORS[row.operator], value: row.value }));
}
export function parseWireConditions(input: unknown): Condition[] {
  if (!Array.isArray(input)) throw new Error('条件必须为白名单数组');
  return validateConditions(input.map(item => {
    if (!item || typeof item !== 'object') throw new Error('条件格式无效');
    if (Object.keys(item).sort().join(',') !== 'factor,op,value') return item;
    return { factor: item.factor, operator: Object.keys(OPERATORS).find(key => OPERATORS[key] === item.op),
      value: item.value, unit: FACTORS[item.factor] };
  }));
}
