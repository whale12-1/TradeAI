import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { AlertsPopover } from "../components/command/AlertsPopover";
import { PreferencesModal } from "../components/settings/PreferencesModal";
import { DEFAULT_HOTKEY_BINDINGS } from "../lib/hotkeys";
import { mergeNotifications } from "../lib/notificationApi";
import { shouldShowNativeToast } from "../lib/nativeToast";
import { shouldPlayNotificationSound } from "../lib/soundAlerts";
import type { NotificationSettingsView, NotificationView } from "../types/notifications";

const api = vi.hoisted(() => ({
  fetchNotificationSettings: vi.fn(), updateNotificationSettings: vi.fn(), testNotificationChannels: vi.fn(),
  updateHotkeys: vi.fn(), resetHotkeys: vi.fn(), exportConfig: vi.fn(), importConfig: vi.fn(),
  markNotificationRead: vi.fn(), markAllNotificationsRead: vi.fn(),
}));
vi.mock("../lib/notificationApi", async (original) => ({ ...(await original<typeof import("../lib/notificationApi")>()), ...api }));

const settings: NotificationSettingsView = { enabled: true, telegram_enabled: true, telegram_chat_id: "1", webhook_enabled: true, categories_enabled: ["SYSTEM"], min_severity: "INFO", sound_enabled: true, desktop_toast_enabled: true, quiet_mode: false, has_telegram_token: true, has_webhook_url: true, has_webhook_secret: true };
const n = (id: string, read = false): NotificationView => ({ id, event_type: "SYSTEM", severity: "WARN", category: "SYSTEM", title: `Title ${id}`, message: "Message", ticker: null, payload: {}, is_read: read, created_at: `2026-12-24T12:00:0${id}.000Z` });

describe("Stage 21C-2 notifications and preferences", () => {
  beforeEach(() => { vi.clearAllMocks(); api.fetchNotificationSettings.mockResolvedValue(settings); api.updateNotificationSettings.mockResolvedValue(settings); api.updateHotkeys.mockResolvedValue({ bindings: DEFAULT_HOTKEY_BINDINGS }); api.resetHotkeys.mockResolvedValue({ bindings: DEFAULT_HOTKEY_BINDINGS }); });

  it("deduplicates WS notifications and gates sound/toast including initial history", () => {
    expect(mergeNotifications([n("1")], [n("1"), n("2")]).map((x) => x.id)).toEqual(["2", "1"]);
    expect(shouldPlayNotificationSound(settings)).toBe(true);
    expect(shouldPlayNotificationSound({ ...settings, quiet_mode: true })).toBe(false);
    expect(shouldShowNativeToast(settings, false)).toBe(false);
    expect(shouldShowNativeToast(settings, true)).toBe(true);
    expect(shouldShowNativeToast({ ...settings, desktop_toast_enabled: false }, true)).toBe(false);
  });

  it("renders notification read and read-all actions", async () => {
    api.markNotificationRead.mockResolvedValue(n("1", true)); api.markAllNotificationsRead.mockResolvedValue({ updated: 1 });
    const changed = vi.fn();
    render(<AlertsPopover activeTicker="SBER" alerts={[]} open onToggle={vi.fn()} onRefresh={vi.fn()} notifications={[n("1")]} onNotificationsChange={changed} />);
    fireEvent.click(screen.getByText(/События/)); fireEvent.click(screen.getByText("Title 1"));
    await waitFor(() => expect(api.markNotificationRead).toHaveBeenCalledWith("1", expect.any(AbortSignal)));
    fireEvent.click(screen.getByTitle("Прочитать всё")); await waitFor(() => expect(api.markAllNotificationsRead).toHaveBeenCalled());
  });

  it("clears write-only secrets after save, never touches storage, and renders channel results", async () => {
    const storageSpy = vi.spyOn(Storage.prototype, "setItem"); api.testNotificationChannels.mockResolvedValue([{ channel: "telegram", success: false, detail: "denied" }]);
    render(<PreferencesModal initialTab="notifications" hotkeys={DEFAULT_HOTKEY_BINDINGS} onHotkeysChanged={vi.fn()} onSettingsChanged={vi.fn()} onRefreshImported={vi.fn()} onClose={vi.fn()} />);
    const token = await screen.findByPlaceholderText(/Новый bot token/); fireEvent.change(token, { target: { value: "secret-token" } }); fireEvent.click(screen.getByText("Сохранить"));
    await waitFor(() => expect(api.updateNotificationSettings).toHaveBeenCalled()); expect(token).toHaveValue(""); expect(storageSpy).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText("Отправить тест")); expect(await screen.findByText(/telegram: denied/)).toBeInTheDocument(); storageSpy.mockRestore();
  });

  it("captures custom hotkeys and displays backend conflict errors", async () => {
    api.updateHotkeys.mockRejectedValue(new Error("Hotkey combinations must be unique."));
    render(<PreferencesModal initialTab="hotkeys" hotkeys={DEFAULT_HOTKEY_BINDINGS} onHotkeysChanged={vi.fn()} onSettingsChanged={vi.fn()} onRefreshImported={vi.fn()} onClose={vi.fn()} />);
    const bind = screen.getByText("O"); fireEvent.click(bind); fireEvent.keyDown(bind, { code: "KeyQ", key: "q", ctrlKey: true }); fireEvent.click(screen.getByText("Сохранить"));
    expect(await screen.findByText(/must be unique/)).toBeInTheDocument();
  });

  it("guards 1 MiB imports and applies a dry-run preview with refresh", async () => {
    api.importConfig.mockResolvedValue({ schema_version: 1, mode: "merge", dry_run: true, changed: { workspaces: { create: 1, update: 0, delete: 0 }, modules: { create: 0, update: 2, delete: 0 }, hotkeys: { create: 0, update: 9, delete: 0 }, indicator_presets: { create: 0, update: 1, delete: 0 } } });
    const refresh = vi.fn().mockResolvedValue(undefined);
    const { container } = render(<PreferencesModal initialTab="config" hotkeys={DEFAULT_HOTKEY_BINDINGS} onHotkeysChanged={vi.fn()} onSettingsChanged={vi.fn()} onRefreshImported={refresh} onClose={vi.fn()} />);
    const input = container.querySelector('input[type="file"]')!;
    fireEvent.change(input, { target: { files: [new File(["x".repeat(1024 * 1024 + 1)], "large.json")] } }); expect(await screen.findByText(/превышает лимит/)).toBeInTheDocument();
    const bundle = { schema_version: 1, exported_at: "2026-12-24T00:00:00Z", modules: [], workspaces: [], indicator_presets: [], notifications: { enabled: true, telegram_enabled: false, telegram_chat_id: null, webhook_enabled: false, categories_enabled: [], min_severity: "INFO", sound_enabled: true, desktop_toast_enabled: true, quiet_mode: false }, hotkeys: DEFAULT_HOTKEY_BINDINGS };
    fireEvent.change(input, { target: { files: [new File([JSON.stringify(bundle)], "ok.json", { type: "application/json" })] } }); expect(await screen.findByTestId("config-import-preview")).toHaveTextContent("workspaces: +1");
    api.importConfig.mockResolvedValueOnce({ schema_version: 1, mode: "merge", dry_run: false, changed: {} }); fireEvent.click(screen.getByText("Применить импорт")); await waitFor(() => expect(refresh).toHaveBeenCalled());
  });
});