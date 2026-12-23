# app/crud/gmp_logs.py
"""
CRUD for GMPApplicationLogs.
Mirrors the production app/crud/application_logs.py pattern:
  - advance_step  : close current log + open next
  - update_log    : patch an existing log (decision, remarks, doctrack, etc.)
  - reassign      : close current log + open new for different assignee
  - reroute       : close current log + open new at a different step
  - mark_received : flip is_received = 1
  - mark_opened   : flip is_read = 1 (the task's own assignee only)
  - toggle_star   : flip is_starred
  - get_last_index: highest del_index for a record
  - edit_log_remark : rewrite one step's remark + write a field-audit row
"""
import uuid
from sqlalchemy.orm import Session, joinedload
from sqlalchemy import func, and_, or_
from typing import Optional, List, Tuple, Dict, Any
from datetime import datetime, timezone, timedelta
from app.models.gmp_record import GMPApplicationLogs, GMPRecord, GMPFieldAuditLog
from app.models.application_document import ApplicationDocument
from app.models.user import User
from app.crud.notification import create_notification, already_notified_today
from app.crud.gmp_record import (
    _normalize,
    GMP_MULTI_ASSIGNEE_STEPS,
    GMP_UNCLAIMED_STEP_GROUPS,
    GMP_UNCLAIMED_STATUS,
)
from app.schemas.notification import NotificationCreate

_PHT = timezone(timedelta(hours=8))

# Task ownership is by user_id alone — see _assignee_match below. This used
# to be an env-var-gated rollout switch during the transition off username
# matching; made permanent (2026-09) once the one-time backfill was confirmed
# complete (0 open task rows with a NULL user_id, verified both before and
# after this code went live) and every write path (deck/advance/reassign/
# reroute, including the "Return to X" send-backs) was confirmed to always
# set a user_id on a new task row.


def _now() -> datetime:
    """Current time in Philippine Standard Time, timezone-naive for DB storage."""
    return datetime.now(_PHT).replace(tzinfo=None)


# ─────────────────────────────────────────────────────────────────────────────
# Notification helper
# ─────────────────────────────────────────────────────────────────────────────
# Mirrors app/crud/application_logs.py's _notify_assigned_user, adapted for the
# GMP workflow's step names. app_log_id is intentionally left unset — the
# Notification.app_log_id FK points at application_logs.id, not
# gmp_application_logs.id, so setting it here would either violate the FK or
# (silently) point at the wrong table. link_dtn is enough for the bell to
# deep-link back to the record.

_GMP_ASSIGNED_TITLES = {
    "Decking": "📋 New GMP Decking Task",
    "Evaluator": "🔬 New GMP Evaluator Task",
    "Checker": "✅ New GMP Checker Task",
    "QA Admin": "🏢 New GMP QA Admin Task",
    "LRD Chief Admin": "🏛️ New GMP LRD Chief Admin Task",
    "OD Receiving": "📥 New GMP OD Receiving Task",
    "OD Releasing": "📤 New GMP OD Releasing Task",
    "FROO": "🔗 New GMP FROO Task",
}

_GMP_ASSIGNED_MESSAGES = {
    "Decking": "DTN {dtn} has been decked and assigned to you for processing.",
    "Evaluator": "You have been assigned a GMP Evaluator task for DTN: {dtn}.",
    "Checker": "You have been assigned a GMP Checker task for DTN: {dtn}.",
    "QA Admin": "You have been assigned a GMP QA Admin task for DTN: {dtn}.",
    "LRD Chief Admin": "You have been assigned a GMP LRD Chief Admin task for DTN: {dtn}.",
    "OD Receiving": "You have been assigned a GMP OD Receiving task for DTN: {dtn}.",
    "OD Releasing": "You have been assigned a GMP OD Releasing task for DTN: {dtn}.",
    "FROO": "DTN {dtn} requires FROO processing.",
}


def get_gmp_dtn(db: Session, gmp_record_id: int) -> str:
    """Fetch the DTN string from the parent GMPRecord, falling back to the raw ID."""
    try:
        record = db.query(GMPRecord).filter(GMPRecord.GMP_ID == gmp_record_id).first()
        if record and record.GMP_DTN is not None:
            return str(record.GMP_DTN)
    except Exception:
        pass
    return str(gmp_record_id)


def _notify_gmp_assigned(db: Session, log_obj: GMPApplicationLogs, dtn: str) -> None:
    """
    Create a notification for the user who was just assigned an IN PROGRESS
    GMP task. Silently skips on any error so it never breaks the main flow.
    """
    try:
        if log_obj.application_status != "IN PROGRESS":
            return
        if not log_obj.user_name:
            return

        step = log_obj.application_step or ""
        title = _GMP_ASSIGNED_TITLES.get(step, f"📌 New GMP Task: {step}")
        msg = _GMP_ASSIGNED_MESSAGES.get(
            step,
            f"You have a new GMP task for DTN: {dtn}.",
        ).format(dtn=dtn)

        # One notification per user + DTN + step per day
        if already_notified_today(db, log_obj.user_name, dtn, title_like=step):
            return

        create_notification(
            db,
            NotificationCreate(
                user_name=log_obj.user_name,
                title=title,
                message=msg,
                link_dtn=dtn,
            ),
        )
    except Exception:
        pass  # notification failure must never crash the main operation


# ─────────────────────────────────────────────────────────────────────────────
# Basic getters
# ─────────────────────────────────────────────────────────────────────────────

def get_log_by_id(db: Session, log_id: int) -> Optional[GMPApplicationLogs]:
    return db.query(GMPApplicationLogs).filter(GMPApplicationLogs.id == log_id).first()


def get_last_index(db: Session, gmp_record_id: int) -> int:
    last = (
        db.query(func.max(GMPApplicationLogs.del_index))
        .filter(GMPApplicationLogs.gmp_record_id == gmp_record_id)
        .scalar()
    )
    return last or 0


def get_logs_for_record(db: Session, gmp_record_id: int) -> List[GMPApplicationLogs]:
    """All logs for a record, ordered by del_index asc (IN PROGRESS always last)."""
    logs = (
        db.query(GMPApplicationLogs)
        .filter(GMPApplicationLogs.gmp_record_id == gmp_record_id)
        .order_by(GMPApplicationLogs.del_index.asc())
        .all()
    )
    # Sort so IN PROGRESS logs are at the end, matching Step3AppLogs behaviour
    in_progress = [l for l in logs if l.application_status == "IN PROGRESS"]
    completed   = [l for l in logs if l.application_status != "IN PROGRESS"]
    return completed + in_progress


