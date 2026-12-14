# app/crud/dashboard_detail.py

from sqlalchemy.orm import Session, joinedload
from sqlalchemy import func, cast, String, extract, or_
from typing import Optional, List
from datetime import date
import math

from app.models.application_logs import ApplicationLogs
from app.models.main_db import MainDB
from app.schemas.dashboard_detail import MetricDetailResponse, ApplicationLogDetail
from app.crud.dashboard_filters import apply_counting_filters

# ─────────────────────────────────────────────────────────
# Internal helpers
# ─────────────────────────────────────────────────────────


def _base_query(db, user_id, date_from, date_to, metric: str = "received"):
    q = (
        db.query(ApplicationLogs)
        .join(MainDB, ApplicationLogs.main_db_id == MainDB.DB_ID)
        .options(joinedload(ApplicationLogs.main_db))
    )
    q = apply_counting_filters(q, user_id)

    date_col = (
        ApplicationLogs.accomplished_date
        if metric == "completed"
        else ApplicationLogs.start_date
    )
    if date_from:
        q = q.filter(func.date(date_col) >= date_from)
    if date_to:
        q = q.filter(func.date(date_col) <= date_to)
    return q


def _apply_metric_filter(q, metric: str):
    """Narrow the base query to only rows matching the requested KPI."""
    if metric == "completed":
        q = q.filter(ApplicationLogs.application_status == "COMPLETED")
    elif metric == "on_process":
        q = q.filter(
            ApplicationLogs.application_status == "IN PROGRESS",
            ApplicationLogs.del_thread == "Open",
        )
    # "received" -> no additional filter
    return q


def _to_date(value):
    """Safely coerce a datetime or date value to a plain date (or None)."""
    if value is None:
        return None
    if hasattr(value, "date"):  # datetime -> date
        return value.date()
    return value  # already a date


def _row_to_detail(row: ApplicationLogs) -> ApplicationLogDetail:
    """Map ORM row (with joined main_db) -> Pydantic schema."""
    main = row.main_db  # eager-loaded via joinedload

    return ApplicationLogDetail(
        log_id=row.id,
        # ── from MainDB ──────────────────────────────────────────────
        dtn=str(main.DB_DTN) if main and main.DB_DTN is not None else None,
        lto_company=main.DB_EST_LTO_COMP if main else None,
        lto_address=main.DB_EST_LTO_ADD if main else None,
        lto_email=main.DB_EST_EADD if main else None,
        brand_name=main.DB_PROD_BR_NAME if main else None,
        generic_name=main.DB_PROD_GEN_NAME if main else None,
        secpa=main.DB_SECPA if main else None,
        app_type=main.DB_APP_TYPE if main else None,
        reg_no=main.DB_REG_NO if main else None,
        atta_released=main.DB_ATTA_RELEASED if main else None,
        type_doc_released=main.DB_TYPE_DOC_RELEASED if main else None,
        # ── correction/reconstruction fields ────────────────────────
        old_rsn=main.DB_OLD_RSN if main else None,
        entry_type=main.DB_ENTRY_TYPE if main else None,
        subject=main.DB_SUBJECT if main else None,
        date_received_fdac=(
            str(main.DB_LTR_DATE_RECEIVED_FDAC)
            if main and main.DB_LTR_DATE_RECEIVED_FDAC is not None
            else None
        ),
        evaluator=main.DB_EVAL if main else None,
        date_received_cent=(
            str(main.DB_DATE_RECEIVED_CENT)
            if main and main.DB_DATE_RECEIVED_CENT is not None
            else None
        ),
        # ── from ApplicationLogs ────────────────────────────────────
        application_status=row.application_status,
        del_thread=row.del_thread,
        app_step=row.application_step,
        start_date=row.start_date,
        end_date=row.accomplished_date,
        user_name=row.user_name,
    )


