import { useEffect, useRef, useState, type JSX } from "react";
import { Download } from "lucide-react";
import { downloadDiagnosticsBundle } from "../../lib/diagnosticsApi";
import { Button } from "../ui";

/**
 * «Диагностика» section (Stage 22-2B): downloads the sanitized diagnostics ZIP
 * (`GET /api/v1/diagnostics/bundle.zip`) with the session token header.
 */
export function DiagnosticsSection(): JSX.Element {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [filename, setFilename] = useState<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    return () => abortRef.current?.abort();
  }, []);

  const handleDownload = async () => {
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    setBusy(true);
    setError(null);
    setFilename(null);
    try {
      const name = await downloadDiagnosticsBundle(controller.signal);
      if (!controller.signal.aborted) {
        setFilename(name);
      }
    } catch (err) {
      if (!controller.signal.aborted) {
        setError(
          err instanceof Error ? err.message : "Не удалось собрать диагностический архив",
        );
      }
    } finally {
      if (!controller.signal.aborted) {
        setBusy(false);
      }
    }
  };

  return (
    <div data-testid="diagnostics-section" className="space-y-3 text-[11.5px] text-[#FAFAFA]">
      <p className="text-[11.5px] text-[#A1A1AA]">
        Санитизированный архив для поддержки:{" "}
        <span className="font-mono text-[#FAFAFA]">manifest.json</span>,{" "}
        <span className="font-mono text-[#FAFAFA]">config_sanitized.json</span> и{" "}
        <span className="font-mono text-[#FAFAFA]">logs_tail.txt</span> (не более 5 МиБ). Токены,
        пароли прокси, счета, балансы и история сделок в архив не включаются.
      </p>

      <div className="flex flex-wrap items-center gap-2">
        <Button
          variant="secondary"
          size="sm"
          onClick={() => void handleDownload()}
          disabled={busy}
          data-testid="diagnostics-download-btn"
        >
          <Download className="h-3.5 w-3.5" strokeWidth={1.5} />
          <span>{busy ? "Сборка архива…" : "Собрать диагностический архив (.zip)"}</span>
        </Button>
      </div>

      {filename && (
        <div data-testid="diagnostics-status" className="text-[11px] text-emerald-400">
          Архив сохранён: {filename}
        </div>
      )}
      {error && (
        <div data-testid="diagnostics-error" className="text-[11px] text-[#FCA5A5]">
          {error}
        </div>
      )}
    </div>
  );
}
