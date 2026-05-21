import asyncio
import json
import logging
import os
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes


load_dotenv()

GOLD_SYMBOL = os.getenv("GOLD_SYMBOL", "GC=F").upper().strip()
GOLD_NAME = os.getenv("GOLD_NAME", "Gold Futures")
AUTO_CHECK_INTERVAL_SECONDS = int(os.getenv("AUTO_CHECK_INTERVAL_SECONDS", "300"))
SUBSCRIBERS_FILE = Path(os.getenv("SUBSCRIBERS_FILE", "gold_subscribers.json"))
LOCAL_TZ = ZoneInfo(os.getenv("LOCAL_TIMEZONE", "Asia/Bangkok"))
RUN_DURATION_SECONDS = int(os.getenv("RUN_DURATION_SECONDS", "0"))

logging.basicConfig(
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger("gold-telegram-bot")
logging.getLogger("httpx").setLevel(logging.WARNING)


@dataclass
class MarketSnapshot:
    symbol: str
    name: str
    price: float
    previous_close: float | None
    currency: str
    market_state: str
    exchange_timezone: str | None
    closes: list[float]
    timestamps: list[int]


def read_json(path: Path, default: object) -> object:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        logger.warning("Could not read %s: %s", path, exc)
        return default


def write_json(path: Path, payload: object) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def load_subscribers() -> set[int]:
    raw = read_json(SUBSCRIBERS_FILE, [])
    if not isinstance(raw, list):
        return set()
    return {int(chat_id) for chat_id in raw}


def save_subscribers(chat_ids: set[int]) -> None:
    write_json(SUBSCRIBERS_FILE, sorted(chat_ids))


def fetch_yahoo_chart(symbol: str, range_value: str = "5d", interval: str = "5m") -> dict:
    encoded_symbol = urllib.parse.quote(symbol)
    url = (
        "https://query1.finance.yahoo.com/v8/finance/chart/"
        f"{encoded_symbol}?range={range_value}&interval={interval}&includePrePost=true"
    )
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(request, timeout=20) as response:
        return json.loads(response.read().decode("utf-8"))


async def get_market_snapshot(symbol: str = GOLD_SYMBOL) -> MarketSnapshot:
    normalized_symbol = symbol.upper().strip()

    def fetch() -> MarketSnapshot:
        payload = fetch_yahoo_chart(normalized_symbol)
        result = payload.get("chart", {}).get("result") or []
        if not result:
            raise ValueError(f"ไม่พบข้อมูลราคาของ {normalized_symbol}")

        chart = result[0]
        meta = chart.get("meta", {})
        quote = chart.get("indicators", {}).get("quote", [{}])[0]
        closes = [float(price) for price in quote.get("close", []) if price is not None]
        timestamps = chart.get("timestamp", []) or []

        price = meta.get("regularMarketPrice")
        if price is None and closes:
            price = closes[-1]
        if price is None:
            raise ValueError(f"ไม่พบราคาล่าสุดของ {normalized_symbol}")

        return MarketSnapshot(
            symbol=normalized_symbol,
            name=meta.get("longName") or meta.get("shortName") or GOLD_NAME,
            price=float(price),
            previous_close=(
                float(meta["chartPreviousClose"])
                if meta.get("chartPreviousClose") is not None
                else None
            ),
            currency=meta.get("currency", "USD"),
            market_state=meta.get("marketState", "UNKNOWN"),
            exchange_timezone=meta.get("exchangeTimezoneName"),
            closes=closes,
            timestamps=[int(ts) for ts in timestamps],
        )

    return await asyncio.to_thread(fetch)


def is_market_open(snapshot: MarketSnapshot) -> bool:
    state = snapshot.market_state.upper()
    if state in {"REGULAR", "PRE", "POST"}:
        return True
    if state in {"CLOSED", "POSTPOST", "PREPRE"}:
        return False
    if not snapshot.timestamps:
        return False

    latest_quote_time = datetime.fromtimestamp(snapshot.timestamps[-1], tz=timezone.utc)
    quote_age_seconds = (datetime.now(timezone.utc) - latest_quote_time).total_seconds()
    return quote_age_seconds <= AUTO_CHECK_INTERVAL_SECONDS * 3


def sma(values: list[float], period: int) -> float | None:
    if len(values) < period:
        return None
    return sum(values[-period:]) / period


def calculate_rsi(values: list[float], period: int = 14) -> float | None:
    if len(values) <= period:
        return None

    gains: list[float] = []
    losses: list[float] = []
    for previous, current in zip(values[-period - 1 : -1], values[-period:]):
        change = current - previous
        gains.append(max(change, 0))
        losses.append(abs(min(change, 0)))

    avg_gain = sum(gains) / period
    avg_loss = sum(losses) / period
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100 - (100 / (1 + rs))


def analyze_direction(snapshot: MarketSnapshot) -> tuple[str, int, list[str]]:
    closes = snapshot.closes
    if len(closes) < 30:
        return "ข้อมูลยังน้อย", 50, ["ยังมีแท่งราคาไม่พอสำหรับวิเคราะห์"]

    score = 0
    reasons: list[str] = []
    short_sma = sma(closes, 12)
    long_sma = sma(closes, 36)
    rsi = calculate_rsi(closes)
    momentum_1h = closes[-1] - closes[-12] if len(closes) >= 12 else 0
    day_change = (
        snapshot.price - snapshot.previous_close
        if snapshot.previous_close is not None
        else closes[-1] - closes[0]
    )

    if short_sma is not None and long_sma is not None:
        if short_sma > long_sma:
            score += 2
            reasons.append("เส้นเฉลี่ยสั้นอยู่เหนือเส้นเฉลี่ยยาว")
        else:
            score -= 2
            reasons.append("เส้นเฉลี่ยสั้นอยู่ใต้เส้นเฉลี่ยยาว")

    if momentum_1h > 0:
        score += 1
        reasons.append("โมเมนตัม 1 ชั่วโมงเป็นบวก")
    elif momentum_1h < 0:
        score -= 1
        reasons.append("โมเมนตัม 1 ชั่วโมงเป็นลบ")

    if day_change > 0:
        score += 1
        reasons.append("ราคาสูงกว่าปิดก่อนหน้า")
    elif day_change < 0:
        score -= 1
        reasons.append("ราคาต่ำกว่าปิดก่อนหน้า")

    if rsi is not None:
        if rsi >= 70:
            score -= 1
            reasons.append(f"RSI {rsi:.1f} เริ่มร้อนแรง")
        elif rsi <= 30:
            score += 1
            reasons.append(f"RSI {rsi:.1f} เริ่มขายมากเกินไป")
        else:
            reasons.append(f"RSI {rsi:.1f} อยู่โซนกลาง")

    probability_up = max(20, min(80, 50 + score * 8))
    direction = "มีโอกาสขึ้นมากกว่า" if probability_up >= 55 else "มีโอกาสลงมากกว่า"
    if 46 <= probability_up <= 54:
        direction = "ยังแกว่งตัว ไม่ชัดเจน"

    return direction, probability_up, reasons[:4]


def format_snapshot(snapshot: MarketSnapshot, include_analysis: bool = True) -> str:
    market_text = "เปิด" if is_market_open(snapshot) else "ปิด"
    change_text = ""
    if snapshot.previous_close is not None:
        change = snapshot.price - snapshot.previous_close
        change_pct = (change / snapshot.previous_close) * 100
        change_text = f"\nเปลี่ยนแปลง: {change:+,.2f} ({change_pct:+.2f}%)"

    now = datetime.now(LOCAL_TZ).strftime("%Y-%m-%d %H:%M")
    source_state = snapshot.market_state
    if source_state.upper() == "UNKNOWN":
        source_state = "ประเมินจากเวลาราคาล่าสุด"

    message = (
        f"{snapshot.name} ({snapshot.symbol})\n"
        f"ราคา: {snapshot.price:,.2f} {snapshot.currency}"
        f"{change_text}\n"
        f"ตลาด: {market_text} ({source_state})\n"
        f"เวลาไทย: {now}"
    )

    if include_analysis:
        direction, probability_up, reasons = analyze_direction(snapshot)
        probability_down = 100 - probability_up
        message += (
            "\n\nวิเคราะห์ระยะสั้น:\n"
            f"{direction}\n"
            f"โอกาสขึ้น: {probability_up}% | โอกาสลง: {probability_down}%\n"
            f"เหตุผล: {'; '.join(reasons)}\n"
            "หมายเหตุ: เป็นการประเมินจากราคาเทคนิค ไม่ใช่คำแนะนำลงทุน"
        )
    return message


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = (
        "สวัสดีครับ บอทนี้ติดตามราคาทองและวิเคราะห์แนวโน้มให้ได้\n\n"
        "คำสั่งหลัก:\n"
        "/gold - ดูราคาทองล่าสุดพร้อมวิเคราะห์\n"
        "/gold_on - รับอัปเดตราคาทองทุก 5 นาทีตอนตลาดเปิด\n"
        "/gold_off - หยุดรับอัปเดตอัตโนมัติ\n"
        "/status - ดูสถานะตลาดและการติดตาม\n\n"
        "ค่าเริ่มต้นใช้ Gold Futures: GC=F"
    )
    await update.message.reply_text(message)


async def gold(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    try:
        snapshot = await get_market_snapshot()
    except Exception as exc:
        logger.exception("Gold lookup failed")
        await update.message.reply_text(f"ดูราคาทองไม่สำเร็จ: {exc}")
        return

    await update.message.reply_text(format_snapshot(snapshot, include_analysis=True))


async def gold_on(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id = update.effective_chat.id
    subscribers = load_subscribers()
    subscribers.add(chat_id)
    save_subscribers(subscribers)
    await update.message.reply_text(
        "เปิดติดตามราคาทองแล้วครับ บอทจะส่งอัปเดตทุก 5 นาทีตอนตลาดเปิด"
    )


async def gold_off(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id = update.effective_chat.id
    subscribers = load_subscribers()
    subscribers.discard(chat_id)
    save_subscribers(subscribers)
    await update.message.reply_text("ปิดการติดตามราคาทองอัตโนมัติแล้วครับ")


async def status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id = update.effective_chat.id
    subscribers = load_subscribers()
    try:
        snapshot = await get_market_snapshot()
        market_text = "เปิด" if is_market_open(snapshot) else "ปิด"
    except Exception as exc:
        await update.message.reply_text(f"เช็กสถานะไม่สำเร็จ: {exc}")
        return

    tracking_text = "เปิดอยู่" if chat_id in subscribers else "ยังไม่เปิด"
    await update.message.reply_text(
        f"ตลาดทอง: {market_text} ({snapshot.market_state})\n"
        f"การติดตามอัตโนมัติของคุณ: {tracking_text}\n"
        f"รอบอัปเดต: ทุก {AUTO_CHECK_INTERVAL_SECONDS // 60} นาที"
    )


async def price(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    symbol = context.args[0].upper() if context.args else GOLD_SYMBOL
    try:
        snapshot = await get_market_snapshot(symbol)
    except Exception as exc:
        await update.message.reply_text(f"ดูราคา {symbol} ไม่สำเร็จ: {exc}")
        return

    await update.message.reply_text(format_snapshot(snapshot, include_analysis=symbol == GOLD_SYMBOL))


async def send_gold_updates(application: Application) -> None:
    while True:
        subscribers = load_subscribers()
        if subscribers:
            try:
                snapshot = await get_market_snapshot()
            except Exception as exc:
                logger.warning("Gold auto update failed: %s", exc)
            else:
                if is_market_open(snapshot):
                    text = format_snapshot(snapshot, include_analysis=True)
                    for chat_id in subscribers:
                        try:
                            await application.bot.send_message(chat_id=chat_id, text=text)
                        except Exception as exc:
                            logger.warning("Could not send update to %s: %s", chat_id, exc)
                else:
                    logger.info("Market is closed; skipping automatic gold update")

        await asyncio.sleep(AUTO_CHECK_INTERVAL_SECONDS)


async def stop_after_duration(application: Application, duration_seconds: int) -> None:
    await asyncio.sleep(duration_seconds)
    logger.info("Run duration reached; stopping bot")
    await application.stop()
    await application.shutdown()


async def post_init(application: Application) -> None:
    application.create_task(send_gold_updates(application))
    if RUN_DURATION_SECONDS > 0:
        application.create_task(stop_after_duration(application, RUN_DURATION_SECONDS))


def main() -> None:
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    if not token:
        raise RuntimeError("กรุณาตั้งค่า TELEGRAM_BOT_TOKEN ก่อนรันโปรแกรม")

    asyncio.set_event_loop(asyncio.new_event_loop())

    application = Application.builder().token(token).post_init(post_init).build()
    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("gold", gold))
    application.add_handler(CommandHandler("gold_on", gold_on))
    application.add_handler(CommandHandler("gold_off", gold_off))
    application.add_handler(CommandHandler("status", status))
    application.add_handler(CommandHandler("price", price))

    logger.info("Gold Telegram bot started")
    application.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
