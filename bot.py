import os
import logging
from telegram import Update, ReplyKeyboardMarkup, ReplyKeyboardRemove
from telegram.ext import (
    Application, CommandHandler, MessageHandler,
    ConversationHandler, ContextTypes, filters
)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

TOKEN = os.getenv("BOT_TOKEN", "")

# Нормы запаса (дней)
NORMS = {
    "молоко":              {"days": 4, "daily": 17.7, "unit": "л"},
    "молоко безлактозное": {"days": 4, "daily": 3.5,  "unit": "л"},
    "молоко кокосовое":    {"days": 4, "daily": 1.2,  "unit": "л"},
    "молоко миндальное":   {"days": 4, "daily": 0.75, "unit": "л"},
    "молоко банановое":    {"days": 4, "daily": 0.35, "unit": "л"},
    "кофе в зернах":       {"days": 7, "daily": 1.45, "unit": "кг"},
}

PRODUCT_KEYS = list(NORMS.keys())

# Матрица поставщиков: товар → список поставщиков с ценами
SUPPLIERS = {
    "молоко": [
        {"name": "Завиток",          "price": 79.8,  "min_order": 5000,  "product": "Молоко БМК 3,2% 1л"},
        {"name": "Негоциант",        "price": 84.72, "min_order": 15000, "product": "Молоко БМК 3,2% 1л"},
        {"name": "ИП Винокуров",     "price": 85.68, "min_order": 10000, "product": "Молоко ЭкоНива 3,2% 1л"},
        {"name": "ИП Седов",         "price": 92.0,  "min_order": 13500, "product": "БМК 3,2% 1л"},
    ],
    "молоко безлактозное": [
        {"name": "Завиток",      "price": 94.5,  "min_order": 5000,  "product": "БМК безлактозное 1,8% 975мл"},
        {"name": "ИП Седов",    "price": 102.0, "min_order": 13500, "product": "БМК безлактозное 1,8% 975мл"},
        {"name": "ИП Винокуров","price": 104.84,"min_order": 10000, "product": "БМК безлактозное 1,8% 975мл"},
    ],
    "молоко кокосовое": [
        {"name": "ИП Винокуров","price": 124.47,"min_order": 10000, "product": "Zinus Barista кокосовый 1л"},
        {"name": "ИП Седов",   "price": 125.0, "min_order": 13500, "product": "Zinus Barista кокосовое 1л"},
        {"name": "Завиток",    "price": 136.0, "min_order": 5000,  "product": "Zinus Barista кокосовое 1л"},
    ],
    "молоко миндальное": [
        {"name": "ИП Винокуров","price": 121.0, "min_order": 10000, "product": "Hi Barista миндальный 1л"},
        {"name": "ИП Седов",   "price": 125.0,  "min_order": 13500, "product": "Zinus Barista миндальное 1л"},
        {"name": "Завиток",    "price": 136.0,  "min_order": 5000,  "product": "Zinus Barista миндальное 1л"},
    ],
    "молоко банановое": [
        {"name": "Завиток",    "price": 136.0,  "min_order": 5000,  "product": "Zinus Barista банановое 1л"},
        {"name": "ИП Седов",   "price": 140.0,  "min_order": 13500, "product": "Zinus Barista банановое 1л"},
    ],
    "кофе в зернах": [
        {"name": "Аменари",    "price": 1700.0, "min_order": 20000, "product": "Эспрессо бленд Эфиопия/Бразилия 1кг"},
        {"name": "Лебо",       "price": 1700.0, "min_order": 20000, "product": "LEBO PRO African Woman 1кг"},
    ],
}

# Состояния диалога
(COLLECTING, CONFIRM_SUPPLIER) = range(2)

def calculate_order(stocks: dict) -> dict:
    """
    Рассчитывает заказ и выбирает поставщиков.
    Логика: лучшая цена → проверка минимума с учётом других товаров у того же поставщика.
    """
    # Сколько нужно заказать по каждому товару
    needs = {}
    for product, data in NORMS.items():
        stock = stocks.get(product, 0)
        target = data["days"] * data["daily"]
        need = max(0, round(target - stock, 2))
        needs[product] = need

    # Для каждого товара пробуем поставщиков по цене (отсортированы в матрице)
    # Считаем сколько набирается у каждого поставщика по всем товарам
    supplier_totals = {}  # supplier_name → сумма заказа
    chosen = {}           # product → supplier info

    # Первый проход: выбираем самого дешёвого
    for product, sup_list in SUPPLIERS.items():
        need = needs.get(product, 0)
        if need <= 0:
            continue
        best = sup_list[0]  # уже отсортированы по цене
        chosen[product] = {"supplier": best, "qty": need}
        name = best["name"]
        supplier_totals[name] = supplier_totals.get(name, 0) + need * best["price"]

    # Второй проход: проверяем минимумы и перераспределяем
    for product, choice in list(chosen.items()):
        sup = choice["supplier"]
        need = choice["qty"]
        total = supplier_totals.get(sup["name"], 0)
        min_order = sup["min_order"]

        if total < min_order:
            # Ищем поставщика у которого минимум уже набирается
            for alt in SUPPLIERS[product][1:]:
                alt_total = supplier_totals.get(alt["name"], 0) + need * alt["price"]
                if alt_total >= alt["min_order"]:
                    # Перекидываем товар к этому поставщику
                    supplier_totals[sup["name"]] = supplier_totals.get(sup["name"], 0) - need * sup["price"]
                    chosen[product] = {"supplier": alt, "qty": need}
                    supplier_totals[alt["name"]] = alt_total
                    break

    return needs, chosen, supplier_totals


