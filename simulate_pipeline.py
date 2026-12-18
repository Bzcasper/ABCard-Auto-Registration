"""
全链条模拟验证：注册(mock) → 产出凭证与 IP 绑定 → 真人核对 → 导出 → Sub2API 校验 → 报告
=====================================================================================

一条命令跑完整个链路，任何一步不符合预期就以非 0 退出码结束::

    py -3 simulate_pipeline.py
    py -3 simulate_pipeline.py --sub2api-repo D:\\pi\\test\\sub2api
    py -3 simulate_pipeline.py --skip-go          # 没有 Go 环境时只跑 Python 侧

步骤（每步都有断言，结果写进报告）：

1. **注册(mock)**：用真实 `ProxyPool` 分配住宅 IP（每 IP 上限 2 个账号，3 个 IP 共 6 个名额），
   为 5 个账号各自生成 access_token(JWT) / session_token / device_id，写进
   `all_accounts.json`（走 `ResultStore.upsert_master_credentials`），并把账号 ↔ IP 固定绑定
   写入 `account_ip_map.json`。
2. **真人核对**：`review.sync_from_accounts()` 把 5 个账号放进待核对队列；模拟人工
   approve 3 个、reject 1 个、留 1 个 pending。
3. **导出**：`export_sub2api(only_approved=True)` → `sub2api_import.json`，
   断言只有 3 个 approved 账号、每个账号都有 proxy_key 与 abc_reviewed_by。
4. **Sub2API 校验**：调用 Sub2API 仓库里的 Go 测试：
   - `TestABCardImportPayloadCompatible`：用 `validateDataHeader` / `validateDataProxy` /
     `validateDataAccount` / `buildProxyKey` 逐条校验同一份 JSON；
   - `TestABCardImportRejectsBrokenPayload`：反向用例，证明校验确实生效；
   - `TestABCardImportDataThroughHandler`：直接调 Sub2API 真实的 `importData`（DB 层用
     `stubAdminService` 顶替），确认代理与账号都能建出来且 `proxy_key` 解析到 `ProxyID`。
5. **报告**：`<out-dir>/pipeline_report.json` + `pipeline_report.md`。
"""
import argparse
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from typing import Dict, List, Optional

logger = logging.getLogger("simulate_pipeline")

DEFAULT_OUT_DIR = os.path.join("outputs", "simulation")
DEFAULT_SUB2API_REPO = os.path.join("..", "sub2api")

MOCK_PROXIES = [
    "http://res-user-s1:pass1@gw1.residential.example.com:8000",
    "http://res-user-s1:pass1@gw2.residential.example.com:8000",
    "http://res-user-s1:pass1@gw3.residential.example.com:8000",
]
MOCK_ACCOUNT_COUNT = 5
MAX_ACCOUNTS_PER_IP = 2
REVIEWER = "sim-张三"


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _make_access_token(email: str, plan: str, account_id: str, exp: int = 4102444800) -> str:
    """生成结构同 OpenAI access_token 的 JWT（plan / account_id / exp 可被导出逻辑解析）。"""
    import jwt
    return jwt.encode(
        {
            "sub": f"auth0|{account_id}",
            "email": email,
            "exp": exp,
            "https://api.openai.com/auth": {
                "chatgpt_plan_type": plan,
                "chatgpt_account_id": account_id,
            },
        },
        "simulation-secret-key-at-least-32-bytes-long",
        algorithm="HS256",
    )


class Steps:
    """记录每一步的结果，最后汇总成报告。"""

    def __init__(self):
        self.items: List[Dict[str, object]] = []

    def run(self, name: str, fn) -> bool:
        started = _now()
        try:
            detail = fn() or {}
            ok = bool(detail.get("ok", True))
            self.items.append({
                "step": name, "ok": ok, "started_at": started, "detail": detail,
            })
            logger.info(f"[{'PASS' if ok else 'FAIL'}] {name}")
            return ok
        except Exception as e:  # noqa: BLE001 - 模拟脚本要把任何异常都记进报告
            self.items.append({
                "step": name, "ok": False, "started_at": started,
                "detail": {"error": f"{type(e).__name__}: {e}"},
            })
            logger.exception(f"[FAIL] {name}: {e}")
            return False

    @property
    def all_ok(self) -> bool:
        return all(bool(i["ok"]) for i in self.items)


