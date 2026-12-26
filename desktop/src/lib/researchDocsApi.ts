import { ApiError, resolveApiBase, resolveSessionToken } from "./api";
import { extractErrorDetail, requestApiJson } from "./apiRequest";
import type {
  ResearchDocDetailView,
  ResearchDocView,
  ResearchSearchHit,
} from "../types/aiWorkspace";

export const MAX_RESEARCH_DOC_BYTES = 25 * 1024 * 1024;

export async function fetchResearchDocs(signal?: AbortSignal): Promise<ResearchDocView[]> {
  return requestApiJson<ResearchDocView[]>("/api/v1/ai/documents", { signal });
}

export async function uploadResearchDoc(
  file: File,
  signal?: AbortSignal,
): Promise<ResearchDocView> {
  if (file.size > MAX_RESEARCH_DOC_BYTES) {
    throw new Error("Размер файла превышает лимит 25 МиБ.");
  }
  const base = await resolveApiBase();
  const token = await resolveSessionToken();
  const form = new FormData();
  form.append("file", file);
  const headers: Record<string, string> = {};
  if (token) {
    headers["X-Session-Token"] = token;
  }
  const res = await fetch(`${base}/api/v1/ai/documents/upload`, {
    method: "POST",
    headers,
    body: form,
    signal,
  });
  if (!res.ok) {
    const bodyText = await res.text().catch(() => "");
    let detail = `Ошибка загрузки документа (${res.status})`;
    try {
      const parsed = JSON.parse(bodyText) as unknown;
      detail = extractErrorDetail(parsed, detail);
    } catch {
      if (bodyText) detail = bodyText.slice(0, 240);
    }
    throw new ApiError(res.status, detail);
  }
  return (await res.json()) as ResearchDocView;
}

export async function getResearchDoc(
  docId: string,
  signal?: AbortSignal,
): Promise<ResearchDocDetailView> {
  return requestApiJson<ResearchDocDetailView>(
    `/api/v1/ai/documents/${encodeURIComponent(docId)}`,
    { signal },
  );
}

export async function deleteResearchDoc(docId: string, signal?: AbortSignal): Promise<void> {
  await requestApiJson<unknown>(`/api/v1/ai/documents/${encodeURIComponent(docId)}`, {
    method: "DELETE",
    signal,
  });
}

export async function searchResearchDocs(
  query: string,
  docIds: string[] = [],
  limit = 5,
  signal?: AbortSignal,
): Promise<ResearchSearchHit[]> {
  return requestApiJson<ResearchSearchHit[]>("/api/v1/ai/documents/search", {
    method: "POST",
    body: JSON.stringify({ query, doc_ids: docIds, limit }),
    signal,
  });
}
