# tg_bybit

Telegram assistant for a Bybit account. Tracks wallet balance, positions, spot
prices, RSI/SMA advice, and a full Dual Asset DCA lot book (average cost, price
levels, yield tracking, and next-order advice).

## Requirements

- Python 3.12+
- PostgreSQL 16 (runs on port **5432**)

## Setup

1. Create a virtualenv and install dependencies:
   ```
   python -m venv venv
   source venv/bin/activate
   pip install -r requirements.txt
   ```

2. Create the PostgreSQL database and user:
   ```sql
   CREATE USER tg_bybit WITH PASSWORD 'tg_bybit_pass';
   CREATE DATABASE tg_bybit OWNER tg_bybit;
   ```

3. Copy `.env.example` to `.env` and fill in:
   - `TELEGRAM_BOT_TOKEN` — from [@BotFather](https://t.me/BotFather)
   - `TELEGRAM_ALLOWED_USER_IDS` — your numeric Telegram user ID(s), comma-separated
     (get yours from [@userinfobot](https://t.me/userinfobot))
   - `BYBIT_API_KEY` — from bybit.com → API Management
   - `BYBIT_RSA_PRIVATE_KEY_PATH` — path to your RSA private key PEM file
     (generate with `openssl genrsa -out bybit_private.pem 2048`, upload the
     matching public key to Bybit with RSA authentication selected)
   - `BYBIT_TESTNET=false` for mainnet (real funds), `true` for testnet
   - `DATABASE_URL=postgresql://tg_bybit:tg_bybit_pass@localhost:5432/tg_bybit`

4. Run the bot:
   ```
   python -m app.main
   ```
   The database tables are created automatically on first run.

## Commands

### General
| Command | Description |
|---|---|
| `/balance` | Unified account wallet balance |
| `/positions` | Open perpetual positions |
| `/price [SYMBOL ...]` | Spot price, e.g. `/price btc eth` (defaults to BTC, ETH) |
| `/advice SYMBOL` | RSI(14) + SMA20/50 read on a symbol, e.g. `/advice btc` |

### Dual Asset DCA tracking
| Command | Description |
|---|---|
| `/avgcost` | Sync settled Dual Asset orders from Bybit and show average cost basis + unrealized P&L for BTC and ETH |
| `/levels [BTC\|ETH]` | Show each DCA entry lot with its cost price and P&L vs current price, merged 利息 (yield from failed SellHigh orders), safe-sell summary, and minimum target to close all lots without loss |
| `/dualadvice [BTC\|ETH]` | SellHigh order recommendation: suggested target price range (always above avg cost), term length based on market trend, and outcome scenarios (fail → estimated new avg after yield; success → profit realized) |

## Database

| Setting | Value |
|---|---|
| Host | `localhost` |
| Port | `5432` |
| Database | `tg_bybit` |
| User | `tg_bybit` |

### Tables

**`dual_asset_orders`** — one row per settled Dual Asset order.
Stores direction, target price, invested/settlement amounts, trade classification
(`succ`/`failed`), and the running qty/avg before and after each order.

**`dual_asset_lots`** — lot book derived from `dual_asset_orders`.
Each successful BuyLow creates a buy lot at `target_price`; each failed SellHigh
creates a yield lot at cost 0; a successful SellHigh reduces the oldest lots
(FIFO). `qty_remaining` tracks what is still held.

## Rate limiting

All Bybit API calls share a sliding-window limiter of **500 requests per 5 seconds**
(Bybit's hard limit is 600). If the limit is approached, requests are automatically
held until the window clears.

## Notes

- Only users listed in `TELEGRAM_ALLOWED_USER_IDS` can use the bot.
- The bot never places or cancels orders — read-only.
- Dual Asset history is always fetched from **mainnet** regardless of `BYBIT_TESTNET`,
  since Dual Asset products do not exist on testnet.
- `/avgcost` automatically backfills the lot book on first run if orders are already
  in the database.
- `/advice` and `/dualadvice` are informational only — not financial advice.
# tg_bybit
