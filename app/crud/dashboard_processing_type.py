# app/crud/dashboard_processing_type.py

from sqlalchemy.orm import Session
from sqlalchemy import func, extract, case, or_, Integer
from typing import Optional, List
from datetime import date

from app.models.application_logs import ApplicationLogs
from app.models.main_db import MainDB
from app.crud.dashboard_filters import apply_counting_filters

UNSPECIFIED = "Unspecified"
DEFAULT_ENTRY_TYPE = "ORIGINAL"

_MONTH_LABELS = [
    "",
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
]


def _type_col():
    """Trimmed, upper-cased processing type. Blank or NULL becomes 'Unspecified'."""
    return func.coalesce(
        func.nullif(func.upper(func.trim(MainDB.DB_PROCESSING_TYPE)), ""),
        UNSPECIFIED,
    )


def _entry_col():
    """Trimmed, upper-cased entry type. Blank or NULL is treated as ORIGINAL."""
    return func.coalesce(
        func.nullif(func.upper(func.trim(MainDB.DB_ENTRY_TYPE)), ""),
        DEFAULT_ENTRY_TYPE,
    )


def _scoped_query(
    db: Session,
    user_id: int,
    processing_type: Optional[str] = None,
    entry_types: Optional[List[str]] = None,
):
    """Counted log rows of the user joined to MainDB, optionally narrowed
    to one processing type and/or a set of entry types."""
    q = apply_counting_filters(
        db.query(ApplicationLogs).join(
            MainDB, ApplicationLogs.main_db_id == MainDB.DB_ID
        ),
        user_id,
    )
    if processing_type:
        wanted = processing_type.strip().upper()
        if wanted == UNSPECIFIED.upper():
            q = q.filter(
                or_(
                    MainDB.DB_PROCESSING_TYPE.is_(None),
                    func.trim(MainDB.DB_PROCESSING_TYPE) == "",
                )
            )
        else:
            q = q.filter(func.upper(func.trim(MainDB.DB_PROCESSING_TYPE)) == wanted)
    if entry_types:
        wanted_entries = [t.strip().upper() for t in entry_types if t and t.strip()]
        if wanted_entries:
            q = q.filter(_entry_col().in_(wanted_entries))
    return q


# ─────────────────────────────────────────────────────────
# Summary (one row per processing type, with entry type breakdown)
# ─────────────────────────────────────────────────────────
def get_processing_type_summary(
    db: Session,
    user_id: int,
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
) -> dict:
    """
    Per processing type counts for the user, each with a per entry type breakdown:
    - received  = counted log rows by start_date (same as Total Received)
    - completed = COMPLETED log rows by accomplished_date (same as Completed)
    """
    type_expr = _type_col().label("ptype")
    entry_expr = _entry_col().label("etype")

    q_recv = _scoped_query(db, user_id)
    if date_from:
        q_recv = q_recv.filter(func.date(ApplicationLogs.start_date) >= date_from)
    if date_to:
        q_recv = q_recv.filter(func.date(ApplicationLogs.start_date) <= date_to)

    recv_rows = (
        q_recv.with_entities(
            type_expr, entry_expr, func.count(ApplicationLogs.id).label("n")
        )
        .group_by(type_expr, entry_expr)
        .all()
    )

    q_done = _scoped_query(db, user_id).filter(
        ApplicationLogs.application_status == "COMPLETED",
        ApplicationLogs.accomplished_date.isnot(None),
    )
    if date_from:
        q_done = q_done.filter(
            func.date(ApplicationLogs.accomplished_date) >= date_from
        )
    if date_to:
        q_done = q_done.filter(func.date(ApplicationLogs.accomplished_date) <= date_to)

    done_rows = (
        q_done.with_entities(
            type_expr, entry_expr, func.count(ApplicationLogs.id).label("n")
        )
        .group_by(type_expr, entry_expr)
        .all()
    )

    merged = {}

    def slot(ptype, etype):
        row = merged.setdefault(
            ptype, {"received": 0, "completed": 0, "entry_types": {}}
        )
        entry = row["entry_types"].setdefault(etype, {"received": 0, "completed": 0})
        return row, entry

    for r in recv_rows:
        row, entry = slot(r.ptype, r.etype)
        row["received"] += int(r.n)
        entry["received"] += int(r.n)
    for r in done_rows:
        row, entry = slot(r.ptype, r.etype)
        row["completed"] += int(r.n)
        entry["completed"] += int(r.n)

    rows = []
    for name, v in merged.items():
        entry_list = [
            {
                "entry_type": et,
                "received": ev["received"],
                "completed": ev["completed"],
            }
            for et, ev in v["entry_types"].items()
        ]
        entry_list.sort(
            key=lambda e: (-e["received"], -e["completed"], e["entry_type"])
        )
        rows.append(
            {
                "processing_type": name,
                "received": v["received"],
                "completed": v["completed"],
                "entry_types": entry_list,
            }
        )
    rows.sort(key=lambda r: (-r["received"], -r["completed"], r["processing_type"]))

    return {
        "rows": rows,
        "total_received": sum(r["received"] for r in rows),
        "total_completed": sum(r["completed"] for r in rows),
    }


