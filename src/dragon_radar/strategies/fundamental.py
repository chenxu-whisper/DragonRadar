"""Financial quality, valuation and complete-pool factor preparation."""

from dragon_radar.strategies import indicators as ind


def annual_period(ctx):
    ctx.dataset("financial")
    periods = [
        p
        for p in ctx.inputs.financial_periods
        if p.period_type == "annual"
        and p.complete
        and p.period_end <= ctx.inputs.calendar.trade_date
        and p.currency == ctx.bars[-1].currency
    ]
    latest = max((p.period_end for p in periods), default=None)
    candidates = [p for p in periods if p.period_end == latest]
    return ctx.require(
        "latest_complete_annual_period", candidates[0] if len(candidates) == 1 else None
    )


def annual_value(ctx, period, metric):
    facts = (
        []
        if period is None
        else [
            f
            for f in ctx.inputs.financial_facts
            if f.metric == metric
            and f.fiscal_period == period.fiscal_period
            and f.period_type == "annual"
            and f.accounting_basis == period.accounting_basis
            and f.currency == period.currency
        ]
    )
    fact = facts[0] if len(facts) == 1 else None
    name = f"annual:{period.fiscal_period if period else 'missing'}:{metric}"
    value = ctx.value(
        name,
        fact.value if fact else None,
        "fraction" if metric == "roe" else "currency",
    )
    if fact is not None:
        ctx.text(f"{name}:revision", fact.revision)
    return value


def valuation_values(ctx, *, pb=False):
    ctx.dataset("valuations")
    rows = [v for v in ctx.inputs.valuations if v.currency == ctx.bars[-1].currency]
    row = rows[0] if len(rows) == 1 else None
    profit = ctx.value("net_profit", row.net_profit if row else None, "currency")
    pe = ctx.value("pe_ttm", row.pe_ttm if row else None)
    book = ctx.value("pb", row.pb if row else None) if pb else None
    if row:
        ctx.text("valuation_revision", row.revision)
    return profit, pe, book


def flow_value(ctx):
    ctx.dataset("flows")
    rows = [v for v in ctx.inputs.flows if v.currency == ctx.bars[-1].currency]
    row = rows[0] if len(rows) == 1 else None
    if row:
        ctx.text("flow_revision", row.revision)
    return ctx.value("net_flow", row.net_flow if row else None, "currency")


