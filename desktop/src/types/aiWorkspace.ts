/**
 * Stage 24B — Declarative AI Widgets, Clickable Citations, Attached Context & Playbooks (/skills).
 * Zero TS financial math: all numbers remain backend Decimal strings.
 */

import type { WidgetType } from "../lib/workspaceLayoutApi";
import type { AiActionArtifact } from "./aiOperator";

export type AiWidgetRenderer =
  | "kpi_grid"
  | "data_table"
  | "comparison_table"
  | "brief_card"
  | "chart_spec"
  | "note_card";
export type AiTone = "positive" | "negative" | "warning" | "accent" | "neutral";

export interface AiCitation {
  id: string;
  label: string;
  citation_kind?: "widget" | "document";
  widget_type?: WidgetType | null;
  ticker?: string | null;
  metric_hint?: string | null;
  as_of_utc?: string | null;
  doc_id?: string | null;
  filename?: string | null;
  page?: number | null;
  excerpt?: string | null;
  bbox?: Record<string, string> | null;
}

export interface ChartPoint {
  x: string;
  y: string;
}

export interface ChartSeries {
  name: string;
  tone?: AiTone;
  points: ChartPoint[];
}

export interface ChartSpecPayload {
  chart_type: "line" | "bar" | "area" | "scatter";
  x_label?: string;
  y_label?: string;
  series: ChartSeries[];
}

export interface NoteCardPayload {
  markdown_body: string;
  tags?: string[];
}

export interface ResearchDocView {
  doc_id: string;
  filename: string;
  extension: string;
  mime_type: string;
  size_bytes: number;
  page_count: number;
  chunk_count: number;
  sha256: string;
  created_at: string;
}

export interface ResearchChunkPreview {
  chunk_index: number;
  page: number;
  text: string;
  bbox?: Record<string, string> | null;
}

export interface ResearchDocDetailView extends ResearchDocView {
  chunks: ResearchChunkPreview[];
}

export interface ResearchSearchHit {
  doc_id: string;
  filename: string;
  page: number;
  chunk_index: number;
  excerpt: string;
  score: string;
  bbox?: Record<string, string> | null;
}

export interface AttachedWidgetContext {
  instance_id: string;
  widget_type: WidgetType;
  title: string;
  ticker?: string | null;
  metrics?: Record<string, string>;
}

export interface KpiGridItem {
  label: string;
  value?: string | null;
  unit?: string | null;
  tone?: AiTone;
  subtitle?: string | null;
}

export interface DataTableColumn {
  key: string;
  label: string;
  align?: "left" | "right" | "center";
  format?: "text" | "price" | "rub" | "percent" | "number";
}

export interface DataTableRow {
  row_id: string;
  cells: Record<string, string | null>;
  tone?: AiTone | null;
}

export interface BriefCardPayload {
  headline: string;
  bullets: string[];
  tags?: string[];
  status_tone?: AiTone;
}

export interface AiWidgetSpecV1 {
  widget_id: string;
  title: string;
  renderer: AiWidgetRenderer;
  subtitle?: string | null;
  updated_at_utc: string;
  source_citations: AiCitation[];
  payload: Record<string, unknown>;
  refresh_descriptor?: Record<string, string> | null;
}

export interface AiPlaybookView {
  slug: string;
  title: string;
  description: string;
  prompt_template: string;
  tools: string[];
  is_builtin: boolean;
  created_at: string;
  updated_at: string;
}

export interface AiPlaybookUpsert {
  slug: string;
  title: string;
  description?: string;
  prompt_template: string;
  tools?: string[];
}

export interface PlaybookRunResponse {
  slug: string;
  title: string;
  markdown: string;
  citations: AiCitation[];
  artifacts: AiActionArtifact[];
  pinnable_widget?: AiWidgetSpecV1 | null;
  execution_blocked: true;
  provider: string;
  as_of_utc: string;
}

export type ReasoningStepType = "INFO" | "SUCCESS" | "WARNING" | "ERROR";

export interface ReasoningStepEvent {
  step_id: string;
  event_type: ReasoningStepType;
  message: string;
  details?: Record<string, unknown> | null;
  ts_utc: string;
}

export interface SecondaryWidgetContext {
  instance_id: string;
  widget_type: WidgetType;
  title: string;
  ticker?: string | null;
  ai_visible: boolean;
}

export interface TraderRulesView {
  content_markdown: string;
  updated_at?: string | null;
  byte_length: number;
  max_bytes: number;
  rules_count: number;
  checklist: string[];
}

export interface AiStructuredFeedbackPayload {
  trace_id: string;
  vote: "thumbs_up" | "thumbs_down";
  tags?: string[];
  comment?: string;
  message_id?: string | null;
  corrected_answer?: string | null;
}

export interface AiStructuredFeedbackView {
  id: number;
  trace_id: string;
  message_id?: string | null;
  vote: "thumbs_up" | "thumbs_down";
  tags: string[];
  comment: string;
  created_at: string;
  updated_at: string;
}
