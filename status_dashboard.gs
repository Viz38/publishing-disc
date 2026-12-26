/**
 * ============================================================================
 * PROCESSING TEAM — FWD ENGINE & OR ENGINE FLEET DASHBOARD (APPS SCRIPT)
 * ============================================================================
 *
 * Generates executive-grade 20-column (A..T) operational dashboards across
 * two dedicated tabs inside `1eVKXWnGNsHp8WmoqXo8Pz-mB6f7V7xGleMfd7CcahSA`:
 *
 *  1. "FWD Engine" (Fleet Name: "Processing team - FWD Engine"):
 *     - Tracks FWD Engine Sheets 1–4 (62-col `CF_IF_Engine_Database` schema)
 *       across Desktop-5080 and Desktop-5321.
 *     - Key pool (.env): 68 NIM Keys (19 SD/LD · 19 IF · 19 Feed · 11 CDP),
 *       16 Tracxn Tokens, 1 Gemini Key.
 *
 *  2. "OR Engine" (Fleet Name: "Processing team - OR Engine"):
 *     - Tracks OR Engine Console (41-col `Console` schema) on Desktop-9493
 *       (`https://9493-sheet1.rajath.world`).
 *     - Key pool (.env.or): 20 NIM Keys (7 SD/LD · 7 IF · 6 Feed),
 *       3 Tracxn Tokens, 1 Gemini Key.
 *
 * Strict 3-Sheet Workbook Rule:
 *   1. "FWD Engine"
 *   2. "OR Engine"
 *   3. "Production Budget Allocation" (gid=141654944)
 * All other sheets are pruned automatically on refresh.
 *
 * Preserves `updateFleetDashboards()` (and alias `updateStatusSheet()`) so the
 * existing 15-minute time-driven trigger continues running without changes.
 */

function buildAuthHeaders_(token) {
  var h = { 'Authorization': 'Bearer ' + token };
  if (STATUS_CONFIG.CF_ACCESS_CLIENT_ID && STATUS_CONFIG.CF_ACCESS_CLIENT_SECRET) {
    h['CF-Access-Client-Id'] = STATUS_CONFIG.CF_ACCESS_CLIENT_ID;
    h['CF-Access-Client-Secret'] = STATUS_CONFIG.CF_ACCESS_CLIENT_SECRET;
  }
  return h;
}

var STATUS_CONFIG = {
  AUTH_TOKEN: PropertiesService.getScriptProperties().getProperty('SERVICE_AUTH_TOKEN') || '',
  CF_ACCESS_CLIENT_ID: PropertiesService.getScriptProperties().getProperty('CF_ACCESS_CLIENT_ID') || '',
  CF_ACCESS_CLIENT_SECRET: PropertiesService.getScriptProperties().getProperty('CF_ACCESS_CLIENT_SECRET') || '',
  SERPER_API_KEY: PropertiesService.getScriptProperties().getProperty('SERPER_API_KEY') || '',
  OR_SERPER_API_KEY: PropertiesService.getScriptProperties().getProperty('OR_SERPER_API_KEY') || '',

  FWD_SHEET_NAME: 'FWD Engine',
  OR_SHEET_NAME: 'OR Engine',
  BUDGET_SHEET_NAME: 'Production Budget Allocation',
  BUDGET_SHEET_GID: 141654944,

  ALLOWED_WORKBOOK_SHEETS: [
    'FWD Engine',
    'OR Engine',
    'Production Budget Allocation'
  ],

  DEFAULT_SPREADSHEET_ID: '1eVKXWnGNsHp8WmoqXo8Pz-mB6f7V7xGleMfd7CcahSA',

  // Active IE / Manager Roster (`IE - Assignment Schedule`)
  ROSTER_SHEET_ID: '1zdO4IhMNUNCVVA2P5fWKAHqKLsJfQvRXV2p-L7T7BRU',
  ROSTER_SHEET_GID: 462483284,

  // Key capacities derived directly from `.env` (FWD) and `.env.or` (OR)
  FWD_KEYS: {
    totalTracxnTokens: 16,
    perHostTracxnTokens: 8, // 4 per sheet × 2 sheets per desktop (8 when sibling idle)
    totalNimKeys: 68,       // 17 per sheet × 4 sheets (zero overlap)
    perHostNimKeys: 34,     // 68 split across 2 production desktops (34 when sibling idle)
    totalGeminiKeys: 1
  },
  OR_KEYS: {
    totalTracxnTokens: 3,
    totalNimKeys: 20,       // 7 SD/LD + 7 IF + 6 Feed
    totalGeminiKeys: 1
  },

  // Processing team - FWD Engine (62-col `CF_IF_Engine_Database` sheets)
  TARGET_SHEETS: [
    {
      num: 1,
      name: 'FWD Engine - Sheet 1',
      shortName: 'FWD-1',
      sheetId: '1rAOTaMFwXEYFdJHK5bfmA6qAqihCMESJ0vPVxz-C2gg',
      sheetUrl: 'https://docs.google.com/spreadsheets/d/1rAOTaMFwXEYFdJHK5bfmA6qAqihCMESJ0vPVxz-C2gg/edit?gid=0#gid=0',
      tabName: 'CF_IF_Engine_Database',
      endpoints: [
        { host: 'Desktop-5080', url: 'https://5080-sheet1.rajath.world' }
      ]
    },
    {
      num: 2,
      name: 'FWD Engine - Sheet 2',
      shortName: 'FWD-2',
      sheetId: '1PxCnjnDPBhgwSz53hs3mXMXdSkHB3LqDM_oZe00Cy00',
      sheetUrl: 'https://docs.google.com/spreadsheets/d/1PxCnjnDPBhgwSz53hs3mXMXdSkHB3LqDM_oZe00Cy00/edit?gid=0#gid=0',
      tabName: 'CF_IF_Engine_Database',
      endpoints: [
        { host: 'Desktop-5080', url: 'https://5080-sheet2.rajath.world' }
      ]
    },
    {
      num: 3,
      name: 'FWD Engine - Sheet 3',
      shortName: 'FWD-3',
      sheetId: '1rjLjNxnwwAkU5u2pH42bCOXRN-aSoIpac7c-Ffdd2dg',
      sheetUrl: 'https://docs.google.com/spreadsheets/d/1rjLjNxnwwAkU5u2pH42bCOXRN-aSoIpac7c-Ffdd2dg/edit?gid=0#gid=0',
      tabName: 'CF_IF_Engine_Database',
      endpoints: [
        { host: 'Desktop-5321', url: 'https://5321-sheet3.rajath.world' }
      ]
    },
    {
      num: 4,
      name: 'FWD Engine - Sheet 4',
      shortName: 'FWD-4',
      sheetId: '1rAtY-yHOv2by40hHlqybf3RiMOxuizukoIpAeXyYsls',
      sheetUrl: 'https://docs.google.com/spreadsheets/d/1rAtY-yHOv2by40hHlqybf3RiMOxuizukoIpAeXyYsls/edit?gid=0#gid=0',
      tabName: 'CF_IF_Engine_Database',
      endpoints: [
        { host: 'Desktop-5321', url: 'https://5321-sheet4.rajath.world' }
      ]
    }
  ],
  DEVICES: [
    {
      name: 'Desktop-5080',
      baseUrl: 'https://5080-sheet1.rajath.world',
      fallbackUrl: 'https://5080-sheet2.rajath.world',
      networkRoute: '5080-*.rajath.world',
      maxSlots: 2
    },
    {
      name: 'Desktop-5321',
      baseUrl: 'https://5321-sheet3.rajath.world',
      fallbackUrl: 'https://5321-sheet4.rajath.world',
      networkRoute: '5321-*.rajath.world',
      maxSlots: 2
    }
  ],

  // Processing team - OR Engine (41-col `Console` sheet on Desktop-9493)
  OR_TARGET_SHEETS: [
    {
      num: 1,
      name: 'OR Engine - Console',
      shortName: 'OR-1',
      sheetId: '1cRk9AEzmRE36yIx0NU6mxFaHvcFg62HcRLrCjBevSYA',
      sheetUrl: 'https://docs.google.com/spreadsheets/d/1cRk9AEzmRE36yIx0NU6mxFaHvcFg62HcRLrCjBevSYA/edit?gid=0#gid=0',
      tabName: 'Console',
      endpoints: [
        { host: 'Desktop-9493', url: 'https://9493-sheet1.rajath.world' }
      ]
    }
  ],
  OR_DEVICES: [
    {
      name: 'Desktop-9493',
      baseUrl: 'https://9493-sheet1.rajath.world',
      networkRoute: '9493-sheet1.rajath.world',
      maxSlots: 1
    }
  ]
};

/**
 * Resolves the target dashboard spreadsheet.
 */
function getDashboardSpreadsheet() {
  var ss = null;
  try {
    ss = SpreadsheetApp.getActiveSpreadsheet();
  } catch (e) {}
  if (!ss) {
    try {
      ss = SpreadsheetApp.openById(STATUS_CONFIG.DEFAULT_SPREADSHEET_ID);
    } catch (e) {
      Logger.log('Could not open spreadsheet by DEFAULT_SPREADSHEET_ID: ' + e.message);
    }
  }
  if (!ss) {
    throw new Error('Dashboard spreadsheet could not be opened: ' + STATUS_CONFIG.DEFAULT_SPREADSHEET_ID);
  }
  return ss;
}

/**
 * Enforces strictly 3 sheets in the workbook:
 *   1. "FWD Engine"
 *   2. "OR Engine"
 *   3. "Production Budget Allocation" (gid=141654944)
 * Renames legacy "Production Fleet" -> "FWD Engine" and "Testing Fleet" -> "OR Engine"
 * when possible, and deletes all other sheets (including templates & Test Fleet Budget Allocation).
 */
