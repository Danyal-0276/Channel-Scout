"""Set up the same-tab paste area on the assigned operator workbook."""

import argparse
from pathlib import Path

import httpx

from channel_scout.cli import sheets_client
from channel_scout.config import Settings
from channel_scout.integrations import request
from channel_scout.manual_intake import (
    INTAKE_END_ROW, INTAKE_FIRST_ROW, INTAKE_HEADER_ROW, INTAKE_HEADERS, SOURCE_LABEL, intake_ready, table_intake_ready,
)


PASTE_EXAMPLE_RANGE = "'Settings'!A99:C107"
PASTE_EXAMPLE_ROWS = [
    ["Paste example and duplicate leads"],
    ["CV — Channel name", "Trailside Studio", "Use the name shown on YouTube. These examples are placeholders."],
    ["CW — Outreach email", "hello@example.com", "Required. Paste one complete address."],
    ["CX — Niche", "Travel", "Optional. Leave blank if you do not know the niche."],
    ["CY — YouTube link or @handle", "@TrailsideStudio", "A channel link, handle, video link, or channel ID helps identify the correct channel."],
    ["CZ — Import status", "Leave blank", "ChannelScout fills this in. A successful paste shows Registered — see Leads after sync."],
    ["Already in Leads or archived", "Use the original Leads row", "ChannelScout keeps the existing row and its approval. To add or correct an address, enter it in Outreach email (AK) on that row."],
    ["After changing an address", "Review and approve the new draft", "Wait for Pending Approval, review the new recipient and message in Outreach, then select Approved on the original Leads row."],
    ["If the lead is archived", "Restore it only if you want to contact it", "Use the Lead action filter to show archived rows and choose Active on the original row."],
]


TABLE_EXAMPLE_ROWS = [
    ["Example for the next empty Leads row"],
    ["AB — Niche", "Travel", "Optional. ChannelScout can use a public YouTube topic when this is blank."],
    ["AC — Channel Name", "Trailside Studio", "Example only. Use the creator's actual channel name."],
    ["AD — Channel URL", "@TrailsideStudio", "Paste a YouTube URL, handle, video link, or channel ID to confirm the channel."],
    ["AK — Outreach email", "hello@example.com", "Required. Paste one complete address."],
    ["BA — Outreach Status", "Leave blank", "The hourly job fills this in. Pending Approval means the draft is ready to review."],
    ["Already in Leads or archived", "Use the original Leads row", "Add or correct an address in Outreach email (AK) on the original row."],
    ["After changing an address", "Review and approve the new draft", "Wait for Pending Approval, review the recipient and copy in Outreach, then choose Approved in Leads."],
    ["If the lead is archived", "Show it using Lead action", "Choose Active on the original row if you want to contact that channel again."],
]


def configure_paste_example(sheets, sheet_id):
    rows = sheets.rows(PASTE_EXAMPLE_RANGE, params={"valueRenderOption": "FORMULA"})
    if rows in (PASTE_EXAMPLE_ROWS, TABLE_EXAMPLE_ROWS):
        return
    if rows:
        raise ValueError("The Settings example range already contains data")
    cells = [{"values": [{"userEnteredValue": {"stringValue": value}} for value in row]}
             for row in PASTE_EXAMPLE_ROWS]
    sheets.batch_update([
        {"updateCells": {"start": {"sheetId": sheet_id, "rowIndex": 98, "columnIndex": 0},
                         "rows": cells, "fields": "userEnteredValue"}},
        {"repeatCell": {
            "range": {"sheetId": sheet_id, "startRowIndex": 98, "endRowIndex": 99,
                      "startColumnIndex": 0, "endColumnIndex": 3},
            "cell": {"userEnteredFormat": {"backgroundColor": {"red": 0.12, "green": 0.20, "blue": 0.33},
                                             "textFormat": {"bold": True, "foregroundColor": {"red": 1, "green": 1, "blue": 1}}}},
            "fields": "userEnteredFormat.backgroundColor,userEnteredFormat.textFormat",
        }},
        {"repeatCell": {
            "range": {"sheetId": sheet_id, "startRowIndex": 99, "endRowIndex": 107,
                      "startColumnIndex": 0, "endColumnIndex": 3},
            "cell": {"userEnteredFormat": {"wrapStrategy": "WRAP", "verticalAlignment": "TOP"}},
            "fields": "userEnteredFormat.wrapStrategy,userEnteredFormat.verticalAlignment",
        }},
        {"autoResizeDimensions": {"dimensions": {
            "sheetId": sheet_id, "dimension": "ROWS", "startIndex": 98, "endIndex": 107,
        }}},
    ])
    if sheets.rows(PASTE_EXAMPLE_RANGE) != PASTE_EXAMPLE_ROWS:
        raise ValueError("Could not verify the Settings paste example")


