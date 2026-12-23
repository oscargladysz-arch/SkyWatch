/**
 * SkyWatch web bundle contract: copied VERBATIM from ARCHITECTURE.md §9.
 * Do not edit by hand. If the contract changes, update ARCHITECTURE.md first,
 * then re-copy the block below (the Python exporter emits exactly these keys).
 */

// ---------- shared ----------
export type Mode = "live" | "mock" | "demo";                                    // models.BundleMode: the mode of the run that exported
export type RunMode = "live" | "dry_run" | "mock" | "demo";                      // models.RunMode
export type OriginCode = "EWR" | "JFK" | "PHL" | "IAD" | "BWI" | "DCA";         // settings.origins, in that order: the six home airports
export type TripType = "long_weekend" | "break_8" | "break_11";                 // models.TripType, TRIP_TYPES order
export type TripStatus = "VERIFIED" | "WARMING_UP" | "NO_DATA";                 // models.TripStatus (§7.3)
export type NoDataReason = "no_itinerary" | "lookup_failed" | "stale" | "not_checked";   // models.NoDataReason (§7.3)
export type DealTier = "STEAL" | "GREAT_DEAL" | "GOOD_DEAL" | "TYPICAL" | "ABOVE_AVG" | "OVERPRICED";   // models.DealTier (§7.4)
export type NationCoverage = "LIVE" | "WARMING_UP" | "NO_DATA";                 // models.NationCoverage (§7.6)
export type FareSource = "kiwi" | "demo" | "mock";                              // models.FareSource
export type Weekday = "MON" | "TUE" | "WED" | "THU" | "FRI" | "SAT" | "SUN";    // trips.WEEKDAY_NAMES
export type HealthStatus = "HEALTHY" | "DEGRADED" | "ERROR";                    // models.HealthStatus (§15)
export type ProviderStatus = "ok" | "blocked" | "error" | "disabled";           // models.ProviderStatus (§5)
export type StopReason = "all_checked" | "time_budget" | "request_budget" | "error_streak" | "http_block" | "redirect" | "bot_check" | "disabled";   // models.StopReason (§5)

/** A position in degrees (WGS84). */
export interface LatLon { lat: number; lon: number }

/**
 * The scores of one trip, copied from its ScoredTrip (§7.4, §7.5).
 * drop_pct, deal_score, tier and color are non-null exactly when the trip is VERIFIED.
 * provisional_value_score and provisional_color are non-null exactly when the trip has a fare.
 */
export interface Scores {
  drop_pct: number | null;                 // ScoredTrip.drop_pct: 1 dp; positive = cheaper than the usual price (baseline median)
  deal_score: number | null;               // ScoredTrip.deal_score: 0 to 100, 1 dp
  tier: DealTier | null;                   // ScoredTrip.tier
  color: string | null;                    // ScoredTrip.color: "#RRGGBB" on the gradient of §7.4
  provisional_value_score: number | null;  // ScoredTrip.provisional_value_score: 0 to 100, 1 dp
  provisional_color: string | null;        // ScoredTrip.provisional_color: "#RRGGBB"
}