def format_order(needs, chosen, supplier_totals) -> str:
    if not any(v > 0 for v in needs.values()):
        return "✅ Все запасы в норме, заказывать ничего не нужно."

    # Группируем по поставщикам
    by_supplier = {}
    for product, choice in chosen.items():
        sup_name = choice["supplier"]["name"]
        if sup_name not in by_supplier:
            by_supplier[sup_name] = []
        by_supplier[sup_name].append(choice)

    lines = ["📦 *Предварительный заказ*\n"]

    for sup_name, items in by_supplier.items():
        total = supplier_totals.get(sup_name, 0)
        min_order = items[0]["supplier"]["min_order"]
        status = "✅" if total >= min_order else "⚠️"

        lines.append(f"*{sup_name}*")
        for item in items:
            qty = item["qty"]
            price = item["supplier"]["price"]
            unit = NORMS[list(NORMS.keys())[[c["supplier"]["name"] == sup_name for c in chosen.values()].index(True) if any(c["supplier"]["name"] == sup_name for c in chosen.values()) else 0]]["unit"] if False else ""
            # Найдём единицу
            for p, c in chosen.items():
                if c == item:
                    unit = NORMS[p]["unit"]
                    prod_name = p
                    break
            lines.append(f"  • {prod_name} — {qty} {unit} × {price:.0f} р = {qty*price:,.0f} р")

        lines.append(f"  Итого: *{total:,.0f} р* {status} (мин. {min_order:,} р)")
        if total < min_order:
            lines.append(f"  ⚠️ Не хватает {min_order - total:,.0f} р до минимума")
        lines.append("")

    return "\n".join(lines)


# ── Handlers ──────────────────────────────────────────────────────────────────

async def start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "👋 Привет! Я помогаю формировать заказы поставщикам.\n\n"
        "Команды:\n"
        "/order — рассчитать заказ (введёшь остатки)\n"
        "/help — справка"
    )

async def help_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "📋 *Как пользоваться:*\n\n"
        "1. Напиши /order\n"
        "2. Введи текущие остатки по каждому товару\n"
        "3. Получи готовый заказ с разбивкой по поставщикам\n\n"
        "Пока работает для: молоко (5 видов) + кофе в зернах.",
        parse_mode="Markdown"
    )

async def order_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    ctx.user_data["stocks"] = {}
    ctx.user_data["current_idx"] = 0
    await ask_next(update, ctx)
    return COLLECTING

async def ask_next(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    idx = ctx.user_data["current_idx"]
    if idx >= len(PRODUCT_KEYS):
        return await show_result(update, ctx)

    product = PRODUCT_KEYS[idx]
    norm = NORMS[product]
    await update.message.reply_text(
        f"*{product.capitalize()}*\n"
        f"Расход: ~{norm['daily']} {norm['unit']}/день · норма запаса {norm['days']} дня\n\n"
        f"Сколько сейчас на складе ({norm['unit']})?",
        parse_mode="Markdown",
        reply_markup=ReplyKeyboardMarkup([["0"]], resize_keyboard=True, one_time_keyboard=True)
    )
    return COLLECTING

async def collect_stock(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip().replace(",", ".")
    try:
        value = float(text)
    except ValueError:
        await update.message.reply_text("Введи число, например: 12.5")
        return COLLECTING

    idx = ctx.user_data["current_idx"]
    product = PRODUCT_KEYS[idx]
    ctx.user_data["stocks"][product] = value
    ctx.user_data["current_idx"] = idx + 1

    return await ask_next(update, ctx)

async def show_result(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    stocks = ctx.user_data.get("stocks", {})
    needs, chosen, supplier_totals = calculate_order(stocks)
    text = format_order(needs, chosen, supplier_totals)

    await update.message.reply_text(
        text,
        parse_mode="Markdown",
        reply_markup=ReplyKeyboardRemove()
    )
    await update.message.reply_text(
        "Всё верно? Если нужно скорректировать — напиши /order заново.",
    )
    return ConversationHandler.END

async def cancel(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("Отменено.", reply_markup=ReplyKeyboardRemove())
    return ConversationHandler.END


def main():
    token = TOKEN or "8531271028:AAHw6OmEDpJvAiXXFsJUD_d1kbPHT69jFro"
    app = Application.builder().token(token).build()

    conv = ConversationHandler(
        entry_points=[CommandHandler("order", order_start)],
        states={
            COLLECTING: [MessageHandler(filters.TEXT & ~filters.COMMAND, collect_stock)],
        },
        fallbacks=[CommandHandler("cancel", cancel)],
    )

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(conv)

    logger.info("Бот запущен")
    app.run_polling()

if __name__ == "__main__":
    main()
