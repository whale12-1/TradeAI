import { useEffect, useState } from "react";
import { Check, Copy, Loader2, ShieldCheck, Terminal } from "lucide-react";
import { fetchMcpInfo } from "../../lib/quantMcpApi";
import type { McpServerInfo } from "../../types/quantMcp";

type ConnectionTab = "http" | "stdio";

export function McpServerSection() {
  const [info, setInfo] = useState<McpServerInfo | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [tab, setTab] = useState<ConnectionTab>("http");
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

  const placeholder = info?.token_placeholder ?? "<TRADECURSOR_SESSION_TOKEN>";

  const httpSnippet = JSON.stringify(
    {
      mcpServers: {
        tradecursor: {
          url: endpointUrl,
          headers: {
            "X-Session-Token": placeholder,
            "MCP-Protocol-Version": info?.protocol_version ?? "2026-07-28",
          },
        },
      },
    },
    null,
    2,
  );

  const stdioSnippet = JSON.stringify(
    {
      mcpServers: {
        "tradecursor-stdio": {
          command: "uv",
          args: ["--directory", "<PATH_TO_BACKEND>", "run", "python", "-m", "src.mcp.stdio_bridge"],
          env: {
            TRADECURSOR_SESSION_TOKEN: placeholder,
            TRADECURSOR_PORT: "8765",
          },
        },
      },
    },
    null,
    2,
  );

  const activeSnippet = tab === "http" ? httpSnippet : stdioSnippet;

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(activeSnippet);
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

  const versionsLabel = info.protocol_versions?.join(" / ") ?? info.protocol_version;
  const promptsCount = info.prompts_count ?? 0;
  const templatesCount = info.resource_templates_count ?? info.resource_templates?.length ?? 0;

  return (
    <div data-testid="mcp-server-section" className="space-y-4">
      <div className="rounded-xl bg-[var(--bg-elevated)] border border-[var(--border-subtle)] p-4 space-y-2.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 className="text-[13px] font-semibold text-[var(--text-primary)]">
              Локальный MCP-сервер (Read-Only · Dual-Era)
            </h3>
            <p className="text-[11px] text-[var(--text-muted)]">
              Streamable HTTP &amp; stdio Bridge · Loopback + Origin Guard (DNS Rebinding Protection)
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

        <div className="flex flex-wrap items-center justify-between gap-2 rounded-md bg-[var(--bg-canvas)] px-3 py-2 font-mono text-[11px] text-[var(--text-primary)]">
          <span data-testid="mcp-endpoint-url">{endpointUrl}</span>
          <span data-testid="mcp-protocol-versions" className="text-[10px] text-[var(--text-muted)]">
            MCP {versionsLabel}
          </span>
        </div>

        <div className="flex flex-wrap gap-2 text-[10px] text-[var(--text-secondary)]">
          <span
            data-testid="mcp-tools-count-badge"
            className="px-2 py-0.5 rounded bg-white/[0.05] font-num tabular-nums"
          >
            Инструменты: {info.tools.length} RO
          </span>
          <span
            data-testid="mcp-prompts-count-badge"
            className="px-2 py-0.5 rounded bg-white/[0.05] font-num tabular-nums"
          >
            Промпты (/skills): {promptsCount}
          </span>
          <span
            data-testid="mcp-templates-count-badge"
            className="px-2 py-0.5 rounded bg-white/[0.05] font-num tabular-nums"
          >
            Шаблоны ресурсов: {templatesCount}
          </span>
        </div>
      </div>

      <div className="space-y-2">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="inline-flex items-center gap-1 rounded-md bg-[var(--bg-elevated)] border border-[var(--border-subtle)] p-0.5">
            <button
              type="button"
              data-testid="mcp-mode-http"
              aria-pressed={tab === "http"}
              onClick={() => {
                setTab("http");
                setCopied(false);
              }}
              className={`h-6 px-2.5 rounded text-[10.5px] cursor-pointer transition-colors ${
                tab === "http"
                  ? "bg-white/[0.1] text-[var(--text-primary)] font-medium"
                  : "text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
              }`}
            >
              Streamable HTTP (2026-07-28)
            </button>
            <button
              type="button"
              data-testid="mcp-mode-stdio"
              aria-pressed={tab === "stdio"}
              onClick={() => {
                setTab("stdio");
                setCopied(false);
              }}
              className={`h-6 px-2.5 rounded text-[10.5px] inline-flex items-center gap-1 cursor-pointer transition-colors ${
                tab === "stdio"
                  ? "bg-white/[0.1] text-[var(--text-primary)] font-medium"
                  : "text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
              }`}
            >
              <Terminal className="h-3 w-3" strokeWidth={1.5} />
              <span>stdio Bridge</span>
            </button>
          </div>
          <button
            type="button"
            data-testid="mcp-copy-snippet-btn"
            onClick={() => void handleCopy()}
            className="h-7 px-2.5 rounded-md bg-white/[0.06] hover:bg-white/[0.1] text-[10.5px] text-[var(--text-primary)] inline-flex items-center gap-1 cursor-pointer"
          >
            {copied ? (
              <Check className="h-3 w-3" strokeWidth={1.5} />
            ) : (
              <Copy className="h-3 w-3" strokeWidth={1.5} />
            )}
            <span>{copied ? "Скопировано" : "Копировать"}</span>
          </button>
        </div>

        <pre
          data-testid={tab === "http" ? "mcp-config-snippet" : "mcp-stdio-snippet"}
          className="rounded-lg bg-[var(--bg-canvas)] border border-[var(--border-subtle)] p-3 font-mono text-[10.5px] text-[var(--text-primary)] overflow-x-auto"
        >
          {activeSnippet}
        </pre>
        <p className="text-[10px] text-[var(--text-muted)]">
          Замените <code className="font-mono">{placeholder}</code>
          {tab === "stdio" ? (
            <>
              {" "}
              и <code className="font-mono">&lt;PATH_TO_BACKEND&gt;</code>
            </>
          ) : null}{" "}
          на ваши локальные значения. Секреты и DPAPI-ключи никогда не возвращаются через API.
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
                <th className="px-2.5 py-1.5 text-left border-b border-[var(--border-subtle)]">
                  Инструмент
                </th>
                <th className="px-2.5 py-1.5 text-left border-b border-[var(--border-subtle)]">
                  Описание
                </th>
                <th className="px-2.5 py-1.5 text-center border-b border-[var(--border-subtle)]">
                  Режим
                </th>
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