// ---------- 9.1 summary.json (loaded at startup and every 10 minutes) ----------
/** The whole dashboard at a glance (export_bundles with BundleBuilder). */
export interface SummaryBundle {
  schema_version: 2;                       // BUNDLE_SCHEMA_VERSION; the web shows "Data is being upgraded" for any other value
  mode: Mode;                              // export_bundles(mode=)
  generated_at: string;                    // export_bundles(now=): the start of the run that exported (§2)
  settings: SummarySettings;               // settings_block
  origins: OriginInfo[];                   // the six home airports, settings.origins order
  home: LatLon;                            // geo.mean_point of the six origins, 4 dp; every globe arc starts here
  calendar: CalendarBlock;                 // calendar_block
  stats: GlobalStats;                      // global_stats
  nations: NationSummary[];                // one per catalog nation, master order; the count comes from the catalog (119 today)
  globe: Globe;                            // globe
}
/** The settings the dashboard reads (Settings, §3). */
export interface SummarySettings {
  origins: OriginCode[];                   // settings.origins
  home_areas: OriginCode[][];              // settings.home_areas: a trip starts and ends in one of them; together they are exactly the origins
  horizon_days: number;                    // search.horizon_days (365): the last return is the run day plus this
  first_day_from_hour: number;             // trips.first_day_from_hour (5): the local hour from which a trip may take off on the first day of a long weekend and of a break; 0 = any hour. OriginInfo.class_day_from_hour can replace it on a class day
  searches_per_scrape: number;             // kiwi.max_requests_per_run: the most searches one run sends
  fare_ttl_hours: number;                  // state.fare_ttl_hours (168): a price confirmed longer ago no longer counts
  min_baseline_days: number;               // history.min_baseline_days (7): days of prices before a deal score
  alert_min_drop_pct: number;              // alerts.min_drop_pct (20)
  clamp_pct: number;                       // scoring.clamp_pct (40)
  cadence_hours: number;                   // schedule.cadence_hours (6)
  cron: string;                            // schedule.cron ("17 * * * *"), UTC
  dashboard_url: string | null;            // Settings.dashboard_url
}
/** One home airport (catalog Origin). Every price is the cheapest from any of these six; the fare says which one. */
export interface OriginInfo {
  iata: OriginCode;
  name: string;
  short_name: string;
  metro: string;
  lat: number;
  lon: number;
  class_day_from_hour: number | null;      // trips.class_day_from_hour: the local hour that replaces settings.first_day_from_hour at this airport when the first day of a trip is a class day (§5.2); null = not replaced
}

/**
 * What SkyWatch looks for on the run day: the trip rules and the owner's calendar from the settings,
 * and the active slots, computed with skywatch.trips and EngineResult.ctx. All dates are inclusive days.
 */
export interface CalendarBlock {
  name: string;                            // calendar.name ("GW spring 2027")
  today: string;                           // ctx.today: the UTC day of the run start (EngineResult.run_day)
  first_depart: string;                    // ctx.first_depart: today + search.min_lead_days
  last_return: string;                     // ctx.last_return: today + search.horizon_days
  trip_types: TripTypeInfo[];              // exactly 3, TRIP_TYPES order, disabled types included
  terms: CalendarWindow[];                 // calendar.terms, by first_day then id, past terms included: the weeks with classes
  breaks: CalendarWindow[];                // calendar.breaks, same order; past breaks included
  blackouts: CalendarWindow[];             // calendar.blackouts, same order; no day of any trip lies in one
  note: string | null;                     // calendar.note: the owner's remark, shown under the breaks (§10.8); null = none
  slots: SlotInfo[];                       // active_slots(ctx), slot order: 5 today, 3 once the spring slots expire, can be 0
}
/** The rule of one trip type (TripRules, §3). */
export interface TripTypeInfo {
  trip: TripType;
  label: string;                           // trip_type_label: "Long weekend", "Break, 8+ days", "Break, 11+ days"
  enabled: boolean;                        // TripRules.enabled
  depart_weekday: Weekday | null;          // long_weekend: WEEKDAY_NAMES of its depart_weekday ("THU"); null for a break type
  days_min: number;                        // days from home to home, both travel days included; long_weekend: nights + 1
  days_max: number;                        // long_weekend: nights + 1
  max_travel_minutes: number | null;       // TripRules.limit_out: one direction, layovers included; null = no limit
  return_max_travel_minutes: number | null; // TripRules.limit_back: limit_out + the return_slack_minutes of the type or the general one; null = no limit
}
/** A term, a break or a blackout (trips.Window). */
export interface CalendarWindow {
  id: string;                              // lowercase id; a break id is part of its slot ids
  name: string;                            // "Spring break", "Fall finals", ...
  first_day: string;
  last_day: string;
  days: number;                            // Window.days
}
/** One active slot (trips.Slot) on the run day. */
export interface SlotInfo {
  id: string;                              // Slot.id: "long_weekend", "break_8@spring-2027", ...
  trip: TripType;                          // Slot.trip_type
  break_id: string | null;                 // Slot.break_id; null for long_weekend
  label: string;                           // slot_label: "Long weekend", "Spring break, 8+ days", "After graduation, 11+ days"
  first_depart: string;                    // earliest departure of slot_options(slot, ctx)
  last_return: string;                     // latest return of slot_options(slot, ctx)
  options: number;                         // len(slot_options(slot, ctx)): valid date pairs today, at least 1
}

