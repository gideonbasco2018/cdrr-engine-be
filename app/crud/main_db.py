# FILE: app/crud/main_db.py
"""
CRUD Operations for Main DB
Database operations for pharmaceutical reports
"""

from sqlalchemy.orm import Session, joinedload
from sqlalchemy import func, desc, or_, cast, String, nullslast, exists
from typing import Optional, List, Tuple, Dict
from datetime import datetime, timedelta, date

import re
from io import BytesIO
from xml.sax.saxutils import escape

from reportlab.graphics.barcode import code39
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.platypus import (
    KeepInFrame,
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from app.models.main_db import MainDB
from app.models.application_logs import ApplicationLogs
from app.models.application_delegation import ApplicationDelegation
from app.schemas.main_db import MainDBCreate, MainDBUpdate


# ✅ Subquery helpers — "decked" = has a Decking log
def _decked_subquery(db: Session):
    """Returns a subquery: DB_IDs that have a Decking application log"""
    return (
        db.query(ApplicationLogs.main_db_id)
        .filter(ApplicationLogs.application_step == "Decking")
        .subquery()
    )


def get_records_by_dtn(db: Session, dtn: int) -> List[MainDB]:
    """Check if there is an existing record(s) with the same DTN"""
    return db.query(MainDB).filter(MainDB.DB_DTN == dtn).all()


# -----------------------------
# Single Record
# -----------------------------
def get_main_db_record(db: Session, record_id: int) -> Optional[MainDB]:
    """Get a single record by ID with application delegation"""
    return (
        db.query(MainDB)
        .options(joinedload(MainDB.application_delegation))
        .filter(MainDB.DB_ID == record_id)
        .first()
    )


# -----------------------------
# List Records with Filters/Search/Pagination
# -----------------------------
def get_main_db_records(
    db: Session,
    skip: int = 0,
    limit: int = 100,
    search: Optional[str] = None,
    filters: Optional[Dict[str, any]] = None,
    sort_by: str = "DB_DATE_EXCEL_UPLOAD",
    sort_order: str = "desc",
) -> Tuple[List[MainDB], int]:
    """Fetch MainDB records with ApplicationDelegation (1-to-1) and flexible filtering"""
    print(f"🔍 CRUD: filters={filters}, sort_by={sort_by}, sort_order={sort_order}")

    query = db.query(MainDB)

    if filters is None:
        filters = {}

    status = filters.get("status")
    category = filters.get("category")
    prescription = filters.get("prescription")
    prescription_not = filters.get("prescription_not")
    dtn = filters.get("dtn")
    # ✅ BAGO — multiple DTNs support
    dtns = filters.get("dtns")  # List[int]
    manufacturer = filters.get("manufacturer")
    lto_company = filters.get("lto_company")
    brand_name = filters.get("brand_name")
    generic_name = filters.get("generic_name")
    app_status = filters.get("app_status")
    app_type = filters.get("app_type")
    processing_type = filters.get("processing_type")
    entry_type = filters.get("entry_type")
    dosage_form = filters.get("dosage_form")
    manufacturer_country = filters.get("manufacturer_country")
    trader = filters.get("trader")
    trader_country = filters.get("trader_country")
    importer = filters.get("importer")
    importer_country = filters.get("importer_country")
    distributor = filters.get("distributor")
    distributor_country = filters.get("distributor_country")
    repacker = filters.get("repacker")
    repacker_country = filters.get("repacker_country")
    type_doc_released = filters.get("type_doc_released")
    date_released_from = filters.get("date_released_from")
    date_released_to = filters.get("date_released_to")
    date_received_cent_from = filters.get("date_received_cent_from")
    date_received_cent_to = filters.get("date_received_cent_to")
    user_uploader = filters.get("user_uploader")
    date_excel_upload_from = filters.get("date_excel_upload_from")
    date_excel_upload_to = filters.get("date_excel_upload_to")
    null_date_released = filters.get("null_date_released")
    null_date_received_cent = filters.get("null_date_received_cent")

    if status == "decked":
        closed_decking_ids = (
            db.query(ApplicationLogs.main_db_id)
            .filter(
                ApplicationLogs.application_step == "Decking",
                ApplicationLogs.del_thread == "Close",
            )
            .subquery()
        )
        query = query.filter(
            or_(
                MainDB.DB_APP_STATUS == "Completed",
                MainDB.DB_ID.in_(closed_decking_ids),
            )
        )
        print("✅ Applied decked filter (Decking log OR Completed status)")

    elif status == "not_decked":
        closed_decking_ids = (
            db.query(ApplicationLogs.main_db_id)
            .filter(
                ApplicationLogs.application_step == "Decking",
                ApplicationLogs.del_thread == "Close",
            )
            .subquery()
        )
        query = query.filter(
            MainDB.DB_APP_STATUS != "Completed", MainDB.DB_ID.notin_(closed_decking_ids)
        )
        print("✅ Applied not_decked filter (no Decking log AND not Completed)")

    if category:
        query = query.filter(MainDB.DB_EST_CAT == category)
        print(f"✅ Applied category filter: {category}")

    if prescription:
        if prescription == "__EMPTY__":
            query = query.filter(
                or_(
                    MainDB.DB_PROD_CLASS_PRESCRIP.is_(None),
                    MainDB.DB_PROD_CLASS_PRESCRIP == "",
                )
            )
        else:
            query = query.filter(MainDB.DB_PROD_CLASS_PRESCRIP == prescription)
        print(f"✅ Applied prescription filter: {prescription}")

    if prescription_not:
        query = query.filter(MainDB.DB_PROD_CLASS_PRESCRIP != prescription_not)
        print(f"✅ Applied prescription_not filter (exclude): {prescription_not}")

    # ✅ BAGO — multiple DTNs (takes priority over single dtn)
    if dtns and len(dtns) > 0:
        query = query.filter(MainDB.DB_DTN.in_(dtns))
        print(f"✅ Applied multiple DTNs filter: {dtns}")
    elif dtn:
        query = query.filter(MainDB.DB_DTN == dtn)
        print(f"✅ Applied DTN filter: {dtn}")

    if manufacturer:
        query = query.filter(MainDB.DB_PROD_MANU.like(f"%{manufacturer}%"))
        print(f"✅ Applied manufacturer filter: {manufacturer}")

    if lto_company:
        query = query.filter(MainDB.DB_EST_LTO_COMP.like(f"%{lto_company}%"))
        print(f"✅ Applied LTO company filter: {lto_company}")

    if brand_name:
        query = query.filter(MainDB.DB_PROD_BR_NAME.like(f"%{brand_name}%"))
        print(f"✅ Applied brand name filter: {brand_name}")

    if generic_name:
        query = query.filter(MainDB.DB_PROD_GEN_NAME.like(f"%{generic_name}%"))
        print(f"✅ Applied generic name filter: {generic_name}")

    if app_status:
        if app_status == "__EMPTY__":
            query = query.filter(
                or_(MainDB.DB_APP_STATUS.is_(None), MainDB.DB_APP_STATUS == "")
            )
        else:
            query = query.filter(MainDB.DB_APP_STATUS == app_status)
        print(f"✅ Applied application status filter: {app_status}")

    if app_type is not None:
        if app_type == "__EMPTY__":
            query = query.filter(
                or_(MainDB.DB_APP_TYPE.is_(None), MainDB.DB_APP_TYPE == "")
            )
        else:
            query = query.filter(MainDB.DB_APP_TYPE == app_type)
        print(f"✅ Applied app_type filter: {app_type}")

    if processing_type is not None:
        if processing_type == "__EMPTY__":
            query = query.filter(
                or_(
                    MainDB.DB_PROCESSING_TYPE.is_(None), MainDB.DB_PROCESSING_TYPE == ""
                )
            )
        else:
            query = query.filter(MainDB.DB_PROCESSING_TYPE == processing_type)
        print(f"✅ Applied processing_type filter: {processing_type}")

    if entry_type:
        # Comma-separated, e.g. "ORIGINAL,APPEAL,__EMPTY__"
        tokens = [t.strip() for t in entry_type.split(",") if t.strip()]
        named = [t for t in tokens if t != "__EMPTY__"]
        conds = []
        if named:
            conds.append(MainDB.DB_ENTRY_TYPE.in_(named))
        if "__EMPTY__" in tokens:
            conds.append(MainDB.DB_ENTRY_TYPE.is_(None))
            conds.append(MainDB.DB_ENTRY_TYPE == "")
        if conds:
            query = query.filter(or_(*conds))
        print(f"✅ Applied entry_type filter: {tokens}")

    if dosage_form:
        query = query.filter(MainDB.DB_PROD_DOS_FORM.like(f"%{dosage_form}%"))
        print(f"✅ Applied dosage_form filter: {dosage_form}")

    if manufacturer_country:
        query = query.filter(MainDB.DB_PROD_MANU_COUNTRY == manufacturer_country)
        print(f"✅ Applied manufacturer_country filter: {manufacturer_country}")

    if trader:
        query = query.filter(MainDB.DB_PROD_TRADER.like(f"%{trader}%"))
        print(f"✅ Applied trader filter: {trader}")

    if trader_country:
        query = query.filter(MainDB.DB_PROD_TRADER_COUNTRY == trader_country)
        print(f"✅ Applied trader_country filter: {trader_country}")

    if importer:
        query = query.filter(MainDB.DB_PROD_IMPORTER.like(f"%{importer}%"))
        print(f"✅ Applied importer filter: {importer}")

    if importer_country:
        query = query.filter(MainDB.DB_PROD_IMPORTER_COUNTRY == importer_country)
        print(f"✅ Applied importer_country filter: {importer_country}")

    if distributor:
        query = query.filter(MainDB.DB_PROD_DISTRI.like(f"%{distributor}%"))
        print(f"✅ Applied distributor filter: {distributor}")

    if distributor_country:
        query = query.filter(MainDB.DB_PROD_DISTRI_COUNTRY == distributor_country)
        print(f"✅ Applied distributor_country filter: {distributor_country}")

    if repacker:
        query = query.filter(MainDB.DB_PROD_REPACKER.like(f"%{repacker}%"))
        print(f"✅ Applied repacker filter: {repacker}")

    if repacker_country:
        query = query.filter(MainDB.DB_PROD_REPACKER_COUNTRY == repacker_country)
        print(f"✅ Applied repacker_country filter: {repacker_country}")

    if type_doc_released:
        CERTIFICATE_ALIASES = {"certificate", "cert"}

        if type_doc_released == "__EMPTY__":
            query = query.filter(
                or_(
                    MainDB.DB_TYPE_DOC_RELEASED.is_(None),
                    MainDB.DB_TYPE_DOC_RELEASED == "",
                )
            )
            print(f"✅ Applied type_doc_released filter (Blank/No Data)")
        elif type_doc_released.lower() in CERTIFICATE_ALIASES:
            query = query.filter(
                or_(
                    func.lower(MainDB.DB_TYPE_DOC_RELEASED) == "certificate",
                    func.lower(MainDB.DB_TYPE_DOC_RELEASED) == "cert",
                )
            )
            print(
                f"✅ Applied type_doc_released filter (Certificate+Cert alias): {type_doc_released}"
            )
        else:
            query = query.filter(
                MainDB.DB_TYPE_DOC_RELEASED.ilike(f"%{type_doc_released}%")
            )
            print(f"✅ Applied type_doc_released filter: {type_doc_released}")

    if null_date_released:
        query = query.filter(
            or_(MainDB.DB_DATE_RELEASED.is_(None), MainDB.DB_DATE_RELEASED == "")
        )
        print(f"✅ Applied null_date_released filter")
    elif date_released_from or date_released_to:
        if date_released_from:
            query = query.filter(MainDB.DB_DATE_RELEASED >= date_released_from)
            print(f"✅ Applied date_released_from filter: {date_released_from}")
        if date_released_to:
            query = query.filter(
                MainDB.DB_DATE_RELEASED <= date_released_to + " 23:59:59"
            )
            print(f"✅ Applied date_released_to filter: {date_released_to}")

    if null_date_received_cent:
        query = query.filter(
            or_(
                MainDB.DB_DATE_RECEIVED_CENT.is_(None),
                MainDB.DB_DATE_RECEIVED_CENT == "",
            )
        )
        print(f"✅ Applied null_date_received_cent filter")
    elif date_received_cent_from or date_received_cent_to:
        if date_received_cent_from:
            query = query.filter(
                MainDB.DB_DATE_RECEIVED_CENT >= date_received_cent_from
            )
            print(
                f"✅ Applied date_received_cent_from filter: {date_received_cent_from}"
            )
        if date_received_cent_to:
            query = query.filter(
                MainDB.DB_DATE_RECEIVED_CENT <= date_received_cent_to + " 23:59:59"
            )
            print(f"✅ Applied date_received_cent_to filter: {date_received_cent_to}")

    if user_uploader:
        query = query.filter(MainDB.DB_USER_UPLOADER.like(f"%{user_uploader}%"))
        print(f"✅ Applied user_uploader filter: {user_uploader}")

    if date_excel_upload_from:
        try:
            from_dt = datetime.strptime(date_excel_upload_from, "%Y-%m-%d")
            query = query.filter(MainDB.DB_DATE_EXCEL_UPLOAD >= from_dt)
            print(f"✅ Applied date_excel_upload_from filter: {from_dt}")
        except ValueError:
            print(f"⚠️ Invalid date_excel_upload_from format: {date_excel_upload_from}")

    if date_excel_upload_to:
        try:
            to_dt = datetime.strptime(date_excel_upload_to, "%Y-%m-%d").replace(
                hour=23, minute=59, second=59
            )
            query = query.filter(MainDB.DB_DATE_EXCEL_UPLOAD <= to_dt)
            print(f"✅ Applied date_excel_upload_to filter: {to_dt}")
        except ValueError:
            print(f"⚠️ Invalid date_excel_upload_to format: {date_excel_upload_to}")

    # ✅ BAGO — skip global search when multi-DTN mode is active
    if search and not (dtns and len(dtns) > 0):
        search_pattern = f"%{search}%"
        search_conditions = [
            MainDB.DB_EST_LTO_COMP.like(search_pattern),
            MainDB.DB_PROD_BR_NAME.like(search_pattern),
            MainDB.DB_PROD_GEN_NAME.like(search_pattern),
            MainDB.DB_REG_NO.like(search_pattern),
            MainDB.DB_EST_CAT.like(search_pattern),
            MainDB.DB_PROD_MANU.like(search_pattern),
            MainDB.DB_PROD_CLASS_PRESCRIP.like(search_pattern),
            MainDB.DB_PROCESSING_TYPE.like(search_pattern),
        ]
        if search.isdigit():
            search_conditions.append(MainDB.DB_DTN == int(search))
        else:
            search_conditions.append(cast(MainDB.DB_DTN, String).like(search_pattern))
        query = query.filter(or_(*search_conditions))
        print(f"✅ Applied global search: {search}")

    total = query.count()
    print(f"📊 Total records found: {total}")

    delegation_sort_fields = [
        "DB_DATE_DECKED_END",
        "DB_DATE_EVAL_END",
        "DB_DATE_CHECKER_END",
        "DB_DATE_SUPERVISOR_END",
        "DB_DATE_QA_END",
        "DB_DATE_DIRECTOR_END",
        "DB_DATE_RELEASING_OFFICER_END",
    ]

    if sort_by in delegation_sort_fields:
        query = query.outerjoin(
            ApplicationDelegation, MainDB.DB_ID == ApplicationDelegation.DB_MAIN_ID
        )
        sort_column = getattr(ApplicationDelegation, sort_by)
        if sort_order.lower() == "desc":
            query = query.order_by(nullslast(desc(sort_column)))
        else:
            query = query.order_by(nullslast(sort_column))
    elif hasattr(MainDB, sort_by):
        sort_column = getattr(MainDB, sort_by)
        if sort_order.lower() == "desc":
            query = query.order_by(desc(sort_column))
        else:
            query = query.order_by(sort_column)
    else:
        print(f"⚠️ Unknown sort field: {sort_by}, using default")
        query = query.order_by(desc(MainDB.DB_DATE_EXCEL_UPLOAD))

    # ✅ joinedload — single JOIN query, no N+1
    query = query.options(joinedload(MainDB.application_delegation))

    if limit >= 10000:
        records = list(query.offset(skip).limit(limit).yield_per(500))
    else:
        records = query.offset(skip).limit(limit).all()

    print(f"✅ Returning {len(records)} records (skip={skip}, limit={limit})")

    return records, total


# -----------------------------
# Application Logs per MainDB Record
# -----------------------------
def get_application_logs(
    db: Session, main_id: int, skip: int = 0, limit: int = 50
) -> Tuple[List[ApplicationLogs], int]:
    """Fetch paginated logs for a specific MainDB record"""
    query = db.query(ApplicationLogs).filter(ApplicationLogs.main_db_id == main_id)
    total = query.count()
    logs = (
        query.order_by(ApplicationLogs.del_index.asc()).offset(skip).limit(limit).all()
    )
    return logs, total


# -----------------------------
# Create / Update
# -----------------------------
def create_main_db_record(
    db: Session, record: MainDBCreate, check_duplicate_dtn: bool = True
) -> MainDB:
    """Create a new record with proper type handling"""
    data = record.model_dump(exclude_unset=True)

    if check_duplicate_dtn and data.get("DB_DTN"):
        existing = get_records_by_dtn(db, data["DB_DTN"])
        if existing:
            raise ValueError(
                f"DTN {data['DB_DTN']} already exists (DB_ID={[r.DB_ID for r in existing]})"
            )

    if "DB_DATE_EXCEL_UPLOAD" not in data or data["DB_DATE_EXCEL_UPLOAD"] is None:
        data["DB_DATE_EXCEL_UPLOAD"] = datetime.now()
    elif isinstance(data.get("DB_DATE_EXCEL_UPLOAD"), str):
        try:
            data["DB_DATE_EXCEL_UPLOAD"] = datetime.strptime(
                data["DB_DATE_EXCEL_UPLOAD"], "%Y-%m-%d %H:%M:%S"
            )
        except ValueError:
            data["DB_DATE_EXCEL_UPLOAD"] = datetime.now()

    if data.get("DB_TRASH_DATE_ENCODED") and isinstance(
        data["DB_TRASH_DATE_ENCODED"], str
    ):
        try:
            data["DB_TRASH_DATE_ENCODED"] = datetime.strptime(
                data["DB_TRASH_DATE_ENCODED"], "%Y-%m-%d %H:%M:%S"
            )
        except ValueError:
            data["DB_TRASH_DATE_ENCODED"] = None

    db_record = MainDB(**data)
    db.add(db_record)
    db.commit()
    db.refresh(db_record)
    return db_record


def update_main_db_record(
    db: Session, record_id: int, record_update: MainDBUpdate
) -> Optional[MainDB]:
    """Update an existing record"""
    db_record = get_main_db_record(db, record_id)
    if not db_record:
        return None

    update_data = record_update.model_dump(exclude_unset=True)

    if update_data.get("DB_DATE_EXCEL_UPLOAD") and isinstance(
        update_data["DB_DATE_EXCEL_UPLOAD"], str
    ):
        try:
            update_data["DB_DATE_EXCEL_UPLOAD"] = datetime.strptime(
                update_data["DB_DATE_EXCEL_UPLOAD"], "%Y-%m-%d %H:%M:%S"
            )
        except ValueError:
            pass

    if update_data.get("DB_TRASH_DATE_ENCODED") and isinstance(
        update_data["DB_TRASH_DATE_ENCODED"], str
    ):
        try:
            update_data["DB_TRASH_DATE_ENCODED"] = datetime.strptime(
                update_data["DB_TRASH_DATE_ENCODED"], "%Y-%m-%d %H:%M:%S"
            )
        except ValueError:
            pass

    if update_data.get("DB_DECISION_SIGNED_DATE") and isinstance(
        update_data["DB_DECISION_SIGNED_DATE"], str
    ):
        try:
            update_data["DB_DECISION_SIGNED_DATE"] = datetime.strptime(
                update_data["DB_DECISION_SIGNED_DATE"], "%Y-%m-%d"
            ).date()
        except ValueError:
            pass

    for field, value in update_data.items():
        setattr(db_record, field, value)

    db.commit()
    db.refresh(db_record)
    return db_record


# -----------------------------
# Delete (Soft / Hard)
# -----------------------------
def delete_main_db_record(db: Session, record_id: int) -> bool:
    """Soft delete a record"""
    db_record = get_main_db_record(db, record_id)
    if not db_record:
        return False
    db_record.DB_TRASH = "deleted"
    db_record.DB_TRASH_DATE_ENCODED = datetime.now()
    db.commit()
    return True


def hard_delete_main_db_record(db: Session, record_id: int) -> bool:
    """Permanently delete a record"""
    db_record = get_main_db_record(db, record_id)
    if not db_record:
        return False
    db.delete(db_record)
    db.commit()
    return True


# -----------------------------
# Bulk Operations
# -----------------------------
def bulk_create_main_db_records(
    db: Session, records: List[MainDBCreate]
) -> List[MainDB]:
    """Bulk create MainDB records"""
    db_records = []
    for record in records:
        data = record.model_dump(exclude_unset=True)
        if "DB_DATE_EXCEL_UPLOAD" not in data:
            data["DB_DATE_EXCEL_UPLOAD"] = datetime.now()
        db_records.append(MainDB(**data))
    db.add_all(db_records)
    db.commit()
    for record in db_records:
        db.refresh(record)
    return db_records


def bulk_delete_main_db_records(db: Session, record_ids: List[int]) -> int:
    """Soft delete multiple records"""
    if not record_ids:
        return 0
    try:
        deleted_count = (
            db.query(MainDB)
            .filter(MainDB.DB_ID.in_(record_ids))
            .update(
                {"DB_TRASH": "deleted", "DB_TRASH_DATE_ENCODED": datetime.now()},
                synchronize_session=False,
            )
        )
        db.commit()
        return deleted_count
    except Exception as e:
        db.rollback()
        print(f"Error bulk deleting records: {e}")
        return 0


# -----------------------------
# Summary / Statistics
# -----------------------------
def get_main_db_summary(db: Session) -> dict:
    """Summary statistics — decked/not decked based on application_logs"""
    total_records = db.query(MainDB).count()

    decked_ids = (
        db.query(ApplicationLogs.main_db_id)
        .filter(ApplicationLogs.application_step == "Decking")
        .subquery()
    )

    decked_count = (
        db.query(MainDB)
        .filter(or_(MainDB.DB_ID.in_(decked_ids), MainDB.DB_APP_STATUS == "Completed"))
        .count()
    )

    not_decked_count = (
        db.query(MainDB)
        .filter(
            MainDB.DB_ID.notin_(decked_ids),
            or_(
                MainDB.DB_APP_STATUS.is_(None),
                MainDB.DB_APP_STATUS == "",
                MainDB.DB_APP_STATUS != "Completed",
            ),
        )
        .count()
    )

    otc_count = db.query(MainDB).filter(MainDB.DB_PROD_CLASS_PRESCRIP == "OTC").count()

    status_counts = (
        db.query(MainDB.DB_APP_STATUS, func.count(MainDB.DB_ID))
        .group_by(MainDB.DB_APP_STATUS)
        .all()
    )

    category_counts = (
        db.query(MainDB.DB_EST_CAT, func.count(MainDB.DB_ID))
        .group_by(MainDB.DB_EST_CAT)
        .all()
    )

    seven_days_ago = datetime.now() - timedelta(days=7)
    recent_uploads = (
        db.query(MainDB).filter(MainDB.DB_DATE_EXCEL_UPLOAD >= seven_days_ago).count()
    )

    result = {
        "total_records": total_records,
        "decked_count": decked_count,
        "not_decked_count": not_decked_count,
        "otc_count": otc_count,
        "by_status": {status or "Unknown": count for status, count in status_counts},
        "by_category": {
            category or "Unknown": count for category, count in category_counts
        },
        "recent_uploads": recent_uploads,
    }

    print(
        f"📊 Summary: Total={total_records}, Decked={decked_count}, Not Decked={not_decked_count}, OTC={otc_count}"
    )
    return result


def get_upload_statistics(db: Session) -> dict:
    """Detailed upload statistics"""
    try:
        total = db.query(MainDB).count()
        status_counts = (
            db.query(MainDB.DB_APP_STATUS, func.count(MainDB.DB_ID))
            .group_by(MainDB.DB_APP_STATUS)
            .all()
        )

        category_counts = (
            db.query(MainDB.DB_EST_CAT, func.count(MainDB.DB_ID))
            .group_by(MainDB.DB_EST_CAT)
            .order_by(desc(func.count(MainDB.DB_ID)))
            .limit(10)
            .all()
        )

        seven_days_ago = datetime.now() - timedelta(days=7)
        recent_uploads_query = (
            db.query(
                func.date(MainDB.DB_DATE_EXCEL_UPLOAD).label("date"),
                func.count(MainDB.DB_ID).label("count"),
            )
            .filter(MainDB.DB_DATE_EXCEL_UPLOAD >= seven_days_ago)
            .group_by(func.date(MainDB.DB_DATE_EXCEL_UPLOAD))
            .order_by(desc(func.date(MainDB.DB_DATE_EXCEL_UPLOAD)))
            .all()
        )

        recent_uploads = [
            {"date": str(row[0]) if row[0] else None, "count": row[1]}
            for row in recent_uploads_query
        ]

        return {
            "total": total,
            "by_status": {
                status or "Unknown": count for status, count in status_counts
            },
            "by_category": {
                category or "Unknown": count for category, count in category_counts
            },
            "recent_uploads": recent_uploads,
        }
    except Exception as e:
        print(f"Error getting upload statistics: {e}")
        return {"total": 0, "by_status": {}, "by_category": {}, "recent_uploads": []}


# -----------------------------
# Utilities
# -----------------------------
def get_unique_values(db: Session, field: str) -> List[str]:
    """Get distinct values for a field"""
    if not hasattr(MainDB, field):
        return []
    column = getattr(MainDB, field)
    results = db.query(column).distinct().filter(column.isnot(None)).all()
    return [r[0] for r in results if r[0]]


def get_upload_history(db: Session, limit: int = 50) -> List[dict]:
    """Get upload history grouped by user and date"""
    try:
        results = (
            db.query(
                MainDB.DB_USER_UPLOADER,
                func.date(MainDB.DB_DATE_EXCEL_UPLOAD).label("upload_date"),
                func.count(MainDB.DB_ID).label("record_count"),
            )
            .filter(MainDB.DB_DATE_EXCEL_UPLOAD.isnot(None))
            .group_by(MainDB.DB_USER_UPLOADER, func.date(MainDB.DB_DATE_EXCEL_UPLOAD))
            .order_by(desc(func.date(MainDB.DB_DATE_EXCEL_UPLOAD)))
            .limit(limit)
            .all()
        )

        return [
            {
                "uploader": row[0] or "Unknown",
                "upload_date": str(row[1]) if row[1] else None,
                "record_count": row[2],
            }
            for row in results
        ]
    except Exception as e:
        print(f"Error fetching upload history: {e}")
        return []


def get_upload_history_paginated(
    db: Session,
    username: str,
    limit: int = 10,
    offset: int = 0,
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
) -> Tuple[List[dict], int, int]:
    """
    Get upload history grouped by batch (upload_date + uploader),
    filtered by user and optional date range, with pagination.
    """
    from datetime import date as date_type

    base_query = (
        db.query(
            MainDB.DB_DATE_EXCEL_UPLOAD,
            MainDB.DB_USER_UPLOADER,
            func.count(MainDB.DB_ID).label("record_count"),
        )
        .filter(MainDB.DB_USER_UPLOADER == username)
        .filter(MainDB.DB_DATE_EXCEL_UPLOAD.isnot(None))
    )

    if date_from:
        base_query = base_query.filter(
            func.date(MainDB.DB_DATE_EXCEL_UPLOAD) >= date_from
        )
    if date_to:
        base_query = base_query.filter(
            func.date(MainDB.DB_DATE_EXCEL_UPLOAD) <= date_to
        )

    base_query = base_query.group_by(
        MainDB.DB_DATE_EXCEL_UPLOAD,
        MainDB.DB_USER_UPLOADER,
    )

    total = base_query.count()

    subq = base_query.subquery()
    total_records = db.query(func.sum(subq.c.record_count)).scalar() or 0

    rows = (
        base_query.order_by(desc(MainDB.DB_DATE_EXCEL_UPLOAD))
        .offset(offset)
        .limit(limit)
        .all()
    )

    data = [
        {
            "upload_date": r.DB_DATE_EXCEL_UPLOAD,
            "uploader": r.DB_USER_UPLOADER,
            "record_count": r.record_count,
        }
        for r in rows
    ]

    return data, total, total_records


# -----------------------------
# CPR PDF
# -----------------------------
CPR_INTRO = (
    "Pursuant to the provisions of Republic Act (R.A.) No. 3720 as amended, known as "
    "the Foods, Drugs, Devices and Cosmetics Act, and consistent with R.A. No. 6675, "
    "known as the Generics Act of 1988, and R.A. No. 9711, otherwise known as the Food "
    "and Drug Administration Act of 2009, the product described hereunder has been found "
    "to conform with the requirements and standards for marketing authorization of "
    "pharmaceutical products per existing regulations in force as of date hereof."
)

CPR_CONDITIONS = [
    "This is subject to batch notification.",
    "This is subject to lot release certification.",
    "This is subject to compliance with the requirements under FDA Circular No. 2013-004 for Monitored Release (MR) drug products.",
    "Subject to post-marketing surveillance of the marketing authorization holder’s strict compliance to the Generic Labeling Requirements following the applicable provisions of A.O No. 2016-0008 for drug products for human use and A.O. No. 105 s. 1991 for veterinary drug products.",
    "Submit a satisfactory Bioequivalence Study Report or Biowaiver (whichever is applicable) within the validity of this CPR in accordance with FDA Circular No. 2016-019.",
    "Dangerous Drug - To be prescribed by a PDEA S-2 licensed practitioner in a DOH (yellow) prescription form. It is a habit-forming drug.",
    "Dangerous Drug - To be prescribed by a PDEA S-2 licensed practitioner in a personalized ordinary prescription form. It is a habit-forming drug.",
    "Patient Information Leaflet - Appropriate information for the consumers shall be written in Filipino and/or local dialects, as appropriate.",
    "Submit a Certificate of Good Manufacturing Practice (GMP) Compliance of Foreign Drug Manufacturer(s) within the validity of this CPR in accordance with A. O. No. 2013-0022 and FDA Circular 2014-016.",
    "Review of the submitted Bioequivalence Study Report or Biowaiver, whichever is applicable, shall be completed by the FDA within the validity of this CPR; correspondingly, this CPR shall be revoked if product interchangeability has not been established.",
    "Subject to satisfactory compliance to the post-approval commitments detailed in the letter accompanying this CPR.",
]


CPR_PARTIES = [
    ("Manufacturer", "DB_PROD_MANU"),
    ("Trader", "DB_PROD_TRADER"),
    ("Repacker", "DB_PROD_REPACKER"),
    ("Importer", "DB_PROD_IMPORTER"),
    ("Distributor", "DB_PROD_DISTRI"),
]


def _cpr_key(text: str) -> str:
    """Compare values ignoring case, spacing and punctuation"""
    return re.sub(r"[\W_]+", "", text.casefold())


def _cpr_party_rows(col) -> list:
    """One block per company; roles with same name, address and country are merged"""
    groups = {}
    for role, prefix in CPR_PARTIES:
        name = col(prefix)
        if not name:
            continue
        address = col(f"{prefix}_ADD")
        country = col(f"{prefix}_COUNTRY")
        key = tuple(map(_cpr_key, (name, address, country)))
        group = groups.setdefault(
            key,
            {"roles": [], "name": name, "address": address, "country": country},
        )
        group["roles"].append(role)

    rows = []
    for group in groups.values():
        address = group["address"]
        country = group["country"]
        # Append the country to the address unless it is already written there
        if country and _cpr_key(country) not in _cpr_key(address):
            address = f"{address}, {country}" if address else country
        value = f"{group['name']}\n{address}"
        rows.append(("/".join(group["roles"]), value))
    return rows


# CLIDP = Certificate of Listing of Identical Drug Product (wording from its template)
CLIDP_CONDITIONS = list(CPR_CONDITIONS)
CLIDP_CONDITIONS[2] = (
    "This is subject to compliance with the requirements under FDA Circular No. 2013-004 for drug products under Monitored Release (MR) registration."
)
CLIDP_CONDITIONS[5] = (
    "Dangerous Drug - To be prescribed by PDEA S-2 licensed practitioner in a DOH (yellow) prescription form. It is a habit-forming drug."
)
CLIDP_CONDITIONS[6] = (
    "Dangerous Drug - To be prescribed by PDEA S-2 licensed practitioner in a personalized ordinary prescription. It is a habit-forming drug."
)
CLIDP_CONDITIONS[7] = (
    "Patient Information Leaflet - Appropriate information for the consumers shall be written in Filipino and/or local dialect(s), as appropriate."
)
CLIDP_CONDITIONS[8] = (
    "Submit a Certificate of Good Manufacturing Practice (GMP) Compliance of Foreign Drug Manufacturer(s) within the validity of this CPR in accordance with A. O. 2013-0022 and FDA Circular 2014-016."
)


def _cpr_clean(value) -> str:
    text = "" if value is None else str(value).strip()
    # Times-Roman has no "ring above" (prints a black box), use the degree sign
    text = text.replace("\u02da", "\u00b0")
    return "" if text.upper() == "N/A" else text


def _cpr_ticked(value: str) -> set:
    """Letters typed in CPR Condition: "ek", "E, K" and "KE" all tick E and K"""
    letters = re.sub(r"[\s,;/&.]+", "", value).upper()
    letters = letters.removeprefix("SC")  # stored as SC + letters, e.g. SCADIK
    # Ordinary text is not a list of letters, so it ticks nothing
    return set(letters) if re.fullmatch(r"[A-K]*", letters) else set()


def _cpr_date(value) -> str:
    text = _cpr_clean(value)
    try:
        return date.fromisoformat(text[:10]).strftime("%d %B %Y")
    except ValueError:
        return text


def _cpr_peso(value) -> str:
    text = _cpr_clean(value)
    try:
        return f"Php {float(text.replace(',', '')):,.0f}"
    except ValueError:
        return text


def _is_clidp(reg_no: str) -> bool:
    """DRP-1234 is the mother CPR; DRP-1234-01, -02... are CLIDP"""
    return bool(
        re.fullmatch(r"[A-Z]+-[A-Z]*\d+-\d{1,3}", reg_no.replace(" ", "").upper())
    )


def cpr_signer(user) -> tuple:
    """(NAME, position) of a user for the signature box"""
    if not user:
        return ("", "")
    middle = _cpr_clean(getattr(user, "middle_name", None))
    parts = [
        _cpr_clean(user.first_name),
        f"{middle[0]}." if middle else "",
        _cpr_clean(user.surname),
    ]
    name = " ".join(filter(None, parts)) or user.username
    return (name.upper(), _cpr_clean(getattr(user, "position", None)))


def build_cpr_pdf(record: MainDB, overrides: Dict) -> bytes:
    # Unsaved edits from the form (DB column -> value) win over the saved record
    edits = overrides.get("fields") or {}

    def col(name):
        value = edits[name] if name in edits else getattr(record, name, None)
        return _cpr_clean(value)

    reg_no = _cpr_clean(overrides.get("reg_no")) or col("DB_REG_NO")
    is_clidp = _is_clidp(reg_no)
    certificate = "Certificate of Listing" if is_clidp else "marketing authorization"
    valid_until = _cpr_date(overrides.get("valid_until") or col("DB_SECPA_EXP_DATE"))
    date_issued = _cpr_date(overrides.get("date_issued") or col("DB_SECPA_ISSUED_ON"))
    dtn = col("DB_DTN")
    evaluator = overrides.get("evaluator") or ("", "")
    supervisor = overrides.get("supervisor_signer") or ("", "")

    body = ParagraphStyle(
        "body",
        fontName="Times-Roman",
        fontSize=10.5,
        leading=13,
        alignment=4,
        firstLineIndent=40,
    )
    plain = ParagraphStyle("plain", parent=body, alignment=0, firstLineIndent=0)
    bold = ParagraphStyle("bold", parent=plain, fontName="Times-Bold")
    center = ParagraphStyle("center", parent=bold, alignment=1)
    small = ParagraphStyle("small", parent=center, fontSize=7, leading=9)
    # Director's title lines: regular weight, same size on both lines
    title_line = ParagraphStyle(
        "title_line",
        parent=center,
        fontName="Times-Roman",
        fontSize=9,
        leading=11,
    )

    signer = ParagraphStyle("signer", parent=small, fontName="Times-Roman", leading=8)

    def signer_cell(person):
        # Bold name with the position directly under it
        name, position = map(escape, person)
        return Paragraph(f"<b>{name}</b><br/>{position}", signer)

    note = ParagraphStyle("note", parent=plain, alignment=4)

    def p(text, style=plain):
        return Paragraph(escape(text).replace("\n", "<br/>"), style)

    flat = TableStyle(
        [
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("TOPPADDING", (0, 0), (-1, -1), 0),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
        ]
    )

    def label_cell(label):
        # Long merged labels wrap after a "/" instead of in the middle of a word
        lines = [""]
        for part in label.split("/"):
            joined = f"{lines[-1]}/{part}" if lines[-1] else part
            if lines[-1] and stringWidth(joined, bold.fontName, bold.fontSize) > 126:
                lines[-1] += "/"
                lines.append(part)
            else:
                lines[-1] = joined
        return Paragraph("<br/>".join(map(escape, lines)), bold)

    def fields(rows):
        return Table(
            [
                [label_cell(label), p(":" if label else "", bold), p(value)]
                for label, value in rows
            ],
            colWidths=[140, 18, 311],
            style=flat,
        )

    first_page_body = [
        fields(
            [
                ("Registration Number", reg_no),
                ("", "\u00a0"),
                ("Generic Name", col("DB_PROD_GEN_NAME")),
                ("Brand Name", col("DB_PROD_BR_NAME")),
                (
                    "Dosage Strength & Form",
                    f"{col('DB_PROD_DOS_STR')} {col('DB_PROD_DOS_FORM')}".strip(),
                ),
                ("Pharmacologic Category", col("DB_PROD_PHARMA_CAT")),
                ("Classification", col("DB_PROD_CLASS_PRESCRIP")),
                # Shelf Life is stored in this column (see COLUMN_MAPPING)
                ("Approved Shelf-life", col("DB_PROD_DISTRI_SHELF_LIFE")),
                ("Storage Condition", col("DB_STORAGE_COND")),
                ("Packaging", col("DB_PACKAGING")),
                ("", "\u00a0"),
                *_cpr_party_rows(col),
            ]
        ),
        Spacer(1, 16),
        Paragraph(
            (
                (
                    "The Certificate of Listing issued to the above Distributor shall be "
                    f"valid until <b><u>{escape(valid_until)}</u></b>, which covers the "
                    "unexpired term of the Principal CPR, subject to the conditions listed "
                    "on the reverse side. No change in the ownership, registrant’s "
                    "address/location, manufacturer, excipients, formulation, dosage form, "
                    "strength, therapeutic indication, manufacturing process, labelling and "
                    "commercial presentation, and packaging of the Principal product covered "
                    "by the Principal CPR without prior approval of this Office."
                )
                if is_clidp
                else (
                    "The marketing authorization shall be valid until "
                    f"<b><u>{escape(valid_until)}</u></b> subject to the conditions listed on "
                    "the reverse side. No change in the formulation, labelling and commercial "
                    "presentation of this product shall be made at any time during the "
                    "effectivity of this registration without prior written approval of this "
                    "Office."
                )
            ),
            body,
        ),
        Spacer(1, 10),
        p(
            f"This {certificate} is subject to suspension, cancellation or recall "
            "should any violation of R.A. No. 3720, R.A. No. 6675 and R.A. No. 9711 and/or "
            "regulations issued thereunder involving the product be committed.",
            body,
        ),
        Spacer(1, 10),
        Paragraph(
            "Witness My Hand and Seal of this Office, this "
            f"<b><u>{escape(date_issued)}</u></b>.",
            body,
        ),
        Spacer(1, 8),
        p("*BY THE AUTHORITY OF THE DIRECTOR GENERAL", center),
        Spacer(1, 24),
        p("JESUSA JOYCE N. CIRUNAY, RPh", center),
        p("Director IV", title_line),
        p("Center for Drug Regulation and Research", title_line),
        Spacer(1, 14),
        Table(
            [["", ""], [signer_cell(evaluator), signer_cell(supervisor)]],
            colWidths=[105, 120],
            rowHeights=[28, None],
            hAlign="RIGHT",
            style=TableStyle(
                [
                    ("BOX", (0, 0), (-1, -1), 0.7, "black"),
                    ("LINEBELOW", (0, 0), (-1, 0), 0.7, "black"),
                    ("LINEAFTER", (0, 0), (0, -1), 0.7, "black"),
                    ("VALIGN", (0, 1), (-1, -1), "TOP"),
                    ("TOPPADDING", (0, 1), (-1, 1), 0),
                ]
            ),
        ),
    ]

    # The copy without signatories drops the box (the last item on page 1)
    if not overrides.get("signatories", True):
        first_page_body.pop()

    story = [
        # Page 1 leaves room for the title and intro
        Spacer(1, 139),
        # 535pt ends just above the footer; long content is scaled down to fit
        KeepInFrame(481, 535, first_page_body, mode="shrink"),
        PageBreak(),
        fields([("Registration Number", reg_no)]),
        Spacer(1, 12),
        p("SPECIAL CONDITION:", bold),
        Spacer(1, 8),
        p(
            "Provided that nothing in the registration of the product herein granted shall "
            "be interpreted or construed as an endorsement or representation by FDA, that "
            "Registrant has the right or privilege to the use of the name or brand so "
            "registered; Registrant hereby agrees and affirms to indemnify and/or hold FDA "
            "free and harmless against any and all third-party claims on infringement of "
            "patent, trademark or intellectual property right arising from the "
            "registration of the product.",
            body,
        ),
        Spacer(1, 10),
    ]

    ticked = _cpr_ticked(col("DB_CPR_COND"))
    for letter, text in zip(
        "ABCDEFGHIJK", CLIDP_CONDITIONS if is_clidp else CPR_CONDITIONS
    ):
        box = Table(
            [["X" if letter in ticked else "", letter]],
            colWidths=[20, 20],
            rowHeights=[24],
            style=TableStyle(
                [
                    ("GRID", (0, 0), (-1, -1), 0.7, "black"),
                    ("ALIGN", (0, 0), (-1, -1), "CENTER"),
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ]
            ),
        )
        story += [
            Table([[box, p(text)]], colWidths=[52, 417], style=flat),
            Spacer(1, 6),
        ]

    # The heading only shows when at least one remarks field has content
    remarks = [col("DB_CPR_COND_REMARKS"), col("DB_CPR_COND_ADD_REMARKS")]
    remarks = [text for text in remarks if text]
    if remarks:
        story.append(p("REMARKS:", bold))
        for text in remarks:
            story += [Spacer(1, 8), p(text.replace("\r", ""), note)]

    def first_page(canvas, doc):
        width, height = A4
        title = "CERTIFICATE OF PRODUCT REGISTRATION"
        if is_clidp:
            title = "CERTIFICATE OF LISTING OF IDENTICAL DRUG PRODUCT"
        canvas.setFont("Helvetica-Bold", 15 if is_clidp else 16)
        canvas.drawCentredString(width / 2, height - 111, title)
        intro = Paragraph(CPR_INTRO, body)
        _, intro_height = intro.wrap(doc.width, 100)
        intro.drawOn(canvas, doc.leftMargin, height - 123 - intro_height)

        canvas.setFont("Times-Bold", 7)
        fees = filter(None, [_cpr_peso(col("DB_FEE")), _cpr_peso(col("DB_LRF"))])
        footer = [
            ("REG. STATUS", col("DB_APP_TYPE")),
            ("AMOUNT", "; ".join(fees)),
            ("OR NUMBER", col("DB_OR_NO")),
            ("DATE", _cpr_date(col("DB_DATE_ISSUED"))),
        ]
        if is_clidp:
            footer.insert(1, ("OTHER DTN", col("DB_OLD_RSN")))
        for i, (label, value) in enumerate(footer):
            # Rows are bottom-aligned, so the extra CLIDP row grows upward
            y = 56.5 + (len(footer) - 1 - i) * 7.5
            canvas.drawString(77, y, label, charSpace=0.5)
            canvas.drawString(137, y, ":")
            canvas.drawString(148, y, value, charSpace=0.5)
        canvas.drawString(
            75,
            48,
            "*Based on FDA Order No. 2025-0026 and FDA Memorandum 2025-007",
            charSpace=0.5,
        )
        canvas.drawString(77, 36, "BAR CODE", charSpace=0.5)
        canvas.drawString(77, 29, "DOC TRACK", charSpace=0.5)
        canvas.drawString(137, 32, ":")
        if dtn:
            options = dict(barHeight=17, checksum=0, quiet=0)
            width = code39.Standard39(dtn, barWidth=1, **options).width
            # Scale the bars so the barcode is always 160pt wide
            code39.Standard39(dtn, barWidth=160 / width, **options).drawOn(
                canvas, 148, 28
            )
            # Spread the digits under the barcode
            gap = (142 - stringWidth(dtn, "Times-Bold", 7)) / max(len(dtn) - 1, 1)
            canvas.drawString(148, 21, dtn, charSpace=gap)

    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=57,
        rightMargin=57,
        topMargin=50,
        bottomMargin=40,
        title=f"{'CLIDP' if is_clidp else 'CPR'} {dtn}",
    )
    doc.build(story, onFirstPage=first_page)
    return buffer.getvalue()
