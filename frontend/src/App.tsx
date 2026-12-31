import { useCallback, useEffect, useState } from 'react'
import {
  Activity,
  AlertCircle,
  Bell,
  CheckCircle2,
  ChevronDown,
  Loader2,
  Moon,
  RefreshCw,
  Sun,
  TrendingUp,
  Zap,
} from 'lucide-react'

import { CreateRuleForm } from '@/components/CreateRuleForm'
import { EventsTable } from '@/components/EventsTable'
import { RulesTable } from '@/components/RulesTable'
import { Alert, AlertDescription } from '@/components/ui/alert'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from '@/components/ui/card'
import {
  Collapsible,
  CollapsibleContent,
  CollapsibleTrigger,
} from '@/components/ui/collapsible'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Separator } from '@/components/ui/separator'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import {
  type AlertEvent,
  type AlertRule,
  type HealthStatus,
  parseLocaleDecimal,
  stockScoutApi,
} from '@/lib/api'

function useTheme() {
  const [dark, setDark] = useState(() => {
    if (typeof document === 'undefined') return false
    return document.documentElement.classList.contains('dark')
  })

  useEffect(() => {
    const mq = window.matchMedia('(prefers-color-scheme: dark)')
    const onChange = (e: MediaQueryListEvent) => {
      if (!localStorage.getItem('stock-scout-theme')) {
        setDark(e.matches)
        document.documentElement.classList.toggle('dark', e.matches)
        document.documentElement.style.colorScheme = e.matches ? 'dark' : 'light'
      }
    }
    mq.addEventListener('change', onChange)
    return () => mq.removeEventListener('change', onChange)
  }, [])

  const toggle = () => {
    setDark((prev) => {
      const next = !prev
      document.documentElement.classList.toggle('dark', next)
      document.documentElement.style.colorScheme = next ? 'dark' : 'light'
      localStorage.setItem('stock-scout-theme', next ? 'dark' : 'light')
      return next
    })
  }

  return { dark, toggle }
}

