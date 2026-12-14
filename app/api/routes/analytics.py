# app/api/routes/analytics.py

from datetime import date
from typing import List
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.core.deps import get_current_active_user
from app.models.user import User
from app.schemas.analytics import (
    AnalyticsSummaryResponse,
    AnalyticsTrendResponse,
    AnalyticsClassificationResponse,
    AnalyticsYearSummaryResponse,
    AnalyticsTopDrugsResponse,
    AnalyticsTopCountriesResponse,
    AnalyticsAvailableYearsResponse,
    AnalyticsFRPTATResponse,
    AnalyticsFRPTATOutlierResponse,
    CountryYearTrendResponse,
)
from app.crud import analytics as crud_analytics
from app.crud import top_companies as crud_top_companies
from app.crud import fastest_processing as crud_fastest
from app.crud import company_monitoring as crud_company_monitoring
from app.crud import evaluator_monitoring as crud_evaluator_monitoring
from app.crud import generic_monitoring as crud_generic_monitoring
from app.crud import drug_monitoring as crud_drug_monitoring
from app.crud import hiring_impact as crud_hiring_impact
from app.crud import current_users as crud_current_users

router = APIRouter(
    prefix="/api/analytics",
    tags=["Analytics"],
    dependencies=[Depends(get_current_active_user)],
)


def require_evaluator_monitoring_access(
    current_user: User = Depends(get_current_active_user),
) -> User:
    """User Insights is open only to the groups listed in the crud file."""
    group_ids = {g.id for g in current_user.groups}
    if not group_ids & crud_evaluator_monitoring.ALLOWED_GROUP_IDS:
        raise HTTPException(status_code=403, detail="Not allowed to view User Insights")
    return current_user


@router.get("/available-years", response_model=AnalyticsAvailableYearsResponse)
def get_available_years(db: Session = Depends(get_db)):
    years = crud_analytics.get_analytics_available_years(db)
    return {"years": years}


@router.get("/summary", response_model=AnalyticsSummaryResponse)
def get_summary(
    year: str = Query("All"),
    month: str = Query("All"),
    prescription: str = Query("All"),
    entry_types: str = Query(
        None, description="Pipe-separated entry types; __NONE__ = blank"
    ),
    db: Session = Depends(get_db),
):
    return crud_analytics.get_analytics_summary(
        db,
        year=year,
        month=month,
        prescription=prescription,
        entry_types=entry_types,
    )


@router.get("/summary/records")
def get_summary_records(
    year: str = Query("All"),
    month: str = Query("All"),
    prescription: str = Query("All"),
    doc: str = Query("cpr", description="cpr|lod"),
    expiry: str = Query("all", description="all|expired|not_expired|none"),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    search: str = Query(None, description="Filter by DTN"),
    status: str = Query(None, description="Normalized DB_APP_STATUS, or __NONE__"),
    doc_type: str = Query(None, description="Normalized doc type, or __NONE__"),
    entry_types: str = Query(
        None, description="Pipe-separated entry types; __NONE__ = blank"
    ),
    completed_only: bool = Query(False, description="Only COMPLETED applications"),
    received_from: date = Query(None),
    received_to: date = Query(None),
    released_from: date = Query(None),
    released_to: date = Query(None),
    db: Session = Depends(get_db),
):
    return crud_analytics.get_analytics_summary_records(
        db,
        year=year,
        month=month,
        prescription=prescription,
        doc=doc,
        expiry=expiry,
        page=page,
        page_size=page_size,
        search=search,
        status=status,
        doc_type=doc_type,
        entry_types=entry_types,
        completed_only=completed_only,
        received_from=received_from,
        received_to=received_to,
        released_from=released_from,
        released_to=released_to,
    )


@router.get("/trend", response_model=AnalyticsTrendResponse)
def get_trend(
    year: str = Query("All"),
    month: str = Query("All"),
    prescription: str = Query("All"),
    db: Session = Depends(get_db),
):
    data = crud_analytics.get_analytics_trend(
        db, year=year, month=month, prescription=prescription
    )
    return {"data": data}


@router.get("/trend/received-released")
def get_trend_received_released(
    years: List[int] = Query(None, description="One or more years; empty = all"),
    month: str = Query("All"),
    prescription: str = Query("All"),
    group_by: str = Query("auto", description="auto|month|year"),
    entry_types: str = Query(
        None, description="Pipe-separated entry types; __NONE__ = blank"
    ),
    db: Session = Depends(get_db),
):
    return crud_analytics.get_analytics_received_released_trend(
        db,
        years=years,
        month=month,
        prescription=prescription,
        group_by=group_by,
        entry_types=entry_types,
    )


