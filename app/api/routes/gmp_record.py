# app/api/routes/gmp_record.py
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, UploadFile, File, status
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session
from sqlalchemy import func, or_
from typing import Optional, List
import math
import io
from app.db.session import get_db
from sqlalchemy.exc import IntegrityError, DataError, SQLAlchemyError
from app.schemas.gmp_record import (
    GMPRecordCreate, GMPRecordUpdate, GMPRecordResponse, GMPRecordListResponse,
    GMPRecordSummary, GMPApplicationLogResponse, GMPFieldAuditLogResponse,
    GMPAdvanceStepRequest, GMPTaskListResponse, GMPUnclaimedTasksResponse,
    GMPApplicationLogUpdate, GMPReassignRequest, GMPRerouteRequest,
    GMPAddIssuanceRequest, GMPIssuanceFieldsUpdate, GMPReopenRequest,
    GMPResolveOrCreateByDtnRequest, GMPResolveOrCreateByDtnResponse,
    GMPLogRemarkUpdate, GMPUndeckRequest,
)
from app.crud import gmp_record as crud
from app.crud import gmp_logs
from app.crud.gmp_record import (
    get_gmp_records, get_gmp_logs, GMP_LOG_STEPS, GMP_STEP_DEL_INDEX,
    resolve_next_step, gmp_actions_for_step,
    GMP_UNCLAIMED_STEP_GROUPS,
)
from app.models.gmp_record import GMPRecord
from app.core.deps import get_current_active_user
from app.models.user import User

router = APIRouter(
    prefix="/api/gmp",
    tags=["GMP Queue"],
    dependencies=[Depends(get_current_active_user)],
)

def _full_name(user) -> Optional[str]:
    first = getattr(user, "first_name", None) or ""
    last  = getattr(user, "surname", None) or ""
    full  = f"{first} {last}".strip()
    return full or getattr(user, "username", None) or None


def _resolve_assignee(db: Session, user_id: Optional[int]) -> Optional[str]:
    """Turn a picked assignee user_id into that user's current username, to
    store on the new task row. The id is the real identifier; the username is
    just the label we save alongside it. Raises 400 when the id isn't a real
    active user. Returns None when no id was given (e.g. a "Return to X" action
    that carries no assignee, or a terminal action)."""
    if user_id is None:
        return None
    user = gmp_logs.resolve_active_user(db, user_id)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Assignee user id {user_id} is not a valid active user.",
        )
    return user.username

# ──────────────────────────────────────────────────────────────────────────────
# IMPORTANT: All static / literal-segment routes MUST come before /{record_id}.
# FastAPI matches routes in declaration order. If /{record_id} (int) appears
# first, every request to /filter-counts, /tasks, /summary, /log-steps,
# /audit-logs/*, /logs/* will 422 because those strings can't be cast to int.
# ──────────────────────────────────────────────────────────────────────────────


# ── Template download (static — must be before /{record_id}) ─────────────────
@router.get("/template", summary="Download GMP Excel upload template")
def download_template():
    from app.crud.gmp_upload import _build_template_workbook
    output = _build_template_workbook()
    return StreamingResponse(
        output,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="FGMP_Upload_Template.xlsx"'},
    )


# ── Export column list (static — must be before /{record_id}) ────────────────
# Powers the "Select columns to include" modal on the Queue's Export button.
#
# _gmp_export_columns() is the ONE place the "Main" (record) columns'
# (label, id, getter) triples are built — both /export-columns (the modal's
# list) and /export-filtered (what actually gets written to the sheet) call
# it, so an id can never mean two different things in the two endpoints.
# Mirrors buildFilterParams() on the Queue page being the one shared source
# for the list fetch AND the export.
def _gmp_export_columns():
    from app.crud.gmp_upload import GMP_COLUMN_MAPPING
    return [
        ("Reference No.", "reference_no", lambda r: r.GMP_REFERENCE_NO),
        ("Current Step", "current_step", lambda r: r.GMP_CURRENT_STEP),
    ] + [
        (label, field, (lambda f: lambda r: getattr(r, f, None))(field))
        for label, field in GMP_COLUMN_MAPPING.items()
    ]


# One selectable id per FGMP workflow step — checking it pulls in that step's
# Name / Decision / Remarks / Date as a bundle (same UX as CPR's export),
# built from application logs rather than a single getattr on the record.
#
# GMP_LOG_STEPS (crud/gmp_record.py) minus FROO — the Excel import template's
# shorter GMP_LOG_STEPS_EXCEL list is missing LRD Chief Admin too, and that
# one IS added back here (real applications get real rows for it in
# gmp_application_logs, same as every other step). FROO stays excluded — a
# legacy detour step for NFI issuance types only, no longer part of the live
# routing (see resolve_next_step()/GMP_ACTION_ROUTES's comments on FROO).
def _gmp_export_log_steps():
    return [label for label, _ in GMP_LOG_STEPS if label != "FROO"]


@router.get("/export-columns", summary="List of columns available for GMP export")
def get_export_columns():
    cols = [
        {"id": col_id, "label": label, "group": "Main"}
        for label, col_id, _ in _gmp_export_columns()
    ]
    cols += [
        {"id": step_label, "label": step_label, "group": "Application Log"}
        for step_label in _gmp_export_log_steps()
    ]
    return {"columns": cols}


