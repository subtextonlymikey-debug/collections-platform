"""Tenant profile, settings, holidays and the contact-window helper (P4).

Everything in this package that is not a database model is PURE: no web framework, no database
session, no clock. The API layer (needs P3) and the operator tool call these functions.
"""
