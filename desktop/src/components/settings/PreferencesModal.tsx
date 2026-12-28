import { useEffect, useRef, useState, type ChangeEvent, type KeyboardEvent } from "react";
import { Download, Upload, X } from "lucide-react";
import { ApiError } from "../../lib/api";
import { exportConfig, fetchNotificationSettings, importConfig, resetHotkeys, testNotificationChannels, updateHotkeys, updateNotificationSettings } from "../../lib/notificationApi";
import { formatEventCombo, formatHotkeyLabel, HOTKEY_LABELS_RU, type HotkeyActionId, type HotkeyBindings } from "../../lib/hotkeys";
import { applyUiDensity, readUiDensity, type UiDensity } from "../../lib/density";
import type { ConfigBundleV1, ConfigImportResult, DeliveryResult, NotificationCategory, NotificationSettingsUpdate, NotificationSettingsView } from "../../types/notifications";

const ACTIONS = Object.keys(HOTKEY_LABELS_RU) as HotkeyActionId[];
const CATEGORIES: NotificationCategory[] = ["EXECUTION", "STOPS", "MARGIN", "DRIFT_GUARD", "MARKET_ALERT", "SYSTEM"];
const MAX_FILE = 1024 * 1024;
const CONFIG_SECTION_LABELS: Record<string, string> = {
  modules: "Модули",
  workspaces: "Рабочие столы",
  indicator_presets: "Пресеты индикаторов",
  hotkeys: "Горячие клавиши",
  notifications: "Уведомления",
  screener_filter_presets: "Пресеты фильтров скринера",
  screener_format_rules: "Правила подсветки скринера",
  ai_widgets: "AI-виджеты",
  ai_playbooks: "AI-плейбуки (/skills)",
  trader_rules: "Правила трейдера (.traderules)",
};
type Tab = "notifications" | "hotkeys" | "config";

function readTextFile(file: File): Promise<string> {
  if (typeof file.text === "function") return file.text();
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result ?? ""));
    reader.onerror = () => reject(reader.error ?? new Error("Не удалось прочитать файл."));
    reader.readAsText(file, "utf-8");
  });
}