# ── Export filtered records (static — must be before /{record_id}) ───────────
# Mirrors main_db.py's /export-filtered: same filter set as the list endpoint
# above (GET /), just with skip=0 and a high limit so every matching record —
# not only the current page — comes back, then streamed out as .xlsx. Reuses
# GMP_COLUMN_MAPPING (Excel header → GMPRecord field) from crud/gmp_upload.py so
# the export's columns always match what the upload template expects.
@router.get("/export-filtered", summary="Export filtered GMP records to Excel")
def export_filtered_records(
    columns: Optional[str] = Query(
        None, description="Comma-separated column ids (from /export-columns). Omit = all columns."
    ),
    search: Optional[str] = Query(None),
    dtns: Optional[str] = Query(None, description="Comma-separated DTN numbers"),
    tab: Optional[str] = Query(None),
    view: Optional[str] = Query(None),
    duplicates_only: Optional[bool] = Query(None),
    app_status: Optional[str] = Query(None),
    est_category: Optional[str] = Query(None),
    pics_nonpics: Optional[str] = Query(None),
    transaction_type: Optional[str] = Query(None),
    type_of_issuance: Optional[str] = Query(None),
    current_step: Optional[str] = Query(None),
    evaluator: Optional[str] = Query(None),
    holder_user_id: Optional[int] = Query(None, description="Only applications whose open task is held by this user id"),
    recommendation: Optional[str] = Query(None, description="Only applications whose latest recommendation is exactly this"),
    dtn: Optional[int] = Query(None),
    related_dtn: Optional[str] = Query(None),
    lto_company: Optional[str] = Query(None),
    uploaded_by: Optional[str] = Query(None),
    upload_date_from: Optional[str] = Query(None),
    upload_date_to: Optional[str] = Query(None),
    date_received_from: Optional[str] = Query(None),
    date_received_to: Optional[str] = Query(None),
    reference_no: Optional[str] = Query(None),
    lto_number: Optional[str] = Query(None),
    address: Optional[str] = Query(None),
    foreign_manufacturer: Optional[str] = Query(None),
    foreign_manufacturer_address: Optional[str] = Query(None),
    secpa_number: Optional[str] = Query(None),
    certificate_number: Optional[str] = Query(None),
    certificate_validity: Optional[str] = Query(None),
    decision: Optional[str] = Query(None),
    processed_time: Optional[str] = Query(None),
    timeline: Optional[str] = Query(None),
    remarks: Optional[str] = Query(None),
    product_line: Optional[str] = Query(None),
    released_date_from: Optional[str] = Query(None),
    released_date_to: Optional[str] = Query(None),
    end_date_from: Optional[str] = Query(None),
    end_date_to: Optional[str] = Query(None),
    date_printed_from: Optional[str] = Query(None),
    date_printed_to: Optional[str] = Query(None),
    compliance_docs_date_received_from: Optional[str] = Query(None),
    compliance_docs_date_received_to: Optional[str] = Query(None),
    decked_date_from: Optional[str] = Query(None),
    decked_date_to: Optional[str] = Query(None),
    decked_to_user_id: Optional[int] = Query(None, description="Only applications FIRST decked to this user id; the decked dates then apply to that first deck"),
    timeline_risk: Optional[str] = Query(None, pattern="^(near|beyond)(,(near|beyond))?$", description="Comma-separated: near, beyond, or near,beyond — same calc as the Tasks page's filter chips"),
    sort_by: str = Query("GMP_DATE_EXCEL_UPLOAD"),
    sort_order: str = Query("desc", pattern="^(asc|desc)$"),
    db: Session = Depends(get_db),
):
    from openpyxl import Workbook
    from openpyxl.cell import WriteOnlyCell
    from openpyxl.styles import Font, PatternFill, Alignment
    from openpyxl.utils import get_column_letter

    parsed_dtns = []
    if dtns:
        for raw in dtns.split(","):
            raw = raw.strip()
            if raw.isdigit():
                parsed_dtns.append(int(raw))

    filters = {
        "tab": tab, "view": view, "duplicates_only": duplicates_only, "app_status": app_status, "est_category": est_category,
        "pics_nonpics": pics_nonpics, "transaction_type": transaction_type,
        "type_of_issuance": type_of_issuance, "current_step": current_step,
        "evaluator": evaluator, "holder_user_id": holder_user_id, "recommendation": recommendation, "dtn": dtn,
        "dtns": parsed_dtns if parsed_dtns else None,
        "related_dtn": related_dtn,
        "lto_company": lto_company,
        "uploaded_by": uploaded_by,
        "upload_date_from": upload_date_from,
        "upload_date_to": upload_date_to,
        "date_received_from": date_received_from,
        "date_received_to": date_received_to,
        "reference_no": reference_no,
        "lto_number": lto_number,
        "address": address,
        "foreign_manufacturer": foreign_manufacturer,
        "foreign_manufacturer_address": foreign_manufacturer_address,
        "secpa_number": secpa_number,
        "certificate_number": certificate_number,
        "certificate_validity": certificate_validity,
        "decision": decision,
        "processed_time": processed_time,
        "timeline": timeline,
        "remarks": remarks,
        "product_line": product_line,
        "released_date_from": released_date_from,
        "released_date_to": released_date_to,
        "end_date_from": end_date_from,
        "end_date_to": end_date_to,
        "date_printed_from": date_printed_from,
        "date_printed_to": date_printed_to,
        "compliance_docs_date_received_from": compliance_docs_date_received_from,
        "compliance_docs_date_received_to": compliance_docs_date_received_to,
        "decked_date_from": decked_date_from,
        "decked_date_to": decked_date_to,
        "decked_to_user_id": decked_to_user_id,
        "timeline_risk": timeline_risk,
    }

    records, total = get_gmp_records(
        db=db, skip=0, limit=100000, search=search,
        filters=filters, sort_by=sort_by, sort_order=sort_order,
    )

    if not records:
        raise HTTPException(status_code=404, detail="No records found to export")

    from app.models.gmp_record import GMPApplicationLogs

    ALL_COLUMNS = _gmp_export_columns()
    ALL_LOG_STEPS = _gmp_export_log_steps()

    selected_ids = None
    if columns:
        selected_ids = {c.strip() for c in columns.split(",") if c.strip()}
    selected_columns = [
        c for c in ALL_COLUMNS if selected_ids is None or c[1] in selected_ids
    ]
    selected_log_steps = [
        s for s in ALL_LOG_STEPS if selected_ids is None or s in selected_ids
    ]
    if not selected_columns and not selected_log_steps:
        raise HTTPException(status_code=422, detail="No valid columns selected.")

    HEADERS = [c[0] for c in selected_columns]
    GETTERS = [c[2] for c in selected_columns]

    # One bulk query for every selected step across every exported record,
    # instead of a per-record/per-step query — then keep only each record's
    # most recent log per step (highest del_index; it's assigned sequentially
    # per record across every step, so it's a reliable "latest" order without
    # depending on wall-clock timestamps).
    latest_by_step: dict = {}
    if selected_log_steps:
        record_ids = [r.GMP_ID for r in records]
        logs = (
            db.query(GMPApplicationLogs)
            .filter(GMPApplicationLogs.gmp_record_id.in_(record_ids))
            .filter(GMPApplicationLogs.application_step.in_(selected_log_steps))
            .order_by(GMPApplicationLogs.gmp_record_id, GMPApplicationLogs.del_index.desc())
            .all()
        )
        for log in logs:
            bucket = latest_by_step.setdefault(log.gmp_record_id, {})
            bucket.setdefault(log.application_step, log)

    LOG_STEP_COLORS = [
        "FFF2CC", "D9EAD3", "FDE2C8", "CFE2F3",
        "EAD1DC", "D9D2E9", "FCE5CD", "D0E4F7",
    ]
    LOG_COLUMN_FILL_BY_INDEX: dict = {}
    for step_label in selected_log_steps:
        step_global_idx = ALL_LOG_STEPS.index(step_label)
        color = LOG_STEP_COLORS[step_global_idx % len(LOG_STEP_COLORS)]
        start_col = len(HEADERS) + 1
        HEADERS += [
            f"{step_label} — Name", f"{step_label} — Decision",
            f"{step_label} — Remarks", f"{step_label} — Date",
        ]
        for offset in range(4):
            LOG_COLUMN_FILL_BY_INDEX[start_col + offset] = color

    wb = Workbook(write_only=True)
    ws = wb.create_sheet("GMP Records")

    header_fill = PatternFill(start_color="1F4E79", end_color="1F4E79", fill_type="solid")
    header_font = Font(bold=True, color="FFFFFF", size=10)
    header_align = Alignment(horizontal="center", vertical="center")
    log_header_font = Font(bold=True, color="000000", size=10)

    for col_idx in range(1, len(HEADERS) + 1):
        ws.column_dimensions[get_column_letter(col_idx)].width = 22

    header_cells = []
    for col_idx, h in enumerate(HEADERS, start=1):
        c = WriteOnlyCell(ws, value=h)
        if col_idx in LOG_COLUMN_FILL_BY_INDEX:
            c.fill = PatternFill(
                start_color=LOG_COLUMN_FILL_BY_INDEX[col_idx],
                end_color=LOG_COLUMN_FILL_BY_INDEX[col_idx],
                fill_type="solid",
            )
            c.font = log_header_font
        else:
            c.fill = header_fill
            c.font = header_font
        c.alignment = header_align
        header_cells.append(c)
    ws.append(header_cells)

    for record in records:
        values = [
            (str(v) if v is not None else None)
            for v in (getter(record) for getter in GETTERS)
        ]
        step_logs = latest_by_step.get(record.GMP_ID, {})
        for step_label in selected_log_steps:
            log = step_logs.get(step_label)
            values += [
                log.user_name if log else None,
                log.application_decision if log else None,
                log.application_remarks if log else None,
                (str(log.accomplished_date) if log and log.accomplished_date else None),
            ]
        ws.append(values)

    output = io.BytesIO()
    wb.save(output)
    output.seek(0)

    from datetime import datetime as _dt
    filename = f"gmp_records_export_{_dt.now().strftime('%Y%m%d_%H%M%S')}.xlsx"
    return StreamingResponse(
        output,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Total-Records": str(total),
        },
    )


