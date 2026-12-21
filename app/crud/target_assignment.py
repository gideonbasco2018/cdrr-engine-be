# app/crud/target_assignment.py
from datetime import date
from sqlalchemy import func, or_, not_, String, Integer
from collections import defaultdict
from typing import List, Optional
from sqlalchemy.orm import Session

from app.models.user import User
from app.models.lead_assignment import LeadAssignment
from app.models.application_logs import ApplicationLogs
from app.models.main_db import MainDB
from app.models.target_assignment import TargetAssignment
from app.schemas.target_assignment import (
    TargetAssignmentCreate,
    TargetAssignmentBulkCreate,
    TeamMemberOut,
    AllTeamsMemberOut,
    MemberTaskOut,
    ApplicationHistoryEntry,
    UnitTaskOut,
)

from app.models.directors_target import DirectorsTarget
from app.schemas.target_assignment import (
    TargetAssignmentCreate,
    TargetAssignmentBulkCreate,
    TeamMemberOut,
    AllTeamsMemberOut,
    MemberTaskOut,
    ApplicationHistoryEntry,
    DirectorsTargetCreate,
    DirectorsTargetBulkCreate,
    DirectorsTargetOut,
)
from app.models.directors_target import DirectorsTarget
from app.models.unit import Unit

# Status kinds treated as "terminal" (application is done, one way or
# another) — used by get_application_progress below. Kept in sync with
# the frontend's STATUS_KIND_MAP; update both if statuses change.
_DONE_STATUSES = {"COMPLETED", "CLOSED", "RELEASED"}
_STOPPED_STATUSES = {"CANCELLED", "CANCELED", "REJECTED", "DENIED"}

# ── Application progress: weighted per-stage checklist ──────────────
# ⚠️ CONFIRM/CORRECT these step_names with Gids — see the docstring on
# compute_application_progress() below for the full explanation.
APPLICATION_STAGE_WEIGHTS = [
    {"key": "quality_evaluation", "weight": 40, "step_names": ["Quality Evaluation"]},
    {"key": "checker", "weight": 10, "step_names": ["Checking"]},
    # ⚠️ CONFIRMED via DB query (2026-08): the literal application_step
    # value stored for this stage is "Supervisor", not "PRSDD Compliance".
    # Kept "PRSDD Compliance" alongside it in case older/other rows still
    # use that spelling — harmless if it never matches.
    {
        "key": "supervisor",
        "weight": 10,
        "step_names": ["Supervisor", "PRSDD Compliance"],
    },
    {"key": "qa_admin", "weight": 10, "step_names": ["PRSDD Chief Admin"]},
    {"key": "lrd_chief_admin", "weight": 10, "step_names": ["LRD Chief Admin"]},
    {"key": "od_receiving", "weight": 10, "step_names": ["OD-Receiving"]},
    {
        "key": "od_releasing",
        "weight": 10,
        "step_names": ["OD-Releasing", "Releasing Officer"],
    },
]
_TERMINAL_RELEASE_STEPS = {"OD-RELEASING", "RELEASING OFFICER"}


from app.models.unit import Unit  # add this to the imports at the top of the file


def get_active_lead_assignment(
    db: Session, lead_user_id: int, member_user_id: int
) -> Optional[LeadAssignment]:
    return (
        db.query(LeadAssignment)
        .join(Unit, LeadAssignment.unit_id == Unit.id)
        .filter(
            Unit.lead_user_id == lead_user_id,
            LeadAssignment.member_user_id == member_user_id,
            LeadAssignment.is_active == True,  # noqa: E712
        )
        .first()
    )


def get_my_team(db: Session, lead_user_id: int) -> List[LeadAssignment]:
    return (
        db.query(LeadAssignment)
        .join(Unit, LeadAssignment.unit_id == Unit.id)
        .filter(
            Unit.lead_user_id == lead_user_id,
            LeadAssignment.is_active == True,  # noqa: E712
        )
        .all()
    )


def count_member_tasks(db: Session, member_user_id: int) -> int:
    return (
        db.query(func.count(ApplicationLogs.id))
        .filter(ApplicationLogs.user_id == member_user_id)
        .scalar()
        or 0
    )


# ── Bulk/batched counts — ONE grouped query per metric regardless of
# team size, instead of looping a per-member query N times. Used by
# build_team_overview so the my-team endpoint stays fast as teams grow. ──


def get_member_task_counts_map(db: Session, member_user_ids: List[int]) -> dict:
    if not member_user_ids:
        return {}
    rows = (
        db.query(ApplicationLogs.user_id, func.count(ApplicationLogs.id))
        .filter(ApplicationLogs.user_id.in_(member_user_ids))
        .group_by(ApplicationLogs.user_id)
        .all()
    )
    return {uid: count for uid, count in rows}


def get_member_in_progress_counts_map(db: Session, member_user_ids: List[int]) -> dict:
    if not member_user_ids:
        return {}
    status_expr = func.upper(func.trim(ApplicationLogs.application_status))
    rows = (
        db.query(ApplicationLogs.user_id, func.count(ApplicationLogs.id))
        .filter(
            ApplicationLogs.user_id.in_(member_user_ids),
            or_(
                ApplicationLogs.application_status.is_(None),
                status_expr.notin_(_TERMINAL_STATUSES),
            ),
        )
        .group_by(ApplicationLogs.user_id)
        .all()
    )
    return {uid: count for uid, count in rows}


def get_member_completed_counts_map(db: Session, member_user_ids: List[int]) -> dict:
    if not member_user_ids:
        return {}
    status_expr = func.upper(func.trim(ApplicationLogs.application_status))
    rows = (
        db.query(ApplicationLogs.user_id, func.count(ApplicationLogs.id))
        .filter(
            ApplicationLogs.user_id.in_(member_user_ids),
            status_expr.in_(_DONE_STATUSES),
        )
        .group_by(ApplicationLogs.user_id)
        .all()
    )
    return {uid: count for uid, count in rows}


def get_member_target_counts_map(db: Session, member_user_ids: List[int]) -> dict:
    if not member_user_ids:
        return {}
    rows = (
        db.query(ApplicationLogs.user_id, func.count(TargetAssignment.id))
        .join(
            TargetAssignment,
            TargetAssignment.application_log_id == ApplicationLogs.id,
        )
        .filter(
            ApplicationLogs.user_id.in_(member_user_ids),
            TargetAssignment.is_active == True,  # noqa: E712
        )
        .group_by(ApplicationLogs.user_id)
        .all()
    )
    return {uid: count for uid, count in rows}


def get_member_directors_target_counts_map(
    db: Session, member_user_ids: List[int]
) -> dict:
    if not member_user_ids:
        return {}
    rows = (
        db.query(DirectorsTarget.member_user_id, func.count(DirectorsTarget.id))
        .filter(
            DirectorsTarget.member_user_id.in_(member_user_ids),
            DirectorsTarget.is_active == True,  # noqa: E712
        )
        .group_by(DirectorsTarget.member_user_id)
        .all()
    )
    return {uid: count for uid, count in rows}


def get_completed_main_db_ids(db: Session, main_db_ids: List[int]) -> set:
    """
    Given a set of application ids (main_db_id), returns the subset
    that are ACTUALLY DONE RIGHT NOW — i.e. their most recent
    ApplicationLogs row (by created_at) has a done status.

    This is deliberately different from get_member_done_main_db_pairs:
    that helper checks whether a SPECIFIC MEMBER ever marked ANY of
    their own steps as done, even if the application later bounced
    back for another round — which produces false "completed" results
    for a currently-in-progress application the member simply passed
    through before. This helper looks only at the application's
    CURRENT state, matching what a person would actually see if they
    opened the task right now.
    """
    if not main_db_ids:
        return set()

    latest_subq = (
        db.query(
            ApplicationLogs.main_db_id.label("main_db_id"),
            func.max(ApplicationLogs.created_at).label("max_created_at"),
        )
        .filter(ApplicationLogs.main_db_id.in_(main_db_ids))
        .group_by(ApplicationLogs.main_db_id)
        .subquery()
    )

    latest_rows = (
        db.query(ApplicationLogs.main_db_id, ApplicationLogs.application_status)
        .join(
            latest_subq,
            (ApplicationLogs.main_db_id == latest_subq.c.main_db_id)
            & (ApplicationLogs.created_at == latest_subq.c.max_created_at),
        )
        .all()
    )

    status_expr_upper = lambda s: (s or "").strip().upper()  # noqa: E731
    return {
        main_db_id
        for main_db_id, status in latest_rows
        if status_expr_upper(status) in _DONE_STATUSES
    }


def get_member_target_completed_counts_map(
    db: Session, member_user_ids: List[int]
) -> dict:
    """
    Count of each member's ACTIVE TargetAssignments whose application
    is CURRENTLY (right now) in a done status — not just "was done at
    some point by this member on some earlier step." See
    get_completed_main_db_ids for why that distinction matters.
    """
    if not member_user_ids:
        return {}

    rows = (
        db.query(TargetAssignment.member_user_id, TargetAssignment.main_db_id)
        .filter(
            TargetAssignment.member_user_id.in_(member_user_ids),
            TargetAssignment.is_active == True,  # noqa: E712
        )
        .all()
    )
    main_db_ids = [main_db_id for _, main_db_id in rows]
    completed_ids = get_completed_main_db_ids(db, main_db_ids)

    counts = defaultdict(int)
    for uid, main_db_id in rows:
        if main_db_id in completed_ids:
            counts[uid] += 1
    return dict(counts)


def get_member_target_overdue_counts_map(
    db: Session, member_user_ids: List[int]
) -> dict:
    """
    Count of each member's ACTIVE TargetAssignments where
    target_end_date has passed and the application is NOT currently
    completed (same "completed" definition as
    get_member_target_completed_counts_map).
    """
    if not member_user_ids:
        return {}
    today = date.today()

    rows = (
        db.query(
            TargetAssignment.member_user_id,
            TargetAssignment.main_db_id,
            TargetAssignment.target_end_date,
        )
        .filter(
            TargetAssignment.member_user_id.in_(member_user_ids),
            TargetAssignment.is_active == True,  # noqa: E712
        )
        .all()
    )
    main_db_ids = [main_db_id for _, main_db_id, _ in rows]
    completed_ids = get_completed_main_db_ids(db, main_db_ids)

    counts = defaultdict(int)
    for uid, main_db_id, end_date in rows:
        is_completed = main_db_id in completed_ids
        if not is_completed and end_date is not None and end_date < today:
            counts[uid] += 1
    return dict(counts)


def count_member_directors_targets(db: Session, member_user_id: int) -> int:
    # Count directly off DirectorsTarget.member_user_id (captured at
    # targeting time) instead of joining through ApplicationLogs.id —
    # joining via application_log_id undercounts once the step changes
    # (new log id), and joining via main_db_id would OVERcount since an
    # application has multiple ApplicationLogs rows (one per step)
    # sharing the same main_db_id.
    return (
        db.query(func.count(DirectorsTarget.id))
        .filter(
            DirectorsTarget.member_user_id == member_user_id,
            DirectorsTarget.is_active == True,  # noqa: E712
        )
        .scalar()
        or 0
    )


# Steps that mark the "Supervisor" stage of an application (see
# APPLICATION_STAGE_WEIGHTS, key="supervisor"). Kept as a separate
# lookup here — instead of hardcoding the literal step name twice — so
# renaming a step in APPLICATION_STAGE_WEIGHTS keeps this in sync
# automatically.
_SUPERVISOR_STAGE_STEPS = {
    n.strip().upper()
    for stage in APPLICATION_STAGE_WEIGHTS
    if stage["key"] == "supervisor"
    for n in stage["step_names"]
}


def count_member_directors_targets_completed(db: Session, member_user_id: int) -> int:
    """
    USED FOR THE PER-MEMBER BADGE (e.g. "2/2" on a member's card).

    Counts this member's active Director's Targets where THIS MEMBER
    THEMSELVES completed their OWN assigned part of that application —
    i.e. there exists an ApplicationLogs row for that application
    (main_db_id) where user_id is THIS member AND its status is "done"
    (COMPLETED/CLOSED/RELEASED) — regardless of WHICH step that was.

    This reflects "the member finished their part and forwarded it,"
    not whether the application overall, or any specific stage, is done.
    """
    status_expr = func.upper(func.trim(ApplicationLogs.application_status))

    member_done_main_db_ids_subq = (
        db.query(ApplicationLogs.main_db_id)
        .filter(
            ApplicationLogs.user_id == member_user_id,
            status_expr.in_(_DONE_STATUSES),
        )
        .distinct()
        .subquery()
    )

    return (
        db.query(func.count(DirectorsTarget.id))
        .filter(
            DirectorsTarget.member_user_id == member_user_id,
            DirectorsTarget.is_active == True,  # noqa: E712
            DirectorsTarget.main_db_id.in_(
                db.query(member_done_main_db_ids_subq.c.main_db_id)
            ),
        )
        .scalar()
        or 0
    )


def count_member_directors_targets_supervisor_completed(
    db: Session, member_user_id: int
) -> int:
    """
    USED FOR THE TEAM/UNIT TARGET BADGE (e.g. "1/5 team target"),
    summed across every member of the unit on the frontend.

    Counts this member's active Director's Targets where THIS MEMBER
    THEMSELVES completed SPECIFICALLY the Supervisor stage (see
    _SUPERVISOR_STAGE_STEPS) of that application — i.e. there exists an
    ApplicationLogs row for that application where BOTH:
      - user_id is THIS member, AND
      - application_step is the Supervisor stage, AND
      - application_status is "done"

    Both conditions (ownership AND specific stage) must hold together —
    a member completing some OTHER step does not count, and someone
    ELSE completing the Supervisor step on the same application does
    not count either.
    """
    status_expr = func.upper(func.trim(ApplicationLogs.application_status))
    step_expr = func.upper(func.trim(ApplicationLogs.application_step))

    member_supervisor_done_main_db_ids_subq = (
        db.query(ApplicationLogs.main_db_id)
        .filter(
            ApplicationLogs.user_id == member_user_id,
            step_expr.in_(_SUPERVISOR_STAGE_STEPS),
            status_expr.in_(_DONE_STATUSES),
        )
        .distinct()
        .subquery()
    )

    return (
        db.query(func.count(DirectorsTarget.id))
        .filter(
            DirectorsTarget.member_user_id == member_user_id,
            DirectorsTarget.is_active == True,  # noqa: E712
            DirectorsTarget.main_db_id.in_(
                db.query(member_supervisor_done_main_db_ids_subq.c.main_db_id)
            ),
        )
        .scalar()
        or 0
    )


def count_member_targets(db: Session, member_user_id: int) -> int:
    return (
        db.query(func.count(TargetAssignment.id))
        .join(
            ApplicationLogs,
            TargetAssignment.application_log_id == ApplicationLogs.id,
        )
        .filter(
            ApplicationLogs.user_id == member_user_id,
            TargetAssignment.is_active == True,  # noqa: E712
        )
        .scalar()
        or 0
    )


