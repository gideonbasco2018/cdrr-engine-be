# app/api/routes/target_assignments.py
import math
from typing import List
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.core.deps import get_current_active_user
from app.models.user import User, UserRole
from app.crud import target_assignment as crud_target_assignment
from app.schemas.target_assignment import (
    TargetAssignmentCreate,
    TargetAssignmentBulkCreate,
    TargetAssignmentOut,
    TeamMemberOut,
    AllTeamsMemberOut,
    MemberTaskOut,
    DirectorsTargetCreate,
    DirectorsTargetBulkCreate,
    DirectorsTargetOut,
    MemberTaskListResponse,
    UnitInProgressSummary,
    UnitTaskListResponse,
    DirectorsTargetOverviewSummary,
    DirectorsTargetListResponse,
    UnitSummaryMemberItem,
    MemberCompletedTaskListResponse,
    InProgressYearMatrix,
    UnitSummaryItem,
    ReleasedByWeek,
    ReleasedTaskListResponse,
    CompletedTaskListResponse,
    CompletedSummary,
    ReleasedFilterOptions,
)

router = APIRouter(
    prefix="/api/target_assignments",
    tags=["Target Assignments "],
)


def _require_director(current_user: User) -> None:
    # TODO: replace with a dedicated UserRole.DIRECTOR check once that
    # role exists in the enum.
    _require_admin(current_user)


def _require_admin(current_user: User) -> None:
    if current_user.role not in (UserRole.ADMIN, UserRole.SUPERADMIN):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admins only.",
        )


def _require_monitoring_access(current_user: User) -> None:
    # Any active logged-in user can view the In Progress by Year page.
    # To restrict it to certain roles, check current_user.role here.
    return None