def previous_active_step_holder_id(
    db: Session, gmp_record_id: int, step_label: str
) -> Optional[int]:
    """The most recent user_id seen at `step_label` for this record whose user
    is still active. Used to default a "send back" action (Return to Evaluator /
    QA Admin / LRD Chief Admin, and the Checker's return to Evaluator) to
    whoever last held that step — so a bounced application lands right back with
    the person who was working it. Returns None when no active prior holder
    exists (then the caller falls back to whatever the frontend picked)."""
    rows = (
        db.query(GMPApplicationLogs.user_id)
        .filter(
            GMPApplicationLogs.gmp_record_id == gmp_record_id,
            GMPApplicationLogs.application_step == step_label,
            GMPApplicationLogs.user_id.isnot(None),
        )
        .order_by(GMPApplicationLogs.del_index.desc())
        .all()
    )
    seen: List[int] = []
    for (uid,) in rows:
        if uid not in seen:
            seen.append(uid)
    for uid in seen:
        if db.query(User.id).filter(User.id == uid, User.is_active.is_(True)).first():
            return uid
    return None


def resolve_active_user(db: Session, user_id: Optional[int]) -> Optional[User]:
    """Look up a user by id, but only if they're active. Returns the User row
    or None. Write paths (deck / forward / reassign / reroute) call this and
    raise 400 when it comes back None — an assignee must be a real, active
    user, identified by their id."""
    if user_id is None:
        return None
    return (
        db.query(User)
        .filter(User.id == user_id, User.is_active.is_(True))
        .first()
    )


def attach_assignee_info(db: Session, logs: List[GMPApplicationLogs]) -> None:
    """Resolve each log's user_id to the user's CURRENT username / name / alias
    and hang them on the log as plain (non-persisted) attributes:
      assignee_username, assignee_first_name, assignee_surname, assignee_alias

    This is what the frontend shows — never the stored user_name, which can be
    a stale username. Inactive users are still resolved here (you must be able
    to see and reassign a task held by someone who has since been deactivated).
    Falls back to the stored user_name only when the log carries no user_id at
    all (legacy rows from before the backfill)."""
    ids = {l.user_id for l in logs if getattr(l, "user_id", None) is not None}
    users: Dict[int, User] = {}
    if ids:
        for u in db.query(User).filter(User.id.in_(ids)).all():
            users[u.id] = u
    for l in logs:
        u = users.get(getattr(l, "user_id", None))
        if u:
            l.assignee_username   = u.username
            l.assignee_first_name = u.first_name
            l.assignee_surname    = u.surname
            l.assignee_alias      = u.alias
        else:
            l.assignee_username   = getattr(l, "user_name", None)
            l.assignee_first_name = None
            l.assignee_surname    = None
            l.assignee_alias      = None


def _assignee_match(username: Optional[str], user_id: Optional[int]):
    """Who owns a task: the log's user_id equals this user's id — nothing
    else. user_id is our own users-table primary key: stable, unique, never
    reused. Usernames get reassigned between different people by company
    policy, so they never decide task ownership — that is exactly how a
    critical application once got silently handed to the wrong person. A log
    with no user_id then matches nobody — it needs a manual reassign (no
    dedicated "unassigned tasks" view exists yet).

    `username` is accepted for call-signature compatibility but ignored —
    every task query goes through this one helper, kept so they stay in sync."""
    if user_id is None:
        return GMPApplicationLogs.id.is_(None)  # never true
    return GMPApplicationLogs.user_id == user_id


# action_type values that are bookkeeping, not a recommendation a person picked.
_NON_RECOMMENDATION_ACTIONS = {
    "REASSIGNMENT", "REROUTE", "ISSUANCE_ADDED", "PERMANENT_CLOSE",
}


# action_type written on the Decking log that was closed by an Undeck.
UNDECK_ACTION = "UNDECK"


# What the "Recommendation" column says for a task that came straight from
# Decking: Decking has no recommendation of its own, so it is named after
# which Decking visit it was — the first one is a "New Deck", any later one
# (the application was sent back to Decking and decked again) is a "Redeck".
NEW_DECK_RECOMMENDATION = "New Deck"
REDECK_RECOMMENDATION = "Redeck"


def _deck_label(revision: Optional[int]) -> str:
    return NEW_DECK_RECOMMENDATION if (revision or 1) <= 1 else REDECK_RECOMMENDATION


def _sender_recommendation(
    log: GMPApplicationLogs,
    action_by_index: Dict[tuple, Optional[str]],
    prev_by_index: Dict[tuple, Optional[int]],
    step_by_index: Dict[tuple, str],
    log_revision: Dict[tuple, int],
) -> Optional[str]:
    """The recommendation picked by the step that handed this task over.

    - a task sitting at Decking itself -> New Deck (1st visit) / Redeck (later)
    - otherwise start at the log this one came from (del_previous):
      - a real recommendation -> that is the answer
      - no recommendation, and the sender was a Decking visit -> New Deck /
        Redeck, by which visit that was
      - only a reassignment / reroute (bookkeeping) -> keep walking back a few
        hops, since that log is just a handover, not a decision
      - no recommendation at any other step -> None (never reach past it to an
        older step's value, which would be out of date)"""
    rid = log.gmp_record_id
    if log.application_step == "Decking":
        return _deck_label(log_revision.get((rid, log.del_index)))
    didx = log.del_previous
    for _ in range(10):
        if not didx:
            return None
        act = action_by_index.get((rid, didx))
        if act in _NON_RECOMMENDATION_ACTIONS:
            didx = prev_by_index.get((rid, didx))
            continue
        if act:
            return act
        if step_by_index.get((rid, didx)) == "Decking":
            return _deck_label(log_revision.get((rid, didx)))
        return None
    return None


