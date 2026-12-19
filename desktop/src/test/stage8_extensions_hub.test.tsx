import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ExtensionsHubModal } from "../components/ExtensionsHubModal";
import { ApiError } from "../lib/api";
import type { ModulesStatusResponse, PluginsListResponse, StorageUsageResponse } from "../types/api";

const mockApplyProfile = vi.fn();
const mockToggleModule = vi.fn();
const mockFetchStorageUsage = vi.fn();
const mockPurgeModuleStorage = vi.fn();
const mockUpdateModuleRetention = vi.fn();
const mockFetchPlugins = vi.fn();
const mockFetchPluginSource = vi.fn();
const mockRunPlugin = vi.fn();
const mockUpdatePluginSource = vi.fn();
const mockTogglePlugin = vi.fn();
const mockCreatePlugin = vi.fn();
const mockFetchModulesStatus = vi.fn();

vi.mock("../lib/api", async () => {
  const actual = await vi.importActual<typeof import("../lib/api")>("../lib/api");
  return {
    ...actual,
    applyModuleProfile: (...args: unknown[]) => mockApplyProfile(...args),
    toggleModule: (...args: unknown[]) => mockToggleModule(...args),
    fetchStorageUsage: (...args: unknown[]) => mockFetchStorageUsage(...args),
    purgeModuleStorage: (...args: unknown[]) => mockPurgeModuleStorage(...args),
    updateModuleRetention: (...args: unknown[]) => mockUpdateModuleRetention(...args),
    fetchPlugins: (...args: unknown[]) => mockFetchPlugins(...args),
    fetchPluginSource: (...args: unknown[]) => mockFetchPluginSource(...args),
    runPlugin: (...args: unknown[]) => mockRunPlugin(...args),
    updatePluginSource: (...args: unknown[]) => mockUpdatePluginSource(...args),
    togglePlugin: (...args: unknown[]) => mockTogglePlugin(...args),
    createPlugin: (...args: unknown[]) => mockCreatePlugin(...args),
    fetchModulesStatus: (...args: unknown[]) => mockFetchModulesStatus(...args),
  };
});

const SAMPLE_STATUS: ModulesStatusResponse = {
  modules: [
    {
      id: "intraday_micro",
      name_ru: "Интрадей 1m/5m/15m и микроструктура",
      description_ru: "VWAP, ORB, стакан и лента",
      category: "trading",
      default_enabled: true,
      enabled: true,
      copilot_tools: [
        "get_intraday_scanner",
        "get_microstructure_snapshot",
        "get_session_guard_status",
      ],
      copilot_tools_count: 3,
      ui_slots: ["sidebar.intraday"],
      storage_paths: ["market/candles_1m.parquet"],
      retention_days: 30,
      storage_bytes: 204800,
      storage_formatted: "200 КБ",
    },
    {
      id: "bonds_yield",
      name_ru: "Облигации ОФЗ / ВДО",
      description_ru: "Скринер YTM, НКД и купонов",
      category: "data",
      default_enabled: false,
      enabled: false,
      copilot_tools: ["get_bonds_screener"],
      copilot_tools_count: 1,
      ui_slots: ["workspace.bonds"],
      storage_paths: ["market/bonds_snapshot.parquet"],
      retention_days: 30,
      storage_bytes: 16384,
      storage_formatted: "16 КБ",
    },
  ],
  profiles: [
    {
      id: "bonds_investor",
      name_ru: "Облигации и Инвестор",
      description_ru: "Минимум записи на диск",
      enabled_modules: ["bonds_yield"],
      disk_level: "low",
      copilot_tools_count: 10,
    },
    {
      id: "quik_pro",
      name_ru: "QUIK Pro · Все модули",
      description_ru: "Все 7 модулей",
      enabled_modules: ["intraday_micro", "bonds_yield"],
      disk_level: "full",
      copilot_tools_count: 19,
    },
  ],
  active_profile: "quik_pro",
  broker_adapters: [
    {
      id: "paper",
      name_ru: "Paper Broker",
      status: "active",
      description_ru: "Виртуальный счёт",
    },
    {
      id: "tinvest",
      name_ru: "Т-Инвестиции",
      status: "configurable",
      description_ru: "Sandbox / Read-Only",
    },
  ],
  core_copilot_tools: ["get_portfolio_summary"],
  active_copilot_tools: ["get_portfolio_summary", "get_intraday_scanner"],
  active_copilot_tools_count: 16,
  total_copilot_tools_count: 19,
  total_storage_bytes: 221184,
  total_storage_formatted: "216 КБ",
};

const SAMPLE_STORAGE: StorageUsageResponse = {
  data_dir: "data",
  total_bytes: 221184,
  total_formatted: "216 КБ",
  total_files_count: 2,
  modules: [
    {
      module_id: "intraday_micro",
      name_ru: "Интрадей 1m/5m/15m",
      paths: ["market/candles_1m.parquet"],
      bytes: 204800,
      formatted: "200 КБ",
      files_count: 1,
      retention_days: 30,
      enabled: true,
    },
  ],
};

const SAMPLE_PLUGINS: PluginsListResponse = {
  count: 1,
  screener_badges: {},
  plugins: [
    {
      id: "vwap_zscore_monitor",
      filename: "vwap_zscore_monitor.py",
      name: "VWAP Z-Score Monitor",
      version: "1.0.0",
      author: "TradeCursor",
      description: "Расчёт VWAP и ±2σ",
      target_assets: ["stock"],
      permissions: ["read_market", "chart_overlay"],
      enabled: true,
      ast_valid: true,
      validation_errors: [],
      last_result: null,
    },
  ],
};

