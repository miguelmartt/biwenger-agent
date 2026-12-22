"""Lógica de negocio de alto nivel, compartida por los avisos automáticos (scheduler) y los
comandos interactivos de Telegram: ambos usan exactamente lo mismo, sin duplicar código.

Un módulo por responsabilidad; desde fuera se usa siempre `core.services`:
  squad     plantilla y mercado libre        market    chollos, cláusulas, ventas y economía
  lineup    once, capitán y auto-alineación  rivals    rivales, diferenciales y resumen diario
  fixtures  calendario de próximas jornadas  rounds    quiniela, predicciones y resumen de jornada
"""
from __future__ import annotations

from core.services.fixtures import (
    RUN_SENSITIVITY,
    _difficulty_emoji,
    fixture_calendar_message,
    _run_factor,
    _run_rating,
    _safe_team_fixtures,
)
from core.services.lineup import (
    DIFF_CAPTAIN_WEIGHT,
    auto_set_lineup,
    best_captain,
    lineup_message,
)
from core.services.market import (
    ALERT_MIN_EXPECTED,
    ALERT_MIN_VALUE,
    AUTO_CLAUSE_DAY_KEY,
    CLAUSE_RISK_RATIO,
    SELL_ALERT_MIN_URGENCY,
    auto_raise_clauses,
    bargain_alerts,
    clause_opportunities,
    clause_risks,
    economy_message,
    economy_report,
    optimize_squad,
    sell_recommendations,
    sell_timing_alerts,
    sell_timing_message,
)
from core.services.rivals import (
    DIFFERENTIAL_MIN_POINTS,
    MIN_POINTS_TO_PROTECT,
    collect_rival_moves,
    daily_digest,
    differentials_message,
    _league_ownership_counts,
    refresh_daily_analysis,
    rival_moves,
    _safe_ownership_counts,
)
from core.services.rounds import (
    learn_from_round,
    postmatch_message,
    quiniela_message,
    save_predictions_for_round,
)
from core.services.squad import (
    _attach_price_history,
    _enrich,
    enriched_squad,
    _fmt,
    free_market_players,
    snapshot_players,
    squad_message,
)

__all__ = [
    "ALERT_MIN_EXPECTED",
    "ALERT_MIN_VALUE",
    "AUTO_CLAUSE_DAY_KEY",
    "CLAUSE_RISK_RATIO",
    "DIFF_CAPTAIN_WEIGHT",
    "DIFFERENTIAL_MIN_POINTS",
    "MIN_POINTS_TO_PROTECT",
    "RUN_SENSITIVITY",
    "SELL_ALERT_MIN_URGENCY",
    "_attach_price_history",
    "auto_raise_clauses",
    "auto_set_lineup",
    "bargain_alerts",
    "best_captain",
    "clause_opportunities",
    "clause_risks",
    "collect_rival_moves",
    "daily_digest",
    "differentials_message",
    "_difficulty_emoji",
    "economy_message",
    "economy_report",
    "_enrich",
    "enriched_squad",
    "fixture_calendar_message",
    "_fmt",
    "free_market_players",
    "_league_ownership_counts",
    "learn_from_round",
    "lineup_message",
    "optimize_squad",
    "postmatch_message",
    "quiniela_message",
    "refresh_daily_analysis",
    "rival_moves",
    "_run_factor",
    "_run_rating",
    "_safe_ownership_counts",
    "_safe_team_fixtures",
    "save_predictions_for_round",
    "sell_recommendations",
    "sell_timing_alerts",
    "sell_timing_message",
    "snapshot_players",
    "squad_message",
]