function enforceExactThreeSheets(ss) {
  if (!ss) return;

  var fwdSheet = ss.getSheetByName(STATUS_CONFIG.FWD_SHEET_NAME);
  if (!fwdSheet) {
    var legacyProd = ss.getSheetByName('Production Fleet');
    if (legacyProd) {
      legacyProd.setName(STATUS_CONFIG.FWD_SHEET_NAME);
      fwdSheet = legacyProd;
    } else {
      fwdSheet = ss.insertSheet(STATUS_CONFIG.FWD_SHEET_NAME, 0);
    }
  }

  var orSheet = ss.getSheetByName(STATUS_CONFIG.OR_SHEET_NAME);
  if (!orSheet) {
    var legacyTest = ss.getSheetByName('Testing Fleet');
    if (legacyTest) {
      legacyTest.setName(STATUS_CONFIG.OR_SHEET_NAME);
      orSheet = legacyTest;
    } else {
      orSheet = ss.insertSheet(STATUS_CONFIG.OR_SHEET_NAME, 1);
    }
  }

  try {
    ss.setActiveSheet(fwdSheet);
  } catch (e) {}

  var allowed = STATUS_CONFIG.ALLOWED_WORKBOOK_SHEETS;
  var allSheets = ss.getSheets();
  for (var i = 0; i < allSheets.length; i++) {
    var s = allSheets[i];
    var sName = s.getName();
    var sId = s.getSheetId();
    if (allowed.indexOf(sName) === -1 && sId !== STATUS_CONFIG.BUDGET_SHEET_GID) {
      try {
        ss.deleteSheet(s);
        Logger.log('Deleted extraneous sheet: ' + sName + ' (gid=' + sId + ')');
      } catch (err) {
        Logger.log('Could not delete sheet ' + sName + ': ' + err);
      }
    }
  }

  // Ensure tab order: 1) FWD Engine, 2) OR Engine, 3) Production Budget Allocation
  try {
    ss.setActiveSheet(fwdSheet);
    ss.moveActiveSheet(1);
    ss.setActiveSheet(orSheet);
    ss.moveActiveSheet(2);
  } catch (e) {}
}

/**
 * Helper: checks whether a CDP field cell contains a genuine extracted value.
 */
function isValidCdpVal_(val) {
  if (val === null || val === undefined) return false;
  var s = String(val).trim();
  if (!s) return false;
  var low = s.toLowerCase();
  if (
    low === '-' ||
    low === 'n/a' ||
    low === 'na' ||
    low === 'none' ||
    low === 'null' ||
    low === 'not found' ||
    low === 'mismatch' ||
    low === 'error'
  ) {
    return false;
  }
  return true;
}

/**
 * Parse exact Waterfall (BU) pages scraped from Col W (tcStatus) & Col AB (tcSignals).
 * Handles full Waterfall (`WATERFALL_HTTP_TLS (11p)`), TC-homepage + Waterfall subpages
 * (`SUBPAGES_MERGED_9/12`), partial TC recovery (`WATERFALL_PARTIAL_4/6`), and prevents
 * legacy low-content Waterfall rows (`SUCCESS: 57` with blank signals) from being counted as TC.
 */
function parseWaterfallPages_(tcStatus, tcSignals) {
  var st = String(tcStatus || '').trim().toUpperCase();
  var sig = String(tcSignals || '').trim().toUpperCase();
  var isWfPartial = sig.indexOf('WATERFALL_PARTIAL') !== -1;
  var isWfLenStatus = /^SUCCESS:\s*\d+$/.test(st);
  var isWfFull = (
    (sig.indexOf('WATERFALL_') !== -1 && !isWfPartial && sig.indexOf('WATERFALL_FAILED') === -1) ||
    (isWfLenStatus && !isWfPartial && sig.indexOf('SUBPAGES_MERGED_') === -1)
  );
  var wfPages = 0;
  if (isWfFull) {
    var mWfp = sig.match(/WATERFALL_[^,\n]*\((\d+)P\)/);
    wfPages += mWfp ? Number(mWfp[1]) : 1;
  }
  if (isWfPartial && sig.indexOf('WATERFALL_PARTIAL_FAILED') === -1 && sig.indexOf('WATERFALL_PARTIAL_0/') === -1) {
    var mPart = sig.match(/WATERFALL_PARTIAL_(\d+)\/\d+/);
    wfPages += mPart ? Number(mPart[1]) : 1;
  }
  var mSub = sig.match(/SUBPAGES_MERGED_(\d+)\/\d+/);
  if (mSub) {
    wfPages += Number(mSub[1]);
  }
  return { isWfFull: isWfFull, wfPages: wfPages };
}

/**
 * Empty audit structure matching all 20-column dashboard metrics.
 */
function emptyAuditMetrics_() {
  return {
    total: 0,
    completed: 0,
    tcResolved: 0,
    tcSuccess: 0,
    tcPagesScraped: 0,
    waterfallScraped: 0,
    sdLd: 0,
    industryPredicted: 0,
    feedPredicted: 0,
    feedCheckYes: 0,
    manualDomains: 0,
    cdpPassed: 0,
    companyName: 0,
    fy: 0,
    logo: 0,
    address: 0,
    linkedin: 0,
    socialMedia: 0,
    email: 0,
    phone: 0,
    published: 0
  };
}

/**
 * Ground-truth auditor for 62-column FWD Engine sheets (`CF_IF_Engine_Database`, Cols A..BJ).
 */
function auditFwdSheetDynamically(sheetId, tabName) {
  var m = emptyAuditMetrics_();
  if (!sheetId) return m;
  try {
    var ss = SpreadsheetApp.openById(sheetId);
    var ws = ss.getSheetByName(tabName || 'CF_IF_Engine_Database') || ss.getSheets()[0];
    if (!ws) return m;
    var lastRow = ws.getLastRow();
    var lastCol = Math.min(62, ws.getLastColumn());
    if (lastRow <= 2 || lastCol < 1) return m;

    var numRows = lastRow - 2;
    var data = ws.getRange(3, 1, numRows, lastCol).getValues();

    var terminalTc = { 'FAILED': true, 'PARKED': true, 'NOT WORKING': true, 'REDIRECTION': true };
    var doneMovements = {
      'DONE': true, 'TRUE': true, 'YES': true, 'MOVED': true, 'MOVED_OUT': true,
      'SNOOZED': true, 'MARKED_IRRELEVANT': true, 'MARKED_FOR_LATER': true,
      'ESCALATED': true, 'SKIPPED_UNASSIGNABLE': true
    };

    for (var i = 0; i < data.length; i++) {
      var r = data[i];
      var dom = r[0] ? String(r[0]).trim() : '';
      if (!dom) continue;
      m.total++;

      // Col W (22): TC Status, Col AB (27): TC Signals, Col AC (28): Raw Data
      var tcStatus = (lastCol > 22 && r[22]) ? String(r[22]).trim().toUpperCase() : '';
      var tcSignals = (lastCol > 27 && r[27]) ? String(r[27]).trim().toUpperCase() : '';
      var rawData = (lastCol > 28 && r[28]) ? String(r[28]).trim() : '';
      var isTcSucc = (tcStatus.indexOf('SUCCESS') !== -1 || tcStatus === 'DONE' || tcStatus === 'WORKING' || (rawData !== '' && rawData.indexOf('Error') !== 0 && rawData.indexOf('FAILED') !== 0));
      var isTcTerm = Boolean(terminalTc[tcStatus]);
      if (isTcSucc) {
        m.tcSuccess++;
        m.tcResolved++;
      } else if (isTcTerm) {
        m.tcResolved++;
      }
      var wfInfo = parseWaterfallPages_(tcStatus, tcSignals);
      if (wfInfo.wfPages > 0) {
        m.waterfallScraped += wfInfo.wfPages;
      }
      if (!wfInfo.isWfFull) {
        var stLines = tcStatus ? tcStatus.split(/\r?\n/) : [];
        for (var si = 0; si < stLines.length; si++) {
          if (stLines[si].indexOf('SUCCESS') !== -1) m.tcPagesScraped++;
        }
      }

      // Col AH (33): SD, Col AI (34): LD
      var sd = (lastCol > 33 && r[33]) ? String(r[33]).trim() : '';
      var ld = (lastCol > 34 && r[34]) ? String(r[34]).trim() : '';
      var sdUp = sd.toUpperCase();
      var ldUp = ld.toUpperCase();
      var hasSdLd = (
        sd.length >= 10 &&
        ld.length >= 20 &&
        sdUp !== 'SUCCESS' && sdUp !== 'NO_DATA' && sdUp !== 'PARKED_LLM' &&
        ldUp !== 'NO_DATA' && ldUp !== 'PARKED_LLM' &&
        ld.indexOf('Domain URL :') !== 0
      );
      if (hasSdLd) m.sdLd++;

      // Col AJ (35): Industry Number, Col AK (36): Industry Name
      var ifNum = (lastCol > 35 && r[35]) ? String(r[35]).trim() : '';
      var ifName = (lastCol > 36 && r[36]) ? String(r[36]).trim() : '';
      var ifNumUp = ifNum.toUpperCase();
      var hasIndustry = Boolean(
        (ifNum || ifName) &&
        ifNumUp !== 'FAILED' && ifNumUp !== 'ESCALATED' &&
        ifNumUp !== 'MARKED_IRRELEVANT' && ifNumUp !== 'SNOOZED'
      );
      if (hasIndustry) m.industryPredicted++;

      // Col AM (38): Feed Number, Col AN (39): Feed Name
      var feedNum = (lastCol > 38 && r[38]) ? String(r[38]).trim() : '';
      var feedName = (lastCol > 39 && r[39]) ? String(r[39]).trim() : '';
      var feedNumUp = feedNum.toUpperCase();
      var hasFeed = Boolean((feedNum || feedName) && feedNumUp !== 'FAILED' && feedNumUp !== 'ESCALATED');
      if (hasFeed) m.feedPredicted++;

      // Col AP (41): Feed Verification (Yes -> eligible input for CDP Passed)
      var feedVer = (lastCol > 41 && r[41]) ? String(r[41]).trim().toLowerCase() : '';
      var isFeedCheckYes = Boolean(hasIndustry && hasFeed && feedVer.indexOf('yes') === 0);
      if (isFeedCheckYes) m.feedCheckYes++;

      // Cols AX..BE (49..56): 8 Company Data Points
      var hasName = (lastCol > 49) && isValidCdpVal_(r[49]);
      var hasFy = (lastCol > 50) && isValidCdpVal_(r[50]);
      var hasLogo = (lastCol > 51) && isValidCdpVal_(r[51]);
      var hasAddr = (lastCol > 52) && isValidCdpVal_(r[52]);
      var hasLi = (lastCol > 53) && isValidCdpVal_(r[53]);
      var hasSocial = (lastCol > 54) && isValidCdpVal_(r[54]);
      var hasEmail = (lastCol > 55) && isValidCdpVal_(r[55]);
      var hasPhone = (lastCol > 56) && isValidCdpVal_(r[56]);

      if (hasName) m.companyName++;
      if (hasFy) m.fy++;
      if (hasLogo) m.logo++;
      if (hasAddr) m.address++;
      if (hasLi) m.linkedin++;
      if (hasSocial) m.socialMedia++;
      if (hasEmail) m.email++;
      if (hasPhone) m.phone++;

      // Minimum CDP requirement: Company Name + at least 1 of (FY, Address, LinkedIn), among Feed Check == Yes domains
      var cdpCoreCount = (hasFy ? 1 : 0) + (hasAddr ? 1 : 0) + (hasLi ? 1 : 0);
      if (isFeedCheckYes && hasName && cdpCoreCount >= 1) m.cdpPassed++;

      // Col BF (57): Published Status
      var pubStatus = (lastCol > 57 && r[57]) ? String(r[57]).trim().toUpperCase() : '';
      var isPublished = (pubStatus === 'PUBLISHED' || pubStatus === 'ALREADY_PUBLISHED' || pubStatus === 'ALREADY PUBLISHED');
      if (isPublished) m.published++;

      // Cols BG..BJ (58..61): Manual Curation routing (ignore 'Skipped (Non-P0)')
      var curType = (lastCol > 58 && r[58]) ? String(r[58]).trim() : '';
      var manWork = (lastCol > 59 && r[59]) ? String(r[59]).trim() : '';
      var curSheet = (lastCol > 60 && r[60]) ? String(r[60]).trim() : '';
      var cdpSheet = (lastCol > 61 && r[61]) ? String(r[61]).trim() : '';
      var manWorkClean = (manWork.toLowerCase().indexOf('skipped') === 0) ? '' : manWork;
      var isManual = Boolean(manWorkClean || curSheet || cdpSheet);
      if (isManual) m.manualDomains++;

      // Completed definition: Published, Rejected, Manual Routed, Terminal Scrape Exit, or Movements Done
      var cfIf = (lastCol > 44 && r[44]) ? String(r[44]).trim().toUpperCase() : '';
      var ifPf = (lastCol > 46 && r[46]) ? String(r[46]).trim().toUpperCase() : '';
      var isCompleted = (
        isPublished ||
        pubStatus === 'REJECTED' ||
        isManual ||
        isTcTerm ||
        (doneMovements[cfIf] && (doneMovements[ifPf] || cfIf !== 'DONE'))
      );
      if (isCompleted) m.completed++;
    }
  } catch (e) {
    Logger.log('auditFwdSheetDynamically error (' + sheetId + '): ' + e.message);
  }
  return m;
}

