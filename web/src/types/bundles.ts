/**
 * SkyWatch web bundle contract: copied VERBATIM from ARCHITECTURE.md §9.
 * Do not edit by hand. If the contract changes, update ARCHITECTURE.md first,
 * then re-copy the block below (the Python exporter emits exactly these keys).
 */

export type Mode = "live" | "mock" | "demo";
export type RunMode = "live" | "dry_run" | "mock" | "demo";
export type OriginCode = "EWR" | "JFK" | "PHL" | "IAD" | "BWI" | "DCA";
export type RouteStatus = "VERIFIED" | "WARMING_UP" | "NO_DATA";
export type DealTier = "STEAL" | "GREAT_DEAL" | "GOOD_DEAL" | "TYPICAL" | "ABOVE_AVG" | "OVERPRICED";
export type NationCoverage = "LIVE" | "WARMING_UP" | "NO_DATA";
export type TripWindow = "strict" | "flex";
export type FareSource = "travelpayouts_dates" | "travelpayouts_latest" | "serpapi_explore" | "demo" | "mock";
export type HealthStatus = "HEALTHY" | "DEGRADED" | "ERROR";
export type ProviderStatus = "ok" | "degraded" | "error" | "not_configured" | "quota_exhausted" | "disabled" | "skipped";

/** Scores: drop/deal/tier/color are non-null only when status === "VERIFIED". */
export interface Scores {
  drop_pct: number | null;                 // 1 dp, +ve = cheaper than median
  deal_score: number | null;               // 0..100, 1 dp
  tier: DealTier | null;
  color: string | null;                    // "#RRGGBB" gradient(deal_score)
  provisional_value_score: number | null;  // 0..100, any route with a fare (§7.5)
  provisional_color: string | null;
}

// ---------- 9.1 summary.json ----------
export interface SummaryBundle {
  schema_version: 1;
  mode: Mode;
  generated_at: string;
  settings: {
    origins: OriginCode[];
    nights_min: number; nights_max: number;
    flex_enabled: boolean; flex_nights_min: number; flex_nights_max: number;
    min_baseline_days: number; alert_min_drop_pct: number; clamp_pct: number;
    cadence_hours: number; cron: string; dashboard_url: string | null;
  };
  origins: OriginInfo[];                   // canonical order
  stats: GlobalStats;
  nations: NationSummary[];                // EXACTLY 167, master order
  globe: { points: GlobePoint[]; arcs: GlobeArc[] };
}
export interface OriginInfo { iata: OriginCode; name: string; short_name: string; metro: string; lat: number; lon: number }
export interface RouteRef extends Scores {
  key: string; origin: OriginCode; city: string; city_name: string; iso2: string; nation: string;
  status: "VERIFIED" | "WARMING_UP";
  window: TripWindow;
  price_usd: number; depart_date: string; return_date: string; nights: number;
  sample_days: number;
}
export interface GlobalStats {
  nations_total: number; cities_total: number; routes_total: number;
  routes_with_fares: number; routes_verified: number; routes_warming: number;
  nations_live: number; nations_warming: number; nations_no_data: number; nations_gateway: number;
  baseline_maturity_pct: number;
  deals_count: number;                     // VERIFIED with tier STEAL|GREAT_DEAL|GOOD_DEAL
  alert_grade_count: number;               // VERIFIED strict with drop_pct >= alert_min_drop_pct
  cheapest: RouteRef | null;
  best_deal: RouteRef | null;
}
export interface NationSummary {
  iso2: string; name: string; region: string; continent: string;
  centroid: { lat: number; lon: number };
  is_gateway: boolean; gateway_note: string | null;
  restricted: boolean; restriction_note: string | null;
  coverage: NationCoverage;
  city_count: number; cities: string[];   // city codes, catalog order
  routes_total: number; routes_with_fares: number; routes_verified: number;
  warmup_days: number;
  cheapest: RouteRef | null;
  best_deal: RouteRef | null;
  best_origin: OriginCode | null;
}
export interface GlobePoint {               // one per monitored city
  city: string; city_name: string; iso2: string; nation: string;
  lat: number; lon: number; is_gateway: boolean;
  status: RouteStatus;                     // best of its 6 routes: VERIFIED > WARMING_UP > NO_DATA
  best: RouteRef | null;
}
export interface GlobeArc extends Scores {  // one per route WITH a current fare
  key: string; origin: OriginCode; city: string; iso2: string;
  status: "VERIFIED" | "WARMING_UP";
  window: TripWindow;
  price_usd: number; depart_date: string; return_date: string; nights: number;
  stops: number | null; airline: string | null;
  sample_days: number;
  is_city_best: boolean;                   // §7.6 rule; ALL-origins mode draws only these
}

