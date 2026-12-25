import { useCallback, useEffect, useRef, useState, type JSX } from "react";
import { RefreshCw } from "lucide-react";
import { fetchProxySettings, testProxyConnection, updateProxySettings } from "../../lib/proxySettingsApi";
import type {
  ProxyScheme,
  ProxySettingsUpdate,
  ProxySettingsView,
  ProxyTestResult,
} from "../../types/proxySettings";
import { Button, Input, Select } from "../ui";

function messageOf(err: unknown): string {
  return err instanceof Error ? err.message : "Не удалось выполнить операцию";
}

function splitNoProxy(raw: string): string[] {
  return raw
    .split(/[\s,;]+/)
    .map((entry) => entry.trim())
    .filter(Boolean);
}

/**
 * «Сеть и прокси» section (Stage 22-2B).
 *
 * `username`/`password` are strictly write-only client state: they are never
 * written to `localStorage`/`sessionStorage`, are cleared immediately after a
 * successful save, and are represented afterwards only by the backend flags
 * `has_credentials` and `proxy_url_redacted`.
 */
export function ProxySettingsSection(): JSX.Element {
  const [view, setView] = useState<ProxySettingsView | null>(null);
  const [enabled, setEnabled] = useState(false);
  const [scheme, setScheme] = useState<ProxyScheme>("http");
  const [host, setHost] = useState("");
  const [port, setPort] = useState("");
  const [noProxy, setNoProxy] = useState("");
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [probing, setProbing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [probe, setProbe] = useState<ProxyTestResult | null>(null);
  const loadAbortRef = useRef<AbortController | null>(null);
  const mutateAbortRef = useRef<AbortController | null>(null);
  const probeAbortRef = useRef<AbortController | null>(null);

  const applyView = useCallback((next: ProxySettingsView) => {
    setView(next);
    setEnabled(next.enabled);
    setScheme(next.scheme === "socks5" && next.socks5_supported === false ? "http" : next.scheme);
    setHost(next.host ?? "");
    setPort(next.port > 0 ? String(next.port) : "");
    setNoProxy((next.no_proxy ?? []).join("\n"));
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    loadAbortRef.current = controller;
    setLoading(true);
    fetchProxySettings(controller.signal)
      .then((next) => {
        if (controller.signal.aborted) return;
        applyView(next);
        setError(null);
      })
      .catch((err: unknown) => {
        if (!controller.signal.aborted) {
          setError(messageOf(err));
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) {
          setLoading(false);
        }
      });
    return () => {
      controller.abort();
    };
  }, [applyView]);

  useEffect(() => {
    return () => {
      loadAbortRef.current?.abort();
      mutateAbortRef.current?.abort();
      probeAbortRef.current?.abort();
    };
  }, []);

  const handleSave = async () => {
    setError(null);
    setNotice(null);
    mutateAbortRef.current?.abort();
    const controller = new AbortController();
    mutateAbortRef.current = controller;
    setBusy(true);
    try {
      const parsedPort = Number.parseInt(port.trim() || "0", 10);
      const payload: ProxySettingsUpdate = {
        enabled,
        scheme,
        host: host.trim(),
        port: Number.isFinite(parsedPort) ? parsedPort : 0,
        no_proxy: splitNoProxy(noProxy),
        clear_credentials: false,
      };
      // Write-only credentials: only sent when the operator typed new values.
      if (username.trim()) {
        payload.username = username;
      }
      if (password) {
        payload.password = password;
      }
      const next = await updateProxySettings(payload, controller.signal);
      if (controller.signal.aborted) return;
      applyView(next);
      setUsername("");
      setPassword("");
      setNotice("Настройки прокси сохранены.");
    } catch (err) {
      if (!controller.signal.aborted) {
        setError(messageOf(err));
      }
    } finally {
      if (!controller.signal.aborted) {
        setBusy(false);
      }
    }
  };

  const handleClearCredentials = async () => {
    setError(null);
    setNotice(null);
    mutateAbortRef.current?.abort();
    const controller = new AbortController();
    mutateAbortRef.current = controller;
    setBusy(true);
    try {
      const parsedPort = Number.parseInt(port.trim() || "0", 10);
      const next = await updateProxySettings(
        {
          enabled,
          scheme,
          host: host.trim(),
          port: Number.isFinite(parsedPort) ? parsedPort : 0,
          no_proxy: splitNoProxy(noProxy),
          clear_credentials: true,
        },
        controller.signal,
      );
      if (controller.signal.aborted) return;
      applyView(next);
      setUsername("");
      setPassword("");
      setNotice("Учётные данные прокси удалены из хранилища.");
    } catch (err) {
      if (!controller.signal.aborted) {
        setError(messageOf(err));
      }
    } finally {
      if (!controller.signal.aborted) {
        setBusy(false);
      }
    }
  };

  const handleProbe = async () => {
    setError(null);
    setNotice(null);
    setProbe(null);
    probeAbortRef.current?.abort();
    const controller = new AbortController();
    probeAbortRef.current = controller;
    setProbing(true);
    try {
      const result = await testProxyConnection(controller.signal);
      if (!controller.signal.aborted) {
        setProbe(result);
      }
    } catch (err) {
      if (!controller.signal.aborted) {
        setError(messageOf(err));
      }
    } finally {
      if (!controller.signal.aborted) {
        setProbing(false);
      }
    }
  };

  const socks5Supported = view?.socks5_supported !== false;

  if (loading && !view) {
    return (
      <div data-testid="proxy-settings-section" className="text-[12px] text-[#71717A]">
        Загрузка настроек прокси…
      </div>
    );
  }

  return (
    <div data-testid="proxy-settings-section" className="space-y-4 text-[11.5px] text-[#FAFAFA]">
      <p className="text-[11.5px] text-[#A1A1AA]">
        Исходящий прокси для MOEX ISS, T-Invest и News Radar. Логин и пароль хранятся только в
        Windows DPAPI (keyring) и никогда не возвращаются из backend.
      </p>

      {error && (
        <div
          data-testid="proxy-error"
          className="px-3 py-2 rounded-md bg-[#EF4444]/10 text-[#FCA5A5]"
        >
          {error}
        </div>
      )}
      {notice && (
        <div
          data-testid="proxy-notice"
          className="px-3 py-2 rounded-md bg-emerald-500/10 text-emerald-300"
        >
          {notice}
        </div>
      )}

      <div
        data-testid="proxy-status-masked"
        className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-[#A1A1AA]"
      >
        <label className="flex items-center gap-2 cursor-pointer select-none">
          <input
            type="checkbox"
            checked={enabled}
            onChange={(event) => setEnabled(event.target.checked)}
            data-testid="proxy-enabled-toggle"
            className="accent-[#3B82F6] h-3.5 w-3.5 rounded"
          />
          <span className="text-[#FAFAFA]">Использовать прокси</span>
        </label>
        <span className="text-[#71717A]">·</span>
        <span>
          Учётные данные:{" "}
          <span className="text-[#FAFAFA]">
            {view?.has_credentials ? "сохранены в DPAPI" : "не заданы"}
          </span>
        </span>
        <span className="text-[#71717A]">·</span>
        <span>
          Адрес:{" "}
          <span data-testid="proxy-redacted-url" className="font-mono text-[#FAFAFA]">
            {view?.proxy_url_redacted ?? "—"}
          </span>
        </span>
      </div>

      <div className="grid grid-cols-2 md:grid-cols-4 gap-2">
        <div className="space-y-1">
          <span className="block text-[10.5px] uppercase tracking-wider text-[#71717A]">Схема</span>
          <Select
            uiSize="sm"
            value={scheme}
            onChange={(event) => {
              const next = event.target.value;
              setScheme(next === "https" || next === "socks5" ? next : "http");
            }}
            data-testid="proxy-scheme-select"
            aria-label="Схема прокси"
            className="w-full"
          >
            <option value="http" className="bg-[#18181B] text-[#FAFAFA]">
              HTTP
            </option>
            <option value="https" className="bg-[#18181B] text-[#FAFAFA]">
              HTTPS
            </option>
            <option value="socks5" disabled={!socks5Supported} className="bg-[#18181B] text-[#FAFAFA]">
              SOCKS5
            </option>
          </Select>
        </div>
        <div className="space-y-1 md:col-span-2">
          <span className="block text-[10.5px] uppercase tracking-wider text-[#71717A]">Хост</span>
          <Input
            uiSize="sm"
            value={host}
            onChange={(event) => setHost(event.target.value)}
            placeholder="proxy.example.com"
            data-testid="proxy-host-input"
            aria-label="Хост прокси"
            className="w-full font-mono"
          />
        </div>
        <div className="space-y-1">
          <span className="block text-[10.5px] uppercase tracking-wider text-[#71717A]">Порт</span>
          <Input
            uiSize="sm"
            inputMode="numeric"
            value={port}
            onChange={(event) => setPort(event.target.value)}
            placeholder="8080"
            data-testid="proxy-port-input"
            aria-label="Порт прокси"
            className="w-full font-num tabular-nums"
          />
        </div>
      </div>

      {!socks5Supported && (
        <div data-testid="proxy-socks5-hint" className="text-[10.5px] text-amber-400">
          SOCKS5 недоступно: не установлен пакет socksio. Используйте HTTP или HTTPS.
        </div>
      )}

      <div className="grid grid-cols-1 md:grid-cols-2 gap-2">
        <div className="space-y-1">
          <span className="block text-[10.5px] uppercase tracking-wider text-[#71717A]">
            Логин (только запись)
          </span>
          <Input
            uiSize="sm"
            value={username}
            onChange={(event) => setUsername(event.target.value)}
            placeholder="Не отображается backend"
            data-testid="proxy-username-input"
            aria-label="Логин прокси"
            autoComplete="off"
            spellCheck={false}
            className="w-full"
          />
        </div>
        <div className="space-y-1">
          <span className="block text-[10.5px] uppercase tracking-wider text-[#71717A]">
            Пароль (только запись)
          </span>
          <Input
            uiSize="sm"
            type="password"
            value={password}
            onChange={(event) => setPassword(event.target.value)}
            placeholder="Не отображается backend"
            data-testid="proxy-password-input"
            aria-label="Пароль прокси"
            autoComplete="new-password"
            className="w-full"
          />
        </div>
      </div>

      <div className="space-y-1">
        <span className="block text-[10.5px] uppercase tracking-wider text-[#71717A]">
          Обход прокси (no_proxy) — по одному в строке или через запятую
        </span>
        <textarea
          value={noProxy}
          onChange={(event) => setNoProxy(event.target.value)}
          rows={3}
          placeholder={"*.moex.com\n127.0.0.1"}
          data-testid="proxy-no-proxy-input"
          aria-label="Список исключений no_proxy"
          spellCheck={false}
          className="w-full rounded-md bg-[#18181B] border border-white/[0.08] px-2.5 py-1.5 text-[11.5px] font-mono text-[#FAFAFA] placeholder:text-[#71717A] focus:outline-none focus:border-white/[0.22]"
        />
        <div className="text-[10.5px] text-[#71717A]">
          127.0.0.1, localhost и ::1 всегда обходятся и никогда не идут через прокси.
        </div>
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <Button
          variant="secondary"
          size="sm"
          onClick={() => void handleSave()}
          disabled={busy}
          data-testid="proxy-save-btn"
        >
          Сохранить прокси
        </Button>
        <Button
          variant="ghost"
          size="sm"
          onClick={() => void handleClearCredentials()}
          disabled={busy}
          data-testid="proxy-clear-credentials-btn"
        >
          Очистить учётные данные
        </Button>
        <Button
          variant="ghost"
          size="sm"
          onClick={() => void handleProbe()}
          disabled={probing}
          data-testid="proxy-probe-btn"
        >
          <RefreshCw className={`h-3.5 w-3.5 ${probing ? "animate-spin" : ""}`} strokeWidth={1.5} />
          <span>{probing ? "Проверка…" : "Проверить прокси"}</span>
        </Button>
      </div>

      {probe && (
        <div
          data-testid="proxy-probe-result"
          className={`text-[11px] font-num tabular-nums ${
            probe.ok ? "text-emerald-400" : "text-amber-400"
          }`}
        >
          {probe.ok
            ? `Прокси доступен · ${probe.latency_ms ?? "—"} мс${
                probe.via_proxy ? " · через прокси" : " · напрямую"
              }${probe.proxy_redacted_url ? ` · ${probe.proxy_redacted_url}` : ""}`
            : `Ошибка проверки: ${probe.detail}${probe.error_code ? ` (${probe.error_code})` : ""}${
                probe.latency_ms !== null ? ` · ${probe.latency_ms} мс` : ""
              }`}
        </div>
      )}
    </div>
  );
}
