import os
from dataclasses import dataclass, field
from typing import List
from dotenv import load_dotenv

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(BASE_DIR)
# Priority: root .env, then local folder .env
load_dotenv(os.path.join(ROOT_DIR, ".env"))
load_dotenv(os.path.join(BASE_DIR, ".env"))

@dataclass
class Settings:
    SERVICE_NAME: str = "CF-1"
    FULL_NAME: str = "Discovery AI - CF >> IF Automation (NVDEIA) - Nandan Domains DB - CF-1-Python Automation"
    SERVICE_AUTH_TOKEN: str = os.getenv("SERVICE_AUTH_TOKEN", "")
    DISCOVERY_PORT: int = int(os.getenv("SHEET1_PORT", os.getenv("DISCOVERY_PORT", "8769")))

    # Google Sheets Configuration (strictly from env, canonical key names)
    CF_SHEET_ID: str = field(default_factory=lambda: os.getenv("SHEET1_ID", "").strip())
    EXTRA_DOMAINS_SHEET_ID: str = field(default_factory=lambda: os.getenv("EXTRA_DOMAINS_SHEET_ID", "").strip())
    CF_EXTRACTING_SHEET_NAME: str = field(default_factory=lambda: os.getenv("CF_EXTRACTING_SHEET_NAME", "Console").strip())
    IF_SHEET_ID: str = field(default_factory=lambda: os.getenv("IF_SHEET_ID", "").strip())
    IF_EXTRACTING_SHEET_NAME: str = field(default_factory=lambda: os.getenv("IF_EXTRACTING_SHEET_NAME", "IF_Engine_Database").strip())
    Config_Sheet_ID: str = field(default_factory=lambda: os.getenv("CONFIG_SHEET_ID", "").strip())

    @classmethod
    def from_env(cls) -> "Settings":
        return cls()

    # Credentials File
    CREDENTIALS_FILE: str = os.getenv("CREDENTIALS_FILE", "")
    GOOGLE_SERVICE_ACCOUNT_JSON: str = os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON", "")
    GOOGLE_BACKUP_SERVICE_ACCOUNT_JSON: str = os.getenv("GOOGLE_BACKUP_SERVICE_ACCOUNT_JSON", "")

    # Tokens & API Configurations
    GEMINI_TOKEN: str = os.getenv("GEMINI_API_KEY") or os.getenv("GEMINI_TOKEN", "")
    Tracxn_API_Token: str = os.getenv("TRACXN_API_TOKEN", "")

    MAX_WORKERS: int = int(os.getenv(
        "MAX_WORKERS_SHEET1",
        os.getenv(
            f"MAX_WORKERS_{os.getenv('FLEET_HOST_ID', '').strip()}" if os.getenv("FLEET_HOST_ID", "").strip() else "MAX_WORKERS_5080",
            os.getenv("MAX_WORKERS", "13")
        )
    ))
    BATCH_SIZE: int = int(os.getenv("BATCH_SIZE", "100"))

    # Nvidia NIM Configuration
    Nvidia_Base_Model: str = os.getenv(
        "NVIDIA_SD_LD_MODEL",
        os.getenv("NVIDIA_BASE_MODEL", "nvidia/nemotron-3.5-bolt-e4b"),
    ).strip()
    Nvidia_IF_Model: str = os.getenv("NVIDIA_IF_MODEL", "nvidia/nemotron-3.5-super-vl-120b-a12b").strip()
    Nvidia_Feed_Model: str = (
        os.getenv("NVIDIA_FEED_GENERATION_MODEL")
        or os.getenv("NVIDIA_FEED_MODEL")
        or os.getenv("NVIDIA_Feed_MODEL")
        or ""
    ).strip()
    Nvidia_Endpoint: str = os.getenv("NVIDIA_ENDPOINT", "https://integrate.api.nvidia.com/v1/chat/completions").strip()
    NIM_API_KEYS: List[str] = field(default_factory=lambda: list(dict.fromkeys([
        k.strip()
        for env_name in ("NIM_API_KEYS", "NIM_SD_LD_API_KEYS", "NIM_IF_API_KEYS", "NIM_FEED_API_KEYS")
        for k in os.getenv(env_name, "").split(",")
        if k.strip()
    ])))

    # Review tags
    To_Review_TAG_NAME: str = "bu_llm_domainformanualreview"
    Wrong_Validated_IF_Tag_Name: str = "bu_llm_domainwrong_if_validation"
    Wrong_Validated_Feed_Tag_Name: str = "bu_llm_domainwrong_feed_validation"
    Discovery_Processing_TAG_NAME: str = "bu_llm_discovery_processing"
    COMMENT: str = "This is a Write API Movement by Gemini"
    Wrong_Validation_COMMENT: str = "This is a Write API Movement by Gemini(Marked for Manager review)"

settings = Settings()