def build_team_overview(db: Session, lead_user_id: int) -> List[TeamMemberOut]:
    assignments = get_my_team(db, lead_user_id)
    member_ids = [a.member_user_id for a in assignments]

    task_counts = get_member_task_counts_map(db, member_ids)
    target_counts = get_member_target_counts_map(db, member_ids)
    in_progress_counts = get_member_in_progress_counts_map(db, member_ids)
    completed_counts = get_member_completed_counts_map(db, member_ids)
    target_completed_counts = get_member_target_completed_counts_map(db, member_ids)
    target_overdue_counts = get_member_target_overdue_counts_map(db, member_ids)
    directors_target_counts = get_member_directors_target_counts_map(db, member_ids)

    result: List[TeamMemberOut] = []
    for a in assignments:
        result.append(
            TeamMemberOut(
                lead_assignment_id=a.id,
                member_user_id=a.member_user_id,
                member_name=(
                    f"{a.member.first_name} {a.member.surname}".strip()
                    if a.member
                    else ""
                ),
                lead_role=a.group.name if a.group else "",
                unit_id=a.unit_id,
                unit_name=a.unit.name if a.unit else "",
                assigned_at=a.assigned_at,
                task_count=task_counts.get(a.member_user_id, 0),
                target_count=target_counts.get(a.member_user_id, 0),
                in_progress_count=in_progress_counts.get(a.member_user_id, 0),
                completed_count=completed_counts.get(a.member_user_id, 0),
                target_completed_count=target_completed_counts.get(a.member_user_id, 0),
                target_overdue_count=target_overdue_counts.get(a.member_user_id, 0),
                directors_target_count=directors_target_counts.get(a.member_user_id, 0),
            )
        )
    return result


# ── Monitoring: EVERY team, not just the current lead's ──────────────
def get_all_active_lead_assignments(db: Session) -> List[LeadAssignment]:
    return (
        db.query(LeadAssignment)
        .filter(LeadAssignment.is_active == True)  # noqa: E712
        .all()
    )


def build_all_teams_overview(db: Session) -> List[AllTeamsMemberOut]:
    assignments = get_all_active_lead_assignments(db)
    member_ids = [a.member_user_id for a in assignments]

    # ── Bulk fetch: fixed number of queries
    task_counts = get_member_task_counts_map(db, member_ids)
    target_counts = get_member_target_counts_map(db, member_ids)
    in_progress_counts = get_member_in_progress_counts_map(db, member_ids)

    dtarget_rows = get_member_directors_target_rows(db, member_ids)
    done_pairs = get_member_done_main_db_pairs(db, member_ids)
    supervisor_done_pairs = get_member_supervisor_done_main_db_pairs(db, member_ids)

    dtarget_by_member = defaultdict(list)
    for dt in dtarget_rows:
        dtarget_by_member[dt.member_user_id].append(dt)

    directors_target_counts = {
        uid: len(rows) for uid, rows in dtarget_by_member.items()
    }
    directors_target_completed_counts = {}
    directors_target_supervisor_completed_counts = {}
    for uid, rows in dtarget_by_member.items():
        directors_target_completed_counts[uid] = sum(
            1 for dt in rows if (uid, dt.main_db_id) in done_pairs
        )
        directors_target_supervisor_completed_counts[uid] = sum(
            1 for dt in rows if (uid, dt.main_db_id) in supervisor_done_pairs
        )

    result: List[AllTeamsMemberOut] = []
    for a in assignments:
        unit = a.unit
        result.append(
            AllTeamsMemberOut(
                lead_assignment_id=a.id,
                member_user_id=a.member_user_id,
                member_name=(
                    f"{a.member.first_name} {a.member.surname}".strip()
                    if a.member
                    else ""
                ),
                lead_role=a.group.name if a.group else "",
                unit_id=a.unit_id,
                unit_name=unit.name if unit else "",
                assigned_at=a.assigned_at,
                task_count=task_counts.get(a.member_user_id, 0),
                target_count=target_counts.get(a.member_user_id, 0),
                directors_target_count=directors_target_counts.get(a.member_user_id, 0),
                directors_target_completed_count=directors_target_completed_counts.get(
                    a.member_user_id, 0
                ),
                directors_target_supervisor_completed_count=directors_target_supervisor_completed_counts.get(
                    a.member_user_id, 0
                ),
                in_progress_count=in_progress_counts.get(a.member_user_id, 0),
                lead_user_id=unit.lead_user_id if unit else None,
                lead_name=(
                    f"{unit.lead.first_name} {unit.lead.surname}".strip()
                    if unit and unit.lead
                    else ""
                ),
            )
        )
    return result


def get_application_history_map(db: Session, main_db_ids: List[int]) -> dict:
    """
    One query for ALL application_logs belonging to the given main_db_ids,
    grouped by main_db_id and ordered chronologically. Used to build both
    the progress bar and the hover "history" tooltip without an N+1 query
    per row.
    """
    if not main_db_ids:
        return {}
    history_rows = (
        db.query(ApplicationLogs)
        .filter(ApplicationLogs.main_db_id.in_(main_db_ids))
        .order_by(ApplicationLogs.main_db_id, ApplicationLogs.created_at.asc())
        .all()
    )
    # Resolve each log's owner name from the User table (user_name on the
    # log itself can be empty or just a username like "CDRR187").
    user_ids = {h.user_id for h in history_rows if h.user_id}
    names = {}
    if user_ids:
        for u in db.query(User).filter(User.id.in_(user_ids)).all():
            names[u.id] = f"{u.first_name} {u.surname}".strip()

    grouped = defaultdict(list)
    for h in history_rows:
        h._display_name = names.get(h.user_id)
        grouped[h.main_db_id].append(h)
    return grouped


def compute_application_progress(history: List[ApplicationLogs]) -> float:
    """
    Weighted per-stage checklist (as specified by Gids):
      Quality Evaluation .......... 40%
      Checker  ..................... +10%
      Supervisor .................... +10%
      QA Admin ...................... +10%
      LRD Chief Admin ............... +10%
      OD-Receiving ................... +10%
      OD-Releasing .................... +10%   (sums to 100%)

    A stage is credited ONCE its step has EVER shown a "done" status
    (Completed/Closed/Released) anywhere in the application's full
    history — an existence check, not a running/current-step position.
    This means if a step bounces back later (e.g. sent back to Quality
    Evaluation for another round), the percentage does NOT drop and
    does NOT add extra points either — it just stays at whatever was
    already earned. The application only ever reads 100% once the
    releasing stage itself (OD-Releasing / "Releasing Officer") is
    completed — which is also the last stage below, so both conditions
    agree by construction.

    ⚠️ CONFIRM WITH GIDS: the `step_names` below are a best guess based
    on the literal `application_step` values seen so far (Quality
    Evaluation, Checking, PRSDD Compliance, PRSDD Chief Admin, LRD
    Chief Admin, OD-Receiving, OD-Releasing). "Checker" / "Supervisor" /
    "QA Admin" don't appear verbatim as step text anywhere I've seen —
    please verify/correct which literal step maps to each stage below.
    """
    if not history:
        return 0.0

    def is_done(log: ApplicationLogs) -> bool:
        return (log.application_status or "").strip().upper() in _DONE_STATUSES

    # Terminal: the releasing step itself is completed -> 100%, full stop.
    for h in history:
        step_key = (h.application_step or "").strip().upper()
        if step_key in _TERMINAL_RELEASE_STEPS and is_done(h):
            return 100.0

    total = 0
    for stage in APPLICATION_STAGE_WEIGHTS:
        names = {n.strip().upper() for n in stage["step_names"]}
        earned = any(
            (h.application_step or "").strip().upper() in names and is_done(h)
            for h in history
        )
        if earned:
            total += stage["weight"]

    return min(100.0, float(total))


def build_application_history_entries(
    history: List[ApplicationLogs],
) -> List[ApplicationHistoryEntry]:
    return [
        ApplicationHistoryEntry(
            step=h.application_step,
            status=h.application_status,
            date=h.start_date or h.created_at,
            decision=h.application_decision,
            user_name=h.user_name,
        )
        for h in history
    ]


def _dedupe_latest_per_main_db(rows):
    """
    Given (log, main, target, dtarget) rows for ONE member, keep only the
    row with the most recent created_at per main_db_id. If the member
    touched the same application twice (e.g. Evaluator -> Checker ->
    back to Evaluator), only the latest pass shows as "their" task/
    target — reflects current standing instead of showing two rows for
    the same application. The earlier pass is still visible via
    application_history, just not duplicated as a second top-level row.
    """
    latest = {}
    for row in rows:
        log, main = row[0], row[1]
        key = main.DB_ID
        if key not in latest or log.created_at > latest[key][0].created_at:
            latest[key] = row
    return list(latest.values())


def get_member_tasks(db: Session, member_user_id: int) -> List[MemberTaskOut]:

    rows = (
        db.query(ApplicationLogs, MainDB, TargetAssignment, DirectorsTarget)
        .join(MainDB, ApplicationLogs.main_db_id == MainDB.DB_ID)
        .outerjoin(
            TargetAssignment,
            # Match by main_db_id AND member_user_id — a target belongs
            # to a specific PERSON on a specific application, not to the
            # application as a whole. Without the member check, a step
            # that briefly passes through another user (e.g. sent to
            # Checker for review) would incorrectly inherit the
            # Evaluator's target/completed status.
            (TargetAssignment.main_db_id == ApplicationLogs.main_db_id)
            & (TargetAssignment.member_user_id == ApplicationLogs.user_id)
            & (TargetAssignment.is_active == True),  # noqa: E712
        )
        .outerjoin(
            DirectorsTarget,
            # Same reasoning as TargetAssignment above — CDRR Target is
            # also captured per-member at targeting time.
            (DirectorsTarget.main_db_id == ApplicationLogs.main_db_id)
            & (DirectorsTarget.member_user_id == ApplicationLogs.user_id)
            & (DirectorsTarget.is_active == True),  # noqa: E712
        )
        .filter(ApplicationLogs.user_id == member_user_id)
        .all()
    )

    rows = _dedupe_latest_per_main_db(rows)

    main_db_ids = list({main.DB_ID for _, main, _, _ in rows})
    history_map = get_application_history_map(db, main_db_ids)

    return [
        _build_member_task_out(
            log, main, target, dtarget, history_map.get(main.DB_ID, [])
        )
        for log, main, target, dtarget in rows
    ]


def get_member_targeted_tasks(db: Session, member_user_id: int) -> List[MemberTaskOut]:
    """
    Lightweight variant of get_member_tasks — returns ONLY tasks that
    currently have an active TargetAssignment for this member, instead
    of every application_logs row the member has ever touched.

    Used by the Team Diagram, which only ever renders TARGETED tasks
    as cards (member stats like Total/Completed/In Progress come from
    the member's own count fields on `team`, not from this list). The
    full-history fetch was needlessly slow — 500KB+ for a member with
    a long history — for data that was immediately filtered down to a
    handful of rows on the frontend anyway.

    A TargetAssignment is scoped to an APPLICATION (main_db_id), not a
    step — but ApplicationLogs has one row per step, and this member
    may have touched the application at more than one step. Joining
    directly on main_db_id would return one row per matching step,
    duplicating the card for the same targeted application. Dedupe
    down to the most recent ApplicationLogs row per main_db_id so each
    targeted application shows exactly one card, reflecting its
    current step/status.
    """
    rows = (
        db.query(ApplicationLogs, MainDB, TargetAssignment, DirectorsTarget)
        .join(MainDB, ApplicationLogs.main_db_id == MainDB.DB_ID)
        .join(
            TargetAssignment,
            (TargetAssignment.main_db_id == ApplicationLogs.main_db_id)
            & (TargetAssignment.member_user_id == ApplicationLogs.user_id)
            & (TargetAssignment.is_active == True),  # noqa: E712
        )
        .outerjoin(
            DirectorsTarget,
            (DirectorsTarget.main_db_id == ApplicationLogs.main_db_id)
            & (DirectorsTarget.member_user_id == ApplicationLogs.user_id)
            & (DirectorsTarget.is_active == True),  # noqa: E712
        )
        .filter(ApplicationLogs.user_id == member_user_id)
        .order_by(ApplicationLogs.main_db_id, ApplicationLogs.created_at.desc())
        .all()
    )

    # Keep only the first (= most recent, due to the order_by above)
    # row per main_db_id.
    deduped = {}
    for log, main, target, dtarget in rows:
        if main.DB_ID not in deduped:
            deduped[main.DB_ID] = (log, main, target, dtarget)
    rows = list(deduped.values())

    main_db_ids = [main.DB_ID for _, main, _, _ in rows]
    history_map = get_application_history_map(db, main_db_ids)

    return [
        _build_member_task_out(
            log, main, target, dtarget, history_map.get(main.DB_ID, [])
        )
        for log, main, target, dtarget in rows
    ]


# ── Target assignment mutations ─────────────────────────────────────
def get_application_log(
    db: Session, application_log_id: int
) -> Optional[ApplicationLogs]:
    return (
        db.query(ApplicationLogs)
        .filter(ApplicationLogs.id == application_log_id)
        .first()
    )


def get_active_target_by_log(
    db: Session, application_log_id: int
) -> Optional[TargetAssignment]:
    return (
        db.query(TargetAssignment)
        .filter(
            TargetAssignment.application_log_id == application_log_id,
            TargetAssignment.is_active == True,  # noqa: E712
        )
        .first()
    )


def get_target_for_member(
    db: Session, main_db_id: int, member_user_id: int
) -> Optional[TargetAssignment]:
    """
    Fetches the target row for THIS member on THIS application, regardless
    of is_active — used to decide upsert vs insert. Scoped by
    (main_db_id, member_user_id) instead of application_log_id, so
    re-marking as target after the task moves to a new step (new log_id,
    same application, same member) updates the existing row instead of
    creating a duplicate.
    """
    return (
        db.query(TargetAssignment)
        .filter(
            TargetAssignment.main_db_id == main_db_id,
            TargetAssignment.member_user_id == member_user_id,
        )
        .first()
    )


def mark_as_target(
    db: Session,
    *,
    log: ApplicationLogs,
    lead_assignment: LeadAssignment,
    lead_user_id: int,
    payload: TargetAssignmentCreate,
) -> TargetAssignment:
    existing = get_target_for_member(db, log.main_db_id, log.user_id)

    if existing:
        existing.is_active = True
        existing.remarks = payload.remarks
        existing.target_start_date = payload.target_start_date
        existing.target_end_date = payload.target_end_date
        existing.lead_user_id = lead_user_id
        existing.lead_assignment_id = lead_assignment.id
        existing.untargeted_at = None
        db.commit()
        db.refresh(existing)
        return existing

    new_target = TargetAssignment(
        application_log_id=log.id,
        main_db_id=log.main_db_id,
        member_user_id=log.user_id,
        lead_user_id=lead_user_id,
        lead_assignment_id=lead_assignment.id,
        remarks=payload.remarks,
        target_start_date=payload.target_start_date,
        target_end_date=payload.target_end_date,
        is_active=True,
    )
    db.add(new_target)
    db.commit()
    db.refresh(new_target)
    return new_target


def unmark_as_target(db: Session, target: TargetAssignment) -> TargetAssignment:
    target.is_active = False
    target.untargeted_at = func.now()
    db.commit()
    db.refresh(target)
    return target


def get_application_logs_by_ids(
    db: Session, application_log_ids: List[int]
) -> List[ApplicationLogs]:
    return (
        db.query(ApplicationLogs)
        .filter(ApplicationLogs.id.in_(application_log_ids))
        .all()
    )


