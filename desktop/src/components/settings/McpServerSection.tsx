import { useEffect, useState } from "react";
import { Check, Copy, Loader2, ShieldCheck } from "lucide-react";
import { fetchMcpInfo } from "../../lib/quantMcpApi";
import type { McpServerInfo } from "../../types/quantMcp";

export function McpServerSection() {
  const [info, setInfo] = useState<McpServerInfo | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    void fetchMcpInfo(controller.signal)
      .then((data) => {
        if (!controller.signal.aborted) setInfo(data);
      })
      .catch((err) => {
        if (!controller.signal.aborted) {
          setError(err instanceof Error ? err.message : "Не удалось получить статус MCP");
        }
      });
    return () => controller.abort();
  }, []);

  const endpointUrl =
    typeof window !== "undefined"
      ? `http://127.0.0.1:8765${info?.endpoint_path ?? "/api/v1/mcp"}`
      : "http://127.0.0.1:8765/api/v1/mcp";

  const snippet = JSON.stringify(
    {
      mcpServers: {
        tradecursor: {
          url: endpointUrl,
          headers: {
            "X-Session-Token": info?.token_placeholder ?? "<TRADECURSOR_SESSION_TOKEN>",
          },
        },
      },
    },
    null,
    2,
  );

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(snippet);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1800);
    } catch {
      setCopied(false);
    }
  };

  if (error) {
    return (
      <div className="rounded-lg bg-[var(--color-down-tint)] text-[var(--color-down)] p-3 text-[11.5px]">
        {error}
      </div>
    );
  }

  if (!info) {
    return (
      <div className="flex items-center gap-2 text-[11.5px] text-[var(--text-muted)] py-4">
        <Loader2 className="h-3.5 w-3.5 animate-spin" strokeWidth={1.5} />
        <span>Загрузка конфигурации MCP-сервера…</span>
      </div>
    );
  }

  return (
    <div data-testid="mcp-server-section" className="space-y-4">
      <div className="rounded-xl bg-[var(--bg-elevated)] border border-[var(--border-subtle)] p-4 space-y-2">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 className="text-[13px] font-semibold text-[var(--text-primary)]">
              Локальный MCP-сервер (Read-Only)
            </h3>
            <p className="text-[11px] text-[var(--text-muted)]">
              JSON-RPC 2.0 Streamable HTTP · Loopback only (127.0.0.1 / ::1)
            </p>
          </div>
          <span
            data-testid="mcp-readonly-badge"
            className="px-2 py-0.5 rounded-full bg-[var(--color-up-tint)] text-[var(--color-up)] text-[10.5px] font-medium inline-flex items-center gap-1"
          >
            <ShieldCheck className="h-3 w-3" strokeWidth={1.5} />
            Read-Only · AI-to-Money Wall
          </span>
        </div>

        <div className="flex items-center justify-between gap-2 rounded-md bg-[var(--bg-canvas)] px-3 py-2 font-mono text-[11px] text-[var(--text-primary)]">
          <span data-testid="mcp-endpoint-url">{endpointUrl}</span>
          <span className="text-[10px] text-[var(--text-muted)]">
            MCP {info.protocol_version}
          </span>
        </div>
      </div>

      <div className="space-y-1.5">
        <div className="flex items-center justify-between">
          <span className="text-[11.5px] font-medium text-[var(--text-primary)]">
            Конфигурация для внешнего AI-клиента
          </span>
          <button
            type="button"
            onClick={() => void handleCopy()}
            className="h-7 px-2.5 rounded-md bg-white/[0.06] hover:bg-white/[0.1] text-[10.5px] text-[var(--text-primary)] inline-flex items-center gap-1 cursor-pointer"
          >
            {copied ? <Check className="h-3 w-3" strokeWidth={1.5} /> : <Copy className="h-3 w-3" strokeWidth={1.5} />}
            <span>{copied ? "Скопировано" : "Копировать"}</span>
          </button>
        </div>
        <pre
          data-testid="mcp-config-snippet"
          className="rounded-lg bg-[var(--bg-canvas)] border border-[var(--border-subtle)] p-3 font-mono text-[10.5px] text-[var(--text-primary)] overflow-x-auto"
        >
          {snippet}
        </pre>
        <p className="text-[10px] text-[var(--text-muted)]">
          Замените <code className="font-mono">{info.token_placeholder}</code> на ваш локальный
          токен сессии. Секреты и DPAPI-ключи никогда не возвращаются через API.
        </p>
      </div>

      <div className="space-y-1.5">
        <div className="text-[11.5px] font-medium text-[var(--text-primary)]">
          Доступные инструменты ({info.tools.length} read-only)
        </div>
        <div className="overflow-x-auto rounded-lg border border-[var(--border-subtle)]">
          <table className="w-full text-[10.5px] border-collapse">
            <thead className="bg-[var(--bg-elevated)] text-[var(--text-muted)]">
              <tr>
                <th className="px-2.5 py-1.5 text-left border-b border-[var(--border-subtle)]">Инструмент</th>
                <th className="px-2.5 py-1.5 text-left border-b border-[var(--border-subtle)]">Описание</th>
                <th className="px-2.5 py-1.5 text-center border-b border-[var(--border-subtle)]">Режим</th>
              </tr>
            </thead>
            <tbody>
              {info.tools.map((tool) => (
                <tr
                  key={tool.name}
                  data-testid={`mcp-tool-${tool.name}`}
                  className="border-b border-[var(--border-subtle)] last:border-b-0"
                >
                  <td className="px-2.5 py-1.5 font-mono text-[var(--text-primary)] whitespace-nowrap">
                    {tool.name}
                  </td>
                  <td className="px-2.5 py-1.5 text-[var(--text-secondary)]">
                    {tool.description}
                  </td>
                  <td className="px-2.5 py-1.5 text-center whitespace-nowrap">
                    <span className="px-1.5 py-0.5 rounded bg-[var(--color-up-tint)] text-[var(--color-up)] text-[9.5px]">
                      RO
                    </span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}
