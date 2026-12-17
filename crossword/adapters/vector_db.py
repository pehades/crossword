import chromadb
from chromadb import EmbeddingFunction
from chromadb.utils.embedding_functions import DefaultEmbeddingFunction
from langchain_text_splitters import RecursiveCharacterTextSplitter, TextSplitter

from crossword.business_logic.models import DBDocument, SearchResult


class VectorDB:

    def __init__(
            self,
            client: chromadb.ClientAPI,
            splitter: TextSplitter | None = None,
            reranker=None,
            embedding_function: EmbeddingFunction | None = None,
            max_indexed_chars: int = 30_000
    ):
        self.client = client
        self.max_indexed_chars = max_indexed_chars

        # the model is downloaded (if missing) and loaded on the first call, not on construction,
        # so warm it up here instead of on the first lookup_facts
        self.embedding_function = embedding_function or DefaultEmbeddingFunction()
        self.embedding_function(['warmup'])

        self.collection = self.client.get_or_create_collection(
            'search_results',
            metadata={"hnsw:space": "cosine"},
            embedding_function=self.embedding_function
        )

        self.splitter = splitter or RecursiveCharacterTextSplitter(chunk_size=1000, chunk_overlap=100)

        # This import takes time, so we only import it when we initialize VectorDB
        from sentence_transformers import CrossEncoder
        self.reranker = reranker or CrossEncoder('cross-encoder/ms-marco-MiniLM-L6-v2')

    def insert(self, results: list[SearchResult]) -> None:
        for result in results:
            if not self.is_indexed(result):
                self.index(result)

    def is_indexed(self, result: SearchResult) -> bool:
        return bool(self.collection.get(where={'result_id': result.id}, limit=1)['ids'])

    def index(self, result: SearchResult) -> None:
        # embedding is the slowest part of a search, and most cited facts are near the top of an article,
        # so only the beginning of long articles is indexed
        chunks = self.splitter.split_text(result.content[:self.max_indexed_chars])
        if not chunks:
            return

        self.collection.add(
            ids=[f"{result.id}_{i}" for i in range(len(chunks))],
            documents=chunks,
            metadatas=[{'result_id': result.id, 'source': result.source, 'url': result.url, 'title': result.title}
                       for _ in chunks]
        )

    def query(self, query: str, result_ids: list[str]) -> list[DBDocument]:
        """Return the chunks most relevant to the query, searching only within the given results."""
        if not result_ids:
            return []

        results = self.collection.query(
            query_texts=[query],
            n_results=10,
            where={'result_id': {'$in': result_ids}}
        )

        chunk_ids, documents, metadatas = results['ids'][0], results['documents'][0], results['metadatas'][0]
        if not documents:
            return []

        # one batched call instead of one call per document
        scores = self.reranker.predict([(query, d) for d in documents])

        documents_with_relevancy_score = [
            DBDocument.model_validate(
                {
                    'chunk_id': chunk_id,
                    'document_id': metadata['result_id'],
                    'url': metadata['url'],
                    'query': query,
                    'document': d,
                    'score': float(score)
                }
            ) for chunk_id, d, metadata, score in zip(chunk_ids, documents, metadatas, scores)
        ]

        return sorted(documents_with_relevancy_score, key=lambda x: x.score, reverse=True)