/**
 * Ground-truth auditor for 41-column OR Engine sheet (`Console`, Cols A..AO).
 */
function auditOrSheetDynamically(sheetId, tabName) {
  var m = emptyAuditMetrics_();
  if (!sheetId) return m;
  try {
    var ss = SpreadsheetApp.openById(sheetId);
    var ws = ss.getSheetByName(tabName || 'Console') || ss.getSheets()[0];
    if (!ws) return m;
    var lastRow = ws.getLastRow();
    var lastCol = Math.min(41, ws.getLastColumn());
    if (lastRow <= 2 || lastCol < 2) return m;

    var numRows = lastRow - 2;
    var data = ws.getRange(3, 1, numRows, lastCol).getValues();

    var terminalTc = { 'FAILED': true, 'PARKED': true, 'NOT WORKING': true, 'REDIRECTION': true };
    var doneMovements = {
      'DONE': true, 'TRUE': true, 'YES': true, 'MOVED': true, 'MOVED_OUT': true,
      'SNOOZED': true, 'MARKED_IRRELEVANT': true, 'MARKED_FOR_LATER': true,
      'ESCALATED': true, 'SKIPPED_UNASSIGNABLE': true
    };

    for (var i = 0; i < data.length; i++) {
      var r = data[i];
      // Col B (1): Domain
      var dom = r[1] ? String(r[1]).trim() : '';
      if (!dom) continue;
      m.total++;

      // Col I (8): Scraping Status ('Done' / 'SUCCESS' / 'WORKING' vs 'Failed' / terminal)
      var tcStatus = (lastCol > 8 && r[8]) ? String(r[8]).trim().toUpperCase() : '';
      var isTcSucc = (tcStatus.indexOf('SUCCESS') !== -1 || tcStatus === 'DONE' || tcStatus === 'WORKING');
      var isTcTerm = Boolean(terminalTc[tcStatus]);
      if (isTcSucc) {
        m.tcSuccess++;
        m.tcPagesScraped++;
        m.tcResolved++;
      } else if (isTcTerm) {
        m.tcResolved++;
      }

      // Col M (12): SD, Col N (13): LD
      var sd = (lastCol > 12 && r[12]) ? String(r[12]).trim() : '';
      var ld = (lastCol > 13 && r[13]) ? String(r[13]).trim() : '';
      var sdUp = sd.toUpperCase();
      var ldUp = ld.toUpperCase();
      if (
        sd.length >= 10 &&
        ld.length >= 20 &&
        sdUp !== 'SUCCESS' && sdUp !== 'NO_DATA' && sdUp !== 'PARKED_LLM' &&
        ldUp !== 'NO_DATA' && ldUp !== 'PARKED_LLM'
      ) {
        m.sdLd++;
      }

      // Col O (14): Industry Number, Col P (15): Industry Name
      var ifNum = (lastCol > 14 && r[14]) ? String(r[14]).trim() : '';
      var ifName = (lastCol > 15 && r[15]) ? String(r[15]).trim() : '';
      var ifNumUp = ifNum.toUpperCase();
      var hasIndustry = Boolean(
        (ifNum || ifName) &&
        ifNumUp !== 'FAILED' && ifNumUp !== 'ESCALATED' &&
        ifNumUp !== 'MARKED_IRRELEVANT' && ifNumUp !== 'SNOOZED'
      );
      if (hasIndustry) m.industryPredicted++;

      // Col R (17): Feed Number, Col S (18): Feed Name
      var feedNum = (lastCol > 17 && r[17]) ? String(r[17]).trim() : '';
      var feedName = (lastCol > 18 && r[18]) ? String(r[18]).trim() : '';
      var feedNumUp = feedNum.toUpperCase();
      var hasFeed = Boolean((feedNum || feedName) && feedNumUp !== 'FAILED' && feedNumUp !== 'ESCALATED');
      if (hasFeed) m.feedPredicted++;

      // Col U (20): Feed Verification
      var feedVer = (lastCol > 20 && r[20]) ? String(r[20]).trim().toLowerCase() : '';
      var isFeedCheckYes = Boolean(hasIndustry && hasFeed && feedVer.indexOf('yes') === 0);
      if (isFeedCheckYes) m.feedCheckYes++;

      // Cols AB..AI (27..34): 8 Company Data Points
      var hasName = (lastCol > 27) && isValidCdpVal_(r[27]);
      var hasFy = (lastCol > 28) && isValidCdpVal_(r[28]);
      var hasLogo = (lastCol > 29) && isValidCdpVal_(r[29]);
      var hasAddr = (lastCol > 30) && isValidCdpVal_(r[30]);
      var hasLi = (lastCol > 31) && isValidCdpVal_(r[31]);
      var hasSocial = (lastCol > 32) && isValidCdpVal_(r[32]);
      var hasEmail = (lastCol > 33) && isValidCdpVal_(r[33]);
      var hasPhone = (lastCol > 34) && isValidCdpVal_(r[34]);

      if (hasName) m.companyName++;
      if (hasFy) m.fy++;
      if (hasLogo) m.logo++;
      if (hasAddr) m.address++;
      if (hasLi) m.linkedin++;
      if (hasSocial) m.socialMedia++;
      if (hasEmail) m.email++;
      if (hasPhone) m.phone++;

      var cdpCoreCount = (hasFy ? 1 : 0) + (hasAddr ? 1 : 0) + (hasLi ? 1 : 0);
      if (isFeedCheckYes && hasName && cdpCoreCount >= 1) m.cdpPassed++;

      // Col AJ (35): Published Status
      var pubStatus = (lastCol > 35 && r[35]) ? String(r[35]).trim().toUpperCase() : '';
      var isPublished = (pubStatus === 'PUBLISHED' || pubStatus === 'ALREADY_PUBLISHED' || pubStatus === 'ALREADY PUBLISHED');
      if (isPublished) m.published++;

      // Cols AK..AN (36..39): Failure / Manual Curation
      var curType = (lastCol > 36 && r[36]) ? String(r[36]).trim() : '';
      var manWork = (lastCol > 37 && r[37]) ? String(r[37]).trim() : '';
      var curSheet = (lastCol > 38 && r[38]) ? String(r[38]).trim() : '';
      var cdpSheet = (lastCol > 39 && r[39]) ? String(r[39]).trim() : '';
      var manWorkClean = (manWork.toLowerCase().indexOf('skipped') === 0) ? '' : manWork;
      var isManual = Boolean(manWorkClean || curSheet || cdpSheet);
      if (isManual) m.manualDomains++;

      // Completed definition
      var cfIf = (lastCol > 23 && r[23]) ? String(r[23]).trim().toUpperCase() : '';
      var ifPf = (lastCol > 24 && r[24]) ? String(r[24]).trim().toUpperCase() : '';
      var isCompleted = (
        isPublished ||
        pubStatus === 'REJECTED' ||
        isManual ||
        isTcTerm ||
        (doneMovements[cfIf] && (doneMovements[ifPf] || cfIf !== 'DONE'))
      );
      if (isCompleted) m.completed++;
    }
  } catch (e) {
    Logger.log('auditOrSheetDynamically error (' + sheetId + '): ' + e.message);
  }
  return m;
}

