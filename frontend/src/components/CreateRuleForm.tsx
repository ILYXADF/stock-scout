import { useEffect, useId, useRef, useState } from 'react'
import { AlertCircle, CheckCircle2, Loader2, Plus, TrendingDown, TrendingUp } from 'lucide-react'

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
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import {
  type LiveQuote,
  type RuleType,
  parseLocaleDecimal,
  stockScoutApi,
} from '@/lib/api'

const QUICK_TICKERS = ['AAPL', 'NVDA', 'TSLA', 'MSFT', 'GOOGL', 'SPY'] as const

const RULE_OPTIONS: { value: RuleType; label: string; hint: string }[] = [
  { value: 'PRICE_ABOVE', label: 'Price rises above ($)', hint: 'Triggers when price >= target' },
  { value: 'PRICE_BELOW', label: 'Price drops below ($)', hint: 'Triggers when price <= target' },
  { value: 'PCT_CHANGE_UP', label: 'Surges by (%)', hint: 'Rolling % gain over window' },
  { value: 'PCT_CHANGE_DOWN', label: 'Drops by (%)', hint: 'Rolling % drop over window' },
]

interface FieldErrors {
  symbol?: string
  email?: string
  threshold?: string
  cooldown?: string
  windowMinutes?: string
}

interface CreateRuleFormProps {
  onCreated: () => Promise<void> | void
}

