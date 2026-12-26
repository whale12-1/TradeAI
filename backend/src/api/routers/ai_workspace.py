"""Stage 24B FastAPI router for declarative AI widgets and Playbooks (/skills)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, File, HTTPException, Query, Response, UploadFile

from src.core.logging import redact_secrets
from src.domain.ai_widgets import AiWidgetSpecV1
from src.services.ai_playbooks import (
    AiPlaybookService,
    AiPlaybookUpsert,
    AiPlaybookView,
    PlaybookRunRequest,
    PlaybookRunResponse,
)
from src.services.ai_widgets import AiWidgetPatchRequest, AiWidgetService
from src.services.research_docs import (
    ResearchDocDetailView,
    ResearchDocError,
    ResearchDocsService,
    ResearchDocView,
    ResearchSearchHit,
    ResearchSearchRequest,
)
from src.services.trader_rules import (
    AiFeedbackService,
    AiStructuredFeedbackRequest,
    AiStructuredFeedbackView,
    TraderRulesService,
    TraderRulesUpdate,
    TraderRulesView,
)


def create_ai_workspace_router(
    widgets_service: AiWidgetService,
    playbooks_service: AiPlaybookService,
    *,
    trader_rules_service: TraderRulesService | None = None,
    feedback_service: AiFeedbackService | None = None,
    research_docs_service: ResearchDocsService | None = None,
) -> APIRouter:
    """Create APIRouter exposing ``/api/v1/ai/widgets*`` and ``/api/v1/ai/playbooks*``."""
    router = APIRouter(prefix="/api/v1/ai", tags=["ai-workspace"])

    @router.get("/widgets", response_model=list[AiWidgetSpecV1])
    async def list_ai_widgets() -> list[AiWidgetSpecV1]:
        return widgets_service.list_widgets()

    @router.post("/widgets", response_model=AiWidgetSpecV1, status_code=201)
    async def create_ai_widget(body: AiWidgetSpecV1) -> AiWidgetSpecV1:
        try:
            return widgets_service.create_widget(body)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=redact_secrets(str(exc))) from None

    @router.get("/widgets/{widget_id}", response_model=AiWidgetSpecV1)
    async def get_ai_widget(widget_id: str) -> AiWidgetSpecV1:
        widget = widgets_service.get_widget(widget_id)
        if widget is None:
            raise HTTPException(status_code=404, detail="AI-виджет не найден.")
        return widget

    @router.patch("/widgets/{widget_id}", response_model=AiWidgetSpecV1)
    async def patch_ai_widget(widget_id: str, body: AiWidgetPatchRequest) -> AiWidgetSpecV1:
        try:
            widget = widgets_service.update_widget(widget_id, body)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=redact_secrets(str(exc))) from None
        if widget is None:
            raise HTTPException(status_code=404, detail="AI-виджет не найден.")
        return widget

    @router.delete("/widgets/{widget_id}", status_code=204)
    async def delete_ai_widget(widget_id: str) -> Response:
        deleted = widgets_service.delete_widget(widget_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="AI-виджет не найден.")
        return Response(status_code=204)

    @router.post("/widgets/{widget_id}/refresh", response_model=AiWidgetSpecV1)
    async def refresh_ai_widget(widget_id: str) -> AiWidgetSpecV1:
        widget = await widgets_service.refresh_widget(widget_id)
        if widget is None:
            raise HTTPException(status_code=404, detail="AI-виджет не найден.")
        return widget

    @router.get("/playbooks", response_model=list[AiPlaybookView])
    async def list_playbooks() -> list[AiPlaybookView]:
        return playbooks_service.list_playbooks()

    @router.post("/playbooks", response_model=AiPlaybookView, status_code=201)
    async def create_playbook(body: AiPlaybookUpsert) -> AiPlaybookView:
        try:
            return playbooks_service.upsert_playbook(body)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=redact_secrets(str(exc))) from None

    @router.put("/playbooks/{slug}", response_model=AiPlaybookView)
    async def update_playbook(slug: str, body: AiPlaybookUpsert) -> AiPlaybookView:
        try:
            normalized = body.model_copy(update={"slug": slug})
            return playbooks_service.upsert_playbook(normalized)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=redact_secrets(str(exc))) from None

    @router.delete("/playbooks/{slug}", status_code=204)
    async def delete_playbook(slug: str) -> Response:
        try:
            deleted = playbooks_service.delete_playbook(slug)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from None
        if not deleted:
            raise HTTPException(status_code=404, detail="Плейбук не найден.")
        return Response(status_code=204)

    @router.post("/playbooks/{slug}/run", response_model=PlaybookRunResponse)
    async def run_playbook(slug: str, body: PlaybookRunRequest) -> PlaybookRunResponse:
        try:
            return await playbooks_service.run_playbook(
                slug,
                active_ticker=body.active_ticker,
                timeframe=body.timeframe,
                attached_widgets=body.attached_widgets,
            )
        except KeyError:
            raise HTTPException(status_code=404, detail="Плейбук не найден.") from None
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=redact_secrets(str(exc))) from None

    @router.get("/rules", response_model=TraderRulesView)
    async def get_trader_rules() -> TraderRulesView:
        if trader_rules_service is None:
            raise HTTPException(status_code=503, detail="Сервис правил трейдера недоступен.")
        return trader_rules_service.get_rules()

    @router.put("/rules", response_model=TraderRulesView)
    async def update_trader_rules(body: TraderRulesUpdate) -> TraderRulesView:
        if trader_rules_service is None:
            raise HTTPException(status_code=503, detail="Сервис правил трейдера недоступен.")
        try:
            return trader_rules_service.update_rules(body.content_markdown)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=redact_secrets(str(exc))) from None

    @router.post("/feedback", response_model=AiStructuredFeedbackView)
    async def submit_structured_feedback(
        body: AiStructuredFeedbackRequest,
    ) -> AiStructuredFeedbackView:
        if feedback_service is None:
            raise HTTPException(status_code=503, detail="Сервис обратной связи недоступен.")
        try:
            return feedback_service.upsert_feedback(body)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=redact_secrets(str(exc))) from None

    @router.get("/feedback", response_model=list[AiStructuredFeedbackView])
    async def list_structured_feedback(
        limit: int = Query(default=50, ge=1, le=500),
    ) -> list[AiStructuredFeedbackView]:
        if feedback_service is None:
            return []
        return feedback_service.list_feedback(limit=limit)

    @router.get("/documents", response_model=list[ResearchDocView])
    async def list_research_documents() -> list[ResearchDocView]:
        if research_docs_service is None:
            return []
        return research_docs_service.list_documents()

    @router.post("/documents/upload", response_model=ResearchDocView, status_code=201)
    async def upload_research_document(file: Annotated[UploadFile, File()]) -> ResearchDocView:
        if research_docs_service is None:
            raise HTTPException(status_code=503, detail="Хранилище документов недоступно.")
        raw = await file.read()
        try:
            return research_docs_service.upload_document(
                file.filename or "document.txt",
                raw,
                mime_type=file.content_type,
            )
        except ResearchDocError as exc:
            raise HTTPException(status_code=422, detail=redact_secrets(str(exc))) from None

    @router.get("/documents/{doc_id}", response_model=ResearchDocDetailView)
    async def get_research_document(doc_id: str) -> ResearchDocDetailView:
        if research_docs_service is None:
            raise HTTPException(status_code=404, detail="Документ не найден.")
        doc = research_docs_service.get_document(doc_id)
        if doc is None:
            raise HTTPException(status_code=404, detail="Документ не найден.")
        return doc

    @router.delete("/documents/{doc_id}", status_code=204)
    async def delete_research_document(doc_id: str) -> Response:
        if research_docs_service is None:
            raise HTTPException(status_code=404, detail="Документ не найден.")
        deleted = research_docs_service.delete_document(doc_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="Документ не найден.")
        return Response(status_code=204)

    @router.post("/documents/search", response_model=list[ResearchSearchHit])
    async def search_research_documents(body: ResearchSearchRequest) -> list[ResearchSearchHit]:
        if research_docs_service is None:
            return []
        return research_docs_service.search(
            body.query,
            doc_ids=body.doc_ids or None,
            limit=body.limit,
        )

    return router