/**
 * Fetches live Active Managers & Active IEs from Roster (`1zdO4I...`, gid=462483284).
 * Col A (idx 0): Name + Role (e.g. "Divya P K (Manager Data Ops)", "Sandhiya (IE)")
 * Col C (idx 2): Availability (Today) == "In"
 */
function fetchActiveRosterCounts() {
  var res = { activeManagers: 0, totalManagers: 0, activeIes: 0, totalIes: 0 };
  try {
    var ss = SpreadsheetApp.openById(STATUS_CONFIG.ROSTER_SHEET_ID);
    var ws = null;
    var sheets = ss.getSheets();
    for (var i = 0; i < sheets.length; i++) {
      if (sheets[i].getSheetId() === STATUS_CONFIG.ROSTER_SHEET_GID) {
        ws = sheets[i];
        break;
      }
    }
    if (!ws) ws = ss.getSheetByName('IE - Assignment Schedule') || sheets[0];
    if (!ws) return res;

    var vals = ws.getDataRange().getValues();
    for (var r = 1; r < vals.length; r++) {
      var nameRole = vals[r][0] ? String(vals[r][0]).trim() : '';
      var email = vals[r][1] ? String(vals[r][1]).trim() : '';
      var avail = vals[r][2] ? String(vals[r][2]).trim().toLowerCase() : '';
      if (!nameRole && !email) continue;

      var isIn = (avail === 'in' || avail === 'available' || avail === 'active' || avail === 'yes');
      var low = nameRole.toLowerCase();
      if (low.indexOf('(ie)') !== -1) {
        res.totalIes++;
        if (isIn) res.activeIes++;
      } else if (
        low.indexOf('manager') !== -1 ||
        low.indexOf('avp') !== -1 ||
        low.indexOf('(pm)') !== -1
      ) {
        res.totalManagers++;
        if (isIn) res.activeManagers++;
      }
    }
  } catch (e) {
    Logger.log('fetchActiveRosterCounts error: ' + e.message);
  }
  return res;
}

/**
 * Main execution entrypoint: Refreshes BOTH "FWD Engine" and "OR Engine" dashboards.
 * Keeps exact function name so the existing 15-minute Apps Script trigger stays intact.
 */
/**
 * Queries Serper account credit balance (`GET https://google.serper.dev/account`).
 * Returns { ok: boolean, balance: number|null }. Never throws on missing key or network errors.
 */
function fetchSerperCredits_(apiKey) {
  var key = String(apiKey || '').trim();
  if (!key) {
    return { ok: false, balance: null };
  }
  try {
    var resp = UrlFetchApp.fetch('https://google.serper.dev/account', {
      method: 'get',
      headers: { 'X-API-KEY': key },
      muteHttpExceptions: true
    });
    if (resp.getResponseCode() === 200) {
      var data = JSON.parse(resp.getContentText() || '{}');
      if (data && data.balance !== undefined && data.balance !== null && !isNaN(Number(data.balance))) {
        return { ok: true, balance: Number(data.balance) };
      }
    }
  } catch (e) {
    Logger.log('Serper account balance fetch warning: ' + e.message);
  }
  return { ok: false, balance: null };
}

/**
 * Formats the Serper Credits KPI card value and color styling.
 * Falls back to preserving any existing manual numeric entry in M5 when Script Property is unset.
 */
function formatSerperCreditsCard_(liveRes, existingVal, propName) {
  var balance = null;
  var displayVal = '';
  if (liveRes && liveRes.ok && liveRes.balance !== null) {
    balance = Number(liveRes.balance);
    displayVal = balance.toLocaleString();
  } else if (existingVal !== '' && existingVal !== null && existingVal !== undefined) {
    var rawStr = String(existingVal).trim();
    var cleanedNum = Number(rawStr.replace(/,/g, ''));
    if (rawStr && !isNaN(cleanedNum)) {
      balance = cleanedNum;
      displayVal = cleanedNum.toLocaleString();
    } else if (rawStr && rawStr.indexOf('Set ') !== 0) {
      displayVal = rawStr;
    }
  }
  if (!displayVal) {
    return {
      val: 'Set ' + (propName || 'SERPER_API_KEY'),
      bg: '#FFFBEB',
      fg: '#B45309'
    };
  }
  if (balance !== null && balance <= 0) {
    return { val: displayVal, bg: '#FEF2F2', fg: '#B91C1C' };
  }
  if (balance !== null && balance < 2000) {
    return { val: displayVal, bg: '#FFFBEB', fg: '#B45309' };
  }
  return { val: displayVal, bg: '#EFF6FF', fg: '#0F172A' };
}

function updateFleetDashboards() {
  var ss = getDashboardSpreadsheet();
  var now = new Date();
  var timestampStr = Utilities.formatDate(now, 'Asia/Kolkata', 'dd MMM yyyy, hh:mm:ss a') + ' IST';
  var token = STATUS_CONFIG.AUTH_TOKEN;

  // 0. Enforce strict 3-sheet workbook (FWD Engine, OR Engine, Production Budget Allocation)
  enforceExactThreeSheets(ss);

  // Fetch Roster active Manager/IE counts once for both tabs
  var rosterCounts = fetchActiveRosterCounts();

  // 1. Refresh Processing team - FWD Engine ("FWD Engine" tab)
  renderFleetTab_(ss, {
    tabName: STATUS_CONFIG.FWD_SHEET_NAME,
    fleetTitle: '🚀 PROCESSING TEAM — FWD ENGINE',
    table1Title: '📊 TABLE 1: Processing team - FWD Engine (Pipeline Execution & Phase Progress)',
    table2Title: '🖥️  TABLE 2: Processing team - FWD Engine — Device Health Report',
    totalRowLabel: 'TOTAL FWD ENGINE',
    totalHostLabel: 'Both Desktops',
    fleetSummaryLabel: 'TOTAL FWD FLEET',
    keySubtitle: '68 NIM Keys (17/sheet · zero overlap)  |  16 Tracxn Tokens (4/sheet · zero overlap)  |  1 Shared Gemini Key',
    targets: STATUS_CONFIG.TARGET_SHEETS,
    devices: STATUS_CONFIG.DEVICES,
    keys: STATUS_CONFIG.FWD_KEYS,
    serperApiKey: STATUS_CONFIG.SERPER_API_KEY,
    serperPropertyName: 'SERPER_API_KEY',
    auditorFn: auditFwdSheetDynamically
  }, timestampStr, token, rosterCounts);

  // 2. Refresh Processing team - OR Engine ("OR Engine" tab)
  renderFleetTab_(ss, {
    tabName: STATUS_CONFIG.OR_SHEET_NAME,
    fleetTitle: '🚀 PROCESSING TEAM — OR ENGINE',
    table1Title: '📊 TABLE 1: Processing team - OR Engine (Pipeline Execution & Phase Progress)',
    table2Title: '🖥️  TABLE 2: Processing team - OR Engine — Device Health Report',
    totalRowLabel: 'TOTAL OR ENGINE',
    totalHostLabel: 'Desktop-9493',
    fleetSummaryLabel: 'TOTAL OR FLEET',
    keySubtitle: '20 NIM Keys (7 SD/LD · 7 IF · 6 Feed)  |  3 Tracxn Tokens  |  1 Gemini Key',
    targets: STATUS_CONFIG.OR_TARGET_SHEETS,
    devices: STATUS_CONFIG.OR_DEVICES,
    keys: STATUS_CONFIG.OR_KEYS,
    serperApiKey: STATUS_CONFIG.OR_SERPER_API_KEY,
    serperPropertyName: 'OR_SERPER_API_KEY',
    auditorFn: auditOrSheetDynamically
  }, timestampStr, token, rosterCounts);

  // 3. Post-render guarantee of exact 3 tabs
  enforceExactThreeSheets(ss);

  try {
    ss.toast('✅ FWD Engine & OR Engine dashboards updated successfully!', 'Processing Team Fleet', 4);
  } catch (e) {}
}

/**
 * Backward-compatible alias for legacy triggers/callers.
 */
function updateStatusSheet() {
  updateFleetDashboards();
}

/**
 * ============================================================================
 * UNIFIED 24-COLUMN (A..X) DASHBOARD RENDERER FOR FWD ENGINE & OR ENGINE
 * ============================================================================
 */
