"""Define the default instructions and values installed in the Settings tab."""

from ..domain import OUTREACH_WINDOW_LABEL

SEARCH_PROFILES_NOTE = (
    "Separate phrases and countries with commas or line breaks. For Country, use names or codes "
    "(USA, UK, Poland, Australia). Each phrase runs separately for each country. Use separate "
    "rows for different cities or filters."
)


def default_settings_rows(tabs):
    return [
        ("Setting", "Value", "Notes"),
        (
            "Edit yellow cells in column B. Use Keywords for individual searches and Approvals for each draft decision.",
            "",
            "",
        ),
        ("Outreach settings", "", ""),
        (
            "Sender name",
            "Abdullah",
            "Required. New drafts use this name in the sign-off. Gmail credentials determine the sending address.",
        ),
        (
            "Video editing offer",
            "Video editing services for YouTube channels",
            "Required. Describe in one sentence what Abdullah offers creators.",
        ),
        (
            "Call to action",
            "Would you be open to discussing editing for your next video?",
            "Optional. Give the recipient a clear, low-pressure next step.",
        ),
        (
            "Prepare outreach drafts",
            "Yes",
            "Yes checks qualifying leads for a public business email and prepares drafts. No pauses this job.",
        ),
        (
            "Gmail mailbox",
            "Authorize separately",
            "Abdullah signs in to Google and grants send-only access. Keep credentials in the local environment file.",
        ),
        ("Discovery settings", "", ""),
        (
            "Run discovery",
            "Yes",
            "Yes processes enabled keyword rows at the next scheduled check. No pauses searches.",
        ),
        (
            "Search profiles",
            f'=HYPERLINK("#gid={tabs["Keywords"]}","Open Keywords")',
            SEARCH_PROFILES_NOTE,
        ),
        (
            "Default subscriber range",
            "1,000 to 1,000,000",
            "Override with minimum and maximum values in Keywords. Hidden counts go to review.",
        ),
        (
            "Default excluded countries",
            "BD, IN, PK",
            "Enter a custom list or None in Keywords. The filter uses reported YouTube country.",
        ),
        ("Review and sending", "", ""),
        (
            "Review queue",
            f'=HYPERLINK("#gid={tabs["Approvals"]}","Open Approvals")',
            "Use ChannelScout > Prepare approval rows after owner setup, or copy the Draft ID and Review Token from Leads. Enter eligibility evidence before approving.",
        ),
        (
            "Sending schedule",
            OUTREACH_WINDOW_LABEL,
            "Live delivery requires Abdullah's Gmail authorization, an enabled sender, and a valid approval for the current draft.",
        ),
        (
            "Lead priority",
            "High / Standard / Review / Excluded",
            "Green means a draft is ready. Blue is qualified. Amber needs eligibility review. Light red marks an excluded lead.",
        ),
    ]