def configure(sheets):
    tabs = request(
        sheets.client, "sheets", "GET", sheets.url, headers=sheets.token.headers(),
        params={"fields": "sheets(properties(sheetId,title,gridProperties),basicFilter,conditionalFormats)"},
    )["sheets"]
    tabs = {tab["properties"]["title"]: tab for tab in tabs}
    leads, outreach, settings = (tabs[name] for name in ("Leads", "Outreach", "Settings"))
    lead_id, out_id, settings_id = (tab["properties"]["sheetId"] for tab in (leads, outreach, settings))
    lead_grid = leads["properties"]["gridProperties"]
    if (leads.get("basicFilter", {}).get("range", {}).get("endRowIndex", 0) >= INTAKE_HEADER_ROW
            or not sheets.rows("'Outreach'!A5", params={"valueRenderOption": "FORMULA"})[0][0].startswith("=LET(")):
        raise ValueError("Expected the ChannelScout layout with the paste area below the Leads filter")
    installed = lead_grid["columnCount"] >= 105 and intake_ready(sheets)
    if installed:
        configure_paste_example(sheets, settings_id)
        print("Paste area and Settings example verified.")
        return
    if lead_grid["columnCount"] != 97 or sheets.rows("'Outreach'!L4:L2500"):
        raise ValueError("Paste or Outreach source columns already contain data")
    help_rows = sheets.rows("'Settings'!A1:C120", params={"valueRenderOption": "FORMULA"})
    labels = {row[0]: number for number, row in enumerate(help_rows, 1) if row and row[0]}
    required = ["When to expect updates", "Draft for typed email addresses", "What it picks up", "Pause new lead intake"]
    if any(label not in labels for label in required) or len(help_rows) >= 92:
        raise ValueError("Expected the existing ChannelScout Settings layout")

    requests = [{"appendDimension": {"sheetId": lead_id, "dimension": "COLUMNS", "length": 8}}]
    if lead_grid["rowCount"] < INTAKE_END_ROW:
        requests.append({"appendDimension": {
            "sheetId": lead_id, "dimension": "ROWS", "length": INTAKE_END_ROW - lead_grid["rowCount"],
        }})

    def dimensions(sheet, start, end, **properties):
        requests.append({"updateDimensionProperties": {
            "range": {"sheetId": sheet, "dimension": "COLUMNS", "startIndex": start, "endIndex": end},
            "properties": properties, "fields": ",".join(properties),
        }})

    def write(sheet, row, col, values):
        rows = []
        for line in values:
            rows.append({"values": [
                {"userEnteredValue": {"formulaValue" if value.startswith("=") else "stringValue": value}}
                for value in line
            ]})
        requests.append({"updateCells": {
            "start": {"sheetId": sheet, "rowIndex": row - 1, "columnIndex": col},
            "rows": rows, "fields": "userEnteredValue",
        }})

    def region(sheet, row, end_row, col, end_col):
        return {"sheetId": sheet, "startRowIndex": row - 1, "endRowIndex": end_row,
                "startColumnIndex": col, "endColumnIndex": end_col}

    def format_cells(sheet, row, end_row, col, end_col, style):
        requests.append({"repeatCell": {
            "range": region(sheet, row, end_row, col, end_col),
            "cell": {"userEnteredFormat": style}, "fields": "userEnteredFormat",
        }})

    def highlight(sheet, last, col, formula):
        requests.append({"addConditionalFormatRule": {"index": 0, "rule": {
            "ranges": [region(sheet, 5, last, c, c + 1) for c in col],
            "booleanRule": {"condition": {"type": "CUSTOM_FORMULA", "values": [{"userEnteredValue": formula}]},
                            "format": {"backgroundColor": {"red": 0.89, "green": 0.83, "blue": 0.98}}},
        }}})

    go_to_paste = f'=HYPERLINK("#gid={lead_id}&range=CV{INTAKE_FIRST_ROW}","Open Paste new leads")'
    write(lead_id, 2, 97, [[go_to_paste]])
    write(lead_id, 4, 97, [["Lead source"], [
        f'=ARRAYFORMULA(IF(AE5:AE="","",IF(COUNTIF(CU2:CU,AE5:AE),"{SOURCE_LABEL}","ChannelScout")))'
    ]])
    write(lead_id, INTAKE_HEADER_ROW - 2, 99, [["Paste new leads"], [
        "Paste values only in the four input columns. The hourly job writes Import status."
    ]])
    write(lead_id, INTAKE_HEADER_ROW, 99, [INTAKE_HEADERS])
    write(out_id, 4, 11, [["Lead source"], [
        '=MAP(C5:C,LAMBDA(url,IF(url="","",IF(COUNTIF(Leads!CU2:CU,'
        f'IFERROR(REGEXEXTRACT(url,"/channel/(UC[A-Za-z0-9_-]{{22}})"),"unknown")),'
        f'"{SOURCE_LABEL}","ChannelScout"))))'
    ]])
    dimensions(lead_id, 97, 98, pixelSize=174)
    dimensions(lead_id, 98, 99, hiddenByUser=True)
    dimensions(lead_id, 99, 100, pixelSize=265)
    dimensions(lead_id, 100, 104, pixelSize=270)
    dimensions(lead_id, 104, 105, hiddenByUser=True)
    dimensions(out_id, 11, 12, pixelSize=175, hiddenByUser=False)

    navy = {"red": 0.12, "green": 0.20, "blue": 0.33}
    white = {"red": 1, "green": 1, "blue": 1}
    header = {"backgroundColor": navy, "textFormat": {"bold": True, "foregroundColor": white}, "wrapStrategy": "WRAP"}
    editable = {"backgroundColor": {"red": 1, "green": 0.97, "blue": 0.86},
                "numberFormat": {"type": "TEXT"}, "wrapStrategy": "WRAP"}
    format_cells(lead_id, 4, 4, 97, 98, header)
    format_cells(lead_id, INTAKE_HEADER_ROW - 2, INTAKE_HEADER_ROW - 2, 99, 104, header)
    format_cells(lead_id, INTAKE_HEADER_ROW, INTAKE_HEADER_ROW, 99, 104, header)
    format_cells(lead_id, INTAKE_FIRST_ROW, INTAKE_END_ROW, 99, 103, editable)
    format_cells(lead_id, INTAKE_FIRST_ROW, INTAKE_END_ROW, 103, 104, {"wrapStrategy": "WRAP"})
    format_cells(out_id, 4, 4, 11, 12, header)
    highlight(lead_id, lead_grid["rowCount"], (28, 97), f'=$CT5="{SOURCE_LABEL}"')
    highlight(out_id, outreach["properties"]["gridProperties"]["rowCount"], (1, 11), f'=$L5="{SOURCE_LABEL}"')

    if out_filter := outreach.get("basicFilter"):
        out_filter["range"]["endColumnIndex"] = max(out_filter["range"].get("endColumnIndex", 0), 12)
        requests.append({"setBasicFilter": {"filter": out_filter}})

    write(settings_id, labels[required[0]], 2, [[
        "The hourly job checks pasted channels and prepares drafts for active leads with typed or verified public emails, even while discovery is paused."
    ]])
    write(settings_id, labels[required[1]], 0, [[
        "Draft outreach for existing and pasted leads", "channelscout-manual-drafts",
        "Runs hourly at :10 Pakistan time. It checks the paste area, resolves channels, prepares drafts and syncs Leads and Outreach."
    ]])
    write(settings_id, labels[required[2]], 1, [[
        go_to_paste, "Paste a new channel in Leads. To enter or update an address for an existing channel, use Outreach email (AK) on its original row."
    ]])
    write(settings_id, labels[required[3]], 2, [[
        "The hourly job continues drafting from Leads and checking the paste area. The nightly job sends approved outreach at 1:00–1:55 a.m. PKT."
    ]])
    write(settings_id, 92, 0, [
        ["Paste new leads into ChannelScout"],
        ["1. Open the paste area", go_to_paste, "Paste values only into the yellow cells, one channel per row. Paste office-sheet data you have permission to use."],
        ["2. Required", "Email + channel name or YouTube reference", "Paste one full email. A channel URL, @handle, video link, or Channel ID gives the clearest match. Add the link if a name match cannot be confirmed."],
        ["3. Optional", "Niche", "Paste the niche if known. ChannelScout uses a public YouTube topic when available and leaves uncertain channels Uncategorized."],
        ["4. Filled by ChannelScout", "Channel details, recent uploads, and draft", "The hourly job looks up the official title, channel ID and URL, visible subscriber count and country, and recent public video details. It uses these to choose a pitch and prepare the draft."],
        ["5. Find your imports", SOURCE_LABEL, "Purple channel names and Lead source labels mark imported channels in Leads and Outreach. Use Import status to see whether an entry needs correction."],
        ["6. Approve to send", "Outreach → review → Leads approval", "Wait for Pending Approval, review the address and draft, then choose Approved on the lead. The nightly sender handles approved drafts at its normal time."],
    ])
    format_cells(settings_id, 92, 92, 0, 3, header)
    format_cells(settings_id, 93, 98, 0, 3, {"wrapStrategy": "WRAP", "verticalAlignment": "TOP"})
    requests.append({"autoResizeDimensions": {"dimensions": {
        "sheetId": settings_id, "dimension": "ROWS", "startIndex": 92, "endIndex": 98,
    }}})
    sheets.batch_update(requests)
    assert intake_ready(sheets)
    assert sheets.rows("'Leads'!CT4") == [["Lead source"]]
    assert sheets.rows("'Outreach'!L4") == [["Lead source"]]
    assert sheets.rows("'Settings'!A92") == [["Paste new leads into ChannelScout"]]
    configure_paste_example(sheets, settings_id)
    print("Paste area, Settings example, and source labels verified.")


