from __future__ import annotations

import json
from pathlib import Path
import xml.etree.ElementTree as ET


def _empty_result() -> dict:
    return {
        "available": False,
        "scenarios": [],
        "duration_ms": 0,
    }


def parse_cucumber_json(report_path: str | Path) -> dict:
    path = Path(report_path)
    if not path.is_file():
        return _empty_result()
    data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    if not isinstance(data, list):
        raise ValueError("Cucumber JSON report must contain a feature array.")

    scenarios: list[dict] = []
    duration_ns = 0
    for feature in data:
        if not isinstance(feature, dict):
            continue
        feature_uri = str(feature.get("uri", ""))
        for element in feature.get("elements", []):
            if not isinstance(element, dict) or element.get("type") != "scenario":
                continue
            statuses: list[str] = []
            duration_ns_scenario = 0
            for step in element.get("steps", []):
                result = step.get("result", {}) if isinstance(step, dict) else {}
                statuses.append(str(result.get("status", "undefined")))
                duration_ns_scenario += int(result.get("duration", 0) or 0)
            for hook in element.get("before", []) + element.get("after", []):
                result = hook.get("result", {}) if isinstance(hook, dict) else {}
                statuses.append(str(result.get("status", "undefined")))
                duration_ns_scenario += int(result.get("duration", 0) or 0)
            if "failed" in statuses or "ambiguous" in statuses:
                status = "failed"
            elif "undefined" in statuses or "pending" in statuses:
                status = "error"
            elif "skipped" in statuses:
                status = "skipped"
            elif statuses and all(item == "passed" for item in statuses):
                status = "passed"
            else:
                status = "skipped"
            scenarios.append(
                {
                    "feature": feature_uri,
                    "name": str(element.get("name", "")),
                    "line": element.get("line"),
                    "status": status,
                    "duration_ms": duration_ns_scenario // 1_000_000,
                }
            )
            duration_ns += duration_ns_scenario
    return {
        "available": True,
        "scenarios": scenarios,
        "duration_ms": duration_ns // 1_000_000,
    }


def parse_junit_xml(report_path: str | Path) -> dict:
    path = Path(report_path)
    if not path.is_file():
        return _empty_result()
    root = ET.parse(path).getroot()
    suites = [root] if root.tag.endswith("testsuite") else root.findall(".//testsuite")
    scenarios: list[dict] = []
    duration_ms = 0
    for suite in suites:
        duration_ms += int(float(suite.attrib.get("time", "0")) * 1000)
        for testcase in suite.findall("./testcase"):
            error = testcase.find("error")
            failure = testcase.find("failure")
            skipped = testcase.find("skipped")
            status = (
                "error"
                if error is not None
                else "failed"
                if failure is not None
                else "skipped"
                if skipped is not None
                else "passed"
            )
            scenarios.append(
                {
                    "feature": testcase.attrib.get("classname", ""),
                    "name": testcase.attrib.get("name", ""),
                    "line": None,
                    "status": status,
                    "duration_ms": int(float(testcase.attrib.get("time", "0")) * 1000),
                }
            )
    return {
        "available": True,
        "scenarios": scenarios,
        "duration_ms": duration_ms,
    }
