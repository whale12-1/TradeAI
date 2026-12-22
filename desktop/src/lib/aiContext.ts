/** Unified Workspace AI Context contract (Stage 19B foundation for Stage 19C AI features). */

import { useMemo } from "react";

export type AiWorkspaceKind =
  | "trading"
  | "quik_table"
  | "bonds"
  | "analytics"
  | "autopilot"
  | "options"
  | "journal";

export interface WorkspaceAiContext {
  workspace: AiWorkspaceKind;
  activeTicker: string;
  summaryLine: string;
  quickPrompts: [string, string, string];
  selection?: WorkspaceAiSelection | null;
}

export type WorkspaceAiSelection =
  | {
      kind: "bond";
      secid: string;
      short_name: string;
      ytm_pct: string;
      g_spread_bps: number;
      duration_years: string;
    }
  | {
      kind: "options";
      underlying: string;
      expiry_date: string | null;
      atm_iv_pct: string | null;
      skew_25d_pct: string | null;
      legs_count: number;
      net_delta: string | null;
      net_theta: string | null;
      max_loss_rub: string | null;
    }
  | {
      kind: "forward_test";
      active_trading_days: number;
      target_days: number;
      fill_rate_pct: string | null;
      avg_slippage_bps: string | null;
      e2c_filtered_count: number;
    };

const WORKSPACE_QUICK_PROMPTS: Record<AiWorkspaceKind, (ticker: string) => [string, string, string]> = {
  trading: (ticker) => [
    `Разбери уровни и стакан ${ticker}`,
    `Оцени риск-менеджмент для входа по ${ticker}`,
    `Проверь режим рынка и новостной фон`,
  ],
  quik_table: (ticker) => [
    `Выдели лидеров по RVOL и обороту`,
    `Сравни волатильность ${ticker} со средним`,
    `Какие инструменты сейчас в тренде?`,
  ],
  bonds: (ticker) => [
    `Сравни ${ticker} с кривой G-Curve`,
    `Риск роста ставки ЦБ +2%`,
    `Оцени дюрацию и чистый купон после НДФЛ`,
  ],
  analytics: (ticker) => [
    `Разбери статистику и просадки по ${ticker}`,
    `Проверь устойчивость к 2× издержкам`,
    `Где основные утечки P&L?`,
  ],
  autopilot: () => [
    `Проверь статус форвард-теста`,
    `Сравни веса Risk Parity и тепло портфеля`,
    `Есть ли события E2C_FILTERED или Drift Guard?`,
  ],
  options: (ticker) => [
    `Оцени греки и хвостовой риск`,
    `Проверь IV Smile и перекос 25Δ Skew по ${ticker}`,
    `Что будет с позицией при сдвиге IV +5%?`,
  ],
  journal: (ticker) => [
    `Проанализируй дисциплину по последним сделкам`,
    `Сравни ручные сделки и автопилот по ${ticker}`,
    `Какие теги дают отрицательный R-multiple?`,
  ],
};

const WORKSPACE_LABEL_RU: Record<AiWorkspaceKind, string> = {
  trading: "График",
  quik_table: "Таблица",
  bonds: "Облигации",
  analytics: "Анализ",
  autopilot: "Автопилот",
  options: "Опционы",
  journal: "Журнал",
};

export interface BuildWorkspaceAiContextInput {
  workspace: string;
  activeTicker: string;
  summaryLine?: string | null;
  selection?: WorkspaceAiSelection | null;
}

export function normalizeAiWorkspaceKind(raw: string): AiWorkspaceKind {
  switch (raw) {
    case "quik_table":
    case "market_table":
      return "quik_table";
    case "bonds":
      return "bonds";
    case "analytics":
      return "analytics";
    case "autopilot":
      return "autopilot";
    case "options":
      return "options";
    case "journal":
      return "journal";
    default:
      return "trading";
  }
}

export function buildWorkspaceAiContext(input: BuildWorkspaceAiContextInput): WorkspaceAiContext {
  const workspace = normalizeAiWorkspaceKind(input.workspace);
  const ticker = (input.activeTicker || "SBER").toUpperCase();
  const label = WORKSPACE_LABEL_RU[workspace];
  const summaryLine = input.summaryLine?.trim() || `${label} · ${ticker}`;
  return {
    workspace,
    activeTicker: ticker,
    summaryLine,
    quickPrompts: WORKSPACE_QUICK_PROMPTS[workspace](ticker),
    selection: input.selection ?? null,
  };
}

export function useWorkspaceAiContext(
  workspace: string,
  activeTicker: string,
  summaryLine?: string | null,
  selection?: WorkspaceAiSelection | null,
): WorkspaceAiContext {
  return useMemo(
    () => buildWorkspaceAiContext({ workspace, activeTicker, summaryLine, selection }),
    [workspace, activeTicker, summaryLine, selection],
  );
}
