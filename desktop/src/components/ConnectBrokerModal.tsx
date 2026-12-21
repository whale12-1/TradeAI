import { useEffect, useState, type FormEvent } from "react";
import { Eye, EyeOff, Lock, ShieldCheck, X } from "lucide-react";
import type { BrokerConnectionInfo, BrokerMode, BrokerStatus } from "../types/api";

interface ConnectBrokerModalProps {
  open: boolean;
  brokerStatus: BrokerStatus | null;
  onClose: () => void;
  onConnect: (token: string, preferredMode: BrokerMode) => Promise<BrokerConnectionInfo>;
  onSwitchMode: (mode: BrokerMode, options?: { confirm_phrase?: string }) => Promise<void>;
}

const MODE_OPTIONS: Array<{ value: BrokerMode; title: string; desc: string; danger?: boolean }> = [
  {
    value: "paper",
    title: "Paper (локальная песочница)",
    desc: "1 000 000 ₽ виртуального капитала в SQLite, комиссия 0,05%.",
  },
  {
    value: "tinvest_sandbox",
    title: "T-Invest Sandbox",
    desc: "Официальная песочница Т-Инвестиций через REST API.",
  },
  {
    value: "tinvest_readonly",
    title: "Read-Only (только чтение)",
    desc: "Жёсткая блокировка ордеров в адаптере (ReadOnlyBrokerError).",
  },
  {
    value: "tinvest_live",
    title: "LIVE (реальные деньги)",
    desc: "Только ручные подтверждённые заявки. Боты и AI заблокированы стеной AI-to-Money.",
    danger: true,
  },
];

