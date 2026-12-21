import { useCallback, useEffect, useState, type FormEvent } from "react";
import {
  BatteryCharging,
  Cloud,
  Cpu,
  Database,
  Download,
  FileJson,
  FolderOpen,
  HardDrive,
  KeyRound,
  Loader2,
  Play,
  RefreshCw,
  ShieldCheck,
  Square,
  X,
} from "lucide-react";
import {
  cancelModelDownload,
  exportDatasetJsonl,
  fetchDatasetPreview,
  fetchDatasetStats,
  fetchHardware,
  fetchModelCatalog,
  fetchModelHubStatus,
  loadModel,
  pickLocalModelFile,
  registerLocalModel,
  selectOllamaModel,
  startModelDownload,
  unloadModel,
  updateCloudConfig,
} from "../lib/api";
import { formatGb, formatPercent } from "../lib/format";
import type {
  ChatMLSample,
  DatasetExportResponse,
  DatasetPreviewResponse,
  DatasetStats,
  HardwareTelemetry,
  ModelCatalogItem,
  ModelCompatibilityCode,
  ModelHubMode,
  ModelHubStatus,
} from "../types/api";

export interface ModelHubModalProps {
  open: boolean;
  onClose: () => void;
  hardware: HardwareTelemetry | null;
  onStatusChange?: (status: ModelHubStatus) => void;
}

type HubTab = "local" | "catalog" | "cloud" | "lora";

function truncatePreviewText(raw: string, maxLen = 180): string {
  const clean = raw.replace(/\s+/g, " ").trim();
  if (clean.length <= maxLen) {
    return clean;
  }
  return `${clean.slice(0, maxLen)}…`;
}

function formatMessagePreviewContent(message: Record<string, unknown>): string {
  const content = message.content;
  if (typeof content === "string" && content.trim()) {
    return truncatePreviewText(content);
  }
  const toolCalls = message.tool_calls;
  if (Array.isArray(toolCalls) && toolCalls.length > 0) {
    return truncatePreviewText(`tool_calls: ${JSON.stringify(toolCalls)}`);
  }
  return "—";
}

function formatFileSize(bytes: number): string {
  if (bytes < 1024) {
    return `${bytes} Б`;
  }
  const kb = bytes / 1024;
  if (kb < 1024) {
    return `${kb.toFixed(1).replace(".", ",")} КБ`;
  }
  return `${(kb / 1024).toFixed(2).replace(".", ",")} МБ`;
}

function sampleCategoryLabel(sample: ChatMLSample): string {
  const cat = sample.meta?.category;
  if (cat === "order_diff_tool_chain") {
    return "tool_calling / OrderDiff";
  }
  if (cat === "copilot_feedback") {
    return "диалог Copilot";
  }
  if (cat === "journal_review") {
    return "AI-журнал";
  }
  return typeof cat === "string" ? cat : "sample";
}

const MODE_LABELS: Record<ModelHubMode, { label: string; cls: string }> = {
  fallback: {
    label: "Не загружена / Fallback",
    cls: "border-[#27272A] bg-[#18181B] text-[#A1A1AA]",
  },
  local_gguf: {
    label: "Локальная GGUF (Vulkan)",
    cls: "border-emerald-500/40 bg-emerald-500/12 text-emerald-300",
  },
  ollama: {
    label: "Ollama",
    cls: "border-blue-500/25 bg-[#3B82F6]/[0.12] text-blue-400",
  },
  cloud_byok: {
    label: "Cloud BYOK",
    cls: "border-amber-500/40 bg-amber-500/12 text-amber-300",
  },
};

function compatBadgeClass(code: ModelCompatibilityCode): string {
  switch (code) {
    case "optimal":
      return "border-emerald-500/40 bg-emerald-500/12 text-emerald-300";
    case "heavy":
      return "border-amber-500/40 bg-amber-500/12 text-amber-300";
    case "vision":
      return "border-blue-500/25 bg-[#3B82F6]/[0.12] text-blue-400";
    case "insufficient":
      return "border-rose-500/45 bg-rose-500/12 text-rose-300";
    default:
      return "border-[#27272A] bg-[#18181B] text-[#A1A1AA]";
  }
}

