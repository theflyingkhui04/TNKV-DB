"""
Evaluation script: Vietnam Tourism QA dataset → TNKV-DB
Chạy offline (import trực tiếp module, không qua HTTP).
"""
import json
import sys
import time
import os
import random

sys.stdout.reconfigure(encoding='utf-8')
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.ingestion.pipeline import process_and_ingest
from core.ingestion.indexer import global_index
from core.contracts import UpsertRequest
from core.search.vectorizer import get_vectorizer
from core.search.ranker import search as ranker_search, cosine_similarity, top_k_minheap
from core.smart.spell_checker import correct_query, find_closest_term, generate_trigrams, edit_distance
from core.smart.rocchio import expand_query


# ============================================================
# 1. LOAD DATA
# ============================================================
def load_qa_dataset(train_path, valid_path):
    with open(train_path, 'r', encoding='utf-8') as f:
        train_data = json.load(f)['data']
    with open(valid_path, 'r', encoding='utf-8') as f:
        valid_data = json.load(f)['data']

    # Build corpus from train paragraphs
    corpus = []
    para_id = 0
    for article in train_data:
        for para in article['paragraphs']:
            doc_id = str(para_id)
            corpus.append({
                'doc_id': doc_id,
                'content': para['context'],
                'title': article['title']
            })
            para_id += 1

    # Build queries + ground truth from validation
    queries = []
    qrels = {}  # query_idx -> set of doc_ids

    # We need to map validation paragraphs to train paragraphs
    # Since train and valid share the same articles/paragraphs,
    # we match by context text
    context_to_docid = {}
    for item in corpus:
        # Use first 100 chars as key to avoid minor differences
        key = item['content'][:100]
        context_to_docid[key] = item['doc_id']

    q_idx = 0
    for article in valid_data:
        for para in article['paragraphs']:
            ctx_key = para['context'][:100]
            matched_doc_id = context_to_docid.get(ctx_key)
            if matched_doc_id is None:
                continue
            for qa in para['qas']:
                queries.append({
                    'id': q_idx,
                    'question': qa['question']
                })
                qrels[q_idx] = {matched_doc_id}
                q_idx += 1

    return corpus, queries, qrels


# ============================================================
# 2. INGEST CORPUS
# ============================================================
def ingest_corpus(corpus):
    requests_list = []
    for doc in corpus:
        requests_list.append(UpsertRequest(
            doc_id=doc['doc_id'],
            content=doc['content'],
            metadata={'title': doc['title']}
        ))
    count = process_and_ingest(requests_list)
    return count


# ============================================================
# 3. EVALUATE RANKING
# ============================================================
def evaluate_ranking(queries, qrels, algorithm, top_k=10, max_queries=200):
    vectorizer = get_vectorizer(algorithm)
    vectorizer.build_vectors(global_index)

    from core.search.utils import tokenize

    precisions = []
    recalls = []
    mrrs = []
    times = []

    sample = queries[:max_queries]

    for q in sample:
        tokens = tokenize(q['question'])
        if not tokens:
            continue

        start = time.time()
        results = ranker_search(vectorizer, tokens, top_k=top_k)
        elapsed = (time.time() - start) * 1000

        retrieved = [doc_id for doc_id, _ in results]
        relevant = qrels.get(q['id'], set())

        if not relevant:
            continue

        hits = len(set(retrieved) & relevant)
        p = hits / len(retrieved) if retrieved else 0
        r = hits / len(relevant) if relevant else 0

        # MRR
        rr = 0.0
        for rank, doc_id in enumerate(retrieved, 1):
            if doc_id in relevant:
                rr = 1.0 / rank
                break

        precisions.append(p)
        recalls.append(r)
        mrrs.append(rr)
        times.append(elapsed)

    n = len(precisions)
    return {
        'n_queries': n,
        'precision': sum(precisions) / n if n else 0,
        'recall': sum(recalls) / n if n else 0,
        'mrr': sum(mrrs) / n if n else 0,
        'avg_time_ms': sum(times) / n if n else 0,
    }


# ============================================================
# 4. EVALUATE SPELL CHECK
# ============================================================
def evaluate_spell_check(max_tests=50):
    from core.search.utils import tokenize
    vocab = set(global_index.get_vocabulary())
    trigram_idx = global_index.trigram_index

    # Generate misspellings from real vocab words
    vocab_list = [w for w in vocab if len(w) >= 3]
    random.seed(42)
    test_words = random.sample(vocab_list, min(max_tests, len(vocab_list)))

    def make_typo(word):
        """Create a realistic typo: delete one random char"""
        if len(word) <= 2:
            return word
        idx = random.randint(1, len(word) - 1)
        return word[:idx] + word[idx+1:]

    results = []
    for original in test_words:
        typo = make_typo(original)
        if typo == original or typo in vocab:
            continue

        # Brute force
        start = time.time()
        best_bf = None
        best_dist_bf = 3
        for candidate in vocab:
            if abs(len(candidate) - len(typo)) > 2:
                continue
            d = edit_distance(typo, candidate)
            if d < best_dist_bf and d <= 2:
                best_dist_bf = d
                best_bf = candidate
        bf_time = (time.time() - start) * 1000

        # Trigram
        start = time.time()
        best_tg = find_closest_term(typo, vocab, trigram_idx, max_distance=2)
        tg_time = (time.time() - start) * 1000

        results.append({
            'original': original,
            'typo': typo,
            'bf_result': best_bf,
            'bf_time': bf_time,
            'tg_result': best_tg,
            'tg_time': tg_time,
            'bf_correct': best_bf == original,
            'tg_correct': best_tg == original,
        })

    n = len(results)
    if n == 0:
        return None

    bf_acc = sum(1 for r in results if r['bf_correct']) / n * 100
    tg_acc = sum(1 for r in results if r['tg_correct']) / n * 100
    bf_avg = sum(r['bf_time'] for r in results) / n
    tg_avg = sum(r['tg_time'] for r in results) / n
    speedup = bf_avg / tg_avg if tg_avg > 0 else 0

    return {
        'n_tests': n,
        'bf_accuracy': bf_acc,
        'tg_accuracy': tg_acc,
        'bf_avg_ms': bf_avg,
        'tg_avg_ms': tg_avg,
        'speedup': speedup,
        'samples': results[:8]
    }


