"""
БОТ 2 — ПУБЛИКАТОР
Просто пересылает посты из хранилища в основной канал.
Команды:
/list              — все аниме с ID
/search <текст>    — поиск
/preview <ID>      — превью серий
/post <ID>         — переслать все серии сразу
/schedule <ID>     — переслать с интервалом (спросит сколько минут)
/cancel            — отменить
/status            — статистика
"""

from aiogram import Bot, Dispatcher, types
from aiogram.utils import executor
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.dispatcher import FSMContext
from aiogram.dispatcher.filters.state import State, StatesGroup
from aiogram.contrib.fsm_storage.memory import MemoryStorage
import asyncio
import json
import os
import re
from datetime import datetime

API_TOKEN = "83139Uvojc-KahVaJ4nSpU7LtDU"        # токен второго бота
STORAGE_CHANNEL_ID = -19  # канал-хранилище (тот же что в боте 1)
TARGET_CHANNEL_ID = -100  # основной канал куда публикуем
ADMIN_ID = 8306518485               # твой Telegram ID (узнать у @userinfobot)

DB_FILE = "posts_db.json"

bot = Bot(token=API_TOKEN)
storage = MemoryStorage()
dp = Dispatcher(bot, storage=storage)

active_tasks: dict = {}


# ── FSM ───────────────────────────────────────

class ScheduleState(StatesGroup):
    waiting_anime_id = State()
    waiting_interval = State()


# ── БАЗА ДАННЫХ ───────────────────────────────