function renderFleetTab_(ss, cfg, timestampStr, token, rosterCounts) {
  var sheet = ss.getSheetByName(cfg.tabName);
  if (!sheet) {
    sheet = ss.insertSheet(cfg.tabName);
  }

  var TOTAL_COLS = 24;
  var expectedRows = 14 + cfg.targets.length + cfg.devices.length;

  // Initialize device telemetry map
  var deviceMetrics = {};
  cfg.devices.forEach(function(dev) {
    deviceMetrics[dev.name] = {
      isOnline: false,
      activeSheets: 0,
      maxSlots: dev.maxSlots,
      cpuUsage: 0.0,
      ramUsage: 0.0,
      health: 'Offline',
      runningSheets: [],
      networkRoute: dev.networkRoute,
      activeTcKeys: 0,
      totalTcKeys: cfg.keys.perHostTracxnTokens || cfg.keys.totalTracxnTokens,
      activeNimKeys: 0,
      totalNimKeys: cfg.keys.perHostNimKeys || cfg.keys.totalNimKeys,
      activeGeminiKeys: 0,
      totalGeminiKeys: cfg.keys.totalGeminiKeys,
      activeWorkers: 0,
      tcPagesScraped: 0,
      waterfallScraped: 0
    };
  });

  // Parallel status fetch across all endpoints in this fleet
  var reqs = [];
  var reqMeta = [];
  cfg.targets.forEach(function(target) {
    for (var i = 0; i < target.endpoints.length; i++) {
      var ep = target.endpoints[i];
      reqs.push({
        url: ep.url + '/discovery/status',
        headers: buildAuthHeaders_(token),
        muteHttpExceptions: true
      });
      reqMeta.push({ target: target, ep: ep });
    }
  });

  var responses = [];
  try {
    responses = UrlFetchApp.fetchAll(reqs);
  } catch (e) {
    Logger.log('fetchAll error (' + cfg.tabName + '): ' + e.message);
  }
  var respByKey = {};
  for (var idx = 0; idx < reqMeta.length; idx++) {
    respByKey[reqMeta[idx].target.sheetId + '|' + reqMeta[idx].ep.url] = responses[idx] || null;
  }

  // Fleet aggregates
  var totals = emptyAuditMetrics_();
  var activePipelines = 0;
  var totalWorkersActive = 0;
  var maxActiveTcKeys = 0;
  var maxActiveNimKeys = 0;
  var maxActiveGeminiKeys = 0;
  var sheetRows = [];

  cfg.targets.forEach(function(target) {
    var bestData = null;
    var assignedHost = 'Idle / Offline';

    for (var i = 0; i < target.endpoints.length; i++) {
      var ep = target.endpoints[i];
      var resp = respByKey[target.sheetId + '|' + ep.url] || null;
      try {
        if (resp && resp.getResponseCode() === 200) {
          var data = JSON.parse(resp.getContentText());
          var dm = deviceMetrics[ep.host];
          if (dm) {
            dm.isOnline = true;
            if (data.cpu_percent !== undefined) dm.cpuUsage = data.cpu_percent;
            if (data.memory_percent !== undefined) dm.ramUsage = data.memory_percent;
            if (data.device_active_sheets !== undefined) dm.activeSheets = data.device_active_sheets;
            if (data.device_health) dm.health = data.device_health;
            if (data.active_tc_keys !== undefined && (data.active || data.status === 'running')) {
              dm.activeTcKeys = Math.min(dm.totalTcKeys, dm.activeTcKeys + data.active_tc_keys);
            }
            if (data.active_nim_keys !== undefined && (data.active || data.status === 'running')) {
              dm.activeNimKeys = Math.min(dm.totalNimKeys, dm.activeNimKeys + data.active_nim_keys);
            }
            if (data.active_gemini_keys !== undefined) dm.activeGeminiKeys = Math.max(dm.activeGeminiKeys, data.active_gemini_keys);
            if (data.total_gemini_keys !== undefined && data.total_gemini_keys > 0) dm.totalGeminiKeys = data.total_gemini_keys;
          }

          if (data.active || data.status === 'running') {
            bestData = data;
            assignedHost = ep.host;
            break;
          } else if (!bestData) {
            bestData = data;
            assignedHost = ep.host + ((data.progress_current || 0) > 0 ? ' (Idle)' : ' (Ready)');
          }
        }
      } catch (e) {}
    }

    // Ground-truth sheet audit for all 20 columns (TC, SD/LD, Feed, Manual, CDP Passed, 8 CDPs, Published)
    var audit = cfg.auditorFn(target.sheetId, target.tabName);

    var rawStatus = (bestData && bestData.status) || 'offline';
    var isActive = Boolean(bestData && (bestData.active === true || bestData.status === 'running'));
    var tot = audit.total;
    var completed = audit.completed;
    var pct = tot > 0 ? Math.min(1.0, completed / tot) : 0;

    var statusDisplay = (!bestData) ? '🔴 OFFLINE' : (
      isActive ? '🟢 RUNNING' : (
        (rawStatus === 'succeeded' || (bestData && bestData.phase === 'Completed') || (tot > 0 && completed >= tot)) ? '✅ COMPLETED' : (
          rawStatus === 'stopped' ? '⏹️ STOPPED' : '⏸️ IDLE'
        )
      )
    );

    if (isActive) {
      activePipelines++;
      var sheetWorkers = (bestData && bestData.active_workers) ? bestData.active_workers : 22;
      totalWorkersActive += sheetWorkers;
      if (deviceMetrics[assignedHost]) {
        deviceMetrics[assignedHost].runningSheets.push(target.shortName);
        deviceMetrics[assignedHost].activeWorkers += sheetWorkers;
      }
    }

    if (bestData && bestData.active_tc_keys && isActive) {
      maxActiveTcKeys = Math.min(cfg.keys.totalTracxnTokens, maxActiveTcKeys + bestData.active_tc_keys);
    }
    if (bestData && bestData.active_nim_keys && isActive) {
      maxActiveNimKeys = Math.min(cfg.keys.totalNimKeys, maxActiveNimKeys + bestData.active_nim_keys);
    }
    if (bestData && bestData.active_gemini_keys) {
      maxActiveGeminiKeys = Math.max(maxActiveGeminiKeys, Math.min(bestData.active_gemini_keys, cfg.keys.totalGeminiKeys));
    } else if (isActive) {
      maxActiveGeminiKeys = Math.max(maxActiveGeminiKeys, cfg.keys.totalGeminiKeys);
    }

    // Accumulate per-device TC Pages & Waterfall counts (for Table 2 Cols H:I)
    if (deviceMetrics[assignedHost]) {
      deviceMetrics[assignedHost].tcPagesScraped += (audit.tcPagesScraped || 0);
      deviceMetrics[assignedHost].waterfallScraped += (audit.waterfallScraped || 0);
    }

    // Accumulate fleet totals
    totals.total += audit.total;
    totals.completed += audit.completed;
    totals.tcResolved += audit.tcResolved;
    totals.tcSuccess += audit.tcSuccess;
    totals.tcPagesScraped += (audit.tcPagesScraped || 0);
    totals.waterfallScraped += (audit.waterfallScraped || 0);
    totals.sdLd += audit.sdLd;
    totals.industryPredicted += audit.industryPredicted;
    totals.feedPredicted += audit.feedPredicted;
    totals.feedCheckYes += audit.feedCheckYes;
    totals.manualDomains += audit.manualDomains;
    totals.cdpPassed += audit.cdpPassed;
    totals.companyName += audit.companyName;
    totals.fy += audit.fy;
    totals.logo += audit.logo;
    totals.address += audit.address;
    totals.linkedin += audit.linkedin;
    totals.socialMedia += audit.socialMedia;
    totals.email += audit.email;
    totals.phone += audit.phone;
    totals.published += audit.published;

    sheetRows.push({
      hyperlinkFormula: '=HYPERLINK("' + target.sheetUrl + '", "' + target.name + '")',
      name: target.name,
      host: assignedHost,
      status: statusDisplay,
      completed: completed,
      total: tot,
      pct: pct,
      scraping: Utilities.formatString('%s / %s', audit.tcSuccess.toLocaleString(), tot.toLocaleString()),
      tcPagesScraped: audit.tcPagesScraped || 0,
      waterfallScraped: audit.waterfallScraped || 0,
      sdLd: Utilities.formatString('%s / %s', audit.sdLd.toLocaleString(), audit.tcSuccess.toLocaleString()),
      industryPredicted: Utilities.formatString('%s / %s', audit.industryPredicted.toLocaleString(), audit.sdLd.toLocaleString()),
      feedPredicted: Utilities.formatString('%s / %s', audit.feedPredicted.toLocaleString(), audit.industryPredicted.toLocaleString()),
      manualDomains: audit.manualDomains,
      feedAccepted: audit.feedCheckYes,
      cdpPassed: Utilities.formatString('%s / %s', audit.cdpPassed.toLocaleString(), audit.feedCheckYes.toLocaleString()),
      companyName: audit.companyName,
      fy: audit.fy,
      logo: audit.logo,
      address: audit.address,
      linkedin: audit.linkedin,
      socialMedia: audit.socialMedia,
      email: audit.email,
      phone: audit.phone,
      published: audit.published
    });
  });

  var overallPct = totals.total > 0 ? Math.min(1.0, totals.completed / totals.total) : 0;

  // Preserve any existing manual Serper Credits entry in M5 before sheet.clear() in case Script Property is unset
  var existingSerperVal = '';
  try {
    if (sheet.getMaxRows() >= 5 && sheet.getMaxColumns() >= 13) {
      var prevM4 = String(sheet.getRange('M4').getValue() || '').trim().toUpperCase();
      if (prevM4 === 'SERPER CREDITS') {
        existingSerperVal = sheet.getRange('M5').getValue();
      }
    }
  } catch (e) {}
  var serperCard = formatSerperCreditsCard_(
    fetchSerperCredits_(cfg.serperApiKey),
    existingSerperVal,
    cfg.serperPropertyName
  );

  // Defer clear/resize until after remote status polling & sheet audits finish (prevents blank-tab flicker)
  if (sheet.getMaxColumns() < TOTAL_COLS) {
    sheet.insertColumnsAfter(sheet.getMaxColumns(), TOTAL_COLS - sheet.getMaxColumns());
  }
  if (sheet.getMaxRows() < expectedRows + 2) {
    sheet.insertRowsAfter(sheet.getMaxRows(), (expectedRows + 2) - sheet.getMaxRows());
  }
  sheet.clear();
  sheet.setHiddenGridlines(true);

  // --------------------------------------------------------------------------
  // HEADER BANNER (Rows 1–2, Columns A..X)
  // --------------------------------------------------------------------------
  sheet.getRange(1, 1, 1, TOTAL_COLS).merge().setValue(cfg.fleetTitle)
    .setBackground('#0F172A')
    .setFontColor('#FFFFFF')
    .setFontFamily('Arial')
    .setFontSize(14)
    .setFontWeight('bold')
    .setHorizontalAlignment('center')
    .setVerticalAlignment('middle');
  sheet.setRowHeight(1, 40);

  sheet.getRange(2, 1, 1, TOTAL_COLS).merge().setValue(
    'Last Synced: ' + timestampStr + ' (Auto Refreshed Every 15Min)  |  Fleet State: ' +
    activePipelines + '/' + cfg.targets.length + ' Pipelines Active  |  ' + cfg.keySubtitle
  )
    .setBackground('#1E293B')
    .setFontColor('#94A3B8')
    .setFontFamily('Arial')
    .setFontSize(10)
    .setHorizontalAlignment('center')
    .setVerticalAlignment('middle');
  sheet.setRowHeight(2, 24);
  sheet.setRowHeight(3, 10);

  // --------------------------------------------------------------------------
  // TOP 7 KPI CARDS (Rows 4–5: A:B, C:D, E:F, G:J, K:L, M:N, O:X)
  // --------------------------------------------------------------------------
  var kpiCards = [
    {
      rangeTitle: 'A4:B4', rangeVal: 'A5:B5',
      title: 'FLEET DOMAINS PROCESSED',
      val: Utilities.formatString('%s / %s (%s%%)', totals.completed.toLocaleString(), totals.total.toLocaleString(), (overallPct * 100).toFixed(1)),
      bg: '#F8FAFC'
    },
    {
      rangeTitle: 'C4:D4', rangeVal: 'C5:D5',
      title: 'ACTIVE PIPELINES',
      val: activePipelines + ' / ' + cfg.targets.length + ' Running',
      bg: activePipelines > 0 ? '#F0FDF4' : '#F8FAFC'
    },
    {
      rangeTitle: 'E4:F4', rangeVal: 'E5:F5',
      title: 'WORKERS RUNNING IN PHASES',
      val: totalWorkersActive + ' Active Workers',
      bg: '#F8FAFC'
    },
    {
      rangeTitle: 'G4:J4', rangeVal: 'G5:J5',
      title: 'ACTIVE TRACXN KEYS',
      val: maxActiveTcKeys + ' / ' + cfg.keys.totalTracxnTokens + ' Active',
      bg: '#EFF6FF'
    },
    {
      rangeTitle: 'K4:L4', rangeVal: 'K5:L5',
      title: 'ACTIVE NIM KEYS',
      val: maxActiveNimKeys + ' / ' + cfg.keys.totalNimKeys + ' Active',
      bg: '#EFF6FF'
    },
    {
      rangeTitle: 'M4:N4', rangeVal: 'M5:N5',
      title: 'SERPER CREDITS',
      val: serperCard.val,
      bg: serperCard.bg,
      fg: serperCard.fg
    },
    {
      rangeTitle: 'O4:X4', rangeVal: 'O5:X5',
      title: 'ACTIVE GEMINI KEYS',
      val: maxActiveGeminiKeys + ' / ' + cfg.keys.totalGeminiKeys + ' Active',
      bg: '#EFF6FF'
    }
  ];

  kpiCards.forEach(function(card) {
    sheet.getRange(card.rangeTitle).merge().setValue(card.title)
      .setBackground('#E2E8F0')
      .setFontColor('#475569')
      .setFontFamily('Arial')
      .setFontSize(9)
      .setFontWeight('bold')
      .setHorizontalAlignment('center')
      .setVerticalAlignment('middle')
      .setBorder(true, true, true, true, true, true, '#CBD5E1', SpreadsheetApp.BorderStyle.SOLID);

    sheet.getRange(card.rangeVal).merge().setValue(card.val)
      .setBackground(card.bg)
      .setFontColor(card.fg || '#0F172A')
      .setFontFamily('Arial')
      .setFontSize(11)
      .setFontWeight('bold')
      .setHorizontalAlignment('center')
      .setVerticalAlignment('middle')
      .setBorder(true, true, true, true, true, true, '#CBD5E1', SpreadsheetApp.BorderStyle.SOLID);
  });

  sheet.setRowHeight(4, 20);
  sheet.setRowHeight(5, 32);
  sheet.setRowHeight(6, 14);

  // --------------------------------------------------------------------------
  // TABLE 1: ENGINE STATUS (20 Columns A..T)
  // --------------------------------------------------------------------------
  sheet.getRange(7, 1, 1, TOTAL_COLS).merge().setValue(cfg.table1Title)
    .setBackground('#1E293B')
    .setFontColor('#F8FAFC')
    .setFontFamily('Arial')
    .setFontSize(11)
    .setFontWeight('bold')
    .setHorizontalAlignment('center')
    .setVerticalAlignment('middle');
  sheet.setRowHeight(7, 28);

  var engineHeaders = [
    'Sheet Pipeline',
    'Assigned Desktop',
    'Status',
    'Completed',
    'Total Rows',
    'Progress %',
    'Scraping',
    'TC Pages Scraped',
    'Waterfall Scraper',
    'SD/LD',
    'Industry Predicted',
    'Feed Predicted',
    'Manual Domains',
    'Feed Accepted',
    'CDP Passed',
    'Company Name',
    'FY',
    'Logo',
    'Address',
    'Linkedin',
    'Social Media',
    'Email',
    'Phone',
    'Published'
  ];

  sheet.getRange(8, 1, 1, TOTAL_COLS).setValues([engineHeaders])
    .setBackground('#334155')
    .setFontColor('#FFFFFF')
    .setFontFamily('Arial')
    .setFontWeight('bold')
    .setFontSize(10)
    .setHorizontalAlignment('center')
    .setVerticalAlignment('middle');
  sheet.setRowHeight(8, 28);

  var engineRowValues = sheetRows.map(function(r) {
    return [
      r.hyperlinkFormula,
      r.host,
      r.status,
      r.completed,
      r.total,
      r.pct,
      r.scraping,
      r.tcPagesScraped,
      r.waterfallScraped,
      r.sdLd,
      r.industryPredicted,
      r.feedPredicted,
      r.manualDomains,
      r.feedAccepted,
      r.cdpPassed,
      r.companyName,
      r.fy,
      r.logo,
      r.address,
      r.linkedin,
      r.socialMedia,
      r.email,
      r.phone,
      r.published
    ];
  });

  var dataStartRow = 9;
  sheet.getRange(dataStartRow, 1, engineRowValues.length, TOTAL_COLS).setValues(engineRowValues)
    .setFontFamily('Arial')
    .setFontSize(10)
    .setHorizontalAlignment('center')
    .setVerticalAlignment('middle');

  sheet.getRange(dataStartRow, 4, engineRowValues.length, 2).setNumberFormat('#,##0');
  sheet.getRange(dataStartRow, 6, engineRowValues.length, 1).setNumberFormat('0.0%');
  sheet.getRange(dataStartRow, 8, engineRowValues.length, 2).setNumberFormat('#,##0');
  sheet.getRange(dataStartRow, 13, engineRowValues.length, 12).setNumberFormat('#,##0');

  for (var r = 0; r < engineRowValues.length; r++) {
    var rIdx = dataStartRow + r;
    var rowBg = (r % 2 === 0) ? '#FFFFFF' : '#F8FAFC';
    sheet.getRange(rIdx, 1, 1, TOTAL_COLS).setBackground(rowBg);
    sheet.setRowHeight(rIdx, 34);

    var statusCell = sheet.getRange(rIdx, 3);
    var stVal = engineRowValues[r][2];
    if (stVal.indexOf('RUNNING') !== -1) {
      statusCell.setBackground('#DCFCE7').setFontColor('#166534').setFontWeight('bold');
    } else if (stVal.indexOf('COMPLETED') !== -1) {
      statusCell.setBackground('#DBEAFE').setFontColor('#1E40AF').setFontWeight('bold');
    } else if (stVal.indexOf('STOPPED') !== -1) {
      statusCell.setBackground('#FEF3C7').setFontColor('#92400E').setFontWeight('bold');
    } else if (stVal.indexOf('OFFLINE') !== -1) {
      statusCell.setBackground('#FEE2E2').setFontColor('#991B1B').setFontWeight('bold');
    } else {
      statusCell.setBackground('#F1F5F9').setFontColor('#475569').setFontWeight('bold');
    }
  }

  // Table 1 Total Row
  var engineTotalIdx = dataStartRow + engineRowValues.length;
  var fleetTotalRow = [
    cfg.totalRowLabel,
    cfg.totalHostLabel,
    activePipelines + '/' + cfg.targets.length + ' RUNNING',
    totals.completed,
    totals.total,
    overallPct,
    Utilities.formatString('%s / %s', totals.tcSuccess.toLocaleString(), totals.total.toLocaleString()),
    totals.tcPagesScraped,
    totals.waterfallScraped,
    Utilities.formatString('%s / %s', totals.sdLd.toLocaleString(), totals.tcSuccess.toLocaleString()),
    Utilities.formatString('%s / %s', totals.industryPredicted.toLocaleString(), totals.sdLd.toLocaleString()),
    Utilities.formatString('%s / %s', totals.feedPredicted.toLocaleString(), totals.industryPredicted.toLocaleString()),
    totals.manualDomains,
    totals.feedCheckYes,
    Utilities.formatString('%s / %s', totals.cdpPassed.toLocaleString(), totals.feedCheckYes.toLocaleString()),
    totals.companyName,
    totals.fy,
    totals.logo,
    totals.address,
    totals.linkedin,
    totals.socialMedia,
    totals.email,
    totals.phone,
    totals.published
  ];

  sheet.getRange(engineTotalIdx, 1, 1, TOTAL_COLS).setValues([fleetTotalRow])
    .setBackground('#0F172A')
    .setFontColor('#FFFFFF')
    .setFontFamily('Arial')
    .setFontWeight('bold')
    .setFontSize(10)
    .setHorizontalAlignment('center')
    .setVerticalAlignment('middle');

  sheet.getRange(engineTotalIdx, 4, 1, 2).setNumberFormat('#,##0');
  sheet.getRange(engineTotalIdx, 6).setNumberFormat('0.0%');
  sheet.getRange(engineTotalIdx, 8, 1, 2).setNumberFormat('#,##0');
  sheet.getRange(engineTotalIdx, 13, 1, 12).setNumberFormat('#,##0');
  sheet.setRowHeight(engineTotalIdx, 30);

  sheet.getRange(8, 1, engineRowValues.length + 2, TOTAL_COLS)
    .setBorder(true, true, true, true, true, true, '#CBD5E1', SpreadsheetApp.BorderStyle.SOLID);

  // --------------------------------------------------------------------------
  // TABLE 2: DEVICE HEALTH REPORT + ACTIVE IE (Cols A..K + Col T)
  // --------------------------------------------------------------------------
  var t2BannerRow = engineTotalIdx + 2;
  sheet.setRowHeight(t2BannerRow - 1, 14);

  sheet.getRange(t2BannerRow, 1, 1, TOTAL_COLS).merge().setValue(cfg.table2Title)
    .setBackground('#1E293B')
    .setFontColor('#F8FAFC')
    .setFontFamily('Arial')
    .setFontSize(11)
    .setFontWeight('bold')
    .setHorizontalAlignment('center')
    .setVerticalAlignment('middle');
  sheet.setRowHeight(t2BannerRow, 28);

  var t2HeaderRow = t2BannerRow + 1;
  var t2LeftHeaders = [
    'Device Name',
    'Host Status',
    '# Sheets Running',
    'Assigned Sheets',
    'Workers in Phase',
    'CPU Usage',
    'RAM Usage',
    'TC',
    'BU',
    'Device Health State',
    'Active TC Tokens',
    'Active NIM Keys',
    'Active Gemini Keys'
  ];

  sheet.getRange(t2HeaderRow, 1, 1, 13).setValues([t2LeftHeaders])
    .setBackground('#334155')
    .setFontColor('#FFFFFF')
    .setFontFamily('Arial')
    .setFontWeight('bold')
    .setFontSize(10)
    .setHorizontalAlignment('center')
    .setVerticalAlignment('middle');
  sheet.getRange(t2HeaderRow, 14, 1, 10).merge().setValue('Network Route')
    .setBackground('#334155')
    .setFontColor('#FFFFFF')
    .setFontFamily('Arial')
    .setFontWeight('bold')
    .setFontSize(10)
    .setHorizontalAlignment('center')
    .setVerticalAlignment('middle');
  sheet.getRange(t2HeaderRow, 24).setValue('Active IE')
    .setBackground('#334155')
    .setFontColor('#FFFFFF')
    .setFontFamily('Arial')
    .setFontWeight('bold')
    .setFontSize(10)
    .setHorizontalAlignment('center')
    .setVerticalAlignment('middle');
  sheet.setRowHeight(t2HeaderRow, 28);

  var mgrLabel = rosterCounts.activeManagers + '/' + rosterCounts.totalManagers + ' Managers';
  var ieLabel = rosterCounts.activeIes + '/' + rosterCounts.totalIes + ' IEs';

  var onlineDevCount = 0;
  var sumCpu = 0;
  var sumRam = 0;

  for (var dIdx = 0; dIdx < cfg.devices.length; dIdx++) {
    var dev = cfg.devices[dIdx];
    var d = deviceMetrics[dev.name];
    if (d.isOnline) onlineDevCount++;
    sumCpu += d.cpuUsage;
    sumRam += d.ramUsage;

    var rowNum = t2HeaderRow + 1 + dIdx;
    var statusText = d.isOnline ? '🟢 Online' : '🔴 Offline';
    var sheetsRunningStr = d.activeSheets + ' / ' + d.maxSlots + ' Running';
    var cpuVal = d.isOnline ? (d.cpuUsage / 100) : 0;
    var ramVal = d.isOnline ? (d.ramUsage / 100) : 0;
    var runningSheetsStr = d.runningSheets.length > 0 ? d.runningSheets.join(' + ') : 'Idle';
    var workersCount = d.activeWorkers > 0 ? d.activeWorkers : 0;
    var avgSheetWorkers = d.activeSheets > 0 ? Math.round(workersCount / d.activeSheets) : 0;
    var workersStr = d.isOnline ? (workersCount + ' Workers (' + (d.activeSheets > 0 ? '~' + avgSheetWorkers + '/sheet' : 'Idle') + ')') : '0 Workers';
    var healthStr = d.isOnline ? (d.cpuUsage > 80 || d.ramUsage > 80 ? '⚠️ High Load' : '🟢 Healthy') : 'Offline';
    var tcTokensStr = (d.isOnline ? d.activeTcKeys : 0) + ' / ' + d.totalTcKeys + ' Active';
    var nimKeysStr = (d.isOnline ? d.activeNimKeys : 0) + ' / ' + d.totalNimKeys + ' Active';
    var gemKeysStr = (d.isOnline ? d.activeGeminiKeys : 0) + ' / ' + d.totalGeminiKeys + ' Active';

    var rowValsLeft = [
      dev.name,
      statusText,
      sheetsRunningStr,
      runningSheetsStr,
      workersStr,
      cpuVal,
      ramVal,
      d.tcPagesScraped || 0,
      d.waterfallScraped || 0,
      healthStr,
      tcTokensStr,
      nimKeysStr,
      gemKeysStr
    ];

    sheet.getRange(rowNum, 1, 1, 13).setValues([rowValsLeft])
      .setBackground('#FFFFFF')
      .setFontFamily('Arial')
      .setFontSize(10)
      .setHorizontalAlignment('center')
      .setVerticalAlignment('middle');
    sheet.getRange(rowNum, 14, 1, 10).merge().setValue(d.networkRoute)
      .setBackground('#FFFFFF')
      .setFontColor('#475569')
      .setFontFamily('Arial')
      .setFontSize(10)
      .setHorizontalAlignment('center')
      .setVerticalAlignment('middle');

    var activeIeCellVal = (dIdx === 0) ? mgrLabel : (dIdx === 1 ? ieLabel : '');
    sheet.getRange(rowNum, 24).setValue(activeIeCellVal)
      .setBackground('#F8FAFC')
      .setFontColor('#0F172A')
      .setFontFamily('Arial')
      .setFontWeight('bold')
      .setFontSize(10)
      .setHorizontalAlignment('center')
      .setVerticalAlignment('middle');

    sheet.getRange(rowNum, 6, 1, 2).setNumberFormat('0.0%');
    sheet.getRange(rowNum, 8, 1, 2).setNumberFormat('#,##0');
    sheet.setRowHeight(rowNum, 30);

    if (d.isOnline) {
      sheet.getRange(rowNum, 2).setBackground('#DCFCE7').setFontColor('#166534').setFontWeight('bold');
    } else {
      sheet.getRange(rowNum, 2).setBackground('#FEE2E2').setFontColor('#991B1B').setFontWeight('bold');
    }
  }

  // Table 2 Total Row
  var t2TotalRow = t2HeaderRow + 1 + cfg.devices.length;
  var avgCpu = (onlineDevCount > 0) ? (sumCpu / onlineDevCount / 100) : 0;
  var avgRam = (onlineDevCount > 0) ? (sumRam / onlineDevCount / 100) : 0;
  var fleetOverallHealth = (onlineDevCount === cfg.devices.length) ? '🟢 Optimal Load' : (onlineDevCount > 0 ? '⚠️ Degraded' : '🔴 Offline');
  var fleetRunningSummary = activePipelines > 0 ? (activePipelines + ' Fleet Running') : 'All Idle';

  var t2SummaryLeft = [
    cfg.fleetSummaryLabel,
    (onlineDevCount > 0 ? '🟢 ' : '🔴 ') + onlineDevCount + '/' + cfg.devices.length + ' Online',
    activePipelines + ' / ' + cfg.targets.length + ' Running',
    fleetRunningSummary,
    totalWorkersActive + ' Total Workers',
    avgCpu,
    avgRam,
    totals.tcPagesScraped,
    totals.waterfallScraped,
    fleetOverallHealth,
    maxActiveTcKeys + ' / ' + cfg.keys.totalTracxnTokens + ' Active',
    maxActiveNimKeys + ' / ' + cfg.keys.totalNimKeys + ' Active',
    maxActiveGeminiKeys + ' / ' + cfg.keys.totalGeminiKeys + ' Active'
  ];

  sheet.getRange(t2TotalRow, 1, 1, 13).setValues([t2SummaryLeft])
    .setBackground('#0F172A')
    .setFontColor('#FFFFFF')
    .setFontFamily('Arial')
    .setFontWeight('bold')
    .setFontSize(10)
    .setHorizontalAlignment('center')
    .setVerticalAlignment('middle');
  sheet.getRange(t2TotalRow, 14, 1, 10).merge().setValue('Cloudflare Zero Trust Tunnel')
    .setBackground('#0F172A')
    .setFontColor('#94A3B8')
    .setFontFamily('Arial')
    .setFontWeight('bold')
    .setFontSize(10)
    .setHorizontalAlignment('center')
    .setVerticalAlignment('middle');

  var t2SummaryIe = (cfg.devices.length === 1) ? ieLabel : (
    (rosterCounts.activeManagers + rosterCounts.activeIes) + '/' +
    (rosterCounts.totalManagers + rosterCounts.totalIes) + ' Active'
  );
  sheet.getRange(t2TotalRow, 24).setValue(t2SummaryIe)
    .setBackground('#0F172A')
    .setFontColor('#FFFFFF')
    .setFontFamily('Arial')
    .setFontWeight('bold')
    .setFontSize(10)
    .setHorizontalAlignment('center')
    .setVerticalAlignment('middle');

  sheet.getRange(t2TotalRow, 6, 1, 2).setNumberFormat('0.0%');
  sheet.getRange(t2TotalRow, 8, 1, 2).setNumberFormat('#,##0');
  sheet.setRowHeight(t2TotalRow, 30);

  sheet.getRange(t2HeaderRow, 1, cfg.devices.length + 2, TOTAL_COLS)
    .setBorder(true, true, true, true, true, true, '#CBD5E1', SpreadsheetApp.BorderStyle.SOLID);

  // Full 24 Column Widths (Cols A..X matching template 18tfg_I...)
  var colWidths = [
    220, 145, 130, 140, 197, 95, 125, 120, 135, 137, 125, 115,
    125, 120, 127, 85, 95, 95, 105, 85, 85, 125, 125, 125
  ];
  for (var c = 0; c < colWidths.length; c++) {
    sheet.setColumnWidth(c + 1, colWidths[c]);
  }

  // Trim excess rows & columns so each tab fits crisply
  if (sheet.getMaxRows() > t2TotalRow) {
    sheet.deleteRows(t2TotalRow + 1, sheet.getMaxRows() - t2TotalRow);
  }
  if (sheet.getMaxColumns() > TOTAL_COLS) {
    sheet.deleteColumns(TOTAL_COLS + 1, sheet.getMaxColumns() - TOTAL_COLS);
  }

  // Group and collapse Cols H:I ('TC Pages Scraped', 'Waterfall Scraper') and
  // Cols P:W (8 CDP detail columns: 'Company Name'..'Phone') idempotently,
  // clearing any stale legacy column groups (e.g. old N:U) if present.
  try {
    var groupsMatch = true;
    for (var gc = 1; gc <= TOTAL_COLS; gc++) {
      var expectedDepth = ((gc >= 8 && gc <= 9) || (gc >= 16 && gc <= 23)) ? 1 : 0;
      var curDepth = sheet.getColumnGroupDepth(gc);
      if (curDepth !== expectedDepth) {
        groupsMatch = false;
        break;
      }
    }
    if (!groupsMatch) {
      for (var rc = 1; rc <= TOTAL_COLS; rc++) {
        var d = sheet.getColumnGroupDepth(rc);
        while (d > 0) {
          sheet.getRange(1, rc, 1, 1).shiftColumnGroupDepth(-1);
          d = sheet.getColumnGroupDepth(rc);
        }
      }
      sheet.getRange(1, 8, 1, 2).shiftColumnGroupDepth(1);
      sheet.getRange(1, 16, 1, 8).shiftColumnGroupDepth(1);
    }
    var grpHI = sheet.getColumnGroup(8, 1);
    if (grpHI) grpHI.collapse();
    var grpPW = sheet.getColumnGroup(16, 1);
    if (grpPW) grpPW.collapse();
  } catch (grpErr) {
    Logger.log('Column group warning (H:I, P:W): ' + grpErr);
  }
}

