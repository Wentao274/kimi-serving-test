"""k3selfcheck pytest 配置：自包含框架（选项/fixtures/Collector/报告，复用 engineering.core）。

报告：reports/k3selfcheck/<时间戳>/<model>_k3selfcheck_report_<时间戳>.html + report_data.json。
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from engineering.core.client import VendorClient
from engineering.core.config import (RUN_LABEL_DISPLAY, Settings,
                                     from_pytest_config, safe_run_label)
from engineering.core.recorder import CaseRecord, Collector
from engineering.core.report import render_html
from k3selfcheck.module_titles import (SUBGROUP_ORDER, case_subgroup,
                                       subgroup_tag, titles_for)

SETTINGS: Settings | None = None
COLLECTOR: Collector | None = None

_TITLE = "K3 供应商自测（功能兼容性）"
_FILE_TAG = "k3selfcheck_report"
_SUITE = "k3selfcheck"


def pytest_addoption(parser):
    group = parser.getgroup(_SUITE, "K3 供应商自测（功能兼容性）")
    group.addoption("--base-url", default=None, help="供应商 API base url，或 KST_BASE_URL")
    group.addoption("--api-key", default=None, help="供应商 API key，或 KST_API_KEY")
    group.addoption("--model", default=None, help="被测模型名，或 KST_MODEL")
    group.addoption("--official-base-url", default=None, help="官方 API base url（可选，对照用）")
    group.addoption("--official-api-key", default=None, help="官方 API key（可选）")
    group.addoption("--official-model", default=None, help="官方模型名（可选）")
    group.addoption("--timeout", type=float, default=None, help="单请求读超时秒数，默认 600")
    group.addoption("--include-heavy", action="store_true", help="运行重负载用例")
    group.addoption("--report-dir", default=None, help="报告输出目录，默认 reports/")
    group.addoption("--run-label", default=None,
                    help="运行侧标签（vendor/official），拼入报告文件名与报告头，或 KST_RUN_LABEL")


def pytest_configure(config):
    global SETTINGS, COLLECTOR
    SETTINGS = from_pytest_config(config)
    COLLECTOR = Collector()
    config.addinivalue_line("markers", "heavy: 重负载用例，需 --include-heavy 才运行")


@pytest.fixture(scope="session")
def settings() -> Settings:
    assert SETTINGS is not None
    return SETTINGS


@pytest.fixture(scope="session")
def client(settings) -> VendorClient:
    problems = settings.validate()
    if problems:
        pytest.fail("配置不完整：\n  - " + "\n  - ".join(problems), pytrace=False)
    return VendorClient(settings.base_url, settings.api_key, settings.model, settings.timeout)


@pytest.fixture(scope="session")
def official_client(settings) -> VendorClient | None:
    if not settings.has_official:
        return None
    return VendorClient(settings.official_base_url, settings.official_api_key,
                        settings.official_model, settings.timeout)


@pytest.fixture(scope="session")
def collector() -> Collector:
    assert COLLECTOR is not None
    return COLLECTOR


@pytest.fixture
def rec(request, collector) -> CaseRecord:
    node = request.node
    module = node.module.__name__ if node.module else "unknown"
    param_id = node.callspec.id if hasattr(node, "callspec") else ""
    doc = (node.function.__doc__ or "").strip().splitlines()
    title = node.originalname or node.name
    if param_id:
        title = f"{title} [{param_id}]"
    record = CaseRecord(
        suite=module,
        case_id=node.nodeid,
        title=title,
        description=doc[0] if doc else "",
        started_at=time.strftime("%Y-%m-%d %H:%M:%S"),
    )
    node._case_record = record
    yield record
    collector.add(record)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item, call):
    report = yield
    record: CaseRecord | None = getattr(item, "_case_record", None)
    if record is None:
        if report.when == "setup" and report.skipped:
            record = CaseRecord(
                suite=item.module.__name__ if item.module else "unknown",
                case_id=item.nodeid,
                title=item.name,
                outcome="skipped",
                error=str(report.longrepr)[:2000] if report.longrepr else "",
                started_at=time.strftime("%Y-%m-%d %H:%M:%S"),
            )
            item._pending_skip_record = record
        return report
    if report.when == "call" or (report.when == "setup" and report.failed):
        if report.failed:
            record.outcome = "error" if report.when == "setup" else "failed"
            record.error = str(report.longrepr)[:8000]
        elif report.skipped:
            record.outcome = "skipped"
            if report.longrepr:
                record.error = str(report.longrepr)[:2000]
    return report


def pytest_sessionfinish(session, exitstatus):
    global COLLECTOR, SETTINGS
    collector, settings = COLLECTOR, SETTINGS
    if collector is None:
        return
    if session.config.option.collectonly or not collector.records:
        return
    for item in getattr(session, "items", []):
        pending = getattr(item, "_pending_skip_record", None)
        if pending is not None and not any(r.case_id == pending.case_id for r in collector.records):
            collector.add(pending)
    collector.finish()

    stamp = time.strftime("%Y%m%d_%H%M%S")
    out_dir = Path(settings.report_dir if settings else "reports") / _SUITE / stamp
    out_dir.mkdir(parents=True, exist_ok=True)

    data_path = out_dir / "report_data.json"
    safe_model = "".join(c if (c.isalnum() or c in "._-") else "_"
                         for c in (settings.model if settings else "model"))
    run_label = settings.run_label if settings else ""
    label_seg = f"{safe_run_label(run_label)}_" if safe_run_label(run_label) else ""
    html_path = out_dir / f"{safe_model}_{label_seg}{_FILE_TAG}_{stamp.replace('_', '')}.html"

    # 部署版本（若响应头含 X-Msh-ProviderDeployId 则记录）
    deploy_id = ""
    for r in collector.records:
        headers = (r.extra or {}).get("response_headers") or {}
        deploy_id = headers.get("x-msh-providerdeployid", "")
        if deploy_id:
            break

    # 协议支持清单（依据 k01 三协议探测结果）
    proto_support = {"Chat": "未测"}
    for r in collector.records:
        cid = r.case_id
        if "test_k01_chat" in cid:
            proto_support["Chat"] = "开放" if r.outcome == "passed" else f"异常({r.outcome})"
        elif "test_k01_responses" in cid:
            proto_support["Responses"] = "开放" if r.outcome == "passed" else f"未开放/异常({r.outcome})"
        elif "test_k01_messages" in cid:
            proto_support["Messages"] = "开放" if r.outcome == "passed" else f"未开放/异常({r.outcome})"

    meta = {
        "模型": settings.model if settings else "?",
        "部署版本": deploy_id or "（响应头未返回 X-Msh-ProviderDeployId）",
        "协议支持清单": "；".join(f"{k}: {v}" for k, v in proto_support.items()),
        "Endpoint": settings.base_url if settings else "?",
        "开始时间": collector.started_at,
        "结束时间": collector.finished_at,
        "含重负载用例": "是" if (settings and settings.include_heavy) else "否",
    }
    if run_label:
        meta["运行侧"] = RUN_LABEL_DISPLAY.get(run_label, run_label)

    payload = collector.to_dict()
    payload["meta"] = meta
    data_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    html_path.write_text(
        render_html(collector, meta, module_titles=titles_for(_SUITE),
                    subgroup_spec=(SUBGROUP_ORDER, case_subgroup, subgroup_tag)),
        encoding="utf-8")

    summary = collector.summary()
    print("\n" + "=" * 70)
    print(f"{_TITLE} 报告已生成：")
    print(f"  HTML : {html_path}")
    print(f"  JSON : {data_path}")
    print(f"  汇总 : 共 {summary['total']} 例 | 通过 {summary['passed']} | "
          f"失败 {summary['failed']} | 错误 {summary['error']} | "
          f"跳过 {summary['skipped']} | 软性警告 {summary['soft_warnings']}")
    print("=" * 70)
