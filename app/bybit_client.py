from pybit.unified_trading import HTTP

from app.rate_limiter import RateLimiter

# Shared limiter: 500 requests per 5 s (Bybit hard limit is 600)
_limiter = RateLimiter(max_requests=500, window_seconds=5.0)


class _RateLimitedHTTP(HTTP):
    """pybit HTTP session that acquires the global rate limiter before every request."""

    def _submit_request(self, *args, **kwargs):
        _limiter.acquire()
        return super()._submit_request(*args, **kwargs)


class BybitClient:
    """Thin wrapper around Bybit's Unified Trading v5 HTTP API."""

    def __init__(self, api_key: str, api_secret: str, testnet: bool, rsa_auth: bool = False):
        self.session = _RateLimitedHTTP(
            testnet=testnet,
            api_key=api_key,
            api_secret=api_secret,
            rsa_authentication=rsa_auth,
        )
        # Earn/理財 products only exist on mainnet — always use a mainnet session for them
        self._mainnet = _RateLimitedHTTP(
            testnet=False,
            api_key=api_key,
            api_secret=api_secret,
            rsa_authentication=rsa_auth,
        )

    def get_wallet_balance(self, account_type: str = "UNIFIED") -> list[dict]:
        resp = self.session.get_wallet_balance(accountType=account_type)
        return resp["result"]["list"]

    def get_positions(self, category: str = "linear", settle_coin: str = "USDT") -> list[dict]:
        resp = self.session.get_positions(category=category, settleCoin=settle_coin)
        return resp["result"]["list"]

    def get_ticker(self, symbol: str, category: str = "spot") -> dict | None:
        resp = self.session.get_tickers(category=category, symbol=symbol)
        result = resp["result"]["list"]
        return result[0] if result else None

    def get_klines(
        self,
        symbol: str,
        interval: str = "60",
        limit: int = 200,
        category: str = "spot",
    ) -> list[list[str]]:
        """Returns candles ordered oldest -> newest."""
        resp = self.session.get_kline(
            category=category, symbol=symbol, interval=interval, limit=limit
        )
        candles = resp["result"]["list"]
        return list(reversed(candles))

    def get_all_executions(
        self, symbol: str, category: str = "spot", start_time_ms: int | None = None
    ) -> list[dict]:
        """Fetch executions for *symbol*, oldest first. Pass start_time_ms to fetch only new ones."""
        executions: list[dict] = []
        cursor = ""
        while True:
            kwargs: dict = {"category": category, "symbol": symbol, "limit": 100}
            if cursor:
                kwargs["cursor"] = cursor
            if start_time_ms is not None:
                kwargs["startTime"] = start_time_ms
            resp = self.session.get_executions(**kwargs)
            page: list[dict] = resp["result"]["list"]
            executions.extend(page)
            cursor = resp["result"].get("nextPageCursor", "")
            if not cursor or not page:
                break
        executions.reverse()  # API returns newest-first; flip to chronological
        return executions

    def get_all_dual_asset_orders(self, base_coin: str) -> list[dict]:
        """
        Fetch all *settled* Dual Asset orders for *base_coin* (BTC or ETH) from mainnet,
        sorted by settlementTime oldest first.
        """
        path = self._mainnet.endpoint + "/v5/earn/advance/order"
        orders: list[dict] = []
        cursor = ""
        while True:
            kwargs: dict = {"category": "DualAssets", "limit": 100}
            if cursor:
                kwargs["cursor"] = cursor
            resp = self._mainnet._submit_request(method="GET", path=path, query=kwargs, auth=True)
            page: list[dict] = resp["result"]["list"]
            for o in page:
                if o["status"] == "Settled" and o["baseCoin"] == base_coin:
                    orders.append(o)
            cursor = resp["result"].get("nextPageCursor", "")
            if not cursor or not page:
                break
        orders.sort(key=lambda o: int(o["settlementTime"]))
        return orders


def normalize_symbol(raw: str) -> str:
    symbol = raw.strip().upper().replace("/", "")
    if not symbol.endswith("USDT"):
        symbol += "USDT"
    return symbol
