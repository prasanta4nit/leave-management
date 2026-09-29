"""Retrieval over HR policy documents (chunking -> embeddings -> vector store -> retriever)."""

from .documents import Chunk, PolicyDoc, parse_markdown, sections
from .retriever import Hit, PolicyRetriever, get_retriever

__all__ = ["Chunk", "Hit", "PolicyDoc", "PolicyRetriever", "get_retriever", "parse_markdown", "sections"]
