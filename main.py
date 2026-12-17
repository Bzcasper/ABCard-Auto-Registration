"""
自动化绑卡支付 - 主入口
用法:
  1. 全流程（注册 + 支付）:
     python main.py --config config.json

  2. 仅支付（已有凭证）:
     python main.py --config config.json --skip-register

  3. 交互式输入卡信息:
     python main.py --config config.json --interactive
"""
import argparse
import json
import logging
import os
import sys
import time
import copy
from datetime import datetime

from config import Config, CardInfo
from mail_provider import MailProvider
from auth_flow import AuthFlow, AuthResult
from payment_flow import PaymentFlow
from proxy_pool import ProxyPool
from logger import setup_logging, ResultStore

logger = logging.getLogger("main")


def interactive_card_input() -> CardInfo:
    """交互式输入卡信息"""
    print("\n=== 请输入信用卡信息 ===")
    card = CardInfo()
    card.number = input("卡号: ").strip().replace(" ", "")
    card.exp_month = input("到期月份 (MM): ").strip()
    card.exp_year = input("到期年份 (YY or YYYY): ").strip()
    card.cvc = input("CVC: ").strip()
    return card


def save_result(result: dict, prefix: str = "result"):
    """保存结果到文件（兼容直接调用）"""
    os.makedirs("outputs", exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    path = f"outputs/{prefix}_{ts}.json"
    with open(path, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    logger.info(f"结果已保存: {path}")
    return path


def run_full_flow(config: Config, skip_register: bool = False):
    """执行完整流程"""

    store = ResultStore()

    final_result = {
        "timestamp": datetime.now().isoformat(),
        "auth": {},
        "payment": {},
    }

    # ── 阶段 1: 注册/登录 ──
    auth_flow = AuthFlow(config)

    if skip_register:
        if not (config.session_token and config.access_token):
            logger.error("跳过注册模式需要提供 session_token 和 access_token")
            sys.exit(1)
        auth_result = auth_flow.from_existing_credentials(
            session_token=config.session_token,
            access_token=config.access_token,
            device_id=config.device_id or "",
        )
        logger.info("使用已有凭证，跳过注册")
    else:
        mail = MailProvider(
            worker_domain=config.mail.worker_domain,
            admin_token=config.mail.admin_token,
            email_domain=config.mail.email_domain,
        )
        auth_result = auth_flow.run_register(mail)
        logger.info(f"注册成功: {auth_result.email}")
        # 保存凭证到 JSON 和 CSV
        cred_path = store.save_credentials(auth_result.to_dict())
        csv_path = store.append_credentials_csv(auth_result.to_dict())
        master_path = store.upsert_master_credentials(auth_result.to_dict())
        logger.info(f"凭证已保存: {cred_path}")
        logger.info(f"凭证已追加到: {csv_path}")
        logger.info(f"主账号文件已更新: {master_path}")

    final_result["auth"] = auth_result.to_dict()

    # ── 阶段 2: 支付 ──
    if not config.card.number:
        logger.error("未配置信用卡信息，无法执行支付")
        path = store.save_result(final_result, "register_only")
        store.append_history(
            email=auth_result.email,
            status="register_only",
            detail_file=path,
        )
        return final_result

    # 如果 billing email 为空，使用注册邮箱
    if not config.billing.email:
        config.billing.email = auth_result.email

    payment_flow = PaymentFlow(config, auth_result)
    payment_result = payment_flow.run_payment()
    final_result["payment"] = payment_result.to_dict()

    # 付款后权益校验：确认订阅/优惠真的在账号上生效（三态 verified/not_active/unknown）
    subscription = {}
    if payment_result.success or payment_result.pi_status in ("succeeded", "processing"):
        subscription = payment_flow.verify_subscription()
        final_result["subscription"] = subscription
    subscription_state = subscription.get("state", "") if subscription else ""
    if subscription_state:
        # 把订阅/套餐写回主账号文件，导出 Sub2API 时可直接带上 plan
        store.upsert_master_credentials({
            **auth_result.to_dict(),
            "subscription": subscription,
            "subscription_state": subscription_state,
            "plan": subscription.get("plan", "") or "",
        })

    # ── 保存结果 ──
    prefix = "success" if payment_result.success else "failed"
    path = store.save_result(final_result, prefix)

    # ── 追加历史 ──
    store.append_history(
        email=auth_result.email,
        status=prefix,
        checkout_session_id=payment_result.checkout_session_id or "",
        payment_status=payment_result.confirm_status,
        subscription_state=subscription_state,
        error=payment_result.error,
        detail_file=path,
    )

    # ── 输出摘要 ──
    print("\n" + "=" * 60)
    if payment_result.success:
        print("✅ 绑卡支付成功!")
    elif payment_result.error in ("requires_3ds_verification", "requires_3ds_redirect"):
        print("⚠️  支付需要 3DS 验证，请手动完成")
    else:
        print(f"❌ 支付失败: {payment_result.error}")
    print(f"   邮箱: {auth_result.email}")
    cs_id = payment_result.checkout_session_id or ""
    print(f"   Checkout Session: {cs_id[:30]}..." if cs_id else "   Checkout Session: (无)")
    if subscription_state:
        print(f"   订阅校验: {subscription_state} (plan={subscription.get('plan', '') or 'n/a'})")
    print("=" * 60)

    return final_result


def run_batch(config: Config, count: int = 1, skip_register: bool = False, delay: float = 20.0):
    """
    批量注册多个账号。启用了住宅 IP 池时：
    - 每个账号的整条流程（注册 → 结账 → 支付）固定使用同一个住宅 IP（sticky）；
    - 单个 IP 用满 max_accounts_per_ip 个账号后，自动换下一个住宅 IP；
    - 池子用满且未开启 reset_on_exhausted 时停止，不会在同一个 IP 上超量注册。
    """
    pool = ProxyPool.from_config(config)
    if pool is not None:
        logger.info(pool.summary())
    elif config.proxy_pool.enabled:
        logger.warning("住宅 IP 池已启用但未加载到可用代理，退回使用 config.proxy")

    results = []
    for i in range(max(1, int(count))):
        cfg = copy.deepcopy(config)
        lease = None
        if pool is not None:
            lease = pool.acquire()
            if lease is None:
                logger.error(f"住宅 IP 池已用满，停止批量注册（已完成 {i} 个账号）")
                break
            cfg.proxy = lease.url
            logger.info(
                f"[{i + 1}/{count}] 住宅 IP: {lease.label} | 该 IP 第 {lease.ordinal}/{lease.max_accounts} 个账号"
                + (f" | session={lease.session}" if lease.session else "")
            )

        account_created = False
        account_email = ""
        try:
            result = run_full_flow(cfg, skip_register=skip_register)
            account_email = (result.get("auth") or {}).get("email") or ""
            account_created = bool(account_email)
            results.append(result)
        except Exception as e:
            logger.exception(f"[{i + 1}/{count}] 账号流程异常: {e}")
        finally:
            if lease is not None:
                # 该 IP 上确实建出了账号 → 占用名额；否则统计失败并把名额退回
                pool.report(lease, success=account_created)
                if account_created:
                    # 账号 ↔ 住宅 IP 固定绑定：以后这个账号永远走同一个出口 IP
                    pool.bind(account_email, lease)
                else:
                    pool.refund(lease)

        if i + 1 < max(1, int(count)) and delay > 0:
            logger.info(f"等待 {delay:.0f}s 后继续下一个账号...")
            time.sleep(delay)

    if pool is not None:
        try:
            from review import enqueue_accounts, load_queue, save_queue, summary as review_summary
            from sub2api_export import export_sub2api
            _out_dir = os.path.dirname(pool.binding_file) or "outputs"
            accounts_file = os.path.join(_out_dir, "all_accounts.json")
            queue_file = os.path.join(_out_dir, "review_queue.json")
            # 新产出的账号先进入「待人工核对」队列；只有人工 approve 的账号才会被导出
            try:
                with open(accounts_file, "r", encoding="utf-8") as f:
                    _raw = json.load(f)
                _acc_list = _raw.get("accounts", []) if isinstance(_raw, dict) else _raw
                save_queue(enqueue_accounts(_acc_list or [], load_queue(queue_file)), queue_file)
            except Exception as e:
                logger.warning(f"同步审核队列失败: {e}")
            export_sub2api(
                accounts_file=accounts_file,
                binding_file=pool.binding_file,
                out_file=os.path.join(_out_dir, "sub2api_import.json"),
                review_file=queue_file,
                only_approved=True,
            )
            _s = review_summary(load_queue(queue_file))
            logger.info(
                f"人工核对队列: 待核对 {_s['pending']}，已通过 {_s['approved']}，"
                f"已拒绝 {_s['rejected']}；核对命令: "
                f"python review.py approve <email> --reviewer <核对人>"
            )
        except Exception as e:
            logger.warning(f"导出 Sub2API 导入文件失败: {e}")
        logger.info(pool.summary())
    return results


def main():
    parser = argparse.ArgumentParser(description="自动化绑卡支付")
    parser.add_argument("--config", "-c", default="config.json", help="配置文件路径")
    parser.add_argument("--skip-register", action="store_true", help="跳过注册，使用已有凭证")
    parser.add_argument("--interactive", "-i", action="store_true", help="交互式输入卡信息")
    parser.add_argument("--debug", action="store_true", help="启用调试日志")
    parser.add_argument("--count", "-n", type=int, default=1,
                        help="批量注册账号数（启用住宅 IP 池时每个 IP 用满 max_accounts_per_ip 个自动换 IP）")
    parser.add_argument("--delay", type=float, default=20.0, help="批量时账号之间的间隔秒数")
    args = parser.parse_args()

    if args.debug:
        log_file = setup_logging(debug=True)
    else:
        log_file = setup_logging(debug=False)
    logger.info(f"日志文件: {log_file}")

    # 加载配置
    if os.path.exists(args.config):
        config = Config.from_file(args.config)
        logger.info(f"配置已加载: {args.config}")
    else:
        config = Config()
        logger.warning(f"配置文件 {args.config} 不存在，使用默认配置")

    # 交互式卡信息
    if args.interactive:
        config.card = interactive_card_input()

    if args.count and args.count > 1:
        run_batch(config, count=args.count, skip_register=args.skip_register, delay=args.delay)
    else:
        run_full_flow(config, skip_register=args.skip_register)


if __name__ == "__main__":
    main()
