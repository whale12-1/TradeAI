import { useState, type RefObject } from "react";
import { Cpu, PanelRightClose, SendHorizontal, Sparkles } from "lucide-react";
import { formatGb, formatPercent } from "../lib/format";
import type { HardwareTelemetry, MlDiagnosticsStatus, Timeframe } from "../types/api";

interface CopilotPanelProps {
  open: boolean;
  activeTicker: string;
  timeframe: Timeframe;
  hardware: HardwareTelemetry | null;
  mlStatus: MlDiagnosticsStatus | null;
  inputRef: RefObject<HTMLTextAreaElement>;
  onClose: () => void;
}

export function CopilotPanel({
  open,
  activeTicker,
  timeframe,
  hardware,
  mlStatus,
  inputRef,
  onClose,
}: CopilotPanelProps) {
  const [selectedChips, setSelectedChips] = useState<Record<string, boolean>>({
    ticker: true,
    timeframe: true,
    orderbook: true,
    portfolio: false,
  });
  const [prompt, setPrompt] = useState("");
  const [stubNotice, setStubNotice] = useState(false);

  if (!open) {
    return null;
  }

  const chips = [
    { key: "ticker", label: `@${activeTicker}` },
    { key: "timeframe", label: `@${timeframe.toUpperCase()}` },
    { key: "orderbook", label: "@Стакан" },
    { key: "portfolio", label: "@Портфель" },
  ];

  const toggleChip = (key: string) => {
    setSelectedChips((prev) => ({ ...prev, [key]: !prev[key] }));
  };

  const primaryGpu = hardware?.gpus[0] ?? null;
  const ramPct = hardware ? Math.min(100, Math.max(0, hardware.ram_percent)) : 0;

  const handleStubSubmit = () => {
    if (!prompt.trim()) {
      return;
    }
    setStubNotice(true);
  };

  return (
    <aside
      className="w-[340px] shrink-0 border-l border-[#1e2937] bg-[#10151d] flex flex-col min-h-0 overflow-hidden"
      data-testid="copilot-panel"
    >
      {/* Header */}
      <div className="h-[38px] shrink-0 border-b border-[#1e2937] px-3 flex items-center justify-between">
        <div className="flex items-center gap-2">
          <Sparkles className="h-3.5 w-3.5 text-teal-400" />
          <span className="text-[12px] font-semibold text-[#e6edf3]">AI Copilot</span>
          <span className="px-1.5 py-0.5 rounded bg-[#090c10] border border-[#1e2937] text-[10px] font-mono text-[#8b9bb0]">
            Ctrl+K
          </span>
        </div>
        <button
          type="button"
          onClick={onClose}
          className="h-6 w-6 rounded hover:bg-[#141b24] flex items-center justify-center text-[#8b9bb0] hover:text-[#e6edf3] cursor-pointer"
          title="Свернуть панель Copilot"
          aria-label="Свернуть панель Copilot"
        >
          <PanelRightClose className="h-3.5 w-3.5" />
        </button>
      </div>

      {/* Scrollable body */}
      <div className="flex-1 min-h-0 overflow-y-auto p-3 space-y-3">
        {/* @-Context Chips */}
        <div>
          <div className="text-[10px] uppercase tracking-wider text-[#5d6d82] mb-1.5">
            Активный @-контекст
          </div>
          <div className="flex flex-wrap gap-1.5">
            {chips.map((chip) => {
              const active = Boolean(selectedChips[chip.key]);
              return (
                <button
                  key={chip.key}
                  type="button"
                  aria-pressed={active}
                  onClick={() => toggleChip(chip.key)}
                  data-testid={`context-chip-${chip.key}`}
                  className={`px-2 py-0.5 rounded text-[11px] font-mono border transition-colors cursor-pointer ${
                    active
                      ? "border-emerald-500/40 bg-emerald-500/12 text-emerald-300"
                      : "border-[#1e2937] bg-[#090c10] text-[#5d6d82] hover:text-[#8b9bb0]"
                  }`}
                >
                  {chip.label}
                </button>
              );
            })}
          </div>
        </div>

        {/* Model Hub Hardware Card */}
        <div
          className="rounded-md border border-[#1e2937] bg-[#090c10] p-2.5 space-y-2"
          data-testid="model-hub-card"
        >
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-1.5 text-[11px] font-semibold text-[#e6edf3]">
              <Cpu className="h-3.5 w-3.5 text-teal-400" />
              <span>Model Hub</span>
            </div>
            <span className="px-1.5 py-0.5 rounded bg-teal-500/10 border border-teal-500/30 text-[10px] font-medium text-teal-300">
              {hardware?.max_active_llm_slots ?? 1} слот LLM
            </span>
          </div>

          {hardware ? (
            <div className="space-y-1.5 text-[11px]">
              <div className="flex items-start justify-between gap-2">
                <span className="text-[#5d6d82] shrink-0">CPU</span>
                <span className="text-[#e6edf3] text-right truncate" title={hardware.cpu_model}>
                  {hardware.cpu_model}
                </span>
              </div>
              <div className="flex items-center justify-between gap-2">
                <span className="text-[#5d6d82]">Ядра</span>
                <span className="font-num text-[#8b9bb0]">
                  {hardware.physical_cores ?? "—"}C / {hardware.logical_cores}T
                </span>
              </div>
              <div className="space-y-1">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-[#5d6d82]">RAM</span>
                  <span className="font-num text-[#e6edf3]">
                    {formatGb(hardware.ram_used_gb)} / {formatGb(hardware.ram_total_gb)}{" "}
                    <span className="text-[#5d6d82]">({formatPercent(hardware.ram_percent)})</span>
                  </span>
                </div>
                <div className="h-1.5 rounded-full bg-[#141b24] overflow-hidden">
                  <div
                    className={`h-full rounded-full ${ramPct > 85 ? "bg-amber-500" : "bg-teal-500"}`}
                    style={{ width: `${ramPct}%` }}
                  />
                </div>
              </div>
              <div className="flex items-start justify-between gap-2">
                <span className="text-[#5d6d82] shrink-0">GPU</span>
                <span className="text-[#e6edf3] text-right leading-snug">
                  {primaryGpu ? primaryGpu.name : "Не обнаружена"}
                  {primaryGpu?.vram_total_gb
                    ? ` · ${formatGb(primaryGpu.vram_total_gb)}`
                    : " · iGPU / общая память"}
                </span>
              </div>
              <div className="pt-1.5 border-t border-[#1e2937] space-y-1">
                <div className="text-[10px] text-[#5d6d82] uppercase tracking-wider">
                  Рекомендуемый слот
                </div>
                <div className="text-[11px] font-medium text-emerald-300">
                  {hardware.recommended_llm_slot}
                </div>
                <div className="text-[10px] text-[#5d6d82] font-num">
                  PyTorch: {mlStatus?.torch_version ?? hardware.torch_version ?? "—"} (
                  {hardware.ml_device_policy})
                </div>
              </div>
            </div>
          ) : (
            <div className="text-[11px] text-[#5d6d82]">Загрузка телеметрии…</div>
          )}
        </div>

        {/* Stage 2 Placeholder */}
        <div className="rounded-md border border-[#1e2937] bg-[#141b24]/60 p-2.5 space-y-1.5">
          <div className="text-[11px] font-semibold text-[#e6edf3]">
            Stage 2: llama-server + Order Diff
          </div>
          <p className="text-[11px] text-[#8b9bb0] leading-relaxed">
            Локальный запуск GGUF-модели в 1 слоте без перерасхода DDR5, разбор графиков через Snip-to-Copilot и карточки <span className="text-emerald-300 font-mono">Order Diff</span> с ручным подтверждением каждой заявки.
          </p>
        </div>

        {stubNotice && (
          <div className="rounded-md border border-amber-500/30 bg-amber-500/10 p-2 text-[11px] text-amber-200">
            Инференс Copilot подключается в Stage 2 (llama-server). Контекст и Model Hub готовы.
          </div>
        )}
      </div>

      {/* Prompt Input */}
      <div className="p-2.5 border-t border-[#1e2937] bg-[#090c10] shrink-0 space-y-1.5">
        <div className="rounded-md border border-[#1e2937] focus-within:border-teal-500/60 bg-[#10151d] p-2">
          <textarea
            ref={inputRef}
            rows={2}
            value={prompt}
            onChange={(e) => {
              setPrompt(e.target.value);
              if (stubNotice) {
                setStubNotice(false);
              }
            }}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                handleStubSubmit();
              }
            }}
            placeholder={`Спросить про ${activeTicker} (Ctrl+K)…`}
            data-testid="copilot-input"
            className="w-full resize-none bg-transparent text-[12px] text-[#e6edf3] placeholder:text-[#5d6d82] focus:outline-none leading-snug"
          />
          <div className="mt-1.5 flex items-center justify-between">
            <span className="text-[10px] text-[#5d6d82]">
              Stage 2 · Order Diff предпросмотр
            </span>
            <button
              type="button"
              disabled
              onClick={handleStubSubmit}
              title="Отправка активируется в Stage 2 с подключением llama-server"
              className="h-6 px-2 rounded bg-[#141b24] border border-[#1e2937] text-[10px] font-medium text-[#5d6d82] flex items-center gap-1 cursor-not-allowed"
            >
              <SendHorizontal className="h-3 w-3" />
              Stage 2
            </button>
          </div>
        </div>
      </div>
    </aside>
  );
}
