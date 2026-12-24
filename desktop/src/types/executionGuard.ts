import type { ActiveOrder, ConditionalOrderView, Position } from "./api";

export interface FlattenSummary {
  positions: Position[];
  active_orders: ActiveOrder[];
  server_stops: ConditionalOrderView[];
  local_stops: ConditionalOrderView[];
}

export interface FlattenPreviewResult {
  preview: true;
  read_only: true;
  summary: FlattenSummary;
}

export interface FlattenExecutionResult {
  preview: false;
  status: "COMPLETED" | "PARTIAL_FAILURE";
  cancelled_order_ids: string[];
  cancelled_server_stop_ids: string[];
  cancelled_local_stop_ids: string[];
  closing_orders: Array<{ ticker: string; order_id: string; lots: number }>;
  failed: Array<{ stage: string; id: string; error: string }>;
}