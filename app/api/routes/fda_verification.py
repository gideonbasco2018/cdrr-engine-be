# app/api/routes/fda_verification.py

from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
import pandas as pd
import io
from datetime import datetime, date
from typing import Optional, List

from app.core.deps import get_current_active_user
from app.db.deps import DBSessionDep
from app.crud import fda_verification as crud
import json

router = APIRouter(
    prefix="/api/fda",
    tags=["FDA Verification"],
    dependencies=[Depends(get_current_active_user)],
)


# ==================== DOWNLOAD TEMPLATE ====================
@router.get("/download-template")
async def download_template():
    """
    Download Excel template for FDA drug registration upload
    """
    try:
        # Create sample data (reference_number first)
        sample_data = {
            "reference_number": ["REF-2024-001", "REF-2024-002"],
            "registration_number": ["DR-XYZ123456", "DR-ABC789012"],
            "generic_name": ["Paracetamol", "Ibuprofen"],
            "brand_name": ["Biogesic", "Advil"],
            "dosage_strength": ["500mg", "200mg"],
            "dosage_form": ["Tablet", "Tablet"],
            "classification": ["OTC", "OTC"],
            "packaging": ["Box of 10 tablets", "Bottle of 100 tablets"],
            "pharmacologic_category": ["Analgesic", "NSAID"],
            "manufacturer": ["Company A", "Company B"],
            "country_of_origin": ["Philippines", "USA"],
            "trader": ["Trader A", "Trader B"],
            "importer": ["Importer A", "Importer B"],
            "distributor": ["Distributor A", "Distributor B"],
            "app_type": ["New", "Renewal"],
            "issuance_date": ["2024-01-15", "2024-02-20"],
            "expiry_date": ["2029-01-15", "2029-02-20"],
        }

        # Create DataFrame
        df = pd.DataFrame(sample_data)

        # Create Excel file in memory
        output = io.BytesIO()
        with pd.ExcelWriter(output, engine="openpyxl") as writer:
            df.to_excel(writer, index=False, sheet_name="FDA Drug Registration")

            # Get the worksheet
            worksheet = writer.sheets["FDA Drug Registration"]

            # Set column widths (reference_number first)
            column_widths = {
                "A": 20,  # reference_number
                "B": 20,  # registration_number
                "C": 40,  # generic_name
                "D": 30,  # brand_name
                "E": 15,  # dosage_strength
                "F": 20,  # dosage_form
                "G": 15,  # classification
                "H": 40,  # packaging
                "I": 30,  # pharmacologic_category
                "J": 40,  # manufacturer
                "K": 20,  # country_of_origin
                "L": 40,  # trader
                "M": 40,  # importer
                "N": 40,  # distributor
                "O": 15,  # app_type
                "P": 15,  # issuance_date
                "Q": 15,  # expiry_date
            }
            for col, width in column_widths.items():
                worksheet.column_dimensions[col].width = width

        output.seek(0)

        # Return as downloadable file
        return StreamingResponse(
            output,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={
                "Content-Disposition": f"attachment; filename=FDA_Drug_Registration_Template_{datetime.now().strftime('%Y%m%d')}.xlsx"
            },
        )

    except Exception as e:
        raise HTTPException(
            status_code=500, detail=f"Failed to generate template: {str(e)}"
        )


