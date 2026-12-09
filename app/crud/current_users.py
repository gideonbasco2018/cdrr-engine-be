# app/crud/current_users.py
from collections import defaultdict
from typing import Dict, List

from sqlalchemy.orm import Session

from app.models.application_logs import ApplicationLogs
from app.models.user import User

# Optional: friendlier label than the step name shown in Application Logs
STEP_LABELS = {
    # "Quality Evaluation": "Quality Evaluator",
    # "Screening and Evaluation": "S&E",
}


def _norm(v) -> str:
    return " ".join(str(v or "").upper().replace("-", " ").replace("_", " ").split())


def _full_name(u) -> str:
    return " ".join(p for p in [u.first_name, u.surname] if p).strip()


def get_current_users(db: Session, db_ids: List[int]) -> Dict[int, list]:
    """
    db_id -> [{"step": ..., "user": ...}]
    Only applications that still have an IN PROGRESS step are returned.
    """
    if not db_ids:
        return {}

    rows = (
        db.query(
            ApplicationLogs.id,
            ApplicationLogs.main_db_id,
            ApplicationLogs.application_step,
            ApplicationLogs.application_status,
            ApplicationLogs.del_index,
            ApplicationLogs.user_id,
            ApplicationLogs.user_name,
        )
        .filter(ApplicationLogs.main_db_id.in_(db_ids))
        .all()
    )

    user_ids = {r.user_id for r in rows if r.user_id is not None}
    names = {}
    if user_ids:
        names = {
            u.id: _full_name(u)
            for u in db.query(User).filter(User.id.in_(user_ids)).all()
        }

    by_app = defaultdict(list)
    for r in rows:
        by_app[r.main_db_id].append(r)

    def idx(r):
        return r.del_index if r.del_index is not None else 0

    out = {}
    for app_id, logs in by_app.items():
        in_prog = [l for l in logs if _norm(l.application_status) == "IN PROGRESS"]
        if not in_prog:
            continue

        done_idx = [idx(l) for l in logs if _norm(l.application_status) == "COMPLETED"]
        last_done = max(done_idx) if done_idx else None

        # IN PROGRESS steps after the last COMPLETED step (handles 2 parallel steps)
        current = [l for l in in_prog if last_done is None or idx(l) > last_done]
        if not current:
            top = max(idx(l) for l in in_prog)
            current = [l for l in in_prog if idx(l) == top]

        current.sort(key=lambda l: (idx(l), l.id))
        out[app_id] = [
            {
                "step": STEP_LABELS.get(l.application_step, l.application_step or "—"),
                "user": names.get(l.user_id) or l.user_name or "Unassigned",
            }
            for l in current
        ]
    return out
