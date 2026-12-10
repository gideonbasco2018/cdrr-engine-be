# app/crud/monitoring.py

from sqlalchemy.orm import Session, aliased, load_only
from sqlalchemy import (
    func,
    case,
    and_,
    or_,
    asc,
    desc,
    distinct,
    select,
    literal_column,
)
from app.models.unit import Unit
from app.models.lead_assignment import LeadAssignment

from typing import Optional
from datetime import datetime, date
from app.models.main_db import MainDB
from app.models.application_logs import ApplicationLogs
from app.models.user import User
from app.models.user_groups import UserGroup
import math
from app.models.group import Group

# Excluded action types across both queries
EXCLUDED_ACTION_TYPES = ("REROUTE", "REASSIGNMENT")


def _exclude_action_types(query):
    """Helper: exclude REROUTE & REASSIGNMENT but keep NULL action_types."""
    return query.filter(
        or_(
            ApplicationLogs.action_type.is_(None),
            func.upper(ApplicationLogs.action_type).notin_(EXCLUDED_ACTION_TYPES),
        )
    )


# ── Tasks per User ─────────────────────────────────────────────────────────────
def get_users_task_summary(db: Session, group_id: Optional[int] = None) -> list:
    task_counts = (
        _exclude_action_types(
            db.query(
                ApplicationLogs.user_id,
                func.count().label("total"),
                func.sum(
                    case(
                        (
                            and_(
                                func.upper(ApplicationLogs.application_status)
                                == "COMPLETED",
                                or_(
                                    ApplicationLogs.action_type.is_(None),
                                    func.upper(ApplicationLogs.action_type).notin_(
                                        EXCLUDED_ACTION_TYPES
                                    ),
                                ),
                            ),
                            1,
                        ),
                        else_=0,
                    )
                ).label("completed"),
                func.sum(
                    case(
                        (
                            func.upper(ApplicationLogs.application_status)
                            == "IN PROGRESS",
                            1,
                        ),
                        else_=0,
                    )
                ).label("in_progress"),
            ).filter(ApplicationLogs.user_id.isnot(None))
        )
        .group_by(ApplicationLogs.user_id)
        .subquery()
    )

    query = (
        db.query(
            User,
            func.coalesce(task_counts.c.total, 0).label("total"),
            func.coalesce(task_counts.c.completed, 0).label("completed"),
            func.coalesce(task_counts.c.in_progress, 0).label("in_progress"),
        )
        .outerjoin(task_counts, task_counts.c.user_id == User.id)
        .filter(User.is_active == True)
    )

    if group_id:
        query = query.join(UserGroup, UserGroup.user_id == User.id).filter(
            UserGroup.group_id == group_id
        )

    query = query.order_by(func.coalesce(task_counts.c.total, 0).desc())
    return query.all()


def _date_assigned_expr():
    """
    Date Decked/Assigned = accomplished_date of the closest earlier log
    (lower del_index) of the same application that HAS an accomplished_date.

    Example for del_index 5:
      del_index 4 has a date -> use it
      del_index 4 is NULL    -> try del_index 3
      del_index 3 is NULL    -> try del_index 2, and so on until one is found
    """
    Prev = aliased(ApplicationLogs)

    return (
        select(Prev.accomplished_date)
        .where(
            Prev.main_db_id == ApplicationLogs.main_db_id,
            Prev.del_index < ApplicationLogs.del_index,
            Prev.accomplished_date.isnot(None),
        )
        .order_by(Prev.del_index.desc(), Prev.id.desc())
        .limit(1)
        .scalar_subquery()
    )


# ── All Records ────────────────────────────────────────────────────────────────
def _build_all_records_query(
    db: Session,
    user_id: Optional[int] = None,
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    sort_col: str = "date",
    sort_dir: str = "desc",
    application_status: Optional[str] = None,
    dtn: Optional[str] = None,
    app_step: Optional[str] = None,
    dtn_date_from: Optional[str] = None,
    dtn_date_to: Optional[str] = None,
    latest_only: bool = False,
    first_only: bool = False,
    entry_type: Optional[str] = None,
):
    """Shared by the table (paginated) and the export (all rows)."""
    query = _exclude_action_types(
        db.query(ApplicationLogs, MainDB, User)
        .join(MainDB, MainDB.DB_ID == ApplicationLogs.main_db_id)
        .outerjoin(User, User.id == ApplicationLogs.user_id)
    )

    if user_id:
        query = query.filter(ApplicationLogs.user_id == user_id)
    if application_status:
        query = query.filter(
            func.upper(ApplicationLogs.application_status) == application_status.upper()
        )
    if dtn:
        query = query.filter(MainDB.DB_DTN.like(f"%{dtn}%"))
    steps = [s.strip().upper() for s in (app_step or "").split(",") if s.strip()]
    if steps:
        query = query.filter(func.upper(ApplicationLogs.application_step).in_(steps))
    entry_types = [
        e.strip().upper() for e in (entry_type or "").split(",") if e.strip()
    ]
    if entry_types:
        # Rows with no entry type are treated as ORIGINAL
        query = query.filter(_entry_type_expr().in_(entry_types))
    if date_from:
        query = query.filter(
            func.date(func.str_to_date(MainDB.DB_DATE_RECEIVED_CENT, "%Y-%m-%d"))
            >= date_from
        )
    if date_to:
        query = query.filter(
            func.date(func.str_to_date(MainDB.DB_DATE_RECEIVED_CENT, "%Y-%m-%d"))
            <= date_to
        )
    if dtn_date_from and len(dtn_date_from) == 8 and dtn_date_from.isdigit():
        query = query.filter(func.left(MainDB.DB_DTN, 8) >= dtn_date_from)
    if dtn_date_to and len(dtn_date_to) == 8 and dtn_date_to.isdigit():
        query = query.filter(func.left(MainDB.DB_DTN, 8) <= dtn_date_to)

    # Optional: only one row per application (main_db_id) — the most
    # recent log within the current filters. Grouped by main_db_id,
    # the true unique key of an application.
    if latest_only:
        latest_ids = (
            query.with_entities(func.max(ApplicationLogs.id).label("max_id"))
            .group_by(ApplicationLogs.main_db_id)
            .subquery()
        )
        query = query.filter(ApplicationLogs.id.in_(latest_ids))

    # Optional: only one row per application (main_db_id) — the FIRST
    # time it matched the current filters (e.g. the first "S&E"
    # occurrence, before it comes back to "S&E" a third time).
    # Grouped by main_db_id, the true unique key of an application —
    # two applications can share the same DTN text and are still
    # counted separately.
    if first_only:
        group_cols = [ApplicationLogs.main_db_id]
        if steps:
            # first occurrence per selected step, not just per application
            group_cols.append(func.upper(ApplicationLogs.application_step))
        first_ids = (
            query.with_entities(func.min(ApplicationLogs.id).label("min_id"))
            .group_by(*group_cols)
            .subquery()
        )
        query = query.filter(ApplicationLogs.id.in_(first_ids))

    sort_map = {
        "date": func.str_to_date(MainDB.DB_DATE_RECEIVED_CENT, "%Y-%m-%d"),
        "dtn": MainDB.DB_DTN,
        "user": User.username,
        "drug": MainDB.DB_PROD_BR_NAME,
        "timeline": ApplicationLogs.application_status,
        "step": ApplicationLogs.application_step,
        "entry_type": _entry_type_expr(),
    }
    sort_column = sort_map.get(sort_col, sort_map["date"])
    return query.order_by(
        sort_column.desc() if sort_dir == "desc" else sort_column.asc()
    )


def _date_assigned_map(db: Session, log_ids: list) -> dict:
    """
    Compute Date Decked/Assigned only for the given log ids (one page),
    instead of for every row that matches the filters.
    """
    result: dict = {}
    for i in range(0, len(log_ids), 1000):
        chunk = log_ids[i : i + 1000]
        rows = (
            db.query(
                ApplicationLogs.id,
                _date_assigned_expr().label("date_assigned"),
            )
            .filter(ApplicationLogs.id.in_(chunk))
            .all()
        )
        result.update({r.id: r.date_assigned for r in rows})
    return result


def _slim_main_db(query):
    """Load only the MainDB columns that the records table actually uses."""
    return query.options(
        load_only(
            MainDB.DB_ID,
            MainDB.DB_DTN,
            MainDB.DB_PROD_BR_NAME,
            MainDB.DB_PROD_GEN_NAME,
            MainDB.DB_DATE_RECEIVED_CENT,
            MainDB.DB_DATE_RELEASED,
            MainDB.DB_TIMELINE_CITIZEN_CHARTER,
            MainDB.DB_PROD_CLASS_PRESCRIP,
            MainDB.DB_ENTRY_TYPE,
        )
    )


def _timeline(log: ApplicationLogs, main: MainDB) -> str:
    try:
        received = datetime.strptime(main.DB_DATE_RECEIVED_CENT, "%Y-%m-%d")
        end = (
            datetime.strptime(main.DB_DATE_RELEASED, "%Y-%m-%d")
            if main.DB_DATE_RELEASED and main.DB_DATE_RELEASED != "N/A"
            else datetime.now()
        )
        diff = abs((end - received).days)
        charter = int(main.DB_TIMELINE_CITIZEN_CHARTER or 0)
        return "Within" if diff <= charter else "Beyond"
    except Exception:
        return "N/A"