# ==================== UPLOAD EXCEL ====================
@router.post("/upload-excel")
async def upload_excel(
    file: UploadFile = File(...),
    uploaded_by: Optional[str] = Query(None, description="Username of uploader"),
):
    """
    Upload Excel file with FDA drug registration data
    """
    # Validate file type
    if not file.filename.endswith((".xlsx", ".xls")):
        raise HTTPException(
            status_code=400,
            detail="Invalid file type. Please upload an Excel file (.xlsx or .xls)",
        )

    try:
        # Read Excel file
        contents = await file.read()

        # Force dosage_strength as string to preserve percentage format
        df = pd.read_excel(io.BytesIO(contents), dtype={"dosage_strength": str})

        # Validate required columns
        required_columns = ["registration_number"]
        missing_columns = [col for col in required_columns if col not in df.columns]
        if missing_columns:
            raise HTTPException(
                status_code=400,
                detail=f"Missing required columns: {', '.join(missing_columns)}",
            )

        # Remove empty rows
        df = df.dropna(subset=["registration_number"])

        if len(df) == 0:
            raise HTTPException(
                status_code=400, detail="No valid data found in Excel file"
            )

        # Prepare data for bulk insert
        drugs_data = []
        for index, row in df.iterrows():
            # ================== FIX PERCENTAGE ISSUE ==================
            raw_val = row.get("dosage_strength")

            dosage_strength = None
            if pd.notna(raw_val):
                dosage_strength = str(raw_val).strip()

                # If Excel still converted to decimal (0.7), convert back to percentage
                if "%" not in dosage_strength:
                    try:
                        num_val = float(dosage_strength)
                        if 0 < num_val <= 1:
                            dosage_strength = f"{num_val * 100:g}%"
                    except ValueError:
                        pass  # Keep original string

            data = {
                "reference_number": (
                    str(row.get("reference_number", ""))
                    if pd.notna(row.get("reference_number"))
                    else None
                ),
                "registration_number": str(row.get("registration_number", "")).strip(),
                "generic_name": (
                    str(row.get("generic_name", ""))
                    if pd.notna(row.get("generic_name"))
                    else None
                ),
                "brand_name": (
                    str(row.get("brand_name", ""))
                    if pd.notna(row.get("brand_name"))
                    else None
                ),
                "dosage_strength": dosage_strength,
                "dosage_form": (
                    str(row.get("dosage_form", ""))
                    if pd.notna(row.get("dosage_form"))
                    else None
                ),
                "classification": (
                    str(row.get("classification", ""))
                    if pd.notna(row.get("classification"))
                    else None
                ),
                "packaging": (
                    str(row.get("packaging", ""))
                    if pd.notna(row.get("packaging"))
                    else None
                ),
                "pharmacologic_category": (
                    str(row.get("pharmacologic_category", ""))
                    if pd.notna(row.get("pharmacologic_category"))
                    else None
                ),
                "manufacturer": (
                    str(row.get("manufacturer", ""))
                    if pd.notna(row.get("manufacturer"))
                    else None
                ),
                "country_of_origin": (
                    str(row.get("country_of_origin", ""))
                    if pd.notna(row.get("country_of_origin"))
                    else None
                ),
                "trader": (
                    str(row.get("trader", "")) if pd.notna(row.get("trader")) else None
                ),
                "importer": (
                    str(row.get("importer", ""))
                    if pd.notna(row.get("importer"))
                    else None
                ),
                "distributor": (
                    str(row.get("distributor", ""))
                    if pd.notna(row.get("distributor"))
                    else None
                ),
                "app_type": (
                    str(row.get("app_type", ""))
                    if pd.notna(row.get("app_type"))
                    else None
                ),
                "issuance_date": (
                    row.get("issuance_date")
                    if pd.notna(row.get("issuance_date"))
                    else None
                ),
                "expiry_date": (
                    row.get("expiry_date") if pd.notna(row.get("expiry_date")) else None
                ),
                "uploaded_by": uploaded_by,
            }

            # Convert dates if needed
            if data["issuance_date"] and isinstance(data["issuance_date"], str):
                data["issuance_date"] = datetime.strptime(
                    data["issuance_date"], "%Y-%m-%d"
                ).date()
            if data["expiry_date"] and isinstance(data["expiry_date"], str):
                data["expiry_date"] = datetime.strptime(
                    data["expiry_date"], "%Y-%m-%d"
                ).date()

            drugs_data.append(data)

        # Call CRUD function
        result = crud.bulk_create_drugs(drugs_data)

        return {
            "status": "success" if result["failed"] == 0 else "partial_success",
            "message": f"Upload completed. {result['successful']} records inserted, {result['failed']} failed.",
            "total_rows": len(df),
            "successful": result["successful"],
            "failed": result["failed"],
            "errors": result["errors"],
        }

    except pd.errors.EmptyDataError:
        raise HTTPException(status_code=400, detail="Excel file is empty")
    except Exception as e:
        raise HTTPException(
            status_code=500, detail=f"Failed to process Excel file: {str(e)}"
        )


