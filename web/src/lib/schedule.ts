/** Scrape schedule helpers: cron slots (UTC), countdown and staleness (§15). */

export interface CronSlot {
  minute: number
  everyHours: number
}

/** Parse the subset of cron SkyWatch uses: minute M with an hour step N ("M *\/N * * *"), or a fixed hour (daily). */
export function parseCron(cron: string | null | undefined, fallbackHours = 6): CronSlot {
  const fields = (cron ?? '').trim().split(/\s+/)
  if (fields.length === 5) {
    const minute = /^\d+$/.test(fields[0]) ? Number(fields[0]) : 0
    const hourField = fields[1]
    const step = /^\*\/(\d+)$/.exec(hourField)
    if (step && Number(step[1]) > 0) return { minute: minute % 60, everyHours: Number(step[1]) }
    if (hourField === '*') return { minute: minute % 60, everyHours: 1 }
    if (/^\d+$/.test(hourField)) return { minute: minute % 60, everyHours: 24 }
  }
  return { minute: 0, everyHours: fallbackHours > 0 ? fallbackHours : 6 }
}

/** Next nominal cron fire time strictly after `nowMs` (UTC). */
export function nextCronRun(nowMs: number, slot: CronSlot): number {
  const d = new Date(nowMs)
  const dayStart = Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate())
  const stepMs = slot.everyHours * 3_600_000
  const offsetMs = slot.minute * 60_000
  // Candidate slots within today (and the first of tomorrow).
  for (let t = dayStart + offsetMs; t <= dayStart + 86_400_000 + offsetMs; t += stepMs) {
    if (t > nowMs) return t
  }
  return dayStart + 86_400_000 + offsetMs
}

/** STALE when the last run is older than 2 x cadence (§15). */
export function isStale(lastRunIso: string | null | undefined, nowMs: number, cadenceHours: number): boolean {
  if (!lastRunIso) return true
  const t = Date.parse(lastRunIso)
  if (Number.isNaN(t)) return true
  return nowMs - t > 2 * cadenceHours * 3_600_000
}
