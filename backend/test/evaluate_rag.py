"""运行 SOP 混合检索离线评测，计算 Recall@1、Recall@3 和 MRR。"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from time import perf_counter
from typing import Any

from dotenv import load_dotenv


BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

DEFAULT_CASES_PATH = BASE_DIR / "data" / "sop" / "rag_eval_cases.json"
DEFAULT_OUTPUT_PATH = BASE_DIR / "data" / "sop" / "rag_eval_results.json"
DEFAULT_SOP_PATH = BASE_DIR / "data" / "sop" / "scenarios"

# config.py 在导入时校验密钥，因此必须先显式加载 backend/.env。
load_dotenv(BASE_DIR / "backend" / ".env")

from backend.test.rag_simple_profiled import (  # noqa: E402
    BM25_SCORE_THRESHOLD,
    DENSE_SCORE_THRESHOLD,
    make_rag_engine,
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="评测 SOP RAG 的 Top-K 召回能力")
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES_PATH)
    parser.add_argument("--sop", type=Path, default=DEFAULT_SOP_PATH)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT_PATH)
    parser.add_argument("--skip-diagnostics", action="store_true")
    parser.add_argument(
        "--no-thresholds",
        action="store_true",
        help="关闭候选过滤，仅采集两路原始分数用于门槛标定",
    )
    return parser.parse_args()


def serialize_results(results: list[tuple[Any, float]]) -> list[dict[str, Any]]:
    serialized = []
    for rank, (document, score) in enumerate(results, start=1):
        serialized.append({
            "rank": rank,
            "section_id": document.metadata.get("section_id"),
            "section_title": document.metadata.get("section_title"),
            "block_type": document.metadata.get("block_type"),
            "score": round(float(score), 6),
            "preview": document.page_content.replace("\n", " ")[:160],
        })
    return serialized


def find_hit_rank(
        results: list[dict[str, Any]],
        expected_section: str | None,
) -> int | None:
    if not expected_section:
        return None
    return next(
        (
            item["rank"]
            for item in results
            if item["section_id"] == expected_section
        ),
        None,
    )


def evaluate_case(retrieve, case: dict[str, Any]) -> dict[str, Any]:
    started_at = perf_counter()
    retrieval = retrieve(case["query"])
    latency_ms = round((perf_counter() - started_at) * 1000, 2)
    raw_dense_results = serialize_results(retrieval["raw_vector_results"])
    raw_bm25_results = serialize_results(retrieval["raw_bm25_results"])
    dense_results = serialize_results(retrieval["filtered_vector_results"])
    bm25_results = serialize_results(retrieval["filtered_bm25_results"])
    hybrid_results = serialize_results(retrieval["results"])

    expected_section = case.get("expected_section")
    hit_rank = find_hit_rank(hybrid_results, expected_section)
    raw_dense_top1_score = (
        float(retrieval["raw_vector_results"][0][1])
        if retrieval["raw_vector_results"]
        else None
    )
    raw_bm25_top1_score = (
        float(retrieval["raw_bm25_results"][0][1])
        if retrieval["raw_bm25_results"]
        else None
    )

    return {
        **case,
        "rewritten_query": retrieval["rewritten_query"],
        "query_rewritten": retrieval["query_rewritten"],
        "raw_dense_top1_score": raw_dense_top1_score,
        "raw_bm25_top1_score": raw_bm25_top1_score,
        "hit_rank": hit_rank,
        "hit_at_1": hit_rank == 1,
        "hit_at_3": hit_rank is not None and hit_rank <= 3,
        "reciprocal_rank": round(1 / hit_rank, 6) if hit_rank else 0.0,
        "latency_ms": latency_ms,
        "retrieval_found": retrieval["retrieval_found"],
        "raw_dense_results": raw_dense_results,
        "raw_bm25_results": raw_bm25_results,
        "dense_results": dense_results,
        "bm25_results": bm25_results,
        "hybrid_results": hybrid_results,
    }


def build_metrics(
        results: list[dict[str, Any]],
        result_field: str = "hybrid_results",
) -> dict[str, Any]:
    total = len(results)
    ranks = [
        find_hit_rank(item[result_field], item.get("expected_section"))
        for item in results
    ]
    hit_at_1 = sum(rank == 1 for rank in ranks)
    hit_at_3 = sum(rank is not None and rank <= 3 for rank in ranks)
    reciprocal_rank_sum = sum(1 / rank for rank in ranks if rank)
    total_latency = sum(item["latency_ms"] for item in results)

    return {
        "case_count": total,
        "hit_at_1_count": hit_at_1,
        "hit_at_3_count": hit_at_3,
        "recall_at_1": round(hit_at_1 / total, 4) if total else 0.0,
        "recall_at_3": round(hit_at_3 / total, 4) if total else 0.0,
        "mrr": round(reciprocal_rank_sum / total, 4) if total else 0.0,
        "average_latency_ms": round(total_latency / total, 2) if total else 0.0,
    }


def build_threshold_analysis(
        positive_results: list[dict[str, Any]],
        negative_results: list[dict[str, Any]],
) -> dict[str, Any]:
    """汇总当前 Dense/BM25 双门槛实际产生的接受、拒绝与安全召回。"""
    positives_accepted = sum(item["retrieval_found"] for item in positive_results)
    negatives_rejected = sum(not item["retrieval_found"] for item in negative_results)
    safety_results = [
        item for item in positive_results
        if item["expected_section"].startswith(("2.1.", "2.6."))
    ]
    safety_false_rejections = sum(not item["hit_at_3"] for item in safety_results)
    return {
        "dense_threshold": DENSE_SCORE_THRESHOLD,
        "bm25_threshold": BM25_SCORE_THRESHOLD,
        "positive_query_acceptance": round(
            positives_accepted / len(positive_results), 4
        ) if positive_results else 0.0,
        "positive_false_rejection_count": len(positive_results) - positives_accepted,
        "negative_query_rejection": round(
            negatives_rejected / len(negative_results), 4
        ) if negative_results else 0.0,
        "negative_rejection_count": negatives_rejected,
        "safety_false_rejection_count": safety_false_rejections,
    }


def print_case_result(result: dict[str, Any]) -> None:
    expected = result.get("expected_section")
    returned = [item["section_id"] for item in result["hybrid_results"]]
    if expected:
        status = "PASS" if result["hit_at_3"] else "FAIL"
        print(
            f"[{status}] {result['id']} expected={expected} "
            f"rank={result['hit_rank']} top3={returned} "
            f"latency={result['latency_ms']}ms"
        )
    else:
        print(
            f"[DIAG] {result['id']} top3={returned} "
            f"latency={result['latency_ms']}ms"
        )


def main() -> None:
    args = parse_args()
    eval_data = json.loads(args.cases.read_text(encoding="utf-8"))

    print("正在构建独立内存索引...")
    retrieve = make_rag_engine(
        file_path=str(args.sop),
        persist_directory=None,
        collection_name="sop_rag_evaluation",
        dense_threshold=None if args.no_thresholds else DENSE_SCORE_THRESHOLD,
        bm25_threshold=None if args.no_thresholds else BM25_SCORE_THRESHOLD,
    )

    recall_results = []
    for case in eval_data["recall_cases"]:
        result = evaluate_case(retrieve, case)
        recall_results.append(result)
        print_case_result(result)

    diagnostic_results = []
    if not args.skip_diagnostics:
        for case in eval_data.get("diagnostic_cases", []):
            result = evaluate_case(retrieve, case)
            diagnostic_results.append(result)
            print_case_result(result)

    metrics = {
        "dense": build_metrics(recall_results, "dense_results"),
        "bm25": build_metrics(recall_results, "bm25_results"),
        "hybrid": build_metrics(recall_results, "hybrid_results"),
    }
    threshold_analysis = build_threshold_analysis(
        recall_results,
        diagnostic_results,
    )
    output = {
        "meta": {
            "evaluation_name": eval_data["meta"]["name"],
            "evaluated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "source_doc": str(args.sop),
            "cases_file": str(args.cases),
            "retrieval": "adaptive query rewrite + dense top3 + BM25 top3 + 0.5/0.5 min-max fusion",
            "dense_threshold": None if args.no_thresholds else DENSE_SCORE_THRESHOLD,
            "bm25_threshold": None if args.no_thresholds else BM25_SCORE_THRESHOLD,
            "index_mode": "fresh_in_memory",
            "query_rewrite": "bm25_confidence_gated",
        },
        "metrics": metrics,
        "threshold_analysis": threshold_analysis,
        "recall_results": recall_results,
        "diagnostic_results": diagnostic_results,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(output, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    print("\n=== Metrics ===")
    print(json.dumps(metrics, ensure_ascii=False, indent=2))
    print(f"详细结果已写入: {args.output}")


if __name__ == "__main__":
    main()
