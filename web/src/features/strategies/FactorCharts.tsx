import { radarModel, trendModel } from './display';
import type { FactorDetail, Selection } from './types';

export function FactorCharts({ data, selection }: { data: FactorDetail; selection: Selection }) {
  const radar = radarModel(data.display, data.factors), trend = trendModel(data.display, selection, data.security_id);
  const polar = (index: number, length: number, radius: number) => {
    const angle = index * Math.PI * 2 / length - Math.PI / 2;
    return [160 + Math.cos(angle) * radius, 160 + Math.sin(angle) * radius];
  };
  return <div className="strategy-charts">
    <section aria-label="因子尺度展示"><h3>因子雷达</h3>
      {radar.available ? <>
        <svg viewBox="0 0 320 320" role="img" aria-label="因子雷达图" tabIndex={0}>
          <title>因子雷达图</title><desc>按明确合法尺度归一化至零到一，仅用于展示，不改变信号或评分。轴范围与原值见下表。</desc>
          {[0.25, 0.5, 0.75, 1].map(scale => <polygon key={scale} className="strategy-chart-grid"
            points={radar.axes.map((_, i) => polar(i, radar.axes.length, 100 * scale).join(',')).join(' ')} />)}
          {radar.axes.map((axis, i) => {
            const [x, y] = polar(i, radar.axes.length, 100), [tx, ty] = polar(i, radar.axes.length, 132);
            return <g key={axis.factor}><line x1="160" y1="160" x2={x} y2={y} className="strategy-chart-grid" />
              <text x={tx} y={ty} textAnchor="middle" dominantBaseline="middle">{i + 1}</text></g>;
          })}
          <polygon className="strategy-radar-values" points={radar.axes.map((axis, i) =>
            polar(i, radar.axes.length, 100 * axis.normalized).join(',')).join(' ')} />
        </svg>
        <p>独立展示尺度 0–1，不是策略分数；轴编号对应下表。</p>
        <table className="strategy-factor-values" aria-label="雷达轴尺度表"><thead><tr><th>轴</th><th>原值 / 单位</th><th>合法范围</th></tr></thead>
          <tbody>{radar.axes.map((axis, i) => <tr key={axis.factor}><th scope="row">{i + 1}. {axis.factor}</th>
            <td>{axis.value} {axis.unit}</td><td>{axis.min} 至 {axis.max}</td></tr>)}</tbody></table>
      </> : <p>雷达图不可用：{radar.reason}</p>}
    </section>
    <section aria-label="冻结趋势展示"><h3>趋势缩略图</h3>
      {trend.available ? <>
        <p>{trend.currency} · {trend.price_basis} · 冻结截止 {trend.cutoff}</p>
        <svg viewBox="0 0 400 180" role="img" aria-label="冻结收盘价趋势" tabIndex={0}>
          <title>冻结收盘价趋势</title><desc>同一运行冻结的收盘价，横轴为归档时间，纵轴为收盘价；精确值见等价数据表。</desc>
          <path d="M20 15V155H380" className="strategy-chart-grid" />
          <polyline className="strategy-trend-values" points={trend.points.map(p => `${20 + p.x * 360},${15 + p.y * 140}`).join(' ')} />
        </svg>
        <p>纵轴 {trend.min} 至 {trend.max} {trend.currency}，非零起点；横轴 {trend.points[0].end_at} 至 {trend.points.at(-1)!.end_at}。</p>
        <details><summary>冻结趋势等价数据表</summary>
          <table className="strategy-factor-values" aria-label="冻结趋势等价数据表"><thead><tr><th>结束时间</th><th>收盘价 ({trend.currency})</th></tr></thead>
            <tbody>{trend.points.map(point => <tr key={point.end_at}><th scope="row">{point.end_at}</th><td>{point.close}</td></tr>)}</tbody></table>
        </details>
      </> : <p>趋势缩略图不可用：{trend.reason}</p>}
    </section>
  </div>;
}