export function ConnectBrokerModal({
  open,
  brokerStatus,
  onClose,
  onConnect,
  onSwitchMode,
}: ConnectBrokerModalProps) {
  const [selectedMode, setSelectedMode] = useState<BrokerMode>("tinvest_readonly");
  const [token, setToken] = useState("");
  const [liveConfirmPhrase, setLiveConfirmPhrase] = useState("");
  const [showToken, setShowToken] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<BrokerConnectionInfo | null>(null);

  useEffect(() => {
    if (!open) {
      return;
    }
    setError(null);
    setResult(null);
    setToken("");
    setLiveConfirmPhrase("");
    setShowToken(false);
    setSelectedMode(
      brokerStatus?.mode === "tinvest_sandbox"
        ? "tinvest_sandbox"
        : brokerStatus?.mode === "tinvest_live"
          ? "tinvest_live"
          : "tinvest_readonly",
    );
  }, [open, brokerStatus?.mode]);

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

  if (!open) {
    return null;
  }

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    setResult(null);

    if (selectedMode === "paper") {
      setBusy(true);
      try {
        await onSwitchMode("paper");
        onClose();
      } catch (err) {
        setError(err instanceof Error ? err.message : "Не удалось переключить режим Paper");
      } finally {
        setBusy(false);
      }
      return;
    }

    if (selectedMode === "tinvest_live") {
      if (!brokerStatus?.allow_live_trading) {
        setError(
          "Режим LIVE заблокирован на бэкенде (TRADECURSOR_ALLOW_LIVE_TRADING=false).",
        );
        return;
      }
      if (liveConfirmPhrase.trim() !== "LIVE") {
        setError("Для перехода в LIVE введите слово LIVE для подтверждения реальных денег.");
        return;
      }
      setBusy(true);
      try {
        await onSwitchMode("tinvest_live", { confirm_phrase: "LIVE" });
        onClose();
      } catch (err) {
        setError(err instanceof Error ? err.message : "Не удалось переключить режим LIVE");
      } finally {
        setBusy(false);
      }
      return;
    }

    const trimmed = token.trim();
    if (!trimmed) {
      setError("Введите API-токен Т-Инвестиций для проверки и сохранения в DPAPI.");
      return;
    }

    setBusy(true);
    try {
      const info = await onConnect(trimmed, selectedMode);
      setResult(info);
      setToken("");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось проверить токен Т-Инвестиций");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 bg-black/70 backdrop-blur-[2px] flex items-center justify-center p-4"
      role="dialog"
      aria-modal="true"
      aria-labelledby="connect-broker-title"
      data-testid="connect-broker-modal"
      onClick={(e) => {
        if (e.target === e.currentTarget) {
          onClose();
        }
      }}
    >
      <div className="w-full max-w-[460px] rounded-lg border border-[#27272A] bg-[#111113] shadow-2xl overflow-hidden">
        {/* Header */}
        <div className="px-4 py-3 border-b border-[#27272A] flex items-center justify-between">
          <div>
            <h2 id="connect-broker-title" className="text-[14px] font-semibold text-[#FAFAFA]">
              Подключить Т-Инвестиции
            </h2>
            <p className="text-[11px] text-[#A1A1AA] mt-0.5">
              Режим брокера и безопасное хранение токена
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Закрыть окно"
            data-testid="modal-close-btn"
            className="h-7 w-7 rounded hover:bg-[#18181B] flex items-center justify-center text-[#A1A1AA] hover:text-[#FAFAFA] cursor-pointer"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        {/* Form */}
        <form onSubmit={handleSubmit} className="p-4 space-y-3.5">
          {/* Mode radio cards */}
          <div className="space-y-1.5">
            <div className="text-[11px] font-medium text-[#A1A1AA]">Режим торговли</div>
            {MODE_OPTIONS.map((opt) => {
              const active = selectedMode === opt.value;
              return (
                <button
                  key={opt.value}
                  type="button"
                  onClick={() => {
                    setSelectedMode(opt.value);
                    setError(null);
                  }}
                  data-testid={`mode-option-${opt.value}`}
                  className={`w-full text-left p-2.5 rounded border transition-colors cursor-pointer ${
                    active
                      ? opt.danger
                        ? "border-rose-500/60 bg-rose-500/15"
                        : "border-emerald-500/50 bg-emerald-500/10"
                      : opt.danger
                        ? "border-rose-500/25 bg-[#09090B] hover:border-rose-500/50"
                        : "border-[#27272A] bg-[#09090B] hover:border-[#27272A]"
                  }`}
                >
                  <div
                    className={`text-[12px] font-semibold ${
                      opt.danger ? "text-rose-200" : "text-[#FAFAFA]"
                    }`}
                  >
                    {opt.title}
                  </div>
                  <div className="text-[11px] text-[#A1A1AA] mt-0.5">{opt.desc}</div>
                </button>
              );
            })}
          </div>

          {/* 2-step confirmation for LIVE mode */}
          {selectedMode === "tinvest_live" && (
            <div
              data-testid="live-mode-confirmation"
              className="rounded border border-rose-500/45 bg-rose-500/10 p-2.5 space-y-2"
            >
              <div className="text-[11px] font-semibold text-rose-200">
                Внимание: торговля реальными деньгами
              </div>
              <div className="text-[10.5px] text-rose-100/85 leading-relaxed">
                Перед включением <code className="font-mono">tinvest_live</code> автоматически
                выполнится сверка <code className="font-mono">ReconciliationService</code>.
                Все <code className="font-mono">PAPER</code>-боты будут переведены в{" "}
                <code className="font-mono">SHADOW</code>.
              </div>
              {!brokerStatus?.allow_live_trading ? (
                <div className="text-[10.5px] text-amber-200 font-medium">
                  Заблокировано политикой бэкенда: задайте{" "}
                  <code className="font-mono">TRADECURSOR_ALLOW_LIVE_TRADING=true</code>.
                </div>
              ) : (
                <label className="block space-y-1">
                  <span className="text-[10.5px] text-rose-200">
                    Введите <strong className="font-mono">LIVE</strong> для подтверждения:
                  </span>
                  <input
                    type="text"
                    value={liveConfirmPhrase}
                    onChange={(e) => setLiveConfirmPhrase(e.target.value)}
                    placeholder="LIVE"
                    data-testid="live-confirm-phrase-input"
                    className="w-full h-8 px-2.5 rounded bg-[#09090B] border border-rose-500/45 focus:border-rose-400 focus:outline-none text-[12px] font-mono text-rose-100"
                  />
                </label>
              )}
            </div>
          )}

          {/* Token Input (only for T-Invest non-LIVE modes) */}
          {selectedMode !== "paper" && selectedMode !== "tinvest_live" && (
            <div className="space-y-1.5">
              <label htmlFor="tinvest-token-input" className="block text-[11px] font-medium text-[#A1A1AA]">
                API-токен Т-Инвестиций
              </label>
              <div className="relative flex items-center">
                <input
                  id="tinvest-token-input"
                  type={showToken ? "text" : "password"}
                  autoComplete="off"
                  spellCheck={false}
                  value={token}
                  onChange={(e) => setToken(e.target.value)}
                  placeholder="t.xxxxxxxxxxxxxxxx…"
                  data-testid="tinvest-token-input"
                  className="w-full h-9 pl-3 pr-9 rounded bg-[#09090B] border border-[#27272A] focus:border-white/[0.22] focus:outline-none text-[12px] font-mono text-[#FAFAFA] placeholder:text-[#71717A]"
                />
                <button
                  type="button"
                  onClick={() => setShowToken((v) => !v)}
                  aria-label={showToken ? "Скрыть токен" : "Показать токен"}
                  className="absolute right-2 h-6 w-6 flex items-center justify-center text-[#71717A] hover:text-[#FAFAFA] cursor-pointer"
                >
                  {showToken ? <EyeOff className="h-3.5 w-3.5" /> : <Eye className="h-3.5 w-3.5" />}
                </button>
              </div>

              <div className="rounded border border-white/[0.12] bg-white/[0.08] p-2 flex items-start gap-2 text-[11px] text-[#FAFAFA]">
                <Lock className="h-3.5 w-3.5 shrink-0 mt-0.5 text-[#FAFAFA]" />
                <span>
                  Токен сохраняется строго в{" "}
                  <strong>Windows Credential Manager / DPAPI</strong> (keyring) и никогда не записывается в{" "}
                  <code className="font-mono">.env</code>, JSON, SQLite или логи.
                </span>
              </div>
            </div>
          )}

          {/* Existing connection indicator */}
          {brokerStatus?.tinvest?.connected && brokerStatus.tinvest.token_masked && (
            <div className="text-[11px] text-[#A1A1AA] flex items-center justify-between px-2.5 py-1.5 rounded bg-[#09090B] border border-[#27272A]">
              <span>Сохранённый токен:</span>
              <span className="font-mono text-[#FAFAFA]">{brokerStatus.tinvest.token_masked}</span>
            </div>
          )}

          {/* Error */}
          {error && (
            <div
              className="rounded border border-red-500/40 bg-red-500/12 px-3 py-2 text-[12px] text-red-200"
              role="alert"
            >
              {error}
            </div>
          )}

          {/* Success */}
          {result && (
            <div
              className="rounded border border-emerald-500/40 bg-emerald-500/12 px-3 py-2 text-[12px] text-emerald-200 space-y-1"
              data-testid="broker-connect-success"
            >
              <div className="flex items-center gap-1.5 font-semibold">
                <ShieldCheck className="h-4 w-4 text-emerald-400" />
                <span>Подключение проверено и сохранено в DPAPI</span>
              </div>
              <div className="text-[11px] font-mono text-emerald-100/90">
                Режим: {result.mode} · Токен: {result.token_masked ?? "—"}
                {result.account_name ? ` · ${result.account_name}` : ""}
              </div>
              {result.message && <div className="text-[11px] opacity-90">{result.message}</div>}
            </div>
          )}

          {/* Actions */}
          <div className="pt-1 flex items-center justify-end gap-2">
            <button
              type="button"
              onClick={onClose}
              className="h-8 px-3 rounded border border-[#27272A] bg-[#18181B] hover:bg-[#222226] text-[12px] text-[#A1A1AA] hover:text-[#FAFAFA] cursor-pointer"
            >
              Закрыть
            </button>
            <button
              type="submit"
              disabled={busy}
              data-testid="broker-submit-btn"
              className="h-8 px-3.5 rounded bg-emerald-600 hover:bg-emerald-500 text-[12px] font-semibold text-white transition-colors cursor-pointer disabled:opacity-60"
            >
              {busy
                ? "Проверка…"
                : selectedMode === "paper"
                  ? "Переключиться на Paper"
                  : "Проверить и сохранить"}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
