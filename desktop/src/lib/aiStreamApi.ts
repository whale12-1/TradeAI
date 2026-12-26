import { resolveApiBase, resolveSessionToken, sendCopilotChat } from "./api";
import type { AiActionArtifact } from "../types/aiOperator";
import type {
  AiCitation,
  AiWidgetSpecV1,
  ReasoningStepEvent,
} from "../types/aiWorkspace";
import type { CopilotChatRequest, CopilotMessageView } from "../types/api";

export interface AiStreamDonePayload {
  trace_id: string;
  message_id: string | null;
  user_message_id?: string | null;
  status: "ok" | "error";
  active_skill?: string | null;
  model_used?: string | null;
  error?: string;
  user_message?: CopilotMessageView;
  assistant_message?: CopilotMessageView;
}

export interface AiStreamHandlers {
  onReasoningStep?: (step: ReasoningStepEvent) => void;
  onMessageChunk?: (delta: string) => void;
  onArtifact?: (event: {
    kind: string;
    artifact?: AiActionArtifact;
    widget?: AiWidgetSpecV1;
  }) => void;
  onCitations?: (citations: AiCitation[]) => void;
  onDone?: (done: AiStreamDonePayload) => void;
}

function parseSseBlock(block: string): { event: string; data: unknown } | null {
  const lines = block.split(/\r?\n/);
  let eventName = "message";
  const dataLines: string[] = [];
  for (const raw of lines) {
    if (raw.startsWith("event:")) {
      eventName = raw.slice(6).trim();
    } else if (raw.startsWith("data:")) {
      dataLines.push(raw.slice(5).trim());
    }
  }
  if (dataLines.length === 0) return null;
  try {
    return { event: eventName, data: JSON.parse(dataLines.join("\n")) };
  } catch {
    return null;
  }
}

export async function streamAiChat(
  payload: CopilotChatRequest,
  handlers: AiStreamHandlers,
  signal?: AbortSignal,
): Promise<AiStreamDonePayload> {
  const base = await resolveApiBase();
  const token = await resolveSessionToken();
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    Accept: "text/event-stream",
  };
  if (token) {
    headers["X-Session-Token"] = token;
  }

  let response: Response;
  try {
    response = await fetch(`${base}/api/v1/ai/stream`, {
      method: "POST",
      headers,
      body: JSON.stringify(payload),
      signal,
    });
  } catch (err) {
    if (signal?.aborted) throw err;
    const fallback = await sendCopilotChat(payload);
    const donePayload: AiStreamDonePayload = {
      trace_id: fallback.assistant_message.trace_id ?? fallback.assistant_message.id,
      message_id: fallback.assistant_message.id,
      user_message_id: fallback.user_message.id,
      status: "ok",
      active_skill: fallback.assistant_message.active_skill ?? null,
      model_used: fallback.assistant_message.provider,
      user_message: fallback.user_message,
      assistant_message: fallback.assistant_message,
    };
    for (const step of fallback.assistant_message.reasoning_steps ?? []) {
      handlers.onReasoningStep?.(step);
    }
    if (fallback.assistant_message.content) {
      handlers.onMessageChunk?.(fallback.assistant_message.content);
    }
    if (fallback.assistant_message.citations) {
      handlers.onCitations?.(fallback.assistant_message.citations);
    }
    handlers.onDone?.(donePayload);
    return donePayload;
  }

  if (!response.ok || !response.body) {
    const fallback = await sendCopilotChat(payload);
    const donePayload: AiStreamDonePayload = {
      trace_id: fallback.assistant_message.trace_id ?? fallback.assistant_message.id,
      message_id: fallback.assistant_message.id,
      user_message_id: fallback.user_message.id,
      status: "ok",
      active_skill: fallback.assistant_message.active_skill ?? null,
      model_used: fallback.assistant_message.provider,
      user_message: fallback.user_message,
      assistant_message: fallback.assistant_message,
    };
    handlers.onDone?.(donePayload);
    return donePayload;
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder("utf-8");
  let buffer = "";
  let donePayload: AiStreamDonePayload | null = null;

  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const parts = buffer.split(/\r?\n\r?\n/);
      buffer = parts.pop() ?? "";
      for (const block of parts) {
        const parsed = parseSseBlock(block);
        if (!parsed) continue;
        if (parsed.event === "reasoning_step") {
          handlers.onReasoningStep?.(parsed.data as ReasoningStepEvent);
        } else if (parsed.event === "message_chunk") {
          const delta = (parsed.data as { delta?: string }).delta;
          if (typeof delta === "string" && delta.length > 0) {
            handlers.onMessageChunk?.(delta);
          }
        } else if (parsed.event === "artifact") {
          handlers.onArtifact?.(
            parsed.data as {
              kind: string;
              artifact?: AiActionArtifact;
              widget?: AiWidgetSpecV1;
            },
          );
        } else if (parsed.event === "citations") {
          const cits = (parsed.data as { citations?: AiCitation[] }).citations;
          if (Array.isArray(cits)) {
            handlers.onCitations?.(cits);
          }
        } else if (parsed.event === "done") {
          donePayload = parsed.data as AiStreamDonePayload;
          handlers.onDone?.(donePayload);
        }
      }
    }
    if (buffer.trim()) {
      const parsed = parseSseBlock(buffer);
      if (parsed?.event === "done") {
        donePayload = parsed.data as AiStreamDonePayload;
        handlers.onDone?.(donePayload);
      }
    }
  } finally {
    try {
      reader.releaseLock();
    } catch {
      // Ignore already-released stream lock.
    }
  }

  return (
    donePayload ?? {
      trace_id: "",
      message_id: null,
      status: "error",
      error: "Поток ответа завершился без события done.",
    }
  );
}
