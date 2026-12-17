"""Ollama embeddings for the local Chroma project index."""

from pathlib import Path

from providers import OLLAMA_URL

CHROMA_DIR = Path(__file__).parent / "memory" / "chroma"


class OllamaEmbeddings:
    def name(self) -> str:
        return "ollama-nomic-embed-text"

    def __call__(self, input: list[str]) -> list[list[float]]:
        import ollama

        client = ollama.Client(host=OLLAMA_URL, timeout=20)
        return client.embed(model="nomic-embed-text", input=input).embeddings

    def embed_query(self, input: list[str]) -> list[list[float]]:
        return self.__call__(input)

    def embed_documents(self, input: list[str]) -> list[list[float]]:
        return self.__call__(input)