def get_latest_recommendations(db: Session, record_ids) -> Dict[int, Dict[str, Optional[str]]]:
    """For the Queue's "Recommendation" column: the latest recommendation on each
    application, and which step gave it. Same wording as the Tasks page column.

    Newest log first:
      - open tasks (IN PROGRESS, nothing picked yet) are skipped — they are the
        step that has not decided yet
      - reassign / reroute rows (bookkeeping) are skipped
      - the first log with a real recommendation wins
      - a Decking visit with none -> New Deck / Redeck (which visit it was)
      - anything else with none -> no recommendation (never reach past it to an
        older step's value, which would be out of date)
    Applications with no logs (not decked yet) are left out.
    record_ids=None means every application (used by the Queue's Recommendation
    filter and its dropdown)."""
    q = db.query(
        GMPApplicationLogs.gmp_record_id, GMPApplicationLogs.del_index,
        GMPApplicationLogs.application_step, GMPApplicationLogs.del_previous,
        GMPApplicationLogs.action_type, GMPApplicationLogs.application_status,
    )
    if record_ids is not None:
        ids = {i for i in record_ids if i}
        if not ids:
            return {}
        q = q.filter(GMPApplicationLogs.gmp_record_id.in_(ids))
    rows = q.order_by(GMPApplicationLogs.gmp_record_id, GMPApplicationLogs.del_index).all()
    by_record: Dict[int, list] = {}
    for r in rows:
        by_record.setdefault(r[0], []).append(r)

    out: Dict[int, Dict[str, Optional[str]]] = {}
    for rid, logs in by_record.items():
        step_of = {l[1]: l[2] for l in logs}
        # Which Decking visit each Decking log is (1st = New Deck, later = Redeck):
        # a visit starts when the log before it was not Decking.
        visit, n = {}, 0
        for l in logs:
            if l[2] == "Decking":
                if not l[3] or step_of.get(l[3]) != "Decking":
                    n += 1
                visit[l[1]] = n
        for l in reversed(logs):
            _, didx, step, _prev, act, status = l
            if act == UNDECK_ACTION:
                break  # taken back to "not yet decked": nothing recommended now
            if act in _NON_RECOMMENDATION_ACTIONS:
                continue
            if act:
                out[rid] = {"text": act, "by": step}
                break
            if status == "IN PROGRESS" and step != "Decking":
                continue
            if step == "Decking":
                out[rid] = {"text": _deck_label(visit.get(didx)), "by": step}
            break
    return out


def _enrich_task_logs(db: Session, logs: List[GMPApplicationLogs]) -> None:
    """Attach the extra, non-persisted info the Tasks page needs to each log:
    all_issuance_types, from_step, revision and the assignee's live name/alias.
    Shared by get_tasks_for_user (My Tasks) and get_unclaimed_logs_for_user
    (Unclaimed) so both lists carry exactly the same row shape."""
    # A DTN can have multiple GMPRecord siblings (added via Add Issuance),
    # each with its own Type of Issuance, but only the primary ('-01') one
    # ever has a task/log. So the task's own embedded record only ever shows
    # one issuance type even when the DTN actually carries several. One bulk
    # query (indexed GMP_DTN, single IN clause) beats a per-row sibling
    # lookup — attach the result as a plain, non-persisted attribute so it
    # rides along through GMPTaskResponse's Pydantic serialization.
    dtns = {log.gmp_record.GMP_DTN for log in logs if log.gmp_record and log.gmp_record.GMP_DTN}
    issuance_by_dtn: Dict[int, List[str]] = {}
    if dtns:
        rows = (
            db.query(GMPRecord.GMP_DTN, GMPRecord.GMP_TYPE_OF_ISSUANCE)
            .filter(GMPRecord.GMP_DTN.in_(dtns), GMPRecord.GMP_TYPE_OF_ISSUANCE.isnot(None))
            .distinct()
            .all()
        )
        for dtn, issuance in rows:
            issuance_by_dtn.setdefault(dtn, []).append(issuance)
    for log in logs:
        dtn = log.gmp_record.GMP_DTN if log.gmp_record else None
        log.all_issuance_types = sorted(issuance_by_dtn.get(dtn, []))

    # ── Origin tagging — where each task came from ────────────────────────────
    # The Evaluator and Checker need to tell a brand-new application (fresh from
    # Decking) apart from one that bounced back to them (e.g. Checker returned
    # it to the Evaluator for rework). Every task log stores del_previous = the
    # del_index of the log that handed it over, so one bulk fetch of all logs
    # for these records gives us:
    #   from_step — the step that handed this task over (None for Excel imports,
    #               whose logs carry no del_previous chain)
    #   revision  — how many times this step has been genuinely revisited for
    #               this record (1 = first visit; >1 = it's been here before)
    # Attached as plain non-persisted attributes, same as all_issuance_types.
    #
    # revision must NOT just tally every log ever opened at the step — a
    # Reassignment (or a same-step Reroute) closes the current log and opens a
    # new one AT THE SAME STEP for a different assignee, with no actual
    # send-back-and-return cycle. Counting that as a "revisit" falsely tagged
    # a merely-reassigned Checker task as "Re-submitted". So each log is first
    # classified as an "entry" (its previous step differs from its own — a
    # genuine arrival) or a "continuation" (previous step == own step — a
    # lateral handoff); revision only advances on entries, del_index order
    # (assigned sequentially per record, across every step) giving the
    # chronological walk.
    record_ids = {log.gmp_record_id for log in logs}
    if record_ids:
        sibling_logs = (
            db.query(
                GMPApplicationLogs.gmp_record_id,
                GMPApplicationLogs.del_index,
                GMPApplicationLogs.application_step,
                GMPApplicationLogs.del_previous,
                GMPApplicationLogs.action_type,
            )
            .filter(GMPApplicationLogs.gmp_record_id.in_(record_ids))
            .order_by(GMPApplicationLogs.gmp_record_id, GMPApplicationLogs.del_index)
            .all()
        )
        step_by_index: Dict[tuple, str] = {
            (rid, didx): step for rid, didx, step, _, _ in sibling_logs
        }
        # For the "Recommendation" column — what the step that sent this task
        # picked as its recommendation (saved as action_type on its log).
        action_by_index: Dict[tuple, Optional[str]] = {
            (rid, didx): act for rid, didx, _, _, act in sibling_logs
        }
        prev_by_index: Dict[tuple, Optional[int]] = {
            (rid, didx): prev for rid, didx, _, prev, _ in sibling_logs
        }
        entry_counts: Dict[tuple, int] = {}
        log_revision: Dict[tuple, int] = {}
        for rid, didx, step, prev_didx, _ in sibling_logs:
            own_from_step = step_by_index.get((rid, prev_didx)) if prev_didx else None
            if own_from_step != step:
                entry_counts[(rid, step)] = entry_counts.get((rid, step), 0) + 1
            log_revision[(rid, didx)] = entry_counts.get((rid, step), 0)
        for log in logs:
            log.from_step = (
                step_by_index.get((log.gmp_record_id, log.del_previous))
                if log.del_previous else None
            )
            log.revision = log_revision.get((log.gmp_record_id, log.del_index), 1)
            log.from_recommendation = _sender_recommendation(
                log, action_by_index, prev_by_index, step_by_index, log_revision
            )
    else:
        for log in logs:
            log.from_step = None
            log.revision = 1
            log.from_recommendation = None

    # ── Documents — how many files are uploaded for this task's DTN ───────────
    # Same rule as the Documents popup (ApplicationDocumentsPanel): every
    # non-deleted upload for the DTN, whatever its entry type or category.
    doc_dtns = {str(d) for d in dtns}
    doc_count_by_dtn: Dict[str, int] = {}
    if doc_dtns:
        doc_rows = (
            db.query(ApplicationDocument.db_dtn, func.count(ApplicationDocument.id))
            .filter(
                ApplicationDocument.db_dtn.in_(doc_dtns),
                ApplicationDocument.is_deleted == 0,
            )
            .group_by(ApplicationDocument.db_dtn)
            .all()
        )
        doc_count_by_dtn = {d: n for d, n in doc_rows}
    for log in logs:
        dtn = log.gmp_record.GMP_DTN if log.gmp_record else None
        log.document_count = doc_count_by_dtn.get(str(dtn), 0) if dtn else 0

    # Resolve each task's owner from user_id → current username / name / alias.
    attach_assignee_info(db, logs)


