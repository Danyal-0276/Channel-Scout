"""Keep workbook headers and protection markers shared by setup, sync, and delivery."""

LEAD_HEADERS = [
    "Channel ID",
    "Channel",
    "Channel URL",
    "Niches",
    "Matched Keywords",
    "Search Mode",
    "Content Format",
    "Upload Format",
    "Subscribers",
    "Country",
    "Recent Activity",
    "Selection Status",
    "Selection Reason",
    "Contact Status",
    "Contact Email",
    "Contact Source URL",
    "Draft Status",
    "Outreach Status",
    "Subject",
    "Draft Body",
    "Draft ID",
    "Review Token",
    "Sent At",
    "Target Area",
    "Location Match",
    "Priority",
]


LEAD_LAST = "Z"


KEYWORD_HEADERS = [
    "Niche",
    "Keyword",
    "Enabled",
    "Search Mode",
    "Target Format",
    "Country",
    "City / Town",
    "Location Policy",
    "Min Subscribers",
    "Max Subscribers",
    "Excluded Countries",
]


KEYWORD_LAST = "K"


PRIORITY_FILLS = {
    '=$Z2="High"': {"red": 0.79, "green": 0.91, "blue": 0.81},
    '=$Z2="Standard"': {"red": 0.83, "green": 0.90, "blue": 0.98},
    '=$Z2="Review"': {"red": 1.0, "green": 0.94, "blue": 0.76},
    '=$L2="Excluded"': {"red": 0.97, "green": 0.84, "blue": 0.84},
}


APPROVAL_HEADERS = ["Draft ID", "Review Token", "Decision", "Eligibility Evidence"]


INLINE_APPROVAL_HEADER = "Approval"


INLINE_APPROVAL_PROTECTION = "ChannelScout approval editors"


INLINE_BINDING_PROTECTION = "ChannelScout draft bindings"


INLINE_BINDING_COLUMN = 96


INLINE_APPROVAL_EVIDENCE = (
    "Workbook owner certified recipient eligibility when selecting Approved."
)


RUN_HEADERS = [
    "Run ID",
    "Job",
    "Started At",
    "Finished At",
    "Status",
    "Raw Hits",
    "Unique Channels",
    "Qualified",
    "Needs Review",
    "Excluded",
    "New Leads",
    "Verified Contacts",
    "Details",
]
