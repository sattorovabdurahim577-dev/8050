import ccxt
import time
import itertools
import asyncio
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import Application, CommandHandler, CallbackQueryHandler, ContextTypes

# --- 1. Конфигурация ---

# ⚠️ ВАЖНО: Хранить ключи напрямую в коде небезопасно.
# Используйте этот метод только для личного удобства и не делитесь этим файлом.
# !!! ВСТАВЬТЕ СЮДА ВАШИ КЛЮЧИ И ДАННЫЕ !!!
BYBIT_API_KEY = "z4BLtJJ44ljlYIeSJ6"
BYBIT_API_SECRET = "MQqoJWTLrzG6CUAHjjEz8YDxEOBkXipX51BA"
HTX_API_KEY = "edrfhh5h53-a646c4a6-ac8412d8-d1da0"
HTX_API_SECRET = "18e1bac6-aa23c600-bb8cd5e0-90d52"
BINANCE_API_KEY = "dgB9QtzPZG94RGJ6qzKK66lN3KT1GieEsWec0VS6WRevnAz98rop5Tc9kVCP8GkG"
BINANCE_API_SECRET = "pWbrTUlQLezWZEvDHItr6GRlyw5Ldc3uTTRouxJDKrvfeThzauxtywKozouA4SZP"
TELEGRAM_BOT_TOKEN = "8622679780:AAFGANftjMKICTbqYU31zdTQ64opXXlJTuw"
TELEGRAM_CHAT_ID = "-1003719502065"

# --- Конфигурация межбиржевого арбитража ---
PAIRS_TO_MONITOR = [
    'SOL/USDT', 'BTC/USDT', 'ETH/USDT', 'XRP/USDT',
    'ADA/USDT', 'DOGE/USDT', 'AVAX/USDT', 'DOT/USDT', 'SHIB/USDT', 'LTC/USDT', 'UNI/USDT',
    'LINK/USDT', 'TRX/USDT', 'BCH/USDT', 'ATOM/USDT',
    'NEAR/USDT', 'APE/USDT', 'SAND/USDT',
    'MANA/USDT', 'ETC/USDT', 'XLM/USDT', 'FIL/USDT'
]
PROFIT_THRESHOLD = 0.35
TOTAL_FEES_PERCENT = 0.2

# --- Конфигурация для Треугольного Арбитража ---
TRIANGULAR_PROFIT_THRESHOLD = 0.1  # % (порог чистой прибыли)
TRIANGULAR_MIN_VOLUME_USDT = 500000  # $ (мин. суточный объем торгов)
TRIANGULAR_TRADE_AMOUNT = 400  # $ (сумма для проверки ликвидности)
TRIANGULAR_FEE_PERCENT = 0.1  # % (комиссия за одну сделку внутри биржи)

# --- Конфигурация авто-торговли ---
ENABLE_AUTO_TRADE = True
TRADE_AMOUNT_USDT = 10.0

# --- 2. Функции-помощники и сканеры ---

def calculate_spread(buy_price, sell_price):
    """Рассчитывает 'грязный' спред в процентах."""
    return ((sell_price / buy_price) - 1) * 100

def check_liquidity(ticker, side, amount_usd):
    """
    Проверяет, хватит ли объема в Top-1 стакана (bid/ask) для сделки.
    side: 'ask' для покупки, 'bid' для продажи.
    """
    price = ticker.get(side)
    volume = ticker.get(f"{side}Volume")

    if not price or not volume:
        return False

    liquidity_usd = price * volume
    return liquidity_usd >= amount_usd

def scan_inter_exchange(exchanges):
    """Сканирует межбиржевые связки и возвращает список сообщений."""
    found_opportunities = []
    current_time = time.strftime('%H:%M:%S')
    print(f"[{current_time}] Проверяем межбиржевые спреды...")

    for buy_exchange_info, sell_exchange_info in itertools.permutations(exchanges, 2):
        try:
            buy_ex = buy_exchange_info['instance']
            sell_ex = sell_exchange_info['instance']
            buy_tickers = buy_ex.fetch_tickers(PAIRS_TO_MONITOR)
            sell_tickers = sell_ex.fetch_tickers(PAIRS_TO_MONITOR)

            for pair in PAIRS_TO_MONITOR:
                if pair not in buy_tickers or pair not in sell_tickers:
                    continue

                buy_price = buy_tickers[pair].get('ask')
                sell_price = sell_tickers[pair].get('bid')

                if not all([buy_price, sell_price]) or buy_price == 0:
                    continue

                net_spread = calculate_spread(buy_price, sell_price) - TOTAL_FEES_PERCENT

                if net_spread > PROFIT_THRESHOLD:
                    trade_info = {
                        'text': (
                            f"🚀 *МЕЖБИРЖЕВАЯ СВЯЗКА!*\n\n"
                            f"📦 *Пара:* `{pair}`\n"
                            f"📥 *Купить на:* {buy_exchange_info['name']} (`${buy_price}`)\n"
                            f"📤 *Продать на:* {sell_exchange_info['name']} (`${sell_price}`)\n"
                            f"📈 *Чистый профит:* `{net_spread:.2f}%`\n"
                            f"⛓ *Сеть:* (Проверить вручную)"
                        ),
                        'buy_ex_name': buy_exchange_info['name'],
                        'sell_ex_name': sell_exchange_info['name'],
                        'pair': pair
                    }
                    print("\n" + trade_info['text'].replace('*', '').replace('`', '') + "\n")
                    found_opportunities.append(trade_info)
        except Exception as e:
            print(f"⚠️ Ошибка при проверке связки {buy_exchange_info['name']} -> {sell_exchange_info['name']}: {e}")
    return found_opportunities