@router.get("/trend/records")
def get_trend_records(
    years: List[int] = Query(None, description="One or more years; empty = all"),
    month: str = Query("All"),
    prescription: str = Query("All"),
    kind: str = Query(
        "received",
        description="received|released|received_released|received_in_progress|received_other",
    ),
    bucket: int = Query(None, description="clicked month (one year selected) or year"),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    search: str = Query(None, description="Filter by DTN"),
    status: str = Query(None, description="Normalized DB_APP_STATUS, or __NONE__"),
    doc_type: str = Query(None, description="Normalized doc type, or __NONE__"),
    entry_types: str = Query(
        None, description="Pipe-separated entry types; __NONE__ = blank"
    ),
    app_types: str = Query(
        None, description="Pipe-separated application types; __NONE__ = blank"
    ),
    classification: str = Query(None, description="Product class, or __NONE__"),
    received_from: date = Query(None),
    received_to: date = Query(None),
    released_from: date = Query(None),
    released_to: date = Query(None),
    db: Session = Depends(get_db),
):
    return crud_analytics.get_analytics_trend_records(
        db,
        years=years,
        month=month,
        prescription=prescription,
        kind=kind,
        bucket=bucket,
        page=page,
        page_size=page_size,
        search=search,
        status=status,
        doc_type=doc_type,
        entry_types=entry_types,
        app_types=app_types,
        classification=classification,
        received_from=received_from,
        received_to=received_to,
        released_from=released_from,
        released_to=released_to,
    )


@router.get("/trend/timeline")
def get_trend_timeline(
    years: List[int] = Query(None, description="One or more years; empty = all"),
    month: str = Query("All"),
    prescription: str = Query("All"),
    kind: str = Query(
        "received",
        description="received|released|received_released|received_in_progress|received_other",
    ),
    bucket: int = Query(None, description="clicked month (one year selected) or year"),
    group_by: str = Query("year", description="year|month|day"),
    bucket_year: int = Query(None, ge=2000, le=2100),
    bucket_month: int = Query(None, ge=1, le=12),
    basis: str = Query(None, description="received|released"),
    search: str = Query(None, description="Filter by DTN"),
    status: str = Query(None),
    doc_type: str = Query(None),
    entry_types: str = Query(
        None, description="Pipe-separated entry types; __NONE__ = blank"
    ),
    app_types: str = Query(
        None, description="Pipe-separated application types; __NONE__ = blank"
    ),
    classification: str = Query(None, description="Product class, or __NONE__"),
    db: Session = Depends(get_db),
):
    return crud_analytics.get_analytics_trend_timeline(
        db,
        years=years,
        month=month,
        prescription=prescription,
        kind=kind,
        bucket=bucket,
        group_by=group_by,
        bucket_year=bucket_year,
        bucket_month=bucket_month,
        basis=basis,
        search=search,
        status=status,
        doc_type=doc_type,
        entry_types=entry_types,
        app_types=app_types,
        classification=classification,
    )


@router.get("/by-classification", response_model=AnalyticsClassificationResponse)
def get_by_classification(
    year: str = Query("All"),
    month: str = Query("All"),
    prescription: str = Query("All"),
    status: str = Query("all", description="all|completed|in_progress"),
    db: Session = Depends(get_db),
):
    data, doc_types = crud_analytics.get_analytics_by_classification(
        db, year=year, month=month, prescription=prescription, status=status
    )
    return {"data": data, "doc_types": doc_types}


@router.get("/by-classification/records")
def get_by_classification_records(
    year: str = Query("All"),
    month: str = Query("All"),
    prescription: str = Query("All"),
    classification: str = Query(None, description="Class name; empty = all classes"),
    tab: str = Query("completed", description="completed|in_progress"),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    search: str = Query(None, description="Filter by DTN"),
    status: str = Query(None, description="Normalized DB_APP_STATUS, or __NONE__"),
    doc_type: str = Query(None, description="Normalized doc type, or __NONE__"),
    entry_types: str = Query(
        None, description="Pipe-separated entry types; __NONE__ = blank"
    ),
    received_from: date = Query(None),
    received_to: date = Query(None),
    released_from: date = Query(None),
    released_to: date = Query(None),
    db: Session = Depends(get_db),
):
    return crud_analytics.get_analytics_classification_records(
        db,
        year=year,
        month=month,
        prescription=prescription,
        classification=classification,
        tab=tab,
        page=page,
        page_size=page_size,
        search=search,
        status=status,
        doc_type=doc_type,
        entry_types=entry_types,
        received_from=received_from,
        received_to=received_to,
        released_from=released_from,
        released_to=released_to,
    )


@router.get("/by-classification/trend")
def get_by_classification_trend(
    year: str = Query("All"),
    month: str = Query("All"),
    prescription: str = Query("All"),
    classification: str = Query(None, description="Class name; empty = all classes"),
    tab: str = Query("completed", description="completed|in_progress"),
    group_by: str = Query("year", description="year|month"),
    bucket_year: int = Query(None, ge=2000, le=2100, description="needed for month"),
    basis: str = Query("received", description="received|released"),
    search: str = Query(None, description="Filter by DTN"),
    status: str = Query(None),
    doc_type: str = Query(None),
    entry_types: str = Query(
        None, description="Pipe-separated entry types; __NONE__ = blank"
    ),
    db: Session = Depends(get_db),
):
    return crud_analytics.get_analytics_classification_trend(
        db,
        year=year,
        month=month,
        prescription=prescription,
        classification=classification,
        tab=tab,
        group_by=group_by,
        bucket_year=bucket_year,
        basis=basis,
        search=search,
        status=status,
        doc_type=doc_type,
        entry_types=entry_types,
    )


@router.get("/year-summary", response_model=AnalyticsYearSummaryResponse)
def get_year_summary(
    basis: str = Query("released", description="released|received"),
    entry_types: str = Query(
        None, description="Pipe-separated entry types; __NONE__ = blank"
    ),
    db: Session = Depends(get_db),
):
    data = crud_analytics.get_analytics_year_summary(
        db, basis=basis, entry_types=entry_types
    )
    return {"data": data}


