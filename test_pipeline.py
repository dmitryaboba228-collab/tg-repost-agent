"""Оффлайн-проверка логики: фильтры, лимиты, дедупликация, альбомы.

Ни Telegram, ни OpenAI не дёргаются, боевая база не трогается.
    python test_pipeline.py
"""
import asyncio
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

# Подставные настройки задаются жёстко, до импорта config: тест не должен зависеть
# от того, что сейчас написано в рабочем .env (load_dotenv не трогает то, что уже
# лежит в окружении).
os.environ.update(
    TG_SESSION="",  # сессия в памяти, файл .session не создаётся
    TG_API_ID="111",
    TG_API_HASH="test",
    SOURCE_CHANNELS="@src",
    TARGET_CHANNEL="@mine",
    OPENAI_API_KEY="sk-test",
    BOT_TOKEN="123:test",
    SKIP_PATTERNS="реклам|erid",
    DRY_RUN="1",
    QUIET_LOG="0",
    ATTRIBUTION="1",
    ATTRIBUTION_TEMPLATE="\\n\\nИсточник: {link}",
    MIN_TEXT_LEN="0",
    DEDUP="1",
    DEDUP_HOURS="5",
    DEDUP_THRESHOLD="0.86",
    POLL_LOOKBACK="90",
    POLL_MAX_POSTS="10",
    OWN_HASHTAG="#ClaudeDaily",
    KEEP_LINKS="1",
)

import logging
from datetime import datetime, timedelta, timezone

from telethon.tl.types import MessageMediaPhoto

import bot_api
import dedupe
import numbers_ru
import main
import pipeline
import poll
import run_web
import state
import web_source

logging.disable(logging.INFO)


class FakeChat:
    username = "source_chan"
    title = "Source"


class FakeMsg:
    def __init__(self, id, text="", media=None, grouped_id=None, minutes_ago=0):
        self.id, self.text, self.media, self.grouped_id = id, text, media, grouped_id
        self.chat_id = -1001111111111
        self.date = datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)

    async def get_chat(self):
        return FakeChat()


PHOTO = MessageMediaPhoto(photo=None)

calls: list = []


async def fake_rewrite(text, max_chars, retries=3):
    calls.append((text, max_chars))
    if "нечего писать" in text:
        return None
    return "ПЕРЕПИСАНО: " + text[: max_chars - 30]


pipeline.rewrite = fake_rewrite

# настоящие функции работы с базой — нужны отдельным тестом ниже
real_seen, real_mark = state.seen, state.mark
real_save_vector, real_forget_vector = state.save_vector, state.forget_vector
real_recent_vectors = state.recent_vectors

# state держим в памяти
_seen: set = set()
_marks: list = []
state.seen = lambda c, i: (c, i) in _seen
state.mark = lambda c, ids, st, tid=None: (
    _marks.append((ids, st)),
    [_seen.add((c, i)) for i in ids],
)
main.state = state

# отпечатки — тоже в памяти; вместо OpenAI берём мешок слов как «эмбеддинг»
_vectors: dict = {}
state.save_vector = lambda key, vec, preview, ts=None: _vectors.__setitem__(key, (preview, vec))
state.get_vector = lambda key: _vectors.get(key, (None, None))[1]
state.recent_vectors = lambda since: [(k, p, v) for k, (p, v) in _vectors.items()]
state.purge_vectors = lambda before: 0
dedupe.state = state

VOCAB = "нейросеть модель обучение курс python релиз кот погода бюджет"
def fake_embed_sync(text):
    """Грубый мешок слов: близкие по словам тексты дают близкие векторы."""
    words = text.lower().split()
    return [float(sum(1 for w in words if term in w)) for term in VOCAB.split()]

async def fake_embed(self, text):
    if not self._embeddings_ok:
        return None
    return fake_embed_sync(text)

dedupe.DuplicateGuard.embed = fake_embed
main.guard._embeddings_ok = True


async def fake_scan(self, client):
    return None

dedupe.DuplicateGuard.scan_target = fake_scan