# ── List records ──────────────────────────────────────────────────────────────
@router.get("/", response_model=GMPRecordListResponse)
def get_gmp_queue(
    page: int = Query(1, ge=1),
    page_size: int = Query(100, ge=1, le=1000),
    search: Optional[str] = Query(None),
    dtns: Optional[str] = Query(None, description="Comma-separated DTN numbers"),
    tab: Optional[str] = Query(None, description="all | not_yet_decked | decked"),
    view: Optional[str] = Query(None, description="main (one row per DTN) | omit for all reference numbers"),
    duplicates_only: Optional[bool] = Query(None, description="Only DTNs whose reference records share a duplicate Type of Issuance"),
    app_status: Optional[str] = Query(None),
    est_category: Optional[str] = Query(None),
    pics_nonpics: Optional[str] = Query(None),
    transaction_type: Optional[str] = Query(None),
    type_of_issuance: Optional[str] = Query(None),
    current_step: Optional[str] = Query(None),
    evaluator: Optional[str] = Query(None),
    holder_user_id: Optional[int] = Query(None, description="Only applications whose open task is held by this user id"),
    recommendation: Optional[str] = Query(None, description="Only applications whose latest recommendation is exactly this"),
    dtn: Optional[int] = Query(None),
    related_dtn: Optional[str] = Query(None),
    lto_company: Optional[str] = Query(None),
    uploaded_by: Optional[str] = Query(None),
    upload_date_from: Optional[str] = Query(None),
    upload_date_to: Optional[str] = Query(None),
    date_received_from: Optional[str] = Query(None),
    date_received_to: Optional[str] = Query(None),
    # Extra per-column Advanced Filters fields — see TEXT_FIELD_COLUMNS /
    # DATE_RANGE_COLUMNS in app/crud/gmp_record.py::get_gmp_records.
    reference_no: Optional[str] = Query(None),
    lto_number: Optional[str] = Query(None),
    address: Optional[str] = Query(None),
    foreign_manufacturer: Optional[str] = Query(None),
    foreign_manufacturer_address: Optional[str] = Query(None),
    secpa_number: Optional[str] = Query(None),
    certificate_number: Optional[str] = Query(None),
    certificate_validity: Optional[str] = Query(None),
    decision: Optional[str] = Query(None),
    processed_time: Optional[str] = Query(None),
    timeline: Optional[str] = Query(None),
    remarks: Optional[str] = Query(None),
    product_line: Optional[str] = Query(None),
    released_date_from: Optional[str] = Query(None),
    released_date_to: Optional[str] = Query(None),
    end_date_from: Optional[str] = Query(None),
    end_date_to: Optional[str] = Query(None),
    date_printed_from: Optional[str] = Query(None),
    date_printed_to: Optional[str] = Query(None),
    compliance_docs_date_received_from: Optional[str] = Query(None),
    compliance_docs_date_received_to: Optional[str] = Query(None),
    decked_date_from: Optional[str] = Query(None),
    decked_date_to: Optional[str] = Query(None),
    decked_to_user_id: Optional[int] = Query(None, description="Only applications FIRST decked to this user id; the decked dates then apply to that first deck"),
    timeline_risk: Optional[str] = Query(None, pattern="^(near|beyond)(,(near|beyond))?$", description="Comma-separated: near, beyond, or near,beyond — same calc as the Tasks page's filter chips"),
    sort_by: str = Query("GMP_DATE_EXCEL_UPLOAD"),
    sort_order: str = Query("desc", pattern="^(asc|desc)$"),
    db: Session = Depends(get_db),
):
    skip = (page - 1) * page_size
    parsed_dtns = []
    if dtns:
        for raw in dtns.split(","):
            raw = raw.strip()
            if raw.isdigit():
                parsed_dtns.append(int(raw))

    filters = {
        "tab": tab, "view": view, "duplicates_only": duplicates_only, "app_status": app_status, "est_category": est_category,
        "pics_nonpics": pics_nonpics, "transaction_type": transaction_type,
        "type_of_issuance": type_of_issuance, "current_step": current_step,
        "evaluator": evaluator, "holder_user_id": holder_user_id, "recommendation": recommendation, "dtn": dtn,
        "dtns": parsed_dtns if parsed_dtns else None,
        "related_dtn": related_dtn,
        "lto_company": lto_company,
        "uploaded_by": uploaded_by,
        "upload_date_from": upload_date_from,
        "upload_date_to": upload_date_to,
        "date_received_from": date_received_from,
        "date_received_to": date_received_to,
        "reference_no": reference_no,
        "lto_number": lto_number,
        "address": address,
        "foreign_manufacturer": foreign_manufacturer,
        "foreign_manufacturer_address": foreign_manufacturer_address,
        "secpa_number": secpa_number,
        "certificate_number": certificate_number,
        "certificate_validity": certificate_validity,
        "decision": decision,
        "processed_time": processed_time,
        "timeline": timeline,
        "remarks": remarks,
        "product_line": product_line,
        "released_date_from": released_date_from,
        "released_date_to": released_date_to,
        "end_date_from": end_date_from,
        "end_date_to": end_date_to,
        "date_printed_from": date_printed_from,
        "date_printed_to": date_printed_to,
        "compliance_docs_date_received_from": compliance_docs_date_received_from,
        "compliance_docs_date_received_to": compliance_docs_date_received_to,
        "decked_date_from": decked_date_from,
        "decked_date_to": decked_date_to,
        "decked_to_user_id": decked_to_user_id,
        "timeline_risk": timeline_risk,
    }

    found_dtns = None
    if parsed_dtns:
        records, total, found_dtns = get_gmp_records(
            db=db, skip=skip, limit=page_size, search=search,
            filters=filters, sort_by=sort_by, sort_order=sort_order,
            include_found_dtns=True,
        )
    else:
        records, total = get_gmp_records(
            db=db, skip=skip, limit=page_size, search=search,
            filters=filters, sort_by=sort_by, sort_order=sort_order,
        )
    total_pages = math.ceil(total / page_size) if total > 0 else 0
    return {
        "total": total, "page": page, "page_size": page_size,
        "total_pages": total_pages, "data": records,
        "found_dtns": found_dtns,
    }


# ── Filter counts for sidebar (static — must be before /{record_id}) ──────────
@router.get("/filter-counts")
def get_gmp_filter_counts(
    tab: Optional[str] = Query(None, description="'decked' | 'not_yet_decked' | omit for All Reports"),
    view: Optional[str] = Query(None, description="main (one row per DTN) | omit for all reference numbers"),
    db: Session = Depends(get_db),
):
    not_trashed = or_(GMPRecord.GMP_TRASH.is_(None), GMPRecord.GMP_TRASH != "deleted")
    primary_base = crud._primary_only(db.query(GMPRecord).filter(not_trashed))
    # Mirrors get_gmp_records: "All Reports" + view=main (or omitted "view")
    # each drive whether "total" (and the TopTabs "All" badge) is counted
    # with every reference number as its own row, or one row per DTN.
    # "Decked"/"Not Yet Decked" key off workflow state, which only the
    # primary ('-01') reference ever carries, so those stay primary-only
    # regardless of view.
    total = primary_base.count() if view == "main" else db.query(GMPRecord).filter(not_trashed).count()
    decked_ids = crud._decked_subquery(db)
    decked = primary_base.filter(
        or_(GMPRecord.GMP_ID.in_(decked_ids), GMPRecord.GMP_APP_STATUS == "COMPLETED")
    ).count()
    not_yet_decked = primary_base.filter(
        GMPRecord.GMP_ID.notin_(decked_ids),
        or_(GMPRecord.GMP_APP_STATUS != "COMPLETED", GMPRecord.GMP_APP_STATUS.is_(None)),
    ).count()

    # The "All" option inside each group, and each value's own count, need to
    # match whichever tab is actually active — otherwise the numbers next to
    # a sidebar option don't add up to what clicking it actually returns.
    tab_total = {"decked": decked, "not_yet_decked": not_yet_decked}.get(tab, total)

    # Per-group dot colors — each group gets a distinct accent
    GROUP_COLORS = {
        "app_status":       {
            "ON-PROCESS":  "#3b82f6",
            "COMPLETED":   "#10b981",
            "PENDING":     "#f59e0b",
            "FOR DECKING": "#06b6d4",
            "DECKED":      "#6366f1",
            "DISAPPROVED": "#ef4444",
            "IN PROGRESS": "#facc15",   # yellow
            "RELEASED":    "#10b981",   # green
            # "No Status" (the empty bucket) isn't listed here on purpose —
            # it falls through to the "#94a3b8" gray default below.
        },
        # Real category values listed explicitly so they render cyan
        # (matching the Category group's header accent); "No Category" (the
        # empty bucket) isn't listed on purpose — it falls through to the
        # gray default below, same pattern as "No Status" above.
        "est_category": {
            "PIC/S":               "#06b6d4",
            "NON PIC/S":           "#06b6d4",
            "LETTER and CORRECTION": "#06b6d4",
        },
        # These match each group's own header/accent color on the frontend
        # (QueueFilters.jsx GROUP_ACCENT) — item dots used to use an
        # unrelated palette here, so a group's items didn't visually match
        # its own header color.
        "transaction_type": "#f97316",   # orange — matches Transaction Type group accent
        "type_of_issuance": "#8b5cf6",   # purple — matches Issuance Type group accent
    }

    def _colored_group(field, label, key, empty_value=None, empty_label="(Empty)"):
        raw_items = crud.get_field_counts(db, field, tab=tab, view=view, empty_value=empty_value, empty_label=empty_label)
        color_map = GROUP_COLORS.get(key, "#94a3b8")
        colored = []
        for item in raw_items:
            if isinstance(color_map, dict):
                c = color_map.get((item["value"] or "").upper(), "#94a3b8")
            else:
                c = color_map
            colored.append({**item, "color": c})
        return {
            "label": label, "key": key,
            "items": [{"value": "all", "label": "All", "count": tab_total, "color": "#94a3b8"}] + colored,
        }

    return {
        "total": total, "not_yet_decked": not_yet_decked, "decked": decked,
        "groups": [
            # "__EMPTY__" mirrors the sentinel get_gmp_records already
            # accepts for app_status — without it, records with no status
            # set yet are invisible in this sidebar (dropped silently)
            # despite counting toward "All".
            _colored_group("GMP_APP_STATUS",       "Application Status", "app_status",
                            empty_value="__EMPTY__", empty_label="No Status"),
            _colored_group("GMP_EST_CATEGORY",     "Category",           "est_category",
                            empty_value="__EMPTY__", empty_label="No Category"),
            _colored_group("GMP_TRANSACTION_TYPE", "Transaction Type",   "transaction_type"),
            _colored_group("GMP_TYPE_OF_ISSUANCE", "Issuance Type",      "type_of_issuance"),
        ],
    }


# ── Summary (static — must be before /{record_id}) ────────────────────────────
@router.get("/summary", response_model=GMPRecordSummary)
def get_summary(db: Session = Depends(get_db)):
    return crud.get_gmp_summary(db)


# ── Evaluator filter options (static — must be before /{record_id}) ──────────
@router.get("/evaluators")
def get_evaluator_options(db: Session = Depends(get_db)):
    return {"evaluators": crud.get_gmp_evaluator_options(db)}


# ── Who holds open tasks (static — must be before /{record_id}) ──────────────
@router.get("/step-holders")
def get_step_holders(
    step: Optional[str] = Query(None, description="Only people holding an open task at this step"),
    db: Session = Depends(get_db),
):
    return {"holders": crud.get_gmp_step_holders(db, step)}