@router.get("/entry-types")
def get_entry_types(db: Session = Depends(get_db)):
    return {"data": crud_analytics.get_analytics_entry_type_options(db)}


@router.get("/year-summary/records")
def get_year_summary_records(
    year: str = Query(..., description="Year (2000-2100) or 'nodate'"),
    kind: str = Query("released", description="received|in_progress|released"),
    basis: str = Query("released", description="released|received"),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    search: str = Query(None, description="Filter by DTN"),
    status: str = Query(None, description="Normalized DB_APP_STATUS, or __NONE__"),
    doc_type: str = Query(None, description="Normalized doc type, or __NONE__"),
    entry_types: str = Query(
        None, description="Pipe-separated entry types; __NONE__ = blank"
    ),
    app_types: str = Query(
        None, description="Pipe-separated application types; __NONE__ = blank"
    ),
    received_from: date = Query(None),
    received_to: date = Query(None),
    released_from: date = Query(None),
    released_to: date = Query(None),
    db: Session = Depends(get_db),
):
    return crud_analytics.get_analytics_year_records(
        db,
        year=year,
        kind=kind,
        basis=basis,
        page=page,
        page_size=page_size,
        search=search,
        status=status,
        doc_type=doc_type,
        entry_types=entry_types,
        app_types=app_types,
        received_from=received_from,
        received_to=received_to,
        released_from=released_from,
        released_to=released_to,
    )


@router.get("/in-progress-as-of")
def get_in_progress_as_of(
    year: int = Query(..., ge=2000, le=2100),
    date_a: date = Query(..., description="Baseline date"),
    date_b: date = Query(..., description="Compare date"),
    db: Session = Depends(get_db),
):
    if date_a > date_b:
        raise HTTPException(
            status_code=400, detail="date_a must be on or before date_b"
        )
    return crud_analytics.get_analytics_in_progress_as_of(
        db, year=year, date_a=date_a, date_b=date_b
    )


@router.get("/in-progress-as-of/daily")
def get_in_progress_daily_reduction(
    year: int = Query(..., ge=2000, le=2100),
    date_a: date = Query(..., description="Baseline date (excluded)"),
    date_b: date = Query(..., description="Compare date (included)"),
    db: Session = Depends(get_db),
):
    if date_a > date_b:
        raise HTTPException(
            status_code=400, detail="date_a must be on or before date_b"
        )
    return crud_analytics.get_analytics_in_progress_daily_reduction(
        db, year=year, date_a=date_a, date_b=date_b
    )


@router.get("/in-progress-as-of/day")
def get_in_progress_day_summary(
    year: int = Query(..., ge=2000, le=2100),
    day: date = Query(..., description="The day to break down"),
    db: Session = Depends(get_db),
):
    return crud_analytics.get_analytics_in_progress_day_summary(db, year=year, day=day)


@router.get("/data-quality")
def get_data_quality(db: Session = Depends(get_db)):
    return {"data": crud_analytics.get_analytics_data_quality(db)}


@router.get("/data-quality/records")
def get_data_quality_records(
    year: str = Query("all", description="all | nodate | 2024 ..."),
    issue: str = Query(
        "incomplete",
        description="incomplete|missing_received|missing_released|missing_doc|missing_timeline|complete",
    ),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    search: str = Query(None, description="Filter by DTN"),
    status: str = Query(None),
    doc_type: str = Query(None),
    entry_types: str = Query(
        None, description="Pipe-separated entry types; __NONE__ = blank"
    ),
    received_from: date = Query(None),
    received_to: date = Query(None),
    released_from: date = Query(None),
    released_to: date = Query(None),
    db: Session = Depends(get_db),
):
    return crud_analytics.get_analytics_quality_records(
        db,
        year=year,
        issue=issue,
        page=page,
        page_size=page_size,
        search=search,
        status=status,
        doc_type=doc_type,
        entry_types=entry_types,
        received_from=received_from,
        received_to=received_to,
        released_from=released_from,
        released_to=released_to,
    )


@router.get("/top-companies")
def get_top_companies(
    year: int = Query(..., ge=2000, le=2100),
    month: str = Query("All", description="All or 1-12"),
    top: int = Query(10, ge=1, le=100),
    prescription: str = Query("All"),
    basis: str = Query("received", description="received|released"),
    db: Session = Depends(get_db),
):
    return crud_top_companies.get_top_companies(
        db,
        year=year,
        month=month,
        top=top,
        prescription=prescription,
        basis=basis,
    )


@router.get("/top-companies/records")
def get_top_company_records(
    year: int = Query(..., ge=2000, le=2100),
    month: str = Query("All"),
    prescription: str = Query("All"),
    basis: str = Query("received"),
    company: str = Query(...),
    user_id: str = Query(None, description="evaluator id, 'none' = Unassigned"),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    search: str = Query(None),
    status: str = Query(None),
    doc_type: str = Query(None),
    db: Session = Depends(get_db),
):
    return crud_top_companies.get_company_records(
        db,
        year=year,
        month=month,
        prescription=prescription,
        basis=basis,
        company=company,
        user_id=user_id,
        page=page,
        page_size=page_size,
        search=search,
        status=status,
        doc_type=doc_type,
    )


