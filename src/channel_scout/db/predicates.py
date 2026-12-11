"""Share the admission rule between drafting, projection, and delivery queries."""

# Discovery governs initial admission. Published leads can continue through outreach.
_OUTREACH_LEAD = "(c.selection='Qualified' OR c.sheet_synced>0)"
