"""Stage 25B Local Document/PDF Research Vault with CPU-only BM25 page-cited retrieval.

Zero GPU/VRAM usage, zero embedding models competing with the single LLM slot.
All BM25 scores are quantized to exact ``Decimal`` strings.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import math
import re
import uuid
from collections import Counter
from decimal import Decimal
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, select
from sqlalchemy.orm import Session, sessionmaker

from src.core.logging import redact_secrets
from src.db.sqlite import ResearchDocChunkRecord, ResearchDocumentRecord, utc_now

logger = logging.getLogger(__name__)

MAX_DOC_BYTES = 25 * 1024 * 1024  # 25 MiB strict cap
MAX_CHUNKS_PER_DOC = 400
ALLOWED_EXTENSIONS: frozenset[str] = frozenset({".pdf", ".md", ".txt", ".csv"})
_TOKEN_RE = re.compile(r"[A-Za-zА-Яа-яЁё0-9]+")
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]")
_SAFE_STEM_RE = re.compile(r"[^A-Za-zА-Яа-яЁё0-9._-]+")
_BM25_K1 = Decimal("1.5")
_BM25_B = Decimal("0.75")
_SCORE_Q = Decimal("0.0001")
_BBOX_Q = Decimal("0.01")


class ResearchDocError(ValueError):
    """Raised when an uploaded research document violates type, size, or path safety rules."""


class ResearchDocView(BaseModel):
    doc_id: str
    filename: str
    extension: str
    mime_type: str
    size_bytes: int
    page_count: int
    chunk_count: int
    sha256: str
    created_at: str


class ResearchChunkPreview(BaseModel):
    chunk_index: int
    page: int
    text: str
    bbox: dict[str, str] | None = None


class ResearchDocDetailView(ResearchDocView):
    chunks: list[ResearchChunkPreview] = Field(default_factory=list)


class ResearchSearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=1, max_length=500)
    doc_ids: list[str] = Field(default_factory=list, max_length=16)
    limit: int = Field(default=5, ge=1, le=20)


class ResearchSearchHit(BaseModel):
    doc_id: str
    filename: str
    page: int
    chunk_index: int
    excerpt: str
    score: str
    bbox: dict[str, str] | None = None


def _sanitize_filename(raw_name: str) -> tuple[str, str]:
    raw = (raw_name or "").replace("\\", "/").strip()
    if ".." in raw.split("/"):
        raise ResearchDocError("Недопустимый путь файла (обнаружен path traversal).")
    basename = _CTRL_RE.sub("", Path(raw).name).strip()
    if not basename:
        raise ResearchDocError("Имя файла не может быть пустым.")
    ext = Path(basename).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        allowed = ", ".join(sorted(ALLOWED_EXTENSIONS))
        raise ResearchDocError(f"Неподдерживаемый формат '{ext or 'none'}'. Разрешены: {allowed}.")
    safe_stem = _SAFE_STEM_RE.sub("_", Path(basename).stem).strip("._") or "document"
    safe_name = f"{safe_stem[:120]}{ext}"
    return safe_name, ext


def _tokenize(text: str) -> list[str]:
    return [tok.lower() for tok in _TOKEN_RE.findall(text or "") if len(tok) >= 2]


def _chunk_page_text(
    text: str,
    *,
    chunk_size: int = 900,
    overlap: int = 120,
) -> list[str]:
    cleaned = redact_secrets((text or "").replace("\r\n", "\n").replace("\r", "\n")).strip()
    if not cleaned:
        return []
    if len(cleaned) <= chunk_size:
        return [cleaned]
    chunks: list[str] = []
    start = 0
    while start < len(cleaned):
        end = min(len(cleaned), start + chunk_size)
        if end < len(cleaned):
            ws = cleaned.rfind(" ", start + chunk_size // 2, end)
            if ws > start:
                end = ws
        piece = cleaned[start:end].strip()
        if piece:
            chunks.append(piece)
        if end >= len(cleaned):
            break
        start = max(end - overlap, start + 1)
    return chunks


def _decimal_str(raw: Any, quant: Decimal = _BBOX_Q) -> str:
    try:
        return format(Decimal(str(raw)).quantize(quant), "f")
    except Exception:  # noqa: BLE001
        return "0.00"


def _extract_pdf_pages(raw_bytes: bytes) -> list[tuple[int, str, dict[str, str] | None]]:
    """Extract 1-indexed pages from PDF using pdfplumber when available, with safe fallback."""
    pages: list[tuple[int, str, dict[str, str] | None]] = []
    try:
        import pdfplumber

        with pdfplumber.open(io.BytesIO(raw_bytes)) as pdf:
            for idx, page in enumerate(pdf.pages[:200], start=1):
                txt = page.extract_text() or ""
                bbox: dict[str, str] | None = None
                try:
                    words = page.extract_words() or []
                    if words:
                        x0 = min(w.get("x0", 0) for w in words[:40])
                        top = min(w.get("top", 0) for w in words[:40])
                        x1 = max(w.get("x1", 0) for w in words[:40])
                        bottom = max(w.get("bottom", 0) for w in words[:40])
                        bbox = {
                            "x0": _decimal_str(x0),
                            "top": _decimal_str(top),
                            "x1": _decimal_str(x1),
                            "bottom": _decimal_str(bottom),
                        }
                except Exception:  # noqa: BLE001
                    bbox = None
                if txt.strip():
                    pages.append((idx, txt, bbox))
        if pages:
            return pages
    except Exception as exc:  # noqa: BLE001
        logger.debug("pdfplumber extraction fallback: %s", type(exc).__name__)

    # Lightweight pure-Python PDF literal-string fallback (best effort for simple PDFs).
    decoded = raw_bytes.decode("latin-1", errors="ignore")
    literal_strings = re.findall(r"\(([^()\\]{3,})\)\s*Tj", decoded)
    if literal_strings:
        joined = " ".join(s.strip() for s in literal_strings if s.strip())
        if joined:
            return [(1, joined, None)]
    # Final fallback: keep printable UTF-8 lines if present.
    utf8_lines = [
        ln.strip() for ln in raw_bytes.decode("utf-8", errors="ignore").splitlines() if len(ln) > 3
    ]
    if utf8_lines:
        return [(1, "\n".join(utf8_lines[:200]), None)]
    return [(1, "", None)]


def _extract_text_pages(raw_bytes: bytes) -> list[tuple[int, str, dict[str, str] | None]]:
    text = ""
    for encoding in ("utf-8-sig", "utf-8", "cp1251"):
        try:
            text = raw_bytes.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    if not text:
        text = raw_bytes.decode("utf-8", errors="ignore")
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    page_size = 40
    pages: list[tuple[int, str, dict[str, str] | None]] = []
    for start in range(0, max(len(lines), 1), page_size):
        page_num = (start // page_size) + 1
        body = "\n".join(lines[start : start + page_size]).strip()
        if body:
            pages.append((page_num, body, None))
    return pages or [(1, "", None)]


class ResearchDocsService:
    """Manages local research document vault and CPU-only BM25 page-cited retrieval."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *,
        storage_dir: Path,
    ) -> None:
        self._session_factory = session_factory
        self._storage_dir = storage_dir.resolve()
        self._storage_dir.mkdir(parents=True, exist_ok=True)

    def _confine_path(self, relpath: str) -> Path:
        target = (self._storage_dir / relpath).resolve()
        try:
            target.relative_to(self._storage_dir)
        except ValueError as exc:
            raise ResearchDocError("Путь к документу выходит за пределы хранилища.") from exc
        return target

    def _to_view(self, row: ResearchDocumentRecord) -> ResearchDocView:
        return ResearchDocView(
            doc_id=row.id,
            filename=row.filename,
            extension=row.extension,
            mime_type=row.mime_type,
            size_bytes=row.size_bytes,
            page_count=row.page_count,
            chunk_count=row.chunk_count,
            sha256=row.sha256,
            created_at=row.created_at.isoformat(),
        )

    def list_documents(self) -> list[ResearchDocView]:
        with self._session_factory() as session:
            rows = (
                session.execute(
                    select(ResearchDocumentRecord).order_by(
                        ResearchDocumentRecord.created_at.desc()
                    )
                )
                .scalars()
                .all()
            )
            return [self._to_view(r) for r in rows]

    def upload_document(
        self,
        filename: str,
        raw_bytes: bytes,
        *,
        mime_type: str | None = None,
    ) -> ResearchDocView:
        safe_name, ext = _sanitize_filename(filename)
        if not raw_bytes:
            raise ResearchDocError("Файл пуст.")
        if len(raw_bytes) > MAX_DOC_BYTES:
            raise ResearchDocError(
                f"Размер файла ({len(raw_bytes)} Б) превышает лимит 25 МиБ ({MAX_DOC_BYTES} Б)."
            )

        doc_id = f"doc-{uuid.uuid4().hex[:12]}"
        relpath = f"{doc_id}{ext}"
        dest = self._confine_path(relpath)
        sha = hashlib.sha256(raw_bytes).hexdigest()

        pages = _extract_pdf_pages(raw_bytes) if ext == ".pdf" else _extract_text_pages(raw_bytes)
        chunks_to_save: list[tuple[int, int, str, str | None]] = []
        chunk_idx = 0
        for page_num, page_text, bbox in pages:
            for piece in _chunk_page_text(page_text):
                if chunk_idx >= MAX_CHUNKS_PER_DOC:
                    break
                chunks_to_save.append(
                    (
                        chunk_idx,
                        page_num,
                        piece,
                        json.dumps(bbox, ensure_ascii=False) if bbox is not None else None,
                    )
                )
                chunk_idx += 1
            if chunk_idx >= MAX_CHUNKS_PER_DOC:
                break

        dest.write_bytes(raw_bytes)
        resolved_mime = (mime_type or "").strip()[:64] or {
            ".pdf": "application/pdf",
            ".md": "text/markdown",
            ".txt": "text/plain",
            ".csv": "text/csv",
        }.get(ext, "application/octet-stream")
        now = utc_now()
        try:
            with self._session_factory() as session:
                doc_row = ResearchDocumentRecord(
                    id=doc_id,
                    filename=safe_name,
                    extension=ext,
                    mime_type=resolved_mime,
                    size_bytes=len(raw_bytes),
                    page_count=max(len(pages), 1),
                    chunk_count=len(chunks_to_save),
                    storage_relpath=relpath,
                    sha256=sha,
                    created_at=now,
                )
                session.add(doc_row)
                session.flush()
                for c_idx, page_num, text, bbox_json in chunks_to_save:
                    session.add(
                        ResearchDocChunkRecord(
                            doc_id=doc_id,
                            chunk_index=c_idx,
                            page=page_num,
                            text=text,
                            bbox_json=bbox_json,
                        )
                    )
                session.commit()
                return self._to_view(doc_row)
        except Exception:
            if dest.exists():
                dest.unlink(missing_ok=True)
            raise

    def get_document(self, doc_id: str) -> ResearchDocDetailView | None:
        with self._session_factory() as session:
            doc_row = session.get(ResearchDocumentRecord, doc_id)
            if doc_row is None:
                return None
            chunk_rows = (
                session.execute(
                    select(ResearchDocChunkRecord)
                    .where(ResearchDocChunkRecord.doc_id == doc_id)
                    .order_by(ResearchDocChunkRecord.chunk_index.asc())
                    .limit(40)
                )
                .scalars()
                .all()
            )
            previews: list[ResearchChunkPreview] = []
            for ch in chunk_rows:
                bbox: dict[str, str] | None = None
                if ch.bbox_json:
                    try:
                        raw_b = json.loads(ch.bbox_json)
                        if isinstance(raw_b, dict):
                            bbox = {str(k): str(v) for k, v in raw_b.items()}
                    except Exception:  # noqa: BLE001
                        bbox = None
                previews.append(
                    ResearchChunkPreview(
                        chunk_index=ch.chunk_index,
                        page=ch.page,
                        text=ch.text,
                        bbox=bbox,
                    )
                )
            base = self._to_view(doc_row)
            return ResearchDocDetailView(**base.model_dump(), chunks=previews)

    def delete_document(self, doc_id: str) -> bool:
        relpath: str | None = None
        with self._session_factory() as session:
            doc_row = session.get(ResearchDocumentRecord, doc_id)
            if doc_row is None:
                return False
            relpath = doc_row.storage_relpath
            session.execute(
                delete(ResearchDocChunkRecord).where(ResearchDocChunkRecord.doc_id == doc_id)
            )
            session.delete(doc_row)
            session.commit()
        if relpath:
            try:
                target = self._confine_path(relpath)
                target.unlink(missing_ok=True)
            except ResearchDocError:
                pass
        return True

    def search(
        self,
        query: str,
        *,
        doc_ids: list[str] | None = None,
        limit: int = 5,
    ) -> list[ResearchSearchHit]:
        q_tokens = list(dict.fromkeys(_tokenize(query)))
        if not q_tokens:
            return []
        capped_limit = min(max(int(limit), 1), 20)

        with self._session_factory() as session:
            stmt = select(ResearchDocChunkRecord, ResearchDocumentRecord.filename).join(
                ResearchDocumentRecord,
                ResearchDocChunkRecord.doc_id == ResearchDocumentRecord.id,
            )
            if doc_ids:
                stmt = stmt.where(ResearchDocChunkRecord.doc_id.in_(doc_ids))
            rows = session.execute(stmt).all()

        if not rows:
            return []

        docs_tokens: list[list[str]] = []
        tfs: list[Counter[str]] = []
        df: Counter[str] = Counter()
        for chunk_row, _fname in rows:
            toks = _tokenize(chunk_row.text)
            docs_tokens.append(toks)
            tf = Counter(toks)
            tfs.append(tf)
            for term in set(q_tokens):
                if tf.get(term, 0) > 0:
                    df[term] += 1

        n_docs = len(rows)
        avgdl_dec = Decimal(sum(len(t) for t in docs_tokens)) / Decimal(max(n_docs, 1))
        if avgdl_dec <= 0:
            avgdl_dec = Decimal("1")

        # Quantize IDF immediately from private math.log into exact Decimal.
        idf_map: dict[str, Decimal] = {}
        for term in q_tokens:
            doc_freq = df.get(term, 0)
            if doc_freq <= 0:
                continue
            raw_idf = math.log((n_docs - doc_freq + 0.5) / (doc_freq + 0.5) + 1.0)
            idf_map[term] = Decimal(str(raw_idf)).quantize(_SCORE_Q)

        scored: list[tuple[Decimal, ResearchDocChunkRecord, str]] = []
        for idx, (chunk_row, fname) in enumerate(rows):
            tf = tfs[idx]
            dl_dec = Decimal(len(docs_tokens[idx]))
            score = Decimal("0")
            for term, idf in idf_map.items():
                freq = Decimal(tf.get(term, 0))
                if freq <= 0:
                    continue
                denom = freq + _BM25_K1 * (Decimal("1") - _BM25_B + _BM25_B * dl_dec / avgdl_dec)
                score += idf * (freq * (_BM25_K1 + Decimal("1"))) / denom
            if score > 0:
                scored.append((score.quantize(_SCORE_Q), chunk_row, str(fname)))

        scored.sort(key=lambda item: (item[0], -item[1].chunk_index), reverse=True)
        hits: list[ResearchSearchHit] = []
        for score, ch, fname in scored[:capped_limit]:
            bbox: dict[str, str] | None = None
            if ch.bbox_json:
                try:
                    raw_b = json.loads(ch.bbox_json)
                    if isinstance(raw_b, dict):
                        bbox = {str(k): str(v) for k, v in raw_b.items()}
                except Exception:  # noqa: BLE001
                    bbox = None
            excerpt = redact_secrets(ch.text[:480]).strip()
            hits.append(
                ResearchSearchHit(
                    doc_id=ch.doc_id,
                    filename=fname,
                    page=ch.page,
                    chunk_index=ch.chunk_index,
                    excerpt=excerpt,
                    score=format(score, "f"),
                    bbox=bbox,
                )
            )
        return hits
