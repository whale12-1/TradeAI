import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useState } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { TopBar } from "../components/TopBar";
import { AutopilotView } from "../components/AutopilotView";
import { NotificationCenterDrawer } from "../components/notifications/NotificationCenterDrawer";
import { NewsIntelligencePanel } from "../components/news/NewsIntelligencePanel";
import type {
  NotificationInboxItem,
  NotificationInboxPreferences,
} from "../lib/notificationsInboxApi";
import type { NewsIntelSource, NewsStoryItem } from "../lib/newsIntelligenceApi";

const mockApi = vi.hoisted(() => ({
  fetchAutopilotStatus: vi.fn(),
  fetchBasisRadar: vi.fn(),
  fetchOptionsIvRadar: vi.fn(),
  deploySandboxFortsPreset: vi.fn(),
  deploySandboxNeoIntradayPreset: vi.fn(),
  deploySandboxBondsPreset: vi.fn(),
  fetchNewsStories: vi.fn(),
  fetchNewsIntelSources: vi.fn(),
  updateNewsIntelSources: vi.fn(),
  refreshNewsIntel: vi.fn(),
  seedDemoNewsIntel: vi.fn(),
}));

vi.mock("../lib/api", async (importOriginal) => {
  const mod = await importOriginal<typeof import("../lib/api")>();
  return {
    ...mod,
    fetchAutopilotStatus: mockApi.fetchAutopilotStatus,
    fetchBasisRadar: mockApi.fetchBasisRadar,
    fetchOptionsIvRadar: mockApi.fetchOptionsIvRadar,
    deploySandboxFortsPreset: mockApi.deploySandboxFortsPreset,
    deploySandboxNeoIntradayPreset: mockApi.deploySandboxNeoIntradayPreset,
    deploySandboxBondsPreset: mockApi.deploySandboxBondsPreset,
  };
});

vi.mock("../lib/newsIntelligenceApi", () => ({
  fetchNewsStories: mockApi.fetchNewsStories,
  fetchNewsIntelSources: mockApi.fetchNewsIntelSources,
  updateNewsIntelSources: mockApi.updateNewsIntelSources,
  refreshNewsIntel: mockApi.refreshNewsIntel,
  seedDemoNewsIntel: mockApi.seedDemoNewsIntel,
}));

vi.mock("../lib/forwardTelemetryApi", () => ({
  fetchForwardTelemetry: vi.fn().mockResolvedValue({
    as_of_utc: "2026-12-26T12:00:00Z",
    read_only: true,
    observed_forward_days: 0,
    execution_quality: {
      transactions_count: 0,
      observed_median_slippage_bps: null,
      observed_avg_latency_ms: null,
      observed_perp_basis_ann_pct: null,
      implied_daily_funding_bps: null,
      basis_snapshots_count: 0,
    },
    sleeves: [],
    per_bot: [],
    readiness: {
      min_forward_days: 0,
      target_forward_days: 14,
      min_forward_days_ok: false,
      min_trades: 0,
      target_trades: 15,
      min_trades_ok: false,
      slippage_ok: true,
      drift_guard_clean: true,
      ready_for_paper_review: false,
      items: [
        { key: "min_forward_days", label_ru: "Минимум 14 торговых дней (факт: 0)", ok: false },
      ],
    },
  }),
}));

const SAMPLE_INBOX_ITEM: NotificationInboxItem = {
  notif_id: "inb-1",
  ts_utc: "2026-12-26T12:00:00Z",
  category: "execution",
  priority: "P0",
  title: "Блокировка RiskEngine: SBER",
  body: "Превышен лимит позиции",
  ticker: "SBER",
  source_label: "RiskEngine",
  verification_status: null,
  action_target: { workspace_tab: "ws_trading", widget_type: "orders_stops", ticker: "SBER" },
  is_read: false,
};

const SAMPLE_PREFS: NotificationInboxPreferences = {
  dnd_enabled: false,
  categories: {
    execution: { in_app: true, toast: true, telegram: true, min_priority: "P2" },
    bots: { in_app: true, toast: true, telegram: true, min_priority: "P2" },
    alerts: { in_app: true, toast: true, telegram: false, min_priority: "P2" },
    news: { in_app: true, toast: false, telegram: false, min_priority: "P1" },
    system: { in_app: true, toast: false, telegram: false, min_priority: "P1" },
  },
};

