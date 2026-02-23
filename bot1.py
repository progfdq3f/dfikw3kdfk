"""
БОТ 1 — СБОРЩИК v4
- Сохраняет file_id каждого медиафайла в посте
- Бот 2 использует эти file_id чтобы пересобрать пост как медиагруппу
"""

from aiogram import Bot, Dispatcher, types
from aiogram.utils import executor
from aiogram.utils.exceptions import RetryAfter
from groq import Groq
import asyncio
import random
import json
import os
import re
import hashlib
from datetime import datetime

API_TOKEN = "8313973073:AAJ4nSpU7LtDU"
SOURCE_CHANNEL_ID = -10036640   # канал откуда берёшь посты
STORAGE_CHANNEL_ID = -100309  # приватный канал-хранилище

GROQ_API_KEY = "org_traруцуа"
LINK_URL = "https://t.me/YOUR_CHANNEL"
LINK_TEXT = "kek"

DB_FILE = "posts_db.json"
HTML_FILE = "posts_report.html"
DELAY_BETWEEN_SENDS = 5

bot = Bot(token=API_TOKEN)
dp = Dispatcher(bot)
groq_client = Groq(api_key=GROQ_API_KEY)

media_groups: dict = {}
media_group_tasks: dict = {}
send_queue: asyncio.Queue = asyncio.Queue()


# ── ОЧЕРЕДЬ ──────────────────────────────────

async def queue_worker():
    while True:
        func, args, kwargs, future = await send_queue.get()
        try:
            result = await safe_send(func, *args, **kwargs)
            future.set_result(result)
        except Exception as e:
            future.set_exception(e)
        finally:
            send_queue.task_done()
            await asyncio.sleep(DELAY_BETWEEN_SENDS)


async def safe_send(func, *args, **kwargs):
    for attempt in range(6):
        try:
            return await func(*args, **kwargs)
        except RetryAfter as e:
            wait = e.timeout + 2
            print(f"[FloodControl] Ждём {wait}с (попытка {attempt+1}/6)...")
            await asyncio.sleep(wait)
        except Exception as e:
            print(f"[SendError] {e}")
            raise
    raise Exception("Превышено число попыток")


async def enqueue(func, *args, **kwargs):
    loop = asyncio.get_event_loop()
    future = loop.create_future()
    await send_queue.put((func, args, kwargs, future))
    return await future


# ── БАЗА ДАННЫХ ───────────────────────────────

