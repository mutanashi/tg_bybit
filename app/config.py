import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

_PROJECT_ROOT = Path(__file__).parent.parent
load_dotenv(_PROJECT_ROOT / ".env")


@dataclass(frozen=True)
class Settings:
    telegram_token: str
    bybit_api_key: str
    bybit_api_secret: str
    bybit_rsa_auth: bool
    bybit_testnet: bool
    allowed_user_ids: set[int]


def _require(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


def _load_bybit_secret() -> tuple[str, bool]:
    """Returns (secret, rsa_auth). RSA mode reads the private key from a PEM file;
    otherwise falls back to the plain HMAC secret."""
    rsa_key_path = os.getenv("BYBIT_RSA_PRIVATE_KEY_PATH", "").strip()
    if rsa_key_path:
        path = Path(rsa_key_path).expanduser()
        if not path.is_absolute():
            path = _PROJECT_ROOT / path
        if not path.is_file():
            raise RuntimeError(f"BYBIT_RSA_PRIVATE_KEY_PATH does not exist: {path}")
        return path.read_text(), True
    return _require("BYBIT_API_SECRET"), False


def load_settings() -> Settings:
    allowed_raw = os.getenv("TELEGRAM_ALLOWED_USER_IDS", "")
    allowed_ids = {int(uid.strip()) for uid in allowed_raw.split(",") if uid.strip()}
    if not allowed_ids:
        raise RuntimeError(
            "TELEGRAM_ALLOWED_USER_IDS must list at least one Telegram user ID"
        )

    bybit_api_secret, bybit_rsa_auth = _load_bybit_secret()

    return Settings(
        telegram_token=_require("TELEGRAM_BOT_TOKEN"),
        bybit_api_key=_require("BYBIT_API_KEY"),
        bybit_api_secret=bybit_api_secret,
        bybit_rsa_auth=bybit_rsa_auth,
        bybit_testnet=os.getenv("BYBIT_TESTNET", "true").lower() in ("1", "true", "yes"),
        allowed_user_ids=allowed_ids,
    )