def configure_main_table(sheets):
    tabs = {tab["properties"]["title"]: tab for tab in sheets.metadata()["sheets"]}
    lead_id = tabs["Leads"]["properties"]["sheetId"]
    settings_id = tabs["Settings"]["properties"]["sheetId"]
    if not table_intake_ready(sheets) or not sheets.has_protected_bindings(tabs["Leads"]):
        raise ValueError("Expected the protected ChannelScout Leads layout")
    example = sheets.rows(PASTE_EXAMPLE_RANGE)
    if example not in (PASTE_EXAMPLE_ROWS, TABLE_EXAMPLE_ROWS):
        raise ValueError("Expected the existing ChannelScout Settings example")
    if example == TABLE_EXAMPLE_ROWS:
        return
    last_row = ('MAX(5,IFERROR(MAX(FILTER(ROW(Leads!AE5:AE),'
                '(Leads!AE5:AE<>"")+(Leads!AC5:AC<>"")+(Leads!AD5:AD<>"")+'
                '(Leads!AB5:AB<>"")+(Leads!AK5:AK<>"")))+1,5))')
    go_to_row = f'=HYPERLINK("#gid={lead_id}&range=AC"&{last_row},"Open next empty lead row")'

    def write(sheet, row, col, values):
        return {"updateCells": {
            "start": {"sheetId": sheet, "rowIndex": row - 1, "columnIndex": col},
            "rows": [{"values": [
                {"userEnteredValue": {"formulaValue" if value.startswith("=") else "stringValue": value}}
                for value in line
            ]} for line in values],
            "fields": "userEnteredValue",
        }}

    sheets.batch_update([
        write(lead_id, 2, 97, [[go_to_row]]),
        write(settings_id, 92, 0, [
            ["Add channels below the existing Leads"],
            ["1. Open the next empty row", go_to_row,
             "Paste values into the existing Leads columns below the current list. Leave Channel ID and Approval blank."],
        ]),
        write(settings_id, 84, 1, [[
            go_to_row, "Add a new channel below the existing Leads, or edit Outreach email (AK) on an existing row."
        ]]),
        write(settings_id, 99, 0, TABLE_EXAMPLE_ROWS),
        {"updateDimensionProperties": {
            "range": {"sheetId": lead_id, "dimension": "COLUMNS", "startIndex": 99, "endIndex": 105},
            "properties": {"hiddenByUser": True},
            "fields": "hiddenByUser",
        }},
        {"autoResizeDimensions": {"dimensions": {
            "sheetId": settings_id, "dimension": "ROWS", "startIndex": 98, "endIndex": 107,
        }}},
    ])
    if sheets.rows(PASTE_EXAMPLE_RANGE) != TABLE_EXAMPLE_ROWS:
        raise ValueError("Could not verify the inline example")
    print("Settings now points to the next empty Leads row.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--main-table", action="store_true")
    args = parser.parse_args()
    with httpx.Client(timeout=30, trust_env=False) as client:
        sheets = sheets_client(Settings(Path.cwd()), client)
        configure(sheets)
        if args.main_table:
            configure_main_table(sheets)