def bulk_mark_as_target(
    db: Session,
    *,
    logs: List[ApplicationLogs],
    lead_assignment_by_member: dict,
    lead_user_id: int,
    payload: TargetAssignmentBulkCreate,
) -> List[TargetAssignment]:
    """
    Marks several application_logs as target in one go, all with the same
    date range/remarks. lead_assignment_by_member maps member_user_id ->
    the LeadAssignment already validated by the route (one lookup per
    distinct member instead of per log).
    """
    results: List[TargetAssignment] = []

    for log in logs:
        lead_assignment = lead_assignment_by_member[log.user_id]
        existing = get_target_for_member(db, log.main_db_id, log.user_id)

        if existing:
            existing.is_active = True
            existing.remarks = payload.remarks
            existing.target_start_date = payload.target_start_date
            existing.target_end_date = payload.target_end_date
            existing.lead_user_id = lead_user_id
            existing.lead_assignment_id = lead_assignment.id
            existing.untargeted_at = None
            results.append(existing)
        else:
            new_target = TargetAssignment(
                application_log_id=log.id,
                main_db_id=log.main_db_id,
                member_user_id=log.user_id,
                lead_user_id=lead_user_id,
                lead_assignment_id=lead_assignment.id,
                remarks=payload.remarks,
                target_start_date=payload.target_start_date,
                target_end_date=payload.target_end_date,
                is_active=True,
            )
            db.add(new_target)
            results.append(new_target)

    db.commit()
    for r in results:
        db.refresh(r)
    return results


# ── Director's Target mutations ─────────────────────────────────────
def get_active_directors_target_by_main_db(
    db: Session, main_db_id: int
) -> Optional[DirectorsTarget]:
    # Looks up by main_db_id (the application) instead of
    # application_log_id (one step's row), so the target is found no
    # matter which step the application is currently on.
    return (
        db.query(DirectorsTarget)
        .filter(
            DirectorsTarget.main_db_id == main_db_id,
            DirectorsTarget.is_active == True,  # noqa: E712
        )
        .first()
    )


def get_directors_target_by_main_db(
    db: Session, main_db_id: int
) -> Optional[DirectorsTarget]:
    """Fetches the row regardless of is_active — used to decide upsert vs insert."""
    return (
        db.query(DirectorsTarget)
        .filter(DirectorsTarget.main_db_id == main_db_id)
        .first()
    )


def mark_as_directors_target(
    db: Session,
    *,
    log: ApplicationLogs,
    targeted_by_user_id: int,
    payload: DirectorsTargetCreate,
) -> DirectorsTarget:
    # Look up any existing target for this APPLICATION (main_db_id), not
    # just this specific log row — otherwise re-targeting an application
    # that already has a target from an earlier step creates a duplicate
    # row instead of updating the existing one.
    existing = get_directors_target_by_main_db(db, log.main_db_id)

    if existing:
        existing.application_log_id = log.id  # keep pointing at the current step
        existing.member_user_id = log.user_id
        existing.is_active = True
        existing.remarks = payload.remarks
        existing.target_start_date = payload.target_start_date
        existing.target_end_date = payload.target_end_date
        existing.targeted_by_user_id = targeted_by_user_id
        existing.targeted_at = func.now()
        existing.untargeted_at = None
        db.commit()
        db.refresh(existing)
        return existing

    new_target = DirectorsTarget(
        application_log_id=log.id,
        main_db_id=log.main_db_id,
        member_user_id=log.user_id,
        targeted_by_user_id=targeted_by_user_id,
        remarks=payload.remarks,
        target_start_date=payload.target_start_date,
        target_end_date=payload.target_end_date,
        is_active=True,
    )
    db.add(new_target)
    db.commit()
    db.refresh(new_target)
    return new_target


def bulk_mark_as_directors_target(
    db: Session,
    *,
    logs: List[ApplicationLogs],
    targeted_by_user_id: int,
    payload: DirectorsTargetBulkCreate,
) -> List[DirectorsTarget]:
    results: List[DirectorsTarget] = []

    for log in logs:
        # Same main_db_id-based lookup as mark_as_directors_target above.
        existing = get_directors_target_by_main_db(db, log.main_db_id)

        if existing:
            existing.application_log_id = log.id
            existing.member_user_id = log.user_id
            existing.is_active = True
            existing.remarks = payload.remarks
            existing.target_start_date = payload.target_start_date
            existing.target_end_date = payload.target_end_date
            existing.targeted_by_user_id = targeted_by_user_id
            existing.targeted_at = func.now()
            existing.untargeted_at = None
            results.append(existing)
        else:
            new_target = DirectorsTarget(
                application_log_id=log.id,
                main_db_id=log.main_db_id,
                member_user_id=log.user_id,
                targeted_by_user_id=targeted_by_user_id,
                remarks=payload.remarks,
                target_start_date=payload.target_start_date,
                target_end_date=payload.target_end_date,
                is_active=True,
            )
            db.add(new_target)
            results.append(new_target)

    db.commit()
    for r in results:
        db.refresh(r)
    return results


def unmark_as_directors_target(db: Session, target: DirectorsTarget) -> DirectorsTarget:
    target.is_active = False
    target.untargeted_at = func.now()
    db.commit()
    db.refresh(target)
    return target


_TERMINAL_STATUSES = _DONE_STATUSES | _STOPPED_STATUSES

_SE_STEPS = {"S&E"}


def latest_se_evaluator(history) -> Optional[str]:
    """User name on the most recent S&E-step log of the application
    (history is ordered oldest -> newest)."""
    for h in reversed(history or []):
        step = (h.application_step or "").strip().upper()
        name = (getattr(h, "_display_name", None) or h.user_name or "").strip()
        if step in _SE_STEPS and name:
            return name
    return None


def _build_member_task_out(log, main, target, dtarget, history) -> MemberTaskOut:
    return MemberTaskOut(
        log_id=log.id,
        db_id=main.DB_ID,
        dtn=main.DB_DTN,
        brand_name=main.DB_PROD_BR_NAME,
        step=log.application_step,
        status=log.application_status,
        entry_type=main.DB_ENTRY_TYPE or "ORIGINAL",
        app_type=main.DB_APP_TYPE,
        # ── NEW: Product Class + Processing Type — previously missing,
        #    which is why these columns rendered blank on the FE table.
        #    ⚠️ CONFIRM the exact MainDB attribute names with Gids/DBA —
        #    these follow the same DB_<COLUMN> naming convention as the
        #    other MainDB fields above (DB_PROD_CLASS_PRESCRIP maps to
        #    prod_class_prescrip, DB_PROCESSING_TYPE maps to
        #    processing_type). Adjust if the actual model attrs differ. ──
        prod_class_prescrip=getattr(main, "DB_PROD_CLASS_PRESCRIP", None),
        processing_type=getattr(main, "DB_PROCESSING_TYPE", None),
        se_evaluator=latest_se_evaluator(history),
        date_accomplished=log.accomplished_date,
        date_received_center=main.DB_DATE_RECEIVED_CENT,
        is_targeted=target is not None,
        target_assignment_id=target.id if target else None,
        target_start_date=target.target_start_date if target else None,
        target_end_date=target.target_end_date if target else None,
        target_remarks=target.remarks if target else None,
        application_progress_percent=compute_application_progress(history),
        application_history=build_application_history_entries(history),
        is_directors_target=dtarget is not None,
        directors_target_start_date=(dtarget.target_start_date if dtarget else None),
        directors_target_end_date=(dtarget.target_end_date if dtarget else None),
        directors_target_remarks=dtarget.remarks if dtarget else None,
    )


def count_member_in_progress_tasks(db: Session, member_user_id: int) -> int:
    """
    NULL status is also treated as 'in progress' (not yet done), not
    just statuses that fall outside the terminal list.
    """
    status_expr = func.upper(func.trim(ApplicationLogs.application_status))
    return (
        db.query(func.count(ApplicationLogs.id))
        .filter(
            ApplicationLogs.user_id == member_user_id,
            or_(
                ApplicationLogs.application_status.is_(None),
                status_expr.notin_(_TERMINAL_STATUSES),
            ),
        )
        .scalar()
        or 0
    )


# ── Shared server-side filtering/sorting for in-progress task lists ──
# Used by BOTH get_member_in_progress_tasks_paginated (single member)
# and get_unit_in_progress_tasks_paginated (whole unit), so filtering
# behaves identically on both tables and stays accurate regardless of
# which page is currently loaded — filtering client-side against only
# the loaded page silently misses matches that live on other pages.
def _apply_in_progress_task_filters(
    query,
    *,
    dtn: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    step: str | None = None,
    app_type: str | None = None,
    product_class: str | None = None,
    processing_type: str | None = None,
    entry_type: str | None = None,
    member_name: str | None = None,
    directors_target: str | None = None,
    member_ids: str | None = None,
):
    """
    Applies every optional filter to the query. All comparisons are
    case-insensitive "contains" matches (ILIKE), except directors_target
    (exact state) and the date range.

    NOTE: date_from/date_to compare directly against
    MainDB.DB_DATE_RECEIVED_CENT as a plain string. This only produces
    correct chronological ordering if the column is consistently stored
    as an ISO 'YYYY-MM-DD' string. ⚠️ Please confirm this holds for all
    rows — if the column can be stored in another format, this needs a
    real date cast instead of a string comparison.
    """
    if dtn:
        like = f"%{dtn}%"
        query = query.filter(
            or_(
                func.cast(MainDB.DB_DTN, String).ilike(like),
                MainDB.DB_PROD_BR_NAME.ilike(like),
            )
        )

    if date_from:
        query = query.filter(MainDB.DB_DATE_RECEIVED_CENT >= date_from)
    if date_to:
        query = query.filter(MainDB.DB_DATE_RECEIVED_CENT <= date_to)

    step_clause = _multi_clause(
        ApplicationLogs.application_step, step, null_as="Unspecified"
    )
    if step_clause is not None:
        query = query.filter(step_clause)

    app_type_clause = _multi_clause(MainDB.DB_APP_TYPE, app_type)
    if app_type_clause is not None:
        query = query.filter(app_type_clause)

    if product_class:
        query = query.filter(
            getattr(MainDB, "DB_PROD_CLASS_PRESCRIP").ilike(f"%{product_class}%")
        )

    if processing_type:
        query = query.filter(
            getattr(MainDB, "DB_PROCESSING_TYPE").ilike(f"%{processing_type}%")
        )

    # NULL entry type is displayed as "ORIGINAL", so selecting ORIGINAL
    # must also match NULL rows.
    entry_type_clause = _multi_clause(
        MainDB.DB_ENTRY_TYPE, entry_type, null_as="ORIGINAL"
    )
    if entry_type_clause is not None:
        query = query.filter(entry_type_clause)

    if member_name:
        like = f"%{member_name}%"
        query = query.filter(
            or_(
                User.first_name.ilike(like),
                User.surname.ilike(like),
                func.concat(User.first_name, " ", User.surname).ilike(like),
            )
        )

    if directors_target == "targeted":
        query = query.filter(DirectorsTarget.id.isnot(None))
    elif directors_target == "not_targeted":
        query = query.filter(DirectorsTarget.id.is_(None))

    ids = [int(v) for v in _split_multi(member_ids) if v.isdigit()]
    if ids:
        query = query.filter(ApplicationLogs.user_id.in_(ids))

    return query


# ── Column map for server-side sorting. Keys match the frontend
#    TaskTable column keys 1:1, so the FE can send sort_by=<column key>
#    straight from a header click with no translation table on either
#    side. ──
def _sortable_columns():
    return {
        "dtn": MainDB.DB_DTN,
        "date_received_center": MainDB.DB_DATE_RECEIVED_CENT,
        "prod_class_prescrip": getattr(MainDB, "DB_PROD_CLASS_PRESCRIP", None),
        "app_type": MainDB.DB_APP_TYPE,
        "processing_type": getattr(MainDB, "DB_PROCESSING_TYPE", None),
        "entry_type": MainDB.DB_ENTRY_TYPE,
        "step": ApplicationLogs.application_step,
        "member_name": User.first_name,
    }


def _apply_in_progress_task_sort(query, sort_by: str | None, sort_dir: str | None):
    if not sort_by:
        return query

    if sort_by == "directors_target":
        # Sort by whether the row currently has an active Director's
        # Target (targeted rows first when descending).
        sort_col = func.coalesce(func.cast(DirectorsTarget.id.isnot(None), Integer), 0)
    else:
        sort_col = _sortable_columns().get(sort_by)

    if sort_col is None:
        return query  # unknown sort_by — ignore instead of erroring

    return query.order_by(sort_col.desc() if sort_dir == "desc" else sort_col.asc())


def get_member_in_progress_tasks_paginated(
    db: Session,
    member_user_id: int,
    skip: int = 0,
    limit: int = 20,
    *,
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
):
    """
    Considers NULL status as "in progress" too, not just a status that's
    outside the terminal list.

    Switched the MainDB join to LEFT (outer) instead of INNER, for the
    same reason as the unit-wide version below: a task with no matching
    MainDB row should still show up (with fallback display values)
    instead of silently disappearing from the list and its count.
    """
    status_expr = func.upper(func.trim(ApplicationLogs.application_status))
    base_query = (
        db.query(ApplicationLogs, MainDB, TargetAssignment, DirectorsTarget)
        .outerjoin(MainDB, ApplicationLogs.main_db_id == MainDB.DB_ID)
        .outerjoin(
            TargetAssignment,
            (TargetAssignment.main_db_id == ApplicationLogs.main_db_id)
            & (TargetAssignment.member_user_id == ApplicationLogs.user_id)
            & (TargetAssignment.is_active == True),  # noqa: E712
        )
        .outerjoin(
            DirectorsTarget,
            (DirectorsTarget.main_db_id == ApplicationLogs.main_db_id)
            & (DirectorsTarget.member_user_id == ApplicationLogs.user_id)
            & (DirectorsTarget.is_active == True),  # noqa: E712
        )
        .filter(
            ApplicationLogs.user_id == member_user_id,
            or_(
                ApplicationLogs.application_status.is_(None),
                status_expr.notin_(_TERMINAL_STATUSES),
            ),
        )
    )

    base_query = _apply_in_progress_task_filters(
        base_query,
        dtn=dtn,
        date_from=date_from,
        date_to=date_to,
        step=step,
        app_type=app_type,
        product_class=product_class,
        processing_type=processing_type,
        entry_type=entry_type,
        directors_target=directors_target,
    )

    # Count AFTER filters, BEFORE sort/pagination, so `total` reflects
    # every matching row across all pages.
    total = base_query.count()

    base_query = _apply_in_progress_task_sort(base_query, sort_by, sort_dir)
    if not sort_by:
        base_query = base_query.order_by(ApplicationLogs.created_at.desc())

    rows = base_query.offset(skip).limit(limit).all()

    main_db_ids = list({main.DB_ID for _, main, _, _ in rows if main is not None})
    history_map = get_application_history_map(db, main_db_ids)

    result = [
        _build_member_task_out_safe(
            log,
            main,
            target,
            dtarget,
            history_map.get(main.DB_ID if main else None, []),
        )
        for log, main, target, dtarget in rows
    ]
    return result, total


def _group_unit_in_progress(
    db: Session, unit_id: int, group_col, fallback_label: str = "Unspecified"
) -> List[dict]:
    """
    Reusable grouped-count query — counts a unit's in-progress tasks,
    grouped by whichever column is passed in (step, app type, product
    class, processing type). Counts only — no task rows are fetched.
    Needs a LEFT JOIN to MainDB since app_type/prod_class/processing_type
    live there, not on ApplicationLogs.
    """
    status_expr = func.upper(func.trim(ApplicationLogs.application_status))
    rows = (
        db.query(
            func.coalesce(group_col, fallback_label).label("label"),
            func.count(ApplicationLogs.id).label("count"),
        )
        .join(LeadAssignment, LeadAssignment.member_user_id == ApplicationLogs.user_id)
        .outerjoin(MainDB, ApplicationLogs.main_db_id == MainDB.DB_ID)
        .filter(
            LeadAssignment.unit_id == unit_id,
            LeadAssignment.is_active == True,  # noqa: E712
            or_(
                ApplicationLogs.application_status.is_(None),
                status_expr.notin_(_TERMINAL_STATUSES),
            ),
        )
        .group_by(group_col)
        .order_by(func.count(ApplicationLogs.id).desc())
        .all()
    )
    return [{"label": r.label, "count": r.count} for r in rows]


