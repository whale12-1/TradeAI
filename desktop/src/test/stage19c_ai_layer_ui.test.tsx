import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { DailyBriefModal } from "../components/ai/DailyBriefModal";
import { JournalAiReviewCard } from "../components/ai/JournalAiReviewCard";
import { PreTradeCoachBanner } from "../components/ai/PreTradeCoachBanner";

const apiMocks = vi.hoisted(() => ({
  fetchPreTradeCoach: vi.fn(),
  fetchStage19cJournalReview: vi.fn(),
  fetchDailyBrief: vi.fn(),
}));

vi.mock("../lib/api", async () => ({
  ...(await vi.importActual<typeof import("../lib/api")>("../lib/api")),
  ...apiMocks,
}));

describe("Stage 19C Native AI UI", () => {
  beforeEach(() => {
    apiMocks.fetchPreTradeCoach.mockReset();
    apiMocks.fetchStage19cJournalReview.mockReset();
    apiMocks.fetchDailyBrief.mockReset();
  });

  it("renders deterministic pre-trade warnings and read-only safety label", async () => {
    apiMocks.fetchPreTradeCoach.mockResolvedValue({
      verdict: "HIGH_RISK",
      score: 90,
      warnings: [{ code: "NO_STOP", message: "Нет корректного защитного стопа." }],
      summary: "Обнаружено предупреждений: 1.",
      source: "deterministic",
      execution_blocked: true,
      as_of: "2026-12-22T10:00:00Z",
      data_issues: [],
    });
    render(<PreTradeCoachBanner request={{ ticker: "SBER", side: "buy", quantity: "10" }} />);
    expect(await screen.findByText(/HIGH_RISK/)).toBeInTheDocument();
    expect(screen.getByText(/Нет корректного защитного стопа/)).toBeInTheDocument();
    expect(screen.getByText(/исполнение заблокировано/)).toBeInTheDocument();
  });

  it("renders manual versus autopilot journal metrics", async () => {
    apiMocks.fetchStage19cJournalReview.mockResolvedValue({
      comparison: {
        MANUAL: { closed_trades: 4, winrate: "50.00", profit_factor: "1.20", avg_r: "0.40", net_pnl_rub: "1200.00" },
        AUTOPILOT: { closed_trades: 6, winrate: "66.67", profit_factor: "1.80", avg_r: "0.70", net_pnl_rub: "3500.00" },
      },
      tag_breakdown: [], commission_drag_pct: "3.00", max_loss_streak: 2,
      insights: ["Лучший источник по net P&L: AUTOPILOT."], action_items: [],
      summary: "Проанализировано закрытых сделок: 10.", source: "deterministic",
      execution_blocked: true, as_of: "2026-12-22T10:00:00Z", data_issues: [],
    });
    render(<JournalAiReviewCard />);
    expect(await screen.findByText("MANUAL")).toBeInTheDocument();
    expect(screen.getByText("AUTOPILOT")).toBeInTheDocument();
    expect(screen.getByText(/Лучший источник/)).toBeInTheDocument();
  });

  it("opens a daily brief and closes without any execution control", async () => {
    apiMocks.fetchDailyBrief.mockResolvedValue({
      terminal: { mode: "paper", account_id: "paper", total_equity_rub: "1000000.00", daily_pnl_rub: "2500.00", kill_switch_active: false, process_rss_mb: 420 },
      autopilot: { active_bots_count: 3, allocation_mode: "equal", target_annual_vol_pct: "15.00", cash_overlay_enabled: true },
      forward_test: { active_trading_days: 8, target_days: 20, fill_rate_pct: "75.00", avg_slippage_bps: "2.10", e2c_filtered_count: 4 },
      iv_radar: [], basis_radar: [], top_ofz: [{ secid: "SU26248RMFS3", short_name: "ОФЗ 26248", g_spread_bps: 120 }],
      alerts: { active: [], triggered_24h: [] }, highlights: ["Kill Switch: OFF."],
      summary: "Детерминированный бриф терминала сформирован.", source: "deterministic",
      execution_blocked: true, as_of: "2026-12-22T10:00:00Z", data_issues: [],
    });
    const onClose = vi.fn();
    render(<DailyBriefModal open onClose={onClose} />);
    expect(await screen.findByText("Утренний AI-бриф")).toBeInTheDocument();
    expect(screen.getByText("Forward 8/20")).toBeInTheDocument();
    expect(screen.queryByText(/Исполнить|Подтвердить заявку/)).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button"));
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1));
  });
});