# ── "Decked to" filter options (static — must be before /{record_id}) ────────
@router.get("/decked-to-options")
def get_decked_to_options(
    decked_date_from: Optional[str] = Query(None),
    decked_date_to: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    return {"people": crud.get_gmp_decked_to_options(db, decked_date_from, decked_date_to)}


# ── Recommendation filter options (static — must be before /{record_id}) ─────
@router.get("/recommendation-options")
def get_recommendation_options(
    current_step: Optional[str] = Query(None, description="Only count applications at this step"),
    holder_user_id: Optional[int] = Query(None, description="Only count applications whose open task is held by this user id"),
    decked_to_user_id: Optional[int] = Query(None, description="Only count applications first decked to this user id"),
    decked_date_from: Optional[str] = Query(None),
    decked_date_to: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    return {"options": crud.get_gmp_recommendation_options(
        db, current_step, holder_user_id, decked_to_user_id, decked_date_from, decked_date_to,
    )}


# ── Worksheet in Google Docs (static — must be before /{record_id}) ──────────
WORKSHEET_CATEGORY = "WORKSHEET"
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
GOOGLE_ACCOUNT_DOMAIN = "@fda.gov.ph"


def _is_worksheet_docx(doc) -> bool:
    is_docx = doc.mime_type == DOCX_MIME or (doc.original_filename or "").lower().endswith(".docx")
    return (
        is_docx
        and (doc.db_entry_type or "").upper() == "FGMP"
        and (doc.doc_category or "").strip().upper() == WORKSHEET_CATEGORY
    )


def _worksheet_docs_for_dtn(db: Session, dtn: Optional[str]):
    from app.models.application_document import ApplicationDocument

    dtn = (dtn or "").strip()
    if not dtn:
        return []
    docs = (
        db.query(ApplicationDocument)
        .filter(ApplicationDocument.db_dtn == dtn, ApplicationDocument.is_deleted == 0)
        .all()
    )
    return [d for d in docs if _is_worksheet_docx(d)]


def _record_ids_for_dtn(db: Session, dtn: Optional[str]) -> List[int]:
    dtn = (dtn or "").strip()
    if not dtn.isdigit():
        return []
    return [rid for (rid,) in db.query(GMPRecord.GMP_ID).filter(GMPRecord.GMP_DTN == int(dtn)).all()]


def _remove_worksheet_access(file_ids: List[str]) -> None:
    """Runs after the response: a Drive failure must never block a workflow move."""
    from app.services.google_drive import remove_user_edit_comment_access

    for file_id in file_ids:
        try:
            remove_user_edit_comment_access(file_id)
        except Exception as exc:
            print(f"[GDrive] removing worksheet access failed for {file_id}: {exc}")


def _queue_worksheet_access_removal(background_tasks: BackgroundTasks, db: Session, record_id: int) -> None:
    """After an application moves, clear edit/comment access on its worksheets
    so only whoever holds it next can get access again (via the Open button)."""
    record = db.query(GMPRecord).filter(GMPRecord.GMP_ID == record_id).first()
    if not record or record.GMP_DTN is None:
        return
    file_ids = [d.drive_file_id for d in _worksheet_docs_for_dtn(db, str(record.GMP_DTN)) if d.drive_file_id]
    if file_ids:
        background_tasks.add_task(_remove_worksheet_access, file_ids)


@router.get("/worksheets/comment-counts")
def get_worksheet_comment_counts(dtn: str = Query(...), db: Session = Depends(get_db)):
    """Open comments per FGMP WORKSHEET .docx for a DTN, plus the total.
    A file that can't be read comes back as null rather than failing the list."""
    from app.services.google_drive import count_docx_open_comments

    files = {}
    total_comments = total_replies = 0
    for doc in _worksheet_docs_for_dtn(db, dtn):
        try:
            counts = count_docx_open_comments(doc.drive_file_id)
        except Exception as exc:
            print(f"[GDrive] counting comments failed for doc {doc.id}: {exc}")
            files[doc.id] = None
            continue
        files[doc.id] = counts
        total_comments += counts["comments"]
        total_replies += counts["replies"]
    return {"files": files, "total_comments": total_comments, "total_replies": total_replies}


@router.post("/worksheets/{document_id}/open")
def open_worksheet_in_google_docs(
    document_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Give the current user Google Docs access to an FGMP WORKSHEET .docx and
    return its editor link. Only whoever currently holds the application (an
    open task on it) gets access: edit if they uploaded the worksheet, comment
    otherwise. Access is cleared each time the application moves (see
    _queue_worksheet_access_removal). It goes to the user's app email, which
    must be their FDA Google account."""
    from app.models.application_document import ApplicationDocument
    from app.models.gmp_record import GMPApplicationLogs
    from app.services.google_drive import grant_user_access

    doc = (
        db.query(ApplicationDocument)
        .filter(ApplicationDocument.id == document_id, ApplicationDocument.is_deleted == 0)
        .first()
    )
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found.")
    if not _is_worksheet_docx(doc):
        raise HTTPException(status_code=400, detail="Only FGMP WORKSHEET .docx files can be opened in Google Docs.")

    record_ids = _record_ids_for_dtn(db, doc.db_dtn)
    holds_app = bool(record_ids) and db.query(GMPApplicationLogs.id).filter(
        GMPApplicationLogs.gmp_record_id.in_(record_ids),
        GMPApplicationLogs.user_id == current_user.id,
        GMPApplicationLogs.del_thread == "Open",
    ).first() is not None
    if not holds_app:
        raise HTTPException(
            status_code=403,
            detail="You can only open this worksheet while the application is at your step.",
        )
    role = "writer" if doc.uploaded_by_user_id == current_user.id else "commenter"

    email = (current_user.email or "").strip()
    if not email.lower().endswith(GOOGLE_ACCOUNT_DOMAIN):
        raise HTTPException(
            status_code=400,
            detail=f"Your app email ({email or 'none'}) isn't an {GOOGLE_ACCOUNT_DOMAIN} Google account. "
                   "Ask an admin to update your email in the app.",
        )

    try:
        granted = grant_user_access(doc.drive_file_id, email, role)
    except Exception as exc:
        print(f"[GDrive] grant_user_access failed for doc {document_id}, {email}: {exc}")
        raise HTTPException(status_code=502, detail="Couldn't give you access in Google Drive. Please try again.")

    return {
        "role": "editor" if role == "writer" else "commenter",
        "drive_role": granted,
        "email": email,
        "edit_url": f"https://docs.google.com/document/d/{doc.drive_file_id}/edit?rtpof=true&sd=true",
    }


# ── Log step definitions (static) ─────────────────────────────────────────────
@router.get("/log-steps")
def get_log_steps():
    # `actions` is derived from GMP_ACTION_ROUTES and is the single source of
    # truth for the WorkflowModal Action dropdown — see gmp_actions_for_step().
    return {
        "steps": [
            {
                "label": label,
                "del_index": idx,
                "actions": gmp_actions_for_step(label),
            }
            for label, idx in GMP_LOG_STEPS
        ]
    }


# ── Tasks for current user (static — must be before /{record_id}) ─────────────
@router.get("/tasks", response_model=GMPTaskListResponse)
def get_my_gmp_tasks(
    application_step: Optional[str] = Query(None),
    is_received: Optional[int] = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(10000, ge=1, le=10000),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    username = getattr(current_user, "username", None)
    user_id = getattr(current_user, "id", None)
    if not username and user_id is None:
        return {"total": 0, "page": page, "page_size": page_size, "total_pages": 0, "data": []}
    logs, total = gmp_logs.get_tasks_for_user(
        db, username, application_step, is_received, page, page_size, user_id=user_id
    )
    total_pages = math.ceil(total / page_size) if total > 0 else 0
    return {
        "total": total, "page": page, "page_size": page_size,
        "total_pages": total_pages, "data": logs,
    }

# ── Unclaimed tasks the current user may claim (static — before /{record_id}) ─
# OD Receiving / OD Releasing tasks are created unassigned; any member of the
# step's group can claim one. Also returns the steps the user can claim from so
# the page can show those tabs even when the user has no tasks of their own.
@router.get("/tasks/unclaimed", response_model=GMPUnclaimedTasksResponse)
def get_unclaimed_gmp_tasks(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    steps, logs = gmp_logs.get_unclaimed_logs_for_user(db, current_user)
    return {"claimable_steps": steps, "total": len(logs), "data": logs}


# ── Task count for current user (static — must be before /{record_id}) ───────
@router.get("/tasks/my-task-count")
def get_my_gmp_task_count(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    username = getattr(current_user, "username", None)
    user_id = getattr(current_user, "id", None)
    if not username and user_id is None:
        return {"count": 0}
    count = gmp_logs.get_task_count_for_user(db, username, user_id=user_id)
    return {"count": count}


# ── Task counts for a batch of users (static — must be before /{record_id}) ──
# Powers the Bulk Deck modal's evaluator checklist, which shows each
# evaluator's current open-task count next to their name so staff can weigh
# workload before the preset split assigns applications to them.
@router.get("/tasks/task-counts")
def get_gmp_task_counts(
    user_ids: str = Query(..., description="Comma-separated user ids"),
    db: Session = Depends(get_db),
):
    ids: List[int] = []
    for part in user_ids.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            ids.append(int(part))
        except ValueError:
            pass
    return gmp_logs.get_task_counts_for_user_ids(db, ids)


# ── Mark task received (static prefix /logs/ — must be before /{record_id}) ───
@router.patch("/logs/{log_id}/receive", response_model=GMPApplicationLogResponse)
def mark_task_received(
    log_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    username = getattr(current_user, "username", None)
    log = gmp_logs.mark_received(db, log_id, username)
    if not log:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                            detail=f"Log {log_id} not found")
    return log


# ── Mark task opened (static prefix /logs/) ───────────────────────────────────
# Recorded only when the logged-in user is the task's assignee.
@router.patch("/logs/{log_id}/read", response_model=GMPApplicationLogResponse)
def mark_task_opened(
    log_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    log = gmp_logs.mark_opened(db, log_id, current_user.id)
    if not log:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                            detail=f"Log {log_id} not found")
    return log


# ── Toggle star (static prefix /logs/) ────────────────────────────────────────
# ── Claim an unassigned (UNCLAIMED) task ──────────────────────────────────────
# Only members of the step's group may claim; first one wins (atomic update in
# gmp_logs.claim_log), the rest get 409.
@router.patch("/logs/{log_id}/claim", response_model=GMPApplicationLogResponse)
def claim_gmp_log(
    log_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    log = gmp_logs.get_log_by_id(db, log_id)
    if not log:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                            detail=f"Log {log_id} not found")

    required_group = GMP_UNCLAIMED_STEP_GROUPS.get(log.application_step)
    if required_group is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Step '{log.application_step}' does not support claiming.",
        )
    if required_group not in {g.id for g in current_user.groups}:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only members of this step's group can claim this task.",
        )

    claimed = gmp_logs.claim_log(db, log_id, current_user)
    if not claimed:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This task was already claimed by someone else.",
        )
    return claimed


@router.patch("/logs/{log_id}/star", response_model=GMPApplicationLogResponse)
def toggle_task_star(
    log_id: int,
    starred: bool = Query(..., description="true = star, false = unstar"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    log = gmp_logs.toggle_star(db, log_id, starred)
    if not log:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                            detail=f"Log {log_id} not found")
    return log


# ── Field audit logs (static prefix /audit-logs/ — before /{record_id}) ───────
@router.get("/audit-logs/session/{session_id}", response_model=List[GMPFieldAuditLogResponse])
def get_field_audit_logs_for_session(
    session_id: str, db: Session = Depends(get_db)
):
    return crud.get_field_audit_logs_by_session(db, session_id)


@router.get("/audit-logs/{record_id}", response_model=List[GMPFieldAuditLogResponse])
def get_field_audit_logs(
    record_id: int,
    page: int = Query(1, ge=1),
    page_size: int = Query(100, ge=1, le=500),
    db: Session = Depends(get_db),
):
    skip = (page - 1) * page_size
    logs, _ = crud.get_field_audit_logs(
        db=db, gmp_record_id=record_id, skip=skip, limit=page_size,
    )
    return logs


# ── Create record (POST /) ─────────────────────────────────────────────────────
@router.post("/", response_model=GMPRecordResponse, status_code=status.HTTP_201_CREATED)
def create_record(
    record: GMPRecordCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    return crud.create_gmp_record(
        db, record,
        user_name=getattr(current_user, "username", None),
        user_id=getattr(current_user, "id", None),
    )


# ── Resolve-or-create a record by DTN (FGMP batch folder upload) ──────────────
@router.post("/resolve-or-create-by-dtn", response_model=GMPResolveOrCreateByDtnResponse)
def resolve_or_create_by_dtn(
    req: GMPResolveOrCreateByDtnRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Return the record a DTN's uploaded documents should attach to.

    Any non-deleted record for the DTN (primary or a sibling reference number)
    is reused — a fresh record is created ONLY when the DTN has none at all.
    This is called at upload time, so it also absorbs the case where the record
    was created/deleted between staging the files and clicking Upload.
    """
    try:
        dtn_int = int(str(req.dtn).strip())
    except (TypeError, ValueError):
        raise HTTPException(status_code=422, detail="dtn must be a numeric DTN.")

    def _live_record_for_dtn():
        return (
            db.query(GMPRecord)
            .filter(
                GMPRecord.GMP_DTN == dtn_int,
                or_(GMPRecord.GMP_TRASH.is_(None), GMPRecord.GMP_TRASH != "deleted"),
            )
            .order_by(GMPRecord.GMP_ID.asc())
            .first()
        )

    existing = _live_record_for_dtn()
    if existing:
        return {"record": existing, "created": False}

    payload = GMPRecordCreate(
        GMP_DTN=dtn_int,
        **({"GMP_LTO_COMPANY": req.company} if req.company else {}),
        **({"GMP_TRANSACTION_TYPE": req.transaction_type} if req.transaction_type else {}),
    )
    try:
        created = crud.create_gmp_record(
            db, payload,
            user_name=getattr(current_user, "username", None),
            user_id=getattr(current_user, "id", None),
        )
        return {"record": created, "created": True}
    except IntegrityError:
        # Lost a race — GMP_REFERENCE_NO is unique, so a concurrent create for
        # the same DTN's "-01" trips this. Fall back to whatever now exists.
        db.rollback()
        existing = _live_record_for_dtn()
        if existing:
            return {"record": existing, "created": False}
        raise


# ── Single record — GET / PUT / DELETE /{record_id} ───────────────────────────
@router.get("/{record_id}", response_model=GMPRecordResponse)
def get_record(record_id: int, db: Session = Depends(get_db)):
    record = crud.get_gmp_record(db, record_id)
    if not record:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                            detail=f"GMP record {record_id} not found")
    return record


@router.put("/{record_id}", response_model=GMPRecordResponse)
def update_record(
    record_id: int,
    record_update: GMPRecordUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    updated = crud.update_gmp_record(
        db, record_id, record_update,
        user_name=getattr(current_user, "username", None),
        user_id=getattr(current_user, "id", None),
    )
    if not updated:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                            detail=f"GMP record {record_id} not found")
    return updated


@router.delete("/{record_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_record(
    record_id: int,
    hard_delete: bool = Query(False),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    if hard_delete:
        success = crud.hard_delete_gmp_record(db, record_id)
    else:
        success = crud.delete_gmp_record(
            db, record_id,
            user_name=getattr(current_user, "username", None),
            user_id=getattr(current_user, "id", None),
        )
    if not success:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                            detail=f"GMP record {record_id} not found")
    return None


# ── Add issuance (duplicate record under same DTN, new issuance type) ────────
@router.post("/{record_id}/add-issuance", response_model=GMPRecordResponse, status_code=status.HTTP_201_CREATED)
def add_issuance(
    record_id: int,
    req: GMPAddIssuanceRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    new_record = crud.add_gmp_issuance(
        db, record_id, req.type_of_issuance,
        user_name=getattr(current_user, "username", None),
        user_id=getattr(current_user, "id", None),
    )
    if not new_record:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"GMP record {record_id} not found or has no DTN to duplicate under.",
        )
    return new_record


# ── Reopen to Decking (same record — no new reference number) ────────────────
@router.post("/{record_id}/reopen", response_model=GMPRecordResponse)
def reopen_to_decking(
    record_id: int,
    req: GMPReopenRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    new_record = crud.reopen_gmp_to_decking(
        db, record_id, req.related_dtn,
        user_name=getattr(current_user, "username", None),
        user_id=getattr(current_user, "id", None),
    )
    if not new_record:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"GMP record {record_id} not found or has no DTN to reopen under.",
        )
    return new_record


# ── Sibling reference numbers under the same DTN ──────────────────────────────
@router.get("/{record_id}/siblings", response_model=List[GMPRecordResponse])
def get_siblings(record_id: int, db: Session = Depends(get_db)):
    return crud.get_gmp_siblings(db, record_id)


# ── Update issuance-specific fields on a single reference number ──────────────
@router.patch("/{record_id}/issuance-fields", response_model=GMPRecordResponse)
def update_issuance_fields(
    record_id: int,
    req: GMPIssuanceFieldsUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    updated = crud.update_gmp_issuance_fields(
        db, record_id,
        type_of_issuance=req.type_of_issuance,
        certificate_number=req.certificate_number,
        certificate_validity=req.certificate_validity,
        secpa_number=req.secpa_number,
        user_name=getattr(current_user, "username", None),
        user_id=getattr(current_user, "id", None),
    )
    if not updated:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                            detail=f"GMP record {record_id} not found")
    return updated


# ── Application logs for a record ─────────────────────────────────────────────
@router.get("/{record_id}/logs", response_model=List[GMPApplicationLogResponse])
def get_logs(
    record_id: int,
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
):
    skip = (page - 1) * page_size
    logs, _ = get_gmp_logs(db=db, gmp_id=record_id, skip=skip, limit=page_size)
    # Resolve each log's owner from user_id → current username / name / alias
    # so the screen (WorkflowModal history, reassign/reroute "current assignee")
    # never shows a stale user_name.
    gmp_logs.attach_assignee_info(db, logs)
    return logs


# ── Assign evaluator ──────────────────────────────────────────────────────────
@router.post("/{record_id}/assign", response_model=GMPRecordResponse)
def assign_evaluator(
    record_id: int,
    evaluator_name: str = Query(..., description="Name of evaluator to assign"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    updated = crud.assign_evaluator(
        db, record_id, evaluator_name,
        user_name=getattr(current_user, "username", None),
        user_id=getattr(current_user, "id", None),
    )
    if not updated:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                            detail=f"GMP record {record_id} not found")
    return updated


# ── Advance workflow step ─────────────────────────────────────────────────────
# Routing is entirely table-driven via GMP_ACTION_ROUTES (see
# app/crud/gmp_record.py) — keyed by the exact (current_step, action) pair sent
# from the frontend. This replaces the old positional
# "GMP_LOG_STEPS[current_idx + 1]" logic, which could only ever move forward
# one fixed step at a time and could not express the Evaluator ⇄ Checker loop,
# the Evaluator → QA Admin skip, or any of the "Return to X" backward routes.
@router.post("/{record_id}/advance-step", response_model=GMPApplicationLogResponse)
def advance_step(
    record_id: int,
    req: GMPAdvanceStepRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    record = db.query(GMPRecord).filter(GMPRecord.GMP_ID == record_id).first()
    if not record:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Record {record_id} not found")

    is_valid_route, next_step_label = resolve_next_step(req.current_step, req.action)
    if not is_valid_route:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Unrecognized action '{req.action}' from step '{req.current_step}'. "
                "No routing rule exists for this combination in GMP_ACTION_ROUTES — "
                "add one if this is a new, intentional workflow action."
            ),
        )

    next_del_index = GMP_STEP_DEL_INDEX.get(next_step_label) if next_step_label else None

    # The assignee is identified by id; the username stored on the new row is
    # looked up from it (the frontend no longer sends a name). A bad/inactive
    # id is a 400 here, before anything is written.
    # Multi-assignee steps (e.g. CDRR-OD Signature Facilitator) send a list of
    # ids instead — one open log per person, first to complete wins (see
    # gmp_logs.advance_step). Takes priority over the single-assignee path.
    next_assignees = None
    if req.next_assignee_ids and next_step_label:
        next_assignees = [
            {"id": uid, "name": _resolve_assignee(db, uid)} for uid in req.next_assignee_ids
        ]

    next_assignee_id = req.next_assignee_id if next_step_label else None
    # "Send back" actions (Return to X, and the Checker's return to Evaluator)
    # default to whoever last held the step they're going back to, so a bounced
    # application lands with the person who was working it. The frontend
    # pre-fills the same person in an editable dropdown; this is the safety net
    # for callers that don't (bulk endorse) or when the pick doesn't come through.
    # Not for an Unclaimed step (OD Receiving / OD Releasing): that task is meant
    # to wait in the Unclaimed tab for the group to claim, not go to whoever held
    # the step last.
    if (
        next_assignee_id is None and next_step_label and not next_assignees
        and next_step_label not in GMP_UNCLAIMED_STEP_GROUPS
    ):
        next_assignee_id = gmp_logs.previous_active_step_holder_id(
            db, record_id, next_step_label
        )
    next_assignee_name = _resolve_assignee(db, next_assignee_id)

    try:
        new_log = gmp_logs.advance_step(
            db, record_id,
            req.current_step, req.action, req.recommendation, req.remarks,
            next_assignee_name,
            next_assignee_id,
            next_step_label, next_del_index,
            next_assignees=next_assignees,
            performed_by_name=getattr(current_user, "username", None),
            performed_by_id=getattr(current_user, "id", None),
            performed_by_alias=getattr(current_user, "alias", None),
            performed_by_full_name=_full_name(current_user),
            action_type=req.action_type,
            decision_result=req.decision_result,
            decision_authority_id=req.decision_authority_id,
            decision_authority_name=req.decision_authority_name,
            doctrack_remarks=req.doctrack_remarks,
            deadline_date=req.deadline_date,
            working_days=req.working_days,
            completion_status=req.completion_status,
        )
    except gmp_logs.StepAlreadyMovedError as exc:
        # Stale screen / double submit: nothing was written.
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))

    if not new_log:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No open log found for step '{req.current_step}' on record {record_id}",
        )
    # "For Compliance" loops back to the same step and person — nothing moved.
    stays_with_same_person = (
        next_step_label == req.current_step and next_assignee_id == getattr(current_user, "id", None)
    )
    if not stays_with_same_person:
        _queue_worksheet_access_removal(background_tasks, db, record_id)
    return new_log