# ── Column map for the per-label member breakdown — same 4 groupings
#    as get_unit_in_progress_summary, but keyed by the short names the
#    frontend sends (matches SUMMARY_TAB_TO_COLUMN on the FE). ──
def _unit_summary_group_column(group_by: str):
    return {
        "step": ApplicationLogs.application_step,
        "app_type": MainDB.DB_APP_TYPE,
        "product_class": getattr(MainDB, "DB_PROD_CLASS_PRESCRIP", None),
        "processing_type": getattr(MainDB, "DB_PROCESSING_TYPE", None),
    }.get(group_by)


def get_unit_in_progress_member_breakdown(
    db: Session, unit_id: int, group_by: str, label: str
) -> List[dict]:
    """
    Per-member counts for ONE specific bar of the unit's in-progress
    breakdown — e.g. group_by="step", label="Quality Evaluation" ->
    [{"member_name": "Nepsy Ucag", "count": 12}, ...].

    Mirrors _group_unit_in_progress's filtering (same unit scope, same
    "in progress" definition, same coalesce-to-fallback-label matching)
    but grouped by member instead of by the breakdown column, and
    additionally filtered down to just the one label that was hovered.
    """
    group_col = _unit_summary_group_column(group_by)
    if group_col is None:
        raise ValueError(f"Unknown group_by: {group_by}")

    fallback_label = "Unspecified"
    status_expr = func.upper(func.trim(ApplicationLogs.application_status))

    rows = (
        db.query(
            User.id.label("user_id"),
            User.first_name,
            User.surname,
            func.count(ApplicationLogs.id).label("count"),
        )
        .join(LeadAssignment, LeadAssignment.member_user_id == ApplicationLogs.user_id)
        .join(User, User.id == ApplicationLogs.user_id)
        .outerjoin(MainDB, ApplicationLogs.main_db_id == MainDB.DB_ID)
        .filter(
            LeadAssignment.unit_id == unit_id,
            LeadAssignment.is_active == True,  # noqa: E712
            or_(
                ApplicationLogs.application_status.is_(None),
                status_expr.notin_(_TERMINAL_STATUSES),
            ),
            func.coalesce(group_col, fallback_label) == label,
        )
        .group_by(User.id, User.first_name, User.surname)
        .order_by(func.count(ApplicationLogs.id).desc())
        .all()
    )

    return [
        {"member_name": f"{r.first_name} {r.surname}".strip(), "count": r.count}
        for r in rows
    ]


def get_unit_in_progress_summary(db: Session, unit_id: int) -> dict:
    """
    Multi-grouping breakdown for the Directors Diagram: by step, by app
    type, by product classification, by processing type — all in one
    response, so the FE doesn't need 4 separate calls.
    ⚠️ CONFIRM MainDB attr names DB_PROD_CLASS_PRESCRIP / DB_PROCESSING_TYPE
    with Gids/DBA — same caveat as _build_member_task_out above.
    """
    return {
        "by_step": _group_unit_in_progress(
            db, unit_id, ApplicationLogs.application_step
        ),
        "by_app_type": _group_unit_in_progress(db, unit_id, MainDB.DB_APP_TYPE),
        "by_product_class": _group_unit_in_progress(
            db, unit_id, getattr(MainDB, "DB_PROD_CLASS_PRESCRIP", None)
        ),
        "by_processing_type": _group_unit_in_progress(
            db, unit_id, getattr(MainDB, "DB_PROCESSING_TYPE", None)
        ),
    }


def get_unit_in_progress_tasks_paginated(
    db: Session,
    unit_id: int | None,
    skip: int = 0,
    limit: int = 20,
    step: str | None = None,
    app_type: str | None = None,
    product_class: str | None = None,
    processing_type: str | None = None,
    *,
    dtn: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    entry_type: str | None = None,
    member_name: str | None = None,
    directors_target: str | None = None,
    sort_by: str | None = None,
    sort_dir: str | None = None,
    member_ids: str | None = None,
    unit_ids: str | None = None,
):
    """
    All in-progress tasks for an entire unit(all active members),
    combined into one paginated list. Uses LEFT JOIN to MainDB and User
    so a row is never silently dropped just because it has no matching
    MainDB entry or User record — it still appears, with fallback
    values on the display fields instead.

    Every filter is applied server-side via _apply_in_progress_task_filters
    so `total` and the returned rows stay accurate no matter which page
    is requested. Filtering only the current page client-side would
    under-report matches once there is more than one page.
    """
    status_expr = func.upper(func.trim(ApplicationLogs.application_status))
    base_query = (
        db.query(ApplicationLogs, MainDB, TargetAssignment, DirectorsTarget, User)
        .join(
            LeadAssignment,
            (LeadAssignment.member_user_id == ApplicationLogs.user_id)
            & (LeadAssignment.unit_id.in_(_unit_id_list(unit_id, unit_ids)))
            & (LeadAssignment.is_active == True),  # noqa: E712
        )
        .outerjoin(MainDB, ApplicationLogs.main_db_id == MainDB.DB_ID)
        .outerjoin(User, User.id == ApplicationLogs.user_id)
        .outerjoin(
            TargetAssignment,
            (TargetAssignment.main_db_id == ApplicationLogs.main_db_id)
            & (TargetAssignment.is_active == True),  # noqa: E712
        )
        .outerjoin(
            DirectorsTarget,
            (DirectorsTarget.main_db_id == ApplicationLogs.main_db_id)
            & (DirectorsTarget.is_active == True),  # noqa: E712
        )
        .filter(
            or_(
                ApplicationLogs.application_status.is_(None),
                status_expr.notin_(_TERMINAL_STATUSES),
            )
        )
    )

    base_query = _apply_in_progress_task_filters(
        base_query,
        dtn=dtn,
        date_from=date_from,
        date_to=date_to,
        step=step,
        app_type=app_type,
        product_class=product_class,
        processing_type=processing_type,
        entry_type=entry_type,
        member_name=member_name,
        directors_target=directors_target,
        member_ids=member_ids,
    )

    total = base_query.count()

    base_query = _apply_in_progress_task_sort(base_query, sort_by, sort_dir)
    if not sort_by:
        base_query = base_query.order_by(ApplicationLogs.created_at.desc())

    rows = base_query.offset(skip).limit(limit).all()

    main_db_ids = list({main.DB_ID for _, main, _, _, _ in rows if main is not None})
    history_map = get_application_history_map(db, main_db_ids)

    result = []
    for log, main, target, dtarget, user in rows:
        history = history_map.get(main.DB_ID, []) if main else []
        base = _build_member_task_out_safe(log, main, target, dtarget, history)
        resolved_member_name = (
            f"{user.first_name} {user.surname}".strip() if user else None
        )
        result.append(
            UnitTaskOut(
                **base.model_dump(),
                member_user_id=log.user_id,
                member_name=resolved_member_name or "Unknown member",
            )
        )
    return result, total


def _build_member_task_out_safe(log, main, target, dtarget, history) -> MemberTaskOut:
    """
    Same as _build_member_task_out, but null-safe for `main` — since the
    join is now LEFT instead of INNER, it's possible for a task to have
    no matching MainDB row at all.
    """
    if main is None:
        return MemberTaskOut(
            log_id=log.id,
            db_id=log.main_db_id or 0,
            dtn=None,
            brand_name="(no matching record)",
            step=log.application_step,
            status=log.application_status,
            entry_type="ORIGINAL",
            app_type=None,
            prod_class_prescrip=None,
            processing_type=None,
            date_accomplished=log.accomplished_date,
            date_received_center=None,
            is_targeted=target is not None,
            target_assignment_id=target.id if target else None,
            target_start_date=target.target_start_date if target else None,
            target_end_date=target.target_end_date if target else None,
            target_remarks=target.remarks if target else None,
            application_progress_percent=0.0,
            application_history=[],
            is_directors_target=dtarget is not None,
            directors_target_start_date=(
                dtarget.target_start_date if dtarget else None
            ),
            directors_target_end_date=(dtarget.target_end_date if dtarget else None),
            directors_target_remarks=dtarget.remarks if dtarget else None,
        )
    return _build_member_task_out(log, main, target, dtarget, history)


# ── Directors Monitoring — org-wide snapshot + detailed list ────────
def get_directors_target_overview_summary(db: Session) -> dict:
    """
    Org-wide snapshot of every active Director's Target, for the
    Directors Monitoring tab. Buckets each target into completed /
    overdue / on_track, plus a per-unit breakdown.

    - "completed": same milestone used by the per-unit "team target"
      badge on the Directors Diagram (the owning member has a
      Supervisor-stage row marked done) — kept consistent across both
      views on purpose.
    - "overdue": target_end_date has passed and it is NOT completed.
    - "on_track": everything else (not yet due, not yet completed).
    """
    today = date.today()
    status_expr = func.upper(func.trim(ApplicationLogs.application_status))
    step_expr = func.upper(func.trim(ApplicationLogs.application_step))

    supervisor_done_pairs = set(
        db.query(ApplicationLogs.main_db_id, ApplicationLogs.user_id)
        .filter(
            step_expr.in_(_SUPERVISOR_STAGE_STEPS),
            status_expr.in_(_DONE_STATUSES),
        )
        .distinct()
        .all()
    )

    rows = (
        db.query(DirectorsTarget, LeadAssignment, Unit)
        .outerjoin(
            LeadAssignment,
            (LeadAssignment.member_user_id == DirectorsTarget.member_user_id)
            & (LeadAssignment.is_active == True),  # noqa: E712
        )
        .outerjoin(Unit, LeadAssignment.unit_id == Unit.id)
        .filter(DirectorsTarget.is_active == True)  # noqa: E712
        .all()
    )

    total = completed = overdue = on_track = 0
    by_unit: dict[str, dict] = {}

    for target, _lead_assignment, unit in rows:
        total += 1
        unit_name = unit.name if unit else "Unassigned"
        bucket = by_unit.setdefault(
            unit_name,
            {
                "unit_name": unit_name,
                "total": 0,
                "completed": 0,
                "overdue": 0,
                "on_track": 0,
            },
        )
        bucket["total"] += 1

        is_completed = (
            target.main_db_id,
            target.member_user_id,
        ) in supervisor_done_pairs
        is_overdue = (
            not is_completed
            and target.target_end_date is not None
            and target.target_end_date < today
        )

        if is_completed:
            completed += 1
            bucket["completed"] += 1
        elif is_overdue:
            overdue += 1
            bucket["overdue"] += 1
        else:
            on_track += 1
            bucket["on_track"] += 1

    return {
        "total": total,
        "completed": completed,
        "overdue": overdue,
        "on_track": on_track,
        "by_unit": sorted(by_unit.values(), key=lambda u: u["total"], reverse=True),
    }


def get_directors_targets_list_paginated(
    db: Session,
    skip: int = 0,
    limit: int = 20,
    *,
    dtn: str | None = None,
    unit_id: int | None = None,
    member_name: str | None = None,
    completion_status: str | None = None,  # "completed" | "overdue" | "on_track"
    sort_by: str | None = None,
    sort_dir: str | None = None,
):
    """
    Full detailed list of every active Director's Target across the
    whole org, for the Directors Monitoring tab. Each row includes the
    application's current step/status, its completion bucket
    (completed / overdue / on_track — same definitions as
    get_directors_target_overview_summary), and days remaining/overdue.

    Filtering, sorting, and pagination happen in Python after one bulk
    fetch — acceptable here since this is an occasional director
    dashboard, not a high-traffic endpoint, and it avoids fighting
    SQLAlchemy over a completion status that depends on computed
    history rather than a plain column.
    """
    today = date.today()
    status_expr = func.upper(func.trim(ApplicationLogs.application_status))
    step_expr = func.upper(func.trim(ApplicationLogs.application_step))

    supervisor_done_pairs = set(
        db.query(ApplicationLogs.main_db_id, ApplicationLogs.user_id)
        .filter(
            step_expr.in_(_SUPERVISOR_STAGE_STEPS),
            status_expr.in_(_DONE_STATUSES),
        )
        .distinct()
        .all()
    )

    query = (
        db.query(DirectorsTarget, MainDB, User, Unit)
        .outerjoin(MainDB, DirectorsTarget.main_db_id == MainDB.DB_ID)
        .outerjoin(User, User.id == DirectorsTarget.member_user_id)
        .outerjoin(
            LeadAssignment,
            (LeadAssignment.member_user_id == DirectorsTarget.member_user_id)
            & (LeadAssignment.is_active == True),  # noqa: E712
        )
        .outerjoin(Unit, LeadAssignment.unit_id == Unit.id)
        .filter(DirectorsTarget.is_active == True)  # noqa: E712
    )

    if dtn:
        like = f"%{dtn}%"
        query = query.filter(
            or_(
                func.cast(MainDB.DB_DTN, String).ilike(like),
                MainDB.DB_PROD_BR_NAME.ilike(like),
            )
        )
    if unit_id:
        query = query.filter(Unit.id == unit_id)
    if member_name:
        like = f"%{member_name}%"
        query = query.filter(
            or_(
                User.first_name.ilike(like),
                User.surname.ilike(like),
                func.concat(User.first_name, " ", User.surname).ilike(like),
            )
        )

    rows = query.all()

    main_db_ids = list({main.DB_ID for _, main, _, _ in rows if main is not None})
    history_map = get_application_history_map(db, main_db_ids)

    enriched = []
    for target, main, user, unit in rows:
        history = history_map.get(main.DB_ID, []) if main else []
        latest = history[-1] if history else None

        is_completed = (
            target.main_db_id,
            target.member_user_id,
        ) in supervisor_done_pairs
        is_overdue = (
            not is_completed
            and target.target_end_date is not None
            and target.target_end_date < today
        )
        bucket = (
            "completed" if is_completed else ("overdue" if is_overdue else "on_track")
        )

        days_remaining = None
        if target.target_end_date is not None:
            days_remaining = (target.target_end_date - today).days

        enriched.append(
            {
                "target_id": target.id,
                "log_id": target.application_log_id,
                "dtn": main.DB_DTN if main else None,
                "brand_name": main.DB_PROD_BR_NAME if main else None,
                "unit_name": unit.name if unit else "Unassigned",
                "member_name": (
                    f"{user.first_name} {user.surname}".strip() if user else "Unknown"
                ),
                "current_step": latest.application_step if latest else None,
                "current_status": latest.application_status if latest else None,
                "target_start_date": target.target_start_date,
                "target_end_date": target.target_end_date,
                "days_remaining": days_remaining,
                "completion_status": bucket,
                "remarks": target.remarks,
                "targeted_at": target.targeted_at,
            }
        )

    if completion_status:
        enriched = [e for e in enriched if e["completion_status"] == completion_status]

    total = len(enriched)

    sort_map = {
        "dtn": lambda e: (e["dtn"] or 0),
        "unit_name": lambda e: (e["unit_name"] or ""),
        "member_name": lambda e: (e["member_name"] or ""),
        "current_step": lambda e: (e["current_step"] or ""),
        "target_end_date": lambda e: (e["target_end_date"] or date.max),
        "days_remaining": lambda e: (
            e["days_remaining"] if e["days_remaining"] is not None else 999999
        ),
        "completion_status": lambda e: e["completion_status"],
    }
    if sort_by and sort_by in sort_map:
        enriched.sort(key=sort_map[sort_by], reverse=(sort_dir == "desc"))
    else:
        enriched.sort(key=lambda e: e["targeted_at"] or date.min, reverse=True)

    page_rows = enriched[skip : skip + limit]
    return page_rows, total


