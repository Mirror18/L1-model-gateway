"""网关延迟开销 benchmark：直连 L0 vs 经 L1 网关（流式 TTFT / 总延迟）。

用法：
  .venv/bin/python benchmark/run.py --samples 5
前置：L0 引擎已在 --direct-url（默认 http://127.0.0.1:8000/v1）运行。
脚本会在随机本地端口启动一个临时 L1 网关，测完自动关闭。
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[1]
PROMPT = "用一句话介绍北京。"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_health(url: str, timeout_s: float = 20.0) -> None:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            if httpx.get(url, timeout=1.0).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.2)
    raise RuntimeError(f"服务未就绪: {url}")


def _write_config(tmpdir: Path, direct_url: str, model: str) -> Path:
    cfg_path = tmpdir / "gateway.toml"
    cfg_path.write_text(
        f"""
[server]
host = "127.0.0.1"
port = 8100
database_url = "postgresql://aicoding:aicoding@127.0.0.1:55432/aicoding"
db_schema = "l1"
redis_url = "redis://127.0.0.1:6379/0"
trace_dir = "{(tmpdir / 'traces').as_posix()}"
admin_token = "bench-admin"

[limits]
default_reserve_tokens = 512
rpm_window_s = 60

[routing]
allowed_fails = 3
fail_window_s = 60
cooldown_s = 60
max_attempts = 2

[[backends]]
name = "l0-local"
type = "openai"
base_url = "{direct_url}"
models = ["{model}"]
priority = 10
timeout_s = 120.0
price_input_per_1m_usd = 0.0
price_output_per_1m_usd = 0.0
enabled = true
""",
        encoding="utf-8",
    )
    return cfg_path


def _measure_one(client: httpx.Client, url: str, headers: dict[str, str], body: dict[str, Any]) -> dict[str, Any]:
    """发一次流式请求，返回 {ttft_ms, total_ms, chunks}。"""
    start = time.perf_counter()
    ttft_ms: float | None = None
    chunks = 0
    with client.stream("POST", url, json=body, headers=headers) as resp:
        resp.raise_for_status()
        for line in resp.iter_lines():
            if not line.startswith("data:"):
                continue
            raw = line[5:].strip()
            if raw == "[DONE]":
                break
            try:
                obj = json.loads(raw)
            except json.JSONDecodeError:
                continue
            chunks += 1
            if ttft_ms is None:
                for choice in obj.get("choices") or []:
                    delta = choice.get("delta") or {}
                    if delta.get("content") or delta.get("reasoning_content"):
                        ttft_ms = (time.perf_counter() - start) * 1000.0
                        break
    total_ms = (time.perf_counter() - start) * 1000.0
    if ttft_ms is None:
        ttft_ms = total_ms
    return {"ttft_ms": round(ttft_ms, 2), "total_ms": round(total_ms, 2), "chunks": chunks}


def _run_samples(
    client: httpx.Client,
    url: str,
    headers: dict[str, str],
    body: dict[str, Any],
    *,
    samples: int,
    warmup: int,
) -> list[dict[str, Any]]:
    for _ in range(warmup):
        _measure_one(client, url, headers, body)
    return [_measure_one(client, url, headers, body) for _ in range(samples)]


def _stats(rows: list[dict[str, Any]], key: str) -> dict[str, float]:
    values = [r[key] for r in rows]
    return {
        "median": round(statistics.median(values), 2),
        "mean": round(statistics.mean(values), 2),
        "min": round(min(values), 2),
        "max": round(max(values), 2),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="L1 网关延迟开销 benchmark")
    parser.add_argument("--direct-url", default="http://127.0.0.1:8000/v1", help="直连 L0 的 OpenAI base_url")
    parser.add_argument("--model", default="qwen3-0.6b")
    parser.add_argument("--samples", type=int, default=5)
    parser.add_argument("--warmup", type=int, default=1)
    parser.add_argument("--max-tokens", type=int, default=32)
    parser.add_argument("--max-overhead-ms", type=float, default=50.0)
    parser.add_argument("--out", default=str(ROOT / "benchmark" / "results.json"))
    args = parser.parse_args(argv)

    _wait_health(args.direct_url.rstrip("/") + "/models")

    gateway_port = _free_port()
    tmpdir = Path(tempfile.mkdtemp(prefix="l1-bench-"))
    cfg_path = _write_config(tmpdir, args.direct_url, args.model)
    log_path = tmpdir / "gateway.log"
    with log_path.open("wb") as log_file:
        proc = subprocess.Popen(
            [
                sys.executable, "-m", "gateway", "serve",
                "--config", str(cfg_path), "--host", "127.0.0.1", "--port", str(gateway_port),
            ],
            cwd=str(ROOT),
            stdout=log_file,
            stderr=log_file,
            env={**os.environ},
        )
    gateway_base = f"http://127.0.0.1:{gateway_port}"
    try:
        _wait_health(gateway_base + "/healthz")
        issue_resp = httpx.post(
            gateway_base + "/admin/keys",
            json={"tenant": "bench", "rpm_limit": 0, "daily_token_quota": 0},
            headers={"Authorization": "Bearer bench-admin"},
            timeout=10.0,
        )
        issue_resp.raise_for_status()
        api_key = issue_resp.json()["key"]

        body = {
            "model": args.model,
            "messages": [{"role": "user", "content": PROMPT}],
            "max_tokens": args.max_tokens,
            "temperature": 0,
            "stream": True,
            "stream_options": {"include_usage": True},
            "enable_thinking": False,
        }
        direct_url = args.direct_url.rstrip("/") + "/chat/completions"
        gateway_url = gateway_base + "/v1/chat/completions"
        gateway_headers = {"Authorization": f"Bearer {api_key}"}

        with httpx.Client(timeout=120.0) as client:
            direct_rows = _run_samples(
                client, direct_url, {}, body, samples=args.samples, warmup=args.warmup
            )
            gateway_rows = _run_samples(
                client, gateway_url, gateway_headers, body, samples=args.samples, warmup=args.warmup
            )
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()

    direct_ttft = _stats(direct_rows, "ttft_ms")
    gateway_ttft = _stats(gateway_rows, "ttft_ms")
    direct_total = _stats(direct_rows, "total_ms")
    gateway_total = _stats(gateway_rows, "total_ms")
    ttft_overhead = round(gateway_ttft["median"] - direct_ttft["median"], 2)
    total_overhead = round(gateway_total["median"] - direct_total["median"], 2)
    verdict = "pass" if ttft_overhead < args.max_overhead_ms else "fail"
    result = {
        "date": time.strftime("%Y-%m-%d"),
        "model": args.model,
        "prompt": PROMPT,
        "max_tokens": args.max_tokens,
        "samples": args.samples,
        "warmup": args.warmup,
        "direct_ttft_ms": direct_ttft,
        "gateway_ttft_ms": gateway_ttft,
        "ttft_overhead_median_ms": ttft_overhead,
        "direct_total_ms": direct_total,
        "gateway_total_ms": gateway_total,
        "total_overhead_median_ms": total_overhead,
        "max_overhead_ms": args.max_overhead_ms,
        "verdict": verdict,
        "direct_samples": direct_rows,
        "gateway_samples": gateway_rows,
    }
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if verdict == "pass" else 1


if __name__ == "__main__":
    sys.exit(main())
