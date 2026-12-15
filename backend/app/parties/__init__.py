"""Party manager (P7): create, edit, search, delete, restore, merge and de-duplicate customers
("parties"), and record WhatsApp consent.

Layout. PURE modules (no database, no web framework, no clock; tested with plain tables):
``schemas`` (request bodies), ``consent`` (the one rule that says whether we may message a party,
and the opt-in checks), ``query`` (list parameters and cursors), ``merge`` (what a merge moves and
what the survivor keeps) and ``duplicates`` (grouping). Database code lives only in ``service``;
HTTP lives in ``app/api/parties.py``.
"""
