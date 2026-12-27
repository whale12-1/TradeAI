// Mirrors backend/src/core/moex_schedule.py. This is not a holiday calendar.
const transitions = [
  [410, "PRE_OPEN_MORNING"],
  [590, "OPEN_AUCTION"],
  [600, "MAIN_SESSION"],
  [840, "CLEARING_INTRADAY"],
  [845, "MAIN_SESSION"],
  [1120, "CLOSE_AUCTION"],
  [1130, "CLEARING_EVENING"],
  [1145, "EVENING_SESSION"],
  [1430, "CLOSED_OVERNIGHT"],
];

const formatter = new Intl.DateTimeFormat("en-CA", {
  timeZone: "Europe/Moscow", year: "numeric", month: "2-digit", day: "2-digit",
  hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
  timeZoneName: "longOffset",
});

export function moexSession(nowUtc = new Date()) {
  const now = new Date(nowUtc);
  const parts = Object.fromEntries(formatter.formatToParts(now).map(({ type, value }) => [type, value]));
  const { year, month, day, hour, minute, second, timeZoneName } = parts;
  const offset = timeZoneName === "GMT" ? "+00:00" : timeZoneName.slice(3);
  // Use UTC arithmetic on the MSK wall clock, not on the machine's local clock.
  const midnight = Date.parse(`${year}-${month}-${day}T00:00:00Z`);
  const weekday = new Date(midnight).getUTCDay();
  const wallMinute = Number(hour) * 60 + Number(minute);
  let phase = "CLOSED_OVERNIGHT";
  let next = weekday === 5 ? 1440 : 1440 + transitions[0][0];
  if (weekday === 0 || weekday === 6) {
    phase = "CLOSED_WEEKEND";
    next = (weekday === 6 ? 2 : 1) * 1440;
  } else {
    for (const [boundary, label] of transitions) {
      if (wallMinute < boundary) {
        next = boundary;
        break;
      }
      phase = label;
    }
  }
  const fraction = now.getUTCMilliseconds();
  return {
    msk_time_iso: `${year}-${month}-${day}T${hour}:${minute}:${second}${fraction ? `.${String(fraction).padStart(3, "0")}000` : ""}${offset}`,
    phase,
    is_trading_open: phase === "MAIN_SESSION" || phase === "EVENING_SESSION",
    is_clearing: phase.startsWith("CLEARING_"),
    next_transition_msk: `${new Date(midnight + next * 60_000).toISOString().slice(0, 19)}${offset}`,
  };
}

export function executionWindow(health, { mode, respectHours }, nowUtc = new Date()) {
  const remote = health.moex_session;
  const local = moexSession(nowUtc);
  const open = remote?.is_trading_open === true && remote.is_clearing === false &&
    remote.phase === local.phase && local.is_trading_open;
  return {
    phase: remote?.phase ?? local.phase,
    allowExecution: !respectHours || open,
    allowRoundTrip: mode === "paper" || open,
  };
}