def scan_triangular_arbitrage(exchange_name, exchange_obj):
    """Сканирует треугольные связки и возвращает список сообщений."""
    found_messages = []
    print(f"📐 Сканирование треугольников на {exchange_name}...")

    try:
        tickers = exchange_obj.fetch_tickers()
    except Exception as e:
        print(f"⚠️ Ошибка получения тикеров {exchange_name}: {e}")
        return found_messages
    
    usdt_pairs = {}
    btc_pairs = {}
    eth_pairs = {}

    for symbol, ticker in tickers.items():
        if not ticker.get('ask') or not ticker.get('bid'): continue
        if ticker.get('quoteVolume', 0) < TRIANGULAR_MIN_VOLUME_USDT: continue

        try:
            base, quote = symbol.split('/')
        except ValueError:
            continue

        if quote == 'USDT': usdt_pairs[base] = ticker
        elif quote == 'BTC': btc_pairs[base] = ticker
        elif quote == 'ETH': eth_pairs[base] = ticker

    pivots = [('BTC', btc_pairs), ('ETH', eth_pairs)]

    for pivot_name, pivot_pairs in pivots:
        if pivot_name not in usdt_pairs: continue

        pivot_usdt_ticker = usdt_pairs[pivot_name]

        for alt, alt_pivot_ticker in pivot_pairs.items():
            if alt in usdt_pairs:
                alt_usdt_ticker = usdt_pairs[alt]

                if not check_liquidity(pivot_usdt_ticker, 'ask', TRIANGULAR_TRADE_AMOUNT): continue
                if not check_liquidity(alt_pivot_ticker, 'ask', TRIANGULAR_TRADE_AMOUNT): continue
                if not check_liquidity(alt_usdt_ticker, 'bid', TRIANGULAR_TRADE_AMOUNT): continue

                start_cap = 100.0
                fee_factor = 1 - (TRIANGULAR_FEE_PERCENT / 100)

                step1 = (start_cap / pivot_usdt_ticker['ask']) * fee_factor
                step2 = (step1 / alt_pivot_ticker['ask']) * fee_factor
                step3 = (step2 * alt_usdt_ticker['bid']) * fee_factor

                net_profit_percent = ((step3 / start_cap) - 1) * 100

                if net_profit_percent > TRIANGULAR_PROFIT_THRESHOLD:
                    msg = (
                        f"🔥 *ТРЕУГОЛЬНИК НА {exchange_name.upper()}*\n"
                        f"🔄 *Цикл:* USDT ➔ {pivot_name} ➔ {alt} ➔ USDT\n"
                        f"📈 *Чистый профит:* `{net_profit_percent:.2f}%`\n"
                        f"⚡️ *Исполнение:* Мгновенно (Ликвидность > ${TRIANGULAR_TRADE_AMOUNT})"
                    )
                    print(f"\n{msg.replace('*', '').replace('`', '')}\n")
                    found_messages.append(msg)
    return found_messages

# --- 3. Логика Telegram Бота ---