def get_member_directors_target_rows(
    db: Session, member_user_ids: List[int]
) -> List[DirectorsTarget]:
    if not member_user_ids:
        return []
    return (
        db.query(DirectorsTarget)
        .filter(
            DirectorsTarget.member_user_id.in_(member_user_ids),
            DirectorsTarget.is_active == True,  # noqa: E712
        )
        .all()
    )


def get_member_done_main_db_pairs(db: Session, member_user_ids: List[int]) -> set:
    """
    Set of (user_id, main_db_id) pairs where the member has a 'done'
    status on that application — regardless of which step.
    """
    if not member_user_ids:
        return set()
    status_expr = func.upper(func.trim(ApplicationLogs.application_status))
    rows = (
        db.query(ApplicationLogs.user_id, ApplicationLogs.main_db_id)
        .filter(
            ApplicationLogs.user_id.in_(member_user_ids),
            status_expr.in_(_DONE_STATUSES),
        )
        .distinct()
        .all()
    )
    return set(rows)


def get_member_supervisor_done_main_db_pairs(
    db: Session, member_user_ids: List[int]
) -> set:
    """
    Set of (user_id, main_db_id) pairs where SPECIFICALLY the Supervisor
    stage was marked 'done' by that member.
    """
    if not member_user_ids:
        return set()
    status_expr = func.upper(func.trim(ApplicationLogs.application_status))
    step_expr = func.upper(func.trim(ApplicationLogs.application_step))
    rows = (
        db.query(ApplicationLogs.user_id, ApplicationLogs.main_db_id)
        .filter(
            ApplicationLogs.user_id.in_(member_user_ids),
            step_expr.in_(_SUPERVISOR_STAGE_STEPS),
            status_expr.in_(_DONE_STATUSES),
        )
        .distinct()
        .all()
    )
    return set(rows)


# ── Completed tasks (last N days) — monitoring ─────────────────────────
from datetime import datetime as _dt, time as _time, timedelta as _timedelta

MAX_COMPLETED_WINDOW_DAYS = 90


def _completed_window(days: int):
    """(clamped days, start_of_window, end_of_window_exclusive).
    "Last 7 days" = today + the 6 days before it."""
    try:
        days = int(days)
    except (TypeError, ValueError):
        days = 7
    days = max(1, min(days, MAX_COMPLETED_WINDOW_DAYS))
    today = date.today()
    start = _dt.combine(today - _timedelta(days=days - 1), _time.min)
    end = _dt.combine(today + _timedelta(days=1), _time.min)  # exclusive
    return days, start, end


def _parse_iso_day(value):
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _completed_conditions(
    member_user_id: int, start, end, completed_from=None, completed_to=None
):
    """ApplicationLogs rows where THIS member finished their own step
    (done status) inside the window, optionally narrowed to a day range."""
    status_expr = func.upper(func.trim(ApplicationLogs.application_status))
    conds = [
        ApplicationLogs.user_id == member_user_id,
        status_expr.in_(_DONE_STATUSES),
        ApplicationLogs.accomplished_date.isnot(None),
        ApplicationLogs.accomplished_date >= start,
        ApplicationLogs.accomplished_date < end,
    ]
    cf = _parse_iso_day(completed_from)
    ct = _parse_iso_day(completed_to)
    if cf:
        conds.append(ApplicationLogs.accomplished_date >= _dt.combine(cf, _time.min))
    if ct:
        conds.append(
            ApplicationLogs.accomplished_date
            < _dt.combine(ct + _timedelta(days=1), _time.min)
        )
    return conds


def get_member_completed_tasks_paginated(
    db: Session,
    member_user_id: int,
    skip: int = 0,
    limit: int = 20,
    *,
    days: int = 7,
    dtn: str | None = None,
    date_from: str | None = None,  # Date Received Central — from
    date_to: str | None = None,  # Date Received Central — to
    completed_from: str | None = None,  # Date Completed — from (YYYY-MM-DD)
    completed_to: str | None = None,  # Date Completed — to   (YYYY-MM-DD)
    step: str | None = None,
    app_type: str | None = None,
    product_class: str | None = None,
    processing_type: str | None = None,
    entry_type: str | None = None,
    sort_by: str | None = None,
    sort_dir: str | None = None,
):
    """
    Tasks this member COMPLETED within the last `days` days (default 7),
    newest first. Same filter semantics as the in-progress tables.

    Returns (rows, total, days, daily_counts). `daily_counts` is the
    per-day number of completions that match every filter EXCEPT the
    Date Completed range, so the day chips on the FE stay stable while
    one day is selected.
    """
    days, start, end = _completed_window(days)
    filter_kwargs = dict(
        dtn=dtn,
        date_from=date_from,
        date_to=date_to,
        step=step,
        app_type=app_type,
        product_class=product_class,
        processing_type=processing_type,
        entry_type=entry_type,
    )

    rows_query = (
        db.query(ApplicationLogs, MainDB)
        .outerjoin(MainDB, ApplicationLogs.main_db_id == MainDB.DB_ID)
        .filter(
            *_completed_conditions(
                member_user_id, start, end, completed_from, completed_to
            )
        )
    )
    rows_query = _apply_in_progress_task_filters(rows_query, **filter_kwargs)
    total = rows_query.count()

    if sort_by == "date_accomplished":
        col = ApplicationLogs.accomplished_date
        rows_query = rows_query.order_by(
            col.desc() if sort_dir == "desc" else col.asc()
        )
    elif sort_by and sort_by != "member_name" and sort_by in _sortable_columns():
        rows_query = _apply_in_progress_task_sort(rows_query, sort_by, sort_dir)
        rows_query = rows_query.order_by(ApplicationLogs.accomplished_date.desc())
    else:
        rows_query = rows_query.order_by(
            ApplicationLogs.accomplished_date.desc(), ApplicationLogs.id.desc()
        )

    rows = rows_query.offset(skip).limit(limit).all()

    main_db_ids = list({main.DB_ID for _, main in rows if main is not None})
    history_map = get_application_history_map(db, main_db_ids)
    data = [
        _build_member_task_out_safe(
            log,
            main,
            None,  # lead target — not needed for monitoring completed work
            None,  # director's target
            history_map.get(main.DB_ID, []) if main else [],
        )
        for log, main in rows
    ]

    day_expr = func.date(ApplicationLogs.accomplished_date)
    counts_query = (
        db.query(day_expr, func.count(ApplicationLogs.id))
        .select_from(ApplicationLogs)
        .outerjoin(MainDB, ApplicationLogs.main_db_id == MainDB.DB_ID)
        .filter(*_completed_conditions(member_user_id, start, end))
    )
    counts_query = _apply_in_progress_task_filters(counts_query, **filter_kwargs)
    daily_counts = [
        {
            "day": d.isoformat() if hasattr(d, "isoformat") else str(d)[:10],
            "count": c,
        }
        for d, c in counts_query.group_by(day_expr).all()
        if d is not None
    ]

    return data, total, days, daily_counts


# ── In-progress matrix: Unit → Member × Year received by center ─────
def get_in_progress_year_matrix(
    db: Session,
    app_type: str | None = None,
    entry_type: str | None = None,
    step: str | None = None,
) -> dict:
    """
    One grouped query for the whole org: in-progress rows grouped by
    (unit, member, year of MainDB.DB_DATE_RECEIVED_CENT). Members with
    no in-progress rows are still listed (all zeros).

    Uses the same "in progress" definition and the same row counting as
    the Units overview, so totals match the unit cards.
    NOTE: the year is taken from the first 4 chars of the ISO
    'YYYY-MM-DD' string. Rows that don't start with 4 digits are
    counted under `no_date`.
    """
    from sqlalchemy import and_, true as sql_true

    status_expr = func.upper(func.trim(ApplicationLogs.application_status))
    year_expr = func.substr(MainDB.DB_DATE_RECEIVED_CENT, 1, 4)
    # same matching as the task endpoints, so the matrix numbers agree
    # with the popup
    _clauses = [
        c
        for c in (
            _multi_clause(MainDB.DB_APP_TYPE, app_type),
            _multi_clause(MainDB.DB_ENTRY_TYPE, entry_type, null_as="ORIGINAL"),
            _multi_clause(
                ApplicationLogs.application_step, step, null_as="Unspecified"
            ),
        )
        if c is not None
    ]
    filter_clause = and_(*_clauses) if _clauses else sql_true()

    count_rows = (
        db.query(
            LeadAssignment.unit_id,
            ApplicationLogs.user_id,
            year_expr.label("year"),
            func.count(ApplicationLogs.id).label("count"),
        )
        .select_from(ApplicationLogs)
        .join(
            LeadAssignment,
            (LeadAssignment.member_user_id == ApplicationLogs.user_id)
            & (LeadAssignment.is_active == True),  # noqa: E712
        )
        .outerjoin(MainDB, ApplicationLogs.main_db_id == MainDB.DB_ID)
        .filter(
            or_(
                ApplicationLogs.application_status.is_(None),
                status_expr.notin_(_TERMINAL_STATUSES),
            )
        )
        .filter(filter_clause)
        .group_by(LeadAssignment.unit_id, ApplicationLogs.user_id, year_expr)
        .all()
    )

    # (unit_id, user_id) -> {"counts": {year: n}, "no_date": n}
    cell = defaultdict(lambda: {"counts": defaultdict(int), "no_date": 0})
    years_seen = set()
    for unit_id, user_id, year, count in count_rows:
        bucket = cell[(unit_id, user_id)]
        if year and len(year) == 4 and year.isdigit():
            bucket["counts"][year] += count
            years_seen.add(year)
        else:
            bucket["no_date"] += count

    units: dict[int, dict] = {}
    for a in get_all_active_lead_assignments(db):
        unit = units.setdefault(
            a.unit_id,
            {
                "unit_id": a.unit_id,
                "unit_name": a.unit.name if a.unit else "",
                "counts": defaultdict(int),
                "no_date": 0,
                "total": 0,
                "members": [],
            },
        )
        bucket = cell.get((a.unit_id, a.member_user_id))
        counts = dict(bucket["counts"]) if bucket else {}
        no_date = bucket["no_date"] if bucket else 0
        total = sum(counts.values()) + no_date

        unit["members"].append(
            {
                "member_user_id": a.member_user_id,
                "lead_role": a.group.name if a.group else "",
                "member_name": (
                    f"{a.member.first_name} {a.member.surname}".strip()
                    if a.member
                    else ""
                ),
                "counts": counts,
                "no_date": no_date,
                "total": total,
            }
        )
        for y, n in counts.items():
            unit["counts"][y] += n
        unit["no_date"] += no_date
        unit["total"] += total

    unit_list = []
    for u in sorted(units.values(), key=lambda x: x["unit_name"] or ""):
        u["counts"] = dict(u["counts"])
        u["members"].sort(key=lambda m: m["member_name"] or "")
        unit_list.append(u)

    # All app types that currently have in-progress work (ignores the
    # filter, so the dropdown always lists every option)
    type_rows = (
        db.query(
            MainDB.DB_APP_TYPE, MainDB.DB_ENTRY_TYPE, ApplicationLogs.application_step
        )
        .select_from(ApplicationLogs)
        .join(
            LeadAssignment,
            (LeadAssignment.member_user_id == ApplicationLogs.user_id)
            & (LeadAssignment.is_active == True),  # noqa: E712
        )
        .join(MainDB, ApplicationLogs.main_db_id == MainDB.DB_ID)
        .filter(
            or_(
                ApplicationLogs.application_status.is_(None),
                status_expr.notin_(_TERMINAL_STATUSES),
            )
        )
        .distinct()
        .all()
    )
    app_types = sorted({r[0].strip() for r in type_rows if r[0] and r[0].strip()})
    entry_types = sorted({((r[1] or "").strip() or "ORIGINAL") for r in type_rows})
    steps = sorted({((r[2] or "").strip() or "Unspecified") for r in type_rows})

    return {
        "app_types": app_types,
        "entry_types": entry_types,
        "steps": steps,
        "years": sorted(years_seen),
        "grand_total": sum(u["total"] for u in unit_list),
        "units": unit_list,
    }


# ── In-progress step summary (drill-down popup side panel) ──────────
def get_in_progress_step_summary(
    db: Session,
    *,
    unit_id: int | None = None,
    member_user_id: int | None = None,
    year: str | None = None,
    app_type: str | None = None,
    entry_type: str | None = None,
    member_ids: str | None = None,
    unit_ids: str | None = None,
    step: str | None = None,
) -> List[dict]:
    """
    Count of in-progress rows per step for ONE member or ONE unit,
    optionally limited to a single received-by-center year. Uses the
    same "in progress" definition as the matrix, so the numbers match
    the cell that was clicked.
    """
    status_expr = func.upper(func.trim(ApplicationLogs.application_status))
    query = (
        db.query(
            ApplicationLogs.application_step.label("label"),
            func.count(ApplicationLogs.id).label("count"),
        )
        .select_from(ApplicationLogs)
        .outerjoin(MainDB, ApplicationLogs.main_db_id == MainDB.DB_ID)
        .filter(
            or_(
                ApplicationLogs.application_status.is_(None),
                status_expr.notin_(_TERMINAL_STATUSES),
            )
        )
    )

    if member_user_id is not None:
        query = query.filter(ApplicationLogs.user_id == member_user_id)
    elif unit_id is not None or unit_ids:
        query = query.join(
            LeadAssignment,
            (LeadAssignment.member_user_id == ApplicationLogs.user_id)
            & (LeadAssignment.unit_id.in_(_unit_id_list(unit_id, unit_ids)))
            & (LeadAssignment.is_active == True),  # noqa: E712
        )

    for clause in (
        _multi_clause(MainDB.DB_APP_TYPE, app_type),
        _multi_clause(MainDB.DB_ENTRY_TYPE, entry_type, null_as="ORIGINAL"),
        _multi_clause(ApplicationLogs.application_step, step, null_as="Unspecified"),
    ):
        if clause is not None:
            query = query.filter(clause)

    ids = [int(v) for v in _split_multi(member_ids) if v.isdigit()]
    if ids:
        query = query.filter(ApplicationLogs.user_id.in_(ids))

    if year and len(year) == 4 and year.isdigit():
        query = query.filter(
            MainDB.DB_DATE_RECEIVED_CENT >= f"{year}-01-01",
            MainDB.DB_DATE_RECEIVED_CENT <= f"{year}-12-31",
        )

    rows = (
        query.group_by(ApplicationLogs.application_step)
        .order_by(func.count(ApplicationLogs.id).desc())
        .all()
    )
    return [{"label": r.label or "Unspecified", "count": r.count} for r in rows]


# ── Multi-value filter helpers (FE joins selected checkboxes with "|") ──
def _split_multi(value: str | None) -> List[str]:
    if not value:
        return []
    return [v.strip() for v in value.split("|") if v.strip()]


def _multi_clause(column, value: str | None, *, null_as: str | None = None):
    """Case-insensitive EXACT match against any of the selected values.
    `null_as`: a selected value that should also match NULL rows."""
    values = [v.lower() for v in _split_multi(value)]
    if not values:
        return None
    conds = [func.lower(func.trim(column)).in_(values)]
    if null_as and null_as.lower() in values:
        conds.append(column.is_(None))
    return or_(*conds)