const SAMPLE_STORIES: NewsStoryItem[] = [
  {
    story_id: "sty-1",
    canonical_title: "Сбербанк рекомендовал рекордные дивиденды 35,2 руб.",
    sanitized_summary: "Набсовет рекомендовал выплату.",
    primary_url: "https://www.moex.com/n1",
    primary_source_id: "moex_iss",
    primary_source_name: "MOEX ISS — Новости",
    tickers: ["SBER"],
    event_type: "DIVIDENDS",
    sentiment: "POSITIVE",
    verification_status: "OFFICIAL",
    credibility_multiplier: "1.00",
    novelty_multiplier: "1.00",
    reaction_multiplier: "1.25",
    taxonomy_base_score: "74.00",
    impact_score: "92.50",
    reaction_status: "MARKET_MOVING",
    reaction_ticker: "SBER",
    price_delta_pct: "2.15",
    price_delta_atr: "2.10",
    volume_spike_ratio: "3.40",
    sources_count: 3,
    first_seen_utc: "2026-12-26T12:00:00Z",
    last_seen_utc: "2026-12-26T12:05:00Z",
    sources: [
      {
        source_id: "moex_iss",
        source_name: "MOEX ISS — Новости",
        tier: 1,
        url: "https://www.moex.com/n1",
        title: "Сбербанк рекомендовал рекордные дивиденды 35,2 руб.",
        ts_published_utc: "2026-12-26T12:00:00Z",
      },
    ],
  },
  {
    story_id: "sty-2",
    canonical_title: "ЛУКОЙЛ утвердил байбэк",
    sanitized_summary: "Подтверждено ТАСС и РБК.",
    primary_url: "https://tass.ru/1",
    primary_source_id: "tass_econ",
    primary_source_name: "ТАСС — Экономика",
    tickers: ["LKOH"],
    event_type: "MNA_BUYBACK",
    sentiment: "POSITIVE",
    verification_status: "CORROBORATED",
    credibility_multiplier: "0.90",
    novelty_multiplier: "1.00",
    reaction_multiplier: "0.65",
    taxonomy_base_score: "70.00",
    impact_score: "40.95",
    reaction_status: "PRICED_IN",
    reaction_ticker: "LKOH",
    price_delta_pct: "0.10",
    price_delta_atr: "0.20",
    volume_spike_ratio: "0.95",
    sources_count: 2,
    first_seen_utc: "2026-12-26T11:30:00Z",
    last_seen_utc: "2026-12-26T11:35:00Z",
    sources: [],
  },
];

const SAMPLE_SOURCES: NewsIntelSource[] = [
  {
    id: "moex_iss",
    source_id: "moex_iss",
    name: "MOEX ISS — Новости",
    tier: 1,
    trust_weight: "1.00",
    source_type: "moex_iss",
    url: "https://iss.moex.com/iss/sitenews.json",
    enabled: true,
    is_builtin: true,
    telegram_slug: null,
    last_ok_utc: "2026-12-26T12:00:00Z",
    last_error: null,
    items_fetched: 12,
    latency_ms: 110,
  },
];

describe("Stage 30C — TopBar de-bloat & utility menu", () => {
  it("removes legacy preset switcher and AI Brief, exposes Bell badge and utility menu", () => {
    const onOpenNotifications = vi.fn();
    const onOpenSettings = vi.fn();
    const onDetachWindow = vi.fn();

    render(
      <TopBar
        portfolio={null}
        liveSummary={null}
        tradingHalted={false}
        killSwitchBusy={false}
        copilotOpen={false}
        onToggleKillSwitch={vi.fn()}
        unreadNotificationsCount={4}
        hasP0Unread
        onOpenNotifications={onOpenNotifications}
        onOpenSettings={onOpenSettings}
        onDetachWindow={onDetachWindow}
      />,
    );

    expect(screen.queryByTestId("terminal-preset-switcher")).not.toBeInTheDocument();
    expect(screen.queryByTestId("open-daily-brief")).not.toBeInTheDocument();

    const badge = screen.getByTestId("topbar-notifications-badge");
    expect(badge).toHaveTextContent("4");
    fireEvent.click(screen.getByTestId("topbar-notifications-btn"));
    expect(onOpenNotifications).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByTestId("topbar-utility-menu-btn"));
    expect(screen.getByTestId("topbar-utility-menu")).toBeInTheDocument();
    fireEvent.click(screen.getByText("Настройки уведомлений и хоткеев"));
    expect(onOpenSettings).toHaveBeenCalledTimes(1);
  });
});

