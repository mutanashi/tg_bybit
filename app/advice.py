from app.indicators import rsi, sma

DISCLAIMER = "⚠️ Not financial advice — informational only, based on simple indicators."


def build_advice(symbol: str, klines: list[list[str]]) -> str:
    closes = [float(candle[4]) for candle in klines]
    if not closes:
        return f"No kline data available for {symbol}."

    last = closes[-1]
    rsi_val = rsi(closes, 14)
    sma_fast = sma(closes, 20)
    sma_slow = sma(closes, 50)

    lines = [f"*{symbol} analysis*", f"Last price: {last:,.2f}"]

    if rsi_val is not None:
        lines.append(f"RSI(14): {rsi_val:.1f}")
        if rsi_val >= 70:
            lines.append("→ Overbought zone — momentum may be stretched to the upside.")
        elif rsi_val <= 30:
            lines.append("→ Oversold zone — momentum may be exhausted to the downside.")
        else:
            lines.append("→ Neutral momentum.")
    else:
        lines.append("RSI(14): not enough data yet.")

    if sma_fast is not None and sma_slow is not None:
        lines.append(f"SMA20: {sma_fast:,.2f} | SMA50: {sma_slow:,.2f}")
        if sma_fast > sma_slow:
            lines.append("→ Short-term trend above long-term trend (bullish bias).")
        else:
            lines.append("→ Short-term trend below long-term trend (bearish bias).")
    else:
        lines.append("SMA20/SMA50: not enough data yet.")

    lines.append("")
    lines.append(DISCLAIMER)
    return "\n".join(lines)