def _unit_id_list(unit_id: int | None, unit_ids: str | None) -> List[int]:
    """One unit id, or several joined with '|'."""
    if unit_id is not None:
        return [unit_id]
    return [int(v) for v in _split_multi(unit_ids) if v.isdigit()]


# ── Released per week (monitoring) ──────────────────────────────────
# An application counts as RELEASED when its releasing step is done
# (same rule compute_application_progress uses for 100%). The release
# date is the latest accomplished_date of that step.
_RELEASE_STEPS = {"OD-RELEASING", "RELEASING OFFICER"}

# Work stages. Everyone who handled one of these steps on a released
# application gets credit for it (one credit per person per application).
_STAGE_STEPS = {
    "evaluator": {"QUALITY EVALUATION", "S&E"},
    "checker": {"CHECKING", "S&E CHECKER"},
    "supervisor": {"SUPERVISOR", "S&E SUPERVISOR", "PRSDD COMPLIANCE", "COMPLIANCE"},
}
_STEP_TO_STAGE = {
    step: stage for stage, steps in _STAGE_STEPS.items() for step in steps
}
_STAGE_LABEL = {
    "evaluator": "Evaluator",
    "checker": "Checker",
    "supervisor": "Supervisor",
}
_STAGE_ORDER = ["evaluator", "checker", "supervisor"]
# Per-step labels (credit + badges are by STEP now, not by stage group)
_STEP_LABEL = {
    "S&E": "S&E",
    "QUALITY EVALUATION": "Quality Evaluation",
    "CHECKING": "Checking",
    "S&E CHECKER": "S&E Checker",
    "SUPERVISOR": "Supervisor",
    "S&E SUPERVISOR": "S&E Supervisor",
    "PRSDD COMPLIANCE": "PRSDD Compliance",
    "COMPLIANCE": "Compliance",
}
_STEP_ORDER = list(_STEP_LABEL.keys())


def _allowed_steps(credit: str | None) -> set:
    """credit = "all" | "step:S&E" | (old) "evaluator"/"checker"/"supervisor"."""
    c = (credit or "all").strip()
    if c.lower().startswith("step:"):
        wanted = {s.strip().upper() for s in c[5:].split("|") if s.strip()}
        return {s for s in wanted if s in _STEP_LABEL}
    if c.lower() in _STAGE_STEPS:
        return set(_STAGE_STEPS[c.lower()])
    return set(_STEP_TO_STAGE.keys())


# ── Credit rules shared by every "who did it" query ─────────────────
# 1) Logs that came from a re-route / re-assign / transfer never count.
# 2) For the S&E family only, the FIRST log of an application per step is
#    the one that counts (the application may come back to S&E many times).
_SE_FAMILY = {"S&E", "S&E SUPERVISOR", "S&E CHECKER"}
# Empty = scan every text column of application_logs. Put exact column
# names here (e.g. ("application_decision", "remarks")) to limit the scan.
_REROUTE_COLUMNS: tuple = ()
_REROUTE_KEYWORDS = (
    "re-route",
    "reroute",
    "re-assign",
    "reassign",
    "transferred from",
)


def _reroute_clause():
    """SQL clause that is true for a log row produced by a re-route /
    re-assign / transfer."""
    cols = []
    for col in ApplicationLogs.__table__.columns:
        if _REROUTE_COLUMNS:
            if col.name in _REROUTE_COLUMNS:
                cols.append(col)
        elif isinstance(col.type, String):
            cols.append(col)
    conds = [
        func.lower(func.coalesce(col, "")).like(f"%{kw}%")
        for col in cols
        for kw in _REROUTE_KEYWORDS
    ]
    return or_(*conds) if conds else None


def _log_credit_filters(db: Session, first_se_only: bool = True) -> list:
    """Filters to add to any query over ApplicationLogs that decides who
    gets credit for a step.

    first_se_only=True  -> S&E family counts only the FIRST log per
                           application per step (used by "Released").
    first_se_only=False -> every S&E-family log counts (used by
                           "Based on current Task").
    Re-route / re-assign / transfer logs are excluded in both modes.
    """
    step_u = func.upper(func.trim(ApplicationLogs.application_step))
    rr = _reroute_clause()
    filters = []
    if rr is not None:
        filters.append(not_(rr))

    if not first_se_only:
        return filters

    ranked_q = db.query(
        ApplicationLogs.id.label("id"),
        func.row_number()
        .over(
            partition_by=[ApplicationLogs.main_db_id, step_u],
            order_by=[ApplicationLogs.created_at.asc(), ApplicationLogs.id.asc()],
        )
        .label("rn"),
    ).filter(step_u.in_(_SE_FAMILY))
    if rr is not None:
        ranked_q = ranked_q.filter(not_(rr))
    ranked = ranked_q.subquery()
    first_ids = db.query(ranked.c.id).filter(ranked.c.rn == 1)

    filters.append(
        or_(
            step_u.is_(None),
            step_u.notin_(_SE_FAMILY),
            ApplicationLogs.id.in_(first_ids),
        )
    )
    return filters


MAX_RELEASED_WEEKS = 52


def _week_start(d: date) -> date:
    return d - _timedelta(days=d.weekday())  # Monday


def _chunks(items, size: int = 500):
    for i in range(0, len(items), size):
        yield items[i : i + size]


def _released_window(weeks, week_start: str | None):
    """(start_date, end_date_exclusive, [week start dates, oldest first])"""
    if week_start:
        ws = _parse_iso_day(week_start)
        if ws:
            ws = _week_start(ws)
            return ws, ws + _timedelta(days=7), [ws]
    try:
        n = int(weeks or 12)
    except (TypeError, ValueError):
        n = 12
    n = max(1, min(n, MAX_RELEASED_WEEKS))
    this_week = _week_start(date.today())
    first = this_week - _timedelta(days=7 * (n - 1))
    starts = [first + _timedelta(days=7 * i) for i in range(n)]
    return first, this_week + _timedelta(days=7), starts


def _released_rows(
    db: Session, start: date, end: date, include_rerouted: bool = False
) -> List[dict]:
    status_expr = func.upper(func.trim(ApplicationLogs.application_status))
    step_expr = func.upper(func.trim(ApplicationLogs.application_step))

    rel = (
        db.query(
            ApplicationLogs.main_db_id.label("main_db_id"),
            func.max(ApplicationLogs.accomplished_date).label("released_at"),
        )
        .filter(
            step_expr.in_(_RELEASE_STEPS),
            status_expr.in_(_DONE_STATUSES),
            ApplicationLogs.accomplished_date.isnot(None),
        )
        .group_by(ApplicationLogs.main_db_id)
        .subquery()
    )

    found = (
        db.query(
            rel.c.main_db_id,
            rel.c.released_at,
            MainDB.DB_DTN,
            MainDB.DB_PROD_BR_NAME,
            MainDB.DB_APP_TYPE,
            MainDB.DB_ENTRY_TYPE,
            MainDB.DB_DATE_RECEIVED_CENT,
            getattr(MainDB, "DB_PROD_CLASS_PRESCRIP"),
            getattr(MainDB, "DB_PROCESSING_TYPE"),
        )
        .select_from(rel)
        .join(MainDB, MainDB.DB_ID == rel.c.main_db_id)
        .filter(
            rel.c.released_at >= _dt.combine(start, _time.min),
            rel.c.released_at < _dt.combine(end, _time.min),
        )
        .all()
    )

    # Who handled which stage of each application. Logs are read oldest ->
    # newest, so latest_of[main_id][stage] ends up as the latest person.
    ids = [r[0] for r in found]
    handlers_of: dict = defaultdict(dict)  # main_id -> {user_id: {stages}}
    latest_of: dict = defaultdict(dict)  # main_id -> {stage: user_id}
    steps_of: dict = defaultdict(dict)  # main_id -> {user_id: {STEP, ...}}
    qe_of: dict = {}  # main_id -> latest Quality Evaluation user_id
    se_of: dict = {}  # main_id -> S&E user_id
    for chunk in _chunks(ids):
        logs = (
            db.query(
                ApplicationLogs.main_db_id,
                ApplicationLogs.user_id,
                step_expr,
            )
            .filter(
                ApplicationLogs.main_db_id.in_(chunk),
                step_expr.in_(list(_STEP_TO_STAGE.keys())),
                ApplicationLogs.user_id.isnot(None),
                *_log_credit_filters(db),
            )
            .order_by(ApplicationLogs.main_db_id, ApplicationLogs.created_at.asc())
            .all()
        )
        for main_id, uid, step in logs:
            stage = _STEP_TO_STAGE.get((step or "").strip().upper())
            if not stage:
                continue
            step_key = (step or "").strip().upper()
            handlers_of[main_id].setdefault(uid, set()).add(stage)
            latest_of[main_id][stage] = uid
            steps_of[main_id].setdefault(uid, set()).add(step_key)
            if step_key == "QUALITY EVALUATION":
                qe_of[main_id] = uid
            elif step_key == "S&E":
                se_of[main_id] = uid

    # Optional: credit the re-routed Quality Evaluation owner when there is
    # no regular Quality Evaluation log
    rr = _reroute_clause() if include_rerouted else None
    if rr is not None:
        for chunk in _chunks(ids):
            rerouted = (
                db.query(ApplicationLogs.main_db_id, ApplicationLogs.user_id)
                .filter(
                    ApplicationLogs.main_db_id.in_(chunk),
                    step_expr == "QUALITY EVALUATION",
                    ApplicationLogs.user_id.isnot(None),
                    rr,
                )
                .order_by(ApplicationLogs.created_at.asc(), ApplicationLogs.id.asc())
                .all()
            )
            # later logs overwrite earlier ones, so the latest owner wins
            for main_id, uid in dict(rerouted).items():
                if main_id in qe_of:
                    continue
                qe_of[main_id] = uid
                handlers_of[main_id].setdefault(uid, set()).add("evaluator")
                steps_of[main_id].setdefault(uid, set()).add("QUALITY EVALUATION")

    user_ids = {uid for h in handlers_of.values() for uid in h}
    names: dict = {}
    for chunk in _chunks(list(user_ids)):
        for u in db.query(User).filter(User.id.in_(chunk)).all():
            names[u.id] = f"{u.first_name} {u.surname}".strip()

    out = []
    for (
        main_id,
        released_at,
        dtn,
        brand,
        app_type,
        entry_type,
        received,
        prod_class,
        proc_type,
    ) in found:
        latest = latest_of.get(main_id, {})
        # Evaluator column: Quality Evaluation owner only (S&E is separate)
        ev_id = qe_of.get(main_id)
        received_day = _parse_iso_day(received)
        out.append(
            {
                "main_db_id": main_id,
                "dtn": dtn,
                "brand_name": brand,
                "released_at": released_at,
                "handlers": handlers_of.get(main_id, {}),
                "handler_steps": steps_of.get(main_id, {}),
                "evaluator_id": ev_id,
                "evaluator_name": names.get(ev_id) or "Unassigned",
                "se_name": names.get(se_of.get(main_id)),
                "checker_name": names.get(latest.get("checker")),
                "supervisor_name": names.get(latest.get("supervisor")),
                "names": names,
                "app_type": app_type,
                "entry_type": entry_type or "ORIGINAL",
                "prod_class_prescrip": prod_class,
                "processing_type": proc_type,
                "date_received_center": received,
                "tat_days": (
                    (released_at.date() - received_day).days if received_day else None
                ),
            }
        )
    return out


def _filter_released(rows: List[dict], app_type=None, entry_type=None) -> List[dict]:
    apps = {v.lower() for v in _split_multi(app_type)}
    entries = {v.lower() for v in _split_multi(entry_type)}

    def ok(r):
        if apps and (r["app_type"] or "").strip().lower() not in apps:
            return False
        if entries and (r["entry_type"] or "").strip().lower() not in entries:
            return False
        return True

    return [r for r in rows if ok(r)]


def _credited(row: dict, credit: str | None) -> dict:
    """{user_id: {STEPS}} credited for this release, limited to the
    steps allowed by `credit`."""
    allowed = _allowed_steps(credit)
    out = {}
    for u, steps in row["handler_steps"].items():
        hit = steps & allowed
        if hit:
            out[u] = hit
    return out


# ── "Current task" completions: tasks a person finished themselves ──
def _completed_stage_steps(credit: str | None) -> List[str]:
    return list(_allowed_steps(credit))


def _completed_query(db, start, end, credit, app_type, entry_type, *cols):
    """ApplicationLogs rows where the OWNER of the row (user_id) finished
    their own step (done status) inside [start, end)."""
    status_expr = func.upper(func.trim(ApplicationLogs.application_status))
    step_expr = func.upper(func.trim(ApplicationLogs.application_step))
    q = (
        db.query(*cols)
        .select_from(ApplicationLogs)
        .join(MainDB, ApplicationLogs.main_db_id == MainDB.DB_ID)
        .filter(
            ApplicationLogs.user_id.isnot(None),
            status_expr.in_(_DONE_STATUSES),
            step_expr.in_(_completed_stage_steps(credit)),
            ApplicationLogs.accomplished_date.isnot(None),
            ApplicationLogs.accomplished_date >= _dt.combine(start, _time.min),
            ApplicationLogs.accomplished_date < _dt.combine(end, _time.min),
            *_log_credit_filters(db, first_se_only=False),
        )
    )
    for clause in (
        _multi_clause(MainDB.DB_APP_TYPE, app_type),
        _multi_clause(MainDB.DB_ENTRY_TYPE, entry_type, null_as="ORIGINAL"),
    ):
        if clause is not None:
            q = q.filter(clause)
    return q


def get_released_by_week(
    db: Session,
    weeks: int = 12,
    app_type: str | None = None,
    entry_type: str | None = None,
    credit: str | None = "all",
) -> dict:
    start, end, week_starts = _released_window(weeks, None)
    all_rows = _released_rows(db, start, end)

    app_types = sorted(
        {
            (r["app_type"] or "").strip()
            for r in all_rows
            if (r["app_type"] or "").strip()
        }
    )
    entry_types = sorted({(r["entry_type"] or "").strip() for r in all_rows})
    rows = _filter_released(all_rows, app_type, entry_type)

    keys = [w.isoformat() for w in week_starts]
    week_totals = {k: 0 for k in keys}  # distinct released applications
    completed_week_totals = {k: 0 for k in keys}
    people: dict = {}

    def _person(uid, name):
        return people.setdefault(
            uid,
            {
                "evaluator_id": uid,
                "evaluator_name": name,
                "roles": set(),
                "counts": {},
                "total": 0,
                "completed_counts": {},
                "completed_total": 0,
            },
        )

    # ── Based on Application Released (dati) ──
    for r in rows:
        k = _week_start(r["released_at"].date()).isoformat()
        if k not in week_totals:
            continue
        week_totals[k] += 1
        credited = _credited(r, credit) or {None: set()}
        for uid, stages in credited.items():
            p = _person(
                uid,
                r["names"].get(uid, "Unknown") if uid is not None else "Unassigned",
            )
            p["roles"] |= stages
            p["counts"][k] = p["counts"].get(k, 0) + 1
            p["total"] += 1

    # ── Based on current Task (bago) ──
    done_rows = _completed_query(
        db,
        start,
        end,
        credit,
        app_type,
        entry_type,
        ApplicationLogs.user_id,
        ApplicationLogs.main_db_id,
        ApplicationLogs.accomplished_date,
        func.upper(func.trim(ApplicationLogs.application_step)),
    ).all()

    extra_ids = {r[0] for r in done_rows if r[0] not in people}
    extra_names: dict = {}
    for chunk in _chunks(list(extra_ids)):
        for u in db.query(User).filter(User.id.in_(chunk)).all():
            extra_names[u.id] = f"{u.first_name} {u.surname}".strip()

    # Every finished log counts, so an application that comes back to
    # the same person (S&E twice in one week) is counted each time.
    for uid, main_id, acc, step in done_rows:
        k = _week_start(acc.date()).isoformat()
        if k not in completed_week_totals:
            continue
        p = _person(
            uid,
            extra_names.get(uid)
            or (people.get(uid) or {}).get("evaluator_name", "Unknown"),
        )
        p["roles"].add(step)  # badge = the step they actually finished
        p["completed_counts"][k] = p["completed_counts"].get(k, 0) + 1
        p["completed_total"] += 1
        completed_week_totals[k] += 1

    evaluators = []
    for p in sorted(
        people.values(),
        key=lambda e: (
            e["evaluator_id"] is None,
            -e["total"],
            -e["completed_total"],
            e["evaluator_name"],
        ),
    ):
        p["roles"] = [_STEP_LABEL[s] for s in _STEP_ORDER if s in p["roles"]]
        evaluators.append(p)

    return {
        "weeks": [
            {"start": w.isoformat(), "end": (w + _timedelta(days=6)).isoformat()}
            for w in week_starts
        ],
        "evaluators": evaluators,
        "week_totals": week_totals,
        "total": sum(week_totals.values()),
        "completed_week_totals": completed_week_totals,
        "completed_total": sum(completed_week_totals.values()),
        "app_types": app_types,
        "entry_types": entry_types,
    }


