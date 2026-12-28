# app/crud/fda_verification.py
from sqlalchemy import create_engine, text
from sqlalchemy.exc import SQLAlchemyError, IntegrityError
import os
from datetime import datetime, date
from typing import Optional, List, Dict, Any
from dotenv import load_dotenv

load_dotenv()

# Get the FDA eServices database URL from environment
REMOTE_FDA_ESERVICES_URL = os.getenv("REMOTE_FDA_ESERVICES_URL")


def get_fda_db_engine():
    """Get FDA database engine"""
    if not REMOTE_FDA_ESERVICES_URL:
        raise ValueError("REMOTE_FDA_ESERVICES_URL not configured")
    return create_engine(
        REMOTE_FDA_ESERVICES_URL, pool_pre_ping=True, pool_recycle=3600, echo=False
    )


# ==================== CREATE ====================
def create_drug(drug_data: Dict[str, Any]) -> Dict[str, Any]:
    """
    Insert a new drug registration into database
    """
    engine = get_fda_db_engine()

    try:
        with engine.connect() as connection:
            query = text("""
                INSERT INTO fda_drug_registrations (
                    reference_number, registration_number, generic_name, brand_name, dosage_strength,
                    dosage_form, classification, packaging, pharmacologic_category,
                    manufacturer, country_of_origin, trader, importer, distributor, app_type,
                    issuance_date, expiry_date, uploaded_by, date_uploaded
                ) VALUES (
                    :reference_number, :registration_number, :generic_name, :brand_name, :dosage_strength,
                    :dosage_form, :classification, :packaging, :pharmacologic_category,
                    :manufacturer, :country_of_origin, :trader, :importer, :distributor, :app_type,
                    :issuance_date, :expiry_date, :uploaded_by, NOW()
                )
            """)

            connection.execute(query, drug_data)
            connection.commit()

            return {"success": True, "message": "Drug created successfully"}

    except IntegrityError as e:
        error_msg = str(e.orig) if hasattr(e, "orig") else str(e)
        if "Duplicate entry" in error_msg:
            return {"success": False, "error": "Duplicate registration number"}
        return {"success": False, "error": error_msg}

    except Exception as e:
        return {"success": False, "error": str(e)}

    finally:
        engine.dispose()