def step_register_mock(out_dir: str, state: Dict[str, object]) -> dict:
    """步骤 1：mock 注册 + 产出凭证 + 住宅 IP 绑定（走真实的 ProxyPool / ResultStore）。"""
    from config import ProxyPoolConfig
    from logger import ResultStore
    from proxy_pool import ProxyPool

    accounts_file = os.path.join(out_dir, "all_accounts.json")
    binding_file = os.path.join(out_dir, "account_ip_map.json")
    state_file = os.path.join(out_dir, "proxy_usage.json")
    queue_file = os.path.join(out_dir, "review_queue.json")
    # 每次模拟从干净状态开始，避免上一轮的人工核对结论影响本轮断言
    for p in (accounts_file, binding_file, state_file, queue_file):
        if os.path.exists(p):
            os.remove(p)

    cfg = ProxyPoolConfig(
        enabled=True,
        proxies=list(MOCK_PROXIES),
        file="",
        max_accounts_per_ip=MAX_ACCOUNTS_PER_IP,
        session_username_template="{username}-session-{session}",
        sticky_session=True,
        state_file=state_file,
        binding_file=binding_file,
    )
    pool = ProxyPool(cfg)
    if pool is None:
        return {"ok": False, "error": "ProxyPool 初始化失败"}

    store = ResultStore(out_dir)
    created: List[dict] = []
    for i in range(MOCK_ACCOUNT_COUNT):
        lease = pool.acquire()
        if lease is None:
            return {"ok": False, "error": f"IP 池名额不足，只创建了 {i} 个账号"}
        email = f"sim{i + 1}@sim.example.com"
        plan = "plus" if i % 2 == 0 else "team"
        access_token = _make_access_token(email, plan, f"acc_sim_{i + 1}")
        auth = {
            "email": email,
            "session_token": f"st_sim_{i + 1}",
            "access_token": access_token,
            "device_id": f"dev_sim_{i + 1}",
            "subscription": {"state": "verified", "plan": plan},
            "subscription_state": "verified",
            "plan": plan,
            "proxy_label": lease.label,
        }
        store.upsert_master_credentials(auth)
        pool.report(lease, success=True)
        pool.bind(email, lease)
        created.append({"email": email, "plan": plan, "proxy_label": lease.label,
                        "session": lease.session, "ip_ordinal": lease.ordinal})

    stats = pool.stats()
    with open(accounts_file, "r", encoding="utf-8") as f:
        saved = json.load(f)
    ok = (
        len(created) == MOCK_ACCOUNT_COUNT
        and len(saved.get("accounts", [])) == MOCK_ACCOUNT_COUNT
        and stats.total_used == MOCK_ACCOUNT_COUNT
        and stats.total_ips == len(MOCK_PROXIES)
    )
    state["accounts_file"] = accounts_file
    state["binding_file"] = binding_file
    state["queue_file"] = os.path.join(out_dir, "review_queue.json")
    state["created"] = created
    return {
        "ok": ok,
        "accounts": len(created),
        "proxies_used": len({c["proxy_label"] for c in created}),
        "per_ip_cap": MAX_ACCOUNTS_PER_IP,
        "pool_stats": {
            "total_ips": stats.total_ips,
            "total_used": stats.total_used,
            "total_capacity": stats.total_capacity,
            "available_ips": stats.available_ips,
            "detail": stats.detail,
        },
        "samples": created,
    }


def step_human_review(state: Dict[str, object]) -> dict:
    """步骤 2：入队 + 模拟人工核对（approve 3 / reject 1 / 留 1 pending）。"""
    from review import (STATUS_APPROVED, STATUS_PENDING, STATUS_REJECTED, approve, load_queue,
                        reject, save_queue, summary, sync_from_accounts)

    queue_file = str(state["queue_file"])
    sync_from_accounts(str(state["accounts_file"]), queue_file)
    queue = load_queue(queue_file)
    before = summary(queue)

    emails = [c["email"] for c in state["created"]]  # type: ignore[index]
    approved = emails[:3]
    rejected = [emails[3]]
    for e in approved:
        approve(queue, e, REVIEWER, "模拟人工核对：邮箱/套餐/出口 IP 正常")
    for e in rejected:
        reject(queue, e, REVIEWER, "模拟人工核对：订阅状态存疑")
    save_queue(queue, queue_file)

    after = summary(load_queue(queue_file))
    ok = (
        before["pending"] == MOCK_ACCOUNT_COUNT
        and after["approved"] == len(approved)
        and after["rejected"] == len(rejected)
        and after["pending"] == MOCK_ACCOUNT_COUNT - len(approved) - len(rejected)
        and after[STATUS_PENDING] == 1
        and after[STATUS_APPROVED] == 3
        and after[STATUS_REJECTED] == 1
    )
    state["approved_emails"] = approved
    state["rejected_emails"] = rejected
    return {
        "ok": ok,
        "queue_before": before,
        "queue_after": after,
        "approved": approved,
        "rejected": rejected,
        "reviewer": REVIEWER,
        "pending_left": [e for e in emails if e not in approved and e not in rejected],
    }


