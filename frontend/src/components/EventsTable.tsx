import { useId } from 'react'
import { CheckCircle2, Clock, XCircle } from 'lucide-react'

import { Badge } from '@/components/ui/badge'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table'
import type { AlertEvent, DeliveryStatus } from '@/lib/api'

interface EventsTableProps {
  events: AlertEvent[]
  loading: boolean
}

function DeliveryBadge({ status, errorMessage }: { status: DeliveryStatus; errorMessage: string | null }) {
  if (status === 'SENT') {
    return (
      <Badge
        variant="secondary"
        className="gap-1 bg-emerald-500/15 text-emerald-700 hover:bg-emerald-500/20 dark:text-emerald-300"
      >
        <CheckCircle2 className="h-3 w-3" />
        Sent
      </Badge>
    )
  }
  if (status === 'FAILED') {
    return (
      <Badge variant="destructive" className="gap-1" title={errorMessage ?? 'Delivery failed'}>
        <XCircle className="h-3 w-3" />
        Failed
      </Badge>
    )
  }
  return (
    <Badge variant="outline" className="gap-1 text-muted-foreground">
      <Clock className="h-3 w-3" />
      Pending
    </Badge>
  )
}

export function EventsTable({ events, loading }: EventsTableProps) {
  const captionId = useId()

  return (
    <div
      tabIndex={0}
      role="region"
      aria-labelledby={captionId}
      className="responsive-table-region rounded-lg border"
    >
      <Table>
        <caption id={captionId} className="sr-only">
          Triggered stock alert events and email delivery status
        </caption>
        <TableHeader>
          <TableRow>
            <TableHead>Ticker</TableHead>
            <TableHead>Price</TableHead>
            <TableHead>Details</TableHead>
            <TableHead>Email</TableHead>
            <TableHead className="text-right">Triggered</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {loading && events.length === 0 ? (
            <TableRow>
              <TableCell colSpan={5} className="py-10 text-center text-muted-foreground">
                Loading alert history...
              </TableCell>
            </TableRow>
          ) : events.length === 0 ? (
            <TableRow>
              <TableCell colSpan={5} className="py-10 text-center text-muted-foreground">
                No alerts triggered yet. Click &ldquo;Check Live Prices&rdquo; to evaluate armed rules.
              </TableCell>
            </TableRow>
          ) : (
            events.map((ev) => {
              const price = Number(ev.triggered_price)
              return (
                <TableRow key={ev.id}>
                  <TableCell data-label="Ticker" className="font-mono font-semibold">
                    {ev.symbol}
                  </TableCell>
                  <TableCell data-label="Price" className="font-mono">
                    {Number.isFinite(price) ? `$${price.toFixed(2)}` : '—'}
                  </TableCell>
                  <TableCell data-label="Details" className="max-w-[260px]">
                    <p className="truncate text-xs sm:text-sm" title={ev.message}>
                      {ev.message}
                    </p>
                    {ev.error_message && (
                      <p className="mt-0.5 truncate text-xs text-destructive" title={ev.error_message}>
                        {ev.error_message}
                      </p>
                    )}
                  </TableCell>
                  <TableCell data-label="Email">
                    <DeliveryBadge status={ev.delivery_status} errorMessage={ev.error_message} />
                  </TableCell>
                  <TableCell
                    data-label="Triggered"
                    className="whitespace-nowrap text-right text-xs text-muted-foreground"
                  >
                    {new Date(ev.triggered_at).toLocaleString()}
                  </TableCell>
                </TableRow>
              )
            })
          )}
        </TableBody>
      </Table>
    </div>
  )
}
