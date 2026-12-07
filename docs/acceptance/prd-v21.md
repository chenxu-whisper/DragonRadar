# PRD v2.1 开发与验收记录

日期：2026-11-25。当前状态：整合验证进行中，尚未完成最终验收。

## 源码与运行边界

- 批准范围：全部 v2.1 P0/P1 变更与 31 个内置策略。
- 基线：`0d3f67540345a30c8056b471a1549d29a5cbc6ae`。
- 分支：`feature/prd-v2.1-20261125`。
- 工作树：`E:/ByteDance/Projects/Code/.temp/DragonRadar-PRD21-20261125`。
- 原始证据：`E:/ByteDance/Projects/Code/.temp/DragonRadar-PRD21-Evidence-20261125`。
- 本快照可提交并推送到独立功能分支供继续开发，不合并到 `main`，
  不部署或迁移日常数据库。
- PostgreSQL 集成使用独立测试实例的 `dragon_test` 与一次性 schema，
  数据库测试串行执行。SQLite 结果不替代 PostgreSQL 并发验证。

## 新增工程契约

| 范围 | 实现与契约 |
| --- | --- |
| 58 REQ / 41 产品接口 | [API 契约](../contracts/prd-v21-api.md)；额外工程路径独立登记 |
| 策略规则与 PIT 计算 | [31 项规则](../contracts/strategy-rules-v1.md)、[引擎](../contracts/strategy-engine-v1.md) |
| 不可变修订、运行与结果 | [持久化](../contracts/strategy-persistence-v1.md)；公开内置与私人对象隔离 |
| 梯队与展示分 | [市场展示](../contracts/market-v21-display.md)；不改变原角色资格和排序 |
| 真实资金流 | [资金流](../contracts/fund-flow-v1.md)；累计、区间和缺口显式区分 |
| 海外、人气、快讯、异动 | [监控域](../contracts/monitoring-v1.md)；显式许可来源，独立不可变批次 |

## 变更逐项追溯

以下映射指向真实源码和测试入口；整体验收状态仍以上方状态和末尾未关闭项为准。

| 变更 | REQ | 实现位置 | 自动验证入口 |
| --- | --- | --- | --- |
| 31 策略、配置、自定义、AI 创建 | ST01 / A02 | `src/dragon_radar/strategies/`、`web/src/features/strategies/` | `tests/test_strategy_*.py`、`web/tests/unit/strategy-*.test.ts`、`web/tests/e2e/strategies.spec.ts` |
| 双向真实资金流及独立批次 | M01 | `src/dragon_radar/realtime/flow.py`、`web/src/features/market/` | `tests/test_v21_fund_flow.py`、`web/tests/unit/v21-market-flow-mode.test.ts` |
| 板数比例条与同源筛选 | L01 | `src/dragon_radar/readmodels/ladder_summary.py`、`web/src/pages/Leaders.tsx` | `tests/test_v21_market_ladder.py`、`web/tests/unit/v21-market-ladder-filter.test.ts` |
| 领涨/领跌 Top10 | M02 | `src/dragon_radar/http/routes/market.py`、`web/src/features/market/` | `tests/test_v21_market_api.py`、`web/tests/e2e/v21-market.spec.ts` |
| 三龙头及独立展示分 | L02 | `src/dragon_radar/http/routes/roles.py`、`web/src/features/roles/CandidateCards.tsx` | `tests/test_v21_market_ladder.py`、`web/tests/unit/v21-market-render.test.ts` |
| 来源独立人气榜与热搜 | N01 | `src/dragon_radar/monitoring/`、`web/src/features/monitoring/` | `tests/test_monitoring_routes.py`、`web/tests/e2e/monitoring.spec.ts` |
| 双源快讯及实际新鲜度 | N02 | `src/dragon_radar/monitoring/`、`web/src/pages/News.tsx` | `tests/test_monitoring_repository.py`、`web/tests/unit/monitoring-freshness*.test.ts` |
| 五项海外指数与交易状态 | M01 | `src/dragon_radar/monitoring/`、`web/src/features/monitoring/` | `tests/test_monitoring_models.py`、`web/tests/unit/monitoring-contract.test.ts` |
| 异动四统计、筛选及监管联动 | E01 / R02 | `src/dragon_radar/monitoring/events.py`、`web/src/features/regulation/RegulationContent.tsx` | `tests/test_monitoring_events.py`、`web/tests/e2e/monitoring.spec.ts` |

31 项规则逐项数学定义、缺输入行为和适用范围见
[规则契约](../contracts/strategy-rules-v1.md)。
雷达轴及趋势图的展示变换独立于策略信号和得分，见
[展示契约](../contracts/strategy-display-v1.md)。

## 数据库迁移

追加 `0019_monitoring_flow` 和 `0020_strategies`，当前 head 为
`0020_strategies`。原有 26 个迁移文件逐一验证原始哈希不变。
新增 5 张监控表、5 张策略表及资金流语义列；AI 类型约束新增
`strategy_create`。旧资金流数据保持未知口径，不推断或回填金融值。

实际 PostgreSQL 17 目录采集为 105 张表，已更新 schema contract 和迁移
manifest。`working-schema-evidence.json` 明确标记 `WORKINGTREE`。
工作树含未提交变更，不能冒充通过正式发布的 audited-commit 门禁。

`strategy-migrations-pg-green.log`：146 项通过，覆盖 fresh、
旧 AI CHECK、真实旧资金流列形状、14 个受支持迁移基线、
中间版本逐步升级、策略存储并发与 AI 生命周期。

## 验证入口

以下为可执行入口；未列实际结果的入口不代表已通过：

```powershell
.venv/Scripts/python.exe scripts/check_prd_contracts.py
.venv/Scripts/python.exe -m ruff check src tests scripts
.venv/Scripts/python.exe -m compileall -q src tests scripts
.venv/Scripts/python.exe -m pytest -q
```

完整 pytest 需要专用 PostgreSQL 环境变量。性能门
`tests/performance/test_reset_queries.py` 单独在重浏览器负载前执行，
保持 P95 ≤ 2.0 秒，不放宽阈值。

前端在 `web` 执行 `npm test`、`npx tsc --noEmit`、
`npm run test:e2e:v21`。v2.1 浏览器套件分别运行市场、
已配置监控、未配置监控、owner/public 策略场景，并纳入 CI
及 `verify_reset.py` 的 Reset 浏览器门。
五构建入口为根目录 `node web/scripts/test-five-builds.mjs`，
包括默认、公开、Reset、私人及 owner；包体检查同时拒绝不允许的
策略写入模块及其进入静态入口。

## 尚待关闭

远端功能分支用于保存开发进度。当前快照已通过 Ruff、`compileall`、
PRD 契约检查和 `tsc --noEmit`；最终一轮 Reset 实时浏览器用例、
完整后端回归、五构建及独立复核尚未关闭。分支推送不代表验收通过。

- ST15/ST16 完整结构算法的最终回归及独立复核。
- 策略 API、UI 和显式公开内置发布的联合验证。
- 已发现显示规格问题的集中修复与定向复核。
- 全量后端、P95、五构建、浏览器、格式和源码保护核验。
- 最终需求追溯更新与交付源码清单。

真实供应商许可、生产输入、真实模型评测与部署验证不由合成测试替代。
没有来源配置时展示不可用；没有所需输入时记录缺失原因，
不能将缺输入、未运行与零命中混为同一状态。