# ── Update a specific log (complete with decision details) ────────────────────
@router.patch("/logs/{log_id}", response_model=GMPApplicationLogResponse)
def update_log(
    log_id: int,
    req: GMPApplicationLogUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    # `accomplished_date` is already a real datetime by this point (or None) —
    # GMPApplicationLogUpdate's flexible-date validator normalizes it, instead
    # of the old manual `datetime.fromisoformat` call here that silently kept
    # the raw unparsed string on failure.
    update_data = req.model_dump(exclude_unset=True)
    log = gmp_logs.update_log(db, log_id, update_data)
    if not log:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                            detail=f"Log {log_id} not found")
    return log


# ── Edit one step's remark (pencil on the Application Info Remarks card) ──────
# Unlike update_log above, this leaves a Field Audit Log row (old → new), and
# only the remark's author (the user who held that step) may edit it.
@router.patch("/logs/{log_id}/remarks", response_model=GMPApplicationLogResponse)
def edit_log_remark(
    log_id: int,
    req: GMPLogRemarkUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    text = (req.application_remarks or "").strip()
    if not text:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                            detail="Remark can't be empty.")
    existing = gmp_logs.get_log_by_id(db, log_id)
    if not existing:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                            detail=f"Log {log_id} not found")
    # A step remark belongs to whoever held that step: matched on user_id.
    if existing.user_id is None or existing.user_id != current_user.id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                            detail="Only the person who wrote this remark can edit it.")
    log = gmp_logs.edit_log_remark(
        db, log_id, text,
        user_name=getattr(current_user, "username", None),
        user_id=getattr(current_user, "id", None),
    )
    if not log:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                            detail=f"Log {log_id} not found")
    return log


