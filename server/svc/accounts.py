# -*- coding: utf-8 -*-
"""账号管理服务（对应桌面版 app.py 的 AccountsPage + App 数据层）。"""
import threading
import time
import traceback
from datetime import datetime
from pathlib import Path

from core import chrome, config
from server import runner
from server.logs import HUB

CH = "accounts"
REFRESH_TICK = 20            # 定时刷新调度线程多久看一次（秒）
REFRESH_LEASE = "账号数据刷新"  # 定时刷新占用浏览器时的租约名
REFRESH_WAIT_MAX = 600       # 脚本在跑时最多等多久（秒），超时就跳过本轮


class AccountsService:
    def __init__(self):
        self.data = config.load()
        self.login_state = {}            # account id -> (state, nickname)
        self._status_cache = {}          # id -> bool
        self._lock = threading.Lock()
        self.refreshing = False          # 定时刷新是否正在进行
        self._sched_started = False
        self._refresh_busy_log = 0.0

    # ---------------------------------------------------------------- 基础
    def reload(self):
        self.data = config.load()

    def chrome_found(self):
        exe = chrome.find_chrome(self.data.get("settings", {}).get("chrome_path", ""))
        return bool(exe), (Path(exe).name if exe else "")

    def refresh_status(self):
        """并行轮询各账号浏览器运行状态（前端定时调 /api/state 触发）"""
        results = {}
        threads = []
        for a in self.data.get("accounts", []):
            def probe(acc=a):
                try:
                    results[acc["id"]] = chrome.is_running(int(acc.get("port") or 0))
                except Exception:
                    pass
            t = threading.Thread(target=probe, daemon=True)
            t.start()
            threads.append(t)
        for t in threads:
            t.join(2.0)
        self._status_cache.update(results)

    def snapshot(self):
        out = []
        for a in self.data.get("accounts", []):
            state, nick = self.login_state.get(a["id"], ("", ""))
            if not state:
                state, nick = a.get("login_state", ""), a.get("nickname", "")
            try:
                prof = str(config.profile_path(a))
            except Exception:
                prof = a.get("profile", "")
            out.append({
                "id": a["id"], "name": a.get("name", ""), "note": a.get("note", ""),
                "port": a.get("port", 0), "profile": prof,
                "running": bool(self._status_cache.get(a["id"])),
                "login_state": state, "nickname": nick,
                "buyin_state": a.get("buyin_state", ""),
                "buyin_at": a.get("buyin_at", ""),
                "fans_text": a.get("fans_text") or (
                    f"{a['fans']:,}" if a.get("fans") else ""),
                "fans": a.get("fans", 0), "fans_at": a.get("fans_at", ""),
                "commission_text": a.get("commission_text", ""),
                "commission_at": a.get("commission_at", ""),
                "need_cover": bool(a.get("need_cover")),
                "daily_limit": a.get("daily_limit", 0),
            })
        return out

    # ---------------------------------------------------------------- 增删改
    def add(self, payload):
        name = (payload.get("name") or "").strip()
        if not name:
            raise ValueError("账号名称不能为空")
        if any(a.get("name") == name for a in self.data.get("accounts", [])):
            raise ValueError("已有同名账号")
        acc = config.new_account(name, payload.get("note", ""),
                                 payload.get("profile", ""), payload.get("port", 0) or 0)
        if not acc["port"]:
            acc["port"] = config.pick_port(self.data)
        try:
            config.profile_path(acc).mkdir(parents=True, exist_ok=True)
        except Exception:
            pass
        self.data.setdefault("accounts", []).append(acc)
        config.save(self.data)
        HUB.log(CH, f"已新增账号：{acc['name']}（profile: {acc['profile']}，端口 {acc['port']}）")
        return acc

    def edit(self, acc_id, payload):
        acc = self._get(acc_id)
        if not acc:
            raise ValueError("账号不存在")
        name = (payload.get("name") or "").strip()
        if not name:
            raise ValueError("账号名称不能为空")
        others = [a for a in self.data.get("accounts", []) if a["id"] != acc_id]
        if any(a.get("name") == name for a in others):
            raise ValueError("已有同名账号")
        acc["name"] = name
        acc["note"] = payload.get("note", "")
        acc["profile"] = payload.get("profile") or acc.get("profile")
        if payload.get("port"):
            acc["port"] = int(payload["port"])
        config.save(self.data)
        HUB.log(CH, f"已保存账号：{acc['name']}")

    def delete(self, ids):
        ids = set(ids)
        n = len(ids)
        self.data["accounts"] = [a for a in self.data.get("accounts", [])
                                 if a["id"] not in ids]
        config.save(self.data)
        HUB.log(CH, f"已移除 {n} 个账号（只从列表移除，不删磁盘登录数据）")

    def scan_profiles(self):
        """找 profiles/ 下还没加入列表的 Chrome profile 目录（网页版「导入已有账号」）"""
        root = config.PROFILES_DIR
        found = []
        if root.is_dir():
            for d in sorted(root.iterdir()):
                if not d.is_dir() or d.name.startswith("."):
                    continue
                if (d / "Local State").exists() or (d / "Default").is_dir():
                    found.append(str(d))
        exist = {str(config.profile_path(a)).lower() for a in self.data.get("accounts", [])}
        return [f for f in found if f.lower() not in exist]

    def import_profiles(self, dirs):
        added = 0
        for d in dirs:
            p = Path(d)
            if not p.is_dir():
                continue
            acc = config.new_account(p.name, "导入", str(p), config.pick_port(self.data))
            self.data.setdefault("accounts", []).append(acc)
            added += 1
        config.save(self.data)
        HUB.log(CH, f"导入 {added} 个已有账号（登录态保留）")
        return added

    # ---------------------------------------------------------------- 浏览器
    def open_browser(self, account):
        port = int(account.get("port") or 0) or chrome.pick_running_port()
        if not account.get("port"):
            account["port"] = port
            config.save(self.data)
        prof = config.profile_path(account)
        name = account.get("name")

        def job():
            if chrome.is_running(port):
                chrome.open_page(port, chrome.DOUYIN_HOME)
                return "already"
            chrome.launch(prof, port, chrome.DOUYIN_HOME,
                          self.data.get("settings", {}).get("chrome_path", ""),
                          log=lambda m: HUB.log(CH, m))
            return "launched"

        def done(res):
            if res == "already":
                HUB.log(CH, f"[{name}] 浏览器已在运行，新开了一个标签页")
            else:
                HUB.log(CH, f"[{name}] 浏览器已打开（在「浏览器画面」里可以扫码登录）")
            self._status_cache[account["id"]] = True

        runner.run_job(job, on_done=done,
                       on_error=lambda e: HUB.log(CH, f"[{name}] 出错：{e}", "ERROR"))

    def _apply_check_result(self, account, res):
        """把 chrome.check_login 的结果写回账号数据（手动「检测登录」与定时刷新共用）"""
        st = res.get("state")
        if st == "closed":
            return False
        self.login_state[account["id"]] = (st, res.get("nickname", ""))
        account["login_state"] = st
        account["nickname"] = res.get("nickname", "")
        account["uid"] = res.get("uid", "")
        account["checked_at"] = time.strftime("%Y-%m-%d %H:%M")
        if res.get("fans_text"):
            account["fans_text"] = res["fans_text"]
            account["fans"] = res.get("fans", 0)
            account["fans_at"] = account["checked_at"]
        if res.get("commission_text"):
            account["commission_text"] = res["commission_text"]
            account["commission_at"] = account["checked_at"]
        if res.get("buyin_state"):
            account["buyin_state"] = res["buyin_state"]
            account["buyin_at"] = account["checked_at"]
        config.save(self.data)
        return True

    def check_login(self, account):
        port = int(account.get("port") or 0)
        name = account.get("name")

        def job():
            if not chrome.is_running(port):
                return {"state": "closed", "nickname": "", "detail": "浏览器没开"}
            return chrome.check_login(port)

        def done(res):
            if res.get("state") == "closed":
                HUB.log(CH, f"[{name}] 浏览器没打开，先点「打开浏览器」")
                return
            self._apply_check_result(account, res)
            HUB.log(CH, f"[{name}] {res.get('detail')}")

        HUB.log(CH, f"[{name}] 检测登录状态…")
        runner.run_job(job, on_done=done,
                       on_error=lambda e: HUB.log(CH, f"[{name}] 出错：{e}", "ERROR"))

    # ---------------------------------------------------------------- 定时刷新
    def start_refresh_scheduler(self):
        """在服务启动时拉起每天定时刷新线程（登录态 + 粉丝数 + 可提现佣金）"""
        if self._sched_started:
            return
        self._sched_started = True
        threading.Thread(target=self._refresh_loop, daemon=True,
                         name="accounts-refresh-sched").start()

    def _refresh_loop(self):
        time.sleep(5)             # 等服务完全起来后再看第一眼
        while True:
            try:
                self._refresh_tick()
            except Exception:
                HUB.log(CH, "定时刷新调度异常：" + traceback.format_exc(limit=3), "ERROR")
            time.sleep(REFRESH_TICK)

    def _refresh_times(self):
        """返回 (是否启用, ['HH:MM', ...])；配置文件里没写就用默认两次 09:00 / 21:00"""
        st = self.data.setdefault("settings", {})
        enabled = bool(st.get("refresh_enabled", True))
        raw = st.get("refresh_times")
        if raw is None:
            raw = ["09:00", "21:00"]
            st["refresh_times"] = list(raw)
        clean = []
        for t in (raw or []):
            s = str(t or "").strip()
            if len(s) == 5 and s[2] == ":" and s[:2].isdigit() and s[3:].isdigit():
                hh, mm = int(s[:2]), int(s[3:])
                if 0 <= hh < 24 and 0 <= mm < 60:
                    clean.append(f"{hh:02d}:{mm:02d}")
        return enabled, sorted(set(clean))

    def _other_busy(self):
        """正在跑的脚本（发布 / 申诉 / 采集 / 电商巡检）。它们共用账号浏览器，要错开。"""
        try:
            from server.svc.state import STATE
            busy = []
            for attr, label in (("publish", "作品发布"), ("appeal", "作品申诉"),
                                ("material", "素材采集/剪辑"), ("buyin", "电商巡检")):
                if getattr(getattr(STATE, attr, None), "running", False):
                    busy.append(label)
            return busy
        except Exception:
            return []

    def _refresh_tick(self):
        if self.refreshing:
            return
        enabled, times = self._refresh_times()
        if not enabled or not times:
            return
        now = datetime.now()
        today = now.strftime("%Y-%m-%d")
        cur = now.strftime("%H:%M")
        st = self.data.setdefault("settings", {})
        done = st.get("refresh_done")
        if not isinstance(done, dict):
            done = {}
        due = [t for t in times if cur >= t and done.get(t) != today]
        if not due:
            return
        busy = self._other_busy()
        if busy:
            # 脚本在跑：不打扰它，等它跑完后下一个 tick 再触发（同一个时间点不重复刷日志）
            now_ts = time.time()
            if now_ts - self._refresh_busy_log > 600:
                self._refresh_busy_log = now_ts
                HUB.log(CH, f"{'、'.join(busy)} 正在运行，账号数据定时刷新（{due[-1]}）等脚本跑完再执行")
            return
        # 一次性把所有到期时段都记成今天已执行（错过多个时间点只补刷一次，不连环刷）
        for t in due:
            done[t] = today
        st["refresh_done"] = done
        config.save(self.data)
        self._start_refresh(f"定时刷新 {due[-1]}")

    def _start_refresh(self, reason):
        if self.refreshing:
            return
        n = len(self.data.get("accounts", []))
        self.refreshing = True
        HUB.log(CH, f"⏰ {reason}：开始刷新 {n} 个账号的 抖音/百应登录状态 · 粉丝数 · 可提现佣金")
        threading.Thread(target=self._refresh_all, args=(reason,), daemon=True,
                         name="accounts-refresh-run").start()

    def _refresh_all(self, reason):
        ok = fail = skipped = 0
        try:
            accts = list(self.data.get("accounts", []))
            for acc in accts:
                name = acc.get("name", "")
                port = int(acc.get("port") or 0)
                if not port:
                    skipped += 1
                    continue
                # 有脚本在跑就等它跑完（最多 10 分钟），避免抢浏览器
                waited = 0
                while self._other_busy() and waited < REFRESH_WAIT_MAX:
                    time.sleep(5)
                    waited += 5
                busy = self._other_busy()
                if busy:
                    skipped += 1
                    HUB.log(CH, f"[{name}] {'、'.join(busy)} 还在跑，本轮跳过这个号的刷新", "WARN")
                    continue
                others = [h for h in chrome.lease_holders(port) if h != REFRESH_LEASE]
                if others:
                    skipped += 1
                    HUB.log(CH, f"[{name}] {'、'.join(others)} 正在用这个号的浏览器，本轮跳过刷新", "WARN")
                    continue
                was_running = chrome.is_running(port)
                try:
                    with chrome.leased(port, REFRESH_LEASE):
                        if not was_running:
                            chrome.launch(config.profile_path(acc), port, chrome.DOUYIN_HOME,
                                          self.data.get("settings", {}).get("chrome_path", ""),
                                          log=lambda m: HUB.log(CH, m))
                            time.sleep(1)
                        res = chrome.check_login(port)
                        self._apply_check_result(acc, res)
                        ok += 1
                        HUB.log(CH, f"[{name}] {reason}：{res.get('detail')}")
                except Exception as e:
                    fail += 1
                    HUB.log(CH, f"[{name}] {reason}失败：{type(e).__name__}: {e}", "ERROR")
                finally:
                    try:
                        self._status_cache[acc["id"]] = chrome.is_running(port)
                    except Exception:
                        pass
                # 自己拉起来的浏览器用完关掉（若脚本正占着租约，close_if_idle 会留着不关）
                if not was_running:
                    try:
                        chrome.close_if_idle(port)
                    except Exception:
                        pass
                time.sleep(2)
        except Exception:
            HUB.log(CH, "定时刷新异常：" + traceback.format_exc(limit=3), "ERROR")
        finally:
            self.refreshing = False
            parts = [f"成功 {ok}"]
            if fail:
                parts.append(f"失败 {fail}")
            if skipped:
                parts.append(f"跳过 {skipped}")
            summary = "，".join(parts)
            st = self.data.setdefault("settings", {})
            st["refresh_last"] = time.strftime("%Y-%m-%d %H:%M") + f"（{summary}）"
            try:
                config.save(self.data)
            except Exception:
                pass
            HUB.log(CH, f"⏰ {reason} 完成：{summary}")

    def close_browser(self, account):
        port = int(account.get("port") or 0)
        name = account.get("name")
        HUB.log(CH, f"[{name}] 关闭浏览器…")

        def job():
            chrome.close_browser(port, log=lambda m: HUB.log(CH, m))
            return True

        def done(_):
            self._status_cache[account["id"]] = chrome.is_running(port)
            HUB.log(CH, f"[{name}] 浏览器已关闭")

        runner.run_job(job, on_done=done,
                       on_error=lambda e: HUB.log(CH, f"[{name}] 出错：{e}", "ERROR"))

    def _get(self, acc_id):
        for a in self.data.get("accounts", []):
            if a["id"] == acc_id:
                return a
        return None