def get_tasks_for_user(
    db: Session,
    username: str,
    application_step: Optional[str] = None,
    is_received: Optional[int] = None,
    page: int = 1,
    page_size: int = 10000,
    user_id: Optional[int] = None,
) -> Tuple[List[GMPApplicationLogs], int]:
    """
    Return all open tasks assigned to a user, joined with GMPRecord.
    Matched by user_id only (see _assignee_match).
    Defensively restricted to PRIMARY ('-01') reference numbers only —
    sibling issuance records (added via Add Issuance) should never carry
    their own application logs going forward (see add_gmp_issuance in
    gmp_record.py), but this guards against any legacy/orphaned logs from
    before that change so a DTN can never appear as more than one task.
    """
    query = (
        db.query(GMPApplicationLogs)
        .join(GMPRecord, GMPApplicationLogs.gmp_record_id == GMPRecord.GMP_ID)
        .options(joinedload(GMPApplicationLogs.gmp_record))
        .filter(
            _assignee_match(username, user_id),
            GMPApplicationLogs.del_thread == "Open",
            GMPApplicationLogs.del_last_index == 1,
            or_(GMPRecord.GMP_REFERENCE_NO.is_(None), GMPRecord.GMP_REFERENCE_NO.like("%-01")),
        )
    )
    if application_step:
        query = query.filter(GMPApplicationLogs.application_step == application_step)
    if is_received is not None:
        query = query.filter(GMPApplicationLogs.is_received == is_received)

    total = query.count()
    logs = (
        query.order_by(GMPApplicationLogs.created_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )

    _enrich_task_logs(db, logs)

    return logs, total


# ─────────────────────────────────────────────────────────────────────────────
# Unclaimed tasks (OD Receiving / OD Releasing) — see GMP_UNCLAIMED_STEP_GROUPS
# ─────────────────────────────────────────────────────────────────────────────

def get_claimable_steps_for_user(user: User) -> List[str]:
    """Unclaimed-queue steps this user may claim from (group membership)."""
    group_ids = {g.id for g in user.groups}
    return [
        step for step, group_id in GMP_UNCLAIMED_STEP_GROUPS.items()
        if group_id in group_ids
    ]


def get_unclaimed_logs_for_user(
    db: Session, user: User
) -> Tuple[List[str], List[GMPApplicationLogs]]:
    """Unassigned open tasks for every step the user can claim from, in the same
    row shape as get_tasks_for_user. Oldest first, so what has waited longest is
    on top. Same primary-('-01')-only guard as get_tasks_for_user."""
    steps = get_claimable_steps_for_user(user)
    if not steps:
        return steps, []
    logs = (
        db.query(GMPApplicationLogs)
        .join(GMPRecord, GMPApplicationLogs.gmp_record_id == GMPRecord.GMP_ID)
        .options(joinedload(GMPApplicationLogs.gmp_record))
        .filter(
            GMPApplicationLogs.application_step.in_(steps),
            GMPApplicationLogs.application_status == GMP_UNCLAIMED_STATUS,
            GMPApplicationLogs.user_id.is_(None),
            GMPApplicationLogs.del_thread == "Open",
            GMPApplicationLogs.del_last_index == 1,
            or_(GMPRecord.GMP_REFERENCE_NO.is_(None), GMPRecord.GMP_REFERENCE_NO.like("%-01")),
        )
        .order_by(GMPApplicationLogs.created_at.asc(), GMPApplicationLogs.id.asc())
        .all()
    )
    _enrich_task_logs(db, logs)
    return steps, logs


def claim_log(db: Session, log_id: int, user: User) -> Optional[GMPApplicationLogs]:
    """Claim an UNCLAIMED log. The conditional UPDATE is atomic: if two people
    claim at once, only one UPDATE matches a row and the other gets None."""
    updated = (
        db.query(GMPApplicationLogs)
        .filter(
            GMPApplicationLogs.id == log_id,
            GMPApplicationLogs.application_status == GMP_UNCLAIMED_STATUS,
            GMPApplicationLogs.user_id.is_(None),
            GMPApplicationLogs.del_thread == "Open",
        )
        .update(
            {
                "user_id": user.id,
                "user_name": user.username,
                "application_status": "IN PROGRESS",
                # The claimer picked it up themselves, so it counts as received.
                "is_received": 1,
                "received_at": _now(),
                "received_by": user.username,
            },
            synchronize_session=False,
        )
    )
    db.commit()
    if updated == 0:
        return None
    return get_log_by_id(db, log_id)


def get_task_counts_for_user_ids(db: Session, user_ids: List[int]) -> Dict[int, int]:
    """
    Open-task count per user, matched by user_id, for a batch of ids in one
    query — powers the Bulk Deck modal's evaluator checklist workload column.
    Keyed by id so it agrees with get_tasks_for_user (same id-only matching).
    Ids with zero open tasks are absent from the returned dict.
    """
    if not user_ids:
        return {}
    rows = (
        db.query(GMPApplicationLogs.user_id, func.count(GMPApplicationLogs.id))
        .join(GMPRecord, GMPApplicationLogs.gmp_record_id == GMPRecord.GMP_ID)
        .filter(
            GMPApplicationLogs.user_id.in_(user_ids),
            GMPApplicationLogs.del_thread == "Open",
            GMPApplicationLogs.del_last_index == 1,
            or_(GMPRecord.GMP_REFERENCE_NO.is_(None), GMPRecord.GMP_REFERENCE_NO.like("%-01")),
        )
        .group_by(GMPApplicationLogs.user_id)
        .all()
    )
    return {uid: count for uid, count in rows}


def get_task_count_for_user(db: Session, username: str, user_id: Optional[int] = None) -> int:
    """
    Count of open tasks currently assigned to a user, across every step.
    Matched by user_id only, same criteria as get_tasks_for_user, so a task
    drops out the moment it's decked/advanced/reassigned/rerouted
    (del_thread → "Close"). Same primary-only restriction.
    """
    return (
        db.query(GMPApplicationLogs)
        .join(GMPRecord, GMPApplicationLogs.gmp_record_id == GMPRecord.GMP_ID)
        .filter(
            _assignee_match(username, user_id),
            GMPApplicationLogs.del_thread == "Open",
            GMPApplicationLogs.del_last_index == 1,
            or_(GMPRecord.GMP_REFERENCE_NO.is_(None), GMPRecord.GMP_REFERENCE_NO.like("%-01")),
        )
        .count()
    )


# ─────────────────────────────────────────────────────────────────────────────
# Update log (complete, add decision/remarks/doctrack)
# ─────────────────────────────────────────────────────────────────────────────

def update_log(
    db: Session,
    log_id: int,
    update_data: Dict[str, Any],
) -> Optional[GMPApplicationLogs]:
    """
    Patch any fields on an existing log.
    Used by the Step 4 action form to mark a log COMPLETED with decision details.
    """
    log = get_log_by_id(db, log_id)
    if not log:
        return None
    allowed = {
        "application_status", "application_decision", "application_remarks",
        "doctrack_remarks", "accomplished_date", "del_last_index", "del_thread",
        "action_type", "decision_result", "decision_authority_id",
        "decision_authority_name",
    }
    for field, value in update_data.items():
        if field in allowed:
            setattr(log, field, value)
    db.commit()
    db.refresh(log)
    return log


def edit_log_remark(
    db: Session,
    log_id: int,
    new_text: str,
    user_name: Optional[str] = None,
    user_id: Optional[int] = None,
) -> Optional[GMPApplicationLogs]:
    """
    Rewrite one step log's remark (the pencil on the Application Info Remarks
    card) and leave a field-audit row: old text, new text, who, which step.
    Unchanged text writes nothing. update_log above stays audit-free on purpose
    — the Step 4 form uses it to complete a task, which is not an edit.
    """
    log = get_log_by_id(db, log_id)
    if not log:
        return None
    old_text = log.application_remarks
    if _normalize(old_text) == _normalize(new_text):
        return log
    log.application_remarks = new_text
    db.add(GMPFieldAuditLog(
        gmp_record_id=log.gmp_record_id,
        field_name="application_remarks",
        field_label="Step Remarks",
        old_value=_normalize(old_text),
        new_value=_normalize(new_text),
        action_type="UPDATE",
        gmp_log_id=log.id,
        step_context=log.application_step,
        session_id=str(uuid.uuid4()),
        user_name=user_name,
        user_id=user_id,
    ))
    db.commit()
    db.refresh(log)
    return log


# ─────────────────────────────────────────────────────────────────────────────
# Advance step
# ─────────────────────────────────────────────────────────────────────────────

class StepAlreadyMovedError(Exception):
    """The caller tried to act on a step the record has already left."""


class TaskNotClaimedError(StepAlreadyMovedError):
    """The step's task is still in the Unclaimed pool — claim it before acting."""


def advance_step(
    db: Session,
    gmp_record_id: int,
    current_step: str,
    action: str,
    recommendation: str = "",
    remarks: str = "",
    next_assignee_name: Optional[str] = None,
    next_assignee_id: Optional[int] = None,
    next_step_label: Optional[str] = None,
    next_del_index: Optional[int] = None,
    performed_by_name: Optional[str] = None,
    performed_by_full_name: Optional[str] = None,
    performed_by_id: Optional[int] = None,
    performed_by_alias: Optional[str] = None,
    action_type: Optional[str] = None,
    decision_result: Optional[str] = None,
    decision_authority_id: Optional[int] = None,
    decision_authority_name: Optional[str] = None,
    doctrack_remarks: Optional[str] = None,
    deadline_date: Optional[datetime] = None,
    working_days: Optional[int] = None,
    completion_status: Optional[str] = None,
    # List of {"id":, "name":} — when the NEXT step is multi-assignee
    # (GMP_MULTI_ASSIGNEE_STEPS), one open log is created per entry instead
    # of the single next_assignee_id/name pair above.
    next_assignees: Optional[List[Dict]] = None,
) -> Optional[GMPApplicationLogs]:
    """
    1. Find (or auto-create) the current OPEN log for current_step.
    2. Mark it COMPLETED with decision details.
    3. Create new IN PROGRESS log for next step (if next_step_label provided).
    Returns the new log (or the completed log if this is the final step).
    """
    now = _now()

    # Find current open log. A multi-assignee step (e.g. CDRR-OD Signature
    # Facilitator) can have several open logs at once — one per assignee — so
    # the acting user's OWN log must be picked, not just "the latest open
    # one". Every other step only ever has one open log at a time, so this
    # extra filter is a no-op there.
    current_log_query = db.query(GMPApplicationLogs).filter(
        GMPApplicationLogs.gmp_record_id == gmp_record_id,
        GMPApplicationLogs.application_step == current_step,
        GMPApplicationLogs.del_thread == "Open",
    )
    if current_step in GMP_MULTI_ASSIGNEE_STEPS and performed_by_id is not None:
        current_log_query = current_log_query.filter(
            GMPApplicationLogs.user_id == performed_by_id
        )
    current_log = current_log_query.order_by(GMPApplicationLogs.del_index.desc()).first()

    # An unassigned (UNCLAIMED) task must be claimed first. The screen already
    # keeps it closed until then; this stops the same thing through the API.
    if current_log is not None and current_log.application_status == GMP_UNCLAIMED_STATUS:
        raise TaskNotClaimedError(
            f"This '{current_step}' task has not been claimed yet. "
            "Claim it from the Unclaimed tab first."
        )

    # ── Auto-create the initial log if none exists ────────────────────────────
    # This handles records uploaded via Excel that have no application logs yet
    # (and the first "Decking" of a record).
    #
    # It must NOT run when the record is already open at some OTHER step. That
    # means the screen the user is acting from is stale: the task was already
    # endorsed (e.g. a second click, a second tab, or an old Tasks list).
    # Auto-creating here would invent a closed log for this step AND create a
    # second open task at the next step, leaving the next person with two
    # open tasks for the same application.
    if not current_log:
        open_elsewhere = (
            db.query(GMPApplicationLogs)
            .filter(
                GMPApplicationLogs.gmp_record_id == gmp_record_id,
                GMPApplicationLogs.del_thread == "Open",
            )
            .order_by(GMPApplicationLogs.del_index.desc())
            .first()
        )
        if open_elsewhere:
            raise StepAlreadyMovedError(
                f"This application is no longer at '{current_step}' — it is now "
                f"with '{open_elsewhere.application_step}'. Reload the page; "
                "your action was not applied."
            )
        last_index = get_last_index(db, gmp_record_id)
        next_index = last_index + 1
        current_log = GMPApplicationLogs(
            gmp_record_id       = gmp_record_id,
            application_step    = current_step,
            application_status  = "IN PROGRESS",
            application_decision= "",
            application_remarks = "",
            start_date          = now,
            del_index           = next_index,
            del_previous        = last_index if last_index > 0 else None,
            del_last_index      = 1,
            del_thread          = "Open",
            user_name           = performed_by_name,
            user_id             = performed_by_id,
            is_received         = 0,
            is_starred          = 0,
            sent_by_user_id     = performed_by_id,
            sent_by_full_name   = performed_by_full_name,
            sent_by_user_name   = performed_by_name,
            sent_by_alias       = performed_by_alias,
        )
        db.add(current_log)
        db.commit()
        db.refresh(current_log)

    # Mark current log complete. Normally "COMPLETED" — pass completion_status
    # (e.g. "RELEASED") when the step's action means something more specific
    # than a generic hand-off, such as OD Releasing's final release action.
    current_log.application_status      = completion_status or "COMPLETED"
    current_log.application_decision    = action
    current_log.application_remarks     = remarks
    current_log.accomplished_date       = now
    current_log.del_thread              = "Close"
    current_log.del_last_index          = 0
    if action_type:
        current_log.action_type         = action_type
    if decision_result:
        current_log.decision_result     = decision_result
    if decision_authority_id:
        current_log.decision_authority_id   = decision_authority_id
    if decision_authority_name:
        current_log.decision_authority_name = decision_authority_name
    if doctrack_remarks:
        current_log.doctrack_remarks    = doctrack_remarks
    db.commit()
    db.refresh(current_log)

    # Multi-assignee step: whoever completes it first wins — close every
    # other still-open log for the same step/record so it drops off their
    # Tasks too. They never advance on their own (no new log is created for
    # them), matching CPR's Step4ActionForm.jsx behavior for this step.
    if current_step in GMP_MULTI_ASSIGNEE_STEPS:
        siblings = (
            db.query(GMPApplicationLogs)
            .filter(
                GMPApplicationLogs.gmp_record_id == gmp_record_id,
                GMPApplicationLogs.application_step == current_step,
                GMPApplicationLogs.del_thread == "Open",
                GMPApplicationLogs.id != current_log.id,
            )
            .all()
        )
        for sibling in siblings:
            sibling.application_status   = "COMPLETED"
            sibling.application_decision = "Completed by another assignee"
            sibling.application_remarks  = "Auto-closed: another assignee completed this task first."
            sibling.accomplished_date    = now
            sibling.del_thread           = "Close"
            sibling.del_last_index       = 0
        if siblings:
            db.commit()

    if not next_step_label:
        # Final step — the workflow ends here (e.g. "Disapprove" at QA Admin /
        # LRD Chief Admin, per GMP_ACTION_ROUTES in gmp_record.py).
        # Clear the record's current step — it is no longer actively at any
        # step — and, for a Disapprove action specifically, mark the record
        # itself DISAPPROVED. Without this, GMP_CURRENT_STEP was left
        # pointing at the step the record was disapproved from forever,
        # which made it read as permanently "IN PROGRESS"/"on process" in
        # both the Queue Table (getEffectiveStatus()) and every GMP
        # analytics query that checks for an open current step. Other
        # terminal actions (e.g. OD Releasing's release) set GMP_APP_STATUS
        # themselves via a separate record update from the frontend (which
        # WorkflowModal issues right after this call), so we don't set it here.
        record = db.query(GMPRecord).filter(GMPRecord.GMP_ID == gmp_record_id).first()
        if record:
            record.GMP_CURRENT_STEP = None
            if action == "Disapprove":
                record.GMP_APP_STATUS = "DISAPPROVED"
            db.commit()
        return current_log

    # Get next del_index
    last_index = get_last_index(db, gmp_record_id)

    # One log per assignee for a multi-assignee step (e.g. several people
    # picked for CDRR-OD Signature Facilitator); otherwise the usual single
    # log for next_assignee_id/next_assignee_name.
    targets = next_assignees if next_assignees else [
        {"id": next_assignee_id, "name": next_assignee_name}
    ]

    # An "Unclaimed" step (OD Receiving / OD Releasing) is created with NO
    # assignee when none was picked: it waits in the step's Unclaimed tab until
    # a member of the group claims it. If a caller still names a person, that
    # is honoured and the task is assigned directly, as before.
    unclaimed = (
        next_step_label in GMP_UNCLAIMED_STEP_GROUPS
        and not next_assignees
        and next_assignee_id is None
    )

    new_logs = []
    for i, target in enumerate(targets):
        log = GMPApplicationLogs(
            gmp_record_id       = gmp_record_id,
            application_step    = next_step_label,
            application_status  = GMP_UNCLAIMED_STATUS if unclaimed else "IN PROGRESS",
            application_decision= "",
            application_remarks = "",
            start_date          = now,
            del_index           = last_index + 1 + i,
            del_previous        = current_log.del_index,
            del_last_index      = 1,
            del_thread          = "Open",
            user_name           = None if unclaimed else target["name"],
            user_id             = None if unclaimed else target["id"],
            is_received         = 0 if unclaimed else 1,
            is_starred          = 0,
            deadline_date       = deadline_date,
            working_days        = working_days,
            sent_by_user_id     = performed_by_id,
            sent_by_full_name   = performed_by_full_name,
            sent_by_user_name   = performed_by_name,
            sent_by_alias       = performed_by_alias,
        )
        db.add(log)
        new_logs.append(log)

    # Update GMP_CURRENT_STEP on the parent record, and mirror it onto every
    # sibling reference number under the same DTN — only the primary ('-01')
    # reference has real application logs / a task, but every issuance
    # variant should visually progress in parallel with it.
    record = db.query(GMPRecord).filter(GMPRecord.GMP_ID == gmp_record_id).first()
    if record:
        record.GMP_CURRENT_STEP = next_step_label
        if record.GMP_DTN:
            db.query(GMPRecord).filter(
                GMPRecord.GMP_DTN == record.GMP_DTN,
                GMPRecord.GMP_ID != record.GMP_ID,
            ).update({"GMP_CURRENT_STEP": next_step_label}, synchronize_session=False)

    db.commit()
    for log in new_logs:
        db.refresh(log)

    dtn = get_gmp_dtn(db, gmp_record_id)
    for log in new_logs:
        _notify_gmp_assigned(db, log, dtn)

    return new_logs[0]


# ─────────────────────────────────────────────────────────────────────────────
# Reassign
# ─────────────────────────────────────────────────────────────────────────────

def reassign(
    db: Session,
    gmp_record_id: int,
    application_step: str,
    reassigned_by_user_name: Optional[str],
    reassigned_by_user_id: Optional[int],
    reassigned_to_user_name: str,
    reassigned_to_user_id: Optional[int] = None,
    reassignment_reason: Optional[str] = None,
    reassignment_remarks: Optional[str] = None,
    reassigned_by_alias: Optional[str] = None,
    reassigned_by_full_name: Optional[str] = None,
) -> Optional[GMPApplicationLogs]:
    """
    1. UPDATE current active log → COMPLETED + reassignment tracking fields.
    2. CREATE new IN PROGRESS log for new assignee at the same step.
    Returns the new log, or None if no open log found.
    """
    now = _now()

    # Find current open log for this step
    current_log = (
        db.query(GMPApplicationLogs)
        .filter(
            and_(
                GMPApplicationLogs.gmp_record_id == gmp_record_id,
                GMPApplicationLogs.application_status == "IN PROGRESS",
                GMPApplicationLogs.application_step == application_step,
            )
        )
        .order_by(GMPApplicationLogs.del_index.desc())
        .first()
    )

    if not current_log:
        return None

    # Store from-user before closing
    from_user_id   = current_log.user_id
    from_user_name = current_log.user_name

    # Close current log
    current_log.application_status      = "COMPLETED"
    current_log.del_last_index           = 0
    current_log.del_thread               = "Close"
    current_log.action_type              = "REASSIGNMENT"
    current_log.accomplished_date        = now
    current_log.reassigned_by_user_id    = reassigned_by_user_id
    current_log.reassigned_by_user_name  = reassigned_by_user_name
    current_log.reassigned_at            = now
    current_log.reassigned_from_user_id  = from_user_id
    current_log.reassigned_from_user_name= from_user_name
    current_log.reassigned_to_user_id    = reassigned_to_user_id
    current_log.reassigned_to_user_name  = reassigned_to_user_name
    current_log.reassignment_reason      = reassignment_reason
    current_log.reassignment_remarks     = reassignment_remarks
    
    db.commit()
    db.refresh(current_log)

    # Create new log for new assignee
    last_index = get_last_index(db, gmp_record_id)
    next_index = last_index + 1

    new_log = GMPApplicationLogs(
        gmp_record_id       = gmp_record_id,
        application_step    = application_step,
        application_status  = "IN PROGRESS",
        application_decision= "",
        application_remarks = "",
        start_date          = now,
        del_index           = next_index,
        del_previous        = current_log.del_index,
        del_last_index      = 1,
        del_thread          = "Open",
        user_name           = reassigned_to_user_name,
        user_id             = reassigned_to_user_id,
        is_received         = 1,
        is_starred          = 0,
        sent_by_user_id     = reassigned_by_user_id,
        sent_by_full_name   = reassigned_by_full_name,
        sent_by_user_name   = reassigned_by_user_name,
        sent_by_alias       = reassigned_by_alias,
    )
    db.add(new_log)
    db.commit()
    db.refresh(new_log)

    dtn = get_gmp_dtn(db, gmp_record_id)
    _notify_gmp_assigned(db, new_log, dtn)

    return new_log


# ─────────────────────────────────────────────────────────────────────────────
# Reroute
# ─────────────────────────────────────────────────────────────────────────────

def reroute(
    db: Session,
    gmp_record_id: int,
    reroute_from_step: str,
    reroute_target_step: str,
    rerouted_by_user_name: Optional[str],
    rerouted_by_user_id: Optional[int],
    target_user_name: Optional[str] = None,
    target_user_id: Optional[int] = None,
    reroute_reason: Optional[str] = None,
    reroute_remarks: Optional[str] = None,
    rerouted_by_alias: Optional[str] = None,
    rerouted_by_full_name: Optional[str] = None,
) -> Optional[GMPApplicationLogs]:
    """
    1. UPDATE current active log → COMPLETED + reroute tracking fields.
    2. CREATE new IN PROGRESS log at the target step.
    Returns the new log, or None if no open log found.
    """
    now = _now()

    # Find current open log for the from-step
    current_log = (
        db.query(GMPApplicationLogs)
        .filter(
            and_(
                GMPApplicationLogs.gmp_record_id == gmp_record_id,
                GMPApplicationLogs.application_status == "IN PROGRESS",
                GMPApplicationLogs.application_step == reroute_from_step,
            )
        )
        .order_by(GMPApplicationLogs.del_index.desc())
        .first()
    )

    if not current_log:
        return None

    # Close current log
    current_log.application_status   = "COMPLETED"
    current_log.del_last_index        = 0
    current_log.del_thread            = "Close"
    current_log.action_type           = "REROUTE"
    current_log.accomplished_date     = now
    current_log.rerouted_by_user_id   = rerouted_by_user_id
    current_log.rerouted_by_user_name = rerouted_by_user_name
    current_log.rerouted_at           = now
    current_log.reroute_from_step     = reroute_from_step
    current_log.reroute_target_step   = reroute_target_step
    current_log.reroute_reason        = reroute_reason
    current_log.reroute_remarks       = reroute_remarks
    db.commit()
    db.refresh(current_log)

    # Create new log at target step
    last_index = get_last_index(db, gmp_record_id)
    next_index = last_index + 1

    new_log = GMPApplicationLogs(
        gmp_record_id       = gmp_record_id,
        application_step    = reroute_target_step,
        application_status  = "IN PROGRESS",
        application_decision= "",
        application_remarks = "",
        start_date          = now,
        del_index           = next_index,
        del_previous        = current_log.del_index,
        del_last_index      = 1,
        del_thread          = "Open",
        user_name           = target_user_name,
        user_id             = target_user_id,
        is_received         = 1,
        is_starred          = 0,
        sent_by_user_id     = rerouted_by_user_id,
        sent_by_full_name   = rerouted_by_full_name,
        sent_by_user_name   = rerouted_by_user_name,
        sent_by_alias       = rerouted_by_alias,
    )
    db.add(new_log)

    # Update GMP_CURRENT_STEP
    record = db.query(GMPRecord).filter(GMPRecord.GMP_ID == gmp_record_id).first()
    if record:
        record.GMP_CURRENT_STEP = reroute_target_step

    db.commit()
    db.refresh(new_log)

    dtn = get_gmp_dtn(db, gmp_record_id)
    _notify_gmp_assigned(db, new_log, dtn)

    return new_log


# ─────────────────────────────────────────────────────────────────────────────
# Undeck
# ─────────────────────────────────────────────────────────────────────────────

class UndeckNotAllowedError(Exception):
    """The application has no open Decking task that came from a re-route."""


def _came_from_reroute_to_decking(logs_by_index: Dict[int, tuple], open_log: tuple) -> bool:
    """True when this open Decking task was made by a Re-route to Decking.
    Look at the log it came from (del_previous). A re-assignment in between is
    only a hand-over, so walk through it to the log underneath. A reopened
    application (its previous log is not a re-route) is NOT eligible.
    Tuples are (del_previous, action_type, reroute_target_step)."""
    didx = open_log[0]
    for _ in range(10):
        prev = logs_by_index.get(didx) if didx else None
        if not prev:
            return False
        if prev[1] == "REASSIGNMENT":
            didx = prev[0]
            continue
        return prev[1] == "REROUTE" and prev[2] == "Decking"
    return False


def get_undeckable_ids(db: Session, record_ids) -> set:
    """Which of these applications can be undecked right now: the open Decking
    task came from a re-route. One query for the whole page of the Queue."""
    ids = {i for i in (record_ids or []) if i}
    if not ids:
        return set()
    rows = (
        db.query(
            GMPApplicationLogs.gmp_record_id, GMPApplicationLogs.del_index,
            GMPApplicationLogs.del_previous, GMPApplicationLogs.action_type,
            GMPApplicationLogs.reroute_target_step, GMPApplicationLogs.application_step,
            GMPApplicationLogs.application_status, GMPApplicationLogs.del_thread,
        )
        .filter(GMPApplicationLogs.gmp_record_id.in_(ids))
        .all()
    )
    by_record: Dict[int, list] = {}
    for r in rows:
        by_record.setdefault(r[0], []).append(r)
    out = set()
    for rid, logs in by_record.items():
        by_index = {l[1]: (l[2], l[3], l[4]) for l in logs}
        opens = [
            l for l in logs
            if l[5] == "Decking" and l[6] == "IN PROGRESS" and l[7] == "Open"
        ]
        if not opens:
            continue
        newest = max(opens, key=lambda l: l[1] or 0)
        if _came_from_reroute_to_decking(by_index, (newest[2],)):
            out.add(rid)
    return out


def undeck(
    db: Session,
    gmp_record_id: int,
    reason: str,
    undecked_by_user_name: Optional[str],
    undecked_by_user_id: Optional[int],
) -> Optional[GMPApplicationLogs]:
    """Take an application back to "not yet decked".

    Only for an application whose open Decking task came from a re-route.
    Closes that Decking task as COMPLETED with action_type UNDECK (its own line
    in the Application Log: who, why, when) and clears the record's current
    step. Nothing is deleted. When the Decker decks it again, a fresh Decking
    task is made and the Decked date / Decked to start over from that deck.
    Returns the closed log, or None when there is no open Decking task.
    Raises UndeckNotAllowedError when the task did not come from a re-route."""
    current_log = (
        db.query(GMPApplicationLogs)
        .filter(
            GMPApplicationLogs.gmp_record_id == gmp_record_id,
            GMPApplicationLogs.application_step == "Decking",
            GMPApplicationLogs.application_status == "IN PROGRESS",
            GMPApplicationLogs.del_thread == "Open",
        )
        .order_by(GMPApplicationLogs.del_index.desc())
        .first()
    )
    if not current_log:
        return None
    if gmp_record_id not in get_undeckable_ids(db, [gmp_record_id]):
        raise UndeckNotAllowedError(
            "Only an application that was returned or re-routed to Decking can be undecked."
        )

    now = _now()
    who = undecked_by_user_name or "unknown user"
    note = f"Undecked by {who}: {reason.strip()}"
    previous_note = (current_log.application_remarks or "").strip()

    current_log.application_status   = "COMPLETED"
    current_log.application_decision = "Undecked"
    current_log.application_remarks  = f"{previous_note}\n{note}" if previous_note else note
    current_log.accomplished_date    = now
    current_log.del_last_index       = 0
    current_log.del_thread           = "Close"
    current_log.action_type          = UNDECK_ACTION

    record = db.query(GMPRecord).filter(GMPRecord.GMP_ID == gmp_record_id).first()
    if record:
        record.GMP_CURRENT_STEP = None
    db.commit()
    db.refresh(current_log)
    return current_log


# ─────────────────────────────────────────────────────────────────────────────
# Mark received / toggle star
# ─────────────────────────────────────────────────────────────────────────────

def mark_received(
    db: Session, log_id: int, received_by_username: str
) -> Optional[GMPApplicationLogs]:
    log = get_log_by_id(db, log_id)
    if not log:
        return None
    log.is_received = 1
    log.received_at = _now()
    log.received_by = received_by_username
    db.commit()
    db.refresh(log)
    return log


def mark_opened(
    db: Session, log_id: int, user_id: int
) -> Optional[GMPApplicationLogs]:
    """Set is_read = 1, only when the task belongs to this user. updated_at is
    left as it was: opening a task is not a change to it."""
    log = get_log_by_id(db, log_id)
    if not log:
        return None
    if log.user_id == user_id and not log.is_read:
        db.query(GMPApplicationLogs).filter(GMPApplicationLogs.id == log_id).update(
            {"is_read": 1, "updated_at": GMPApplicationLogs.updated_at},
            synchronize_session=False,
        )
        db.commit()
        db.refresh(log)
    return log


def toggle_star(
    db: Session, log_id: int, star: bool
) -> Optional[GMPApplicationLogs]:
    log = get_log_by_id(db, log_id)
    if not log:
        return None
    log.is_starred = 1 if star else 0
    log.starred_at = _now() if star else None
    db.commit()
    db.refresh(log)
    return log