/**
 * ============================================================================
 * CUSTOM MENU & INSTANT CONTROL SIGNALS
 * ============================================================================
 */
function onOpen() {
  var ss = null;
  try {
    ss = SpreadsheetApp.getActiveSpreadsheet();
    if (ss) enforceExactThreeSheets(ss);
  } catch (e) {}

  var ui = SpreadsheetApp.getUi();
  ui.createMenu('⚡ Processing Team Fleet')
    .addItem('📊 Update Fleet Dashboards (FWD & OR)', 'updateFleetDashboards')
    .addSeparator()
    .addItem('▶️ Resume FWD Engine 1', 'resumeSheet1')
    .addItem('▶️ Resume FWD Engine 2', 'resumeSheet2')
    .addItem('▶️ Resume FWD Engine 3', 'resumeSheet3')
    .addItem('▶️ Resume FWD Engine 4', 'resumeSheet4')
    .addItem('▶️ Resume OR Engine (Desktop-9493)', 'resumeOrEngine')
    .addItem('🚀 Resume All FWD Sheets', 'resumeAllSheets')
    .addSeparator()
    .addItem('⏹️ Stop FWD Engine 1', 'stopSheet1')
    .addItem('⏹️ Stop FWD Engine 2', 'stopSheet2')
    .addItem('⏹️ Stop FWD Engine 3', 'stopSheet3')
    .addItem('⏹️ Stop FWD Engine 4', 'stopSheet4')
    .addItem('⏹️ Stop OR Engine (Desktop-9493)', 'stopOrEngine')
    .addItem('🛑 Stop All FWD Sheets', 'stopAllSheets')
    .addSeparator()
    .addItem("🌐 Launch Tomorrow's Pre-Crawl (FWD Fleet)", 'launchFleetAdvancePreCrawlUi')
    .addToUi();
}

