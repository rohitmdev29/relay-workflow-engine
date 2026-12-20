from pydantic import BaseModel, ConfigDict, EmailStr, Field
from typing import Any, Literal

class UserCreate(BaseModel):
    email: EmailStr
    password: str = Field(min_length=12, max_length=128)
    role: Literal['admin','editor','operator','viewer'] = 'viewer'
class Token(BaseModel): access_token: str; token_type: str = 'bearer'
class WorkflowCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default='', max_length=5000)
    definition: dict[str, Any]
class WorkflowOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str; name: str; description: str; status: str; definition: dict; version: int
class ApprovalCreate(BaseModel):
    run_id: str
    action_type: str = Field(min_length=1, max_length=80)
    resource_id: str = Field(min_length=1, max_length=200)
    amount_minor: int | None = Field(default=None, ge=0)
    currency: str | None = Field(default=None, pattern=r'^[A-Z]{3}$')
class ApprovalDecision(BaseModel):
    decision: Literal['approved','rejected']
    action_fingerprint: str | None = Field(default=None, pattern=r'^[a-f0-9]{64}$')
    comment: str | None = Field(default=None, max_length=2000)
