import type { Asset, Density, Period } from './types';

// Frozen public rule summaries; availability and performance always come from archived reads.
const definitions = [
  ['情绪龙头', 'D', '同发布情绪候选合格且无降级；首次封板≤10:30，换手率3%–25%。'],
  ['龙头策略', 'D', '题材超额20日收益>0；首次封板≤10:30，换手3%–25%，成交额≥1亿，收盘>MA20。'],
  ['涨停基因', 'D', '近20日收盘涨停≥2次；最低≤MA10×1.02，收盘≥MA10且不低于开盘。'],
  ['底部放量', 'DE', '20周期动量≤−15%，位于此前区间底部30%；量比≥2，前5根量比均<2，收阳。'],
  ['放量突破', 'DEM', '收盘突破此前20根最高价，量比≥1.5；基期不含当前周期。'],
  ['资金热度', 'D', '真实授权净流入>0且占成交额≥5%，量比≥1.5，收盘>MA20。'],
  ['趋势质量', 'D', '收盘>MA20>MA60，MA20上升；成交额≥1亿，年报ROE≥10%，现金流/正净利≥0.8。'],
  ['低波质量', 'D', '20日收益波动≤2%，回撤≤10%，0<PE≤30且净利>0。'],
  ['均线金叉', 'DEM', 'MA5上穿MA10且高于MA20，量比≥1.2。'],
  ['均线多头', 'DEM', '收盘>MA5>MA10>MA20，三条均线均较前一期上升。'],
  ['缩量回踩', 'DEM', 'MA10>上升MA20；最低在MA20×0.98至MA10×1.01，收盘≥MA10，量比≤0.8。'],
  ['箱体震荡', 'DEM', '此前20根箱体振幅5%–20%，收盘在箱体内底部30%。'],
  ['箱体首板突破', 'D', '此前20日箱体振幅15%–25%且无涨停；当日收盘涨停突破上沿，量比≥1.5。'],
  ['一阳夹三阴', 'DE', '大阳涨≥4%后连续3根小阴各跌≤2%，缩量且均在大阳高低范围内。'],
  ['缠论', 'DEM', 'chan-confirmed-v1：包含处理、严格分型、确认笔/线段/中枢；仅最后确认的一/二/三买。'],
  ['波浪理论', 'DEM', 'wave-confirmed-v1：左右各2根确认摆动；枚举80根内全部有效五浪及ABC支撑，不回填未来。'],
  ['L1-L2 量价共振', 'DE', 'L1突破20根前高且量比≥1.5；3根缩量≤L1的70%，守住L1开盘；L2突破L1高点。'],
  ['W 底突破', 'DE', '40根内双底间隔5–25根，低点差≤5%；放量上穿颈线，保留全部合格底对。'],
  ['RSI 超卖反转', 'DEM', 'Wilder RSI14前一期<30、当前≥30并上升，收盘>开盘。'],
  ['MACD 金叉', 'DEM', 'MACD(12,26,9) DIF上穿DEA，柱线由非正转正；EMA以周期均值初始化。'],
  ['热点题材', 'D', '同发布题材强度分位≥80%，超额20日收益>0；72小时内直接确认正向消息。'],
  ['事件驱动', 'D', '72小时内直接、确认、正向有效业绩/政策/产品/合同事件，收盘>MA5。'],
  ['预期重估', 'D', '同口径实际/首次发布前最近正预期−1≥10%，实际首次可用距截止≤72小时。'],
  ['成长质量', 'D', '完整可比年报营收增长≥15%，净利增长≥20%，ROE≥12%，两年净利>0，现金流/净利≥0.8。'],
  ['稳健价值', 'D', '净利>0，0<PE≤20，0<PB≤2，成交额≥5000万；收盘≥不下降MA20。'],
  ['低位反弹精选', 'D', '明确沪深主板；价格3–30，成交≥5000万，换手1%–15%，60日回撤20%–60%，收盘>MA5；四维等权分位。'],
  ['打板涨停回调', 'D', '前5日至少一次涨停、今日非涨停；MA5≥MA10，最低≤MA5×1.02，收盘≥MA10，量比≤0.8。'],
  ['二进三竞价爆量', 'D', '前日恰好二连板；09:25竞价量/前5日同阶段均量≥2，竞价涨幅1%–3%。'],
  ['情绪周期', 'D', '同发布近3次已物化温度连续上升且>0，炸板率≤30%；当日正收益且收盘>MA5。非FAC-M01。'],
  ['均衡多因子', 'D', '完整同日池：估值、真实资金、20日动量、低波动四等权分位；Top20保留边界同分。'],
  ['双低选股', 'D', '低估值+活跃度：净利>0，0<PE≤20，0<PB≤2，换手3%–15%，量比≥1.2；非可转债公式。'],
] as const;
export const CATALOG = definitions.map(([name, scopes, description], index) => ({
  id: `builtin_${String(index + 1).padStart(2, '0')}`,
  ruleId: `ST${String(index + 1).padStart(2, '0')}`, name, scopes, description,
}));
export function supports(row: typeof CATALOG[number], asset: Asset, period: Period) {
  const daily = row.scopes.includes(asset === 'stock' ? 'D' : 'E');
  return period === 'all' ? daily || row.scopes.includes('M') : period === 'minute' ? row.scopes.includes('M') : daily;
}
const standard = ['identity', 'score', 'close', 'change_pct', 'amount', 'volume_ratio', 'rsi14',
  'momentum_60d', 'continuity_boards', 'signal_tags', 'concept_tags', 'industry'] as const;
export function columnsFor(density: Density): readonly string[] {
  return density === 'hidden' ? ['identity', 'score', 'change_pct']
    : density === 'compact' ? standard.slice(0, 8)
      : density === 'detailed' ? [...standard, 'factors'] : standard;
}
