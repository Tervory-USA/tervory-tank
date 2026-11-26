from uuid import UUID

from pydantic import BaseModel, ConfigDict


class ConfirmPayee(BaseModel):
    model_config = ConfigDict(extra="forbid")
    change_id: UUID
