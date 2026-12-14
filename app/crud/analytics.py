# app/crud/analytics.py

from sqlalchemy.orm import Session
from sqlalchemy import and_, case, func, Float, Integer, literal, or_
from app.models.main_db import MainDB

MONTH_ABBR = {
    1: "Jan",
    2: "Feb",
    3: "Mar",
    4: "Apr",
    5: "May",
    6: "Jun",
    7: "Jul",
    8: "Aug",
    9: "Sep",
    10: "Oct",
    11: "Nov",
    12: "Dec",
}


def _base_query(db, year="All", month="All", prescription="All", entry_types=None):
    q = db.query(MainDB)
    if prescription != "All":
        q = q.filter(MainDB.DB_PROD_CLASS_PRESCRIP == prescription)
    entry_list = _entry_keys(entry_types)
    if entry_list:
        q = q.filter(_entry_key_expr().in_(entry_list))
    if year != "All":
        q = q.filter(
            func.year(
                func.str_to_date(func.left(MainDB.DB_DATE_RELEASED, 10), "%Y-%m-%d")
            )
            == int(year)
        )
        if month != "All":
            q = q.filter(
                func.month(
                    func.str_to_date(func.left(MainDB.DB_DATE_RELEASED, 10), "%Y-%m-%d")
                )
                == int(month)
            )
    return q


def _doc_norm():
    """
    Normalized doc type: trimmed, upper-cased, single spaces,
    exactly one space before "(".  "Letter(Withdrawal)" and
    "LETTER  (WITHDRAWAL)" both become "LETTER (WITHDRAWAL)".
    Requires MySQL 8+ or MariaDB 10.0.5+ (REGEXP_REPLACE).
    """
    col = func.regexp_replace(
        func.trim(MainDB.DB_TYPE_DOC_RELEASED), r"[[:space:]]*\(", " ("
    )
    col = func.regexp_replace(col, r"[[:space:]]+", " ")
    return func.upper(col)


def _cpr_case():
    """CPR released = normalized doc type is CPR AND status is COMPLETED."""
    return func.sum(case((and_(_doc_norm() == "CPR", _is_completed()), 1), else_=0))


def _lod_case():
    """LOD released = normalized doc type is LOD AND status is COMPLETED."""
    return func.sum(case((and_(_doc_norm() == "LOD", _is_completed()), 1), else_=0))


def _on_process_case():
    return func.sum(
        case(
            (
                or_(
                    MainDB.DB_APP_STATUS.ilike("ON-PROCESS"),
                    MainDB.DB_APP_STATUS.ilike("ON PROCESS"),
                ),
                1,
            ),
            else_=0,
        )
    )


def _completed_case():
    return func.sum(case((MainDB.DB_APP_STATUS.ilike("COMPLETED"), 1), else_=0))


CPR_EXPIRY_FIELD = "DB_SECPA_EXP_DATE"


def _in_progress_case():
    return func.sum(
        case(
            (
                or_(
                    MainDB.DB_APP_STATUS.ilike("IN PROGRESS"),
                    MainDB.DB_APP_STATUS.ilike("IN-PROGRESS"),
                ),
                1,
            ),
            else_=0,
        )
    )


def _is_completed():
    return func.upper(func.trim(MainDB.DB_APP_STATUS)) == "COMPLETED"


def _is_in_progress():
    return or_(
        MainDB.DB_APP_STATUS.ilike("IN PROGRESS"),
        MainDB.DB_APP_STATUS.ilike("IN-PROGRESS"),
    )


def _doc_completed_case(pattern):
    """Count of rows whose doc type matches `pattern` AND status is COMPLETED."""
    return func.sum(
        case(
            (and_(MainDB.DB_TYPE_DOC_RELEASED.ilike(pattern), _is_completed()), 1),
            else_=0,
        )
    )


def _cpr_expiry_cases():
    """(expired, not_expired) counts among COMPLETED CPR rows, by expiry date vs today."""
    col = getattr(MainDB, CPR_EXPIRY_FIELD)
    exp_date = func.str_to_date(func.left(col, 10), "%Y-%m-%d")
    is_cpr = and_(_doc_norm() == "CPR", _is_completed())
    expired = func.sum(
        case(
            (and_(is_cpr, exp_date.isnot(None), exp_date < func.curdate()), 1),
            else_=0,
        )
    )
    not_expired = func.sum(
        case(
            (and_(is_cpr, exp_date.isnot(None), exp_date >= func.curdate()), 1),
            else_=0,
        )
    )
    return expired, not_expired


def _wd_diff(start_col, end_col):
    _LUT = literal("0123444401233334012222340111123400012345001234550")
    n = func.datediff(end_col, start_col)
    w1 = func.weekday(start_col)
    w2 = func.weekday(end_col)
    return func.floor(n / 7) * 5 + func.cast(
        func.substr(_LUT, w1 * 7 + w2 + 1, 1), Integer
    )


# ── 1. Available Years ────────────────────────────────────────
def get_analytics_available_years(db: Session) -> list:
    date_col = func.str_to_date(func.left(MainDB.DB_DATE_RELEASED, 10), "%Y-%m-%d")
    year_col = func.year(date_col)
    rows = (
        db.query(year_col.label("yr"))
        .filter(
            MainDB.DB_DATE_RELEASED.isnot(None),
            MainDB.DB_DATE_RELEASED != "",
            MainDB.DB_DATE_RELEASED != "N/A",
            date_col.isnot(None),
            year_col >= 2000,
            year_col <= 2100,
        )
        .distinct()
        .all()
    )
    years = sorted({r.yr for r in rows if r.yr})
    return ["All"] + [str(y) for y in years]


# ── 2. Stat Cards Summary ─────────────────────────────────────
def get_analytics_summary(
    db: Session,
    year: str = "All",
    month: str = "All",
    prescription: str = "All",
    entry_types: str = None,
) -> dict:
    cpr_expired_expr, cpr_not_expired_expr = _cpr_expiry_cases()
    row = (
        _base_query(db, year, month, prescription, entry_types)
        .with_entities(
            func.count(MainDB.DB_ID).label("total"),
            _cpr_case().label("cpr"),
            _lod_case().label("lod"),
            _on_process_case().label("on_process"),
            _in_progress_case().label("in_progress"),
            _completed_case().label("completed"),
            _cpr_case().label("cpr_completed"),
            _lod_case().label("lod_completed"),
            cpr_expired_expr.label("cpr_expired"),
            cpr_not_expired_expr.label("cpr_not_expired"),
        )
        .one()
    )
    total = int(row.total or 0)
    cpr = int(row.cpr or 0)
    cpr_completed = int(row.cpr_completed or 0)
    cpr_expired = int(row.cpr_expired or 0)
    cpr_not_expired = int(row.cpr_not_expired or 0)
    return {
        "total": total,
        "cpr": cpr,
        "lod": int(row.lod or 0),
        "on_process": int(row.on_process or 0),
        "in_progress": int(row.in_progress or 0),
        "completed": int(row.completed or 0),
        "cpr_expired": cpr_expired,
        "cpr_not_expired": cpr_not_expired,
        "cpr_completed": cpr_completed,
        "lod_completed": int(row.lod_completed or 0),
        # completed CPR rows with no (or unreadable) expiry date
        "cpr_no_expiry": max(cpr_completed - cpr_expired - cpr_not_expired, 0),
        "approval_rate": round(cpr / total * 100, 1) if total else 0.0,
    }


# ── 3. Trend Chart ────────────────────────────────────────────
def get_analytics_trend(
    db: Session,
    year: str = "All",
    month: str = "All",
    prescription: str = "All",
) -> list:
    by_year = year == "All"

    rel_date = func.str_to_date(func.left(MainDB.DB_DATE_RELEASED, 10), "%Y-%m-%d")
    rec_date = func.str_to_date(func.left(MainDB.DB_DATE_RECEIVED_CENT, 10), "%Y-%m-%d")

    rel_grp = (func.year(rel_date) if by_year else func.month(rel_date)).label("grp")
    rec_grp = (func.year(rec_date) if by_year else func.month(rec_date)).label("grp")

    # CPR / LOD / Completed: bucketed by release date
    released_rows = (
        _base_query(db, year, month, prescription)
        .filter(
            MainDB.DB_DATE_RELEASED.isnot(None),
            MainDB.DB_DATE_RELEASED != "",
            MainDB.DB_DATE_RELEASED != "N/A",
            rel_date.isnot(None),
            func.year(rel_date) >= 2000,
            func.year(rel_date) <= 2100,
        )
        .with_entities(
            rel_grp,
            _cpr_case().label("cpr"),
            _lod_case().label("lod"),
            _completed_case().label("completed"),
        )
        .group_by("grp")
        .all()
    )

    # In Progress: not released yet, so bucketed by received date
    ip_q = db.query(
        rec_grp,
        _in_progress_case().label("in_progress"),
    ).filter(
        MainDB.DB_DATE_RECEIVED_CENT.isnot(None),
        MainDB.DB_DATE_RECEIVED_CENT != "",
        MainDB.DB_DATE_RECEIVED_CENT != "N/A",
        rec_date.isnot(None),
        func.year(rec_date) >= 2000,
        func.year(rec_date) <= 2100,
    )
    if prescription != "All":
        ip_q = ip_q.filter(MainDB.DB_PROD_CLASS_PRESCRIP == prescription)
    if not by_year:
        ip_q = ip_q.filter(func.year(rec_date) == int(year))
        if month != "All":
            ip_q = ip_q.filter(func.month(rec_date) == int(month))
    ip_rows = ip_q.group_by("grp").all()

    # Merge both result sets by bucket
    buckets = {}
    for r in released_rows:
        if r.grp is None:
            continue
        buckets[int(r.grp)] = {
            "cpr": int(r.cpr or 0),
            "lod": int(r.lod or 0),
            "completed": int(r.completed or 0),
            "in_progress": 0,
        }
    for r in ip_rows:
        if r.grp is None:
            continue
        b = buckets.setdefault(
            int(r.grp), {"cpr": 0, "lod": 0, "completed": 0, "in_progress": 0}
        )
        b["in_progress"] = int(r.in_progress or 0)

    result = []
    for key in sorted(buckets):
        label = str(key) if by_year else MONTH_ABBR.get(key, str(key))
        result.append({"label": label, **buckets[key]})
    return result


