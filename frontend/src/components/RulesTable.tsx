import { useId, useState } from 'react'
import {
  BellRing,
  Clock,
  Pause,
  Pencil,
  Play,
  Trash2,
  TrendingDown,
  TrendingUp,
} from 'lucide-react'

import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table'
import {
  type AlertRule,
  type RuleStatus,
  parseLocaleDecimal,
  stockScoutApi,
} from '@/lib/api'

interface RulesTableProps {
  rules: AlertRule[]
  loading: boolean
  onChanged: () => Promise<void> | void
}

function formatCondition(rule: AlertRule): string {
  const num = Number(rule.threshold_value)
  switch (rule.rule_type) {
    case 'PRICE_ABOVE':
      return `Above $${num.toFixed(2)}`
    case 'PRICE_BELOW':
      return `Below $${num.toFixed(2)}`
    case 'PCT_CHANGE_UP':
      return `+${num.toFixed(2)}% / ${rule.window_minutes ?? 60}m`
    case 'PCT_CHANGE_DOWN':
      return `-${num.toFixed(2)}% / ${rule.window_minutes ?? 60}m`
  }
}

function StatusBadge({ status }: { status: RuleStatus }) {
  if (status === 'ARMED') {
    return (
      <Badge
        variant="secondary"
        className="gap-1 bg-emerald-500/15 text-emerald-700 hover:bg-emerald-500/20 dark:text-emerald-300"
      >
        <BellRing className="h-3 w-3" />
        Armed
      </Badge>
    )
  }
  if (status === 'COOLDOWN') {
    return (
      <Badge
        variant="secondary"
        className="gap-1 bg-amber-500/15 text-amber-700 hover:bg-amber-500/20 dark:text-amber-300"
      >
        <Clock className="h-3 w-3" />
        Cooldown
      </Badge>
    )
  }
  return (
    <Badge variant="outline" className="gap-1 text-muted-foreground">
      <Pause className="h-3 w-3" />
      Paused
    </Badge>
  )
}