def load_db() -> dict:
    if os.path.exists(DB_FILE):
        with open(DB_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {"posts": []}


def save_db(db: dict):
    with open(DB_FILE, "w", encoding="utf-8") as f:
        json.dump(db, f, ensure_ascii=False, indent=2)


def get_anime_index(db: dict) -> dict:
    groups: dict = {}
    for post in db["posts"]:
        aid = post.get("anime_id", "")
        if not aid:
            continue
        if aid not in groups:
            groups[aid] = {"name": post["anime_name"], "posts": []}
        groups[aid]["posts"].append(post)
    for aid in groups:
        groups[aid]["posts"].sort(key=lambda x: x["series_number"])
    return groups


def find_by_id(db: dict, anime_id: str):
    return get_anime_index(db).get(anime_id)


def find_by_query(db: dict, query: str) -> dict:
    q = query.lower().strip()
    return {
        aid: data
        for aid, data in get_anime_index(db).items()
        if q in data["name"].lower()
    }


def mark_published(db: dict, storage_message_id: int, published_message_id: int):
    for post in db["posts"]:
        if post["storage_message_id"] == storage_message_id:
            post["published"] = True
            post["published_message_id"] = published_message_id
            post["published_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            break


def format_interval(seconds: int) -> str:
    if seconds < 60:
        return f"{seconds} сек"
    elif seconds < 3600:
        return f"{seconds // 60} мин"
    elif seconds < 86400:
        return f"{seconds // 3600} ч"
    else:
        return f"{seconds // 86400} д"


def is_admin(obj) -> bool:
    uid = obj.from_user.id if hasattr(obj, "from_user") else 0
    return uid == ADMIN_ID


async def send_long(chat_id: int, lines: list):
    current = ""
    for line in lines:
        if len(current) + len(line) > 4000:
            await bot.send_message(chat_id, current, parse_mode="HTML")
            current = line + "\n"
        else:
            current += line + "\n"
    if current.strip():
        await bot.send_message(chat_id, current, parse_mode="HTML")


def anime_lines(db: dict) -> list:
    index = get_anime_index(db)
    if not index:
        return ["База пустая"]
    lines = ["📺 <b>Все аниме в базе:</b>\n"]
    for aid, data in sorted(index.items(), key=lambda x: x[1]["name"]):
        posts = data["posts"]
        pub   = sum(1 for p in posts if p["published"])
        total = len(posts)
        nums  = sorted([p["series_number"] for p in posts if p["series_number"]])
        if nums:
            series_str = f"{nums[0]}-{nums[-1]}" if len(nums) > 8 else ", ".join(map(str, nums))
        else:
            series_str = "?"
        status = "✅" if pub == total and total > 0 else f"{pub}/{total}"
        lines.append(
            f"🆔 <code>{aid}</code> | <b>{data['name']}</b> | {status} | серии: {series_str}\n"
        )
    return lines


def interval_keyboard(anime_id: str) -> InlineKeyboardMarkup:
    kb = InlineKeyboardMarkup(row_width=2)
    kb.add(
        InlineKeyboardButton("⚡ Сразу",      callback_data=f"pub:{anime_id}:3"),
        InlineKeyboardButton("⏰ 30 мин",     callback_data=f"pub:{anime_id}:1800"),
        InlineKeyboardButton("⏰ 1 час",      callback_data=f"pub:{anime_id}:3600"),
        InlineKeyboardButton("⏰ 6 часов",    callback_data=f"pub:{anime_id}:21600"),
        InlineKeyboardButton("⏰ 12 часов",   callback_data=f"pub:{anime_id}:43200"),
        InlineKeyboardButton("⏰ 24 часа",    callback_data=f"pub:{anime_id}:86400"),
        InlineKeyboardButton("✏️ Своё время", callback_data=f"custom:{anime_id}"),
    )
    return kb


# ── ПЕРЕСЫЛКА ─────────────────────────────────

async def forward_post(post: dict) -> int:
    """
    Пересылает полный пост (все сообщения медиагруппы) из хранилища в канал.
    storage_message_ids содержит ID всех сообщений группы — пересылаем каждое.
    """
    storage_ids = post.get("storage_message_ids", [post["storage_message_id"]])
    first_id = None
    for msg_id in storage_ids:
        forwarded = await bot.forward_message(
            chat_id=TARGET_CHANNEL_ID,
            from_chat_id=STORAGE_CHANNEL_ID,
            message_id=msg_id,
        )
        if first_id is None:
            first_id = forwarded.message_id
        if len(storage_ids) > 1:
            await asyncio.sleep(0.3)
    return first_id


# ── ЗАДАЧА ПУБЛИКАЦИИ ─────────────────────────

async def publish_task(chat_id: int, anime_id: str, interval: int):
    db = load_db()
    data = find_by_id(db, anime_id)

    if not data:
        await bot.send_message(
            chat_id, f"❌ ID <code>{anime_id}</code> не найден", parse_mode="HTML"
        )
        active_tasks.pop(anime_id, None)
        return

    anime_name  = data["name"]
    unpublished = [p for p in data["posts"] if not p["published"]]

    if not unpublished:
        await bot.send_message(
            chat_id, f"✅ Все серии <b>{anime_name}</b> уже опубликованы", parse_mode="HTML"
        )
        active_tasks.pop(anime_id, None)
        return

    label = "сразу" if interval <= 3 else format_interval(interval)
    await bot.send_message(
        chat_id,
        f"🚀 <b>Публикация начата!</b>\n\n"
        f"📺 {anime_name}\n"
        f"📝 Серий: {len(unpublished)}\n"
        f"⏱ Интервал: {label}\n"
        f"⌛ Примерно: {format_interval(interval * len(unpublished))}\n\n"
        f"/cancel — отменить",
        parse_mode="HTML",
    )

    success = 0
    failed  = 0

    for i, post in enumerate(unpublished):
        # Проверяем не отменена ли задача
        if anime_id not in active_tasks:
            await bot.send_message(chat_id, f"⛔ Отменено. Опубликовано: {success}")
            return

        try:
            published_id = await forward_post(post)

            db = load_db()
            mark_published(db, post["storage_message_id"], published_id)
            save_db(db)
            success += 1

            # Прогресс каждые 5 серий или последняя
            if success % 5 == 0 or i == len(unpublished) - 1:
                await bot.send_message(
                    chat_id,
                    f"✅ Серия {post['series_number'] or '?'} | {success}/{len(unpublished)}",
                )

            if i < len(unpublished) - 1:
                await asyncio.sleep(interval)

        except asyncio.CancelledError:
            await bot.send_message(chat_id, f"⛔ Отменено. Опубликовано: {success}")
            return
        except Exception as e:
            failed += 1
            await bot.send_message(
                chat_id, f"⚠️ Ошибка серии {post.get('series_number','?')}: {e}"
            )
            await asyncio.sleep(3)

    active_tasks.pop(anime_id, None)
    await bot.send_message(
        chat_id,
        f"🎉 <b>Готово!</b>\n📺 {anime_name}\n✅ {success} опубликовано | ❌ {failed} ошибок",
        parse_mode="HTML",
    )


# ── КОМАНДЫ ───────────────────────────────────

@dp.message_handler(commands=["start", "help"], state="*")
async def cmd_start(message: types.Message):
    if not is_admin(message):
        return
    await message.answer(
        "📦 <b>Бот публикатор</b>\n\n"
        "/list — все аниме с ID\n"
        "/search <i>текст</i> — поиск\n"
        "/preview <i>ID</i> — превью + кнопки публикации\n"
        "/post <i>ID</i> — переслать все серии сразу\n"
        "/schedule <i>ID</i> — переслать с интервалом\n"
        "/cancel — отменить\n"
        "/status — статистика",
        parse_mode="HTML",
    )


@dp.message_handler(commands=["status"], state="*")
async def cmd_status(message: types.Message):
    if not is_admin(message):
        return
    db     = load_db()
    index  = get_anime_index(db)
    total  = len(db["posts"])
    pub    = sum(1 for p in db["posts"] if p["published"])
    active_str = ""
    if active_tasks:
        active_str = "\n\n⚙️ Активные:\n"
        for aid in active_tasks:
            d = find_by_id(db, aid)
            active_str += f"  • {d['name'] if d else aid}\n"
    await message.answer(
        f"📊 <b>Статистика</b>\n\n"
        f"📺 Аниме: <b>{len(index)}</b>\n"
        f"📝 Постов: <b>{total}</b>\n"
        f"✅ Опубликовано: <b>{pub}</b>\n"
        f"⏳ Ожидают: <b>{total - pub}</b>"
        f"{active_str}",
        parse_mode="HTML",
    )


@dp.message_handler(commands=["list"], state="*")
async def cmd_list(message: types.Message):
    if not is_admin(message):
        return
    db = load_db()
    await send_long(message.chat.id, anime_lines(db))


@dp.message_handler(commands=["search"], state="*")
async def cmd_search(message: types.Message):
    if not is_admin(message):
        return
    query = message.get_args()
    if not query:
        await message.answer("Использование: /search <i>название</i>", parse_mode="HTML")
        return
    db    = load_db()
    found = find_by_query(db, query)
    if not found:
        await message.answer(f"❌ Не найдено: <b>{query}</b>", parse_mode="HTML")
        return
    lines = [f"🔍 <b>Результаты: {query}</b>\n"]
    for aid, data in found.items():
        pub   = sum(1 for p in data["posts"] if p["published"])
        total = len(data["posts"])
        nums  = sorted([p["series_number"] for p in data["posts"] if p["series_number"]])
        lines.append(
            f"🆔 <code>{aid}</code> | <b>{data['name']}</b>\n"
            f"    Серий: {total} | Опубл: {pub} | {', '.join(map(str, nums)) or '?'}\n"
        )
    await send_long(message.chat.id, lines)


@dp.message_handler(commands=["preview"], state="*")
async def cmd_preview(message: types.Message):
    if not is_admin(message):
        return
    anime_id = message.get_args().strip()
    if not anime_id:
        await message.answer("Использование: /preview <i>ID</i>", parse_mode="HTML")
        return
    db   = load_db()
    data = find_by_id(db, anime_id)
    if not data:
        await message.answer(
            f"❌ ID <code>{anime_id}</code> не найден. См. /list", parse_mode="HTML"
        )
        return

    unpublished = [p for p in data["posts"] if not p["published"]]
    pub_count   = len(data["posts"]) - len(unpublished)

    lines = [
        f"👁 <b>{data['name']}</b>\n",
        f"Всего: {len(data['posts'])} | Опубл: {pub_count} | Ожидают: {len(unpublished)}\n",
    ]
    for post in unpublished:
        lines.append(f"  ▶️ Серия {post['series_number'] or '?'}: {post['title']}")

    await send_long(message.chat.id, lines)

    if unpublished:
        await message.answer(
            "Выбери интервал между сериями:",
            reply_markup=interval_keyboard(anime_id),
        )


@dp.message_handler(commands=["post"], state="*")
async def cmd_post(message: types.Message):
    if not is_admin(message):
        return
    anime_id = message.get_args().strip()
    if not anime_id:
        await message.answer("Использование: /post <i>ID</i>", parse_mode="HTML")
        return
    if anime_id in active_tasks:
        await message.answer(f"⚠️ Уже запущено: <code>{anime_id}</code>", parse_mode="HTML")
        return
    task = asyncio.get_event_loop().create_task(
        publish_task(message.chat.id, anime_id, interval=3)
    )
    active_tasks[anime_id] = task


@dp.message_handler(commands=["schedule"], state="*")
async def cmd_schedule(message: types.Message):
    if not is_admin(message):
        return
    anime_id = message.get_args().strip()
    if not anime_id:
        await message.answer("Использование: /schedule <i>ID</i>", parse_mode="HTML")
        return
    db   = load_db()
    data = find_by_id(db, anime_id)
    if not data:
        await message.answer(f"❌ ID <code>{anime_id}</code> не найден", parse_mode="HTML")
        return
    await message.answer(
        f"Выбери интервал для <b>{data['name']}</b>:",
        parse_mode="HTML",
        reply_markup=interval_keyboard(anime_id),
    )


@dp.message_handler(commands=["cancel"], state="*")
async def cmd_cancel(message: types.Message, state: FSMContext):
    if not is_admin(message):
        return
    await state.finish()
    if not active_tasks:
        await message.answer("Нет активных публикаций")
        return
    if len(active_tasks) == 1:
        aid = list(active_tasks.keys())[0]
        active_tasks.pop(aid).cancel()
        await message.answer(f"⛔ Отменено: <code>{aid}</code>", parse_mode="HTML")
    else:
        db = load_db()
        kb = InlineKeyboardMarkup(row_width=1)
        for aid in active_tasks:
            d    = find_by_id(db, aid)
            name = d["name"][:35] if d else aid
            kb.add(InlineKeyboardButton(f"⛔ {name}", callback_data=f"cancel:{aid}"))
        kb.add(InlineKeyboardButton("⛔ Отменить ВСЕ", callback_data="cancel:ALL"))
        await message.answer("Что отменить?", reply_markup=kb)


# ── CALLBACKS ─────────────────────────────────

@dp.callback_query_handler(lambda c: c.data.startswith("pub:"), state="*")
async def callback_pub(callback: types.CallbackQuery, state: FSMContext):
    if not is_admin(callback):
        return
    _, anime_id, interval_str = callback.data.split(":")
    interval = int(interval_str)
    await callback.answer("Запускаю...")
    await callback.message.edit_reply_markup()
    await state.finish()
    if anime_id in active_tasks:
        await callback.message.answer("⚠️ Уже запущено")
        return
    task = asyncio.get_event_loop().create_task(
        publish_task(callback.message.chat.id, anime_id, interval)
    )
    active_tasks[anime_id] = task


@dp.callback_query_handler(lambda c: c.data.startswith("custom:"), state="*")
async def callback_custom(callback: types.CallbackQuery, state: FSMContext):
    if not is_admin(callback):
        return
    anime_id = callback.data.split(":", 1)[1]
    await callback.answer()
    await callback.message.edit_reply_markup()
    await state.update_data(anime_id=anime_id)
    await ScheduleState.waiting_interval.set()
    await callback.message.answer(
        f"⏱ Введи интервал для <code>{anime_id}</code>:\n\n"
        "<code>30</code> — 30 минут\n"
        "<code>90</code> — 90 минут\n"
        "<code>5</code> — 5 минут\n"
        "<code>1</code> — 1 минута\n\n"
        "Просто напиши число (минуты) или /cancel",
        parse_mode="HTML",
    )


@dp.message_handler(state=ScheduleState.waiting_interval)
async def handle_interval_input(message: types.Message, state: FSMContext):
    if not is_admin(message):
        return
    text = message.text.strip()
    if not text.isdigit():
        await message.answer("❌ Введи просто число минут, например <code>30</code>", parse_mode="HTML")
        return
    minutes  = int(text)
    interval = minutes * 60
    data     = await state.get_data()
    anime_id = data.get("anime_id")
    await state.finish()
    if anime_id in active_tasks:
        await message.answer("⚠️ Уже запущено")
        return
    await message.answer(
        f"✅ Интервал: <b>{format_interval(interval)}</b>. Запускаю!",
        parse_mode="HTML",
    )
    task = asyncio.get_event_loop().create_task(
        publish_task(message.chat.id, anime_id, interval)
    )
    active_tasks[anime_id] = task


@dp.callback_query_handler(lambda c: c.data.startswith("cancel:"), state="*")
async def callback_cancel(callback: types.CallbackQuery):
    if not is_admin(callback):
        return
    target = callback.data.split(":", 1)[1]
    await callback.answer()
    await callback.message.edit_reply_markup()
    if target == "ALL":
        for aid, task in list(active_tasks.items()):
            task.cancel()
            active_tasks.pop(aid, None)
        await callback.message.answer("⛔ Все публикации отменены")
    else:
        task = active_tasks.pop(target, None)
        if task:
            task.cancel()
        await callback.message.answer(
            f"⛔ Отменено: <code>{target}</code>", parse_mode="HTML"
        )


if __name__ == "__main__":
    print(f"Бот 2 запущен. БД: {DB_FILE}")
    executor.start_polling(dp, skip_updates=True)
