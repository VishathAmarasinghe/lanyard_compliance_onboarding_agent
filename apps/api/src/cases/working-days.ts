// Working days (Monday to Friday) between two dates. Public holidays arrive with the calendar in
// SPEC-18 and SPEC-26; until then only weekends are skipped.

const DAY_MS = 86_400_000;

function toUtcDay(date: string): number {
  const [year, month, day] = date.split("-").map(Number);
  return Date.UTC(year ?? 1970, (month ?? 1) - 1, day ?? 1);
}

export function isoDate(at: Date): string {
  return at.toISOString().slice(0, 10);
}

/**
 * Working days after `today` up to and including `target`: 0 when the target is today, negative
 * when it has passed (counting the working days since).
 */
export function workingDaysBetween(today: string, target: string): number {
  const start = toUtcDay(today);
  const end = toUtcDay(target);
  if (end === start) return 0;
  const step = end > start ? 1 : -1;
  let count = 0;
  for (let day = start + step * DAY_MS; step > 0 ? day <= end : day >= end; day += step * DAY_MS) {
    const weekday = new Date(day).getUTCDay();
    if (weekday !== 0 && weekday !== 6) count += step;
  }
  return count;
}