def step_export(state: Dict[str, object]) -> dict:
    """步骤 3：导出 Sub2API 导入文件（默认只导出 approved）。"""
    from sub2api_export import export_sub2api

    out_file = os.path.join(os.path.dirname(str(state["accounts_file"])), "sub2api_import.json")
    path = export_sub2api(
        accounts_file=str(state["accounts_file"]),
        binding_file=str(state["binding_file"]),
        out_file=out_file,
        review_file=str(state["queue_file"]),
        only_approved=True,
    )
    with open(path, "r", encoding="utf-8") as f:
        payload = json.load(f)
    data = payload["data"]
    names = [a["name"] for a in data["accounts"]]
    proxy_keys = {p["proxy_key"] for p in data["proxies"]}
    checks = {
        "type_is_sub2api_data": data.get("type") == "sub2api-data",
        "version_is_1": data.get("version") == 1,
        "only_approved_exported": sorted(names) == sorted(state["approved_emails"]),  # type: ignore[arg-type]
        "no_rejected_or_pending": not (set(names) & set(state["rejected_emails"])),  # type: ignore[arg-type]
        "every_account_has_proxy_key": all(a.get("proxy_key") for a in data["accounts"]),
        "proxy_keys_resolve": all(a.get("proxy_key") in proxy_keys for a in data["accounts"]),
        "every_account_has_reviewer": all(
            a.get("extra", {}).get("abc_reviewed_by") == REVIEWER for a in data["accounts"]
        ),
        "platform_openai": all(a.get("platform") == "openai" for a in data["accounts"]),
        "type_oauth": all(a.get("type") == "oauth" for a in data["accounts"]),
    }
    state["import_file"] = path
    return {
        "ok": all(checks.values()),
        "checks": checks,
        "import_file": path,
        "accounts_exported": len(data["accounts"]),
        "proxies_exported": len(data["proxies"]),
        "exported_names": names,
    }



def _find_go() -> Optional[str]:
    for cand in (shutil.which("go"), r"C:\Program Files\Go\bin\go.exe"):
        if cand and os.path.exists(cand):
            return cand
    return None


def step_sub2api_go_validate(state: Dict[str, object], sub2api_repo: str) -> dict:
    """步骤 4：用 Sub2API 自身的 Go 校验函数检查导出的导入文件。"""
    repo = os.path.abspath(sub2api_repo)
    backend = os.path.join(repo, "backend")
    test_file = os.path.join(backend, "internal", "handler", "admin", "abcard_import_compat_test.go")
    if not os.path.exists(test_file):
        return {"ok": False, "error": f"找不到 Sub2API 校验测试: {test_file}"}
    go = _find_go()
    if not go:
        return {"ok": False, "error": "未找到 go 可执行文件"}

    env = dict(os.environ)
    env["ABCARD_SUB2API_IMPORT"] = os.path.abspath(str(state["import_file"]))
    cmd = [go, "test", "./internal/handler/admin", "-run", "TestABCardImport",
           "-count=1", "-v"]
    proc = subprocess.run(cmd, cwd=backend, env=env, capture_output=True, text=True,
                          encoding="utf-8", errors="replace")
    tail = "\n".join((proc.stdout or "").splitlines()[-25:])
    err_tail = "\n".join((proc.stderr or "").splitlines()[-15:])
    return {
        "ok": proc.returncode == 0 and all(
            name in (proc.stdout or "")
            for name in ("TestABCardImportPayloadCompatible",
                         "TestABCardImportRejectsBrokenPayload",
                         "TestABCardImportDataThroughHandler")
        ),
        "command": " ".join(cmd),
        "cwd": backend,
        "returncode": proc.returncode,
        "stdout_tail": tail,
        "stderr_tail": err_tail,
    }


