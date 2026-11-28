from pydantic import BaseModel, ConfigDict, Field

from src.constants.workflow import DrawStatus


class DrawConfirm(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    note: str = Field(default='已确认两件抽中料实物取走，剩料恢复交接。', min_length=4, max_length=1000)


class DrawInfo(BaseModel):
    id: int
    run_id: int
    status: DrawStatus
    created_at: str
    confirmed_at: str | None
    plan: dict
    note: str | None