def bulk_create_drugs(drugs_data: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Bulk insert drug registrations
    Returns: {successful: int, failed: int, errors: List}
    """
    engine = get_fda_db_engine()
    successful = 0
    failed = 0
    errors = []

    try:
        with engine.connect() as connection:
            for idx, drug_data in enumerate(drugs_data):
                try:
                    query = text("""
                        INSERT INTO fda_drug_registrations (
                            reference_number, registration_number, generic_name, brand_name, dosage_strength,
                            dosage_form, classification, packaging, pharmacologic_category,
                            manufacturer, country_of_origin, trader, importer, distributor, app_type,
                            issuance_date, expiry_date, uploaded_by, date_uploaded
                        ) VALUES (
                            :reference_number, :registration_number, :generic_name, :brand_name, :dosage_strength,
                            :dosage_form, :classification, :packaging, :pharmacologic_category,
                            :manufacturer, :country_of_origin, :trader, :importer, :distributor, :app_type,
                            :issuance_date, :expiry_date, :uploaded_by, NOW()
                        )
                    """)

                    connection.execute(query, drug_data)
                    connection.commit()
                    successful += 1

                except IntegrityError as e:
                    failed += 1
                    error_msg = str(e.orig) if hasattr(e, "orig") else str(e)
                    if "Duplicate entry" in error_msg:
                        errors.append(
                            {
                                "row": idx + 2,
                                "registration_number": drug_data.get(
                                    "registration_number"
                                ),
                                "error": "Duplicate registration number",
                            }
                        )
                    else:
                        errors.append(
                            {
                                "row": idx + 2,
                                "registration_number": drug_data.get(
                                    "registration_number"
                                ),
                                "error": error_msg,
                            }
                        )
                    connection.rollback()

                except Exception as e:
                    failed += 1
                    errors.append(
                        {
                            "row": idx + 2,
                            "registration_number": drug_data.get(
                                "registration_number", "N/A"
                            ),
                            "error": str(e),
                        }
                    )
                    connection.rollback()

        return {"successful": successful, "failed": failed, "errors": errors[:10]}

    finally:
        engine.dispose()


# Add near the top of the file, after imports
SORTABLE_COLUMNS = {
    "id",
    "reference_number",
    "registration_number",
    "generic_name",
    "brand_name",
    "dosage_strength",
    "dosage_form",
    "classification",
    "packaging",
    "pharmacologic_category",
    "manufacturer",
    "country_of_origin",
    "trader",
    "importer",
    "distributor",
    "app_type",
    "issuance_date",
    "expiry_date",
    "uploaded_by",
    "date_uploaded",
}


DRUG_SELECT = """
    SELECT
        id, reference_number, registration_number, generic_name, brand_name, dosage_strength,
        dosage_form, classification, packaging, pharmacologic_category,
        manufacturer, country_of_origin, trader, importer, distributor,
        app_type, issuance_date, expiry_date, uploaded_by, date_uploaded,
        is_canceled, canceled_by, date_canceled, date_modified
    FROM cdrr_manual.fda_drug_registrations
"""

NOT_CANCELED = "(is_canceled IS NULL OR is_canceled = 'N')"


def to_text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return str(value)


AUDIT_TABLES = {
    "manual": "fda_drug_registrations",
    "eservices": "drug_products",
}


def write_audit_log(
    connection,
    drug_id,
    action,
    field,
    old,
    new,
    changed_by,
    reason=None,
    remarks=None,
    source_table="fda_drug_registrations",
):
    connection.execute(
        text("""
            INSERT INTO cdrr_manual.fda_drug_audit_logs
                (source_table, drug_id, action, field_name, old_value, new_value,
                 reason, remarks, changed_by, changed_at)
            VALUES
                (:source_table, :drug_id, :action, :field, :old, :new,
                 :reason, :remarks, :changed_by, NOW())
        """),
        {
            "source_table": source_table,
            "drug_id": drug_id,
            "action": action,
            "field": field,
            "old": to_text(old),
            "new": to_text(new),
            "reason": reason,
            "remarks": remarks,
            "changed_by": changed_by,
        },
    )


def lock_drug(connection, drug_id):
    row = connection.execute(
        text(
            "SELECT * FROM cdrr_manual.fda_drug_registrations WHERE id = :id FOR UPDATE"
        ),
        {"id": drug_id},
    ).fetchone()
    return row._mapping if row else None


def apply_changes(
    connection, drug_id, current, changes, changed_by, reason=None, remarks=None
) -> int:
    changed = {
        key: value
        for key, value in changes.items()
        if to_text(current.get(key)) != to_text(value)
    }
    if not changed:
        return 0

    set_clause = ", ".join(f"{key} = :{key}" for key in changed)
    connection.execute(
        text(
            "UPDATE cdrr_manual.fda_drug_registrations "
            f"SET {set_clause}, date_modified = NOW() WHERE id = :drug_id"
        ),
        {**changed, "drug_id": drug_id},
    )
    for key, value in changed.items():
        write_audit_log(
            connection,
            drug_id,
            "UPDATE",
            key,
            current.get(key),
            value,
            changed_by,
            reason,
            remarks,
        )
    return len(changed)


def get_drug_audit_logs(drug_id: int, source: str = "manual") -> List[Dict[str, Any]]:
    engine = get_fda_db_engine()
    try:
        with engine.connect() as connection:
            result = connection.execute(
                text("""
                    SELECT id, source_table, action, field_name, old_value, new_value,
                           reason, remarks, changed_by, changed_at
                    FROM cdrr_manual.fda_drug_audit_logs
                    WHERE source_table = :source_table AND drug_id = :drug_id
                    ORDER BY changed_at DESC, id DESC
                """),
                {"source_table": AUDIT_TABLES[source], "drug_id": drug_id},
            )
            logs = [dict(row._mapping) for row in result]
            for log in logs:
                log["changed_at"] = log["changed_at"].isoformat()
            return logs
    finally:
        engine.dispose()


def serialize_drug(row) -> Dict[str, Any]:
    drug = dict(row._mapping)
    for key in (
        "issuance_date",
        "expiry_date",
        "date_uploaded",
        "date_canceled",
        "date_modified",
    ):
        drug[key] = drug[key].isoformat() if drug[key] else None
    drug["is_canceled"] = drug["is_canceled"] or "N"
    return drug


def build_drug_filters(
    search: Optional[str] = None,
    include_canceled: bool = False,
    expired_only: bool = False,
    duplicates_only: bool = False,
    hide_duplicates: bool = False,
    uploaded_by: Optional[str] = None,
    date_uploaded_from=None,
    date_uploaded_to=None,
    column_filters: Optional[Dict[str, str]] = None,
    hide_canceled: bool = True,
    hide_expired: bool = False,
):
    conditions = []
    params = {}

    if duplicates_only:
        conditions.append(f"""
            {NOT_CANCELED}
            AND registration_number IS NOT NULL
            AND registration_number != ''
            AND registration_number IN (
                SELECT registration_number
                FROM cdrr_manual.fda_drug_registrations
                WHERE {NOT_CANCELED}
                  AND registration_number IS NOT NULL
                  AND registration_number != ''
                GROUP BY registration_number
                HAVING COUNT(*) >= 2
            )
        """)
    else:
        # include_canceled is sent only by the Canceled tab
        if include_canceled:
            conditions.append("is_canceled = 'Y'")
        elif hide_canceled:
            conditions.append(NOT_CANCELED)

        if expired_only:
            conditions.append("expiry_date < CURDATE()")
        elif hide_expired:
            conditions.append("(expiry_date IS NULL OR expiry_date >= CURDATE())")

        if hide_duplicates:
            conditions.append(f"""
                (
                    is_canceled = 'Y'
                    OR registration_number IS NULL
                    OR TRIM(registration_number) IN ('', 'N/A')
                    OR id IN (
                        SELECT latest_id FROM (
                            SELECT
                                CAST(
                                    SUBSTRING_INDEX(
                                        GROUP_CONCAT(id ORDER BY date_uploaded DESC, id DESC),
                                        ',', 1
                                    ) AS UNSIGNED
                                ) AS latest_id
                            FROM cdrr_manual.fda_drug_registrations
                            WHERE {NOT_CANCELED}
                              AND registration_number IS NOT NULL
                              AND TRIM(registration_number) NOT IN ('', 'N/A')
                            GROUP BY TRIM(registration_number)
                        ) AS latest
                    )
                )
            """)

    if uploaded_by:
        conditions.append("uploaded_by = :uploaded_by")
        params["uploaded_by"] = uploaded_by

    if date_uploaded_from:
        conditions.append("date_uploaded >= :date_uploaded_from")
        params["date_uploaded_from"] = date_uploaded_from

    if date_uploaded_to:
        conditions.append("date_uploaded < DATE_ADD(:date_uploaded_to, INTERVAL 1 DAY)")
        params["date_uploaded_to"] = date_uploaded_to

    if search:
        conditions.append("""
            (registration_number LIKE :search
            OR reference_number LIKE :search
            OR generic_name LIKE :search
            OR brand_name LIKE :search)
        """)
        params["search"] = f"%{search}%"

    date_ranges = {
        "issuance_date_from": "issuance_date >=",
        "issuance_date_to": "issuance_date <=",
        "expiry_date_from": "expiry_date >=",
        "expiry_date_to": "expiry_date <=",
    }

    for idx, (col, value) in enumerate((column_filters or {}).items()):
        if value in (None, ""):
            continue

        name = f"colf_{idx}"
        if col in date_ranges:
            conditions.append(f"{date_ranges[col]} :{name}")
            params[name] = value
        elif col in SORTABLE_COLUMNS:
            conditions.append(f"{col} LIKE :{name}")
            params[name] = f"%{value}%"

    return " AND ".join(conditions) or "1=1", params


def build_order_clause(sort_by: Optional[str], sort_order: str) -> str:
    if sort_by in SORTABLE_COLUMNS:
        direction = "ASC" if str(sort_order).lower() == "asc" else "DESC"
        return f"{sort_by} {direction}, id {direction}"
    return "date_modified DESC, id DESC"


def get_all_drugs(
    page: int = 1,
    page_size: int = 100,
    sort_by: Optional[str] = None,
    sort_order: str = "desc",
    **filters,
) -> Dict[str, Any]:
    engine = get_fda_db_engine()

    try:
        with engine.connect() as connection:
            where_clause, params = build_drug_filters(**filters)

            total = connection.execute(
                text(
                    "SELECT COUNT(*) FROM cdrr_manual.fda_drug_registrations "
                    f"WHERE {where_clause}"
                ),
                params,
            ).scalar()

            params["limit"] = page_size
            params["offset"] = (page - 1) * page_size

            result = connection.execute(
                text(
                    f"{DRUG_SELECT} WHERE {where_clause} "
                    f"ORDER BY {build_order_clause(sort_by, sort_order)} "
                    "LIMIT :limit OFFSET :offset"
                ),
                params,
            )
            drugs = [serialize_drug(row) for row in result]
            total_pages = (total + page_size - 1) // page_size

            return {
                "drugs": drugs,
                "total": total,
                "page": page,
                "page_size": page_size,
                "total_pages": total_pages,
                "has_next": page < total_pages,
                "has_prev": page > 1,
            }

    finally:
        engine.dispose()


def get_drug_by_id(drug_id: int) -> Optional[Dict[str, Any]]:
    """
    Get a specific drug registration by ID
    """
    engine = get_fda_db_engine()

    try:
        with engine.connect() as connection:
            query = text("""
                SELECT 
                    id, reference_number, registration_number, generic_name, brand_name, dosage_strength,
                    dosage_form, classification, packaging, pharmacologic_category,
                    manufacturer, country_of_origin, trader, importer, distributor,
                    app_type, issuance_date, expiry_date, uploaded_by, date_uploaded,
                    is_canceled, canceled_by, date_canceled, date_modified
                FROM fda_drug_registrations
                WHERE id = :drug_id
            """)

            result = connection.execute(query, {"drug_id": drug_id})
            row = result.fetchone()

            if not row:
                return None

            return {
                "id": row[0],
                "reference_number": row[1],
                "registration_number": row[2],
                "generic_name": row[3],
                "brand_name": row[4],
                "dosage_strength": row[5],
                "dosage_form": row[6],
                "classification": row[7],
                "packaging": row[8],
                "pharmacologic_category": row[9],
                "manufacturer": row[10],
                "country_of_origin": row[11],
                "trader": row[12],
                "importer": row[13],
                "distributor": row[14],
                "app_type": row[15],
                "issuance_date": row[16].isoformat() if row[16] else None,
                "expiry_date": row[17].isoformat() if row[17] else None,
                "uploaded_by": row[18],
                "date_uploaded": row[19].isoformat() if row[19] else None,
                "is_canceled": row[20] if row[20] else "N",
                "canceled_by": row[21],
                "date_canceled": row[22].isoformat() if row[22] else None,
                "date_modified": row[23].isoformat() if row[23] else None,
            }

    finally:
        engine.dispose()


def verify_registration(registration_number: str) -> Dict[str, Any]:
    """
    Verify if a registration number exists and is valid
    """
    engine = get_fda_db_engine()

    try:
        with engine.connect() as connection:
            query = text("""
                SELECT 
                    id, reference_number, registration_number, generic_name, brand_name, dosage_strength,
                    dosage_form, classification, manufacturer, country_of_origin,
                    expiry_date, is_canceled
                FROM fda_drug_registrations
                WHERE registration_number = :registration_number 
                AND (is_canceled IS NULL OR is_canceled = 'N')
            """)

            result = connection.execute(
                query, {"registration_number": registration_number}
            )
            row = result.fetchone()

            if not row:
                return {"found": False, "is_valid": False, "data": None}

            # Check if expired or canceled
            expiry_date = row[10]
            is_canceled = row[11]

            is_expired = False
            if expiry_date and expiry_date < datetime.now().date():
                is_expired = True

            is_valid = not is_expired and (is_canceled is None or is_canceled == "N")

            drug = {
                "id": row[0],
                "reference_number": row[1],
                "registration_number": row[2],
                "generic_name": row[3],
                "brand_name": row[4],
                "dosage_strength": row[5],
                "dosage_form": row[6],
                "classification": row[7],
                "manufacturer": row[8],
                "country_of_origin": row[9],
                "expiry_date": row[10].isoformat() if row[10] else None,
                "is_expired": is_expired,
                "is_canceled": is_canceled if is_canceled else "N",
            }

            return {"found": True, "is_valid": is_valid, "data": drug}

    finally:
        engine.dispose()


# ==================== VERIFY REGISTRATION STATUS (NEW) ====================
def update_registration_status(
    registration_id: int, update_data: Dict[str, Any], changed_by: str
) -> Dict[str, Any]:
    allowed = {
        "reference_number",
        "registration_number",
        "is_canceled",
        "canceled_by",
        "issuance_date",
        "expiry_date",
        "date_created",
    }
    changes = {k: v for k, v in update_data.items() if k in allowed and v is not None}
    if not changes:
        return {"success": False, "error": "No valid fields to update"}

    engine = get_fda_db_engine()
    try:
        with engine.connect() as connection:
            current = lock_drug(connection, registration_id)
            if not current:
                return {"success": False, "error": "Registration not found"}

            apply_changes(connection, registration_id, current, changes, changed_by)
            connection.commit()
            return {"success": True, "message": "Registration updated successfully"}
    except Exception as e:
        return {"success": False, "error": str(e)}
    finally:
        engine.dispose()


# ==================== UPDATE ====================
def update_drug(
    drug_id: int,
    update_data: Dict[str, Any],
    changed_by: str,
    reason: Optional[str] = None,
    remarks: Optional[str] = None,
) -> Dict[str, Any]:
    editable = SORTABLE_COLUMNS - {"id", "uploaded_by", "date_uploaded"}
    changes = {k: v for k, v in update_data.items() if k in editable and v is not None}
    if not changes:
        return {"success": False, "error": "No data to update"}

    engine = get_fda_db_engine()
    try:
        with engine.connect() as connection:
            current = lock_drug(connection, drug_id)
            if not current or current["is_canceled"] == "Y":
                return {"success": False, "error": "Drug not found"}

            apply_changes(
                connection, drug_id, current, changes, changed_by, reason, remarks
            )
            connection.commit()
            return {"success": True, "message": "Drug updated successfully"}
    except Exception as e:
        return {"success": False, "error": str(e)}
    finally:
        engine.dispose()


# ==================== CANCEL / RESTORE ====================
def cancel_drug(
    drug_id: int, canceled_by: str, reason: str, remarks: Optional[str] = None
) -> Dict[str, Any]:
    engine = get_fda_db_engine()
    try:
        with engine.connect() as connection:
            current = lock_drug(connection, drug_id)
            if not current:
                return {"success": False, "error": "Drug not found"}
            if current["is_canceled"] == "Y":
                return {"success": False, "error": "Drug is already canceled"}

            connection.execute(
                text("""
                    UPDATE cdrr_manual.fda_drug_registrations
                    SET is_canceled = 'Y', canceled_by = :user,
                        date_canceled = NOW(), date_modified = NOW()
                    WHERE id = :id
                """),
                {"id": drug_id, "user": canceled_by},
            )
            write_audit_log(
                connection,
                drug_id,
                "CANCEL",
                "is_canceled",
                "N",
                "Y",
                canceled_by,
                reason=reason,
                remarks=remarks,
            )
            connection.commit()
            return {
                "success": True,
                "message": "Drug registration canceled successfully",
            }
    except Exception as e:
        return {"success": False, "error": str(e)}
    finally:
        engine.dispose()


def restore_drug(
    drug_id: int,
    restored_by: str,
    reason: Optional[str] = None,
    remarks: Optional[str] = None,
) -> Dict[str, Any]:
    engine = get_fda_db_engine()
    try:
        with engine.connect() as connection:
            current = lock_drug(connection, drug_id)
            if not current:
                return {"success": False, "error": "Drug not found"}
            if current["is_canceled"] != "Y":
                return {"success": False, "error": "Drug is not canceled"}

            connection.execute(
                text("""
                    UPDATE cdrr_manual.fda_drug_registrations
                    SET is_canceled = 'N', canceled_by = NULL,
                        date_canceled = NULL, date_modified = NOW()
                    WHERE id = :id
                """),
                {"id": drug_id},
            )
            write_audit_log(
                connection,
                drug_id,
                "RESTORE",
                "is_canceled",
                "Y",
                "N",
                restored_by,
                reason,
                remarks,
            )
            connection.commit()
            return {
                "success": True,
                "message": "Drug registration restored successfully",
            }
    except Exception as e:
        return {"success": False, "error": str(e)}
    finally:
        engine.dispose()


# ==================== EXPORT ====================
def export_all_drugs(
    sort_by: Optional[str] = None, sort_order: str = "desc", **filters
) -> Dict[str, Any]:
    engine = get_fda_db_engine()

    try:
        with engine.connect() as connection:
            where_clause, params = build_drug_filters(**filters)

            result = connection.execute(
                text(
                    f"{DRUG_SELECT} WHERE {where_clause} "
                    f"ORDER BY {build_order_clause(sort_by, sort_order)}"
                ),
                params,
            )
            drugs = [serialize_drug(row) for row in result]

            return {"drugs": drugs, "total": len(drugs)}

    finally:
        engine.dispose()


def bulk_create_drugs_from_dtns(
    dtn_list: List[int], uploaded_by: Optional[str] = None
) -> Dict[str, Any]:
    """
    Bulk insert FDA drug registrations sourced from main_db DTN records.
    Called during End Task flow — fetches each DTN from main_db (local DB),
    then inserts into fda_drug_registrations (FDA eServices DB).

    Args:
        dtn_list: List of DB_DTN values to process
        uploaded_by: Username of the user who triggered End Task

    Returns:
        {successful: int, failed: int, skipped: int, errors: List}
    """
    from app.db.session import SessionLocal  # local main_db session

    local_db = SessionLocal()
    fda_engine = get_fda_db_engine()

    successful = 0
    failed = 0
    skipped = 0
    errors = []

    try:
        # ── 1. Fetch all DTN records from main_db (local DB) ──────────────
        from app.models.main_db import MainDB

        dtn_records = local_db.query(MainDB).filter(MainDB.DB_DTN.in_(dtn_list)).all()

        # Map fetched records by DTN for quick lookup
        fetched_dtns = {str(r.DB_DTN): r for r in dtn_records}

        # Report any DTNs not found in main_db
        for dtn in dtn_list:
            if str(dtn) not in fetched_dtns:
                skipped += 1
                errors.append(
                    {
                        "dtn": dtn,
                        "registration_number": None,
                        "error": "DTN not found in main_db",
                    }
                )

        # ── 2. Insert each record into fda_drug_registrations ─────────────
        with fda_engine.connect() as connection:
            for dtn_key, record in fetched_dtns.items():

                # Skip if no registration number — nothing meaningful to insert
                if not record.DB_REG_NO or not str(record.DB_REG_NO).strip():
                    skipped += 1
                    errors.append(
                        {
                            "dtn": record.DB_DTN,
                            "registration_number": None,
                            "error": "No registration number on DTN record",
                        }
                    )
                    continue

                # ── Parse issuance_date ────────────────────────────────────
                issuance_date = None
                if record.DB_SECPA_ISSUED_ON:
                    raw_issued = str(record.DB_SECPA_ISSUED_ON).strip()
                    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%d-%m-%Y", "%Y/%m/%d"):
                        try:
                            from datetime import datetime as dt

                            issuance_date = dt.strptime(raw_issued, fmt).date()
                            break
                        except ValueError:
                            continue

                # ── Parse expiry_date ─────────────────────────────────────
                expiry_date = None
                if record.DB_SECPA_EXP_DATE:
                    raw_expiry = str(record.DB_SECPA_EXP_DATE).strip()
                    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%d-%m-%Y", "%Y/%m/%d"):
                        try:
                            from datetime import datetime as dt

                            expiry_date = dt.strptime(raw_expiry, fmt).date()
                            break
                        except ValueError:
                            continue

                # ── Map fields ────────────────────────────────────────────
                drug_data = {
                    "reference_number": str(record.DB_DTN) if record.DB_DTN else None,
                    "registration_number": str(record.DB_REG_NO).strip(),
                    "generic_name": (
                        str(record.DB_PROD_GEN_NAME).strip()
                        if record.DB_PROD_GEN_NAME
                        else None
                    ),
                    "brand_name": (
                        str(record.DB_PROD_BR_NAME).strip()
                        if record.DB_PROD_BR_NAME
                        else None
                    ),
                    "dosage_strength": (
                        str(record.DB_PROD_DOS_STR).strip()
                        if record.DB_PROD_DOS_STR
                        else None
                    ),
                    "dosage_form": (
                        str(record.DB_PROD_DOS_FORM).strip()
                        if record.DB_PROD_DOS_FORM
                        else None
                    ),
                    "classification": (
                        str(record.DB_PROD_CLASS_PRESCRIP).strip()
                        if record.DB_PROD_CLASS_PRESCRIP
                        else None
                    ),
                    "packaging": (
                        str(record.DB_PACKAGING).strip()
                        if record.DB_PACKAGING
                        else None
                    ),
                    "pharmacologic_category": (
                        str(record.DB_PROD_PHARMA_CAT).strip()
                        if record.DB_PROD_PHARMA_CAT
                        else None
                    ),
                    "manufacturer": (
                        str(record.DB_PROD_MANU).strip()
                        if record.DB_PROD_MANU
                        else None
                    ),
                    "country_of_origin": (
                        str(record.DB_PROD_MANU_COUNTRY).strip()
                        if record.DB_PROD_MANU_COUNTRY
                        else None
                    ),
                    "trader": (
                        str(record.DB_PROD_TRADER).strip()
                        if record.DB_PROD_TRADER
                        else None
                    ),
                    "importer": (
                        str(record.DB_PROD_IMPORTER).strip()
                        if record.DB_PROD_IMPORTER
                        else None
                    ),
                    "distributor": (
                        str(record.DB_PROD_DISTRI).strip()
                        if record.DB_PROD_DISTRI
                        else None
                    ),
                    "app_type": (
                        str(record.DB_APP_TYPE).strip() if record.DB_APP_TYPE else None
                    ),
                    "issuance_date": issuance_date,
                    "expiry_date": expiry_date,
                    "uploaded_by": uploaded_by or record.DB_USER_UPLOADER,
                }

                try:
                    insert_query = text("""
                        INSERT INTO fda_drug_registrations (
                            reference_number, registration_number, generic_name, brand_name,
                            dosage_strength, dosage_form, classification, packaging,
                            pharmacologic_category, manufacturer, country_of_origin,
                            trader, importer, distributor, app_type,
                            issuance_date, expiry_date, uploaded_by, date_uploaded
                        ) VALUES (
                            :reference_number, :registration_number, :generic_name, :brand_name,
                            :dosage_strength, :dosage_form, :classification, :packaging,
                            :pharmacologic_category, :manufacturer, :country_of_origin,
                            :trader, :importer, :distributor, :app_type,
                            :issuance_date, :expiry_date, :uploaded_by, NOW()
                        )
                    """)

                    connection.execute(insert_query, drug_data)
                    connection.commit()
                    successful += 1

                except IntegrityError as e:
                    connection.rollback()
                    failed += 1
                    error_msg = str(e.orig) if hasattr(e, "orig") else str(e)
                    errors.append(
                        {
                            "dtn": record.DB_DTN,
                            "registration_number": drug_data["registration_number"],
                            "error": (
                                "Duplicate registration number"
                                if "Duplicate entry" in error_msg
                                else error_msg
                            ),
                        }
                    )

                except Exception as e:
                    connection.rollback()
                    failed += 1
                    errors.append(
                        {
                            "dtn": record.DB_DTN,
                            "registration_number": drug_data.get("registration_number"),
                            "error": str(e),
                        }
                    )

        return {
            "successful": successful,
            "failed": failed,
            "skipped": skipped,
            "errors": errors[:10],  # cap to first 10 errors same as existing pattern
        }

    finally:
        local_db.close()
        fda_engine.dispose()


# ==================== ESERVICES (drug_products) ====================
ESERVICES_COLUMNS = {
    **{
        name: name
        for name in (
            "registration_number",
            "generic_name",
            "brand_name",
            "dosage_strength",
            "dosage_form",
            "classification",
            "packaging",
            "pharmacologic_category",
            "manufacturer",
            "country_of_origin",
            "trader",
            "importer",
            "distributor",
            "app_type",
            "prod_info",
            "issuance_date",
            "expiry_date",
        )
    },
    "id": "drug_ID",
    "uploaded_by": "published_by",
    "date_uploaded": "published_date",
}


def get_eservices_drugs(
    page: int = 1,
    page_size: int = 100,
    search: Optional[str] = None,
    sort_by: Optional[str] = None,
    sort_order: str = "desc",
    uploaded_by: Optional[str] = None,
    date_uploaded_from=None,
    date_uploaded_to=None,
    column_filters: Optional[Dict[str, str]] = None,
    hide_duplicates: bool = False,
    hide_canceled: bool = False,
    hide_expired: bool = False,
    include_canceled: bool = False,
    expired_only: bool = False,
    duplicates_only: bool = False,
    ignore_format: bool = True,
    **_,
) -> Dict[str, Any]:
    conditions = ["1=1"]
    params = {}

    if include_canceled:
        conditions.append("is_canceled = 'Y'")
    elif hide_canceled:
        conditions.append(NOT_CANCELED)
    if expired_only:
        conditions.append("expiry_date < CURDATE()")
    if duplicates_only:
        conditions.append(f"""
            {NOT_CANCELED}
            AND {eservices_key(ignore_format)} IN ({eservices_duplicates(ignore_format)})
        """)
    if hide_expired:
        conditions.append("(expiry_date IS NULL OR expiry_date >= CURDATE())")
    if hide_duplicates:
        conditions.append(f"""
            (
                is_canceled = 'Y'
                OR TRIM(registration_number) IN ('', 'N/A')
                OR drug_ID IN (
                    SELECT latest_id FROM (
                        SELECT
                            CAST(
                                SUBSTRING_INDEX(
                                    GROUP_CONCAT(drug_ID ORDER BY published_date DESC, drug_ID DESC),
                                    ',', 1
                                ) AS UNSIGNED
                            ) AS latest_id
                        FROM cdrr_manual.drug_products
                        WHERE {NOT_CANCELED}
                          AND TRIM(registration_number) NOT IN ('', 'N/A')
                        GROUP BY {ESERVICES_REG_KEY}
                    ) AS latest
                )
            )
        """)

    if search:
        conditions.append(
            "(registration_number LIKE :search OR generic_name LIKE :search "
            "OR brand_name LIKE :search)"
        )
        params["search"] = f"%{search}%"
    if uploaded_by:
        conditions.append("published_by = :uploaded_by")
        params["uploaded_by"] = uploaded_by
    if date_uploaded_from:
        conditions.append("published_date >= :published_from")
        params["published_from"] = date_uploaded_from
    if date_uploaded_to:
        conditions.append("published_date < DATE_ADD(:published_to, INTERVAL 1 DAY)")
        params["published_to"] = date_uploaded_to

    for idx, (key, value) in enumerate((column_filters or {}).items()):
        if value in (None, ""):
            continue
        name = f"colf_{idx}"
        column, _sep, bound = key.rpartition("_")
        if column in ("issuance_date", "expiry_date") and bound in ("from", "to"):
            operator = ">=" if bound == "from" else "<="
            conditions.append(f"{column} {operator} :{name}")
            params[name] = value
        elif key in ESERVICES_COLUMNS:
            conditions.append(f"{ESERVICES_COLUMNS[key]} LIKE :{name}")
            params[name] = f"%{value}%"

    where = " AND ".join(conditions)
    default_order = (
        eservices_key(ignore_format) if duplicates_only else "published_date"
    )
    order_column = ESERVICES_COLUMNS.get(sort_by, default_order)
    direction = "ASC" if str(sort_order).lower() == "asc" else "DESC"

    engine = get_fda_db_engine()
    try:
        with engine.connect() as connection:
            total = connection.execute(
                text(f"SELECT COUNT(*) FROM cdrr_manual.drug_products WHERE {where}"),
                params,
            ).scalar()

            result = connection.execute(
                text(f"""
                    SELECT
                        drug_ID AS id, NULL AS reference_number, registration_number,
                        generic_name, brand_name, dosage_strength, dosage_form,
                        classification, packaging, pharmacologic_category, manufacturer,
                        country_of_origin, trader, importer, distributor, app_type,
                        prod_info, issuance_date, expiry_date,
                        published_by AS uploaded_by, published_date AS date_uploaded,
                        is_canceled, NULL AS date_canceled, date_modified
                    FROM cdrr_manual.drug_products
                    WHERE {where}
                    ORDER BY {order_column} {direction}, drug_ID {direction}
                    LIMIT :limit OFFSET :offset
                """),
                {**params, "limit": page_size, "offset": (page - 1) * page_size},
            )
            drugs = [serialize_drug(row) for row in result]

        total_pages = (total + page_size - 1) // page_size
        return {
            "drugs": drugs,
            "total": total,
            "page": page,
            "page_size": page_size,
            "total_pages": total_pages,
            "has_next": page < total_pages,
            "has_prev": page > 1,
        }
    finally:
        engine.dispose()


ESERVICES_REG_KEY = "REPLACE(REPLACE(registration_number, ' ', ''), '-', '')"


def eservices_key(ignore_format: bool) -> str:
    return ESERVICES_REG_KEY if ignore_format else "TRIM(registration_number)"


def eservices_duplicates(ignore_format: bool) -> str:
    return f"""
        SELECT reg_no FROM (
            SELECT {eservices_key(ignore_format)} AS reg_no
            FROM cdrr_manual.drug_products
            WHERE {NOT_CANCELED}
              AND TRIM(registration_number) NOT IN ('', 'N/A')
            GROUP BY reg_no
            HAVING COUNT(*) >= 2
        ) AS duplicate_numbers
    """


def get_eservices_stats(ignore_format: bool = True) -> Dict[str, int]:
    engine = get_fda_db_engine()
    try:
        with engine.connect() as connection:
            row = connection.execute(text(f"""
                    SELECT
                        (
                            SELECT COALESCE(SUM(total), 0) FROM (
                                SELECT COUNT(*) AS total
                                FROM cdrr_manual.drug_products
                                WHERE {NOT_CANCELED}
                                  AND TRIM(registration_number) NOT IN ('', 'N/A')
                                  GROUP BY {eservices_key(ignore_format)}
                                HAVING COUNT(*) >= 2
                            ) AS grouped
                        ) AS duplicates,
                        (
                            SELECT COUNT(*) FROM cdrr_manual.drug_products
                            WHERE {NOT_CANCELED} AND expiry_date < CURDATE()
                        ) AS expired,
                        (
                            SELECT COUNT(*) FROM cdrr_manual.drug_products
                            WHERE is_canceled = 'Y'
                        ) AS canceled
                """)).fetchone()
            return {key: int(value) for key, value in row._mapping.items()}
    finally:
        engine.dispose()


# ==================== COMBINED (MANUAL + ESERVICES) ====================
COMBINED_DRUGS = """
    (
        SELECT
            'Manual' AS source,
            CONCAT('manual-', LPAD(id, 12, '0')) AS uid,
            reference_number, registration_number, generic_name, brand_name,
            dosage_strength, dosage_form, classification, packaging,
            pharmacologic_category, manufacturer, country_of_origin, trader,
            importer, distributor, app_type, NULL AS prod_info,
            issuance_date, expiry_date, uploaded_by, date_uploaded,
            is_canceled, canceled_by, date_canceled, date_modified
        FROM cdrr_manual.fda_drug_registrations
        UNION ALL
        SELECT
            'EServices',
            CONCAT('eservices-', LPAD(drug_ID, 12, '0')),
            NULL, registration_number, generic_name, brand_name,
            dosage_strength, dosage_form, classification, packaging,
            pharmacologic_category, manufacturer, country_of_origin, trader,
            importer, distributor, app_type, prod_info,
            issuance_date, expiry_date, published_by, published_date,
            is_canceled, NULL, NULL, date_modified
        FROM cdrr_manual.drug_products
    )
"""


def get_combined_drugs(
    page: int = 1,
    page_size: int = 100,
    search: Optional[str] = None,
    sort_by: Optional[str] = None,
    sort_order: str = "desc",
    uploaded_by: Optional[str] = None,
    date_uploaded_from=None,
    date_uploaded_to=None,
    column_filters: Optional[Dict[str, str]] = None,
    hide_duplicates: bool = False,
    hide_canceled: bool = True,
    hide_expired: bool = False,
    include_canceled: bool = False,
    expired_only: bool = False,
    duplicates_only: bool = False,
    ignore_format: bool = True,
) -> Dict[str, Any]:
    conditions = ["1=1"]
    params = {}
    join = ""
    key = eservices_key(ignore_format)
    has_reg = "TRIM(registration_number) NOT IN ('', 'N/A')"
    allowed = (SORTABLE_COLUMNS - {"id"}) | {"prod_info", "source"}

    if duplicates_only:
        conditions.append(NOT_CANCELED)
        conditions.append(f"""
            {key} IN (
                SELECT reg_no FROM (
                    SELECT {key} AS reg_no
                    FROM {COMBINED_DRUGS} AS pool
                    WHERE {NOT_CANCELED} AND {has_reg}
                    GROUP BY reg_no
                    HAVING COUNT(*) >= 2
                ) AS duplicate_numbers
            )
        """)
    else:
        if include_canceled:
            conditions.append("is_canceled = 'Y'")
        elif hide_canceled:
            conditions.append(NOT_CANCELED)
        if expired_only:
            conditions.append("expiry_date < CURDATE()")
        elif hide_expired:
            conditions.append("(expiry_date IS NULL OR expiry_date >= CURDATE())")
        if hide_duplicates and not include_canceled:
            join = f"""
                LEFT JOIN (
                    SELECT CAST(
                        SUBSTRING_INDEX(
                            GROUP_CONCAT(uid ORDER BY date_uploaded DESC, uid DESC), ',', 1
                        ) AS CHAR(30)
                    ) AS latest_uid
                    FROM {COMBINED_DRUGS} AS pool
                    WHERE {NOT_CANCELED} AND {has_reg}
                    GROUP BY {key}
                ) AS latest ON latest.latest_uid = combined.uid
            """
            conditions.append("""
                (
                    is_canceled = 'Y'
                    OR registration_number IS NULL
                    OR TRIM(registration_number) IN ('', 'N/A')
                    OR latest.latest_uid IS NOT NULL
                )
            """)

    if search:
        conditions.append(
            "(registration_number LIKE :search OR reference_number LIKE :search "
            "OR generic_name LIKE :search OR brand_name LIKE :search)"
        )
        params["search"] = f"%{search}%"
    if uploaded_by:
        conditions.append("uploaded_by = :uploaded_by")
        params["uploaded_by"] = uploaded_by
    if date_uploaded_from:
        conditions.append("date_uploaded >= :date_from")
        params["date_from"] = date_uploaded_from
    if date_uploaded_to:
        conditions.append("date_uploaded < DATE_ADD(:date_to, INTERVAL 1 DAY)")
        params["date_to"] = date_uploaded_to

    for idx, (column, value) in enumerate((column_filters or {}).items()):
        if value in (None, ""):
            continue
        name = f"colf_{idx}"
        base, _sep, bound = column.rpartition("_")
        if base in ("issuance_date", "expiry_date") and bound in ("from", "to"):
            operator = ">=" if bound == "from" else "<="
            conditions.append(f"{base} {operator} :{name}")
            params[name] = value
        elif column in allowed:
            conditions.append(f"{column} LIKE :{name}")
            params[name] = f"%{value}%"

    from_where = (
        f"FROM {COMBINED_DRUGS} AS combined {join} " f"WHERE {' AND '.join(conditions)}"
    )
    default_order = key if duplicates_only else "date_uploaded"
    order_column = sort_by if sort_by in allowed else default_order
    direction = "ASC" if str(sort_order).lower() == "asc" else "DESC"

    engine = get_fda_db_engine()
    try:
        with engine.connect() as connection:
            total = connection.execute(
                text(f"SELECT COUNT(*) {from_where}"), params
            ).scalar()
            result = connection.execute(
                text(
                    f"SELECT combined.*, combined.uid AS id {from_where} "
                    f"ORDER BY {order_column} {direction}, combined.uid {direction} "
                    "LIMIT :limit OFFSET :offset"
                ),
                {**params, "limit": page_size, "offset": (page - 1) * page_size},
            )
            drugs = [serialize_drug(row) for row in result]

        total_pages = (total + page_size - 1) // page_size
        return {
            "drugs": drugs,
            "total": total,
            "page": page,
            "page_size": page_size,
            "total_pages": total_pages,
            "has_next": page < total_pages,
            "has_prev": page > 1,
        }
    finally:
        engine.dispose()


# ==================== ANALYTICS ====================
from collections import Counter


def get_drug_analytics(
    source: str = "combined",
    hide_duplicates: bool = True,
    hide_canceled: bool = True,
    hide_expired: bool = True,
) -> Dict[str, Any]:
    source_filter = {
        "manual": "source = 'Manual'",
        "eservices": "source = 'EServices'",
    }.get(source, "1=1")

    engine = get_fda_db_engine()
    try:
        with engine.connect() as connection:
            rows = connection.execute(text(f"""
                SELECT source, uid, registration_number, classification,
                       dosage_form, country_of_origin, expiry_date,
                       date_uploaded, is_canceled, CURDATE() AS today
                FROM {COMBINED_DRUGS} AS combined
                WHERE {source_filter}
            """)).mappings().all()
    finally:
        engine.dispose()

    def reg_key(row):
        reg = (row["registration_number"] or "").strip().upper()
        if reg in ("", "N/A"):
            return None
        if source != "manual":
            reg = reg.replace(" ", "").replace("-", "")
        return reg

    def expiry(row):
        value = row["expiry_date"]
        return value.date() if isinstance(value, datetime) else value

    latest = {}
    copies = Counter()
    for row in rows:
        key = reg_key(row)
        if key is None or row["is_canceled"] == "Y":
            continue
        copies[key] += 1
        rank = (str(row["date_uploaded"] or ""), row["uid"])
        if key not in latest or rank > latest[key]:
            latest[key] = rank

    summary = Counter()
    view = []
    for row in rows:
        canceled = row["is_canceled"] == "Y"
        expires = expiry(row)
        expired = expires is not None and expires < row["today"]
        key = reg_key(row)

        summary["total"] += 1
        summary["canceled"] += canceled
        summary["expired"] += expired and not canceled

        if hide_canceled and canceled:
            continue
        if hide_expired and expired:
            continue
        if hide_duplicates and not canceled and key and latest[key][1] != row["uid"]:
            continue
        view.append(row)

    def top(field, limit=10):
        counts = Counter((row[field] or "").strip() or "Unspecified" for row in view)
        return [{"label": k, "count": v} for k, v in counts.most_common(limit)]

    years = Counter(
        str(row["date_uploaded"].year) for row in view if row["date_uploaded"]
    )
    months = Counter()
    for row in view:
        expires = expiry(row)
        if expires and 0 <= (expires - row["today"]).days <= 365:
            months[expires.strftime("%Y-%m")] += 1

    return {
        "summary": {
            "total_records": summary["total"],
            "in_current_view": len(view),
            "unique_registrations": len(latest),
            "duplicate_copies": sum(copies.values()) - len(copies),
            "expired": summary["expired"],
            "canceled": summary["canceled"],
        },
        "by_source": top("source"),
        "by_classification": top("classification"),
        "by_dosage_form": top("dosage_form"),
        "by_country": top("country_of_origin"),
        "uploads_per_year": [
            {"label": k, "count": v} for k, v in sorted(years.items())
        ],
        "expiring_soon": [{"label": k, "count": v} for k, v in sorted(months.items())],
    }
