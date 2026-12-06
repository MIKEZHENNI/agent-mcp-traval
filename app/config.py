"""Environment configuration. Never log secret values."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent


@dataclass
class Settings:
    data_dir: Path = field(default_factory=lambda: BASE_DIR / "data")
    files_dir: Path = field(default_factory=lambda: BASE_DIR / "exports")
    deepseek_api_key: str = ""
    deepseek_base_url: str = ""
    siliconflow_api_key: str = ""
    siliconflow_base_url: str = "https://api.siliconflow.cn/v1"
    milvus_uri: str = "http://localhost:19530"
    milvus_token: str = ""
    milvus_collection: str = "travel_knowledge_bge_m3"
    amap_api_key: str = ""
    mcp_config: Path = field(default_factory=lambda: BASE_DIR / "servers_config.json")
    model_name: str = "deepseek:deepseek-flash"
    embedding_model: str = "openai:BAAI/bge-m3"
    embedding_dimension: int = 1024
    max_upload_bytes: int = 10 * 1024 * 1024
    max_document_chars: int = 400_000
    request_timeout: float = 25.0
    chat_timeout: float = 180.0

    def __post_init__(self) -> None:
        self.data_dir = Path(self.data_dir).resolve()
        self.files_dir = Path(self.files_dir).resolve()
        self.mcp_config = Path(self.mcp_config).resolve()

    @classmethod
    def from_env(cls) -> "Settings":
        load_dotenv(BASE_DIR / ".env", override=True)
        return cls(
            data_dir=Path(os.getenv("DATA_DIR", str(BASE_DIR / "data"))),
            files_dir=Path(os.getenv("EXPORT_DIR", str(BASE_DIR / "exports"))),
            deepseek_api_key=os.getenv("DEEPSEEK_API_KEY", ""),
            deepseek_base_url=os.getenv("DEEPSEEK_BASE_URL", ""),
            siliconflow_api_key=os.getenv("SILICONFLOW_API_KEY", ""),
            siliconflow_base_url=os.getenv("SILICONFLOW_BASE_URL", "https://api.siliconflow.cn/v1"),
            milvus_uri=os.getenv("MILVUS_URI", "http://localhost:19530"),
            milvus_token=os.getenv("MILVUS_TOKEN", ""),
            milvus_collection=os.getenv("MILVUS_COLLECTION", "travel_knowledge_bge_m3"),
            amap_api_key=os.getenv("AMAP_API_KEY", os.getenv("AMAP_MAPS_API_KEY", "")),
            mcp_config=Path(os.getenv("MCP_CONFIG", str(BASE_DIR / "servers_config.json"))),
        )

    def configured(self) -> dict:
        return {
            "chat_model": self.model_name,
            "embedding_model": self.embedding_model,
            "deepseek": bool(self.deepseek_api_key),
            "siliconflow": bool(self.siliconflow_api_key),
            "amap": bool(self.amap_api_key),
            "milvus_uri": self.milvus_uri,
            "milvus_collection": self.milvus_collection,
        }