@router.get("/fastest/applications")
def get_fastest_applications_route(
    year: int = Query(..., ge=2000, le=2100),
    month: str = Query("All", description="All or 1-12"),
    top: int = Query(10, ge=1, le=100),
    doc: str = Query("cpr", description="cpr|cert|both"),
    entry_type: str = Query(None, description="DB_ENTRY_TYPE, or __REGULAR__"),
    app_type: str = Query(
        None, description="Pipe-separated DB_APP_TYPE values; __NONE__ = blank"
    ),
    db: Session = Depends(get_db),
):
    return crud_fastest.get_fastest_applications(
        db,
        year=year,
        month=month,
        top=top,
        doc=doc,
        entry_type=entry_type,
        app_type=app_type,
    )


@router.get("/fastest/companies")
def get_fastest_companies_route(
    year: int = Query(..., ge=2000, le=2100),
    month: str = Query("All", description="All or 1-12"),
    top: int = Query(10, ge=1, le=100),
    min_apps: int = Query(3, ge=1, le=100),
    db: Session = Depends(get_db),
):
    return crud_fastest.get_fastest_companies(
        db, year=year, month=month, top=top, min_apps=min_apps
    )


@router.get("/fastest/records")
def get_fastest_records_route(
    year: int = Query(..., ge=2000, le=2100),
    month: str = Query("All"),
    doc: str = Query("both", description="cpr|cert|both"),
    company: str = Query(None),
    user_id: str = Query(None, description="evaluator id, 'none' = Unassigned"),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    search: str = Query(None),
    status: str = Query(None),
    doc_type: str = Query(None),
    received_from: str = Query(None),
    received_to: str = Query(None),
    released_from: str = Query(None),
    released_to: str = Query(None),
    entry_type: str = Query(None),
    app_type: str = Query(None),
    db: Session = Depends(get_db),
):
    return crud_fastest.get_fastest_records(
        db,
        year=year,
        month=month,
        doc=doc,
        company=company,
        user_id=user_id,
        page=page,
        page_size=page_size,
        search=search,
        status=status,
        doc_type=doc_type,
        received_from=received_from,
        received_to=received_to,
        released_from=released_from,
        released_to=released_to,
        entry_type=entry_type,
        app_type=app_type,
    )


@router.get("/top-drugs", response_model=AnalyticsTopDrugsResponse)
def get_top_drugs(
    year: str = Query("All"),
    month: str = Query("All"),
    prescription: str = Query("All"),
    limit: int = Query(8, ge=1),  # no upper cap
    db: Session = Depends(get_db),
):
    data = crud_analytics.get_analytics_top_drugs(
        db, year=year, month=month, prescription=prescription, limit=limit
    )
    return {"data": data}


@router.get("/drug-detail")
def get_drug_detail_route(
    name: str = Query(..., description="Brand name, as listed in /top-drugs"),
    year: str = Query("All"),
    month: str = Query("All"),
    prescription: str = Query("All"),
    db: Session = Depends(get_db),
):
    return crud_drug_monitoring.get_drug_detail(
        db, name=name, year=year, month=month, prescription=prescription
    )


@router.get("/drug-detail/records")
def get_drug_detail_records_route(
    name: str = Query(..., description="Brand name, as listed in /top-drugs"),
    year: str = Query("All"),
    month: str = Query("All"),
    prescription: str = Query("All"),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    search: str = Query(None, description="Filter by DTN"),
    status: str = Query(None, description="Normalized DB_APP_STATUS, or __NONE__"),
    doc_type: str = Query(None, description="Normalized doc type, or __NONE__"),
    received_from: date = Query(None),
    received_to: date = Query(None),
    released_from: date = Query(None),
    released_to: date = Query(None),
    db: Session = Depends(get_db),
):
    return crud_drug_monitoring.get_drug_records(
        db,
        name=name,
        year=year,
        month=month,
        prescription=prescription,
        page=page,
        page_size=page_size,
        search=search,
        status=status,
        doc_type=doc_type,
        received_from=received_from,
        received_to=received_to,
        released_from=released_from,
        released_to=released_to,
    )


@router.get("/drug-detail/timeline")
def get_drug_detail_timeline_route(
    name: str = Query(..., description="Brand name, as listed in /top-drugs"),
    year: str = Query("All"),
    month: str = Query("All"),
    prescription: str = Query("All"),
    group_by: str = Query("year", description="year|month|day"),
    bucket_year: int = Query(None, ge=2000, le=2100),
    bucket_month: int = Query(None, ge=1, le=12),
    basis: str = Query("received", description="received|released"),
    search: str = Query(None, description="Filter by DTN"),
    status: str = Query(None),
    doc_type: str = Query(None),
    db: Session = Depends(get_db),
):
    return crud_drug_monitoring.get_drug_timeline(
        db,
        name=name,
        year=year,
        month=month,
        prescription=prescription,
        group_by=group_by,
        bucket_year=bucket_year,
        bucket_month=bucket_month,
        basis=basis,
        search=search,
        status=status,
        doc_type=doc_type,
    )


