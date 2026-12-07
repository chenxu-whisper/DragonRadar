# v2.1 市场与梯队展示契约

## 发布与读取

`materialize_market` 在发布阶段新增 `ladder_summary`、`leader_display`，
并在 `sector_flow` 存储 `gainers`、`losers`。整个物化过程固定 Decimal34。
HTTP GET 仅校验和投影归档，不计算新的指标或评分。
旧快照不含新增块时，返回 null/`materialization_unavailable`；
新增块损坏时返回 503 `DATA_UNAVAILABLE`，不回退重算。

`GET /api/limit-up/ladder-summary?date=YYYY-MM-DD&snapshot_id=UUID&sector=...`
遵循既有快照选择和当前来源权限。sector 可选，未知题材返回404。
返回既有 envelope，data 为：

- rule_version=`ladder-summary-v1`、trade_date；
- denominator：已知完整池中的收盘涨停证券数，输入不完整为 null；
- observed_limit_up_count：实际观察到的涨停证券数，不能代替完整分母；
- coverage：expected/valid/excluded/missing，严格划分证券池；
- buckets：顺序固定5、4、3、2、1；5的at_least=true表示5板及以上；
  各有 count、security_ids、ratio。零分母或未知分母的 ratio 为 null；
- reason：不完整为 incomplete_limit_event_coverage；
  完整且无涨停为 no_limit_up_members。

同一证券只计一次，明确停牌是合法排除；非股票不进入市场股票池。
题材摘要使用截止时间可见成员集及完整成员覆盖证据，截止时间为
行情/题材 as_of 的较早值。限价事件的 available_at 也须满足该截止。
数据来自与现有热力图一致的发布限价事件，不使用“当前页”作为分母。

## 三龙头展示分

`GET /api/role/candidates` 保持原 candidates、rank、并列与资格判断。
追加独立 `leader_display` 块及 `leader_display_reason`。
该块包含 rule_version=`leader-display-v1`，topics 列表及各题材的
coverage/reason/members。members 不作为角色排名，前端必须按既有
candidates 顺序关联题材、证券，取最多三个真实候选。
没有三个候选时明确显示空缺，不从评分池补选。

每个评分成员有 score、components、reason。分数及分量以精确十进制
字符串传输，公式为100×(.40×涨幅分位+.30×换手分位+.30×成交额分位)。
分位使用完整合格题材池的平均秩 `(rank−1)/(n−1)`。
components 的 change_ratio/turnover/amount 分别包含 raw、percentile、
weight、contribution。任何缺值、混币种、成员覆盖不完整或n<2均不评分。
停牌合法排除；分子与均值不补零，缺项权重不分摊。
涨幅用原行情有效前收（或明确前一交易日价格），该参考价格同样不得
晚于题材与行情共同 cutoff。新增分数不代表胜率或正式角色资格。

## 领涨领跌

`GET /api/market/sector-flow` 保留 sectors/top_n 旧语义，新增归档
gainers/losers，各从发布题材全集筛选最多10项。gainers按正收益降序，
losers按负收益升序，并列以sector_id排序；零和未知不进入任一侧。
两列允许不足10项。旧快照没有这些字段时返回null，不视为零条完整结果。
两侧链接携带同一 publication/date，不因页面实时数据更新而改变快照。

资金流的币种、累计/区间差分和来源授权另见 `fund-flow-v1.md`。
