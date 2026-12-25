"""Canonical LOA state predicates. All dates are inclusive UTC ISO dates.

An open application includes pending and scheduled requests; active is the
reviewed, approved date-window subset. A pending extension can remain open
past the original end, but is not an active leave after that date.
"""
OPEN_SQL = "status IN ('pending','approved','extension_requested','cancellation_requested')"
ACTIVE_SQL = "status IN ('approved','extension_requested','cancellation_requested') AND reviewed_at IS NOT NULL AND start_date<=? AND end_date>=?"
ENDABLE_SQL = "reviewed_at IS NOT NULL AND ((" + ACTIVE_SQL + ") OR status='extension_requested')"
NICK_SQL = "reviewed_at IS NOT NULL AND ((status IN ('approved','cancellation_requested') AND end_date>=?) OR status='extension_requested')"