export function App() {
  const { dark, toggle: toggleTheme } = useTheme()

  const [health, setHealth] = useState<HealthStatus | null>(null)
  const [rules, setRules] = useState<AlertRule[]>([])
  const [events, setEvents] = useState<AlertEvent[]>([])
  const [totalEvents, setTotalEvents] = useState(0)
  const [loading, setLoading] = useState(true)
  const [refreshing, setRefreshing] = useState(false)

  const [evaluating, setEvaluating] = useState(false)
  const [evalFeedback, setEvalFeedback] = useState<{
    kind: 'success' | 'error'
    text: string
  } | null>(null)

  const [simOpen, setSimOpen] = useState(false)
  const [ovSymbol, setOvSymbol] = useState('')
  const [ovPrice, setOvPrice] = useState('')

  const loadAll = useCallback(async (showSpinner = false) => {
    if (showSpinner) setRefreshing(true)
    try {
      const [h, r, e] = await Promise.allSettled([
        stockScoutApi.getHealth(),
        stockScoutApi.listRules(),
        stockScoutApi.listEvents(50),
      ])
      if (h.status === 'fulfilled') setHealth(h.value)
      if (r.status === 'fulfilled') setRules(r.value)
      if (e.status === 'fulfilled') {
        setEvents(e.value.items)
        setTotalEvents(e.value.total)
      }
    } finally {
      setLoading(false)
      setRefreshing(false)
    }
  }, [])

  useEffect(() => {
    void loadAll()
  }, [loadAll])

  async function runEvaluation(withOverride = false) {
    setEvalFeedback(null)
    let overrides: Record<string, number> | undefined

    if (withOverride) {
      const sym = ovSymbol.trim().toUpperCase()
      const parsed = parseLocaleDecimal(ovPrice)
      if (!sym) {
        setEvalFeedback({ kind: 'error', text: 'Enter a ticker symbol to simulate.' })
        return
      }
      if (!Number.isFinite(parsed) || parsed <= 0) {
        setEvalFeedback({ kind: 'error', text: 'Enter a positive USD price for the override.' })
        return
      }
      overrides = { [sym]: parsed }
    }

    setEvaluating(true)
    try {
      const res = await stockScoutApi.evaluateNow(overrides)
      setEvalFeedback({
        kind: 'success',
        text: `Checked ${res.symbols_checked} symbol(s), evaluated ${res.rules_evaluated} rule(s), and triggered ${res.alerts_triggered} alert(s).`,
      })
      await loadAll()
    } catch (err) {
      setEvalFeedback({
        kind: 'error',
        text: err instanceof Error ? err.message : 'Evaluation failed.',
      })
    } finally {
      setEvaluating(false)
    }
  }

  const armedCount = rules.filter((r) => r.status === 'ARMED').length
  const sentCount = events.filter((e) => e.delivery_status === 'SENT').length
  const isHealthy = health?.status === 'ok'

  return (
    <div className="min-h-screen bg-background text-foreground">
      {/* Header */}
      <header className="sticky top-0 z-30 border-b bg-background/90 backdrop-blur supports-[backdrop-filter]:bg-background/75">
        <div className="mx-auto flex max-w-6xl items-center justify-between gap-4 px-4 py-3.5 sm:px-6">
          <div className="flex items-center gap-3">
            <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-primary text-primary-foreground">
              <TrendingUp className="h-4.5 w-4.5" />
            </div>
            <div>
              <div className="flex items-center gap-2">
                <h1 className="text-base font-semibold tracking-tight sm:text-lg">
                  Stock Scout
                </h1>
                {health && (
                  <span
                    className="inline-flex items-center gap-1.5 text-xs text-muted-foreground"
                    title={`Database: ${health.database} · Cache: ${health.redis}`}
                  >
                    <span
                      className={`h-2 w-2 rounded-full ${
                        isHealthy ? 'bg-emerald-500' : 'bg-amber-500'
                      }`}
                    />
                    <span className="hidden sm:inline">
                      {isHealthy ? 'Live' : 'Degraded'}
                    </span>
                  </span>
                )}
              </div>
              <p className="hidden text-xs text-muted-foreground sm:block">
                Real-time stock price alerts &amp; email notifications
              </p>
            </div>
          </div>

          <div className="flex items-center gap-2">
            <Button
              type="button"
              size="sm"
              onClick={() => runEvaluation(false)}
              disabled={evaluating}
            >
              {evaluating ? (
                <>
                  <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" />
                  Checking...
                </>
              ) : (
                <>
                  <Zap className="mr-1.5 h-3.5 w-3.5" />
                  Check Live Prices
                </>
              )}
            </Button>
            <Button
              type="button"
              variant="outline"
              size="icon"
              className="h-8 w-8"
              onClick={() => loadAll(true)}
              disabled={refreshing}
              aria-label="Refresh rules and events"
              title="Refresh"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${refreshing ? 'animate-spin' : ''}`} />
            </Button>
            <Button
              type="button"
              variant="outline"
              size="icon"
              className="h-8 w-8"
              onClick={toggleTheme}
              aria-label={dark ? 'Switch to light mode' : 'Switch to dark mode'}
              title={dark ? 'Light mode' : 'Dark mode'}
            >
              {dark ? <Sun className="h-3.5 w-3.5" /> : <Moon className="h-3.5 w-3.5" />}
            </Button>
          </div>
        </div>
      </header>

      {/* Main Content */}
      <main className="mx-auto max-w-6xl space-y-6 px-4 py-6 sm:px-6">
        {/* Evaluation feedback banner */}
        <div aria-live="polite" aria-atomic="true">
          {evalFeedback && (
            <Alert variant={evalFeedback.kind === 'error' ? 'destructive' : 'default'}>
              {evalFeedback.kind === 'error' ? (
                <AlertCircle className="h-4 w-4" />
              ) : (
                <CheckCircle2 className="h-4 w-4 text-emerald-600 dark:text-emerald-400" />
              )}
              <AlertDescription>{evalFeedback.text}</AlertDescription>
            </Alert>
          )}
        </div>

        {/* Summary Metrics */}
        <section aria-label="Overview metrics" className="grid grid-cols-1 gap-4 sm:grid-cols-3">
          <Card>
            <CardContent className="flex items-center justify-between pt-5">
              <div>
                <p className="text-xs font-medium text-muted-foreground">Armed Rules</p>
                <p className="mt-1 font-mono text-2xl font-semibold tracking-tight">
                  {armedCount}
                  <span className="ml-1.5 text-sm font-normal text-muted-foreground">
                    / {rules.length}
                  </span>
                </p>
              </div>
              <div className="flex h-9 w-9 items-center justify-center rounded-md bg-muted text-muted-foreground">
                <Bell className="h-4 w-4" />
              </div>
            </CardContent>
          </Card>

          <Card>
            <CardContent className="flex items-center justify-between pt-5">
              <div>
                <p className="text-xs font-medium text-muted-foreground">Alerts Triggered</p>
                <p className="mt-1 font-mono text-2xl font-semibold tracking-tight">
                  {totalEvents}
                  <span className="ml-1.5 text-sm font-normal text-muted-foreground">
                    ({sentCount} sent)
                  </span>
                </p>
              </div>
              <div className="flex h-9 w-9 items-center justify-center rounded-md bg-muted text-muted-foreground">
                <Activity className="h-4 w-4" />
              </div>
            </CardContent>
          </Card>

          <Card>
            <CardContent className="flex items-center justify-between pt-5">
              <div>
                <p className="text-xs font-medium text-muted-foreground">Market Quote Feed</p>
                <p className="mt-1 text-lg font-semibold tracking-tight">Yahoo Finance</p>
              </div>
              <Badge variant="secondary" className="font-mono text-xs">
                Real-time
              </Badge>
            </CardContent>
          </Card>
        </section>

        {/* Primary Workspace Grid */}
        <div className="grid grid-cols-1 items-start gap-6 lg:grid-cols-[370px_1fr]">
          {/* Left: Create Rule + Optional Simulator */}
          <div className="space-y-4">
            <CreateRuleForm onCreated={() => loadAll()} />

            <Collapsible open={simOpen} onOpenChange={setSimOpen}>
              <Card>
                <CollapsibleTrigger asChild>
                  <button
                    type="button"
                    className="flex w-full items-center justify-between px-6 py-4 text-left text-sm font-medium text-muted-foreground transition-colors hover:text-foreground"
                  >
                    <span>Test with simulated price</span>
                    <ChevronDown
                      className={`h-4 w-4 transition-transform ${simOpen ? 'rotate-180' : ''}`}
                    />
                  </button>
                </CollapsibleTrigger>
                <CollapsibleContent>
                  <Separator />
                  <CardContent className="space-y-3 pt-4">
                    <p className="text-xs text-muted-foreground">
                      Optional developer test: run one evaluation cycle using a custom price instead
                      of the live Yahoo Finance quote.
                    </p>
                    <div className="grid grid-cols-2 gap-2.5">
                      <div className="space-y-1">
                        <Label htmlFor="sim-symbol" className="text-xs">
                          Symbol
                        </Label>
                        <Input
                          id="sim-symbol"
                          value={ovSymbol}
                          onChange={(e) => setOvSymbol(e.target.value.toUpperCase())}
                          placeholder="AAPL"
                          className="font-mono uppercase"
                        />
                      </div>
                      <div className="space-y-1">
                        <Label htmlFor="sim-price" className="text-xs">
                          Price ($ USD)
                        </Label>
                        <Input
                          id="sim-price"
                          type="text"
                          inputMode="decimal"
                          value={ovPrice}
                          onChange={(e) => setOvPrice(e.target.value)}
                          placeholder="350.00"
                          className="font-mono"
                        />
                      </div>
                    </div>
                    <Button
                      type="button"
                      variant="secondary"
                      className="w-full"
                      disabled={evaluating}
                      onClick={() => runEvaluation(true)}
                    >
                      Run Simulated Check
                    </Button>
                  </CardContent>
                </CollapsibleContent>
              </Card>
            </Collapsible>
          </div>

          {/* Right: Rules & Alert History Tabs */}
          <Card>
            <CardHeader className="pb-3">
              <CardTitle className="text-base font-semibold tracking-tight">
                Monitoring &amp; Activity
              </CardTitle>
              <CardDescription>
                Manage your active rules or review triggered alert notifications.
              </CardDescription>
            </CardHeader>
            <CardContent>
              <Tabs defaultValue="rules" className="space-y-4">
                <TabsList className="grid w-full grid-cols-2 sm:w-auto sm:inline-grid">
                  <TabsTrigger value="rules" className="gap-2">
                    Alert Rules
                    <Badge variant="secondary" className="h-5 px-1.5 font-mono text-[11px]">
                      {rules.length}
                    </Badge>
                  </TabsTrigger>
                  <TabsTrigger value="events" className="gap-2">
                    Alert History
                    <Badge variant="secondary" className="h-5 px-1.5 font-mono text-[11px]">
                      {totalEvents}
                    </Badge>
                  </TabsTrigger>
                </TabsList>

                <TabsContent value="rules" className="mt-0">
                  <RulesTable rules={rules} loading={loading} onChanged={() => loadAll()} />
                </TabsContent>

                <TabsContent value="events" className="mt-0">
                  <EventsTable events={events} loading={loading} />
                </TabsContent>
              </Tabs>
            </CardContent>
          </Card>
        </div>
      </main>

      {/* Discreet Developer Footer */}
      <footer className="mt-12 border-t">
        <div className="mx-auto flex max-w-6xl flex-wrap items-center justify-between gap-2 px-4 py-4 text-xs text-muted-foreground sm:px-6">
          <span>Stock Scout · Live market monitoring</span>
          <div className="flex items-center gap-4">
            <a href="/docs" className="transition-colors hover:text-foreground">
              Developer API Docs
            </a>
            <a href="/health" className="transition-colors hover:text-foreground">
              System Status
            </a>
          </div>
        </div>
      </footer>
    </div>
  )
}

export default App