# ── GET /api/lead-assignments/my-team ───────────────────────────────
@router.get("/lead-assignments/my-team", response_model=List[TeamMemberOut])
def get_my_team(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    return crud_target_assignment.build_team_overview(db, current_user.id)


# ── GET /api/lead-assignments/my-team/{member_user_id}/tasks ───────
@router.get(
    "/lead-assignments/my-team/{member_user_id}/tasks",
    response_model=List[MemberTaskOut],
)
def get_member_tasks(
    member_user_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    is_my_member = crud_target_assignment.get_active_lead_assignment(
        db, lead_user_id=current_user.id, member_user_id=member_user_id
    )
    if not is_my_member:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This user is not on your team.",
        )
    return crud_target_assignment.get_member_tasks(db, member_user_id)


# ── GET /api/lead-assignments/my-team/{member_user_id}/tasks/targeted ─
# Lightweight — only tasks with an active TargetAssignment. Used by the
# Team Diagram, which only ever displays targeted tasks as cards.
@router.get(
    "/lead-assignments/my-team/{member_user_id}/tasks/targeted",
    response_model=List[MemberTaskOut],
)
def get_member_targeted_tasks(
    member_user_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    is_my_member = crud_target_assignment.get_active_lead_assignment(
        db, lead_user_id=current_user.id, member_user_id=member_user_id
    )
    if not is_my_member:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This user is not on your team.",
        )
    return crud_target_assignment.get_member_targeted_tasks(db, member_user_id)


# ── GET /api/lead-assignments/all-teams ─────────────────────────────
# Monitoring/admin view — EVERY active lead assignment across the org,
# not just the current user's own team.
@router.get("/lead-assignments/all-teams", response_model=List[AllTeamsMemberOut])
def get_all_teams(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    _require_monitoring_access(current_user)
    return crud_target_assignment.build_all_teams_overview(db)


# ── GET /api/lead-assignments/all-teams/{member_user_id}/tasks ─────
# Same task list as get_member_tasks, but without the "is this user on
# MY team" check — admins can look at anyone's tasks.
@router.get(
    "/lead-assignments/all-teams/{member_user_id}/tasks",
    response_model=List[MemberTaskOut],
)
def get_all_teams_member_tasks(
    member_user_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    _require_monitoring_access(current_user)
    return crud_target_assignment.get_member_tasks(db, member_user_id)


# ── POST /api/target-assignments/bulk ────────────────────────────────
# NOTE: dapat NAUUNA ito bago yung DELETE .../{application_log_id}
@router.post("/target-assignments/bulk", response_model=List[TargetAssignmentOut])
def bulk_mark_as_target(
    payload: TargetAssignmentBulkCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    logs = crud_target_assignment.get_application_logs_by_ids(
        db, payload.application_log_ids
    )
    if not logs:
        raise HTTPException(status_code=404, detail="No application logs found.")

    found_ids = {log.id for log in logs}
    missing_ids = set(payload.application_log_ids) - found_ids
    if missing_ids:
        raise HTTPException(
            status_code=404,
            detail=f"Application logs not found: {sorted(missing_ids)}",
        )

    lead_assignment_by_member = {}
    for log in logs:
        if not log.user_id:
            raise HTTPException(
                status_code=400,
                detail=f"Task {log.id} has no assigned member yet.",
            )
        if log.user_id not in lead_assignment_by_member:
            lead_assignment = crud_target_assignment.get_active_lead_assignment(
                db, lead_user_id=current_user.id, member_user_id=log.user_id
            )
            if not lead_assignment:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=f"You are not the lead for the user holding task {log.id}.",
                )
            lead_assignment_by_member[log.user_id] = lead_assignment

    return crud_target_assignment.bulk_mark_as_target(
        db,
        logs=logs,
        lead_assignment_by_member=lead_assignment_by_member,
        lead_user_id=current_user.id,
        payload=payload,
    )


# ── POST /api/target-assignments ────────────────────────────────────
@router.post("/target-assignments", response_model=TargetAssignmentOut)
def mark_as_target(
    payload: TargetAssignmentCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    log = crud_target_assignment.get_application_log(db, payload.application_log_id)
    if not log:
        raise HTTPException(status_code=404, detail="Application log not found.")
    if not log.user_id:
        raise HTTPException(
            status_code=400,
            detail="This task has no assigned member yet.",
        )

    lead_assignment = crud_target_assignment.get_active_lead_assignment(
        db, lead_user_id=current_user.id, member_user_id=log.user_id
    )
    if not lead_assignment:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You are not the lead for the user holding this task.",
        )

    return crud_target_assignment.mark_as_target(
        db,
        log=log,
        lead_assignment=lead_assignment,
        lead_user_id=current_user.id,
        payload=payload,
    )


# ── DELETE /api/target-assignments/{application_log_id} ─────────────
@router.delete("/target-assignments/{application_log_id}", status_code=204)
def unmark_as_target(
    application_log_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    target = crud_target_assignment.get_active_target_by_log(db, application_log_id)
    if not target:
        raise HTTPException(status_code=404, detail="Target not found.")

    if target.lead_user_id != current_user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the lead who targeted this task can unmark it.",
        )

    crud_target_assignment.unmark_as_target(db, target)
    return None


# ── POST /api/target-assignments/directors-target/bulk ──────────────
@router.post(
    "/target-assignments/directors-target/bulk",
    response_model=List[DirectorsTargetOut],
)
def bulk_mark_as_directors_target(
    payload: DirectorsTargetBulkCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    _require_director(current_user)

    logs = crud_target_assignment.get_application_logs_by_ids(
        db, payload.application_log_ids
    )
    if not logs:
        raise HTTPException(status_code=404, detail="No application logs found.")

    found_ids = {log.id for log in logs}
    missing_ids = set(payload.application_log_ids) - found_ids
    if missing_ids:
        raise HTTPException(
            status_code=404,
            detail=f"Application logs not found: {sorted(missing_ids)}",
        )

    return crud_target_assignment.bulk_mark_as_directors_target(
        db, logs=logs, targeted_by_user_id=current_user.id, payload=payload
    )


# ── POST /api/target-assignments/directors-target ───────────────────
@router.post(
    "/target-assignments/directors-target",
    response_model=DirectorsTargetOut,
)
def mark_as_directors_target(
    payload: DirectorsTargetCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    _require_director(current_user)

    log = crud_target_assignment.get_application_log(db, payload.application_log_id)
    if not log:
        raise HTTPException(status_code=404, detail="Application log not found.")

    return crud_target_assignment.mark_as_directors_target(
        db, log=log, targeted_by_user_id=current_user.id, payload=payload
    )


# ── DELETE /api/target-assignments/directors-target/{application_log_id} ─
@router.delete(
    "/target-assignments/directors-target/{application_log_id}", status_code=204
)
def unmark_as_directors_target(
    application_log_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    _require_director(current_user)

    # The frontend sends whichever log_id is CURRENTLY on screen, which
    # may not be the log_id the target was originally created against
    # (the application may have moved to a new step/log row since then).
    # Resolve to main_db_id first so the target is found regardless of
    # which step it's currently on.
    log = crud_target_assignment.get_application_log(db, application_log_id)
    if not log:
        raise HTTPException(status_code=404, detail="Application log not found.")

    target = crud_target_assignment.get_active_directors_target_by_main_db(
        db, log.main_db_id
    )
    if not target:
        raise HTTPException(status_code=404, detail="Director's Target not found.")

    crud_target_assignment.unmark_as_directors_target(db, target)
    return None


@router.get(
    "/lead-assignments/all-teams/{member_user_id}/tasks/in-progress",
    response_model=MemberTaskListResponse,
)
def get_all_teams_member_in_progress_tasks(
    member_user_id: int,
    page: int = 1,
    page_size: int = 20,
    dtn: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    step: str | None = None,
    app_type: str | None = None,
    product_class: str | None = None,
    processing_type: str | None = None,
    entry_type: str | None = None,
    directors_target: str | None = None,
    sort_by: str | None = None,
    sort_dir: str | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    _require_monitoring_access(current_user)
    skip = (page - 1) * page_size
    data, total = crud_target_assignment.get_member_in_progress_tasks_paginated(
        db,
        member_user_id,
        skip=skip,
        limit=page_size,
        dtn=dtn,
        date_from=date_from,
        date_to=date_to,
        step=step,
        app_type=app_type,
        product_class=product_class,
        processing_type=processing_type,
        entry_type=entry_type,
        directors_target=directors_target,
        sort_by=sort_by,
        sort_dir=sort_dir,
    )
    total_pages = math.ceil(total / page_size) if total else 0
    return {
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": total_pages,
        "data": data,
    }


@router.get(
    "/lead-assignments/all-teams/{unit_id}/in-progress-summary",
    response_model=UnitInProgressSummary,
)
def get_unit_in_progress_summary(
    unit_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    _require_monitoring_access(current_user)
    return crud_target_assignment.get_unit_in_progress_summary(db, unit_id)


@router.get(
    "/lead-assignments/all-teams/units/{unit_id}/in-progress-summary-by-member",
    response_model=List[UnitSummaryMemberItem],
)
def get_unit_in_progress_summary_by_member(
    unit_id: int,
    group_by: str,
    label: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    _require_monitoring_access(current_user)
    try:
        return crud_target_assignment.get_unit_in_progress_member_breakdown(
            db, unit_id, group_by, label
        )
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail="Invalid group_by. Expected one of: step, app_type, product_class, processing_type.",
        )


@router.get(
    "/lead-assignments/all-teams/units/{unit_id}/tasks/in-progress",
    response_model=UnitTaskListResponse,
)
def get_unit_in_progress_tasks(
    unit_id: int,
    page: int = 1,
    page_size: int = 20,
    step: str | None = None,
    app_type: str | None = None,
    product_class: str | None = None,
    processing_type: str | None = None,
    dtn: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    entry_type: str | None = None,
    member_name: str | None = None,
    member_ids: str | None = None,
    directors_target: str | None = None,
    sort_by: str | None = None,
    sort_dir: str | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    _require_monitoring_access(current_user)
    skip = (page - 1) * page_size
    data, total = crud_target_assignment.get_unit_in_progress_tasks_paginated(
        db,
        unit_id,
        skip=skip,
        limit=page_size,
        step=step,
        app_type=app_type,
        product_class=product_class,
        processing_type=processing_type,
        dtn=dtn,
        date_from=date_from,
        date_to=date_to,
        entry_type=entry_type,
        member_name=member_name,
        member_ids=member_ids,
        directors_target=directors_target,
        sort_by=sort_by,
        sort_dir=sort_dir,
    )
    total_pages = math.ceil(total / page_size) if total else 0
    return {
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": total_pages,
        "data": data,
    }


@router.get(
    "/lead-assignments/directors-targets/overview",
    response_model=DirectorsTargetOverviewSummary,
)
def get_directors_targets_overview(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    _require_director(current_user)
    return crud_target_assignment.get_directors_target_overview_summary(db)


@router.get(
    "/lead-assignments/directors-targets/list",
    response_model=DirectorsTargetListResponse,
)
def get_directors_targets_list(
    page: int = 1,
    page_size: int = 20,
    dtn: str | None = None,
    unit_id: int | None = None,
    member_name: str | None = None,
    completion_status: str | None = None,
    sort_by: str | None = None,
    sort_dir: str | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    _require_director(current_user)
    skip = (page - 1) * page_size
    data, total = crud_target_assignment.get_directors_targets_list_paginated(
        db,
        skip=skip,
        limit=page_size,
        dtn=dtn,
        unit_id=unit_id,
        member_name=member_name,
        completion_status=completion_status,
        sort_by=sort_by,
        sort_dir=sort_dir,
    )
    total_pages = math.ceil(total / page_size) if total else 0
    return {
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": total_pages,
        "data": data,
    }


@router.get(
    "/lead-assignments/all-teams/{member_user_id}/tasks/completed",
    response_model=MemberCompletedTaskListResponse,
)
def get_all_teams_member_completed_tasks(
    member_user_id: int,
    days: int = 7,
    page: int = 1,
    page_size: int = 20,
    dtn: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    completed_from: str | None = None,
    completed_to: str | None = None,
    step: str | None = None,
    app_type: str | None = None,
    product_class: str | None = None,
    processing_type: str | None = None,
    entry_type: str | None = None,
    sort_by: str | None = None,
    sort_dir: str | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    _require_monitoring_access(current_user)
    skip = (page - 1) * page_size
    (
        data,
        total,
        window_days,
        daily_counts,
    ) = crud_target_assignment.get_member_completed_tasks_paginated(
        db,
        member_user_id,
        skip=skip,
        limit=page_size,
        days=days,
        dtn=dtn,
        date_from=date_from,
        date_to=date_to,
        completed_from=completed_from,
        completed_to=completed_to,
        step=step,
        app_type=app_type,
        product_class=product_class,
        processing_type=processing_type,
        entry_type=entry_type,
        sort_by=sort_by,
        sort_dir=sort_dir,
    )
    total_pages = math.ceil(total / page_size) if total else 0
    return {
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": total_pages,
        "days": window_days,
        "daily_counts": daily_counts,
        "data": data,
    }


@router.get(
    "/lead-assignments/all-teams/in-progress-by-year",
    response_model=InProgressYearMatrix,
)
def get_in_progress_by_year(
    app_type: str | None = None,
    entry_type: str | None = None,
    step: str | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    _require_monitoring_access(current_user)
    return crud_target_assignment.get_in_progress_year_matrix(
        db, app_type=app_type, entry_type=entry_type, step=step
    )


@router.get(
    "/lead-assignments/all-teams/in-progress-step-summary",
    response_model=List[UnitSummaryItem],
)
def get_in_progress_step_summary(
    unit_id: int | None = None,
    member_user_id: int | None = None,
    year: str | None = None,
    app_type: str | None = None,
    entry_type: str | None = None,
    member_ids: str | None = None,
    unit_ids: str | None = None,
    step: str | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    _require_monitoring_access(current_user)
    if unit_id is None and member_user_id is None and not unit_ids:
        raise HTTPException(
            status_code=400,
            detail="Provide unit_id, unit_ids or member_user_id.",
        )
    return crud_target_assignment.get_in_progress_step_summary(
        db,
        unit_id=unit_id,
        member_user_id=member_user_id,
        year=year,
        app_type=app_type,
        entry_type=entry_type,
        member_ids=member_ids,
        unit_ids=unit_ids,
        step=step,
    )


@router.get(
    "/lead-assignments/all-teams/in-progress-tasks",
    response_model=UnitTaskListResponse,
)
def get_all_units_in_progress_tasks(
    unit_ids: str,
    page: int = 1,
    page_size: int = 20,
    dtn: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    step: str | None = None,
    app_type: str | None = None,
    entry_type: str | None = None,
    member_ids: str | None = None,
    sort_by: str | None = None,
    sort_dir: str | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """In-progress tasks across several units (Grand total drill-down)."""
    _require_monitoring_access(current_user)
    skip = (page - 1) * page_size
    data, total = crud_target_assignment.get_unit_in_progress_tasks_paginated(
        db,
        None,
        skip=skip,
        limit=page_size,
        step=step,
        app_type=app_type,
        dtn=dtn,
        date_from=date_from,
        date_to=date_to,
        entry_type=entry_type,
        member_ids=member_ids,
        unit_ids=unit_ids,
        sort_by=sort_by,
        sort_dir=sort_dir,
    )
    total_pages = math.ceil(total / page_size) if total else 0
    return {
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": total_pages,
        "data": data,
    }


@router.get(
    "/lead-assignments/all-teams/released-by-week",
    response_model=ReleasedByWeek,
)
def get_released_by_week(
    weeks: int = 12,
    app_type: str | None = None,
    entry_type: str | None = None,
    credit: str = "all",
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    _require_monitoring_access(current_user)
    return crud_target_assignment.get_released_by_week(
        db, weeks=weeks, app_type=app_type, entry_type=entry_type, credit=credit
    )


@router.get(
    "/lead-assignments/all-teams/released-tasks",
    response_model=ReleasedTaskListResponse,
)
def get_released_tasks(
    page: int = 1,
    page_size: int = 20,
    weeks: int = 12,
    week_start: str | None = None,
    evaluator_id: str | None = None,
    dtn: str | None = None,
    app_type: str | None = None,
    entry_type: str | None = None,
    credit: str = "all",
    sort_by: str | None = None,
    sort_dir: str | None = None,
    include_rerouted: bool = False,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    _require_monitoring_access(current_user)
    skip = (page - 1) * page_size
    data, total = crud_target_assignment.get_released_tasks_paginated(
        db,
        skip=skip,
        limit=page_size,
        weeks=weeks,
        week_start=week_start,
        evaluator_id=evaluator_id,
        dtn=dtn,
        app_type=app_type,
        entry_type=entry_type,
        credit=credit,
        sort_by=sort_by,
        sort_dir=sort_dir,
        include_rerouted=include_rerouted,
    )
    total_pages = math.ceil(total / page_size) if total else 0
    return {
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": total_pages,
        "data": data,
    }


@router.get(
    "/lead-assignments/all-teams/completed-tasks",
    response_model=CompletedTaskListResponse,
)
def get_completed_tasks(
    page: int = 1,
    page_size: int = 20,
    weeks: int = 12,
    week_start: str | None = None,
    user_id: str | None = None,
    dtn: str | None = None,
    app_type: str | None = None,
    entry_type: str | None = None,
    credit: str = "all",
    action: str | None = None,
    step: str | None = None,
    day: str | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    _require_monitoring_access(current_user)
    skip = (page - 1) * page_size
    data, total = crud_target_assignment.get_completed_tasks_paginated(
        db,
        skip=skip,
        limit=page_size,
        weeks=weeks,
        week_start=week_start,
        user_id=user_id,
        dtn=dtn,
        app_type=app_type,
        entry_type=entry_type,
        credit=credit,
        action=action,
        step=step,
        day=day,
    )
    total_pages = math.ceil(total / page_size) if total else 0
    return {
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": total_pages,
        "data": data,
    }


@router.get(
    "/lead-assignments/all-teams/completed-summary",
    response_model=CompletedSummary,
)
def get_completed_summary(
    weeks: int = 12,
    week_start: str | None = None,
    user_id: str | None = None,
    app_type: str | None = None,
    entry_type: str | None = None,
    credit: str = "all",
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    _require_monitoring_access(current_user)
    return crud_target_assignment.get_completed_summary(
        db,
        weeks=weeks,
        week_start=week_start,
        user_id=user_id,
        app_type=app_type,
        entry_type=entry_type,
        credit=credit,
    )


@router.get(
    "/lead-assignments/all-teams/released-filter-options",
    response_model=ReleasedFilterOptions,
)
def get_released_filter_options(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    _require_monitoring_access(current_user)
    return crud_target_assignment.get_released_filter_options(db)


@router.get("/lead-assignments/all-teams/lrd-accomplishment")
def get_lrd_accomplishment(
    date_from: str = "2026-01-01",
    date_to: str = "2026-11-30",
    p1_from: str = "2026-07-08",
    p1_to: str = "2026-11-08",
    p2_from: str = "2026-11-09",
    p2_to: str = "2026-11-30",
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Per-team LRD accomplishment (evaluator output) vs received."""
    _require_monitoring_access(current_user)
    return crud_target_assignment.get_lrd_accomplishment_report(
        db,
        date_from=date_from,
        date_to=date_to,
        p1_from=p1_from,
        p1_to=p1_to,
        p2_from=p2_from,
        p2_to=p2_to,
    )


@router.get("/lead-assignments/all-teams/lrd-accomplishment-tasks")
def get_lrd_accomplishment_task_list(
    metric: str = "accomplished",
    unit_id: int | None = None,
    bucket: str | None = None,
    app_type: str | None = None,
    month: str | None = None,
    period: str | None = None,
    dtn: str | None = None,
    page: int = 1,
    page_size: int = 20,
    date_from: str = "2026-01-01",
    date_to: str = "2026-11-30",
    p1_from: str = "2026-07-08",
    p1_to: str = "2026-11-08",
    p2_from: str = "2026-11-09",
    p2_to: str = "2026-11-30",
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Tasks behind a clicked number of the LRD accomplishment report."""
    _require_monitoring_access(current_user)
    if metric not in ("received", "accomplished"):
        raise HTTPException(
            status_code=400, detail="metric must be 'received' or 'accomplished'."
        )
    skip = (page - 1) * page_size
    data, total = crud_target_assignment.get_lrd_accomplishment_tasks(
        db,
        metric=metric,
        skip=skip,
        limit=page_size,
        date_from=date_from,
        date_to=date_to,
        p1_from=p1_from,
        p1_to=p1_to,
        p2_from=p2_from,
        p2_to=p2_to,
        unit_id=unit_id,
        bucket=bucket,
        app_type=app_type,
        month=month,
        period=period,
        dtn=dtn,
    )
    total_pages = math.ceil(total / page_size) if total else 0
    return {
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": total_pages,
        "data": data,
    }
