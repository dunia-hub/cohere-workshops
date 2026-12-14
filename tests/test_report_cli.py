import json

import pytest

from cohere_workshops.report_cli import main
from cohere_workshops.versions import CURRENT


def write_records(path, records):
    path.write_text("".join(json.dumps(record) + "\n" for record in records))


def test_report_retrieval_and_agent_metrics(tmp_path, capsys):
    version = {"embed_model": "embed-v4.0", "level": "symbol"}
    agent = {
        "models": {"embed": "embed-v4.0", "command": "command-a"},
        "git_filter": True,
    }
    write_records(
        tmp_path / "version-runs.jsonl",
        [
            {**version, "results": [{"status": "outdated"}, {"status": CURRENT}]},
            {**version, "results": [{"status": CURRENT}]},
            {**version, "embed_model": "offline-word-hashing", "results": [{"status": CURRENT}]},
        ],
    )
    write_records(
        tmp_path / "rerank-runs.jsonl",
        [{
            "embed_model": "embed-v4.0", "rerank_model": "rerank-v4", "format": "code", "k": 1,
            "reranked": [{"status": CURRENT}, {"status": "outdated"}],
            "rerank_check": {
                "top_result_is_current": False,
                "current_in_top_k": False,
                "stale_rate_at_k": 1.0,
            },
        }],
    )
    write_records(
        tmp_path / "agent-runs.jsonl",
        [
            {**agent, "declined": True, "stale_references": []},
            {**agent, "declined": False, "stale_references": ["x", "y"]},
        ],
    )

    main([str(tmp_path)])
    report = capsys.readouterr().out
    assert "wrong-version first: 50.0% (n=2)" in report
    assert "current in returned top K: 100.0% (n=2)" in report
    assert "stale share: 25.0% (n=2)" in report
    assert "rerank · code · K=1" in report
    assert "current in returned top K: 0.0% (n=1)" in report
    assert "declined: 50.0% (n=2)" in report
    assert "answers with stale references: 100.0% (n=1)" in report
    assert "stale references per answer: 2.00 (n=1)" in report
    assert "offline-word-hashing" not in report

    main([str(tmp_path / "version-runs.jsonl"), "--include-offline"])
    assert "embed=offline-word-hashing (1 record)" in capsys.readouterr().out


def test_bad_json_reports_file_and_line(tmp_path, capsys):
    path = tmp_path / "broken.jsonl"
    path.write_text("\ninvalid JSON\n")
    with pytest.raises(SystemExit) as error:
        main([str(path)])
    assert error.value.code == 2
    assert "broken.jsonl:2: invalid run record" in capsys.readouterr().err


def test_no_supported_records(tmp_path, capsys):
    write_records(tmp_path / "other.jsonl", [{"unrelated": True}])
    main([str(tmp_path)])
    assert "No matching run records." in capsys.readouterr().out


def test_older_agent_record_without_filter_setting(tmp_path, capsys):
    write_records(
        tmp_path / "agent-runs.jsonl",
        [{"models": {"command": "command-a"}, "declined": True, "stale_references": []}],
    )
    main([str(tmp_path)])
    report = capsys.readouterr().out
    assert "Git filter unrecorded" in report
    assert "declined: 100.0% (n=1)" in report
    assert "answers with stale references" not in report
