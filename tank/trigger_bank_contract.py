from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt

STORE = r"^[A-Za-z0-9._:-]{1,255}$"


class BankSettings(BaseModel):
    """One store's pay-by-bank-transfer option. Off unless the store's admin confirms it on."""
    model_config = ConfigDict(extra="forbid")
    store_id: str = Field(pattern=STORE)
    enabled: StrictBool
    window_days: StrictInt | None = Field(default=None, ge=1)
    reminder_days: StrictInt | None = Field(default=None, ge=1)


class PostCredit(BaseModel):
    """An admin posts one reviewed credit to one open invoice."""
    model_config = ConfigDict(extra="forbid")
    entry_id: UUID
    invoice_id: UUID