@router.get("/top-countries", response_model=AnalyticsTopCountriesResponse)
def get_top_countries(
    entity_type: str = Query("mfr"),
    year: str = Query("All"),
    month: str = Query("All"),
    prescription: str = Query("All"),
    limit: int = Query(10, ge=1),  # no upper cap
    db: Session = Depends(get_db),
):
    data = crud_analytics.get_analytics_top_countries(
        db,
        entity_type=entity_type,
        year=year,
        month=month,
        prescription=prescription,
        limit=limit,
    )
    return {"data": data}


@router.get("/top-countries/records")
def get_top_country_records(
    country: str = Query(..., description="Country name, as listed in /top-countries"),
    entity_type: str = Query(
        "mfr", description="mfr|trader|importer|distributor|repacker"
    ),
    year: str = Query("All"),
    month: str = Query("All"),
    prescription: str = Query("All"),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    search: str = Query(None, description="Filter by DTN"),
    status: str = Query(None),
    doc_type: str = Query(None),
    entry_types: str = Query(
        None, description="Pipe-separated entry types; __NONE__ = blank"
    ),
    received_from: date = Query(None),
    received_to: date = Query(None),
    released_from: date = Query(None),
    released_to: date = Query(None),
    db: Session = Depends(get_db),
):
    return crud_analytics.get_analytics_country_records(
        db,
        entity_type=entity_type,
        country=country,
        year=year,
        month=month,
        prescription=prescription,
        page=page,
        page_size=page_size,
        search=search,
        status=status,
        doc_type=doc_type,
        entry_types=entry_types,
        received_from=received_from,
        received_to=received_to,
        released_from=released_from,
        released_to=released_to,
    )


@router.get("/hiring-impact/filter-options")
def get_hiring_impact_filter_options_route(db: Session = Depends(get_db)):
    return crud_analytics.get_capacity_filter_options(db)


@router.get("/hiring-impact")
def get_hiring_impact_route(
    date_from: str = Query(..., description="First month, YYYY-MM"),
    date_to: str = Query(..., description="Last month, YYYY-MM"),
    entry_types: str = Query(
        None, description="Pipe-separated entry types; __NONE__ = blank"
    ),
    app_types: str = Query(
        None, description="Pipe-separated application types; __NONE__ = blank"
    ),
    classifications: str = Query(
        None, description="Pipe-separated product classes; __NONE__ = blank"
    ),
    statuses: str = Query(
        None, description="Pipe-separated app statuses; __NONE__ = blank"
    ),
    processing_types: str = Query(
        None, description="Pipe-separated processing types; __NONE__ = blank"
    ),
    db: Session = Depends(get_db),
):
    try:
        data = crud_hiring_impact.get_hiring_impact_series(
            db,
            date_from=date_from,
            date_to=date_to,
            entry_types=entry_types,
            app_types=app_types,
            classifications=classifications,
            statuses=statuses,
            processing_types=processing_types,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"data": data}


@router.get("/backlog-projection")
def get_backlog_projection_route(
    date_from: str = Query(..., description="First month, YYYY-MM"),
    date_to: str = Query(..., description="Last month, YYYY-MM"),
    exclude_entry_types: str = Query(
        None, description="Pipe-separated entry types; __NONE__ = blank"
    ),
    db: Session = Depends(get_db),
):
    try:
        return crud_hiring_impact.get_backlog_projection_basis(
            db,
            date_from=date_from,
            date_to=date_to,
            exclude_entry_types=exclude_entry_types,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/frp-tat-trend", response_model=AnalyticsFRPTATResponse)
def get_frp_tat_trend(
    year: str = Query("All"),
    month: str = Query("All"),
    entry_types: str = Query(
        None, description="Pipe-separated entry types; __NONE__ = blank"
    ),
    db: Session = Depends(get_db),
):
    data = crud_analytics.get_analytics_frp_tat_trend(
        db, year=year, month=month, entry_types=entry_types
    )
    return {"data": data}


@router.get("/frp-tat-trend/entry-types")
def get_frp_tat_entry_types(db: Session = Depends(get_db)):
    return {"data": crud_analytics.get_analytics_frp_tat_entry_types(db)}


@router.get("/frp-tat-trend/records")
def get_frp_tat_records(
    month: str = Query("All"),
    entry_types: str = Query(
        None, description="Pipe-separated entry types; __NONE__ = blank"
    ),
    timeline_days: str = Query(None, description="Track, or __NONE__"),
    date_mode: str = Query("received", description="received|released"),
    years: str = Query(None, description="Pipe-separated years"),
    buckets: str = Query(None, description="Pipe-separated YYYY-M"),
    doc_types: str = Query(None, description="Pipe-separated raw doc types"),
    tat_days: int = Query(None, description="Exact TAT (for min / max)"),
    search: str = Query(None, description="Filter by DTN"),
    sort: str = Query("received", description="received|tat_desc|tat_asc"),
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=200),
    db: Session = Depends(get_db),
):
    return crud_analytics.get_analytics_frp_tat_records(
        db,
        month=month,
        entry_types=entry_types,
        timeline_days=timeline_days,
        date_mode=date_mode,
        years=years,
        buckets=buckets,
        doc_types=doc_types,
        tat_days=tat_days,
        search=search,
        sort=sort,
        page=page,
        page_size=page_size,
    )