# ── Reassign ──────────────────────────────────────────────────────────────────
@router.post("/{record_id}/reassign", response_model=GMPApplicationLogResponse)
def reassign_step(
    record_id: int,
    req: GMPReassignRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    # Reassignment always targets a specific person — the id is required and
    # must be a real active user; the username to store is looked up from it.
    reassigned_to_user_name = _resolve_assignee(db, req.reassigned_to_user_id)
    if not reassigned_to_user_name:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Reassignment needs a valid assignee (reassigned_to_user_id).",
        )

    new_log = gmp_logs.reassign(
        db,
        gmp_record_id=record_id,
        application_step=req.application_step,
        reassigned_by_user_name=getattr(current_user, "username", None),
        reassigned_by_user_id=getattr(current_user, "id", None),
        reassigned_by_alias=getattr(current_user, "alias", None),
        reassigned_by_full_name=_full_name(current_user),
        reassigned_to_user_name=reassigned_to_user_name,
        reassigned_to_user_id=req.reassigned_to_user_id,
        reassignment_reason=req.reassignment_reason,
        reassignment_remarks=req.reassignment_remarks,
    )
    if not new_log:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No open IN PROGRESS log found for step '{req.application_step}' on record {record_id}",
        )
    _queue_worksheet_access_removal(background_tasks, db, record_id)
    return new_log


# ── Reroute ───────────────────────────────────────────────────────────────────
@router.post("/{record_id}/reroute", response_model=GMPApplicationLogResponse)
def reroute_step(
    record_id: int,
    req: GMPRerouteRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    # Reroute may or may not name a specific person. When it does, the id is
    # the identifier and the username is looked up from it; a bad id is a 400.
    target_user_name = _resolve_assignee(db, req.target_user_id)

    new_log = gmp_logs.reroute(
        db,
        gmp_record_id=record_id,
        reroute_from_step=req.reroute_from_step,
        reroute_target_step=req.reroute_target_step,
        rerouted_by_user_name=getattr(current_user, "username", None),
        rerouted_by_user_id=getattr(current_user, "id", None),
        rerouted_by_alias=getattr(current_user, "alias", None),
        rerouted_by_full_name=_full_name(current_user),
        target_user_name=target_user_name,
        target_user_id=req.target_user_id,
        reroute_reason=req.reroute_reason,
        reroute_remarks=req.reroute_remarks,
    )
    if not new_log:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No open log found for step '{req.reroute_from_step}' on record {record_id}",
        )
    _queue_worksheet_access_removal(background_tasks, db, record_id)
    return new_log


# ── Undeck ────────────────────────────────────────────────────────────────────
# Same groups as the Undeck item on the Queue screen (GMPQueuePage.jsx).
UNDECK_ALLOWED_GROUPS = {"fgmp decker", "lrd chief admin", "it"}


