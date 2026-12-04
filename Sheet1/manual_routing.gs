/**
 * Routes failed rows from CF_IF_Engine_Database (Col BK) to the Manual Routing spreadsheet
 * (1zdO4IhMNUNCVVA2P5fWKAHqKLsJfQvRXV2p-L7T7BRU) by category, deduplicating by Domain (Col A).
 */
function routeManualFailureRows() {
  const SOURCE_SHEET_ID = '1UX93IIAloSeGB-pIedxQnHZgR-aCQRtGLqCmq-QsXiA';
  const SOURCE_TAB_NAME = 'CF_IF_Engine_Database';
  const TARGET_SHEET_ID = '1zdO4IhMNUNCVVA2P5fWKAHqKLsJfQvRXV2p-L7T7BRU';

  const TARGET_GIDS = {
    'Discovery - Manual': 0,
    'SR - Manual': 1967369813,
    'CPT - Manual': 1446455808,
  };

  const srcWs = SpreadsheetApp.openById(SOURCE_SHEET_ID).getSheetByName(SOURCE_TAB_NAME);
  const lastRow = srcWs.getLastRow();
  if (lastRow < 3) return;

  const data = srcWs.getRange(3, 1, lastRow - 2, 64).getValues(); // Cols A..BL
  const targetSs = SpreadsheetApp.openById(TARGET_SHEET_ID);
  const sheetsById = {};
  targetSs.getSheets().forEach(s => { sheetsById[s.getSheetId()] = s; });

  const buckets = { 'Discovery - Manual': [], 'SR - Manual': [], 'CPT - Manual': [] };
  data.forEach(row => {
    const domain = String(row[0] || '').trim();
    const team = String(row[62] || '').trim(); // Col BK (0-indexed 62)
    if (domain && buckets[team]) {
      buckets[team].push(row);
    }
  });

  Object.keys(buckets).forEach(team => {
    const rowsToCopy = buckets[team];
    if (!rowsToCopy.length) return;
    const ws = sheetsById[TARGET_GIDS[team]];
    if (!ws) return;

    const existingLast = ws.getLastRow();
    const existingDomains = new Set();
    if (existingLast >= 2) {
      ws.getRange(2, 1, existingLast - 1, 1).getValues().forEach(r => {
        const d = String(r[0] || '').trim().toLowerCase();
        if (d) existingDomains.add(d);
      });
    }

    const freshRows = rowsToCopy
      .filter(r => !existingDomains.has(String(r[0] || '').trim().toLowerCase()))
      .map(r => r.concat(['Yet to Pick'])); // Col BM: default status
    if (freshRows.length) {
      const startRow = existingLast + 1;
      ws.getRange(startRow, 1, freshRows.length, freshRows[0].length).setValues(freshRows);
      const dvRule = SpreadsheetApp.newDataValidation()
        .requireValueInList(['Yet to Pick', 'WIP', 'Closed'], true)
        .setAllowInvalid(false)
        .build();
      ws.getRange(startRow, 65, freshRows.length, 1).setDataValidation(dvRule);
    }
  });
}