export function RulesTable({ rules, loading, onChanged }: RulesTableProps) {
  const captionId = useId()
  const [filter, setFilter] = useState<'ALL' | RuleStatus>('ALL')
  const [busyId, setBusyId] = useState<string | null>(null)

  const [editing, setEditing] = useState<AlertRule | null>(null)
  const [editThreshold, setEditThreshold] = useState('')
  const [editCooldown, setEditCooldown] = useState('')
  const [editWindow, setEditWindow] = useState('')
  const [editError, setEditError] = useState<string | null>(null)
  const [savingEdit, setSavingEdit] = useState(false)

  const filtered = filter === 'ALL' ? rules : rules.filter((r) => r.status === filter)

  function openEdit(rule: AlertRule) {
    setEditing(rule)
    setEditThreshold(String(Number(rule.threshold_value)))
    setEditCooldown(String(rule.cooldown_minutes))
    setEditWindow(rule.window_minutes ? String(rule.window_minutes) : '60')
    setEditError(null)
  }

  async function saveEdit(e: React.FormEvent) {
    e.preventDefault()
    if (!editing) return
    const parsedThreshold = parseLocaleDecimal(editThreshold)
    const parsedCooldown = Number(editCooldown)
    const isPct = editing.rule_type.startsWith('PCT_')
    const parsedWindow = isPct ? Number(editWindow) : undefined

    if (!Number.isFinite(parsedThreshold) || parsedThreshold <= 0) {
      setEditError('Threshold must be a positive number.')
      return
    }
    if (!Number.isInteger(parsedCooldown) || parsedCooldown < 0) {
      setEditError('Cooldown must be a non-negative integer.')
      return
    }
    if (isPct && (!Number.isInteger(parsedWindow) || (parsedWindow ?? 0) < 1)) {
      setEditError('Window must be at least 1 minute.')
      return
    }

    setSavingEdit(true)
    setEditError(null)
    try {
      await stockScoutApi.updateRule(editing.id, {
        threshold_value: parsedThreshold,
        cooldown_minutes: parsedCooldown,
        ...(isPct ? { window_minutes: parsedWindow } : {}),
      })
      setEditing(null)
      await onChanged()
    } catch (err) {
      setEditError(err instanceof Error ? err.message : 'Failed to update rule.')
    } finally {
      setSavingEdit(false)
    }
  }

  async function toggleStatus(rule: AlertRule) {
    setBusyId(rule.id)
    try {
      await stockScoutApi.updateRule(rule.id, {
        status: rule.status === 'PAUSED' ? 'ARMED' : 'PAUSED',
      })
      await onChanged()
    } finally {
      setBusyId(null)
    }
  }

  async function removeRule(rule: AlertRule) {
    setBusyId(rule.id)
    try {
      await stockScoutApi.deleteRule(rule.id)
      await onChanged()
    } finally {
      setBusyId(null)
    }
  }

  return (
    <div className="space-y-3">
      {/* Status filter pills */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap gap-1.5" role="group" aria-label="Filter rules by status">
          {(['ALL', 'ARMED', 'COOLDOWN', 'PAUSED'] as const).map((st) => {
            const count = st === 'ALL' ? rules.length : rules.filter((r) => r.status === st).length
            return (
              <Button
                key={st}
                type="button"
                size="sm"
                variant={filter === st ? 'default' : 'outline'}
                onClick={() => setFilter(st)}
                className="h-7 px-2.5 text-xs"
              >
                {st === 'ALL' ? 'All' : st.charAt(0) + st.slice(1).toLowerCase()}
                <span className="ml-1.5 opacity-70">{count}</span>
              </Button>
            )
          })}
        </div>
      </div>

      {/* Responsive Table */}
      <div
        tabIndex={0}
        role="region"
        aria-labelledby={captionId}
        className="responsive-table-region rounded-lg border"
      >
        <Table>
          <caption id={captionId} className="sr-only">
            Configured stock alert rules
          </caption>
          <TableHeader>
            <TableRow>
              <TableHead>Ticker</TableHead>
              <TableHead>Condition</TableHead>
              <TableHead>Recipient</TableHead>
              <TableHead>Status</TableHead>
              <TableHead className="text-right">Actions</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {loading && rules.length === 0 ? (
              <TableRow>
                <TableCell colSpan={5} className="py-10 text-center text-muted-foreground">
                  Loading alert rules...
                </TableCell>
              </TableRow>
            ) : filtered.length === 0 ? (
              <TableRow>
                <TableCell colSpan={5} className="py-10 text-center text-muted-foreground">
                  {rules.length === 0
                    ? 'No alert rules yet. Create your first alert on the left.'
                    : 'No rules match this filter.'}
                </TableCell>
              </TableRow>
            ) : (
              filtered.map((rule) => {
                const isUp =
                  rule.rule_type === 'PRICE_ABOVE' || rule.rule_type === 'PCT_CHANGE_UP'
                return (
                  <TableRow key={rule.id}>
                    <TableCell data-label="Ticker" className="font-mono font-semibold">
                      {rule.symbol}
                    </TableCell>
                    <TableCell data-label="Condition">
                      <span className="inline-flex items-center gap-1.5 font-mono text-xs sm:text-sm">
                        {isUp ? (
                          <TrendingUp className="h-3.5 w-3.5 text-emerald-600 dark:text-emerald-400" />
                        ) : (
                          <TrendingDown className="h-3.5 w-3.5 text-rose-600 dark:text-rose-400" />
                        )}
                        {formatCondition(rule)}
                      </span>
                    </TableCell>
                    <TableCell
                      data-label="Recipient"
                      className="max-w-[180px] truncate text-xs text-muted-foreground"
                      title={rule.email}
                    >
                      {rule.email}
                    </TableCell>
                    <TableCell data-label="Status">
                      <StatusBadge status={rule.status} />
                    </TableCell>
                    <TableCell data-label="Actions" className="text-right">
                      <div className="inline-flex items-center justify-end gap-1">
                        <Button
                          type="button"
                          variant="ghost"
                          size="icon"
                          className="h-8 w-8"
                          onClick={() => openEdit(rule)}
                          disabled={busyId === rule.id}
                          aria-label={`Edit ${rule.symbol} rule`}
                          title="Edit rule"
                        >
                          <Pencil className="h-3.5 w-3.5" />
                        </Button>
                        <Button
                          type="button"
                          variant="ghost"
                          size="icon"
                          className="h-8 w-8"
                          onClick={() => toggleStatus(rule)}
                          disabled={busyId === rule.id}
                          aria-label={
                            rule.status === 'PAUSED'
                              ? `Resume ${rule.symbol} rule`
                              : `Pause ${rule.symbol} rule`
                          }
                          title={rule.status === 'PAUSED' ? 'Resume' : 'Pause'}
                        >
                          {rule.status === 'PAUSED' ? (
                            <Play className="h-3.5 w-3.5" />
                          ) : (
                            <Pause className="h-3.5 w-3.5" />
                          )}
                        </Button>
                        <Button
                          type="button"
                          variant="ghost"
                          size="icon"
                          className="h-8 w-8 text-muted-foreground hover:text-destructive"
                          onClick={() => removeRule(rule)}
                          disabled={busyId === rule.id}
                          aria-label={`Delete ${rule.symbol} rule`}
                          title="Delete rule"
                        >
                          <Trash2 className="h-3.5 w-3.5" />
                        </Button>
                      </div>
                    </TableCell>
                  </TableRow>
                )
              })
            )}
          </TableBody>
        </Table>
      </div>

      {/* Edit Rule Dialog */}
      <Dialog open={Boolean(editing)} onOpenChange={(open) => !open && setEditing(null)}>
        <DialogContent className="sm:max-w-md">
          <DialogHeader>
            <DialogTitle>Edit {editing?.symbol} Alert</DialogTitle>
            <DialogDescription>
              Update the target value or cooldown window for this alert rule.
            </DialogDescription>
          </DialogHeader>
          <form onSubmit={saveEdit} className="space-y-4">
            <div className="space-y-1.5">
              <Label htmlFor="edit-threshold">
                {editing?.rule_type.startsWith('PCT_') ? 'Percentage Move (%)' : 'Target Price ($ USD)'}
              </Label>
              <Input
                id="edit-threshold"
                type="text"
                inputMode="decimal"
                value={editThreshold}
                onChange={(e) => setEditThreshold(e.target.value)}
                className="font-mono"
                required
              />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="edit-cooldown">Cooldown (minutes)</Label>
              <Input
                id="edit-cooldown"
                type="text"
                inputMode="numeric"
                value={editCooldown}
                onChange={(e) => setEditCooldown(e.target.value)}
                className="font-mono"
                required
              />
            </div>
            {editing?.rule_type.startsWith('PCT_') && (
              <div className="space-y-1.5">
                <Label htmlFor="edit-window">Rolling Window (minutes)</Label>
                <Input
                  id="edit-window"
                  type="text"
                  inputMode="numeric"
                  value={editWindow}
                  onChange={(e) => setEditWindow(e.target.value)}
                  className="font-mono"
                  required
                />
              </div>
            )}
            {editError && <p className="text-xs text-destructive">{editError}</p>}
            <DialogFooter>
              <Button type="button" variant="outline" onClick={() => setEditing(null)}>
                Cancel
              </Button>
              <Button type="submit" disabled={savingEdit}>
                {savingEdit ? 'Saving...' : 'Save Changes'}
              </Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>
    </div>
  )
}