@router.post("/{record_id}/undeck", response_model=GMPApplicationLogResponse)
def undeck_application(
    record_id: int,
    req: GMPUndeckRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Send an application back to "not yet decked". Only for an application
    that was returned / re-routed to Decking, and only for FGMP Decker,
    LRD Chief Admin and IT. A reason is required."""
    mine = {(g.name or "").strip().lower() for g in (current_user.groups or [])}
    if not (mine & UNDECK_ALLOWED_GROUPS):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only FGMP Decker, LRD Chief Admin or IT can undeck an application.",
        )
    reason = (req.reason or "").strip()
    if not reason:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="A reason is required to undeck an application.",
        )
    try:
        log = gmp_logs.undeck(
            db, record_id, reason,
            undecked_by_user_name=getattr(current_user, "username", None),
            undecked_by_user_id=getattr(current_user, "id", None),
        )
    except gmp_logs.UndeckNotAllowedError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    if not log:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No open Decking task found on record {record_id}.",
        )
    _queue_worksheet_access_removal(background_tasks, db, record_id)
    return log


# ── Excel upload ──────────────────────────────────────────────────────────────
def _friendly_row_error(e: Exception) -> str:
    """
    Turn whatever exception blew up while saving one Excel row into
    something the person uploading the file can actually understand and
    act on, instead of a raw SQLAlchemy/PyMySQL driver message (e.g.
    "(pymysql.err.DataError) (1406, \"Data too long for column
    'GMP_EST_CATEGORY' at row 1\")"). The real exception is still printed
    to the server log via traceback.print_exc() right before this runs, so
    nothing is lost for troubleshooting — this is only what the uploader sees.
    """
    if isinstance(e, DataError):
        return "One or more fields are too long for that column — shorten the text and try again."
    if isinstance(e, IntegrityError):
        if "duplicate" in str(e).lower():
            return "This DTN already exists — skipped."
        return "This row conflicts with existing data and couldn't be saved."
    if isinstance(e, SQLAlchemyError):
        return "This row couldn't be saved due to a database error — please check its values and try again."
    return "This row couldn't be imported — please check its values and try again."


@router.post("/upload-preview", summary="Preview a GMP Excel upload before committing it")
async def preview_gmp_excel(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """
    Read-only pass over the file: parses every row and checks each DTN
    against existing records AND against other rows already seen earlier in
    this same file — without writing anything to the database. Powers the
    upload modal's confirmation screen ("N will be added, M will be
    skipped — here's why") so the user sees the outcome before committing
    to the real /upload call. The dedup rule here mirrors /upload exactly
    (a row needs a DTN, and that DTN can't already exist) so the preview
    never promises something the real upload won't do.
    """
    import pandas as pd
    import numpy as np
    from app.crud.gmp_upload import (
        _parse_date as _parse_upload_date,
        GMP_LOG_STEPS_EXCEL, resolve_step_assignee,
    )

    if not file.filename.endswith((".xlsx", ".xls")):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only .xlsx or .xls files are accepted.",
        )

    contents = await file.read()
    try:
        df = pd.read_excel(io.BytesIO(contents), sheet_name="Template")
    except Exception:
        try:
            df = pd.read_excel(io.BytesIO(contents))
        except Exception as e:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Could not read the Excel file: {str(e)}",
            )

    if df.empty:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No data rows found in the uploaded file.",
        )

    df.columns = [str(c).strip().upper() for c in df.columns]

    def _clean_text(v):
        if v is None or pd.isna(v):
            return None
        s = str(v).strip()
        return s if s else None

    def _dtn_from_raw(raw):
        """(parsed_int_or_text, was_present) — mirrors /upload's own DTN
        parsing so a row that would error there doesn't look importable here."""
        if raw is None or pd.isna(raw):
            return None, False
        if isinstance(raw, (int, float, np.integer, np.floating)):
            try:
                return int(raw), True
            except (ValueError, TypeError, OverflowError):
                return None, True
        s = str(raw).strip()
        if not s:
            return None, False
        try:
            return int(float(s)), True
        except (ValueError, TypeError):
            return s, True  # present, but not a usable numeric DTN

    will_insert, will_skip = [], []
    step_warnings = []   # per-row: a workflow step that will be skipped on import
    seen_dtns_in_file = set()

    for index, row in df.iterrows():
        row_has_any_content = not all(pd.isna(v) or str(v).strip() == "" for v in row.values)
        if not row_has_any_content:
            continue  # truly empty row — nothing to report

        dtn_val, dtn_present = _dtn_from_raw(row.get("DTN"))
        preview_row = {
            "row_number":        index + 2,
            "dtn":               str(dtn_val) if dtn_val is not None else "-",
            "company":           _clean_text(row.get("NAME OF ESTABLISHMENT")) or "-",
            "category":          _clean_text(row.get("CATEGORY")) or "-",
            "transaction_type":  _clean_text(row.get("TRANSACTION TYPE")) or "-",
        }
        # Same parser /upload uses for this column — handles a pre-parsed
        # datetime, a raw Excel day-serial number, or free text alike.
        # A plain pd.Timestamp(raw) here would misread a numeric serial as
        # nanoseconds-since-epoch and show a bogus 1970 date.
        parsed_date = _parse_upload_date(row.get("DATE RECEIVED"))
        preview_row["date_received"] = parsed_date.strftime("%Y-%m-%d") if parsed_date else None

        if not dtn_present:
            will_skip.append({**preview_row, "reason": "No DTN in this row — a row needs a DTN to be imported."})
            continue

        if not isinstance(dtn_val, int):
            will_skip.append({**preview_row, "reason": f"DTN \"{dtn_val}\" isn't a valid number — won't import."})
            continue

        if dtn_val in seen_dtns_in_file:
            will_skip.append({**preview_row, "reason": "Duplicate DTN — appears more than once in this file."})
            continue

        existing = db.query(GMPRecord).filter(GMPRecord.GMP_DTN == dtn_val).first()
        if existing:
            will_skip.append({
                **preview_row,
                "reason": f"DTN already exists in the system (record #{existing.GMP_ID}) — will be skipped, not overwritten.",
            })
            continue

        seen_dtns_in_file.add(dtn_val)
        will_insert.append(preview_row)

        # Same assignee check the real upload runs — so "Check File" can show
        # exactly which workflow steps will be skipped, and why.
        for (step_label, user_col, id_col, *_rest) in GMP_LOG_STEPS_EXCEL:
            _uid, _uname, w = resolve_step_assignee(
                db, step_label, row.get(user_col.upper()), row.get(id_col.upper())
            )
            if w:
                step_warnings.append({
                    "row_number": index + 2,
                    "dtn": str(dtn_val),
                    "reason": w["reason"],
                })

    return {
        "total_rows":   len(will_insert) + len(will_skip),
        "insert_count": len(will_insert),
        "skip_count":   len(will_skip),
        "will_insert":  will_insert,
        "will_skip":    will_skip,
        "step_warnings": step_warnings,
    }


@router.post("/upload", summary="Upload filled GMP Excel template")
async def upload_gmp_excel(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    import pandas as pd
    import numpy as np
    from app.crud.gmp_upload import (
        GMP_COLUMN_MAPPING, GMP_LOG_STEPS_EXCEL, _parse_date, resolve_step_assignee
    )
    from app.models.gmp_record import GMPDelegation, GMPApplicationLogs

    if not file.filename.endswith((".xlsx", ".xls")):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only .xlsx or .xls files are accepted.",
        )

    contents = await file.read()
    try:
        df = pd.read_excel(io.BytesIO(contents), sheet_name="Template")
    except Exception:
        try:
            df = pd.read_excel(io.BytesIO(contents))
        except Exception as e:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Could not read the Excel file: {str(e)}",
            )

    if df.empty:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No data rows found in the uploaded file.",
        )

    # Normalise all column names to uppercase stripped strings
    df.columns = [str(c).strip().upper() for c in df.columns]

    username  = getattr(current_user, "username", "uploader")
    inserted  = 0
    skipped   = 0
    errors    = []
    warnings  = []   # non-fatal: a step was skipped (bad/missing assignee ID)

    for index, row in df.iterrows():
        # A row needs a DTN to be treated as real data. Checking "is every
        # one of the 65+ columns blank" instead is too loose — a single
        # stray leftover value anywhere in the sheet (e.g. a paste artifact
        # sitting in one of the internal workflow-log columns most users
        # never touch) makes a row look "non-blank" while it still has no
        # DTN, no company, nothing usable. That used to fall through and
        # create a full GMPRecord anyway — with every field NULL — and
        # because a NULL DTN skips the dedup check below entirely, every
        # re-upload of the same file added another one of these phantom
        # blank records with no way to stop it.
        dtn_raw = row.get("DTN")
        has_dtn = not (pd.isna(dtn_raw) or dtn_raw is None or str(dtn_raw).strip() == "")
        row_has_any_content = not all(pd.isna(v) or str(v).strip() == "" for v in row.values)

        if not has_dtn:
            if row_has_any_content:
                # Not a truly empty row — something's in it, just no DTN.
                # Surface this instead of silently creating a blank record.
                errors.append({
                    "row_number": index + 2,
                    "dtn": "-",
                    "reason": "No DTN in this row — skipped. A row needs a DTN to be imported.",
                })
            continue

        try:
            # ── Core GMPRecord fields ─────────────────────────────────────────
            from app.crud.gmp_upload import _parse_date as _parse_upload_date

            DATE_DB_COLUMNS = {
                "GMP_DATE_RECEIVED", "GMP_RELEASED_DATE", "GMP_END_DATE",
                "GMP_NOD_DATE_1", "GMP_NOD_DATE_2", "GMP_NOD_DATE_3",
                "GMP_NOD_DATE_4", "GMP_NOD_DATE_5",
                "GMP_DATE_PRINTED", "GMP_COMPLIANCE_DOCS_DATE_RECEIVED",
            }

            record_data = {}
            for excel_col, db_col in GMP_COLUMN_MAPPING.items():
                raw = row.get(excel_col.upper())

                if db_col in DATE_DB_COLUMNS:
                    parsed = _parse_upload_date(raw)
                    record_data[db_col] = parsed.date() if parsed else None
                    continue

                if pd.isna(raw) or raw is None:
                    record_data[db_col] = None
                elif isinstance(raw, (int, float, np.integer, np.floating)):
                    if db_col == "GMP_DTN":
                        record_data[db_col] = int(raw)
                    else:
                        record_data[db_col] = str(int(raw)) if float(raw) == int(raw) else str(raw)
                else:
                    record_data[db_col] = str(raw).strip() if str(raw).strip() else None

            # Validate / deduplicate DTN
            dtn_val = record_data.get("GMP_DTN")
            if dtn_val is not None:
                if db.query(GMPRecord).filter(GMPRecord.GMP_DTN == dtn_val).first():
                    errors.append({
                        "row_number": index + 2,
                        "dtn": str(dtn_val),
                        "reason": f"DTN {dtn_val} already exists — skipped.",
                    })
                    skipped += 1
                    continue
                # The DTN-dedup check above guarantees this is the first (and
                # only) record for this DTN, so it's always the primary
                # issuance — assign "-01" the same way add_gmp_issuance's
                # _next_reference_no does for later siblings. Without this,
                # GMP_REFERENCE_NO stays NULL forever, and adding an issuance
                # later would assign the SIBLING "-01" while this record (the
                # one actually holding the workflow) stays NULL — both count
                # as "primary" in _primary_only(), producing duplicate rows
                # per DTN in the Queue's Main view.
                record_data["GMP_REFERENCE_NO"] = f"{dtn_val}-01"

            record_data["GMP_USER_UPLOADER"]    = username
            record_data["GMP_DATE_EXCEL_UPLOAD"] = crud._now()
            # Blank TIMELINE column → fill from CATEGORY (PIC/S 60 / NON PIC/S
            # 153 working days). A value in the sheet is kept as-is.
            crud._apply_category_timeline(record_data)

            db_record = GMPRecord(**record_data)
            db.add(db_record)
            db.flush()  # get GMP_ID

            # ── Delegation + ApplicationLogs ──────────────────────────────────
            delegation_kwargs = {}
            DELEGATION_FIELD_MAP = {
                "Decking":      ("GMP_DECKER_1",  "GMP_DECKER_1_DECISION",  "GMP_DECKER_1_REMARKS",  "GMP_DATE_DECKER_1_END"),
                "Evaluator":    ("GMP_EVALUATOR",  "GMP_EVALUATOR_DECISION",  "GMP_EVALUATOR_REMARKS",  "GMP_DATE_EVALUATOR_END"),
                "Checker":      ("GMP_CHECKER",    "GMP_CHECKER_DECISION",    "GMP_CHECKER_REMARKS",    "GMP_DATE_CHECKER_END"),
                "QA Admin":     ("GMP_QA_ADMIN",   "GMP_QA_ADMIN_DECISION",   "GMP_QA_ADMIN_REMARKS",   "GMP_DATE_QA_ADMIN_END"),
                "LRD Chief Admin": ("GMP_LRD_CHIEF", "GMP_LRD_CHIEF_DECISION", "GMP_LRD_CHIEF_REMARKS", "GMP_DATE_LRD_CHIEF_END"),
                "OD Receiving": ("GMP_OD_RECEIVING", "GMP_OD_RECEIVING_DECISION", "GMP_OD_RECEIVING_REMARKS", "GMP_DATE_OD_RECEIVING_END"),
                "OD Releasing": ("GMP_OD_RELEASING", "GMP_OD_RELEASING_DECISION", "GMP_OD_RELEASING_REMARKS", "GMP_DATE_OD_RELEASING_END"),
            }
            # Keys here now match both GMP_LOG_STEPS_EXCEL's step_label values
            # (app/crud/gmp_upload.py) AND GMPDelegation's column names
            # (app/models/gmp_record.py) — "Quality Evaluator"/"QA Supervisor"/
            # the "Decker" 2nd-pass label no longer exist anywhere in this chain.

            logs_inserted = 0
            for (step_label, user_col, id_col, dec_col, rem_col, date_col, thread_col, del_idx) in GMP_LOG_STEPS_EXCEL:
                # A step is assigned by user_id only. The name column is a
                # label — resolve_step_assignee() decides: valid active ID →
                # use it (username taken from the user record); anything else
                # with data in it → skip the step and record a reason for the
                # "Check File" screen.
                user_val = row.get(user_col.upper())
                raw_id   = row.get(id_col.upper())
                user_id_val, user_name_val, step_warning = resolve_step_assignee(
                    db, step_label, user_val, raw_id
                )
                if step_warning:
                    warnings.append({
                        "row_number": index + 2,
                        "dtn": str(dtn_val) if dtn_val is not None else "-",
                        "reason": step_warning["reason"],
                    })
                    continue
                if user_id_val is None:
                    continue  # step not reached — nothing filled in

                accomplished = _parse_date(row.get(date_col.upper()))
                thread_raw   = row.get(thread_col.upper())
                thread_str   = str(thread_raw).strip() if not pd.isna(thread_raw) and thread_raw else "Open"

                has_date = accomplished is not None
                if thread_str.upper() == "CLOSE" or has_date:
                    thread_str     = "Close"
                    del_last_index = 0
                    log_status     = "COMPLETED"
                else:
                    thread_str     = "Open"
                    del_last_index = 1
                    log_status     = "IN PROGRESS"

                dec_raw = row.get(dec_col.upper())
                rem_raw = row.get(rem_col.upper())
                dec_str = str(dec_raw).strip() if not pd.isna(dec_raw) and dec_raw else ""
                rem_str = str(rem_raw).strip() if not pd.isna(rem_raw) and rem_raw else ""

                log = GMPApplicationLogs(
                    gmp_record_id       = db_record.GMP_ID,
                    application_step    = step_label,
                    user_name           = user_name_val,
                    user_id             = user_id_val,
                    application_status  = log_status,
                    application_decision= dec_str,
                    application_remarks = rem_str,
                    start_date          = accomplished,
                    accomplished_date   = accomplished,
                    del_index           = del_idx,
                    del_previous        = None,
                    del_last_index      = del_last_index,
                    del_thread          = thread_str,
                    is_received         = 0,
                    is_starred          = 0,
                )
                db.add(log)
                logs_inserted += 1

                # Store delegation fields
                if step_label in DELEGATION_FIELD_MAP:
                    name_f, dec_f, rem_f, date_f = DELEGATION_FIELD_MAP[step_label]
                    delegation_kwargs[name_f] = user_name_val
                    delegation_kwargs[dec_f]  = dec_str or None
                    delegation_kwargs[rem_f]  = rem_str or None
                    delegation_kwargs[date_f] = accomplished

                # Update GMP_CURRENT_STEP to the last active step
                if log_status == "IN PROGRESS":
                    db_record.GMP_CURRENT_STEP = step_label

            # Create delegation row if any delegation data exists
            if delegation_kwargs:
                delegation = GMPDelegation(
                    GMP_MAIN_ID=db_record.GMP_ID,
                    **delegation_kwargs,
                )
                db.add(delegation)

            db.commit()
            inserted += 1

        except Exception as e:
            db.rollback()
            import traceback
            traceback.print_exc()  # full raw error still goes to the server log
            errors.append({
                "row_number": index + 2,
                "dtn": str(row.get("DTN", "-")) if not pd.isna(row.get("DTN", "")) else "-",
                "reason": _friendly_row_error(e),
            })

    if inserted == 0 and not errors:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No data rows found in the uploaded file.",
        )

    return {
        "success":  True,
        "inserted": inserted,
        "skipped":  skipped,
        "errors":   errors[:20],
        "warnings": warnings[:50],
        "message":  f"Upload complete: {inserted} record(s) inserted."
                    + (f" {skipped} skipped." if skipped else "")
                    + (f" {len(warnings)} step(s) skipped — see warnings." if warnings else ""),
        "stats": {
            "total_processed": inserted + skipped + len(errors),
            "success":  inserted,
            "skipped":  skipped,
            "errors":   len(errors),
            "warnings": len(warnings),
        },
    }
