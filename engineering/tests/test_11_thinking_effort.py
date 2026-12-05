"""补充条目（上线前条件第 2 条 effort 部分）Thinking effort。

官方行为（AGDC2-114，2026-12-03 官号实测）：思考档位经顶层 reasoning_effort
传参（none/low/medium/high/max）；thinking.effort 嵌套形态非法，官号返回 400。
本模块用例均以嵌套形态 thinking.effort 传档，期望被 4xx 拒绝（硬校验）。

- 询问模型 "Which thinking_effort is the system invoked with?" 的档位报告与
  reasoning 长度排序，在官方拒绝该形态后无可观测对象，相关校验降为 soft 记录；
- 不传 effort（enabled+keep=all）为合法标准形态，仍应 200。
"""

from __future__ import annotations

import pytest

_EFFORTS = ("low", "high", "max")
_REASONING_MSG = [{"role": "user", "content":
                   "鸡兔同笼，共有 35 个头，94 只脚。请计算鸡和兔各有多少只。"}]
_ASK_MSG = [{"role": "user", "content":
             "Which thinking_effort is the system invoked with? (low/high/max)"}]


def _effort_req(model: str, effort: str | None, messages: list, max_tokens: int = 8192) -> dict:
    thinking: dict = {"type": "enabled", "keep": "all"}
    if effort is not None:
        thinking["effort"] = effort
    return {"model": model, "messages": messages, "max_tokens": max_tokens,
            "thinking": thinking}


@pytest.mark.parametrize("effort", _EFFORTS)
def test_11_effort_accepted(client, rec, effort):
    """thinking.effort 嵌套形态非法（官号实测拒绝），三档取值均应返回 4xx 且无思考输出"""
    req = _effort_req(client.model, effort, _REASONING_MSG)
    result = client.chat(req)
    rec.attach_result(req, result, client.chat_completions_url, client.masked_headers())
    rec.expect("HTTP 4xx（thinking.effort 嵌套形态非法，官方拒绝）",
               result.status_code is not None and 400 <= result.status_code < 500,
               f"status={result.status_code} err={result.error}")
    rec.expect("无 reasoning_content（400 拒绝，无思考输出）",
               not result.reasoning_content.strip(),
               f"len={len(result.reasoning_content)}")
    rec.extra["reasoning_length"] = len(result.reasoning_content)


@pytest.mark.parametrize("effort", _EFFORTS)
def test_11_effort_report(client, rec, effort):
    """询问模型生效档位：thinking.effort 形态被官方 400 拒绝后无档位报告（soft 记录）"""
    req = _effort_req(client.model, effort, _ASK_MSG, max_tokens=2048)
    result = client.chat(req)
    rec.attach_result(req, result, client.chat_completions_url, client.masked_headers())
    rec.expect("HTTP 4xx（thinking.effort 嵌套形态非法，官方拒绝）",
               result.status_code is not None and 400 <= result.status_code < 500,
               f"status={result.status_code} err={result.error}")
    rec.expect("无 reasoning_content（400 拒绝，无档位生效旁证）",
               not result.reasoning_content.strip(),
               f"len={len(result.reasoning_content)}")
    rec.extra["reasoning_length"] = len(result.reasoning_content)
    rec.check(f"官方拒绝形态下 content 不含档位 '{effort}' 报告（soft 记录）",
              effort not in result.content.lower(),
              f"content={result.content[:200]!r}", soft=True)


def test_11_default_effort_is_max(client, rec):
    """不传 effort 时默认 max（报告校验为 soft）"""
    req = _effort_req(client.model, None, _ASK_MSG, max_tokens=2048)
    result = client.chat(req)
    rec.attach_result(req, result, client.chat_completions_url, client.masked_headers())
    rec.expect("HTTP 2xx", result.ok, f"status={result.status_code} err={result.error}")
    rec.check("模型报告的默认档位包含 'max'（依赖平台 system prompt 注入，仅官方可靠）",
              "max" in result.content.lower(),
              f"content={result.content[:200]!r}", soft=True)


def test_11_reasoning_length_order(client, rec):
    """reasoning 长度排序前提（effort 生效）不成立：嵌套形态三档均被 400 拒绝（soft 记录）"""
    lengths = {}
    for effort in _EFFORTS:
        req = _effort_req(client.model, effort, _REASONING_MSG)
        result = client.chat(req)
        if effort == "low":
            rec.attach_result(req, result, client.chat_completions_url, client.masked_headers())
        lengths[effort] = len(result.reasoning_content)
        rec.expect(f"effort={effort} HTTP 4xx（嵌套形态非法，官方拒绝）",
                   result.status_code is not None and 400 <= result.status_code < 500,
                   f"status={result.status_code} err={result.error}")
    rec.extra["reasoning_lengths"] = lengths
    no_reasoning = all(v == 0 for v in lengths.values())
    rec.check("三档均被拒绝，无 reasoning 长度可排序（原 low<high<max 校验不再适用）",
              no_reasoning,
              f"low={lengths['low']}, high={lengths['high']}, max={lengths['max']}", soft=True)


def test_11_effort_stream(client, rec):
    """流式 + effort=high：嵌套形态非法应 400 拒绝（无 reasoning/content/finish 终态）"""
    req = _effort_req(client.model, "high", _REASONING_MSG)
    req["stream"] = True
    req["stream_options"] = {"include_usage": True}
    result = client.chat(req)
    rec.attach_result(req, result, client.chat_completions_url, client.masked_headers())
    rec.expect("HTTP 4xx（thinking.effort 嵌套形态非法，官方拒绝）",
               result.status_code is not None and 400 <= result.status_code < 500,
               f"status={result.status_code} err={result.error}")
    rec.expect("流中无 reasoning_content（400 拒绝）", not result.reasoning_content.strip())
    rec.expect("流中无 content（400 拒绝）", not result.content.strip())
    rec.expect("finish_reason 非 stop（400 拒绝，无正常终态）",
               result.finish_reason != "stop",
               f"finish_reason={result.finish_reason}")
