/**
 * Processes "Closed" rows (Col BM == "Closed") in Discovery, SR, and CPT tabs of
 * 1zdO4IhMNUNCVVA2P5fWKAHqKLsJfQvRXV2p-L7T7BRU:
 *   - Scraping failures -> forward to next manual tab (Discovery -> SR -> CPT; CPT stays).
 *   - Non-scraping failures -> write updated manual fields back to CF_IF_Engine_Database
 *     (1UX93IIAloSeGB-pIedxQnHZgR-aCQRtGLqCmq-QsXiA) and clear downstream cols for retry.
 */
function returnClosedManualRows() {
  const AUTO_SHEET_ID = '1UX93IIAloSeGB-pIedxQnHZgR-aCQRtGLqCmq-QsXiA';
  const AUTO_TAB_NAME = 'CF_IF_Engine_Database';
  const MANUAL_SS = SpreadsheetApp.getActiveSpreadsheet();

  const TAB_GIDS = { 'Discovery': 0, 'SR': 1967369813, 'CPT': 1446455808 };
  const NEXT_MANUAL_TAB = { 'Discovery': 'SR', 'SR': 'CPT', 'CPT': null };

  const sheetsById = {};
  MANUAL_SS.getSheets().forEach(s => { sheetsById[s.getSheetId()] = s; });

  const autoWs = SpreadsheetApp.openById(AUTO_SHEET_ID).getSheetByName(AUTO_TAB_NAME);
  const autoLast = autoWs.getLastRow();
  const autoRowByDomain = {};
  if (autoLast >= 3) {
    autoWs.getRange(3, 1, autoLast - 2, 1).getValues().forEach((r, idx) => {
      const d = String(r[0] || '').trim().toLowerCase();
      if (d) autoRowByDomain[d] = idx + 3;
    });
  }

  const dvRule = SpreadsheetApp.newDataValidation()
    .requireValueInList(['Yet to Pick', 'WIP', 'Closed'], true)
    .setAllowInvalid(false)
    .build();

  ['Discovery', 'SR', 'CPT'].forEach(tabName => {
    const ws = sheetsById[TAB_GIDS[tabName]] || MANUAL_SS.getSheetByName(tabName);
    if (!ws) return;
    const lastRow = ws.getLastRow();
    if (lastRow < 3) return;

    const rows = ws.getRange(3, 1, lastRow - 2, 65).getValues(); // A..BM
    rows.forEach((row, i) => {
      const domain = String(row[0] || '').trim().toLowerCase();
      const statusBM = String(row[64] || '').trim().toLowerCase();
      if (!domain || statusBM !== 'closed') return;

      const colU = String(row[20] || '').trim().toUpperCase();
      const colX = String(row[23] || '').trim().toUpperCase();
      const isScrapeFailure = (
        ['NOT WORKING', 'PARKED', 'REDIRECTION'].includes(colU) || !colX.startsWith('SUCCESS')
      );

      if (isScrapeFailure) {
        const nextTab = NEXT_MANUAL_TAB[tabName];
        if (nextTab) {
          const nextWs = sheetsById[TAB_GIDS[nextTab]] || MANUAL_SS.getSheetByName(nextTab);
          if (nextWs) {
            const nextRow = row.slice(0, 64).concat(['Yet to Pick']);
            const targetRow = nextWs.getLastRow() + 1;
            nextWs.getRange(targetRow, 1, 1, 65).setValues([nextRow]);
            nextWs.getRange(targetRow, 65).setDataValidation(dvRule);
          }
        }
        ws.getRange(i + 3, 65).setValue('Synced');
        return;
      }

      const autoRowNum = autoRowByDomain[domain];
      if (!autoRowNum) return;

      if (tabName === 'Discovery') {
        // Copy IF Num..Pub Funnel ID (23..31 / W..AE) to 49-col Main Sheet; clear AF..AT (32..46)
        const discSlice = [row[39], row[40], row[41], row[44], row[45], row[46], '', row[48], row[49]];
        autoWs.getRange(autoRowNum, 23, 1, 9).setValues([discSlice]);
        autoWs.getRange(autoRowNum, 32, 1, 15).clearContent();
      } else if (tabName === 'SR') {
        // Copy SD..LD (cols 21..22 / U..V) to 49-col Main Sheet; clear AF..AT (32..46)
        autoWs.getRange(autoRowNum, 21, 1, 2).setValues([row.slice(37, 39)]);
        autoWs.getRange(autoRowNum, 32, 1, 15).clearContent();
      } else if (tabName === 'CPT') {
        // Copy Company Name..Contact (36..42 / AJ..AP) to 49-col Main Sheet; clear AR..AT (44..46)
        autoWs.getRange(autoRowNum, 36, 1, 7).setValues([[row[55], row[56], row[57], row[58], '', row[59], row[60]]]);
        autoWs.getRange(autoRowNum, 44, 1, 3).clearContent();
      }
      ws.getRange(i + 3, 65).setValue('Synced');
    });
  });
}
