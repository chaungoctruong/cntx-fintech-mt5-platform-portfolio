"""MT5 Bridge Adapter client helpers.

TRACK STATUS: LOCKED_FALLBACK.

Primary runtime remains the Python worker path. This package is retained as a
fallback/strategic adapter track only. Do not promote it to production, deploy it
to more slots, or use it for go-live unless the Bridge promotion gates pass and
the user explicitly approves.

Python remains the strategy/runtime owner. This package only provides the
file-queue protocol used to talk to a minimal MQL5 Bridge EA.
"""