def get_drug_filters(
    search: Optional[str] = Query(None),
    include_canceled: bool = Query(False),
    expired_only: bool = Query(False),
    duplicates_only: bool = Query(False),
    hide_duplicates: bool = Query(False),
    uploaded_by: Optional[str] = Query(None),
    date_uploaded_from: Optional[date] = Query(None),
    date_uploaded_to: Optional[date] = Query(None),
    sort_by: Optional[str] = Query(None),
    sort_order: str = Query("desc"),
    column_filters: Optional[str] = Query(None),
    hide_canceled: bool = Query(True),
    hide_expired: bool = Query(False),
) -> dict:
    parsed = None
    if column_filters:
        try:
            value = json.loads(column_filters)
            parsed = value if isinstance(value, dict) else None
        except json.JSONDecodeError:
            parsed = None

    return {
        "search": search,
        "include_canceled": include_canceled,
        "expired_only": expired_only,
        "duplicates_only": duplicates_only,
        "hide_duplicates": hide_duplicates,
        "uploaded_by": uploaded_by,
        "date_uploaded_from": date_uploaded_from,
        "date_uploaded_to": date_uploaded_to,
        "sort_by": sort_by,
        "sort_order": sort_order,
        "column_filters": parsed,
        "hide_canceled": hide_canceled,
        "hide_expired": hide_expired,
    }


# ==================== GET ALL DRUGS ====================
@router.get("/drugs")
def get_all_drugs(
    page: int = Query(1, ge=1, description="Page number"),
    page_size: int = Query(100, ge=1, le=100, description="Items per page"),
    filters: dict = Depends(get_drug_filters),
):
    """
    Get FDA drug registrations with pagination and filters
    """
    try:
        result = crud.get_all_drugs(page=page, page_size=page_size, **filters)

        return {
            "status": "success",
            "data": result["drugs"],
            "pagination": {
                "page": result["page"],
                "page_size": result["page_size"],
                "total": result["total"],
                "total_pages": result["total_pages"],
                "has_next": result["has_next"],
                "has_prev": result["has_prev"],
            },
        }

    except Exception as e:
        raise HTTPException(
            status_code=500, detail=f"Failed to retrieve drugs: {str(e)}"
        )


# ==================== EXPORT DRUGS TO EXCEL ====================
# ⚠️ IMPORTANT: This route MUST come BEFORE /drugs/{drug_id}
@router.get("/drugs/export")
def export_drugs_to_excel(filters: dict = Depends(get_drug_filters)):
    """
    Export all FDA drug registrations matching the active filters
    """
    try:
        result = crud.export_all_drugs(**filters)

        drugs_data = result.get("drugs", [])

        if not drugs_data:
            raise HTTPException(status_code=404, detail="No data found to export")

        # Convert to DataFrame
        df = pd.DataFrame(drugs_data)

        # Reorder columns for better readability (reference_number first)
        column_order = [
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
            "is_canceled",
            "canceled_by",
            "date_canceled",
            "date_modified",
        ]

        # Only include columns that exist in the dataframe
        available_columns = [col for col in column_order if col in df.columns]
        df = df[available_columns]

        # Create Excel file in memory
        output = io.BytesIO()
        with pd.ExcelWriter(output, engine="openpyxl") as writer:
            df.to_excel(writer, index=False, sheet_name="FDA Drug Registrations")

            # Get the worksheet
            worksheet = writer.sheets["FDA Drug Registrations"]

            # Set column widths (reference_number first)
            column_widths = {
                "A": 10,  # id
                "B": 20,  # reference_number
                "C": 20,  # registration_number
                "D": 40,  # generic_name
                "E": 30,  # brand_name
                "F": 15,  # dosage_strength
                "G": 20,  # dosage_form
                "H": 15,  # classification
                "I": 40,  # packaging
                "J": 30,  # pharmacologic_category
                "K": 40,  # manufacturer
                "L": 20,  # country_of_origin
                "M": 40,  # trader
                "N": 40,  # importer
                "O": 40,  # distributor
                "P": 15,  # app_type
                "Q": 15,  # issuance_date
                "R": 15,  # expiry_date
                "S": 20,  # uploaded_by
                "T": 20,  # date_uploaded
                "U": 12,  # is_canceled
                "V": 20,  # canceled_by
                "W": 20,  # date_canceled
                "X": 20,  # date_modified
            }

            for col_letter, width in column_widths.items():
                worksheet.column_dimensions[col_letter].width = width

            # Style header row
            from openpyxl.styles import Font, PatternFill

            header_fill = PatternFill(
                start_color="4CAF50", end_color="4CAF50", fill_type="solid"
            )
            header_font = Font(bold=True, color="FFFFFF")

            for cell in worksheet[1]:
                cell.fill = header_fill
                cell.font = header_font

        output.seek(0)

        # Return as downloadable file
        filename = f"FDA_Drugs_Export_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx"

        return StreamingResponse(
            output,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f"attachment; filename={filename}"},
        )

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to export drugs: {str(e)}")


