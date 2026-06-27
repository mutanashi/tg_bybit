from __future__ import annotations

from decimal import Decimal

from psycopg2.extras import RealDictCursor

from app.bybit_client import BybitClient
from app.indicators import rsi, sma

BASE_COINS = ["BTC", "ETH"]
_ZERO = Decimal(0)


def _classify(
    direction: str,           # "BuyLow" | "SellHigh"
    settlement_coin: str,     # what Bybit returned at settlement
    base_coin: str,           # "BTC" | "ETH"
    invested_amount: Decimal, # amount put in (USDT for BuyLow, coin for SellHigh)
    settlement_amount: Decimal,
    target_price: Decimal,
    old_qty: Decimal,
    old_avg: Decimal,
) -> tuple[Decimal, Decimal, str, str | None]:
    """
    Returns (new_qty, new_avg, trade_type, effect).

    BuyLow + settled in base_coin  → succ buy
        new_avg = (target * btc_received + old_avg * old_qty) / new_qty

    BuyLow + settled in quote_coin → fail buy  (USDT returned, no coin change)
        qty/avg unchanged, effect = 'benefit'

    SellHigh + settled in quote_coin → succ sell
        new_avg = (old_avg * old_qty - target * btc_sold) / rest_qty

    SellHigh + settled in base_coin  → fail sell  (BTC returned + yield)
        new_avg = (old_avg * old_qty) / (old_qty + yield_qty)
    """
    if direction == "BuyLow":
        if settlement_coin == base_coin:
            # succ buy: received coin at target_price
            new_qty = old_qty + settlement_amount
            new_avg = (target_price * settlement_amount + old_avg * old_qty) / new_qty
            return new_qty, new_avg, "succ", None
        else:
            # fail buy: USDT came back, no coin change
            return old_qty, old_avg, "failed", "benefit"

    else:  # SellHigh
        if settlement_coin != base_coin:
            # succ sell: coin was sold at target_price
            btc_sold = invested_amount
            new_qty = old_qty - btc_sold
            if new_qty <= _ZERO:
                return _ZERO, _ZERO, "succ", None
            numerator = old_avg * old_qty - target_price * btc_sold
            new_avg = numerator / new_qty if numerator > _ZERO else _ZERO
            return new_qty, new_avg, "succ", None
        else:
            # fail sell: coin returned + yield, avg reduced by free yield
            yield_qty = settlement_amount - invested_amount
            new_qty = old_qty + yield_qty
            new_avg = (old_avg * old_qty) / new_qty if new_qty > _ZERO else _ZERO
            return new_qty, new_avg, "failed", None


def _last_state(conn, base_coin: str) -> tuple[Decimal, Decimal]:
    """Return (qty_after, avg_after) from the most recently settled order in DB."""
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            """
            SELECT qty_after, avg_after
            FROM dual_asset_orders
            WHERE base_coin = %s
            ORDER BY settled_at DESC
            LIMIT 1
            """,
            (base_coin,),
        )
        row = cur.fetchone()
    if row is None:
        return _ZERO, _ZERO
    return Decimal(str(row["qty_after"])), Decimal(str(row["avg_after"]))


def _known_ids(conn, base_coin: str) -> set[str]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT bybit_order_id FROM dual_asset_orders WHERE base_coin = %s",
            (base_coin,),
        )
        return {row[0] for row in cur.fetchall()}


