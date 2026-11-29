import threading
from typing import Dict, Tuple

from core.ingestion.indexer import InMemoryInvertedIndex
from core.search.vectorizer import BaseVectorizer, get_vectorizer


class VectorizerCache:
    """Cache vectorizer theo (collection_name, algorithm) gắn với index.version."""

    def __init__(self) -> None:
        self._entries: Dict[Tuple[str, str], Tuple[int, BaseVectorizer]] = {}
        self._global_lock = threading.Lock()
        self._collection_locks: Dict[str, threading.Lock] = {}
        self._generation: int = 0

    def _get_collection_lock(self, collection_name: str) -> threading.Lock:
        with self._global_lock:
            lock = self._collection_locks.get(collection_name)
            if lock is None:
                lock = threading.Lock()
                self._collection_locks[collection_name] = lock
            return lock

    def get_or_build(
        self,
        collection_name: str,
        algorithm: str,
        index: InMemoryInvertedIndex,
    ) -> BaseVectorizer:
        lock = self._get_collection_lock(collection_name)
        key = (collection_name, algorithm)
        with lock:
            with self._global_lock:
                cached = self._entries.get(key)
                gen = self._generation
            if cached is not None and cached[0] == index.version:
                return cached[1]

            target_version = index.version
            vectorizer = get_vectorizer(algorithm)
            vectorizer.build_vectors(index)

            with self._global_lock:
                if self._generation == gen:
                    self._entries[key] = (target_version, vectorizer)
            return vectorizer

    def invalidate_collection(self, collection_name: str) -> None:
        lock = self._get_collection_lock(collection_name)
        with lock:
            with self._global_lock:
                keys_to_delete = [k for k in self._entries if k[0] == collection_name]
                for key in keys_to_delete:
                    self._entries.pop(key, None)

    def clear_all(self) -> None:
        with self._global_lock:
            self._generation += 1
            self._entries.clear()
            self._collection_locks.clear()