# ==================== GET DRUG BY ID ====================
@router.get("/drugs/{drug_id}")
async def get_drug_by_id(drug_id: int):
    """
    Get a specific FDA drug registration by ID
    """
    try:
        drug = crud.get_drug_by_id(drug_id)

        if not drug:
            raise HTTPException(
                status_code=404, detail=f"Drug registration with ID {drug_id} not found"
            )

        return {"status": "success", "data": drug}

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=500, detail=f"Failed to retrieve drug: {str(e)}"
        )


@router.get("/drugs/{drug_id}/audit-logs")
def get_drug_audit_logs(
    drug_id: int, source: str = Query("manual", pattern="^(manual|eservices)$")
):
    return {"status": "success", "data": crud.get_drug_audit_logs(drug_id, source)}


# ==================== VERIFY REGISTRATION NUMBER ====================
@router.get("/verify/{registration_number}")
async def verify_registration(registration_number: str):
    """
    Verify if a registration number exists and is valid
    """
    try:
        result = crud.verify_registration(registration_number)

        if not result["found"]:
            return {
                "status": "not_found",
                "message": "Registration number not found",
                "is_valid": False,
                "data": None,
            }

        return {
            "status": "found",
            "message": (
                "Registration number is valid"
                if result["is_valid"]
                else "Registration number is expired or canceled"
            ),
            "is_valid": result["is_valid"],
            "data": result["data"],
        }

    except Exception as e:
        raise HTTPException(
            status_code=500, detail=f"Failed to verify registration: {str(e)}"
        )


class FdaVerificationUpdateRequest(BaseModel):
    id: Optional[int] = None
    is_canceled: Optional[str] = None
    canceled_by: Optional[str] = None
    issuance_date: Optional[date] = None
    expiry_date: Optional[date] = None
    date_created: Optional[datetime] = None
    date_modified: Optional[datetime] = None
    registration_number: Optional[str] = None
    reference_number: Optional[str] = None


# ==================== UPDATE REGISTRATION STATUS (NEW) ====================
@router.put("/update-registration/{registration_id}")
async def update_registration_verification(
    registration_id: int,
    update_data: FdaVerificationUpdateRequest,
    current_user=Depends(get_current_active_user),
):
    """
    Updates a registration record by its primary key (id).
    All 9 fields below are optional — send only what changed:
    id, is_canceled, canceled_by, issuance_date, expiry_date,
    date_created, date_modified, registration_number, reference_number.
    """
    try:
        result = crud.update_registration_status(
            registration_id,
            update_data.model_dump(exclude_unset=True),
            current_user.username,
        )

        if not result["success"]:
            raise HTTPException(
                status_code=404 if result["error"] == "Registration not found" else 400,
                detail=result["error"],
            )

        return {"status": "success", "message": result["message"]}

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=500, detail=f"Failed to update registration: {str(e)}"
        )


