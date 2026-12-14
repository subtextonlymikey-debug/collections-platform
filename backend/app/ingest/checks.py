"""The P4 tax id validators, plugged into the canonical schema."""

from app.ingest.schema import TaxChecks
from app.tenants.validation import validate_gstin, validate_pan

P4_CHECKS = TaxChecks(gstin=validate_gstin, pan=validate_pan)