# ── 3b. Received vs Released trend (+ received breakdown) ─────
def get_analytics_received_released_trend(
    db: Session,
    years: list = None,
    month: str = "All",
    prescription: str = "All",
    group_by: str = "auto",  # auto | month | year
    entry_types: str = None,  # pipe-separated; __NONE__ = blank; empty = all
) -> dict:
    """
    Received : valid DB_DATE_RECEIVED_CENT, bucketed by that date.
    Released : COMPLETED with valid DB_DATE_RELEASED, bucketed by that date.
    Breakdown: received applications in scope split into
               released (COMPLETED) / in_progress / other.

    Bucketing modes:
      month       -> one year selected, keys 1..12
      year        -> keys are years
      year_month  -> several years (or all) cut by month, keys "YYYY-MM"
    group_by="auto" keeps the old behaviour (one year -> month, else year).
    """
    years = sorted(int(y) for y in (years or []))
    if group_by == "month":
        mode = "month" if len(years) == 1 else "year_month"
    elif group_by == "year":
        mode = "year"
    else:
        mode = "month" if len(years) == 1 else "year"

    rec = func.str_to_date(func.left(MainDB.DB_DATE_RECEIVED_CENT, 10), "%Y-%m-%d")
    rel = func.str_to_date(func.left(MainDB.DB_DATE_RELEASED, 10), "%Y-%m-%d")
    rec_valid = _valid_date_cond(MainDB.DB_DATE_RECEIVED_CENT)
    rel_valid = _valid_date_cond(MainDB.DB_DATE_RELEASED)

    def scoped(q, d, valid):
        q = q.filter(valid)
        if prescription != "All":
            q = q.filter(MainDB.DB_PROD_CLASS_PRESCRIP == prescription)
        if years:
            q = q.filter(func.year(d).in_(years))
        if len(years) == 1 and month != "All":
            q = q.filter(func.month(d) == int(month))
        entry_list = _entry_keys(entry_types)
        if entry_list:
            q = q.filter(_entry_key_expr().in_(entry_list))
        return q

    def bucket(d):
        if mode == "year":
            return func.year(d)
        if mode == "month":
            return func.month(d)
        return func.date_format(d, "%Y-%m")

    def norm(v):
        return str(v) if mode == "year_month" else int(v)

    rec_rows = (
        scoped(
            db.query(bucket(rec).label("k"), func.count(MainDB.DB_ID).label("n")),
            rec,
            rec_valid,
        )
        .group_by("k")
        .all()
    )
    rel_rows = (
        scoped(
            db.query(bucket(rel).label("k"), func.count(MainDB.DB_ID).label("n")),
            rel,
            rel_valid,
        )
        .filter(_is_completed())
        .group_by("k")
        .all()
    )
    ip_rows = (
        scoped(
            db.query(bucket(rec).label("k"), func.count(MainDB.DB_ID).label("n")),
            rec,
            rec_valid,
        )
        .filter(_is_in_progress())
        .group_by("k")
        .all()
    )

    b = scoped(
        db.query(
            func.count(MainDB.DB_ID).label("total"),
            func.sum(case((and_(_is_completed(), rel_valid), 1), else_=0)).label(
                "released"
            ),
            func.sum(case((_is_in_progress(), 1), else_=0)).label("in_progress"),
        ),
        rec,
        rec_valid,
    ).one()

    received = int(b.total or 0)
    released_of_received = int(b.released or 0)
    in_progress = int(b.in_progress or 0)
    # Same records as the line chart's "Released" series
    released = sum(int(r.n or 0) for r in rel_rows if r.k is not None)

    rc = {norm(r.k): int(r.n or 0) for r in rec_rows if r.k is not None}
    rl = {norm(r.k): int(r.n or 0) for r in rel_rows if r.k is not None}
    ip = {norm(r.k): int(r.n or 0) for r in ip_rows if r.k is not None}
    keys = sorted(set(rc) | set(rl) | set(ip))

    if mode == "month" and keys:
        keys = list(range(1, max(keys) + 1))  # no gaps between Jan and the last month
    elif mode == "year_month" and keys:
        lo, hi = keys[0], keys[-1]
        pool = years or range(int(lo[:4]), int(hi[:4]) + 1)
        # every month of the chosen years, trimmed to the range that has data
        keys = [
            f"{y}-{m:02d}"
            for y in pool
            for m in range(1, 13)
            if lo <= f"{y}-{m:02d}" <= hi
        ]

    def label_of(k):
        if mode == "year":
            return str(k)
        if mode == "month":
            return MONTH_ABBR.get(k, str(k))
        y, m = k.split("-")
        return f"{MONTH_ABBR[int(m)]} {y}"

    return {
        "group_by": mode,
        "data": [
            {
                "key": k,
                "label": label_of(k),
                "received": rc.get(k, 0),
                "released": rl.get(k, 0),
                "in_progress": ip.get(k, 0),
            }
            for k in keys
        ],
        "breakdown": {
            "received": received,
            "released": released,
            "released_of_received": released_of_received,
            "in_progress": in_progress,
            "other": max(received - released_of_received - in_progress, 0),
        },
    }


def _class_key_expr():
    """Product classification key; blank -> __NONE__."""
    return case(
        (MainDB.DB_PROD_CLASS_PRESCRIP.is_(None), "__NONE__"),
        (func.trim(MainDB.DB_PROD_CLASS_PRESCRIP) == "", "__NONE__"),
        else_=MainDB.DB_PROD_CLASS_PRESCRIP,
    )


def _trend_scope(kind, years, month, prescription, bucket):
    """Shared scope for the Received/Released records and their timeline.
    years : list of years (empty / None = all years)
    bucket: the month when exactly one year is selected, otherwise the year
    """
    years = [int(y) for y in (years or [])]
    on_release = kind in ("released", "received_released")
    date_col = MainDB.DB_DATE_RELEASED if on_release else MainDB.DB_DATE_RECEIVED_CENT
    d = func.str_to_date(func.left(date_col, 10), "%Y-%m-%d")

    scope = [_valid_date_cond(date_col)]
    if prescription != "All":
        scope.append(MainDB.DB_PROD_CLASS_PRESCRIP == prescription)
    if years:
        scope.append(func.year(d).in_(years))
        if len(years) == 1 and month != "All":
            scope.append(func.month(d) == int(month))
    if bucket is not None:
        scope.append(
            (func.month(d) if len(years) == 1 else func.year(d)) == int(bucket)
        )

    # Released = COMPLETED *with* a valid Date Released (same rule as the line chart)
    released_ok = and_(_is_completed(), _valid_date_cond(MainDB.DB_DATE_RELEASED))
    if kind == "released":
        scope.append(_is_completed())
    elif kind == "received_released":
        scope.append(released_ok)
    elif kind == "received_in_progress":
        scope.append(_is_in_progress())
    elif kind == "received_other":
        scope.append(case((or_(released_ok, _is_in_progress()), 1), else_=0) == 0)
    return scope, d