// ---------- 9.2 nations/{ISO2}.json (lazy-loaded; one per nation, 167 files) ----------
export interface NationBundle {
  schema_version: 1;
  mode: Mode;
  nation: NationSummary;                   // identical object to summary.nations[i]
  cities: CityDetail[];                    // catalog order, >= 1
}
export interface CityDetail {
  code: string; name: string; lat: number; lon: number; airports: string[];
  is_gateway: boolean; gateway_note: string | null; located_in_iso2: string;
  status: RouteStatus;
  best: RouteRef | null;
  routes: RouteDetail[];                   // EXACTLY 6, settings.origins order
}
export interface RouteDetail extends Scores {
  key: string; origin: OriginCode; city: string;
  status: RouteStatus;
  fare: FareView | null;                   // primary current fare (strict, else flex)
  baseline: BaselineStats | null;          // prior-day stats of fare.window (strict when no fare)
  sample_days: number; required_days: number;
  is_best: boolean;
  sparkline: Sparkline | null;             // series of fare.window (strict when no fare)
}
export interface BaselineStats { median: number; p25: number; min: number; max: number; sample_days: number }
/** Daily lowest prices for consecutive UTC days from `start` through the run day; leading nulls trimmed; ≤ sparkline_days. */
export interface Sparkline { start: string; values: (number | null)[] }
export interface FareView {
  price_usd: number; depart_date: string; return_date: string; nights: number;
  window: TripWindow; weekday_match: boolean;
  airline: string | null; airline_name: string | null;
  stops: number | null; duration_minutes: number | null; dest_airport: string | null;
  source: FareSource; found_at: string | null; observed_at: string;
  google_flights_link: string; aviasales_link: string | null;
}

// ---------- 9.3 telemetry.json (== data/telemetry.json, minus nothing) ----------
export interface LatencyStats { n: number; avg: number; p50: number; p95: number; max: number } // int ms; nearest-rank; zeros when n=0
export interface RequestCounts { total: number; ok: number; errors: number; http_429: number; retries: number }
export interface Coverage {
  nations_total: number; live: number; warming_up: number; no_data: number; gateway_mapped: number;
  cities_total: number; routes_total: number; routes_with_fares: number; routes_verified: number; routes_warming: number;
}
export interface RunRecord {
  run_id: string;                          // == started_at
  started_at: string; finished_at: string; duration_s: number;
  mode: RunMode; status: HealthStatus; reasons: string[];
  requests: RequestCounts; success_pct: number; latency_ms: LatencyStats;
  by_provider: Record<string, { status: ProviderStatus; requests: RequestCounts; latency_ms: LatencyStats }>;
  by_origin: Record<string, { requests: RequestCounts; latency_ms: LatencyStats; fares_found: number }>;
  stages: {
    bulk: { requests: number; fares: number };
    gapfill: { requests: number; routes_checked: number; routes_found: number; routes_pending: number; budget_exhausted: boolean };
    serpapi: { requests: number; fares: number };
  };
  fares_found: number; routes_updated: number; deals_found: number; alerts_sent: number;
  coverage: Coverage; baseline_maturity_pct: number;
  notes: string[];
}
export interface ProviderHealth {
  status: ProviderStatus; last_ok_at: string | null; last_error: string | null;
  requests: RequestCounts; latency_ms: LatencyStats;     // latest run
}
export interface SerpQuota {
  month: string; used_this_month: number; monthly_cap: number; provider_monthly_limit: number;
  day: string; used_today: number; daily_cap: number; next_origin_index: number;
}
export interface AirportHealth {
  status: HealthStatus; routes_tracked: number; routes_with_fares: number; routes_verified: number;
  requests: number; errors: number; avg_latency_ms: number; p95_latency_ms: number;
}
export interface TelemetryDoc {
  schema_version: 1; mode: Mode; generated_at: string;
  health: { status: HealthStatus; reasons: string[] };
  schedule: { cron: string; cadence_hours: number; last_run_at: string | null; next_run_at: string | null };
  current: RunRecord | null;               // === runs[runs.length - 1]
  runs: RunRecord[];                       // oldest → newest, <= 60
  providers: { travelpayouts: ProviderHealth; serpapi: ProviderHealth & { quota: SerpQuota } };
  airports: Record<string, AirportHealth>; // keyed by origin, all 6 present
  coverage: Coverage;
  baseline_maturity_pct: number;
}
