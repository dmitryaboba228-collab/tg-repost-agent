"""Чтение публичного канала через его веб-версию — t.me/s/<имя>.

Никаких api_id и личного аккаунта: страница отдаёт последние посты обычным HTML.
Работает только с публичными каналами, у которых включено превью в вебе.

Из превью достаются текст, дата и ссылки на фото и видео. Документы, аудио, опросы
и кружки в веб-версии не отдаются — такие посты приедут только текстом.
"""
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone

import httpx
from bs4 import BeautifulSoup, NavigableString, Tag

log = logging.getLogger("web")

BASE = "https://t.me/s/{channel}"
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/125.0 Safari/537.36"
    ),
    "Accept-Language": "ru,en;q=0.9",
}


@dataclass
class WebPost:
    channel: str
    id: int
    text: str
    date: datetime
    photos: list[str] = field(default_factory=list)
    videos: list[str] = field(default_factory=list)

    @property
    def key(self) -> str:
        return f"{self.channel}/{self.id}"

    @property
    def link(self) -> str:
        return f"https://t.me/{self.channel}/{self.id}"

    @property
    def media(self) -> list[str]:
        return self.photos + self.videos


def clean_channel(name: str) -> str:
    """@name, t.me/name, https://t.me/s/name -> name"""
    name = str(name).strip()
    name = re.sub(r"^(https?://)?(www\.)?(t\.me|telegram\.me)/", "", name, flags=re.I)
    name = name.removeprefix("s/").removeprefix("@")
    return name.split("/")[0].split("?")[0]


def _text_of(node: Tag) -> str:
    """Текст поста с сохранением переносов строк и ссылок в виде markdown."""
    parts: list[str] = []

    def walk(el) -> None:
        if isinstance(el, NavigableString):
            parts.append(str(el))
            return
        if not isinstance(el, Tag):
            return
        if el.name == "br":
            parts.append("\n")
            return
        if el.name == "a":
            href = el.get("href", "")
            label = el.get_text()
            # ссылки-упоминания и хэштеги оставляем текстом, содержательные — ссылкой
            if href.startswith("http") and href.rstrip("/") != label.rstrip("/"):
                parts.append(f"[{label}]({href})")
            else:
                parts.append(label)
            return
        for child in el.children:
            walk(child)

    walk(node)
    text = "".join(parts)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _bg_url(style: str) -> str | None:
    m = re.search(r"url\(['\"]?(.*?)['\"]?\)", style or "")
    return m.group(1) if m else None


def parse(html: str, channel: str) -> list[WebPost]:
    soup = BeautifulSoup(html, "html.parser")
    posts: list[WebPost] = []

    for node in soup.select(".tgme_widget_message"):
        data_post = node.get("data-post", "")
        if "/" not in data_post:
            continue
        try:
            post_id = int(data_post.split("/")[-1])
        except ValueError:
            continue

        time_tag = node.select_one("time[datetime]")
        if time_tag is None:
            continue
        date = datetime.fromisoformat(time_tag["datetime"]).astimezone(timezone.utc)

        text_node = node.select_one(".tgme_widget_message_text")
        text = _text_of(text_node) if text_node else ""

        photos = []
        for photo in node.select(".tgme_widget_message_photo_wrap"):
            url = _bg_url(photo.get("style", ""))
            if url:
                photos.append(url)

        videos = []
        for video in node.select("video.tgme_widget_message_video"):
            src = video.get("src")
            if src:
                videos.append(src)

        posts.append(WebPost(channel, post_id, text, date, photos, videos))

    posts.sort(key=lambda p: p.id)
    return posts


async def fetch(channel: str, timeout: float = 30.0) -> list[WebPost]:
    """Последние посты канала, от старых к новым."""
    channel = clean_channel(channel)
    url = BASE.format(channel=channel)

    async with httpx.AsyncClient(headers=HEADERS, timeout=timeout, follow_redirects=True) as http:
        resp = await http.get(url)

    if resp.status_code == 404:
        raise RuntimeError(
            f"Канал {channel} не найден. Проверь имя: оно должно открываться "
            f"по ссылке {url} в браузере без входа в аккаунт."
        )
    resp.raise_for_status()

    posts = parse(resp.text, channel)
    if not posts and "tgme_widget_message" not in resp.text:
        raise RuntimeError(
            f"У канала {channel} нет веб-превью: он закрытый или превью отключено "
            "владельцем. Через веб-версию такой канал читать не получится."
        )
    return posts