describe("ExtensionsHubModal", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockFetchStorageUsage.mockResolvedValue(SAMPLE_STORAGE);
    mockFetchPlugins.mockResolvedValue(SAMPLE_PLUGINS);
    mockFetchPluginSource.mockResolvedValue({
      id: "vwap_zscore_monitor",
      filename: "vwap_zscore_monitor.py",
      source: "def run(ctx, ticker='SBER'):\n    ctx.log('ok')\n",
      ast_valid: true,
      validation_errors: [],
    });
    mockFetchModulesStatus.mockResolvedValue(SAMPLE_STATUS);
  });

  afterEach(() => {
    cleanup();
  });

  it("applies a profile in one click and notifies parent", async () => {
    const nextStatus: ModulesStatusResponse = {
      ...SAMPLE_STATUS,
      active_profile: "bonds_investor",
      active_copilot_tools_count: 10,
    };
    mockApplyProfile.mockResolvedValue(nextStatus);
    const onModulesChanged = vi.fn();

    render(
      <ExtensionsHubModal
        open={true}
        initialTab="profiles"
        modulesStatus={SAMPLE_STATUS}
        activeTicker="SBER"
        onClose={vi.fn()}
        onModulesChanged={onModulesChanged}
      />,
    );

    fireEvent.click(screen.getByTestId("apply-profile-bonds_investor"));
    await waitFor(() => {
      expect(mockApplyProfile).toHaveBeenCalledWith("bonds_investor");
      expect(onModulesChanged).toHaveBeenCalledWith(nextStatus);
    });
  });

  it("toggles a module in the Modules & Brokers tab", async () => {
    mockToggleModule.mockResolvedValue(SAMPLE_STATUS);
    const onModulesChanged = vi.fn();

    render(
      <ExtensionsHubModal
        open={true}
        initialTab="modules"
        modulesStatus={SAMPLE_STATUS}
        activeTicker="SBER"
        onClose={vi.fn()}
        onModulesChanged={onModulesChanged}
      />,
    );

    expect(screen.getByText("Paper Broker")).toBeTruthy();
    fireEvent.click(screen.getByTestId("toggle-module-bonds_yield"));
    await waitFor(() => {
      expect(mockToggleModule).toHaveBeenCalledWith("bonds_yield", true);
    });
  });

  it("renders storage usage and purges module cache", async () => {
    mockPurgeModuleStorage.mockResolvedValue({
      module_id: "intraday_micro",
      freed_bytes: 204800,
      freed_formatted: "200 КБ",
      removed_files: 1,
      paths: ["market/candles_1m.parquet"],
    });

    render(
      <ExtensionsHubModal
        open={true}
        initialTab="storage"
        modulesStatus={SAMPLE_STATUS}
        activeTicker="SBER"
        onClose={vi.fn()}
        onModulesChanged={vi.fn()}
      />,
    );

    await waitFor(() => {
      expect(screen.getByTestId("storage-total-formatted").textContent).toContain("216 КБ");
    });

    fireEvent.click(screen.getByTestId("purge-storage-intraday_micro"));
    await waitFor(() => {
      expect(mockPurgeModuleStorage).toHaveBeenCalledWith("intraday_micro");
    });
  });

  it("runs a Python SDK plugin and displays AST block error on unsafe save", async () => {
    mockRunPlugin.mockResolvedValue({
      plugin_id: "vwap_zscore_monitor",
      status: "OK",
      elapsed_ms: 14,
      logs: ["SBER: VWAP 295.40, Z=+0.45"],
      overlays: [
        {
          plugin_id: "vwap_zscore_monitor",
          ticker: "SBER",
          label: "VWAP",
          price: "295.40",
          color: "#38bdf8",
          style: "dashed",
        },
      ],
      badges: [],
      draft_proposals: [],
      error: null,
      ran_at: "2026-12-20T00:00:00Z",
    });
    mockUpdatePluginSource.mockRejectedValue(
      new ApiError(400, "Запрещённый импорт: subprocess", {
        validation_errors: ["Запрещённый импорт: subprocess"],
      }),
    );
    const onPluginsChanged = vi.fn();

    render(
      <ExtensionsHubModal
        open={true}
        initialTab="sdk"
        modulesStatus={SAMPLE_STATUS}
        activeTicker="SBER"
        onClose={vi.fn()}
        onModulesChanged={vi.fn()}
        onPluginsChanged={onPluginsChanged}
      />,
    );

    await waitFor(() => {
      expect(screen.getByTestId("run-plugin-vwap_zscore_monitor")).toBeTruthy();
    });

    fireEvent.click(screen.getByTestId("run-plugin-vwap_zscore_monitor"));
    await waitFor(() => {
      expect(mockRunPlugin).toHaveBeenCalledWith("vwap_zscore_monitor", "SBER");
      expect(screen.getByTestId("sdk-output-console").textContent).toContain("SBER: VWAP 295.40");
      expect(onPluginsChanged).toHaveBeenCalled();
    });

    fireEvent.change(screen.getByTestId("sdk-code-editor"), {
      target: { value: "import subprocess\n" },
    });
    fireEvent.click(screen.getByTestId("save-plugin-source-btn"));
    await waitFor(() => {
      expect(screen.getByTestId("sdk-ast-status-pill").textContent).toBe("AST BLOCKED");
      expect(screen.getByTestId("sdk-output-console").textContent).toContain("subprocess");
    });
  });
});