export function PreferencesModal({ initialTab, hotkeys, onHotkeysChanged, onSettingsChanged, onRefreshImported, onClose }: { initialTab: Tab; hotkeys: HotkeyBindings; onHotkeysChanged: (value: HotkeyBindings) => void; onSettingsChanged: (value: NotificationSettingsView) => void; onRefreshImported: () => Promise<void>; onClose: () => void }) {
  const [tab, setTab] = useState(initialTab);
  const [density, setDensity] = useState<UiDensity>(() => readUiDensity());
  const [settings, setSettings] = useState<NotificationSettingsView | null>(null);
  const [draftHotkeys, setDraftHotkeys] = useState(hotkeys);
  const [capturing, setCapturing] = useState<HotkeyActionId | null>(null);
  const [telegramToken, setTelegramToken] = useState("");
  const [webhookUrl, setWebhookUrl] = useState("");
  const [webhookSecret, setWebhookSecret] = useState("");
  const [delivery, setDelivery] = useState<DeliveryResult[]>([]);
  const [bundle, setBundle] = useState<ConfigBundleV1 | null>(null);
  const [mode, setMode] = useState<"merge" | "replace">("merge");
  const [preview, setPreview] = useState<ConfigImportResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);

  useEffect(() => { const c = new AbortController(); abortRef.current = c; void fetchNotificationSettings(c.signal).then(setSettings).catch(() => undefined); return () => c.abort(); }, []);
  useEffect(() => {
    const onKeyDown = (event: globalThis.KeyboardEvent) => {
      if (event.key === "Escape" && capturing === null) {
        event.stopPropagation();
        onClose();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [capturing, onClose]);
  const message = (err: unknown) => err instanceof ApiError ? err.message : err instanceof Error ? err.message : "Неизвестная ошибка";
  const saveSettings = async (clear: Partial<NotificationSettingsUpdate> = {}) => {
    if (!settings) return;
    setError(null);
    try {
      const saved = await updateNotificationSettings({ enabled: settings.enabled, telegram_enabled: settings.telegram_enabled, telegram_chat_id: settings.telegram_chat_id, webhook_enabled: settings.webhook_enabled, categories_enabled: settings.categories_enabled, min_severity: settings.min_severity, sound_enabled: settings.sound_enabled, desktop_toast_enabled: settings.desktop_toast_enabled, quiet_mode: settings.quiet_mode, ...(telegramToken ? { telegram_token: telegramToken } : {}), ...(webhookUrl ? { webhook_url: webhookUrl } : {}), ...(webhookSecret ? { webhook_secret: webhookSecret } : {}), ...clear });
      setTelegramToken(""); setWebhookUrl(""); setWebhookSecret(""); setSettings(saved); onSettingsChanged(saved);
    } catch (err) { setError(message(err)); }
  };
  const capture = (action: HotkeyActionId, event: KeyboardEvent<HTMLButtonElement>) => { event.preventDefault(); event.stopPropagation(); if (event.key === "Escape") return setCapturing(null); const combo = formatEventCombo(event.nativeEvent); if (combo) { setDraftHotkeys((prev) => ({ ...prev, [action]: combo })); setCapturing(null); } };
  const saveHotkeys = async () => { try { const result = await updateHotkeys(draftHotkeys); setDraftHotkeys(result.bindings); onHotkeysChanged(result.bindings); setError(null); } catch (err) { setError(message(err)); } };
  const reset = async () => { const result = await resetHotkeys(); setDraftHotkeys(result.bindings); onHotkeysChanged(result.bindings); };
  const download = async () => { const data = await exportConfig(); const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" }); const link = document.createElement("a"); link.href = URL.createObjectURL(blob); link.download = `tradecursor-config-${new Date().toISOString().slice(0, 10)}.json`; link.click(); URL.revokeObjectURL(link.href); };
  const pick = async (event: ChangeEvent<HTMLInputElement>) => { const file = event.target.files?.[0]; setPreview(null); if (!file) return; if (file.size > MAX_FILE) { setError("Файл превышает лимит 1 МиБ."); return; } try { const parsed = JSON.parse(await readTextFile(file)) as ConfigBundleV1; setBundle(parsed); setPreview(await importConfig(parsed, mode, true)); setError(null); } catch (err) { setError(message(err)); } finally { event.target.value = ""; } };
  const apply = async () => { if (!bundle) return; try { await importConfig(bundle, mode, false); await onRefreshImported(); setError(null); } catch (err) { setError(message(err)); } };

  return <div className="fixed inset-0 z-[100] bg-black/65 backdrop-blur-sm grid place-items-center p-4" role="dialog" aria-modal="true"><div className="w-[min(900px,96vw)] h-[min(720px,88vh)] bg-[#111113] rounded-xl border border-white/[0.1] flex flex-col overflow-hidden text-[#FAFAFA]">
    <header className="h-11 px-4 flex items-center justify-between border-b border-white/[0.07]"><strong>Настройки терминала</strong><button type="button" data-testid="settings-close-btn" onClick={onClose}><X className="h-4 w-4" /></button></header>
    <nav className="px-4 py-2 flex items-center justify-between gap-2 border-b border-white/[0.07]"><div className="flex gap-1">{(["notifications","hotkeys","config"] as Tab[]).map((id) => <button key={id} type="button" data-testid={`settings-tab-${id}`} onClick={() => setTab(id)} className={`px-3 py-1.5 rounded ${tab === id ? "bg-white/[0.08]" : "text-[#A1A1AA]"}`}>{id === "notifications" ? "Уведомления" : id === "hotkeys" ? "Горячие клавиши" : "Конфигурация (JSON)"}</button>)}</div><div className="flex items-center gap-1 text-[10.5px]" data-testid="ui-density-selector"><span className="text-[var(--text-muted)]">Плотность:</span>{(["compact","comfortable"] as const).map((opt) => <button key={opt} type="button" data-testid={`density-btn-${opt}`} onClick={() => { applyUiDensity(opt); setDensity(opt); }} className={`px-2 py-1 rounded cursor-pointer ${density === opt ? "bg-white/[0.10] text-[var(--text-primary)]" : "text-[var(--text-secondary)] hover:bg-white/[0.05]"}`}>{opt === "compact" ? "Компактно" : "Просторно"}</button>)}</div></nav>
    {error && <div className="mx-4 mt-3 px-3 py-2 bg-[#EF4444]/10 text-[#FCA5A5] text-xs">{error}</div>}
    <main className="flex-1 overflow-y-auto p-4 text-xs">
      {tab === "notifications" && settings && <div className="space-y-5"><div className="grid grid-cols-2 md:grid-cols-3 gap-2">{([ ["enabled","Включены"], ["quiet_mode","Тихий режим"], ["sound_enabled","Звук"], ["desktop_toast_enabled","Windows Toast"], ["telegram_enabled","Telegram"], ["webhook_enabled","Webhook"] ] as const).map(([key,label]) => <label key={key} className="flex items-center gap-2"><input type="checkbox" checked={settings[key]} onChange={(e) => setSettings({ ...settings, [key]: e.target.checked })} />{label}</label>)}</div><div className="flex gap-2"><select value={settings.min_severity} onChange={(e) => setSettings({ ...settings, min_severity: e.target.value as NotificationSettingsView["min_severity"] })} className="bg-[#09090B] p-2 rounded"><option>INFO</option><option>WARN</option><option>CRITICAL</option></select>{CATEGORIES.map((cat) => <label key={cat} className="flex items-center gap-1"><input type="checkbox" checked={settings.categories_enabled.includes(cat)} onChange={(e) => setSettings({ ...settings, categories_enabled: e.target.checked ? [...settings.categories_enabled, cat] : settings.categories_enabled.filter((x) => x !== cat) })} />{cat}</label>)}</div>
      <section className="space-y-2"><h3 className="font-semibold">Telegram · токен {settings.has_telegram_token ? "сохранён" : "не задан"}</h3><input value={settings.telegram_chat_id ?? ""} onChange={(e) => setSettings({ ...settings, telegram_chat_id: e.target.value || null })} placeholder="chat_id" className="bg-[#09090B] p-2 rounded w-full"/><input type="password" value={telegramToken} onChange={(e) => setTelegramToken(e.target.value)} placeholder="Новый bot token (не отображается и не сохраняется на клиенте)" className="bg-[#09090B] p-2 rounded w-full"/><button type="button" onClick={() => void saveSettings({ clear_telegram_token: true })}>Очистить токен</button></section>
      <section className="space-y-2"><h3 className="font-semibold">Webhook · URL {settings.has_webhook_url ? "сохранён" : "не задан"} · secret {settings.has_webhook_secret ? "сохранён" : "не задан"}</h3><input type="password" value={webhookUrl} onChange={(e) => setWebhookUrl(e.target.value)} placeholder="Новый URL" className="bg-[#09090B] p-2 rounded w-full"/><input type="password" value={webhookSecret} onChange={(e) => setWebhookSecret(e.target.value)} placeholder="Новый secret" className="bg-[#09090B] p-2 rounded w-full"/><div className="flex gap-3"><button type="button" onClick={() => void saveSettings({ clear_webhook_url: true })}>Очистить URL</button><button type="button" onClick={() => void saveSettings({ clear_webhook_secret: true })}>Очистить secret</button></div></section>
      <div className="flex gap-2"><button type="button" data-testid="settings-save-btn" onClick={() => void saveSettings()} className="px-3 py-2 bg-white/[0.08] rounded">Сохранить</button><button type="button" onClick={() => void testNotificationChannels(null).then(setDelivery)} className="px-3 py-2 bg-white/[0.05] rounded">Отправить тест</button></div>{delivery.map((x) => <div key={x.channel} className={x.success ? "text-[#22C55E]" : "text-[#EF4444]"}>{x.channel}: {x.detail}</div>)}</div>}
      {tab === "hotkeys" && <div className="space-y-2">{ACTIONS.map((action) => <div key={action} className="flex items-center justify-between py-2"><span>{HOTKEY_LABELS_RU[action]}</span><button type="button" onClick={() => setCapturing(action)} onKeyDown={(e) => capturing === action && capture(action,e)} className="font-mono bg-[#09090B] px-3 py-1.5 rounded">{capturing === action ? "Нажмите комбинацию…" : formatHotkeyLabel(draftHotkeys[action])}</button></div>)}<div className="flex gap-2"><button type="button" data-testid="settings-hotkeys-save-btn" onClick={() => void saveHotkeys()} className="px-3 py-2 bg-white/[0.08] rounded">Сохранить</button><button type="button" onClick={() => void reset()} className="px-3 py-2 bg-white/[0.05] rounded">Сбросить по умолчанию</button></div></div>}
      {tab === "config" && <div className="space-y-4"><p className="text-[#A1A1AA]">Секреты, брокерские счета и история сделок не экспортируются.</p><button type="button" onClick={() => void download()} className="flex gap-2 items-center"><Download className="h-4 w-4"/>Экспортировать конфиг</button><select value={mode} onChange={(e) => { setMode(e.target.value as "merge"|"replace"); setPreview(null); }} className="bg-[#09090B] p-2 rounded"><option value="merge">Объединить (merge)</option><option value="replace">Заменить (replace)</option></select><label className="flex gap-2 items-center cursor-pointer"><Upload className="h-4 w-4"/>Импортировать конфиг<input type="file" accept="application/json,.json" onChange={(e) => void pick(e)} className="sr-only"/></label>{preview && <div data-testid="config-import-preview" className="font-mono space-y-1">{Object.entries(preview.changed).map(([section, counts]) => <div key={section} title={CONFIG_SECTION_LABELS[section] ?? section}>{section}: +{counts.create} ~{counts.update} −{counts.delete}</div>)}</div>}{preview && <button type="button" onClick={() => void apply()} className="px-3 py-2 bg-white/[0.08] rounded">Применить импорт</button>}</div>}
    </main></div></div>;
}