# ─────────────────────────────────────────────────────────
# Public function
# ─────────────────────────────────────────────────────────
def get_metric_detail(
    db: Session,
    user_id: int,
    username: str,  # display only (response payload)
    metric: str,
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    accomplished_date_from: Optional[date] = None,
    accomplished_date_to: Optional[date] = None,
    app_step: Optional[str] = None,
    dtn: Optional[str] = None,
    received_cent_year: Optional[int] = None,
    processing_type: Optional[str] = None,
    entry_types: Optional[List[str]] = None,
    sort_by: Optional[str] = None,
    sort_dir: str = "asc",
    page: int = 1,
    page_size: int = 10,
) -> MetricDetailResponse:
    """
    Return paginated application log rows for the requested KPI metric.
    """
    if metric not in ("received", "completed", "on_process"):
        raise ValueError(
            f"Unknown metric '{metric}'. Use: received | completed | on_process"
        )

    page = max(1, page)
    page_size = max(1, min(500, page_size))

    q = _base_query(db, user_id, date_from, date_to, metric)
    q = _apply_metric_filter(q, metric)

    # ── Accomplished date filter ─────────────────────────────────────────────
    if accomplished_date_from:
        q = q.filter(ApplicationLogs.accomplished_date >= accomplished_date_from)
    if accomplished_date_to:
        q = q.filter(
            func.date(ApplicationLogs.accomplished_date) <= accomplished_date_to
        )

    # ── Step filter ──────────────────────────────────────────────────────────
    if app_step:
        q = q.filter(ApplicationLogs.application_step == app_step)
    # ── Year of date received at central (In Progress by Year card) ─────────
    if received_cent_year:
        q = q.filter(
            extract("year", MainDB.DB_DATE_RECEIVED_CENT) == received_cent_year
        )

    # ── Processing type filter (Processing Type card) ───────────────────────
    if processing_type:
        wanted_type = processing_type.strip().upper()
        if wanted_type == "UNSPECIFIED":
            q = q.filter(
                or_(
                    MainDB.DB_PROCESSING_TYPE.is_(None),
                    func.trim(MainDB.DB_PROCESSING_TYPE) == "",
                )
            )
        else:
            q = q.filter(
                func.upper(func.trim(MainDB.DB_PROCESSING_TYPE)) == wanted_type
            )

    # ── Entry type filter (multi-select) ────────────────────────────────────
    # ORIGINAL also matches records with no entry type (NULL / blank).
    if entry_types:
        wanted = [t.strip().upper() for t in entry_types if t and t.strip()]
        if wanted:
            cond = func.upper(func.trim(MainDB.DB_ENTRY_TYPE)).in_(wanted)
            if "ORIGINAL" in wanted:
                cond = or_(
                    cond,
                    MainDB.DB_ENTRY_TYPE.is_(None),
                    func.trim(MainDB.DB_ENTRY_TYPE) == "",
                )
            q = q.filter(cond)

    # ── DTN filter ──────────────────────────────────────────────────────────
    if dtn:
        q = q.filter(cast(MainDB.DB_DTN, String).contains(dtn))

    # DB_DTN is stored as an int in format YYYYMMDDHHMMSS, so a plain
    # numeric ORDER BY already gives correct chronological ordering.
    if sort_by == "dtn":
        order_col = MainDB.DB_DTN
        q = q.order_by(order_col.asc() if sort_dir == "asc" else order_col.desc())
    else:
        q = q.order_by(ApplicationLogs.start_date.desc(), ApplicationLogs.id.desc())

    total = q.count()
    total_pages = max(1, math.ceil(total / page_size))

    rows = q.offset((page - 1) * page_size).limit(page_size).all()

    return MetricDetailResponse(
        metric=metric,
        username=username,
        date_from=date_from,
        date_to=date_to,
        total=total,
        page=page,
        page_size=page_size,
        total_pages=total_pages,
        data=[_row_to_detail(r) for r in rows],
    )


def get_entry_type_options(db: Session) -> list:
    """Distinct non-blank entry types actually stored in MainDB (upper-cased).
    ORIGINAL is always included because blank entry types are treated as ORIGINAL."""
    normalized = func.upper(func.trim(MainDB.DB_ENTRY_TYPE))
    rows = (
        db.query(normalized)
        .filter(
            MainDB.DB_ENTRY_TYPE.isnot(None),
            func.trim(MainDB.DB_ENTRY_TYPE) != "",
        )
        .distinct()
        .all()
    )
    values = {r[0] for r in rows if r[0]}
    values.add("ORIGINAL")
    return sorted(values)