async def execute_inter_exchange_trade(context: ContextTypes.DEFAULT_TYPE, chat_id: int, buy_ex_name: str, sell_ex_name: str, pair: str):
    """Выполняет автоматическую межбиржевую сделку."""
    bot = context.bot
    exchanges_map = {ex['name']: ex['instance'] for ex in context.bot_data['exchanges']}
    buy_ex = exchanges_map.get(buy_ex_name)
    sell_ex = exchanges_map.get(sell_ex_name)

    if not buy_ex or not sell_ex:
        await bot.send_message(chat_id, "❌ Ошибка: не удалось найти экземпляры бирж.")
        return

    try:
        await bot.send_message(chat_id, f"🔄 Начинаю сделку {pair}...")
        # 1. Получаем актуальную цену
        orderbook = buy_ex.fetch_order_book(pair, limit=1)
        buy_price = orderbook['asks'][0][0]
        amount_to_buy = TRADE_AMOUNT_USDT / buy_price
        
        # 2. Покупка
        await bot.send_message(chat_id, f"1️⃣ Покупаю {amount_to_buy:.4f} {pair} на {buy_ex_name}...")
        # buy_order = buy_ex.create_market_buy_order(pair, amount_to_buy) # Раскомментировать для реальной торговли
        # filled_amount = buy_order.get('filled', amount_to_buy)
        filled_amount = amount_to_buy # Симуляция
        
        await bot.send_message(chat_id, f"✅ Куплено. Симуляция перевода на {sell_ex_name} (2 сек)...")
        await asyncio.sleep(2) 

        # 3. Продажа
        await bot.send_message(chat_id, f"2️⃣ Продаю на {sell_ex_name}...")
        # sell_order = sell_ex.create_market_sell_order(pair, filled_amount) # Раскомментировать для реальной торговли
        
        await bot.send_message(chat_id, f"🎉 Сделка завершена! Проверьте балансы.")

    except Exception as e:
        await bot.send_message(chat_id, f"❌ Ошибка при сделке: {e}")

async def auto_scan_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Автоматическая задача сканирования."""
    # Отправляем сигналы в канал
    chat_id = TELEGRAM_CHAT_ID
    exchanges = context.bot_data['exchanges']

    # Запускаем сканирование в отдельном потоке, чтобы не блокировать бота
    inter_exchange_opportunities = await asyncio.to_thread(scan_inter_exchange, exchanges)
    
    all_triangular_messages = []
    for ex_info in exchanges:
        triangular_messages = await asyncio.to_thread(scan_triangular_arbitrage, ex_info['name'], ex_info['instance'])
        all_triangular_messages.extend(triangular_messages)

    # Отправляем уведомление только если что-то найдено
    if inter_exchange_opportunities or all_triangular_messages:
        await context.bot.send_message(chat_id=chat_id, text=f"🔥 Авто-сканер нашел связок: {len(inter_exchange_opportunities) + len(all_triangular_messages)}!")
        
        for opp in inter_exchange_opportunities:
            keyboard = None
            if ENABLE_AUTO_TRADE:
                callback_data_ok = f"trade_ok:{opp['buy_ex_name']}:{opp['sell_ex_name']}:{opp['pair']}"
                keyboard = [[
                    InlineKeyboardButton(f"✅ OK (${TRADE_AMOUNT_USDT})", callback_data=callback_data_ok),
                    InlineKeyboardButton("❌ Отмена", callback_data='trade_cancel')
                ]]
            reply_markup = InlineKeyboardMarkup(keyboard) if keyboard else None
            try:
                await context.bot.send_message(chat_id=chat_id, text=opp['text'], parse_mode='Markdown', reply_markup=reply_markup)
            except Exception as e:
                print(f"Ошибка отправки в канал: {e}")

        for msg in all_triangular_messages:
            await context.bot.send_message(chat_id=chat_id, text=msg, parse_mode='Markdown')

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Отправляет приветственное сообщение с кнопкой."""
    keyboard = [
        [InlineKeyboardButton("🔍 Сканировать сейчас", callback_data='scan_now')],
        [InlineKeyboardButton("▶️ Авто-скан (10с)", callback_data='start_auto'),
         InlineKeyboardButton("⏹ Стоп Авто", callback_data='stop_auto')],
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)
    await update.message.reply_text(
        '👋 Привет! Я арбитражный бот. Выберите действие:',
        reply_markup=reply_markup
    )

