"""
RAG integration for real-time voice chat.
Retrieves relevant documents from Azure AI Search to ground responses.
"""
import os
import sys
from typing import List, Dict, Any, Optional
from azure.search.documents import SearchClient
from azure.search.documents.models import VectorizedQuery
from azure.core.credentials import AzureKeyCredential
from openai import AzureOpenAI

parent_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, parent_dir)


class RAGRetriever:
    """Handles retrieval from Azure AI Search for grounding responses."""

    def __init__(self):
        # Azure Search configuration
        self.search_endpoint = os.getenv("AZURE_SEARCH_ENDPOINT")
        self.search_index = os.getenv("AZURE_SEARCH_INDEX", "stories-index")
        self.search_api_key = os.getenv("AZURE_SEARCH_API_KEY")

        # OpenAI configuration for embeddings
        self.openai_endpoint = os.getenv("AZURE_OPENAI_ENDPOINT")
        self.openai_api_key = os.getenv("AZURE_OPENAI_API_KEY") or os.getenv("AZURE_OPENAI_KEY")
        self.embedding_deployment = os.getenv("AZURE_OPENAI_EMBEDDING_DEPLOYMENT")
        self.api_version = os.getenv("AZURE_OPENAI_API_VERSION", "2024-08-01-preview")

        # Initialize clients
        self.search_client = None
        self.openai_client = None

        if self.search_endpoint and self.search_index and self.search_api_key:
            try:
                self.search_client = SearchClient(
                    endpoint=self.search_endpoint,
                    index_name=self.search_index,
                    credential=AzureKeyCredential(self.search_api_key)
                )
                print("[OK] Azure Search client initialized")
            except Exception as e:
                print(f"[WARNING] Failed to initialize Azure Search client: {e}")

        if self.openai_endpoint and self.openai_api_key and self.embedding_deployment:
            try:
                self.openai_client = AzureOpenAI(
                    azure_endpoint=self.openai_endpoint,
                    api_key=self.openai_api_key,
                    api_version=self.api_version
                )
                print("[OK] OpenAI client initialized for embeddings")
            except Exception as e:
                print(f"[WARNING] Failed to initialize OpenAI client: {e}")

    def is_available(self) -> bool:
        """Check if RAG is properly configured."""
        return self.search_client is not None and self.openai_client is not None

    def embed_text(self, text: str) -> List[float]:
        """Generate embedding for text using Azure OpenAI."""
        if not self.openai_client or not self.embedding_deployment:
            return []

        try:
            response = self.openai_client.embeddings.create(
                model=self.embedding_deployment,
                input=[text]
            )
            return response.data[0].embedding
        except Exception as e:
            print(f"[WARNING] Embedding error: {e}")
            return []

    def search_knowledge_base(self, query: str, k: int = 5) -> List[Dict[str, Any]]:
        """
        Perform hybrid search (BM25 + vector) against Azure AI Search.
        Returns list of relevant passages.
        """
        if not self.is_available():
            print("[WARNING] RAG not available, skipping retrieval")
            return []

        try:
            # Generate query embedding
            query_vector = self.embed_text(query)

            # Prepare vector query
            vector_queries = []
            if query_vector:
                vector_queries.append(VectorizedQuery(
                    vector=query_vector,
                    k_nearest_neighbors=k,
                    fields="contentVector"
                ))

            # Perform hybrid search
            results = self.search_client.search(
                search_text=query,
                vector_queries=vector_queries,
                select="title,chunk,chunkId,fileName",
                top=k
            )

            # Format results
            passages = []
            for doc in results:
                title = str(doc.get("title") or "")
                content = str(doc.get("chunk") or "")
                passages.append({
                    "title": title.strip(),
                    "content": content.strip(),
                    "raw": doc
                })

            print(f"[RAG] Retrieved {len(passages)} passages for query: {query[:50]}...")
            return passages

        except Exception as e:
            print(f"[WARNING] Search error: {e}")
            # Fallback to keyword-only search
            try:
                results = self.search_client.search(
                    search_text=query,
                    select="title,chunk,chunkId,fileName",
                    top=k
                )
                passages = []
                for doc in results:
                    title = str(doc.get("title") or "")
                    content = str(doc.get("chunk") or "")
                    passages.append({
                        "title": title.strip(),
                        "content": content.strip(),
                        "raw": doc
                    })
                return passages
            except Exception as e2:
                print(f"[WARNING] Fallback search also failed: {e2}")
                return []

    def format_sources(self, passages: List[Dict[str, Any]]) -> str:
        """Format retrieved passages as source context."""
        if not passages:
            return "No relevant sources found in the knowledge base."

        lines = []
        for p in passages:
            if p["title"] and p["content"]:
                lines.append(f'{p["title"]}: {p["content"]}')

        return "\n".join(lines) if lines else "No relevant sources found."

    def build_grounded_instructions(self, query: str, sources: str) -> str:
        """Build system instructions with grounded context."""
        return f"""You are a voice assistant that answers questions STRICTLY from the provided knowledge base.

STRICT RULES:
- Answer ONLY using information from the Sources below
- If the Sources don't contain the answer, say "I don't know" or "I don't have that information in my knowledge base"
- Do NOT invent, assume, or add any information beyond what's in the Sources
- For greetings (hello, hi, how are you), respond briefly and politely
- Use short, clear sentences for speech
- Be concise

Current Query: {query}

Available Sources:
{sources}

Answer based ONLY on these sources. If the answer is not in the sources, say "I don't know"."""


# Global instance
_rag_retriever = None

def get_rag_retriever() -> RAGRetriever:
    """Get or create the global RAG retriever instance."""
    global _rag_retriever
    if _rag_retriever is None:
        _rag_retriever = RAGRetriever()
    return _rag_retriever
