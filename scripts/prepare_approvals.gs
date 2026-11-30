/** @OnlyCurrentDoc */

function onOpen() {
  SpreadsheetApp.getUi().createMenu('ChannelScout')
    .addItem('Prepare approval rows', 'prepareChannelScoutApprovals')
    .addToUi();
}

function prepareChannelScoutApprovals() {
  const lock = LockService.getDocumentLock();
  lock.waitLock(5000);
  try {
    const workbook = SpreadsheetApp.getActiveSpreadsheet();
    const approvals = workbook.getSheetByName('Approvals');
    const leads = workbook.getSheetByName('Leads');
    if (!approvals || !leads || !approvals.getProtections(SpreadsheetApp.ProtectionType.SHEET)
      .some(rule => rule.canEdit() && !rule.isWarningOnly() && rule.getUnprotectedRanges().length === 0)) {
      throw new Error('Run this from an account allowed to edit the protected Approvals tab.');
    }

    const [approvalHeaders, ...existing] = approvals.getDataRange().getDisplayValues();
    if (approvalHeaders.slice(0, 4).join('|') !== 'Draft ID|Review Token|Decision|Eligibility Evidence') {
      throw new Error('Approvals headers changed.');
    }
    const [headers, ...records] = leads.getDataRange().getDisplayValues();
    const columns = ['Draft ID', 'Review Token', 'Outreach Status', 'Channel', 'Subject']
      .map(name => {
        const first = headers.indexOf(name);
        if (first === -1 || first !== headers.lastIndexOf(name)) {
          throw new Error('Missing or duplicate Leads header: ' + name);
        }
        return first;
      });
    const known = new Set(existing.map(row => row[0]));
    const pending = [];
    for (const record of records) {
      const [draftId, token, status, channel, subject] = columns.map(column => record[column]);
      if (status !== 'Pending Approval' || !/^[0-9a-f-]{36}$/i.test(draftId)
          || !/^[A-Za-z0-9_-]+$/.test(token) || known.has(draftId)) {
        continue;
      }
      const literal = value => /^[=+\-@]/.test(value) ? "'" + value : value;
      pending.push([draftId, token, 'Pending', '', literal(channel), literal(subject)]);
      known.add(draftId);
    }
    if (!approvalHeaders[4] && !approvalHeaders[5]
        && existing.every(row => !row[4] && !row[5])) {
      approvals.getRange('E1:F1').setValues([['Channel', 'Draft subject']]);
    } else if (approvalHeaders[4] !== 'Channel' || approvalHeaders[5] !== 'Draft subject') {
      throw new Error('Approvals columns E and F already contain other data.');
    }
    const start = approvals.getLastRow() + 1;
    const missing = start + pending.length - 1 - approvals.getMaxRows();
    if (missing > 0) approvals.insertRowsAfter(approvals.getMaxRows(), missing);
    const rule = SpreadsheetApp.newDataValidation()
      .requireValueInList(['Pending', 'Yes, approved', 'No', 'Revoke', 'Approve'], true)
      .setAllowInvalid(false)
      .setHelpText('Review the exact draft in Leads and enter eligibility evidence before approving.')
      .build();
    approvals.getRange(2, 3, Math.max(1, start + pending.length - 2)).setDataValidation(rule);
    if (pending.length) approvals.getRange(start, 1, pending.length, 6).setValues(pending);
    SpreadsheetApp.flush();
    workbook.setActiveSheet(approvals);
    workbook.toast(pending.length + ' pending approval rows added.', 'ChannelScout');
  } finally {
    lock.releaseLock();
  }
}
