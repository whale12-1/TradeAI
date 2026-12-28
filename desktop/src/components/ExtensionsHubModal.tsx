import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import {
  Activity,
  AlertTriangle,
  Boxes,
  Check,
  CheckCircle2,
  Code2,
  Globe,
  HardDrive,
  Layers,
  Loader2,
  Play,
  Plus,
  RefreshCw,
  Save,
  ShieldCheck,
  Sparkles,
  Trash2,
  X,
} from "lucide-react";
import {
  ApiError,
  applyModuleProfile,
  createPlugin,
  fetchModulesStatus,
  fetchPlugins,
  fetchPluginSource,
  fetchStorageUsage,
  purgeModuleStorage,
  runPlugin,
  toggleModule,
  togglePlugin,
  updateModuleRetention,
  updatePluginSource,
} from "../lib/api";
import type {
  BrokerAdapterInfo,
  ModuleCategory,
  ModuleItemStatus,
  ModulesStatusResponse,
  PluginRunResult,
  PluginSummary,
  ProfilePreset,
  StorageModuleUsage,
  StorageUsageResponse,
} from "../types/api";

export type ExtensionsHubTab =
  | "profiles"
  | "modules"
  | "storage"
  | "sdk"
  | "proxy"
  | "diagnostics"
  | "mcp";

// Stage 22-2B secondary surfaces stay out of the hub's startup chunk.
const ProxySettingsSection = lazy(() =>
  import("./settings/ProxySettingsSection").then((module) => ({
    default: module.ProxySettingsSection,
  })),
);
const DiagnosticsSection = lazy(() =>
  import("./settings/DiagnosticsSection").then((module) => ({
    default: module.DiagnosticsSection,
  })),
);
const McpServerSection = lazy(() =>
  import("./settings/McpServerSection").then((module) => ({
    default: module.McpServerSection,
  })),
);

export interface ExtensionsHubModalProps {
  open: boolean;
  initialTab?: ExtensionsHubTab;
  modulesStatus: ModulesStatusResponse | null;
  activeTicker: string;
  onClose: () => void;
  onModulesChanged: (next: ModulesStatusResponse) => void;
  onPluginsChanged?: () => void;
}

const CATEGORY_LABELS: Record<ModuleCategory, { label: string; className: string }> = {
  trading: {
    label: "Торговля",
    className: "border-emerald-500/30 bg-emerald-500/10 text-emerald-300",
  },
  data: {
    label: "Данные",
    className: "border-blue-500/25 bg-[#3B82F6]/[0.12] text-blue-400",
  },
  analytics: {
    label: "Аналитика / ML",
    className: "border-violet-500/30 bg-violet-500/10 text-violet-300",
  },
  quik: {
    label: "QUIK",
    className: "border-white/[0.12] bg-white/[0.08] text-[#FAFAFA]",
  },
  automation: {
    label: "SDK / Авто",
    className: "border-amber-500/30 bg-amber-500/10 text-amber-300",
  },
};

const BROKER_STATUS_META: Record<string, { label: string; className: string }> = {
  active: {
    label: "Активен",
    className: "border-emerald-500/35 bg-emerald-500/12 text-emerald-300",
  },
  configurable: {
    label: "Готов к подключению",
    className: "border-blue-500/25 bg-[#3B82F6]/[0.12] text-blue-400",
  },
  roadmap: {
    label: "В дорожной карте",
    className: "border-white/[0.08] bg-white/[0.06] text-[#A1A1AA]",
  },
};

const STORAGE_BAR_COLORS = [
  "bg-white/[0.08]",
  "bg-[#3B82F6]/[0.12]",
  "bg-violet-400",
  "bg-emerald-400",
  "bg-amber-400",
  "bg-rose-400",
  "bg-white/[0.08]",
];

function buildStarterPluginSource(pluginId: string): string {
  const safeId = pluginId || "custom_signal";
  return `"""Пользовательский плагин TradeCursor Python SDK."""

from __future__ import annotations

from decimal import Decimal
from src.plugins.sdk import PluginContext, PluginMeta

META = PluginMeta(
    id="${safeId}",
    name="${safeId}",
    version="1.0.0",
    author="User",
    description="Пользовательский индикатор и бейдж для таблицы торгов.",
    target_assets=("stock", "futures"),
    permissions=("read_market", "chart_overlay", "screener_column"),
)


def run(ctx: PluginContext, ticker: str = "SBER") -> None:
    candles = ctx.get_candles(ticker, timeframe="1h", limit=20)
    if not candles:
        ctx.log(f"{ticker}: свечи не найдены")
        return
    last_close = Decimal(str(candles[-1]["close"]))
    ctx.add_overlay(f"{META.id} · {last_close}", last_close, color="#3B82F6", style="dashed", ticker=ticker)
    ctx.set_screener_badge(ticker, "SDK", f"{last_close}", tone="info")
    ctx.log(f"{ticker}: обработано {len(candles)} свечей, последняя цена {last_close}")
`;
}

function extractErrorMessage(err: unknown, fallback: string): string {
  if (err instanceof ApiError) {
    if (err.data && typeof err.data === "object") {
      const dataObj = err.data as Record<string, unknown>;
      if (Array.isArray(dataObj.validation_errors) && dataObj.validation_errors.length > 0) {
        return dataObj.validation_errors.map(String).join("; ");
      }
      if (
        dataObj.detail &&
        typeof dataObj.detail === "object" &&
        Array.isArray((dataObj.detail as Record<string, unknown>).validation_errors)
      ) {
        return ((dataObj.detail as Record<string, unknown>).validation_errors as unknown[])
          .map(String)
          .join("; ");
      }
    }
    return err.message || fallback;
  }
  if (err instanceof Error && err.message) {
    return err.message;
  }
  return fallback;
}

function getProfileDiskLabel(profile: ProfilePreset): { label: string; className: string } {
  const hasIntraday = profile.enabled_modules.includes("intraday_micro");
  const hasMl = profile.enabled_modules.includes("ml_xray");
  if (!hasIntraday && !hasMl) {
    return {
      label: "Диск: минимальный",
      className: "border-emerald-500/30 bg-emerald-500/10 text-emerald-300",
    };
  }
  if (hasIntraday && hasMl) {
    return {
      label: "Диск: полный",
      className: "border-amber-500/30 bg-amber-500/10 text-amber-300",
    };
  }
  return {
    label: "Диск: умеренный",
    className: "border-blue-500/25 bg-[#3B82F6]/[0.12] text-blue-400",
  };
}

