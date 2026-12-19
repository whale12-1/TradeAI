import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { CommandPalette } from "../components/CommandPalette";
import { LeftSidebar } from "../components/LeftSidebar";
import { TopBar } from "../components/TopBar";
import { WorkspaceBar } from "../components/WorkspaceBar";
import type { ProfilePreset, Quote, UserWorkspace } from "../types/api";

const QUOTES: Quote[] = [
  {
    ticker: "SBER",
    name: "Сбербанк",
    sector: "Финансы",
    lot_size: 10,
    last_price: "285.40",
    prev_close: "282.00",
    change_abs: "3.40",
    change_pct: "1.21",
    volume: "1234567",
    updated_at: "2026-12-19T12:00:00Z",
    is_index: false,
    asset_class: "stock",
    board: "TQBR",
  },
];

const WORKSPACES: UserWorkspace[] = [
  {
    id: "ws_trading",
    name: "Торговый",
    description: "Классический терминал",
    view_type: "trading",
    layout: {},
    is_default: true,
    sort_order: 0,
    created_at: "",
    updated_at: "",
  },
  {
    id: "ws_quik_table",
    name: "Таблица торгов",
    description: "QUIK скринер",
    view_type: "quik_table",
    layout: {},
    is_default: true,
    sort_order: 1,
    created_at: "",
    updated_at: "",
  },
  {
    id: "ws_bonds",
    name: "Облигации",
    description: "ОФЗ и ВДО",
    view_type: "bonds",
    layout: {},
    is_default: true,
    sort_order: 2,
    created_at: "",
    updated_at: "",
  },
  {
    id: "ws_analytics",
    name: "Анализ и ML",
    description: "X-Ray и ML",
    view_type: "analytics",
    layout: {},
    is_default: true,
    sort_order: 3,
    created_at: "",
    updated_at: "",
  },
];

const PROFILES: ProfilePreset[] = [
  {
    id: "intraday_pro",
    name_ru: "Интрадей",
    description_ru: "Микроструктура и новости",
    enabled_modules: ["intraday_micro", "news_blackbox"],
    disk_level: "medium",
  },
  {
    id: "quik_pro",
    name_ru: "QUIK Pro",
    description_ru: "Таблица торгов, облигации, условные заявки",
    enabled_modules: ["market_table", "bonds_yield", "conditional_orders"],
    disk_level: "low",
  },
];

describe("Stage 8: WorkspaceBar", () => {
  it("renders all 4 default tabs and opens profiles modal via badge", () => {
    const onSelect = vi.fn();
    const onOpenProfiles = vi.fn();

    render(
      <WorkspaceBar
        workspaces={WORKSPACES}
        activeWorkspaceId="ws_trading"
        enabledModules={["intraday_micro", "market_table", "bonds_yield", "ml_xray"]}
        activeProfileId="quik_pro"
        profiles={PROFILES}
        onSelectWorkspace={onSelect}
        onCreateWorkspace={vi.fn()}
        onDeleteWorkspace={vi.fn()}
        onOpenProfilesModal={onOpenProfiles}
      />,
    );

    expect(screen.getByTestId("workspace-tab-ws_trading")).toBeInTheDocument();
    expect(screen.getByTestId("workspace-tab-ws_quik_table")).toBeInTheDocument();
    expect(screen.getByTestId("workspace-tab-ws_bonds")).toBeInTheDocument();
    expect(screen.getByTestId("workspace-tab-ws_analytics")).toBeInTheDocument();

    fireEvent.click(screen.getByTestId("workspace-tab-ws_bonds"));
    expect(onSelect).toHaveBeenCalledWith("ws_bonds");

    const badge = screen.getByTestId("workspace-profile-badge");
    expect(badge).toHaveTextContent("Профиль: QUIK Pro");
    fireEvent.click(badge);
    expect(onOpenProfiles).toHaveBeenCalledTimes(1);
  });

  it("hides default tabs whose module is disabled while keeping custom workspaces visible", () => {
    const customWs: UserWorkspace = {
      id: "ws_custom_1",
      name: "Мой стол",
      description: "Пользовательский",
      view_type: "bonds",
      layout: {},
      is_default: false,
      sort_order: 10,
      created_at: "",
      updated_at: "",
    };
    const onDelete = vi.fn();

    render(
      <WorkspaceBar
        workspaces={[...WORKSPACES, customWs]}
        activeWorkspaceId="ws_trading"
        enabledModules={["intraday_micro"]}
        activeProfileId="intraday_pro"
        profiles={PROFILES}
        onSelectWorkspace={vi.fn()}
        onCreateWorkspace={vi.fn()}
        onDeleteWorkspace={onDelete}
        onOpenProfilesModal={vi.fn()}
      />,
    );

    expect(screen.getByTestId("workspace-tab-ws_trading")).toBeInTheDocument();
    expect(screen.queryByTestId("workspace-tab-ws_quik_table")).not.toBeInTheDocument();
    expect(screen.queryByTestId("workspace-tab-ws_bonds")).not.toBeInTheDocument();
    expect(screen.queryByTestId("workspace-tab-ws_analytics")).not.toBeInTheDocument();
    expect(screen.getByTestId("workspace-tab-ws_custom_1")).toBeInTheDocument();

    fireEvent.click(screen.getByTestId("workspace-delete-ws_custom_1"));
    expect(onDelete).toHaveBeenCalledWith("ws_custom_1");
  });

  it("creates a custom workspace via + Стол popover", async () => {
    const onCreate = vi.fn().mockResolvedValue(undefined);

    render(
      <WorkspaceBar
        workspaces={WORKSPACES}
        activeWorkspaceId="ws_trading"
        enabledModules={null}
        activeProfileId={null}
        profiles={PROFILES}
        onSelectWorkspace={vi.fn()}
        onCreateWorkspace={onCreate}
        onDeleteWorkspace={vi.fn()}
        onOpenProfilesModal={vi.fn()}
      />,
    );

    fireEvent.click(screen.getByTestId("workspace-add-btn"));
    expect(screen.getByTestId("workspace-create-popover")).toBeInTheDocument();

    fireEvent.change(screen.getByTestId("workspace-name-input"), {
      target: { value: "Скальпинг FORTS" },
    });
    fireEvent.change(screen.getByTestId("workspace-viewtype-select"), {
      target: { value: "quik_table" },
    });
    fireEvent.click(screen.getByTestId("workspace-create-submit"));

    await waitFor(() => {
      expect(onCreate).toHaveBeenCalledWith({
        name: "Скальпинг FORTS",
        view_type: "quik_table",
      });
    });
    expect(screen.queryByTestId("workspace-create-popover")).not.toBeInTheDocument();
  });
});

