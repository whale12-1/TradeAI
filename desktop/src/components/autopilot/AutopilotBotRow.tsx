import { Pause, Play, ShieldCheck, Trash2 } from "lucide-react";
import { formatPrice } from "../../lib/format";
import type { AutopilotBot, BrokerMode } from "../../types/api";
import { Badge, Button } from "../ui";

export interface AutopilotBotRowProps {
  bot: AutopilotBot;
  brokerMode: BrokerMode;
  busy: boolean;
  isLiveBlocked: boolean;
  onPromoteSandbox: (bot: AutopilotBot) => void;
  onToggleBotMode: (bot: AutopilotBot) => void;
  onDeleteBot: (botId: string) => void;
}

export function AutopilotBotRow({
  bot,
  brokerMode,
  busy,
  isLiveBlocked,
  onPromoteSandbox,
  onToggleBotMode,
  onDeleteBot,
}: AutopilotBotRowProps) {
  const isActive = bot.mode === "SHADOW" || bot.mode === "PAPER";
  const isAuto = bot.mode === "PAPER";
  const pnlNum = Number(bot.daily_pnl_rub || 0);
  const rawLayers = bot.active_layers ?? [];
  const hasE2cBadge = rawLayers.some((l) => l.startsWith("E2C"));
  const layers =
    !hasE2cBadge &&
    bot.min_atr_to_cost_ratio != null &&
    Number(bot.min_atr_to_cost_ratio) > 0
      ? [...rawLayers, `E2C ≥ ${formatPrice(bot.min_atr_to_cost_ratio)}`]
      : rawLayers;

  return (
    <tr
      data-testid={`autopilot-bot-row-${bot.bot_id}`}
      className="hover:bg-[var(--bg-hover)]/50 transition-colors"
    >
      <td className="py-2 px-3">
        <div className="font-medium text-[var(--text-primary)] whitespace-nowrap">
          {bot.name_ru}
        </div>
        <div className="text-[10px] text-[var(--text-muted)] font-mono whitespace-nowrap">
          {bot.strategy_id} · {bot.execution_mode}
        </div>
        {bot.last_error && (
          <div className="text-[10px] text-[#FCA5A5] truncate max-w-[260px]">
            {bot.last_error}
          </div>
        )}
      </td>
      <td className="py-2 px-2 font-mono text-[var(--text-secondary)] whitespace-nowrap">
        {bot.timeframe}
      </td>
      <td className="py-2 px-2 text-[var(--text-secondary)] max-w-[200px]">
        <div className="truncate">{bot.tickers.join(", ")}</div>
        {bot.active_contracts && Object.keys(bot.active_contracts).length > 0 && (
          <div
            data-testid={`bot-active-contracts-${bot.bot_id}`}
            className="text-[10px] text-[var(--text-muted)] font-mono truncate"
            title={Object.entries(bot.active_contracts)
              .map(([sym, con]) => `${sym} → ${con}`)
              .join(", ")}
          >
            {Object.entries(bot.active_contracts)
              .map(([, con]) => con)
              .join(" · ")}
          </div>
        )}
      </td>
      <td className="py-2 px-2 whitespace-nowrap">
        {layers.length > 0 ? (
          <div className="flex flex-wrap gap-1" data-testid={`bot-layers-${bot.bot_id}`}>
            {layers.map((lbl) => (
              <Badge key={lbl} variant="neutral">
                {lbl}
              </Badge>
            ))}
          </div>
        ) : (
          <span className="text-[var(--text-muted)]">—</span>
        )}
      </td>
      <td className="py-2 px-2 whitespace-nowrap">
        <Badge variant={isAuto ? "positive" : isActive ? "accent" : "neutral"}>
          {isAuto
            ? brokerMode === "tinvest_sandbox"
              ? "SANDBOX AUTO"
              : "PAPER AUTO"
            : bot.mode}
        </Badge>
      </td>
      <td className="py-2 px-2 whitespace-nowrap">
        {bot.broker_stop_order_id || bot.server_stop_active ? (
          <span
            className="inline-flex items-center gap-1 text-[10.5px] text-[#22C55E]"
            data-testid={`bot-stop-status-${bot.bot_id}`}
          >
            <ShieldCheck className="h-3 w-3" strokeWidth={1.5} />
            {bot.open_position?.stop_loss
              ? `Активен ${formatPrice(String(bot.open_position.stop_loss))}`
              : "BROKER_SERVER"}
          </span>
        ) : (
          <span className="text-[var(--text-muted)]">—</span>
        )}
      </td>
      <td
        className="py-2 px-2 text-right font-num text-[var(--text-secondary)] whitespace-nowrap"
        data-testid={`bot-weight-${bot.bot_id}`}
        title={
          bot.risk_parity_multiplier
            ? `Множитель риска: ${formatPrice(bot.risk_parity_multiplier)}×`
            : undefined
        }
      >
        {bot.allocation_weight_pct != null ? `${formatPrice(bot.allocation_weight_pct)}%` : "—"}
      </td>
      <td
        className="py-2 px-2 text-right font-num text-[var(--text-secondary)] whitespace-nowrap"
        data-testid={`bot-telemetry-${bot.bot_id}`}
      >
        {bot.fill_rate_pct != null ? `${bot.fill_rate_pct}%` : "—"}
        {" / "}
        {bot.avg_slippage_bps != null ? `${bot.avg_slippage_bps} б.п.` : "—"}
      </td>
      <td
        className={`py-2 px-2 text-right font-num whitespace-nowrap ${
          pnlNum > 0
            ? "text-[#22C55E]"
            : pnlNum < 0
              ? "text-[#EF4444]"
              : "text-[var(--text-secondary)]"
        }`}
      >
        {formatPrice(bot.daily_pnl_rub)} ₽
      </td>
      <td className="py-2 px-3 whitespace-nowrap">
        <div className="flex items-center justify-end gap-1">
          <Button
            variant="ghost"
            size="sm"
            disabled={busy || isLiveBlocked}
            onClick={() => onPromoteSandbox(bot)}
            title={
              isLiveBlocked
                ? "Заблокировано в tinvest_live"
                : isAuto
                  ? "Перевести в SHADOW"
                  : "Активировать авто-исполнение"
            }
          >
            {isAuto ? "SHADOW" : "AUTO"}
          </Button>
          <Button
            variant="ghost"
            size="sm"
            disabled={busy}
            onClick={() => onToggleBotMode(bot)}
            title={isActive ? "Пауза бота" : "Активировать бота"}
          >
            {isActive ? (
              <Pause className="h-3.5 w-3.5 text-[#F59E0B]" strokeWidth={1.5} />
            ) : (
              <Play className="h-3.5 w-3.5 text-[#22C55E]" strokeWidth={1.5} />
            )}
          </Button>
          <Button
            variant="ghost"
            size="sm"
            disabled={busy}
            onClick={() => onDeleteBot(bot.bot_id)}
            title="Удалить бота"
          >
            <Trash2
              className="h-3.5 w-3.5 text-[var(--text-muted)] hover:text-[#EF4444]"
              strokeWidth={1.5}
            />
          </Button>
        </div>
      </td>
    </tr>
  );
}
