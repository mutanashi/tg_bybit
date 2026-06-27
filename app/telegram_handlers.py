import functools
import logging

from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes

from app.advice import build_advice
from app.bybit_client import BybitClient, normalize_symbol
from app.config import Settings
import asyncio
from app.functions.dualAsset import (
    sync_orders, get_cost_basis, get_cost_basis_for, format_report,
    get_lots, format_levels, build_dual_advice, BASE_COINS,
)
from app import db

logger = logging.getLogger(__name__)

DEFAULT_SYMBOLS = ["BTCUSDT", "ETHUSDT"]


def restricted(handler):
    @functools.wraps(handler)
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE):
        settings: Settings = context.bot_data["settings"]
        user = update.effective_user
        if user is None or user.id not in settings.allowed_user_ids:
            await update.message.reply_text("⛔ Unauthorized.")
            logger.warning("Unauthorized access attempt by user_id=%s", user.id if user else None)
            return
        return await handler(update, context)

    return wrapper


def _bybit(context: ContextTypes.DEFAULT_TYPE) -> BybitClient:
    return context.bot_data["bybit"]


@restricted
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Bybit assistant ready.\nUse /help to see available commands."
    )


@restricted
async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Commands:\n"
        "/balance — wallet balance (unified account)\n"
        "/positions — open positions\n"
        "/price [SYMBOL ...] — spot price for symbols (default BTC, ETH)\n"
        "/advice SYMBOL — RSI/SMA based read on a symbol (e.g. /advice BTC)\n"
        "/avgcost — average USDT cost basis for BTC & ETH from full trade history\n"
        "/dualadvice [BTC|ETH] — SellHigh order advice: target price, term, and outcome scenarios\n"
        "/levels [BTC|ETH] — show each DCA entry lot, P&L vs now, and safe-sell summary"
    )