export function ModelHubModal({
  open,
  onClose,
  hardware,
  onStatusChange,
}: ModelHubModalProps) {
  const [tab, setTab] = useState<HubTab>("catalog");
  const [status, setStatus] = useState<ModelHubStatus | null>(null);
  const [catalog, setCatalog] = useState<ModelCatalogItem[]>([]);
  const [fallbackHardware, setFallbackHardware] = useState<HardwareTelemetry | null>(null);
  const [loading, setLoading] = useState(false);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  // Local GGUF + LoRA form
  const [localName, setLocalName] = useState("");
  const [localPath, setLocalPath] = useState("");
  const [localLoraPath, setLocalLoraPath] = useState("");
  const [localCtx, setLocalCtx] = useState("8192");
  const [localGpuLayers, setLocalGpuLayers] = useState("24");
  const [localVision, setLocalVision] = useState(false);

  // Cloud BYOK / Ollama / Battery saver form
  const [cloudBaseUrl, setCloudBaseUrl] = useState("");
  const [cloudModel, setCloudModel] = useState("");
  const [cloudApiKey, setCloudApiKey] = useState("");
  const [ollamaUrl, setOllamaUrl] = useState("http://127.0.0.1:11434");

  // LoRA Dataset Studio state
  const [datasetStats, setDatasetStats] = useState<DatasetStats | null>(null);
  const [datasetPreview, setDatasetPreview] = useState<DatasetPreviewResponse | null>(null);
  const [datasetLoading, setDatasetLoading] = useState(false);
  const [datasetExportResult, setDatasetExportResult] = useState<DatasetExportResponse | null>(null);

  const applyStatus = useCallback(
    (next: ModelHubStatus) => {
      setStatus(next);
      onStatusChange?.(next);
    },
    [onStatusChange],
  );

  const refreshAll = useCallback(async () => {
    setLoading(true);
    setError(null);
    const [stRes, catRes, hwRes] = await Promise.allSettled([
      fetchModelHubStatus(),
      fetchModelCatalog(),
      fetchHardware(),
    ]);
    if (stRes.status === "fulfilled") {
      applyStatus(stRes.value);
      setCloudBaseUrl((prev) => prev || stRes.value.cloud_base_url || "");
      setCloudModel((prev) => prev || stRes.value.cloud_model || "");
      setOllamaUrl(stRes.value.ollama_url || "http://127.0.0.1:11434");
    } else {
      setError(
        stRes.reason instanceof Error
          ? stRes.reason.message
          : "Не удалось загрузить статус Model Hub.",
      );
    }
    if (catRes.status === "fulfilled") {
      setCatalog(catRes.value);
    }
    if (hwRes.status === "fulfilled" && hwRes.value?.hardware) {
      setFallbackHardware(hwRes.value.hardware);
    }
    setLoading(false);
  }, [applyStatus]);

  const refreshDataset = useCallback(async () => {
    setDatasetLoading(true);
    setError(null);
    const [statsRes, prevRes] = await Promise.allSettled([
      fetchDatasetStats(),
      fetchDatasetPreview(10),
    ]);
    if (statsRes.status === "fulfilled") {
      setDatasetStats(statsRes.value);
    } else {
      setError(
        statsRes.reason instanceof Error
          ? statsRes.reason.message
          : "Не удалось загрузить статистику датасета LoRA.",
      );
    }
    if (prevRes.status === "fulfilled") {
      setDatasetPreview(prevRes.value);
    }
    setDatasetLoading(false);
  }, []);

  useEffect(() => {
    if (!open) {
      return;
    }
    setNotice(null);
    setError(null);
    void refreshAll();
  }, [open, refreshAll]);

  useEffect(() => {
    if (!open || tab !== "lora") {
      return;
    }
    void refreshDataset();
  }, [open, tab, refreshDataset]);

  useEffect(() => {
    if (!open) {
      return;
    }
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        onClose();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, onClose]);

  const hasActiveDownload = Boolean(
    status?.download_jobs.some((j) =>
      ["queued", "downloading", "verifying"].includes(j.status),
    ),
  );

  useEffect(() => {
    if (!open || !hasActiveDownload) {
      return;
    }
    const timer = setInterval(() => {
      void fetchModelHubStatus()
        .then((next) => {
          applyStatus(next);
        })
        .catch(() => {
          // Keep current state on transient poll error.
        });
    }, 1500);
    return () => clearInterval(timer);
  }, [open, hasActiveDownload, applyStatus]);

  if (!open) {
    return null;
  }

  const effectiveHw = status?.hardware ?? hardware ?? fallbackHardware;
  const primaryGpu = effectiveHw?.gpus[0] ?? null;
  const modeInfo = MODE_LABELS[status?.active_mode ?? "fallback"];

  const handleBrowse = async (target: "model" | "lora") => {
    const picked = await pickLocalModelFile(
      target === "model" ? "Выберите файл модели (.gguf)" : "Выберите LoRA-адаптер (.gguf)",
      ["gguf"],
    );
    if (!picked) {
      setNotice("Нативный выбор файла доступен в desktop-версии Tauri; путь можно ввести вручную.");
      return;
    }
    if (target === "model") {
      setLocalPath(picked);
      if (!localName.trim()) {
        const fileName = picked.split(/[\\/]/).pop() ?? "";
        setLocalName(fileName.replace(/\.gguf$/i, ""));
      }
    } else {
      setLocalLoraPath(picked);
    }
  };

  const handleRegisterLocal = async (e: FormEvent) => {
    e.preventDefault();
    if (!localName.trim() || !localPath.trim()) {
      setError("Укажите название модели и путь к файлу .gguf.");
      return;
    }
    setBusyId("register");
    setError(null);
    setNotice(null);
    try {
      await registerLocalModel({
        name: localName.trim(),
        file_path: localPath.trim(),
        lora_path: localLoraPath.trim() || null,
        context_length: Number.parseInt(localCtx, 10) || 8192,
        gpu_layers: Number.parseInt(localGpuLayers, 10) || 24,
        supports_vision: localVision,
      });
      setLocalName("");
      setLocalPath("");
      setLocalLoraPath("");
      setNotice("Локальная модель зарегистрирована.");
      await refreshAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Ошибка регистрации модели.");
    } finally {
      setBusyId(null);
    }
  };

  const handleLoadModel = async (modelId: string) => {
    setBusyId(modelId);
    setError(null);
    setNotice(null);
    try {
      const next = await loadModel(modelId);
      applyStatus(next);
      setNotice("Модель загружена в единый LLM-слот (Auto-Swap).");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось загрузить модель.");
    } finally {
      setBusyId(null);
    }
  };

  const handleUnload = async () => {
    setBusyId("unload");
    setError(null);
    setNotice(null);
    try {
      const next = await unloadModel();
      applyStatus(next);
      setNotice("LLM-слот освобождён — активен детерминированный fallback.");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось выгрузить модель.");
    } finally {
      setBusyId(null);
    }
  };

  const handleStartDownload = async (item: ModelCatalogItem) => {
    setBusyId(item.id);
    setError(null);
    setNotice(null);
    try {
      await startModelDownload({
        catalog_id: item.id,
        name: item.name,
        url: item.download_url,
        sha256: item.sha256,
        supports_vision: item.supports_vision,
        params_b: item.params_b,
        quantization: item.quantization,
        context_length: item.context_length,
        gpu_layers: item.recommended_gpu_layers,
      });
      setNotice(`Запущена загрузка ${item.name}.`);
      const next = await fetchModelHubStatus();
      applyStatus(next);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось запустить загрузку.");
    } finally {
      setBusyId(null);
    }
  };

  const handleCancelDownload = async (jobId: string) => {
    setBusyId(jobId);
    try {
      await cancelModelDownload(jobId);
      const next = await fetchModelHubStatus();
      applyStatus(next);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось отменить загрузку.");
    } finally {
      setBusyId(null);
    }
  };

  const handleSaveCloud = async (e: FormEvent, activate = false) => {
    e.preventDefault();
    setBusyId("cloud");
    setError(null);
    setNotice(null);
    try {
      const next = await updateCloudConfig({
        enabled: activate ? true : undefined,
        base_url: cloudBaseUrl.trim() || null,
        model: cloudModel.trim() || null,
        api_key: cloudApiKey.trim() || undefined,
        ollama_url: ollamaUrl.trim() || undefined,
      });
      applyStatus(next);
      setCloudApiKey("");
      setNotice(
        activate
          ? "Режим Cloud BYOK активирован (локальный слот освобождён)."
          : "Настройки сохранены (API-ключ хранится только в DPAPI Vault).",
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "Ошибка сохранения настроек Cloud BYOK.");
    } finally {
      setBusyId(null);
    }
  };

  const handleClearCloudKey = async () => {
    setBusyId("clear-key");
    setError(null);
    try {
      const next = await updateCloudConfig({ clear_api_key: true });
      applyStatus(next);
      setNotice("API-ключ удалён из DPAPI Vault.");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось удалить ключ.");
    } finally {
      setBusyId(null);
    }
  };

  const handleToggleBatterySaver = async () => {
    const nextFlag = !(status?.battery_saver_enabled ?? false);
    setBusyId("battery");
    setError(null);
    try {
      const next = await updateCloudConfig({ battery_saver_enabled: nextFlag });
      applyStatus(next);
      setNotice(
        nextFlag
          ? "Экономия батареи включена — локальный LLM-сервер остановлен."
          : "Экономия батареи выключена.",
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось переключить режим батареи.");
    } finally {
      setBusyId(null);
    }
  };

  const handleSelectOllama = async (modelName: string) => {
    setBusyId(`ollama-${modelName}`);
    setError(null);
    try {
      const next = await selectOllamaModel(modelName, ollamaUrl.trim() || undefined);
      applyStatus(next);
      setNotice(`Выбрана модель Ollama: ${modelName}`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось переключиться на Ollama.");
    } finally {
      setBusyId(null);
    }
  };

  const handleExportDataset = async () => {
    setBusyId("export-dataset");
    setError(null);
    setNotice(null);
    try {
      const result = await exportDatasetJsonl();
      setDatasetExportResult(result);
      setNotice(`Экспортирован JSONL: ${result.filename} (${result.sample_count} примеров).`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось экспортировать датасет LoRA.");
    } finally {
      setBusyId(null);
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 bg-black/75 backdrop-blur-[2px] flex items-center justify-center p-4"
      role="dialog"
      aria-modal="true"
      aria-labelledby="model-hub-title"
      data-testid="model-hub-modal"
      onClick={(e) => {
        if (e.target === e.currentTarget) {
          onClose();
        }
      }}
    >
      <div className="w-full max-w-[780px] max-h-[86vh] rounded-lg border border-[#27272A] bg-[#111113] shadow-2xl flex flex-col overflow-hidden">
        {/* Header */}
        <div className="px-4 py-3 border-b border-[#27272A] flex items-center justify-between gap-3 shrink-0">
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              <Cpu className="h-4 w-4 text-[#FAFAFA] shrink-0" />
              <h2 id="model-hub-title" className="text-[14px] font-semibold text-[#FAFAFA]">
                Model Hub
              </h2>
              <span className="px-1.5 py-0.5 rounded border border-white/[0.12] bg-white/[0.08] text-[10px] font-mono text-[#FAFAFA]">
                1 активный слот · Auto-Swap
              </span>
            </div>
            <p className="text-[11px] text-[#A1A1AA] mt-0.5 font-num truncate">
              {effectiveHw
                ? `${effectiveHw.cpu_model} · RAM ${formatGb(effectiveHw.ram_used_gb)} / ${formatGb(effectiveHw.ram_total_gb)} (${formatPercent(effectiveHw.ram_percent)}) · ${primaryGpu?.name ?? "CPU"}`
                : loading
                  ? "Загрузка телеметрии оборудования…"
                  : "Телеметрия оборудования недоступна — нажмите «Обновить статус»"}
            </p>
          </div>
          <div className="flex items-center gap-1.5 shrink-0">
            <button
              type="button"
              onClick={() => void refreshAll()}
              disabled={loading}
              className="h-7 w-7 rounded hover:bg-[#18181B] flex items-center justify-center text-[#A1A1AA] hover:text-[#FAFAFA] cursor-pointer disabled:opacity-50"
              title="Обновить статус"
              aria-label="Обновить статус"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
            </button>
            <button
              type="button"
              onClick={onClose}
              aria-label="Закрыть Model Hub"
              data-testid="model-hub-close-btn"
              className="h-7 w-7 rounded hover:bg-[#18181B] flex items-center justify-center text-[#A1A1AA] hover:text-[#FAFAFA] cursor-pointer"
            >
              <X className="h-4 w-4" />
            </button>
          </div>
        </div>

        {/* Slot Status Strip */}
        <div
          className="px-4 py-2.5 bg-[#09090B] border-b border-[#27272A] flex items-center justify-between gap-3 shrink-0 flex-wrap"
          data-testid="model-slot-status"
        >
          <div className="flex items-center gap-2 min-w-0 text-[11px]">
            <span className={`px-2 py-0.5 rounded border font-medium ${modeInfo.cls}`}>
              {modeInfo.label}
            </span>
            {status?.active_model_name && (
              <span className="text-[#FAFAFA] font-medium truncate">
                {status.active_model_name}
              </span>
            )}
            {status?.server_running && status.server_port && (
              <span className="font-mono text-[10px] text-[#71717A]">
                127.0.0.1:{status.server_port}
              </span>
            )}
          </div>
          {status && status.active_mode !== "fallback" && (
            <button
              type="button"
              onClick={() => void handleUnload()}
              disabled={busyId === "unload"}
              data-testid="model-unload-btn"
              className="h-7 px-2.5 rounded border border-rose-500/40 bg-rose-500/12 hover:bg-rose-500/20 text-[11px] font-medium text-rose-200 flex items-center gap-1.5 cursor-pointer disabled:opacity-50"
            >
              <Square className="h-3 w-3" />
              Выгрузить слот
            </button>
          )}
        </div>

        {/* Tabs */}
        <div className="px-4 h-[36px] border-b border-[#27272A] flex items-center gap-1 text-[12px] shrink-0 overflow-x-auto">
          {(
            [
              ["catalog", "Каталог (32 ГБ DDR5)", "model-tab-catalog"],
              ["local", "Локальные модели", "model-tab-local"],
              ["cloud", "Cloud BYOK / Батарея", "model-tab-cloud"],
              ["lora", "Датасет LoRA", "tab-lora-dataset"],
            ] as [HubTab, string, string][]
          ).map(([id, label, testId]) => (
            <button
              key={id}
              type="button"
              onClick={() => setTab(id)}
              data-testid={testId}
              className={`h-full px-3 border-b-2 font-medium transition-colors cursor-pointer whitespace-nowrap ${
                tab === id
                  ? "border-white/[0.12] text-[#FAFAFA]"
                  : "border-transparent text-[#A1A1AA] hover:text-[#FAFAFA]"
              }`}
            >
              {label}
            </button>
          ))}
        </div>

        {/* Banners */}
        {(error || notice) && (
          <div className="px-4 pt-3 space-y-1.5 shrink-0">
            {error && (
              <div className="rounded border border-rose-500/40 bg-rose-500/12 px-3 py-1.5 text-[11px] text-rose-200">
                {error}
              </div>
            )}
            {notice && (
              <div className="rounded border border-emerald-500/35 bg-emerald-500/10 px-3 py-1.5 text-[11px] text-emerald-200">
                {notice}
              </div>
            )}
          </div>
        )}

        {/* Body */}
        <div className="flex-1 min-h-0 overflow-y-auto p-4 space-y-3">
          {tab === "catalog" && (
            <div className="space-y-2.5">
              {catalog.length === 0 ? (
                <div className="text-[12px] text-[#71717A] py-6 text-center">
                  {loading ? "Загрузка каталога…" : "Каталог моделей недоступен."}
                </div>
              ) : (
                catalog.map((item) => {
                  const activeJob = status?.download_jobs.find(
                    (j) =>
                      j.name === item.name &&
                      ["queued", "downloading", "verifying"].includes(j.status),
                  );
                  return (
                    <div
                      key={item.id}
                      className="rounded-md border border-[#27272A] bg-[#09090B] p-3 space-y-2"
                    >
                      <div className="flex items-start justify-between gap-3 flex-wrap">
                        <div className="space-y-1 min-w-0">
                          <div className="flex items-center gap-2 flex-wrap">
                            <span className="text-[12px] font-semibold text-[#FAFAFA]">
                              {item.name}
                            </span>
                            <span
                              className={`px-1.5 py-0.5 rounded border text-[10px] font-medium ${compatBadgeClass(item.compatibility)}`}
                            >
                              {item.compatibility_label}
                            </span>
                          </div>
                          <div className="text-[10.5px] text-[#A1A1AA] font-num">
                            Вес: {item.size_gb} ГБ · Оценка RAM: ~{item.estimated_ram_gb} ГБ · GPU-слои: {item.recommended_gpu_layers}
                          </div>
                          <div className="text-[10.5px] text-[#71717A]">{item.note}</div>
                        </div>
                        <div className="shrink-0">
                          {item.installed && item.installed_model_id ? (
                            <button
                              type="button"
                              onClick={() => void handleLoadModel(item.installed_model_id ?? "")}
                              disabled={busyId === item.installed_model_id}
                              className="h-7 px-2.5 rounded border border-emerald-500/45 bg-emerald-500/15 hover:bg-emerald-500/25 text-[11px] font-medium text-emerald-200 flex items-center gap-1 cursor-pointer"
                            >
                              <Play className="h-3 w-3" />
                              Загрузить
                            </button>
                          ) : activeJob ? (
                            <button
                              type="button"
                              onClick={() => void handleCancelDownload(activeJob.job_id)}
                              className="h-7 px-2.5 rounded border border-rose-500/40 bg-rose-500/12 text-[11px] text-rose-200 cursor-pointer"
                            >
                              Отменить
                            </button>
                          ) : (
                            <button
                              type="button"
                              onClick={() => void handleStartDownload(item)}
                              disabled={busyId === item.id}
                              className="h-7 px-2.5 rounded border border-white/[0.12] bg-white/[0.08] hover:bg-white/[0.08] text-[11px] font-medium text-[#FAFAFA] flex items-center gap-1.5 cursor-pointer disabled:opacity-50"
                            >
                              {busyId === item.id ? (
                                <Loader2 className="h-3 w-3 animate-spin" />
                              ) : (
                                <Download className="h-3 w-3" />
                              )}
                              Скачать
                            </button>
                          )}
                        </div>
                      </div>
                      {activeJob && (
                        <div className="space-y-1">
                          <div className="h-1.5 rounded-full bg-[#18181B] overflow-hidden">
                            <div
                              className="h-full bg-white/[0.08] transition-all"
                              style={{ width: `${activeJob.progress_pct}%` }}
                            />
                          </div>
                          <div className="text-[10px] font-num text-[#A1A1AA] flex justify-between">
                            <span>Статус: {activeJob.status}</span>
                            <span>
                              {activeJob.progress_pct}% · {activeJob.speed_mbps} МБ/с
                            </span>
                          </div>
                        </div>
                      )}
                    </div>
                  );
                })
              )}
            </div>
          )}

          {tab === "local" && (
            <div className="space-y-4">
              {/* Registered list */}
              <div className="space-y-2">
                <div className="text-[11px] font-semibold text-[#FAFAFA] flex items-center gap-1.5">
                  <HardDrive className="h-3.5 w-3.5 text-[#FAFAFA]" />
                  Зарегистрированные модели
                </div>
                {status?.registered_models.length ? (
                  <div className="space-y-1.5">
                    {status.registered_models.map((m) => (
                      <div
                        key={m.id}
                        className="rounded border border-[#27272A] bg-[#09090B] px-3 py-2 flex items-center justify-between gap-3"
                      >
                        <div className="min-w-0">
                          <div className="flex items-center gap-2">
                            <span className="text-[12px] font-medium text-[#FAFAFA] truncate">
                              {m.name}
                            </span>
                            {m.lora_path && (
                              <span className="px-1.5 py-0.5 rounded bg-violet-500/15 border border-violet-500/35 text-[9.5px] text-violet-300">
                                LoRA
                              </span>
                            )}
                            {m.supports_vision && (
                              <span className="px-1.5 py-0.5 rounded bg-[#3B82F6]/[0.12] border border-blue-500/25 text-[9.5px] text-blue-400">
                                Vision
                              </span>
                            )}
                          </div>
                          <div className="text-[10px] font-mono text-[#71717A] truncate">
                            {m.file_path ?? "—"}
                          </div>
                        </div>
                        <button
                          type="button"
                          onClick={() => void handleLoadModel(m.id)}
                          disabled={m.is_active || busyId === m.id}
                          className={`h-7 px-2.5 rounded border text-[11px] font-medium shrink-0 ${
                            m.is_active
                              ? "border-emerald-500/40 bg-emerald-500/12 text-emerald-300 cursor-default"
                              : "border-white/[0.12] bg-white/[0.08] hover:bg-white/[0.08] text-[#FAFAFA] cursor-pointer"
                          }`}
                        >
                          {m.is_active ? "Активна" : "Загрузить"}
                        </button>
                      </div>
                    ))}
                  </div>
                ) : (
                  <div className="text-[11px] text-[#71717A] py-2">
                    Локальные `.gguf` модели ещё не добавлены.
                  </div>
                )}
              </div>

              {/* Register local .gguf + LoRA */}
              <form
                onSubmit={(e) => void handleRegisterLocal(e)}
                className="rounded-md border border-[#27272A] bg-[#09090B] p-3 space-y-2.5"
                data-testid="register-local-form"
              >
                <div className="text-[11px] font-semibold text-[#FAFAFA]">
                  Добавить локальный .gguf + LoRA
                </div>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                  <input
                    type="text"
                    value={localName}
                    onChange={(e) => setLocalName(e.target.value)}
                    placeholder="Название (например, Qwen3-8B-Q4)"
                    className="h-8 px-2.5 rounded bg-[#111113] border border-[#27272A] text-[11px] text-[#FAFAFA] placeholder:text-[#71717A] focus:border-white/[0.22] focus:outline-none"
                  />
                  <div className="flex gap-1.5">
                    <input
                      type="text"
                      value={localPath}
                      onChange={(e) => setLocalPath(e.target.value)}
                      placeholder="C:\models\qwen3-8b-q4_k_m.gguf"
                      className="flex-1 min-w-0 h-8 px-2.5 rounded bg-[#111113] border border-[#27272A] text-[11px] font-mono text-[#FAFAFA] placeholder:text-[#71717A] focus:border-white/[0.22] focus:outline-none"
                    />
                    <button
                      type="button"
                      onClick={() => void handleBrowse("model")}
                      className="h-8 px-2 rounded border border-[#27272A] bg-[#18181B] hover:border-white/[0.18] text-[11px] text-[#A1A1AA] hover:text-[#FAFAFA] flex items-center gap-1 cursor-pointer shrink-0"
                    >
                      <FolderOpen className="h-3.5 w-3.5" />
                      Обзор
                    </button>
                  </div>
                </div>
                <div className="flex gap-1.5">
                  <input
                    type="text"
                    value={localLoraPath}
                    onChange={(e) => setLocalLoraPath(e.target.value)}
                    placeholder="Опциональный LoRA-адаптер (.gguf)"
                    className="flex-1 min-w-0 h-8 px-2.5 rounded bg-[#111113] border border-[#27272A] text-[11px] font-mono text-[#FAFAFA] placeholder:text-[#71717A] focus:border-white/[0.22] focus:outline-none"
                  />
                  <button
                    type="button"
                    onClick={() => void handleBrowse("lora")}
                    className="h-8 px-2 rounded border border-[#27272A] bg-[#18181B] hover:border-white/[0.18] text-[11px] text-[#A1A1AA] hover:text-[#FAFAFA] flex items-center gap-1 cursor-pointer shrink-0"
                  >
                    <FolderOpen className="h-3.5 w-3.5" />
                    LoRA
                  </button>
                </div>
                <div className="flex items-center gap-3 flex-wrap text-[11px]">
                  <label className="flex items-center gap-1.5 text-[#A1A1AA]">
                    ctx
                    <input
                      type="number"
                      value={localCtx}
                      onChange={(e) => setLocalCtx(e.target.value)}
                      className="w-20 h-7 px-2 rounded bg-[#111113] border border-[#27272A] text-[#FAFAFA] font-num"
                    />
                  </label>
                  <label className="flex items-center gap-1.5 text-[#A1A1AA]">
                    GPU-слои
                    <input
                      type="number"
                      value={localGpuLayers}
                      onChange={(e) => setLocalGpuLayers(e.target.value)}
                      className="w-16 h-7 px-2 rounded bg-[#111113] border border-[#27272A] text-[#FAFAFA] font-num"
                    />
                  </label>
                  <label className="flex items-center gap-1.5 text-[#A1A1AA] cursor-pointer">
                    <input
                      type="checkbox"
                      checked={localVision}
                      onChange={(e) => setLocalVision(e.target.checked)}
                      className="accent-[#3B82F6]"
                    />
                    Vision
                  </label>
                  <button
                    type="submit"
                    disabled={busyId === "register"}
                    className="ml-auto h-7 px-3 rounded bg-white/[0.08] hover:bg-white/[0.08] text-[11px] font-semibold text-white cursor-pointer disabled:opacity-50"
                  >
                    Зарегистрировать
                  </button>
                </div>
                <div className="text-[10px] text-[#71717A]">
                  llama-server:{" "}
                  {status?.llama_server_found
                    ? status.llama_server_path
                    : "не найден (положите в data/bin/ или используйте Ollama / Cloud BYOK)"}
                </div>
              </form>
            </div>
          )}

          {tab === "cloud" && (
            <div className="space-y-3">
              {/* Battery Saver */}
              <div className="rounded-md border border-[#27272A] bg-[#09090B] p-3 flex items-center justify-between gap-3">
                <div className="flex items-center gap-2.5 min-w-0">
                  <BatteryCharging className="h-4 w-4 text-amber-400 shrink-0" />
                  <div className="text-[11px]">
                    <div className="font-semibold text-[#FAFAFA]">Экономия батареи</div>
                    <div className="text-[#A1A1AA]">
                      Отключает локальный llama-server, освобождая DDR5 и заряд аккумулятора.
                    </div>
                  </div>
                </div>
                <button
                  type="button"
                  onClick={() => void handleToggleBatterySaver()}
                  disabled={busyId === "battery"}
                  className={`h-7 px-2.5 rounded border text-[11px] font-medium shrink-0 cursor-pointer ${
                    status?.battery_saver_enabled
                      ? "border-amber-500/50 bg-amber-500/20 text-amber-200"
                      : "border-[#27272A] bg-[#18181B] text-[#A1A1AA]"
                  }`}
                >
                  {status?.battery_saver_enabled ? "Включена" : "Выключена"}
                </button>
              </div>

              {/* Ollama Auto-Detect */}
              <div className="rounded-md border border-[#27272A] bg-[#09090B] p-3 space-y-2">
                <div className="flex items-center justify-between text-[11px]">
                  <span className="font-semibold text-[#FAFAFA]">Локальная Ollama</span>
                  <span
                    className={`px-1.5 py-0.5 rounded border text-[10px] ${
                      status?.ollama_running
                        ? "border-emerald-500/40 bg-emerald-500/12 text-emerald-300"
                        : "border-[#27272A] bg-[#18181B] text-[#71717A]"
                    }`}
                  >
                    {status?.ollama_running ? "запущена" : "не обнаружена"}
                  </span>
                </div>
                {status?.ollama_models.length ? (
                  <div className="flex flex-wrap gap-1.5">
                    {status.ollama_models.map((name) => (
                      <button
                        key={name}
                        type="button"
                        onClick={() => void handleSelectOllama(name)}
                        disabled={busyId === `ollama-${name}`}
                        className={`h-7 px-2.5 rounded border text-[11px] font-mono cursor-pointer ${
                          status.active_mode === "ollama" && status.ollama_model === name
                            ? "border-blue-500/25 bg-[#3B82F6]/[0.12] text-blue-400"
                            : "border-[#27272A] bg-[#18181B] text-[#E4E4E7] hover:border-white/[0.18]"
                        }`}
                      >
                        {name}
                      </button>
                    ))}
                  </div>
                ) : (
                  <div className="text-[10.5px] text-[#71717A]">
                    Адрес: <span className="font-mono">{ollamaUrl}</span>
                  </div>
                )}
              </div>

              {/* Cloud BYOK Form */}
              <form
                onSubmit={(e) => void handleSaveCloud(e, true)}
                className="rounded-md border border-[#27272A] bg-[#09090B] p-3 space-y-2.5"
              >
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-1.5 text-[11px] font-semibold text-[#FAFAFA]">
                    <Cloud className="h-3.5 w-3.5 text-[#FAFAFA]" />
                    OpenAI-compatible BYOK
                  </div>
                  <span className="text-[10px] font-mono text-[#A1A1AA]">
                    Ключ: {status?.cloud_key_masked ?? "не задан"}
                  </span>
                </div>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                  <input
                    type="text"
                    value={cloudBaseUrl}
                    onChange={(e) => setCloudBaseUrl(e.target.value)}
                    placeholder="https://api.openai.com/v1"
                    className="h-8 px-2.5 rounded bg-[#111113] border border-[#27272A] text-[11px] font-mono text-[#FAFAFA] placeholder:text-[#71717A] focus:border-white/[0.22] focus:outline-none"
                  />
                  <input
                    type="text"
                    value={cloudModel}
                    onChange={(e) => setCloudModel(e.target.value)}
                    placeholder="gpt-4o-mini / qwen-max"
                    className="h-8 px-2.5 rounded bg-[#111113] border border-[#27272A] text-[11px] font-mono text-[#FAFAFA] placeholder:text-[#71717A] focus:border-white/[0.22] focus:outline-none"
                  />
                </div>
                <input
                  type="password"
                  autoComplete="off"
                  value={cloudApiKey}
                  onChange={(e) => setCloudApiKey(e.target.value)}
                  placeholder="sk-… (сохраняется только в DPAPI Vault)"
                  data-testid="cloud-api-key-input"
                  className="w-full h-8 px-2.5 rounded bg-[#111113] border border-[#27272A] text-[11px] font-mono text-[#FAFAFA] placeholder:text-[#71717A] focus:border-white/[0.22] focus:outline-none"
                />
                <div className="flex items-center justify-between gap-2 text-[10px] text-[#FAFAFA]">
                  <span className="flex items-center gap-1">
                    <KeyRound className="h-3 w-3 shrink-0" />
                    Ключ шифруется в Windows Credential Manager / DPAPI.
                  </span>
                  <div className="flex items-center gap-1.5 shrink-0">
                    {status?.cloud_key_configured && (
                      <button
                        type="button"
                        onClick={() => void handleClearCloudKey()}
                        className="h-7 px-2 rounded border border-rose-500/40 text-rose-300 text-[11px] cursor-pointer"
                      >
                        Очистить ключ
                      </button>
                    )}
                    <button
                      type="submit"
                      disabled={busyId === "cloud"}
                      className="h-7 px-3 rounded bg-white/[0.08] hover:bg-white/[0.08] text-white text-[11px] font-semibold cursor-pointer disabled:opacity-50"
                    >
                      Сохранить и включить
                    </button>
                  </div>
                </div>
              </form>
            </div>
          )}

          {tab === "lora" && (
            <div className="space-y-3" data-testid="lora-dataset-studio">
              {/* Header strip: PII Scrubber badge + Export button */}
              <div className="rounded-md border border-[#27272A] bg-[#09090B] p-3 flex items-center justify-between gap-3 flex-wrap">
                <div className="flex items-center gap-2 min-w-0 flex-wrap">
                  <Database className="h-4 w-4 text-[#FAFAFA] shrink-0" />
                  <span className="text-[12px] font-semibold text-[#FAFAFA]">
                    LoRA Studio (ChatML JSONL)
                  </span>
                  <span
                    data-testid="pii-scrubber-badge"
                    className="inline-flex items-center gap-1 px-2 py-0.5 rounded border border-emerald-500/40 bg-emerald-500/12 text-[10px] font-medium text-emerald-300"
                  >
                    <ShieldCheck className="h-3 w-3 shrink-0" />
                    Секреты и пути очищены (PII Scrubber)
                  </span>
                </div>
                <div className="flex items-center gap-1.5 shrink-0">
                  <button
                    type="button"
                    onClick={() => void refreshDataset()}
                    disabled={datasetLoading}
                    className="h-7 px-2 rounded border border-[#27272A] bg-[#18181B] hover:border-white/[0.18] text-[11px] text-[#A1A1AA] hover:text-[#FAFAFA] flex items-center gap-1 cursor-pointer disabled:opacity-50"
                    title="Обновить датасет"
                  >
                    <RefreshCw className={`h-3 w-3 ${datasetLoading ? "animate-spin" : ""}`} />
                  </button>
                  <button
                    type="button"
                    onClick={() => void handleExportDataset()}
                    disabled={busyId === "export-dataset"}
                    data-testid="btn-export-dataset"
                    className="h-7 px-3 rounded border border-white/[0.12] bg-white/[0.08] hover:bg-white/[0.08] text-[11px] font-semibold text-white flex items-center gap-1.5 cursor-pointer disabled:opacity-50"
                  >
                    {busyId === "export-dataset" ? (
                      <Loader2 className="h-3 w-3 animate-spin" />
                    ) : (
                      <FileJson className="h-3 w-3" />
                    )}
                    <span>Экспортировать JSONL</span>
                  </button>
                </div>
              </div>

              {/* Compact stat cards */}
              <div className="grid grid-cols-2 sm:grid-cols-4 gap-2" data-testid="lora-stats-grid">
                <div className="rounded border border-[#27272A] bg-[#09090B] px-2.5 py-2">
                  <div className="text-[10px] text-[#A1A1AA]">Всего</div>
                  <div className="text-[16px] font-semibold font-num text-[#FAFAFA]">
                    {datasetStats?.total ?? 0}
                  </div>
                </div>
                <div className="rounded border border-[#27272A] bg-[#09090B] px-2.5 py-2">
                  <div className="text-[10px] text-[#A1A1AA]">tool_calling / OrderDiff</div>
                  <div className="text-[16px] font-semibold font-num text-[#FAFAFA]">
                    {datasetStats?.by_category?.order_diff_tool_chain ?? 0}
                  </div>
                </div>
                <div className="rounded border border-[#27272A] bg-[#09090B] px-2.5 py-2">
                  <div className="text-[10px] text-[#A1A1AA]">Размеченные диалоги</div>
                  <div className="text-[16px] font-semibold font-num text-emerald-300">
                    {datasetStats?.by_category?.copilot_feedback ?? 0}
                  </div>
                </div>
                <div className="rounded border border-[#27272A] bg-[#09090B] px-2.5 py-2">
                  <div className="text-[10px] text-[#A1A1AA]">AI-журнал</div>
                  <div className="text-[16px] font-semibold font-num text-blue-400">
                    {datasetStats?.by_category?.journal_review ?? 0}
                  </div>
                </div>
              </div>

              {/* Export result summary */}
              {datasetExportResult && (
                <div
                  data-testid="dataset-export-result"
                  className="rounded-md border border-emerald-500/40 bg-emerald-500/10 p-2.5 text-[11px] space-y-1"
                >
                  <div className="flex items-center justify-between gap-2 flex-wrap text-emerald-200 font-medium">
                    <span>Файл: {datasetExportResult.filename}</span>
                    <span className="font-num text-[10.5px]">
                      {datasetExportResult.sample_count} прим. ·{" "}
                      {formatFileSize(datasetExportResult.size_bytes)}
                    </span>
                  </div>
                  <div className="font-mono text-[10px] text-emerald-300/90 break-all">
                    {datasetExportResult.path}
                  </div>
                </div>
              )}

              {/* Preview list */}
              <div className="space-y-2">
                <div className="text-[11px] font-semibold text-[#FAFAFA]">
                  Предпросмотр очищенных ChatML-примеров (до 10)
                </div>
                {datasetLoading && !datasetPreview ? (
                  <div className="text-[11px] text-[#71717A] py-4 text-center">
                    Загрузка примеров…
                  </div>
                ) : datasetPreview && datasetPreview.samples.length > 0 ? (
                  <div className="space-y-2" data-testid="lora-preview-list">
                    {datasetPreview.samples.map((sample, idx) => (
                      <div
                        key={`sample-${idx}`}
                        className="rounded-md border border-[#27272A] bg-[#09090B] p-2.5 space-y-1.5"
                      >
                        <div className="flex items-center gap-1.5 flex-wrap text-[10px]">
                          <span className="font-mono text-[#71717A]">#{idx + 1}</span>
                          <span className="px-1.5 py-px rounded border border-[#27272A] bg-[#18181B] text-[#E4E4E7]">
                            {sampleCategoryLabel(sample)}
                          </span>
                          {sample.tools.length > 0 && (
                            <span className="px-1.5 py-px rounded border border-white/[0.12] bg-white/[0.08] font-mono text-[#FAFAFA]">
                              tools: {sample.tools.length}
                            </span>
                          )}
                        </div>
                        <div className="space-y-1">
                          {sample.messages.map((msg, mIdx) => {
                            const role = typeof msg.role === "string" ? msg.role : "msg";
                            const roleCls =
                              role === "assistant"
                                ? "border-emerald-500/35 bg-emerald-500/10 text-emerald-300"
                                : role === "user"
                                  ? "border-blue-500/25 bg-[#3B82F6]/[0.12] text-blue-400"
                                  : role === "tool"
                                    ? "border-amber-500/35 bg-amber-500/10 text-amber-300"
                                    : "border-[#27272A] bg-[#18181B] text-[#A1A1AA]";
                            return (
                              <div
                                key={`m-${idx}-${mIdx}`}
                                className="flex items-start gap-2 text-[10.5px]"
                              >
                                <span
                                  className={`px-1 py-px rounded border font-mono text-[9px] shrink-0 uppercase ${roleCls}`}
                                >
                                  {role}
                                </span>
                                <span className="text-[#E4E4E7] leading-snug break-words min-w-0">
                                  {formatMessagePreviewContent(msg)}
                                </span>
                              </div>
                            );
                          })}
                        </div>
                      </div>
                    ))}
                  </div>
                ) : (
                  <div className="rounded border border-[#27272A] bg-[#09090B] px-3 py-4 text-[11px] text-[#71717A] text-center">
                    Примеров пока нет. Поставьте 👍/👎 ответам Copilot, выполните AI-разбор сделки
                    или подтвердите заявку OrderDiff.
                  </div>
                )}
              </div>

              {/* Training tip box */}
              <div className="rounded-md border border-white/[0.12] bg-white/[0.08] p-3 text-[10.5px] text-[#E4E4E7] space-y-1">
                <div className="font-semibold text-[#FAFAFA]">
                  Обучение QLoRA (Unsloth / PEFT)
                </div>
                <p className="leading-relaxed">
                  Используйте готовый шаблон{" "}
                  <code className="px-1 rounded bg-[#09090B] border border-[#27272A] font-mono text-[10px] text-[#FAFAFA]">
                    backend/scripts/train_lora_template.py
                  </code>{" "}
                  для дообучения Qwen 3 8B / 14B на экспортированном JSONL, затем конвертируйте
                  адаптер в формат <code className="font-mono text-[#FAFAFA]">.gguf</code> и
                  подключите его во вкладке{" "}
                  <button
                    type="button"
                    onClick={() => setTab("local")}
                    className="text-[#FAFAFA] underline hover:text-[#FAFAFA] cursor-pointer"
                  >
                    Локальные модели
                  </button>
                  .
                </p>
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