def evaluate_fundamental(strategy_id, ctx):
    p, bar, close = ctx.params, ctx.bars[-1], ctx.closes[-1]
    # Eligibility precedes factor coverage: excluded members have no rank inputs.
    if strategy_id == "ST26":
        board = ctx.inputs.security.board_category
        if board is not None and board not in ("sh_main", "sz_main"):
            ctx.require("board_category", board)
            return ctx.finish(
                lambda: False, inapplicable=True, reasons=("non_main_board",)
            )
    if strategy_id in ("ST08", "ST25", "ST30", "ST31"):
        rows = [v for v in ctx.inputs.valuations if v.currency == bar.currency]
        if "valuations" not in ctx.problems and len(rows) == 1:
            row = rows[0]
            exclusion = (
                "net_profit"
                if row.net_profit is not None and row.net_profit <= 0
                else "pe_ttm"
                if strategy_id == "ST30" and row.pe_ttm is not None and row.pe_ttm <= 0
                else None
            )
            if exclusion:
                ctx.dataset("valuations")
                ctx.value(
                    exclusion,
                    getattr(row, exclusion),
                    "currency" if exclusion == "net_profit" else "ratio",
                )
                ctx.text("valuation_revision", row.revision)
                return ctx.finish(
                    lambda: False,
                    inapplicable=True,
                    reasons=(f"nonpositive_{exclusion}",),
                )
    if strategy_id == "ST06":
        flow = flow_value(ctx)
        amount = ctx.value("amount", bar.amount, "currency")
        ratio = ctx.calc(
            "flow_ratio",
            lambda f, a: f / a if a > 0 else None,
            flow,
            amount,
            unit="fraction",
        )
        vr, mean = ctx.vr(p["volume_window"]), ctx.mean(p["ma_window"])
        return ctx.finish(
            lambda: (
                flow > 0
                and ratio >= p["flow_ratio_min"]
                and vr >= p["volume_ratio_min"]
                and close > mean
            )
        )
    if strategy_id in ("ST07", "ST24"):
        annual = annual_period(ctx)
        profit = annual_value(ctx, annual, "net_profit")
        roe = annual_value(ctx, annual, "roe")
        cash = annual_value(ctx, annual, "operating_cf")
        if strategy_id == "ST07":
            short, long = ctx.mean(p["short_window"]), ctx.mean(p["long_window"])
            old = ctx.mean(p["short_window"], 1)
            amount = ctx.value("amount", bar.amount, "currency")
            ctx.price_indicator("momentum20", ind.momentum, p["momentum_window"])
            if profit is not None and profit <= 0:
                return ctx.finish(lambda: False, reasons=("nonpositive_annual_profit",))
            ratio = ctx.calc("cashflow_profit", lambda a, b: a / b, cash, profit)
            return ctx.finish(
                lambda: (
                    close > short > long
                    and short > old
                    and amount >= p["amount_min"]
                    and roe >= p["roe_min"]
                    and ratio >= p["cashflow_profit_min"]
                )
            )
        previous = (
            []
            if annual is None
            else [
                r
                for r in ctx.inputs.financial_periods
                if r.fiscal_year == annual.fiscal_year - 1
                and r.period_type == "annual"
                and r.complete
                and r.accounting_basis == annual.accounting_basis
                and r.currency == annual.currency
                and r.period_end < annual.period_end
            ]
        )
        prior = ctx.require(
            "comparable_prior_annual_period",
            previous[0] if len(previous) == 1 else None,
        )
        revenue = annual_value(ctx, annual, "revenue")
        old_revenue = annual_value(ctx, prior, "revenue")
        old_profit = annual_value(ctx, prior, "net_profit")
        if any(v is not None and v <= 0 for v in (profit, old_profit, old_revenue)):
            return ctx.finish(lambda: False, reasons=("nonpositive_growth_baseline",))
        rg = ctx.calc(
            "revenue_growth",
            lambda a, b: a / b - 1,
            revenue,
            old_revenue,
            unit="fraction",
        )
        pg = ctx.calc(
            "profit_growth", lambda a, b: a / b - 1, profit, old_profit, unit="fraction"
        )
        ratio = ctx.calc("cashflow_profit", lambda a, b: a / b, cash, profit)
        return ctx.finish(
            lambda: (
                rg >= p["revenue_growth_min"]
                and pg >= p["profit_growth_min"]
                and roe >= p["roe_min"]
                and ratio >= p["cashflow_profit_min"]
            )
        )
    if strategy_id == "ST26":
        board = ctx.require("board_category", ctx.inputs.security.board_category)
        amount = ctx.value("amount", bar.amount, "currency")
        turnover = ctx.value("turnover", bar.turnover, "fraction")
        dd = ctx.price_indicator(
            "drawdown60", ind.maximum_drawdown, p["drawdown_window"]
        )
        mean = ctx.mean(p["ma_window"])
        return ctx.finish(
            lambda: (
                p["price_min"] <= close <= p["price_max"]
                and amount >= p["amount_min"]
                and p["turnover_min"] <= turnover <= p["turnover_max"]
                and p["drawdown_min"] <= dd <= p["drawdown_max"]
                and close > mean
            ),
            inapplicable=board not in (None, "sh_main", "sz_main"),
            dimensions=(-close, amount, turnover, dd),
        )
    if strategy_id in ("ST08", "ST25", "ST30", "ST31"):
        profit, pe, pb = valuation_values(ctx, pb=strategy_id in ("ST25", "ST31"))
        if strategy_id == "ST08":
            vol = ctx.price_indicator(
                "volatility20", ind.volatility, p["volatility_window"]
            )
            dd = ctx.price_indicator(
                "drawdown20", ind.maximum_drawdown, p["drawdown_window"]
            )

            def predicate():
                return (
                    vol <= p["volatility_max"]
                    and dd <= p["drawdown_max"]
                    and 0 < pe <= p["pe_max"]
                )
        elif strategy_id == "ST25":
            amount = ctx.value("amount", bar.amount, "currency")
            mean, old = ctx.mean(p["ma_window"]), ctx.mean(p["ma_window"], 1)

            def predicate():
                return (
                    0 < pe <= p["pe_max"]
                    and 0 < pb <= p["pb_max"]
                    and amount >= p["amount_min"]
                    and close >= mean >= old
                )
        elif strategy_id == "ST31":
            turnover = ctx.value("turnover", bar.turnover, "fraction")
            vr = ctx.vr(p["volume_window"])

            def predicate():
                return (
                    0 < pe <= p["pe_max"]
                    and 0 < pb <= p["pb_max"]
                    and p["turnover_min"] <= turnover <= p["turnover_max"]
                    and vr >= p["volume_ratio_min"]
                )
        else:
            flow = flow_value(ctx)
            amount = ctx.value("amount", bar.amount, "currency")
            ratio = ctx.calc(
                "flow_ratio",
                lambda f, a: f / a if a > 0 else None,
                flow,
                amount,
                unit="fraction",
            )
            mom = ctx.price_indicator("momentum20", ind.momentum, p["momentum_window"])
            vol = ctx.price_indicator(
                "volatility20", ind.volatility, p["volatility_window"]
            )
            dims = () if pe is None or vol is None else (-pe, ratio, mom, -vol)
            return ctx.finish(
                lambda: True,
                dimensions=dims,
                inapplicable=(profit is not None and profit <= 0)
                or (pe is not None and pe <= 0),
                reasons=("nonpositive_profit_or_pe",)
                if (profit is not None and profit <= 0 or pe is not None and pe <= 0)
                else (),
            )
        return ctx.finish(
            predicate,
            inapplicable=profit is not None and profit <= 0,
            reasons=("nonpositive_profit",)
            if (profit is not None and profit <= 0)
            else (),
        )
    raise ValueError(f"not a fundamental rule: {strategy_id}")