# ==================== UPDATE DRUG ====================
class ChangeReason(BaseModel):
    reason: str = Field("", max_length=255)
    remarks: Optional[str] = None


@router.put("/drugs/{drug_id}")
def update_drug(
    drug_id: int,
    update_data: dict,
    current_user=Depends(get_current_active_user),
):
    reason = str(update_data.pop("reason", "") or "").strip()
    remarks = str(update_data.pop("remarks", "") or "").strip() or None
    if not reason or len(reason) > 255:
        raise HTTPException(
            status_code=400, detail="Reason is required (max 255 characters)"
        )

    result = crud.update_drug(
        drug_id, update_data, current_user.username, reason, remarks
    )
    if not result["success"]:
        raise HTTPException(
            status_code=404 if result["error"] == "Drug not found" else 400,
            detail=result["error"],
        )
    return {"status": "success", "message": result["message"]}


# ==================== CANCEL DRUG REGISTRATION ====================
@router.put("/drugs/{drug_id}/cancel")
def cancel_drug(
    drug_id: int,
    payload: ChangeReason,
    current_user=Depends(get_current_active_user),
):
    reason = payload.reason.strip()
    if not reason:
        raise HTTPException(status_code=400, detail="Reason is required")

    result = crud.cancel_drug(
        drug_id, current_user.username, reason, (payload.remarks or "").strip() or None
    )
    if not result["success"]:
        raise HTTPException(
            status_code=404 if result["error"] == "Drug not found" else 400,
            detail=result["error"],
        )
    return {"status": "success", "message": result["message"]}


# ==================== RESTORE CANCELED DRUG ====================
@router.put("/drugs/{drug_id}/restore")
def restore_drug(
    drug_id: int,
    payload: ChangeReason,
    current_user=Depends(get_current_active_user),
):
    result = crud.restore_drug(
        drug_id,
        current_user.username,
        payload.reason.strip() or None,
        (payload.remarks or "").strip() or None,
    )
    if not result["success"]:
        raise HTTPException(
            status_code=404 if result["error"] == "Drug not found" else 400,
            detail=result["error"],
        )
    return {"status": "success", "message": result["message"]}


class BulkFromDTNsRequest(BaseModel):
    dtn_list: List[int]
    uploaded_by: Optional[str] = None


# ==================== BULK INSERT FROM DTNs (END TASK FLOW) ====================
@router.post("/drugs/from-dtns")
async def bulk_create_from_dtns(payload: BulkFromDTNsRequest):
    """
    Bulk insert FDA drug registrations from existing main_db DTN records.
    Triggered during End Task — no Excel upload needed.
    Data is sourced directly from main_db and inserted into fda_drug_registrations.

    Body:
        dtn_list   : list of DB_DTN values (e.g. [20210915110410, 20210915110411])
        uploaded_by: username of the user who confirmed End Task
    """
    if not payload.dtn_list:
        raise HTTPException(status_code=400, detail="dtn_list must not be empty")

    try:
        result = crud.bulk_create_drugs_from_dtns(
            dtn_list=payload.dtn_list, uploaded_by=payload.uploaded_by
        )

        total = len(payload.dtn_list)
        has_failures = result["failed"] > 0 or result["skipped"] > 0

        return {
            "status": "success" if not has_failures else "partial_success",
            "message": (
                f"Completed. {result['successful']} inserted, "
                f"{result['failed']} failed, "
                f"{result['skipped']} skipped."
            ),
            "total_dtns": total,
            "successful": result["successful"],
            "failed": result["failed"],
            "skipped": result["skipped"],
            "errors": result["errors"],
        }

    except Exception as e:
        raise HTTPException(
            status_code=500, detail=f"Failed to process DTN records: {str(e)}"
        )


# ==================== ESERVICES DRUG PRODUCTS ====================
@router.get("/eservices/drugs")
def get_eservices_drugs(
    page: int = Query(1, ge=1),
    page_size: int = Query(100, ge=1, le=100),
    ignore_format: bool = Query(True),
    filters: dict = Depends(get_drug_filters),
):
    result = crud.get_eservices_drugs(
        page=page, page_size=page_size, ignore_format=ignore_format, **filters
    )
    drugs = result.pop("drugs")
    return {"status": "success", "data": drugs, "pagination": result}


