import { ExternalLink, Star } from 'lucide-react'
import type { RouteDetail } from '../../types/bundles'
import { Sparkline } from '../../components/Sparkline'
import { Tag } from '../../components/ui'
import { TIER_LABELS } from '../../lib/colors'
import { SOURCE_LABELS, SOURCE_TITLES, routeColor, warmupText } from '../../lib/deals'
import {
  EM_DASH,
  formatDayLong,
  formatPriceDelta,
  formatPriceDeltaPrecise,
  formatStops,
  formatTrip,
  formatUsd,
} from '../../lib/format'
import { cx } from '../../lib/status'

interface AirportRowProps {
  route: RouteDetail
  cityName: string
  originName: string
  /** True when this route has the lowest current price of the city's six (shown when it differs from best). */
  lowest: boolean
  /** True when no route of this city is VERIFIED, so "best" means "cheapest" (§7.6). */
  bestIsCheapest: boolean
}

function DealCell({ route }: { route: RouteDetail }) {
  if (route.status === 'VERIFIED' && route.drop_pct !== null && route.baseline) {
    const color = routeColor(route)
    return (
      <span className="flex min-w-0 items-baseline gap-1.5" title={route.tier ? TIER_LABELS[route.tier] : undefined}>
        <span className="num text-[0.8125rem] font-bold" style={{ color }}>
          {formatPriceDelta(route.drop_pct)}
        </span>
        <span className="truncate text-2xs text-ink-2">
          vs <span className="num">{formatUsd(route.baseline.median)}</span> median
        </span>
        <span className="sr-only">
          ({formatPriceDeltaPrecise(route.drop_pct)}, {route.tier ? TIER_LABELS[route.tier] : ''})
        </span>
      </span>
    )
  }
  if (route.status === 'WARMING_UP') {
    return (
      <span className="num text-2xs text-warm" title="Fewer than the required days of price history; not scored yet">
        {warmupText(route.sample_days, route.required_days)}
      </span>
    )
  }
  return (
    <span className="text-2xs text-ink-3">
      No current fare
      {route.baseline && (
        <>
          {' '}
          <span className="text-ink-3/90">
            · median <span className="num">{formatUsd(route.baseline.median)}</span>
          </span>
        </>
      )}
    </span>
  )
}

export function AirportRow({ route, cityName, originName, lowest, bestIsCheapest }: AirportRowProps) {
  const fare = route.fare
  const color = routeColor(route)
  const subject = `${route.origin} to ${cityName}`
  return (
    <div
      role="row"
      data-testid={`airport-row-${route.origin}`}
      data-origin={route.origin}
      className={cx('ap-row relative rounded-[3px] py-1.5 pr-2', route.is_best && fare && 'bg-raised')}
    >
      <div
        role="rowheader"
        className={cx(
          'ap-o flex flex-col items-center justify-center gap-0.5 rounded-l-[3px] border-r',
          route.is_best && fare ? 'border-ink-3' : 'border-line',
        )}
        title={originName}
      >
        <span className="num text-xs font-bold text-ink">{route.origin}</span>
        {route.is_best && fare && (
          <span className="inline-flex items-center gap-0.5 text-[0.625rem] leading-none font-bold" style={{ color }}>
            <Star aria-hidden className="size-2.5 fill-current" />
            {bestIsCheapest ? 'Lowest' : 'Best'}
          </span>
        )}
        <span className="sr-only">
          {originName}
          {route.is_best && fare ? (bestIsCheapest ? ', lowest fare of the six airports' : ', best deal of the six airports') : ''}
        </span>
      </div>

      <div role="cell" className="ap-p">
        <span className={cx('num text-[0.9375rem] font-bold', fare ? 'text-ink' : 'text-ink-3')}>
          {fare ? formatUsd(fare.price_usd) : EM_DASH}
        </span>
        {lowest && !route.is_best && (
          <span className="ml-1 align-middle">
            <Tag title="Lowest current price of the six airports">low</Tag>
          </span>
        )}
      </div>

      <div role="cell" className="ap-d min-w-0">
        <DealCell route={route} />
      </div>

      <div role="cell" className="ap-t min-w-0 text-2xs text-ink-2">
        {fare ? (
          <span className="flex min-w-0 items-center gap-1.5" title={`${formatDayLong(fare.depart_date)} to ${formatDayLong(fare.return_date)}`}>
            <span className="num truncate">{formatTrip(fare.depart_date, fare.return_date, fare.nights)}</span>
            {fare.window === 'flex' && <Tag title="Flex window: 6–7 nights, outside the 3–5 night long weekend">flex</Tag>}
          </span>
        ) : (
          <span className="text-ink-3">{EM_DASH}</span>
        )}
      </div>

      <div role="cell" className="ap-c min-w-0 text-2xs text-ink-2">
        {fare ? (
          <span className="inline-flex max-w-full items-center gap-1.5">
            <span className="truncate" title={fare.airline_name ?? fare.airline ?? undefined}>
              {fare.airline_name ? (
                <>
                  {fare.airline_name}
                  {fare.airline && <span className="num text-ink-3"> ({fare.airline})</span>}
                </>
              ) : (
                <span className="num">{fare.airline ?? 'Airline n/a'}</span>
              )}
            </span>
            <span className="shrink-0 text-ink-3">·</span>
            <span className="shrink-0">{formatStops(fare.stops)}</span>
            <Tag title={SOURCE_TITLES[fare.source] ?? fare.source}>{SOURCE_LABELS[fare.source] ?? fare.source}</Tag>
          </span>
        ) : null}
      </div>

      <div role="cell" className="ap-s">
        <Sparkline
          data={route.sparkline}
          median={route.baseline?.median ?? null}
          current={fare?.price_usd ?? null}
          color={color}
          subject={subject}
        />
      </div>

      <div role="cell" className="ap-b">
        {fare ? (
          <a
            href={fare.google_flights_link}
            target="_blank"
            rel="noopener noreferrer"
            aria-label={`Book on Google Flights: ${subject}, ${formatUsd(fare.price_usd)} (opens in a new tab)`}
            className="inline-flex h-7 items-center gap-1 rounded border border-line-strong px-2 text-2xs font-bold whitespace-nowrap text-ink hover:border-select hover:text-select"
          >
            Book<span className="book-long"> on Google Flights</span>
            <ExternalLink aria-hidden className="size-3" />
          </a>
        ) : (
          <span className="text-2xs text-ink-3">
            <span aria-hidden>{EM_DASH}</span>
            <span className="sr-only">No fare to book</span>
          </span>
        )}
      </div>
    </div>
  )
}
