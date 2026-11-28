"""Destructive draw workflow: one fixed plan per approved run and handoff locks."""

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from src.constants.workflow import Decision, DrawStatus
from src.domain.draws import DrawNotPossible, plan_destructive_draw
from src.models.dataset import Dataset
from src.models.draw import DestructiveDraw
from src.models.review import Review
from src.models.run import Run
from src.services.audit import record
from src.utils.time import utc_stamp


def _approved_run(session, run_id: int) -> Run:
    run = session.scalar(select(Run).where(Run.id == run_id).with_for_update())
    if run is None:
        raise LookupError('找不到运行')
    review = session.get(Review, run_id)
    if review is None or review.decision != Decision.APPROVED:
        raise HTTPException(409, '复核通过后的运行才能安排破坏检测抽料。')
    return run


def open_draw(session, run_id: int, actor) -> tuple[DestructiveDraw, bool]:
    """Open the unique draw for a run.

    The run row is locked so concurrent opens serialize: the first request
    fixes the pair, every later request or retry gets the same plan back and
    never triggers another sample.  On databases without row locks the unique
    constraint is the backstop; a losing transaction rolls back and reads the
    winner's plan instead of failing.
    """
    run = _approved_run(session, run_id)
    existing = session.scalar(select(DestructiveDraw).where(DestructiveDraw.run_id == run_id))
    if existing is not None:
        return existing, False
    dataset = session.get(Dataset, run.dataset_id)
    try:
        plan = plan_destructive_draw(run.result, dataset.rows, run.settings, seed=run_id)
    except DrawNotPossible as error:
        raise HTTPException(409, str(error)) from error
    draw = DestructiveDraw(run_id=run_id, requested_by=actor.id, status=DrawStatus.DRAWN,
                           plan=plan, created_at=utc_stamp())
    session.add(draw)
    try:
        record(session, 'destructive_draw.opened', run_id, actor.id)
        session.commit()
    except IntegrityError:
        session.rollback()
        winner = session.scalar(select(DestructiveDraw).where(DestructiveDraw.run_id == run_id))
        if winner is not None:
            return winner, False
        raise
    return draw, True


def get_draw(session, run_id: int, actor) -> DestructiveDraw:
    run = session.get(Run, run_id)
    if run is None:
        raise LookupError('找不到运行')
    draw = session.scalar(select(DestructiveDraw).where(DestructiveDraw.run_id == run_id))
    if draw is None:
        raise LookupError('该运行尚未安排破坏检测抽料。')
    return draw


def confirm_draw(session, run_id: int, payload, actor) -> DestructiveDraw:
    """Record that the two selected pieces physically left the workshop."""
    _approved_run(session, run_id)
    draw = session.scalar(
        select(DestructiveDraw).where(DestructiveDraw.run_id == run_id).with_for_update())
    if draw is None:
        raise LookupError('该运行尚未安排破坏检测抽料。')
    if draw.status != DrawStatus.CONFIRMED:
        draw.status = DrawStatus.CONFIRMED
        draw.confirmed_by = actor.id
        draw.confirmed_at = utc_stamp()
        draw.note = payload.note
        draw.plan = {**draw.plan, 'status': DrawStatus.CONFIRMED}
        record(session, 'destructive_draw.confirmed', run_id, actor.id)
        session.commit()
    return draw


def current_draw(session, run_id: int) -> DestructiveDraw | None:
    return session.scalar(select(DestructiveDraw).where(DestructiveDraw.run_id == run_id))


def apply_handoff_lock(table: dict, draw: DestructiveDraw | None) -> dict:
    """Filter the handoff member export while a destructive draw is in flight.

    Before confirmation the whole bag (group) of each selected piece is
    withheld; after confirmation only the two removed pieces stay out and the
    remaining pieces are released.  Only the recommended cut rows are the
    handoff document, so other cut comparisons remain untouched.
    """
    if draw is None or table['key'] != 'kit_members':
        return table
    plan = draw.plan
    clusters = plan['recommended_clusters']
    locked_groups = set(plan['locked_group_ids'])
    selected = set(plan['selected_pieces'])
    if draw.status == DrawStatus.DRAWN:
        rows = [
            row for row in table['rows']
            if not (row['clusters'] == clusters and row['group_id'] in locked_groups)
        ]
    else:
        residual = {
            group: info['residual_ward_distance']
            for group, info in plan['residual_groups'].items()
        }
        released_rows = []
        for row in table['rows']:
            if row['clusters'] == clusters and row['id'] in selected:
                continue
            if row['clusters'] == clusters and row['group_id'] in residual:
                row = {**row, 'group_ward_distance': residual[row['group_id']],
                       'kit_status': 'ready', 'reason': ''}
            released_rows.append(row)
        rows = released_rows
    return {**table, 'rows': rows}


def draw_summary(draw: DestructiveDraw | None) -> dict | None:
    if draw is None:
        return None
    return {
        'id': draw.id,
        'status': draw.status,
        'selected_pieces': draw.plan['selected_pieces'],
        'locked_group_ids': draw.plan['locked_group_ids'],
        'created_at': draw.created_at,
        'confirmed_at': draw.confirmed_at,
    }