/** Counters and picks over all trips (EngineResult.coverage and the pick functions of §7.6). */
export interface GlobalStats {
  nations_total: number;                   // coverage.nations_total
  cities_total: number;                    // coverage.cities_total
  trips_total: number;                     // coverage.trips_total: the size of the trip universe (363 today)
  trips_with_fares: number;                // coverage.trips_with_fares
  trips_verified: number;                  // coverage.trips_verified
  trips_warming: number;                   // coverage.trips_warming
  nations_live: number;                    // coverage.live
  nations_warming: number;                 // coverage.warming_up
  nations_no_data: number;                 // coverage.no_data
  nations_gateway: number;                 // coverage.gateway_mapped
  baseline_maturity_pct: number;           // EngineResult.baseline_maturity_pct, 1 dp
  deals_count: number;                     // VERIFIED trips whose tier is a deal tier (is_deal_tier: STEAL, GREAT_DEAL, GOOD_DEAL)
  alert_grade_count: number;               // VERIFIED trips with drop_pct >= alert_min_drop_pct, fresh or not
  cheapest: TripRef | null;                // pick_cheapest over all trips
  best_deal: TripRef | null;               // pick_best_deal over all trips
}

/**
 * A trip with a current fare (trip_ref of a ScoredTrip whose fare is not null). Summaries, the globe and city
 * cards refer to trips this way. The price is the cheapest from any of the six home airports; origin names the one.
 */
export interface TripRef {
  key: string;                             // trip_key: "REK:long_weekend", "LIM:break_8@spring-2027"
  slot: string;                            // ScoredTrip.slot: the slot id
  trip: TripType;                          // ScoredTrip.trip
  break_id: string | null;                 // ScoredTrip.break_id
  label: string;                           // ScoredTrip.label (slot_label)
  city: string;                            // ScoredTrip.city: the city code
  city_name: string;                       // catalog City.name
  iso2: string;                            // ScoredTrip.iso2: the nation the city is watched for
  nation: string;                          // catalog Nation.name
  status: "VERIFIED" | "WARMING_UP";       // ScoredTrip.status; a trip with a fare is never NO_DATA
  price_usd: number;                       // fare.price_usd
  depart_date: string;                     // fare.depart_date: the day you leave home
  return_date: string;                     // fare.return_date: the day you are back home
  days: number;                            // fare.days: both included
  origin: OriginCode;                      // fare.offer.outbound.origin: the home airport the trip starts from
  stops: number;                           // the larger number of stops of the two directions; 0 = nonstop both ways
  observed_at: string;                     // fare.observed_at: the start of the run that confirmed the price
  sample_days: number;                     // ScoredTrip.sample_days
  scores: Scores;
}
/** The cheapest trip of each type (pick_by_trip). All three members are always present; null = no trip of that type has a fare. */
export interface ByTrip { long_weekend: TripRef | null; break_8: TripRef | null; break_11: TripRef | null }

/** One directory row, also the header of the nation bundle (nation_summary). "Its trips" are the trips of the nation's cities. */
export interface NationSummary {
  iso2: string;                            // catalog Nation
  name: string;
  region: string;
  continent: string;
  centroid: LatLon;
  is_gateway: boolean;                     // is_gateway_nation: watched through a city in another nation (MC, AD, LI, SM)
  gateway_note: string | null;             // Nation.gateway_note, else the note of its gateway city
  restricted: boolean;                     // Nation.restricted (false for every nation today)
  restriction_note: string | null;         // Nation.restriction_note
  coverage: NationCoverage;                // nation_coverage over its trips; NO_DATA when it has no trip
  city_count: number;                      // number of its cities (1 today)
  cities: string[];                        // city codes, catalog order
  trips_total: number;                     // its trips in the universe
  trips_with_fares: number;                // its trips with a fare
  trips_verified: number;                  // its VERIFIED trips
  warmup_days: number;                     // max sample_days among its trips with a fare; 0 when none
  cheapest: TripRef | null;                // pick_cheapest over its trips
  best_deal: TripRef | null;               // pick_best_deal over its trips
  by_trip: ByTrip;                         // pick_by_trip over its trips
}