@router.get("/frp-tat-outliers", response_model=AnalyticsFRPTATOutlierResponse)
def get_frp_tat_outliers(
    extreme_threshold: int = Query(365, ge=1),
    db: Session = Depends(get_db),
):
    return crud_analytics.get_analytics_frp_tat_outliers(
        db, extreme_threshold=extreme_threshold
    )


@router.get("/country-year-trend", response_model=CountryYearTrendResponse)
def get_country_year_trend(
    country: str = Query(..., description="Country name"),
    entity_type: str = Query(
        "mfr", description="mfr|trader|importer|distributor|repacker"
    ),
    prescription: str = Query("All"),
    db: Session = Depends(get_db),
):
    data = crud_analytics.get_country_year_trend(
        db, country=country, entity_type=entity_type, prescription=prescription
    )
    return {"country": country, "entity_type": entity_type, "data": data}


@router.get("/company-monitoring/search")
def search_company_names(
    q: str = Query(..., min_length=2, description="Part of the company name"),
    limit: int = Query(15, ge=1, le=50),
    db: Session = Depends(get_db),
):
    return {"data": crud_company_monitoring.search_companies(db, q, limit)}


@router.get("/company-monitoring")
def get_company_monitoring_route(
    company: List[str] = Query(..., description="One or more company names"),
    year: str = Query("All"),
    month: str = Query("All", description="All or 1-12 (needs a year)"),
    basis: str = Query("received", description="received|released"),
    db: Session = Depends(get_db),
):
    return crud_company_monitoring.get_company_monitoring(
        db, companies=company, year=year, month=month, basis=basis
    )


@router.get("/company-monitoring/records")
def get_company_monitoring_records_route(
    company: List[str] = Query(..., description="One or more company names"),
    year: str = Query("All"),
    month: str = Query("All"),
    basis: str = Query("received", description="received|released"),
    user_id: str = Query(None, description="evaluator id, 'none' = Unassigned"),
    search: str = Query(None, description="DTN or drug name"),
    sort: str = Query("received", description="received|tat"),
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=200),
    db: Session = Depends(get_db),
):
    return crud_company_monitoring.get_company_records(
        db,
        companies=company,
        year=year,
        month=month,
        basis=basis,
        user_id=user_id,
        search=search,
        sort=sort,
        page=page,
        page_size=page_size,
    )


@router.get("/company-monitoring/released-docs")
def get_company_released_docs_route(
    company: List[str] = Query(..., description="One or more company names"),
    year: str = Query("All"),
    month: str = Query("All"),
    view: str = Query("released", description="received|released"),
    db: Session = Depends(get_db),
):
    return crud_company_monitoring.get_company_released_docs(
        db, companies=company, year=year, month=month, view=view
    )


@router.get("/company-monitoring/released-docs/records")
def get_company_released_doc_records_route(
    company: List[str] = Query(..., description="One or more company names"),
    doc: str = Query(..., description="Document type, or 'No document type'"),
    year: str = Query("All"),
    month: str = Query("All"),
    view: str = Query("released", description="received|released"),
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=200),
    db: Session = Depends(get_db),
):
    return crud_company_monitoring.get_company_released_doc_records(
        db,
        companies=company,
        doc=doc,
        year=year,
        month=month,
        view=view,
        page=page,
        page_size=page_size,
    )


@router.get(
    "/evaluator-monitoring/search",
    dependencies=[Depends(require_evaluator_monitoring_access)],
)
def search_evaluator_names(
    q: str = Query("", description="Part of the name or code; empty lists everyone"),
    limit: int = Query(15, ge=1, le=500),
    role: str = Query(
        "evaluator", description="evaluator, checker or evaluator,checker"
    ),
    sources: str = Query("cpr", description="cpr, fgmp or cpr,fgmp"),
    db: Session = Depends(get_db),
):
    return {
        "data": crud_evaluator_monitoring.search_evaluators(db, q, limit, role, sources)
    }


@router.get(
    "/evaluator-monitoring/years",
    dependencies=[Depends(require_evaluator_monitoring_access)],
)
def get_evaluator_monitoring_years_route(
    user_id: int = Query(..., description="Evaluator's user id"),
    role: str = Query(
        "evaluator", description="evaluator, checker or evaluator,checker"
    ),
    sources: str = Query("cpr", description="cpr, fgmp or cpr,fgmp"),
    db: Session = Depends(get_db),
):
    return {
        "years": crud_evaluator_monitoring.get_evaluator_years(
            db, user_id=user_id, role=role, sources=sources
        )
    }


@router.get(
    "/evaluator-monitoring",
    dependencies=[Depends(require_evaluator_monitoring_access)],
)
def get_evaluator_monitoring_route(
    user_id: int = Query(..., description="Evaluator's user id"),
    year: str = Query("All"),
    month: str = Query("All", description="All or 1-12 (needs a year)"),
    role: str = Query(
        "evaluator", description="evaluator, checker or evaluator,checker"
    ),
    source: str = Query(None, description="TAT source filter, e.g. decked:released"),
    split: str = Query(
        "year", description="year|month: how the Received/Released splits are cut"
    ),
    sources: str = Query("cpr", description="cpr, fgmp or cpr,fgmp"),
    db: Session = Depends(get_db),
):
    data = crud_evaluator_monitoring.get_evaluator_monitoring(
        db,
        user_id=user_id,
        year=year,
        month=month,
        role=role,
        source=source,
        split=split,
        sources=sources,
    )
    if data is None:
        raise HTTPException(status_code=404, detail="Evaluator not found")
    return data


