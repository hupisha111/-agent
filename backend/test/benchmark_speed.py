"""Repeatable HTTP latency benchmark for the complaint-agent service.

The benchmark intentionally creates real tickets. Start the service with
PERF_ENABLED=1 to also collect server-side stage timings in the application log.
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import uuid
from datetime import datetime
from pathlib import Path
from time import perf_counter
from urllib.error import HTTPError
from urllib.request import Request, urlopen


CASES = {
    "full": {
        "message": "空调不制冷，SN码是SN202401150002。信息已经完整，请立即生成工单，不要追问。",
        "required_text": "工单",
    },
    "a7": {
        "message": "电热水壶正在冒烟并有烧焦味，请立即生成工单。",
        "required_text": "紧急安全警告",
    },
}
TICKET_PATTERN = re.compile(r"CS-\d{8}-\d{4}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="运行客诉 Agent HTTP 性能基准")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--scenario", choices=["full", "a7", "all"], default="all")
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--timeout", type=float, default=120.0)
    parser.add_argument("--output", type=Path)
    return parser.parse_args()


def summarize(samples: list[dict]) -> dict:
    durations = [sample["duration_ms"] for sample in samples]
    return {
        "runs": len(samples),
        "successes": sum(sample["success"] for sample in samples),
        "median_ms": round(statistics.median(durations), 3),
        "min_ms": round(min(durations), 3),
        "max_ms": round(max(durations), 3),
    }


def post_form(url: str, fields: dict[str, str], timeout: float) -> tuple[int, dict]:
    """POST a small multipart form using only the Python standard library."""
    boundary = f"----perf-{uuid.uuid4().hex}"
    parts = []
    for name, value in fields.items():
        parts.extend([
            f"--{boundary}\r\n".encode(),
            f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode(),
            value.encode("utf-8"),
            b"\r\n",
        ])
    parts.append(f"--{boundary}--\r\n".encode())
    request = Request(
        url,
        data=b"".join(parts),
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except HTTPError as error:
        body = error.read().decode("utf-8")
        return error.code, json.loads(body) if body else {}


def main() -> None:
    args = parse_args()
    if args.runs < 1:
        raise ValueError("--runs 必须大于等于 1")

    scenario_names = list(CASES) if args.scenario == "all" else [args.scenario]
    run_stamp = datetime.now().astimezone().strftime("%Y%m%d-%H%M%S")
    results = {"run_stamp": run_stamp, "base_url": args.base_url, "scenarios": {}}

    for scenario_name in scenario_names:
        case = CASES[scenario_name]
        samples = []
        for run_number in range(1, args.runs + 1):
            session_id = f"perf-{run_stamp}-{scenario_name}-{run_number}"
            started_at = perf_counter()
            status_code, payload = post_form(
                f"{args.base_url.rstrip('/')}/chat",
                {"session_id": session_id, "message": case["message"]},
                args.timeout,
            )
            duration_ms = (perf_counter() - started_at) * 1000
            reply = payload.get("reply", "")
            ticket_match = TICKET_PATTERN.search(reply)
            success = (
                status_code == 200
                and case["required_text"] in reply
                and ticket_match is not None
            )
            sample = {
                "run": run_number,
                "session_id": session_id,
                "status_code": status_code,
                "duration_ms": round(duration_ms, 3),
                "success": success,
                "ticket_id": ticket_match.group(0) if ticket_match else None,
                "reply_chars": len(reply),
            }
            samples.append(sample)
            print(
                f"{scenario_name} run={run_number} status={status_code} "
                f"duration_ms={sample['duration_ms']} success={success}"
            )

        results["scenarios"][scenario_name] = {
            "message": case["message"],
            "summary": summarize(samples),
            "samples": samples,
        }

    output_path = args.output or Path("data/perf") / f"benchmark_{run_stamp}.json"
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"结果已写入: {output_path}")


if __name__ == "__main__":
    main()