def _insert_lot(conn, base_coin: str, order_id: str, cost_price: Decimal,
                qty: Decimal, source: str, acquired_at_ms: int) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO dual_asset_lots
                (base_coin, cost_price, qty, qty_remaining, source, order_id, acquired_at)
            VALUES (%s, %s, %s, %s, %s, %s, to_timestamp(%s / 1000.0))
            ON CONFLICT (order_id) DO NOTHING
            """,
            (base_coin, cost_price, qty, qty, source, order_id, acquired_at_ms),
        )


def _reduce_lots_fifo(conn, base_coin: str, qty_to_sell: Decimal) -> None:
    """Consume qty_to_sell from the oldest lots first (FIFO)."""
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            """
            SELECT id, qty_remaining FROM dual_asset_lots
            WHERE base_coin = %s AND qty_remaining > 0
            ORDER BY acquired_at ASC
            """,
            (base_coin,),
        )
        lots = cur.fetchall()

    remaining = qty_to_sell
    for lot in lots:
        if remaining <= _ZERO:
            break
        lot_rem = Decimal(str(lot["qty_remaining"]))
        consumed = min(lot_rem, remaining)
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE dual_asset_lots SET qty_remaining = %s WHERE id = %s",
                (lot_rem - consumed, lot["id"]),
            )
        remaining -= consumed


def _backfill_lots_if_needed(conn, base_coin: str) -> None:
    """Replay existing dual_asset_orders into the lot book if lots table is empty."""
    with conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM dual_asset_lots WHERE base_coin = %s", (base_coin,))
        if cur.fetchone()[0] > 0:
            return

    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            """
            SELECT bybit_order_id, direction, trade_type, target_price,
                   invested_amount, settlement_amount,
                   EXTRACT(EPOCH FROM settled_at)::BIGINT * 1000 AS settled_ms
            FROM dual_asset_orders
            WHERE base_coin = %s
            ORDER BY settled_at ASC
            """,
            (base_coin,),
        )
        orders = cur.fetchall()

    for o in orders:
        direction = o["direction"]
        trade_type = o["trade_type"]
        target_price = Decimal(str(o["target_price"]))
        invested_amount = Decimal(str(o["invested_amount"]))
        settlement_amount = Decimal(str(o["settlement_amount"]))
        order_id = o["bybit_order_id"]
        settled_ms = int(o["settled_ms"])

        if direction == "BuyLow" and trade_type == "succ":
            _insert_lot(conn, base_coin, order_id,
                        target_price, settlement_amount, "buy", settled_ms)
        elif direction == "SellHigh" and trade_type == "succ":
            _reduce_lots_fifo(conn, base_coin, invested_amount)
        elif direction == "SellHigh" and trade_type == "failed":
            yield_qty = settlement_amount - invested_amount
            if yield_qty > _ZERO:
                _insert_lot(conn, base_coin, order_id,
                            _ZERO, yield_qty, "yield", settled_ms)


def sync_orders(client: BybitClient, conn) -> dict[str, int]:
    """
    Pull settled Dual Asset orders from Bybit, classify them, and insert new ones.
    Returns {base_coin: rows_inserted}.
    """
    inserted: dict[str, int] = {}

    for base_coin in BASE_COINS:
        _backfill_lots_if_needed(conn, base_coin)
        known = _known_ids(conn, base_coin)
        running_qty, running_avg = _last_state(conn, base_coin)

        settled = client.get_all_dual_asset_orders(base_coin)
        new_orders = [o for o in settled if o["orderId"] not in known]

        count = 0
        for o in new_orders:
            direction = o["direction"]
            settlement_coin = o["settlementCoin"]
            settlement_amount = Decimal(str(o["settlementAmount"]))
            invested_amount = Decimal(str(o["amount"]))
            target_price = Decimal(str(o["targetPrice"]))
            settled_at_ms = int(o["settlementTime"])
            order_id = o["orderId"]

            qty_before = running_qty
            avg_before = running_avg

            new_qty, new_avg, trade_type, effect = _classify(
                direction, settlement_coin, base_coin,
                invested_amount, settlement_amount, target_price,
                running_qty, running_avg,
            )

            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO dual_asset_orders
                        (bybit_order_id, base_coin, quote_coin, direction, target_price,
                         invested_coin, invested_amount, settlement_coin, settlement_amount,
                         settled_at, trade_type, effect,
                         avg_before, avg_after, qty_before, qty_after)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s,
                            to_timestamp(%s / 1000.0), %s, %s,
                            %s, %s, %s, %s)
                    ON CONFLICT (bybit_order_id) DO NOTHING
                    """,
                    (
                        order_id, base_coin, o["quoteCoin"],
                        direction, target_price,
                        o["coin"], invested_amount,
                        settlement_coin, settlement_amount,
                        settled_at_ms, trade_type, effect,
                        avg_before, new_avg, qty_before, new_qty,
                    ),
                )
                count += cur.rowcount

            # Update lot book
            if direction == "BuyLow" and trade_type == "succ":
                _insert_lot(conn, base_coin, order_id,
                            target_price, settlement_amount, "buy", settled_at_ms)
            elif direction == "SellHigh" and trade_type == "succ":
                _reduce_lots_fifo(conn, base_coin, invested_amount)
            elif direction == "SellHigh" and trade_type == "failed":
                yield_qty = settlement_amount - invested_amount
                if yield_qty > _ZERO:
                    _insert_lot(conn, base_coin, order_id,
                                _ZERO, yield_qty, "yield", settled_at_ms)

            running_qty = new_qty
            running_avg = new_avg

        inserted[base_coin] = count

    return inserted