def write_report(out_dir: str, steps: Steps, state: Dict[str, object]) -> Dict[str, str]:
    os.makedirs(out_dir, exist_ok=True)
    report = {
        "generated_at": _now(),
        "ok": steps.all_ok,
        "steps": steps.items,
        "artifacts": {
            "accounts_file": state.get("accounts_file"),
            "binding_file": state.get("binding_file"),
            "queue_file": state.get("queue_file"),
            "import_file": state.get("import_file"),
        },
    }
    json_path = os.path.join(out_dir, "pipeline_report.json")
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)

    lines = [
        "# 全链条模拟验证报告",
        "",
        f"- 生成时间: {report['generated_at']}",
        f"- 总体结果: {'✅ 全部通过' if report['ok'] else '❌ 存在失败步骤'}",
        "",
        "| 步骤 | 结果 | 关键信息 |",
        "| --- | --- | --- |",
    ]
    for item in steps.items:
        d = item["detail"]
        if item["ok"]:
            if item["step"].startswith("1"):
                info = f"账号 {d.get('accounts')} 个 / 住宅 IP {d.get('proxies_used')} 个 / 每 IP 上限 {d.get('per_ip_cap')}"
            elif item["step"].startswith("2"):
                info = f"待核对 {d['queue_before']['pending']} → 通过 {d['queue_after']['approved']}，拒绝 {d['queue_after']['rejected']}，剩余 {d['queue_after']['pending']}"
            elif item["step"].startswith("3"):
                info = f"导出账号 {d.get('accounts_exported')} 个 / 代理 {d.get('proxies_exported')} 条"
            else:
                info = f"go test 返回码 {d.get('returncode')}"
        else:
            info = str(d.get("error") or d.get("checks") or d)
        lines.append(f"| {item['step']} | {'PASS' if item['ok'] else 'FAIL'} | {info} |")
    lines += [
        "",
        "## 产物",
        "",
        f"- 账号文件: `{report['artifacts']['accounts_file']}`",
        f"- IP 绑定表: `{report['artifacts']['binding_file']}`",
        f"- 审核队列: `{report['artifacts']['queue_file']}`",
        f"- Sub2API 导入文件: `{report['artifacts']['import_file']}`",
        "",
        "## 复核命令",
        "",
        "```bash",
        "py -3 review.py --queue outputs/simulation/review_queue.json list --status all",
        "py -3 sub2api_export.py --accounts outputs/simulation/all_accounts.json \\",
        "    --bindings outputs/simulation/account_ip_map.json \\",
        "    --review outputs/simulation/review_queue.json \\",
        "    --out outputs/simulation/sub2api_import.json",
        "```",
        "",
    ]
    md_path = os.path.join(out_dir, "pipeline_report.md")
    with open(md_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    return {"json": json_path, "md": md_path}


def main():
    parser = argparse.ArgumentParser(description="ABCard → Sub2API 全链条模拟验证")
    parser.add_argument("--out-dir", default=DEFAULT_OUT_DIR)
    parser.add_argument("--sub2api-repo", default=DEFAULT_SUB2API_REPO)
    parser.add_argument("--skip-go", action="store_true", help="跳过 Sub2API Go 校验")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    out_dir = os.path.abspath(args.out_dir)
    os.makedirs(out_dir, exist_ok=True)

    steps = Steps()
    state: Dict[str, object] = {}

    if not steps.run("1. 注册(mock) + 凭证产出 + 住宅 IP 绑定", lambda: step_register_mock(out_dir, state)):
        steps.run("2. 人工核对（入队/approve/reject）", lambda: {"ok": False, "error": "前置步骤失败"})
        steps.run("3. 导出 Sub2API 导入文件", lambda: {"ok": False, "error": "前置步骤失败"})
        steps.run("4. Sub2API Go 校验", lambda: {"ok": False, "error": "前置步骤失败"})
    else:
        if steps.run("2. 人工核对（入队/approve/reject）", lambda: step_human_review(state)):
            if steps.run("3. 导出 Sub2API 导入文件", lambda: step_export(state)):
                if args.skip_go:
                    steps.items.append({
                        "step": "4. Sub2API Go 校验", "ok": True, "started_at": _now(),
                        "detail": {"skipped": True},
                    })
                else:
                    steps.run("4. Sub2API Go 校验",
                              lambda: step_sub2api_go_validate(state, args.sub2api_repo))
            else:
                steps.run("4. Sub2API Go 校验", lambda: {"ok": False, "error": "前置步骤失败"})
        else:
            steps.run("3. 导出 Sub2API 导入文件", lambda: {"ok": False, "error": "前置步骤失败"})
            steps.run("4. Sub2API Go 校验", lambda: {"ok": False, "error": "前置步骤失败"})

    paths = write_report(out_dir, steps, state)
    print("=" * 64)
    for item in steps.items:
        print(f"  [{'PASS' if item['ok'] else 'FAIL'}] {item['step']}")
    print(f"报告: {paths['md']}")
    print(f"      {paths['json']}")
    print(f"导入文件: {state.get('import_file')}")
    print("=" * 64)
    return 0 if steps.all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
