from fastapi import APIRouter, Response, status

from src.controllers.dependencies import Actor, Db, Writer
from src.schemas.draws import DrawConfirm, DrawInfo
from src.services import draws

router = APIRouter(prefix='/runs/{run_id}/destructive-draw')


@router.post('', response_model=DrawInfo)
def open_draw(run_id: int, response: Response, session: Db, actor: Writer):
    draw, created = draws.open_draw(session, run_id, actor)
    response.status_code = status.HTTP_201_CREATED if created else status.HTTP_200_OK
    return draw


@router.get('', response_model=DrawInfo)
def get_draw(run_id: int, session: Db, actor: Actor):
    return draws.get_draw(session, run_id, actor)


@router.post('/confirm', response_model=DrawInfo)
def confirm_draw(run_id: int, payload: DrawConfirm, session: Db, actor: Writer):
    return draws.confirm_draw(session, run_id, payload, actor)