# ─────────────────────────────────────────────────────────
# Time series for one processing type (chart + period table)
# ─────────────────────────────────────────────────────────
def _bucket_exprs(col, breakdown: str):
    if breakdown == "day":
        return [func.date(col).label("d")]
    if breakdown == "month":
        return [
            extract("year", col).cast(Integer).label("yr"),
            extract("month", col).cast(Integer).label("mo"),
        ]
    return [extract("year", col).cast(Integer).label("yr")]


def _bucket_label(row, breakdown: str) -> str:
    if breakdown == "day":
        return str(row.d.day) if hasattr(row.d, "day") else str(row.d)
    if breakdown == "month":
        return _MONTH_LABELS[row.mo]
    return str(row.yr) if row.yr is not None else "No date"


def _sort_key(label: str, breakdown: str) -> int:
    try:
        return _MONTH_LABELS.index(label) if breakdown == "month" else int(label)
    except (ValueError, TypeError):
        return 10**9  # non-numeric buckets (e.g. "No date") go last


def get_processing_type_chart(
    db: Session,
    user_id: int,
    username: str,
    breakdown: str,
    processing_type: Optional[str] = None,
    entry_types: Optional[List[str]] = None,
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
) -> dict:
    """
    received / on_process are bucketed by start_date,
    completed is bucketed by accomplished_date (same rules as the Insights chart).
    processing_type=None means all processing types.
    entry_types=None means all entry types.
    """
    breakdown = breakdown.lower().strip()
    if breakdown not in ("day", "month", "year"):
        raise ValueError(
            f"Invalid breakdown '{breakdown}'. Must be 'day', 'month', or 'year'."
        )

    # Received and on process, by start_date
    start_col = ApplicationLogs.start_date
    start_exprs = _bucket_exprs(start_col, breakdown)
    q = _scoped_query(db, user_id, processing_type, entry_types)
    if date_from:
        q = q.filter(func.date(start_col) >= date_from)
    if date_to:
        q = q.filter(func.date(start_col) <= date_to)

    on_process_expr = func.sum(
        case(
            (
                (ApplicationLogs.application_status == "IN PROGRESS")
                & (ApplicationLogs.del_thread == "Open"),
                1,
            ),
            else_=0,
        )
    ).label("on_process")

    start_rows = (
        q.with_entities(
            *start_exprs,
            func.count(ApplicationLogs.id).label("received"),
            on_process_expr,
        )
        .group_by(*start_exprs)
        .all()
    )

    # Completed, by accomplished_date
    done_col = ApplicationLogs.accomplished_date
    done_exprs = _bucket_exprs(done_col, breakdown)
    q_done = _scoped_query(db, user_id, processing_type, entry_types).filter(
        ApplicationLogs.application_status == "COMPLETED",
        done_col.isnot(None),
    )
    if date_from:
        q_done = q_done.filter(func.date(done_col) >= date_from)
    if date_to:
        q_done = q_done.filter(func.date(done_col) <= date_to)

    done_rows = (
        q_done.with_entities(*done_exprs, func.count(ApplicationLogs.id).label("n"))
        .group_by(*done_exprs)
        .all()
    )

    merged = {}
    for r in start_rows:
        merged[_bucket_label(r, breakdown)] = {
            "received": int(r.received or 0),
            "completed": 0,
            "on_process": int(r.on_process or 0),
        }
    for r in done_rows:
        label = _bucket_label(r, breakdown)
        entry = merged.setdefault(
            label, {"received": 0, "completed": 0, "on_process": 0}
        )
        entry["completed"] = int(r.n or 0)

    data = []
    for label in sorted(merged, key=lambda lb: _sort_key(lb, breakdown)):
        v = merged[label]
        rate = round(v["completed"] / v["received"] * 100, 1) if v["received"] else None
        data.append(
            {
                "label": label,
                "received": v["received"],
                "completed": v["completed"],
                "on_process": v["on_process"],
                "target": 0,
                "completed_rate": rate,
            }
        )

    total_received = sum(p["received"] for p in data)
    total_completed = sum(p["completed"] for p in data)
    total_on_process = sum(p["on_process"] for p in data)

    return {
        "username": username,
        "breakdown": breakdown,
        "processing_type": processing_type,
        "date_from": date_from,
        "date_to": date_to,
        "data": data,
        "total_received": total_received,
        "total_completed": total_completed,
        "total_on_process": total_on_process,
        "total_target": 0,
        "overall_completed_rate": (
            round(total_completed / total_received * 100, 1) if total_received else None
        ),
    }
