"""Shared semantic index for the workbench's standards and design references."""

import asyncio
import logging
import os
from functools import lru_cache
from pathlib import Path
from typing import Literal

from starlette.exceptions import HTTPException

from knowledge_parser import file_chunks as file_chunks, sections as sections
from openjiuwen.core.foundation.store.base_embedding import EmbeddingConfig
from openjiuwen.core.retrieval.embedding.openai_embedding import OpenAIEmbedding

BASE = Path(__file__).resolve().parent
ROOT = Path(os.environ.get("ENGINEER_STANDARDS_ROOT", BASE / ".data" / "standards")).resolve()
STORE = BASE / ".data" / "knowledge-chroma"
MODEL = "text-embedding-v2"
URL = "https://dashscope.aliyuncs.com/compatible-mode/v1/embeddings"
FORMATS = {".md", ".txt", ".docx", ".pdf", ".xlsx", ".csv", ".tsv", ".json", ".xml", ".log", ".rst"}
LibraryKind = Literal["standards", "design", "all", "cad", "wps"]
# Keep existing files accessible in the new libraries.
LIBRARY_FOLDERS = {"standards": ("standards", "cad"), "design": ("design", "wps")}
LEGACY_LIBRARY = {"cad": "standards", "wps": "design"}
_lock = asyncio.Lock()
logger = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def embedder():
    key = os.environ.get("DASHSCOPE_API_KEY")
    if not key:
        raise HTTPException(503, "百炼 Embedding 缺少服务端密钥。")
    return OpenAIEmbedding(
        EmbeddingConfig(model_name=MODEL, base_url=URL, api_key=key),
        timeout=15, max_retries=1, max_batch_size=12, max_concurrent=2,
    )


def library_files(kind):
    names = set()
    for category in LIBRARY_FOLDERS[kind]:
        directory = ROOT / category
        for path in sorted(directory.iterdir()) if directory.is_dir() else ():
            name = path.name.casefold()
            if (name in names or path.suffix.lower() not in FORMATS or path.is_symlink()
                    or not path.is_file() or path.stat().st_size > 20_000_000):
                continue
            names.add(name)
            yield category, path


async def search(query: str, kind: LibraryKind):
    try:
        from knowledge_store import knowledge_base, lookup, sync_documents
    except ImportError as exc:
        raise HTTPException(503, "资源库依赖未安装，请在 agent-core 环境安装 chromadb 扩展。") from exc

    kind = LEGACY_LIBRARY.get(kind, kind)
    ranked, skipped = [], []
    async with _lock:
        try:
            for library in (LIBRARY_FOLDERS if kind == "all" else (kind,)):
                kb = await asyncio.to_thread(knowledge_base, STORE, library)
                files = await asyncio.to_thread(list, library_files(library))
                paths = [path for _, path in files]
                signature = (MODEL, URL, kb.config.chunk_size, kb.config.chunk_overlap, 1)
                active, failed = await sync_documents(kb, paths, signature, embedder)
                skipped.extend(failed)
                ranked.extend(await lookup(kb, query.strip(), active, embedder))
        except HTTPException:
            raise
        except Exception as exc:
            logger.warning("Knowledge search failed (%s)", type(exc).__name__)
            raise HTTPException(502, "资料库索引或正文检索失败，请检查本地索引和百炼服务。") from exc
    ranked.sort(key=lambda row: row[0], reverse=True)
    return {"hits": [hit for _, hit in ranked[:5]], "skipped": skipped}
