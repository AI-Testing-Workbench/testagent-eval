#!/usr/bin/env python3
"""Dashboard export script for evaluation integration."""

import argparse
import json
from pathlib import Path
from datetime import datetime


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--json", action="store_true", help="Output JSON format")
    parser.add_argument("--session", required=True)
    parser.add_argument("--start-time", required=True)
    parser.add_argument("--end-time", required=True)
    args = parser.parse_args()

    safe = "".join(char if char.isalnum() or char in "-_" else "_" for char in args.session)
    root = Path.cwd() / "metrics"
    root.mkdir(parents=True, exist_ok=True)
    
    if args.json:
        file = root / f"dashboard-{safe}.json"
        data = {
            "export_type": "summary",
            "timestamp": datetime.now().isoformat(),
            "record_count": 1,
            "data": [
                {
                    "sessionID": args.session,
                    "modelID": "deepseek",
                    "providerID": "test-llm",
                    "team": "",
                    "room": "",
                    "group": "",
                    "user": "",
                    "version": "1.3.2",
                    "last_timestamp": f"{args.end_time}T23:59:53.791Z",
                    "total_tokens": 2193467.0,
                    "input_tokens": 206293.0,
                    "output_tokens": 12482.0,
                    "reasoning_tokens": 4900.0,
                    "cache_read_tokens": 1969792.0,
                    "cache_hit_rate": 89.8,
                    "user_prompts": 1.0,
                    "llm_requests": 39.0,
                    "llm_ttft_ms": 16.41,
                    "compacted": 0.0,
                    "tool_calls": 37.0,
                    "tool_fail_execution": 0.0,
                    "tool_fail_invalid_args": 0.0,
                    "tool_questions": 1.0,
                    "tool_tasks": 29.0,
                    "event_count": 2832974
                }
            ]
        }
        with file.open("w", encoding="utf-8") as output:
            json.dump(data, output, indent=2, ensure_ascii=False)
        
        print("Mock dashboard export completed")
        print(file.resolve())
    else:
        # Legacy CSV format
        import csv
        file = root / f"dashboard-{safe}.csv"
        with file.open("w", newline="", encoding="utf-8") as output:
            writer = csv.DictWriter(output, fieldnames=["session_id", "start_time", "end_time", "status"])
            writer.writeheader()
            writer.writerow(
                {
                    "session_id": args.session,
                    "start_time": args.start_time,
                    "end_time": args.end_time,
                    "status": "mock",
                }
            )
        print("Mock dashboard export completed")
        print(file.resolve())


if __name__ == "__main__":
    main()