def _record_row(
    log: ApplicationLogs,
    main: MainDB,
    user: Optional[User],
    date_assigned=None,
) -> dict:
    brand = main.DB_PROD_BR_NAME or ""
    generic = main.DB_PROD_GEN_NAME or ""
    drug_name = f"{brand} ({generic})" if brand and generic else brand or generic or "—"
    full_name = f"{user.first_name} {user.surname}".strip() if user else None
    return {
        "id": main.DB_ID,
        "dtn": str(main.DB_DTN) if main.DB_DTN else None,
        "user_name": user.username if user else None,
        "full_name": full_name,
        "drug_name": drug_name,
        "date_received_cent": main.DB_DATE_RECEIVED_CENT,
        "timeline": _timeline(log, main),
        "app_step": log.application_step,
        "app_status": log.application_status,
        "prescription": main.DB_PROD_CLASS_PRESCRIP,
        "entry_type": (main.DB_ENTRY_TYPE or "").strip().upper() or "ORIGINAL",
        "date_assigned": (
            date_assigned.strftime("%Y-%m-%d %H:%M:%S")
            if hasattr(date_assigned, "strftime")
            else (str(date_assigned) if date_assigned else None)
        ),
    }


def get_entry_type_options(db: Session) -> list[str]:
    """
    Distinct entry types found in MainDB, normalized (trimmed + upper-case).
    A missing / empty entry type counts as ORIGINAL.
    """
    normalized = _entry_type_expr()
    rows = db.query(normalized).distinct().order_by(normalized).all()
    return [r[0] for r in rows]