describe("Stage 30C — NotificationCenterDrawer", () => {
  it.each(["close button", "Escape", "outside pointer"])("dismisses via %s without blocking workspace clicks", (method) => {
    const selectWorkspace = vi.fn();
    function Harness() {
      const [open, setOpen] = useState(true);
      return <>
        <button onClick={selectWorkspace}>Workspace</button>
        <NotificationCenterDrawer open={open} items={[]} unreadCount={0}
          unreadByCategory={{ execution: 0, bots: 0, alerts: 0, news: 0, system: 0 }}
          preferences={null} categoryFilter="all" onlyMyTickers={false}
          onClose={() => setOpen(false)} onChangeCategory={vi.fn()} onToggleOnlyMyTickers={vi.fn()}
          onMarkAllRead={vi.fn()} onSelectItem={vi.fn()} onToggleDnd={vi.fn()} onUpdateCategoryPref={vi.fn()} />
      </>;
    }
    render(<Harness />);
    const drawer = screen.getByTestId("notification-center-drawer");
    const workspace = screen.getByRole("button", { name: "Workspace" });
    fireEvent.pointerDown(drawer);
    expect(drawer).toBeInTheDocument();
    expect(screen.getByTestId("notification-center-backdrop")).toHaveClass("pointer-events-none");
    const downstream = vi.fn();
    window.addEventListener("keydown", downstream);
    try {
      if (method === "close button") fireEvent.click(screen.getByTestId("notif-drawer-close-btn"));
      if (method === "Escape") {
        fireEvent.keyDown(drawer, { key: "Escape" });
        expect(downstream).not.toHaveBeenCalled();
      }
      if (method === "outside pointer") fireEvent.pointerDown(workspace);
      expect(drawer).not.toBeInTheDocument();
      fireEvent.click(workspace);
      expect(selectWorkspace).toHaveBeenCalledTimes(1);
      fireEvent.keyDown(window, { key: "Escape" });
      expect(downstream).toHaveBeenCalledTimes(1);
    } finally {
      window.removeEventListener("keydown", downstream);
    }
  });

  it("supports mark-all-read, DND toggle, category filter, and item navigation", () => {
    const onMarkAllRead = vi.fn();
    const onToggleDnd = vi.fn();
    const onChangeCategory = vi.fn();
    const onSelectItem = vi.fn();

    render(
      <NotificationCenterDrawer
        open
        items={[SAMPLE_INBOX_ITEM]}
        unreadCount={1}
        unreadByCategory={{ execution: 1, bots: 0, alerts: 0, news: 0, system: 0 }}
        preferences={SAMPLE_PREFS}
        categoryFilter="all"
        onlyMyTickers={false}
        onChangeCategory={onChangeCategory}
        onToggleOnlyMyTickers={vi.fn()}
        onClose={vi.fn()}
        onMarkAllRead={onMarkAllRead}
        onSelectItem={onSelectItem}
        onToggleDnd={onToggleDnd}
        onUpdateCategoryPref={vi.fn()}
      />,
    );

    fireEvent.click(screen.getByTestId("notif-dnd-toggle"));
    expect(onToggleDnd).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByTestId("notif-filter-execution"));
    expect(onChangeCategory).toHaveBeenCalledWith("execution");

    fireEvent.click(screen.getByTestId("notif-mark-all-read-btn"));
    expect(onMarkAllRead).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByTestId("notif-inbox-item"));
    expect(onSelectItem).toHaveBeenCalledWith(SAMPLE_INBOX_ITEM);
  });
});

