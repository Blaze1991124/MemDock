"""Synthetic sandbox benchmark harness for MemDock scanning and search latency."""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import sys
import tempfile
import time
from typing import Any

from memdock.cards import scan_space_cards
from memdock.config import load_config
from memdock.frontmatter import render_new_card
from memdock.index import ScanIndexBackend

DEFAULT_QUERIES: tuple[str, ...] = (
    "周报",
    "评审",
    "排期",
    "预算",
    "规范",
    "测试",
    "部署",
    "审批",
    "归档",
    "指标",
)


def _log(level: str, message: str) -> None:
    sys.stderr.write(f"[{level}] {message}\n")


def _toml_str(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _percentile_ms(samples: list[float], fraction: float) -> float:
    ordered = sorted(samples)
    rank = max(1, math.ceil(fraction * len(ordered)))
    return ordered[min(len(ordered) - 1, rank - 1)]


def _populate_synthetic_sandbox(
    root: Path,
    card_count: int,
    queries: tuple[str, ...],
) -> tuple[Path, int]:
    memory_home = root / "memory_home"
    workspace = root / "ws_work"
    workspace.mkdir(parents=True, exist_ok=True)

    space_root = memory_home / "spaces" / "work"
    l0_dir = space_root / "L0"
    l1_dir = space_root / "L1"
    l0_dir.mkdir(parents=True, exist_ok=True)
    l1_dir.mkdir(parents=True, exist_ok=True)

    config_text = "\n".join(
        [
            "read_only = true",
            "",
            "[profile]",
            "read_only = true",
            "",
            "[[bindings]]",
            f"workspace = {_toml_str(str(workspace))}",
            'space_id = "work"',
            "read_only = true",
            "",
        ]
    )
    (memory_home / "config.toml").write_text(config_text, encoding="utf-8", newline="\n")

    l0_count = 20 if card_count >= 100 else max(1, min(10, card_count // 4))
    remaining = max(0, card_count - l0_count)
    current_l1_count = min(23, remaining)
    historical_l1_count = remaining - current_l1_count

    for idx in range(l0_count):
        term_a = queries[idx % len(queries)]
        term_b = queries[(idx + 3) % len(queries)]
        card_id = f"m_0{idx:05x}"
        fm = {
            "id": card_id,
            "title": f"合成状态卡 {idx + 1} {term_a}",
            "lifecycle": "active",
            "tags": [term_a, term_b, "synthetic"],
            "business_fact_as_of": "2026-12-10",
            "updated": "2026-12-15",
        }
        body = (
            f"## 当前状态\n合成项目 {idx + 1} 围绕 {term_a} 与 {term_b} 推进。\n\n"
            f"## 当前待办\n- [ ] 核对 {term_a} 交付物｜合成角色｜2026-12-30\n"
        )
        (l0_dir / f"l0_{idx:03d}.md").write_text(
            render_new_card(fm, body), encoding="utf-8", newline="\n"
        )

    for idx in range(current_l1_count):
        term_a = queries[idx % len(queries)]
        term_b = queries[(idx + 1) % len(queries)]
        card_id = f"m_1{idx:05x}"
        fm = {
            "id": card_id,
            "title": f"合成有效规则 {idx + 1} {term_a}",
            "validity": "current",
            "tags": [term_a, term_b, "rule"],
            "project": f"proj_{idx % 5}",
            "business_fact_as_of": "2026-11-20",
            "updated": "2026-12-01",
        }
        body = (
            f"已确认的合成规则 {idx + 1}：涉及 {term_a} 流程时须先完成 {term_b} 核对。\n"
            "仅用于性能微测，不含任何真实业务信息。\n"
        )
        (l1_dir / f"l1_cur_{idx:03d}.md").write_text(
            render_new_card(fm, body), encoding="utf-8", newline="\n"
        )

    for idx in range(historical_l1_count):
        term_a = queries[idx % len(queries)]
        card_id = f"m_2{idx:05x}"
        fm = {
            "id": card_id,
            "title": f"合成历史记录 {idx + 1} {term_a}",
            "validity": "historical",
            "tags": [term_a, "archive"],
            "updated": "2026-06-01",
        }
        body = f"历史合成条目 {idx + 1}，主题 {term_a}，仅用于干扰规模测试。\n"
        (l1_dir / f"l1_hist_{idx:03d}.md").write_text(
            render_new_card(fm, body), encoding="utf-8", newline="\n"
        )

    active_card_count = l0_count + current_l1_count
    return memory_home, active_card_count


def run_benchmark(
    card_count: int = 154,
    queries: list[str] | None = None,
    repeats: int = 40,
) -> dict[str, Any]:
    """Measure cold start, scan P50/P95, and search P50/P95 on a synthetic sandbox."""
    if isinstance(card_count, bool) or card_count < 1:
        raise ValueError("card_count must be an integer >= 1.")
    if isinstance(repeats, bool) or repeats < 1:
        raise ValueError("repeats must be an integer >= 1.")

    active_queries = tuple(queries) if queries is not None else DEFAULT_QUERIES
    if not active_queries:
        raise ValueError("queries must contain at least one query string.")

    with tempfile.TemporaryDirectory(prefix="memdock_bench_") as tmp_dir:
        memory_home, active_card_count = _populate_synthetic_sandbox(
            Path(tmp_dir),
            card_count,
            active_queries,
        )

        cold_t0 = time.perf_counter()
        _ = load_config(memory_home)
        backend = ScanIndexBackend(memory_home)
        _ = backend.search("work", query=active_queries[0], limit=5)
        cold_start_ms = (time.perf_counter() - cold_t0) * 1000.0

        scan_times_ms: list[float] = []
        for _ in range(repeats):
            t0 = time.perf_counter()
            scanned = scan_space_cards(memory_home, "work")
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            scan_times_ms.append(elapsed_ms)
            if len(scanned) != card_count:
                raise RuntimeError(
                    f"Expected {card_count} scanned cards, got {len(scanned)}."
                )

        query_times_ms: list[float] = []
        baselines: dict[str, tuple[tuple[str, ...], str | None]] = {}
        consistent_results = True
        for _ in range(repeats):
            for query in active_queries:
                t0 = time.perf_counter()
                page = backend.search("work", query=query, limit=5)
                query_times_ms.append((time.perf_counter() - t0) * 1000.0)
                signature = (tuple(item.id for item in page.items), page.next_cursor)
                if query not in baselines:
                    baselines[query] = signature
                elif baselines[query] != signature:
                    consistent_results = False

    return {
        "card_count": int(card_count),
        "active_card_count": int(active_card_count),
        "query_count": len(active_queries),
        "repeats": int(repeats),
        "cold_start_ms": round(cold_start_ms, 3),
        "scan_p50_ms": round(_percentile_ms(scan_times_ms, 0.50), 3),
        "scan_p95_ms": round(_percentile_ms(scan_times_ms, 0.95), 3),
        "query_p50_ms": round(_percentile_ms(query_times_ms, 0.50), 3),
        "query_p95_ms": round(_percentile_ms(query_times_ms, 0.95), 3),
        "consistent_results": consistent_results,
    }


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser for `memdock-bench`."""
    parser = argparse.ArgumentParser(
        prog="memdock-bench",
        description="Run synthetic-only scan and search benchmarks for MemDock.",
    )
    parser.add_argument(
        "--card-count",
        type=int,
        default=154,
        help="Total number of synthetic cards to generate (default: 154).",
    )
    parser.add_argument(
        "--repeats",
        type=int,
        default=40,
        help="Number of scan and per-query timing repetitions (default: 40).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit benchmark metrics as JSON to stdout.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for `memdock-bench`."""
    parser = build_parser()
    args = parser.parse_args(argv)

    _log(
        "INFO",
        f"Starting synthetic benchmark (card_count={args.card_count}, repeats={args.repeats}).",
    )
    try:
        report = run_benchmark(card_count=args.card_count, repeats=args.repeats)
    except ValueError as exc:
        _log("ERROR", str(exc))
        return 2

    _log(
        "INFO",
        (
            f"Completed synthetic benchmark: cold_start_ms={report['cold_start_ms']}, "
            f"query_p50_ms={report['query_p50_ms']}, query_p95_ms={report['query_p95_ms']}, "
            f"consistent={report['consistent_results']}."
        ),
    )
    if args.json:
        sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    else:
        for key, value in report.items():
            sys.stdout.write(f"{key}: {value}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