# ── 3c. Received vs Released — record drill-down ──────────────
def get_analytics_trend_records(
    db: Session,
    years: list = None,
    month: str = "All",
    prescription: str = "All",
    kind: str = "received",
    bucket: int = None,
    page: int = 1,
    page_size: int = 50,
    search: str = None,
    status: str = None,
    doc_type: str = None,
    entry_types: str = None,
    app_types: str = None,
    classification: str = None,
    received_from=None,
    received_to=None,
    released_from=None,
    released_to=None,
) -> dict:
    """
    kind: received | released | received_released | received_in_progress | received_other
    bucket: the clicked year (when several years) or month (when one year is set).
    """

    scope, d = _trend_scope(kind, years, month, prescription, bucket)
    scope += _date_range_conds(received_from, received_to, released_from, released_to)

    app_key = _app_key_expr()
    app_list = _entry_keys(app_types)
    scope_no_app = list(scope)
    if app_list:
        scope.append(app_key.in_(app_list))

    doc_key = _doc_key_expr()
    status_key = _status_key_expr()
    class_key = _class_key_expr()

    entry_key = _entry_key_expr()
    entry_list = _entry_keys(entry_types)

    def narrowed(q, use_status=True, use_doc=True, use_class=True, use_entry=True):
        if search:
            q = q.filter(func.concat(MainDB.DB_DTN, "").like(f"%{search}%"))
        if use_status and status:
            q = q.filter(status_key == status)
        if use_doc and doc_type:
            q = q.filter(doc_key == doc_type)
        if use_class and classification:
            q = q.filter(class_key == classification)
        if use_entry and entry_list:
            q = q.filter(entry_key.in_(entry_list))
        return q

    rows_q = narrowed(
        db.query(
            MainDB.DB_ID,
            MainDB.DB_DTN,
            MainDB.DB_DATE_RECEIVED_CENT,
            MainDB.DB_DATE_RELEASED,
            MainDB.DB_TYPE_DOC_RELEASED,
            MainDB.DB_APP_STATUS,
            MainDB.DB_ENTRY_TYPE,
            MainDB.DB_PROD_BR_NAME,
            MainDB.DB_PROD_GEN_NAME,
        ).filter(*scope)
    )
    total = rows_q.count()
    rows = (
        rows_q.order_by(d.asc(), MainDB.DB_ID.asc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )

    status_rows = (
        narrowed(
            db.query(status_key.label("k"), func.count(MainDB.DB_ID).label("n")).filter(
                *scope
            ),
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
        narrowed(
            db.query(doc_key.label("k"), func.count(MainDB.DB_ID).label("n")).filter(
                *scope
            ),
            use_doc=False,
        )
        .group_by("k")
        .all()
    )
    doc_type_counts = sorted(
        [{"key": r.k, "count": int(r.n or 0)} for r in doc_rows],
        key=lambda x: (-x["count"], x["key"]),
    )

    class_rows = (
        narrowed(
            db.query(class_key.label("k"), func.count(MainDB.DB_ID).label("n")).filter(
                *scope
            ),
            use_class=False,
        )
        .group_by("k")
        .all()
    )
    class_counts = sorted(
        [{"key": r.k, "count": int(r.n or 0)} for r in class_rows],
        key=lambda x: (-x["count"], x["key"]),
    )

    entry_rows = (
        narrowed(
            db.query(entry_key.label("k"), func.count(MainDB.DB_ID).label("n")).filter(
                *scope
            ),
            use_entry=False,
        )
        .group_by("k")
        .all()
    )
    entry_type_counts = _sorted_counts(entry_rows)

    app_rows = (
        narrowed(
            db.query(app_key.label("k"), func.count(MainDB.DB_ID).label("n")).filter(
                *scope_no_app
            )
        )
        .group_by("k")
        .all()
    )
    app_type_counts = _sorted_counts(app_rows)

    def _d(v):
        return str(v)[:10] if v else None

    return {
        "total": total,
        "page": page,
        "page_size": page_size,
        "status_counts": status_counts,
        "doc_type_counts": doc_type_counts,
        "entry_type_counts": entry_type_counts,
        "app_type_counts": app_type_counts,
        "class_counts": class_counts,
        "data": [
            {
                "db_id": r.DB_ID,
                "dtn": str(r.DB_DTN) if r.DB_DTN else None,
                "entry_type": r.DB_ENTRY_TYPE or None,
                "date_received_cent": _d(r.DB_DATE_RECEIVED_CENT),
                "date_released": _d(r.DB_DATE_RELEASED),
                "type_doc_released": r.DB_TYPE_DOC_RELEASED or None,
                "app_status": r.DB_APP_STATUS or None,
                "brand_name": r.DB_PROD_BR_NAME or None,
                "generic_name": r.DB_PROD_GEN_NAME or None,
            }
            for r in rows
        ],
    }


# ── 3d. Received vs Released records — timeline (year / month / day) ──
def get_analytics_trend_timeline(
    db: Session,
    years: list = None,
    month: str = "All",
    prescription: str = "All",
    kind: str = "received",
    bucket: int = None,
    group_by: str = "year",  # year | month | day
    bucket_year: int = None,  # needed for month / day
    bucket_month: int = None,  # needed for day
    basis: str = None,  # received | released (date the bars are cut by)
    search: str = None,
    status: str = None,
    doc_type: str = None,
    entry_types: str = None,
    app_types: str = None,
    classification: str = None,
) -> dict:
    import calendar

    scope, _ = _trend_scope(kind, years, month, prescription, bucket)

    if basis not in ("received", "released"):
        basis = "released" if kind in ("released", "received_released") else "received"
    date_col = (
        MainDB.DB_DATE_RELEASED if basis == "released" else MainDB.DB_DATE_RECEIVED_CENT
    )
    t = func.str_to_date(func.left(date_col, 10), "%Y-%m-%d")
    valid = _valid_date_cond(date_col)

    doc_key = _doc_key_expr()
    status_key = _status_key_expr()
    class_key = _class_key_expr()

    entry_key = _entry_key_expr()
    entry_list = _entry_keys(entry_types)

    app_key = _app_key_expr()
    app_list = _entry_keys(app_types)

    def narrowed(q):
        if search:
            q = q.filter(func.concat(MainDB.DB_DTN, "").like(f"%{search}%"))
        if status:
            q = q.filter(status_key == status)
        if doc_type:
            q = q.filter(doc_key == doc_type)
        if classification:
            q = q.filter(class_key == classification)
        if entry_list:
            q = q.filter(entry_key.in_(entry_list))
        if app_list:
            q = q.filter(app_key.in_(app_list))
        return q

    if group_by == "day" and bucket_year and bucket_month:
        mode, expr = "day", func.day(t)
    elif group_by in ("month", "day") and bucket_year:
        mode, expr = "month", func.month(t)
    else:
        mode, expr = "year", func.year(t)

    q = narrowed(
        db.query(expr.label("k"), func.count(MainDB.DB_ID).label("n")).filter(
            *scope, valid
        )
    )
    if mode in ("month", "day"):
        q = q.filter(func.year(t) == int(bucket_year))
    if mode == "day":
        q = q.filter(func.month(t) == int(bucket_month))

    counts = {int(r.k): int(r.n or 0) for r in q.group_by("k").all() if r.k is not None}

    if mode == "day":
        last = calendar.monthrange(int(bucket_year), int(bucket_month))[1]
        data = [
            {"key": d, "label": str(d), "count": counts.get(d, 0)}
            for d in range(1, last + 1)
        ]
    elif mode == "month":
        data = [
            {"key": m, "label": MONTH_ABBR[m], "count": counts.get(m, 0)}
            for m in range(1, 13)
        ]
    else:
        data = [{"key": y, "label": str(y), "count": counts[y]} for y in sorted(counts)]

    no_date = int(
        narrowed(db.query(func.count(MainDB.DB_ID))).filter(*scope, ~valid).scalar()
        or 0
    )

    return {
        "group_by": mode,
        "basis": basis,
        "data": data,
        "no_date": no_date,
        "total": sum(x["count"] for x in data),
    }


# ── 4. By Classification ──────────────────────────────────────
def get_analytics_by_classification(
    db: Session,
    year: str = "All",
    month: str = "All",
    prescription: str = "All",
    status: str = "all",  # all | completed | in_progress
) -> list:
    # Step 1: get all distinct doc types dynamically
    doc_types = (
        db.query(MainDB.DB_TYPE_DOC_RELEASED)
        .filter(
            MainDB.DB_TYPE_DOC_RELEASED.isnot(None),
            MainDB.DB_TYPE_DOC_RELEASED != "",
        )
        .distinct()
        .all()
    )
    doc_types = [r[0] for r in doc_types if r[0]]

    # Step 2: build dynamic SUM(CASE WHEN ...) per doc type
    dynamic_cols = [
        func.sum(case((MainDB.DB_TYPE_DOC_RELEASED == dt, 1), else_=0)).label(dt)
        for dt in doc_types
    ]

    # Step 3: run the main query
    q = _base_query(db, year, month, prescription).filter(
        MainDB.DB_PROD_CLASS_PRESCRIP.isnot(None),
        MainDB.DB_PROD_CLASS_PRESCRIP != "",
    )
    if status == "completed":
        q = q.filter(_is_completed())
    elif status == "in_progress":
        q = q.filter(_is_in_progress())

    rows = (
        q.with_entities(
            MainDB.DB_PROD_CLASS_PRESCRIP.label("type"),
            func.count(MainDB.DB_ID).label("count"),
            *dynamic_cols,
        )
        .group_by(MainDB.DB_PROD_CLASS_PRESCRIP)
        .order_by(func.count(MainDB.DB_ID).desc())
        .all()
    )

    result = []
    for r in rows:
        entry = {
            "type": r.type,
            "count": int(r.count or 0),
            "by_doc_type": {dt: int(getattr(r, dt) or 0) for dt in doc_types},
        }
        result.append(entry)

    return result, doc_types


# ── 4b. By Classification — record drill-down ─────────────────
def get_analytics_classification_records(
    db: Session,
    year: str = "All",
    month: str = "All",
    prescription: str = "All",
    classification: str = None,  # None = all classes (used by the "By Doc" pie)
    tab: str = "completed",  # completed | in_progress
    page: int = 1,
    page_size: int = 50,
    search: str = None,
    status: str = None,
    doc_type: str = None,
    entry_types: str = None,
    received_from=None,
    received_to=None,
    released_from=None,
    released_to=None,
) -> dict:
    scope = [
        MainDB.DB_PROD_CLASS_PRESCRIP.isnot(None),
        MainDB.DB_PROD_CLASS_PRESCRIP != "",
    ]
    if classification:
        scope.append(MainDB.DB_PROD_CLASS_PRESCRIP == classification)
    scope.append(_is_in_progress() if tab == "in_progress" else _is_completed())
    scope += _date_range_conds(received_from, received_to, released_from, released_to)

    doc_key = _doc_key_expr()
    status_key = _status_key_expr()
    rel_date = func.str_to_date(func.left(MainDB.DB_DATE_RELEASED, 10), "%Y-%m-%d")

    entry_key = _entry_key_expr()
    entry_list = _entry_keys(entry_types)

    def narrowed(q, use_status=True, use_doc=True, use_entry=True):
        if search:
            q = q.filter(func.concat(MainDB.DB_DTN, "").like(f"%{search}%"))
        if use_status and status:
            q = q.filter(status_key == status)
        if use_doc and doc_type:
            q = q.filter(doc_key == doc_type)
        if use_entry and entry_list:
            q = q.filter(entry_key.in_(entry_list))
        return q

    def base():
        return _base_query(db, year, month, prescription)

    rows_q = narrowed(
        base()
        .with_entities(
            MainDB.DB_ID,
            MainDB.DB_DTN,
            MainDB.DB_DATE_RECEIVED_CENT,
            MainDB.DB_DATE_RELEASED,
            MainDB.DB_TYPE_DOC_RELEASED,
            MainDB.DB_APP_STATUS,
            MainDB.DB_ENTRY_TYPE,
            MainDB.DB_PROD_BR_NAME,
            MainDB.DB_PROD_GEN_NAME,
        )
        .filter(*scope)
    )
    total = rows_q.count()
    rows = (
        rows_q.order_by(rel_date.asc(), MainDB.DB_ID.asc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )

    entry_rows = (
        narrowed(
            base()
            .with_entities(entry_key.label("k"), func.count(MainDB.DB_ID).label("n"))
            .filter(*scope),
            use_entry=False,
        )
        .group_by("k")
        .all()
    )
    entry_type_counts = _sorted_counts(entry_rows)

    status_rows = (
        narrowed(
            base()
            .with_entities(status_key.label("k"), func.count(MainDB.DB_ID).label("n"))
            .filter(*scope),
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
        narrowed(
            base()
            .with_entities(doc_key.label("k"), func.count(MainDB.DB_ID).label("n"))
            .filter(*scope),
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
        "entry_type_counts": entry_type_counts,
        "data": [
            {
                "db_id": r.DB_ID,
                "dtn": str(r.DB_DTN) if r.DB_DTN else None,
                "entry_type": r.DB_ENTRY_TYPE or None,
                "date_received_cent": _d(r.DB_DATE_RECEIVED_CENT),
                "date_released": _d(r.DB_DATE_RELEASED),
                "type_doc_released": r.DB_TYPE_DOC_RELEASED or None,
                "app_status": r.DB_APP_STATUS or None,
                "brand_name": r.DB_PROD_BR_NAME or None,
                "generic_name": r.DB_PROD_GEN_NAME or None,
            }
            for r in rows
        ],
    }


# ── 4c. By Classification — per year / per month trend ────────
def get_analytics_classification_trend(
    db: Session,
    year: str = "All",
    month: str = "All",
    prescription: str = "All",
    classification: str = None,
    tab: str = "completed",  # completed | in_progress
    group_by: str = "year",  # year | month
    bucket_year: int = None,  # required when group_by == "month"
    basis: str = "received",  # received | released
    search: str = None,
    status: str = None,
    doc_type: str = None,
    entry_types: str = None,
) -> dict:
    date_col = (
        MainDB.DB_DATE_RELEASED if basis == "released" else MainDB.DB_DATE_RECEIVED_CENT
    )
    d = func.str_to_date(func.left(date_col, 10), "%Y-%m-%d")
    valid = _valid_date_cond(date_col)

    scope = [
        MainDB.DB_PROD_CLASS_PRESCRIP.isnot(None),
        MainDB.DB_PROD_CLASS_PRESCRIP != "",
    ]
    if classification:
        scope.append(MainDB.DB_PROD_CLASS_PRESCRIP == classification)
    scope.append(_is_in_progress() if tab == "in_progress" else _is_completed())

    doc_key = _doc_key_expr()
    status_key = _status_key_expr()

    entry_key = _entry_key_expr()
    entry_list = _entry_keys(entry_types)

    def narrowed(q):
        if search:
            q = q.filter(func.concat(MainDB.DB_DTN, "").like(f"%{search}%"))
        if status:
            q = q.filter(status_key == status)
        if doc_type:
            q = q.filter(doc_key == doc_type)
        if entry_list:
            q = q.filter(entry_key.in_(entry_list))
        return q

    def base():
        return _base_query(db, year, month, prescription).filter(*scope)

    by_month = group_by == "month" and bucket_year is not None
    bucket = func.month(d) if by_month else func.year(d)

    q = narrowed(base()).filter(valid)
    if by_month:
        q = q.filter(func.year(d) == int(bucket_year))

    rows = (
        q.with_entities(bucket.label("k"), func.count(MainDB.DB_ID).label("n"))
        .group_by("k")
        .all()
    )
    counts = {int(r.k): int(r.n or 0) for r in rows if r.k is not None}

    if by_month:
        data = [
            {"key": m, "label": MONTH_ABBR[m], "count": counts.get(m, 0)}
            for m in range(1, 13)
        ]
        no_date = 0
    else:
        data = [{"key": y, "label": str(y), "count": counts[y]} for y in sorted(counts)]
        no_date = int(
            narrowed(base())
            .filter(~valid)
            .with_entities(func.count(MainDB.DB_ID))
            .scalar()
            or 0
        )

    return {
        "group_by": "month" if by_month else "year",
        "basis": basis,
        "data": data,
        "no_date": no_date,
        "total": sum(x["count"] for x in data),
    }


# ── 5. Year-by-Year Summary ───────────────────────────────────
def get_analytics_year_summary(
    db: Session, basis: str = "released", entry_types: str = None
) -> list:
    """
    basis="released": Released is counted by the year it was released.
    basis="received": Released is counted by the year it was RECEIVED.
    entry_types: pipe-separated entry types ("__NONE__" = blank); empty = all.
    """
    basis = "received" if basis == "received" else "released"

    rel_date = func.str_to_date(func.left(MainDB.DB_DATE_RELEASED, 10), "%Y-%m-%d")
    rel_year = func.year(rel_date)
    rec_date = func.str_to_date(func.left(MainDB.DB_DATE_RECEIVED_CENT, 10), "%Y-%m-%d")
    rec_year = func.year(rec_date)

    entry_list = _entry_keys(entry_types)
    ent = [_entry_key_expr().in_(entry_list)] if entry_list else []

    group_year = rec_year if basis == "received" else rel_year

    released_filters = [
        _is_completed(),
        MainDB.DB_DATE_RELEASED.isnot(None),
        MainDB.DB_DATE_RELEASED != "",
        MainDB.DB_DATE_RELEASED != "N/A",
        rel_date.isnot(None),
        rel_year >= 2000,
        rel_year <= 2100,
    ]
    if basis == "received":
        released_filters += [
            MainDB.DB_DATE_RECEIVED_CENT.isnot(None),
            MainDB.DB_DATE_RECEIVED_CENT != "",
            MainDB.DB_DATE_RECEIVED_CENT != "N/A",
            rec_date.isnot(None),
            rec_year >= 2000,
            rec_year <= 2100,
        ]

    released_rows = (
        db.query(
            group_year.label("yr"),
            func.count(MainDB.DB_ID).label("total"),
            _cpr_case().label("cpr"),
            _lod_case().label("lod"),
            _on_process_case().label("on_process"),
            _completed_case().label("completed"),
        )
        .filter(*released_filters, *ent)
        .group_by("yr")
        .all()
    )

    received_rows = (
        db.query(
            rec_year.label("yr"),
            func.count(MainDB.DB_ID).label("received"),
            _in_progress_case().label("in_progress"),
        )
        .filter(
            MainDB.DB_DATE_RECEIVED_CENT.isnot(None),
            MainDB.DB_DATE_RECEIVED_CENT != "",
            MainDB.DB_DATE_RECEIVED_CENT != "N/A",
            rec_date.isnot(None),
            rec_year >= 2000,
            rec_year <= 2100,
            *ent,
        )
        .group_by("yr")
        .all()
    )

    date_valid = case((and_(*released_filters[1:]), 1), else_=0)
    nd = (
        db.query(
            func.count(MainDB.DB_ID).label("total"),
            _cpr_case().label("cpr"),
            _lod_case().label("lod"),
            _on_process_case().label("on_process"),
            _completed_case().label("completed"),
        )
        .filter(_is_completed(), date_valid == 0, *ent)
        .one()
    )
    rec_ok = case(
        (
            and_(
                MainDB.DB_DATE_RECEIVED_CENT.isnot(None),
                MainDB.DB_DATE_RECEIVED_CENT != "",
                MainDB.DB_DATE_RECEIVED_CENT != "N/A",
                rec_date.isnot(None),
                rec_year >= 2000,
                rec_year <= 2100,
            ),
            1,
        ),
        else_=0,
    )
    nd_received = (
        db.query(func.count(MainDB.DB_ID)).filter(rec_ok == 0, *ent).scalar() or 0
    )
    nd_in_progress = (
        db.query(_in_progress_case()).filter(rec_ok == 0, *ent).scalar() or 0
    )

    released_map = {str(r.yr): r for r in released_rows}
    received_map = {str(r.yr): int(r.received or 0) for r in received_rows}
    in_progress_map = {str(r.yr): int(r.in_progress or 0) for r in received_rows}

    result = []
    for yr in sorted(set(released_map) | set(received_map)):
        r = released_map.get(yr)
        total = int(r.total or 0) if r else 0
        cpr = int(r.cpr or 0) if r else 0
        result.append(
            {
                "year": yr,
                "received": received_map.get(yr, 0),
                "in_progress": in_progress_map.get(yr, 0),
                "total": total,
                "cpr": cpr,
                "lod": int(r.lod or 0) if r else 0,
                "on_process": int(r.on_process or 0) if r else 0,
                "completed": int(r.completed or 0) if r else 0,
                "rate": round(cpr / total * 100, 1) if total else 0.0,
            }
        )

    if int(nd.total or 0) or int(nd_received):
        result.append(
            {
                "year": "No Date",
                "received": int(nd_received),
                "in_progress": int(nd_in_progress),
                "total": int(nd.total or 0),
                "cpr": int(nd.cpr or 0),
                "lod": int(nd.lod or 0),
                "on_process": int(nd.on_process or 0),
                "completed": int(nd.completed or 0),
                "rate": 0.0,
            }
        )
    return result


def get_analytics_entry_type_options(db: Session) -> list:
    """All entry types with counts (blank -> __NONE__), most used first."""
    key = _entry_key_expr()
    rows = (
        db.query(key.label("k"), func.count(MainDB.DB_ID).label("n"))
        .group_by("k")
        .all()
    )
    return _sorted_counts(rows)


def _doc_key_expr():
    """Normalized doc-type key. Cert/Certificate -> CERT, blank -> __NONE__."""
    norm = _doc_norm()
    return case(
        (MainDB.DB_TYPE_DOC_RELEASED.is_(None), "__NONE__"),
        (norm == "", "__NONE__"),
        (norm.in_(["CERT", "CERTIFICATE"]), "CERT"),
        else_=norm,
    )


def _status_key_expr():
    """Normalized app-status key. Upper-cased, blank -> __NONE__."""
    upper = func.upper(func.trim(MainDB.DB_APP_STATUS))
    return case(
        (MainDB.DB_APP_STATUS.is_(None), "__NONE__"),
        (upper == "", "__NONE__"),
        else_=upper,
    )


def _entry_key_expr():
    """Normalized entry-type key. Upper-cased, blank -> __NONE__."""
    upper = func.upper(func.trim(MainDB.DB_ENTRY_TYPE))
    return case(
        (MainDB.DB_ENTRY_TYPE.is_(None), "__NONE__"),
        (upper == "", "__NONE__"),
        else_=upper,
    )


def _entry_keys(entry_types):
    """'CORRECTION|DEC' -> ['CORRECTION', 'DEC']"""
    return [k for k in str(entry_types or "").split("|") if k]


def _app_key_expr():
    """Normalized application-type key. Upper-cased, blank -> __NONE__."""
    upper = func.upper(func.trim(MainDB.DB_APP_TYPE))
    return case(
        (MainDB.DB_APP_TYPE.is_(None), "__NONE__"),
        (upper == "", "__NONE__"),
        else_=upper,
    )


def _sorted_counts(rows):
    return sorted(
        [{"key": r.k, "count": int(r.n or 0)} for r in rows],
        key=lambda x: (-x["count"], str(x["key"])),
    )


def _date_range_conds(
    received_from=None, received_to=None, released_from=None, released_to=None
):
    """Inclusive date-range filters on Date Received (Center) / Date Released.
    Rows whose date can't be parsed (NULL) are excluded when a bound is set."""
    rec = func.str_to_date(func.left(MainDB.DB_DATE_RECEIVED_CENT, 10), "%Y-%m-%d")
    rel = func.str_to_date(func.left(MainDB.DB_DATE_RELEASED, 10), "%Y-%m-%d")
    conds = []
    if received_from:
        conds.append(rec >= received_from)
    if received_to:
        conds.append(rec <= received_to)
    if released_from:
        conds.append(rel >= released_from)
    if released_to:
        conds.append(rel <= released_to)
    return conds


# ── 5b. Year-by-Year Summary — record drill-down ──────────────
def get_analytics_year_records(
    db: Session,
    year,  # int, or "nodate"
    kind: str = "released",
    basis: str = "released",
    page: int = 1,
    page_size: int = 50,
    search: str = None,
    status: str = None,
    doc_type: str = None,
    entry_types: str = None,
    app_types: str = None,
    received_from=None,
    received_to=None,
    released_from=None,
    released_to=None,
) -> dict:
    """
    Records behind a Year-by-Year Summary cell.
    kind="received": applications received in `year`.
    kind="released": basis="released" -> released in `year`;
                     basis="received" -> received in `year` AND already released.
    kind="in_progress": received in `year` AND IN PROGRESS.
    Facets (status / doc type / entry type / application type) ignore their own filter.
    """
    in_progress_only = kind == "in_progress"
    kind = "received" if kind in ("received", "in_progress") else "released"
    basis = "received" if basis == "received" else "released"

    rel_date = func.str_to_date(func.left(MainDB.DB_DATE_RELEASED, 10), "%Y-%m-%d")
    rel_year = func.year(rel_date)
    rec_date = func.str_to_date(func.left(MainDB.DB_DATE_RECEIVED_CENT, 10), "%Y-%m-%d")
    rec_year = func.year(rec_date)

    rel_valid = [
        MainDB.DB_DATE_RELEASED.isnot(None),
        MainDB.DB_DATE_RELEASED != "",
        MainDB.DB_DATE_RELEASED != "N/A",
        rel_date.isnot(None),
        rel_year >= 2000,
        rel_year <= 2100,
    ]
    rec_valid = [
        MainDB.DB_DATE_RECEIVED_CENT.isnot(None),
        MainDB.DB_DATE_RECEIVED_CENT != "",
        MainDB.DB_DATE_RECEIVED_CENT != "N/A",
        rec_date.isnot(None),
        rec_year >= 2000,
        rec_year <= 2100,
    ]

    no_date = str(year) == "nodate"
    if not no_date:
        year = int(year)

    rec_ok = case((and_(*rec_valid), 1), else_=0)
    rel_ok = case(
        (and_(*rel_valid, *(rec_valid if basis == "received" else [])), 1),
        else_=0,
    )

    # Which records belong to the clicked cell (same rules as year-summary)
    if no_date and kind == "received":
        scope = [rec_ok == 0]
        order_date = MainDB.DB_ID
    elif no_date:
        scope = [_is_completed(), rel_ok == 0]
        order_date = MainDB.DB_ID
    elif kind == "received":
        scope = [*rec_valid, rec_year == year]
        order_date = rec_date
    elif basis == "received":
        scope = [_is_completed(), *rel_valid, *rec_valid, rec_year == year]
        order_date = rec_date
    else:
        scope = [_is_completed(), *rel_valid, rel_year == year]
        order_date = rel_date

    if in_progress_only:
        scope.append(
            or_(
                MainDB.DB_APP_STATUS.ilike("IN PROGRESS"),
                MainDB.DB_APP_STATUS.ilike("IN-PROGRESS"),
            )
        )

    scope += _date_range_conds(received_from, received_to, released_from, released_to)

    # Application type: filtered scope for rows / other facets, plain scope for its own facet
    app_key = _app_key_expr()
    app_list = _entry_keys(app_types)
    scope_no_app = list(scope)
    if app_list:
        scope.append(app_key.in_(app_list))

    doc_key = _doc_key_expr()
    status_key = _status_key_expr()
    entry_key = _entry_key_expr()
    entry_list = _entry_keys(entry_types)

    def narrowed(q, use_status=True, use_doc=True, use_entry=True):
        if search:
            q = q.filter(func.concat(MainDB.DB_DTN, "").like(f"%{search}%"))
        if use_status and status:
            q = q.filter(status_key == status)
        if use_doc and doc_type:
            q = q.filter(doc_key == doc_type)
        if use_entry and entry_list:
            q = q.filter(entry_key.in_(entry_list))
        return q

    # ── Rows (paged) ──
    rows_q = narrowed(
        db.query(
            MainDB.DB_ID,
            MainDB.DB_DTN,
            MainDB.DB_DATE_RECEIVED_CENT,
            MainDB.DB_DATE_RELEASED,
            MainDB.DB_TYPE_DOC_RELEASED,
            MainDB.DB_APP_STATUS,
            MainDB.DB_ENTRY_TYPE,
            MainDB.DB_PROD_BR_NAME,
            MainDB.DB_PROD_GEN_NAME,
            MainDB.DB_APP_TYPE,
        ).filter(*scope)
    )
    total = rows_q.count()
    rows = (
        rows_q.order_by(order_date.asc(), MainDB.DB_ID.asc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )

    # ── Facets ──
    status_rows = (
        narrowed(
            db.query(status_key.label("k"), func.count(MainDB.DB_ID).label("n")).filter(
                *scope
            ),
            use_status=False,
        )
        .group_by("k")
        .all()
    )
    status_counts = sorted(
        [{"key": r.k, "count": int(r.n or 0)} for r in status_rows],
        key=lambda x: (-x["count"], x["key"]),
    )

    entry_rows = (
        narrowed(
            db.query(entry_key.label("k"), func.count(MainDB.DB_ID).label("n")).filter(
                *scope
            ),
            use_entry=False,
        )
        .group_by("k")
        .all()
    )
    entry_type_counts = _sorted_counts(entry_rows)

    doc_rows = (
        narrowed(
            db.query(doc_key.label("k"), func.count(MainDB.DB_ID).label("n")).filter(
                *scope
            ),
            use_doc=False,
        )
        .group_by("k")
        .all()
    )
    doc_type_counts = sorted(
        [{"key": r.k, "count": int(r.n or 0)} for r in doc_rows],
        key=lambda x: (-x["count"], x["key"]),
    )

    app_rows = (
        narrowed(
            db.query(app_key.label("k"), func.count(MainDB.DB_ID).label("n")).filter(
                *scope_no_app
            )
        )
        .group_by("k")
        .all()
    )
    app_type_counts = _sorted_counts(app_rows)

    def _d(v):
        return str(v)[:10] if v else None

    return {
        "total": total,
        "page": page,
        "page_size": page_size,
        "status_counts": status_counts,
        "doc_type_counts": doc_type_counts,
        "entry_type_counts": entry_type_counts,
        "app_type_counts": app_type_counts,
        "data": [
            {
                "db_id": r.DB_ID,
                "dtn": str(r.DB_DTN) if r.DB_DTN else None,
                "entry_type": r.DB_ENTRY_TYPE or None,
                "date_received_cent": _d(r.DB_DATE_RECEIVED_CENT),
                "date_released": _d(r.DB_DATE_RELEASED),
                "type_doc_released": r.DB_TYPE_DOC_RELEASED or None,
                "app_status": r.DB_APP_STATUS or None,
                "brand_name": r.DB_PROD_BR_NAME or None,
                "generic_name": r.DB_PROD_GEN_NAME or None,
                "app_type": r.DB_APP_TYPE or None,
            }
            for r in rows
        ],
    }


# ── 2b. Summary KPI — record drill-down (CPR / LOD) ───────────
def get_analytics_summary_records(
    db: Session,
    year: str = "All",
    month: str = "All",
    prescription: str = "All",
    doc: str = "cpr",
    expiry: str = "all",
    page: int = 1,
    page_size: int = 50,
    search: str = None,
    status: str = None,
    doc_type: str = None,
    entry_types: str = None,
    completed_only: bool = False,
    received_from=None,
    received_to=None,
    released_from=None,
    released_to=None,
) -> dict:
    """
    Records behind the CPR / LOD figures in the summary KPI hover.

    doc="cpr" | "lod"
    expiry (CPR only): "all" | "expired" | "not_expired" | "none"
    Uses the same base filters (year/month/prescription) and the same
    CPR/LOD matching as get_analytics_summary, so counts line up.
    """
    doc = "lod" if doc == "lod" else "cpr"
    pattern = "%LOD%" if doc == "lod" else "%CPR%"

    exp_col = getattr(MainDB, CPR_EXPIRY_FIELD)
    exp_date = func.str_to_date(func.left(exp_col, 10), "%Y-%m-%d")
    rel_date = func.str_to_date(func.left(MainDB.DB_DATE_RELEASED, 10), "%Y-%m-%d")

    scope = [_doc_norm() == doc.upper()]
    if completed_only:
        scope.append(_is_completed())
    scope += _date_range_conds(received_from, received_to, released_from, released_to)
    if doc == "cpr":
        if expiry == "expired":
            scope += [exp_date.isnot(None), exp_date < func.curdate()]
        elif expiry == "not_expired":
            scope += [exp_date.isnot(None), exp_date >= func.curdate()]
        elif expiry == "none":
            scope.append(exp_date.is_(None))

    doc_key = _doc_key_expr()
    status_key = _status_key_expr()

    entry_key = _entry_key_expr()
    entry_list = _entry_keys(entry_types)

    def narrowed(q, use_status=True, use_doc=True, use_entry=True):
        if search:
            q = q.filter(func.concat(MainDB.DB_DTN, "").like(f"%{search}%"))
        if use_status and status:
            q = q.filter(status_key == status)
        if use_doc and doc_type:
            q = q.filter(doc_key == doc_type)
        if use_entry and entry_list:
            q = q.filter(entry_key.in_(entry_list))
        return q

    def base():
        return _base_query(db, year, month, prescription)

    # ── Rows (paged) ──
    rows_q = narrowed(
        base()
        .with_entities(
            MainDB.DB_ID,
            MainDB.DB_DTN,
            MainDB.DB_DATE_RECEIVED_CENT,
            MainDB.DB_DATE_RELEASED,
            MainDB.DB_TYPE_DOC_RELEASED,
            MainDB.DB_APP_STATUS,
            MainDB.DB_ENTRY_TYPE,
            MainDB.DB_PROD_BR_NAME,
            MainDB.DB_PROD_GEN_NAME,
            MainDB.DB_APP_TYPE,
            exp_col.label("secpa_exp"),
        )
        .filter(*scope)
    )
    total = rows_q.count()
    rows = (
        rows_q.order_by(rel_date.asc(), MainDB.DB_ID.asc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )

    # ── Facet: status counts (ignores status filter) ──
    status_rows = (
        narrowed(
            base()
            .with_entities(status_key.label("k"), func.count(MainDB.DB_ID).label("n"))
            .filter(*scope),
            use_status=False,
        )
        .group_by("k")
        .all()
    )
    status_counts = sorted(
        [{"key": r.k, "count": int(r.n or 0)} for r in status_rows],
        key=lambda x: (-x["count"], x["key"]),
    )

    # ── Facet: entry type counts (ignores entry type filter) ──
    entry_rows = (
        narrowed(
            base()
            .with_entities(entry_key.label("k"), func.count(MainDB.DB_ID).label("n"))
            .filter(*scope),
            use_entry=False,
        )
        .group_by("k")
        .all()
    )
    entry_type_counts = _sorted_counts(entry_rows)

    # ── Facet: doc type counts (ignores doc type filter) ──
    doc_rows = (
        narrowed(
            base()
            .with_entities(doc_key.label("k"), func.count(MainDB.DB_ID).label("n"))
            .filter(*scope),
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
        "entry_type_counts": entry_type_counts,
        "data": [
            {
                "db_id": r.DB_ID,
                "dtn": str(r.DB_DTN) if r.DB_DTN else None,
                "entry_type": r.DB_ENTRY_TYPE or None,
                "date_received_cent": _d(r.DB_DATE_RECEIVED_CENT),
                "date_released": _d(r.DB_DATE_RELEASED),
                "secpa_exp_date": _d(r.secpa_exp),
                "type_doc_released": r.DB_TYPE_DOC_RELEASED or None,
                "app_status": r.DB_APP_STATUS or None,
                "brand_name": r.DB_PROD_BR_NAME or None,
                "generic_name": r.DB_PROD_GEN_NAME or None,
            }
            for r in rows
        ],
    }


# ── 5c. Data completeness (Date Received / Date Released) ─────
def _valid_date_cond(col):
    """True when `col` holds a readable YYYY-MM-DD date between 2000 and 2100."""
    d = func.str_to_date(func.left(col, 10), "%Y-%m-%d")
    y = func.year(d)
    return and_(
        col.isnot(None),
        col != "",
        col != "N/A",
        d.isnot(None),
        y >= 2000,
        y <= 2100,
    )


# ── 5d. In Progress "as of" comparison (one received year) ────
def get_analytics_in_progress_as_of(
    db: Session,
    year: int,
    date_a,
    date_b,
) -> dict:
    """
    How many applications received in `year` were still pending on each date.

    There is no status history, so "pending on D" is rebuilt from release dates:
      received on or before D, AND
      (status is IN PROGRESS now, OR COMPLETED with a valid release date after D)

    For D = today this matches the In Progress column of the Year Summary
    (as long as no record has a received date in the future).
    """
    rec = func.str_to_date(func.left(MainDB.DB_DATE_RECEIVED_CENT, 10), "%Y-%m-%d")
    rel = func.str_to_date(func.left(MainDB.DB_DATE_RELEASED, 10), "%Y-%m-%d")
    rec_valid = _valid_date_cond(MainDB.DB_DATE_RECEIVED_CENT)
    rel_valid = _valid_date_cond(MainDB.DB_DATE_RELEASED)

    def count_as_of(d) -> int:
        pending = or_(
            _is_in_progress(),
            and_(_is_completed(), rel_valid, rel > d),
        )
        return int(
            db.query(func.count(MainDB.DB_ID))
            .filter(rec_valid, func.year(rec) == int(year), rec <= d, pending)
            .scalar()
            or 0
        )

    return {
        "year": int(year),
        "date_a": str(date_a),
        "date_b": str(date_b),
        "a": count_as_of(date_a),
        "b": count_as_of(date_b),
    }


def get_analytics_in_progress_daily_reduction(
    db: Session,
    year: int,
    date_a,
    date_b,
) -> dict:
    """
    Daily movement of the In Progress backlog for each day in (date_a, date_b].

    released: received in `year` before D, COMPLETED, released on D
              (gross number that left the backlog on D)
    entered : received in `year` on D and still pending after D
              (gross number that joined the backlog on D)
    reduced : released - entered
              (equals pending(D - 1) - pending(D), the same rule used by
              get_analytics_in_progress_as_of, so the sum of all days equals
              the "Reduced" card)
    """
    rec = func.str_to_date(func.left(MainDB.DB_DATE_RECEIVED_CENT, 10), "%Y-%m-%d")
    rel = func.str_to_date(func.left(MainDB.DB_DATE_RELEASED, 10), "%Y-%m-%d")
    rec_valid = _valid_date_cond(MainDB.DB_DATE_RECEIVED_CENT)
    rel_valid = _valid_date_cond(MainDB.DB_DATE_RELEASED)
    year_scope = [rec_valid, func.year(rec) == int(year)]

    released_rows = (
        db.query(rel.label("d"), func.count(MainDB.DB_ID).label("n"))
        .filter(
            *year_scope,
            _is_completed(),
            rel_valid,
            rel > date_a,
            rel <= date_b,
            rec < rel,
        )
        .group_by("d")
        .all()
    )

    arrived_rows = (
        db.query(rec.label("d"), func.count(MainDB.DB_ID).label("n"))
        .filter(
            *year_scope,
            rec > date_a,
            rec <= date_b,
            or_(
                _is_in_progress(),
                and_(_is_completed(), rel_valid, rel > rec),
            ),
        )
        .group_by("d")
        .all()
    )

    released = {}
    for r in released_rows:
        if r.d is not None:
            released[str(r.d)] = int(r.n or 0)

    entered = {}
    for r in arrived_rows:
        if r.d is not None:
            entered[str(r.d)] = int(r.n or 0)

    data = []
    for k in sorted(set(released) | set(entered)):
        rel_n = released.get(k, 0)
        ent_n = entered.get(k, 0)
        data.append(
            {
                "date": k,
                "released": rel_n,
                "entered": ent_n,
                "reduced": rel_n - ent_n,
            }
        )

    return {
        "year": int(year),
        "date_a": str(date_a),
        "date_b": str(date_b),
        "total": sum(x["reduced"] for x in data),
        "total_released": sum(x["released"] for x in data),
        "total_entered": sum(x["entered"] for x in data),
        "data": data,
    }


def get_analytics_in_progress_day_summary(
    db: Session,
    year: int,
    day,
) -> dict:
    """
    Breakdown by processing type of one day of the daily reduction.

    released: received in `year` before `day`, COMPLETED, released on `day`
              (these left the In Progress backlog on that day)
    entered : received in `year` on `day` and still pending after `day`
              (these joined the In Progress backlog on that day)

    Uses the same rules as get_analytics_in_progress_daily_reduction, so
    released.total - entered.total equals that day's net value.
    """
    rec = func.str_to_date(func.left(MainDB.DB_DATE_RECEIVED_CENT, 10), "%Y-%m-%d")
    rel = func.str_to_date(func.left(MainDB.DB_DATE_RELEASED, 10), "%Y-%m-%d")
    rec_valid = _valid_date_cond(MainDB.DB_DATE_RECEIVED_CENT)
    rel_valid = _valid_date_cond(MainDB.DB_DATE_RELEASED)
    year_scope = [rec_valid, func.year(rec) == int(year)]
    proc_key = _proc_key_expr()

    released_rows = (
        db.query(proc_key.label("k"), func.count(MainDB.DB_ID).label("n"))
        .filter(
            *year_scope,
            _is_completed(),
            rel_valid,
            rel == day,
            rec < rel,
        )
        .group_by("k")
        .all()
    )

    entered_rows = (
        db.query(proc_key.label("k"), func.count(MainDB.DB_ID).label("n"))
        .filter(
            *year_scope,
            rec == day,
            or_(
                _is_in_progress(),
                and_(_is_completed(), rel_valid, rel > rec),
            ),
        )
        .group_by("k")
        .all()
    )

    released = _sorted_counts(released_rows)
    entered = _sorted_counts(entered_rows)
    released_total = sum(x["count"] for x in released)
    entered_total = sum(x["count"] for x in entered)

    return {
        "year": int(year),
        "date": str(day),
        "released": {"total": released_total, "by_processing": released},
        "entered": {"total": entered_total, "by_processing": entered},
        "net": released_total - entered_total,
    }


def _quality_exprs():
    """(rec_ok, rel_ok, doc_ok, expects, expects_doc, complete, ref_year, timeline_ok)."""
    rec_date = func.str_to_date(func.left(MainDB.DB_DATE_RECEIVED_CENT, 10), "%Y-%m-%d")
    rel_date = func.str_to_date(func.left(MainDB.DB_DATE_RELEASED, 10), "%Y-%m-%d")

    rec_ok = _valid_date_cond(MainDB.DB_DATE_RECEIVED_CENT)
    rel_ok = _valid_date_cond(MainDB.DB_DATE_RELEASED)

    # coalesce -> never NULL, so the boolean logic below stays two-valued
    status = func.upper(func.trim(func.coalesce(MainDB.DB_APP_STATUS, "")))
    doc = func.trim(func.coalesce(MainDB.DB_TYPE_DOC_RELEASED, ""))
    doc_ok = doc != ""

    # Date Released is only expected once the application is COMPLETED
    expects = status == "COMPLETED"
    # Type of Doc Released is expected when COMPLETED, or when a release date exists
    expects_doc = or_(expects, rel_ok)

    # Citizen Charter timeline is expected on every record (blank / N/A = missing)
    tl = func.upper(func.trim(func.coalesce(MainDB.DB_TIMELINE_CITIZEN_CHARTER, "")))
    timeline_ok = and_(tl != "", tl != "N/A")

    complete = and_(
        rec_ok,
        or_(~expects, rel_ok),
        or_(~expects_doc, doc_ok),
        timeline_ok,
    )
    ref_year = case(
        (rec_ok, func.year(rec_date)),
        (rel_ok, func.year(rel_date)),
        else_=None,
    )
    return (
        rec_ok,
        rel_ok,
        doc_ok,
        expects,
        expects_doc,
        complete,
        ref_year,
        timeline_ok,
    )


def get_analytics_data_quality(db: Session) -> list:
    (
        rec_ok,
        rel_ok,
        doc_ok,
        expects,
        expects_doc,
        complete,
        ref_year,
        timeline_ok,
    ) = _quality_exprs()

    rows = (
        db.query(
            ref_year.label("yr"),
            func.count(MainDB.DB_ID).label("total"),
            func.sum(case((rec_ok, 1), else_=0)).label("n_rec"),
            func.sum(case((expects, 1), else_=0)).label("n_exp"),
            func.sum(case((and_(expects, rel_ok), 1), else_=0)).label("n_rel"),
            func.sum(case((expects_doc, 1), else_=0)).label("n_expdoc"),
            func.sum(case((and_(expects_doc, doc_ok), 1), else_=0)).label("n_doc"),
            func.sum(case((timeline_ok, 1), else_=0)).label("n_tl"),
            func.sum(case((complete, 1), else_=0)).label("n_done"),
        )
        .group_by("yr")
        .all()
    )

    out = []
    for r in rows:
        total = int(r.total or 0)
        n_rec = int(r.n_rec or 0)
        n_exp = int(r.n_exp or 0)
        n_rel = int(r.n_rel or 0)
        n_expdoc = int(r.n_expdoc or 0)
        n_doc = int(r.n_doc or 0)
        n_tl = int(r.n_tl or 0)
        n_done = int(r.n_done or 0)
        out.append(
            {
                "year": str(r.yr) if r.yr is not None else "No Date",
                "total": total,
                "received_filled": n_rec,
                "missing_received": total - n_rec,
                "release_expected": n_exp,
                "released_filled": n_rel,
                "missing_released": n_exp - n_rel,
                "doc_expected": n_expdoc,
                "doc_filled": n_doc,
                "missing_doc": n_expdoc - n_doc,
                "timeline_filled": n_tl,
                "missing_timeline": total - n_tl,
                "complete": n_done,
                "incomplete": total - n_done,
                "completeness": round(n_done / total * 100, 1) if total else 0.0,
            }
        )

    out.sort(
        key=lambda x: (
            x["year"] == "No Date",
            int(x["year"]) if x["year"] != "No Date" else 0,
        )
    )
    return out


def get_analytics_quality_records(
    db: Session,
    year: str = "all",
    issue: str = "incomplete",
    page: int = 1,
    page_size: int = 50,
    search: str = None,
    status: str = None,
    doc_type: str = None,
    entry_types: str = None,
    received_from=None,
    received_to=None,
    released_from=None,
    released_to=None,
) -> dict:
    """
    Records behind a Data Completeness cell.
    year : "all" | "nodate" | "2024" ...
    issue: "incomplete" | "missing_received" | "missing_released"
           | "missing_doc" | "complete"
    """
    (
        rec_ok,
        rel_ok,
        doc_ok,
        expects,
        expects_doc,
        complete,
        ref_year,
        timeline_ok,
    ) = _quality_exprs()

    if year == "all":
        scope = []
    elif year == "nodate":
        scope = [~rec_ok, ~rel_ok]
    else:
        scope = [ref_year == int(year)]

    if issue == "missing_received":
        scope.append(~rec_ok)
    elif issue == "missing_released":
        scope += [expects, ~rel_ok]
    elif issue == "missing_doc":
        scope += [expects_doc, ~doc_ok]
    elif issue == "missing_timeline":
        scope.append(~timeline_ok)
    elif issue == "complete":
        scope.append(complete)
    else:  # "incomplete"
        scope.append(~complete)

    scope += _date_range_conds(received_from, received_to, released_from, released_to)

    doc_key = _doc_key_expr()
    status_key = _status_key_expr()

    entry_key = _entry_key_expr()
    entry_list = _entry_keys(entry_types)

    def narrowed(q, use_status=True, use_doc=True, use_entry=True):
        if search:
            q = q.filter(func.concat(MainDB.DB_DTN, "").like(f"%{search}%"))
        if use_status and status:
            q = q.filter(status_key == status)
        if use_doc and doc_type:
            q = q.filter(doc_key == doc_type)
        if use_entry and entry_list:
            q = q.filter(entry_key.in_(entry_list))
        return q

    # ── Rows (paged) ──
    rows_q = narrowed(
        db.query(
            MainDB.DB_ID,
            MainDB.DB_DTN,
            MainDB.DB_DATE_RECEIVED_CENT,
            MainDB.DB_DATE_RELEASED,
            MainDB.DB_TYPE_DOC_RELEASED,
            MainDB.DB_APP_STATUS,
            MainDB.DB_ENTRY_TYPE,
            MainDB.DB_PROD_BR_NAME,
            MainDB.DB_PROD_GEN_NAME,
            MainDB.DB_SECPA_EXP_DATE,
            case((rec_ok, 1), else_=0).label("rec_ok"),
            case((and_(expects, ~rel_ok), 1), else_=0).label("rel_missing"),
            case((and_(expects_doc, ~doc_ok), 1), else_=0).label("doc_missing"),
            case((~timeline_ok, 1), else_=0).label("timeline_missing"),
        ).filter(*scope)
    )
    total = rows_q.count()
    rows = (
        rows_q.order_by(MainDB.DB_ID.asc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )

    # ── Facets (each ignores its own filter) ──
    status_rows = (
        narrowed(
            db.query(status_key.label("k"), func.count(MainDB.DB_ID).label("n")).filter(
                *scope
            ),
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
        narrowed(
            db.query(doc_key.label("k"), func.count(MainDB.DB_ID).label("n")).filter(
                *scope
            ),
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

    entry_rows = (
        narrowed(
            db.query(entry_key.label("k"), func.count(MainDB.DB_ID).label("n")).filter(
                *scope
            ),
            use_entry=False,
        )
        .group_by("k")
        .all()
    )
    entry_type_counts = _sorted_counts(entry_rows)

    def _issues(r):
        out = []
        if not r.rec_ok:
            out.append("Missing Date Received")
        if r.rel_missing:
            out.append("Missing Date Released")
        if r.doc_missing:
            out.append("Missing Type of Doc Released")
        if r.timeline_missing:
            out.append("Missing Timeline")
        return out

    return {
        "total": total,
        "page": page,
        "page_size": page_size,
        "status_counts": status_counts,
        "doc_type_counts": doc_type_counts,
        "entry_type_counts": entry_type_counts,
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
                "issues": _issues(r),
            }
            for r in rows
        ],
    }


# ── 6. Top Drugs ──────────────────────────────────────────────
def get_analytics_top_drugs(
    db: Session,
    year: str = "All",
    month: str = "All",
    prescription: str = "All",
    limit: int = 8,
) -> list:
    rows = (
        _base_query(db, year, month, prescription)
        .filter(
            MainDB.DB_PROD_BR_NAME.isnot(None),
            func.trim(MainDB.DB_PROD_BR_NAME) != "",
            func.lower(func.trim(MainDB.DB_PROD_BR_NAME)).notin_(
                ["none", "n/a", "na", "-"]
            ),
        )
        .with_entities(
            MainDB.DB_PROD_BR_NAME.label("name"),
            func.min(MainDB.DB_PROD_GEN_NAME).label("generic"),
            func.min(MainDB.DB_PROD_CLASS_PRESCRIP).label("rx"),
            func.count(MainDB.DB_ID).label("total"),
            _cpr_case().label("cpr"),
            _lod_case().label("lod"),
        )
        .group_by(MainDB.DB_PROD_BR_NAME)
        .order_by(func.count(MainDB.DB_ID).desc())
        # no .limit() — all results returned, frontend paginates
        .all()
    )
    result = []
    for r in rows:
        total = int(r.total or 0)
        cpr = int(r.cpr or 0)
        result.append(
            {
                "name": r.name,
                "generic": r.generic or "",
                "rx": r.rx or "",
                "total": total,
                "cpr": cpr,
                "lod": int(r.lod or 0),
                "rate": round(cpr / total * 100, 1) if total else 0.0,
            }
        )
    return result


# ── 7. Top Countries ─────────────────────────────────────────
ENTITY_FIELD_MAP = {
    "mfr": "DB_PROD_MANU_COUNTRY",
    "trader": "DB_PROD_TRADER_COUNTRY",
    "importer": "DB_PROD_IMPORTER_COUNTRY",
    "distributor": "DB_PROD_DISTRI_COUNTRY",
    "repacker": "DB_PROD_REPACKER_COUNTRY",
}


def get_analytics_top_countries(
    db: Session,
    entity_type: str = "mfr",
    year: str = "All",
    month: str = "All",
    prescription: str = "All",
    limit: int = 10,
) -> list:
    field_name = ENTITY_FIELD_MAP.get(entity_type, "DB_PROD_MANU_COUNTRY")
    field = getattr(MainDB, field_name)

    rows = (
        _base_query(db, year, month, prescription)
        .filter(field.isnot(None), field != "")
        .with_entities(
            field.label("country"),
            func.count(MainDB.DB_ID).label("count"),
            _cpr_case().label("cpr"),
            _lod_case().label("lod"),
            _on_process_case().label("on_process"),
        )
        .group_by(field)
        .order_by(func.count(MainDB.DB_ID).desc())
        # no .limit() — all results returned, frontend paginates
        .all()
    )
    return [
        {
            "country": r.country,
            "count": int(r.count or 0),
            "cpr": int(r.cpr or 0),
            "lod": int(r.lod or 0),
            "on_process": int(r.on_process or 0),
        }
        for r in rows
    ]


# ── 7a. Top Countries — record drill-down ─────────────────────
def get_analytics_country_records(
    db: Session,
    entity_type: str = "mfr",
    country: str = None,
    year: str = "All",
    month: str = "All",
    prescription: str = "All",
    page: int = 1,
    page_size: int = 50,
    search: str = None,
    status: str = None,
    doc_type: str = None,
    entry_types: str = None,
    received_from=None,
    received_to=None,
    released_from=None,
    released_to=None,
) -> dict:
    """Applications behind one country row (same filters as /top-countries)."""
    field = getattr(MainDB, ENTITY_FIELD_MAP.get(entity_type, "DB_PROD_MANU_COUNTRY"))

    scope = [field == country]
    scope += _date_range_conds(received_from, received_to, released_from, released_to)

    doc_key = _doc_key_expr()
    status_key = _status_key_expr()
    entry_key = _entry_key_expr()
    entry_list = _entry_keys(entry_types)
    rec_date = func.str_to_date(func.left(MainDB.DB_DATE_RECEIVED_CENT, 10), "%Y-%m-%d")

    def base():
        return _base_query(db, year, month, prescription)

    def narrowed(q, use_status=True, use_doc=True, use_entry=True):
        if search:
            q = q.filter(func.concat(MainDB.DB_DTN, "").like(f"%{search}%"))
        if use_status and status:
            q = q.filter(status_key == status)
        if use_doc and doc_type:
            q = q.filter(doc_key == doc_type)
        if use_entry and entry_list:
            q = q.filter(entry_key.in_(entry_list))
        return q

    rows_q = narrowed(
        base()
        .with_entities(
            MainDB.DB_ID,
            MainDB.DB_DTN,
            MainDB.DB_DATE_RECEIVED_CENT,
            MainDB.DB_DATE_RELEASED,
            MainDB.DB_TYPE_DOC_RELEASED,
            MainDB.DB_APP_STATUS,
            MainDB.DB_ENTRY_TYPE,
            MainDB.DB_PROD_BR_NAME,
            MainDB.DB_PROD_GEN_NAME,
        )
        .filter(*scope)
    )
    total = rows_q.count()
    rows = (
        rows_q.order_by(rec_date.desc(), MainDB.DB_ID.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )

    def facet(expr, use_status=True, use_doc=True, use_entry=True):
        rs = (
            narrowed(
                base()
                .with_entities(expr.label("k"), func.count(MainDB.DB_ID).label("n"))
                .filter(*scope),
                use_status=use_status,
                use_doc=use_doc,
                use_entry=use_entry,
            )
            .group_by("k")
            .all()
        )
        return sorted(
            [{"key": r.k, "count": int(r.n or 0)} for r in rs],
            key=lambda x: (-x["count"], str(x["key"])),
        )

    def _d(v):
        return str(v)[:10] if v else None

    return {
        "total": total,
        "page": page,
        "page_size": page_size,
        "status_counts": facet(status_key, use_status=False),
        "doc_type_counts": facet(doc_key, use_doc=False),
        "entry_type_counts": facet(entry_key, use_entry=False),
        "data": [
            {
                "db_id": r.DB_ID,
                "dtn": str(r.DB_DTN) if r.DB_DTN else None,
                "entry_type": r.DB_ENTRY_TYPE or None,
                "date_received_cent": _d(r.DB_DATE_RECEIVED_CENT),
                "date_released": _d(r.DB_DATE_RELEASED),
                "type_doc_released": r.DB_TYPE_DOC_RELEASED or None,
                "app_status": r.DB_APP_STATUS or None,
                "brand_name": r.DB_PROD_BR_NAME or None,
                "generic_name": r.DB_PROD_GEN_NAME or None,
            }
            for r in rows
        ],
    }


# ── 7b. Country Year Trend ────────────────────────────────────
def get_country_year_trend(
    db: Session,
    country: str,
    entity_type: str = "mfr",
    prescription: str = "All",
) -> list:
    field_name = ENTITY_FIELD_MAP.get(entity_type, "DB_PROD_MANU_COUNTRY")
    field = getattr(MainDB, field_name)

    date_col = func.str_to_date(func.left(MainDB.DB_DATE_RELEASED, 10), "%Y-%m-%d")
    year_col = func.year(date_col)

    rows = db.query(
        year_col.label("yr"),
        func.count(MainDB.DB_ID).label("count"),
        _cpr_case().label("cpr"),
        _lod_case().label("lod"),
        _on_process_case().label("on_process"),
    ).filter(
        field == country,
        MainDB.DB_DATE_RELEASED.isnot(None),
        MainDB.DB_DATE_RELEASED != "",
        MainDB.DB_DATE_RELEASED != "N/A",
        date_col.isnot(None),
        year_col >= 2000,
        year_col <= 2100,
    )

    if prescription != "All":
        rows = rows.filter(MainDB.DB_PROD_CLASS_PRESCRIP == prescription)

    rows = rows.group_by("yr").order_by("yr").all()

    return [
        {
            "year": str(r.yr),
            "count": int(r.count or 0),
            "cpr": int(r.cpr or 0),
            "lod": int(r.lod or 0),
            "on_process": int(r.on_process or 0),
        }
        for r in rows
        if r.yr
    ]


def _frp_tat_conds(clean_received, clean_released, entry_types=None) -> list:
    """Shared filters for the chart/table and the records modal so counts match."""
    conds = [
        MainDB.DB_PROCESSING_TYPE == "FRP and CRP",
        MainDB.DB_DATE_RECEIVED_CENT.isnot(None),
        MainDB.DB_DATE_RECEIVED_CENT != "",
        MainDB.DB_DATE_RECEIVED_CENT != "N/A",
        MainDB.DB_DATE_RELEASED.isnot(None),
        MainDB.DB_DATE_RELEASED != "",
        MainDB.DB_DATE_RELEASED != "N/A",
        MainDB.DB_TRASH.is_(None),
        func.upper(MainDB.DB_APP_STATUS) == "COMPLETED",
        clean_received.isnot(None),
        clean_released.isnot(None),
    ]
    keys = _entry_keys(entry_types)
    if keys:
        conds.append(_entry_orig_expr().in_(keys))
    return conds


# ── 8. FRP TAT Trend ─────────────────────────────────────────
def get_analytics_frp_tat_trend(
    db: Session,
    year: str = "All",
    month: str = "All",
    entry_types: str = None,
) -> list:
    clean_received = func.str_to_date(
        func.left(MainDB.DB_DATE_RECEIVED_CENT, 10), "%Y-%m-%d"
    )
    clean_released = func.str_to_date(
        func.left(MainDB.DB_DATE_RELEASED, 10), "%Y-%m-%d"
    )
    month_col_received = func.month(clean_received)
    year_col_received = func.year(clean_received)
    month_col_released = func.month(clean_released)
    year_col_released = func.year(clean_released)

    tat_days = _wd_diff(clean_received, clean_released)
    query = db.query(
        year_col_received.label("year_received"),
        month_col_received.label("month_num_received"),
        year_col_released.label("year_released"),
        month_col_released.label("month_num_released"),
        MainDB.DB_TIMELINE_CITIZEN_CHARTER.label("timeline_days"),
        MainDB.DB_TYPE_DOC_RELEASED.label("type_of_doc_released"),
        func.count(MainDB.DB_ID).label("total_applications"),
        func.avg(tat_days).cast(Float).label("avg_tat_days"),
        func.min(tat_days).cast(Integer).label("min_tat_days"),
        func.max(tat_days).cast(Integer).label("max_tat_days"),
    ).filter(*_frp_tat_conds(clean_received, clean_released, entry_types))

    if year != "All":
        query = query.filter(
            or_(
                year_col_received == int(year),
                year_col_released == int(year),
            )
        )
    if month != "All":
        query = query.filter(
            or_(
                month_col_received == int(month),
                month_col_released == int(month),
            )
        )

    rows = (
        query.group_by(
            "year_received",
            "month_num_received",
            "year_released",
            "month_num_released",
            "timeline_days",
            "type_of_doc_released",
        )
        .order_by("timeline_days", "year_received", "month_num_received")
        .all()
    )

    return [
        {
            "month": f"{MONTH_ABBR.get(row.month_num_received, str(row.month_num_received))} {row.year_received}",
            "year": row.year_received,
            "month_num": row.month_num_received,
            "month_released": f"{MONTH_ABBR.get(row.month_num_released, str(row.month_num_released))} {row.year_released}",
            "year_released": row.year_released,
            "month_num_released": row.month_num_released,
            "timeline_days": row.timeline_days,
            "type_of_doc_released": row.type_of_doc_released,
            "total_applications": row.total_applications,
            "avg_tat_days": (
                round(row.avg_tat_days, 2) if row.avg_tat_days is not None else None
            ),
            "min_tat_days": row.min_tat_days,
            "max_tat_days": row.max_tat_days,
        }
        for row in rows
        if row.year_received
        and row.month_num_received
        and row.year_released
        and row.month_num_released
    ]


def get_analytics_frp_tat_entry_types(db: Session) -> list:
    """Entry types present in the FRP and CRP TAT data."""
    clean_received = func.str_to_date(
        func.left(MainDB.DB_DATE_RECEIVED_CENT, 10), "%Y-%m-%d"
    )
    clean_released = func.str_to_date(
        func.left(MainDB.DB_DATE_RELEASED, 10), "%Y-%m-%d"
    )
    rows = (
        db.query(_entry_orig_expr().label("k"), func.count(MainDB.DB_ID).label("n"))
        .filter(*_frp_tat_conds(clean_received, clean_released))
        .group_by("k")
        .all()
    )
    return _sorted_counts(rows)


def get_analytics_frp_tat_records(
    db: Session,
    month: str = "All",
    entry_types: str = None,
    timeline_days: str = None,
    date_mode: str = "received",
    years: str = None,
    buckets: str = None,
    doc_types: str = None,
    tat_days: int = None,
    search: str = None,
    sort: str = "received",
    page: int = 1,
    page_size: int = 25,
) -> dict:
    clean_received = func.str_to_date(
        func.left(MainDB.DB_DATE_RECEIVED_CENT, 10), "%Y-%m-%d"
    )
    clean_released = func.str_to_date(
        func.left(MainDB.DB_DATE_RELEASED, 10), "%Y-%m-%d"
    )
    tat = _wd_diff(clean_received, clean_released)
    basis = clean_released if date_mode == "released" else clean_received

    q = db.query(
        MainDB.DB_ID,
        MainDB.DB_DTN,
        MainDB.DB_PROD_BR_NAME,
        MainDB.DB_PROD_GEN_NAME,
        MainDB.DB_ENTRY_TYPE,
        MainDB.DB_TYPE_DOC_RELEASED,
        MainDB.DB_DATE_RECEIVED_CENT,
        MainDB.DB_DATE_RELEASED,
        tat.label("tat_days"),
    ).filter(*_frp_tat_conds(clean_received, clean_released, entry_types))

    # same month filter as the trend (received OR released)
    if month != "All":
        q = q.filter(
            or_(
                func.month(clean_received) == int(month),
                func.month(clean_released) == int(month),
            )
        )
    if timeline_days == "__NONE__":
        q = q.filter(MainDB.DB_TIMELINE_CITIZEN_CHARTER.is_(None))
    elif timeline_days:
        q = q.filter(MainDB.DB_TIMELINE_CITIZEN_CHARTER == timeline_days)
    if years:
        q = q.filter(func.year(basis).in_([int(y) for y in years.split("|") if y]))
    if buckets:
        # "2026-3|2026-4"
        pairs = [b.split("-") for b in buckets.split("|") if b]
        q = q.filter(
            or_(
                *[
                    and_(func.year(basis) == int(y), func.month(basis) == int(m))
                    for y, m in pairs
                ]
            )
        )
    if doc_types is not None:
        # raw DB_TYPE_DOC_RELEASED values; "" = blank
        q = q.filter(
            func.coalesce(MainDB.DB_TYPE_DOC_RELEASED, "").in_(doc_types.split("|"))
        )
    if tat_days is not None:
        q = q.filter(tat == tat_days)
    if search:
        q = q.filter(func.concat(MainDB.DB_DTN, "").like(f"%{search}%"))

    total = q.count()
    order = {"tat_desc": tat.desc(), "tat_asc": tat.asc()}.get(
        sort, clean_received.asc()
    )
    rows = (
        q.order_by(order, MainDB.DB_ID)
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )

    return {
        "total": total,
        "data": [
            {
                "db_id": r.DB_ID,
                "dtn": str(r.DB_DTN) if r.DB_DTN else None,
                "brand_name": r.DB_PROD_BR_NAME or None,
                "generic_name": r.DB_PROD_GEN_NAME or None,
                "entry_type": r.DB_ENTRY_TYPE or None,
                "type_doc_released": r.DB_TYPE_DOC_RELEASED or None,
                "date_received_cent": str(r.DB_DATE_RECEIVED_CENT)[:10],
                "date_released": str(r.DB_DATE_RELEASED)[:10],
                "tat_days": int(r.tat_days) if r.tat_days is not None else None,
            }
            for r in rows
        ],
    }


# ── 9. FRP & CRP — TAT Outliers ──────────────────────────────
def get_analytics_frp_tat_outliers(
    db: Session,
    extreme_threshold: int = 365,
) -> dict:
    tat_days = _wd_diff(
        func.str_to_date(func.left(MainDB.DB_DATE_RECEIVED_CENT, 10), "%Y-%m-%d"),
        func.str_to_date(func.left(MainDB.DB_DATE_RELEASED, 10), "%Y-%m-%d"),
    )

    rows = (
        db.query(
            MainDB.DB_ID,
            MainDB.DB_DTN,
            MainDB.DB_DATE_RECEIVED_CENT,
            MainDB.DB_DATE_RELEASED,
            MainDB.DB_EST_LTO_COMP,
            tat_days.label("tat_days"),
        )
        .filter(
            MainDB.DB_PROCESSING_TYPE == "FRP and CRP",
            MainDB.DB_DATE_RECEIVED_CENT.isnot(None),
            MainDB.DB_DATE_RECEIVED_CENT != "",
            MainDB.DB_DATE_RELEASED.isnot(None),
            MainDB.DB_DATE_RELEASED != "",
            MainDB.DB_TRASH.is_(None),
            func.upper(MainDB.DB_APP_STATUS) == "COMPLETED",
            or_(
                tat_days < 0,
                tat_days > extreme_threshold,
            ),
        )
        .order_by(tat_days)
        .all()
    )

    result = []
    for row in rows:
        quarter = None
        if row.DB_DATE_RECEIVED_CENT:
            try:
                from datetime import datetime

                d = datetime.strptime(str(row.DB_DATE_RECEIVED_CENT), "%Y-%m-%d")
                m, y = d.month, d.year
                if m in [7, 8, 9]:
                    quarter = f"Sep {y}"
                elif m in [10, 11, 12]:
                    quarter = f"Dec {y}"
                elif m in [1, 2, 3]:
                    quarter = f"Mar {y}"
                else:
                    quarter = f"Jun {y}"
            except Exception:
                pass

        issue = "negative_tat" if (row.tat_days or 0) < 0 else "extreme_tat"

        result.append(
            {
                "db_id": row.DB_ID,
                "dtn": str(row.DB_DTN) if row.DB_DTN else None,
                "quarter": quarter,
                "date_received_cent": (
                    str(row.DB_DATE_RECEIVED_CENT)
                    if row.DB_DATE_RECEIVED_CENT
                    else None
                ),
                "date_released": (
                    str(row.DB_DATE_RELEASED) if row.DB_DATE_RELEASED else None
                ),
                "tat_days": row.tat_days,
                "est_company": row.DB_EST_LTO_COMP,
                "issue": issue,
            }
        )

    return {
        "total": len(result),
        "negative": sum(1 for r in result if r["issue"] == "negative_tat"),
        "extreme": sum(1 for r in result if r["issue"] == "extreme_tat"),
        "data": result,
    }


def _entry_orig_expr():
    """Entry-type key for Capacity Impact. Blank / NULL counts as ORIGINAL
    (same rule as the Processing Trend)."""
    return func.upper(
        func.coalesce(func.nullif(func.trim(MainDB.DB_ENTRY_TYPE), ""), "ORIGINAL")
    )


# ── 10. Capacity Impact filters ───────────────────────────────
def _proc_key_expr():
    """Processing-type key. Trimmed (case kept), blank -> __NONE__."""
    t = func.trim(MainDB.DB_PROCESSING_TYPE)
    return case(
        (MainDB.DB_PROCESSING_TYPE.is_(None), "__NONE__"),
        (t == "", "__NONE__"),
        else_=t,
    )


def capacity_filter_conds(
    entry_types=None,
    app_types=None,
    classifications=None,
    statuses=None,
    processing_types=None,
):
    """
    SQLAlchemy conditions for the Capacity Impact filters.
    Every argument is a pipe-separated string ('A|B'); '__NONE__' = blank.
    Empty / None means no filter on that field.
    Use as: query.filter(*capacity_filter_conds(...))
    """
    pairs = (
        (_entry_orig_expr(), entry_types),
        (_app_key_expr(), app_types),
        (_class_key_expr(), classifications),
        (_status_key_expr(), statuses),
        (_proc_key_expr(), processing_types),
    )
    conds = []
    for expr, raw in pairs:
        keys = _entry_keys(raw)
        if keys:
            conds.append(expr.in_(keys))
    return conds


def get_capacity_filter_options(db: Session) -> dict:
    """Distinct values (with counts) for each Capacity Impact dropdown."""

    def facet(expr):
        rows = (
            db.query(expr.label("k"), func.count(MainDB.DB_ID).label("n"))
            .group_by("k")
            .all()
        )
        return _sorted_counts(rows)

    return {
        "entry_types": facet(_entry_orig_expr()),
        "app_types": facet(_app_key_expr()),
        "classifications": facet(_class_key_expr()),
        "statuses": facet(_status_key_expr()),
        "processing_types": facet(_proc_key_expr()),
    }


# ── 5e. Release timeline of the applications received in one year ──
def get_analytics_release_timeline(
    db: Session,
    year: int,
    group_by: str = "year",  # year | month
    bucket_year: int = None,  # needed for month
    entry_types: str = None,
    app_types: str = None,
    doc_type: str = None,
) -> dict:
    """
    Of the applications RECEIVED in `year`, when were they released?
    Released = COMPLETED with a valid Date Released (same rule as the line chart).
    """
    rec = func.str_to_date(func.left(MainDB.DB_DATE_RECEIVED_CENT, 10), "%Y-%m-%d")
    rel = func.str_to_date(func.left(MainDB.DB_DATE_RELEASED, 10), "%Y-%m-%d")
    rec_valid = _valid_date_cond(MainDB.DB_DATE_RECEIVED_CENT)
    rel_valid = _valid_date_cond(MainDB.DB_DATE_RELEASED)
    released_ok = and_(_is_completed(), rel_valid)

    entry_list = _entry_keys(entry_types)
    app_list = _entry_keys(app_types)
    entry_key = _entry_key_expr()
    app_key = _app_key_expr()
    doc_key = _doc_key_expr()

    def scoped(q):
        q = q.filter(rec_valid, func.year(rec) == int(year))
        if entry_list:
            q = q.filter(entry_key.in_(entry_list))
        if app_list:
            q = q.filter(app_key.in_(app_list))
        if doc_type:
            q = q.filter(doc_key == doc_type)
        return q

    b = scoped(
        db.query(
            func.count(MainDB.DB_ID).label("received"),
            func.sum(case((released_ok, 1), else_=0)).label("released"),
            func.sum(case((_is_in_progress(), 1), else_=0)).label("in_progress"),
        )
    ).one()
    received = int(b.received or 0)
    released = int(b.released or 0)
    in_progress = int(b.in_progress or 0)

    by_month = group_by == "month" and bucket_year is not None
    expr = func.month(rel) if by_month else func.year(rel)
    q = scoped(db.query(expr.label("k"), func.count(MainDB.DB_ID).label("n"))).filter(
        released_ok
    )
    if by_month:
        q = q.filter(func.year(rel) == int(bucket_year))
    counts = {int(r.k): int(r.n or 0) for r in q.group_by("k").all() if r.k is not None}

    if by_month:
        data = [
            {"key": m, "label": MONTH_ABBR[m], "count": counts.get(m, 0)}
            for m in range(1, 13)
        ]
    else:
        data = [{"key": y, "label": str(y), "count": counts[y]} for y in sorted(counts)]

    return {
        "group_by": "month" if by_month else "year",
        "year": int(year),
        "received": received,
        "released": released,
        "in_progress": in_progress,
        "other": max(received - released - in_progress, 0),
        "data": data,
    }


# ── 5f. Origin / monthly breakdown of the applications released in one year ──
def get_analytics_release_origin(
    db: Session,
    year: int,
    view: str = "received_year",  # received_year | released_month
    entry_types: str = None,
    app_types: str = None,
    doc_type: str = None,
) -> dict:
    """
    Applications RELEASED in `year` (COMPLETED + valid Date Released).
    view="received_year": grouped by the year they were received.
    view="released_month": grouped by the month they were released.
    """
    rec = func.str_to_date(func.left(MainDB.DB_DATE_RECEIVED_CENT, 10), "%Y-%m-%d")
    rel = func.str_to_date(func.left(MainDB.DB_DATE_RELEASED, 10), "%Y-%m-%d")
    rec_valid = _valid_date_cond(MainDB.DB_DATE_RECEIVED_CENT)
    rel_valid = _valid_date_cond(MainDB.DB_DATE_RELEASED)

    entry_list = _entry_keys(entry_types)
    app_list = _entry_keys(app_types)
    entry_key = _entry_key_expr()
    app_key = _app_key_expr()
    doc_key = _doc_key_expr()

    def scoped(q):
        q = q.filter(_is_completed(), rel_valid, func.year(rel) == int(year))
        if entry_list:
            q = q.filter(entry_key.in_(entry_list))
        if app_list:
            q = q.filter(app_key.in_(app_list))
        if doc_type:
            q = q.filter(doc_key == doc_type)
        return q

    b = scoped(
        db.query(
            func.count(MainDB.DB_ID).label("released"),
            func.sum(
                case((and_(rec_valid, func.year(rec) == int(year)), 1), else_=0)
            ).label("same_year"),
            func.sum(
                case((and_(rec_valid, func.year(rec) < int(year)), 1), else_=0)
            ).label("carried"),
            func.sum(case((rec_valid, 0), else_=1)).label("no_received"),
        )
    ).one()

    released = int(b.released or 0)
    same_year = int(b.same_year or 0)
    carried = int(b.carried or 0)
    no_received = int(b.no_received or 0)

    if view == "released_month":
        expr = func.month(rel)
        q = scoped(db.query(expr.label("k"), func.count(MainDB.DB_ID).label("n")))
        counts = {
            int(r.k): int(r.n or 0) for r in q.group_by("k").all() if r.k is not None
        }
        data = [
            {"key": m, "label": MONTH_ABBR[m], "count": counts.get(m, 0)}
            for m in range(1, 13)
        ]
    else:
        q = scoped(
            db.query(func.year(rec).label("k"), func.count(MainDB.DB_ID).label("n"))
        ).filter(rec_valid)
        counts = {
            int(r.k): int(r.n or 0) for r in q.group_by("k").all() if r.k is not None
        }
        data = [{"key": y, "label": str(y), "count": counts[y]} for y in sorted(counts)]

    return {
        "year": int(year),
        "view": "released_month" if view == "released_month" else "received_year",
        "released": released,
        "same_year": same_year,
        "carried": carried,
        "no_received": no_received,
        "data": data,
    }
