import { Crosshair, MapPinned } from 'lucide-react'
import type { CityDetail } from '../../types/bundles'
import { DeltaPill, NoDataPill, OriginBadge, WarmingPill } from '../../components/ui'
import { routeColor, warmupText } from '../../lib/deals'
import { formatUsd } from '../../lib/format'
import { cx } from '../../lib/status'
import { AirportRow } from './AirportRow'

interface CityCardProps {
  city: CityDetail
  originNames: Readonly<Record<string, string>>
  requiredDays: number
  focused: boolean
  onToggleFocus: (code: string) => void
}

function CityStatus({ city, requiredDays }: { city: CityDetail; requiredDays: number }) {
  const best = city.best
  if (city.status === 'VERIFIED' && best && best.drop_pct !== null) {
    return <DeltaPill dropPct={best.drop_pct} color={routeColor(best)} />
  }
  if (city.status === 'WARMING_UP') {
    const days = Math.max(...city.routes.filter((r) => r.fare).map((r) => r.sample_days), 0)
    return <WarmingPill>{warmupText(days, requiredDays)}</WarmingPill>
  }
  return <NoDataPill>No fares</NoDataPill>
}

export function CityCard({ city, originNames, requiredDays, focused, onToggleFocus }: CityCardProps) {
  const priced = city.routes.filter((r) => r.fare)
  const minPrice = priced.length ? Math.min(...priced.map((r) => r.fare?.price_usd ?? Infinity)) : null
  const lowestKey = priced.find((r) => r.fare?.price_usd === minPrice)?.key ?? null
  const bestIsCheapest = !city.routes.some((r) => r.status === 'VERIFIED')
  const headingId = `city-${city.code}`

  return (
    <article
      aria-labelledby={headingId}
      data-testid={`city-card-${city.code}`}
      data-city={city.code}
      className={cx(
        'scroll-mt-3 rounded-md border bg-panel transition-colors',
        focused ? 'border-select/70' : 'border-line',
      )}
    >
      <header className="flex flex-wrap items-start gap-x-3 gap-y-1.5 border-b border-line px-3 py-2.5">
        <div className="min-w-0 flex-1">
          <h3 id={headingId} className="flex items-baseline gap-2 text-[0.9375rem] font-bold text-ink">
            <span className="truncate">{city.name}</span>
            <span className="num text-2xs font-normal text-ink-3">{city.code}</span>
          </h3>
          <p className="num mt-0.5 truncate text-2xs text-ink-3" title="Airports in this city">
            {city.airports.join(' · ')}
            {city.best && (
              <span className="font-sans">
                {' '}
                · best <span className="num text-ink-2">{formatUsd(city.best.price_usd)}</span> from{' '}
                <OriginBadge code={city.best.origin} />
              </span>
            )}
          </p>
        </div>
        <div className="flex items-center gap-2">
          <CityStatus city={city} requiredDays={requiredDays} />
          <button
            type="button"
            aria-pressed={focused}
            onClick={() => onToggleFocus(city.code)}
            className={cx(
              'inline-flex h-7 items-center gap-1 rounded border px-2 text-2xs whitespace-nowrap',
              focused ? 'border-select/70 text-select' : 'border-line-strong text-ink-2 hover:text-ink',
            )}
          >
            <Crosshair aria-hidden className="size-3.5" />
            {focused ? 'On globe' : 'Show on globe'}
            <span className="sr-only">: highlight {city.name}'s routes</span>
          </button>
        </div>
        {city.is_gateway && city.gateway_note && (
          <p className="flex w-full items-start gap-1.5 text-2xs text-ink-2">
            <MapPinned aria-hidden className="mt-px size-3.5 shrink-0 text-ink-3" />
            <span>
              Gateway airport in <span className="num">{city.located_in_iso2}</span>. {city.gateway_note}
            </span>
          </p>
        )}
      </header>

      <div role="table" aria-label={`${city.name}: long-weekend fares from the six home airports`} className="px-1.5 py-1">
        <div role="rowgroup" className="sr-only">
          <div role="row">
            <span role="columnheader">Home airport</span>
            <span role="columnheader">Price</span>
            <span role="columnheader">Versus median</span>
            <span role="columnheader">Dates</span>
            <span role="columnheader">Carrier</span>
            <span role="columnheader">Price history</span>
            <span role="columnheader">Book</span>
          </div>
        </div>
        <div role="rowgroup" className="divide-y divide-line/60">
          {city.routes.map((r) => (
            <AirportRow
              key={r.key}
              route={r}
              cityName={city.name}
              originName={originNames[r.origin] ?? r.origin}
              lowest={r.key === lowestKey}
              bestIsCheapest={bestIsCheapest}
            />
          ))}
        </div>
      </div>
    </article>
  )
}