# ============================================================
# 5. EVALUATE ROCCHIO
# ============================================================
def evaluate_rocchio(queries, qrels, max_queries=100):
    vectorizer = get_vectorizer('manual')
    vectorizer.build_vectors(global_index)
    from core.search.utils import tokenize

    baseline_p, baseline_r, baseline_mrr = [], [], []
    rocchio_p, rocchio_r, rocchio_mrr = [], [], []

    sample = queries[:max_queries]

    for q in sample:
        tokens = tokenize(q['question'])
        if not tokens:
            continue
        relevant = qrels.get(q['id'], set())
        if not relevant:
            continue

        # Baseline
        results_b = ranker_search(vectorizer, tokens, top_k=10)
        retrieved_b = [did for did, _ in results_b]
        hits_b = len(set(retrieved_b) & relevant)
        baseline_p.append(hits_b / len(retrieved_b) if retrieved_b else 0)
        baseline_r.append(hits_b / len(relevant))
        rr_b = 0
        for rank, did in enumerate(retrieved_b, 1):
            if did in relevant:
                rr_b = 1.0 / rank
                break
        baseline_mrr.append(rr_b)

        # Rocchio: use ground truth doc as positive feedback
        feedback_ids = list(relevant)
        q_vector = expand_query(tokens, feedback_ids, vectorizer)
        scores = cosine_similarity(vectorizer.tfidf_matrix, q_vector)
        results_r = top_k_minheap(scores, vectorizer.doc_ids, k=10)
        retrieved_r = [did for did, _ in results_r]
        hits_r = len(set(retrieved_r) & relevant)
        rocchio_p.append(hits_r / len(retrieved_r) if retrieved_r else 0)
        rocchio_r.append(hits_r / len(relevant))
        rr_r = 0
        for rank, did in enumerate(retrieved_r, 1):
            if did in relevant:
                rr_r = 1.0 / rank
                break
        rocchio_mrr.append(rr_r)

    n = len(baseline_p)
    return {
        'n_queries': n,
        'baseline': {
            'precision': sum(baseline_p) / n,
            'recall': sum(baseline_r) / n,
            'mrr': sum(baseline_mrr) / n,
        },
        'rocchio': {
            'precision': sum(rocchio_p) / n,
            'recall': sum(rocchio_r) / n,
            'mrr': sum(rocchio_mrr) / n,
        }
    }


# ============================================================
# MAIN
# ============================================================
if __name__ == '__main__':
    print("=" * 60)
    print("TNKV-DB Evaluation — Vietnam Tourism QA Dataset")
    print("=" * 60)

    # Load
    print("\n[1/5] Loading dataset...")
    corpus, queries, qrels = load_qa_dataset(
        'tests/data/train_vietnam_tourism.json',
        'tests/data/valid_vietnam_tourism.json'
    )
    print(f"  Corpus: {len(corpus)} paragraphs")
    print(f"  Queries: {len(queries)} questions")
    print(f"  Qrels: {len(qrels)} query-doc pairs")

    # Ingest
    print("\n[2/5] Ingesting corpus...")
    start = time.time()
    count = ingest_corpus(corpus)
    ingest_time = time.time() - start
    print(f"  Ingested {count} documents in {ingest_time:.1f}s")
    print(f"  Vocabulary size: {len(global_index.get_vocabulary())}")

    # Ranking
    print("\n[3/5] Evaluating ranking algorithms (200 queries each)...")
    for algo in ['manual', 'sklearn', 'bm25', 'bm25+']:
        r = evaluate_ranking(queries, qrels, algo, top_k=10, max_queries=200)
        print(f"  {algo:12s} | P@10={r['precision']:.4f} | R@10={r['recall']:.4f} | MRR={r['mrr']:.4f} | {r['avg_time_ms']:.1f}ms/q")

    # Spell check
    print("\n[4/5] Evaluating spell checker...")
    sc = evaluate_spell_check(max_tests=50)
    if sc:
        print(f"  Tests: {sc['n_tests']}")
        print(f"  Brute-force:      acc={sc['bf_accuracy']:.1f}%  avg={sc['bf_avg_ms']:.2f}ms/word")
        print(f"  Trigram+Jaccard:   acc={sc['tg_accuracy']:.1f}%  avg={sc['tg_avg_ms']:.2f}ms/word")
        print(f"  Speedup: {sc['speedup']:.1f}x")
        print(f"  Samples:")
        for s in sc['samples'][:5]:
            mark = '✓' if s['tg_correct'] else '✗'
            print(f"    {s['typo']:15s} → {str(s['tg_result']):15s} (expect: {s['original']}) {mark}")

    # Rocchio
    print("\n[5/5] Evaluating Rocchio (100 queries)...")
    ro = evaluate_rocchio(queries, qrels, max_queries=100)
    print(f"  Baseline:  P@10={ro['baseline']['precision']:.4f} | R@10={ro['baseline']['recall']:.4f} | MRR={ro['baseline']['mrr']:.4f}")
    print(f"  Rocchio:   P@10={ro['rocchio']['precision']:.4f} | R@10={ro['rocchio']['recall']:.4f} | MRR={ro['rocchio']['mrr']:.4f}")

    print("\n" + "=" * 60)
    print("DONE!")
