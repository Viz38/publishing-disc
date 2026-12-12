"""
Authoritative Industry Funnel Mapping & Resolution Module
===========================================================
Source of Truth: Tracxn Discovery Engine Master Registry (Legacy Sheet 1 Funnel_Details tab)
Contains the authoritative 21 Industry Funnels, terminal classifications (22/23),
and full bi-directional lookup dictionaries (Number -> Funnel, Name -> Funnel, ID -> Funnel).
Provides zero-latency, fail-safe resolution without external Google Sheet dependencies.
"""

from typing import Tuple, Dict, Any, Optional
import re

# Exact 21 Industry Funnels mapped to Gemini Base Prompt Numbers
INDUSTRY_FUNNELS_21: Dict[str, Dict[str, Any]] = {
    "1": {
        "number": "1",
        "name": "Business Services",
        "id": "5dc5860e2799a51cc0ff2008",
        "type": "Industry Funnel",
        "subtype": "Regular",
        "tpf": "Real Estate and Construction",
        "if_cf": "Industrial Goods & Manufacturing",
        "cf": "CENTRAL FUNNEL",
        "dept": "Discovery",
        "row": ["Business Services", "5dc5860e2799a51cc0ff2008", "Industry Funnel", "Regular", "Real Estate and Construction", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "Discovery", "1"]
    },
    "2": {
        "number": "2",
        "name": "Consumer Goods & Retail",
        "id": "5dc585f32799a51cc0ff1444",
        "type": "Industry Funnel",
        "subtype": "Regular",
        "tpf": "Real Estate and Construction",
        "if_cf": "Industrial Goods & Manufacturing",
        "cf": "CENTRAL FUNNEL",
        "dept": "Discovery",
        "row": ["Consumer Goods & Retail", "5dc585f32799a51cc0ff1444", "Industry Funnel", "Regular", "Real Estate and Construction", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "Discovery", "2"]
    },
    "3": {
        "number": "3",
        "name": "Consumer Services",
        "id": "5dc5860e2799a51cc0ff1ffc",
        "type": "Industry Funnel",
        "subtype": "Regular",
        "tpf": "Real Estate and Construction",
        "if_cf": "Industrial Goods & Manufacturing",
        "cf": "CENTRAL FUNNEL",
        "dept": "Discovery",
        "row": ["Consumer Services", "5dc5860e2799a51cc0ff1ffc", "Industry Funnel", "Regular", "Real Estate and Construction", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "Discovery", "3"]
    },
    "4": {
        "number": "4",
        "name": "Chemicals & Materials",
        "id": "5dc585f32799a51cc0ff1480",
        "type": "Industry Funnel",
        "subtype": "Regular",
        "tpf": "Real Estate and Construction",
        "if_cf": "Industrial Goods & Manufacturing",
        "cf": "CENTRAL FUNNEL",
        "dept": "Discovery",
        "row": ["Chemicals & Materials", "5dc585f32799a51cc0ff1480", "Industry Funnel", "Regular", "Real Estate and Construction", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "Discovery", "4"]
    },
    "5": {
        "number": "5",
        "name": "Education",
        "id": "5dc585f22799a51cc0ff13e4",
        "type": "Industry Funnel",
        "subtype": "Regular",
        "tpf": "Real Estate and Construction",
        "if_cf": "Industrial Goods & Manufacturing",
        "cf": "CENTRAL FUNNEL",
        "dept": "Discovery",
        "row": ["Education", "5dc585f22799a51cc0ff13e4", "Industry Funnel", "Regular", "Real Estate and Construction", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "Discovery", "5"]
    },
    "6": {
        "number": "6",
        "name": "Food Agriculture Fishing and Forestry",
        "id": "5dc585f22799a51cc0ff1408",
        "type": "Industry Funnel",
        "subtype": "Regular",
        "tpf": "Real Estate and Construction",
        "if_cf": "Industrial Goods & Manufacturing",
        "cf": "CENTRAL FUNNEL",
        "dept": "Discovery",
        "row": ["Food Agriculture Fishing and Forestry", "5dc585f22799a51cc0ff1408", "Industry Funnel", "Regular", "Real Estate and Construction", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "Discovery", "6"]
    },
    "7": {
        "number": "7",
        "name": "Financial Services",
        "id": "5dc585f22799a51cc0ff13cc",
        "type": "Industry Funnel",
        "subtype": "Regular",
        "tpf": "Real Estate and Construction",
        "if_cf": "Industrial Goods & Manufacturing",
        "cf": "CENTRAL FUNNEL",
        "dept": "Discovery",
        "row": ["Financial Services", "5dc585f22799a51cc0ff13cc", "Industry Funnel", "Regular", "Real Estate and Construction", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "Discovery", "7"]
    },
    "8": {
        "number": "8",
        "name": "Healthcare",
        "id": "5dc585f22799a51cc0ff13c0",
        "type": "Industry Funnel",
        "subtype": "Regular",
        "tpf": "Real Estate and Construction",
        "if_cf": "Industrial Goods & Manufacturing",
        "cf": "CENTRAL FUNNEL",
        "dept": "Discovery",
        "row": ["Healthcare", "5dc585f22799a51cc0ff13c0", "Industry Funnel", "Regular", "Real Estate and Construction", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "Discovery", "8"]
    },
    "9": {
        "number": "9",
        "name": "Logistics Transportation Travel & Hospitality",
        "id": "5dc585f22799a51cc0ff13f0",
        "type": "Industry Funnel",
        "subtype": "Regular",
        "tpf": "Real Estate and Construction",
        "if_cf": "Industrial Goods & Manufacturing",
        "cf": "CENTRAL FUNNEL",
        "dept": "Discovery",
        "row": ["Logistics Transportation Travel & Hospitality", "5dc585f22799a51cc0ff13f0", "Industry Funnel", "Regular", "Real Estate and Construction", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "Discovery", "9"]
    },
    "10": {
        "number": "10",
        "name": "Media & Entertainment",
        "id": "5dc585f22799a51cc0ff1414",
        "type": "Industry Funnel",
        "subtype": "Regular",
        "tpf": "Real Estate and Construction",
        "if_cf": "Industrial Goods & Manufacturing",
        "cf": "CENTRAL FUNNEL",
        "dept": "Discovery",
        "row": ["Media & Entertainment", "5dc585f22799a51cc0ff1414", "Industry Funnel", "Regular", "Real Estate and Construction", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "Discovery", "10"]
    },
    "11": {
        "number": "11",
        "name": "Real Estate and Construction",
        "id": "5dc585f32799a51cc0ff142c",
        "type": "Industry Funnel",
        "subtype": "Regular",
        "tpf": "Industrial Goods & Manufacturing",
        "if_cf": "Real Estate and Construction",
        "cf": "CENTRAL FUNNEL",
        "dept": "Discovery",
        "row": ["Real Estate and Construction", "5dc585f32799a51cc0ff142c", "Industry Funnel", "Regular", "Industrial Goods & Manufacturing", "Real Estate and Construction", "CENTRAL FUNNEL", "Discovery", "11"]
    },
    "12": {
        "number": "12",
        "name": "Industrial Goods & Manufacturing",
        "id": "5dc585f32799a51cc0ff1468",
        "type": "Industry Funnel",
        "subtype": "Regular",
        "tpf": "Real Estate and Construction",
        "if_cf": "Industrial Goods & Manufacturing",
        "cf": "CENTRAL FUNNEL",
        "dept": "Discovery",
        "row": ["Industrial Goods & Manufacturing", "5dc585f32799a51cc0ff1468", "Industry Funnel", "Regular", "Real Estate and Construction", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "Discovery", "12"]
    },
    "13": {
        "number": "13",
        "name": "Aerospace Maritime & Defence",
        "id": "5dc585f32799a51cc0ff1474",
        "type": "Industry Funnel",
        "subtype": "Regular",
        "tpf": "Real Estate and Construction",
        "if_cf": "Industrial Goods & Manufacturing",
        "cf": "CENTRAL FUNNEL",
        "dept": "Discovery",
        "row": ["Aerospace Maritime & Defence", "5dc585f32799a51cc0ff1474", "Industry Funnel", "Regular", "Real Estate and Construction", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "Discovery", "13"]
    },
    "14": {
        "number": "14",
        "name": "Automotive",
        "id": "5dc585f22799a51cc0ff13fc",
        "type": "Industry Funnel",
        "subtype": "Regular",
        "tpf": "Real Estate and Construction",
        "if_cf": "Industrial Goods & Manufacturing",
        "cf": "CENTRAL FUNNEL",
        "dept": "Discovery",
        "row": ["Automotive", "5dc585f22799a51cc0ff13fc", "Industry Funnel", "Regular", "Real Estate and Construction", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "Discovery", "14"]
    },
    "15": {
        "number": "15",
        "name": "Energy and Utilities",
        "id": "5dc585f22799a51cc0ff13d8",
        "type": "Industry Funnel",
        "subtype": "Regular",
        "tpf": "Real Estate and Construction",
        "if_cf": "Industrial Goods & Manufacturing",
        "cf": "CENTRAL FUNNEL",
        "dept": "Discovery",
        "row": ["Energy and Utilities", "5dc585f22799a51cc0ff13d8", "Industry Funnel", "Regular", "Real Estate and Construction", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "Discovery", "15"]
    },
    "16": {
        "number": "16",
        "name": "IT Infrastructure & Services",
        "id": "5dc5860e2799a51cc0ff1fe4",
        "type": "Industry Funnel",
        "subtype": "Regular",
        "tpf": "Real Estate and Construction",
        "if_cf": "Industrial Goods & Manufacturing",
        "cf": "CENTRAL FUNNEL",
        "dept": "Discovery",
        "row": ["IT Infrastructure & Services", "5dc5860e2799a51cc0ff1fe4", "Industry Funnel", "Regular", "Real Estate and Construction", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "Discovery", "16"]
    },
    "17": {
        "number": "17",
        "name": "Hi-Tech",
        "id": "5dc586132799a51cc0ff21f4",
        "type": "Industry Funnel",
        "subtype": "Regular",
        "tpf": "Real Estate and Construction",
        "if_cf": "Industrial Goods & Manufacturing",
        "cf": "CENTRAL FUNNEL",
        "dept": "Discovery",
        "row": ["Hi-Tech", "5dc586132799a51cc0ff21f4", "Industry Funnel", "Regular", "Real Estate and Construction", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "Discovery", "17"]
    },
    "18": {
        "number": "18",
        "name": "Mining",
        "id": "5dc585f32799a51cc0ff145c",
        "type": "Industry Funnel",
        "subtype": "Regular",
        "tpf": "Mining",
        "if_cf": "CENTRAL FUNNEL",
        "cf": "CENTRAL FUNNEL",
        "dept": "Discovery",
        "row": ["Mining", "5dc585f32799a51cc0ff145c", "Industry Funnel", "Regular", "Mining", "CENTRAL FUNNEL", "CENTRAL FUNNEL", "Discovery", "18"]
    },
    "19": {
        "number": "19",
        "name": "Telecom",
        "id": "5dc585f32799a51cc0ff1438",
        "type": "Industry Funnel",
        "subtype": "Regular",
        "tpf": "Telecom",
        "if_cf": "CENTRAL FUNNEL",
        "cf": "CENTRAL FUNNEL",
        "dept": "Discovery",
        "row": ["Telecom", "5dc585f32799a51cc0ff1438", "Industry Funnel", "Regular", "Telecom", "CENTRAL FUNNEL", "CENTRAL FUNNEL", "Discovery", "19"]
    },
    "20": {
        "number": "20",
        "name": "Nonprofits",
        "id": "5dc585f42799a51cc0ff1450",
        "type": "Industry Funnel",
        "subtype": "Regular",
        "tpf": "Nonprofits",
        "if_cf": "CENTRAL FUNNEL",
        "cf": "CENTRAL FUNNEL",
        "dept": "Discovery",
        "row": ["Nonprofits", "5dc585f42799a51cc0ff1450", "Industry Funnel", "Regular", "Nonprofits", "CENTRAL FUNNEL", "CENTRAL FUNNEL", "Discovery", "20"]
    },
    "21": {
        "number": "21",
        "name": "Public Administration",
        "id": "5dc585f42799a51cc0ff14c8",
        "type": "Industry Funnel",
        "subtype": "Regular",
        "tpf": "Public Administration",
        "if_cf": "CENTRAL FUNNEL",
        "cf": "CENTRAL FUNNEL",
        "dept": "Discovery",
        "row": ["Public Administration", "5dc585f42799a51cc0ff14c8", "Industry Funnel", "Regular", "Public Administration", "CENTRAL FUNNEL", "CENTRAL FUNNEL", "Discovery", "21"]
    },
}

# Terminal IF classifications
TERMINAL_IF_PREDICTIONS: Dict[str, str] = {
    "22": "MARKED_IRRELEVANT",
    "MARKED_IRRELEVANT": "MARKED_IRRELEVANT",
    "23": "ESCALATED",
    "ESCALATED": "ESCALATED",
}

# Number to Funnel (1..21)
NUMBER_TO_FUNNEL: Dict[str, Dict[str, Any]] = {k: v for k, v in INDUSTRY_FUNNELS_21.items()}

# Name to Funnel (normalized lower-case for robust matching)
NAME_TO_FUNNEL: Dict[str, Dict[str, Any]] = {}

# ID to Funnel
ID_TO_FUNNEL: Dict[str, Dict[str, Any]] = {}

# Populate with all 21 Industry Funnels first
for num, info in INDUSTRY_FUNNELS_21.items():
    norm_name = info["name"].strip().lower()
    NAME_TO_FUNNEL[norm_name] = info
    ID_TO_FUNNEL[info["id"].strip()] = info