async def button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Обрабатывает нажатия на кнопки."""
    query = update.callback_query
    await query.answer()

    # Клавиатура для возврата в меню
    keyboard = [
        [InlineKeyboardButton("🔍 Сканировать снова", callback_data='scan_now')],
        [InlineKeyboardButton("▶️ Авто-скан (10с)", callback_data='start_auto'),
         InlineKeyboardButton("⏹ Стоп Авто", callback_data='stop_auto')],
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)

    if query.data == 'scan_now':
        await query.edit_message_text(text="⏳ Начинаю полное сканирование... Это может занять до минуты.")
        
        exchanges = context.bot_data['exchanges']

        # Запускаем блокирующие функции сканирования в отдельных потоках
        inter_exchange_opportunities = await asyncio.to_thread(scan_inter_exchange, exchanges)
        
        all_triangular_messages = []
        for ex_info in exchanges:
            triangular_messages = await asyncio.to_thread(scan_triangular_arbitrage, ex_info['name'], ex_info['instance'])
            all_triangular_messages.extend(triangular_messages)

        # Отправляем результаты
        total_found = len(inter_exchange_opportunities) + len(all_triangular_messages)
        
        # Результаты отправляем в канал (как просили) или в чат? 
        # Если просили "сигнал в канал", отправим туда.
        target_chat_id = TELEGRAM_CHAT_ID
        
        if total_found == 0:
            await context.bot.send_message(chat_id=update.effective_chat.id, text="✅ Связок не найдено.")
        else:
            await context.bot.send_message(chat_id=update.effective_chat.id, text=f"🔥 Найдено связок: {total_found}!")
            
            for opp in inter_exchange_opportunities:
                callback_data_ok = f"trade_ok:{opp['buy_ex_name']}:{opp['sell_ex_name']}:{opp['pair']}"
                keyboard = [[InlineKeyboardButton(f"✅ OK (${TRADE_AMOUNT_USDT})", callback_data=callback_data_ok), InlineKeyboardButton("❌ Отмена", callback_data='trade_cancel')]]
                reply_markup = InlineKeyboardMarkup(keyboard)
                await context.bot.send_message(chat_id=target_chat_id, text=opp['text'], parse_mode='Markdown', reply_markup=reply_markup)

            for msg in all_triangular_messages:
                await context.bot.send_message(chat_id=target_chat_id, text=msg, parse_mode='Markdown')

        # Показываем меню снова
        await context.bot.send_message(
            chat_id=update.effective_chat.id,
            text="✨ Сканирование завершено. Готов к следующей проверке.",
            reply_markup=reply_markup
        )

    elif query.data == 'start_auto':
        current_jobs = context.job_queue.get_jobs_by_name('auto_scan')
        if current_jobs:
            await query.edit_message_text(text="⚠️ Авто-сканирование уже запущено.", reply_markup=reply_markup)
            return

        # Запускаем задачу каждые 10 секунд
        context.job_queue.run_repeating(auto_scan_job, interval=10, first=1, chat_id=update.effective_chat.id, name='auto_scan')
        await query.edit_message_text(text="✅ Авто-сканирование запущено (интервал 10с).", reply_markup=reply_markup)

    elif query.data == 'stop_auto':
        current_jobs = context.job_queue.get_jobs_by_name('auto_scan')
        if not current_jobs:
            await query.edit_message_text(text="⚠️ Авто-сканирование не было запущено.", reply_markup=reply_markup)
            return

        for job in current_jobs:
            job.schedule_removal()
        
        await query.edit_message_text(text="⏹ Авто-сканирование остановлено.", reply_markup=reply_markup)

    elif query.data.startswith('trade_ok:'):
        parts = query.data.split(':')
        _, buy_ex_name, sell_ex_name, pair = parts
        await query.edit_message_text(text=f"✅ Запрос принят! Начинаю сделку {pair}...", reply_markup=None)
        asyncio.create_task(
            execute_inter_exchange_trade(context, update.effective_chat.id, buy_ex_name, sell_ex_name, pair)
        )

    elif query.data == 'trade_cancel':
        await query.edit_message_text(text="❌ Сделка отменена.", reply_markup=None)

def main() -> None:
    """Основная функция запуска бота."""
    # Инициализация бирж
    bybit = ccxt.bybit({'apiKey': BYBIT_API_KEY, 'secret': BYBIT_API_SECRET, 'enableRateLimit': True, 'options': {'adjustForTimeDifference': True}})
    htx = ccxt.htx({'apiKey': HTX_API_KEY, 'secret': HTX_API_SECRET, 'enableRateLimit': True, 'options': {'adjustForTimeDifference': True}})
    binance = ccxt.binance({'apiKey': BINANCE_API_KEY, 'secret': BINANCE_API_SECRET, 'enableRateLimit': True, 'options': {'adjustForTimeDifference': True}})
    
    exchanges = [
        {'name': 'Bybit', 'instance': bybit},
        {'name': 'HTX', 'instance': htx},
        {'name': 'Binance', 'instance': binance}
    ]

    # Синхронизация времени
    print("Синхронизация времени с серверами бирж...")
    try:
        for ex in exchanges:
            ex['instance'].load_markets()
        print("✅ Синхронизация прошла успешно.")
    except Exception as e:
        print(f"❌ Критическая ошибка при синхронизации: {e}")
        print("Проверьте API ключи, интернет-соединение и перезапустите бота.")
        return

    # Создание и настройка приложения бота
    application = Application.builder().token(TELEGRAM_BOT_TOKEN).build()

    # Сохраняем список бирж в контекст бота для доступа в обработчиках
    application.bot_data['exchanges'] = exchanges

    # Добавляем обработчики команд и кнопок
    application.add_handler(CommandHandler("start", start))
    application.add_handler(CallbackQueryHandler(button))

    # Запуск бота
    print("🚀 Бот запущен и ждет команд в Telegram...")
    application.run_polling()

if __name__ == "__main__":
    main()