def load_db() -> dict:
    if os.path.exists(DB_FILE):
        with open(DB_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {"posts": []}


def save_db(db: dict):
    with open(DB_FILE, "w", encoding="utf-8") as f:
        json.dump(db, f, ensure_ascii=False, indent=2)
    generate_html(db)


def get_or_create_anime_id(db: dict, anime_name: str) -> str:
    for post in db["posts"]:
        if post.get("anime_name") == anime_name and post.get("anime_id"):
            return post["anime_id"]
    raw = re.sub(r'[^a-zа-я0-9]', '', anime_name.lower().strip())[:4]
    hash_part = hashlib.md5(anime_name.encode()).hexdigest()[:4]
    return f"{raw}{hash_part}"


def extract_series_number(title: str) -> int:
    for pattern in [r'(\d+)\s*серия', r'episode\s*(\d+)', r'ep\.?\s*(\d+)', r'-\s*(\d+)\s*$', r'\s(\d+)\s*\(']:
        match = re.search(pattern, title, re.IGNORECASE)
        if match:
            return int(match.group(1))
    return 0


def extract_anime_name(title: str) -> str:
    clean = re.sub(r'\s*[-—]\s*\d+\s*серия.*', '', title, flags=re.IGNORECASE)
    clean = re.sub(r'\s*/\s*.+', '', clean)
    return clean.strip()


def save_post(title: str, series_num: int, anime_name: str,
              storage_message_ids: list, media_items: list, caption: str):
    """
    media_items: список словарей {type, file_id, has_spoiler}
    caption: готовый HTML caption с эмодзи и ссылкой
    """
    db = load_db()
    primary_id = storage_message_ids[0]
    for post in db["posts"]:
        if post["storage_message_id"] == primary_id:
            return
    anime_id = get_or_create_anime_id(db, anime_name)
    entry = {
        "id": len(db["posts"]) + 1,
        "title": title,
        "anime_name": anime_name,
        "anime_id": anime_id,
        "series_number": series_num,
        "storage_message_id": primary_id,
        "storage_message_ids": storage_message_ids,
        "storage_channel_id": STORAGE_CHANNEL_ID,
        "caption": caption,        # сохраняем готовый caption
        "media_items": media_items, # [{type, file_id, has_spoiler}, ...]
        "added_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "published": False,
        "published_message_id": None,
    }
    db["posts"].append(entry)
    save_db(db)
    return entry


def generate_html(db: dict):
    anime_groups: dict = {}
    for post in db["posts"]:
        name = post["anime_name"]
        if name not in anime_groups:
            anime_groups[name] = []
        anime_groups[name].append(post)
    for name in anime_groups:
        anime_groups[name].sort(key=lambda x: x["series_number"])

    rows = ""
    for anime_name, posts in sorted(anime_groups.items()):
        for post in posts:
            status = "✅ Опубликован" if post["published"] else "⏳ Ожидает"
            color = "#27ae60" if post["published"] else "#e67e22"
            pub_id = post.get("published_message_id") or "-"
            aid = post.get("anime_id", "-")
            media_count = len(post.get("media_items", []))
            rows += f"""
            <tr>
                <td>{post['id']}</td>
                <td><code>{aid}</code></td>
                <td>{anime_name}</td>
                <td>{post['series_number'] or '?'}</td>
                <td>{post['title']}</td>
                <td><a href="https://t.me/c/{str(STORAGE_CHANNEL_ID)[4:]}/{post['storage_message_id']}" target="_blank">#{post['storage_message_id']}</a> ({media_count} медиа)</td>
                <td style="color:{color}">{status}</td>
                <td>{pub_id}</td>
                <td>{post['added_at']}</td>
            </tr>"""

    html = f"""<!DOCTYPE html>
<html lang="ru">
<head>
    <meta charset="UTF-8">
    <title>База постов</title>
    <style>
        * {{ margin:0;padding:0;box-sizing:border-box; }}
        body {{ font-family:Arial,sans-serif;background:#1a1a2e;color:#eee;padding:20px; }}
        h1 {{ color:#e94560;margin-bottom:10px; }}
        .stats {{ display:flex;gap:15px;margin-bottom:20px;flex-wrap:wrap; }}
        .stat {{ background:#16213e;padding:12px 20px;border-radius:8px;text-align:center; }}
        .stat span {{ display:block;font-size:26px;font-weight:bold;color:#e94560; }}
        input {{ padding:10px;width:350px;border-radius:6px;border:1px solid #444;
                 background:#16213e;color:#eee;font-size:14px;margin-bottom:15px; }}
        table {{ width:100%;border-collapse:collapse;background:#16213e;border-radius:10px;overflow:hidden; }}
        th {{ background:#e94560;padding:10px 8px;text-align:left;font-size:12px; }}
        td {{ padding:9px 8px;border-bottom:1px solid #2a2a4a;font-size:12px; }}
        tr:hover {{ background:#0f3460; }}
        a {{ color:#4ecdc4;text-decoration:none; }}
        code {{ background:#2a2a4a;padding:2px 5px;border-radius:3px;font-size:11px; }}
        .updated {{ color:#888;font-size:12px;margin-bottom:15px; }}
    </style>
</head>
<body>
    <h1>📺 База постов</h1>
    <p class="updated">Обновлено: {datetime.now().strftime("%Y-%m-%d %H:%M:%S")} | Постов: {len(db['posts'])} | Аниме: {len(anime_groups)}</p>
    <div class="stats">
        <div class="stat"><span>{len(db['posts'])}</span>Всего</div>
        <div class="stat"><span>{len(anime_groups)}</span>Аниме</div>
        <div class="stat"><span>{sum(1 for p in db['posts'] if p['published'])}</span>Опубликовано</div>
        <div class="stat"><span>{sum(1 for p in db['posts'] if not p['published'])}</span>Ожидают</div>
    </div>
    <input type="text" placeholder="🔍 Поиск..." onkeyup="
        const q=this.value.toLowerCase();
        document.querySelectorAll('tbody tr').forEach(r=>{{
            r.style.display=r.textContent.toLowerCase().includes(q)?'':'none';
        }})">
    <table>
        <thead><tr>
            <th>#</th><th>Anime ID</th><th>Аниме</th><th>Серия</th>
            <th>Название</th><th>Хранилище</th><th>Статус</th>
            <th>ID канала</th><th>Добавлен</th>
        </tr></thead>
        <tbody>{rows}</tbody>
    </table>
</body>
</html>"""
    with open(HTML_FILE, "w", encoding="utf-8") as f:
        f.write(html)


# ── AI ────────────────────────────────────────

async def clean_caption_ai(text: str) -> str:
    if not text or not text.strip():
        return ""
    try:
        loop = asyncio.get_event_loop()
        def call_groq():
            r = groq_client.chat.completions.create(
                model="llama3-8b-8192",
                messages=[
                    {"role": "system", "content": (
                        "Верни ТОЛЬКО название контента. "
                        "ОСТАВИТЬ: название на русском, оригинальное, номер серии, тип (субтитры/озвучка). "
                        "УБРАТЬ: ссылки, хештеги, стрелки ➡️ и всё после них, реклама. "
                        "Без кавычек. Без пояснений. Без эмодзи."
                    )},
                    {"role": "user", "content": text}
                ],
                max_tokens=150, temperature=0.1,
            )
            return r.choices[0].message.content.strip()
        return await loop.run_in_executor(None, call_groq)
    except Exception:
        lines = text.split("\n")
        return "\n".join(l.strip() for l in lines if not any(x in l for x in ["➡️","http","t.me","@","#"])).strip()


async def get_emojis_ai(title: str) -> tuple:
    try:
        loop = asyncio.get_event_loop()
        def call_groq():
            seed = random.randint(1, 9999)
            r = groq_client.chat.completions.create(
                model="llama3-8b-8192",
                messages=[
                    {"role": "system", "content": (
                        f"(seed:{seed}) Подбирай УНИКАЛЬНЫЕ эмодзи для аниме/видео по жанру. "
                        "Романтика:💕❤️😍🥰💋. Экшен:⚔️🔥💥👊🗡️. Ужасы:👻💀🩸😱. "
                        "Комедия:😂🤣😜🎭. Фэнтези:🧙‍♂️🐉✨🌟🔮. Спорт:⚽🏆💪. "
                        "Верни РОВНО 2 разных эмодзи через пробел. Только эмодзи."
                    )},
                    {"role": "user", "content": f"Эмодзи для: {title}"}
                ],
                max_tokens=10, temperature=1.5,
            )
            parts = r.choices[0].message.content.strip().split()
            return (parts[0], parts[1]) if len(parts) >= 2 else ("🎬", "✨")
        return await loop.run_in_executor(None, call_groq)
    except Exception:
        fb = ["🔥","⚔️","💕","😍","👊","✨","🌟","💥","🎬","🐉","👻","😂","🔮","💋","🏆"]
        return random.choice(fb), random.choice(fb)


async def prepare_caption(raw_text: str) -> tuple:
    """Возвращает (html_caption, clean_title)"""
    title = await clean_caption_ai(raw_text)
    if not title:
        return "", ""
    e1, e2 = await get_emojis_ai(title)
    link = f'<a href="{LINK_URL}">{LINK_TEXT}</a>'
    caption = f"{e1} {title} {e2}\n\n{link}"
    return caption, title


def sort_media_messages(messages: list) -> list:
    photos = [m for m in messages if m.photo or m.animation]
    videos = [m for m in messages if m.video]
    random.shuffle(photos)
    def vkey(m):
        nums = re.findall(r'\d+', m.video.file_name or "")
        return int(nums[0]) if nums else 0
    videos.sort(key=vkey)
    return photos + videos


def extract_media_items(sorted_messages: list, caption: str) -> list:
    """
    Извлекает file_id из сообщений и формирует список media_items.
    Caption ставится только на первый элемент.
    """
    items = []
    for i, msg in enumerate(sorted_messages):
        cap = caption if i == 0 else None
        if msg.photo:
            items.append({
                "type": "photo",
                "file_id": msg.photo[-1].file_id,
                "has_spoiler": True,
                "caption": cap,
            })
        elif msg.video:
            items.append({
                "type": "video",
                "file_id": msg.video.file_id,
                "has_spoiler": True,
                "caption": cap,
            })
        elif msg.animation:
            items.append({
                "type": "animation",
                "file_id": msg.animation.file_id,
                "has_spoiler": True,
                "caption": cap,
            })
        elif msg.document:
            items.append({
                "type": "document",
                "file_id": msg.document.file_id,
                "has_spoiler": False,
                "caption": cap,
            })
    return items


# ── ОБРАБОТЧИКИ ───────────────────────────────

async def process_media_group(media_group_id: str):
    await asyncio.sleep(2)
    messages = media_groups.pop(media_group_id, [])
    media_group_tasks.pop(media_group_id, None)
    if not messages:
        return

    raw_caption = next((m.caption for m in messages if m.caption), "")
    caption, title = await prepare_caption(raw_caption)
    sorted_messages = sort_media_messages(messages)
    media_items = extract_media_items(sorted_messages, caption)

    # Собираем InputMedia для отправки
    input_media = []
    for item in media_items:
        if item["type"] == "photo":
            input_media.append(types.InputMediaPhoto(
                media=item["file_id"], has_spoiler=True,
                caption=item["caption"], parse_mode="HTML" if item["caption"] else None))
        elif item["type"] == "video":
            input_media.append(types.InputMediaVideo(
                media=item["file_id"], has_spoiler=True,
                caption=item["caption"], parse_mode="HTML" if item["caption"] else None))
        elif item["type"] == "animation":
            input_media.append(types.InputMediaAnimation(
                media=item["file_id"], has_spoiler=True,
                caption=item["caption"], parse_mode="HTML" if item["caption"] else None))
        elif item["type"] == "document":
            input_media.append(types.InputMediaDocument(
                media=item["file_id"],
                caption=item["caption"], parse_mode="HTML" if item["caption"] else None))

    if input_media:
        sent_list = await enqueue(bot.send_media_group, STORAGE_CHANNEL_ID, input_media)
        storage_ids = [m.message_id for m in sent_list]
        if title:
            save_post(title, extract_series_number(title), extract_anime_name(title),
                      storage_ids, media_items, caption)
            print(f"[OK] {title} | {len(media_items)} медиа | ids={storage_ids}")


@dp.channel_post_handler(content_types=[
    types.ContentType.PHOTO, types.ContentType.VIDEO,
    types.ContentType.DOCUMENT, types.ContentType.ANIMATION, types.ContentType.TEXT,
])
async def handle_channel_post(message: types.Message):
    if message.chat.id != SOURCE_CHANNEL_ID:
        return

    raw_caption = message.caption or message.text or ""
    caption, title = await prepare_caption(raw_caption)

    if message.media_group_id:
        gid = message.media_group_id
        if gid not in media_groups:
            media_groups[gid] = []
        media_groups[gid].append(message)
        if gid in media_group_tasks:
            media_group_tasks[gid].cancel()
        media_group_tasks[gid] = asyncio.get_event_loop().create_task(process_media_group(gid))
        return

    # Одиночное сообщение — определяем file_id и тип
    sent = None
    media_items = []

    if message.content_type == types.ContentType.TEXT:
        sent = await enqueue(bot.send_message, STORAGE_CHANNEL_ID, caption, parse_mode="HTML")
    elif message.photo:
        sent = await enqueue(bot.send_photo, STORAGE_CHANNEL_ID,
                              photo=message.photo[-1].file_id,
                              caption=caption, has_spoiler=True, parse_mode="HTML")
        media_items = [{"type": "photo", "file_id": message.photo[-1].file_id,
                        "has_spoiler": True, "caption": caption}]
    elif message.video:
        sent = await enqueue(bot.send_video, STORAGE_CHANNEL_ID,
                              video=message.video.file_id,
                              caption=caption, has_spoiler=True, parse_mode="HTML")
        media_items = [{"type": "video", "file_id": message.video.file_id,
                        "has_spoiler": True, "caption": caption}]
    elif message.animation:
        sent = await enqueue(bot.send_animation, STORAGE_CHANNEL_ID,
                              animation=message.animation.file_id,
                              caption=caption, has_spoiler=True, parse_mode="HTML")
        media_items = [{"type": "animation", "file_id": message.animation.file_id,
                        "has_spoiler": True, "caption": caption}]
    elif message.document:
        sent = await enqueue(bot.send_document, STORAGE_CHANNEL_ID,
                              document=message.document.file_id,
                              caption=caption, parse_mode="HTML")
        media_items = [{"type": "document", "file_id": message.document.file_id,
                        "has_spoiler": False, "caption": caption}]

    if sent and title:
        save_post(title, extract_series_number(title), extract_anime_name(title),
                  [sent.message_id], media_items, caption)
        print(f"[OK] {title} | id={sent.message_id}")


async def on_startup(dp):
    asyncio.get_event_loop().create_task(queue_worker())
    print(f"[START] Бот 1 | Задержка: {DELAY_BETWEEN_SENDS}с")


if __name__ == "__main__":
    executor.start_polling(dp, skip_updates=True, on_startup=on_startup)