@restricted
async def balance(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        accounts = _bybit(context).get_wallet_balance()
    except Exception as exc:
        logger.exception("Failed to fetch balance")
        await update.message.reply_text(f"Failed to fetch balance: {exc}")
        return

    if not accounts:
        await update.message.reply_text("No balance data returned.")
        return

    lines = []
    for account in accounts:
        lines.append(f"Account type: {account.get('accountType', 'UNIFIED')}")
        for coin in account.get("coin", []):
            wallet_balance = float(coin.get("walletBalance", 0) or 0)
            if wallet_balance == 0:
                continue
            usd_value = coin.get("usdValue", "0")
            lines.append(
                f"  {coin.get('coin')}: {wallet_balance:g} (≈ ${float(usd_value):,.2f})"
            )
    await update.message.reply_text("\n".join(lines) or "No non-zero balances.")


@restricted
async def positions(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        pos_list = _bybit(context).get_positions()
    except Exception as exc:
        logger.exception("Failed to fetch positions")
        await update.message.reply_text(f"Failed to fetch positions: {exc}")
        return

    open_positions = [p for p in pos_list if float(p.get("size", 0) or 0) != 0]
    if not open_positions:
        await update.message.reply_text("No open positions.")
        return

    lines = []
    for pos in open_positions:
        lines.append(
            f"{pos['symbol']} {pos['side']} size={pos['size']} "
            f"entry={pos['avgPrice']} pnl={pos['unrealisedPnl']}"
        )
    await update.message.reply_text("\n".join(lines))


@restricted
async def price(update: Update, context: ContextTypes.DEFAULT_TYPE):
    symbols = [normalize_symbol(arg) for arg in context.args] or DEFAULT_SYMBOLS
    client = _bybit(context)

    lines = []
    for symbol in symbols:
        try:
            ticker = client.get_ticker(symbol)
        except Exception as exc:
            lines.append(f"{symbol}: error ({exc})")
            continue
        if not ticker:
            lines.append(f"{symbol}: no data")
            continue
        last_price = float(ticker["lastPrice"])
        change_pct = float(ticker.get("price24hPcnt", 0)) * 100
        lines.append(f"{symbol}: {last_price:,.2f} ({change_pct:+.2f}% 24h)")

    await update.message.reply_text("\n".join(lines))


@restricted
async def avgcost(update: Update, context: ContextTypes.DEFAULT_TYPE):
    client = _bybit(context)
    msg = await update.message.reply_text("Syncing orders…")
    try:
        def _sync():
            with db.get_conn() as conn:
                inserted = sync_orders(client, conn)
                basis = get_cost_basis(conn)
            return inserted, basis

        inserted, basis = await asyncio.to_thread(_sync)

        current_prices: dict[str, float] = {}
        for coin in BASE_COINS:
            try:
                ticker = client.get_ticker(f"{coin}USDT")
                if ticker:
                    current_prices[coin] = float(ticker["lastPrice"])
            except Exception:
                pass

        report = format_report(basis, current_prices, inserted)
    except Exception as exc:
        logger.exception("Failed to calculate avg cost")
        await msg.edit_text(f"Error: {exc}")
        return
    await msg.edit_text(report, parse_mode=ParseMode.MARKDOWN)


@restricted
async def advice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text("Usage: /advice SYMBOL (e.g. /advice BTC)")
        return

    symbol = normalize_symbol(context.args[0])
    client = _bybit(context)
    try:
        klines = client.get_klines(symbol, interval="60", limit=200)
    except Exception as exc:
        logger.exception("Failed to fetch klines")
        await update.message.reply_text(f"Failed to fetch data for {symbol}: {exc}")
        return

    message = build_advice(symbol, klines)
    await update.message.reply_text(message, parse_mode=ParseMode.MARKDOWN)


@restricted
async def dualadvice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    coins = [a.upper() for a in context.args] if context.args else BASE_COINS
    invalid = [c for c in coins if c not in BASE_COINS]
    if invalid:
        await update.message.reply_text(f"Unknown coin(s): {', '.join(invalid)}. Use BTC or ETH.")
        return

    client = _bybit(context)
    parts = []

    for coin in coins:
        with db.get_conn() as conn:
            qty, avg = get_cost_basis_for(conn, coin)

        if qty <= 0:
            parts.append(f"*{coin}*: no position recorded. Run /avgcost first.")
            continue

        try:
            ticker = client.get_ticker(f"{coin}USDT")
            current_price = float(ticker["lastPrice"]) if ticker else None
            klines = client.get_klines(f"{coin}USDT", interval="60", limit=200)
        except Exception as exc:
            logger.exception("Failed to fetch market data for %s", coin)
            parts.append(f"*{coin}*: failed to fetch market data ({exc})")
            continue

        if current_price is None:
            parts.append(f"*{coin}*: price unavailable.")
            continue

        parts.append(build_dual_advice(coin, qty, avg, current_price, klines))

    await update.message.reply_text("\n\n".join(parts), parse_mode=ParseMode.MARKDOWN)


@restricted
async def levels(update: Update, context: ContextTypes.DEFAULT_TYPE):
    coins = [a.upper() for a in context.args] if context.args else BASE_COINS
    invalid = [c for c in coins if c not in BASE_COINS]
    if invalid:
        await update.message.reply_text(f"Unknown coin(s): {', '.join(invalid)}. Use BTC or ETH.")
        return

    client = _bybit(context)
    parts = []

    for coin in coins:
        try:
            ticker = client.get_ticker(f"{coin}USDT")
            current_price = float(ticker["lastPrice"]) if ticker else None
        except Exception as exc:
            logger.exception("Failed to fetch price for %s", coin)
            parts.append(f"*{coin}*: failed to fetch price ({exc})")
            continue

        if current_price is None:
            parts.append(f"*{coin}*: price unavailable.")
            continue

        with db.get_conn() as conn:
            lots = get_lots(conn, coin)

        parts.append(format_levels(coin, lots, current_price))

    await update.message.reply_text("\n\n".join(parts), parse_mode=ParseMode.MARKDOWN)
