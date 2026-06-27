import logging

from telegram.ext import Application, CommandHandler

from app import telegram_handlers as handlers
from app.bybit_client import BybitClient
from app.config import load_settings
from app import db

logging.basicConfig(
    format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO
)
logger = logging.getLogger(__name__)


def main():
    settings = load_settings()
    db.init_db()

    bybit = BybitClient(
        api_key=settings.bybit_api_key,
        api_secret=settings.bybit_api_secret,
        testnet=settings.bybit_testnet,
        rsa_auth=settings.bybit_rsa_auth,
    )
    

    application = Application.builder().token(settings.telegram_token).build()
    application.bot_data["settings"] = settings
    application.bot_data["bybit"] = bybit

    application.add_handler(CommandHandler("start", handlers.start))
    application.add_handler(CommandHandler("help", handlers.help_command))
    application.add_handler(CommandHandler("balance", handlers.balance))
    application.add_handler(CommandHandler("positions", handlers.positions))
    application.add_handler(CommandHandler("price", handlers.price))
    application.add_handler(CommandHandler("advice", handlers.advice))
    application.add_handler(CommandHandler("avgcost", handlers.avgcost))
    application.add_handler(CommandHandler("dualadvice", handlers.dualadvice))
    application.add_handler(CommandHandler("levels", handlers.levels))

    mode = "TESTNET" if settings.bybit_testnet else "MAINNET"
    logger.info("Starting bot against Bybit %s", mode)
    application.run_polling()


if __name__ == "__main__":
    main()