async def run() -> None:
    await main.handle_post([FakeMsg(1, "Длинный интересный пост про нейросети. " * 5)])
    job = main.queue.get_nowait()
    assert job.text.startswith("ПЕРЕПИСАНО:")
    assert "Источник: https://t.me/source_chan/1" in job.text
    assert calls[-1][1] == 4096 - len("\n\nИсточник: https://t.me/source_chan/1") - len("\n\n#ClaudeDaily")
    assert job.text.rstrip().endswith("#ClaudeDaily"), job.text[-40:]
    print("1 текстовый пост: ok (лимит %d, свой хэштег на месте)" % calls[-1][1])

    await main.handle_post([FakeMsg(1, "тот же пост")])
    assert main.queue.empty(), "дубль просочился в очередь"
    print("2 дедупликация: ok")

    await main.handle_post([FakeMsg(10, "Пост с фотками", PHOTO, 55), FakeMsg(11, "", PHOTO, 55)])
    job = main.queue.get_nowait()
    assert len(main.collect_media(job.messages)) == 2
    assert calls[-1][1] == 1024 - len("\n\nИсточник: https://t.me/source_chan/10") - len("\n\n#ClaudeDaily")
    print("3 альбом: ok (2 медиа, лимит подписи %d)" % calls[-1][1])

    n = len(calls)
    await main.handle_post([FakeMsg(20, "Реклама. ООО Ромашка, erid: xxx")])
    assert main.queue.empty() and len(calls) == n, "реклама не отфильтрована"
    print("4 фильтр рекламы: ok (модель не вызывалась)")

    await main.handle_post([FakeMsg(30, "тут нечего писать вообще")])
    assert main.queue.empty() and _marks[-1][1] == "skipped"
    print("5 SKIP от модели: ok")

    n = len(calls)
    await main.handle_post([FakeMsg(40, "", PHOTO)])
    job = main.queue.get_nowait()
    assert len(calls) == n and job.text.startswith("Источник:")
    print("6 медиа без подписи: ok")

    pipeline.MIN_TEXT_LEN = 100
    await main.handle_post([FakeMsg(50, "коротко")])
    assert main.queue.empty()
    print("7 MIN_TEXT_LEN: ok")
    pipeline.MIN_TEXT_LEN = 0

    # --- защита от повторов ---
    _vectors.clear()
    # уже вышедший в моём канале пост
    _vectors["t900"] = ("вышел новый курс python обучение модель нейросеть",
                        fake_embed_sync("вышел новый курс python обучение модель нейросеть"))

    n = len(calls)
    await main.handle_post([FakeMsg(60, "Новый курс: обучение нейросеть, модель, python " * 3)])
    assert main.queue.empty(), "повтор просочился в очередь"
    assert _marks[-1][1] == "duplicate"
    assert len(calls) == n, "на повтор зря потратили рерайт"
    print("8 повтор своего поста: ok (рерайт не вызывался)")

    await main.handle_post([FakeMsg(61, "Сегодня отличная погода, бюджет кот " * 3)])
    assert not main.queue.empty(), "непохожий пост зря отбросили"
    main.queue.get_nowait()
    print("9 непохожий пост: ok")

    # взятый в работу пост запоминается — похожий из другого источника не пройдёт следом
    assert any(k.startswith("s") for k in _vectors), "исходник не запомнился"
    await main.handle_post([FakeMsg(62, "Погода сегодня, бюджет и кот " * 3)])
    assert main.queue.empty() and _marks[-1][1] == "duplicate"
    print("10 повтор из другого источника: ok")

    # без эмбеддингов — запасное сравнение по словам
    main.guard._embeddings_ok = False
    _vectors.clear()
    _vectors["t901"] = ("яндекс выкатил новую модель для перевода документов", [])
    await main.handle_post([FakeMsg(70, "Яндекс выкатил новую модель для перевода документов!")])
    assert main.queue.empty() and _marks[-1][1] == "duplicate"
    await main.handle_post([FakeMsg(71, "Совершенно другая новость про запуск ракеты в космос")])
    assert not main.queue.empty()
    main.queue.get_nowait()
    main.guard._embeddings_ok = True
    print("11 запасной путь без эмбеддингов: ok")

    # --- разовый прогон (GitHub Actions) ---
    class FakeClient:
        """Отдаёт сообщения от новых к старым, как настоящий iter_messages."""
        def __init__(self, msgs):
            self.msgs = msgs

        def iter_messages(self, source, limit=None):
            async def gen():
                for m in self.msgs:
                    yield m
            return gen()

    feed = [
        FakeMsg(105, "самый свежий", minutes_ago=1),
        FakeMsg(104, "часть альбома 2", PHOTO, 77, minutes_ago=5),
        FakeMsg(103, "часть альбома 1", PHOTO, 77, minutes_ago=5),
        FakeMsg(102, "ещё в окне", minutes_ago=80),
        FakeMsg(101, "старый, за окном", minutes_ago=200),
        FakeMsg(100, "совсем старый", minutes_ago=300),
    ]
    groups = await poll.collect(FakeClient(feed), "@src")
    ids = [[m.id for m in g] for g in groups]
    assert ids == [[102], [103, 104], [105]], ids
    print("12 сбор постов за окно: ok (старые отсечены, порядок от старых к новым)")

    # --- чтение канала через веб-версию (основной способ, без api_id) ---
    html = """
    <div class="tgme_widget_message_wrap"><div class="tgme_widget_message"
         data-post="testchan/1234">
      <div class="tgme_widget_message_text js-message_text">Первая строка<br/>вторая
        строка <a href="https://example.com/article">статья</a>
        <a href="?q=%23tag">#tag</a></div>
      <a class="tgme_widget_message_photo_wrap"
         style="background-image:url('https://cdn.telegram.org/photo1.jpg')"></a>
      <a class="tgme_widget_message_photo_wrap"
         style="background-image:url('https://cdn.telegram.org/photo2.jpg')"></a>
      <video class="tgme_widget_message_video"
             src="https://cdn.telegram.org/video1.mp4"></video>
      <time datetime="2026-08-13T10:00:00+00:00">10:00</time>
    </div></div>
    <div class="tgme_widget_message" data-post="testchan/1230">
      <div class="tgme_widget_message_text">Ранний пост</div>
      <time datetime="2026-08-13T09:00:00+00:00">09:00</time>
    </div>"""
    posts = web_source.parse(html, "testchan")
    assert [p.id for p in posts] == [1230, 1234], "порядок должен быть от старых к новым"
    p = posts[1]
    assert "Первая строка\nвторая" in p.text, repr(p.text)
    assert "[статья](https://example.com/article)" in p.text, repr(p.text)
    assert "#tag" in p.text and "?q=" not in p.text, "хэштег не должен стать ссылкой"
    assert p.photos == ["https://cdn.telegram.org/photo1.jpg",
                        "https://cdn.telegram.org/photo2.jpg"]
    assert p.videos == ["https://cdn.telegram.org/video1.mp4"]
    assert p.link == "https://t.me/testchan/1234"
    print("13 разбор веб-версии канала: ok (текст, ссылки, 2 фото, видео)")

    assert web_source.clean_channel("https://t.me/s/durov") == "durov"
    assert web_source.clean_channel("@durov") == "durov"
    assert web_source.clean_channel("t.me/durov/123") == "durov"
    print("14 разбор имени канала: ok")

    # ключ источника обязан быть одинаковым между запусками процесса и совпадать
    # для разных форм записи одного канала
    import zlib
    assert run_web.source_key("@durov") == run_web.source_key("t.me/durov")
    assert run_web.source_key("@Durov") == zlib.crc32(b"durov")
    print("15 устойчивый ключ источника: ok")

    long_text = ("Абзац номер один. " * 40 + "\n\n") * 8
    chunks = bot_api._split(long_text, 4096)
    assert all(len(c) <= 4096 for c in chunks), "кусок длиннее лимита"
    assert len(chunks) > 1, "длинный текст не разбился"
    squash = lambda s: "".join(s.split())
    assert squash("".join(chunks)) == squash(long_text), "при разбиении потерялся текст"
    print("16 разбиение длинного текста: ok (%d части)" % len(chunks))

    # --- закрытый канал: свои посты берём у бота, а не из веб-версии ---
    import time as _time

    now = _time.time()
    fake_updates = [
        {"channel_post": {"message_id": 5, "date": now - 600,
                          "chat": {"id": -1001234567890, "type": "channel"},
                          "text": "пост, опубликованный руками"}},
        {"channel_post": {"message_id": 6, "date": now - 999999,
                          "chat": {"id": -1001234567890, "type": "channel"},
                          "text": "слишком старый"}},
        {"channel_post": {"message_id": 7, "date": now - 300,
                          "chat": {"id": -1009999999999, "type": "channel"},
                          "text": "чужой канал"}},
        {"message": {"message_id": 8, "date": now, "chat": {"id": 111, "type": "private"},
                     "text": "личка боту"}},
    ]

    async def fake_call(method, timeout=60.0, **params):
        assert method == "getUpdates"
        return fake_updates

    real_call, real_chat_id = bot_api.call, bot_api.chat_id
    bot_api.call = fake_call
    bot_api.chat_id = lambda: -1001234567890
    got = await bot_api.own_recent_posts(now - 3600)
    bot_api.call, bot_api.chat_id = real_call, real_chat_id

    assert [p[0] for p in got] == [5], got
    print("17 закрытый канал: ok (свой свежий пост найден, чужое и старое отброшено)")

    # --- чистка разметки и чужой подписи ---
    md = bot_api.normalize_markdown(
        "**Жирный заголовок**\n\nтекст __курсивом__\n## Подзаголовок\n\n#ClaudeDaily"
    )
    assert "**" not in md and "__" not in md, md
    assert md.startswith("*Жирный заголовок*"), md
    assert "*Подзаголовок*" in md, md
    # хэштег — не заголовок, решётка у него без пробела и должна остаться
    assert md.rstrip().endswith("#ClaudeDaily"), md
    print("18 разметка под Telegram: ok (двойные звёздочки и решётки убраны)")

    cleaned = pipeline.strip_source_tags(
        "Текст поста.\n\n#ClaudeNews #нейросети", "claudenews"
    )
    assert "#ClaudeNews" not in cleaned and "#нейросети" in cleaned, cleaned
    print("19 хэштег источника: ok (чужой убран, свой остался)")

    assert pipeline.add_own_hashtag("Пост").endswith("\n\n#ClaudeDaily")
    once = pipeline.add_own_hashtag("Пост\n\n#claudedaily")
    assert once.count("laudeDaily") + once.count("laudedaily") == 1, once
    print("20 свой хэштег: ok (добавлен и не задвоился)")

    with_photo = web_source.WebPost("c", 1, "т", datetime.now(timezone.utc), ["u1"], [])
    no_media = web_source.WebPost("c", 2, "т", datetime.now(timezone.utc), [], [])
    run_web.SPLIT_LONG_POSTS = False
    assert not run_web.long_text_allowed(with_photo), "без разделения лимит должен быть 1024"
    run_web.SPLIT_LONG_POSTS = True
    assert run_web.long_text_allowed(with_photo), "с разделением можно писать длиннее"
    assert not run_web.long_text_allowed(no_media), "без медиа делить нечего"
    run_web.SPLIT_LONG_POSTS = False
    print("21 длинные посты: ok (лимит зависит от режима разделения)")

    src = "до 150 организаций в 15 странах, 1 461 аргумент и 14 000 ограничений"
    allowed = numbers_ru.numbers_in(src)
    assert allowed == {150, 15, 1461, 14000}, allowed
    got = numbers_ru.to_digits(
        "до ста пятидесяти организаций в пятнадцати странах, "
        "тысяча четыреста шестьдесят один аргумент и четырнадцать тысяч ограничений",
        allowed,
    )
    assert "150 организаций" in got and "15 странах" in got, got
    assert "1461 аргумент" in got and "14000 ограничений" in got, got
    # идиомы и числа, которых не было в оригинале, трогать нельзя
    keep = "один из способов, в двух словах, потолок в девяносто один балл"
    assert numbers_ru.to_digits(keep, allowed) == keep
    print("22 числа прописью: ok (возвращены в цифры, идиомы не тронуты)")

    linked = """*Заголовок*

Текст новости и [разбор в блоге](https://alignment.anthropic.com/x/) внутри.
Источник: [alignment.anthropic.com](https://alignment.anthropic.com/x/)

Подробнее: https://example.com/page"""
    clean = pipeline.strip_links(linked)
    assert "http" not in clean and "](" not in clean, clean
    assert "Источник" not in clean and "Подробнее" not in clean, clean
    assert "разбор в блоге" in clean, "подпись ссылки должна остаться текстом"
    assert clean.startswith("*Заголовок*"), clean
    print("23 ссылки: ok (адреса убраны, текст сохранён)")

    # при сбое эмбеддингов запись всё равно должна сохраниться — иначе сравнивать не с чем
    _vectors.clear()
    main.guard._embeddings_ok = False
    main.guard.remember("s1:1", None, "Anthropic выпустила новую модель Claude Opus 5")
    assert _vectors, "без вектора запись потерялась — защита останется без данных"
    dup = await main.guard.check("Anthropic выпустила новую модель Claude Opus 5")
    assert dup.is_duplicate, f"повтор не пойман по словам: {dup.score}"
    main.guard._embeddings_ok = True
    print("24 защита при сбое эмбеддингов: ok (повтор ловится по словам)")

    # упавшая публикация должна повториться в следующий прогон, а не пропасть.
    # здесь нужна настоящая база, а не заглушка выше — берём её в памяти
    state.DB_PATH = ":memory:"
    state._conn = None
    real_mark(-1, [77], "error")
    assert not real_seen(-1, 77), "пост с ошибкой считается обработанным и теряется"
    real_mark(-1, [78], "published", 5)
    assert real_seen(-1, 78), "опубликованный должен считаться обработанным"
    real_mark(-1, [79], "duplicate")
    assert real_seen(-1, 79), "повтор не надо обрабатывать заново"
    real_save_vector("s-1:77", [0.1, 0.2], "текст сбойного поста")
    assert [r for r in real_recent_vectors(0) if r[0] == "s-1:77"], "отпечаток не сохранился"
    real_forget_vector("s-1:77")
    assert not [r for r in real_recent_vectors(0) if r[0] == "s-1:77"], \
        "отпечаток сбойного поста остался — повтор отсечётся как дубль"
    print("25 повтор после сбоя публикации: ok (запись и отпечаток сняты)")

    print("\nвсе проверки пройдены")


if __name__ == "__main__":
    asyncio.run(run())
