"""News source definitions, SSRF validation, safe XML/JSON/HTML parsers, and async fetcher."""

from __future__ import annotations

import asyncio
import html
import ipaddress
import logging
import os
import re
import socket
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx

from src.core.tls import create_ssl_context

logger = logging.getLogger(__name__)

VALID_SOURCE_TYPES: frozenset[str] = frozenset(
    {"moex_iss", "cbr_rss", "edisclosure_rss", "rss", "telegram_web"}
)

_MSK_TZ = timezone(timedelta(hours=3))
_CHANNEL_SLUG_RE = re.compile(r"^[A-Za-z0-9_]{3,64}$")
_WHITESPACE_RE = re.compile(r"\s+")
_DOCTYPE_RE = re.compile(r"<!DOCTYPE[^>\[]*(?:\[[^\]]*\])?\s*>", re.IGNORECASE | re.DOTALL)
_ENTITY_DECL_RE = re.compile(r"<!ENTITY[^>]*>", re.IGNORECASE | re.DOTALL)
_MAX_REDIRECTS = 3
_MAX_RESPONSE_BYTES = 5 * 1024 * 1024  # 5 MiB safety cap


@dataclass(frozen=True, slots=True)
class BuiltinSourceSpec:
    """Immutable specification of a built-in Russian official news feed."""

    id: str
    name: str
    source_type: str
    url: str


BUILTIN_SOURCES: tuple[BuiltinSourceSpec, ...] = (
    BuiltinSourceSpec(
        id="moex-iss-news",
        name="MOEX ISS — Новости",
        source_type="moex_iss",
        url="https://iss.moex.com/iss/sitenews.json",
    ),
    BuiltinSourceSpec(
        id="cbr-rss-press",
        name="ЦБ РФ — Пресс-релизы",
        source_type="cbr_rss",
        url="https://www.cbr.ru/rss/RssPress",
    ),
    BuiltinSourceSpec(
        id="edisclosure-rss",
        name="ЦРКИ e-disclosure.ru",
        source_type="edisclosure_rss",
        url="https://www.e-disclosure.ru/rss",
    ),
)


@dataclass(frozen=True, slots=True)
class RawNewsItem:
    """Normalized raw news entry returned by a source parser."""

    title: str
    summary: str
    url: str
    source_name: str
    ts_published_utc: datetime


def _is_blocked_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    candidates: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = [ip_obj]
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        candidates.append(ip_obj.ipv4_mapped)
    for ip in candidates:
        if (
            not ip.is_global
            or ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_reserved
            or ip.is_unspecified
        ):
            return True
    return False


