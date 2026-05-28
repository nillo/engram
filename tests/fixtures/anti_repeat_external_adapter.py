from __future__ import annotations

import json
import sys


def main() -> int:
    payload = json.load(sys.stdin)
    packets = []
    for case in payload["cases"]:
        lines = ["# External Adapter", str(case.get("session_1_goal") or ""), str(case["session_2_prompt"])]
        for event in case.get("session_1_events", []):
            lines.append(f"{event.get('kind')}: {event.get('content') or ''}")
            for key in ("files", "symbols", "commands", "tests"):
                if event.get(key):
                    lines.append(f"{key}: {', '.join(str(item) for item in event[key])}")
        lines.append(str(case.get("session_1_outcome") or ""))
        packets.append(
            {
                "scenario_id": case["scenario_id"],
                "packet": "\n".join(line for line in lines if line),
                "details": {"fixture": True},
            }
        )
    json.dump({"schema_version": 1, "system": "fixture", "case_packets": packets}, sys.stdout)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