/** The globe layers (globe). There is one home point, summary.home, and no point per home airport. */
export interface Globe { points: GlobePoint[]; arcs: GlobeArc[] }
/** One per catalog city, catalog order (nation, then city). */
export interface GlobePoint {
  city: string;                            // City.code
  city_name: string;                       // City.name
  iso2: string;                            // the nation the city is watched for
  nation: string;                          // Nation.name
  lat: number;                             // City.lat
  lon: number;                             // City.lon
  is_gateway: boolean;                     // City.is_gateway
  eligible: TripType[];                    // city_facts(...).eligible, TRIP_TYPES order
  status: TripStatus;                      // best_status over the city's trips; NO_DATA when it has no trip
  best: TripRef | null;                    // pick_city_best over the city's trips; null when none has a fare
}
/** One per trip with a fare, catalog order (nation, city, slot). It starts at summary.home and ends at the point of its city. */
export interface GlobeArc extends TripRef {
  is_city_best: boolean;                   // the trip is pick_city_best of its city: exactly one per city with a fare
}

// ---------- 9.2 nations/{ISO2}.json (lazy-loaded; one per catalog nation) ----------
/** The drill-down of one nation (BundleBuilder). It holds no export timestamp, so an unchanged nation writes the same bytes. */
export interface NationBundle {
  schema_version: 2;                       // BUNDLE_SCHEMA_VERSION
  mode: Mode;                              // export_bundles(mode=)
  nation: NationSummary;                   // equal to the row of this nation in summary.nations
  cities: CityDetail[];                    // catalog order, at least 1 (1 today)
}
/** One watched city (city_detail). */
export interface CityDetail {
  code: string;                            // City.code
  name: string;                            // City.name
  lat: number;
  lon: number;
  airports: string[];                      // City.airports: the destination airports every search asks for, catalog order
  is_gateway: boolean;                     // City.is_gateway
  gateway_note: string | null;             // City.gateway_note
  located_in_iso2: string;                 // City.located_in_iso2: differs from nation.iso2 for a gateway city
  distance_km: number;                     // city_facts: great-circle km from the nearest home airport, 1 dp
  min_travel_minutes: number;              // city_facts: estimated shortest one-way travel time, decides eligibility
  eligible: TripType[];                    // city_facts: the trip types within their limit, TRIP_TYPES order
  status: TripStatus;                      // best_status over its trips; NO_DATA when it has no trip
  best: TripRef | null;                    // pick_city_best; null when no trip has a fare
  trips: TripDetail[];                     // one per active slot of an eligible type, slot order: 0 to 5 today
}
/**
 * One trip of a city (trip_detail of a ScoredTrip).
 * VERIFIED and WARMING_UP: fare is set and no_data_reason is null.
 * NO_DATA: fare null, no_data_reason set, alternatives empty, all scores null.
 */
