"""CLI 入口：python -m gateway <serve|check|keys|usage|costs|backends>。"""
from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from gateway.config import ConfigError, GatewayConfig
from gateway.store.postgres import Store


def _load_config(args: argparse.Namespace) -> GatewayConfig:
    return GatewayConfig.load(args.config)


def _cmd_check(args: argparse.Namespace) -> int:
    """校验配置、初始化数据库 schema 并 seed 后端。"""
    cfg = _load_config(args)
    store = Store(cfg.server.database_url, schema=cfg.server.db_schema)
    store.verify_schema()
    seeded = store.seed_backends(cfg.backends)
    backends = store.list_backends()
    summary: dict[str, Any] = {
        "status": "ok",
        "config": cfg.source_path or "(defaults)",
        "host": cfg.server.host,
        "port": cfg.server.port,
        "database_url": cfg.server.database_url,
        "db_schema": cfg.server.db_schema,
        "trace_dir": cfg.server.trace_dir,
        "admin_token_set": bool(cfg.server.admin_token),
        "seeded_backends": seeded,
        "backends": [
            {
                "name": b.name,
                "enabled": b.enabled,
                "priority": b.priority,
                "base_url": b.base_url,
                "models": b.models,
                "has_api_key": bool(b.resolved_api_key()),
            }
            for b in backends
        ],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    store.close()
    return 0


def _cmd_serve(args: argparse.Namespace) -> int:
    """启动 HTTP 服务。"""
    import uvicorn

    from gateway.api.app import create_app

    cfg = _load_config(args)
    host = args.host or cfg.server.host
    port = args.port or cfg.server.port
    app = create_app(cfg)
    uvicorn.run(app, host=host, port=port, log_level="info")
    return 0


def _cmd_keys(args: argparse.Namespace) -> int:
    """管理 API Key：create / list / revoke。"""
    from gateway.core import auth

    cfg = _load_config(args)
    store = Store(cfg.server.database_url, schema=cfg.server.db_schema)
    store.verify_schema()
    if args.keys_cmd == "create":
        record, plaintext = auth.issue_key(
            store,
            tenant=args.tenant,
            name=args.name or "",
            rpm_limit=args.rpm,
            daily_token_quota=args.daily_quota,
        )
        out = record.public_dict()
        out["key"] = plaintext
        print(json.dumps(out, ensure_ascii=False, indent=2))
        store.close()
        return 0
    if args.keys_cmd == "list":
        keys = [k.public_dict() for k in store.list_keys(tenant=args.tenant)]
        print(json.dumps({"keys": keys}, ensure_ascii=False, indent=2))
        store.close()
        return 0
    if args.keys_cmd == "revoke":
        ok = auth.revoke_key(store, args.key_id)
        if not ok:
            print(f"key 不存在: {args.key_id}", file=sys.stderr)
            store.close()
            return 1
        print(json.dumps({"id": args.key_id, "status": "revoked"}, ensure_ascii=False))
        store.close()
        return 0
    store.close()
    return 2


def _cmd_usage(args: argparse.Namespace) -> int:
    """查询用量明细/聚合。"""
    cfg = _load_config(args)
    store = Store(cfg.server.database_url, schema=cfg.server.db_schema)
    store.verify_schema()
    filters: dict[str, Any] = {
        "key_id": args.key_id,
        "tenant": args.tenant,
        "model": args.model,
        "backend": args.backend,
        "since": args.since,
        "until": args.until,
    }
    if args.group_by:
        rows = store.aggregate_usage(group_by=args.group_by, **filters)
        payload = {"group_by": args.group_by, "summary": store.usage_summary(**filters), "rows": rows}
    else:
        items = [
            r.to_dict()
            for r in store.query_usage(**filters, limit=args.limit, offset=args.offset)
        ]
        payload = {"summary": store.usage_summary(**filters), "items": items}
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    store.close()
    return 0


def _cmd_costs(args: argparse.Namespace) -> int:
    """查询成本聚合。"""
    cfg = _load_config(args)
    store = Store(cfg.server.database_url, schema=cfg.server.db_schema)
    store.verify_schema()
    filters: dict[str, Any] = {
        "key_id": args.key_id,
        "tenant": args.tenant,
        "model": args.model,
        "backend": args.backend,
        "since": args.since,
        "until": args.until,
    }
    rows = store.aggregate_usage(group_by=args.group_by, **filters)
    summary = store.usage_summary(**filters)
    payload = {
        "group_by": args.group_by,
        "total_cost_usd": summary["cost_usd"],
        "rows": rows,
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    store.close()
    return 0


def _cmd_backends(args: argparse.Namespace) -> int:
    """列出后端或用 JSON 文件替换后端列表。"""
    from gateway.store.postgres import BackendRecord

    cfg = _load_config(args)
    store = Store(cfg.server.database_url, schema=cfg.server.db_schema)
    store.verify_schema()
    if args.backends_cmd == "list":
        payload = {"backends": [b.public_dict() for b in store.list_backends()]}
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        store.close()
        return 0
    if args.backends_cmd == "set":
        try:
            raw = json.load(open(args.file, encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            print(f"读取后端 JSON 失败: {exc}", file=sys.stderr)
            store.close()
            return 1
        if isinstance(raw, dict) and "backends" in raw:
            raw = raw["backends"]
        if not isinstance(raw, list):
            print("后端 JSON 必须是数组（或 {\"backends\": [...]}）", file=sys.stderr)
            store.close()
            return 1
        records = []
        for item in raw:
            records.append(
                BackendRecord(
                    name=str(item.get("name", "")),
                    type=str(item.get("type", "openai")),
                    base_url=str(item.get("base_url", "")),
                    api_key=str(item.get("api_key", "")),
                    api_key_env=str(item.get("api_key_env", "")),
                    models=[str(m) for m in (item.get("models") or [])],
                    model_map={str(k): str(v) for k, v in (item.get("model_map") or {}).items()},
                    priority=int(item.get("priority", 100)),
                    timeout_s=float(item.get("timeout_s", 60.0)),
                    price_input_per_1m_usd=float(item.get("price_input_per_1m_usd", 0.0)),
                    price_output_per_1m_usd=float(item.get("price_output_per_1m_usd", 0.0)),
                    enabled=bool(item.get("enabled", True)),
                    weight=int(item.get("weight", 1)),
                    context_window=int(item.get("context_window", 0)),
                    max_output_tokens=int(item.get("max_output_tokens", 0)),
                    model_types={
                        str(k): str(v) for k, v in (item.get("model_types") or {}).items()
                    },
                )
            )
        # 复用配置校验：重名/非法字段直接拒绝，不写入 DB
        from gateway.config import validate_backend

        names = [r.name for r in records]
        if len(set(names)) != len(names):
            print(f"后端名称重复: {names}", file=sys.stderr)
            store.close()
            return 1
        for r in records:
            validate_backend(r.to_config())
        store.replace_backends(records)
        payload = {"backends": [b.public_dict() for b in store.list_backends()]}
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        store.close()
        return 0
    store.close()
    return 2


def build_parser() -> argparse.ArgumentParser:
    """构建 CLI 参数解析器。"""
    parser = argparse.ArgumentParser(prog="python -m gateway", description="L1 模型网关 CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    def add_config(p: argparse.ArgumentParser) -> None:
        p.add_argument("--config", default=None, help="TOML 配置文件路径（默认 AICODING_GATEWAY_CONFIG 或 ./gateway.toml）")

    # check
    p_check = sub.add_parser("check", help="校验配置、初始化数据库并 seed 后端")
    add_config(p_check)
    p_check.set_defaults(func=_cmd_check)

    # serve
    p_serve = sub.add_parser("serve", help="启动网关 HTTP 服务")
    add_config(p_serve)
    p_serve.add_argument("--host", default=None)
    p_serve.add_argument("--port", type=int, default=None)
    p_serve.set_defaults(func=_cmd_serve)

    # keys
    p_keys = sub.add_parser("keys", help="管理 API Key")
    keys_sub = p_keys.add_subparsers(dest="keys_cmd", required=True)
    k_create = keys_sub.add_parser("create", help="签发 Key（明文只输出一次）")
    add_config(k_create)
    k_create.add_argument("--tenant", required=True)
    k_create.add_argument("--name", default="")
    k_create.add_argument("--rpm", type=int, default=60)
    k_create.add_argument("--daily-quota", type=int, default=1_000_000)
    k_list = keys_sub.add_parser("list", help="列出 Key")
    add_config(k_list)
    k_list.add_argument("--tenant", default=None)
    k_revoke = keys_sub.add_parser("revoke", help="吊销 Key")
    add_config(k_revoke)
    k_revoke.add_argument("key_id")
    p_keys.set_defaults(func=_cmd_keys)

    # usage
    p_usage = sub.add_parser("usage", help="查询用量")
    add_config(p_usage)
    for name in ("--key-id", "--tenant", "--model", "--backend", "--since", "--until"):
        p_usage.add_argument(name, default=None)
    p_usage.add_argument("--group-by", default=None, choices=["key", "tenant", "model", "backend", "day"])
    p_usage.add_argument("--limit", type=int, default=100)
    p_usage.add_argument("--offset", type=int, default=0)
    p_usage.set_defaults(func=_cmd_usage)

    # costs
    p_costs = sub.add_parser("costs", help="查询成本")
    add_config(p_costs)
    for name in ("--key-id", "--tenant", "--model", "--backend", "--since", "--until"):
        p_costs.add_argument(name, default=None)
    p_costs.add_argument("--group-by", default="day", choices=["key", "tenant", "model", "backend", "day"])
    p_costs.set_defaults(func=_cmd_costs)

    # backends
    p_backends = sub.add_parser("backends", help="查看/替换后端配置")
    backends_sub = p_backends.add_subparsers(dest="backends_cmd", required=True)
    b_list = backends_sub.add_parser("list", help="列出后端")
    add_config(b_list)
    b_set = backends_sub.add_parser("set", help="用 JSON 数组原子替换后端列表")
    add_config(b_set)
    b_set.add_argument("file")
    p_backends.set_defaults(func=_cmd_backends)

    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI 主入口，返回进程退出码。"""
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except (ConfigError, ValueError) as exc:
        print(f"错误: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
