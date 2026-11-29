import os
import pickle
import shutil
import threading
from typing import Dict, Optional

from core.contracts import BaseInvertedIndex, Document, PostingsList, Posting, DictionaryEntry
from core.ingestion.compression import gap_encode, gap_decode, vb_encode, vb_decode


def _word_trigrams(term: str) -> list[str]:
    if len(term) == 1:
        return [f"${term}$"]
    if len(term) > 1:
        padded = f"${term}$"
        return [padded[i : i + 3] for i in range(len(padded) - 2)]
    return []


def _is_canonical_ascii_int(doc_id: str) -> bool:
    return doc_id.isascii() and doc_id.isdigit() and (doc_id == "0" or not doc_id.startswith("0"))


class InMemoryInvertedIndex(BaseInvertedIndex):
    def __init__(self):
        self.documents: Dict[str, Document] = {}
        self.index: Dict[str, PostingsList] = {}
        self.dictionary: Dict[str, DictionaryEntry] = {}
        self.total_documents: int = 0
        self.trigram_index: Dict[str, set] = {}
        self.postings_file = None
        self.postings_lock = threading.RLock()
        self.version: int = 0

    def _remove_doc_from_postings(self, doc_id: str, old_terms: set[str]) -> None:
        for term in old_terms:
            postings_list = self.index.get(term)
            if postings_list is None and term in self.dictionary:
                loaded = self.get_postings(term)
                if loaded is not None:
                    self.index[term] = loaded
                    postings_list = loaded
            if postings_list is None:
                continue
            postings_list.postings = [p for p in postings_list.postings if p.doc_id != doc_id]
            postings_list.document_frequency = len(postings_list.postings)
            if postings_list.document_frequency == 0:
                self.index.pop(term, None)
                self.dictionary.pop(term, None)
                for tg in _word_trigrams(term):
                    bucket = self.trigram_index.get(tg)
                    if bucket is not None:
                        bucket.discard(term)
                        if not bucket:
                            self.trigram_index.pop(tg, None)

    def clear(self) -> None:
        with self.postings_lock:
            self.documents.clear()
            self.index.clear()
            self.dictionary.clear()
            self.total_documents = 0
            self.trigram_index.clear()
            if self.postings_file:
                self.postings_file.close()
                self.postings_file = None
            self.version += 1

    def add_document(self, doc: Document) -> None:
        with self.postings_lock:
            existing_doc = self.documents.get(doc.doc_id)
            if existing_doc is not None:
                self._remove_doc_from_postings(doc.doc_id, set(existing_doc.tokenized_content))

            self.documents[doc.doc_id] = doc
            self.total_documents = len(self.documents)

            for position, term in enumerate(doc.tokenized_content):
                if term not in self.index:
                    if term in self.dictionary and self.postings_file is not None:
                        loaded = self.get_postings(term)
                        self.index[term] = loaded if loaded is not None else PostingsList(term=term)
                    else:
                        self.index[term] = PostingsList(term=term)

                postings_list = self.index[term]
                existing_posting = next(
                    (p for p in postings_list.postings if p.doc_id == doc.doc_id),
                    None,
                )

                if existing_posting:
                    existing_posting.frequency += 1
                    existing_posting.positions.append(position)
                else:
                    new_posting = Posting(doc_id=doc.doc_id, frequency=1, positions=[position])
                    postings_list.postings.append(new_posting)
                    postings_list.document_frequency = len(postings_list.postings)

                for tg in _word_trigrams(term):
                    if tg not in self.trigram_index:
                        self.trigram_index[tg] = set()
                    self.trigram_index[tg].add(term)

            self.version += 1

    def get_postings(self, term: str) -> Optional[PostingsList]:
        with self.postings_lock:
            if term in self.index:
                return self.index[term]

            if term in self.dictionary and self.postings_file is not None:
                entry = self.dictionary[term]
                self.postings_file.seek(entry.offset)
                payload = self.postings_file.read(entry.length)
            else:
                payload = None

        if payload is not None:
            try:
                data = pickle.loads(payload)
                if isinstance(data, dict):
                    postings = []
                    if "doc_ids_bytes" in data and data["doc_ids_bytes"] is not None:
                        gaps = vb_decode(data["doc_ids_bytes"])
                        doc_ids = gap_decode(gaps)
                        for i in range(len(doc_ids)):
                            postings.append(
                                Posting(
                                    doc_id=str(doc_ids[i]),
                                    frequency=data["frequencies"][i],
                                    positions=data["positions_list"][i],
                                )
                            )
                    else:
                        for i in range(len(data["uncompressed_doc_ids"])):
                            postings.append(
                                Posting(
                                    doc_id=data["uncompressed_doc_ids"][i],
                                    frequency=data["frequencies"][i],
                                    positions=data["positions_list"][i],
                                )
                            )

                    return PostingsList(
                        term=data["term"],
                        document_frequency=data["df"],
                        postings=postings,
                    )
                return data
            except Exception:
                return None

        return None

    def get_document_frequency(self, term: str) -> int:
        if term in self.index:
            return self.index[term].document_frequency
        if term in self.dictionary:
            return self.dictionary[term].document_frequency
        return 0

    def get_total_documents(self) -> int:
        return self.total_documents

    def get_vocabulary(self) -> list:
        vocab = set(self.index.keys())
        vocab.update(self.dictionary.keys())
        return list(vocab)

    def compress_postings_vbyte(self, index: Dict[str, PostingsList]) -> Dict[str, bytes]:
        compressed_index = {}
        for term, postings_list in index.items():
            doc_ids = []
            frequencies = []
            positions_list = []
            uncompressed_doc_ids = []

            can_compress = bool(postings_list.postings) and all(
                _is_canonical_ascii_int(p.doc_id) for p in postings_list.postings
            )

            if can_compress:
                sorted_postings = sorted(postings_list.postings, key=lambda p: int(p.doc_id))
            else:
                sorted_postings = sorted(postings_list.postings, key=lambda p: p.doc_id)

            for p in sorted_postings:
                if can_compress:
                    doc_ids.append(int(p.doc_id))
                uncompressed_doc_ids.append(p.doc_id)
                frequencies.append(p.frequency)
                positions_list.append(p.positions)

            doc_ids_bytes = None
            if can_compress:
                gaps = gap_encode(doc_ids)
                doc_ids_bytes = vb_encode(gaps)

            payload = pickle.dumps(
                {
                    "term": term,
                    "df": postings_list.document_frequency,
                    "doc_ids_bytes": doc_ids_bytes,
                    "uncompressed_doc_ids": [] if can_compress else uncompressed_doc_ids,
                    "frequencies": frequencies,
                    "positions_list": positions_list,
                }
            )
            compressed_index[term] = payload

        return compressed_index

    def decompress_postings_vbyte(self, compressed_data: Dict) -> Dict[str, PostingsList]:
        return {}

    def _rebuild_trigram_index(self, terms: set[str]) -> Dict[str, set]:
        rebuilt: Dict[str, set] = {}
        for term in terms:
            for tg in _word_trigrams(term):
                if tg not in rebuilt:
                    rebuilt[tg] = set()
                rebuilt[tg].add(term)
        return rebuilt

    def save_to_disk(self, directory_path: str) -> None:
        with self.postings_lock:
            if not self.index and not self.dictionary and self.total_documents == 0:
                return

            if self.dictionary and self.postings_file is None:
                raise RuntimeError(
                    "Cannot save_to_disk while dictionary has persisted terms and postings_file is closed"
                )

            os.makedirs(directory_path, exist_ok=True)

            # Gộp postings đang nằm trên đĩa (chưa được sửa trong RAM) với self.index
            merged_index: Dict[str, PostingsList] = {}
            for term in list(self.dictionary.keys()):
                if term not in self.index:
                    loaded = self.get_postings(term)
                    if loaded is not None and loaded.postings:
                        merged_index[term] = loaded
            for term, postings_list in self.index.items():
                if postings_list.postings:
                    merged_index[term] = postings_list

            compressed_index = self.compress_postings_vbyte(merged_index)
            new_trigram_index = self._rebuild_trigram_index(set(merged_index.keys()))

            postings_path = os.path.join(directory_path, "postings.bin")
            postings_tmp = postings_path + ".tmp"
            postings_bak = postings_path + ".bak"
            index_path = os.path.join(directory_path, "index.pkl")
            index_tmp = index_path + ".tmp"

            new_dictionary: Dict[str, DictionaryEntry] = {}
            offset = 0
            postings_replaced = False
            index_replaced = False
            try:
                with open(postings_tmp, "wb") as pf:
                    for term, payload in compressed_index.items():
                        if not isinstance(payload, bytes):
                            payload = pickle.dumps(payload)
                        length = len(payload)
                        pf.write(payload)
                        new_dictionary[term] = DictionaryEntry(
                            term=term,
                            document_frequency=merged_index[term].document_frequency,
                            offset=offset,
                            length=length,
                        )
                        offset += length

                with open(index_tmp, "wb") as f:
                    pickle.dump(
                        {
                            "documents": self.documents,
                            "dictionary": new_dictionary,
                            "total_documents": self.total_documents,
                            "trigram_index": new_trigram_index,
                        },
                        f,
                    )

                if self.postings_file:
                    self.postings_file.close()
                    self.postings_file = None
                if os.path.exists(postings_path):
                    shutil.copy2(postings_path, postings_bak)
                os.replace(postings_tmp, postings_path)
                postings_replaced = True
                os.replace(index_tmp, index_path)
                index_replaced = True
                self.dictionary = new_dictionary
                self.trigram_index = new_trigram_index
                self.index.clear()
                self.postings_file = open(postings_path, "rb")
            except Exception:
                if postings_replaced and not index_replaced and os.path.exists(postings_bak):
                    try:
                        os.replace(postings_bak, postings_path)
                    except OSError:
                        pass
                for tmp_path in (postings_tmp, index_tmp, postings_bak):
                    if os.path.exists(tmp_path):
                        try:
                            os.unlink(tmp_path)
                        except OSError:
                            pass
                if self.postings_file is None and self.dictionary and os.path.exists(postings_path):
                    self.postings_file = open(postings_path, "rb")
                raise

            if os.path.exists(postings_bak):
                try:
                    os.unlink(postings_bak)
                except OSError:
                    pass

    def load_from_disk(self, directory_path: str) -> None:
        with self.postings_lock:
            if self.postings_file:
                self.postings_file.close()
                self.postings_file = None

            self.documents.clear()
            self.index.clear()
            self.dictionary.clear()
            self.total_documents = 0
            self.trigram_index.clear()

            file_path = os.path.join(directory_path, "index.pkl")
            if os.path.exists(file_path):
                with open(file_path, "rb") as f:
                    data = pickle.load(f)
                    self.documents = data.get("documents", {})
                    self.total_documents = data.get("total_documents", len(self.documents))
                    self.dictionary = data.get("dictionary", {})
                    self.trigram_index = data.get("trigram_index", {})

            postings_path = os.path.join(directory_path, "postings.bin")
            if os.path.exists(postings_path):
                self.postings_file = open(postings_path, "rb")

            self.version += 1

    def close(self) -> None:
        with self.postings_lock:
            if self.postings_file:
                self.postings_file.close()
                self.postings_file = None


global_index = InMemoryInvertedIndex()