@router.get(
    "/evaluator-monitoring/records",
    dependencies=[Depends(require_evaluator_monitoring_access)],
)
def get_evaluator_monitoring_records_route(
    user_id: int = Query(..., description="Evaluator's user id"),
    kind: str = Query(..., description="company|drug"),
    key: str = Query(
        ..., description="The row's key, as sent by /evaluator-monitoring"
    ),
    year: str = Query("All"),
    month: str = Query("All", description="All or 1-12 (needs a year)"),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=2000),
    role: str = Query(
        "evaluator", description="evaluator, checker or evaluator,checker"
    ),
    source: str = Query(None, description="TAT source filter, e.g. decked:released"),
    sources: str = Query("cpr", description="cpr, fgmp or cpr,fgmp"),
    db: Session = Depends(get_db),
):
    return crud_evaluator_monitoring.get_evaluator_records(
        db,
        user_id=user_id,
        kind=kind,
        key=key,
        year=year,
        month=month,
        page=page,
        page_size=page_size,
        role=role,
        source=source,
        sources=sources,
    )


@router.get(
    "/evaluator-monitoring/period-records",
    dependencies=[Depends(require_evaluator_monitoring_access)],
)
def get_evaluator_monitoring_period_records_route(
    user_id: int = Query(..., description="Evaluator's user id"),
    side: str = Query(..., description="received|released|either"),
    bucket: int = Query(
        None,
        description="the year, or the month when a year is chosen; "
        "empty = the Total row (all of them)",
    ),
    year: str = Query("All"),
    month: str = Query("All"),
    other_year: int = Query(None, description="released in / received in this year"),
    other_month: int = Query(None, description="...and in this month (1-12)"),
    company_key: str = Query(None, description="only this company (its key)"),
    drug_key: str = Query(None, description="only this drug (its key)"),
    doc_type: str = Query(None, description="only this document type"),
    rest: bool = Query(False, description="not released yet / no received date"),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=2000),
    role: str = Query(
        "evaluator", description="evaluator, checker or evaluator,checker"
    ),
    sources: str = Query("cpr", description="cpr, fgmp or cpr,fgmp"),
    db: Session = Depends(get_db),
):
    return crud_evaluator_monitoring.get_period_records(
        db,
        user_id=user_id,
        side=side,
        bucket=bucket,
        year=year,
        month=month,
        other_year=other_year,
        other_month=other_month,
        company_key=company_key,
        drug_key=drug_key,
        doc_type=doc_type,
        rest=rest,
        page=page,
        page_size=page_size,
        role=role,
        sources=sources,
    )


# ── Received and Released card of the Analytics tab ──────────
# The same numbers as the User Insights card, for every application (no
# person), so open to everyone who can see Analytics, like the other routes.
DOC_TYPES_HELP = "only these Types of Doc Released, e.g. CPR|LOD (__NONE__ = blank)"
ENTRY_TYPES_HELP = "only these Entry Types, e.g. INITIAL|RENEWAL (__NONE__ = blank)"


@router.get("/received-released")
def get_received_released_route(
    year: str = Query("All", description="All = by year; a year = by month"),
    split: str = Query(
        "year", description="year|month: how the Received/Released splits are cut"
    ),
    sources: str = Query("cpr", description="cpr, fgmp or cpr,fgmp"),
    doc_types: str = Query(None, description=DOC_TYPES_HELP),
    entry_types: str = Query(None, description=ENTRY_TYPES_HELP),
    db: Session = Depends(get_db),
):
    return crud_evaluator_monitoring.get_office_periods(
        db,
        year=year,
        split=split,
        sources=sources,
        doc_types=doc_types,
        entry_types=entry_types,
    )


@router.get("/received-released/doc-types")
def get_received_released_doc_types_route(db: Session = Depends(get_db)):
    return {"data": crud_evaluator_monitoring.get_office_doc_types(db)}


@router.get("/received-released/entry-types")
def get_received_released_entry_types_route(db: Session = Depends(get_db)):
    return {"data": crud_evaluator_monitoring.get_office_entry_types(db)}


@router.get("/received-released/period-records")
def get_received_released_records_route(
    side: str = Query(..., description="received|released|either"),
    bucket: int = Query(
        None,
        description="the year, or the month when a year is chosen; "
        "empty = the Total row (all of them)",
    ),
    year: str = Query("All"),
    month: str = Query("All"),
    other_year: int = Query(None, description="released in / received in this year"),
    other_month: int = Query(None, description="...and in this month (1-12)"),
    company_key: str = Query(None, description="only this company (its key)"),
    drug_key: str = Query(None, description="only this drug (its key)"),
    doc_type: str = Query(None, description="only this document type"),
    rest: bool = Query(False, description="not released yet / no received date"),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=2000),
    sources: str = Query("cpr", description="cpr, fgmp or cpr,fgmp"),
    doc_types: str = Query(None, description=DOC_TYPES_HELP),
    entry_types: str = Query(None, description=ENTRY_TYPES_HELP),
    db: Session = Depends(get_db),
):
    return crud_evaluator_monitoring.get_period_records(
        db,
        user_id=None,
        doc_types=doc_types,
        entry_types=entry_types,
        side=side,
        bucket=bucket,
        year=year,
        month=month,
        other_year=other_year,
        other_month=other_month,
        company_key=company_key,
        drug_key=drug_key,
        doc_type=doc_type,
        rest=rest,
        page=page,
        page_size=page_size,
        sources=sources,
    )