def get_cost_basis_for(conn, coin: str) -> tuple[Decimal, Decimal]:
    """Return (qty, avg) for a single coin."""
    return _last_state(conn, coin)


def get_cost_basis(conn) -> dict[str, dict]:
    """Return current qty and avg cost per coin from the latest DB row."""
    result: dict[str, dict] = {}
    for base_coin in BASE_COINS:
        qty, avg = _last_state(conn, base_coin)
        result[base_coin] = {"qty": float(qty), "avg": float(avg)}
    return result


def format_report(
    basis: dict[str, dict],
    current_prices: dict[str, float] | None = None,
    inserted: dict[str, int] | None = None,
) -> str:
    lines = ["*Dual Asset — Average Cost Basis*"]
    for coin, b in basis.items():
        if b["qty"] <= 0:
            lines.append(f"  {coin}: no position")
            continue
        line = f"  {coin}:  qty `{b['qty']:.6f}`  avg `{b['avg']:,.2f}` USDT"
        if current_prices and coin in current_prices:
            cur = current_prices[coin]
            pnl_pct = (cur - b["avg"]) / b["avg"] * 100 if b["avg"] else 0
            sign = "+" if pnl_pct >= 0 else ""
            line += f"\n        now `{cur:,.2f}` ({sign}{pnl_pct:.1f}%)"
        lines.append(line)
    if inserted:
        synced = ", ".join(f"{c}:{n}" for c, n in inserted.items())
        lines.append(f"\n_synced: {synced} new orders_")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Lot book queries
# ---------------------------------------------------------------------------

def get_lots(conn, coin: str) -> list[dict]:
    """Return all remaining lots for *coin*, oldest first."""
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            """
            SELECT cost_price, qty_remaining, source, acquired_at
            FROM dual_asset_lots
            WHERE base_coin = %s AND qty_remaining > 0.00000001
            ORDER BY acquired_at ASC
            """,
            (coin,),
        )
        return cur.fetchall()


def format_levels(coin: str, lots: list[dict], current_price: float) -> str:
    if not lots:
        return f"*{coin}*: no lots recorded. Run /avgcost first to sync orders."

    cur = Decimal(str(current_price))
    lines = [f"*{coin} — Price Levels*", ""]

    total_qty = _ZERO
    max_cost = _ZERO
    total_yield = _ZERO

    buy_lots = [l for l in lots if l["source"] == "buy"]
    for i, lot in enumerate(buy_lots, 1):
        cost = Decimal(str(lot["cost_price"]))
        qty = Decimal(str(lot["qty_remaining"]))
        date = lot["acquired_at"].strftime("%Y-%m-%d")
        total_qty += qty
        if cost > max_cost:
            max_cost = cost
        pnl_pct = (cur - cost) / cost * 100 if cost > _ZERO else Decimal(0)
        sign = "+" if pnl_pct >= 0 else ""
        status = f"{'✓' if pnl_pct >= 0 else '✗'} {sign}{float(pnl_pct):.1f}%"
        lines.append(
            f"  #{i}  `{float(qty):.6f}` {coin}"
            f"  @  `{float(cost):,.2f}`  ({date})  {status}"
        )

    # Merge all yield lots into one line
    for lot in lots:
        if lot["source"] == "yield":
            total_yield += Decimal(str(lot["qty_remaining"]))

    if total_yield > _ZERO:
        total_qty += total_yield
        lines.append(f"  利息  `{float(total_yield):.6f}` {coin}  (cost 0 — always profit ✓)")

    lines += [
        "",
        f"  Total held:  `{float(total_qty):.6f}` {coin}",
        f"  Now:         `{current_price:,.2f}` USDT",
    ]

    safe_qty = sum(
        Decimal(str(l["qty_remaining"]))
        for l in lots
        if Decimal(str(l["cost_price"])) <= cur
    )
    if safe_qty > _ZERO:
        lines.append(f"  Safe to sell now:  `{float(safe_qty):.6f}` {coin}  (all lots ≤ current price)")

    if max_cost > _ZERO:
        lines.append(
            f"  To sell ALL safely:  target ≥ `{float(max_cost):,.2f}` USDT"
            f"  (highest entry price)"
        )

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Dual Asset order advice
# ---------------------------------------------------------------------------

_TERM_SCENARIOS = [
    # (days, apr_low, apr_high)  — rough Bybit SellHigh APR ranges
    (7,  Decimal("0.12"), Decimal("0.22")),
    (14, Decimal("0.18"), Decimal("0.30")),
]