def get_released_tasks_paginated(
    db: Session,
    skip: int = 0,
    limit: int = 20,
    *,
    weeks: int = 12,
    week_start: str | None = None,
    evaluator_id: str | None = None,  # "12", "12|15", or "none" (= Unassigned)
    dtn: str | None = None,
    app_type: str | None = None,
    entry_type: str | None = None,
    credit: str | None = "all",
    sort_by: str | None = None,
    sort_dir: str | None = None,
    include_rerouted: bool = False,
):
    start, end, _ = _released_window(weeks, week_start)
    rows = _filter_released(
        _released_rows(db, start, end, include_rerouted), app_type, entry_type
    )

    if evaluator_id:
        wanted = _split_multi(evaluator_id)
        want_none = "none" in [w.lower() for w in wanted]
        want_ids = {int(w) for w in wanted if w.isdigit()}

        def match(r):
            credited = _credited(r, credit)
            if not credited:
                return want_none
            return any(u in want_ids for u in credited)

        rows = [r for r in rows if match(r)]

    if dtn:
        q = dtn.strip().lower()
        rows = [
            r
            for r in rows
            if q in str(r["dtn"] or "").lower() or q in (r["brand_name"] or "").lower()
        ]

    sort_map = {
        "released_at": lambda r: r["released_at"],
        "dtn": lambda r: r["dtn"] or 0,
        "evaluator": lambda r: (r["evaluator_name"] or "").lower(),
        "tat_days": lambda r: r["tat_days"] if r["tat_days"] is not None else -1,
        "app_type": lambda r: (r["app_type"] or "").lower(),
    }
    key = sort_map.get(sort_by or "released_at", sort_map["released_at"])
    reverse = (sort_dir != "asc") if sort_by is None else (sort_dir == "desc")
    rows.sort(key=key, reverse=reverse)

    return rows[skip : skip + limit], len(rows)


def _action_clause(action: str | None):
    """Case-insensitive exact match on the log's action (application_decision).
    "No action" also matches NULL / empty."""
    values = [v.lower() for v in _split_multi(action)]
    if not values:
        return None
    col = func.lower(func.trim(ApplicationLogs.application_decision))
    conds = [col.in_(values)]
    if "no action" in values:
        conds += [ApplicationLogs.application_decision.is_(None), col == ""]
    return or_(*conds)


def _completed_dedup_rows(
    db: Session,
    *,
    weeks: int = 12,
    week_start: str | None = None,
    user_id: str | None = None,
    dtn: str | None = None,
    app_type: str | None = None,
    entry_type: str | None = None,
    credit: str | None = "all",
    action: str | None = None,
    step: str | None = None,
    day: str | None = None,
) -> List[dict]:
    """One row per (person, application, week) — the same rule as the
    'current task' column of the matrix."""
    start, end, _ = _released_window(weeks, week_start)
    q = _completed_query(
        db,
        start,
        end,
        credit,
        app_type,
        entry_type,
        ApplicationLogs.user_id,
        ApplicationLogs.main_db_id,
        ApplicationLogs.accomplished_date,
        ApplicationLogs.application_step,
        MainDB.DB_DTN,
        MainDB.DB_PROD_BR_NAME,
        MainDB.DB_APP_TYPE,
        MainDB.DB_ENTRY_TYPE,
        MainDB.DB_DATE_RECEIVED_CENT,
        getattr(MainDB, "DB_PROD_CLASS_PRESCRIP"),
        getattr(MainDB, "DB_PROCESSING_TYPE"),
        ApplicationLogs.application_decision,
    )

    ids = [int(v) for v in _split_multi(user_id) if v.isdigit()]
    if ids:
        q = q.filter(ApplicationLogs.user_id.in_(ids))
    if dtn:
        like = f"%{dtn.strip()}%"
        q = q.filter(
            or_(
                func.cast(MainDB.DB_DTN, String).ilike(like),
                MainDB.DB_PROD_BR_NAME.ilike(like),
            )
        )
    action_c = _action_clause(action)
    if action_c is not None:
        q = q.filter(action_c)
    step_c = _multi_clause(
        ApplicationLogs.application_step, step, null_as="Unspecified"
    )
    if step_c is not None:
        q = q.filter(step_c)

    out: List[dict] = []
    for (
        uid,
        main_id,
        acc,
        step_,
        dtn_,
        brand,
        app,
        entry,
        recv,
        pc,
        pt,
        decision,
    ) in q.all():
        out.append(
            {
                "main_db_id": main_id,
                "dtn": dtn_,
                "brand_name": brand,
                "completed_at": acc,
                "user_id": uid,
                "step": step_,
                "action": (decision or "").strip() or "No action",
                "app_type": app,
                "entry_type": entry or "ORIGINAL",
                "prod_class_prescrip": pc,
                "processing_type": pt,
                "date_received_center": recv,
            }
        )
    day_c = _parse_iso_day(day)
    if day_c:
        out = [r for r in out if r["completed_at"].date() == day_c]
    return out


def _application_state_map(db: Session, main_db_ids: List[int]) -> dict:
    """{main_db_id: (app_status, current_step)} for the whole application,
    regardless of who owns the log shown in the table."""
    state: dict = {}
    for chunk in _chunks(main_db_ids):
        db_status = {
            main_id: (app_status or "").strip().upper()
            for main_id, app_status in db.query(MainDB.DB_ID, MainDB.DB_APP_STATUS)
            .filter(MainDB.DB_ID.in_(chunk))
            .all()
        }
        completed_ids = {i for i, s in db_status.items() if s == "COMPLETED"}

        logs = (
            db.query(
                ApplicationLogs.main_db_id,
                ApplicationLogs.application_step,
                ApplicationLogs.application_status,
            )
            .filter(ApplicationLogs.main_db_id.in_(chunk))
            .order_by(ApplicationLogs.created_at.asc(), ApplicationLogs.id.asc())
            .all()
        )

        latest_step: dict = {}
        open_step: dict = {}
        for main_id, step, log_status in logs:
            step_name = (step or "").strip()
            status_name = (log_status or "").strip().upper()
            latest_step[main_id] = step_name
            if status_name not in _TERMINAL_STATUSES:
                open_step[main_id] = step_name
            if step_name.upper() in _RELEASE_STEPS and status_name in _DONE_STATUSES:
                completed_ids.add(main_id)

        for main_id in chunk:
            if db_status.get(main_id) == "CANCELLED":
                state[main_id] = ("CANCELLED", None)
            elif main_id in completed_ids:
                state[main_id] = ("COMPLETED", None)
            else:
                step_name = open_step.get(main_id) or latest_step.get(main_id)
                state[main_id] = ("IN PROGRESS", step_name or None)
    return state


