from collections.abc import Callable
from uuid import UUID

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Response, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db import get_db
from app.domain.evaluator import RuleStatus, RuleType
from app.models import AlertEvent, AlertRule, DeliveryStatus
from app.schemas import (
    AlertEventRead,
    AlertRuleCreate,
    AlertRuleRead,
    AlertRuleUpdate,
    EvaluateNowRequest,
    EvaluateNowResponse,
    PaginatedAlertEvents,
)
from app.workers.tasks import run_evaluation_cycle

router = APIRouter(prefix="/api/v1")


def get_evaluation_runner() -> Callable[..., dict[str, object]]:
    """Return a callable that executes one poll-and-evaluate cycle."""
    return run_evaluation_cycle


def _normalize_symbol_filter(symbol: str) -> str:
    normalized = symbol.strip().upper()
    if not normalized:
        raise HTTPException(
            status_code=422,
            detail="symbol query parameter cannot be blank",
        )
    return normalized


@router.post(
    "/rules",
    response_model=AlertRuleRead,
    status_code=status.HTTP_201_CREATED,
    tags=["rules"],
)
def create_rule(
    payload: AlertRuleCreate,
    db: Session = Depends(get_db),
) -> AlertRule:
    """Create a new stock price alert rule."""
    rule = AlertRule(
        email=str(payload.email),
        symbol=payload.symbol,
        rule_type=payload.rule_type,
        threshold_value=payload.threshold_value,
        window_minutes=payload.window_minutes,
        cooldown_minutes=payload.cooldown_minutes,
        status=RuleStatus.ARMED,
    )
    db.add(rule)
    db.commit()
    db.refresh(rule)
    return rule


@router.get(
    "/rules",
    response_model=list[AlertRuleRead],
    tags=["rules"],
)
def list_rules(
    symbol: str | None = Query(default=None, min_length=1, max_length=16),
    rule_status: RuleStatus | None = Query(default=None, alias="status"),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> list[AlertRule]:
    """List alert rules with optional symbol and status filtering."""
    stmt = select(AlertRule).order_by(AlertRule.created_at.desc())
    if symbol is not None:
        stmt = stmt.where(AlertRule.symbol == _normalize_symbol_filter(symbol))
    if rule_status is not None:
        stmt = stmt.where(AlertRule.status == rule_status)
    stmt = stmt.offset(offset).limit(limit)
    return list(db.scalars(stmt).all())


@router.get(
    "/rules/{rule_id}",
    response_model=AlertRuleRead,
    tags=["rules"],
)
def get_rule(
    rule_id: UUID,
    db: Session = Depends(get_db),
) -> AlertRule:
    """Fetch a single alert rule by ID."""
    rule = db.get(AlertRule, rule_id)
    if rule is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Alert rule {rule_id} not found",
        )
    return rule


@router.patch(
    "/rules/{rule_id}",
    response_model=AlertRuleRead,
    tags=["rules"],
)
def update_rule(
    rule_id: UUID,
    payload: AlertRuleUpdate,
    db: Session = Depends(get_db),
) -> AlertRule:
    """Update threshold, window, cooldown, or pause/resume an alert rule."""
    rule = db.get(AlertRule, rule_id)
    if rule is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Alert rule {rule_id} not found",
        )

    is_pct_rule = rule.rule_type in (RuleType.PCT_CHANGE_UP, RuleType.PCT_CHANGE_DOWN)
    if payload.window_minutes is not None and not is_pct_rule:
        raise HTTPException(
            status_code=422,
            detail="window_minutes is only applicable to percentage change rules",
        )

    if payload.threshold_value is not None:
        rule.threshold_value = payload.threshold_value
    if payload.window_minutes is not None:
        rule.window_minutes = payload.window_minutes
    if payload.cooldown_minutes is not None:
        rule.cooldown_minutes = payload.cooldown_minutes
    if payload.status is not None:
        rule.status = payload.status
        if payload.status == RuleStatus.ARMED:
            rule.cooldown_until = None

    db.commit()
    db.refresh(rule)
    return rule


@router.delete(
    "/rules/{rule_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    tags=["rules"],
)
def delete_rule(
    rule_id: UUID,
    db: Session = Depends(get_db),
) -> Response:
    """Delete an alert rule and cascade-delete its triggered events."""
    rule = db.get(AlertRule, rule_id)
    if rule is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Alert rule {rule_id} not found",
        )
    db.delete(rule)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/events",
    response_model=PaginatedAlertEvents,
    tags=["events"],
)
def list_events(
    symbol: str | None = Query(default=None, min_length=1, max_length=16),
    rule_id: UUID | None = Query(default=None),
    delivery_status: DeliveryStatus | None = Query(default=None),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> PaginatedAlertEvents:
    """List triggered alert history paginated, newest first."""
    base_stmt = select(AlertEvent)
    count_stmt = select(func.count(AlertEvent.id))

    if symbol is not None:
        normalized = _normalize_symbol_filter(symbol)
        base_stmt = base_stmt.where(AlertEvent.symbol == normalized)
        count_stmt = count_stmt.where(AlertEvent.symbol == normalized)
    if rule_id is not None:
        base_stmt = base_stmt.where(AlertEvent.rule_id == rule_id)
        count_stmt = count_stmt.where(AlertEvent.rule_id == rule_id)
    if delivery_status is not None:
        base_stmt = base_stmt.where(AlertEvent.delivery_status == delivery_status)
        count_stmt = count_stmt.where(AlertEvent.delivery_status == delivery_status)

    total = int(db.scalar(count_stmt) or 0)
    rows = list(
        db.scalars(
            base_stmt.order_by(AlertEvent.triggered_at.desc()).offset(offset).limit(limit)
        ).all()
    )
    items = [AlertEventRead.model_validate(row) for row in rows]
    return PaginatedAlertEvents(items=items, total=total, limit=limit, offset=offset)


@router.post(
    "/dev/evaluate-now",
    response_model=EvaluateNowResponse,
    tags=["dev"],
)
def evaluate_now(
    payload: EvaluateNowRequest | None = Body(default=None),
    runner: Callable[..., dict[str, object]] = Depends(get_evaluation_runner),
) -> EvaluateNowResponse:
    """Manually trigger a poll and alert evaluation cycle for testing and demos."""
    if payload is not None and payload.price_overrides is not None:
        summary = runner(price_overrides=payload.price_overrides)
    else:
        summary = runner()
    return EvaluateNowResponse(
        symbols_checked=int(summary["symbols_checked"]),
        skipped_symbols=int(summary["skipped_symbols"]),
        rules_evaluated=int(summary["rules_evaluated"]),
        alerts_triggered=int(summary["alerts_triggered"]),
        event_ids=[UUID(eid) for eid in summary["event_ids"]],
    )


@router.get("/quote/{symbol}", tags=["rules"])
def get_live_quote(symbol: str) -> dict[str, object]:
    """Fetch the current live market price for a stock symbol."""
    from app.config import get_settings
    from app.services.market_data import build_market_data_provider

    normalized = _normalize_symbol_filter(symbol)
    settings = get_settings()
    provider = build_market_data_provider(settings)
    price = provider.get_quote(normalized)
    if price is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Could not fetch live market price for symbol '{normalized}'",
        )
    return {
        "symbol": normalized,
        "price": float(price),
        "provider": settings.market_data_provider,
    }
