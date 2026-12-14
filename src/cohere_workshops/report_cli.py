"""Summarize saved version-search, rerank, and agent JSONL records offline."""

import argparse
import json
from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path

from cohere_workshops.versions import CURRENT


def _ranking_metrics(valid: Sequence[bool]) -> dict[str, float]:
    if not valid or any(type(value) is not bool for value in valid):
        raise ValueError("expected a nonempty ranking with boolean validity")
    return {
        "wrong-version first": float(not valid[0]),
        "current in returned top K": float(any(valid)),
        "stale share": sum(not status for status in valid) / len(valid),
    }


def _record_metrics(record: dict) -> tuple[str, list[str], dict[str, float]] | None:
    if "models" in record and "declined" in record:
        models = [f"{key}={value}" for key, value in sorted(record["models"].items())]
        git_filter = record.get("git_filter")
        if type(record["declined"]) is not bool or (
            git_filter is not None and type(git_filter) is not bool
        ):
            raise ValueError("expected boolean agent settings")
        filter_label = "unrecorded" if git_filter is None else ("on" if git_filter else "off")
        metrics = {"declined": float(record["declined"])}
        if not record["declined"]:
            stale = record["stale_references"]
            if not isinstance(stale, list):
                raise ValueError("expected a list of stale references")
            metrics["answers with stale references"] = float(bool(stale))
            metrics["stale references per answer"] = len(stale)
        return f"agent · Git filter {filter_label}", models, metrics
    if "reranked" in record and "rerank_model" in record:
        k = record["k"]
        if type(k) is not int or k < 1:
            raise ValueError("expected a positive top K")
        models = [f"embed={record['embed_model']}", f"rerank={record['rerank_model']}"]
        config = f"rerank · {record['format']} · K={k}"
        # The saved check already accounts for the selected target revision.
        check = record["rerank_check"]
        first, current = check["top_result_is_current"], check["current_in_top_k"]
        share = check["stale_rate_at_k"]
        if type(first) is not bool or type(current) is not bool:
            raise ValueError("expected boolean rerank metrics")
        if type(share) not in (int, float) or not 0 <= share <= 1:
            raise ValueError("expected a stale fraction between 0 and 1")
        return config, models, {
            "wrong-version first": float(not first),
            "current in returned top K": float(current),
            "stale share": float(share),
        }
    if "results" in record and "embed_model" in record and "level" in record:
        valid = [hit["status"] == CURRENT for hit in record["results"]]
        kind = f"version search · {record['level']}"
        return kind, [f"embed={record['embed_model']}"], _ranking_metrics(valid)
    return None


def build_report(paths: Sequence[Path], *, include_offline: bool = False) -> list[str]:
    """Aggregate per-record metrics by command, configuration, and model."""
    values: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    counts: dict[str, int] = defaultdict(int)
    for path in paths:
        with path.open(encoding="utf-8") as source:
            for number, line in enumerate(source, 1):
                if not line.strip():
                    continue
                try:
                    record = json.loads(line)
                    entry = _record_metrics(record) if isinstance(record, dict) else None
                except (ValueError, KeyError, TypeError, IndexError, AttributeError) as error:
                    raise ValueError(f"{path}:{number}: invalid run record") from error
                if entry is None:
                    continue
                kind, models, metrics = entry
                offline = any(model.split("=", 1)[1].startswith("offline") for model in models)
                if offline and not include_offline:
                    continue
                group = f"{kind} | {', '.join(models)}"
                counts[group] += 1
                for name, value in metrics.items():
                    values[group][name].append(value)

    lines = []
    for group in sorted(counts):
        count = counts[group]
        lines.append(f"{group} ({count} {'record' if count == 1 else 'records'})")
        for name, samples in values[group].items():
            mean = sum(samples) / len(samples)
            formatted = f"{mean:.2f}" if name == "stale references per answer" else f"{mean:.1%}"
            lines.append(f"  {name}: {formatted} (n={len(samples)})")
    return lines


def main(arguments: Sequence[str] | None = None) -> None:
    """Read JSONL files and print a report without network access."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path, help="A JSONL file or folder of JSONL files.")
    parser.add_argument("--include-offline", action="store_true", help="Include practice runs.")
    options = parser.parse_args(arguments)
    if not options.path.exists():
        parser.error(f"path does not exist: {options.path}")
    paths = sorted(options.path.glob("*.jsonl")) if options.path.is_dir() else [options.path]
    try:
        lines = build_report(paths, include_offline=options.include_offline)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print("\n".join(lines) if lines else "No matching run records.")


if __name__ == "__main__":
    main()