@router.get("/eservices/stats")
def get_eservices_stats(ignore_format: bool = Query(True)):
    return {"status": "success", "data": crud.get_eservices_stats(ignore_format)}


# ==================== EXPORT ESERVICES TO EXCEL ====================
@router.get("/eservices/export")
def export_eservices_drugs(
    ignore_format: bool = Query(True),
    filters: dict = Depends(get_drug_filters),
):
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE

    result = crud.get_eservices_drugs(
        page=1, page_size=1_000_000, ignore_format=ignore_format, **filters
    )
    if not result["drugs"]:
        raise HTTPException(status_code=404, detail="No data found to export")

    columns = {
        "registration_number": "registration_number",
        "generic_name": "generic_name",
        "brand_name": "brand_name",
        "dosage_strength": "dosage_strength",
        "dosage_form": "dosage_form",
        "classification": "classification",
        "packaging": "packaging",
        "pharmacologic_category": "pharmacologic_category",
        "manufacturer": "manufacturer",
        "country_of_origin": "country_of_origin",
        "trader": "trader",
        "importer": "importer",
        "distributor": "distributor",
        "app_type": "app_type",
        "prod_info": "prod_info",
        "issuance_date": "issuance_date",
        "expiry_date": "expiry_date",
        "uploaded_by": "published_by",
        "date_uploaded": "published_date",
        "is_canceled": "is_canceled",
        "date_modified": "date_modified",
    }
    rows = [
        {
            header: (
                ILLEGAL_CHARACTERS_RE.sub("", drug[key])
                if isinstance(drug[key], str)
                else drug[key]
            )
            for key, header in columns.items()
        }
        for drug in result["drugs"]
    ]

    output = io.BytesIO()
    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        pd.DataFrame(rows).to_excel(writer, index=False, sheet_name="EServices")
        worksheet = writer.sheets["EServices"]
        for cell in worksheet[1]:
            worksheet.column_dimensions[cell.column_letter].width = 25
    output.seek(0)

    filename = f"EServices_Export_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx"
    return StreamingResponse(
        output,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


# ==================== COMBINED DRUGS ====================
@router.get("/all/drugs")
def get_combined_drugs(
    page: int = Query(1, ge=1),
    page_size: int = Query(100, ge=1, le=100),
    ignore_format: bool = Query(True),
    filters: dict = Depends(get_drug_filters),
):
    result = crud.get_combined_drugs(
        page=page, page_size=page_size, ignore_format=ignore_format, **filters
    )
    drugs = result.pop("drugs")
    return {"status": "success", "data": drugs, "pagination": result}


@router.get("/all/export")
def export_combined_drugs(
    ignore_format: bool = Query(True),
    filters: dict = Depends(get_drug_filters),
):
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE

    result = crud.get_combined_drugs(
        page=1, page_size=1_000_000, ignore_format=ignore_format, **filters
    )
    if not result["drugs"]:
        raise HTTPException(status_code=404, detail="No data found to export")

    rows = [
        {
            key: (
                ILLEGAL_CHARACTERS_RE.sub("", value)
                if isinstance(value, str)
                else value
            )
            for key, value in drug.items()
            if key not in ("id", "uid")
        }
        for drug in result["drugs"]
    ]

    output = io.BytesIO()
    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        pd.DataFrame(rows).to_excel(writer, index=False, sheet_name="All Drugs")
    output.seek(0)

    filename = f"All_Drugs_Export_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx"
    return StreamingResponse(
        output,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


# ==================== ANALYTICS ====================
@router.get("/analytics")
def get_drug_analytics(
    source: str = Query("combined"),
    hide_duplicates: bool = Query(True),
    hide_canceled: bool = Query(True),
    hide_expired: bool = Query(True),
):
    data = crud.get_drug_analytics(source, hide_duplicates, hide_canceled, hide_expired)
    return {"status": "success", "data": data}