@router.get("/received-released/month-summary")
def get_received_released_month_summary_route(
    year: int = Query(..., ge=2000, le=2100),
    month: int = Query(..., ge=1, le=12),
    sources: str = Query("cpr", description="cpr, fgmp or cpr,fgmp"),
    doc_types: str = Query(None, description=DOC_TYPES_HELP),
    entry_types: str = Query(None, description=ENTRY_TYPES_HELP),
    db: Session = Depends(get_db),
):
    return crud_evaluator_monitoring.get_month_summary(
        db,
        user_id=None,
        year=year,
        month=month,
        sources=sources,
        doc_types=doc_types,
        entry_types=entry_types,
    )


@router.get("/company-monitoring/kpi-records")
def get_company_kpi_records_route(
    company: List[str] = Query(..., description="One or more company names"),
    kind: str = Query(..., description="received|processed|open|tat|within|beyond"),
    year: str = Query("All"),
    month: str = Query("All"),
    page: int = Query(1, ge=1),
    page_size: int = Query(15, ge=1, le=200),
    search: str = Query(None, description="DTN or drug name"),
    state: str = Query(None, description="released|open"),
    doc: str = Query(None, description="Document type released"),
    result: str = Query(None, description="within|beyond|none"),
    db: Session = Depends(get_db),
):
    return crud_company_monitoring.get_company_kpi_records(
        db,
        companies=company,
        kind=kind,
        year=year,
        month=month,
        page=page,
        page_size=page_size,
        search=search,
        state=state,
        doc=doc,
        result=result,
    )


@router.get("/generic-monitoring/search")
def search_generic_names(
    q: str = Query(..., min_length=2, description="Part of the generic name"),
    limit: int = Query(30, ge=1, le=100),
    db: Session = Depends(get_db),
):
    return {"data": crud_generic_monitoring.search_generics(db, q, limit)}


@router.get("/generic-monitoring")
def get_generic_monitoring_route(
    generic: List[str] = Query(..., description="One or more generic names"),
    db: Session = Depends(get_db),
):
    return crud_generic_monitoring.get_generic_summary(db, generics=generic)


@router.get("/generic-monitoring/records")
def get_generic_monitoring_records_route(
    generic: List[str] = Query(..., description="One or more generic names"),
    group: str = Query("all", description="all|pending|registered|lod|other"),
    search: str = Query(None, description="DTN, brand, generic or company"),
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=200),
    db: Session = Depends(get_db),
):
    return crud_generic_monitoring.get_generic_records(
        db,
        generics=generic,
        group=group,
        search=search,
        page=page,
        page_size=page_size,
    )


@router.get(
    "/evaluator-monitoring/month-summary",
    dependencies=[Depends(require_evaluator_monitoring_access)],
)
def get_evaluator_monitoring_month_summary_route(
    user_id: int = Query(..., description="Evaluator's user id"),
    year: int = Query(..., ge=2000, le=2100),
    month: int = Query(..., ge=1, le=12),
    role: str = Query(
        "evaluator", description="evaluator, checker or evaluator,checker"
    ),
    sources: str = Query("cpr", description="cpr, fgmp or cpr,fgmp"),
    db: Session = Depends(get_db),
):
    return crud_evaluator_monitoring.get_month_summary(
        db, user_id=user_id, year=year, month=month, role=role, sources=sources
    )


@router.get("/current-users")
def get_current_users_route(
    db_ids: List[int] = Query(..., description="MainDB ids (max 500)"),
    db: Session = Depends(get_db),
):
    if len(db_ids) > 500:
        raise HTTPException(status_code=400, detail="Too many ids (max 500)")
    return {"data": crud_current_users.get_current_users(db, db_ids)}


@router.get("/year-summary/release-timeline")
def get_year_release_timeline(
    year: int = Query(..., ge=2000, le=2100),
    group_by: str = Query("year", description="year|month"),
    bucket_year: int = Query(None, ge=2000, le=2100),
    entry_types: str = Query(None, description="Pipe-separated entry types"),
    app_types: str = Query(None, description="Pipe-separated application types"),
    doc_type: str = Query(None, description="Normalized doc type, or __NONE__"),
    db: Session = Depends(get_db),
):
    return crud_analytics.get_analytics_release_timeline(
        db,
        year=year,
        group_by=group_by,
        bucket_year=bucket_year,
        entry_types=entry_types,
        app_types=app_types,
        doc_type=doc_type,
    )


@router.get("/year-summary/release-origin")
def get_year_release_origin(
    year: int = Query(..., ge=2000, le=2100),
    view: str = Query("received_year", description="received_year|released_month"),
    entry_types: str = Query(None, description="Pipe-separated entry types"),
    app_types: str = Query(None, description="Pipe-separated application types"),
    doc_type: str = Query(None, description="Normalized doc type, or __NONE__"),
    db: Session = Depends(get_db),
):
    return crud_analytics.get_analytics_release_origin(
        db,
        year=year,
        view=view,
        entry_types=entry_types,
        app_types=app_types,
        doc_type=doc_type,
    )