export function ExtensionsHubModal({
  open,
  initialTab = "profiles",
  modulesStatus,
  activeTicker,
  onClose,
  onModulesChanged,
  onPluginsChanged,
}: ExtensionsHubModalProps) {
  const [activeTab, setActiveTab] = useState<ExtensionsHubTab>(initialTab);
  const [localStatus, setLocalStatus] = useState<ModulesStatusResponse | null>(modulesStatus);
  const [busyKey, setBusyKey] = useState<string | null>(null);
  const [bannerError, setBannerError] = useState<string | null>(null);
  const [bannerNotice, setBannerNotice] = useState<string | null>(null);

  // Storage state
  const [storage, setStorage] = useState<StorageUsageResponse | null>(null);
  const [storageLoading, setStorageLoading] = useState(false);
  const [retentionDrafts, setRetentionDrafts] = useState<Record<string, string>>({});

  // Python SDK state
  const [plugins, setPlugins] = useState<PluginSummary[]>([]);
  const [pluginsLoading, setPluginsLoading] = useState(false);
  const [selectedPluginId, setSelectedPluginId] = useState<string | null>(null);
  const [editorSource, setEditorSource] = useState("");
  const [sourceLoading, setSourceLoading] = useState(false);
  const [sourceAstValid, setSourceAstValid] = useState(true);
  const [sourceErrors, setSourceErrors] = useState<string[]>([]);
  const [lastRunResult, setLastRunResult] = useState<PluginRunResult | null>(null);
  const [sdkConsoleError, setSdkConsoleError] = useState<string | null>(null);
  const [showCreateForm, setShowCreateForm] = useState(false);
  const [newPluginId, setNewPluginId] = useState("");

  useEffect(() => {
    if (open) {
      setActiveTab(initialTab);
      setBannerError(null);
      setBannerNotice(null);
    }
  }, [open, initialTab]);

  useEffect(() => {
    if (modulesStatus) {
      setLocalStatus(modulesStatus);
    }
  }, [modulesStatus]);

  useEffect(() => {
    if (!open) {
      return;
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        onClose();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, onClose]);

  const effectiveStatus = localStatus ?? modulesStatus;
  const selectedPluginIdRef = useRef<string | null>(selectedPluginId);
  selectedPluginIdRef.current = selectedPluginId;
  const hasEffectiveStatus = effectiveStatus !== null;
  const mountedRef = useRef(true);
  const modulesAbortRef = useRef<AbortController | null>(null);
  const storageAbortRef = useRef<AbortController | null>(null);
  const pluginsAbortRef = useRef<AbortController | null>(null);
  const sourceAbortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      modulesAbortRef.current?.abort();
      storageAbortRef.current?.abort();
      pluginsAbortRef.current?.abort();
      sourceAbortRef.current?.abort();
    };
  }, []);

  const refreshModules = useCallback(async () => {
    modulesAbortRef.current?.abort();
    const controller = new AbortController();
    modulesAbortRef.current = controller;
    try {
      const next = await fetchModulesStatus(controller.signal);
      if (controller.signal.aborted || !mountedRef.current) return;
      setLocalStatus(next);
      onModulesChanged(next);
    } catch (err) {
      if (!controller.signal.aborted && mountedRef.current) {
        setBannerError(extractErrorMessage(err, "Не удалось загрузить статус модулей"));
      }
    }
  }, [onModulesChanged]);

  const loadStorage = useCallback(async () => {
    storageAbortRef.current?.abort();
    const controller = new AbortController();
    storageAbortRef.current = controller;
    setStorageLoading(true);
    try {
      const usage = await fetchStorageUsage(controller.signal);
      if (controller.signal.aborted || !mountedRef.current) return;
      setStorage(usage);
      const drafts: Record<string, string> = {};
      for (const m of usage.modules) {
        drafts[m.module_id] = String(m.retention_days);
      }
      setRetentionDrafts(drafts);
    } catch (err) {
      if (!controller.signal.aborted && mountedRef.current) {
        setBannerError(extractErrorMessage(err, "Не удалось получить статистику хранилища"));
      }
    } finally {
      if (!controller.signal.aborted && mountedRef.current) {
        setStorageLoading(false);
      }
    }
  }, []);

  const loadPluginCode = useCallback(async (pluginId: string) => {
    sourceAbortRef.current?.abort();
    const controller = new AbortController();
    sourceAbortRef.current = controller;
    setSourceLoading(true);
    setSdkConsoleError(null);
    try {
      const src = await fetchPluginSource(pluginId, controller.signal);
      if (controller.signal.aborted || !mountedRef.current) return;
      setEditorSource(src.source);
      setSourceAstValid(src.ast_valid);
      setSourceErrors(src.validation_errors ?? []);
    } catch (err) {
      if (!controller.signal.aborted && mountedRef.current) {
        setSdkConsoleError(extractErrorMessage(err, "Не удалось загрузить исходный код скрипта"));
      }
    } finally {
      if (!controller.signal.aborted && mountedRef.current) {
        setSourceLoading(false);
      }
    }
  }, []);

  const loadPlugins = useCallback(async () => {
    pluginsAbortRef.current?.abort();
    const controller = new AbortController();
    pluginsAbortRef.current = controller;
    setPluginsLoading(true);
    try {
      const resp = await fetchPlugins(controller.signal);
      if (controller.signal.aborted || !mountedRef.current) return;
      const list = resp.plugins ?? [];
      setPlugins(list);
      const currentSelected = selectedPluginIdRef.current;
      const nextSelected =
        currentSelected && list.some((p) => p.id === currentSelected)
          ? currentSelected
          : (list[0]?.id ?? null);
      setSelectedPluginId(nextSelected);
      if (nextSelected) {
        const matched = list.find((p) => p.id === nextSelected);
        if (matched?.last_result) {
          setLastRunResult(matched.last_result);
        }
        await loadPluginCode(nextSelected);
      }
    } catch (err) {
      if (!controller.signal.aborted && mountedRef.current) {
        setSdkConsoleError(extractErrorMessage(err, "Не удалось загрузить список плагинов"));
      }
    } finally {
      if (!controller.signal.aborted && mountedRef.current) {
        setPluginsLoading(false);
      }
    }
  }, [loadPluginCode]);

  useEffect(() => {
    if (!open) {
      modulesAbortRef.current?.abort();
      storageAbortRef.current?.abort();
      pluginsAbortRef.current?.abort();
      sourceAbortRef.current?.abort();
      return;
    }
    if (!hasEffectiveStatus) {
      void refreshModules();
    }
  }, [open, hasEffectiveStatus, refreshModules]);

  useEffect(() => {
    if (!open) {
      return;
    }
    if (activeTab === "storage") {
      void loadStorage();
    } else if (activeTab === "sdk") {
      void loadPlugins();
    }
  }, [open, activeTab, loadStorage, loadPlugins]);

  const modulesById = useMemo(() => {
    const map = new Map<string, ModuleItemStatus>();
    for (const m of effectiveStatus?.modules ?? []) {
      map.set(m.id, m);
    }
    return map;
  }, [effectiveStatus]);

  const handleApplyProfile = async (profileId: string) => {
    setBusyKey(`profile:${profileId}`);
    setBannerError(null);
    setBannerNotice(null);
    try {
      const next = await applyModuleProfile(profileId);
      setLocalStatus(next);
      onModulesChanged(next);
      const matched = next.profiles.find((p) => p.id === profileId);
      setBannerNotice(`Профиль «${matched?.name_ru ?? profileId}» применён.`);
    } catch (err) {
      setBannerError(extractErrorMessage(err, "Не удалось применить профиль"));
    } finally {
      setBusyKey(null);
    }
  };

  const handleToggleModule = async (mod: ModuleItemStatus) => {
    setBusyKey(`mod:${mod.id}`);
    setBannerError(null);
    setBannerNotice(null);
    try {
      const next = await toggleModule(mod.id, !mod.enabled);
      setLocalStatus(next);
      onModulesChanged(next);
      setBannerNotice(
        `Модуль «${mod.name_ru}» ${!mod.enabled ? "включён" : "отключён"}.`,
      );
    } catch (err) {
      setBannerError(extractErrorMessage(err, "Не удалось переключить модуль"));
    } finally {
      setBusyKey(null);
    }
  };

  const handlePurgeStorage = async (item: StorageModuleUsage) => {
    setBusyKey(`purge:${item.module_id}`);
    setBannerError(null);
    setBannerNotice(null);
    try {
      const res = await purgeModuleStorage(item.module_id);
      setBannerNotice(
        `Кэш «${item.name_ru}» очищен: освобождено ${res.freed_formatted} (файлов: ${res.removed_files}).`,
      );
      await Promise.all([loadStorage(), refreshModules()]);
    } catch (err) {
      setBannerError(extractErrorMessage(err, "Не удалось очистить кэш модуля"));
    } finally {
      setBusyKey(null);
    }
  };

  const handleSaveRetention = async (moduleId: string) => {
    const raw = retentionDrafts[moduleId];
    const days = Number.parseInt(raw ?? "", 10);
    if (!Number.isFinite(days) || days < 1 || days > 3650) {
      setBannerError("Лимит хранения должен быть от 1 до 3650 дней.");
      return;
    }
    setBusyKey(`ret:${moduleId}`);
    setBannerError(null);
    setBannerNotice(null);
    try {
      await updateModuleRetention(moduleId, days);
      setBannerNotice(`Лимит хранения обновлён: ${days} дн.`);
      await loadStorage();
    } catch (err) {
      setBannerError(extractErrorMessage(err, "Не удалось обновить лимит хранения"));
    } finally {
      setBusyKey(null);
    }
  };

  const handleSelectPlugin = async (plugin: PluginSummary) => {
    setSelectedPluginId(plugin.id);
    setLastRunResult(plugin.last_result ?? null);
    await loadPluginCode(plugin.id);
  };

  const handleTogglePlugin = async (plugin: PluginSummary) => {
    setBusyKey(`ptoggle:${plugin.id}`);
    setSdkConsoleError(null);
    try {
      const updated = await togglePlugin(plugin.id, !plugin.enabled);
      setPlugins((prev) => prev.map((p) => (p.id === updated.id ? updated : p)));
      onPluginsChanged?.();
    } catch (err) {
      setSdkConsoleError(extractErrorMessage(err, "Не удалось переключить плагин"));
    } finally {
      setBusyKey(null);
    }
  };

  const handleRunPlugin = async (pluginId: string) => {
    setBusyKey(`prun:${pluginId}`);
    setSdkConsoleError(null);
    const switching = pluginId !== selectedPluginId;
    try {
      const result = await runPlugin(pluginId, activeTicker || "SBER");
      setSelectedPluginId(pluginId);
      setLastRunResult(result);
      setPlugins((prev) =>
        prev.map((p) => (p.id === pluginId ? { ...p, last_result: result } : p)),
      );
      if (switching) {
        await loadPluginCode(pluginId);
      }
      onPluginsChanged?.();
    } catch (err) {
      setSdkConsoleError(extractErrorMessage(err, "Ошибка запуска плагина"));
    } finally {
      setBusyKey(null);
    }
  };

  const handleSaveSource = async () => {
    if (!selectedPluginId) {
      return;
    }
    setBusyKey(`psave:${selectedPluginId}`);
    setSdkConsoleError(null);
    setBannerNotice(null);
    try {
      const res = await updatePluginSource(selectedPluginId, editorSource);
      setSourceAstValid(res.ast_valid);
      setSourceErrors(res.validation_errors ?? []);
      setPlugins((prev) => prev.map((p) => (p.id === res.plugin.id ? res.plugin : p)));
      setBannerNotice(`Скрипт ${res.filename} прошёл AST-проверку и сохранён.`);
      onPluginsChanged?.();
    } catch (err) {
      const msg = extractErrorMessage(err, "AST-проверка отклонила скрипт");
      setSourceAstValid(false);
      setSourceErrors([msg]);
      setSdkConsoleError(msg);
    } finally {
      setBusyKey(null);
    }
  };

  const handleCreatePlugin = async (event: FormEvent) => {
    event.preventDefault();
    const cleanId = newPluginId.trim().toLowerCase().replace(/\.py$/, "");
    if (!/^[a-z0-9_]+$/.test(cleanId)) {
      setSdkConsoleError("Имя скрипта должно содержать только a-z, 0-9 и _.");
      return;
    }
    setBusyKey("pcreate");
    setSdkConsoleError(null);
    try {
      const starter = buildStarterPluginSource(cleanId);
      const created = await createPlugin(cleanId, starter);
      setPlugins((prev) => [...prev.filter((p) => p.id !== created.plugin.id), created.plugin]);
      setSelectedPluginId(created.plugin.id);
      setEditorSource(starter);
      setSourceAstValid(created.ast_valid);
      setSourceErrors(created.validation_errors ?? []);
      setShowCreateForm(false);
      setNewPluginId("");
      setBannerNotice(`Создан новый плагин ${created.filename}.`);
      onPluginsChanged?.();
    } catch (err) {
      setSdkConsoleError(extractErrorMessage(err, "Не удалось создать плагин"));
    } finally {
      setBusyKey(null);
    }
  };

  if (!open) {
    return null;
  }

  const enabledCount = effectiveStatus
    ? effectiveStatus.modules.filter((m) => m.enabled).length
    : 0;
  const totalCount = effectiveStatus?.modules.length ?? 7;

  return (
    <div
      data-testid="extensions-hub-modal"
      role="dialog"
      aria-modal="true"
      aria-label="Центр расширений и модулей"
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 backdrop-blur-sm p-3 transition-all duration-200 ease-out"
      onClick={(e) => {
        if (e.target === e.currentTarget) {
          onClose();
        }
      }}
    >
      <div className="max-w-5xl w-[94vw] h-[82vh] flex flex-col overflow-hidden rounded-2xl border border-white/[0.1] bg-[#111113]/95 backdrop-blur-xl text-[#FAFAFA] shadow-2xl shadow-black/75 ring-1 ring-inset ring-white/[0.04]">
        {/* Header */}
        <div className="flex items-center justify-between gap-3 px-5 py-3.5 border-b border-white/[0.06] bg-white/[0.02] shrink-0">
          <div className="flex items-center gap-3 min-w-0">
            <div className="h-8 w-8 rounded-xl bg-white/[0.08] border border-white/[0.12] flex items-center justify-center text-[#FAFAFA] shrink-0">
              <Boxes className="h-4 w-4" />
            </div>
            <div className="min-w-0">
              <h2 className="text-[14.5px] font-semibold text-[#FAFAFA] leading-tight truncate">
                Модули, Профили и Python SDK
              </h2>
              <p className="text-[11px] text-[#A1A1AA] truncate">
                Сборка терминала под ваш стиль · отключение модулей экономит диск, RAM и контекст ИИ
              </p>
            </div>
          </div>

          <div className="flex items-center gap-2 shrink-0">
            {effectiveStatus && (
              <div
                data-testid="ext-hub-copilot-budget"
                className="hidden sm:flex items-center gap-2 px-3 py-1 rounded-xl border border-white/[0.12] bg-white/[0.08] text-[11px] font-mono tabular-nums text-[#FAFAFA]"
              >
                <Sparkles className="h-3 w-3 shrink-0" />
                <span>
                  Инструментов ИИ: {effectiveStatus.active_copilot_tools_count}/
                  {effectiveStatus.total_copilot_tools_count}
                </span>
                <span className="text-[#A1A1AA]">·</span>
                <span>
                  Модулей: {enabledCount}/{totalCount}
                </span>
              </div>
            )}
            <button
              type="button"
              onClick={onClose}
              data-testid="extensions-hub-close-btn"
              aria-label="Закрыть центр расширений"
              className="h-8 w-8 rounded-xl bg-white/[0.04] hover:bg-white/[0.09] text-[#A1A1AA] hover:text-[#FAFAFA] flex items-center justify-center transition-all duration-200 ease-out cursor-pointer"
            >
              <X className="h-4 w-4" />
            </button>
          </div>
        </div>

        {/* Navigation Tabs */}
        <div className="px-5 py-2.5 border-b border-white/[0.06] shrink-0 overflow-x-auto">
          <div className="inline-flex items-center gap-1 rounded-xl bg-white/[0.04] p-1">
            {(
              [
                { id: "profiles", label: "Профили", icon: Layers },
                { id: "modules", label: "Модули и Брокеры", icon: Boxes },
                { id: "storage", label: "Хранилище и Квоты", icon: HardDrive },
                { id: "sdk", label: "Python SDK (аналог QLua)", icon: Code2 },
                { id: "proxy", label: "Сеть и прокси", icon: Globe },
                { id: "diagnostics", label: "Диагностика", icon: Activity },
                { id: "mcp", label: "MCP-сервер", icon: ShieldCheck },
              ] as const
            ).map((tab) => {
              const Icon = tab.icon;
              const active = activeTab === tab.id;
              return (
                <button
                  key={tab.id}
                  type="button"
                  data-testid={`ext-tab-${tab.id}`}
                  onClick={() => setActiveTab(tab.id)}
                  className={`h-7 px-3 rounded-lg text-[12px] font-medium flex items-center gap-1.5 transition-all duration-200 ease-out whitespace-nowrap cursor-pointer ${
                    active
                      ? "bg-white/[0.09] text-[#FAFAFA] shadow-[inset_0_1px_0_rgba(255,255,255,0.06)]"
                      : "text-[#A1A1AA] hover:text-[#FAFAFA]"
                  }`}
                >
                  <Icon className="h-3.5 w-3.5 shrink-0" />
                  <span>{tab.label}</span>
                </button>
              );
            })}
          </div>
        </div>

        {/* Status banners */}
        {(bannerError || bannerNotice) && (
          <div className="px-4 pt-2.5 shrink-0">
            {bannerError && (
              <div className="flex items-center justify-between gap-2 px-3 py-2 rounded-lg border border-rose-500/35 bg-rose-500/10 text-[12px] text-rose-200">
                <div className="flex items-center gap-2 min-w-0">
                  <AlertTriangle className="h-3.5 w-3.5 shrink-0 text-rose-400" />
                  <span className="truncate">{bannerError}</span>
                </div>
                <button
                  type="button"
                  onClick={() => setBannerError(null)}
                  className="text-rose-300 hover:text-rose-100 cursor-pointer"
                >
                  <X className="h-3.5 w-3.5" />
                </button>
              </div>
            )}
            {bannerNotice && !bannerError && (
              <div className="flex items-center justify-between gap-2 px-3 py-2 rounded-lg border border-emerald-500/30 bg-emerald-500/10 text-[12px] text-emerald-200">
                <div className="flex items-center gap-2 min-w-0">
                  <CheckCircle2 className="h-3.5 w-3.5 shrink-0 text-emerald-400" />
                  <span className="truncate">{bannerNotice}</span>
                </div>
                <button
                  type="button"
                  onClick={() => setBannerNotice(null)}
                  className="text-emerald-300 hover:text-emerald-100 cursor-pointer"
                >
                  <X className="h-3.5 w-3.5" />
                </button>
              </div>
            )}
          </div>
        )}

        {/* Body */}
        <div className="flex-1 min-h-0 overflow-y-auto p-4">
          {/* TAB 1: PROFILES */}
          {activeTab === "profiles" && (
            <div className="space-y-4">
              {effectiveStatus && (
                <div className="flex flex-wrap items-center justify-between gap-3 px-4 py-3 rounded-2xl bg-white/[0.025]">
                  <div className="text-[12px] text-[#A1A1AA]">
                    Текущий профиль:{" "}
                    <span className="font-semibold text-[#FAFAFA]">
                      {effectiveStatus.profiles.find(
                        (p) => p.id === effectiveStatus.active_profile,
                      )?.name_ru ?? "Пользовательский"}
                    </span>
                  </div>
                  <div className="flex items-center gap-3 text-[11px] font-mono tabular-nums text-[#A1A1AA]">
                    <span>
                      Инструментов ИИ:{" "}
                      <strong className="text-[#FAFAFA]">
                        {effectiveStatus.active_copilot_tools_count}/
                        {effectiveStatus.total_copilot_tools_count}
                      </strong>
                    </span>
                    <span>
                      Диск модулей:{" "}
                      <strong className="text-[#FAFAFA]">
                        {effectiveStatus.total_storage_formatted || "0 Б"}
                      </strong>
                    </span>
                  </div>
                </div>
              )}

              <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                {(effectiveStatus?.profiles ?? []).map((profile) => {
                  const isActive = effectiveStatus?.active_profile === profile.id;
                  const isBusy = busyKey === `profile:${profile.id}`;
                  const diskMeta = getProfileDiskLabel(profile);
                  const coreCount = effectiveStatus?.core_copilot_tools.length ?? 6;
                  const profileToolsCount =
                    profile.copilot_tools_count ??
                    coreCount +
                      profile.enabled_modules.reduce(
                        (acc, id) => acc + (modulesById.get(id)?.copilot_tools_count ?? 0),
                        0,
                      );

                  return (
                    <div
                      key={profile.id}
                      data-testid={`profile-card-${profile.id}`}
                      className={`flex flex-col justify-between gap-3 p-4 rounded-2xl border transition-all duration-200 ease-out ${
                        isActive
                          ? "border-white/[0.12] bg-white/[0.08]/[0.08]"
                          : "border-white/[0.05] bg-white/[0.025] hover:bg-white/[0.04]"
                      }`}
                    >
                      <div className="space-y-2">
                        <div className="flex items-start justify-between gap-2">
                          <h3 className="text-[13px] font-semibold text-[#FAFAFA]">
                            {profile.name_ru}
                          </h3>
                          {isActive && (
                            <span className="px-2 py-0.5 rounded-full border border-white/[0.12] bg-white/[0.08] text-[10px] font-medium text-[#FAFAFA] shrink-0">
                              Активен
                            </span>
                          )}
                        </div>
                        <p className="text-[11.5px] text-[#A1A1AA] leading-relaxed">
                          {profile.description_ru}
                        </p>

                        <div className="flex flex-wrap gap-1.5 pt-1">
                          {profile.enabled_modules.map((modId) => (
                            <span
                              key={modId}
                              className="px-1.5 py-0.5 rounded border border-white/[0.08] bg-[#09090B] text-[10px] text-[#E4E4E7]"
                            >
                              {modulesById.get(modId)?.name_ru.split(" (")[0] ?? modId}
                            </span>
                          ))}
                        </div>
                      </div>

                      <div className="flex items-center justify-between gap-2 pt-2 border-t border-white/[0.08]">
                        <div className="flex items-center gap-1.5 flex-wrap">
                          <span className="px-1.5 py-0.5 rounded border border-white/[0.08] bg-[#09090B] text-[10px] font-mono tabular-nums text-[#FAFAFA]">
                            ИИ: {profileToolsCount}/
                            {effectiveStatus?.total_copilot_tools_count ?? 19}
                          </span>
                          <span
                            className={`px-1.5 py-0.5 rounded border text-[10px] ${diskMeta.className}`}
                          >
                            {diskMeta.label}
                          </span>
                        </div>
                        <button
                          type="button"
                          disabled={isBusy}
                          data-testid={`apply-profile-${profile.id}`}
                          onClick={() => void handleApplyProfile(profile.id)}
                          className={`h-7 px-3 rounded-md text-[11px] font-medium flex items-center gap-1.5 transition-colors cursor-pointer disabled:opacity-50 ${
                            isActive
                              ? "border border-white/[0.12] bg-white/[0.08] text-[#FAFAFA] hover:bg-white/[0.08]"
                              : "bg-white/[0.08] text-[#09090B] hover:bg-white/[0.08]"
                          }`}
                        >
                          {isBusy ? (
                            <Loader2 className="h-3 w-3 animate-spin" />
                          ) : isActive ? (
                            <Check className="h-3 w-3" />
                          ) : null}
                          <span>{isActive ? "Выбран" : "Применить"}</span>
                        </button>
                      </div>
                    </div>
                  );
                })}
              </div>
            </div>
          )}

          {/* TAB 2: MODULES & BROKERS */}
          {activeTab === "modules" && (
            <div className="space-y-5">
              <div className="space-y-2">
                {(effectiveStatus?.modules ?? []).map((mod) => {
                  const cat = CATEGORY_LABELS[mod.category] ?? CATEGORY_LABELS.trading;
                  const isBusy = busyKey === `mod:${mod.id}`;
                  return (
                    <div
                      key={mod.id}
                      data-testid={`module-row-${mod.id}`}
                      className="flex items-center justify-between gap-3 px-4 py-3 rounded-2xl bg-white/[0.025] hover:bg-white/[0.04] transition-all duration-200 ease-out"
                    >
                      <div className="min-w-0 space-y-1">
                        <div className="flex items-center gap-2 flex-wrap">
                          <span className="text-[12.5px] font-semibold text-[#FAFAFA]">
                            {mod.name_ru}
                          </span>
                          <span
                            className={`px-1.5 py-0.5 rounded border text-[10px] font-medium ${cat.className}`}
                          >
                            {cat.label}
                          </span>
                          <span className="px-1.5 py-0.5 rounded border border-white/[0.08] bg-[#09090B] text-[10px] font-mono tabular-nums text-[#A1A1AA]">
                            @-инструментов: {mod.copilot_tools_count}
                          </span>
                          <span className="px-1.5 py-0.5 rounded border border-white/[0.08] bg-[#09090B] text-[10px] font-mono tabular-nums text-[#A1A1AA]">
                            Диск: {mod.storage_formatted ?? "0 Б"}
                          </span>
                        </div>
                        <p className="text-[11px] text-[#A1A1AA] leading-snug">
                          {mod.description_ru}
                        </p>
                      </div>

                      <button
                        type="button"
                        role="switch"
                        aria-checked={mod.enabled}
                        disabled={isBusy}
                        data-testid={`toggle-module-${mod.id}`}
                        onClick={() => void handleToggleModule(mod)}
                        className={`relative h-6 w-11 shrink-0 rounded-full border transition-colors cursor-pointer disabled:opacity-50 ${
                          mod.enabled
                            ? "bg-white/[0.08] border-white/[0.12]"
                            : "bg-[#09090B] border-white/[0.08]"
                        }`}
                        title={mod.enabled ? "Отключить модуль" : "Включить модуль"}
                      >
                        <span
                          className={`block h-4 w-4 rounded-full transition-transform ${
                            mod.enabled
                              ? "translate-x-5 bg-white/[0.08]"
                              : "translate-x-0.5 bg-[#71717A]"
                          }`}
                        />
                      </button>
                    </div>
                  );
                })}
              </div>

              {/* Broker Adapters */}
              <div className="space-y-2.5 pt-2 border-t border-white/[0.08]">
                <div className="flex items-center justify-between gap-2 flex-wrap">
                  <h3 className="text-[12.5px] font-semibold text-[#FAFAFA]">
                    Адаптеры брокеров (единый контракт BrokerAdapter)
                  </h3>
                  <span className="text-[10.5px] text-[#A1A1AA]">
                    Токены хранятся строго в Windows Credential Manager (DPAPI)
                  </span>
                </div>
                <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-2.5">
                  {(effectiveStatus?.broker_adapters ?? []).map((adapter: BrokerAdapterInfo) => {
                    const meta = BROKER_STATUS_META[adapter.status] ?? {
                      label: "В дорожной карте",
                      className: "border-white/[0.08] bg-white/[0.06] text-[#A1A1AA]",
                    };
                    return (
                      <div
                        key={adapter.id}
                        className="p-3.5 rounded-2xl bg-white/[0.025] space-y-1.5"
                      >
                        <div className="flex items-center justify-between gap-2">
                          <span className="text-[12px] font-semibold text-[#FAFAFA] truncate">
                            {adapter.name_ru}
                          </span>
                          <span
                            className={`px-1.5 py-0.5 rounded border text-[9.5px] font-medium shrink-0 ${meta.className}`}
                          >
                            {meta.label}
                          </span>
                        </div>
                        <p className="text-[11px] text-[#A1A1AA] leading-snug">
                          {adapter.description_ru}
                        </p>
                      </div>
                    );
                  })}
                </div>
              </div>
            </div>
          )}

          {/* TAB 3: STORAGE & QUOTAS */}
          {activeTab === "storage" && (
            <div className="space-y-4">
              <div className="flex flex-wrap items-center justify-between gap-2 px-3.5 py-2.5 rounded-lg border border-emerald-500/25 bg-emerald-500/[0.06] text-[11.5px] text-emerald-200">
                <div className="flex items-center gap-2">
                  <ShieldCheck className="h-4 w-4 text-emerald-400 shrink-0" />
                  <span>
                    Портфель, сделки и ключи в Windows Credential Manager никогда не затрагиваются
                    при очистке кэша модулей.
                  </span>
                </div>
                <button
                  type="button"
                  onClick={() => void loadStorage()}
                  disabled={storageLoading}
                  className="h-6 px-2 rounded border border-white/[0.08] bg-[#18181B] text-[11px] text-[#FAFAFA] hover:bg-[#18181B] flex items-center gap-1 cursor-pointer"
                >
                  <RefreshCw className={`h-3 w-3 ${storageLoading ? "animate-spin" : ""}`} />
                  Обновить
                </button>
              </div>

              {storageLoading && !storage ? (
                <div className="py-10 flex items-center justify-center gap-2 text-[12px] text-[#A1A1AA]">
                  <Loader2 className="h-4 w-4 animate-spin text-[#FAFAFA]" />
                  Подсчёт размера кэша модулей...
                </div>
              ) : storage ? (
                <>
                  {/* Visual Distribution Bar */}
                  <div className="p-4 rounded-2xl bg-white/[0.025] space-y-2.5">
                    <div className="flex items-center justify-between gap-2 flex-wrap text-[12px]">
                      <span className="text-[#A1A1AA]">
                        Всего занято модулями (вне git:{" "}
                        <code className="text-[#E4E4E7]">{storage.data_dir}</code>)
                      </span>
                      <span
                        data-testid="storage-total-formatted"
                        className="font-mono font-semibold tabular-nums text-[#FAFAFA]"
                      >
                        {storage.total_formatted} · {storage.total_files_count} файл.
                      </span>
                    </div>
                    <div className="h-2.5 w-full rounded-full bg-[#09090B] overflow-hidden flex border border-white/[0.08]">
                      {storage.total_bytes > 0 ? (
                        storage.modules
                          .filter((m) => m.bytes > 0)
                          .map((m, idx) => {
                            const pct = Math.max(2, (m.bytes / storage.total_bytes) * 100);
                            return (
                              <div
                                key={m.module_id}
                                style={{ width: `${pct}%` }}
                                title={`${m.name_ru}: ${m.formatted}`}
                                className={`${STORAGE_BAR_COLORS[idx % STORAGE_BAR_COLORS.length]} h-full transition-all`}
                              />
                            );
                          })
                      ) : (
                        <div className="w-full h-full bg-white/[0.06]" />
                      )}
                    </div>
                  </div>

                  {/* Storage Table */}
                  <div className="overflow-x-auto rounded-2xl bg-white/[0.025]">
                    <table className="w-full text-left border-collapse text-[11.5px]">
                      <thead>
                        <tr className="border-b border-white/[0.06] text-[10.5px] text-[#A1A1AA] uppercase tracking-wider">
                          <th className="py-2 px-3 font-medium">Модуль</th>
                          <th className="py-2 px-3 font-medium">Папки / файлы</th>
                          <th className="py-2 px-3 font-medium text-right">Занято</th>
                          <th className="py-2 px-3 font-medium text-right">Лимит (дн.)</th>
                          <th className="py-2 px-3 font-medium text-right">Действие</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-white/[0.06]">
                        {storage.modules.map((item) => {
                          const purging = busyKey === `purge:${item.module_id}`;
                          const savingRet = busyKey === `ret:${item.module_id}`;
                          const hasPaths = item.paths.length > 0;
                          return (
                            <tr
                              key={item.module_id}
                              data-testid={`storage-row-${item.module_id}`}
                              className="hover:bg-[#18181B]/[0.04]"
                            >
                              <td className="py-2.5 px-3 font-medium text-[#FAFAFA]">
                                <div className="flex items-center gap-1.5">
                                  <span
                                    className={`h-1.5 w-1.5 rounded-full shrink-0 ${
                                      item.enabled ? "bg-white/[0.08]" : "bg-[#18181B]"
                                    }`}
                                  />
                                  <span>{item.name_ru}</span>
                                </div>
                              </td>
                              <td className="py-2.5 px-3 font-mono text-[10.5px] text-[#A1A1AA]">
                                {hasPaths ? item.paths.join(", ") : "— (только память/SQLite)"}
                              </td>
                              <td className="py-2.5 px-3 text-right font-mono tabular-nums text-[#FAFAFA] whitespace-nowrap">
                                {item.formatted}
                                <span className="ml-1.5 text-[10px] text-[#A1A1AA]">
                                  ({item.files_count})
                                </span>
                              </td>
                              <td className="py-2.5 px-3 text-right">
                                <div className="inline-flex items-center gap-1">
                                  <input
                                    type="number"
                                    min={1}
                                    max={3650}
                                    value={retentionDrafts[item.module_id] ?? String(item.retention_days)}
                                    onChange={(e) =>
                                      setRetentionDrafts((prev) => ({
                                        ...prev,
                                        [item.module_id]: e.target.value,
                                      }))
                                    }
                                    aria-label={`Лимит дней для ${item.name_ru}`}
                                    className="w-16 h-6 px-1.5 rounded border border-white/[0.08] bg-[#09090B] text-right font-mono tabular-nums text-[11px] text-[#FAFAFA]"
                                  />
                                  <button
                                    type="button"
                                    disabled={savingRet}
                                    onClick={() => void handleSaveRetention(item.module_id)}
                                    title="Сохранить лимит дней"
                                    className="h-6 px-1.5 rounded border border-white/[0.08] bg-[#09090B] hover:border-white/[0.18] text-[10px] text-[#A1A1AA] hover:text-[#FAFAFA] cursor-pointer"
                                  >
                                    OK
                                  </button>
                                </div>
                              </td>
                              <td className="py-2.5 px-3 text-right">
                                <button
                                  type="button"
                                  disabled={!hasPaths || purging}
                                  data-testid={`purge-storage-${item.module_id}`}
                                  onClick={() => void handlePurgeStorage(item)}
                                  className="h-6 px-2 rounded border border-rose-500/30 bg-rose-500/10 hover:bg-rose-500/20 text-[10.5px] text-rose-200 disabled:opacity-35 disabled:cursor-not-allowed inline-flex items-center gap-1 cursor-pointer whitespace-nowrap"
                                >
                                  {purging ? (
                                    <Loader2 className="h-3 w-3 animate-spin" />
                                  ) : (
                                    <Trash2 className="h-3 w-3" />
                                  )}
                                  <span>Очистить кэш</span>
                                </button>
                              </td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                </>
              ) : null}
            </div>
          )}

          {/* TAB 4: PYTHON SDK (QLUA ANALOG) */}
          {activeTab === "sdk" && (
            <div className="grid grid-cols-1 lg:grid-cols-12 gap-3 h-full min-h-[420px]">
              {/* Left Sidebar: Scripts list */}
              <div className="lg:col-span-4 flex flex-col rounded-2xl bg-white/[0.025] overflow-hidden">
                <div className="flex items-center justify-between gap-2 px-3.5 py-2.5 border-b border-white/[0.06]">
                  <span className="text-[11.5px] font-semibold text-[#FAFAFA]">
                    Скрипты plugins/ ({plugins.length})
                  </span>
                  <button
                    type="button"
                    data-testid="sdk-create-plugin-btn"
                    onClick={() => setShowCreateForm((v) => !v)}
                    className="h-6 px-2 rounded border border-white/[0.12] bg-white/[0.08] hover:bg-white/[0.08] text-[10.5px] text-[#FAFAFA] flex items-center gap-1 cursor-pointer"
                  >
                    <Plus className="h-3 w-3" />
                    <span>Новый скрипт</span>
                  </button>
                </div>

                {showCreateForm && (
                  <form
                    onSubmit={(e) => void handleCreatePlugin(e)}
                    className="p-2.5 border-b border-white/[0.08] bg-[#09090B] flex items-center gap-1.5"
                  >
                    <input
                      type="text"
                      value={newPluginId}
                      onChange={(e) => setNewPluginId(e.target.value)}
                      placeholder="my_signal_v1"
                      data-testid="sdk-new-plugin-input"
                      className="flex-1 min-w-0 h-7 px-2 rounded border border-white/[0.08] bg-[#18181B] text-[11px] font-mono text-[#FAFAFA] focus:outline-none focus:border-white/[0.22]"
                    />
                    <button
                      type="submit"
                      disabled={busyKey === "pcreate"}
                      className="h-7 px-2.5 rounded bg-white/[0.08] hover:bg-white/[0.08] text-[#09090B] text-[11px] font-medium cursor-pointer"
                    >
                      Создать
                    </button>
                  </form>
                )}

                <div className="flex-1 overflow-y-auto divide-y divide-white/[0.06]">
                  {pluginsLoading && plugins.length === 0 ? (
                    <div className="p-6 text-center text-[11.5px] text-[#A1A1AA]">
                      Загрузка плагинов...
                    </div>
                  ) : (
                    plugins.map((plugin) => {
                      const selected = plugin.id === selectedPluginId;
                      const running = busyKey === `prun:${plugin.id}`;
                      return (
                        <div
                          key={plugin.id}
                          onClick={() => void handleSelectPlugin(plugin)}
                          data-testid={`plugin-item-${plugin.id}`}
                          className={`p-2.5 cursor-pointer transition-colors space-y-1.5 ${
                            selected
                              ? "bg-white/[0.08] border-l-2 border-white/[0.12]"
                              : "hover:bg-[#18181B]/[0.04] border-l-2 border-transparent"
                          }`}
                        >
                          <div className="flex items-center justify-between gap-2">
                            <span className="text-[11.5px] font-mono font-semibold text-[#FAFAFA] truncate">
                              {plugin.filename}
                            </span>
                            <div className="flex items-center gap-1 shrink-0">
                              <button
                                type="button"
                                disabled={running}
                                data-testid={`run-plugin-${plugin.id}`}
                                onClick={(e) => {
                                  e.stopPropagation();
                                  void handleRunPlugin(plugin.id);
                                }}
                                title={`Запустить для ${activeTicker}`}
                                className="h-6 px-2 rounded border border-emerald-500/35 bg-emerald-500/15 hover:bg-emerald-500/25 text-[10px] text-emerald-200 flex items-center gap-1 cursor-pointer"
                              >
                                {running ? (
                                  <Loader2 className="h-2.5 w-2.5 animate-spin" />
                                ) : (
                                  <Play className="h-2.5 w-2.5" />
                                )}
                                <span>Запустить</span>
                              </button>
                              <button
                                type="button"
                                data-testid={`sdk-toggle-plugin-${plugin.id}`}
                                onClick={(e) => {
                                  e.stopPropagation();
                                  void handleTogglePlugin(plugin);
                                }}
                                className={`h-6 px-1.5 rounded border text-[9.5px] cursor-pointer ${
                                  plugin.enabled
                                    ? "border-white/[0.12] bg-white/[0.08] text-[#FAFAFA]"
                                    : "border-white/[0.08] bg-[#09090B] text-[#A1A1AA]"
                                }`}
                              >
                                {plugin.enabled ? "Вкл" : "Выкл"}
                              </button>
                            </div>
                          </div>
                          <p className="text-[10.5px] text-[#A1A1AA] line-clamp-2">
                            {plugin.description || plugin.name}
                          </p>
                          {plugin.last_result && (
                            <div className="flex items-center gap-2 text-[10px] font-mono tabular-nums">
                              <span
                                className={
                                  plugin.last_result.status === "OK"
                                    ? "text-emerald-300"
                                    : "text-rose-300"
                                }
                              >
                                {plugin.last_result.status}
                              </span>
                              <span className="text-[#A1A1AA]">
                                {plugin.last_result.elapsed_ms} мс
                              </span>
                            </div>
                          )}
                        </div>
                      );
                    })
                  )}
                </div>
              </div>

              {/* Right Pane: Code Editor + AST + Console */}
              <div className="lg:col-span-8 flex flex-col gap-2.5 min-h-0">
                <div className="flex-1 flex flex-col rounded-2xl border border-white/[0.06] bg-[#09090B]/80 overflow-hidden min-h-[220px]">
                  <div className="flex items-center justify-between gap-2 px-3.5 py-2 border-b border-white/[0.06] bg-white/[0.02]">
                    <div className="flex items-center gap-2 min-w-0">
                      <span className="text-[11.5px] font-mono text-[#FAFAFA] truncate">
                        {selectedPluginId ? `${selectedPluginId}.py` : "Выберите скрипт"}
                      </span>
                      <span
                        data-testid="sdk-ast-status-pill"
                        className={`px-1.5 py-0.5 rounded border text-[9.5px] font-mono ${
                          sourceAstValid
                            ? "border-emerald-500/35 bg-emerald-500/12 text-emerald-300"
                            : "border-rose-500/40 bg-rose-500/15 text-rose-300"
                        }`}
                      >
                        {sourceAstValid ? "AST OK" : "AST BLOCKED"}
                      </span>
                    </div>
                    <div className="flex items-center gap-1.5">
                      {selectedPluginId && (
                        <button
                          type="button"
                          disabled={busyKey === `psave:${selectedPluginId}` || sourceLoading}
                          data-testid="save-plugin-source-btn"
                          onClick={() => void handleSaveSource()}
                          className="h-6 px-2.5 rounded border border-white/[0.12] bg-white/[0.08] hover:bg-white/[0.08] text-[10.5px] text-[#FAFAFA] flex items-center gap-1 cursor-pointer disabled:opacity-50"
                        >
                          <Save className="h-3 w-3" />
                          <span>Сохранить (AST-проверка)</span>
                        </button>
                      )}
                    </div>
                  </div>
                  <textarea
                    value={editorSource}
                    onChange={(e) => setEditorSource(e.target.value)}
                    spellCheck={false}
                    data-testid="sdk-code-editor"
                    disabled={!selectedPluginId || sourceLoading}
                    className="flex-1 w-full p-3 bg-[#09090B] text-[11.5px] font-mono leading-relaxed text-[#FAFAFA] resize-none focus:outline-none"
                  />
                </div>

                {/* Output Console */}
                <div
                  data-testid="sdk-output-console"
                  className="h-[155px] shrink-0 flex flex-col rounded-2xl border border-white/[0.06] bg-[#09090B]/80 overflow-hidden"
                >
                  <div className="flex items-center justify-between gap-2 px-3.5 py-1.5 border-b border-white/[0.06] bg-white/[0.02] text-[10.5px] text-[#A1A1AA]">
                    <span className="truncate">
                      Консоль SDK (песочница · таймаут 3 с · только чтение + DRAFT)
                    </span>
                    {lastRunResult && (
                      <span className="font-mono tabular-nums text-[#E4E4E7] shrink-0">
                        Статус:{" "}
                        <strong
                          className={
                            lastRunResult.status === "OK"
                              ? "text-emerald-300"
                              : "text-rose-300"
                          }
                        >
                          {lastRunResult.status}
                        </strong>{" "}
                        · {lastRunResult.elapsed_ms} мс · оверлеев: {lastRunResult.overlays.length} ·
                        бейджей: {lastRunResult.badges.length}
                      </span>
                    )}
                  </div>
                  <div className="flex-1 overflow-y-auto p-2.5 font-mono text-[11px] space-y-1">
                    {sdkConsoleError && (
                      <div className="text-rose-300">AST / Ошибка: {sdkConsoleError}</div>
                    )}
                    {sourceErrors.length > 0 && !sdkConsoleError && (
                      <div className="text-rose-300">AST: {sourceErrors.join("; ")}</div>
                    )}
                    {lastRunResult?.error && (
                      <div className="text-rose-300">Ошибка запуска: {lastRunResult.error}</div>
                    )}
                    {lastRunResult?.logs?.length ? (
                      lastRunResult.logs.map((line, idx) => (
                        <div key={idx} className="text-[#E4E4E7]">
                          {line}
                        </div>
                      ))
                    ) : !sdkConsoleError && sourceErrors.length === 0 ? (
                      <div className="text-[#71717A]">
                        Нажмите «Запустить» на скрипте слева для выполнения по тикеру {activeTicker}.
                      </div>
                    ) : null}
                  </div>
                </div>
              </div>
            </div>
          )}

          {/* TAB 5: NETWORK & PROXY (Stage 22-2B) */}
          {activeTab === "proxy" && (
            <Suspense
              fallback={<div className="text-[11.5px] text-[#71717A]">Загрузка настроек прокси…</div>}
            >
              <ProxySettingsSection />
            </Suspense>
          )}

          {/* TAB 6: DIAGNOSTICS (Stage 22-2B) */}
          {activeTab === "diagnostics" && (
            <Suspense
              fallback={<div className="text-[11.5px] text-[#71717A]">Загрузка диагностики…</div>}
            >
              <DiagnosticsSection />
            </Suspense>
          )}

          {/* TAB 7: READ-ONLY MCP SERVER (Stage 24C) */}
          {activeTab === "mcp" && (
            <Suspense
              fallback={<div className="text-[11.5px] text-[#71717A]">Загрузка MCP…</div>}
            >
              <McpServerSection />
            </Suspense>
          )}
        </div>
      </div>
    </div>
  );
}
