/**
 * Updates 'IE - Assignments' (gid=462483284) for today's day of the week:
 *   - Col D: Total domains added in Discovery, SR, and CPT tabs
 *   - Col E: Total domains marked "Closed" in Col BM of each tab
 */
function updateDailyIEAssignments() {
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  const summaryWs = ss.getSheetByName('IE - Assignments');
  if (!summaryWs) return;

  const todayName = Utilities.formatDate(new Date(), 'Asia/Kolkata', 'EEEE');
  const lastRow = summaryWs.getLastRow();
  if (lastRow < 2) return;

  const summaryRows = summaryWs.getRange(2, 1, lastRow - 1, 2).getValues();
  let startIdx = -1;
  for (let i = 0; i < summaryRows.length; i++) {
    if (String(summaryRows[i][0] || '').trim().toLowerCase() === todayName.toLowerCase()) {
      startIdx = i;
      break;
    }
  }
  if (startIdx === -1) return; // Weekend or day not listed

  const TAB_GIDS = {
    'Discovery': 0,
    'SR': 1967369813,
    'CPT': 1446455808,
  };
  const sheetsById = {};
  ss.getSheets().forEach(s => { sheetsById[s.getSheetId()] = s; });

  for (let offset = 0; offset < 3; offset++) {
    const rowIdx = startIdx + offset;
    if (rowIdx >= summaryRows.length) break;
    const tabName = String(summaryRows[rowIdx][1] || '').trim();
    const ws = sheetsById[TAB_GIDS[tabName]] || ss.getSheetByName(tabName);
    if (!ws) continue;

    const wsLast = ws.getLastRow();
    let totalDomains = 0;
    let closedCount = 0;
    if (wsLast >= 3) {
      const domVals = ws.getRange(3, 1, wsLast - 2, 1).getValues();
      const bmVals = ws.getRange(3, 65, wsLast - 2, 1).getValues(); // Col BM (65)
      for (let r = 0; r < domVals.length; r++) {
        if (String(domVals[r][0] || '').trim()) {
          totalDomains++;
          if (String(bmVals[r][0] || '').trim().toLowerCase() === 'closed') {
            closedCount++;
          }
        }
      }
    }
    const sheetRow = rowIdx + 2;
    summaryWs.getRange(sheetRow, 4, 1, 2).setValues([[totalDomains, closedCount]]);
  }
}