describe("Stage 30C — NewsIntelligencePanel", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockApi.fetchNewsStories.mockResolvedValue({
      items: SAMPLE_STORIES,
      total_count: 2,
      limit: 60,
      offset: 0,
    });
    mockApi.fetchNewsIntelSources.mockResolvedValue({
      sources: SAMPLE_SOURCES,
      count: 1,
    });
    mockApi.updateNewsIntelSources.mockResolvedValue({
      sources: SAMPLE_SOURCES,
      count: 1,
    });
  });

  it("renders verified stories with credibility/impact/reaction pills and sources TG input", async () => {
    render(<NewsIntelligencePanel activeTicker="SBER" onSelectTicker={vi.fn()} />);

    const cards = await screen.findAllByTestId("news-story-card");
    expect(cards).toHaveLength(2);
    expect(screen.getByText("ОФИЦИАЛЬНО")).toBeInTheDocument();
    expect(screen.getByText("ПОДТВЕРЖДЕНО · 2")).toBeInTheDocument();
    expect(screen.getByText(/ДВИГАЕТ РЫНОК/)).toBeInTheDocument();
    expect(screen.getByText("В ЦЕНЕ")).toBeInTheDocument();

    // Default Hide Rumors is ON
    expect(mockApi.fetchNewsStories).toHaveBeenCalledWith(
      expect.objectContaining({ hide_rumors: true }),
      expect.anything(),
    );

    // Toggle Hide Rumors OFF
    fireEvent.click(screen.getByTestId("news-hide-rumors-toggle"));
    await waitFor(() =>
      expect(mockApi.fetchNewsStories).toHaveBeenCalledWith(
        expect.objectContaining({ hide_rumors: false }),
        expect.anything(),
      ),
    );

    // Open Sources manager and submit a TG slug
    fireEvent.click(screen.getByTestId("news-sources-toggle-btn"));
    expect(await screen.findByTestId("news-sources-panel")).toBeInTheDocument();
    fireEvent.change(screen.getByTestId("news-tg-slug-input"), {
      target: { value: "@moex_pulse" },
    });
    fireEvent.click(screen.getByTestId("news-tg-add-btn"));
    await waitFor(() =>
      expect(mockApi.updateNewsIntelSources).toHaveBeenCalledWith({
        add_telegram_slugs: ["@moex_pulse"],
      }),
    );
  });
});

describe("Stage 30C — AutopilotView preset de-bloat", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockApi.fetchAutopilotStatus.mockResolvedValue({
      autopilot_paused: false,
      uptime_sec: 120,
      cycles_count: 5,
      active_bots_count: 0,
      last_cycle_at: null,
      bots: [],
      recent_events: [],
    });
    mockApi.fetchBasisRadar.mockResolvedValue({ pairs: [] });
    mockApi.fetchOptionsIvRadar.mockResolvedValue({ underlyings: [] });
  });

  it("moves legacy preset buttons into the single Presets dropdown", async () => {
    await act(async () => {
      render(<AutopilotView brokerMode="paper" killSwitchActive={false} />);
    });
    await screen.findByTestId("autopilot-presets-dropdown-btn");

    // Not rendered standalone before opening dropdown
    expect(screen.queryByTestId("autopilot-deploy-neo-preset-btn")).not.toBeInTheDocument();
    expect(screen.queryByTestId("autopilot-deploy-bonds-preset-btn")).not.toBeInTheDocument();
    expect(screen.queryByTestId("autopilot-deploy-preset-btn")).not.toBeInTheDocument();

    // All three exist inside the dropdown
    fireEvent.click(screen.getByTestId("autopilot-presets-dropdown-btn"));
    expect(screen.getByTestId("autopilot-deploy-neo-preset-btn")).toBeInTheDocument();
    expect(screen.getByTestId("autopilot-deploy-bonds-preset-btn")).toBeInTheDocument();
    expect(screen.getByTestId("autopilot-deploy-preset-btn")).toBeInTheDocument();
  });
});