export function CreateRuleForm({ onCreated }: CreateRuleFormProps) {
  const formHeadingId = useId()
  const [symbol, setSymbol] = useState('AAPL')
  const [email, setEmail] = useState('')
  const [ruleType, setRuleType] = useState<RuleType>('PRICE_ABOVE')
  const [threshold, setThreshold] = useState('200.00')
  const [cooldown, setCooldown] = useState('60')
  const [windowMinutes, setWindowMinutes] = useState('60')

  const [quote, setQuote] = useState<LiveQuote | null>(null)
  const [quoteLoading, setQuoteLoading] = useState(false)
  const [quoteError, setQuoteError] = useState<string | null>(null)

  const [errors, setErrors] = useState<FieldErrors>({})
  const [submitting, setSubmitting] = useState(false)
  const [feedback, setFeedback] = useState<{ kind: 'success' | 'error'; text: string } | null>(null)

  const symbolRef = useRef<HTMLInputElement>(null)
  const emailRef = useRef<HTMLInputElement>(null)
  const thresholdRef = useRef<HTMLInputElement>(null)

  const isPct = ruleType === 'PCT_CHANGE_UP' || ruleType === 'PCT_CHANGE_DOWN'

  useEffect(() => {
    const trimmed = symbol.trim().toUpperCase()
    if (!trimmed) {
      setQuote(null)
      setQuoteError(null)
      return
    }
    let cancelled = false
    const timer = window.setTimeout(async () => {
      setQuoteLoading(true)
      setQuoteError(null)
      try {
        const res = await stockScoutApi.getLiveQuote(trimmed)
        if (!cancelled) {
          setQuote(res)
        }
      } catch {
        if (!cancelled) {
          setQuote(null)
          setQuoteError('No live quote found')
        }
      } finally {
        if (!cancelled) setQuoteLoading(false)
      }
    }, 350)

    return () => {
      cancelled = true
      window.clearTimeout(timer)
    }
  }, [symbol])

  function validateField(name: keyof FieldErrors): string | undefined {
    if (name === 'symbol') {
      const clean = symbol.trim().toUpperCase()
      if (!clean) return 'Enter a ticker symbol (e.g. AAPL).'
      if (!/^[A-Z0-9.-]{1,16}$/.test(clean)) return 'Use 1–16 letters, digits, dots, or hyphens.'
    }
    if (name === 'email') {
      const clean = email.trim()
      if (!clean) return 'Enter an alert email address.'
      if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(clean)) return 'Enter a valid email address.'
    }
    if (name === 'threshold') {
      const parsed = parseLocaleDecimal(threshold)
      if (!Number.isFinite(parsed) || parsed <= 0) {
        return isPct
          ? 'Enter a positive percentage (e.g. 5 or 2.5).'
          : 'Enter a positive USD price (e.g. 150 or 345.50).'
      }
    }
    if (name === 'cooldown') {
      const parsed = Number(cooldown)
      if (!Number.isInteger(parsed) || parsed < 0 || parsed > 43200) {
        return 'Cooldown must be between 0 and 43,200 minutes.'
      }
    }
    if (name === 'windowMinutes' && isPct) {
      const parsed = Number(windowMinutes)
      if (!Number.isInteger(parsed) || parsed < 1 || parsed > 43200) {
        return 'Window must be between 1 and 43,200 minutes.'
      }
    }
    return undefined
  }

  function handleBlur(name: keyof FieldErrors) {
    const err = validateField(name)
    setErrors((prev) => ({ ...prev, [name]: err }))
  }

  function clearError(name: keyof FieldErrors) {
    setErrors((prev) => (prev[name] ? { ...prev, [name]: undefined } : prev))
  }

  function handleSelectTicker(ticker: string) {
    setSymbol(ticker)
    clearError('symbol')
    setFeedback(null)
  }

  function applyLivePriceSuggestion() {
    if (!quote || isPct) return
    const suggested =
      ruleType === 'PRICE_ABOVE' ? quote.price * 1.02 : Math.max(0.01, quote.price * 0.98)
    setThreshold(suggested.toFixed(2))
    clearError('threshold')
  }

  async function handleSubmit(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault()
    setFeedback(null)

    const nextErrors: FieldErrors = {
      symbol: validateField('symbol'),
      email: validateField('email'),
      threshold: validateField('threshold'),
      cooldown: validateField('cooldown'),
      windowMinutes: isPct ? validateField('windowMinutes') : undefined,
    }
    setErrors(nextErrors)

    if (nextErrors.symbol) {
      symbolRef.current?.focus()
      return
    }
    if (nextErrors.email) {
      emailRef.current?.focus()
      return
    }
    if (nextErrors.threshold) {
      thresholdRef.current?.focus()
      return
    }
    if (nextErrors.cooldown || nextErrors.windowMinutes) {
      return
    }

    const parsedThreshold = parseLocaleDecimal(threshold)
    setSubmitting(true)
    try {
      const created = await stockScoutApi.createRule({
        symbol: symbol.trim().toUpperCase(),
        email: email.trim(),
        rule_type: ruleType,
        threshold_value: parsedThreshold,
        cooldown_minutes: Number(cooldown),
        ...(isPct ? { window_minutes: Number(windowMinutes) } : {}),
      })
      const unitLabel = isPct ? `${parsedThreshold}%` : `$${parsedThreshold.toFixed(2)}`
      setFeedback({
        kind: 'success',
        text: `Alert armed for ${created.symbol} (${unitLabel}).`,
      })
      await onCreated()
    } catch (err) {
      setFeedback({
        kind: 'error',
        text: err instanceof Error ? err.message : 'Failed to create alert rule.',
      })
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <Card>
      <CardHeader className="pb-4">
        <CardTitle id={formHeadingId} className="text-base font-semibold tracking-tight">
          New Price Alert
        </CardTitle>
        <CardDescription>
          Watch a live ticker and get notified when your price target is reached.
        </CardDescription>
      </CardHeader>
      <CardContent>
        <form
          onSubmit={handleSubmit}
          aria-labelledby={formHeadingId}
          noValidate
          className="space-y-4"
        >
          {/* Ticker Symbol */}
          <div className="space-y-2">
            <div className="flex items-center justify-between gap-2">
              <Label htmlFor="rule-symbol">Ticker Symbol</Label>
              <div className="flex items-center gap-1.5 text-xs">
                {quoteLoading ? (
                  <span className="inline-flex items-center gap-1 text-muted-foreground">
                    <Loader2 className="h-3 w-3 animate-spin" />
                    Fetching live...
                  </span>
                ) : quote ? (
                  <Badge variant="secondary" className="font-mono text-xs font-medium">
                    Live: ${quote.price.toFixed(2)}
                  </Badge>
                ) : quoteError ? (
                  <span className="text-destructive">{quoteError}</span>
                ) : null}
              </div>
            </div>
            <Input
              ref={symbolRef}
              id="rule-symbol"
              name="symbol"
              value={symbol}
              onChange={(e) => {
                setSymbol(e.target.value.toUpperCase())
                clearError('symbol')
              }}
              onBlur={() => handleBlur('symbol')}
              placeholder="AAPL"
              autoComplete="off"
              autoCorrect="off"
              autoCapitalize="characters"
              spellCheck={false}
              enterKeyHint="next"
              aria-invalid={Boolean(errors.symbol)}
              aria-describedby={errors.symbol ? 'rule-symbol-error' : undefined}
              className="font-mono uppercase"
              required
            />
            <div className="flex flex-wrap gap-1.5" role="group" aria-label="Popular tickers">
              {QUICK_TICKERS.map((ticker) => (
                <button
                  key={ticker}
                  type="button"
                  onClick={() => handleSelectTicker(ticker)}
                  className={`rounded-md border px-2 py-0.5 font-mono text-xs transition-colors ${
                    symbol.trim().toUpperCase() === ticker
                      ? 'border-primary bg-primary text-primary-foreground'
                      : 'border-border bg-muted/50 text-muted-foreground hover:bg-accent hover:text-accent-foreground'
                  }`}
                >
                  {ticker}
                </button>
              ))}
            </div>
            {errors.symbol && (
              <p id="rule-symbol-error" className="text-xs text-destructive">
                {errors.symbol}
              </p>
            )}
          </div>

          {/* Alert Email */}
          <div className="space-y-1.5">
            <Label htmlFor="rule-email">Alert Email</Label>
            <Input
              ref={emailRef}
              id="rule-email"
              name="email"
              type="email"
              value={email}
              onChange={(e) => {
                setEmail(e.target.value)
                clearError('email')
              }}
              onBlur={() => handleBlur('email')}
              placeholder="you@example.com"
              autoComplete="email"
              autoCorrect="off"
              autoCapitalize="none"
              spellCheck={false}
              enterKeyHint="next"
              aria-invalid={Boolean(errors.email)}
              aria-describedby={errors.email ? 'rule-email-error' : undefined}
              required
            />
            {errors.email && (
              <p id="rule-email-error" className="text-xs text-destructive">
                {errors.email}
              </p>
            )}
          </div>

          {/* Condition Select */}
          <div className="space-y-1.5">
            <Label htmlFor="rule-type-trigger">Trigger Condition</Label>
            <Select
              value={ruleType}
              onValueChange={(val) => {
                setRuleType(val as RuleType)
                clearError('threshold')
              }}
            >
              <SelectTrigger id="rule-type-trigger" className="w-full">
                <SelectValue placeholder="Choose condition" />
              </SelectTrigger>
              <SelectContent>
                {RULE_OPTIONS.map((opt) => (
                  <SelectItem key={opt.value} value={opt.value}>
                    <span className="inline-flex items-center gap-2">
                      {opt.value.includes('ABOVE') || opt.value.includes('UP') ? (
                        <TrendingUp className="h-3.5 w-3.5 text-emerald-600 dark:text-emerald-400" />
                      ) : (
                        <TrendingDown className="h-3.5 w-3.5 text-rose-600 dark:text-rose-400" />
                      )}
                      {opt.label}
                    </span>
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>

          {/* Threshold + Cooldown */}
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div className="space-y-1.5">
              <div className="flex items-center justify-between gap-1">
                <Label htmlFor="rule-threshold">
                  {isPct ? 'Move (%)' : 'Target ($ USD)'}
                </Label>
                {quote && !isPct && (
                  <button
                    type="button"
                    onClick={applyLivePriceSuggestion}
                    className="text-[11px] font-medium text-muted-foreground underline-offset-2 hover:text-foreground hover:underline"
                  >
                    {ruleType === 'PRICE_ABOVE' ? '+2% live' : '-2% live'}
                  </button>
                )}
              </div>
              <Input
                ref={thresholdRef}
                id="rule-threshold"
                name="threshold_value"
                type="text"
                inputMode="decimal"
                value={threshold}
                onChange={(e) => {
                  setThreshold(e.target.value)
                  clearError('threshold')
                }}
                onBlur={() => handleBlur('threshold')}
                placeholder={isPct ? '5.0' : '200.00'}
                enterKeyHint="next"
                aria-invalid={Boolean(errors.threshold)}
                aria-describedby={errors.threshold ? 'rule-threshold-error' : undefined}
                className="font-mono"
                required
              />
              {errors.threshold && (
                <p id="rule-threshold-error" className="text-xs text-destructive">
                  {errors.threshold}
                </p>
              )}
            </div>

            <div className="space-y-1.5">
              <Label htmlFor="rule-cooldown">Cooldown (min)</Label>
              <Input
                id="rule-cooldown"
                name="cooldown_minutes"
                type="text"
                inputMode="numeric"
                value={cooldown}
                onChange={(e) => {
                  setCooldown(e.target.value)
                  clearError('cooldown')
                }}
                onBlur={() => handleBlur('cooldown')}
                placeholder="60"
                enterKeyHint="done"
                aria-invalid={Boolean(errors.cooldown)}
                aria-describedby={errors.cooldown ? 'rule-cooldown-error' : undefined}
                className="font-mono"
                required
              />
              {errors.cooldown && (
                <p id="rule-cooldown-error" className="text-xs text-destructive">
                  {errors.cooldown}
                </p>
              )}
            </div>
          </div>

          {isPct && (
            <div className="space-y-1.5">
              <Label htmlFor="rule-window">Rolling Window (minutes)</Label>
              <Input
                id="rule-window"
                name="window_minutes"
                type="text"
                inputMode="numeric"
                value={windowMinutes}
                onChange={(e) => {
                  setWindowMinutes(e.target.value)
                  clearError('windowMinutes')
                }}
                onBlur={() => handleBlur('windowMinutes')}
                placeholder="60"
                aria-invalid={Boolean(errors.windowMinutes)}
                aria-describedby={errors.windowMinutes ? 'rule-window-error' : undefined}
                className="font-mono"
                required
              />
              {errors.windowMinutes && (
                <p id="rule-window-error" className="text-xs text-destructive">
                  {errors.windowMinutes}
                </p>
              )}
            </div>
          )}

          <Button type="submit" className="w-full" disabled={submitting}>
            {submitting ? (
              <>
                <Loader2 className="mr-2 h-4 w-4 animate-spin" />
                Creating Alert...
              </>
            ) : (
              <>
                <Plus className="mr-2 h-4 w-4" />
                Create Alert Rule
              </>
            )}
          </Button>

          <div aria-live="polite" aria-atomic="true">
            {feedback && (
              <Alert variant={feedback.kind === 'error' ? 'destructive' : 'default'}>
                {feedback.kind === 'error' ? (
                  <AlertCircle className="h-4 w-4" />
                ) : (
                  <CheckCircle2 className="h-4 w-4 text-emerald-600 dark:text-emerald-400" />
                )}
                <AlertDescription>{feedback.text}</AlertDescription>
              </Alert>
            )}
          </div>
        </form>
      </CardContent>
    </Card>
  )
}