def _check_host_safe(host: str, port: int, *, resolve_dns: bool) -> None:
    lowered = host.strip().lower().rstrip(".")
    if not lowered:
        raise ValueError("URL host is empty.")
    if lowered == "localhost" or lowered.endswith(".localhost"):
        raise ValueError(f"Blocked local host: {host}")

    # Literal IP check (strip IPv6 brackets if present).
    ip_candidate = lowered[1:-1] if lowered.startswith("[") and lowered.endswith("]") else lowered
    try:
        parsed_ip = ipaddress.ip_address(ip_candidate)
    except ValueError:
        parsed_ip = None

    if parsed_ip is not None:
        if _is_blocked_ip(parsed_ip):
            raise ValueError(f"Blocked non-public IP address: {host}")
        return

    if not resolve_dns:
        return

    try:
        addr_infos = socket.getaddrinfo(lowered, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise ValueError(f"Could not resolve host: {host}") from exc

    if not addr_infos:
        raise ValueError(f"Host resolved to no addresses: {host}")

    for info in addr_infos:
        sockaddr = info[4]
        if not sockaddr:
            continue
        raw_ip = str(sockaddr[0])
        try:
            resolved_ip = ipaddress.ip_address(raw_ip)
        except ValueError as exc:
            raise ValueError(f"Invalid resolved IP for host {host}") from exc
        if _is_blocked_ip(resolved_ip):
            raise ValueError(f"Host {host} resolves to blocked non-public IP {raw_ip}")


def normalize_telegram_channel(raw: str) -> tuple[str, str]:
    """Normalize @channel, t.me/channel, or https://t.me/s/channel into (slug, public_url)."""
    cleaned = raw.strip()
    if not cleaned:
        raise ValueError("Telegram channel cannot be empty.")

    slug = ""
    if cleaned.startswith("@"):
        slug = cleaned[1:]
    elif "://" in cleaned:
        parsed = urlsplit(cleaned)
        if parsed.scheme.lower() not in {"http", "https"}:
            raise ValueError(f"Unsupported Telegram URL scheme: {parsed.scheme}")
        if parsed.username or parsed.password:
            raise ValueError("URL credentials are not allowed.")
        if parsed.query or parsed.fragment:
            raise ValueError("Telegram channel URL must not contain query or fragment.")
        host = (parsed.hostname or "").lower()
        if host not in {"t.me", "telegram.me"}:
            raise ValueError(f"Unsupported Telegram host: {parsed.hostname}")
        parts = [p for p in parsed.path.split("/") if p]
        if len(parts) == 2 and parts[0] == "s":
            slug = parts[1]
        elif len(parts) == 1:
            slug = parts[0]
        else:
            raise ValueError(f"Invalid Telegram channel path: {parsed.path}")
    elif cleaned.lower().startswith(("t.me/", "telegram.me/")):
        parts = [p for p in cleaned.split("/") if p]
        if len(parts) == 3 and parts[1] == "s":
            slug = parts[2]
        elif len(parts) == 2:
            slug = parts[1]
        else:
            raise ValueError(f"Invalid Telegram channel reference: {raw}")
    else:
        slug = cleaned

    if not _CHANNEL_SLUG_RE.fullmatch(slug):
        raise ValueError(
            f"Invalid Telegram channel slug '{slug}'. Expected 3-64 alphanumeric or '_' characters."
        )
    return slug, f"https://t.me/s/{slug}"


def validate_news_source_url(
    url: str,
    source_type: str,
    *,
    resolve_dns: bool = True,
) -> str:
    """Validate and normalize a news source URL against SSRF and invalid schemes."""
    norm_type = source_type.strip().lower()
    if norm_type not in VALID_SOURCE_TYPES:
        raise ValueError(f"Unsupported source_type: {source_type}")

    raw_url = url.strip()
    if not raw_url:
        raise ValueError("Source URL cannot be empty.")

    if norm_type == "telegram_web":
        _slug, normalized = normalize_telegram_channel(raw_url)
        parsed_tg = urlsplit(normalized)
        _check_host_safe(parsed_tg.hostname or "", 443, resolve_dns=resolve_dns)
        return normalized

    parsed = urlsplit(raw_url)
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"}:
        raise ValueError(f"Only http and https URLs are allowed, got: {parsed.scheme or 'none'}")
    if parsed.username or parsed.password:
        raise ValueError("URL credentials are not allowed.")
    host = parsed.hostname
    if not host:
        raise ValueError("URL must include a hostname.")

    default_port = 443 if scheme == "https" else 80
    try:
        port = parsed.port if parsed.port is not None else default_port
    except ValueError as exc:
        raise ValueError("Invalid URL port.") from exc

    _check_host_safe(host, port, resolve_dns=resolve_dns)
    return raw_url


def resolve_moex_sitenews_url(
    default_url: str, moex_base_url: str | None = None
) -> tuple[str, bool]:
    """Return (effective_url, was_overridden) respecting TRADECURSOR_MOEX_BASE_URL."""
    configured = (
        moex_base_url
        if moex_base_url is not None
        else os.environ.get("TRADECURSOR_MOEX_BASE_URL", "")
    ).strip()
    if not configured:
        return default_url, False
    parsed = urlsplit(configured)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        raise ValueError(f"Invalid TRADECURSOR_MOEX_BASE_URL: {configured}")
    return f"{configured.rstrip('/')}/sitenews.json", True


class _HTMLTextExtractor(HTMLParser):
    """Minimal safe HTML-to-plain-text extractor using stdlib html.parser."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._chunks: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower = tag.lower()
        if lower in {"script", "style"}:
            self._skip_depth += 1
        elif lower in {"br", "p", "div", "li"} and self._skip_depth == 0:
            self._chunks.append(" ")

    def handle_endtag(self, tag: str) -> None:
        lower = tag.lower()
        if lower in {"script", "style"} and self._skip_depth > 0:
            self._skip_depth -= 1
        elif lower in {"p", "div", "li"} and self._skip_depth == 0:
            self._chunks.append(" ")

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0 and data:
            self._chunks.append(data)

    def get_text(self) -> str:
        joined = "".join(self._chunks)
        return _WHITESPACE_RE.sub(" ", html.unescape(joined)).strip()


def strip_html(raw: str) -> str:
    """Safely strip HTML tags and normalize whitespace."""
    if not raw:
        return ""
    extractor = _HTMLTextExtractor()
    extractor.feed(raw)
    extractor.close()
    return extractor.get_text()


def _parse_datetime_utc(
    raw: str | None,
    *,
    naive_tz: timezone = UTC,
    fallback: datetime | None = None,
) -> datetime:
    now_fallback = fallback if fallback is not None else datetime.now(UTC)
    if not raw or not raw.strip():
        return now_fallback
    text = raw.strip()

    # Try ISO-8601 first (handles Atom, Telegram, and MOEX timestamps).
    iso_candidate = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        dt = datetime.fromisoformat(iso_candidate)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=naive_tz)
        return dt.astimezone(UTC)
    except ValueError:
        pass

    # Try RFC 2822 (standard RSS pubDate).
    try:
        dt_rfc = parsedate_to_datetime(text)
        if dt_rfc.tzinfo is None:
            dt_rfc = dt_rfc.replace(tzinfo=naive_tz)
        return dt_rfc.astimezone(UTC)
    except (TypeError, ValueError, IndexError):
        pass

    return now_fallback


def _safe_item_url(raw_url: str, fallback: str = "") -> str:
    candidate = raw_url.strip()
    if not candidate:
        return fallback
    parsed = urlsplit(candidate)
    if parsed.scheme.lower() in {"http", "https"} and parsed.hostname:
        return candidate
    return fallback


def parse_moex_sitenews_json(
    payload: dict[str, Any],
    source_name: str,
    base_site_url: str = "https://www.moex.com/n",
) -> list[RawNewsItem]:
    """Parse MOEX ISS ``sitenews.json`` payload into ``RawNewsItem`` records."""
    section = payload.get("sitenews")
    if not isinstance(section, dict):
        return []
    columns = section.get("columns")
    rows = section.get("data")
    if not isinstance(columns, list) or not isinstance(rows, list):
        return []

    col_index: dict[str, int] = {str(col).lower(): idx for idx, col in enumerate(columns)}
    id_idx = col_index.get("id")
    title_idx = col_index.get("title")
    pub_idx = col_index.get("published_at")
    mod_idx = col_index.get("modified_at")
    body_idx = col_index.get("body")

    items: list[RawNewsItem] = []
    for row in rows:
        if not isinstance(row, list):
            continue
        raw_title = str(row[title_idx]) if title_idx is not None and title_idx < len(row) else ""
        title = strip_html(raw_title)
        if not title:
            continue

        raw_body = ""
        if body_idx is not None and body_idx < len(row) and row[body_idx] is not None:
            raw_body = str(row[body_idx])
        summary = strip_html(raw_body)[:600] if raw_body else ""

        item_url = ""
        if id_idx is not None and id_idx < len(row) and row[id_idx] is not None:
            item_id = str(row[id_idx]).strip()
            if item_id.isdigit():
                item_url = f"{base_site_url}{item_id}"

        raw_ts: str | None = None
        if pub_idx is not None and pub_idx < len(row) and row[pub_idx] is not None:
            raw_ts = str(row[pub_idx])
        elif mod_idx is not None and mod_idx < len(row) and row[mod_idx] is not None:
            raw_ts = str(row[mod_idx])

        ts_utc = _parse_datetime_utc(raw_ts, naive_tz=_MSK_TZ)
        items.append(
            RawNewsItem(
                title=title,
                summary=summary,
                url=item_url,
                source_name=source_name,
                ts_published_utc=ts_utc,
            )
        )
    return items


def _strip_xml_declarations(xml_text: str) -> str:
    """Defensively strip DTD and ENTITY declarations prior to ElementTree parsing."""
    cleaned = xml_text.lstrip("\ufeff \t\r\n")
    cleaned = _DOCTYPE_RE.sub("", cleaned)
    cleaned = _ENTITY_DECL_RE.sub("", cleaned)
    if "<!DOCTYPE" in cleaned.upper() or "<!ENTITY" in cleaned.upper():
        raise ValueError("Unsafe XML declaration detected.")
    return cleaned


def _local_tag(tag: str) -> str:
    if "}" in tag:
        return tag.rsplit("}", 1)[1].lower()
    return tag.lower()


def _child_text(elem: ET.Element, names: tuple[str, ...]) -> str:
    for child in elem:
        if _local_tag(child.tag) in names and child.text:
            text = child.text.strip()
            if text:
                return text
    return ""


def _atom_link(elem: ET.Element) -> str:
    fallback_href = ""
    for child in elem:
        if _local_tag(child.tag) != "link":
            continue
        href = (child.attrib.get("href") or "").strip()
        if not href:
            if child.text and child.text.strip():
                href = child.text.strip()
            else:
                continue
        rel = (child.attrib.get("rel") or "alternate").lower()
        if rel == "alternate":
            return _safe_item_url(href)
        if not fallback_href:
            fallback_href = _safe_item_url(href)
    return fallback_href


def parse_rss_or_atom(xml_text: str, source_name: str) -> list[RawNewsItem]:
    """Parse RSS 2.0 or Atom XML safely into ``RawNewsItem`` records."""
    sanitized = _strip_xml_declarations(xml_text)
    if not sanitized:
        return []
    try:
        root = ET.fromstring(sanitized)
    except ET.ParseError as exc:
        raise ValueError(f"Invalid RSS/Atom XML: {exc}") from exc

    items: list[RawNewsItem] = []
    root_name = _local_tag(root.tag)

    if root_name == "feed":
        # Atom 1.0
        for entry in root:
            if _local_tag(entry.tag) != "entry":
                continue
            title = strip_html(_child_text(entry, ("title",)))
            if not title:
                continue
            raw_summary = _child_text(entry, ("summary", "content"))
            summary = strip_html(raw_summary)[:600]
            link = _atom_link(entry)
            raw_ts = _child_text(entry, ("published", "updated"))
            ts_utc = _parse_datetime_utc(raw_ts, naive_tz=UTC)
            items.append(
                RawNewsItem(
                    title=title,
                    summary=summary,
                    url=link,
                    source_name=source_name,
                    ts_published_utc=ts_utc,
                )
            )
        return items

    # RSS 2.0 / RSS 1.0 (items inside <channel> or direct children).
    rss_items: list[ET.Element] = []
    for elem in root.iter():
        if _local_tag(elem.tag) == "item":
            rss_items.append(elem)

    for entry in rss_items:
        title = strip_html(_child_text(entry, ("title",)))
        if not title:
            continue
        raw_desc = _child_text(entry, ("description", "encoded", "summary"))
        summary = strip_html(raw_desc)[:600]
        raw_link = _child_text(entry, ("link", "guid"))
        link = _safe_item_url(raw_link)
        raw_ts = _child_text(entry, ("pubdate", "date", "published", "updated"))
        ts_utc = _parse_datetime_utc(raw_ts, naive_tz=UTC)
        items.append(
            RawNewsItem(
                title=title,
                summary=summary,
                url=link,
                source_name=source_name,
                ts_published_utc=ts_utc,
            )
        )
    return items


class _TelegramWebParser(HTMLParser):
    """Extract public posts from ``https://t.me/s/<channel>`` HTML."""

    def __init__(self, channel: str) -> None:
        super().__init__(convert_charrefs=True)
        self.channel = channel
        self.posts: list[dict[str, str]] = []
        self._stack: list[tuple[str, bool, bool]] = []
        self._in_msg = False
        self._msg_depth = 0
        self._in_text = False
        self._text_depth = 0
        self._current_text: list[str] = []
        self._current_url = ""
        self._current_datetime = ""

    def _finish_message(self) -> None:
        raw_text = "".join(self._current_text)
        lines = [
            _WHITESPACE_RE.sub(" ", html.unescape(line)).strip() for line in raw_text.split("\n")
        ]
        cleaned_lines = [line for line in lines if line]
        text = "\n".join(cleaned_lines)
        if text:
            self.posts.append(
                {
                    "text": text,
                    "url": self._current_url,
                    "datetime": self._current_datetime,
                }
            )
        self._in_msg = False
        self._msg_depth = 0
        self._in_text = False
        self._text_depth = 0
        self._current_text = []
        self._current_url = ""
        self._current_datetime = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        classes = set(attr_map.get("class", "").split())

        if lower == "br":
            if self._in_text:
                self._current_text.append("\n")
            return

        if lower in {"img", "meta", "link", "input", "hr"}:
            return

        started_msg = False
        started_text = False

        if (
            not self._in_msg
            and "tgme_widget_message" in classes
            and "tgme_widget_message_wrap" not in classes
        ):
            self._in_msg = True
            self._msg_depth = 1
            started_msg = True
            self._current_text = []
            self._current_url = ""
            self._current_datetime = ""
        elif self._in_msg:
            self._msg_depth += 1

        if self._in_msg and not self._in_text and "tgme_widget_message_text" in classes:
            self._in_text = True
            self._text_depth = 1
            started_text = True
        elif self._in_text:
            self._text_depth += 1

        if self._in_msg and lower == "a" and "tgme_widget_message_date" in classes:
            href = attr_map.get("href", "").strip()
            if href:
                self._current_url = _safe_item_url(href, fallback="")

        if self._in_msg and lower == "time":
            dt_val = attr_map.get("datetime", "").strip()
            if dt_val and not self._current_datetime:
                self._current_datetime = dt_val

        self._stack.append((lower, started_msg, started_text))

    def handle_endtag(self, tag: str) -> None:
        lower = tag.lower()
        if lower in {"br", "img", "meta", "link", "input", "hr"}:
            return
        if not self._stack:
            return

        # Unwind matching tag safely against malformed HTML.
        pop_idx = -1
        for idx in range(len(self._stack) - 1, -1, -1):
            if self._stack[idx][0] == lower:
                pop_idx = idx
                break
        if pop_idx == -1:
            return

        to_close = self._stack[pop_idx:]
        del self._stack[pop_idx:]
        for _t, started_msg, started_text in reversed(to_close):
            if self._in_text:
                self._text_depth -= 1
                if started_text or self._text_depth <= 0:
                    self._in_text = False
                    self._text_depth = 0
            if self._in_msg:
                self._msg_depth -= 1
                if started_msg or self._msg_depth <= 0:
                    self._finish_message()

    def handle_data(self, data: str) -> None:
        if self._in_text and data:
            self._current_text.append(data)

    def close(self) -> None:
        super().close()
        if self._in_msg:
            self._finish_message()


_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+(?=[A-ZА-ЯЁ\"«])")
_RU_ABBREVS: tuple[str, ...] = (
    "руб.",
    "коп.",
    "млн.",
    "млрд.",
    "трлн.",
    "тыс.",
    "долл.",
    "евро.",
    "г.",
    "гг.",
    "т.",
    "п.",
    "ст.",
    "ч.",
    "др.",
)


def _extract_headline(text: str, max_len: int = 140) -> str:
    first_line = next((ln.strip() for ln in text.split("\n") if ln.strip()), "")
    cleaned = _WHITESPACE_RE.sub(" ", first_line).strip()
    if not cleaned:
        return ""
    if len(cleaned) <= max_len:
        return cleaned
    for match in _SENTENCE_SPLIT_RE.finditer(cleaned):
        end_pos = match.start()
        if 20 <= end_pos <= max_len:
            prefix = cleaned[:end_pos].lower()
            if prefix.endswith(_RU_ABBREVS):
                continue
            return cleaned[:end_pos].strip()
    clipped = cleaned[:max_len].rsplit(" ", 1)[0].strip()
    return f"{clipped}..." if clipped else cleaned[:max_len]


def parse_telegram_web_html(
    html_text: str,
    channel: str,
    source_name: str,
) -> list[RawNewsItem]:
    """Parse public Telegram web preview HTML into ``RawNewsItem`` records."""
    parser = _TelegramWebParser(channel=channel)
    parser.feed(html_text)
    parser.close()

    items: list[RawNewsItem] = []
    for post in parser.posts:
        raw_text = post["text"]
        title = _extract_headline(raw_text)
        if not title:
            continue
        summary = _WHITESPACE_RE.sub(" ", raw_text).strip()[:600]
        url = _safe_item_url(post["url"], fallback=f"https://t.me/s/{channel}")
        ts_utc = _parse_datetime_utc(post["datetime"], naive_tz=UTC)
        items.append(
            RawNewsItem(
                title=title,
                summary=summary,
                url=url,
                source_name=source_name,
                ts_published_utc=ts_utc,
            )
        )
    return items


async def _get_with_safe_redirects(
    client: httpx.AsyncClient,
    url: str,
    *,
    source_type: str,
    validate_redirects: bool,
    resolve_dns: bool,
) -> httpx.Response:
    current_url = url
    for _ in range(_MAX_REDIRECTS + 1):
        response = await client.get(current_url, follow_redirects=False)
        if response.is_redirect:
            location = response.headers.get("location")
            if not location:
                response.raise_for_status()
            next_url = urljoin(current_url, location)
            if validate_redirects:
                next_url = await asyncio.to_thread(
                    validate_news_source_url,
                    next_url,
                    "rss" if source_type == "telegram_web" else source_type,
                    resolve_dns=resolve_dns,
                )
            current_url = next_url
            continue
        response.raise_for_status()
        if len(response.content) > _MAX_RESPONSE_BYTES:
            raise ValueError("News feed response exceeded maximum allowed size.")
        return response
    raise ValueError("Too many redirects while fetching news source.")


async def fetch_source(
    source_type: str,
    url: str,
    source_name: str,
    *,
    client: httpx.AsyncClient | None = None,
    moex_base_url: str | None = None,
    timeout: float = 8.0,
    resolve_dns: bool = True,
) -> list[RawNewsItem]:
    """Fetch and parse news items from a single configured source."""
    norm_type = source_type.strip().lower()
    if norm_type not in VALID_SOURCE_TYPES:
        raise ValueError(f"Unsupported source_type: {source_type}")

    overridden_moex = False
    target_url = url
    if norm_type == "moex_iss":
        target_url, overridden_moex = resolve_moex_sitenews_url(url, moex_base_url)

    if not overridden_moex:
        target_url = await asyncio.to_thread(
            validate_news_source_url,
            target_url,
            norm_type,
            resolve_dns=resolve_dns,
        )

    owns_client = client is None
    active_client = (
        client
        if client is not None
        else httpx.AsyncClient(
            verify=create_ssl_context(),
            timeout=timeout,
            headers={"User-Agent": "TradeCursor-NewsRadar/1.0"},
        )
    )
    try:
        try:
            response = await _get_with_safe_redirects(
                active_client,
                target_url,
                source_type=norm_type,
                validate_redirects=not overridden_moex,
                resolve_dns=resolve_dns,
            )
        except httpx.ConnectError:
            # Russian CA root certificates may not be trusted by default on some Windows hosts;
            # fall back strictly for MOEX ISS public sitenews JSON (never disables TLS verify).
            if norm_type == "moex_iss" and target_url.startswith("https://iss.moex.com/"):
                fallback_url = "http://" + target_url.removeprefix("https://")
                response = await _get_with_safe_redirects(
                    active_client,
                    fallback_url,
                    source_type=norm_type,
                    validate_redirects=not overridden_moex,
                    resolve_dns=resolve_dns,
                )
            else:
                raise
    finally:
        if owns_client:
            await active_client.aclose()

    if norm_type == "moex_iss":
        payload = response.json()
        if not isinstance(payload, dict):
            raise ValueError("Unexpected MOEX ISS sitenews response format.")
        return parse_moex_sitenews_json(payload, source_name=source_name)

    if norm_type == "telegram_web":
        slug, _ = normalize_telegram_channel(url)
        return parse_telegram_web_html(response.text, channel=slug, source_name=source_name)

    return parse_rss_or_atom(response.text, source_name=source_name)
