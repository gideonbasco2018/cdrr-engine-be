# app/api/routes/priority_meds.py

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session
from typing import List, Literal, Optional

from app.db.session import get_db
from app.core.deps import get_current_active_user
from app.models.user import User

import app.crud.priority_meds as crud
from app.schemas.priority_meds import (
    PharmaCategoryBreakdownResponse,
    VaccineBreakdownResponse,
    PriorityMedRecord,
    PriorityMedRecordsResponse,
    PriorityMedGenericName,
    PriorityMedGenericNamesResponse,
)

router = APIRouter(
    prefix="/api/monitoring/priority-meds",
    tags=["Priority Meds Monitoring"],
)

PriorityProgram = Literal[
    "cancer", "rare-disease", "flu-vaccines", "pneumococcal", "tb-meds", "hiv-meds"
]


def _as_str(value):
    return None if value is None else str(value)


def _type_response(items):
    grand_total = sum(item.total_pending for item in items)
    return PharmaCategoryBreakdownResponse(items=items, grand_total=grand_total)


def _count_response(items):
    grand_total = sum(item.total_count for item in items)
    return VaccineBreakdownResponse(items=items, grand_total=grand_total)


@router.get("/cancer", response_model=PharmaCategoryBreakdownResponse)
def cancer_meds_breakdown(
    entry_types: Optional[List[str]] = Query(None),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db),
):
    return _type_response(crud.get_cancer_meds_breakdown(db, entry_types))


@router.get("/rare-disease", response_model=PharmaCategoryBreakdownResponse)
def rare_disease_breakdown(
    entry_types: Optional[List[str]] = Query(None),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db),
):
    return _type_response(crud.get_rare_disease_breakdown(db, entry_types))


@router.get("/flu-vaccines", response_model=VaccineBreakdownResponse)
def flu_vaccine_breakdown(
    entry_types: Optional[List[str]] = Query(None),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db),
):
    return _count_response(crud.get_flu_vaccine_breakdown(db, entry_types))


@router.get("/pneumococcal", response_model=VaccineBreakdownResponse)
def pneumococcal_breakdown(
    entry_types: Optional[List[str]] = Query(None),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db),
):
    return _count_response(crud.get_pneumococcal_breakdown(db, entry_types))


@router.get("/tb-meds", response_model=VaccineBreakdownResponse)
def tb_meds_breakdown(
    entry_types: Optional[List[str]] = Query(None),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db),
):
    return _count_response(crud.get_tb_meds_breakdown(db, entry_types))


@router.get("/hiv-meds", response_model=VaccineBreakdownResponse)
def hiv_meds_breakdown(
    entry_types: Optional[List[str]] = Query(None),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db),
):
    return _count_response(crud.get_hiv_meds_breakdown(db, entry_types))


@router.get("/records/generic-names", response_model=PriorityMedGenericNamesResponse)
def priority_med_generic_names(
    program: PriorityProgram = Query(...),
    entry_types: Optional[List[str]] = Query(None),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db),
):
    rows = crud.get_priority_med_generic_names(
        db, program=program, entry_types=entry_types
    )
    return PriorityMedGenericNamesResponse(
        data=[PriorityMedGenericName(name=r.name, count=r.count) for r in rows]
    )


@router.get("/records", response_model=PriorityMedRecordsResponse)
def priority_med_records(
    program: PriorityProgram = Query(...),
    search: Optional[str] = Query(None),
    generic_names: Optional[List[str]] = Query(None),
    entry_types: Optional[List[str]] = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=500),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db),
):
    rows, total = crud.get_priority_med_records(
        db,
        program=program,
        search=search,
        generic_names=generic_names,
        entry_types=entry_types,
        page=page,
        page_size=page_size,
    )
    data = [
        PriorityMedRecord(
            db_id=_as_str(r.db_id),
            dtn=_as_str(r.dtn),
            generic_name=r.generic_name,
            brand_name=r.brand_name,
        )
        for r in rows
    ]
    return PriorityMedRecordsResponse(data=data, total=total)