function sendResumeSignal(sheetNum, isBatch) {
  var target = null;
  for (var i = 0; i < STATUS_CONFIG.TARGET_SHEETS.length; i++) {
    if (STATUS_CONFIG.TARGET_SHEETS[i].num === sheetNum) {
      target = STATUS_CONFIG.TARGET_SHEETS[i];
      break;
    }
  }
  if (!target) return false;

  var token = STATUS_CONFIG.AUTH_TOKEN;
  var ss = null;
  try { ss = SpreadsheetApp.getActiveSpreadsheet(); } catch (e) {}

  var dispatched = false;
  var lastError = '';
  for (var k = 0; k < target.endpoints.length; k++) {
    var ep = target.endpoints[k];
    try {
      var res = UrlFetchApp.fetch(ep.url + '/discovery/start', {
        method: 'post',
        contentType: 'application/json',
        headers: buildAuthHeaders_(token),
        payload: JSON.stringify({ start_row: 3, mode: 'full', sheet_id: target.sheetId }),
        muteHttpExceptions: true
      });
      if (res.getResponseCode() === 200) {
        dispatched = true;
        if (!isBatch && ss) ss.toast('✅ Resumed ' + target.name + ' on ' + ep.host, 'Processing Team Fleet', 5);
        break;
      }
      lastError = 'HTTP ' + res.getResponseCode() + ': ' + res.getContentText();
    } catch (err) {
      lastError = err.message || err.toString();
    }
  }
  if (!dispatched && !isBatch && ss) {
    ss.toast('⚠️ Could not resume ' + target.name + ': ' + lastError, 'Processing Team Fleet', 6);
  }
  if (!isBatch) {
    Utilities.sleep(1000);
    updateFleetDashboards();
  }
  return dispatched;
}