def build_dual_advice(
    coin: str,
    qty: Decimal,
    avg: Decimal,
    current_price: float,
    klines: list[list[str]],
) -> str:
    closes = [float(c[4]) for c in klines]
    rsi_val = rsi(closes, 14)
    sma_fast = sma(closes, 20)
    sma_slow = sma(closes, 50)

    bearish = (rsi_val is not None and rsi_val < 45) or (
        sma_fast is not None and sma_slow is not None and sma_fast < sma_slow
    )
    bullish = (rsi_val is not None and rsi_val > 65) and (
        sma_fast is not None and sma_slow is not None and sma_fast >= sma_slow
    )

    if bearish:
        pct_lo, pct_hi = Decimal("0.08"), Decimal("0.15")
        rec_term = "14 days"
        market_note = "Downtrend — set target well above avg; longer term maximises yield from failed orders."
    elif bullish:
        pct_lo, pct_hi = Decimal("0.03"), Decimal("0.05")
        rec_term = "3–5 days"
        market_note = "Uptrend — tighter target; shorter term is fine since a successful sell is more likely."
    else:
        pct_lo, pct_hi = Decimal("0.05"), Decimal("0.08")
        rec_term = "7 days"
        market_note = "Neutral — moderate target and term."

    target_lo = avg * (1 + pct_lo)
    target_hi = avg * (1 + pct_hi)
    cur = Decimal(str(current_price))
    pnl_pct = (cur - avg) / avg * 100 if avg else Decimal(0)
    sign = "+" if pnl_pct >= 0 else ""

    L = [f"*{coin} — Dual Asset SellHigh Advice*", ""]

    # Position
    L += [
        "*Position*",
        f"  qty  `{float(qty):.6f}` {coin}",
        f"  avg  `{float(avg):,.2f}` USDT",
        f"  now  `{current_price:,.2f}` USDT  ({sign}{float(pnl_pct):.1f}%)",
        "",
    ]

    # Market
    L.append("*Market (1h)*")
    if rsi_val is not None:
        mood = "Bearish" if rsi_val < 45 else ("Bullish" if rsi_val > 65 else "Neutral")
        L.append(f"  RSI(14): {rsi_val:.1f} → {mood}")
    if sma_fast is not None and sma_slow is not None:
        L.append(f"  SMA20 {'<' if sma_fast < sma_slow else '>'} SMA50 → {'Downtrend' if sma_fast < sma_slow else 'Uptrend'}")
    L += ["  " + market_note, ""]

    # Recommendation
    L += [
        "*Recommended SellHigh order*",
        f"  Min target  `{float(avg):,.2f}` (break-even — never go below)",
        f"  Suggested   `{float(target_lo):,.2f}` – `{float(target_hi):,.2f}`"
        f"  (+{float(pct_lo)*100:.0f}% – +{float(pct_hi)*100:.0f}%)",
        f"  Term        {rec_term}",
        "",
    ]

    # Scenarios
    L.append("*What happens next*")

    # Fail scenarios per term
    for days, apr_lo, apr_hi in _TERM_SCENARIOS:
        d = Decimal(str(days))
        yield_lo = qty * apr_lo * d / 365
        yield_hi = qty * apr_hi * d / 365
        # more yield → lower avg
        new_avg_best = (avg * qty) / (qty + yield_hi)
        new_avg_worst = (avg * qty) / (qty + yield_lo)
        drop_best = (new_avg_best - avg) / avg * 100
        drop_worst = (new_avg_worst - avg) / avg * 100
        L += [
            f"  FAIL {days}d ({int(apr_lo*100)}–{int(apr_hi*100)}% APR est.):",
            f"    yield ≈ `{float(yield_lo):.6f}`–`{float(yield_hi):.6f}` {coin}",
            f"    new avg ≈ `{float(new_avg_best):,.2f}`–`{float(new_avg_worst):,.2f}` USDT"
            f"  ({float(drop_best):.2f}% – {float(drop_worst):.2f}%)",
        ]

    # Success scenario
    profit_lo = (target_lo - avg) * qty
    profit_hi = (target_hi - avg) * qty
    L += [
        f"  SUCCESS (sold at target):",
        f"    profit ≈ `+{float(profit_lo):,.2f}`–`+{float(profit_hi):,.2f}` USDT",
        f"    position closed for {coin}",
        "",
        "_Each consecutive failed sell reduces avg by a smaller amount — "
        "the yield is diluted over a growing coin balance, so the effect naturally slows._",
        "",
        "⚠️ APR estimates are indicative only — check Bybit for live rates before placing.",
    ]

    return "\n".join(L)
