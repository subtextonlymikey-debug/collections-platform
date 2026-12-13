"""All models. Importing this package registers every table on ``Base.metadata``
(Alembic's env.py relies on that)."""

from app.auth import models as _auth_models  # noqa: F401  (P3 registers its tables/columns)
from app.models.base import Base
from app.models.identity import ApiKey, DataSource, Tenant, User
from app.models.ledger import CreditNote, Invoice, Party, Payment, PaymentAllocation
from app.models.operations import AuditLog, SyncRun, WebhookEvent
from app.models.security import RateLimitCounter
from app.models.tenant_config import TenantHoliday, TenantProfile, TenantSettings

__all__ = [
    "ApiKey",
    "AuditLog",
    "Base",
    "CreditNote",
    "DataSource",
    "Invoice",
    "Party",
    "Payment",
    "PaymentAllocation",
    "RateLimitCounter",
    "SyncRun",
    "Tenant",
    "TenantHoliday",
    "TenantProfile",
    "TenantSettings",
    "User",
    "WebhookEvent",
]