# Populate with all other 1,300+ funnels from Tracxn registry
ALL_FUNNEL_ROWS = [
    ["Central Funnel (Backlog)", "64197f01a6dcff6572453ead", "Central Funnel (Backlog)", "None", "Central Funnel (Backlog)", "CENTRAL FUNNEL", "Central Funnel (Backlog)", "Discovery", ""],
    ["CENTRAL FUNNEL", "5dc559138787070a80be21ba", "CENTRAL FUNNEL", "None", "CENTRAL FUNNEL", "CENTRAL FUNNEL", "CENTRAL FUNNEL", "Discovery", ""],
    ["Mining", "5dc585f32799a51cc0ff145c", "Industry Funnel", "Regular", "Mining", "CENTRAL FUNNEL", "CENTRAL FUNNEL", "Discovery", "18"],
    ["Telecom", "5dc585f32799a51cc0ff1438", "Industry Funnel", "Regular", "Telecom", "CENTRAL FUNNEL", "CENTRAL FUNNEL", "Discovery", "19"],
    ["Nonprofits", "5dc585f42799a51cc0ff1450", "Industry Funnel", "Regular", "Nonprofits", "CENTRAL FUNNEL", "CENTRAL FUNNEL", "Discovery", "20"],
    ["Public Administration", "5dc585f42799a51cc0ff14c8", "Industry Funnel", "Regular", "Public Administration", "CENTRAL FUNNEL", "CENTRAL FUNNEL", "Discovery", "21"],
    ["ToPublish Funnel : Telecom", "5dc585e52799a51cc0ff0de4", "ToPublish Funnel", "Type A", "ToPublish Funnel : Telecom", "CENTRAL FUNNEL", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Conglomerates", "5e01d34a8787073b3ee38fd2", "ToPublish Funnel", "Type A", "ToPublish Funnel : Conglomerates", "CENTRAL FUNNEL", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Inappropriate Content", "5e7c9ddb87870750f0f913ad", "Publishing Funnel", "Type C", "Publishing Funnel : Inappropriate Content", "CENTRAL FUNNEL", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Stealth Mode", "5ea2a5338787076ed26d05fe", "Publishing Funnel", "Type C", "Publishing Funnel : Stealth Mode", "CENTRAL FUNNEL", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Website Not Working", "5e721fcd878707706f64f241", "Publishing Funnel", "Type C", "Publishing Funnel : Website Not Working", "CENTRAL FUNNEL", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Mining", "5dc586462799a51cc0ff34de", "ToPublish Funnel", "Type A", "ToPublish Funnel : Mining", "CENTRAL FUNNEL", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Nonprofit", "5dc585f42799a51cc0ff14ec", "ToPublish Funnel", "Type A", "ToPublish Funnel : Nonprofit", "CENTRAL FUNNEL", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Government", "5dc585ef2799a51cc0ff127c", "ToPublish Funnel", "Type A", "ToPublish Funnel : Government", "CENTRAL FUNNEL", "CENTRAL FUNNEL", "SR", ""],
    ["Aerospace Maritime & Defence", "5dc585f32799a51cc0ff1474", "Industry Funnel", "Regular", "Aerospace Maritime & Defence", "CENTRAL FUNNEL", "CENTRAL FUNNEL", "Discovery", "13"],
    ["Automotive", "5dc585f22799a51cc0ff13fc", "Industry Funnel", "Regular", "Automotive", "CENTRAL FUNNEL", "CENTRAL FUNNEL", "Discovery", "14"],
    ["Consumer Goods & Retail", "5dc585f32799a51cc0ff1444", "Industry Funnel", "Regular", "Consumer Goods & Retail", "CENTRAL FUNNEL", "CENTRAL FUNNEL", "Discovery", "2"],
    ["Financial Services", "5dc585f22799a51cc0ff13cc", "Industry Funnel", "Regular", "Financial Services", "CENTRAL FUNNEL", "CENTRAL FUNNEL", "Discovery", "7"],
    ["Business Services", "5dc5860e2799a51cc0ff2008", "Industry Funnel", "Regular", "Business Services", "CENTRAL FUNNEL", "CENTRAL FUNNEL", "Discovery", "1"],
    ["Energy and Utilities", "5dc585f22799a51cc0ff13d8", "Industry Funnel", "Regular", "Energy and Utilities", "CENTRAL FUNNEL", "CENTRAL FUNNEL", "Discovery", "15"],
    ["Chemicals & Materials", "5dc585f32799a51cc0ff1480", "Industry Funnel", "Regular", "Chemicals & Materials", "CENTRAL FUNNEL", "CENTRAL FUNNEL", "Discovery", "4"],
    ["Consumer Services", "5dc5860e2799a51cc0ff1ffc", "Industry Funnel", "Regular", "Consumer Services", "CENTRAL FUNNEL", "CENTRAL FUNNEL", "Discovery", "3"],
    ["Education", "5dc585f22799a51cc0ff13e4", "Industry Funnel", "Regular", "Education", "CENTRAL FUNNEL", "CENTRAL FUNNEL", "Discovery", "5"],
    ["Healthcare", "5dc585f22799a51cc0ff13c0", "Industry Funnel", "Regular", "Healthcare", "CENTRAL FUNNEL", "CENTRAL FUNNEL", "Discovery", "8"],
    ["Hi-Tech", "5dc586132799a51cc0ff21f4", "Industry Funnel", "Regular", "Hi-Tech", "CENTRAL FUNNEL", "CENTRAL FUNNEL", "Discovery", "17"],
    ["Food Agriculture Fishing and Forestry", "5dc585f22799a51cc0ff1408", "Industry Funnel", "Regular", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "CENTRAL FUNNEL", "Discovery", "6"],
    ["Logistics Transportation Travel & Hospitality", "5dc585f22799a51cc0ff13f0", "Industry Funnel", "Regular", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "CENTRAL FUNNEL", "Discovery", "9"],
    ["Media & Entertainment", "5dc585f22799a51cc0ff1414", "Industry Funnel", "Regular", "Media & Entertainment", "CENTRAL FUNNEL", "CENTRAL FUNNEL", "Discovery", "10"],
    ["IT Infrastructure & Services", "5dc5860e2799a51cc0ff1fe4", "Industry Funnel", "Regular", "IT Infrastructure & Services", "CENTRAL FUNNEL", "CENTRAL FUNNEL", "Discovery", "16"],
    ["Industrial Goods & Manufacturing", "5dc585f32799a51cc0ff1468", "Industry Funnel", "Regular", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "CENTRAL FUNNEL", "Discovery", "12"],
    ["Real Estate and Construction", "5dc585f32799a51cc0ff142c", "Industry Funnel", "Regular", "Real Estate and Construction", "CENTRAL FUNNEL", "CENTRAL FUNNEL", "Discovery", "11"],
    ["ToPublish Funnel : Single Person, Events, Lorem Ipsum, etc", "5ef20a888787070bb8e191bc", "ToPublish Funnel", "Type C", "ToPublish Funnel : Single Person, Events, Lorem Ipsum, etc", "CENTRAL FUNNEL", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Supply Chain Management", "5dc585eb2799a51cc0ff10a8", "ToPublish Funnel", "Type A", "ToPublish Funnel : Supply Chain Management", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Supply Chain Management", "5dc585eb2799a51cc0ff10a8", "ToPublish Funnel", "Type A", "ToPublish Funnel : Supply Chain Management", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Solutions to retailers and e-commerce", "5dc585ee2799a51cc0ff11ec", "ToPublish Funnel", "Type A", "ToPublish Funnel : Solutions to retailers and e-commerce", "Consumer Goods & Retail", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Music", "5dc585ea2799a51cc0ff1060", "ToPublish Funnel", "Type A", "ToPublish Funnel : Music", "Media & Entertainment", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Software Testing Tools", "5dc585e62799a51cc0ff0eb0", "ToPublish Funnel", "Type A", "ToPublish Funnel : Software Testing Tools", "IT Infrastructure & Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Robotics and Drones", "5dc585e12799a51cc0ff0c88", "ToPublish Funnel", "Type A", "ToPublish Funnel : Robotics and Drones", "Hi-Tech", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : 3D Technologies", "5dc585e12799a51cc0ff0c58", "ToPublish Funnel", "Type A", "ToPublish Funnel : 3D Technologies", "Hi-Tech", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Logistics", "5dc585e42799a51cc0ff0dc0", "ToPublish Funnel", "Type A", "ToPublish Funnel : Logistics", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Telecom", "5dc585e52799a51cc0ff0de4", "ToPublish Funnel", "Type A", "ToPublish Funnel : Telecom", "Aerospace Maritime & Defence", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Telecom", "5dc585e52799a51cc0ff0de4", "ToPublish Funnel", "Type A", "ToPublish Funnel : Telecom", "Automotive", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Telecom", "5dc585e52799a51cc0ff0de4", "ToPublish Funnel", "Type A", "ToPublish Funnel : Telecom", "Consumer Goods & Retail", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Telecom", "5dc585e52799a51cc0ff0de4", "ToPublish Funnel", "Type A", "ToPublish Funnel : Telecom", "Financial Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Telecom", "5dc585e52799a51cc0ff0de4", "ToPublish Funnel", "Type A", "ToPublish Funnel : Telecom", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Telecom", "5dc585e52799a51cc0ff0de4", "ToPublish Funnel", "Type A", "ToPublish Funnel : Telecom", "Energy and Utilities", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Telecom", "5dc585e52799a51cc0ff0de4", "ToPublish Funnel", "Type A", "ToPublish Funnel : Telecom", "Chemicals & Materials", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Telecom", "5dc585e52799a51cc0ff0de4", "ToPublish Funnel", "Type A", "ToPublish Funnel : Telecom", "Consumer Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Telecom", "5dc585e52799a51cc0ff0de4", "ToPublish Funnel", "Type A", "ToPublish Funnel : Telecom", "Education", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Telecom", "5dc585e52799a51cc0ff0de4", "ToPublish Funnel", "Type A", "ToPublish Funnel : Telecom", "Healthcare", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Telecom", "5dc585e52799a51cc0ff0de4", "ToPublish Funnel", "Type A", "ToPublish Funnel : Telecom", "Hi-Tech", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Telecom", "5dc585e52799a51cc0ff0de4", "ToPublish Funnel", "Type A", "ToPublish Funnel : Telecom", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Telecom", "5dc585e52799a51cc0ff0de4", "ToPublish Funnel", "Type A", "ToPublish Funnel : Telecom", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Telecom", "5dc585e52799a51cc0ff0de4", "ToPublish Funnel", "Type A", "ToPublish Funnel : Telecom", "Media & Entertainment", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Telecom", "5dc585e52799a51cc0ff0de4", "ToPublish Funnel", "Type A", "ToPublish Funnel : Telecom", "IT Infrastructure & Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Telecom", "5dc585e52799a51cc0ff0de4", "ToPublish Funnel", "Type A", "ToPublish Funnel : Telecom", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Telecom", "5dc585e52799a51cc0ff0de4", "ToPublish Funnel", "Type A", "ToPublish Funnel : Telecom", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Mobile Apps", "5dc585fd2799a51cc0ff18a0", "ToPublish Funnel", "Type A", "ToPublish Funnel : Mobile Apps", "Consumer Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Mobile Apps", "5dc585fd2799a51cc0ff18a0", "ToPublish Funnel", "Type A", "ToPublish Funnel : Mobile Apps", "IT Infrastructure & Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Healthcare Providers", "5dc586042799a51cc0ff1bdc", "ToPublish Funnel", "Type B", "ToPublish Funnel : Healthcare Providers", "Healthcare", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Product Management Tools", "5dc585f52799a51cc0ff1564", "ToPublish Funnel", "Type A", "ToPublish Funnel : Product Management Tools", "IT Infrastructure & Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Space", "5dc585ef2799a51cc0ff1294", "ToPublish Funnel", "Type A", "ToPublish Funnel : Space", "Aerospace Maritime & Defence", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Database Technologies", "5dc585fa2799a51cc0ff1780", "ToPublish Funnel", "Type A", "ToPublish Funnel : Database Technologies", "IT Infrastructure & Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Marketing, Sales, Advertising and Customer Service", "5dc585f12799a51cc0ff1348", "ToPublish Funnel", "Type A", "ToPublish Funnel : Marketing, Sales, Advertising and Customer Service", "ToPublish Funnel : Telecom", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Marketing, Sales, Advertising and Customer Service", "5dc585f12799a51cc0ff1348", "ToPublish Funnel", "Type A", "ToPublish Funnel : Marketing, Sales, Advertising and Customer Service", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Auto Brands", "5dc586072799a51cc0ff1d20", "ToPublish Funnel", "Type B", "ToPublish Funnel : Auto Brands", "Automotive", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Manufacturing", "5dc585ee2799a51cc0ff1204", "ToPublish Funnel", "Type A", "ToPublish Funnel : Manufacturing", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Cloud and Data Center Infrastructure", "5dc585f72799a51cc0ff1618", "ToPublish Funnel", "Type A", "ToPublish Funnel : Cloud and Data Center Infrastructure", "IT Infrastructure & Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : IT Operations", "5dc585ee2799a51cc0ff1240", "ToPublish Funnel", "Type A", "ToPublish Funnel : IT Operations", "IT Infrastructure & Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Auto Components and Industry Bodies", "5dc585fd2799a51cc0ff18b8", "ToPublish Funnel", "Type B", "ToPublish Funnel : Auto Components and Industry Bodies", "Automotive", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Photography", "5dc585f92799a51cc0ff172c", "ToPublish Funnel", "Type A", "ToPublish Funnel : Photography", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Photography", "5dc585f92799a51cc0ff172c", "ToPublish Funnel", "Type A", "ToPublish Funnel : Photography", "Consumer Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Photography", "5dc585f92799a51cc0ff172c", "ToPublish Funnel", "Type A", "ToPublish Funnel : Photography", "Media & Entertainment", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Coding Tools", "5dc585fb2799a51cc0ff17bc", "ToPublish Funnel", "Type A", "ToPublish Funnel : Coding Tools", "IT Infrastructure & Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : NanoTechnology", "5dc585e82799a51cc0ff0f4c", "ToPublish Funnel", "Type A", "ToPublish Funnel : NanoTechnology", "Chemicals & Materials", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Legal", "5dc585f12799a51cc0ff1360", "ToPublish Funnel", "Type A", "ToPublish Funnel : Legal", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Quantum Computing", "5dc586062799a51cc0ff1c84", "ToPublish Funnel", "Type A", "ToPublish Funnel : Quantum Computing", "Hi-Tech", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Video", "5dc585ec2799a51cc0ff1120", "ToPublish Funnel", "Type A", "ToPublish Funnel : Video", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Video", "5dc585ec2799a51cc0ff1120", "ToPublish Funnel", "Type A", "ToPublish Funnel : Video", "Media & Entertainment", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Materials", "5dc586002799a51cc0ff19f0", "ToPublish Funnel", "Type A", "ToPublish Funnel : Materials", "Chemicals & Materials", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Local Services", "5dc585f12799a51cc0ff1378", "ToPublish Funnel", "Type A", "ToPublish Funnel : Local Services", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Local Services", "5dc585f12799a51cc0ff1378", "ToPublish Funnel", "Type A", "ToPublish Funnel : Local Services", "Consumer Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Physical Security", "5dc585ff2799a51cc0ff19a8", "ToPublish Funnel", "Type A", "ToPublish Funnel : Physical Security", "Hi-Tech", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : IT Services", "5dc586032799a51cc0ff1b7c", "ToPublish Funnel", "Type B", "ToPublish Funnel : IT Services", "IT Infrastructure & Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Productivity Software", "5dc586142799a51cc0ff229c", "ToPublish Funnel", "Type A", "ToPublish Funnel : Productivity Software", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Productivity Software", "5dc586142799a51cc0ff229c", "ToPublish Funnel", "Type A", "ToPublish Funnel : Productivity Software", "Consumer Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Vernacular Platforms", "5dc586172799a51cc0ff23d4", "ToPublish Funnel", "Type A", "ToPublish Funnel : Vernacular Platforms", "Consumer Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Travel, Hospitalty, & Leisure Regulatory & Industry Bodies", "5dc586322799a51cc0ff2dee", "ToPublish Funnel", "Type C", "ToPublish Funnel : Travel, Hospitalty, & Leisure Regulatory & Industry Bodies", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Digital Transformation and Collaboration", "5dc586152799a51cc0ff22cc", "ToPublish Funnel", "Type A", "ToPublish Funnel : Digital Transformation and Collaboration", "ToPublish Funnel : Telecom", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Digital Transformation and Collaboration", "5dc586152799a51cc0ff22cc", "ToPublish Funnel", "Type A", "ToPublish Funnel : Digital Transformation and Collaboration", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Cannabis", "5dc5864c2799a51cc0ff374e", "ToPublish Funnel", "Type A", "ToPublish Funnel : Cannabis", "Healthcare", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Services for Government", "5dc586522799a51cc0ff3922", "Publishing Funnel", "Type C", "Publishing Funnel : Services for Government", "ToPublish Funnel : Government", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Telecom Operators", "5dc586302799a51cc0ff2d0a", "Publishing Funnel", "Type B", "Publishing Funnel : Telecom Operators", "ToPublish Funnel : Telecom", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Water Transport", "5dc586312799a51cc0ff2dbe", "ToPublish Funnel", "Type A", "ToPublish Funnel : Water Transport", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Animal Health", "5dc5864d2799a51cc0ff3772", "ToPublish Funnel", "Type A", "ToPublish Funnel : Animal Health", "Healthcare", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Defense", "5dc586492799a51cc0ff362e", "ToPublish Funnel", "Type A", "ToPublish Funnel : Defense", "Aerospace Maritime & Defence", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Energy Regulatory & Industry Bodies", "5dc586402799a51cc0ff32f2", "ToPublish Funnel", "Type C", "ToPublish Funnel : Energy Regulatory & Industry Bodies", "Energy and Utilities", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Leisure Activities", "5dc586402799a51cc0ff330a", "ToPublish Funnel", "Type A", "ToPublish Funnel : Leisure Activities", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Build Tools and Virtualization", "5dc5864d2799a51cc0ff37ae", "ToPublish Funnel", "Type A", "ToPublish Funnel : Build Tools and Virtualization", "IT Infrastructure & Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Hotels", "5dc586322799a51cc0ff2dd6", "ToPublish Funnel", "Type A", "ToPublish Funnel : Hotels", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Services for Nonprofits", "5dc586522799a51cc0ff392e", "Publishing Funnel", "Type C", "Publishing Funnel : Services for Nonprofits", "ToPublish Funnel : Nonprofit", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Aerospace", "5dc5864b2799a51cc0ff36ca", "ToPublish Funnel", "Type A", "ToPublish Funnel : Aerospace", "Aerospace Maritime & Defence", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : PC Software", "5dc5865b2799a51cc0ff3c2e", "ToPublish Funnel", "Type A", "ToPublish Funnel : PC Software", "IT Infrastructure & Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Technology Lookup Tools", "5dc586642799a51cc0ff3f22", "ToPublish Funnel", "Type A", "ToPublish Funnel : Technology Lookup Tools", "IT Infrastructure & Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Investigation Services", "5dc5865a2799a51cc0ff3be6", "Publishing Funnel", "Type C", "Publishing Funnel : Investigation Services", "ToPublish Funnel : Government", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Consulting Services", "5dc586572799a51cc0ff3af6", "ToPublish Funnel", "Type B", "ToPublish Funnel : Consulting Services", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Gambling", "5dc5865a2799a51cc0ff3bf2", "ToPublish Funnel", "Type A", "ToPublish Funnel : Gambling", "Media & Entertainment", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Chemicals", "5dc586642799a51cc0ff3f3a", "ToPublish Funnel", "Type A", "ToPublish Funnel : Chemicals", "Chemicals & Materials", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Traditional Conglomerates", "5e01d2ae977ce86e4f48e1a1", "Publishing Funnel", "Type C", "Publishing Funnel : Traditional Conglomerates", "ToPublish Funnel : Conglomerates", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Optimization Solvers", "5dc586662799a51cc0ff3fee", "ToPublish Funnel", "Type A", "ToPublish Funnel : Optimization Solvers", "IT Infrastructure & Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Livestock", "5ebb4cf3977ce828692d5300", "ToPublish Funnel", "Type A", "ToPublish Funnel : Livestock", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Conglomerates", "5e01d34a8787073b3ee38fd2", "ToPublish Funnel", "Type A", "ToPublish Funnel : Conglomerates", "Aerospace Maritime & Defence", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Conglomerates", "5e01d34a8787073b3ee38fd2", "ToPublish Funnel", "Type A", "ToPublish Funnel : Conglomerates", "Automotive", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Conglomerates", "5e01d34a8787073b3ee38fd2", "ToPublish Funnel", "Type A", "ToPublish Funnel : Conglomerates", "Consumer Goods & Retail", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Conglomerates", "5e01d34a8787073b3ee38fd2", "ToPublish Funnel", "Type A", "ToPublish Funnel : Conglomerates", "Financial Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Conglomerates", "5e01d34a8787073b3ee38fd2", "ToPublish Funnel", "Type A", "ToPublish Funnel : Conglomerates", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Conglomerates", "5e01d34a8787073b3ee38fd2", "ToPublish Funnel", "Type A", "ToPublish Funnel : Conglomerates", "Energy and Utilities", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Conglomerates", "5e01d34a8787073b3ee38fd2", "ToPublish Funnel", "Type A", "ToPublish Funnel : Conglomerates", "Chemicals & Materials", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Conglomerates", "5e01d34a8787073b3ee38fd2", "ToPublish Funnel", "Type A", "ToPublish Funnel : Conglomerates", "Consumer Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Conglomerates", "5e01d34a8787073b3ee38fd2", "ToPublish Funnel", "Type A", "ToPublish Funnel : Conglomerates", "Education", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Conglomerates", "5e01d34a8787073b3ee38fd2", "ToPublish Funnel", "Type A", "ToPublish Funnel : Conglomerates", "Healthcare", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Conglomerates", "5e01d34a8787073b3ee38fd2", "ToPublish Funnel", "Type A", "ToPublish Funnel : Conglomerates", "Hi-Tech", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Conglomerates", "5e01d34a8787073b3ee38fd2", "ToPublish Funnel", "Type A", "ToPublish Funnel : Conglomerates", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Conglomerates", "5e01d34a8787073b3ee38fd2", "ToPublish Funnel", "Type A", "ToPublish Funnel : Conglomerates", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Conglomerates", "5e01d34a8787073b3ee38fd2", "ToPublish Funnel", "Type A", "ToPublish Funnel : Conglomerates", "Media & Entertainment", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Conglomerates", "5e01d34a8787073b3ee38fd2", "ToPublish Funnel", "Type A", "ToPublish Funnel : Conglomerates", "IT Infrastructure & Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Conglomerates", "5e01d34a8787073b3ee38fd2", "ToPublish Funnel", "Type A", "ToPublish Funnel : Conglomerates", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Conglomerates", "5e01d34a8787073b3ee38fd2", "ToPublish Funnel", "Type A", "ToPublish Funnel : Conglomerates", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Services for Mining Industry", "5e1c40c0977ce806d8fbec0a", "Publishing Funnel", "Type C", "Publishing Funnel : Services for Mining Industry", "ToPublish Funnel : Mining", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Other Telecom Services", "5e49a36f8787074963803a2a", "Publishing Funnel", "Type C", "Publishing Funnel : Other Telecom Services", "ToPublish Funnel : Telecom", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Clubs and Associations", "5e3bc78b977ce81595ce484d", "Publishing Funnel", "Type C", "Publishing Funnel : Clubs and Associations", "ToPublish Funnel : Nonprofit", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Hobbies", "5f1537a6977ce84a2dda5f12", "ToPublish Funnel", "Type A", "ToPublish Funnel : Hobbies", "Consumer Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Insect Farming", "5ebb4d918787076bbdadc306", "ToPublish Funnel", "Type A", "ToPublish Funnel : Insect Farming", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Foundations", "5e3bc6e2977ce81595ce45fb", "Publishing Funnel", "Type C", "Publishing Funnel : Foundations", "ToPublish Funnel : Nonprofit", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Aquaculture", "5ebb4d30977ce828692d5325", "ToPublish Funnel", "Type A", "ToPublish Funnel : Aquaculture", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Gifting Services", "5dc586812799a51cc0ff48be", "ToPublish Funnel", "Type A", "ToPublish Funnel : Gifting Services", "Consumer Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Ratings and Review Platforms", "5dc8465e977ce85f18553af1", "ToPublish Funnel", "Type A", "ToPublish Funnel : Ratings and Review Platforms", "Consumer Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Mobile VAS", "5e49a25c977ce8567b53e120", "Publishing Funnel", "Type C", "Publishing Funnel : Mobile VAS", "ToPublish Funnel : Telecom", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Government Entities", "5e3bc8f7977ce81595ce4bff", "Publishing Funnel", "Type C", "Publishing Funnel : Government Entities", "ToPublish Funnel : Government", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Junk/Non-company Domains", "5eae5a2d977ce857ccf4eba9", "Publishing Funnel", "None", "Publishing Funnel : Junk/Non-company Domains", "ToPublish Funnel : Mining", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Junk/Non-company Domains", "5eae5a2d977ce857ccf4eba9", "Publishing Funnel", "None", "Publishing Funnel : Junk/Non-company Domains", "ToPublish Funnel : Nonprofit", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Travel Agents & Retail", "5dc586322799a51cc0ff2de2", "ToPublish Funnel", "Type A", "ToPublish Funnel : Travel Agents & Retail", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Electric Vehicles", "5dc585ee2799a51cc0ff121c", "ToPublish Funnel", "Type A", "ToPublish Funnel : Electric Vehicles", "Automotive", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Digital Health", "5dc585ed2799a51cc0ff11a4", "ToPublish Funnel", "Type A", "ToPublish Funnel : Digital Health", "Healthcare", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Forestry", "5ebb4dec977ce828692d5374", "ToPublish Funnel", "Type A", "ToPublish Funnel : Forestry", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Fashion Services", "5dc5866b2799a51cc0ff41b6", "ToPublish Funnel", "Type A", "ToPublish Funnel : Fashion Services", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Fashion Services", "5dc5866b2799a51cc0ff41b6", "ToPublish Funnel", "Type A", "ToPublish Funnel : Fashion Services", "Consumer Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : GIS and GPS", "5dc585f02799a51cc0ff1318", "ToPublish Funnel", "Type A", "ToPublish Funnel : GIS and GPS", "Hi-Tech", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Dating & Matrimony", "5dc585e72799a51cc0ff0f10", "ToPublish Funnel", "Type A", "ToPublish Funnel : Dating & Matrimony", "Consumer Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : ERP", "5dc585fa2799a51cc0ff1744", "ToPublish Funnel", "Type A", "ToPublish Funnel : ERP", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Religion", "5e27f4e8977ce8750278173f", "ToPublish Funnel", "Type A", "ToPublish Funnel : Religion", "Consumer Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Enterprise Storage", "5dc585fd2799a51cc0ff18e8", "ToPublish Funnel", "Type A", "ToPublish Funnel : Enterprise Storage", "IT Infrastructure & Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Search Engines", "5dc5865b2799a51cc0ff3c5e", "ToPublish Funnel", "Type A", "ToPublish Funnel : Search Engines", "Consumer Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Finance & Accounting", "5dc585e62799a51cc0ff0e98", "ToPublish Funnel", "Type A", "ToPublish Funnel : Finance & Accounting", "ToPublish Funnel : Telecom", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Finance & Accounting", "5dc585e62799a51cc0ff0e98", "ToPublish Funnel", "Type A", "ToPublish Funnel : Finance & Accounting", "Financial Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Maritime", "5dc5864b2799a51cc0ff36fa", "ToPublish Funnel", "Type A", "ToPublish Funnel : Maritime", "Aerospace Maritime & Defence", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Field Force Automation", "5dc585e62799a51cc0ff0ed4", "ToPublish Funnel", "Type A", "ToPublish Funnel : Field Force Automation", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Mining", "5dc586462799a51cc0ff34de", "ToPublish Funnel", "Type A", "ToPublish Funnel : Mining", "Aerospace Maritime & Defence", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Mining", "5dc586462799a51cc0ff34de", "ToPublish Funnel", "Type A", "ToPublish Funnel : Mining", "Automotive", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Mining", "5dc586462799a51cc0ff34de", "ToPublish Funnel", "Type A", "ToPublish Funnel : Mining", "Consumer Goods & Retail", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Mining", "5dc586462799a51cc0ff34de", "ToPublish Funnel", "Type A", "ToPublish Funnel : Mining", "Financial Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Mining", "5dc586462799a51cc0ff34de", "ToPublish Funnel", "Type A", "ToPublish Funnel : Mining", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Mining", "5dc586462799a51cc0ff34de", "ToPublish Funnel", "Type A", "ToPublish Funnel : Mining", "Energy and Utilities", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Mining", "5dc586462799a51cc0ff34de", "ToPublish Funnel", "Type A", "ToPublish Funnel : Mining", "Chemicals & Materials", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Mining", "5dc586462799a51cc0ff34de", "ToPublish Funnel", "Type A", "ToPublish Funnel : Mining", "Consumer Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Mining", "5dc586462799a51cc0ff34de", "ToPublish Funnel", "Type A", "ToPublish Funnel : Mining", "Education", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Mining", "5dc586462799a51cc0ff34de", "ToPublish Funnel", "Type A", "ToPublish Funnel : Mining", "Healthcare", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Mining", "5dc586462799a51cc0ff34de", "ToPublish Funnel", "Type A", "ToPublish Funnel : Mining", "Hi-Tech", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Mining", "5dc586462799a51cc0ff34de", "ToPublish Funnel", "Type A", "ToPublish Funnel : Mining", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Mining", "5dc586462799a51cc0ff34de", "ToPublish Funnel", "Type A", "ToPublish Funnel : Mining", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Mining", "5dc586462799a51cc0ff34de", "ToPublish Funnel", "Type A", "ToPublish Funnel : Mining", "Media & Entertainment", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Mining", "5dc586462799a51cc0ff34de", "ToPublish Funnel", "Type A", "ToPublish Funnel : Mining", "IT Infrastructure & Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Mining", "5dc586462799a51cc0ff34de", "ToPublish Funnel", "Type A", "ToPublish Funnel : Mining", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Mining", "5dc586462799a51cc0ff34de", "ToPublish Funnel", "Type A", "ToPublish Funnel : Mining", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Packaging", "5ea119c68787074b71849dbc", "ToPublish Funnel", "Type A", "ToPublish Funnel : Packaging", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : DaaS", "5dc585fa2799a51cc0ff17a4", "ToPublish Funnel", "Type A", "ToPublish Funnel : DaaS", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Blockchain", "5dc585e22799a51cc0ff0d0c", "ToPublish Funnel", "Type A", "ToPublish Funnel : Blockchain", "Financial Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Blockchain", "5dc585e22799a51cc0ff0d0c", "ToPublish Funnel", "Type A", "ToPublish Funnel : Blockchain", "Hi-Tech", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Artificial Intelligence", "5dc585e22799a51cc0ff0d00", "ToPublish Funnel", "Type A", "ToPublish Funnel : Artificial Intelligence", "Hi-Tech", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Cybersecurity", "5dc585e22799a51cc0ff0ce8", "ToPublish Funnel", "Type A", "ToPublish Funnel : Cybersecurity", "IT Infrastructure & Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Enterprise Networking", "5dc585f52799a51cc0ff154c", "ToPublish Funnel", "Type A", "ToPublish Funnel : Enterprise Networking", "IT Infrastructure & Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Oil & Gas", "5dc586412799a51cc0ff3322", "ToPublish Funnel", "Type A", "ToPublish Funnel : Oil & Gas", "Energy and Utilities", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Air Management", "5dc5864b2799a51cc0ff36b2", "ToPublish Funnel", "Type A", "ToPublish Funnel : Air Management", "Energy and Utilities", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Power Generation", "5dc586402799a51cc0ff32da", "ToPublish Funnel", "Type A", "ToPublish Funnel : Power Generation", "Energy and Utilities", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Print & Publishing", "5dc586102799a51cc0ff20b0", "ToPublish Funnel", "Type A", "ToPublish Funnel : Print & Publishing", "Media & Entertainment", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Smart Grid", "5dc585f52799a51cc0ff1534", "ToPublish Funnel", "Type A", "ToPublish Funnel : Smart Grid", "Energy and Utilities", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Energy Efficiency", "5dc586412799a51cc0ff333a", "ToPublish Funnel", "Type A", "ToPublish Funnel : Energy Efficiency", "Energy and Utilities", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Energy Storage", "5dc586412799a51cc0ff3346", "ToPublish Funnel", "Type A", "ToPublish Funnel : Energy Storage", "Energy and Utilities", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Mobile Communication", "5dc585e62799a51cc0ff0e74", "ToPublish Funnel", "Type A", "ToPublish Funnel : Mobile Communication", "Consumer Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Auto Retail & Aftersales", "5dc586122799a51cc0ff21c4", "ToPublish Funnel", "Type A", "ToPublish Funnel : Auto Retail & Aftersales", "Automotive", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Auto Tech", "5dc585f02799a51cc0ff1330", "ToPublish Funnel", "Type A", "ToPublish Funnel : Auto Tech", "Automotive", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : E-commerce & Retail", "5dc585ec2799a51cc0ff1150", "ToPublish Funnel", "Type A", "ToPublish Funnel : E-commerce & Retail", "Consumer Goods & Retail", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : E-commerce & Retail", "5dc585ec2799a51cc0ff1150", "ToPublish Funnel", "Type A", "ToPublish Funnel : E-commerce & Retail", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Continuing Education", "5dc5863c2799a51cc0ff31ae", "ToPublish Funnel", "Type A", "ToPublish Funnel : Continuing Education", "Education", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : K-12 Education", "5dc5863c2799a51cc0ff3196", "ToPublish Funnel", "Type A", "ToPublish Funnel : K-12 Education", "Education", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Insurance", "5dc5860f2799a51cc0ff2068", "ToPublish Funnel", "Type A", "ToPublish Funnel : Insurance", "Financial Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Mining Equipment", "5e1c4054878707729fd58fad", "Publishing Funnel", "Type C", "Publishing Funnel : Mining Equipment", "ToPublish Funnel : Mining", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : AR VR", "5dc585dd2799a51cc0ff0a78", "ToPublish Funnel", "Type A", "ToPublish Funnel : AR VR", "Hi-Tech", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : NUI", "5dc585f52799a51cc0ff157c", "ToPublish Funnel", "Type A", "ToPublish Funnel : NUI", "Hi-Tech", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Air Transport", "5dc586312799a51cc0ff2da6", "ToPublish Funnel", "Type A", "ToPublish Funnel : Air Transport", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Road Transport", "5dc586322799a51cc0ff2dca", "ToPublish Funnel", "Type A", "ToPublish Funnel : Road Transport", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Real Estate", "5dc585ec2799a51cc0ff1138", "ToPublish Funnel", "Type A", "ToPublish Funnel : Real Estate", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : IoT", "5dc585e32799a51cc0ff0d24", "ToPublish Funnel", "Type A", "ToPublish Funnel : IoT", "Hi-Tech", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Rail Transport", "5dc586312799a51cc0ff2db2", "ToPublish Funnel", "Type A", "ToPublish Funnel : Rail Transport", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Smart Cars", "5dc585e12799a51cc0ff0c4c", "ToPublish Funnel", "Type A", "ToPublish Funnel : Smart Cars", "Automotive", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Nonprofit", "5dc585f42799a51cc0ff14ec", "ToPublish Funnel", "Type A", "ToPublish Funnel : Nonprofit", "Aerospace Maritime & Defence", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Nonprofit", "5dc585f42799a51cc0ff14ec", "ToPublish Funnel", "Type A", "ToPublish Funnel : Nonprofit", "Automotive", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Nonprofit", "5dc585f42799a51cc0ff14ec", "ToPublish Funnel", "Type A", "ToPublish Funnel : Nonprofit", "Consumer Goods & Retail", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Nonprofit", "5dc585f42799a51cc0ff14ec", "ToPublish Funnel", "Type A", "ToPublish Funnel : Nonprofit", "Financial Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Nonprofit", "5dc585f42799a51cc0ff14ec", "ToPublish Funnel", "Type A", "ToPublish Funnel : Nonprofit", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Nonprofit", "5dc585f42799a51cc0ff14ec", "ToPublish Funnel", "Type A", "ToPublish Funnel : Nonprofit", "Energy and Utilities", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Nonprofit", "5dc585f42799a51cc0ff14ec", "ToPublish Funnel", "Type A", "ToPublish Funnel : Nonprofit", "Chemicals & Materials", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Nonprofit", "5dc585f42799a51cc0ff14ec", "ToPublish Funnel", "Type A", "ToPublish Funnel : Nonprofit", "Consumer Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Nonprofit", "5dc585f42799a51cc0ff14ec", "ToPublish Funnel", "Type A", "ToPublish Funnel : Nonprofit", "Education", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Nonprofit", "5dc585f42799a51cc0ff14ec", "ToPublish Funnel", "Type A", "ToPublish Funnel : Nonprofit", "Healthcare", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Nonprofit", "5dc585f42799a51cc0ff14ec", "ToPublish Funnel", "Type A", "ToPublish Funnel : Nonprofit", "Hi-Tech", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Nonprofit", "5dc585f42799a51cc0ff14ec", "ToPublish Funnel", "Type A", "ToPublish Funnel : Nonprofit", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Nonprofit", "5dc585f42799a51cc0ff14ec", "ToPublish Funnel", "Type A", "ToPublish Funnel : Nonprofit", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Nonprofit", "5dc585f42799a51cc0ff14ec", "ToPublish Funnel", "Type A", "ToPublish Funnel : Nonprofit", "Media & Entertainment", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Nonprofit", "5dc585f42799a51cc0ff14ec", "ToPublish Funnel", "Type A", "ToPublish Funnel : Nonprofit", "IT Infrastructure & Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Nonprofit", "5dc585f42799a51cc0ff14ec", "ToPublish Funnel", "Type A", "ToPublish Funnel : Nonprofit", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Nonprofit", "5dc585f42799a51cc0ff14ec", "ToPublish Funnel", "Type A", "ToPublish Funnel : Nonprofit", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Government", "5dc585ef2799a51cc0ff127c", "ToPublish Funnel", "Type A", "ToPublish Funnel : Government", "Aerospace Maritime & Defence", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Government", "5dc585ef2799a51cc0ff127c", "ToPublish Funnel", "Type A", "ToPublish Funnel : Government", "Automotive", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Government", "5dc585ef2799a51cc0ff127c", "ToPublish Funnel", "Type A", "ToPublish Funnel : Government", "Consumer Goods & Retail", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Government", "5dc585ef2799a51cc0ff127c", "ToPublish Funnel", "Type A", "ToPublish Funnel : Government", "Financial Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Government", "5dc585ef2799a51cc0ff127c", "ToPublish Funnel", "Type A", "ToPublish Funnel : Government", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Government", "5dc585ef2799a51cc0ff127c", "ToPublish Funnel", "Type A", "ToPublish Funnel : Government", "Energy and Utilities", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Government", "5dc585ef2799a51cc0ff127c", "ToPublish Funnel", "Type A", "ToPublish Funnel : Government", "Chemicals & Materials", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Government", "5dc585ef2799a51cc0ff127c", "ToPublish Funnel", "Type A", "ToPublish Funnel : Government", "Consumer Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Government", "5dc585ef2799a51cc0ff127c", "ToPublish Funnel", "Type A", "ToPublish Funnel : Government", "Education", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Government", "5dc585ef2799a51cc0ff127c", "ToPublish Funnel", "Type A", "ToPublish Funnel : Government", "Healthcare", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Government", "5dc585ef2799a51cc0ff127c", "ToPublish Funnel", "Type A", "ToPublish Funnel : Government", "Hi-Tech", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Government", "5dc585ef2799a51cc0ff127c", "ToPublish Funnel", "Type A", "ToPublish Funnel : Government", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Government", "5dc585ef2799a51cc0ff127c", "ToPublish Funnel", "Type A", "ToPublish Funnel : Government", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Government", "5dc585ef2799a51cc0ff127c", "ToPublish Funnel", "Type A", "ToPublish Funnel : Government", "Media & Entertainment", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Government", "5dc585ef2799a51cc0ff127c", "ToPublish Funnel", "Type A", "ToPublish Funnel : Government", "IT Infrastructure & Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Government", "5dc585ef2799a51cc0ff127c", "ToPublish Funnel", "Type A", "ToPublish Funnel : Government", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Government", "5dc585ef2799a51cc0ff127c", "ToPublish Funnel", "Type A", "ToPublish Funnel : Government", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Think Tanks", "5efeec278787075d7aefc1e9", "Publishing Funnel", "Type C", "Publishing Funnel : Think Tanks", "ToPublish Funnel : Government", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Pre-K Education", "628f12f32bab9223930b99cb", "ToPublish Funnel", "Type A", "ToPublish Funnel : Pre-K Education", "Education", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Telecom Infrastructure", "5e49a4fd8787074963803a52", "Publishing Funnel", "Type C", "Publishing Funnel : Telecom Infrastructure", "ToPublish Funnel : Telecom", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Life Sciences Manufacturers", "5dc5865f2799a51cc0ff3d8a", "ToPublish Funnel", "Type A", "ToPublish Funnel : Life Sciences Manufacturers", "Healthcare", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : HR and Freelance Tech", "5dc585dc2799a51cc0ff0a30", "ToPublish Funnel", "Type A", "ToPublish Funnel : HR and Freelance Tech", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Sports", "5dc585e72799a51cc0ff0f1c", "ToPublish Funnel", "Type A", "ToPublish Funnel : Sports", "Consumer Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Crops", "5ebb4c938787076bbdadc2db", "ToPublish Funnel", "Type A", "ToPublish Funnel : Crops", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Gaming", "5dc585f62799a51cc0ff15ac", "ToPublish Funnel", "Type A", "ToPublish Funnel : Gaming", "Media & Entertainment", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Events Management", "5dc585f42799a51cc0ff1504", "ToPublish Funnel", "Type A", "ToPublish Funnel : Events Management", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Events Management", "5dc585f42799a51cc0ff1504", "ToPublish Funnel", "Type A", "ToPublish Funnel : Events Management", "Consumer Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Events Management", "5dc585f42799a51cc0ff1504", "ToPublish Funnel", "Type A", "ToPublish Funnel : Events Management", "Media & Entertainment", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : GRC", "5dc585eb2799a51cc0ff10d8", "ToPublish Funnel", "Type A", "ToPublish Funnel : GRC", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Semiconductors and Electronics", "5dc585e62799a51cc0ff0e80", "ToPublish Funnel", "Type A", "ToPublish Funnel : Semiconductors and Electronics", "Hi-Tech", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Pet Services", "5ea7f42f8787073a9e71ebf3", "ToPublish Funnel", "Type C", "ToPublish Funnel : Pet Services", "Consumer Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Waste & Water Management", "5dc586022799a51cc0ff1aa4", "ToPublish Funnel", "Type A", "ToPublish Funnel : Waste & Water Management", "Energy and Utilities", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Audio", "5f15334e87870729b7aa9622", "ToPublish Funnel", "Type A", "ToPublish Funnel : Audio", "Hi-Tech", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Open Source", "5dc586112799a51cc0ff211c", "ToPublish Funnel", "Type A", "ToPublish Funnel : Open Source", "IT Infrastructure & Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Higher Education", "5dc5863c2799a51cc0ff31a2", "ToPublish Funnel", "Type A", "ToPublish Funnel : Higher Education", "Education", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Food", "628f309c2bab9223930c5e4f", "ToPublish Funnel", "Type A", "ToPublish Funnel : Food", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Social Platforms", "5dc585e62799a51cc0ff0e68", "ToPublish Funnel", "Type A", "ToPublish Funnel : Social Platforms", "Media & Entertainment", "CENTRAL FUNNEL", "SR", ""],
    ["Aerospace Maritime & Defence", "5dc585f32799a51cc0ff1474", "Industry Funnel", "Regular", "Aerospace Maritime & Defence", "Automotive", "CENTRAL FUNNEL", "Discovery", "13"],
    ["Aerospace Maritime & Defence", "5dc585f32799a51cc0ff1474", "Industry Funnel", "Regular", "Aerospace Maritime & Defence", "Consumer Goods & Retail", "CENTRAL FUNNEL", "Discovery", "13"],
    ["Aerospace Maritime & Defence", "5dc585f32799a51cc0ff1474", "Industry Funnel", "Regular", "Aerospace Maritime & Defence", "Financial Services", "CENTRAL FUNNEL", "Discovery", "13"],
    ["Aerospace Maritime & Defence", "5dc585f32799a51cc0ff1474", "Industry Funnel", "Regular", "Aerospace Maritime & Defence", "Business Services", "CENTRAL FUNNEL", "Discovery", "13"],
    ["Aerospace Maritime & Defence", "5dc585f32799a51cc0ff1474", "Industry Funnel", "Regular", "Aerospace Maritime & Defence", "Energy and Utilities", "CENTRAL FUNNEL", "Discovery", "13"],
    ["Aerospace Maritime & Defence", "5dc585f32799a51cc0ff1474", "Industry Funnel", "Regular", "Aerospace Maritime & Defence", "Chemicals & Materials", "CENTRAL FUNNEL", "Discovery", "13"],
    ["Aerospace Maritime & Defence", "5dc585f32799a51cc0ff1474", "Industry Funnel", "Regular", "Aerospace Maritime & Defence", "Consumer Services", "CENTRAL FUNNEL", "Discovery", "13"],
    ["Aerospace Maritime & Defence", "5dc585f32799a51cc0ff1474", "Industry Funnel", "Regular", "Aerospace Maritime & Defence", "Education", "CENTRAL FUNNEL", "Discovery", "13"],
    ["Aerospace Maritime & Defence", "5dc585f32799a51cc0ff1474", "Industry Funnel", "Regular", "Aerospace Maritime & Defence", "Healthcare", "CENTRAL FUNNEL", "Discovery", "13"],
    ["Aerospace Maritime & Defence", "5dc585f32799a51cc0ff1474", "Industry Funnel", "Regular", "Aerospace Maritime & Defence", "Hi-Tech", "CENTRAL FUNNEL", "Discovery", "13"],
    ["Aerospace Maritime & Defence", "5dc585f32799a51cc0ff1474", "Industry Funnel", "Regular", "Aerospace Maritime & Defence", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "Discovery", "13"],
    ["Aerospace Maritime & Defence", "5dc585f32799a51cc0ff1474", "Industry Funnel", "Regular", "Aerospace Maritime & Defence", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "Discovery", "13"],
    ["Aerospace Maritime & Defence", "5dc585f32799a51cc0ff1474", "Industry Funnel", "Regular", "Aerospace Maritime & Defence", "Media & Entertainment", "CENTRAL FUNNEL", "Discovery", "13"],
    ["Aerospace Maritime & Defence", "5dc585f32799a51cc0ff1474", "Industry Funnel", "Regular", "Aerospace Maritime & Defence", "IT Infrastructure & Services", "CENTRAL FUNNEL", "Discovery", "13"],
    ["Aerospace Maritime & Defence", "5dc585f32799a51cc0ff1474", "Industry Funnel", "Regular", "Aerospace Maritime & Defence", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "Discovery", "13"],
    ["Aerospace Maritime & Defence", "5dc585f32799a51cc0ff1474", "Industry Funnel", "Regular", "Aerospace Maritime & Defence", "Real Estate and Construction", "CENTRAL FUNNEL", "Discovery", "13"],
    ["Automotive", "5dc585f22799a51cc0ff13fc", "Industry Funnel", "Regular", "Automotive", "Aerospace Maritime & Defence", "CENTRAL FUNNEL", "Discovery", "14"],
    ["Automotive", "5dc585f22799a51cc0ff13fc", "Industry Funnel", "Regular", "Automotive", "Consumer Goods & Retail", "CENTRAL FUNNEL", "Discovery", "14"],
    ["Automotive", "5dc585f22799a51cc0ff13fc", "Industry Funnel", "Regular", "Automotive", "Financial Services", "CENTRAL FUNNEL", "Discovery", "14"],
    ["Automotive", "5dc585f22799a51cc0ff13fc", "Industry Funnel", "Regular", "Automotive", "Business Services", "CENTRAL FUNNEL", "Discovery", "14"],
    ["Automotive", "5dc585f22799a51cc0ff13fc", "Industry Funnel", "Regular", "Automotive", "Energy and Utilities", "CENTRAL FUNNEL", "Discovery", "14"],
    ["Automotive", "5dc585f22799a51cc0ff13fc", "Industry Funnel", "Regular", "Automotive", "Chemicals & Materials", "CENTRAL FUNNEL", "Discovery", "14"],
    ["Automotive", "5dc585f22799a51cc0ff13fc", "Industry Funnel", "Regular", "Automotive", "Consumer Services", "CENTRAL FUNNEL", "Discovery", "14"],
    ["Automotive", "5dc585f22799a51cc0ff13fc", "Industry Funnel", "Regular", "Automotive", "Education", "CENTRAL FUNNEL", "Discovery", "14"],
    ["Automotive", "5dc585f22799a51cc0ff13fc", "Industry Funnel", "Regular", "Automotive", "Healthcare", "CENTRAL FUNNEL", "Discovery", "14"],
    ["Automotive", "5dc585f22799a51cc0ff13fc", "Industry Funnel", "Regular", "Automotive", "Hi-Tech", "CENTRAL FUNNEL", "Discovery", "14"],
    ["Automotive", "5dc585f22799a51cc0ff13fc", "Industry Funnel", "Regular", "Automotive", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "Discovery", "14"],
    ["Automotive", "5dc585f22799a51cc0ff13fc", "Industry Funnel", "Regular", "Automotive", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "Discovery", "14"],
    ["Automotive", "5dc585f22799a51cc0ff13fc", "Industry Funnel", "Regular", "Automotive", "Media & Entertainment", "CENTRAL FUNNEL", "Discovery", "14"],
    ["Automotive", "5dc585f22799a51cc0ff13fc", "Industry Funnel", "Regular", "Automotive", "IT Infrastructure & Services", "CENTRAL FUNNEL", "Discovery", "14"],
    ["Automotive", "5dc585f22799a51cc0ff13fc", "Industry Funnel", "Regular", "Automotive", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "Discovery", "14"],
    ["Automotive", "5dc585f22799a51cc0ff13fc", "Industry Funnel", "Regular", "Automotive", "Real Estate and Construction", "CENTRAL FUNNEL", "Discovery", "14"],
    ["Consumer Goods & Retail", "5dc585f32799a51cc0ff1444", "Industry Funnel", "Regular", "Consumer Goods & Retail", "Aerospace Maritime & Defence", "CENTRAL FUNNEL", "Discovery", "2"],
    ["Consumer Goods & Retail", "5dc585f32799a51cc0ff1444", "Industry Funnel", "Regular", "Consumer Goods & Retail", "Automotive", "CENTRAL FUNNEL", "Discovery", "2"],
    ["Consumer Goods & Retail", "5dc585f32799a51cc0ff1444", "Industry Funnel", "Regular", "Consumer Goods & Retail", "Financial Services", "CENTRAL FUNNEL", "Discovery", "2"],
    ["Consumer Goods & Retail", "5dc585f32799a51cc0ff1444", "Industry Funnel", "Regular", "Consumer Goods & Retail", "Business Services", "CENTRAL FUNNEL", "Discovery", "2"],
    ["Consumer Goods & Retail", "5dc585f32799a51cc0ff1444", "Industry Funnel", "Regular", "Consumer Goods & Retail", "Energy and Utilities", "CENTRAL FUNNEL", "Discovery", "2"],
    ["Consumer Goods & Retail", "5dc585f32799a51cc0ff1444", "Industry Funnel", "Regular", "Consumer Goods & Retail", "Chemicals & Materials", "CENTRAL FUNNEL", "Discovery", "2"],
    ["Consumer Goods & Retail", "5dc585f32799a51cc0ff1444", "Industry Funnel", "Regular", "Consumer Goods & Retail", "Consumer Services", "CENTRAL FUNNEL", "Discovery", "2"],
    ["Consumer Goods & Retail", "5dc585f32799a51cc0ff1444", "Industry Funnel", "Regular", "Consumer Goods & Retail", "Education", "CENTRAL FUNNEL", "Discovery", "2"],
    ["Consumer Goods & Retail", "5dc585f32799a51cc0ff1444", "Industry Funnel", "Regular", "Consumer Goods & Retail", "Healthcare", "CENTRAL FUNNEL", "Discovery", "2"],
    ["Consumer Goods & Retail", "5dc585f32799a51cc0ff1444", "Industry Funnel", "Regular", "Consumer Goods & Retail", "Hi-Tech", "CENTRAL FUNNEL", "Discovery", "2"],
    ["Consumer Goods & Retail", "5dc585f32799a51cc0ff1444", "Industry Funnel", "Regular", "Consumer Goods & Retail", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "Discovery", "2"],
    ["Consumer Goods & Retail", "5dc585f32799a51cc0ff1444", "Industry Funnel", "Regular", "Consumer Goods & Retail", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "Discovery", "2"],
    ["Consumer Goods & Retail", "5dc585f32799a51cc0ff1444", "Industry Funnel", "Regular", "Consumer Goods & Retail", "Media & Entertainment", "CENTRAL FUNNEL", "Discovery", "2"],
    ["Consumer Goods & Retail", "5dc585f32799a51cc0ff1444", "Industry Funnel", "Regular", "Consumer Goods & Retail", "IT Infrastructure & Services", "CENTRAL FUNNEL", "Discovery", "2"],
    ["Consumer Goods & Retail", "5dc585f32799a51cc0ff1444", "Industry Funnel", "Regular", "Consumer Goods & Retail", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "Discovery", "2"],
    ["Consumer Goods & Retail", "5dc585f32799a51cc0ff1444", "Industry Funnel", "Regular", "Consumer Goods & Retail", "Real Estate and Construction", "CENTRAL FUNNEL", "Discovery", "2"],
    ["Financial Services", "5dc585f22799a51cc0ff13cc", "Industry Funnel", "Regular", "Financial Services", "Aerospace Maritime & Defence", "CENTRAL FUNNEL", "Discovery", "7"],
    ["Financial Services", "5dc585f22799a51cc0ff13cc", "Industry Funnel", "Regular", "Financial Services", "Automotive", "CENTRAL FUNNEL", "Discovery", "7"],
    ["Financial Services", "5dc585f22799a51cc0ff13cc", "Industry Funnel", "Regular", "Financial Services", "Consumer Goods & Retail", "CENTRAL FUNNEL", "Discovery", "7"],
    ["Financial Services", "5dc585f22799a51cc0ff13cc", "Industry Funnel", "Regular", "Financial Services", "Business Services", "CENTRAL FUNNEL", "Discovery", "7"],
    ["Financial Services", "5dc585f22799a51cc0ff13cc", "Industry Funnel", "Regular", "Financial Services", "Energy and Utilities", "CENTRAL FUNNEL", "Discovery", "7"],
    ["Financial Services", "5dc585f22799a51cc0ff13cc", "Industry Funnel", "Regular", "Financial Services", "Chemicals & Materials", "CENTRAL FUNNEL", "Discovery", "7"],
    ["Financial Services", "5dc585f22799a51cc0ff13cc", "Industry Funnel", "Regular", "Financial Services", "Consumer Services", "CENTRAL FUNNEL", "Discovery", "7"],
    ["Financial Services", "5dc585f22799a51cc0ff13cc", "Industry Funnel", "Regular", "Financial Services", "Education", "CENTRAL FUNNEL", "Discovery", "7"],
    ["Financial Services", "5dc585f22799a51cc0ff13cc", "Industry Funnel", "Regular", "Financial Services", "Healthcare", "CENTRAL FUNNEL", "Discovery", "7"],
    ["Financial Services", "5dc585f22799a51cc0ff13cc", "Industry Funnel", "Regular", "Financial Services", "Hi-Tech", "CENTRAL FUNNEL", "Discovery", "7"],
    ["Financial Services", "5dc585f22799a51cc0ff13cc", "Industry Funnel", "Regular", "Financial Services", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "Discovery", "7"],
    ["Financial Services", "5dc585f22799a51cc0ff13cc", "Industry Funnel", "Regular", "Financial Services", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "Discovery", "7"],
    ["Financial Services", "5dc585f22799a51cc0ff13cc", "Industry Funnel", "Regular", "Financial Services", "Media & Entertainment", "CENTRAL FUNNEL", "Discovery", "7"],
    ["Financial Services", "5dc585f22799a51cc0ff13cc", "Industry Funnel", "Regular", "Financial Services", "IT Infrastructure & Services", "CENTRAL FUNNEL", "Discovery", "7"],
    ["Financial Services", "5dc585f22799a51cc0ff13cc", "Industry Funnel", "Regular", "Financial Services", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "Discovery", "7"],
    ["Financial Services", "5dc585f22799a51cc0ff13cc", "Industry Funnel", "Regular", "Financial Services", "Real Estate and Construction", "CENTRAL FUNNEL", "Discovery", "7"],
    ["Business Services", "5dc5860e2799a51cc0ff2008", "Industry Funnel", "Regular", "Business Services", "Aerospace Maritime & Defence", "CENTRAL FUNNEL", "Discovery", "1"],
    ["Business Services", "5dc5860e2799a51cc0ff2008", "Industry Funnel", "Regular", "Business Services", "Automotive", "CENTRAL FUNNEL", "Discovery", "1"],
    ["Business Services", "5dc5860e2799a51cc0ff2008", "Industry Funnel", "Regular", "Business Services", "Consumer Goods & Retail", "CENTRAL FUNNEL", "Discovery", "1"],
    ["Business Services", "5dc5860e2799a51cc0ff2008", "Industry Funnel", "Regular", "Business Services", "Financial Services", "CENTRAL FUNNEL", "Discovery", "1"],
    ["Business Services", "5dc5860e2799a51cc0ff2008", "Industry Funnel", "Regular", "Business Services", "Energy and Utilities", "CENTRAL FUNNEL", "Discovery", "1"],
    ["Business Services", "5dc5860e2799a51cc0ff2008", "Industry Funnel", "Regular", "Business Services", "Chemicals & Materials", "CENTRAL FUNNEL", "Discovery", "1"],
    ["Business Services", "5dc5860e2799a51cc0ff2008", "Industry Funnel", "Regular", "Business Services", "Consumer Services", "CENTRAL FUNNEL", "Discovery", "1"],
    ["Business Services", "5dc5860e2799a51cc0ff2008", "Industry Funnel", "Regular", "Business Services", "Education", "CENTRAL FUNNEL", "Discovery", "1"],
    ["Business Services", "5dc5860e2799a51cc0ff2008", "Industry Funnel", "Regular", "Business Services", "Healthcare", "CENTRAL FUNNEL", "Discovery", "1"],
    ["Business Services", "5dc5860e2799a51cc0ff2008", "Industry Funnel", "Regular", "Business Services", "Hi-Tech", "CENTRAL FUNNEL", "Discovery", "1"],
    ["Business Services", "5dc5860e2799a51cc0ff2008", "Industry Funnel", "Regular", "Business Services", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "Discovery", "1"],
    ["Business Services", "5dc5860e2799a51cc0ff2008", "Industry Funnel", "Regular", "Business Services", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "Discovery", "1"],
    ["Business Services", "5dc5860e2799a51cc0ff2008", "Industry Funnel", "Regular", "Business Services", "Media & Entertainment", "CENTRAL FUNNEL", "Discovery", "1"],
    ["Business Services", "5dc5860e2799a51cc0ff2008", "Industry Funnel", "Regular", "Business Services", "IT Infrastructure & Services", "CENTRAL FUNNEL", "Discovery", "1"],
    ["Business Services", "5dc5860e2799a51cc0ff2008", "Industry Funnel", "Regular", "Business Services", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "Discovery", "1"],
    ["Business Services", "5dc5860e2799a51cc0ff2008", "Industry Funnel", "Regular", "Business Services", "Real Estate and Construction", "CENTRAL FUNNEL", "Discovery", "1"],
    ["Energy and Utilities", "5dc585f22799a51cc0ff13d8", "Industry Funnel", "Regular", "Energy and Utilities", "Aerospace Maritime & Defence", "CENTRAL FUNNEL", "Discovery", "15"],
    ["Energy and Utilities", "5dc585f22799a51cc0ff13d8", "Industry Funnel", "Regular", "Energy and Utilities", "Automotive", "CENTRAL FUNNEL", "Discovery", "15"],
    ["Energy and Utilities", "5dc585f22799a51cc0ff13d8", "Industry Funnel", "Regular", "Energy and Utilities", "Consumer Goods & Retail", "CENTRAL FUNNEL", "Discovery", "15"],
    ["Energy and Utilities", "5dc585f22799a51cc0ff13d8", "Industry Funnel", "Regular", "Energy and Utilities", "Financial Services", "CENTRAL FUNNEL", "Discovery", "15"],
    ["Energy and Utilities", "5dc585f22799a51cc0ff13d8", "Industry Funnel", "Regular", "Energy and Utilities", "Business Services", "CENTRAL FUNNEL", "Discovery", "15"],
    ["Energy and Utilities", "5dc585f22799a51cc0ff13d8", "Industry Funnel", "Regular", "Energy and Utilities", "Chemicals & Materials", "CENTRAL FUNNEL", "Discovery", "15"],
    ["Energy and Utilities", "5dc585f22799a51cc0ff13d8", "Industry Funnel", "Regular", "Energy and Utilities", "Consumer Services", "CENTRAL FUNNEL", "Discovery", "15"],
    ["Energy and Utilities", "5dc585f22799a51cc0ff13d8", "Industry Funnel", "Regular", "Energy and Utilities", "Education", "CENTRAL FUNNEL", "Discovery", "15"],
    ["Energy and Utilities", "5dc585f22799a51cc0ff13d8", "Industry Funnel", "Regular", "Energy and Utilities", "Healthcare", "CENTRAL FUNNEL", "Discovery", "15"],
    ["Energy and Utilities", "5dc585f22799a51cc0ff13d8", "Industry Funnel", "Regular", "Energy and Utilities", "Hi-Tech", "CENTRAL FUNNEL", "Discovery", "15"],
    ["Energy and Utilities", "5dc585f22799a51cc0ff13d8", "Industry Funnel", "Regular", "Energy and Utilities", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "Discovery", "15"],
    ["Energy and Utilities", "5dc585f22799a51cc0ff13d8", "Industry Funnel", "Regular", "Energy and Utilities", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "Discovery", "15"],
    ["Energy and Utilities", "5dc585f22799a51cc0ff13d8", "Industry Funnel", "Regular", "Energy and Utilities", "Media & Entertainment", "CENTRAL FUNNEL", "Discovery", "15"],
    ["Energy and Utilities", "5dc585f22799a51cc0ff13d8", "Industry Funnel", "Regular", "Energy and Utilities", "IT Infrastructure & Services", "CENTRAL FUNNEL", "Discovery", "15"],
    ["Energy and Utilities", "5dc585f22799a51cc0ff13d8", "Industry Funnel", "Regular", "Energy and Utilities", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "Discovery", "15"],
    ["Energy and Utilities", "5dc585f22799a51cc0ff13d8", "Industry Funnel", "Regular", "Energy and Utilities", "Real Estate and Construction", "CENTRAL FUNNEL", "Discovery", "15"],
    ["Chemicals & Materials", "5dc585f32799a51cc0ff1480", "Industry Funnel", "Regular", "Chemicals & Materials", "Aerospace Maritime & Defence", "CENTRAL FUNNEL", "Discovery", "4"],
    ["Chemicals & Materials", "5dc585f32799a51cc0ff1480", "Industry Funnel", "Regular", "Chemicals & Materials", "Automotive", "CENTRAL FUNNEL", "Discovery", "4"],
    ["Chemicals & Materials", "5dc585f32799a51cc0ff1480", "Industry Funnel", "Regular", "Chemicals & Materials", "Consumer Goods & Retail", "CENTRAL FUNNEL", "Discovery", "4"],
    ["Chemicals & Materials", "5dc585f32799a51cc0ff1480", "Industry Funnel", "Regular", "Chemicals & Materials", "Financial Services", "CENTRAL FUNNEL", "Discovery", "4"],
    ["Chemicals & Materials", "5dc585f32799a51cc0ff1480", "Industry Funnel", "Regular", "Chemicals & Materials", "Business Services", "CENTRAL FUNNEL", "Discovery", "4"],
    ["Chemicals & Materials", "5dc585f32799a51cc0ff1480", "Industry Funnel", "Regular", "Chemicals & Materials", "Energy and Utilities", "CENTRAL FUNNEL", "Discovery", "4"],
    ["Chemicals & Materials", "5dc585f32799a51cc0ff1480", "Industry Funnel", "Regular", "Chemicals & Materials", "Consumer Services", "CENTRAL FUNNEL", "Discovery", "4"],
    ["Chemicals & Materials", "5dc585f32799a51cc0ff1480", "Industry Funnel", "Regular", "Chemicals & Materials", "Education", "CENTRAL FUNNEL", "Discovery", "4"],
    ["Chemicals & Materials", "5dc585f32799a51cc0ff1480", "Industry Funnel", "Regular", "Chemicals & Materials", "Healthcare", "CENTRAL FUNNEL", "Discovery", "4"],
    ["Chemicals & Materials", "5dc585f32799a51cc0ff1480", "Industry Funnel", "Regular", "Chemicals & Materials", "Hi-Tech", "CENTRAL FUNNEL", "Discovery", "4"],
    ["Chemicals & Materials", "5dc585f32799a51cc0ff1480", "Industry Funnel", "Regular", "Chemicals & Materials", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "Discovery", "4"],
    ["Chemicals & Materials", "5dc585f32799a51cc0ff1480", "Industry Funnel", "Regular", "Chemicals & Materials", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "Discovery", "4"],
    ["Chemicals & Materials", "5dc585f32799a51cc0ff1480", "Industry Funnel", "Regular", "Chemicals & Materials", "Media & Entertainment", "CENTRAL FUNNEL", "Discovery", "4"],
    ["Chemicals & Materials", "5dc585f32799a51cc0ff1480", "Industry Funnel", "Regular", "Chemicals & Materials", "IT Infrastructure & Services", "CENTRAL FUNNEL", "Discovery", "4"],
    ["Chemicals & Materials", "5dc585f32799a51cc0ff1480", "Industry Funnel", "Regular", "Chemicals & Materials", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "Discovery", "4"],
    ["Chemicals & Materials", "5dc585f32799a51cc0ff1480", "Industry Funnel", "Regular", "Chemicals & Materials", "Real Estate and Construction", "CENTRAL FUNNEL", "Discovery", "4"],
    ["Consumer Services", "5dc5860e2799a51cc0ff1ffc", "Industry Funnel", "Regular", "Consumer Services", "Aerospace Maritime & Defence", "CENTRAL FUNNEL", "Discovery", "3"],
    ["Consumer Services", "5dc5860e2799a51cc0ff1ffc", "Industry Funnel", "Regular", "Consumer Services", "Automotive", "CENTRAL FUNNEL", "Discovery", "3"],
    ["Consumer Services", "5dc5860e2799a51cc0ff1ffc", "Industry Funnel", "Regular", "Consumer Services", "Consumer Goods & Retail", "CENTRAL FUNNEL", "Discovery", "3"],
    ["Consumer Services", "5dc5860e2799a51cc0ff1ffc", "Industry Funnel", "Regular", "Consumer Services", "Financial Services", "CENTRAL FUNNEL", "Discovery", "3"],
    ["Consumer Services", "5dc5860e2799a51cc0ff1ffc", "Industry Funnel", "Regular", "Consumer Services", "Business Services", "CENTRAL FUNNEL", "Discovery", "3"],
    ["Consumer Services", "5dc5860e2799a51cc0ff1ffc", "Industry Funnel", "Regular", "Consumer Services", "Energy and Utilities", "CENTRAL FUNNEL", "Discovery", "3"],
    ["Consumer Services", "5dc5860e2799a51cc0ff1ffc", "Industry Funnel", "Regular", "Consumer Services", "Chemicals & Materials", "CENTRAL FUNNEL", "Discovery", "3"],
    ["Consumer Services", "5dc5860e2799a51cc0ff1ffc", "Industry Funnel", "Regular", "Consumer Services", "Education", "CENTRAL FUNNEL", "Discovery", "3"],
    ["Consumer Services", "5dc5860e2799a51cc0ff1ffc", "Industry Funnel", "Regular", "Consumer Services", "Healthcare", "CENTRAL FUNNEL", "Discovery", "3"],
    ["Consumer Services", "5dc5860e2799a51cc0ff1ffc", "Industry Funnel", "Regular", "Consumer Services", "Hi-Tech", "CENTRAL FUNNEL", "Discovery", "3"],
    ["Consumer Services", "5dc5860e2799a51cc0ff1ffc", "Industry Funnel", "Regular", "Consumer Services", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "Discovery", "3"],
    ["Consumer Services", "5dc5860e2799a51cc0ff1ffc", "Industry Funnel", "Regular", "Consumer Services", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "Discovery", "3"],
    ["Consumer Services", "5dc5860e2799a51cc0ff1ffc", "Industry Funnel", "Regular", "Consumer Services", "Media & Entertainment", "CENTRAL FUNNEL", "Discovery", "3"],
    ["Consumer Services", "5dc5860e2799a51cc0ff1ffc", "Industry Funnel", "Regular", "Consumer Services", "IT Infrastructure & Services", "CENTRAL FUNNEL", "Discovery", "3"],
    ["Consumer Services", "5dc5860e2799a51cc0ff1ffc", "Industry Funnel", "Regular", "Consumer Services", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "Discovery", "3"],
    ["Consumer Services", "5dc5860e2799a51cc0ff1ffc", "Industry Funnel", "Regular", "Consumer Services", "Real Estate and Construction", "CENTRAL FUNNEL", "Discovery", "3"],
    ["Education", "5dc585f22799a51cc0ff13e4", "Industry Funnel", "Regular", "Education", "Aerospace Maritime & Defence", "CENTRAL FUNNEL", "Discovery", "5"],
    ["Education", "5dc585f22799a51cc0ff13e4", "Industry Funnel", "Regular", "Education", "Automotive", "CENTRAL FUNNEL", "Discovery", "5"],
    ["Education", "5dc585f22799a51cc0ff13e4", "Industry Funnel", "Regular", "Education", "Consumer Goods & Retail", "CENTRAL FUNNEL", "Discovery", "5"],
    ["Education", "5dc585f22799a51cc0ff13e4", "Industry Funnel", "Regular", "Education", "Financial Services", "CENTRAL FUNNEL", "Discovery", "5"],
    ["Education", "5dc585f22799a51cc0ff13e4", "Industry Funnel", "Regular", "Education", "Business Services", "CENTRAL FUNNEL", "Discovery", "5"],
    ["Education", "5dc585f22799a51cc0ff13e4", "Industry Funnel", "Regular", "Education", "Energy and Utilities", "CENTRAL FUNNEL", "Discovery", "5"],
    ["Education", "5dc585f22799a51cc0ff13e4", "Industry Funnel", "Regular", "Education", "Chemicals & Materials", "CENTRAL FUNNEL", "Discovery", "5"],
    ["Education", "5dc585f22799a51cc0ff13e4", "Industry Funnel", "Regular", "Education", "Consumer Services", "CENTRAL FUNNEL", "Discovery", "5"],
    ["Education", "5dc585f22799a51cc0ff13e4", "Industry Funnel", "Regular", "Education", "Healthcare", "CENTRAL FUNNEL", "Discovery", "5"],
    ["Education", "5dc585f22799a51cc0ff13e4", "Industry Funnel", "Regular", "Education", "Hi-Tech", "CENTRAL FUNNEL", "Discovery", "5"],
    ["Education", "5dc585f22799a51cc0ff13e4", "Industry Funnel", "Regular", "Education", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "Discovery", "5"],
    ["Education", "5dc585f22799a51cc0ff13e4", "Industry Funnel", "Regular", "Education", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "Discovery", "5"],
    ["Education", "5dc585f22799a51cc0ff13e4", "Industry Funnel", "Regular", "Education", "Media & Entertainment", "CENTRAL FUNNEL", "Discovery", "5"],
    ["Education", "5dc585f22799a51cc0ff13e4", "Industry Funnel", "Regular", "Education", "IT Infrastructure & Services", "CENTRAL FUNNEL", "Discovery", "5"],
    ["Education", "5dc585f22799a51cc0ff13e4", "Industry Funnel", "Regular", "Education", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "Discovery", "5"],
    ["Education", "5dc585f22799a51cc0ff13e4", "Industry Funnel", "Regular", "Education", "Real Estate and Construction", "CENTRAL FUNNEL", "Discovery", "5"],
    ["Healthcare", "5dc585f22799a51cc0ff13c0", "Industry Funnel", "Regular", "Healthcare", "Aerospace Maritime & Defence", "CENTRAL FUNNEL", "Discovery", "8"],
    ["Healthcare", "5dc585f22799a51cc0ff13c0", "Industry Funnel", "Regular", "Healthcare", "Automotive", "CENTRAL FUNNEL", "Discovery", "8"],
    ["Healthcare", "5dc585f22799a51cc0ff13c0", "Industry Funnel", "Regular", "Healthcare", "Consumer Goods & Retail", "CENTRAL FUNNEL", "Discovery", "8"],
    ["Healthcare", "5dc585f22799a51cc0ff13c0", "Industry Funnel", "Regular", "Healthcare", "Financial Services", "CENTRAL FUNNEL", "Discovery", "8"],
    ["Healthcare", "5dc585f22799a51cc0ff13c0", "Industry Funnel", "Regular", "Healthcare", "Business Services", "CENTRAL FUNNEL", "Discovery", "8"],
    ["Healthcare", "5dc585f22799a51cc0ff13c0", "Industry Funnel", "Regular", "Healthcare", "Energy and Utilities", "CENTRAL FUNNEL", "Discovery", "8"],
    ["Healthcare", "5dc585f22799a51cc0ff13c0", "Industry Funnel", "Regular", "Healthcare", "Chemicals & Materials", "CENTRAL FUNNEL", "Discovery", "8"],
    ["Healthcare", "5dc585f22799a51cc0ff13c0", "Industry Funnel", "Regular", "Healthcare", "Consumer Services", "CENTRAL FUNNEL", "Discovery", "8"],
    ["Healthcare", "5dc585f22799a51cc0ff13c0", "Industry Funnel", "Regular", "Healthcare", "Education", "CENTRAL FUNNEL", "Discovery", "8"],
    ["Healthcare", "5dc585f22799a51cc0ff13c0", "Industry Funnel", "Regular", "Healthcare", "Hi-Tech", "CENTRAL FUNNEL", "Discovery", "8"],
    ["Healthcare", "5dc585f22799a51cc0ff13c0", "Industry Funnel", "Regular", "Healthcare", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "Discovery", "8"],
    ["Healthcare", "5dc585f22799a51cc0ff13c0", "Industry Funnel", "Regular", "Healthcare", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "Discovery", "8"],
    ["Healthcare", "5dc585f22799a51cc0ff13c0", "Industry Funnel", "Regular", "Healthcare", "Media & Entertainment", "CENTRAL FUNNEL", "Discovery", "8"],
    ["Healthcare", "5dc585f22799a51cc0ff13c0", "Industry Funnel", "Regular", "Healthcare", "IT Infrastructure & Services", "CENTRAL FUNNEL", "Discovery", "8"],
    ["Healthcare", "5dc585f22799a51cc0ff13c0", "Industry Funnel", "Regular", "Healthcare", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "Discovery", "8"],
    ["Healthcare", "5dc585f22799a51cc0ff13c0", "Industry Funnel", "Regular", "Healthcare", "Real Estate and Construction", "CENTRAL FUNNEL", "Discovery", "8"],
    ["Hi-Tech", "5dc586132799a51cc0ff21f4", "Industry Funnel", "Regular", "Hi-Tech", "Aerospace Maritime & Defence", "CENTRAL FUNNEL", "Discovery", "17"],
    ["Hi-Tech", "5dc586132799a51cc0ff21f4", "Industry Funnel", "Regular", "Hi-Tech", "Automotive", "CENTRAL FUNNEL", "Discovery", "17"],
    ["Hi-Tech", "5dc586132799a51cc0ff21f4", "Industry Funnel", "Regular", "Hi-Tech", "Consumer Goods & Retail", "CENTRAL FUNNEL", "Discovery", "17"],
    ["Hi-Tech", "5dc586132799a51cc0ff21f4", "Industry Funnel", "Regular", "Hi-Tech", "Financial Services", "CENTRAL FUNNEL", "Discovery", "17"],
    ["Hi-Tech", "5dc586132799a51cc0ff21f4", "Industry Funnel", "Regular", "Hi-Tech", "Business Services", "CENTRAL FUNNEL", "Discovery", "17"],
    ["Hi-Tech", "5dc586132799a51cc0ff21f4", "Industry Funnel", "Regular", "Hi-Tech", "Energy and Utilities", "CENTRAL FUNNEL", "Discovery", "17"],
    ["Hi-Tech", "5dc586132799a51cc0ff21f4", "Industry Funnel", "Regular", "Hi-Tech", "Chemicals & Materials", "CENTRAL FUNNEL", "Discovery", "17"],
    ["Hi-Tech", "5dc586132799a51cc0ff21f4", "Industry Funnel", "Regular", "Hi-Tech", "Consumer Services", "CENTRAL FUNNEL", "Discovery", "17"],
    ["Hi-Tech", "5dc586132799a51cc0ff21f4", "Industry Funnel", "Regular", "Hi-Tech", "Education", "CENTRAL FUNNEL", "Discovery", "17"],
    ["Hi-Tech", "5dc586132799a51cc0ff21f4", "Industry Funnel", "Regular", "Hi-Tech", "Healthcare", "CENTRAL FUNNEL", "Discovery", "17"],
    ["Hi-Tech", "5dc586132799a51cc0ff21f4", "Industry Funnel", "Regular", "Hi-Tech", "Healthcare", "CENTRAL FUNNEL", "Discovery", "17"],
    ["Hi-Tech", "5dc586132799a51cc0ff21f4", "Industry Funnel", "Regular", "Hi-Tech", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "Discovery", "17"],
    ["Hi-Tech", "5dc586132799a51cc0ff21f4", "Industry Funnel", "Regular", "Hi-Tech", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "Discovery", "17"],
    ["Hi-Tech", "5dc586132799a51cc0ff21f4", "Industry Funnel", "Regular", "Hi-Tech", "Media & Entertainment", "CENTRAL FUNNEL", "Discovery", "17"],
    ["Hi-Tech", "5dc586132799a51cc0ff21f4", "Industry Funnel", "Regular", "Hi-Tech", "IT Infrastructure & Services", "CENTRAL FUNNEL", "Discovery", "17"],
    ["Hi-Tech", "5dc586132799a51cc0ff21f4", "Industry Funnel", "Regular", "Hi-Tech", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "Discovery", "17"],
    ["Hi-Tech", "5dc586132799a51cc0ff21f4", "Industry Funnel", "Regular", "Hi-Tech", "Real Estate and Construction", "CENTRAL FUNNEL", "Discovery", "17"],
    ["Food Agriculture Fishing and Forestry", "5dc585f22799a51cc0ff1408", "Industry Funnel", "Regular", "Food Agriculture Fishing and Forestry", "Aerospace Maritime & Defence", "CENTRAL FUNNEL", "Discovery", "6"],
    ["Food Agriculture Fishing and Forestry", "5dc585f22799a51cc0ff1408", "Industry Funnel", "Regular", "Food Agriculture Fishing and Forestry", "Automotive", "CENTRAL FUNNEL", "Discovery", "6"],
    ["Food Agriculture Fishing and Forestry", "5dc585f22799a51cc0ff1408", "Industry Funnel", "Regular", "Food Agriculture Fishing and Forestry", "Consumer Goods & Retail", "CENTRAL FUNNEL", "Discovery", "6"],
    ["Food Agriculture Fishing and Forestry", "5dc585f22799a51cc0ff1408", "Industry Funnel", "Regular", "Food Agriculture Fishing and Forestry", "Financial Services", "CENTRAL FUNNEL", "Discovery", "6"],
    ["Food Agriculture Fishing and Forestry", "5dc585f22799a51cc0ff1408", "Industry Funnel", "Regular", "Food Agriculture Fishing and Forestry", "Business Services", "CENTRAL FUNNEL", "Discovery", "6"],
    ["Food Agriculture Fishing and Forestry", "5dc585f22799a51cc0ff1408", "Industry Funnel", "Regular", "Food Agriculture Fishing and Forestry", "Energy and Utilities", "CENTRAL FUNNEL", "Discovery", "6"],
    ["Food Agriculture Fishing and Forestry", "5dc585f22799a51cc0ff1408", "Industry Funnel", "Regular", "Food Agriculture Fishing and Forestry", "Chemicals & Materials", "CENTRAL FUNNEL", "Discovery", "6"],
    ["Food Agriculture Fishing and Forestry", "5dc585f22799a51cc0ff1408", "Industry Funnel", "Regular", "Food Agriculture Fishing and Forestry", "Consumer Services", "CENTRAL FUNNEL", "Discovery", "6"],
    ["Food Agriculture Fishing and Forestry", "5dc585f22799a51cc0ff1408", "Industry Funnel", "Regular", "Food Agriculture Fishing and Forestry", "Education", "CENTRAL FUNNEL", "Discovery", "6"],
    ["Food Agriculture Fishing and Forestry", "5dc585f22799a51cc0ff1408", "Industry Funnel", "Regular", "Food Agriculture Fishing and Forestry", "Healthcare", "CENTRAL FUNNEL", "Discovery", "6"],
    ["Food Agriculture Fishing and Forestry", "5dc585f22799a51cc0ff1408", "Industry Funnel", "Regular", "Food Agriculture Fishing and Forestry", "Hi-Tech", "CENTRAL FUNNEL", "Discovery", "6"],
    ["Food Agriculture Fishing and Forestry", "5dc585f22799a51cc0ff1408", "Industry Funnel", "Regular", "Food Agriculture Fishing and Forestry", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "Discovery", "6"],
    ["Food Agriculture Fishing and Forestry", "5dc585f22799a51cc0ff1408", "Industry Funnel", "Regular", "Food Agriculture Fishing and Forestry", "Media & Entertainment", "CENTRAL FUNNEL", "Discovery", "6"],
    ["Food Agriculture Fishing and Forestry", "5dc585f22799a51cc0ff1408", "Industry Funnel", "Regular", "Food Agriculture Fishing and Forestry", "IT Infrastructure & Services", "CENTRAL FUNNEL", "Discovery", "6"],
    ["Food Agriculture Fishing and Forestry", "5dc585f22799a51cc0ff1408", "Industry Funnel", "Regular", "Food Agriculture Fishing and Forestry", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "Discovery", "6"],
    ["Food Agriculture Fishing and Forestry", "5dc585f22799a51cc0ff1408", "Industry Funnel", "Regular", "Food Agriculture Fishing and Forestry", "Real Estate and Construction", "CENTRAL FUNNEL", "Discovery", "6"],
    ["Logistics Transportation Travel & Hospitality", "5dc585f22799a51cc0ff13f0", "Industry Funnel", "Regular", "Logistics Transportation Travel & Hospitality", "Aerospace Maritime & Defence", "CENTRAL FUNNEL", "Discovery", "9"],
    ["Logistics Transportation Travel & Hospitality", "5dc585f22799a51cc0ff13f0", "Industry Funnel", "Regular", "Logistics Transportation Travel & Hospitality", "Automotive", "CENTRAL FUNNEL", "Discovery", "9"],
    ["Logistics Transportation Travel & Hospitality", "5dc585f22799a51cc0ff13f0", "Industry Funnel", "Regular", "Logistics Transportation Travel & Hospitality", "Consumer Goods & Retail", "CENTRAL FUNNEL", "Discovery", "9"],
    ["Logistics Transportation Travel & Hospitality", "5dc585f22799a51cc0ff13f0", "Industry Funnel", "Regular", "Logistics Transportation Travel & Hospitality", "Financial Services", "CENTRAL FUNNEL", "Discovery", "9"],
    ["Logistics Transportation Travel & Hospitality", "5dc585f22799a51cc0ff13f0", "Industry Funnel", "Regular", "Logistics Transportation Travel & Hospitality", "Business Services", "CENTRAL FUNNEL", "Discovery", "9"],
    ["Logistics Transportation Travel & Hospitality", "5dc585f22799a51cc0ff13f0", "Industry Funnel", "Regular", "Logistics Transportation Travel & Hospitality", "Energy and Utilities", "CENTRAL FUNNEL", "Discovery", "9"],
    ["Logistics Transportation Travel & Hospitality", "5dc585f22799a51cc0ff13f0", "Industry Funnel", "Regular", "Logistics Transportation Travel & Hospitality", "Chemicals & Materials", "CENTRAL FUNNEL", "Discovery", "9"],
    ["Logistics Transportation Travel & Hospitality", "5dc585f22799a51cc0ff13f0", "Industry Funnel", "Regular", "Logistics Transportation Travel & Hospitality", "Consumer Services", "CENTRAL FUNNEL", "Discovery", "9"],
    ["Logistics Transportation Travel & Hospitality", "5dc585f22799a51cc0ff13f0", "Industry Funnel", "Regular", "Logistics Transportation Travel & Hospitality", "Education", "CENTRAL FUNNEL", "Discovery", "9"],
    ["Logistics Transportation Travel & Hospitality", "5dc585f22799a51cc0ff13f0", "Industry Funnel", "Regular", "Logistics Transportation Travel & Hospitality", "Healthcare", "CENTRAL FUNNEL", "Discovery", "9"],
    ["Logistics Transportation Travel & Hospitality", "5dc585f22799a51cc0ff13f0", "Industry Funnel", "Regular", "Logistics Transportation Travel & Hospitality", "Hi-Tech", "CENTRAL FUNNEL", "Discovery", "9"],
    ["Logistics Transportation Travel & Hospitality", "5dc585f22799a51cc0ff13f0", "Industry Funnel", "Regular", "Logistics Transportation Travel & Hospitality", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "Discovery", "9"],
    ["Logistics Transportation Travel & Hospitality", "5dc585f22799a51cc0ff13f0", "Industry Funnel", "Regular", "Logistics Transportation Travel & Hospitality", "Media & Entertainment", "CENTRAL FUNNEL", "Discovery", "9"],
    ["Logistics Transportation Travel & Hospitality", "5dc585f22799a51cc0ff13f0", "Industry Funnel", "Regular", "Logistics Transportation Travel & Hospitality", "IT Infrastructure & Services", "CENTRAL FUNNEL", "Discovery", "9"],
    ["Logistics Transportation Travel & Hospitality", "5dc585f22799a51cc0ff13f0", "Industry Funnel", "Regular", "Logistics Transportation Travel & Hospitality", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "Discovery", "9"],
    ["Logistics Transportation Travel & Hospitality", "5dc585f22799a51cc0ff13f0", "Industry Funnel", "Regular", "Logistics Transportation Travel & Hospitality", "Real Estate and Construction", "CENTRAL FUNNEL", "Discovery", "9"],
    ["Media & Entertainment", "5dc585f22799a51cc0ff1414", "Industry Funnel", "Regular", "Media & Entertainment", "Aerospace Maritime & Defence", "CENTRAL FUNNEL", "Discovery", "10"],
    ["Media & Entertainment", "5dc585f22799a51cc0ff1414", "Industry Funnel", "Regular", "Media & Entertainment", "Automotive", "CENTRAL FUNNEL", "Discovery", "10"],
    ["Media & Entertainment", "5dc585f22799a51cc0ff1414", "Industry Funnel", "Regular", "Media & Entertainment", "Consumer Goods & Retail", "CENTRAL FUNNEL", "Discovery", "10"],
    ["Media & Entertainment", "5dc585f22799a51cc0ff1414", "Industry Funnel", "Regular", "Media & Entertainment", "Financial Services", "CENTRAL FUNNEL", "Discovery", "10"],
    ["Media & Entertainment", "5dc585f22799a51cc0ff1414", "Industry Funnel", "Regular", "Media & Entertainment", "Business Services", "CENTRAL FUNNEL", "Discovery", "10"],
    ["Media & Entertainment", "5dc585f22799a51cc0ff1414", "Industry Funnel", "Regular", "Media & Entertainment", "Energy and Utilities", "CENTRAL FUNNEL", "Discovery", "10"],
    ["Media & Entertainment", "5dc585f22799a51cc0ff1414", "Industry Funnel", "Regular", "Media & Entertainment", "Chemicals & Materials", "CENTRAL FUNNEL", "Discovery", "10"],
    ["Media & Entertainment", "5dc585f22799a51cc0ff1414", "Industry Funnel", "Regular", "Media & Entertainment", "Consumer Services", "CENTRAL FUNNEL", "Discovery", "10"],
    ["Media & Entertainment", "5dc585f22799a51cc0ff1414", "Industry Funnel", "Regular", "Media & Entertainment", "Education", "CENTRAL FUNNEL", "Discovery", "10"],
    ["Media & Entertainment", "5dc585f22799a51cc0ff1414", "Industry Funnel", "Regular", "Media & Entertainment", "Healthcare", "CENTRAL FUNNEL", "Discovery", "10"],
    ["Media & Entertainment", "5dc585f22799a51cc0ff1414", "Industry Funnel", "Regular", "Media & Entertainment", "Hi-Tech", "CENTRAL FUNNEL", "Discovery", "10"],
    ["Media & Entertainment", "5dc585f22799a51cc0ff1414", "Industry Funnel", "Regular", "Media & Entertainment", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "Discovery", "10"],
    ["Media & Entertainment", "5dc585f22799a51cc0ff1414", "Industry Funnel", "Regular", "Media & Entertainment", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "Discovery", "10"],
    ["Media & Entertainment", "5dc585f22799a51cc0ff1414", "Industry Funnel", "Regular", "Media & Entertainment", "IT Infrastructure & Services", "CENTRAL FUNNEL", "Discovery", "10"],
    ["Media & Entertainment", "5dc585f22799a51cc0ff1414", "Industry Funnel", "Regular", "Media & Entertainment", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "Discovery", "10"],
    ["Media & Entertainment", "5dc585f22799a51cc0ff1414", "Industry Funnel", "Regular", "Media & Entertainment", "Real Estate and Construction", "CENTRAL FUNNEL", "Discovery", "10"],
    ["IT Infrastructure & Services", "5dc5860e2799a51cc0ff1fe4", "Industry Funnel", "Regular", "IT Infrastructure & Services", "Aerospace Maritime & Defence", "CENTRAL FUNNEL", "Discovery", "16"],
    ["IT Infrastructure & Services", "5dc5860e2799a51cc0ff1fe4", "Industry Funnel", "Regular", "IT Infrastructure & Services", "Automotive", "CENTRAL FUNNEL", "Discovery", "16"],
    ["IT Infrastructure & Services", "5dc5860e2799a51cc0ff1fe4", "Industry Funnel", "Regular", "IT Infrastructure & Services", "Consumer Goods & Retail", "CENTRAL FUNNEL", "Discovery", "16"],
    ["IT Infrastructure & Services", "5dc5860e2799a51cc0ff1fe4", "Industry Funnel", "Regular", "IT Infrastructure & Services", "Financial Services", "CENTRAL FUNNEL", "Discovery", "16"],
    ["IT Infrastructure & Services", "5dc5860e2799a51cc0ff1fe4", "Industry Funnel", "Regular", "IT Infrastructure & Services", "Business Services", "CENTRAL FUNNEL", "Discovery", "16"],
    ["IT Infrastructure & Services", "5dc5860e2799a51cc0ff1fe4", "Industry Funnel", "Regular", "IT Infrastructure & Services", "Energy and Utilities", "CENTRAL FUNNEL", "Discovery", "16"],
    ["IT Infrastructure & Services", "5dc5860e2799a51cc0ff1fe4", "Industry Funnel", "Regular", "IT Infrastructure & Services", "Chemicals & Materials", "CENTRAL FUNNEL", "Discovery", "16"],
    ["IT Infrastructure & Services", "5dc5860e2799a51cc0ff1fe4", "Industry Funnel", "Regular", "IT Infrastructure & Services", "Consumer Services", "CENTRAL FUNNEL", "Discovery", "16"],
    ["IT Infrastructure & Services", "5dc5860e2799a51cc0ff1fe4", "Industry Funnel", "Regular", "IT Infrastructure & Services", "Education", "CENTRAL FUNNEL", "Discovery", "16"],
    ["IT Infrastructure & Services", "5dc5860e2799a51cc0ff1fe4", "Industry Funnel", "Regular", "IT Infrastructure & Services", "Healthcare", "CENTRAL FUNNEL", "Discovery", "16"],
    ["IT Infrastructure & Services", "5dc5860e2799a51cc0ff1fe4", "Industry Funnel", "Regular", "IT Infrastructure & Services", "Hi-Tech", "CENTRAL FUNNEL", "Discovery", "16"],
    ["IT Infrastructure & Services", "5dc5860e2799a51cc0ff1fe4", "Industry Funnel", "Regular", "IT Infrastructure & Services", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "Discovery", "16"],
    ["IT Infrastructure & Services", "5dc5860e2799a51cc0ff1fe4", "Industry Funnel", "Regular", "IT Infrastructure & Services", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "Discovery", "16"],
    ["IT Infrastructure & Services", "5dc5860e2799a51cc0ff1fe4", "Industry Funnel", "Regular", "IT Infrastructure & Services", "Media & Entertainment", "CENTRAL FUNNEL", "Discovery", "16"],
    ["IT Infrastructure & Services", "5dc5860e2799a51cc0ff1fe4", "Industry Funnel", "Regular", "IT Infrastructure & Services", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "Discovery", "16"],
    ["IT Infrastructure & Services", "5dc5860e2799a51cc0ff1fe4", "Industry Funnel", "Regular", "IT Infrastructure & Services", "Real Estate and Construction", "CENTRAL FUNNEL", "Discovery", "16"],
    ["Industrial Goods & Manufacturing", "5dc585f32799a51cc0ff1468", "Industry Funnel", "Regular", "Industrial Goods & Manufacturing", "Aerospace Maritime & Defence", "CENTRAL FUNNEL", "Discovery", "12"],
    ["Industrial Goods & Manufacturing", "5dc585f32799a51cc0ff1468", "Industry Funnel", "Regular", "Industrial Goods & Manufacturing", "Automotive", "CENTRAL FUNNEL", "Discovery", "12"],
    ["Industrial Goods & Manufacturing", "5dc585f32799a51cc0ff1468", "Industry Funnel", "Regular", "Industrial Goods & Manufacturing", "Consumer Goods & Retail", "CENTRAL FUNNEL", "Discovery", "12"],
    ["Industrial Goods & Manufacturing", "5dc585f32799a51cc0ff1468", "Industry Funnel", "Regular", "Industrial Goods & Manufacturing", "Financial Services", "CENTRAL FUNNEL", "Discovery", "12"],
    ["Industrial Goods & Manufacturing", "5dc585f32799a51cc0ff1468", "Industry Funnel", "Regular", "Industrial Goods & Manufacturing", "Business Services", "CENTRAL FUNNEL", "Discovery", "12"],
    ["Industrial Goods & Manufacturing", "5dc585f32799a51cc0ff1468", "Industry Funnel", "Regular", "Industrial Goods & Manufacturing", "Energy and Utilities", "CENTRAL FUNNEL", "Discovery", "12"],
    ["Industrial Goods & Manufacturing", "5dc585f32799a51cc0ff1468", "Industry Funnel", "Regular", "Industrial Goods & Manufacturing", "Chemicals & Materials", "CENTRAL FUNNEL", "Discovery", "12"],
    ["Industrial Goods & Manufacturing", "5dc585f32799a51cc0ff1468", "Industry Funnel", "Regular", "Industrial Goods & Manufacturing", "Consumer Services", "CENTRAL FUNNEL", "Discovery", "12"],
    ["Industrial Goods & Manufacturing", "5dc585f32799a51cc0ff1468", "Industry Funnel", "Regular", "Industrial Goods & Manufacturing", "Education", "CENTRAL FUNNEL", "Discovery", "12"],
    ["Industrial Goods & Manufacturing", "5dc585f32799a51cc0ff1468", "Industry Funnel", "Regular", "Industrial Goods & Manufacturing", "Healthcare", "CENTRAL FUNNEL", "Discovery", "12"],
    ["Industrial Goods & Manufacturing", "5dc585f32799a51cc0ff1468", "Industry Funnel", "Regular", "Industrial Goods & Manufacturing", "Hi-Tech", "CENTRAL FUNNEL", "Discovery", "12"],
    ["Industrial Goods & Manufacturing", "5dc585f32799a51cc0ff1468", "Industry Funnel", "Regular", "Industrial Goods & Manufacturing", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "Discovery", "12"],
    ["Industrial Goods & Manufacturing", "5dc585f32799a51cc0ff1468", "Industry Funnel", "Regular", "Industrial Goods & Manufacturing", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "Discovery", "12"],
    ["Industrial Goods & Manufacturing", "5dc585f32799a51cc0ff1468", "Industry Funnel", "Regular", "Industrial Goods & Manufacturing", "Media & Entertainment", "CENTRAL FUNNEL", "Discovery", "12"],
    ["Industrial Goods & Manufacturing", "5dc585f32799a51cc0ff1468", "Industry Funnel", "Regular", "Industrial Goods & Manufacturing", "IT Infrastructure & Services", "CENTRAL FUNNEL", "Discovery", "12"],
    ["Industrial Goods & Manufacturing", "5dc585f32799a51cc0ff1468", "Industry Funnel", "Regular", "Industrial Goods & Manufacturing", "Real Estate and Construction", "CENTRAL FUNNEL", "Discovery", "12"],
    ["Real Estate and Construction", "5dc585f32799a51cc0ff142c", "Industry Funnel", "Regular", "Real Estate and Construction", "Aerospace Maritime & Defence", "CENTRAL FUNNEL", "Discovery", "11"],
    ["Real Estate and Construction", "5dc585f32799a51cc0ff142c", "Industry Funnel", "Regular", "Real Estate and Construction", "Automotive", "CENTRAL FUNNEL", "Discovery", "11"],
    ["Real Estate and Construction", "5dc585f32799a51cc0ff142c", "Industry Funnel", "Regular", "Real Estate and Construction", "Consumer Goods & Retail", "CENTRAL FUNNEL", "Discovery", "11"],
    ["Real Estate and Construction", "5dc585f32799a51cc0ff142c", "Industry Funnel", "Regular", "Real Estate and Construction", "Financial Services", "CENTRAL FUNNEL", "Discovery", "11"],
    ["Real Estate and Construction", "5dc585f32799a51cc0ff142c", "Industry Funnel", "Regular", "Real Estate and Construction", "Business Services", "CENTRAL FUNNEL", "Discovery", "11"],
    ["Real Estate and Construction", "5dc585f32799a51cc0ff142c", "Industry Funnel", "Regular", "Real Estate and Construction", "Energy and Utilities", "CENTRAL FUNNEL", "Discovery", "11"],
    ["Real Estate and Construction", "5dc585f32799a51cc0ff142c", "Industry Funnel", "Regular", "Real Estate and Construction", "Chemicals & Materials", "CENTRAL FUNNEL", "Discovery", "11"],
    ["Real Estate and Construction", "5dc585f32799a51cc0ff142c", "Industry Funnel", "Regular", "Real Estate and Construction", "Consumer Services", "CENTRAL FUNNEL", "Discovery", "11"],
    ["Real Estate and Construction", "5dc585f32799a51cc0ff142c", "Industry Funnel", "Regular", "Real Estate and Construction", "Education", "CENTRAL FUNNEL", "Discovery", "11"],
    ["Real Estate and Construction", "5dc585f32799a51cc0ff142c", "Industry Funnel", "Regular", "Real Estate and Construction", "Healthcare", "CENTRAL FUNNEL", "Discovery", "11"],
    ["Real Estate and Construction", "5dc585f32799a51cc0ff142c", "Industry Funnel", "Regular", "Real Estate and Construction", "Hi-Tech", "CENTRAL FUNNEL", "Discovery", "11"],
    ["Real Estate and Construction", "5dc585f32799a51cc0ff142c", "Industry Funnel", "Regular", "Real Estate and Construction", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "Discovery", "11"],
    ["Real Estate and Construction", "5dc585f32799a51cc0ff142c", "Industry Funnel", "Regular", "Real Estate and Construction", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "Discovery", "11"],
    ["Real Estate and Construction", "5dc585f32799a51cc0ff142c", "Industry Funnel", "Regular", "Real Estate and Construction", "Media & Entertainment", "CENTRAL FUNNEL", "Discovery", "11"],
    ["Real Estate and Construction", "5dc585f32799a51cc0ff142c", "Industry Funnel", "Regular", "Real Estate and Construction", "IT Infrastructure & Services", "CENTRAL FUNNEL", "Discovery", "11"],
    ["Real Estate and Construction", "5dc585f32799a51cc0ff142c", "Industry Funnel", "Regular", "Real Estate and Construction", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "Discovery", "11"],
    ["ToPublish Funnel : Facility Management", "5dc585ff2799a51cc0ff19c0", "ToPublish Funnel", "Type A", "ToPublish Funnel : Facility Management", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Construction", "5dc5863e2799a51cc0ff3232", "ToPublish Funnel", "Type A", "ToPublish Funnel : Construction", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Single Person, Events, Lorem Ipsum, etc", "5ef20a888787070bb8e191bc", "ToPublish Funnel", "Type C", "ToPublish Funnel : Single Person, Events, Lorem Ipsum, etc", "Aerospace Maritime & Defence", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Single Person, Events, Lorem Ipsum, etc", "5ef20a888787070bb8e191bc", "ToPublish Funnel", "Type C", "ToPublish Funnel : Single Person, Events, Lorem Ipsum, etc", "Automotive", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Single Person, Events, Lorem Ipsum, etc", "5ef20a888787070bb8e191bc", "ToPublish Funnel", "Type C", "ToPublish Funnel : Single Person, Events, Lorem Ipsum, etc", "Consumer Goods & Retail", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Single Person, Events, Lorem Ipsum, etc", "5ef20a888787070bb8e191bc", "ToPublish Funnel", "Type C", "ToPublish Funnel : Single Person, Events, Lorem Ipsum, etc", "Financial Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Single Person, Events, Lorem Ipsum, etc", "5ef20a888787070bb8e191bc", "ToPublish Funnel", "Type C", "ToPublish Funnel : Single Person, Events, Lorem Ipsum, etc", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Single Person, Events, Lorem Ipsum, etc", "5ef20a888787070bb8e191bc", "ToPublish Funnel", "Type C", "ToPublish Funnel : Single Person, Events, Lorem Ipsum, etc", "Energy and Utilities", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Single Person, Events, Lorem Ipsum, etc", "5ef20a888787070bb8e191bc", "ToPublish Funnel", "Type C", "ToPublish Funnel : Single Person, Events, Lorem Ipsum, etc", "Chemicals & Materials", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Single Person, Events, Lorem Ipsum, etc", "5ef20a888787070bb8e191bc", "ToPublish Funnel", "Type C", "ToPublish Funnel : Single Person, Events, Lorem Ipsum, etc", "Consumer Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Single Person, Events, Lorem Ipsum, etc", "5ef20a888787070bb8e191bc", "ToPublish Funnel", "Type C", "ToPublish Funnel : Single Person, Events, Lorem Ipsum, etc", "Education", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Single Person, Events, Lorem Ipsum, etc", "5ef20a888787070bb8e191bc", "ToPublish Funnel", "Type C", "ToPublish Funnel : Single Person, Events, Lorem Ipsum, etc", "Healthcare", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Single Person, Events, Lorem Ipsum, etc", "5ef20a888787070bb8e191bc", "ToPublish Funnel", "Type C", "ToPublish Funnel : Single Person, Events, Lorem Ipsum, etc", "Hi-Tech", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Single Person, Events, Lorem Ipsum, etc", "5ef20a888787070bb8e191bc", "ToPublish Funnel", "Type C", "ToPublish Funnel : Single Person, Events, Lorem Ipsum, etc", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Single Person, Events, Lorem Ipsum, etc", "5ef20a888787070bb8e191bc", "ToPublish Funnel", "Type C", "ToPublish Funnel : Single Person, Events, Lorem Ipsum, etc", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Single Person, Events, Lorem Ipsum, etc", "5ef20a888787070bb8e191bc", "ToPublish Funnel", "Type C", "ToPublish Funnel : Single Person, Events, Lorem Ipsum, etc", "Media & Entertainment", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Single Person, Events, Lorem Ipsum, etc", "5ef20a888787070bb8e191bc", "ToPublish Funnel", "Type C", "ToPublish Funnel : Single Person, Events, Lorem Ipsum, etc", "IT Infrastructure & Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Single Person, Events, Lorem Ipsum, etc", "5ef20a888787070bb8e191bc", "ToPublish Funnel", "Type C", "ToPublish Funnel : Single Person, Events, Lorem Ipsum, etc", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Single Person, Events, Lorem Ipsum, etc", "5ef20a888787070bb8e191bc", "ToPublish Funnel", "Type C", "ToPublish Funnel : Single Person, Events, Lorem Ipsum, etc", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Banking and Lending", "5dc586672799a51cc0ff404e", "ToPublish Funnel", "Type A", "ToPublish Funnel : Banking and Lending", "Financial Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Film & TV", "5dc586112799a51cc0ff2128", "ToPublish Funnel", "Type A", "ToPublish Funnel : Film & TV", "Media & Entertainment", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Power Transmission & Distribution", "5dc586412799a51cc0ff332e", "ToPublish Funnel", "Type C", "ToPublish Funnel : Power Transmission & Distribution", "Energy and Utilities", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Radio and Podcasting", "5dc586352799a51cc0ff2f0e", "ToPublish Funnel", "Type A", "ToPublish Funnel : Radio and Podcasting", "Media & Entertainment", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Investment Industry", "5dc586692799a51cc0ff40de", "ToPublish Funnel", "Type A", "ToPublish Funnel : Investment Industry", "Financial Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Payments", "5dc585e12799a51cc0ff0c64", "ToPublish Funnel", "Type A", "ToPublish Funnel : Payments", "Financial Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Telecom End User Equipment and Services", "5e49a307977ce8567b53e139", "Publishing Funnel", "Type C", "Publishing Funnel : Telecom End User Equipment and Services", "ToPublish Funnel : Telecom", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : CPT", "5dc5863a2799a51cc0ff30e2", "CPT Funnel", "None", "Publishing Funnel : CPT", "ToPublish Funnel : Telecom", "CENTRAL FUNNEL", "CPT", ""],
    ["Publishing Funnel : CPT", "5dc5863a2799a51cc0ff30e2", "CPT Funnel", "None", "Publishing Funnel : CPT", "ToPublish Funnel : Conglomerates", "CENTRAL FUNNEL", "CPT", ""],
    ["Publishing Funnel : CPT", "5dc5863a2799a51cc0ff30e2", "CPT Funnel", "None", "Publishing Funnel : CPT", "Publishing Funnel : Stealth Mode", "CENTRAL FUNNEL", "CPT", ""],
    ["Publishing Funnel : CPT", "5dc5863a2799a51cc0ff30e2", "CPT Funnel", "None", "Publishing Funnel : CPT", "Publishing Funnel : Website Not Working", "CENTRAL FUNNEL", "CPT", ""],
    ["Publishing Funnel : CPT", "5dc5863a2799a51cc0ff30e2", "CPT Funnel", "None", "Publishing Funnel : CPT", "ToPublish Funnel : Mining", "CENTRAL FUNNEL", "CPT", ""],
    ["Publishing Funnel : CPT", "5dc5863a2799a51cc0ff30e2", "CPT Funnel", "None", "Publishing Funnel : CPT", "ToPublish Funnel : Nonprofit", "CENTRAL FUNNEL", "CPT", ""],
    ["Publishing Funnel : CPT", "5dc5863a2799a51cc0ff30e2", "CPT Funnel", "None", "Publishing Funnel : CPT", "ToPublish Funnel : Government", "CENTRAL FUNNEL", "CPT", ""],
    ["Publishing Funnel : CPT", "5dc5863a2799a51cc0ff30e2", "CPT Funnel", "None", "Publishing Funnel : CPT", "ToPublish Funnel : Single Person, Events, Lorem Ipsum, etc", "CENTRAL FUNNEL", "CPT", ""],
    ["Publishing Funnel : Mining Companies", "5e1c3f55878707729fd584ba", "Publishing Funnel", "Type C", "Publishing Funnel : Mining Companies", "ToPublish Funnel : Mining", "CENTRAL FUNNEL", "SR", ""],
    ["CPT Workdone Funnel", "5dc586332799a51cc0ff2e36", "CPT Funnel", "None", "CPT Workdone Funnel", "Publishing Funnel : Inappropriate Content", "CENTRAL FUNNEL", "CPT", ""],
    ["ToPublish Funnel : Supply Chain Management", "5dc585eb2799a51cc0ff10a8", "ToPublish Funnel", "Type A", "Logistics Transportation Travel & Hospitality", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Solutions to retailers and e-commerce", "5dc585ee2799a51cc0ff11ec", "ToPublish Funnel", "Type A", "Consumer Goods & Retail", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Music", "5dc585ea2799a51cc0ff1060", "ToPublish Funnel", "Type A", "Media & Entertainment", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Software Testing Tools", "5dc585e62799a51cc0ff0eb0", "ToPublish Funnel", "Type A", "IT Infrastructure & Services", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Robotics and Drones", "5dc585e12799a51cc0ff0c88", "ToPublish Funnel", "Type A", "Hi-Tech", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : 3D Technologies", "5dc585e12799a51cc0ff0c58", "ToPublish Funnel", "Type A", "Hi-Tech", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Logistics", "5dc585e42799a51cc0ff0dc0", "ToPublish Funnel", "Type A", "Logistics Transportation Travel & Hospitality", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Telecom", "5dc585e52799a51cc0ff0de4", "ToPublish Funnel", "Type A", "Real Estate and Construction", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Mobile Apps", "5dc585fd2799a51cc0ff18a0", "ToPublish Funnel", "Type A", "IT Infrastructure & Services", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Healthcare Providers", "5dc586042799a51cc0ff1bdc", "ToPublish Funnel", "Type B", "Healthcare", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Product Management Tools", "5dc585f52799a51cc0ff1564", "ToPublish Funnel", "Type A", "IT Infrastructure & Services", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Space", "5dc585ef2799a51cc0ff1294", "ToPublish Funnel", "Type A", "Aerospace Maritime & Defence", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Database Technologies", "5dc585fa2799a51cc0ff1780", "ToPublish Funnel", "Type A", "IT Infrastructure & Services", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Marketing, Sales, Advertising and Customer Service", "5dc585f12799a51cc0ff1348", "ToPublish Funnel", "Type A", "Business Services", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Auto Brands", "5dc586072799a51cc0ff1d20", "ToPublish Funnel", "Type B", "Automotive", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Manufacturing", "5dc585ee2799a51cc0ff1204", "ToPublish Funnel", "Type A", "Industrial Goods & Manufacturing", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Cloud and Data Center Infrastructure", "5dc585f72799a51cc0ff1618", "ToPublish Funnel", "Type A", "IT Infrastructure & Services", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : IT Operations", "5dc585ee2799a51cc0ff1240", "ToPublish Funnel", "Type A", "IT Infrastructure & Services", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Auto Components and Industry Bodies", "5dc585fd2799a51cc0ff18b8", "ToPublish Funnel", "Type B", "Automotive", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Photography", "5dc585f92799a51cc0ff172c", "ToPublish Funnel", "Type A", "Media & Entertainment", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Coding Tools", "5dc585fb2799a51cc0ff17bc", "ToPublish Funnel", "Type A", "IT Infrastructure & Services", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : NanoTechnology", "5dc585e82799a51cc0ff0f4c", "ToPublish Funnel", "Type A", "Chemicals & Materials", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Legal", "5dc585f12799a51cc0ff1360", "ToPublish Funnel", "Type A", "Business Services", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Quantum Computing", "5dc586062799a51cc0ff1c84", "ToPublish Funnel", "Type A", "Hi-Tech", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Video", "5dc585ec2799a51cc0ff1120", "ToPublish Funnel", "Type A", "Media & Entertainment", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Materials", "5dc586002799a51cc0ff19f0", "ToPublish Funnel", "Type A", "Chemicals & Materials", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Local Services", "5dc585f12799a51cc0ff1378", "ToPublish Funnel", "Type A", "Consumer Services", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Physical Security", "5dc585ff2799a51cc0ff19a8", "ToPublish Funnel", "Type A", "Hi-Tech", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : IT Services", "5dc586032799a51cc0ff1b7c", "ToPublish Funnel", "Type B", "IT Infrastructure & Services", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Productivity Software", "5dc586142799a51cc0ff229c", "ToPublish Funnel", "Type A", "Consumer Services", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Home Improvements", "5dc586242799a51cc0ff28d2", "Publishing Funnel", "Type A", "ToPublish Funnel : Print & Publishing", "Media & Entertainment", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Wind Energy", "5dc5861b2799a51cc0ff256c", "Publishing Funnel", "Type B", "ToPublish Funnel : Power Generation", "Energy and Utilities", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Solar Energy", "5dc5861a2799a51cc0ff24d0", "Publishing Funnel", "Type B", "ToPublish Funnel : Power Generation", "Energy and Utilities", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Vernacular Platforms", "5dc586172799a51cc0ff23d4", "ToPublish Funnel", "Type A", "Consumer Services", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Food & Beverage Products", "5dc586342799a51cc0ff2ea2", "Publishing Funnel", "Type B", "ToPublish Funnel : Food", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Travel, Hospitalty, & Leisure Regulatory & Industry Bodies", "5dc586322799a51cc0ff2dee", "ToPublish Funnel", "Type C", "Logistics Transportation Travel & Hospitality", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Home Care Products", "5dc586332799a51cc0ff2e5a", "Publishing Funnel", "Type B", "ToPublish Funnel : E-commerce & Retail", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Microfinance", "5dc586342799a51cc0ff2ec6", "Publishing Funnel", "Type B", "ToPublish Funnel : Banking and Lending", "Financial Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Digital Transformation and Collaboration", "5dc586152799a51cc0ff22cc", "ToPublish Funnel", "Type A", "Business Services", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Cannabis", "5dc5864c2799a51cc0ff374e", "ToPublish Funnel", "Type A", "Healthcare", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Green Buildings", "5dc5863f2799a51cc0ff3286", "Publishing Funnel", "Type B", "ToPublish Funnel : Construction", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Energy Storage", "5dc586442799a51cc0ff345a", "Publishing Funnel", "Type C", "ToPublish Funnel : Energy Storage", "Energy and Utilities", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Services for Government", "5dc586522799a51cc0ff3922", "Publishing Funnel", "Type C", "ToPublish Funnel : Government", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Customer Experience Services", "5dc586512799a51cc0ff38fe", "Publishing Funnel", "Type C", "ToPublish Funnel : Marketing, Sales, Advertising and Customer Service", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Oil & Gas Equipment Rentals", "5dc586432799a51cc0ff3412", "Publishing Funnel", "Type C", "ToPublish Funnel : Oil & Gas", "Energy and Utilities", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Telecom Operators", "5dc586302799a51cc0ff2d0a", "Publishing Funnel", "Type B", "ToPublish Funnel : Telecom", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Water Transport", "5dc586312799a51cc0ff2dbe", "ToPublish Funnel", "Type A", "Logistics Transportation Travel & Hospitality", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Animal Health", "5dc5864d2799a51cc0ff3772", "ToPublish Funnel", "Type A", "Healthcare", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : HR Services", "5dc5864e2799a51cc0ff37de", "Publishing Funnel", "Type B", "ToPublish Funnel : HR and Freelance Tech", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Home Furnishing Products", "5dc586332799a51cc0ff2e4e", "Publishing Funnel", "Type B", "ToPublish Funnel : E-commerce & Retail", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : TV & Audiovisual Products", "5dc586422799a51cc0ff3382", "Publishing Funnel", "Type C", "ToPublish Funnel : E-commerce & Retail", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Defense", "5dc586492799a51cc0ff362e", "ToPublish Funnel", "Type A", "Aerospace Maritime & Defence", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Non- Renewable Power Generation", "5dc586442799a51cc0ff3436", "Publishing Funnel", "Type C", "ToPublish Funnel : Power Generation", "Energy and Utilities", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Energy Regulatory & Industry Bodies", "5dc586402799a51cc0ff32f2", "ToPublish Funnel", "Type C", "Energy and Utilities", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Diversified Consumer Electronics Brands", "5dc586422799a51cc0ff33a6", "Publishing Funnel", "Type C", "ToPublish Funnel : E-commerce & Retail", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Restaurants", "5dc586482799a51cc0ff35e6", "Publishing Funnel", "Type C", "ToPublish Funnel : Food", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Consumer and SME Loans", "5dc586342799a51cc0ff2e96", "Publishing Funnel", "Type B", "ToPublish Funnel : Banking and Lending", "Financial Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Blockchain Investment Firms", "5dc586442799a51cc0ff347e", "Publishing Funnel", "Type C", "ToPublish Funnel : Blockchain", "Hi-Tech", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Defense Contractors", "5dc586492799a51cc0ff360a", "Publishing Funnel", "Type B", "ToPublish Funnel : Defense", "Aerospace Maritime & Defence", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Drone Services", "5dc586502799a51cc0ff38b6", "Publishing Funnel", "Type C", "ToPublish Funnel : Robotics and Drones", "Hi-Tech", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Apparel Brands", "5dc586342799a51cc0ff2eba", "Publishing Funnel", "Type B", "ToPublish Funnel : E-commerce & Retail", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Affordable Housing", "5dc5863f2799a51cc0ff327a", "Publishing Funnel", "Type B", "ToPublish Funnel : Construction", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Leisure Activities", "5dc586402799a51cc0ff330a", "ToPublish Funnel", "Type A", "Logistics Transportation Travel & Hospitality", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Blockchain Services", "5dc586442799a51cc0ff3472", "Publishing Funnel", "Type B", "ToPublish Funnel : Blockchain", "Hi-Tech", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Services for Energy Efficiency", "5dc586442799a51cc0ff344e", "Publishing Funnel", "Type C", "ToPublish Funnel : Energy Efficiency", "Energy and Utilities", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Clinics", "5dc586472799a51cc0ff356e", "Publishing Funnel", "Type C", "ToPublish Funnel : Healthcare Providers", "Healthcare", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Build Tools and Virtualization", "5dc5864d2799a51cc0ff37ae", "ToPublish Funnel", "Type A", "IT Infrastructure & Services", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Content Management System Services", "5dc586522799a51cc0ff393a", "Publishing Funnel", "Type C", "ToPublish Funnel : Digital Transformation and Collaboration", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Cold Chain Logistics", "5dc5864a2799a51cc0ff366a", "Publishing Funnel", "Type B", "ToPublish Funnel : Logistics", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Beauty & Personal Care Products", "5dc586332799a51cc0ff2e42", "Publishing Funnel", "Type B", "ToPublish Funnel : E-commerce & Retail", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Senior Housing", "5dc5863f2799a51cc0ff329e", "Publishing Funnel", "Type C", "ToPublish Funnel : Construction", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Food Service Chains", "5dc586362799a51cc0ff2f3e", "Publishing Funnel", "Type B", "ToPublish Funnel : Food", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Marketing Services", "5dc5864e2799a51cc0ff37f6", "Publishing Funnel", "Type B", "ToPublish Funnel : Marketing, Sales, Advertising and Customer Service", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Mobiles & Accessories", "5dc586332799a51cc0ff2e66", "Publishing Funnel", "Type B", "ToPublish Funnel : E-commerce & Retail", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Legal Services", "5dc5864e2799a51cc0ff37d2", "Publishing Funnel", "Type C", "ToPublish Funnel : Legal", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Banks", "5dc586342799a51cc0ff2e8a", "Publishing Funnel", "Type B", "ToPublish Funnel : Banking and Lending", "Financial Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : AR VR Services", "5dc586502799a51cc0ff3886", "Publishing Funnel", "Type C", "ToPublish Funnel : AR VR", "Hi-Tech", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Computers & Accessories", "5dc586412799a51cc0ff3376", "Publishing Funnel", "Type C", "ToPublish Funnel : E-commerce & Retail", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Real Estate and Infrastructure Finance", "5dc586422799a51cc0ff33be", "Publishing Funnel", "Type B", "ToPublish Funnel : Banking and Lending", "Financial Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Robotics Services", "5dc586502799a51cc0ff38aa", "Publishing Funnel", "Type C", "ToPublish Funnel : Robotics and Drones", "Hi-Tech", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Hotels", "5dc586322799a51cc0ff2dd6", "ToPublish Funnel", "Type A", "Logistics Transportation Travel & Hospitality", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Services for Military", "5dc586492799a51cc0ff3622", "Publishing Funnel", "Type C", "ToPublish Funnel : Defense", "Aerospace Maritime & Defence", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Electronic Test Equipment", "5dc586572799a51cc0ff3ade", "Publishing Funnel", "Type C", "ToPublish Funnel : Semiconductors and Electronics", "Hi-Tech", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Restaurant Franchisees", "5dc586492799a51cc0ff35f2", "Publishing Funnel", "Type C", "ToPublish Funnel : Food", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : IoT Services", "5dc586512799a51cc0ff38e6", "Publishing Funnel", "Type C", "ToPublish Funnel : IoT", "Hi-Tech", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Free Open Source Software", "5dc586592799a51cc0ff3bb6", "Publishing Funnel", "Type C", "ToPublish Funnel : Open Source", "IT Infrastructure & Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Oil & Gas Downstream Services", "5dc586432799a51cc0ff341e", "Publishing Funnel", "Type C", "ToPublish Funnel : Oil & Gas", "Energy and Utilities", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Oil & Gas Upstream", "5dc586422799a51cc0ff33d6", "Publishing Funnel", "Type C", "ToPublish Funnel : Oil & Gas", "Energy and Utilities", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Services for Energy Storage", "5dc586442799a51cc0ff3466", "Publishing Funnel", "Type C", "ToPublish Funnel : Energy Storage", "Energy and Utilities", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Rehabilitation and Long-Term Care", "5dc586472799a51cc0ff3586", "Publishing Funnel", "Type C", "ToPublish Funnel : Healthcare Providers", "Healthcare", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Digital Transformation Services", "5dc586582799a51cc0ff3b4a", "Publishing Funnel", "Type C", "ToPublish Funnel : Digital Transformation and Collaboration", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Services for Nonprofits", "5dc586522799a51cc0ff392e", "Publishing Funnel", "Type C", "ToPublish Funnel : Nonprofit", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Aerospace", "5dc5864b2799a51cc0ff36ca", "ToPublish Funnel", "Type A", "Aerospace Maritime & Defence", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Sportswear", "5dc586572799a51cc0ff3b26", "Publishing Funnel", "Type C", "ToPublish Funnel : Sports", "Consumer Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Cryptocurrency ATMs", "5dc586452799a51cc0ff34ae", "Publishing Funnel", "Type C", "ToPublish Funnel : Blockchain", "Hi-Tech", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Enterprise Collaboration Services", "5dc586512799a51cc0ff390a", "Publishing Funnel", "Type C", "ToPublish Funnel : Digital Transformation and Collaboration", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Professional Consumer Services", "5dc586582799a51cc0ff3b6e", "Publishing Funnel", "Type B", "ToPublish Funnel : Religion", "Consumer Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Electronic Manufacturing Services", "5dc586562799a51cc0ff3aba", "Publishing Funnel", "Type B", "ToPublish Funnel : Semiconductors and Electronics", "Hi-Tech", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Sales Services", "5dc586522799a51cc0ff3976", "Publishing Funnel", "Type C", "ToPublish Funnel : Marketing, Sales, Advertising and Customer Service", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Display Services", "5dc586552799a51cc0ff3a4e", "Publishing Funnel", "Type C", "ToPublish Funnel : Semiconductors and Electronics", "Hi-Tech", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Geographic Information Systems Services", "5dc586502799a51cc0ff38c2", "Publishing Funnel", "Type C", "ToPublish Funnel : GIS and GPS", "Hi-Tech", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Oil & Gas Midstream", "5dc586432799a51cc0ff33fa", "Publishing Funnel", "Type B", "ToPublish Funnel : Oil & Gas", "Energy and Utilities", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : NUI Services", "5dc586502799a51cc0ff389e", "Publishing Funnel", "Type C", "ToPublish Funnel : NUI", "Hi-Tech", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Cannabis Services", "5dc5864c2799a51cc0ff3736", "Publishing Funnel", "Type C", "ToPublish Funnel : Cannabis", "Healthcare", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Household Durables", "5dc586422799a51cc0ff33b2", "Publishing Funnel", "Type C", "ToPublish Funnel : E-commerce & Retail", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Government Defense Agencies", "5dc586492799a51cc0ff3616", "Publishing Funnel", "Type C", "ToPublish Funnel : Defense", "Aerospace Maritime & Defence", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Air Management Services", "5dc5864b2799a51cc0ff36a6", "Publishing Funnel", "Type C", "ToPublish Funnel : Air Management", "Energy and Utilities", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Event Management Services", "5dc5864e2799a51cc0ff37c6", "Publishing Funnel", "Type C", "ToPublish Funnel : Events Management", "Media & Entertainment", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Flexible Electronics", "5dc5865a2799a51cc0ff3bfe", "Publishing Funnel", "Type A", "ToPublish Funnel : Semiconductors and Electronics", "Hi-Tech", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Photonics Manufacturing Equipment", "5dc586562799a51cc0ff3a96", "Publishing Funnel", "Type C", "ToPublish Funnel : Semiconductors and Electronics", "Hi-Tech", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Sports Equipment", "5dc586582799a51cc0ff3b32", "Publishing Funnel", "Type C", "ToPublish Funnel : Sports", "Consumer Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Petrochemicals", "5dc5867a2799a51cc0ff4696", "Publishing Funnel", "Type C", "ToPublish Funnel : Chemicals", "Chemicals & Materials", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Parking Services", "5dc586732799a51cc0ff440e", "Publishing Funnel", "Type C", "ToPublish Funnel : Road Transport", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Travel Agencies", "5dc586742799a51cc0ff447a", "Publishing Funnel", "Type C", "ToPublish Funnel : Travel Agents & Retail", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Display Manufacturing Equipment", "5dc586562799a51cc0ff3aa2", "Publishing Funnel", "Type C", "ToPublish Funnel : Semiconductors and Electronics", "Hi-Tech", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Web Scraping Services", "5dc586592799a51cc0ff3bc2", "Publishing Funnel", "Type C", "ToPublish Funnel : IT Services", "IT Infrastructure & Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : PC Software", "5dc5865b2799a51cc0ff3c2e", "ToPublish Funnel", "Type A", "IT Infrastructure & Services", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Technology Lookup Tools", "5dc586642799a51cc0ff3f22", "ToPublish Funnel", "Type A", "IT Infrastructure & Services", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Investigation Services", "5dc5865a2799a51cc0ff3be6", "Publishing Funnel", "Type C", "ToPublish Funnel : GRC", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Third-Party Administrators", "5dc586692799a51cc0ff40f6", "Publishing Funnel", "Type C", "ToPublish Funnel : Insurance", "Financial Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Rail Freight", "5dc586702799a51cc0ff435a", "Publishing Funnel", "Type C", "ToPublish Funnel : Rail Transport", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Hospital Equipment", "5dc5866c2799a51cc0ff41f2", "Publishing Funnel", "Type A", "ToPublish Funnel : Life Sciences Manufacturers", "Healthcare", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Printed Electronics", "5dc586662799a51cc0ff3fd6", "Publishing Funnel", "Type A", "ToPublish Funnel : Semiconductors and Electronics", "Hi-Tech", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Port Agents", "5dc586722799a51cc0ff43c6", "Publishing Funnel", "Type C", "ToPublish Funnel : Water Transport", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Diversified Medical Devices", "5dc586612799a51cc0ff3e26", "Publishing Funnel", "Type B", "ToPublish Funnel : Life Sciences Manufacturers", "Healthcare", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Continuing Education Chains", "5dc586642799a51cc0ff3f46", "Publishing Funnel", "Type B", "ToPublish Funnel : Continuing Education", "Education", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Fertilizers", "5dc5867b2799a51cc0ff46ba", "Publishing Funnel", "Type C", "ToPublish Funnel : Chemicals", "Chemicals & Materials", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Air Navigation Service Providers", "5dc5866f2799a51cc0ff42ee", "Publishing Funnel", "Type C", "ToPublish Funnel : Air Transport", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Shore Excursion Operators", "5dc586742799a51cc0ff449e", "Publishing Funnel", "Type C", "ToPublish Funnel : Travel Agents & Retail", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Chartered Flights", "5dc5866e2799a51cc0ff4282", "Publishing Funnel", "Type C", "ToPublish Funnel : Air Transport", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Water Treatment Chemicals", "5dc5867d2799a51cc0ff474a", "Publishing Funnel", "Type C", "ToPublish Funnel : Chemicals", "Chemicals & Materials", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Agrochemicals", "5dc5867c2799a51cc0ff4726", "Publishing Funnel", "Type C", "ToPublish Funnel : Chemicals", "Chemicals & Materials", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Software Escrow Services", "5dc586592799a51cc0ff3b9e", "Publishing Funnel", "Type C", "ToPublish Funnel : IT Services", "IT Infrastructure & Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Traditional Diagnostics", "5dc586612799a51cc0ff3e4a", "Publishing Funnel", "Type C", "ToPublish Funnel : Life Sciences Manufacturers", "Healthcare", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : IT Support Services", "5dc586632799a51cc0ff3eda", "Publishing Funnel", "Type C", "ToPublish Funnel : IT Services", "IT Infrastructure & Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Finance & Accounting Services", "5dc5866a2799a51cc0ff4162", "Publishing Funnel", "Type C", "ToPublish Funnel : Finance & Accounting", "Financial Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Photography Services", "5dc586662799a51cc0ff3ffa", "Publishing Funnel", "Type C", "ToPublish Funnel : Photography", "Media & Entertainment", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Traditional Medical Devices", "5dc586622799a51cc0ff3e6e", "Publishing Funnel", "Type C", "ToPublish Funnel : Life Sciences Manufacturers", "Healthcare", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Payment Resellers", "5dc5866a2799a51cc0ff413e", "Publishing Funnel", "Type C", "ToPublish Funnel : Payments", "Financial Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Aviation MRO Services", "5dc5866f2799a51cc0ff42ca", "Publishing Funnel", "Type C", "ToPublish Funnel : Air Transport", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Transport Packaging", "5dc586732799a51cc0ff4432", "Publishing Funnel", "Type C", "ToPublish Funnel : Logistics", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Electronic Manufacturing Equipment", "5dc586562799a51cc0ff3ac6", "Publishing Funnel", "Type C", "ToPublish Funnel : Semiconductors and Electronics", "Hi-Tech", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Paints and Coatings", "5dc5867c2799a51cc0ff4702", "Publishing Funnel", "Type C", "ToPublish Funnel : Chemicals", "Chemicals & Materials", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Theme Park Design Operations & Maintenance Services", "5dc5866d2799a51cc0ff425e", "Publishing Funnel", "Type C", "ToPublish Funnel : Leisure Activities", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : IT Associations", "5dc5866b2799a51cc0ff4192", "Publishing Funnel", "Type C", "ToPublish Funnel : IT Services", "IT Infrastructure & Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : EXIM Banks", "5dc586672799a51cc0ff402a", "Publishing Funnel", "Type C", "ToPublish Funnel : Banking and Lending", "Financial Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Consulting Services", "5dc586572799a51cc0ff3af6", "ToPublish Funnel", "Type B", "Business Services", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Gambling", "5dc5865a2799a51cc0ff3bf2", "ToPublish Funnel", "Type A", "Media & Entertainment", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : National Parks Zoos & Aquariums", "5dc5866d2799a51cc0ff4246", "Publishing Funnel", "Type C", "ToPublish Funnel : Leisure Activities", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Insurance Underwriters", "5dc5866a2799a51cc0ff4126", "Publishing Funnel", "Type C", "ToPublish Funnel : Insurance", "Financial Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Domain Services", "5dc586592799a51cc0ff3baa", "Publishing Funnel", "Type C", "ToPublish Funnel : IT Services", "IT Infrastructure & Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Services for Health Insurers", "5dc586692799a51cc0ff4102", "Publishing Funnel", "Type C", "ToPublish Funnel : Insurance", "Financial Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Air Cargo", "5dc5866f2799a51cc0ff42fa", "Publishing Funnel", "Type C", "ToPublish Funnel : Air Transport", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Cruise & Ferry Operators", "5dc586702799a51cc0ff4366", "Publishing Funnel", "Type C", "ToPublish Funnel : Water Transport", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Sports Services", "5dc586572799a51cc0ff3b1a", "Publishing Funnel", "Type C", "ToPublish Funnel : Sports", "Consumer Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Art Retail", "5dc5866d2799a51cc0ff4222", "Publishing Funnel", "Type C", "ToPublish Funnel : Leisure Activities", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Hiking Camping & Adventure Tour Operators", "5dc586742799a51cc0ff44aa", "Publishing Funnel", "Type C", "ToPublish Funnel : Travel Agents & Retail", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Veterinary Medical Retailers and Distributors", "5dc586632799a51cc0ff3f0a", "Publishing Funnel", "Type C", "ToPublish Funnel : Animal Health", "Healthcare", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Industrial Gases", "5dc5867b2799a51cc0ff46a2", "Publishing Funnel", "Type C", "ToPublish Funnel : Chemicals", "Chemicals & Materials", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Display Test Equipment", "5dc586562799a51cc0ff3ad2", "Publishing Funnel", "Type C", "ToPublish Funnel : Semiconductors and Electronics", "Hi-Tech", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Continuing Education Centres", "5dc586642799a51cc0ff3f52", "Publishing Funnel", "Type C", "ToPublish Funnel : Continuing Education", "Education", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Rail Maintenance Services", "5dc586702799a51cc0ff4342", "Publishing Funnel", "Type C", "ToPublish Funnel : Rail Transport", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Diversified Pharmaceuticals", "5dc586612799a51cc0ff3e32", "Publishing Funnel", "Type B", "ToPublish Funnel : Life Sciences Manufacturers", "Healthcare", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Radio Broadcasting", "5dc5867a2799a51cc0ff465a", "Publishing Funnel", "Type C", "ToPublish Funnel : Radio and Podcasting", "Media & Entertainment", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Cruise Entertainment Services", "5dc586712799a51cc0ff438a", "Publishing Funnel", "Type C", "ToPublish Funnel : Water Transport", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Oilfield Chemicals", "5dc5867d2799a51cc0ff4756", "Publishing Funnel", "Type C", "ToPublish Funnel : Chemicals", "Chemicals & Materials", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Adhesives and Sealants", "5dc5867b2799a51cc0ff46c6", "Publishing Funnel", "Type C", "ToPublish Funnel : Chemicals", "Chemicals & Materials", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Rail Financing & Leasing", "5dc586702799a51cc0ff431e", "Publishing Funnel", "Type C", "ToPublish Funnel : Rail Transport", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Aviation Ground Handling Services", "5dc5866e2799a51cc0ff42b2", "Publishing Funnel", "Type C", "ToPublish Funnel : Air Transport", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Other Products E-Commerce", "5dc5865d2799a51cc0ff3d12", "Publishing Funnel", "Type C", "ToPublish Funnel : E-commerce & Retail", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Road Infrastructure Operators", "5dc586722799a51cc0ff43f6", "Publishing Funnel", "Type C", "ToPublish Funnel : Road Transport", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Water Soluble Films", "5dc5867c2799a51cc0ff46ea", "Publishing Funnel", "Type C", "ToPublish Funnel : Chemicals", "Chemicals & Materials", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Hotel Training Services", "5dc586742799a51cc0ff4462", "Publishing Funnel", "Type C", "ToPublish Funnel : Hotels", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Aviation Training Services", "5dc5866f2799a51cc0ff42d6", "Publishing Funnel", "Type C", "ToPublish Funnel : Air Transport", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Pet Care Products", "5dc5865e2799a51cc0ff3d36", "Publishing Funnel", "Type C", "ToPublish Funnel : E-commerce & Retail", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Printed Circuit Boards", "5dc586562799a51cc0ff3a8a", "Publishing Funnel", "Type C", "ToPublish Funnel : Semiconductors and Electronics", "Hi-Tech", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Photonics Services", "5dc586562799a51cc0ff3aae", "Publishing Funnel", "Type C", "ToPublish Funnel : Semiconductors and Electronics", "Hi-Tech", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Services to Veterinary Health", "5dc586632799a51cc0ff3ee6", "Publishing Funnel", "Type C", "ToPublish Funnel : Animal Health", "Healthcare", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Aircraft Financing & Leasing", "5dc5866e2799a51cc0ff429a", "Publishing Funnel", "Type C", "ToPublish Funnel : Air Transport", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Car Rentals", "5dc586722799a51cc0ff43de", "Publishing Funnel", "Type C", "ToPublish Funnel : Road Transport", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Catalysts", "5dc5867c2799a51cc0ff46f6", "Publishing Funnel", "Type C", "ToPublish Funnel : Chemicals", "Chemicals & Materials", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Insurance Claims Processing Services", "5dc5866a2799a51cc0ff4132", "Publishing Funnel", "Type C", "ToPublish Funnel : Insurance", "Financial Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Materials Industry Associations", "5dc586802799a51cc0ff485e", "Publishing Funnel", "Type C", "ToPublish Funnel : Materials", "Chemicals & Materials", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Insurance Carriers", "5dc586692799a51cc0ff40ea", "Publishing Funnel", "Type B", "ToPublish Funnel : Insurance", "Financial Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Language Translators", "5dcc45ff977ce835cb646da2", "Publishing Funnel", "Type C", "ToPublish Funnel : Digital Transformation and Collaboration", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Chemical Industry Associations", "5dc5867d2799a51cc0ff4786", "Publishing Funnel", "Type C", "ToPublish Funnel : Chemicals", "Chemicals & Materials", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Cleaning Chemicals", "5dc5867e2799a51cc0ff47aa", "Publishing Funnel", "Type C", "ToPublish Funnel : Chemicals", "Chemicals & Materials", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Chemicals", "5dc586642799a51cc0ff3f3a", "ToPublish Funnel", "Type A", "Chemicals & Materials", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Marina Operators", "5dc586712799a51cc0ff4372", "Publishing Funnel", "Type C", "ToPublish Funnel : Water Transport", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Pulp", "5dc5867f2799a51cc0ff47f2", "Publishing Funnel", "Type C", "ToPublish Funnel : Materials", "Chemicals & Materials", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Tour Operators", "5dc586742799a51cc0ff4492", "Publishing Funnel", "Type C", "ToPublish Funnel : Travel Agents & Retail", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Pharmaceutical Product Websites", "5dc586752799a51cc0ff44da", "Publishing Funnel", "Type C", "ToPublish Funnel : Life Sciences Manufacturers", "Healthcare", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Chartered Flight Brokers", "5dc586752799a51cc0ff44b6", "Publishing Funnel", "Type C", "ToPublish Funnel : Travel Agents & Retail", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Chemical Distributors", "5dc5867d2799a51cc0ff4762", "Publishing Funnel", "Type C", "ToPublish Funnel : Chemicals", "Chemicals & Materials", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Inorganic Chemicals", "5dc5867b2799a51cc0ff46ae", "Publishing Funnel", "Type C", "ToPublish Funnel : Chemicals", "Chemicals & Materials", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Chemical Preservatives", "5dc5867c2799a51cc0ff471a", "Publishing Funnel", "Type C", "ToPublish Funnel : Chemicals", "Chemicals & Materials", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Cruise Retail", "5dc586712799a51cc0ff4396", "Publishing Funnel", "Type C", "ToPublish Funnel : Water Transport", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Traditional Conglomerates", "5e01d2ae977ce86e4f48e1a1", "Publishing Funnel", "Type C", "ToPublish Funnel : Conglomerates", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Passenger Airlines", "5dc5866e2799a51cc0ff4276", "Publishing Funnel", "Type C", "ToPublish Funnel : Air Transport", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Magazines", "5dc586782799a51cc0ff45b2", "Publishing Funnel", "Type C", "ToPublish Funnel : Print & Publishing", "Media & Entertainment", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Leather Chemicals", "5dc5867d2799a51cc0ff473e", "Publishing Funnel", "Type C", "ToPublish Funnel : Chemicals", "Chemicals & Materials", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Currency Exchange Services", "5dc5866a2799a51cc0ff4156", "Publishing Funnel", "Type C", "ToPublish Funnel : Payments", "Financial Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Veterinary Health Products", "5dc586632799a51cc0ff3ef2", "Publishing Funnel", "Type C", "ToPublish Funnel : Animal Health", "Healthcare", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Textile Yarn", "5dc5867f2799a51cc0ff4816", "Publishing Funnel", "Type C", "ToPublish Funnel : Materials", "Chemicals & Materials", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Temples and Religious Trusts", "5e2e7066878707695825ca68", "Publishing Funnel", "Type C", "ToPublish Funnel : Religion", "Consumer Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Fitness and Wellness Centers", "5dc586632799a51cc0ff3ece", "Publishing Funnel", "Type C", "ToPublish Funnel : Healthcare Providers", "Healthcare", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Optimization Solvers", "5dc586662799a51cc0ff3fee", "ToPublish Funnel", "Type A", "IT Infrastructure & Services", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Insurance Risk Management", "5dc586692799a51cc0ff410e", "Publishing Funnel", "Type C", "ToPublish Funnel : Insurance", "Financial Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Fabricated Metal Products", "5f1673cc8787073b69e83835", "Publishing Funnel", "Type C", "ToPublish Funnel : Manufacturing", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Crop Research and Training Services", "5ebb515b8787076bbdadc3ef", "Publishing Funnel", "Type C", "ToPublish Funnel : Crops", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Travel and Hospitality Media and Events", "5e7d91578787076c90199e98", "Publishing Funnel", "Type C", "ToPublish Funnel : Rail Transport", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : RFID Equipment", "5eec56758787072db83ae3cb", "Publishing Funnel", "Type C", "ToPublish Funnel : Manufacturing", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Aircraft Recycling Services", "5f6c140b655da9b5761b4f70", "Publishing Funnel", "Type C", "ToPublish Funnel : Aerospace", "Aerospace Maritime & Defence", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Livestock", "5ebb4cf3977ce828692d5300", "ToPublish Funnel", "Type A", "Food Agriculture Fishing and Forestry", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Materials Services", "5dc586802799a51cc0ff486a", "Publishing Funnel", "Type C", "ToPublish Funnel : Materials", "Chemicals & Materials", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : IT Outsourcing Services for Insurance", "5e8d603a977ce816ebd66754", "Publishing Funnel", "Type C", "ToPublish Funnel : Insurance", "Financial Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Materials Research and Training Services", "5ea1269c8787075037374bed", "Publishing Funnel", "Type C", "ToPublish Funnel : Materials", "Chemicals & Materials", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Composites", "5dc5867f2799a51cc0ff47fe", "Publishing Funnel", "Type C", "ToPublish Funnel : Materials", "Chemicals & Materials", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Ship Component Manufacturers", "5e93d72edf77c2061174004e", "Publishing Funnel", "Type C", "ToPublish Funnel : Maritime", "Aerospace Maritime & Defence", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Conglomerates", "5e01d34a8787073b3ee38fd2", "ToPublish Funnel", "Type A", "Real Estate and Construction", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Aquaculture Farming", "5ebb5d238787076bbdadcb3c", "Publishing Funnel", "Type C", "ToPublish Funnel : Aquaculture", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Space Media", "5e93d466df62d7035793089b", "Publishing Funnel", "Type C", "ToPublish Funnel : Space", "Aerospace Maritime & Defence", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Industrial Pipes & Fittings", "5e9951a78787074c9261859b", "Publishing Funnel", "Type C", "ToPublish Funnel : Manufacturing", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Chemical Equipment Manufacturers", "5dc5867e2799a51cc0ff4792", "Publishing Funnel", "Type C", "ToPublish Funnel : Chemicals", "Chemicals & Materials", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Chemical Research Laboratories", "5dc5867d2799a51cc0ff476e", "Publishing Funnel", "Type C", "ToPublish Funnel : Chemicals", "Chemicals & Materials", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Crop Equipment", "5ebb504e8787076bbdadc383", "Publishing Funnel", "Type C", "ToPublish Funnel : Crops", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Livestock Trading", "5ebb5b1f977ce828692d5a12", "Publishing Funnel", "Type C", "ToPublish Funnel : Livestock", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Services for Aquaculture Farms", "5ebb5f288787076bbdadce07", "Publishing Funnel", "Type C", "ToPublish Funnel : Aquaculture", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Auto Consulting Services", "5f7551d5de5c4700f8d69a15", "Publishing Funnel", "Type C", "ToPublish Funnel : Electric Vehicles", "Automotive", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Services for Mining Industry", "5e1c40c0977ce806d8fbec0a", "Publishing Funnel", "Type C", "ToPublish Funnel : Mining", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Other Telecom Services", "5e49a36f8787074963803a2a", "Publishing Funnel", "Type C", "ToPublish Funnel : Telecom", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Minerals", "5dc5867e2799a51cc0ff47da", "Publishing Funnel", "Type C", "ToPublish Funnel : Materials", "Chemicals & Materials", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Clubs and Associations", "5e3bc78b977ce81595ce484d", "Publishing Funnel", "Type C", "ToPublish Funnel : Nonprofit", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Agriculture Media", "5ebb62ca977ce828692d6560", "Publishing Funnel", "Type C", "ToPublish Funnel : Crops", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : IT Content Platforms", "5e6b30978787070fe323ae8b", "Publishing Funnel", "Type C", "ToPublish Funnel : IT Services", "IT Infrastructure & Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Aircraft Manufacturers", "5e93280adf62d7035792f9ba", "Publishing Funnel", "Type B", "ToPublish Funnel : Aerospace", "Aerospace Maritime & Defence", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Healthcare Associations", "5eb3b6838787077a034d47f0", "Publishing Funnel", "Type C", "ToPublish Funnel : Life Sciences Manufacturers", "Healthcare", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Metalworking Machinery", "5e9950828787074c92617bbb", "Publishing Funnel", "Type C", "ToPublish Funnel : Manufacturing", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Industrial Vacuum Systems", "5ea11a85977ce8285d08a7f7", "Publishing Funnel", "Type C", "ToPublish Funnel : Manufacturing", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Materials Distributors", "5dc586802799a51cc0ff4846", "Publishing Funnel", "Type C", "ToPublish Funnel : Materials", "Chemicals & Materials", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Aquaculture Finance", "5ebb5df98787076bbdadccc9", "Publishing Funnel", "Type C", "ToPublish Funnel : Aquaculture", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Forestry Finance", "5ebb611e977ce828692d6281", "Publishing Funnel", "Type C", "ToPublish Funnel : Forestry", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Chemicals Media", "5ea125b0977ce8285d08fbb6", "Publishing Funnel", "Type C", "ToPublish Funnel : Chemicals", "Chemicals & Materials", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Ship Recycling Services", "5e93d8c7df77c2061174037d", "Publishing Funnel", "Type C", "ToPublish Funnel : Maritime", "Aerospace Maritime & Defence", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Animal Feed and Nutrition", "5ebb5a1a8787076bbdadc876", "Publishing Funnel", "Type C", "ToPublish Funnel : Livestock", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Auto Regulatory and Industry Bodies", "5f059ae3977ce866a2b588ae", "Publishing Funnel", "Type C", "ToPublish Funnel : Auto Components and Industry Bodies", "Automotive", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Hobbies", "5f1537a6977ce84a2dda5f12", "ToPublish Funnel", "Type A", "Consumer Services", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Real Estate Appraisal Services", "62905a292bab9223931044fa", "Publishing Funnel", "Type C", "ToPublish Funnel : Real Estate", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Forestry Equipment", "5ebb60d8977ce828692d6200", "Publishing Funnel", "Type C", "ToPublish Funnel : Forestry", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Healthcare Projects", "5eb3b779977ce846011329e8", "Publishing Funnel", "Type C", "ToPublish Funnel : Life Sciences Manufacturers", "Healthcare", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Cannabis Associations", "618b8ffb2a965f0dc5cf0960", "Publishing Funnel", "Type C", "ToPublish Funnel : Cannabis", "Healthcare", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Audio Services", "5f1ffab7977ce85064f786b4", "Publishing Funnel", "Type C", "ToPublish Funnel : Audio", "Hi-Tech", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Food Logistics", "628f2baf2bab9223930c3648", "Publishing Funnel", "Type C", "ToPublish Funnel : Food", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Personality Testing Websites", "608bf39de2985908ea337f3d", "Publishing Funnel", "Type C", "ToPublish Funnel : Mobile Apps", "IT Infrastructure & Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Mailroom Equipment", "5eec57c7977ce81064787ce6", "Publishing Funnel", "Type C", "ToPublish Funnel : Logistics", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Construction Equipment and Machinery", "629052881f184653c3e256d5", "Publishing Funnel", "Type C", "ToPublish Funnel : Construction", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Industrial Storage Tanks", "5e9953508787074c92619180", "Publishing Funnel", "Type C", "ToPublish Funnel : Manufacturing", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Ecommerce Sellers", "5e68c617977ce87bc51d5cfe", "Publishing Funnel", "Type C", "ToPublish Funnel : E-commerce & Retail", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Maritime Regulatory Agencies", "5e93d9ccdf77c20611740545", "Publishing Funnel", "Type C", "ToPublish Funnel : Maritime", "Aerospace Maritime & Defence", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Logistics Media", "5e7d900f8787076c9019951b", "Publishing Funnel", "Type C", "ToPublish Funnel : Logistics", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Culinary Schools", "628f2d9a2bab9223930c421c", "Publishing Funnel", "Type C", "ToPublish Funnel : Food", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Aquaculture Research and Training Services", "5ebb5ec6977ce828692d5ed8", "Publishing Funnel", "Type C", "ToPublish Funnel : Aquaculture", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Hacking Solutions", "5fbb9d33655da94555f5d20d", "Publishing Funnel", "Type C", "ToPublish Funnel : Cybersecurity", "IT Infrastructure & Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Healthcare Journals and News", "5efd7e5b977ce8058df56f54", "Publishing Funnel", "Type C", "ToPublish Funnel : Digital Health", "Healthcare", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : PC Software", "5e7839d7977ce8667d8834fa", "Publishing Funnel", "Type C", "ToPublish Funnel : PC Software", "IT Infrastructure & Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Livestock Finance", "5ebb5ac6977ce828692d59c7", "Publishing Funnel", "Type C", "ToPublish Funnel : Livestock", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Agriculture Trade Associations", "5ebb628d977ce828692d651a", "Publishing Funnel", "Type C", "ToPublish Funnel : Crops", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Environment Research and Training Services", "5ea1277587870750373755f2", "Publishing Funnel", "Type C", "ToPublish Funnel : Air Management", "Energy and Utilities", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Educational Supplies", "628f02481f184653c3dd5976", "Publishing Funnel", "Type C", "ToPublish Funnel : Higher Education", "Education", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Veterinary Healthcare Providers", "5e31055387870723567a3ac9", "Publishing Funnel", "Type C", "ToPublish Funnel : Animal Health", "Healthcare", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Services for Insect Farming", "5ebb5fd5977ce828692d606a", "Publishing Funnel", "Type C", "ToPublish Funnel : Insect Farming", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Government Space Agencies", "5e93d3c5df62d70357930807", "Publishing Funnel", "Type C", "ToPublish Funnel : Space", "Aerospace Maritime & Defence", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Insect Farming", "5ebb4d918787076bbdadc306", "ToPublish Funnel", "Type A", "Food Agriculture Fishing and Forestry", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : IT Event Organizers", "5eec55c18787072db83adfb4", "Publishing Funnel", "Type C", "ToPublish Funnel : IT Services", "IT Infrastructure & Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Foundations", "5e3bc6e2977ce81595ce45fb", "Publishing Funnel", "Type C", "ToPublish Funnel : Nonprofit", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Crop Inputs", "5ebb5008977ce828692d53fc", "Publishing Funnel", "Type C", "ToPublish Funnel : Crops", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Industrial Air Conditioning Systems", "5e99551a8787074c92619de7", "Publishing Funnel", "Type C", "ToPublish Funnel : Manufacturing", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Aquaculture Equipment", "5ebb5dab977ce828692d5d71", "Publishing Funnel", "Type C", "ToPublish Funnel : Aquaculture", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Diversified Materials", "5e396d9687870735e9c3b558", "Publishing Funnel", "Type C", "ToPublish Funnel : Materials", "Chemicals & Materials", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Heavy Electrical Equipment", "5f1669818787073b69e7f1f1", "Publishing Funnel", "Type C", "ToPublish Funnel : Manufacturing", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Real Estate Brokers", "629058d52bab922393103319", "Publishing Funnel", "Type B", "ToPublish Funnel : Real Estate", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Educational Publishers", "628f00cb1f184653c3dd5275", "Publishing Funnel", "Type C", "ToPublish Funnel : Higher Education", "Education", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Crop Trading", "5ebb5106977ce828692d5488", "Publishing Funnel", "Type C", "ToPublish Funnel : Crops", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Energy Training and Research Services", "5e93e46ddf62d7107486fbbe", "Publishing Funnel", "Type C", "ToPublish Funnel : Energy Storage", "Energy and Utilities", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Services for Livestock Farms", "5ebb5bbb977ce828692d5b3e", "Publishing Funnel", "Type C", "ToPublish Funnel : Livestock", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Forestry Research and Training Services", "5ebb61a8977ce828692d6318", "Publishing Funnel", "Type C", "ToPublish Funnel : Forestry", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Medical Products Manufacturing Machinery", "5ee9ab49977ce86d93db1a53", "Publishing Funnel", "Type C", "ToPublish Funnel : Life Sciences Manufacturers", "Healthcare", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Healthcare Foundations", "5eb3b6158787077a034d44aa", "Publishing Funnel", "Type C", "ToPublish Funnel : Life Sciences Manufacturers", "Healthcare", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Livestock Farming", "5ebb59ac8787076bbdadc80f", "Publishing Funnel", "Type C", "ToPublish Funnel : Livestock", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Optical Components", "5f5b42ccde5c47864d505c3d", "Publishing Funnel", "Type C", "ToPublish Funnel : Semiconductors and Electronics", "Hi-Tech", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Packaging Machinery", "5ea1183a977ce8285d089abd", "Publishing Funnel", "Type B", "ToPublish Funnel : Packaging", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Aircraft Engines", "5e9328dadf62d7035792f9d3", "Publishing Funnel", "Type C", "ToPublish Funnel : Aerospace", "Aerospace Maritime & Defence", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Pumps", "5e995202977ce83bbcddd0a1", "Publishing Funnel", "Type C", "ToPublish Funnel : Manufacturing", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Forestry Products Trading", "5ebb61618787076bbdadd10a", "Publishing Funnel", "Type C", "ToPublish Funnel : Forestry", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Aquaculture", "5ebb4d30977ce828692d5325", "ToPublish Funnel", "Type A", "Food Agriculture Fishing and Forestry", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Defense Media", "5ea1226a8787074b7184d4e7", "Publishing Funnel", "Type C", "ToPublish Funnel : Defense", "Aerospace Maritime & Defence", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Shipbuilders", "5e93d659df77c2061173ff3c", "Publishing Funnel", "Type C", "ToPublish Funnel : Maritime", "Aerospace Maritime & Defence", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Materials Equipment Manufacturers", "5dc586802799a51cc0ff4876", "Publishing Funnel", "Type C", "ToPublish Funnel : Materials", "Chemicals & Materials", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Auto Design and Testing Services", "5f059a6e977ce866a2b5862c", "Publishing Funnel", "Type C", "ToPublish Funnel : Auto Components and Industry Bodies", "Automotive", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : HR Content Platforms", "5e6b316b977ce82ba6db22da", "Publishing Funnel", "Type C", "ToPublish Funnel : HR and Freelance Tech", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Gifting Services", "5dc586812799a51cc0ff48be", "ToPublish Funnel", "Type A", "Consumer Services", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Aerospace Media", "5e932b6edf62d7035792fa56", "Publishing Funnel", "Type C", "ToPublish Funnel : Aerospace", "Aerospace Maritime & Defence", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Two Wheeler Rental Services", "5f4c6a19de5c47b4332dd7e2", "Publishing Funnel", "Type C", "ToPublish Funnel : Road Transport", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Ratings and Review Platforms", "5dc8465e977ce85f18553af1", "ToPublish Funnel", "Type A", "Consumer Services", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Insect Farming", "5ebb5f94977ce828692d5fe5", "Publishing Funnel", "Type C", "ToPublish Funnel : Insect Farming", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Leather Materials", "5dc5867f2799a51cc0ff47e6", "Publishing Funnel", "Type C", "ToPublish Funnel : Materials", "Chemicals & Materials", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Environment Research and Training Services", "5df19e43977ce807aee7c533", "Publishing Funnel", "Type C", "ToPublish Funnel : Waste & Water Management", "Energy and Utilities", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Chemical Services", "5dc5867d2799a51cc0ff477a", "Publishing Funnel", "Type C", "ToPublish Funnel : Chemicals", "Chemicals & Materials", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Traffic Management Products", "5eec57718787072db83aea8c", "Publishing Funnel", "Type C", "ToPublish Funnel : Road Transport", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Mobile VAS", "5e49a25c977ce8567b53e120", "Publishing Funnel", "Type C", "ToPublish Funnel : Telecom", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Diversified Chemicals", "5dc5867e2799a51cc0ff479e", "Publishing Funnel", "Type C", "ToPublish Funnel : Chemicals", "Chemicals & Materials", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Industrial Heating Systems", "5e9950d78787074c92617e6b", "Publishing Funnel", "Type C", "ToPublish Funnel : Manufacturing", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Online Rewards Websites", "5f83cd13de5c47a39fb0e72e", "Publishing Funnel", "Type C", "ToPublish Funnel : Mobile Apps", "IT Infrastructure & Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Government Entities", "5e3bc8f7977ce81595ce4bff", "Publishing Funnel", "Type C", "ToPublish Funnel : Government", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Aquaculture Trading", "5ebb5e59977ce828692d5e90", "Publishing Funnel", "Type C", "ToPublish Funnel : Aquaculture", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Aerospace Engineering and Design Services", "5e932a20df77c2061173edb4", "Publishing Funnel", "Type C", "ToPublish Funnel : Aerospace", "Aerospace Maritime & Defence", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Medical Schools", "5ee9abfe8787070507c7fae3", "Publishing Funnel", "Type C", "ToPublish Funnel : Digital Health", "Healthcare", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Timber Businesses", "5ebb606c8787076bbdadcfc5", "Publishing Funnel", "Type C", "ToPublish Funnel : Forestry", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Junk/Non-company Domains", "5eae5a2d977ce857ccf4eba9", "Publishing Funnel", "None", "ToPublish Funnel : Power Transmission & Distribution", "Energy and Utilities", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Logistics Training Services", "5e7d8f79977ce8102942fff0", "Publishing Funnel", "Type C", "ToPublish Funnel : Logistics", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Real Estate and Construction Media", "5f3e1b93de5c471d7d97c77a", "Publishing Funnel", "Type C", "ToPublish Funnel : Construction", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Materials Media", "5ea126138787075037374639", "Publishing Funnel", "Type C", "ToPublish Funnel : Materials", "Chemicals & Materials", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Print Services", "5e02149187870707942568c1", "Publishing Funnel", "Type C", "ToPublish Funnel : IT Services", "IT Infrastructure & Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Packaging and Labeling Services", "5ea118f0977ce8285d089d0b", "Publishing Funnel", "Type C", "ToPublish Funnel : Packaging", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Energy Media", "5e93e374df77c210c12d27ba", "Publishing Funnel", "Type C", "ToPublish Funnel : Energy Storage", "Energy and Utilities", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Industrial Fibers", "5dc5867f2799a51cc0ff480a", "Publishing Funnel", "Type C", "ToPublish Funnel : Materials", "Chemicals & Materials", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Livestock Equipment", "5ebb5a6c8787076bbdadc8a3", "Publishing Funnel", "Type C", "ToPublish Funnel : Livestock", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Aquaculture Feed and Nutrition", "5ebb5d658787076bbdadcb79", "Publishing Funnel", "Type C", "ToPublish Funnel : Aquaculture", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Crop Finance", "5ebb50b0977ce828692d5469", "Publishing Funnel", "Type C", "ToPublish Funnel : Crops", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Agriculture Regulatory Bodies", "5ebb6249977ce828692d6423", "Publishing Funnel", "Type C", "ToPublish Funnel : Crops", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Cannabis Testing Labs", "60812f5a475a3608d5074a58", "Publishing Funnel", "Type B", "ToPublish Funnel : Cannabis", "Healthcare", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Cannabis CRO Services", "619734839f44b410553755f1", "Publishing Funnel", "Type B", "ToPublish Funnel : Cannabis", "Healthcare", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Physical Security Equipment", "603dcf362f9fb40a654280a8", "Publishing Funnel", "Type C", "ToPublish Funnel : Physical Security", "Hi-Tech", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Pharmaceutical Distributors", "6310502ecdeab811c46cfab2", "Publishing Funnel", "Type B", "ToPublish Funnel : Life Sciences Manufacturers", "Healthcare", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Direct Selling", "640f12198dcd32470afbe800", "Publishing Funnel", "Type C", "ToPublish Funnel : E-commerce & Retail", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Real Estate Marketing Agencies", "62905c201f184653c3e2b60b", "Publishing Funnel", "Type C", "ToPublish Funnel : Real Estate", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing funnel : Retail Trade Associations", "640f15748dcd32470afc6280", "Publishing Funnel", "Type C", "ToPublish Funnel : Solutions to retailers and e-commerce", "Consumer Goods & Retail", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Retail Chains", "640f11668dcd32470afbcf3e", "Publishing Funnel", "Type C", "ToPublish Funnel : E-commerce & Retail", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Higher Education Institutions", "628f095c2bab9223930b5154", "Publishing Funnel", "Type B", "ToPublish Funnel : Higher Education", "Education", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Food NGOs", "628f2f4f2bab9223930c5598", "Publishing Funnel", "Type C", "ToPublish Funnel : Food", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Surveying & Mapping Services", "629050e31f184653c3e24e69", "Publishing Funnel", "Type C", "ToPublish Funnel : Construction", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Wholesalers", "640f10988272277685c0a951", "Publishing Funnel", "Type C", "ToPublish Funnel : E-commerce & Retail", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Real Estate Resellers", "629059b21f184653c3e289d8", "Publishing Funnel", "Type C", "ToPublish Funnel : Real Estate", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Aircraft and Aircraft Parts Distributors", "61b74da969cd0a054f1a387b", "Publishing Funnel", "Type C", "ToPublish Funnel : Aerospace", "Aerospace Maritime & Defence", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Title & Closing Services", "62905a961f184653c3e2946b", "Publishing Funnel", "Type C", "ToPublish Funnel : Real Estate", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Education NGOs", "628f01262bab9223930b1b8b", "Publishing Funnel", "Type C", "ToPublish Funnel : Higher Education", "Education", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Test Preparation Centres", "628efff62bab9223930b1540", "Publishing Funnel", "Type C", "ToPublish Funnel : Higher Education", "Education", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Cannabis Brands and Retailers", "60dda74cd12c740dc613b8fe", "Publishing Funnel", "Type B", "ToPublish Funnel : Cannabis", "Healthcare", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Business Associations", "603f2495c7ee410ab3b0efbb", "Publishing Funnel", "Type C", "ToPublish Funnel : Consulting Services", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Ship Retail", "5fd360cd655da92aaed58691", "Publishing Funnel", "Type C", "ToPublish Funnel : Maritime", "Aerospace Maritime & Defence", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Real Estate and Construction Regulators", "629052e71f184653c3e257e5", "Publishing Funnel", "Type C", "ToPublish Funnel : Construction", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : TV Home Shopping", "640f11d68dcd32470afbe010", "Publishing Funnel", "Type C", "ToPublish Funnel : E-commerce & Retail", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Services for Retailers", "640f153c8dcd32470afc5a03", "Publishing Funnel", "Type C", "ToPublish Funnel : Solutions to retailers and e-commerce", "Consumer Goods & Retail", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Serviced Offices", "62905ebd31d7ea2c6ffa45aa", "Publishing Funnel", "Type C", "ToPublish Funnel : Real Estate", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Retail Media and Events", "640f129f8272277685c0faed", "Publishing Funnel", "Type C", "ToPublish Funnel : E-commerce & Retail", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Retailers", "640f112c8272277685c0c286", "Publishing Funnel", "Type C", "ToPublish Funnel : E-commerce & Retail", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Pharmacies", "632d4eb3f77dfb52d9627e68", "Publishing Funnel", "Type C", "ToPublish Funnel : Life Sciences Manufacturers", "Healthcare", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Property Inventory Services", "62905bd91f184653c3e2a887", "Publishing Funnel", "Type C", "ToPublish Funnel : Real Estate", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Early Education & Child Care Chains", "628f12b11f184653c3ddcec4", "Publishing Funnel", "Type C", "ToPublish Funnel : Pre-K Education", "Education", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Afterschool Programs", "628f11151f184653c3ddc311", "Publishing Funnel", "Type C", "ToPublish Funnel : K-12 Education", "Education", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Architects", "629051462bab92239310016b", "Publishing Funnel", "Type C", "ToPublish Funnel : Construction", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Real Estate Multiple Listing Services", "62905e4d31d7ea2c6ffa42f7", "Publishing Funnel", "Type C", "ToPublish Funnel : Real Estate", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Open Databases", "602634a5de5c47896903c9e3", "Publishing Funnel", "Type C", "ToPublish Funnel : DaaS", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Educational Regulatory Bodies", "628f01ec1f184653c3dd5788", "Publishing Funnel", "Type C", "ToPublish Funnel : Higher Education", "Education", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : 3D Modelling and 3D Animation Services", "60879a12d014da08e2cffa49", "Publishing Funnel", "Type C", "ToPublish Funnel : 3D Technologies", "Hi-Tech", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Engineering Consulting", "63e23294f330dc551353d830", "Publishing Funnel", "Type C", "ToPublish Funnel : Consulting Services", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Vending Machines", "640f125e8dcd32470afbf197", "Publishing Funnel", "Type C", "ToPublish Funnel : E-commerce & Retail", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Cannabis Equipment", "619e1b50a6330042945bad99", "Publishing Funnel", "Type B", "ToPublish Funnel : Cannabis", "Healthcare", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Academic Tutoring", "628f09a91f184653c3dd8a1e", "Publishing Funnel", "Type C", "ToPublish Funnel : Higher Education", "Education", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Auto Contract Manufacturers", "64a6521b8920865d22478611", "Publishing Funnel", "Type C", "ToPublish Funnel : Auto Brands", "Automotive", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Generic Consumer Apps", "61d3fddd2bd1356e93ab537b", "Publishing Funnel", "Type C", "ToPublish Funnel : Mobile Apps", "IT Infrastructure & Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Shopping Malls & Centers", "640f119c8272277685c0d3a9", "Publishing Funnel", "Type C", "ToPublish Funnel : E-commerce & Retail", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : E-Commerce Support Services", "640f15078272277685c15e07", "Publishing Funnel", "Type C", "ToPublish Funnel : Solutions to retailers and e-commerce", "Consumer Goods & Retail", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Tenant Screening Services", "62905acd2bab92239310556a", "Publishing Funnel", "Type C", "ToPublish Funnel : Real Estate", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Foodservice Equipment", "628f29941f184653c3de6397", "Publishing Funnel", "Type C", "ToPublish Funnel : Food", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Real Estate and Construction Industry Associations", "629053671f184653c3e25a16", "Publishing Funnel", "Type C", "ToPublish Funnel : Construction", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Shared Accommodation", "629059ea1f184653c3e28d84", "Publishing Funnel", "Type C", "ToPublish Funnel : Real Estate", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Test Preparation Chains", "628f006c1f184653c3dd4f11", "Publishing Funnel", "Type C", "ToPublish Funnel : Higher Education", "Education", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Travel Agents & Retail", "5dc586322799a51cc0ff2de2", "ToPublish Funnel", "Type A", "Logistics Transportation Travel & Hospitality", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Electric Vehicles", "5dc585ee2799a51cc0ff121c", "ToPublish Funnel", "Type A", "Automotive", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Digital Health", "5dc585ed2799a51cc0ff11a4", "ToPublish Funnel", "Type A", "Healthcare", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Services for Healthcare Providers", "5dc586622799a51cc0ff3eb6", "Publishing Funnel", "Type B", "ToPublish Funnel : Healthcare Providers", "Healthcare", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Tobacco Products", "5dc5865e2799a51cc0ff3d2a", "Publishing Funnel", "Type C", "ToPublish Funnel : E-commerce & Retail", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Diversified Diagnostics", "5dc586612799a51cc0ff3e3e", "Publishing Funnel", "Type B", "ToPublish Funnel : Life Sciences Manufacturers", "Healthcare", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Forestry", "5ebb4dec977ce828692d5374", "ToPublish Funnel", "Type A", "Food Agriculture Fishing and Forestry", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Fashion Services", "5dc5866b2799a51cc0ff41b6", "ToPublish Funnel", "Type A", "Consumer Services", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : GIS and GPS", "5dc585f02799a51cc0ff1318", "ToPublish Funnel", "Type A", "Hi-Tech", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Dating & Matrimony", "5dc585e72799a51cc0ff0f10", "ToPublish Funnel", "Type A", "Consumer Services", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : ERP", "5dc585fa2799a51cc0ff1744", "ToPublish Funnel", "Type A", "Business Services", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Religion", "5e27f4e8977ce8750278173f", "ToPublish Funnel", "Type A", "Consumer Services", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Enterprise Storage", "5dc585fd2799a51cc0ff18e8", "ToPublish Funnel", "Type A", "IT Infrastructure & Services", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Search Engines", "5dc5865b2799a51cc0ff3c5e", "ToPublish Funnel", "Type A", "Consumer Services", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Rail Equipment", "5e8d634e977ce816ebd67bc0", "Publishing Funnel", "Type C", "ToPublish Funnel : Rail Transport", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Ship Design and Engineering Services", "5e93d7b7df62d70357930b9e", "Publishing Funnel", "Type C", "ToPublish Funnel : Maritime", "Aerospace Maritime & Defence", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Hotel Supplies", "603dd37b2f9fb40a6542ae92", "Publishing Funnel", "Type C", "ToPublish Funnel : Hotels", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Traditional Life Sciences Platforms & Tools", "5dc586622799a51cc0ff3eaa", "Publishing Funnel", "Type C", "ToPublish Funnel : Life Sciences Manufacturers", "Healthcare", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Finance & Accounting", "5dc585e62799a51cc0ff0e98", "ToPublish Funnel", "Type A", "Financial Services", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Livestock Research and Training Services", "5ebb5b7c977ce828692d5add", "Publishing Funnel", "Type C", "ToPublish Funnel : Livestock", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Insect Farming Equipment", "5ebb6021977ce828692d6115", "Publishing Funnel", "Type C", "ToPublish Funnel : Insect Farming", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Fasteners", "5e9953908787074c9261934c", "Publishing Funnel", "Type C", "ToPublish Funnel : Manufacturing", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Fitness Equipment Manufacturers", "5eb3b6d68787077a034d49c1", "Publishing Funnel", "Type C", "ToPublish Funnel : Life Sciences Manufacturers", "Healthcare", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Services for Crop Farming", "5ebb5275977ce828692d5584", "Publishing Funnel", "Type C", "ToPublish Funnel : Crops", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Marine Energy", "5dc5862b2799a51cc0ff2b66", "Publishing Funnel", "Type C", "ToPublish Funnel : Power Generation", "Energy and Utilities", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Maritime", "5dc5864b2799a51cc0ff36fa", "ToPublish Funnel", "Type A", "Aerospace Maritime & Defence", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Ship Repair and Management Services", "5e93d844df77c2061174026c", "Publishing Funnel", "Type C", "ToPublish Funnel : Maritime", "Aerospace Maritime & Defence", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Interior Designers", "62905f15269e1573780ab347", "Publishing Funnel", "Type C", "ToPublish Funnel : Real Estate", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Field Force Automation", "5dc585e62799a51cc0ff0ed4", "ToPublish Funnel", "Type A", "Business Services", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Mining", "5dc586462799a51cc0ff34de", "ToPublish Funnel", "Type A", "Real Estate and Construction", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Packaging", "5ea119c68787074b71849dbc", "ToPublish Funnel", "Type A", "Industrial Goods & Manufacturing", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Crop Farming", "5ebb4f83977ce828692d53c7", "Publishing Funnel", "Type C", "ToPublish Funnel : Crops", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Language Services", "5dc5865a2799a51cc0ff3c16", "Publishing Funnel", "Type C", "ToPublish Funnel : Digital Transformation and Collaboration", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : DaaS", "5dc585fa2799a51cc0ff17a4", "ToPublish Funnel", "Type A", "Business Services", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Museums & Galleries", "5dc5866d2799a51cc0ff423a", "Publishing Funnel", "Type C", "ToPublish Funnel : Leisure Activities", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Aviation Fuel Suppliers", "5dc5866e2799a51cc0ff42a6", "Publishing Funnel", "Type C", "ToPublish Funnel : Air Transport", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Blockchain", "5dc585e22799a51cc0ff0d0c", "ToPublish Funnel", "Type A", "ToPublish Funnel : Investment Industry", "Financial Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Oil & Gas Equipment", "5dc586432799a51cc0ff3406", "Publishing Funnel", "Type C", "ToPublish Funnel : Oil & Gas", "Energy and Utilities", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Enterprise Video Services", "5dc586512799a51cc0ff38f2", "Publishing Funnel", "Type C", "ToPublish Funnel : Video", "Media & Entertainment", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Cruise Catering Services", "5dc586712799a51cc0ff437e", "Publishing Funnel", "Type C", "ToPublish Funnel : Water Transport", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Artificial Intelligence", "5dc585e22799a51cc0ff0d00", "ToPublish Funnel", "Type A", "Hi-Tech", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Cybersecurity", "5dc585e22799a51cc0ff0ce8", "ToPublish Funnel", "Type A", "IT Infrastructure & Services", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Enterprise Networking", "5dc585f52799a51cc0ff154c", "ToPublish Funnel", "Type A", "IT Infrastructure & Services", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Oil & Gas", "5dc586412799a51cc0ff3322", "ToPublish Funnel", "Type A", "Energy and Utilities", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Air Management", "5dc5864b2799a51cc0ff36b2", "ToPublish Funnel", "Type A", "Energy and Utilities", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Traditional Nutraceuticals", "5dc586612799a51cc0ff3e62", "Publishing Funnel", "Type C", "ToPublish Funnel : Life Sciences Manufacturers", "Healthcare", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Power Generation", "5dc586402799a51cc0ff32da", "ToPublish Funnel", "Type A", "Energy and Utilities", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Print & Publishing", "5dc586102799a51cc0ff20b0", "ToPublish Funnel", "Type A", "Media & Entertainment", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Smart Grid", "5dc585f52799a51cc0ff1534", "ToPublish Funnel", "Type A", "Energy and Utilities", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Energy Efficiency", "5dc586412799a51cc0ff333a", "ToPublish Funnel", "Type A", "Energy and Utilities", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Energy Storage", "5dc586412799a51cc0ff3346", "ToPublish Funnel", "Type A", "Energy and Utilities", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Mobile Communication", "5dc585e62799a51cc0ff0e74", "ToPublish Funnel", "Type A", "Consumer Services", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Auto Retail & Aftersales", "5dc586122799a51cc0ff21c4", "ToPublish Funnel", "Type A", "Automotive", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Auto Tech", "5dc585f02799a51cc0ff1330", "ToPublish Funnel", "Type A", "Automotive", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Auto Retail & Aftersales", "640f0b808272277685bfe87e", "Publishing Funnel", "Type B", "ToPublish Funnel : Auto Retail & Aftersales", "Automotive", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Diversified Chemicals", "5dc586802799a51cc0ff483a", "Publishing Funnel", "Type C", "ToPublish Funnel : Materials", "Chemicals & Materials", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Construction Chemicals", "5dc5867c2799a51cc0ff4732", "Publishing Funnel", "Type C", "ToPublish Funnel : Chemicals", "Chemicals & Materials", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : E-commerce & Retail", "5dc585ec2799a51cc0ff1150", "ToPublish Funnel", "Type A", "Business Services", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Continuing Education", "5dc5863c2799a51cc0ff31ae", "ToPublish Funnel", "Type A", "Education", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : K-12 Education", "5dc5863c2799a51cc0ff3196", "ToPublish Funnel", "Type A", "Education", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Insurance", "5dc5860f2799a51cc0ff2068", "ToPublish Funnel", "Type A", "Financial Services", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Trucking", "5dc586722799a51cc0ff4402", "Publishing Funnel", "Type C", "ToPublish Funnel : Road Transport", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Manufacturing Services", "5e9954678787074c926199b8", "Publishing Funnel", "Type C", "ToPublish Funnel : Manufacturing", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Contract Manufacturers", "640f15a48272277685c17f84", "Publishing Funnel", "Type B", "ToPublish Funnel : Solutions to retailers and e-commerce", "Consumer Goods & Retail", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : BPO Services", "5dc5865a2799a51cc0ff3c0a", "Publishing Funnel", "Type B", "ToPublish Funnel : Marketing, Sales, Advertising and Customer Service", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Building Inspectors", "629051f11f184653c3e252a3", "Publishing Funnel", "Type C", "ToPublish Funnel : Construction", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : E-Commerce Affiliates", "640f12e98272277685c104ba", "Publishing Funnel", "Type C", "ToPublish Funnel : E-commerce & Retail", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Quantum Computing Services", "6426b01ef9bd4356646da2da", "Publishing Funnel", "Type C", "ToPublish Funnel : Quantum Computing", "Hi-Tech", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Bus Operators", "5dc586722799a51cc0ff43ea", "Publishing Funnel", "Type C", "ToPublish Funnel : Road Transport", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Mining Equipment", "5e1c4054878707729fd58fad", "Publishing Funnel", "Type C", "ToPublish Funnel : Mining", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Food Safety Testing", "628f2be81f184653c3de75d7", "Publishing Funnel", "Type C", "ToPublish Funnel : Food", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Auto Media", "640f0bcb8dcd32470afaeb8c", "Publishing Funnel", "Type C", "ToPublish Funnel : Auto Retail & Aftersales", "Automotive", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : AR VR", "5dc585dd2799a51cc0ff0a78", "ToPublish Funnel", "Type A", "Hi-Tech", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Food Industry Associations", "628f2f142bab9223930c5443", "Publishing Funnel", "Type C", "ToPublish Funnel : Food", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : NUI", "5dc585f52799a51cc0ff157c", "ToPublish Funnel", "Type A", "Hi-Tech", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Real Estate & Infrastructure Developers", "6290507d1f184653c3e24c6b", "Publishing Funnel", "Type B", "ToPublish Funnel : Construction", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Industrial Automation Equipment", "5e9954b58787074c92619b79", "Publishing Funnel", "Type B", "ToPublish Funnel : Manufacturing", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Manufacturing Industry Associations", "5f167438977ce856272c5c99", "Publishing Funnel", "Type C", "ToPublish Funnel : Manufacturing", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Physical Security Services", "5dc586512799a51cc0ff38da", "Publishing Funnel", "Type C", "ToPublish Funnel : Physical Security", "Hi-Tech", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Energy Efficiency", "5dc586442799a51cc0ff3442", "Publishing Funnel", "Type C", "ToPublish Funnel : Energy Efficiency", "Energy and Utilities", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : CMS plugins", "5f3a5c28977ce85e219ad973", "Publishing Funnel", "Type C", "ToPublish Funnel : Digital Transformation and Collaboration", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Parking Equipment", "5efab4ce977ce85069d0fe20", "Publishing Funnel", "Type C", "ToPublish Funnel : Road Transport", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Airport Retail", "5dc5866f2799a51cc0ff42e2", "Publishing Funnel", "Type C", "ToPublish Funnel : Air Transport", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Aviation Catering Services", "5dc5866e2799a51cc0ff42be", "Publishing Funnel", "Type C", "ToPublish Funnel : Air Transport", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Rail Training Services", "5dc586702799a51cc0ff4336", "Publishing Funnel", "Type C", "ToPublish Funnel : Rail Transport", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Non Destructive Testing Equipment", "5e9953d88787074c92619511", "Publishing Funnel", "Type C", "ToPublish Funnel : Manufacturing", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Real Estate and Construction Training Services", "5f3e1be9655da91b1fe70316", "Publishing Funnel", "Type C", "ToPublish Funnel : Construction", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Industrial Cables and Connectors", "5f16693c8787073b69e7f0bc", "Publishing Funnel", "Type C", "ToPublish Funnel : Manufacturing", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Industrial Cleaning equipment", "5f16735f8787073b69e835f5", "Publishing Funnel", "Type C", "ToPublish Funnel : Manufacturing", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Textile Machinery", "5fad1bb9de5c4755bcdd7bb5", "Publishing Funnel", "Type C", "ToPublish Funnel : Manufacturing", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Air Transport", "5dc586312799a51cc0ff2da6", "ToPublish Funnel", "Type A", "Logistics Transportation Travel & Hospitality", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Banking Equipment Manufacturers", "5dc586672799a51cc0ff4042", "Publishing Funnel", "Type C", "ToPublish Funnel : Banking and Lending", "Financial Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Road Transport", "5dc586322799a51cc0ff2dca", "ToPublish Funnel", "Type A", "Logistics Transportation Travel & Hospitality", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Real Estate", "5dc585ec2799a51cc0ff1138", "ToPublish Funnel", "Type A", "Real Estate and Construction", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : IoT", "5dc585e32799a51cc0ff0d24", "ToPublish Funnel", "Type A", "Hi-Tech", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Rail Transport", "5dc586312799a51cc0ff2db2", "ToPublish Funnel", "Type A", "Logistics Transportation Travel & Hospitality", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Smart Cars", "5dc585e12799a51cc0ff0c4c", "ToPublish Funnel", "Type A", "Automotive", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Hotel Hiring Services", "5dc586732799a51cc0ff4456", "Publishing Funnel", "Type C", "ToPublish Funnel : Hotels", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Art Training Services", "5e7d9281977ce8102943173b", "Publishing Funnel", "Type C", "ToPublish Funnel : Leisure Activities", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Food Processing & Packaging Equipment", "628f293e1f184653c3de5f5a", "Publishing Funnel", "Type C", "ToPublish Funnel : Food", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Environment Media", "5ea1272e87870750373753b6", "Publishing Funnel", "Type C", "ToPublish Funnel : Waste & Water Management", "Energy and Utilities", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Art Auctioneers", "5dc5866e2799a51cc0ff426a", "Publishing Funnel", "Type C", "ToPublish Funnel : Leisure Activities", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Loyalty Services", "5dc586522799a51cc0ff396a", "Publishing Funnel", "Type C", "ToPublish Funnel : Marketing, Sales, Advertising and Customer Service", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Cannabis Growers", "618218a36aa1d30b79bd4ae4", "Publishing Funnel", "Type C", "ToPublish Funnel : Crops", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Food Media", "628f2c2a1f184653c3de782d", "Publishing Funnel", "Type C", "ToPublish Funnel : Food", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Nonprofit", "5dc585f42799a51cc0ff14ec", "ToPublish Funnel", "Type A", "Real Estate and Construction", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Government", "5dc585ef2799a51cc0ff127c", "ToPublish Funnel", "Type A", "Real Estate and Construction", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Aircraft Cabin Interiors", "5e9329b4df62d7035792f9fb", "Publishing Funnel", "Type C", "ToPublish Funnel : Aerospace", "Aerospace Maritime & Defence", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Space Research Services", "5ef34f9f8787070bb8e5a53b", "Publishing Funnel", "Type C", "ToPublish Funnel : Space", "Aerospace Maritime & Defence", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Automotive Projects", "5fad1d83de5c4755bcdd8f8e", "Publishing Funnel", "Type C", "ToPublish Funnel : Auto Components and Industry Bodies", "Automotive", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Think Tanks", "5efeec278787075d7aefc1e9", "Publishing Funnel", "Type C", "ToPublish Funnel : Government", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Travel Products", "5dc586822799a51cc0ff48fa", "Publishing Funnel", "Type C", "ToPublish Funnel : Travel Agents & Retail", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Early Education & Child Care Centres", "628f127a2bab9223930b96f1", "Publishing Funnel", "Type C", "ToPublish Funnel : Pre-K Education", "Education", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Educational Support Services", "628f0a8a2bab9223930b5b9f", "Publishing Funnel", "Type C", "ToPublish Funnel : Higher Education", "Education", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Environment Campaigns", "5df19ec787870756a0bc3514", "Publishing Funnel", "Type C", "ToPublish Funnel : Waste & Water Management", "Energy and Utilities", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Food Retailers", "628f2a7b2bab9223930c2c9e", "Publishing Funnel", "Type C", "ToPublish Funnel : Food", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Services for Restaurants", "628f2a341f184653c3de6674", "Publishing Funnel", "Type C", "ToPublish Funnel : Food", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Food Regulatory Bodies", "628f2ec51f184653c3de8cd5", "Publishing Funnel", "Type C", "ToPublish Funnel : Food", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Hospitals", "5dc586472799a51cc0ff3562", "Publishing Funnel", "Type C", "ToPublish Funnel : Healthcare Providers", "Healthcare", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Oil & Gas Downstream", "5dc586432799a51cc0ff33e2", "Publishing Funnel", "Type C", "ToPublish Funnel : Oil & Gas", "Energy and Utilities", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Biopharma Outsourcing", "5dc5861e2799a51cc0ff2638", "Publishing Funnel", "Type B", "ToPublish Funnel : Life Sciences Manufacturers", "Healthcare", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : K-12 Schools", "628f10a92bab9223930b8cae", "Publishing Funnel", "Type C", "ToPublish Funnel : K-12 Education", "Education", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Chemicals Research and Training Services", "5ea1265587870750373747dd", "Publishing Funnel", "Type C", "ToPublish Funnel : Chemicals", "Chemicals & Materials", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Rail Infrastructure Managers", "5dc586702799a51cc0ff434e", "Publishing Funnel", "Type C", "ToPublish Funnel : Rail Transport", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Compressors", "5e99524d977ce83bbcddd25a", "Publishing Funnel", "Type C", "ToPublish Funnel : Manufacturing", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Metals and Alloys", "5dc5867e2799a51cc0ff47ce", "Publishing Funnel", "Type C", "ToPublish Funnel : Materials", "Chemicals & Materials", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Alternative Medicine Products", "5dc586622799a51cc0ff3e7a", "Publishing Funnel", "Type C", "ToPublish Funnel : Life Sciences Manufacturers", "Healthcare", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : IT Services", "5dc5861f2799a51cc0ff26a4", "Publishing Funnel", "Type B", "ToPublish Funnel : Enterprise Networking", "IT Infrastructure & Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Building Materials", "5dc586842799a51cc0ff4996", "Publishing Funnel", "Type B", "ToPublish Funnel : Construction", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Construction Management Services", "6290523f2bab92239310065d", "Publishing Funnel", "Type C", "ToPublish Funnel : Construction", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Passenger Rail Operators", "5dc5866f2799a51cc0ff4312", "Publishing Funnel", "Type C", "ToPublish Funnel : Rail Transport", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Polymer Additives", "5dc5867c2799a51cc0ff470e", "Publishing Funnel", "Type C", "ToPublish Funnel : Chemicals", "Chemicals & Materials", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Pre-K Education", "628f12f32bab9223930b99cb", "ToPublish Funnel", "Type A", "Education", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Aerospace Maritime and Defense Composites", "5dc586492799a51cc0ff363a", "Publishing Funnel", "Type C", "ToPublish Funnel : Maritime", "Aerospace Maritime & Defence", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Corporate Travel Management Services", "5dc586742799a51cc0ff4486", "Publishing Funnel", "Type C", "ToPublish Funnel : Travel Agents & Retail", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Inland Water Freight", "5dc586722799a51cc0ff43ba", "Publishing Funnel", "Type C", "ToPublish Funnel : Water Transport", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : CEP", "5dc586732799a51cc0ff441a", "Publishing Funnel", "Type C", "ToPublish Funnel : Logistics", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Industrial Ventilation Systems", "5e9951368787074c926180d3", "Publishing Funnel", "Type C", "ToPublish Funnel : Manufacturing", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Maritime Training Services", "5e7d9225977ce810294313bf", "Publishing Funnel", "Type C", "ToPublish Funnel : Maritime", "Aerospace Maritime & Defence", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Travel Blogs", "5dc586752799a51cc0ff44ce", "Publishing Funnel", "Type C", "ToPublish Funnel : Travel Agents & Retail", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Yacht Brokers", "5dc586752799a51cc0ff44c2", "Publishing Funnel", "Type C", "ToPublish Funnel : Travel Agents & Retail", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Telecom Infrastructure", "5e49a4fd8787074963803a52", "Publishing Funnel", "Type C", "ToPublish Funnel : Telecom", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Hotel Management Services", "5dc586732799a51cc0ff444a", "Publishing Funnel", "Type C", "ToPublish Funnel : Hotels", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Road Transport Training and Assessment Services", "5e7d91e28787076c9019a44a", "Publishing Funnel", "Type C", "ToPublish Funnel : Road Transport", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Industrial Safety", "5f166a198787073b69e7f5f0", "Publishing Funnel", "Type B", "ToPublish Funnel : Manufacturing", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Airport Operators", "5dc5866e2799a51cc0ff428e", "Publishing Funnel", "Type C", "ToPublish Funnel : Air Transport", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Fashion Accessories", "5dc586412799a51cc0ff336a", "Publishing Funnel", "Type C", "ToPublish Funnel : E-commerce & Retail", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Surfactants", "5dc5867b2799a51cc0ff46de", "Publishing Funnel", "Type C", "ToPublish Funnel : Chemicals", "Chemicals & Materials", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Flavors and Fragrances", "5dc5867e2799a51cc0ff47c2", "Publishing Funnel", "Type C", "ToPublish Funnel : Chemicals", "Chemicals & Materials", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Freight Forwarders", "5dc5866f2799a51cc0ff4306", "Publishing Funnel", "Type B", "ToPublish Funnel : Rail Transport", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Destructive Testing Equipment", "5e9954348787074c9261987a", "Publishing Funnel", "Type C", "ToPublish Funnel : Manufacturing", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Amusement Park Equipment", "5e8d63f6977ce816ebd67f0d", "Publishing Funnel", "Type C", "ToPublish Funnel : Leisure Activities", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : GRC Services", "5dc5864f2799a51cc0ff3826", "Publishing Funnel", "Type C", "ToPublish Funnel : GRC", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Hydro Power", "5dc586282799a51cc0ff2a16", "Publishing Funnel", "Type C", "ToPublish Funnel : Power Generation", "Energy and Utilities", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Geothermal Energy", "5dc586292799a51cc0ff2ab2", "Publishing Funnel", "Type C", "ToPublish Funnel : Power Generation", "Energy and Utilities", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Hotel Entertainment Services", "5dc586742799a51cc0ff446e", "Publishing Funnel", "Type C", "ToPublish Funnel : Hotels", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Cruise Hiring Services", "5dc586712799a51cc0ff43a2", "Publishing Funnel", "Type C", "ToPublish Funnel : Water Transport", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Life Sciences Manufacturers", "5dc5865f2799a51cc0ff3d8a", "ToPublish Funnel", "Type A", "Healthcare", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : HR and Freelance Tech", "5dc585dc2799a51cc0ff0a30", "ToPublish Funnel", "Type A", "Business Services", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Sports", "5dc585e72799a51cc0ff0f1c", "ToPublish Funnel", "Type A", "Consumer Services", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Crops", "5ebb4c938787076bbdadc2db", "ToPublish Funnel", "Type A", "Food Agriculture Fishing and Forestry", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Insurance Distribution", "5dc5866a2799a51cc0ff411a", "Publishing Funnel", "Type C", "ToPublish Funnel : Insurance", "Financial Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Ship Engines", "5e93d6dddf77c2061173ffd8", "Publishing Funnel", "Type C", "ToPublish Funnel : Maritime", "Aerospace Maritime & Defence", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Rainwater Harvesting", "62973d17b1f8fa5aee554fbf", "Publishing Funnel", "Type C", "ToPublish Funnel : Waste & Water Management", "Energy and Utilities", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Rail Catering Services", "5dc586702799a51cc0ff432a", "Publishing Funnel", "Type C", "ToPublish Funnel : Rail Transport", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : 3D Printing and 3D Scanning Services", "5dc586502799a51cc0ff386e", "Publishing Funnel", "Type C", "ToPublish Funnel : 3D Technologies", "Hi-Tech", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Sports Academies", "61835d9d37dbc50dad6cfc49", "Publishing Funnel", "Type C", "ToPublish Funnel : Sports", "Consumer Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Gaming", "5dc585f62799a51cc0ff15ac", "ToPublish Funnel", "Type A", "Media & Entertainment", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Events Management", "5dc585f42799a51cc0ff1504", "ToPublish Funnel", "Type A", "Media & Entertainment", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : GRC", "5dc585eb2799a51cc0ff10d8", "ToPublish Funnel", "Type A", "Business Services", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Edutainment", "628f11482bab9223930b8fea", "Publishing Funnel", "Type C", "ToPublish Funnel : Pre-K Education", "Education", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Industrial Machinery", "5f1669d18787073b69e7f3ac", "Publishing Funnel", "Type C", "ToPublish Funnel : Manufacturing", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Packaging Products", "5ea118ad8787074b7184999a", "Publishing Funnel", "Type C", "ToPublish Funnel : Packaging", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Traditional Pharmaceuticals", "5dc5861d2799a51cc0ff262c", "Publishing Funnel", "Type C", "ToPublish Funnel : Life Sciences Manufacturers", "Healthcare", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Electronic Components", "5dc586552799a51cc0ff3a72", "Publishing Funnel", "Type C", "ToPublish Funnel : Semiconductors and Electronics", "Hi-Tech", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Semiconductors and Electronics", "5dc585e62799a51cc0ff0e80", "ToPublish Funnel", "Type A", "Hi-Tech", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Semiconductor Design and Manufacturing Services", "5dc586562799a51cc0ff3a7e", "Publishing Funnel", "Type C", "ToPublish Funnel : Semiconductors and Electronics", "Hi-Tech", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Micro Electro Mechanical Systems", "5f7a9b1fde5c471d2da86d63", "Publishing Funnel", "Type A", "ToPublish Funnel : Semiconductors and Electronics", "Hi-Tech", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Electronic Design Automation Tools", "5dc586842799a51cc0ff49ae", "Publishing Funnel", "Type A", "ToPublish Funnel : Semiconductors and Electronics", "Hi-Tech", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Services for Film & TV", "5dc586772799a51cc0ff4576", "Publishing Funnel", "Type C", "ToPublish Funnel : Film & TV", "Media & Entertainment", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Services for Gaming", "5dc5867a2799a51cc0ff467e", "Publishing Funnel", "Type C", "ToPublish Funnel : Gaming", "Media & Entertainment", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Services for Print & Publishing", "5dc586782799a51cc0ff45be", "Publishing Funnel", "Type C", "ToPublish Funnel : Print & Publishing", "Media & Entertainment", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Book Publishers", "5dc586352799a51cc0ff2eea", "Publishing Funnel", "Type C", "ToPublish Funnel : Print & Publishing", "Media & Entertainment", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Event Venues", "5dc586582799a51cc0ff3b3e", "Publishing Funnel", "Type C", "ToPublish Funnel : Events Management", "Media & Entertainment", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Gambling Services", "5dc5865a2799a51cc0ff3bda", "Publishing Funnel", "Type C", "ToPublish Funnel : Gambling", "Media & Entertainment", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Music Equipment", "5dc5865e2799a51cc0ff3d4e", "Publishing Funnel", "Type C", "ToPublish Funnel : E-commerce & Retail", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Record Labels", "5dc586782799a51cc0ff45e2", "Publishing Funnel", "Type C", "ToPublish Funnel : Music", "Media & Entertainment", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : TV Broadcasting Services", "5dc586772799a51cc0ff455e", "Publishing Funnel", "Type C", "ToPublish Funnel : Film & TV", "Media & Entertainment", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : TV Networks", "5dc586762799a51cc0ff4552", "Publishing Funnel", "Type C", "ToPublish Funnel : Film & TV", "Media & Entertainment", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Games", "5dc5867a2799a51cc0ff468a", "Publishing Funnel", "Type C", "ToPublish Funnel : Gaming", "Media & Entertainment", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Movie Theaters", "5dc586762799a51cc0ff4546", "Publishing Funnel", "Type C", "ToPublish Funnel : Film & TV", "Media & Entertainment", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Services for Recorded Music", "5dc586792799a51cc0ff4612", "Publishing Funnel", "Type C", "ToPublish Funnel : Music", "Media & Entertainment", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Music Bands", "5dc586792799a51cc0ff4636", "Publishing Funnel", "Type C", "ToPublish Funnel : Music", "Media & Entertainment", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Services for Artists", "5dc586792799a51cc0ff461e", "Publishing Funnel", "Type C", "ToPublish Funnel : Music", "Media & Entertainment", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Music Publishers", "5dc586782799a51cc0ff45ee", "Publishing Funnel", "Type C", "ToPublish Funnel : Music", "Media & Entertainment", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Newspapers", "5dc586782799a51cc0ff45a6", "Publishing Funnel", "Type C", "ToPublish Funnel : Print & Publishing", "Media & Entertainment", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Film & TV Equipment", "5dc586772799a51cc0ff456a", "Publishing Funnel", "Type C", "ToPublish Funnel : Film & TV", "Media & Entertainment", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Film Festivals and Societies", "5dc586772799a51cc0ff4582", "Publishing Funnel", "Type C", "ToPublish Funnel : Film & TV", "Media & Entertainment", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Media Download Websites", "603f266f2d39010a916ac50e", "Publishing Funnel", "Type C", "ToPublish Funnel : Film & TV", "Media & Entertainment", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Live Performances", "5dc586772799a51cc0ff459a", "Publishing Funnel", "Type C", "ToPublish Funnel : Film & TV", "Media & Entertainment", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Music Festivals and Associations", "5dc5867a2799a51cc0ff464e", "Publishing Funnel", "Type C", "ToPublish Funnel : Music", "Media & Entertainment", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Book Retail", "5dc586782799a51cc0ff45d6", "Publishing Funnel", "Type C", "ToPublish Funnel : Print & Publishing", "Media & Entertainment", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Film Schools", "5dc586772799a51cc0ff458e", "Publishing Funnel", "Type C", "ToPublish Funnel : Film & TV", "Media & Entertainment", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Live Music Promoters", "5dc586792799a51cc0ff45fa", "Publishing Funnel", "Type C", "ToPublish Funnel : Music", "Media & Entertainment", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Music Retail", "5dc586792799a51cc0ff4606", "Publishing Funnel", "Type C", "ToPublish Funnel : Music", "Media & Entertainment", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Journalism Schools", "5ea127c187870750373757dd", "Publishing Funnel", "Type C", "ToPublish Funnel : Film & TV", "Media & Entertainment", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Gaming Hardware", "640f10ea8dcd32470afbb8d2", "Publishing Funnel", "Type C", "ToPublish Funnel : Gaming", "Media & Entertainment", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Print & Publishing Regulatory and Industry Bodies", "5f1ffa0e878707466ba5e131", "Publishing Funnel", "Type C", "ToPublish Funnel : Print & Publishing", "Media & Entertainment", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Radio Broadcasting Equipment", "5dc5867a2799a51cc0ff4672", "Publishing Funnel", "Type C", "ToPublish Funnel : Radio and Podcasting", "Media & Entertainment", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Services for Radio Industry", "5dc5867a2799a51cc0ff4666", "Publishing Funnel", "Type C", "ToPublish Funnel : Radio and Podcasting", "Media & Entertainment", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Print & Publishing Equipment", "5dc586782799a51cc0ff45ca", "Publishing Funnel", "Type C", "ToPublish Funnel : Print & Publishing", "Media & Entertainment", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Services for Live Music", "5dc586792799a51cc0ff4642", "Publishing Funnel", "Type C", "ToPublish Funnel : Music", "Media & Entertainment", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Music Schools", "5dc586792799a51cc0ff462a", "Publishing Funnel", "Type C", "ToPublish Funnel : Music", "Media & Entertainment", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Waste & Water Management", "5dc5861b2799a51cc0ff2530", "Publishing Funnel", "Type C", "ToPublish Funnel : Waste & Water Management", "Energy and Utilities", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Hotels", "5dc586732799a51cc0ff443e", "Publishing Funnel", "Type C", "ToPublish Funnel : Hotels", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Supply Chain Services", "5dc586532799a51cc0ff3982", "Publishing Funnel", "Type C", "ToPublish Funnel : Supply Chain Management", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Turbines", "5e9952918787074c92618cf7", "Publishing Funnel", "Type C", "ToPublish Funnel : Manufacturing", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Barcode Generators", "5eec58578787072db83aef25", "Publishing Funnel", "Type C", "ToPublish Funnel : NUI", "Hi-Tech", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Fashion Services", "5dc586822799a51cc0ff4906", "Publishing Funnel", "Type C", "ToPublish Funnel : Fashion Services", "Consumer Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Pet Services", "5ea7f42f8787073a9e71ebf3", "ToPublish Funnel", "Type C", "Consumer Services", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Food Distributors", "628f2b792bab9223930c3517", "Publishing Funnel", "Type C", "ToPublish Funnel : Food", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Oilfield Services", "5dc586432799a51cc0ff33ee", "Publishing Funnel", "Type C", "ToPublish Funnel : Oil & Gas", "Energy and Utilities", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Materials Research Laboratories", "5dc586802799a51cc0ff4852", "Publishing Funnel", "Type C", "ToPublish Funnel : Materials", "Chemicals & Materials", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Waste & Water Management", "5dc586022799a51cc0ff1aa4", "ToPublish Funnel", "Type A", "Energy and Utilities", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Alcoholic Beverage Products", "5dc586342799a51cc0ff2eae", "Publishing Funnel", "Type B", "ToPublish Funnel : Food", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Baby & Kids Products", "5dc5865e2799a51cc0ff3d66", "Publishing Funnel", "Type C", "ToPublish Funnel : E-commerce & Retail", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Audio", "5f15334e87870729b7aa9622", "ToPublish Funnel", "Type A", "Hi-Tech", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Footwear Brands", "5dc586412799a51cc0ff335e", "Publishing Funnel", "Type C", "ToPublish Funnel : E-commerce & Retail", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : ERP Services", "5dc586552799a51cc0ff3a2a", "Publishing Funnel", "Type C", "ToPublish Funnel : ERP", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Service Providers to Banks & Borrowers", "5dc586672799a51cc0ff4036", "Publishing Funnel", "Type C", "ToPublish Funnel : Banking and Lending", "Financial Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Maritime Shipping", "5dc586712799a51cc0ff43ae", "Publishing Funnel", "Type C", "ToPublish Funnel : Water Transport", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Nutrition Consulting Services", "628f2e302bab9223930c4f06", "Publishing Funnel", "Type C", "ToPublish Funnel : Food", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Food Processing", "5dc586422799a51cc0ff33ca", "Publishing Funnel", "Type C", "ToPublish Funnel : Food", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Medical Supplies and Consumables", "666690e98531f9381d5b5aa3", "Publishing Funnel", "Type C", "ToPublish Funnel : Life Sciences Manufacturers", "Healthcare", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Open Source", "5dc586112799a51cc0ff211c", "ToPublish Funnel", "Type A", "IT Infrastructure & Services", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Semiconductor Manufacturing Equipment", "5dc586572799a51cc0ff3aea", "Publishing Funnel", "Type C", "ToPublish Funnel : Semiconductors and Electronics", "Hi-Tech", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Medical Tourism", "5dc586632799a51cc0ff3ec2", "Publishing Funnel", "Type C", "ToPublish Funnel : Healthcare Providers", "Healthcare", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Diversified Semiconductors", "5dc586552799a51cc0ff3a66", "Publishing Funnel", "Type C", "ToPublish Funnel : Semiconductors and Electronics", "Hi-Tech", "CENTRAL FUNNEL", "SR", ""],
    ["Test funnel", "5dc586052799a51cc0ff1c48", "Other Funnel", "None", "CPT Workdone Funnel", "Publishing Funnel : Inappropriate Content", "CENTRAL FUNNEL", "Other", ""],
    ["ToPublish Funnel : Higher Education", "5dc5863c2799a51cc0ff31a2", "ToPublish Funnel", "Type A", "Education", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Services for Forest and Wildlife", "5ebb61f48787076bbdadd21b", "Publishing Funnel", "Type C", "ToPublish Funnel : Forestry", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Construction Contractors", "6290519b2bab922393100279", "Publishing Funnel", "Type C", "ToPublish Funnel : Construction", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Semiconductor and Photonic Materials", "5dc586552799a51cc0ff3a5a", "Publishing Funnel", "Type C", "ToPublish Funnel : Semiconductors and Electronics", "Hi-Tech", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Blockchain Content Platforms", "5dc586452799a51cc0ff348a", "Publishing Funnel", "Type C", "ToPublish Funnel : Blockchain", "Hi-Tech", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Food", "628f309c2bab9223930c5e4f", "ToPublish Funnel", "Type A", "Food Agriculture Fishing and Forestry", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Social Platforms", "5dc585e62799a51cc0ff0e68", "ToPublish Funnel", "Type A", "Media & Entertainment", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Theme & Amusement Parks", "5dc5866d2799a51cc0ff422e", "Publishing Funnel", "Type C", "ToPublish Funnel : Leisure Activities", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Medical Research Labs", "5ee9ab988787070507c7f8bb", "Publishing Funnel", "Type C", "ToPublish Funnel : Life Sciences Manufacturers", "Healthcare", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Clinical Laboratories", "5dc586642799a51cc0ff3f2e", "Publishing Funnel", "Type C", "ToPublish Funnel : Healthcare Providers", "Healthcare", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Property Management Services", "62906012269e1573780ab96d", "Publishing Funnel", "Type C", "ToPublish Funnel : Real Estate", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : VR Arcades", "5dc5865b2799a51cc0ff3c22", "Publishing Funnel", "Type C", "ToPublish Funnel : AR VR", "Hi-Tech", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Medical Device Distributors", "632d4e64f77dfb52d9627392", "Publishing Funnel", "Type C", "ToPublish Funnel : Life Sciences Manufacturers", "Healthcare", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Refractories", "6151567d8e14560d38cf4c2c", "Publishing Funnel", "Type C", "ToPublish Funnel : Materials", "Chemicals & Materials", "CENTRAL FUNNEL", "SR", ""],
    ["Aerospace Maritime & Defence", "5dc585f32799a51cc0ff1474", "Industry Funnel", "Regular", "Real Estate and Construction", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "Discovery", "13"],
    ["Automotive", "5dc585f22799a51cc0ff13fc", "Industry Funnel", "Regular", "Real Estate and Construction", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "Discovery", "14"],
    ["Publishing Funnel : Asset Finance", "5dc586332799a51cc0ff2e72", "Publishing Funnel", "Type B", "ToPublish Funnel : Banking and Lending", "Financial Services", "CENTRAL FUNNEL", "SR", ""],
    ["Consumer Goods & Retail", "5dc585f32799a51cc0ff1444", "Industry Funnel", "Regular", "Real Estate and Construction", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "Discovery", "2"],
    ["Financial Services", "5dc585f22799a51cc0ff13cc", "Industry Funnel", "Regular", "Real Estate and Construction", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "Discovery", "7"],
    ["Business Services", "5dc5860e2799a51cc0ff2008", "Industry Funnel", "Regular", "Real Estate and Construction", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "Discovery", "1"],
    ["Energy and Utilities", "5dc585f22799a51cc0ff13d8", "Industry Funnel", "Regular", "Real Estate and Construction", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "Discovery", "15"],
    ["Chemicals & Materials", "5dc585f32799a51cc0ff1480", "Industry Funnel", "Regular", "Real Estate and Construction", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "Discovery", "4"],
    ["Consumer Services", "5dc5860e2799a51cc0ff1ffc", "Industry Funnel", "Regular", "Real Estate and Construction", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "Discovery", "3"],
    ["Education", "5dc585f22799a51cc0ff13e4", "Industry Funnel", "Regular", "Real Estate and Construction", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "Discovery", "5"],
    ["Healthcare", "5dc585f22799a51cc0ff13c0", "Industry Funnel", "Regular", "Real Estate and Construction", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "Discovery", "8"],
    ["Hi-Tech", "5dc586132799a51cc0ff21f4", "Industry Funnel", "Regular", "Real Estate and Construction", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "Discovery", "17"],
    ["Food Agriculture Fishing and Forestry", "5dc585f22799a51cc0ff1408", "Industry Funnel", "Regular", "Real Estate and Construction", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "Discovery", "6"],
    ["Logistics Transportation Travel & Hospitality", "5dc585f22799a51cc0ff13f0", "Industry Funnel", "Regular", "Real Estate and Construction", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "Discovery", "9"],
    ["Media & Entertainment", "5dc585f22799a51cc0ff1414", "Industry Funnel", "Regular", "Real Estate and Construction", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "Discovery", "10"],
    ["IT Infrastructure & Services", "5dc5860e2799a51cc0ff1fe4", "Industry Funnel", "Regular", "Real Estate and Construction", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "Discovery", "16"],
    ["Industrial Goods & Manufacturing", "5dc585f32799a51cc0ff1468", "Industry Funnel", "Regular", "Real Estate and Construction", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "Discovery", "12"],
    ["Real Estate and Construction", "5dc585f32799a51cc0ff142c", "Industry Funnel", "Regular", "Industrial Goods & Manufacturing", "Real Estate and Construction", "CENTRAL FUNNEL", "Discovery", "11"],
    ["Publishing Funnel : Investment Research Services", "5dc586682799a51cc0ff408a", "Publishing Funnel", "Type C", "ToPublish Funnel : Investment Industry", "Financial Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Credit Rating Agencies", "5dc586682799a51cc0ff407e", "Publishing Funnel", "Type C", "ToPublish Funnel : Investment Industry", "Financial Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Asset Management", "5dc586682799a51cc0ff4072", "Publishing Funnel", "Type B", "ToPublish Funnel : Investment Industry", "Financial Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Financial Exchanges", "5dc586682799a51cc0ff40a2", "Publishing Funnel", "Type B", "ToPublish Funnel : Investment Industry", "Financial Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Investment Consultants", "5dc586672799a51cc0ff405a", "Publishing Funnel", "Type C", "ToPublish Funnel : Investment Industry", "Financial Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Registrar and Transfer Agents", "5dc586682799a51cc0ff40ba", "Publishing Funnel", "Type C", "ToPublish Funnel : Investment Industry", "Financial Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Post-Trade Services", "5dc586682799a51cc0ff40ae", "Publishing Funnel", "Type C", "ToPublish Funnel : Investment Industry", "Financial Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Brokers and Dealers", "5dc586682799a51cc0ff4096", "Publishing Funnel", "Type C", "ToPublish Funnel : Investment Industry", "Financial Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Placement Agents", "5dc586672799a51cc0ff4066", "Publishing Funnel", "Type C", "ToPublish Funnel : Investment Industry", "Financial Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Financial Services Industry Associations", "5dc5866b2799a51cc0ff419e", "Publishing Funnel", "Type C", "ToPublish Funnel : Payments", "Financial Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Financial News Portals and Data Aggregators", "5e9ea0b9977ce8771018783e", "Publishing Funnel", "Type C", "ToPublish Funnel : Payments", "Financial Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : FinTech Events", "603dd11b2f9fb40a65429182", "Publishing Funnel", "Type C", "ToPublish Funnel : Payments", "Financial Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Business Brokers", "5dc586692799a51cc0ff40d2", "Publishing Funnel", "Type C", "ToPublish Funnel : Investment Industry", "Financial Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : REITs", "5dc586692799a51cc0ff40c6", "Publishing Funnel", "Type C", "ToPublish Funnel : Investment Industry", "Financial Services", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Facility Management", "5dc585ff2799a51cc0ff19c0", "ToPublish Funnel", "Type A", "Business Services", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Services for Investment Industry", "5dc5866b2799a51cc0ff4186", "Publishing Funnel", "Type C", "ToPublish Funnel : Investment Industry", "Financial Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Field Force Services", "5dc586512799a51cc0ff3916", "Publishing Funnel", "Type C", "ToPublish Funnel : Field Force Automation", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Port Operators", "5dc586722799a51cc0ff43d2", "Publishing Funnel", "Type C", "ToPublish Funnel : Water Transport", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Bioenergy", "5dc586202799a51cc0ff271c", "Publishing Funnel", "Type C", "ToPublish Funnel : Power Generation", "Energy and Utilities", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Construction", "5dc5863e2799a51cc0ff3232", "ToPublish Funnel", "Type A", "Real Estate and Construction", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Foreign Exchange", "5dc585dd2799a51cc0ff0a84", "ToPublish Funnel", "Type A", "ToPublish Funnel : Payments", "Financial Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Environment Consultancy Services", "5df19da7977ce807aee7c4fb", "Publishing Funnel", "Type C", "ToPublish Funnel : Waste & Water Management", "Energy and Utilities", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Single Person, Events, Lorem Ipsum, etc", "5ef20a888787070bb8e191bc", "ToPublish Funnel", "Type C", "Real Estate and Construction", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Bicycle Manufacturers", "6076cf8eb2828008e083653a", "Publishing Funnel", "Type C", "ToPublish Funnel : Auto Brands", "Automotive", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Film & TV Studios", "5dc586762799a51cc0ff453a", "Publishing Funnel", "Type C", "ToPublish Funnel : Film & TV", "Media & Entertainment", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Banking and Lending", "5dc586672799a51cc0ff404e", "ToPublish Funnel", "Type A", "Financial Services", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Film & TV", "5dc586112799a51cc0ff2128", "ToPublish Funnel", "Type A", "Media & Entertainment", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Power Transmission & Distribution", "5dc586412799a51cc0ff332e", "ToPublish Funnel", "Type C", "Energy and Utilities", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Radio and Podcasting", "5dc586352799a51cc0ff2f0e", "ToPublish Funnel", "Type A", "Media & Entertainment", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Facility Management Services", "5dc586582799a51cc0ff3b62", "Publishing Funnel", "Type B", "ToPublish Funnel : Facility Management", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Warehousing", "5dc586732799a51cc0ff4426", "Publishing Funnel", "Type C", "ToPublish Funnel : Logistics", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Stationery & Gifting Products", "5dc5865e2799a51cc0ff3d42", "Publishing Funnel", "Type C", "ToPublish Funnel : E-commerce & Retail", "Business Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Remittance Services", "5dc5866a2799a51cc0ff414a", "Publishing Funnel", "Type C", "ToPublish Funnel : Payments", "Financial Services", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Battery Materials", "5dc5867f2799a51cc0ff4822", "Publishing Funnel", "Type C", "ToPublish Funnel : Materials", "Chemicals & Materials", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Investment Industry", "5dc586692799a51cc0ff40de", "ToPublish Funnel", "Type A", "Financial Services", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Payments", "5dc585e12799a51cc0ff0c64", "ToPublish Funnel", "Type A", "Financial Services", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Food Packaging", "5f4c6895de5c47b4332dd032", "Publishing Funnel", "Type C", "ToPublish Funnel : Food", "Food Agriculture Fishing and Forestry", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Imaging Products", "5dc586422799a51cc0ff339a", "Publishing Funnel", "Type C", "ToPublish Funnel : Gaming", "Media & Entertainment", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Cosmeceuticals", "5dc586622799a51cc0ff3e86", "Publishing Funnel", "Type C", "ToPublish Funnel : Life Sciences Manufacturers", "Healthcare", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Telecom End User Equipment and Services", "5e49a307977ce8567b53e139", "Publishing Funnel", "Type C", "ToPublish Funnel : Telecom", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Medical Device Outsourcing", "5dc586622799a51cc0ff3e92", "Publishing Funnel", "Type C", "ToPublish Funnel : Life Sciences Manufacturers", "Healthcare", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Nuclear Energy", "5dc5862a2799a51cc0ff2afa", "Publishing Funnel", "Type C", "ToPublish Funnel : Power Generation", "Energy and Utilities", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Dyes Pigments and Inks", "5dc5867b2799a51cc0ff46d2", "Publishing Funnel", "Type C", "ToPublish Funnel : Chemicals", "Chemicals & Materials", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Polymers", "5dc5867f2799a51cc0ff482e", "Publishing Funnel", "Type C", "ToPublish Funnel : Materials", "Chemicals & Materials", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : CPT", "5dc5863a2799a51cc0ff30e2", "CPT Funnel", "None", "Publishing Funnel : Mining Companies", "ToPublish Funnel : Mining", "CENTRAL FUNNEL", "CPT", ""],
    ["Publishing Funnel : Industrial Mixers and Blenders", "5e9952d58787074c92618e9c", "Publishing Funnel", "Type C", "ToPublish Funnel : Manufacturing", "Industrial Goods & Manufacturing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : AI Services", "5dc5864f2799a51cc0ff3832", "Publishing Funnel", "Type B", "ToPublish Funnel : Artificial Intelligence", "Hi-Tech", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Blogs", "5dc5864e2799a51cc0ff37ea", "Publishing Funnel", "Type C", "ToPublish Funnel : Print & Publishing", "Media & Entertainment", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Mining Companies", "5e1c3f55878707729fd584ba", "Publishing Funnel", "Type C", "ToPublish Funnel : Mining", "Real Estate and Construction", "CENTRAL FUNNEL", "SR", ""],
    ["CPT Workdone Funnel", "5dc586332799a51cc0ff2e36", "CPT Funnel", "None", "Publishing Funnel : CPT", "ToPublish Funnel : Single Person, Events, Lorem Ipsum, etc", "CENTRAL FUNNEL", "CPT", ""],
    ["Publishing Funnel : Historical Landmarks & Gardens", "5dc5866d2799a51cc0ff4252", "Publishing Funnel", "Type C", "ToPublish Funnel : Leisure Activities", "Logistics Transportation Travel & Hospitality", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Supply Chain Management", "5dc585eb2799a51cc0ff10a8", "ToPublish Funnel", "Type A", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Solutions to retailers and e-commerce", "5dc585ee2799a51cc0ff11ec", "ToPublish Funnel", "Type A", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Music", "5dc585ea2799a51cc0ff1060", "ToPublish Funnel", "Type A", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Robotics and Drones", "5dc585e12799a51cc0ff0c88", "ToPublish Funnel", "Type A", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : 3D Technologies", "5dc585e12799a51cc0ff0c58", "ToPublish Funnel", "Type A", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Logistics", "5dc585e42799a51cc0ff0dc0", "ToPublish Funnel", "Type A", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Telecom", "5dc585e52799a51cc0ff0de4", "ToPublish Funnel", "Type A", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Mobile Apps", "5dc585fd2799a51cc0ff18a0", "ToPublish Funnel", "Type A", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Healthcare Providers", "5dc586042799a51cc0ff1bdc", "ToPublish Funnel", "Type B", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Product Management Tools", "5dc585f52799a51cc0ff1564", "ToPublish Funnel", "Type A", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Space", "5dc585ef2799a51cc0ff1294", "ToPublish Funnel", "Type A", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Database Technologies", "5dc585fa2799a51cc0ff1780", "ToPublish Funnel", "Type A", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Marketing, Sales, Advertising and Customer Service", "5dc585f12799a51cc0ff1348", "ToPublish Funnel", "Type A", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Auto Brands", "5dc586072799a51cc0ff1d20", "ToPublish Funnel", "Type B", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Manufacturing", "5dc585ee2799a51cc0ff1204", "ToPublish Funnel", "Type A", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Cloud and Data Center Infrastructure", "5dc585f72799a51cc0ff1618", "ToPublish Funnel", "Type A", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : IT Operations", "5dc585ee2799a51cc0ff1240", "ToPublish Funnel", "Type A", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Auto Components and Industry Bodies", "5dc585fd2799a51cc0ff18b8", "ToPublish Funnel", "Type B", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Photography", "5dc585f92799a51cc0ff172c", "ToPublish Funnel", "Type A", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Coding Tools", "5dc585fb2799a51cc0ff17bc", "ToPublish Funnel", "Type A", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : NanoTechnology", "5dc585e82799a51cc0ff0f4c", "ToPublish Funnel", "Type A", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Legal", "5dc585f12799a51cc0ff1360", "ToPublish Funnel", "Type A", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Quantum Computing", "5dc586062799a51cc0ff1c84", "ToPublish Funnel", "Type A", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Video", "5dc585ec2799a51cc0ff1120", "ToPublish Funnel", "Type A", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Materials", "5dc586002799a51cc0ff19f0", "ToPublish Funnel", "Type A", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Local Services", "5dc585f12799a51cc0ff1378", "ToPublish Funnel", "Type A", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Physical Security", "5dc585ff2799a51cc0ff19a8", "ToPublish Funnel", "Type A", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : IT Services", "5dc586032799a51cc0ff1b7c", "ToPublish Funnel", "Type B", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Productivity Software", "5dc586142799a51cc0ff229c", "ToPublish Funnel", "Type A", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Home Improvements", "5dc586242799a51cc0ff28d2", "Publishing Funnel", "Type A", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Wind Energy", "5dc5861b2799a51cc0ff256c", "Publishing Funnel", "Type B", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Solar Energy", "5dc5861a2799a51cc0ff24d0", "Publishing Funnel", "Type B", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Vernacular Platforms", "5dc586172799a51cc0ff23d4", "ToPublish Funnel", "Type A", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Food & Beverage Products", "5dc586342799a51cc0ff2ea2", "Publishing Funnel", "Type B", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Travel, Hospitalty, & Leisure Regulatory & Industry Bodies", "5dc586322799a51cc0ff2dee", "ToPublish Funnel", "Type C", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Home Care Products", "5dc586332799a51cc0ff2e5a", "Publishing Funnel", "Type B", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Microfinance", "5dc586342799a51cc0ff2ec6", "Publishing Funnel", "Type B", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Digital Transformation and Collaboration", "5dc586152799a51cc0ff22cc", "ToPublish Funnel", "Type A", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Cannabis", "5dc5864c2799a51cc0ff374e", "ToPublish Funnel", "Type A", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Green Buildings", "5dc5863f2799a51cc0ff3286", "Publishing Funnel", "Type B", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Energy Storage", "5dc586442799a51cc0ff345a", "Publishing Funnel", "Type C", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Services for Government", "5dc586522799a51cc0ff3922", "Publishing Funnel", "Type C", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Customer Experience Services", "5dc586512799a51cc0ff38fe", "Publishing Funnel", "Type C", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Oil & Gas Equipment Rentals", "5dc586432799a51cc0ff3412", "Publishing Funnel", "Type C", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Telecom Operators", "5dc586302799a51cc0ff2d0a", "Publishing Funnel", "Type B", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Water Transport", "5dc586312799a51cc0ff2dbe", "ToPublish Funnel", "Type A", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Animal Health", "5dc5864d2799a51cc0ff3772", "ToPublish Funnel", "Type A", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : HR Services", "5dc5864e2799a51cc0ff37de", "Publishing Funnel", "Type B", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Home Furnishing Products", "5dc586332799a51cc0ff2e4e", "Publishing Funnel", "Type B", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : TV & Audiovisual Products", "5dc586422799a51cc0ff3382", "Publishing Funnel", "Type C", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Defense", "5dc586492799a51cc0ff362e", "ToPublish Funnel", "Type A", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Non- Renewable Power Generation", "5dc586442799a51cc0ff3436", "Publishing Funnel", "Type C", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Energy Regulatory & Industry Bodies", "5dc586402799a51cc0ff32f2", "ToPublish Funnel", "Type C", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Diversified Consumer Electronics Brands", "5dc586422799a51cc0ff33a6", "Publishing Funnel", "Type C", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Restaurants", "5dc586482799a51cc0ff35e6", "Publishing Funnel", "Type C", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Consumer and SME Loans", "5dc586342799a51cc0ff2e96", "Publishing Funnel", "Type B", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Blockchain Investment Firms", "5dc586442799a51cc0ff347e", "Publishing Funnel", "Type C", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Defense Contractors", "5dc586492799a51cc0ff360a", "Publishing Funnel", "Type B", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Drone Services", "5dc586502799a51cc0ff38b6", "Publishing Funnel", "Type C", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Apparel Brands", "5dc586342799a51cc0ff2eba", "Publishing Funnel", "Type B", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Affordable Housing", "5dc5863f2799a51cc0ff327a", "Publishing Funnel", "Type B", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Leisure Activities", "5dc586402799a51cc0ff330a", "ToPublish Funnel", "Type A", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Blockchain Services", "5dc586442799a51cc0ff3472", "Publishing Funnel", "Type B", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Services for Energy Efficiency", "5dc586442799a51cc0ff344e", "Publishing Funnel", "Type C", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Clinics", "5dc586472799a51cc0ff356e", "Publishing Funnel", "Type C", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Build Tools and Virtualization", "5dc5864d2799a51cc0ff37ae", "ToPublish Funnel", "Type A", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Content Management System Services", "5dc586522799a51cc0ff393a", "Publishing Funnel", "Type C", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Cold Chain Logistics", "5dc5864a2799a51cc0ff366a", "Publishing Funnel", "Type B", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Beauty & Personal Care Products", "5dc586332799a51cc0ff2e42", "Publishing Funnel", "Type B", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Senior Housing", "5dc5863f2799a51cc0ff329e", "Publishing Funnel", "Type C", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Food Service Chains", "5dc586362799a51cc0ff2f3e", "Publishing Funnel", "Type B", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Marketing Services", "5dc5864e2799a51cc0ff37f6", "Publishing Funnel", "Type B", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Mobiles & Accessories", "5dc586332799a51cc0ff2e66", "Publishing Funnel", "Type B", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Legal Services", "5dc5864e2799a51cc0ff37d2", "Publishing Funnel", "Type C", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Banks", "5dc586342799a51cc0ff2e8a", "Publishing Funnel", "Type B", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : AR VR Services", "5dc586502799a51cc0ff3886", "Publishing Funnel", "Type C", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Computers & Accessories", "5dc586412799a51cc0ff3376", "Publishing Funnel", "Type C", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Real Estate and Infrastructure Finance", "5dc586422799a51cc0ff33be", "Publishing Funnel", "Type B", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Robotics Services", "5dc586502799a51cc0ff38aa", "Publishing Funnel", "Type C", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Hotels", "5dc586322799a51cc0ff2dd6", "ToPublish Funnel", "Type A", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Services for Military", "5dc586492799a51cc0ff3622", "Publishing Funnel", "Type C", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Restaurant Franchisees", "5dc586492799a51cc0ff35f2", "Publishing Funnel", "Type C", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : IoT Services", "5dc586512799a51cc0ff38e6", "Publishing Funnel", "Type C", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Free Open Source Software", "5dc586592799a51cc0ff3bb6", "Publishing Funnel", "Type C", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Oil & Gas Downstream Services", "5dc586432799a51cc0ff341e", "Publishing Funnel", "Type C", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Oil & Gas Upstream", "5dc586422799a51cc0ff33d6", "Publishing Funnel", "Type C", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Services for Energy Storage", "5dc586442799a51cc0ff3466", "Publishing Funnel", "Type C", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Rehabilitation and Long-Term Care", "5dc586472799a51cc0ff3586", "Publishing Funnel", "Type C", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Digital Transformation Services", "5dc586582799a51cc0ff3b4a", "Publishing Funnel", "Type C", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Services for Nonprofits", "5dc586522799a51cc0ff392e", "Publishing Funnel", "Type C", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["ToPublish Funnel : Aerospace", "5dc5864b2799a51cc0ff36ca", "ToPublish Funnel", "Type A", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Sportswear", "5dc586572799a51cc0ff3b26", "Publishing Funnel", "Type C", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Cryptocurrency ATMs", "5dc586452799a51cc0ff34ae", "Publishing Funnel", "Type C", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Enterprise Collaboration Services", "5dc586512799a51cc0ff390a", "Publishing Funnel", "Type C", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Professional Consumer Services", "5dc586582799a51cc0ff3b6e", "Publishing Funnel", "Type B", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Electronic Manufacturing Services", "5dc586562799a51cc0ff3aba", "Publishing Funnel", "Type B", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
    ["Publishing Funnel : Sales Services", "5dc586522799a51cc0ff3976", "Publishing Funnel", "Type C", "All Publishing", "All Publishing", "CENTRAL FUNNEL", "SR", ""],
]

for r in ALL_FUNNEL_ROWS:
    name = r[0].strip() if len(r) > 0 else ''
    fid = r[1].strip() if len(r) > 1 else ''
    pnum = r[8].strip() if len(r) > 8 else ''
    entry = {
        "name": name,
        "id": fid,
        "type": r[2].strip() if len(r) > 2 else '',
        "subtype": r[3].strip() if len(r) > 3 else '',
        "tpf": r[4].strip() if len(r) > 4 else '',
        "if_cf": r[5].strip() if len(r) > 5 else '',
        "cf": r[6].strip() if len(r) > 6 else '',
        "dept": r[7].strip() if len(r) > 7 else '',
        "number": pnum,
        "row": r
    }
    norm_name = name.lower()
    if norm_name and norm_name not in NAME_TO_FUNNEL:
        NAME_TO_FUNNEL[norm_name] = entry
    if fid and fid not in ID_TO_FUNNEL:
        ID_TO_FUNNEL[fid] = entry
    if pnum and pnum not in NUMBER_TO_FUNNEL:
        NUMBER_TO_FUNNEL[pnum] = entry


_NAME_ALIASES: Dict[str, str] = {
    "non profit": "nonprofits",
    "non-profit": "nonprofits",
    "consumer service": "consumer services",
}


def _normalize_tokens(text: str) -> Tuple[str, ...]:
    stop = {"and", "the", "of", "for"}
    words = [w for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in stop]
    return tuple(words)


def _singular_compact(text: str) -> str:
    compact = re.sub(r"[^a-z0-9]+", "", text.lower())
    if compact.endswith("s") and len(compact) > 4:
        return compact[:-1]
    return compact


def parse_if_prompt_categories(prompt_text: str) -> Dict[str, str]:
    """
    Parses numbered Industry Funnel category lines (e.g. '17. Hi-Tech - ...',
    '20. Non Profit -') from the Config Sheet IF classification prompt (D3).
    """
    categories: Dict[str, str] = {}
    if not prompt_text:
        return categories
    for raw_line in str(prompt_text).splitlines():
        line = raw_line.strip()
        m = re.match(r"^(\d{1,3})\.\s+(.+)$", line)
        if not m:
            continue
        num_str = m.group(1)
        rest = m.group(2).strip()
        label = re.split(r"\s+[-–](?:\s+|$)|:(?:\s+|$)", rest, maxsplit=1)[0].strip().rstrip("-–:").strip()
        if label and num_str not in categories:
            categories[num_str] = label
    return categories


def _match_label_in_live_map(label: str, live_name_map: Dict[str, Tuple[str, str]]) -> Tuple[str, str]:
    """Matches a prompt/model category label strictly against live Config Sheet funnels."""
    if not label or not live_name_map:
        return ("", "")
    low = label.strip().lower()
    if low.startswith(("topublish funnel", "publishing funnel")):
        return live_name_map.get(low, ("", ""))

    if low in live_name_map:
        return live_name_map[low]

    aliased = _NAME_ALIASES.get(low)
    if aliased and aliased in live_name_map:
        return live_name_map[aliased]

    compact = _singular_compact(low)
    for norm_name, pair in live_name_map.items():
        if _singular_compact(norm_name) == compact:
            return pair

    label_tokens = set(_normalize_tokens(low))
    if label_tokens:
        best_score = 0.0
        best_pair: Tuple[str, str] = ("", "")
        for norm_name, pair in live_name_map.items():
            if norm_name.startswith(("topublish funnel", "publishing funnel")):
                continue
            cand_tokens = set(_normalize_tokens(norm_name))
            if not cand_tokens:
                continue
            overlap = len(label_tokens & cand_tokens)
            if overlap == len(label_tokens) or overlap == len(cand_tokens):
                score = overlap / max(len(label_tokens), len(cand_tokens))
                if score > best_score:
                    best_score = score
                    best_pair = pair
        if best_pair[0] and best_score >= 0.5:
            return best_pair

    return ("", "")


def extract_classification_number_or_terminal(val: Any) -> str:
    """Extract clean serial number or terminal status from single-line or multi-line LLM classification output."""
    s = str(val or "").strip()
    if not s:
        return ""
    terminal_upper = {"MARKED_IRRELEVANT", "ESCALATED", "SNOOZED", "MARKED_FOR_LATER"}
    if s.upper() in terminal_upper:
        return s.upper()
    m_lead = re.match(r"^(\d{1,3})(?:[.:)\s]|$)", s)
    if m_lead and "\n" not in s:
        return m_lead.group(1)
    # Check trailing lines / conclusion phrases first when LLM emits reasoning prose
    lines = [ln.strip(" \t*`\"'.") for ln in s.splitlines() if ln.strip()]
    for ln in reversed(lines):
        if ln.upper() in terminal_upper:
            return ln.upper()
        if re.fullmatch(r"\d{1,3}", ln):
            return ln
        m_tail = re.search(
            r"(?:final answer|answer|output|serial number|category|industry|feed|classification)\s*(?:is|:|=)?\s*[*`\"']*(\d{1,3}|MARKED_IRRELEVANT|ESCALATED)[*`\"']*\.?$",
            ln,
            re.IGNORECASE,
        )
        if m_tail:
            tok = m_tail.group(1)
            return tok.upper() if not tok.isdigit() else tok
    if m_lead:
        return m_lead.group(1)
    trail_nums = re.findall(r"(?:^|[\s(*\"'])(\d{1,3}|MARKED_IRRELEVANT|ESCALATED)[*\"')]*\.?\s*$", s)
    if trail_nums:
        tok = trail_nums[-1]
        return tok.upper() if not tok.isdigit() else tok
    return ""


def resolve_industry_funnel_from_config(
    val: Any,
    config_funnel_prompt: Optional[Dict[str, Any]] = None,
    if_pred_prompt: str = "",
) -> Tuple[str, str]:
    """
    Resolves Gemini IF output using Config Sheet's Live funnels as the single source of truth.
    When Config Sheet live funnels are present, unconfigured/dropped funnels (including removed
    ToPublish Funnels) are never resolved via stale hardcoded defaults.
    """
    if val is None:
        return ("", "")
    s = str(val).strip()
    if not s:
        return ("", "")

    cfg = config_funnel_prompt if isinstance(config_funnel_prompt, dict) else {}
    raw_name_map = cfg.get("FunnelNamePromptMap") or {}
    raw_id_map = cfg.get("FunnelIdPromptMap") or {}
    raw_num_map = cfg.get("FunnelNumPromptMap") or {}

    has_live_config = bool(raw_name_map or raw_id_map or raw_num_map)
    if not has_live_config:
        return resolve_industry_funnel(s)

    live_name_map: Dict[str, Tuple[str, str]] = {}
    live_id_map: Dict[str, Tuple[str, str]] = {}
    live_num_map: Dict[str, Tuple[str, str]] = {}

    for k, row in raw_name_map.items():
        if isinstance(row, (list, tuple)) and len(row) >= 2:
            if len(row) >= 3 and str(row[2]).strip() and str(row[2]).strip().lower() != "live":
                continue
            name, fid = str(row[0]).strip(), str(row[1]).strip()
            if name and fid:
                live_name_map[name.lower()] = (name, fid)
                live_id_map[fid] = (name, fid)
                if len(row) > 7 and str(row[7]).strip():
                    live_num_map.setdefault(str(row[7]).strip(), (name, fid))
        elif k and isinstance(row, str):
            live_name_map[str(k).strip().lower()] = (str(k).strip(), row.strip())

    for fid, row in raw_id_map.items():
        if isinstance(row, (list, tuple)) and len(row) >= 2:
            if len(row) >= 3 and str(row[2]).strip() and str(row[2]).strip().lower() != "live":
                continue
            name, rfid = str(row[0]).strip(), str(row[1]).strip() or str(fid).strip()
            if name and rfid:
                live_id_map.setdefault(rfid, (name, rfid))
                live_name_map.setdefault(name.lower(), (name, rfid))
                if len(row) > 7 and str(row[7]).strip():
                    live_num_map.setdefault(str(row[7]).strip(), (name, rfid))

    for num_k, row in raw_num_map.items():
        if isinstance(row, (list, tuple)) and len(row) >= 2:
            if len(row) >= 3 and str(row[2]).strip() and str(row[2]).strip().lower() != "live":
                continue
            name, fid = str(row[0]).strip(), str(row[1]).strip()
            if name and fid:
                live_num_map[str(num_k).strip()] = (name, fid)
                live_name_map.setdefault(name.lower(), (name, fid))
                live_id_map.setdefault(fid, (name, fid))

    prompt_cats = parse_if_prompt_categories(if_pred_prompt)
    terminal_upper = {"MARKED_IRRELEVANT", "ESCALATED", "SNOOZED", "MARKED_FOR_LATER"}

    if s.upper() in terminal_upper:
        return ("", "")

    # 1. Leading number prefix (e.g., "18", "18.", "20. Non Profit")
    m = re.match(r"^(\d{1,3})(?:[.:)\s]|$)", s)
    if m:
        num_prefix = m.group(1)
        if num_prefix in live_num_map:
            return live_num_map[num_prefix]
        prompt_label = prompt_cats.get(num_prefix, "")
        if prompt_label:
            if prompt_label.upper() in terminal_upper:
                return ("", "")
            matched = _match_label_in_live_map(prompt_label, live_name_map)
            if matched[0] and matched[1]:
                return matched
        # Strip leading number and try trailing label text strictly against Live funnels
        remainder = s[m.end():].strip(" .:-)")
        if remainder:
            if remainder.upper() in terminal_upper:
                return ("", "")
            return _match_label_in_live_map(remainder, live_name_map)
        return ("", "")

    # 2. Direct live Hex ID
    if s in live_id_map:
        return live_id_map[s]

    # 3. Direct live name or prompt category label mapped back to its Config Sheet live funnel
    direct = _match_label_in_live_map(s, live_name_map)
    if direct[0] and direct[1]:
        return direct

    s_low = s.lower()
    for num_str, cat_label in prompt_cats.items():
        if cat_label.lower() == s_low or _singular_compact(cat_label) == _singular_compact(s_low):
            if num_str in live_num_map:
                return live_num_map[num_str]
            matched = _match_label_in_live_map(cat_label, live_name_map)
            if matched[0] and matched[1]:
                return matched

    # 4. Multi-line reasoning conclusion fallback (e.g. "reasoning...\n\n3")
    extracted = extract_classification_number_or_terminal(s)
    if extracted and extracted != s:
        if extracted.upper() in terminal_upper:
            return ("", "")
        if extracted in live_num_map:
            return live_num_map[extracted]
        prompt_label = prompt_cats.get(extracted, "")
        if prompt_label:
            if prompt_label.upper() in terminal_upper:
                return ("", "")
            matched = _match_label_in_live_map(prompt_label, live_name_map)
            if matched[0] and matched[1]:
                return matched

    return ("", "")


def resolve_industry_funnel(val: Any) -> Tuple[str, str]:
    """
    Resolves any Gemini Industry Funnel prediction (number string, integer,
    funnel name, or Tracxn Hex ID) into (funnel_name, funnel_id).
    
    Returns:
        (funnel_name, funnel_id) if resolved, or ('', '') if unresolved.
    """
    if val is None:
        return ('', '')
    
    s = str(val).strip()
    if not s:
        return ('', '')
    
    # 1. Direct match by Base Prompt Number ('1'..'21')
    if s in NUMBER_TO_FUNNEL:
        return (NUMBER_TO_FUNNEL[s]['name'], NUMBER_TO_FUNNEL[s]['id'])
    
    # Check if number with period e.g. '1.', '1. Business Services'
    m = re.match(r'^(\d{1,2})([.:\s]|$)', s)
    if m:
        num_prefix = m.group(1)
        if num_prefix in NUMBER_TO_FUNNEL:
            return (NUMBER_TO_FUNNEL[num_prefix]['name'], NUMBER_TO_FUNNEL[num_prefix]['id'])
    
    # 2. Direct match by Tracxn Hex ID (24-char hex)
    if s in ID_TO_FUNNEL:
        return (ID_TO_FUNNEL[s]['name'], ID_TO_FUNNEL[s]['id'])
    
    # 3. Match by Funnel Name (exact case-insensitive)
    s_low = s.lower()
    if s_low in NAME_TO_FUNNEL:
        return (NAME_TO_FUNNEL[s_low]['name'], NAME_TO_FUNNEL[s_low]['id'])
    
    # 4. Partial / prefix match on name (e.g. 'Logistics Transportation')
    if len(s_low) >= 6:
        for norm_name, entry in NAME_TO_FUNNEL.items():
            if norm_name.startswith(s_low) or s_low.startswith(norm_name):
                return (entry['name'], entry['id'])
    
    return ('', '')


def build_default_funnel_maps() -> Tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any]]:
    """
    Builds the exact (funnel_name_map, funnel_id_map, funnel_num_map) structure
    expected by main.py, fully pre-populated with all 1,361 funnels.
    """
    funnel_name_map: Dict[str, Any] = {'name': [], 'id': []}
    funnel_id_map: Dict[str, Any] = {'name': [], 'id': []}
    funnel_num_map: Dict[str, Any] = {'name': [], 'id': []}

    for r in ALL_FUNNEL_ROWS:
        name = r[0] if len(r) > 0 else ''
        fid = r[1] if len(r) > 1 else ''
        pnum = r[8] if len(r) > 8 else ''

        if name and name not in funnel_name_map:
            funnel_name_map[name] = r
            funnel_name_map['name'].append(name)
            funnel_name_map['id'].append(fid)
        if fid and fid not in funnel_id_map:
            funnel_id_map[fid] = r
            funnel_id_map['name'].append(name)
            funnel_id_map['id'].append(fid)
        if pnum and pnum not in funnel_num_map:
            funnel_num_map[pnum] = r
            funnel_num_map['name'].append(name)
            funnel_num_map['id'].append(fid)

    return (funnel_name_map, funnel_id_map, funnel_num_map)
