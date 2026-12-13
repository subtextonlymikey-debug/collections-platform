"""Audit and security layer (P5). Everything here is independent of P3's authentication code:
identity is a small Protocol (``Identity``) that the auth layer satisfies in the wiring step.
Modules that do not need a framework or a database are pure and tested without either."""