export interface TripDetail {
  key: string;                             // ScoredTrip.key (trip_key)
  slot: string;                            // ScoredTrip.slot
  trip: TripType;                          // ScoredTrip.trip
  break_id: string | null;                 // ScoredTrip.break_id
  label: string;                           // ScoredTrip.label (slot_label)
  status: TripStatus;                      // ScoredTrip.status (§7.3)
  no_data_reason: NoDataReason | null;     // ScoredTrip.no_data_reason: the first row of §7.3 that applies; null with a fare
  fare: FareView | null;                   // ScoredTrip.fare: the current fare (§7.2)
  alternatives: FareOption[];              // ScoredTrip.alternatives: 0 to 4 other offers of the same answer, each with another departure day, cheapest first
  baseline: BaselineStats | null;          // ScoredTrip.baseline: prior-day stats of the trip's series; null with no prior day
  sample_days: number;                     // ScoredTrip.sample_days: prior days in the series (= baseline.sample_days, else 0)
  required_days: number;                   // history.min_baseline_days
  scores: Scores;                          // from ScoredTrip
  is_best: boolean;                        // the trip is pick_city_best of its city
  sparkline: Sparkline | null;             // sparkline(ScoredTrip.series, run_day, history.sparkline_days); null with no value
  checked_at: string | null;               // ScoredTrip.checked_at: the start of the newest run that got an answer for the trip; null without one
  max_travel_minutes: number | null;       // ScoredTrip.max_travel_minutes: the limit of the outbound direction; null = no limit
  self_transfer: boolean;                  // ScoredTrip.self_transfer: the search of this trip also allows a change to another ticket or airport on the way
}
/** The current fare (fare_view of Fare): the cheapest round trip from any of the six home airports that fits the trip. */
export interface FareView {
  price_usd: number;                       // Offer.price_usd: one adult, economy, base fare
  depart_date: string;                     // Offer.depart_date: the day of the first take-off at home
  return_date: string;                     // Offer.return_date: the day of the last landing at home
  days: number;                            // Offer.days: both included
  outbound: FlightView;                    // Offer.outbound: from a home airport to an airport of the city
  inbound: FlightView;                     // Offer.inbound: back into the same home area
  bags: Bags | null;                       // Offer.bags; null when the source does not say
  source: FareSource;                      // Fare.source: "kiwi" in a live run
  observed_at: string;                     // Fare.observed_at: the start of the run that confirmed the price
  booking_link: string | null;             // Offer.link: the booking page at Kiwi.com; null in demo and mock data
  google_flights_link: string;             // Fare.google_flights_link: the same dates at Google Flights, to compare
}
/** One direction of a fare (flight_view of Flight). Times are local to the airport: "YYYY-MM-DDTHH:MM". */
export interface FlightView {
  from: string;                            // Flight.origin: airport of the first take-off
  to: string;                              // Flight.dest: airport of the last landing
  departs: string;
  arrives: string;
  minutes: number;                         // layovers included
  stops: string[];                         // where you change planes, in order; empty = nonstop; "LGW/LHR" = you change airports there
  airlines: string[];                      // airline names, each once, in the order they are flown; empty = the source does not say
}
/** What the price includes, as counts (models.Bags). */
export interface Bags { personal_item: number; cabin_bag: number; checked_bag: number }
/** Another offer of the same answer (option_view of Offer): it leaves on another day. stops as in TripRef. */
export interface FareOption { price_usd: number; depart_date: string; return_date: string; days: number; origin: OriginCode; stops: number; booking_link: string | null }
/** Prior-day statistics of the trip's daily lowest prices (baseline_stats): median and p25 1 dp, min and max int USD. */
export interface BaselineStats { median: number; p25: number; min: number; max: number; sample_days: number }
/** Daily lowest prices for consecutive UTC days from start through the run day: int USD or null for a day without a sample, leading nulls trimmed, at most sparkline_days values. */
export interface Sparkline { start: string; values: (number | null)[] }