def get_all_records(
    db: Session,
    page: int = 1,
    page_size: int = 12,
    user_id: Optional[int] = None,
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    sort_col: str = "date",
    sort_dir: str = "desc",
    application_status: Optional[str] = None,
    dtn: Optional[str] = None,
    app_step: Optional[str] = None,
    dtn_date_from: Optional[str] = None,
    dtn_date_to: Optional[str] = None,
    latest_only: bool = False,
    first_only: bool = False,
    entry_type: Optional[str] = None,
) -> dict:
    query = _build_all_records_query(
        db,
        user_id=user_id,
        date_from=date_from,
        date_to=date_to,
        sort_col=sort_col,
        sort_dir=sort_dir,
        application_status=application_status,
        dtn=dtn,
        app_step=app_step,
        dtn_date_from=dtn_date_from,
        dtn_date_to=dtn_date_to,
        latest_only=latest_only,
        first_only=first_only,
        entry_type=entry_type,
    )

    # Lightweight count: no ordering and no wide column list
    total = (
        query.order_by(None).with_entities(func.count(ApplicationLogs.id)).scalar() or 0
    )
    total_pages = max(1, -(-total // page_size))

    rows = _slim_main_db(query).offset((page - 1) * page_size).limit(page_size).all()
    assigned = _date_assigned_map(db, [log.id for log, _, _ in rows])

    return {
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": total_pages,
        "data": [
            _record_row(log, main, user, assigned.get(log.id))
            for log, main, user in rows
        ],
    }


def get_all_records_for_export(
    db: Session,
    user_id: Optional[int] = None,
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    sort_col: str = "date",
    sort_dir: str = "desc",
    application_status: Optional[str] = None,
    dtn: Optional[str] = None,
    app_step: Optional[str] = None,
    dtn_date_from: Optional[str] = None,
    dtn_date_to: Optional[str] = None,
    latest_only: bool = False,
    first_only: bool = False,
    entry_type: Optional[str] = None,
) -> list[dict]:
    """Same filters as get_all_records, but without pagination."""
    query = _build_all_records_query(
        db,
        user_id=user_id,
        date_from=date_from,
        date_to=date_to,
        sort_col=sort_col,
        sort_dir=sort_dir,
        application_status=application_status,
        dtn=dtn,
        app_step=app_step,
        dtn_date_from=dtn_date_from,
        dtn_date_to=dtn_date_to,
        latest_only=latest_only,
        first_only=first_only,
        entry_type=entry_type,
    )
    rows = _slim_main_db(query).all()
    assigned = _date_assigned_map(db, [log.id for log, _, _ in rows])
    return [
        _record_row(log, main, user, assigned.get(log.id)) for log, main, user in rows
    ]


# -----------------------------
# SEAN Release queries
# -----------------------------
def get_release_records(
    db: Session,
    page: int = 1,
    page_size: int = 10,
    search: Optional[str] = None,
    app_status: Optional[str] = None,
    type_doc_released: Optional[str] = None,
    date_released_from: Optional[str] = None,
    date_released_to: Optional[str] = None,
    secpa_exp_from: Optional[str] = None,
    secpa_exp_to: Optional[str] = None,
    sort_by: str = "DB_DATE_EXCEL_UPLOAD",
    sort_order: str = "desc",
) -> dict:
    query = db.query(MainDB).filter(
        or_(
            MainDB.DB_SECPA_EXP_DATE.isnot(None),
            MainDB.DB_SECPA_ISSUED_ON.isnot(None),
            MainDB.DB_APP_STATUS.isnot(None),
            MainDB.DB_TYPE_DOC_RELEASED.isnot(None),
            MainDB.DB_DATE_RELEASED.isnot(None),
        )
    )

    if search:
        query = query.filter(
            or_(
                MainDB.DB_APP_STATUS.ilike(f"%{search}%"),
                MainDB.DB_TYPE_DOC_RELEASED.ilike(f"%{search}%"),
                MainDB.DB_DATE_RELEASED.ilike(f"%{search}%"),
                MainDB.DB_SECPA_EXP_DATE.ilike(f"%{search}%"),
                MainDB.DB_SECPA_ISSUED_ON.ilike(f"%{search}%"),
                MainDB.DB_PROD_BR_NAME.ilike(f"%{search}%"),
                MainDB.DB_PROD_GEN_NAME.ilike(f"%{search}%"),
            )
        )

    if app_status:
        if app_status == "__EMPTY__":
            query = query.filter(
                or_(MainDB.DB_APP_STATUS.is_(None), MainDB.DB_APP_STATUS == "")
            )
        else:
            query = query.filter(MainDB.DB_APP_STATUS == app_status)

    if type_doc_released:
        if type_doc_released == "__EMPTY__":
            query = query.filter(
                or_(
                    MainDB.DB_TYPE_DOC_RELEASED.is_(None),
                    MainDB.DB_TYPE_DOC_RELEASED == "",
                )
            )
        else:
            query = query.filter(MainDB.DB_TYPE_DOC_RELEASED == type_doc_released)

    if date_released_from:
        query = query.filter(MainDB.DB_DATE_RELEASED >= date_released_from)
    if date_released_to:
        query = query.filter(MainDB.DB_DATE_RELEASED <= date_released_to)
    if secpa_exp_from:
        query = query.filter(MainDB.DB_SECPA_EXP_DATE >= secpa_exp_from)
    if secpa_exp_to:
        query = query.filter(MainDB.DB_SECPA_EXP_DATE <= secpa_exp_to)

    sort_column = getattr(MainDB, sort_by, MainDB.DB_DATE_EXCEL_UPLOAD)
    query = query.order_by(
        desc(sort_column) if sort_order == "desc" else asc(sort_column)
    )

    total = query.count()
    records = query.offset((page - 1) * page_size).limit(page_size).all()
    total_pages = math.ceil(total / page_size) if total > 0 else 0

    return {
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": total_pages,
        "data": records,
    }


def get_release_app_statuses(db: Session):
    results = (
        db.query(MainDB.DB_APP_STATUS)
        .filter(MainDB.DB_APP_STATUS.isnot(None), MainDB.DB_APP_STATUS != "")
        .distinct()
        .order_by(MainDB.DB_APP_STATUS)
        .all()
    )
    return [r[0] for r in results]


def get_release_doc_types(db: Session):
    results = (
        db.query(MainDB.DB_TYPE_DOC_RELEASED)
        .filter(
            MainDB.DB_TYPE_DOC_RELEASED.isnot(None), MainDB.DB_TYPE_DOC_RELEASED != ""
        )
        .distinct()
        .order_by(MainDB.DB_TYPE_DOC_RELEASED)
        .all()
    )
    return [r[0] for r in results]


# -----------------------------
# SEAN 2 Overview KPI Summary
# -----------------------------
def get_overview_summary(db: Session) -> dict:
    from calendar import monthrange
    from datetime import datetime

    now = datetime.now()
    month_start = now.strftime("%Y-%m-01")
    month_end = now.strftime(f"%Y-%m-{monthrange(now.year, now.month)[1]:02d}")

    total = db.query(func.count(MainDB.DB_ID)).scalar() or 0

    cpr_released = (
        db.query(func.count(MainDB.DB_ID))
        .filter(MainDB.DB_TYPE_DOC_RELEASED.ilike("%CPR%"))
        .scalar()
        or 0
    )

    lod_released = (
        db.query(func.count(MainDB.DB_ID))
        .filter(MainDB.DB_TYPE_DOC_RELEASED.ilike("%LOD%"))
        .scalar()
        or 0
    )

    on_process = (
        db.query(func.count(MainDB.DB_ID))
        .filter(
            and_(
                MainDB.DB_APP_STATUS.isnot(None),
                MainDB.DB_APP_STATUS != "",
                func.upper(MainDB.DB_APP_STATUS).notin_(
                    ["COMPLETED", "DISAPPROVED", "RELEASED"]
                ),
            )
        )
        .scalar()
        or 0
    )

    released_this_month = (
        db.query(func.count(MainDB.DB_ID))
        .filter(
            MainDB.DB_DATE_RELEASED >= month_start,
            MainDB.DB_DATE_RELEASED <= month_end,
            MainDB.DB_DATE_RELEASED.isnot(None),
            MainDB.DB_DATE_RELEASED != "",
            MainDB.DB_DATE_RELEASED != "N/A",
        )
        .scalar()
        or 0
    )

    pending = (
        db.query(func.count(MainDB.DB_ID))
        .filter(or_(MainDB.DB_APP_STATUS.is_(None), MainDB.DB_APP_STATUS == ""))
        .scalar()
        or 0
    )

    return {
        "total_applications": total,
        "cpr_released": cpr_released,
        "on_process": on_process,
        "lod_released": lod_released,
        "released_this_month": released_this_month,
        "pending": pending,
        "overdue": 0,
        "avg_tat_days": None,
    }


# ── CPR Trend (Received & Released) ───────────────────────────────────────────
_COUNTRY_COLUMN_MAP = {
    "manufacturer": MainDB.DB_PROD_MANU_COUNTRY,
    "trader": MainDB.DB_PROD_TRADER_COUNTRY,
    "repacker": MainDB.DB_PROD_REPACKER_COUNTRY,
    "importer": MainDB.DB_PROD_IMPORTER_COUNTRY,
    "distributor": MainDB.DB_PROD_DISTRI_COUNTRY,
}


def get_cpr_trend(
    db: Session,
    year: Optional[int] = None,
    country_type: Optional[str] = None,
    country: Optional[str] = None,
    doc_type: Optional[str] = None,
) -> dict:
    country_col = _COUNTRY_COLUMN_MAP.get(country_type) if country_type else None
    country_filters = []
    if country_col is not None and country:
        country_filters.append(country_col == country)

    doc_type_filters = []
    if doc_type:
        doc_type_filters.append(MainDB.DB_TYPE_DOC_RELEASED == doc_type)

    received_q = db.query(
        func.date_format(
            func.str_to_date(MainDB.DB_DATE_RECEIVED_CENT, "%Y-%m-%d"), "%Y-%m"
        ).label("period"),
        func.count(MainDB.DB_ID).label("cnt"),
    ).filter(
        MainDB.DB_DATE_RECEIVED_CENT.isnot(None),
        MainDB.DB_DATE_RECEIVED_CENT != "",
        MainDB.DB_DATE_RECEIVED_CENT != "N/A",
    )
    if year:
        received_q = received_q.filter(
            func.year(func.str_to_date(MainDB.DB_DATE_RECEIVED_CENT, "%Y-%m-%d"))
            == year
        )
    for f in country_filters:
        received_q = received_q.filter(f)
    for f in doc_type_filters:
        received_q = received_q.filter(f)
    received_q = received_q.group_by("period").all()

    released_q = db.query(
        func.date_format(
            func.str_to_date(MainDB.DB_DATE_RELEASED, "%Y-%m-%d"), "%Y-%m"
        ).label("period"),
        func.count(MainDB.DB_ID).label("cnt"),
    ).filter(
        MainDB.DB_DATE_RELEASED.isnot(None),
        MainDB.DB_DATE_RELEASED != "",
        MainDB.DB_DATE_RELEASED != "N/A",
    )
    if year:
        released_q = released_q.filter(
            func.year(func.str_to_date(MainDB.DB_DATE_RELEASED, "%Y-%m-%d")) == year
        )
    for f in country_filters:
        released_q = released_q.filter(f)
    for f in doc_type_filters:
        released_q = released_q.filter(f)
    released_q = released_q.group_by("period").all()

    trend_map = {}
    for period, cnt in received_q:
        if period:
            trend_map.setdefault(period, {"received_count": 0, "released_count": 0})
            trend_map[period]["received_count"] = int(cnt)
    for period, cnt in released_q:
        if period:
            trend_map.setdefault(period, {"received_count": 0, "released_count": 0})
            trend_map[period]["released_count"] = int(cnt)

    sorted_periods = sorted(trend_map.keys())
    data = [{"period": p, **trend_map[p]} for p in sorted_periods]

    countries = []
    if country_col is not None:
        country_rows = (
            db.query(country_col)
            .filter(country_col.isnot(None), country_col != "")
            .distinct()
            .order_by(country_col)
            .all()
        )
        countries = [r[0] for r in country_rows]

    doc_type_rows = (
        db.query(MainDB.DB_TYPE_DOC_RELEASED)
        .filter(
            MainDB.DB_TYPE_DOC_RELEASED.isnot(None), MainDB.DB_TYPE_DOC_RELEASED != ""
        )
        .distinct()
        .order_by(MainDB.DB_TYPE_DOC_RELEASED)
        .all()
    )
    doc_types = [r[0] for r in doc_type_rows]

    return {"data": data, "countries": countries, "doc_types": doc_types}


def _entry_type_filter(query, entry_types):
    """
    Filter by entry type. A NULL / blank entry type counts as ORIGINAL,
    and matching is case/whitespace-insensitive, so selecting ORIGINAL
    also returns records with no entry type.
    """
    wanted = [e.strip().upper() for e in (entry_types or []) if e and e.strip()]
    if not wanted:
        return query
    return query.filter(_entry_type_expr().in_(wanted))


def _build_processing_filters(
    query,
    years: Optional[list],
    doc_types: Optional[list],
    processing_types: Optional[list],
    entry_types: Optional[list],
    app_statuses: Optional[list],
    app_types: Optional[list],
    date_col,
    classification: Optional[str] = None,
):
    """Apply all optional filters to a query; return the modified query."""
    if years:
        query = query.filter(
            func.year(func.str_to_date(date_col, "%Y-%m-%d")).in_(years)
        )
    if doc_types:
        query = query.filter(MainDB.DB_TYPE_DOC_RELEASED.in_(doc_types))
    if processing_types:
        query = query.filter(MainDB.DB_PROCESSING_TYPE.in_(processing_types))
    if entry_types:
        query = _entry_type_filter(query, entry_types)
    if app_statuses:
        query = query.filter(MainDB.DB_APP_STATUS.in_(app_statuses))
    if app_types:
        query = query.filter(MainDB.DB_APP_TYPE.in_(app_types))
    if classification:
        query = query.filter(MainDB.DB_PROD_CLASS_PRESCRIP == classification)
    return query


def _get_distinct_values(db: Session, column) -> list:
    rows = (
        db.query(column)
        .filter(column.isnot(None), column != "")
        .distinct()
        .order_by(column)
        .all()
    )
    return [r[0] for r in rows]


OPEN_STATUSES = ("IN PROGRESS", "ON-PROCESS")


def _closed_without_release_date():
    """
    True for records that have no usable release date but whose status says
    they are already closed (e.g. COMPLETED). "No usable date" includes
    values that cannot be read as YYYY-MM-DD, so they are never counted as
    pending. A blank status or an open status (IN PROGRESS / ON-PROCESS)
    is NOT treated as closed.
    """
    no_release = or_(
        MainDB.DB_DATE_RELEASED.is_(None),
        MainDB.DB_DATE_RELEASED == "",
        MainDB.DB_DATE_RELEASED == "N/A",
        func.str_to_date(MainDB.DB_DATE_RELEASED, "%Y-%m-%d").is_(None),
    )
    return and_(
        no_release,
        MainDB.DB_APP_STATUS.isnot(None),
        func.trim(MainDB.DB_APP_STATUS) != "",
        func.upper(func.trim(MainDB.DB_APP_STATUS)).notin_(OPEN_STATUSES),
    )


def _open_with_release_date():
    """
    True for records that have a release date but whose status is still open
    (IN PROGRESS / ON-PROCESS). The status wins: they stay pending.
    """
    return and_(
        func.upper(func.trim(MainDB.DB_APP_STATUS)).in_(OPEN_STATUSES),
        MainDB.DB_DATE_RELEASED.isnot(None),
        MainDB.DB_DATE_RELEASED != "",
        MainDB.DB_DATE_RELEASED != "N/A",
    )


# ---------------------------------------------------------------------------
# Processing Trend  — monthly received vs released counts
# ---------------------------------------------------------------------------
def _period_balances(
    db: Session,
    fmt: str,
    extra_periods,
    doc_types,
    processing_types,
    entry_types,
    app_statuses,
    app_types,
    classification,
) -> dict:
    """
    For every period: { period: (carry_over, in_progress) }.

    Running balance over ALL records (no year / date filter, only the
    categorical filters):
      carry_over  = received before the period - released before the period
      in_progress = carry_over + received in period - released in period
    Released records without a valid received date are skipped so the
    balance never goes below what was actually received.
    """

    def grouped(
        date_col,
        require_received=False,
        exclude_closed=False,
        exclude_open_released=False,
    ):
        q = db.query(
            func.date_format(func.str_to_date(date_col, "%Y-%m-%d"), fmt).label(
                "period"
            ),
            func.count(MainDB.DB_ID).label("cnt"),
        ).filter(date_col.isnot(None), date_col != "", date_col != "N/A")
        if require_received:
            q = q.filter(
                MainDB.DB_DATE_RECEIVED_CENT.isnot(None),
                MainDB.DB_DATE_RECEIVED_CENT != "",
                MainDB.DB_DATE_RECEIVED_CENT != "N/A",
            )
        if exclude_closed:
            # Closed records with no release date never count as pending
            q = q.filter(~_closed_without_release_date())
        if exclude_open_released:
            # Status still open -> not released yet, even with a release date
            q = q.filter(~_open_with_release_date())
        q = _build_processing_filters(
            q,
            None,
            doc_types,
            processing_types,
            entry_types,
            app_statuses,
            app_types,
            date_col=date_col,
            classification=classification,
        )
        return {p: int(c) for p, c in q.group_by("period").all() if p}

    recv = grouped(MainDB.DB_DATE_RECEIVED_CENT, exclude_closed=True)
    rel = grouped(
        MainDB.DB_DATE_RELEASED, require_received=True, exclude_open_released=True
    )

    balances: dict = {}
    run_recv = run_rel = 0
    for p in sorted(set(recv) | set(rel) | set(extra_periods)):
        carry = max(0, run_recv - run_rel)
        run_recv += recv.get(p, 0)
        run_rel += rel.get(p, 0)
        balances[p] = (carry, max(0, run_recv - run_rel))
    return balances


def get_processing_trend(
    db: Session,
    years: Optional[list] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    doc_types: Optional[list] = None,
    processing_types: Optional[list] = None,
    entry_types: Optional[list] = None,
    app_statuses: Optional[list] = None,
    app_types: Optional[list] = None,
    classification: Optional[str] = None,
    group_by: str = "month",
) -> dict:
    fmt = "%Y-%m" if group_by != "year" else "%Y"

    # ── RECEIVED ──────────────────────────────────────────────────────────
    received_q = db.query(
        func.date_format(
            func.str_to_date(MainDB.DB_DATE_RECEIVED_CENT, "%Y-%m-%d"), fmt
        ).label("period"),
        func.count(MainDB.DB_ID).label("cnt"),
    ).filter(
        MainDB.DB_DATE_RECEIVED_CENT.isnot(None),
        MainDB.DB_DATE_RECEIVED_CENT != "",
        MainDB.DB_DATE_RECEIVED_CENT != "N/A",
    )
    received_q = _build_processing_filters(
        received_q,
        years,
        doc_types,
        processing_types,
        entry_types,
        app_statuses,
        app_types,
        date_col=MainDB.DB_DATE_RECEIVED_CENT,
        classification=classification,  # ← NEW
    )
    if date_from:
        received_q = received_q.filter(
            func.date(func.str_to_date(MainDB.DB_DATE_RECEIVED_CENT, "%Y-%m-%d"))
            >= date_from
        )
    if date_to:
        received_q = received_q.filter(
            func.date(func.str_to_date(MainDB.DB_DATE_RECEIVED_CENT, "%Y-%m-%d"))
            <= date_to
        )
    received_rows = received_q.group_by("period").all()

    # ── RELEASED ──────────────────────────────────────────────────────────
    released_q = db.query(
        func.date_format(
            func.str_to_date(MainDB.DB_DATE_RELEASED, "%Y-%m-%d"), fmt
        ).label("period"),
        func.count(MainDB.DB_ID).label("cnt"),
    ).filter(
        MainDB.DB_DATE_RELEASED.isnot(None),
        MainDB.DB_DATE_RELEASED != "",
        MainDB.DB_DATE_RELEASED != "N/A",
    )
    released_q = _build_processing_filters(
        released_q,
        years,
        doc_types,
        processing_types,
        entry_types,
        app_statuses,
        app_types,
        date_col=MainDB.DB_DATE_RELEASED,
        classification=classification,  # ← NEW
    )
    # IN PROGRESS with a release date is not counted as released
    released_q = released_q.filter(~_open_with_release_date())
    if date_from:
        released_q = released_q.filter(
            func.date(func.str_to_date(MainDB.DB_DATE_RELEASED, "%Y-%m-%d"))
            >= date_from
        )
    if date_to:
        released_q = released_q.filter(
            func.date(func.str_to_date(MainDB.DB_DATE_RELEASED, "%Y-%m-%d")) <= date_to
        )
    released_rows = released_q.group_by("period").all()

    # ── Merge (unchanged) ─────────────────────────────────────────────────
    trend_map: dict[str, dict] = {}
    for period, cnt in received_rows:
        if period:
            trend_map.setdefault(period, {"received_count": 0, "released_count": 0})
            trend_map[period]["received_count"] = int(cnt)
    for period, cnt in released_rows:
        if period:
            trend_map.setdefault(period, {"received_count": 0, "released_count": 0})
            trend_map[period]["released_count"] = int(cnt)

    balances = _period_balances(
        db,
        fmt,
        trend_map.keys(),
        doc_types,
        processing_types,
        entry_types,
        app_statuses,
        app_types,
        classification,
    )

    data = [
        {
            "period": p,
            **trend_map[p],
            "carry_over": balances[p][0],
            "in_progress": balances[p][1],
        }
        for p in sorted(trend_map.keys())
    ]

    return {
        "data": data,
        **_dropdown_options(db),
    }


# ---------------------------------------------------------------------------
# Processing Breakdown  — count by one categorical dimension
# ---------------------------------------------------------------------------

_DIMENSION_MAP = {
    "doc_type": MainDB.DB_TYPE_DOC_RELEASED,
    "processing_type": MainDB.DB_PROCESSING_TYPE,
    "entry_type": MainDB.DB_ENTRY_TYPE,
    "app_status": MainDB.DB_APP_STATUS,
    "app_type": MainDB.DB_APP_TYPE,
    "classification": MainDB.DB_PROD_CLASS_PRESCRIP,  # ← NEW
}


def get_processing_breakdown(
    db: Session,
    dimension: str = "doc_type",
    basis: str = "received",
    years: Optional[list] = None,
    doc_types: Optional[list] = None,
    processing_types: Optional[list] = None,
    entry_types: Optional[list] = None,
    app_statuses: Optional[list] = None,
    app_types: Optional[list] = None,
    classification: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
) -> dict:
    """
    Groups all matching MainDB records by *dimension* and returns counts.
    Useful for pie / bar breakdown charts.

    `basis` controls which date column anchors the year / date_from / date_to
    filters:
      - "received" (default): DB_DATE_RECEIVED_CENT
      - "released": DB_DATE_RELEASED (also excludes records not yet released)
    """
    col = _DIMENSION_MAP.get(dimension, MainDB.DB_TYPE_DOC_RELEASED)
    if dimension == "entry_type":
        col = _entry_type_expr()  # NULL / blank grouped under ORIGINAL

    # ← NEW: pick the date column based on basis
    date_col = (
        MainDB.DB_DATE_RELEASED if basis == "released" else MainDB.DB_DATE_RECEIVED_CENT
    )

    query = db.query(
        func.coalesce(col, "(None)").label("label"),
        func.count(MainDB.DB_ID).label("count"),
    )

    # ← NEW: when grouping by released date, only count records that have
    # actually been released
    if basis == "released":
        query = query.filter(
            MainDB.DB_DATE_RELEASED.isnot(None),
            MainDB.DB_DATE_RELEASED != "",
            MainDB.DB_DATE_RELEASED != "N/A",
            ~_open_with_release_date(),
        )

    query = _build_processing_filters(
        query,
        years,
        doc_types,
        processing_types,
        entry_types,
        app_statuses,
        app_types,
        date_col=date_col,  # ← CHANGED: was hardcoded to DB_DATE_RECEIVED_CENT
        classification=classification,
    )

    if date_from:
        query = query.filter(
            func.date(func.str_to_date(date_col, "%Y-%m-%d")) >= date_from  # ← CHANGED
        )
    if date_to:
        query = query.filter(
            func.date(func.str_to_date(date_col, "%Y-%m-%d")) <= date_to  # ← CHANGED
        )

    rows = query.group_by(col).order_by(func.count(MainDB.DB_ID).desc()).all()

    data = [{"label": r[0] or "—", "count": int(r[1])} for r in rows]

    return {
        "dimension": dimension,
        "basis": basis,  # ← NEW: echo back so frontend/UI can confirm
        "data": data,
        **_dropdown_options(db),
    }


# ---------------------------------------------------------------------------
# Processing Records  — the records behind a Received / Released number
# ---------------------------------------------------------------------------


def get_processing_records(
    db: Session,
    basis: str = "received",
    years: Optional[list] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    doc_types: Optional[list] = None,
    processing_types: Optional[list] = None,
    entry_types: Optional[list] = None,
    app_statuses: Optional[list] = None,
    app_types: Optional[list] = None,
    classification: Optional[str] = None,
    limit: int = 5000,
) -> dict:
    """
    MainDB records whose received date (basis="received") or released date
    (basis="released") matches years / date_from / date_to, with the same
    categorical filters used by the trend and breakdown queries.
    """
    date_col = (
        MainDB.DB_DATE_RELEASED if basis == "released" else MainDB.DB_DATE_RECEIVED_CENT
    )
    parsed = func.str_to_date(date_col, "%Y-%m-%d")
    rel_parsed = func.str_to_date(MainDB.DB_DATE_RELEASED, "%Y-%m-%d")

    query = db.query(
        MainDB.DB_ID,
        MainDB.DB_DTN,
        MainDB.DB_PROD_BR_NAME,
        MainDB.DB_PROD_GEN_NAME,
        MainDB.DB_APP_TYPE,
        MainDB.DB_PROD_CLASS_PRESCRIP,
        MainDB.DB_PROCESSING_TYPE,
        MainDB.DB_ENTRY_TYPE,
        MainDB.DB_TYPE_DOC_RELEASED,
        MainDB.DB_APP_STATUS,
        MainDB.DB_DATE_RECEIVED_CENT,
        MainDB.DB_DATE_RELEASED,
    ).filter(
        date_col.isnot(None),
        date_col != "",
        date_col != "N/A",
    )

    query = _build_processing_filters(
        query,
        years,
        doc_types,
        processing_types,
        entry_types,
        app_statuses,
        app_types,
        date_col=date_col,
        classification=classification,
    )

    if basis == "released":
        # Same rule as the Released column: open status is not released
        query = query.filter(~_open_with_release_date())

    if basis in ("carry_over", "in_progress"):
        # Same rule as the period balances in the trend table
        query = query.filter(~_closed_without_release_date())

    if basis == "carry_over":
        # received before date_from AND not released before date_from
        if date_from:
            query = query.filter(
                func.date(parsed) < date_from,
                or_(
                    rel_parsed.is_(None),
                    func.date(rel_parsed) >= date_from,
                    _open_with_release_date(),
                ),
            )
    elif basis == "in_progress":
        # received up to date_to AND not released up to date_to
        if date_to:
            query = query.filter(
                func.date(parsed) <= date_to,
                or_(
                    rel_parsed.is_(None),
                    func.date(rel_parsed) > date_to,
                    _open_with_release_date(),
                ),
            )
    else:
        if date_from:
            query = query.filter(func.date(parsed) >= date_from)
        if date_to:
            query = query.filter(func.date(parsed) <= date_to)

    total = query.order_by(None).with_entities(func.count(MainDB.DB_ID)).scalar() or 0
    rows = query.order_by(parsed.desc(), MainDB.DB_ID.desc()).limit(limit).all()

    def _d(v):
        return str(v)[:10] if v else None

    return {
        "total": int(total),
        "data": [
            {
                "dtn": str(r.DB_DTN) if r.DB_DTN else None,
                "brand_name": r.DB_PROD_BR_NAME or None,
                "generic_name": r.DB_PROD_GEN_NAME or None,
                "app_type": r.DB_APP_TYPE or None,
                "classification": r.DB_PROD_CLASS_PRESCRIP or None,
                "processing_type": r.DB_PROCESSING_TYPE or None,
                "entry_type": r.DB_ENTRY_TYPE or None,
                "doc_type_released": r.DB_TYPE_DOC_RELEASED or None,
                "app_status": r.DB_APP_STATUS or None,
                "date_received": _d(r.DB_DATE_RECEIVED_CENT),
                "date_released": _d(r.DB_DATE_RELEASED),
            }
            for r in rows
        ],
    }


# ---------------------------------------------------------------------------
# Shared: populate dropdown option lists
# ---------------------------------------------------------------------------


def _dropdown_options(db: Session) -> dict:
    return {
        "doc_types": _get_distinct_values(db, MainDB.DB_TYPE_DOC_RELEASED),
        "processing_types": _get_distinct_values(db, MainDB.DB_PROCESSING_TYPE),
        "entry_types": get_entry_type_options(db),
        "app_statuses": _get_distinct_values(db, MainDB.DB_APP_STATUS),
        "app_types": _get_distinct_values(db, MainDB.DB_APP_TYPE),
        "classifications": _get_distinct_values(
            db, MainDB.DB_PROD_CLASS_PRESCRIP
        ),  # ← NEW
    }


# ---------------------------------------------------------------------------
# Summary — carry over / received / processed / pending per app type
# ---------------------------------------------------------------------------


def get_summary(
    db: Session,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    years: Optional[list] = None,
    doc_types: Optional[list] = None,
    processing_types: Optional[list] = None,
    entry_types: Optional[list] = None,
    app_statuses: Optional[list] = None,
    app_types: Optional[list] = None,
    classification: Optional[str] = None,
) -> dict:
    """
    Table 1 — per app_type breakdown:
      - carry_over  : received BEFORE date_from and not yet released by date_from
      - received    : received within [date_from, date_to]
      - processed   : released within [date_from, date_to]
      - total_pending: carry_over + received - processed

    Table 2 — overall DB_APP_STATUS counts (unfiltered by date,
               but filtered by categorical params).
    """
    if not date_from and years:
        date_from = f"{min(years)}-01-01"  # ← CHANGED
    if not date_to and years:
        date_to = f"{max(years)}-12-31"

    def _apply_cat_filters(q, skip_year=False):
        if years and not skip_year:  # ← CHANGED
            q = q.filter(
                func.year(
                    func.str_to_date(MainDB.DB_DATE_RECEIVED_CENT, "%Y-%m-%d")
                ).in_(
                    years
                )  # ← CHANGED
            )
        if doc_types:
            q = q.filter(MainDB.DB_TYPE_DOC_RELEASED.in_(doc_types))
        if processing_types:
            q = q.filter(MainDB.DB_PROCESSING_TYPE.in_(processing_types))
        if entry_types:
            q = _entry_type_filter(q, entry_types)
        if app_statuses:
            q = q.filter(MainDB.DB_APP_STATUS.in_(app_statuses))
        if app_types:  # ← CHANGED
            q = q.filter(MainDB.DB_APP_TYPE.in_(app_types))
        if classification:  # ← NEW
            q = q.filter(MainDB.DB_PROD_CLASS_PRESCRIP == classification)
        return q

    # ── Carry over: received before date_from, not yet released by date_from ──
    carry_q = db.query(
        func.coalesce(MainDB.DB_APP_TYPE, "Unknown").label("app_type"),
        func.count(MainDB.DB_ID).label("cnt"),
    ).filter(
        MainDB.DB_DATE_RECEIVED_CENT.isnot(None),
        MainDB.DB_DATE_RECEIVED_CENT != "",
        MainDB.DB_DATE_RECEIVED_CENT != "N/A",
    )
    if date_from:
        carry_q = carry_q.filter(
            func.date(func.str_to_date(MainDB.DB_DATE_RECEIVED_CENT, "%Y-%m-%d"))
            < date_from
        )
        carry_q = carry_q.filter(
            or_(
                MainDB.DB_DATE_RELEASED.is_(None),
                MainDB.DB_DATE_RELEASED == "",
                MainDB.DB_DATE_RELEASED == "N/A",
            )
        ).filter(func.upper(MainDB.DB_APP_STATUS) == "ON-PROCESS")
    carry_q = _apply_cat_filters(carry_q, skip_year=True)
    carry_rows = carry_q.group_by("app_type").all()

    # ── Received: within [date_from, date_to] ─────────────────────────────────
    recv_q = db.query(
        func.coalesce(MainDB.DB_APP_TYPE, "Unknown").label("app_type"),
        func.count(MainDB.DB_ID).label("cnt"),
    ).filter(
        MainDB.DB_DATE_RECEIVED_CENT.isnot(None),
        MainDB.DB_DATE_RECEIVED_CENT != "",
        MainDB.DB_DATE_RECEIVED_CENT != "N/A",
    )
    if date_from:
        recv_q = recv_q.filter(
            func.date(func.str_to_date(MainDB.DB_DATE_RECEIVED_CENT, "%Y-%m-%d"))
            >= date_from
        )
    if date_to:
        recv_q = recv_q.filter(
            func.date(func.str_to_date(MainDB.DB_DATE_RECEIVED_CENT, "%Y-%m-%d"))
            <= date_to
        )
    recv_q = _apply_cat_filters(recv_q)
    recv_rows = recv_q.group_by("app_type").all()

    # ── Processed (released): within [date_from, date_to] ────────────────────
    proc_q = db.query(
        func.coalesce(MainDB.DB_APP_TYPE, "Unknown").label("app_type"),
        func.count(MainDB.DB_ID).label("cnt"),
    ).filter(
        MainDB.DB_DATE_RELEASED.isnot(None),
        MainDB.DB_DATE_RELEASED != "",
        MainDB.DB_DATE_RELEASED != "N/A",
    )
    # IN PROGRESS with a release date is not counted as processed
    proc_q = proc_q.filter(~_open_with_release_date())
    if date_from:
        proc_q = proc_q.filter(
            func.date(func.str_to_date(MainDB.DB_DATE_RELEASED, "%Y-%m-%d"))
            >= date_from
        )
    if date_to:
        proc_q = proc_q.filter(
            func.date(func.str_to_date(MainDB.DB_DATE_RELEASED, "%Y-%m-%d")) <= date_to
        )
    proc_q = _apply_cat_filters(proc_q)
    proc_rows = proc_q.group_by("app_type").all()

    # ── Merge into summary map ────────────────────────────────────────────────
    summary: dict[str, dict] = {}

    for at, cnt in carry_rows:
        summary.setdefault(at, {"carry_over": 0, "received": 0, "processed": 0})
        summary[at]["carry_over"] = int(cnt)

    for at, cnt in recv_rows:
        summary.setdefault(at, {"carry_over": 0, "received": 0, "processed": 0})
        summary[at]["received"] = int(cnt)

    for at, cnt in proc_rows:
        summary.setdefault(at, {"carry_over": 0, "received": 0, "processed": 0})
        summary[at]["processed"] = int(cnt)

    rows = [
        {
            "app_type": at,
            "carry_over": v["carry_over"],
            "received": v["received"],
            "processed": v["processed"],
            "total_pending": v["carry_over"] + v["received"] - v["processed"],
        }
        for at, v in sorted(summary.items())
    ]

    # ── Table 2 — overall DB_APP_STATUS counts ────────────────────────────────
    status_q = db.query(
        func.coalesce(MainDB.DB_APP_STATUS, "Unknown").label("status"),
        func.count(MainDB.DB_ID).label("cnt"),
    )
    status_q = _apply_cat_filters(status_q)
    status_rows = (
        status_q.filter(
            MainDB.DB_APP_STATUS.isnot(None),
            MainDB.DB_APP_STATUS != "",
        )
        .group_by("status")
        .order_by(func.count(MainDB.DB_ID).desc())
        .all()
    )

    overall_status = [
        {
            "label": r[0],
            "count": int(r[1]),
            "highlight": False,
            "right_align": False,
        }
        for r in status_rows
    ]

    if date_from and date_to:
        period_label = f"{date_from}  →  {date_to}"
    elif date_from:
        period_label = f"From {date_from}"
    elif date_to:
        period_label = f"Until {date_to}"
    elif years:
        period_label = f"Years {', '.join(map(str, sorted(years)))}"
    else:
        period_label = "All Records"

    return {
        "period_label": period_label,
        "date_from": date_from,
        "date_to": date_to,
        "rows": rows,
        "overall_status": overall_status,
    }


def get_application_status_overview(
    db: Session,
    user_id: Optional[int] = None,
    group_id: Optional[int] = None,
    years: Optional[list] = None,  # ← CHANGED (was: year: Optional[int])
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    doc_types: Optional[list] = None,
    processing_types: Optional[list] = None,
    entry_types: Optional[list] = None,
    app_statuses: Optional[list] = None,
    app_types: Optional[list] = None,
    classification: Optional[str] = None,
) -> dict:
    query = (
        db.query(
            func.coalesce(ApplicationLogs.application_step, "Unknown").label("step"),
            func.count(ApplicationLogs.id).label("count"),
        )
        .join(MainDB, MainDB.DB_ID == ApplicationLogs.main_db_id)
        .filter(
            ApplicationLogs.del_last_index == 1,
            ApplicationLogs.del_thread == "Open",
            func.upper(MainDB.DB_APP_STATUS) == "ON-PROCESS",
        )
    )

    if user_id:
        query = query.filter(ApplicationLogs.user_id == user_id)

    if group_id:
        query = (
            query.join(User, User.id == ApplicationLogs.user_id)
            .join(UserGroup, UserGroup.user_id == User.id)
            .filter(UserGroup.group_id == group_id)
        )

    if date_from and date_to:
        query = query.filter(
            or_(
                and_(
                    func.date(
                        func.str_to_date(MainDB.DB_DATE_RECEIVED_CENT, "%Y-%m-%d")
                    )
                    < date_from,
                    or_(
                        MainDB.DB_DATE_RELEASED.is_(None),
                        MainDB.DB_DATE_RELEASED == "",
                        MainDB.DB_DATE_RELEASED == "N/A",
                    ),
                ),
                and_(
                    func.date(
                        func.str_to_date(MainDB.DB_DATE_RECEIVED_CENT, "%Y-%m-%d")
                    )
                    >= date_from,
                    func.date(
                        func.str_to_date(MainDB.DB_DATE_RECEIVED_CENT, "%Y-%m-%d")
                    )
                    <= date_to,
                ),
            )
        )
    elif years:
        min_year = min(years)
        query = query.filter(
            or_(
                and_(
                    func.date(
                        func.str_to_date(MainDB.DB_DATE_RECEIVED_CENT, "%Y-%m-%d")
                    )
                    < f"{min_year}-01-01",
                    or_(
                        MainDB.DB_DATE_RELEASED.is_(None),
                        MainDB.DB_DATE_RELEASED == "",
                        MainDB.DB_DATE_RELEASED == "N/A",
                    ),
                ),
                func.year(
                    func.str_to_date(MainDB.DB_DATE_RECEIVED_CENT, "%Y-%m-%d")
                ).in_(years),
            )
        )

    if doc_types:
        query = query.filter(MainDB.DB_TYPE_DOC_RELEASED.in_(doc_types))
    if processing_types:
        query = query.filter(MainDB.DB_PROCESSING_TYPE.in_(processing_types))
    if entry_types:
        query = _entry_type_filter(query, entry_types)
    if app_statuses:
        query = query.filter(MainDB.DB_APP_STATUS.in_(app_statuses))
    if app_types:  # ← CHANGED
        query = query.filter(MainDB.DB_APP_TYPE.in_(app_types))
    if classification:  # ← NEW
        query = query.filter(MainDB.DB_PROD_CLASS_PRESCRIP == classification)

    rows = (
        query.group_by(ApplicationLogs.application_step)
        .order_by(func.count(ApplicationLogs.id).desc())
        .all()
    )

    total = sum(r[1] for r in rows)

    return {
        "total_in_progress": total,
        "data": [{"step": r[0], "count": int(r[1])} for r in rows],
    }


# Workflow order of the steps (values are UPPERCASE).
# Adjust this list to match the real application_step values in your data.
# Steps that are not listed here are placed at the end, alphabetically.
STEP_ORDER = [
    "DECKING",
    "S&E",
    "QUALITY EVALUATION",
    "CHECKING",
]

_NONE_LABEL = "(none)"


def _clean_text(col):
    """Trim the value and map NULL / empty strings to a visible placeholder."""
    return func.coalesce(func.nullif(func.trim(col), ""), _NONE_LABEL)


def _processing_type_expr():
    """
    Collapse every "Regular ..." variant (Regular (2014) ... Regular 2026,
    Regular( 2022), etc.) into a single "Regular" bucket. Other processing
    types (FRP and CRP, COPP-CFS-GLE, GLE, ...) are kept as they are.
    """
    return case(
        (
            func.upper(func.trim(MainDB.DB_PROCESSING_TYPE)).like("REGULAR%"),
            "Regular",
        ),
        else_=_clean_text(MainDB.DB_PROCESSING_TYPE),
    )


def _entry_type_expr():
    """
    Treat a missing / empty entry type as ORIGINAL (the column default), and
    upper-case the rest so ORIGINAL / Original / original share one bucket.
    """
    return func.upper(
        func.coalesce(func.nullif(func.trim(MainDB.DB_ENTRY_TYPE), ""), "ORIGINAL")
    )


def _step_sort_key(step: str):
    try:
        return (0, STEP_ORDER.index(step), step)
    except ValueError:
        return (1, 0, step)


def get_evaluator_app_types(
    db: Session,
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
) -> dict:
    """
    Per user, per application_step and per product combination
    (DB_PROD_CLASS_PRESCRIP / DB_PROCESSING_TYPE / DB_ENTRY_TYPE):
      - count    : distinct applications decked to the user in that step
      - open     : of those, how many threads are still Open
      - avg_days : average days from decked to accomplished (completed rows only,
                   negative / invalid durations are ignored)
    Users are grouped by unit.

    Response shape:
      columns : every product combination found in the data
      steps   : every application_step found in the data (workflow order)
      units[].members[].stats[combo_key][step] = {count, open, avg_days}
      units[].members[].totals[step]           = decked count across combos
      units[].totals[step]                     = decked count across members
    """
    step_expr = func.upper(_clean_text(ApplicationLogs.application_step))

    base = _exclude_action_types(
        db.query(
            ApplicationLogs.user_id.label("user_id"),
            ApplicationLogs.main_db_id.label("main_db_id"),
            step_expr.label("step"),
            _clean_text(MainDB.DB_PROD_CLASS_PRESCRIP).label("prescription"),
            _processing_type_expr().label("processing_type"),
            _entry_type_expr().label("entry_type"),
            func.coalesce(_date_assigned_expr(), ApplicationLogs.start_date).label(
                "decked_at"
            ),
            ApplicationLogs.accomplished_date.label("accomplished_at"),
            ApplicationLogs.del_thread.label("del_thread"),
        )
        .join(MainDB, MainDB.DB_ID == ApplicationLogs.main_db_id)
        .filter(ApplicationLogs.user_id.isnot(None))
    ).subquery()

    q = db.query(
        base.c.user_id,
        base.c.step,
        base.c.prescription,
        base.c.processing_type,
        base.c.entry_type,
        func.count(distinct(base.c.main_db_id)).label("total"),
        func.count(
            distinct(
                case(
                    (
                        func.upper(func.trim(base.c.del_thread)) == "OPEN",
                        base.c.main_db_id,
                    )
                )
            )
        ).label("open_count"),
        func.avg(
            case(
                (
                    base.c.accomplished_at >= base.c.decked_at,
                    func.timestampdiff(
                        literal_column("SECOND"),
                        base.c.decked_at,
                        base.c.accomplished_at,
                    ),
                )
            )
        ).label("avg_secs"),
    )
    if date_from:
        q = q.filter(
            base.c.decked_at >= datetime.combine(date_from, datetime.min.time())
        )
    if date_to:
        q = q.filter(base.c.decked_at <= datetime.combine(date_to, datetime.max.time()))
    rows = q.group_by(
        base.c.user_id,
        base.c.step,
        base.c.prescription,
        base.c.processing_type,
        base.c.entry_type,
    ).all()

    # Columns = every product combination, steps = every step in the data
    columns_map: dict[str, dict] = {}
    steps: set[str] = set()
    stats: dict[int, dict] = {}
    totals: dict[int, dict] = {}
    for r in rows:
        key = f"{r.prescription}|{r.processing_type}|{r.entry_type}"
        columns_map.setdefault(
            key,
            {
                "key": key,
                "prescription": r.prescription,
                "processing_type": r.processing_type,
                "entry_type": r.entry_type,
            },
        )
        steps.add(r.step)
        stats.setdefault(r.user_id, {}).setdefault(key, {})[r.step] = {
            "count": int(r.total),
            "open": int(r.open_count),
            "avg_days": (
                round(float(r.avg_secs) / 86400, 1) if r.avg_secs is not None else None
            ),
        }
        user_totals = totals.setdefault(r.user_id, {})
        user_totals[r.step] = user_totals.get(r.step, 0) + int(r.total)

    columns = sorted(
        columns_map.values(),
        key=lambda c: (c["prescription"], c["processing_type"], c["entry_type"]),
    )
    ordered_steps = sorted(steps, key=_step_sort_key)

    def build_member(user_id: int, name: str) -> dict:
        return {
            "user_id": user_id,
            "name": name,
            "stats": stats.get(user_id, {}),  # sparse: only combos this user has
            "totals": totals.get(user_id, {}),
        }

    memberships = (
        db.query(Unit.id, Unit.name, User.id, User.first_name, User.surname)
        .join(LeadAssignment, LeadAssignment.unit_id == Unit.id)
        .join(User, User.id == LeadAssignment.member_user_id)
        .filter(LeadAssignment.is_active.is_(True), Unit.is_active.is_(True))
        .order_by(Unit.name, User.surname)
        .all()
    )

    units: dict[int, dict] = {}
    seen = set()
    for unit_id, unit_name, uid, first, last in memberships:
        if (unit_id, uid) in seen:
            continue
        seen.add((unit_id, uid))
        unit = units.setdefault(
            unit_id, {"unit_id": unit_id, "unit_name": unit_name, "members": []}
        )
        unit["members"].append(build_member(uid, f"{first} {last}".strip()))

    result = list(units.values())

    # Users that have activity but no active unit assignment
    assigned_ids = {uid for (_, uid) in seen}
    orphan_ids = [uid for uid in stats if uid not in assigned_ids]
    if orphan_ids:
        orphans = db.query(User).filter(User.id.in_(orphan_ids)).all()
        result.append(
            {
                "unit_id": None,
                "unit_name": "No Unit",
                "members": sorted(
                    (
                        build_member(u.id, f"{u.first_name} {u.surname}".strip())
                        for u in orphans
                    ),
                    key=lambda m: m["name"],
                ),
            }
        )

    for unit in result:
        unit_totals: dict[str, int] = {}
        for m in unit["members"]:
            for step_name, n in m["totals"].items():
                unit_totals[step_name] = unit_totals.get(step_name, 0) + n
        unit["totals"] = unit_totals

    return {"columns": columns, "steps": ordered_steps, "units": result}


def get_evaluator_daily_activity(
    db: Session,
    step: Optional[str] = None,
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    group_by: str = "day",
) -> list[dict]:
    """
    Per user and per day (or month / year), how many applications were:
      - received  : decked to the user (same decked date rule as
                    get_evaluator_app_types: accomplished_date of the closest
                    earlier log, falling back to start_date)
      - completed : accomplished by the user (accomplished_date)

    Each metric is bucketed and date-filtered by its OWN date, so "completed
    on Nov 5" counts everything finished that day, no matter when it was
    decked.

    Returns a flat list, one row per (unit, user, period):
      { unit_id, unit_name, user_id, name, date, received, completed }
    `date` is YYYY-MM-DD, YYYY-MM or YYYY depending on group_by.
    A user in several active units appears under each of them; a user with
    activity but no active unit appears under "No Unit". Users with no
    activity in the range are not returned.
    """
    fmt = {"day": "%Y-%m-%d", "month": "%Y-%m", "year": "%Y"}.get(group_by, "%Y-%m-%d")
    step_expr = func.upper(_clean_text(ApplicationLogs.application_step))

    base_q = _exclude_action_types(
        db.query(
            ApplicationLogs.user_id.label("user_id"),
            ApplicationLogs.main_db_id.label("main_db_id"),
            step_expr.label("step"),
            func.coalesce(_date_assigned_expr(), ApplicationLogs.start_date).label(
                "decked_at"
            ),
            ApplicationLogs.accomplished_date.label("accomplished_at"),
        )
        .join(MainDB, MainDB.DB_ID == ApplicationLogs.main_db_id)
        .filter(ApplicationLogs.user_id.isnot(None))
    )
    if step:
        base_q = base_q.filter(step_expr == step.strip().upper())
    base = base_q.subquery()

    # One application is counted once per user per period. With "all steps"
    # an application that passes through two steps counts once per step,
    # same as the totals in the By application type view.
    app_key = (
        base.c.main_db_id if step else func.concat(base.c.main_db_id, "|", base.c.step)
    )

    start_dt = datetime.combine(date_from, datetime.min.time()) if date_from else None
    end_dt = datetime.combine(date_to, datetime.max.time()) if date_to else None

    def _count_by_period(date_col):
        q = db.query(
            base.c.user_id.label("user_id"),
            func.date_format(date_col, fmt).label("period"),
            func.count(distinct(app_key)).label("cnt"),
        ).filter(date_col.isnot(None))
        if start_dt:
            q = q.filter(date_col >= start_dt)
        if end_dt:
            q = q.filter(date_col <= end_dt)
        return q.group_by(base.c.user_id, "period").all()

    counts: dict[tuple, dict] = {}
    for r in _count_by_period(base.c.decked_at):
        counts.setdefault((r.user_id, r.period), {"received": 0, "completed": 0})
        counts[(r.user_id, r.period)]["received"] = int(r.cnt)
    for r in _count_by_period(base.c.accomplished_at):
        counts.setdefault((r.user_id, r.period), {"received": 0, "completed": 0})
        counts[(r.user_id, r.period)]["completed"] = int(r.cnt)

    if not counts:
        return []

    # Units of each user (same membership rule as get_evaluator_app_types)
    memberships = (
        db.query(Unit.id, Unit.name, User.id, User.first_name, User.surname)
        .join(LeadAssignment, LeadAssignment.unit_id == Unit.id)
        .join(User, User.id == LeadAssignment.member_user_id)
        .filter(LeadAssignment.is_active.is_(True), Unit.is_active.is_(True))
        .all()
    )
    names: dict[int, str] = {}
    units_of: dict[int, list] = {}
    for unit_id, unit_name, uid, first, last in memberships:
        names[uid] = f"{first} {last}".strip()
        pair = (unit_id, unit_name)
        user_units = units_of.setdefault(uid, [])
        if pair not in user_units:
            user_units.append(pair)

    # Users with activity but no active unit assignment
    active_ids = {uid for (uid, _) in counts}
    orphan_ids = [uid for uid in active_ids if uid not in units_of]
    if orphan_ids:
        for u in db.query(User).filter(User.id.in_(orphan_ids)).all():
            names[u.id] = f"{u.first_name} {u.surname}".strip()
            units_of[u.id] = [(None, "No Unit")]

    rows: list[dict] = []
    for (uid, period), v in counts.items():
        for unit_id, unit_name in units_of.get(uid, [(None, "No Unit")]):
            rows.append(
                {
                    "unit_id": unit_id,
                    "unit_name": unit_name,
                    "user_id": uid,
                    "name": names.get(uid, f"User {uid}"),
                    "date": period,
                    "received": v["received"],
                    "completed": v["completed"],
                }
            )

    rows.sort(key=lambda r: (r["unit_name"], r["name"], r["date"]))
    return rows


def get_in_progress_summary(db: Session) -> dict:
    """
    In-progress task count per active user, with:
      - the user's unit (team) from the active LeadAssignment
      - the user's group (functional role) from that SAME assignment, so the
        unit and the role always belong together
      - a breakdown by application type, classification, processing type and
        entry type (one entry per combination, so the UI can regroup it by
        any single dimension)

    The in_progress number uses the same rule as get_users_task_summary
    (count of application_logs rows with status IN PROGRESS, excluding
    REROUTE / REASSIGNMENT), so the totals match the In Progress modal.
    MainDB is outer-joined so a log without a MainDB row is still counted.

    A user assigned to several units is shown under the first one
    (alphabetical), so no task is counted twice. A user without an active
    assignment falls back to their first UserGroup and has no unit.
    """
    rows = (
        _exclude_action_types(
            db.query(
                ApplicationLogs.user_id.label("user_id"),
                _clean_text(MainDB.DB_APP_TYPE).label("app_type"),
                _clean_text(MainDB.DB_PROD_CLASS_PRESCRIP).label("classification"),
                _processing_type_expr().label("processing_type"),
                _entry_type_expr().label("entry_type"),
                func.count(ApplicationLogs.id).label("cnt"),
            )
            .outerjoin(MainDB, MainDB.DB_ID == ApplicationLogs.main_db_id)
            .filter(
                ApplicationLogs.user_id.isnot(None),
                func.upper(ApplicationLogs.application_status) == "IN PROGRESS",
            )
        )
        .group_by(
            ApplicationLogs.user_id,
            "app_type",
            "classification",
            "processing_type",
            "entry_type",
        )
        .all()
    )

    # user_id -> { (app_type, classification, processing_type, entry_type): count }
    combos_by_user: dict[int, dict[tuple, int]] = {}
    for r in rows:
        key = (
            r.app_type or "N/A",
            r.classification or "N/A",
            r.processing_type or "N/A",
            r.entry_type or "N/A",
        )
        bucket = combos_by_user.setdefault(r.user_id, {})
        bucket[key] = bucket.get(key, 0) + int(r.cnt)

    # user_id -> (unit_id, unit_name, group_id, group_name) from the first
    # active assignment (unit and role come from the same row)
    assignment_rows = (
        db.query(
            LeadAssignment.member_user_id,
            Unit.id,
            Unit.name,
            Group.id,
            Group.name,
        )
        .join(Unit, Unit.id == LeadAssignment.unit_id)
        .join(Group, Group.id == LeadAssignment.group_id)
        .filter(LeadAssignment.is_active.is_(True), Unit.is_active.is_(True))
        .order_by(Unit.name, Group.name)
        .all()
    )
    assignment_of: dict[int, tuple] = {}
    for member_id, unit_id, unit_name, group_id, group_name in assignment_rows:
        assignment_of.setdefault(member_id, (unit_id, unit_name, group_id, group_name))

    # Fallback group for users without an active assignment
    user_group_rows = (
        db.query(UserGroup.user_id, Group.id, Group.name)
        .join(Group, Group.id == UserGroup.group_id)
        .order_by(Group.name)
        .all()
    )
    fallback_group_of: dict[int, tuple] = {}
    for user_id, group_id, group_name in user_group_rows:
        fallback_group_of.setdefault(user_id, (group_id, group_name))

    users = db.query(User).filter(User.is_active == True).all()  # noqa: E712

    data = []
    for u in users:
        combos = combos_by_user.get(u.id, {})
        if u.id in assignment_of:
            unit_id, unit_name, group_id, group_name = assignment_of[u.id]
        else:
            unit_id, unit_name = None, None
            group_id, group_name = fallback_group_of.get(u.id, (None, None))
        data.append(
            {
                "user_id": u.id,
                "full_name": f"{u.first_name} {u.surname}".strip(),
                "unit_id": unit_id,
                "unit_name": unit_name,
                "group_id": group_id,
                "group_name": group_name,
                "in_progress": sum(combos.values()),
                "by_type": [
                    {
                        "app_type": app_type,
                        "classification": classification,
                        "processing_type": processing_type,
                        "entry_type": entry_type,
                        "count": n,
                    }
                    for (
                        app_type,
                        classification,
                        processing_type,
                        entry_type,
                    ), n in sorted(combos.items(), key=lambda kv: -kv[1])
                ],
            }
        )

    data.sort(key=lambda d: -d["in_progress"])
    return {"total_users": len(data), "data": data}


# ── Workload drill-down (records behind a Workload number) ────────────────
def _activity_base(db: Session, step: Optional[str] = None):
    """Same row set used by get_evaluator_app_types / get_evaluator_daily_activity."""
    step_expr = func.upper(_clean_text(ApplicationLogs.application_step))
    q = _exclude_action_types(
        db.query(
            ApplicationLogs.user_id.label("user_id"),
            ApplicationLogs.main_db_id.label("main_db_id"),
            step_expr.label("step"),
            _clean_text(MainDB.DB_PROD_CLASS_PRESCRIP).label("prescription"),
            _processing_type_expr().label("processing_type"),
            _entry_type_expr().label("entry_type"),
            func.coalesce(_date_assigned_expr(), ApplicationLogs.start_date).label(
                "decked_at"
            ),
            ApplicationLogs.accomplished_date.label("accomplished_at"),
            ApplicationLogs.del_thread.label("del_thread"),
        )
        .join(MainDB, MainDB.DB_ID == ApplicationLogs.main_db_id)
        .filter(ApplicationLogs.user_id.isnot(None))
    )
    if step:
        q = q.filter(step_expr == step.strip().upper())
    return q.subquery()


def get_workload_records(
    db: Session,
    metric: str = "received",  # received (decked) | completed
    user_id: Optional[int] = None,
    unit_id: Optional[int] = None,
    step: Optional[str] = None,
    period: Optional[str] = None,  # YYYY-MM-DD | YYYY-MM | YYYY
    group_by: str = "day",
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    prescription: Optional[str] = None,
    processing_type: Optional[str] = None,
    entry_type: Optional[str] = None,
    open_only: bool = False,
    require_date: bool = False,
    page: int = 1,
    page_size: int = 50,
    search: Optional[str] = None,
    status: Optional[str] = None,
    doc_type: Optional[str] = None,
    received_from: Optional[str] = None,
    received_to: Optional[str] = None,
    released_from: Optional[str] = None,
    released_to: Optional[str] = None,
) -> dict:
    from app.crud.analytics import _doc_key_expr, _status_key_expr

    metric = "completed" if metric == "completed" else "received"
    fmt = {"day": "%Y-%m-%d", "month": "%Y-%m", "year": "%Y"}.get(group_by, "%Y-%m-%d")
    base = _activity_base(db, step)
    date_col = base.c.accomplished_at if metric == "completed" else base.c.decked_at

    f = []
    user_ids = None
    if user_id is not None:
        user_ids = [user_id]
    elif unit_id is not None:
        user_ids = [
            r[0]
            for r in db.query(LeadAssignment.member_user_id)
            .filter(
                LeadAssignment.unit_id == unit_id,
                LeadAssignment.is_active.is_(True),
            )
            .all()
        ]
    if user_ids is not None:
        f.append(base.c.user_id.in_(user_ids))

    if require_date or metric == "completed":
        f.append(date_col.isnot(None))
    if period:
        f.append(func.date_format(date_col, fmt) == period)
    if date_from:
        f.append(date_col >= datetime.combine(date_from, datetime.min.time()))
    if date_to:
        f.append(date_col <= datetime.combine(date_to, datetime.max.time()))
    if prescription:
        f.append(base.c.prescription == prescription)
    if processing_type:
        f.append(base.c.processing_type == processing_type)
    if entry_type:
        f.append(base.c.entry_type == entry_type)
    if open_only:
        f.append(func.upper(func.trim(base.c.del_thread)) == "OPEN")

    # One row per (user, application, step) — the same unit the counts use.
    g = (
        db.query(
            base.c.user_id.label("user_id"),
            base.c.main_db_id.label("main_db_id"),
            base.c.step.label("step"),
            func.min(base.c.decked_at).label("decked_at"),
            func.max(base.c.accomplished_at).label("accomplished_at"),
        )
        .filter(*f)
        .group_by(base.c.user_id, base.c.main_db_id, base.c.step)
        .subquery()
    )

    doc_key = _doc_key_expr()
    status_key = _status_key_expr()
    rec_d = func.str_to_date(func.left(MainDB.DB_DATE_RECEIVED_CENT, 10), "%Y-%m-%d")
    rel_d = func.str_to_date(func.left(MainDB.DB_DATE_RELEASED, 10), "%Y-%m-%d")

    def scoped(q, use_status=True, use_doc=True):
        q = (
            q.select_from(g)
            .join(MainDB, MainDB.DB_ID == g.c.main_db_id)
            .outerjoin(User, User.id == g.c.user_id)
        )
        if search:
            q = q.filter(func.concat(MainDB.DB_DTN, "").like(f"%{search}%"))
        if use_status and status:
            q = q.filter(status_key == status)
        if use_doc and doc_type:
            q = q.filter(doc_key == doc_type)
        if received_from:
            q = q.filter(rec_d >= received_from)
        if received_to:
            q = q.filter(rec_d <= received_to)
        if released_from:
            q = q.filter(rel_d >= released_from)
        if released_to:
            q = q.filter(rel_d <= released_to)
        return q

    rows_q = scoped(
        db.query(
            MainDB.DB_ID,
            MainDB.DB_DTN,
            MainDB.DB_ENTRY_TYPE,
            MainDB.DB_DATE_RECEIVED_CENT,
            MainDB.DB_DATE_RELEASED,
            MainDB.DB_TYPE_DOC_RELEASED,
            MainDB.DB_APP_STATUS,
            MainDB.DB_PROD_BR_NAME,
            MainDB.DB_PROD_GEN_NAME,
            MainDB.DB_SECPA_EXP_DATE,
            g.c.step.label("step"),
            g.c.decked_at.label("decked_at"),
            g.c.accomplished_at.label("accomplished_at"),
            User.username.label("username"),
            User.first_name.label("first_name"),
            User.surname.label("surname"),
        )
    )
    total = rows_q.count()
    rows = (
        rows_q.order_by(g.c.decked_at.asc(), MainDB.DB_ID.asc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )

    status_rows = (
        scoped(
            db.query(status_key.label("k"), func.count(MainDB.DB_ID).label("n")),
            use_status=False,
        )
        .group_by("k")
        .all()
    )
    status_counts = sorted(
        [{"key": r.k, "count": int(r.n or 0)} for r in status_rows],
        key=lambda x: (-x["count"], x["key"]),
    )
    doc_rows = (
        scoped(
            db.query(doc_key.label("k"), func.count(MainDB.DB_ID).label("n")),
            use_doc=False,
        )
        .group_by("k")
        .all()
    )
    doc_type_counts = sorted(
        [{"key": r.k, "count": int(r.n or 0)} for r in doc_rows],
        key=lambda x: (-x["count"], x["key"]),
    )

    def _d(v):
        return str(v)[:10] if v else None

    return {
        "total": total,
        "page": page,
        "page_size": page_size,
        "status_counts": status_counts,
        "doc_type_counts": doc_type_counts,
        "data": [
            {
                "db_id": r.DB_ID,
                "dtn": str(r.DB_DTN) if r.DB_DTN else None,
                "entry_type": r.DB_ENTRY_TYPE or None,
                "date_received_cent": _d(r.DB_DATE_RECEIVED_CENT),
                "date_released": _d(r.DB_DATE_RELEASED),
                "secpa_exp_date": _d(r.DB_SECPA_EXP_DATE),
                "type_doc_released": r.DB_TYPE_DOC_RELEASED or None,
                "app_status": r.DB_APP_STATUS or None,
                "brand_name": r.DB_PROD_BR_NAME or None,
                "generic_name": r.DB_PROD_GEN_NAME or None,
                "step": r.step,
                "decked_at": _d(r.decked_at),
                "completed_at": _d(r.accomplished_at),
                "evaluator": (
                    f"{r.first_name or ''} {r.surname or ''}".strip()
                    or r.username
                    or None
                ),
            }
            for r in rows
        ],
    }