function sendStopSignal(sheetNum, isBatch) {
  var target = null;
  for (var i = 0; i < STATUS_CONFIG.TARGET_SHEETS.length; i++) {
    if (STATUS_CONFIG.TARGET_SHEETS[i].num === sheetNum) {
      target = STATUS_CONFIG.TARGET_SHEETS[i];
      break;
    }
  }
  if (!target) return false;

  var token = STATUS_CONFIG.AUTH_TOKEN;
  var ss = null;
  try { ss = SpreadsheetApp.getActiveSpreadsheet(); } catch (e) {}

  var stopped = false;
  for (var i = 0; i < target.endpoints.length; i++) {
    var ep = target.endpoints[i];
    try {
      var res = UrlFetchApp.fetch(ep.url + '/discovery/cancel', {
        method: 'post',
        headers: buildAuthHeaders_(token),
        muteHttpExceptions: true
      });
      if (res.getResponseCode() === 200) {
        stopped = true;
        if (!isBatch && ss) ss.toast('⏹️ Stop signal sent to ' + target.name + ' on ' + ep.host, 'Processing Team Fleet', 5);
      }
    } catch (e) {}
  }
  if (!isBatch) {
    Utilities.sleep(1000);
    updateFleetDashboards();
  }
  return stopped;
}

function resumeOrEngine() {
  var target = STATUS_CONFIG.OR_TARGET_SHEETS[0];
  var ep = target.endpoints[0];
  var ss = null;
  try { ss = SpreadsheetApp.getActiveSpreadsheet(); } catch (e) {}
  try {
    UrlFetchApp.fetch(ep.url + '/discovery/start', {
      method: 'post',
      contentType: 'application/json',
      headers: buildAuthHeaders_(STATUS_CONFIG.AUTH_TOKEN),
      payload: JSON.stringify({ start_row: 3, mode: 'full', sheet_id: target.sheetId }),
      muteHttpExceptions: true
    });
    if (ss) ss.toast('✅ Resume signal sent to OR Engine (' + ep.host + ')', 'OR Engine', 5);
  } catch (e) {
    if (ss) ss.toast('⚠️ Could not resume OR Engine: ' + e.message, 'OR Engine', 5);
  }
  Utilities.sleep(1000);
  updateFleetDashboards();
}

function stopOrEngine() {
  var target = STATUS_CONFIG.OR_TARGET_SHEETS[0];
  var ep = target.endpoints[0];
  var ss = null;
  try { ss = SpreadsheetApp.getActiveSpreadsheet(); } catch (e) {}
  try {
    UrlFetchApp.fetch(ep.url + '/discovery/cancel', {
      method: 'post',
      headers: buildAuthHeaders_(STATUS_CONFIG.AUTH_TOKEN),
      muteHttpExceptions: true
    });
    if (ss) ss.toast('⏹️ Stop signal sent to OR Engine (' + ep.host + ')', 'OR Engine', 5);
  } catch (e) {
    if (ss) ss.toast('⚠️ Could not stop OR Engine: ' + e.message, 'OR Engine', 5);
  }
  Utilities.sleep(1000);
  updateFleetDashboards();
}

// Legacy aliases
function resumeNimFleet() { resumeOrEngine(); }
function stopNimFleet() { stopOrEngine(); }

function resumeSheet1() { sendResumeSignal(1, false); }
function resumeSheet2() { sendResumeSignal(2, false); }
function resumeSheet3() { sendResumeSignal(3, false); }
function resumeSheet4() { sendResumeSignal(4, false); }

function resumeAllSheets() {
  for (var s = 1; s <= 4; s++) sendResumeSignal(s, true);
  Utilities.sleep(1500);
  updateFleetDashboards();
}

function stopSheet1() { sendStopSignal(1, false); }
function stopSheet2() { sendStopSignal(2, false); }
function stopSheet3() { sendStopSignal(3, false); }
function stopSheet4() { sendStopSignal(4, false); }

function stopAllSheets() {
  for (var s = 1; s <= 4; s++) sendStopSignal(s, true);
  Utilities.sleep(1500);
  updateFleetDashboards();
}

function triggerFleetAdvancePreCrawl() {
  var mainTarget = STATUS_CONFIG.TARGET_SHEETS[0];
  var primaryUrl = mainTarget.endpoints[0].url;
  var results = [];
  try {
    var resp = UrlFetchApp.fetch(primaryUrl + '/discovery/advance-precrawl', {
      method: 'post',
      contentType: 'application/json',
      headers: buildAuthHeaders_(STATUS_CONFIG.AUTH_TOKEN),
      payload: JSON.stringify({ sheet_id: mainTarget.sheetId }),
      muteHttpExceptions: true
    });
    results.push({ sheet: 'FWD Fleet Relay (Sheet 1 -> 2 -> 3 -> 4)', code: resp.getResponseCode(), response: resp.getContentText() });
  } catch (err) {
    results.push({ sheet: 'FWD Fleet Relay', code: 500, error: err.message });
  }
  return results;
}

function launchFleetAdvancePreCrawlUi() {
  var ui = SpreadsheetApp.getUi();
  var confirm = ui.alert(
    '🌐 Launch Tomorrow\'s Sequential Pre-Crawl Relay (FWD Engine)',
    'Launch sequential pre-crawl across FWD Engine Sheets 1 -> 2 -> 3 -> 4?',
    ui.ButtonSet.YES_NO
  );
  if (confirm !== ui.Button.YES) return;
  var results = triggerFleetAdvancePreCrawl();
  ui.alert('✅ Pre-Crawl Dispatched', '• ' + results[0].sheet + ': HTTP ' + results[0].code, ui.ButtonSet.OK);
}