def get_completed_tasks_paginated(
    db: Session,
    skip: int = 0,
    limit: int = 20,
    *,
    weeks: int = 12,
    week_start: str | None = None,
    user_id: str | None = None,  # "12", "12|15"
    dtn: str | None = None,
    app_type: str | None = None,
    entry_type: str | None = None,
    credit: str | None = "all",
    action: str | None = None,  # "A|B"
    step: str | None = None,  # "A|B"
    day: str | None = None,  # "YYYY-MM-DD"
):
    rows = _completed_dedup_rows(
        db,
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
    rows.sort(key=lambda r: r["completed_at"], reverse=True)
    total = len(rows)
    page_rows = rows[skip : skip + limit]

    names: dict = {}
    uids = list({r["user_id"] for r in page_rows})
    if uids:
        for u in db.query(User).filter(User.id.in_(uids)).all():
            names[u.id] = f"{u.first_name} {u.surname}".strip()
    states = _application_state_map(db, list({r["main_db_id"] for r in page_rows}))
    for r in page_rows:
        r["user_name"] = names.get(r["user_id"], "Unknown")
        r["app_status"], r["current_step"] = states.get(r["main_db_id"], (None, None))

    return page_rows, total


def get_completed_summary(
    db: Session,
    *,
    weeks: int = 12,
    week_start: str | None = None,
    user_id: str | None = None,
    app_type: str | None = None,
    entry_type: str | None = None,
    credit: str | None = "all",
) -> dict:
    """Counts per action and per step for the graphs. Depends only on the
    clicked scope (not on search / action / step filters), so every bar
    stays visible while one is selected."""
    rows = _completed_dedup_rows(
        db,
        weeks=weeks,
        week_start=week_start,
        user_id=user_id,
        app_type=app_type,
        entry_type=entry_type,
        credit=credit,
    )
    by_action: dict = defaultdict(int)
    by_step: dict = defaultdict(int)
    by_day: dict = defaultdict(int)
    for r in rows:
        by_action[r["action"]] += 1
        by_step[(r["step"] or "").strip() or "Unspecified"] += 1
        by_day[r["completed_at"].date().isoformat()] += 1

    def _sorted(d):
        return [
            {"label": k, "count": v}
            for k, v in sorted(d.items(), key=lambda kv: (-kv[1], kv[0]))
        ]

    # Per PERSON: applications where that person has more than one
    # finished log in this scope.
    per_user_app: dict = {}
    for r in rows:
        a = per_user_app.setdefault(
            (r["user_id"], r["main_db_id"]),
            {"dtn": r["dtn"], "brand_name": r["brand_name"], "count": 0},
        )
        a["count"] += 1

    by_user: dict = defaultdict(list)
    for (uid, _main_id), a in per_user_app.items():
        if a["count"] > 1:
            by_user[uid].append(a)

    names: dict = {}
    if by_user:
        for u in db.query(User).filter(User.id.in_(list(by_user.keys()))).all():
            names[u.id] = f"{u.first_name} {u.surname}".strip()

    duplicates = []
    for uid, items in by_user.items():
        items.sort(key=lambda a: (-a["count"], a["dtn"] or 0))
        duplicates.append(
            {
                "user_id": uid,
                "user_name": names.get(uid, "Unknown"),
                "total_logs": sum(a["count"] for a in items),
                "items": items,
            }
        )
    duplicates.sort(key=lambda g: (-g["total_logs"], g["user_name"]))

    return {
        "total": len(rows),
        "by_action": _sorted(by_action),
        "by_step": _sorted(by_step),
        "duplicates": duplicates,
        "daily_counts": [{"day": d, "count": c} for d, c in sorted(by_day.items())],
    }


def get_released_filter_options(db: Session) -> dict:
    def distinct_values(column):
        rows = db.query(column).distinct().all()
        return [str(value or "").strip() for (value,) in rows]

    app_types = {v for v in distinct_values(MainDB.DB_APP_TYPE) if v}
    # Blank entry type is shown as ORIGINAL
    entry_types = {v or "ORIGINAL" for v in distinct_values(MainDB.DB_ENTRY_TYPE)}

    return {
        "app_types": sorted(app_types),
        "entry_types": sorted(entry_types),
    }


# ── LRD accomplishment report (Team Overview → "LRD Accomplishment") ──
import re as _re
from collections import Counter as _Counter

# Steps that count as "evaluator work"
_EVALUATOR_STEPS = {"QUALITY EVALUATION", "S&E"}

ACCOMPLISHMENT_TYPES = ["CDR", "Variation", "Cert - COPP", "GLE", "Others"]

# Ordered rules: the FIRST bucket that matches wins, so Variation is
# checked before CDR (e.g. "Monitored Release Variation" -> Variation).
# Keywords are written in NORMALIZED form: upper case, every
# non-alphanumeric character replaced by a single space.
#   "Monitored-Release" / "Monitored Release (MR)" -> "MONITORED RELEASE ..."
#   "MR-INT"                                       -> "MR INT"
#   "(Re-application)"                             -> "RE APPLICATION"
# ⚠️ Anything that matches nothing lands in "Others"; the modal's
# "App type mapping" table shows exactly where each app type went.
_ACCOMPLISHMENT_TYPE_RULES = [
    (
        "Cert - COPP",
        ("COPP", "CPP", "CERTIFICATE OF PHARMACEUTICAL"),
    ),
    (
        "GLE",
        ("GLE", "LABELING EXEMPTION", "LABELLING EXEMPTION"),
    ),
    ("Variation", ("VARIATION",)),
    (
        "CDR",
        (
            "CDR",
            "INITIAL",
            "RENEWAL",
            "MONITORED RELEASE",
            "MR INT",
            "REAPPLICATION",
            "RE APPLICATION",
        ),
    ),
]


def _normalize_app_type(app_type: str | None) -> str:
    return " ".join(_re.sub(r"[^A-Z0-9]+", " ", (app_type or "").upper()).split())


def classify_accomplishment_type(app_type: str | None) -> str:
    t = _normalize_app_type(app_type)
    # pad with spaces so short keywords ("CPP", "GLE") only match whole words
    padded = f" {t} "
    for label, keywords in _ACCOMPLISHMENT_TYPE_RULES:
        if any(f" {k} " in padded or k in t for k in keywords if len(k) > 4) or any(
            f" {k} " in padded for k in keywords if len(k) <= 4
        ):
            return label
    return "Others"


def _is_report_evaluator(unit_name: str | None, role: str | None) -> bool:
    """Same rule as the FE 'In Progress by Year' table: supervisors and
    statisticians are not evaluators; the S&E unit only counts plain S&E."""
    r = (role or "").strip().lower()
    if _re.search(r"safety\s*&\s*efficacy", unit_name or "", _re.I):
        return r == "s&e"
    return "supervisor" not in r and "statistician" not in r


def _month_keys(start: date, end: date) -> List[str]:
    keys = []
    y, m = start.year, start.month
    while (y, m) <= (end.year, end.month):
        keys.append(f"{y:04d}-{m:02d}")
        m += 1
        if m > 12:
            y, m = y + 1, 1
    return keys


def get_lrd_accomplishment_report(
    db: Session,
    *,
    date_from: str | None,
    date_to: str | None,
    p1_from: str | None,
    p1_to: str | None,
    p2_from: str | None,
    p2_to: str | None,
) -> dict:
    """
    Per-team report built from the EVALUATORS' output only.

    received     = distinct applications received by center (in range) that
                   were routed to an evaluator of the team.
    accomplished = distinct applications an evaluator of the team finished
                   (done status) with accomplished_date in range. If an
                   application comes back to the team, only the EARLIEST
                   finish is counted.

    Two things are returned per team (and overall):
      - Jan–Nov style range: total, per type, per month
      - the two supervisor periods: received vs accomplished
    """
    today = date.today()
    d_from = _parse_iso_day(date_from) or date(today.year, 1, 1)
    d_to = _parse_iso_day(date_to) or date(today.year, 11, 30)

    period_defs = []
    for key, pf, pt in (("p1", p1_from, p1_to), ("p2", p2_from, p2_to)):
        a, b = _parse_iso_day(pf), _parse_iso_day(pt)
        if a and b:
            period_defs.append((key, a, b))

    # One fetch window that covers the main range AND both periods
    lo = min([d_from] + [a for _, a, _ in period_defs])
    hi = max([d_to] + [b for _, _, b in period_defs])
    months = _month_keys(d_from, d_to)

    # ── Teams + evaluators ──
    units: dict = {}
    pairs = set()  # (unit_id, evaluator user_id)
    for a in get_all_active_lead_assignments(db):
        unit = a.unit
        u = units.setdefault(
            a.unit_id,
            {
                "unit_id": a.unit_id,
                "unit_name": unit.name if unit else "",
                "supervisors": [],
                "unit_head": (
                    f"{unit.lead.first_name} {unit.lead.surname}".strip()
                    if unit and unit.lead
                    else ""
                ),
                "evaluator_ids": set(),
            },
        )
        role = a.group.name if a.group else ""
        name = f"{a.member.first_name} {a.member.surname}".strip() if a.member else ""
        if "supervisor" in role.lower() and name:
            u["supervisors"].append(name)
        if _is_report_evaluator(u["unit_name"], role):
            u["evaluator_ids"].add(a.member_user_id)
            pairs.add((a.unit_id, a.member_user_id))

    step_expr = func.upper(func.trim(ApplicationLogs.application_step))
    status_expr = func.upper(func.trim(ApplicationLogs.application_status))

    def base_query(*cols):
        return (
            db.query(LeadAssignment.unit_id, ApplicationLogs.user_id, *cols)
            .select_from(ApplicationLogs)
            .join(
                LeadAssignment,
                (LeadAssignment.member_user_id == ApplicationLogs.user_id)
                & (LeadAssignment.is_active == True),  # noqa: E712
            )
            .join(MainDB, ApplicationLogs.main_db_id == MainDB.DB_ID)
            .filter(step_expr.in_(_EVALUATOR_STEPS))
        )

    cnt: dict = defaultdict(_Counter)  # unit_id -> Counter
    unmapped: set = set()

    # ── Received ──
    received_rows = (
        base_query(
            ApplicationLogs.main_db_id, MainDB.DB_APP_TYPE, MainDB.DB_DATE_RECEIVED_CENT
        )
        .filter(
            MainDB.DB_DATE_RECEIVED_CENT >= lo.isoformat(),
            MainDB.DB_DATE_RECEIVED_CENT <= hi.isoformat(),
        )
        .distinct()
        .all()
    )
    seen = set()
    for unit_id, user_id, main_id, app_type, recv in received_rows:
        if (unit_id, user_id) not in pairs or (unit_id, main_id) in seen:
            continue
        seen.add((unit_id, main_id))
        day = _parse_iso_day(recv)
        if not day:
            continue
        t = classify_accomplishment_type(app_type)
        if t == "Others" and (app_type or "").strip():
            unmapped.add(app_type.strip())
        if d_from <= day <= d_to:
            cnt[unit_id][("received", day.strftime("%Y-%m"), t)] += 1
            cnt[unit_id][
                ("apptype_received", (app_type or "").strip() or "(blank)")
            ] += 1
        for key, a, b in period_defs:
            if a <= day <= b:
                cnt[unit_id][("period_received", key)] += 1

    # ── Accomplished (earliest finish per unit + application) ──
    done_rows = (
        base_query(
            ApplicationLogs.main_db_id,
            MainDB.DB_APP_TYPE,
            ApplicationLogs.accomplished_date,
        )
        .filter(
            status_expr.in_(_DONE_STATUSES),
            ApplicationLogs.accomplished_date.isnot(None),
            ApplicationLogs.accomplished_date >= _dt.combine(lo, _time.min),
            ApplicationLogs.accomplished_date
            < _dt.combine(hi + _timedelta(days=1), _time.min),
            *_log_credit_filters(db, first_se_only=False),
        )
        .all()
    )
    earliest: dict = {}
    for unit_id, user_id, main_id, app_type, acc in done_rows:
        if (unit_id, user_id) not in pairs:
            continue
        k = (unit_id, main_id)
        if k not in earliest or acc < earliest[k][0]:
            earliest[k] = (acc, app_type)

    for (unit_id, _main_id), (acc, app_type) in earliest.items():
        day = acc.date()
        t = classify_accomplishment_type(app_type)
        if t == "Others" and (app_type or "").strip():
            unmapped.add(app_type.strip())
        if d_from <= day <= d_to:
            cnt[unit_id][("accomplished", day.strftime("%Y-%m"), t)] += 1
            cnt[unit_id][
                ("apptype_accomplished", (app_type or "").strip() or "(blank)")
            ] += 1
        for key, a, b in period_defs:
            if a <= day <= b:
                cnt[unit_id][("period_accomplished", key)] += 1

    def build(counter) -> dict:
        def zero_pair(m, t):
            return {
                "received": counter[("received", m, t)],
                "accomplished": counter[("accomplished", m, t)],
            }

        by_type = {
            t: {
                "received": sum(counter[("received", m, t)] for m in months),
                "accomplished": sum(counter[("accomplished", m, t)] for m in months),
            }
            for t in ACCOMPLISHMENT_TYPES
        }
        monthly = [
            {
                "month": m,
                "received": sum(
                    counter[("received", m, t)] for t in ACCOMPLISHMENT_TYPES
                ),
                "accomplished": sum(
                    counter[("accomplished", m, t)] for t in ACCOMPLISHMENT_TYPES
                ),
                "by_type": {t: zero_pair(m, t) for t in ACCOMPLISHMENT_TYPES},
            }
            for m in months
        ]
        app_names = sorted(
            {
                k[1]
                for k in counter
                if k[0] in ("apptype_received", "apptype_accomplished")
            }
        )
        by_app_type = sorted(
            (
                {
                    "app_type": n,
                    "bucket": classify_accomplishment_type(
                        None if n == "(blank)" else n
                    ),
                    "received": counter[("apptype_received", n)],
                    "accomplished": counter[("apptype_accomplished", n)],
                }
                for n in app_names
            ),
            key=lambda r: -(r["received"] + r["accomplished"]),
        )
        return {
            "by_app_type": by_app_type,
            "total": {
                "received": sum(v["received"] for v in by_type.values()),
                "accomplished": sum(v["accomplished"] for v in by_type.values()),
            },
            "by_type": by_type,
            "monthly": monthly,
            "periods": [
                {
                    "key": key,
                    "received": counter[("period_received", key)],
                    "accomplished": counter[("period_accomplished", key)],
                }
                for key, _a, _b in period_defs
            ],
        }

    teams = []
    overall_counter = _Counter()
    for unit_id, u in sorted(units.items(), key=lambda kv: kv[1]["unit_name"] or ""):
        if not u["evaluator_ids"]:
            continue
        overall_counter.update(cnt[unit_id])
        teams.append(
            {
                "unit_id": unit_id,
                "unit_name": u["unit_name"],
                "supervisors": u["supervisors"]
                or ([u["unit_head"]] if u["unit_head"] else []),
                "evaluator_count": len(u["evaluator_ids"]),
                **build(cnt[unit_id]),
            }
        )

    return {
        "range": {"from": d_from.isoformat(), "to": d_to.isoformat()},
        "periods": [
            {"key": k, "from": a.isoformat(), "to": b.isoformat()}
            for k, a, b in period_defs
        ],
        "types": ACCOMPLISHMENT_TYPES,
        "months": months,
        "unmapped_app_types": sorted(unmapped),
        "overall": build(overall_counter),
        "teams": teams,
    }


# ── LRD accomplishment: task list behind a clicked number ───────────
def get_lrd_accomplishment_tasks(
    db: Session,
    *,
    metric: str,  # "received" | "accomplished"
    skip: int = 0,
    limit: int = 20,
    date_from: str | None = None,
    date_to: str | None = None,
    p1_from: str | None = None,
    p1_to: str | None = None,
    p2_from: str | None = None,
    p2_to: str | None = None,
    unit_id: int | None = None,
    bucket: str | None = None,
    app_type: str | None = None,
    month: str | None = None,  # "YYYY-MM"
    period: str | None = None,  # "p1" | "p2"
    dtn: str | None = None,
):
    """
    Same rows the report counts, one row per (team, application), so the
    list total always equals the number that was clicked.
    """
    import calendar as _calendar

    today = date.today()
    d_from = _parse_iso_day(date_from) or date(today.year, 1, 1)
    d_to = _parse_iso_day(date_to) or date(today.year, 11, 30)

    period_defs = {}
    for key, pf, pt in (("p1", p1_from, p1_to), ("p2", p2_from, p2_to)):
        a, b = _parse_iso_day(pf), _parse_iso_day(pt)
        if a and b:
            period_defs[key] = (a, b)

    # fetch window = same as the report
    lo = min([d_from] + [a for a, _ in period_defs.values()])
    hi = max([d_to] + [b for _, b in period_defs.values()])

    # window of the clicked number
    w_from, w_to = d_from, d_to
    if period and period in period_defs:
        w_from, w_to = period_defs[period]
    elif month and _re.fullmatch(r"\d{4}-\d{2}", month):
        y, m = int(month[:4]), int(month[5:7])
        if 1 <= m <= 12:
            w_from = max(d_from, date(y, m, 1))
            w_to = min(d_to, date(y, m, _calendar.monthrange(y, m)[1]))

    # ── Teams + evaluator pairs (same rule as the report) ──
    unit_names: dict = {}
    pairs = set()
    for a in get_all_active_lead_assignments(db):
        uname = a.unit.name if a.unit else ""
        unit_names.setdefault(a.unit_id, uname)
        role = a.group.name if a.group else ""
        if _is_report_evaluator(unit_names[a.unit_id], role):
            pairs.add((a.unit_id, a.member_user_id))

    step_expr = func.upper(func.trim(ApplicationLogs.application_step))
    status_expr = func.upper(func.trim(ApplicationLogs.application_status))

    def base_query(*cols):
        q = (
            db.query(LeadAssignment.unit_id, ApplicationLogs.user_id, *cols)
            .select_from(ApplicationLogs)
            .join(
                LeadAssignment,
                (LeadAssignment.member_user_id == ApplicationLogs.user_id)
                & (LeadAssignment.is_active == True),  # noqa: E712
            )
            .join(MainDB, ApplicationLogs.main_db_id == MainDB.DB_ID)
            .filter(step_expr.in_(_EVALUATOR_STEPS))
        )
        if unit_id is not None:
            q = q.filter(LeadAssignment.unit_id == unit_id)
        return q

    common = (
        ApplicationLogs.main_db_id,
        MainDB.DB_APP_TYPE,
        MainDB.DB_DTN,
        MainDB.DB_PROD_BR_NAME,
        MainDB.DB_ENTRY_TYPE,
        MainDB.DB_DATE_RECEIVED_CENT,
    )

    rows: List[dict] = []

    if metric == "received":
        q = (
            base_query(*common)
            .filter(
                MainDB.DB_DATE_RECEIVED_CENT >= lo.isoformat(),
                MainDB.DB_DATE_RECEIVED_CENT <= hi.isoformat(),
            )
            .order_by(ApplicationLogs.created_at.asc(), ApplicationLogs.id.asc())
        )
        seen = set()
        for u_id, uid, main_id, app, dtn_, brand, entry, recv in q.all():
            if (u_id, uid) not in pairs or (u_id, main_id) in seen:
                continue
            seen.add((u_id, main_id))
            day = _parse_iso_day(recv)
            if not day or not (w_from <= day <= w_to):
                continue
            rows.append(
                {
                    "unit_id": u_id,
                    "user_id": uid,  # first evaluator who held it
                    "main_db_id": main_id,
                    "app_type": app,
                    "dtn": dtn_,
                    "brand_name": brand,
                    "entry_type": entry,
                    "date_received_center": recv,
                    "date_accomplished": None,
                    "sort_date": day.isoformat(),
                }
            )
    else:
        q = base_query(*common, ApplicationLogs.accomplished_date).filter(
            status_expr.in_(_DONE_STATUSES),
            ApplicationLogs.accomplished_date.isnot(None),
            ApplicationLogs.accomplished_date >= _dt.combine(lo, _time.min),
            ApplicationLogs.accomplished_date
            < _dt.combine(hi + _timedelta(days=1), _time.min),
            *_log_credit_filters(db, first_se_only=False),
        )
        earliest: dict = {}
        for u_id, uid, main_id, app, dtn_, brand, entry, recv, acc in q.all():
            if (u_id, uid) not in pairs:
                continue
            k = (u_id, main_id)
            if k not in earliest or acc < earliest[k]["acc"]:
                earliest[k] = {
                    "acc": acc,
                    "unit_id": u_id,
                    "user_id": uid,
                    "main_db_id": main_id,
                    "app_type": app,
                    "dtn": dtn_,
                    "brand_name": brand,
                    "entry_type": entry,
                    "date_received_center": recv,
                }
        for e in earliest.values():
            day = e["acc"].date()
            if not (w_from <= day <= w_to):
                continue
            e["date_accomplished"] = day.isoformat()
            e["sort_date"] = e["date_accomplished"]
            rows.append(e)

    # ── Filters from the clicked number ──
    def app_label(r):
        return (r["app_type"] or "").strip() or "(blank)"

    if bucket:
        rows = [
            r for r in rows if classify_accomplishment_type(r["app_type"]) == bucket
        ]
    if app_type:
        rows = [r for r in rows if app_label(r) == app_type]
    if dtn:
        q_ = dtn.strip().lower()
        rows = [
            r
            for r in rows
            if q_ in str(r["dtn"] or "").lower()
            or q_ in (r["brand_name"] or "").lower()
        ]

    rows.sort(key=lambda r: (r["sort_date"], str(r["dtn"] or "")), reverse=True)
    total = len(rows)
    page_rows = rows[skip : skip + limit]

    names: dict = {}
    uids = list({r["user_id"] for r in page_rows if r["user_id"]})
    if uids:
        for u in db.query(User).filter(User.id.in_(uids)).all():
            names[u.id] = f"{u.first_name} {u.surname}".strip()

    data = [
        {
            "main_db_id": r["main_db_id"],
            "db_id": r["main_db_id"],
            "dtn": r["dtn"],
            "brand_name": r["brand_name"],
            "app_type": (r["app_type"] or "").strip() or None,
            "bucket": classify_accomplishment_type(r["app_type"]),
            "entry_type": r["entry_type"] or "ORIGINAL",
            "date_received_center": r["date_received_center"],
            "date_accomplished": r["date_accomplished"],
            "unit_id": r["unit_id"],
            "unit_name": unit_names.get(r["unit_id"], ""),
            "member_name": names.get(r["user_id"], "Unknown"),
        }
        for r in page_rows
    ]
    return data, total
