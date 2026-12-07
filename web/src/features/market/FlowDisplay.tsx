import { useState } from 'react';
import Decimal from 'decimal.js';
import type { EChartsCoreOption } from 'echarts/core';
import { Chart } from '../../components/Chart';
import { TableScroll } from '../../components/Common';
import { timestamp } from '../../format';
import { useThemeMode } from '../../hooks/useThemeMode';
import { chartThemeColors, type ChartThemeColors } from '../preferences/settings';
import { formatRealtimeDecimal } from '../realtime/format';
import type { SectorFlowResponse } from '../realtime/types';
import { flowChartGroups, type FlowChartGroup, type FlowMode, type FlowPoint } from './flow';
import './market.css';

const amount = (value: string | null | undefined) => value == null ? '不可用' : formatRealtimeDecimal(value);
const directionClass = (value: string | null | undefined) => value == null || new Decimal(value).isZero()
  ? undefined : new Decimal(value).isNegative() ? 'negative' : 'positive';
const basisName = (basis: FlowPoint['basis']) => basis === 'cumulative' ? '累计净流入' : basis === 'interval' ? '区间净流入' : '口径未知';
export function flowChartOption(group: FlowChartGroup, colors: ChartThemeColors): EChartsCoreOption {
  return {
    grid: { left: 76, right: 24, top: 36, bottom: 40 },
    xAxis: { type: 'time', axisLine: { onZero: true } },
    yAxis: { type: 'value', name: `${group.currency} / ${group.unit}`,
      min: group.min, max: group.max === group.min ? group.max + 1 : group.max,
      axisLine: { show: true } },
    tooltip: { trigger: 'axis', renderMode: 'richText' },
    // Bars carry signed amounts; no line can bridge a missing observation or lunch.
    series: [{
      name: basisName(group.basis), type: 'bar', barMaxWidth: 16,
      data: group.points.map((point, index) => ({
        value: [Date.parse(point.event_at), group.values[index]],
        itemStyle: { color: group.values[index] === null || group.values[index] === 0 ? colors.muted
          : group.values[index]! > 0 ? colors.up : colors.down },
      })),
    }],
  };
}
export function FlowDisplay({ response }: { response: SectorFlowResponse }) {
  const colors = chartThemeColors(useThemeMode() === 'dark');
  const [mode, setMode] = useState<FlowMode>('interval');
  const points: FlowPoint[] = response.data?.points ?? [];
  if (!points.length) return <p className="empty">当前题材没有授权的分时资金流记录。</p>;
  const units = [...new Set(points.map(point => point.unit))];
  const groups = flowChartGroups(points, mode);
  return <div className="market-v21-flow">
    <p className="muted">金额零轴 · 红色正净流入 / 绿色负净流出 · 缺口不连线、不补零；来源、批次、币种与口径分别展示，不在浏览器差分。</p>
    {units.length > 1 && <p className="muted">混合单位（{units.join('、')}），按单位拆分；未知口径仅保留审计记录。</p>}
    <label>资金流口径 <select aria-label="资金流口径" value={mode} onChange={event => setMode(event.target.value as FlowMode)}>
      <option value="interval">区间净流入（已归档差分）</option>
      <option value="raw">原始金额（累计 / 区间）</option>
    </select></label>
    {groups.map(group => <section key={group.key} aria-label={`${basisName(group.basis)} ${group.batch}`}>
      <p>{basisName(group.basis)} · {group.currency} / {group.unit} · {group.source} / {group.version} · 批次 {group.batch}</p>
      {group.values.some(value => value !== null) ? <Chart option={flowChartOption(group, colors)}
        description={`${basisName(group.basis)}，金额 ${group.currency} / ${group.unit}；零轴，红正绿负，缺口不连线；来源 ${group.source}，批次 ${group.batch}。下表提供等价原始数据。`} />
        : <p className="muted">此口径没有可画金额；保留缺口与原因，不补零。</p>}
    </section>)}
    {!groups.length && <p className="muted">口径或币种未知，图表不可用；不把原始累计金额当成区间流入。</p>}
    <TableScroll label="题材分时资金流审计记录横向滚动">
      <table className="responsive-record-table" aria-label="题材分时资金流审计记录">
        <thead><tr><th>来源时间 / 区间开始</th><th>原始金额 / 口径</th><th>区间净流入</th><th>单位 / 币种</th><th>批次 / 来源</th><th>状态</th></tr></thead>
        <tbody>{points.map((point, index) => <tr key={`${point.batch_id}:${point.source_id}:${point.event_at}:${index}`}>
          <th data-label="来源时间 / 区间开始"><time dateTime={point.event_at}>{timestamp(point.event_at)}</time>
            <small>{point.interval_start_at ? timestamp(point.interval_start_at) : '区间开始未知'}</small></th>
          <td data-label="原始金额 / 口径">{amount(point.net_inflow)}<small>{basisName(point.basis)}</small></td>
          <td data-label="区间净流入" className={directionClass(point.interval_net_inflow)}>
            {amount(point.interval_net_inflow)}</td>
          <td data-label="单位 / 币种">{point.unit}<small>{point.currency ?? '币种未知'}</small></td>
          <td data-label="批次 / 来源">{point.batch_id}<small>{point.source_id} / {point.source_version}</small></td>
          <td data-label="状态">原始：{point.unavailable_reason ?? '可用'}<small>区间：{point.interval_unavailable_reason ?? (point.interval_net_inflow == null ? 'basis_unknown' : '可用')}</small>
            <small>{point.continuity ?? '连续性未知'} · {point.session_id ?? '时段未知'} · {point.counter_id ?? '计数器未知'}</small></td>
        </tr>)}</tbody>
      </table>
    </TableScroll>
  </div>;
}