describe("Stage 8: LeftSidebar intraday module gating", () => {
  it("hides В игре tab and switches away from scanner when intradayEnabled=false", () => {
    const { rerender } = render(
      <LeftSidebar
        quotes={QUOTES}
        portfolio={null}
        brokerMode="paper"
        activeTicker="SBER"
        resetBusy={false}
        onSelectTicker={vi.fn()}
        onResetPaper={vi.fn()}
        intradayEnabled={true}
      />,
    );

    const scannerTab = screen.getByTestId("sidebar-tab-scanner");
    expect(scannerTab).toBeInTheDocument();
    fireEvent.click(scannerTab);
    expect(screen.getByTestId("scanner-view")).toBeInTheDocument();

    rerender(
      <LeftSidebar
        quotes={QUOTES}
        portfolio={null}
        brokerMode="paper"
        activeTicker="SBER"
        resetBusy={false}
        onSelectTicker={vi.fn()}
        onResetPaper={vi.fn()}
        intradayEnabled={false}
      />,
    );

    expect(screen.queryByTestId("sidebar-tab-scanner")).not.toBeInTheDocument();
    expect(screen.queryByTestId("scanner-view")).not.toBeInTheDocument();
    expect(screen.getByTestId("watchlist-list")).toBeInTheDocument();
  });
});

describe("Stage 8: TopBar modules button", () => {
  it("renders Модули 4/7 button and triggers onOpenExtensionsHub", () => {
    const onOpenExtensionsHub = vi.fn();

    render(
      <TopBar
        brokerMode="paper"
        portfolio={null}
        liveSummary={null}
        hardware={null}
        tradingHalted={false}
        killSwitchBusy={false}
        wsConnected={true}
        copilotOpen={true}
        onOpenConnectModal={vi.fn()}
        onToggleKillSwitch={vi.fn()}
        onFocusModelHub={vi.fn()}
        activeModulesCount={4}
        totalModulesCount={7}
        onOpenExtensionsHub={onOpenExtensionsHub}
      />,
    );

    const btn = screen.getByTestId("topbar-modules-btn");
    expect(btn).toBeInTheDocument();
    expect(btn).toHaveTextContent("Модули 4/7");

    fireEvent.click(btn);
    expect(onOpenExtensionsHub).toHaveBeenCalledTimes(1);
  });
});

describe("Stage 8: CommandPalette profiles, workspaces & Extensions Hub", () => {
  it("lists profile, workspace, and Extensions Hub commands and executes callbacks", () => {
    const onClose = vi.fn();
    const onApplyProfile = vi.fn();
    const onSelectWorkspace = vi.fn();
    const onOpenExtensionsHub = vi.fn();

    render(
      <CommandPalette
        open={true}
        onClose={onClose}
        quotes={QUOTES}
        activeTicker="SBER"
        activeTimeframe="1d"
        showVwap={true}
        showOrb={true}
        tradingHalted={false}
        brokerMode="paper"
        onSelectTicker={vi.fn()}
        onSelectTimeframe={vi.fn()}
        onToggleVwap={vi.fn()}
        onToggleOrb={vi.fn()}
        onRefreshMoex={vi.fn()}
        onOpenModelHub={vi.fn()}
        onCancelAllOrders={vi.fn()}
        onExportLora={vi.fn()}
        onToggleKillSwitch={vi.fn()}
        onResetPaper={vi.fn()}
        profiles={PROFILES}
        workspaces={WORKSPACES}
        activeProfileId="intraday_pro"
        activeWorkspaceId="ws_trading"
        onApplyProfile={onApplyProfile}
        onSelectWorkspace={onSelectWorkspace}
        onOpenExtensionsHub={onOpenExtensionsHub}
      />,
    );

    expect(screen.getByTestId("command-item-action-extensions-modules")).toBeInTheDocument();
    expect(screen.getByTestId("command-item-action-extensions-storage")).toBeInTheDocument();
    expect(screen.getByTestId("command-item-action-extensions-sdk")).toBeInTheDocument();
    expect(screen.getByTestId("command-item-profile-quik_pro")).toBeInTheDocument();
    expect(screen.getByTestId("command-item-workspace-ws_bonds")).toBeInTheDocument();

    fireEvent.click(screen.getByTestId("command-item-profile-quik_pro"));
    expect(onApplyProfile).toHaveBeenCalledWith("quik_pro");
    expect(onClose).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByTestId("command-item-workspace-ws_bonds"));
    expect(onSelectWorkspace).toHaveBeenCalledWith("ws_bonds");

    fireEvent.click(screen.getByTestId("command-item-action-extensions-sdk"));
    expect(onOpenExtensionsHub).toHaveBeenCalledWith("sdk");
  });
});
