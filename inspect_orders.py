"""Run: venv/bin/python inspect_orders.py"""
import json
from app.config import load_settings
from pybit.unified_trading import HTTP

settings = load_settings()
session = HTTP(
    testnet=False,
    api_key=settings.bybit_api_key,
    api_secret=settings.bybit_api_secret,
    rsa_authentication=settings.bybit_rsa_auth,
)
base = session.endpoint

def call(path, params):
    full = base + path
    print(f"\n{'='*60}\n  GET {path}  params={params}\n{'='*60}")
    try:
        resp = session._submit_request(method="GET", path=full, query=params, auth=True)
        result = resp.get("result", resp)
        items = result.get("list", [result] if result else [])
        for rec in items[:4]:
            print(json.dumps(rec, indent=2))
        if not items:
            print("(empty — retCode:", resp.get("retCode"), resp.get("retMsg"), ")")
    except Exception as e:
        print(f"ERROR: {e}")

# Get more FlexibleSaving orders to see all field variations
call("/v5/earn/order", {"category": "FlexibleSaving", "limit": 20})

# Try other potential category names for Dual Asset / SharkFin
for cat in ["DualInvestment", "DualCurrency", "StructuredProduct", "OnChainEarning", "YieldTrading"]:
    call("/v5/earn/order", {"category": cat, "limit": 3})

# Try the earn product info endpoint for each category we know
for cat in ["FlexibleSaving"]:
    call("/v5/earn/product", {"category": cat, "limit": 5})