// ---------- 9.3 telemetry.json (the telemetry document of §6.2, copied without changes) ----------
/** int ms, nearest rank; all zeros when n is 0 (telemetry.latency_stats). */
export interface LatencyStats { n: number; avg: number; p50: number; p95: number; max: number }
/** HTTP level: total = ok + errors. */
export interface RequestCounts { total: number; ok: number; errors: number; http_429: number }
/** Searches by outcome: something fits, nothing fits, not accepted, no usable response; attempted is the sum of the other four. */
export interface OutcomeCounts { attempted: number; found: number; empty: number; invalid: number; errors: number }
/** The searches of one run (TelemetryRecorder, §6.2). */
export interface LookupStats extends OutcomeCounts {
  follow_ups: number;                      // of attempted: further searches for a trip whose first answers were not enough
  trips_checked: number;                   // trips that got their answer in this run
  trips_priced: number;                    // of those, trips with at least one offer that fits
  median_answer_ms: number;                // int; 0 when nothing was answered
  stop_reason: StopReason | null;          // why the loop stopped; null when an exception ended the loop or the run
  loop_seconds: number;                    // first request to last answer, 1 dp
}
/** Freshness counters over a set of trips (history.offers.freshness); counts of trips unless noted. */
export interface FreshnessCounts {
  trips_total: number;
  trips_with_price: number;                // trips with a current price
  checked_1d: number;                      // trips whose newest answer came at most 24 hours ago
  checked_3d: number;                      // at most 72 hours ago
  checked_7d: number;                      // at most 168 hours ago
  never_checked: number;                   // trips SkyWatch has not asked for yet
  last_try_failed: number;                 // trips whose newest attempt got no answer
  median_age_hours: number | null;         // median age of the current prices, 1 dp; null when there is none
}
/** Freshness after the newest run that computed it, over all trips and per active slot. */
export interface Freshness extends FreshnessCounts {
  by_slot: Record<string, FreshnessCounts>; // open map: slot id to the same counters, every slot that was active in that run
}
/** The ten coverage counters (compute_coverage, telemetry.COVERAGE_KEYS). */
export interface Coverage {
  nations_total: number;
  live: number;                            // nations with a VERIFIED trip
  warming_up: number;                      // nations with a fare and no VERIFIED trip
  no_data: number;                         // nations without a fare
  gateway_mapped: number;                  // gateway nations
  cities_total: number;
  trips_total: number;
  trips_with_fares: number;
  trips_verified: number;
  trips_warming: number;
}
/** One provider in one run. */
export interface ProviderRun { status: ProviderStatus; requests: RequestCounts; latency_ms: LatencyStats }
/** One run (TelemetryRecorder.finalize). */
export interface RunRecord {
  run_id: string;                          // equal to started_at
  started_at: string;
  finished_at: string;
  duration_s: number;                      // 1 dp
  mode: RunMode;                           // never "dry_run": a dry run is not stored
  status: HealthStatus;                    // §15
  reasons: string[];                       // the reason texts of §15 in table order; empty when HEALTHY
  requests: RequestCounts;
  latency_ms: LatencyStats;
  by_provider: Record<string, ProviderRun>; // open map keyed by provider name ("kiwi")
  stages: Record<string, Record<string, number | boolean>>; // open map: stage name to counter name to an int or a bool
  lookups: LookupStats;
  deals_found: number;                     // len(EngineResult.deals): the alert candidates of this run (§8)
  alerts_sent: number;                     // EngineResult.alerts_sent
  coverage: Coverage;
  baseline_maturity_pct: number;           // 1 dp
  notes: string[];                         // at most 40, each at most 300 characters
}
/** One provider across runs (§6.2): its state in the newest run plus two carried-over values. */
export interface ProviderHealth {
  status: ProviderStatus;                  // in the newest run
  last_ok_at: string | null;               // finish of the newest run in which it was ok and answered a search
  last_error: string | null;               // the error text of the newest run that sent a request or whose ingestion failed; null when that run had none
  requests: RequestCounts;                 // newest run
  latency_ms: LatencyStats;                // newest run
}
/** Health of the newest run (§15). STALE is not a health status: the web computes it from Schedule (§10.4). */
export interface Health { status: HealthStatus; reasons: string[] }
/** The cadence gate (§11.1), computed over runs after the newest run was appended. */
export interface Schedule {
  cron: string;                            // schedule.cron, UTC
  cadence_hours: number;                   // schedule.cadence_hours
  tolerance_minutes: number;               // schedule.tolerance_minutes
  last_run_at: string;                     // start of the newest run
  last_counting_run_at: string | null;     // start of the newest live run that counts; always null in a mock or demo document
  due_from: string | null;                 // last_counting_run_at + cadence_hours - tolerance_minutes; null = due now
}
/** data/telemetry.json, written by run.py after finalize and copied by the exporter without changes. */
export interface TelemetryDoc {
  schema_version: 2;                       // telemetry.SCHEMA_VERSION
  mode: Mode;                              // the bundle mode of the runs
  generated_at: string;                    // finish time of the newest run
  health: Health;
  schedule: Schedule;
  current: RunRecord;                      // equal to the last element of runs
  runs: RunRecord[];                       // oldest to newest, 1 to telemetry.max_runs (60)
  providers: Record<string, ProviderHealth>; // open map keyed by provider name
  lookups: LookupStats;                    // equal to current.lookups
  freshness: Freshness | null;             // carried over when the newest run did not compute it; null until a run has
  coverage: Coverage;                      // of the newest run
  baseline_maturity_pct: number;           // of the newest run, 1 dp
}
