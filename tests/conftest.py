"""Offline test setup: stub heavy/external modules (LangChain, FAISS, Mongo) before backend imports."""
import os
import sys
import types
from unittest.mock import MagicMock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))
os.environ.setdefault("GOOGLE_API_KEY", "test-not-real")
os.environ.setdefault("INVESTOR_ID", "507f1f77bcf86cd799439011")


class FakeDocument:
    def __init__(self, page_content, metadata):
        self.page_content, self.metadata = page_content, metadata


class FakeFAISS:
    """similarity_search_with_score returns docs in input order with distances from FakeFAISS.distances."""
    distances = []

    def __init__(self, docs):
        self.docs = docs

    @classmethod
    def from_documents(cls, documents, embedding):
        return cls(documents)

    def similarity_search_with_score(self, query, k):
        return list(zip(self.docs, self.distances))[:k]


def _mod(name, **attrs):
    m = types.ModuleType(name)
    m.__dict__.update(attrs)
    sys.modules[name] = m
    return m


_mod("langchain")
_mod("langchain.schema", Document=FakeDocument)
_mod("langchain.prompts", PromptTemplate=MagicMock())
_mod("langchain.schema.runnable", RunnablePassthrough=MagicMock())
_mod("langchain_google_genai", GoogleGenerativeAIEmbeddings=MagicMock(), GoogleGenerativeAI=MagicMock())
_mod("langchain_community")
_mod("langchain_community.vectorstores", FAISS=FakeFAISS)
# Mongo collections are mocks; tests set return values per case.
_mod(
    "database",
    stage_statistics_collection=MagicMock(),
    startups_collection=MagicMock(),
    get_investor_profile=MagicMock(return_value=None),
    search_startups=MagicMock(return_value=[]),
)
