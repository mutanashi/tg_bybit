import os
from contextlib import contextmanager

import psycopg2
from psycopg2.pool import ThreadedConnectionPool
from psycopg2.extras import RealDictCursor

_pool: ThreadedConnectionPool | None = None

_DDL = """
CREATE TABLE IF NOT EXISTS dual_asset_lots (
    id            BIGSERIAL       PRIMARY KEY,
    base_coin     TEXT            NOT NULL,
    cost_price    NUMERIC(24, 8)  NOT NULL DEFAULT 0,
    qty           NUMERIC(24, 8)  NOT NULL,
    qty_remaining NUMERIC(24, 8)  NOT NULL,
    source        TEXT            NOT NULL,
    order_id      TEXT            NOT NULL UNIQUE,
    acquired_at   TIMESTAMPTZ     NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_lots_coin_acquired
    ON dual_asset_lots (base_coin, acquired_at);

CREATE TABLE IF NOT EXISTS dual_asset_orders (
    id                BIGSERIAL       PRIMARY KEY,
    bybit_order_id    TEXT            NOT NULL UNIQUE,
    base_coin         TEXT            NOT NULL,
    quote_coin        TEXT            NOT NULL,
    direction         TEXT            NOT NULL,
    target_price      NUMERIC(24, 8)  NOT NULL,
    invested_coin     TEXT            NOT NULL,
    invested_amount   NUMERIC(24, 8)  NOT NULL,
    settlement_coin   TEXT            NOT NULL,
    settlement_amount NUMERIC(24, 8)  NOT NULL,
    settled_at        TIMESTAMPTZ     NOT NULL,
    trade_type        TEXT            NOT NULL,
    effect            TEXT,
    avg_before        NUMERIC(24, 8)  NOT NULL DEFAULT 0,
    avg_after         NUMERIC(24, 8)  NOT NULL DEFAULT 0,
    qty_before        NUMERIC(24, 8)  NOT NULL DEFAULT 0,
    qty_after         NUMERIC(24, 8)  NOT NULL DEFAULT 0,
    recorded_at       TIMESTAMPTZ     NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_dual_asset_coin_settled
    ON dual_asset_orders (base_coin, settled_at);
"""


def init_db() -> None:
    global _pool
    _pool = ThreadedConnectionPool(1, 5, dsn=os.environ["DATABASE_URL"])
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(_DDL)


@contextmanager
def get_conn():
    conn = _pool.getconn()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        _pool.putconn(conn)
