import { requestApiJson } from "./apiRequest";
import type {
  AiPlaybookUpsert,
  AiPlaybookView,
  AiStructuredFeedbackPayload,
  AiStructuredFeedbackView,
  AiWidgetSpecV1,
  AttachedWidgetContext,
  PlaybookRunResponse,
  TraderRulesView,
} from "../types/aiWorkspace";
import type { Timeframe } from "../types/api";

export async function fetchAiWidgets(signal?: AbortSignal): Promise<AiWidgetSpecV1[]> {
  return requestApiJson<AiWidgetSpecV1[]>("/api/v1/ai/widgets", { signal });
}

export async function fetchAiWidget(
  widgetId: string,
  signal?: AbortSignal,
): Promise<AiWidgetSpecV1> {
  return requestApiJson<AiWidgetSpecV1>(`/api/v1/ai/widgets/${encodeURIComponent(widgetId)}`, {
    signal,
  });
}

export async function createAiWidget(
  spec: AiWidgetSpecV1,
  signal?: AbortSignal,
): Promise<AiWidgetSpecV1> {
  return requestApiJson<AiWidgetSpecV1>("/api/v1/ai/widgets", {
    method: "POST",
    body: JSON.stringify(spec),
    signal,
  });
}

export async function refreshAiWidget(
  widgetId: string,
  signal?: AbortSignal,
): Promise<AiWidgetSpecV1> {
  return requestApiJson<AiWidgetSpecV1>(
    `/api/v1/ai/widgets/${encodeURIComponent(widgetId)}/refresh`,
    { method: "POST", signal },
  );
}

export async function deleteAiWidget(widgetId: string, signal?: AbortSignal): Promise<void> {
  await requestApiJson<unknown>(`/api/v1/ai/widgets/${encodeURIComponent(widgetId)}`, {
    method: "DELETE",
    signal,
  });
}

export async function patchAiWidget(
  widgetId: string,
  patch: {
    title?: string;
    subtitle?: string | null;
    payload?: Record<string, unknown>;
    refresh_descriptor?: Record<string, string>;
  },
  signal?: AbortSignal,
): Promise<AiWidgetSpecV1> {
  return requestApiJson<AiWidgetSpecV1>(`/api/v1/ai/widgets/${encodeURIComponent(widgetId)}`, {
    method: "PATCH",
    body: JSON.stringify(patch),
    signal,
  });
}

export async function fetchPlaybooks(signal?: AbortSignal): Promise<AiPlaybookView[]> {
  return requestApiJson<AiPlaybookView[]>("/api/v1/ai/playbooks", { signal });
}

export async function upsertPlaybook(
  payload: AiPlaybookUpsert,
  signal?: AbortSignal,
): Promise<AiPlaybookView> {
  return requestApiJson<AiPlaybookView>("/api/v1/ai/playbooks", {
    method: "POST",
    body: JSON.stringify(payload),
    signal,
  });
}

export async function deletePlaybook(slug: string, signal?: AbortSignal): Promise<void> {
  await requestApiJson<unknown>(`/api/v1/ai/playbooks/${encodeURIComponent(slug)}`, {
    method: "DELETE",
    signal,
  });
}

export async function runPlaybook(
  slug: string,
  params: {
    active_ticker?: string;
    timeframe?: Timeframe;
    attached_widgets?: AttachedWidgetContext[];
  },
  signal?: AbortSignal,
): Promise<PlaybookRunResponse> {
  return requestApiJson<PlaybookRunResponse>(
    `/api/v1/ai/playbooks/${encodeURIComponent(slug)}/run`,
    {
      method: "POST",
      body: JSON.stringify(params),
      signal,
    },
  );
}

export async function fetchTraderRules(signal?: AbortSignal): Promise<TraderRulesView> {
  return requestApiJson<TraderRulesView>("/api/v1/ai/rules", { signal });
}

export async function saveTraderRules(
  content_markdown: string,
  signal?: AbortSignal,
): Promise<TraderRulesView> {
  return requestApiJson<TraderRulesView>("/api/v1/ai/rules", {
    method: "PUT",
    body: JSON.stringify({ content_markdown }),
    signal,
  });
}

export async function submitAiStructuredFeedback(
  payload: AiStructuredFeedbackPayload,
  signal?: AbortSignal,
): Promise<AiStructuredFeedbackView> {
  return requestApiJson<AiStructuredFeedbackView>("/api/v1/ai/feedback", {
    method: "POST",
    body: JSON.stringify(payload),
    signal,
  });
}
