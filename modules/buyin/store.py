# -*- coding: utf-8 -*-
"""百应申诉的配置 / 违规记录 / 申诉材料。

路径（都在数据目录下，和原 buyin-auto-appeal 的约定一致，方便直接搬数据）：
  配置：      buyin.json
  违规记录：  state/buyin/<账号名>.json     （等价于原 data/accounts/A01/seen.json）
  旧登录态：  state/buyin_login/<账号名>.json（原 storage_state.json，一次性导 Cookie 用）
  申诉材料：  materials/<账号名>/box1/  与  box2/
"""
import json
import os
import re
import time
from datetime import datetime
from pathlib import Path

from core.config import app_root

ROOT = app_root()
CFG_PATH = ROOT / "buyin.json"
STATE_DIR = ROOT / "state"
REC_DIR = STATE_DIR / "buyin"
LOGIN_DIR = STATE_DIR / "buyin_login"
# 申诉材料根目录：兼容旧代码的常量（只来自环境变量/默认值）。
# 新的优先入口是下面的 material_root(cfg)：
#   设置页「材料根目录」> 环境变量 DS_BUYIN_MATERIAL_ROOT > 默认 data/materials
# 设置页入口让材料目录可以在容器里随时改，不用重建镜像、不用改 compose。
_env_mat = os.environ.get("DS_BUYIN_MATERIAL_ROOT", "").strip()
MAT_ROOT = Path(_env_mat) if _env_mat and Path(_env_mat).is_absolute() else (ROOT / _env_mat if _env_mat else ROOT / "materials")

IMG_EXT = (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif", ".pdf")

# 允许的材料分组：box1/box2 是老的两套（名人授权类），box3/box4 备用
# （材质虚假等类型用 box3，避免和授权材料混在一起提交）
APPEAL_BOXES = ("box1", "box2", "box3", "box4")
BOX_LABELS = {
    "box1": "授权证明",
    "box2": "申诉材料",
    "box3": "材质类材料",
    "box4": "备用材料",
}

DEFAULT_REASON = (
    "尊敬的审核员，我这个抖音号是经过贾乃亮本人授权的，是在贾乃亮肖像保护授权号内的。"
    "附上贾乃亮的肖像权保护中截图以及贾乃亮授权书，我有材料证明。"
    "并积极配合审核工作，请重新审核，谢谢。"
)

# 材质类违规（材质虚假 / 虚假宣传：材质）用的理由模板。
# 这类违规和名人授权无关，拿授权书去答必然驳回
#（2026-11-25 A03 单 7712010235782742287 就是这么失败的）
DEFAULT_MATERIAL_REASON = (
    "尊敬的审核员，本商品在视频口播中提到的材质与商品详情页描述一致，"
    "附上商品详情页截图及质检/进货凭证，可证明商品实物材质与详情信息相符，"
    "不存在虚假宣传的主观故意；口播中表述不够严谨之处已整改。"
    "请重新审核，谢谢。"
)

DEFAULTS = {
    "材料根目录": "",           # 空 = 用环境变量 DS_BUYIN_MATERIAL_ROOT 或默认 data/materials；设置页可填绝对路径
    "自动巡检": True,           # 后台按间隔自动检查各账号
    "自动申诉": True,           # 发现可申诉违规后自动提交
    "提交前人工确认": False,     # 每条提交前弹窗确认（网页/企微确认）
    "统一申诉理由": DEFAULT_REASON,
    "检查间隔秒": 600,          # 全局默认间隔；单个账号可覆盖
    "每日定时检查": False,       # 每天固定时刻把全部账号跑一轮
    "定时检查时间": "",
    "上次定时日期": "",
    "失败重试上限": 5,
    "企微通知": True,
    # 按违规类型配置申诉：每种类型的申诉理由 + 用哪套材料填申诉页第 1/2 个上传框
    # 没列出的类型 = 不自动申诉（只提醒人工），避免拿错材料浪费唯一一次申诉机会
    "分类申诉": {
        "仿冒名人宣传": {"理由": "", "第1框": "box1", "第2框": "box2"},
        "材质虚假": {"理由": DEFAULT_MATERIAL_REASON, "第1框": "box3", "第2框": ""},
    },
}

TYPE_RULE_DEFAULT = {"理由": "", "第1框": "box1", "第2框": "box2"}

ACCT_DEFAULTS = {
    "enabled": True,            # 这个号是否参与百应申诉
    "interval": 0,              # 0 = 跟随全局间隔
    "reason": "",               # 空 = 用统一申诉理由
}


def _now():
    return time.strftime("%Y-%m-%d %H:%M")


# ---------------------------------------------------------------- 配置
def load() -> dict:
    cfg = dict(DEFAULTS)
    if CFG_PATH.exists():
        try:
            cfg.update(json.loads(CFG_PATH.read_text(encoding="utf-8-sig")))
        except Exception:
            pass
    return cfg


def save(cfg: dict):
    CFG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CFG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")


def acct_cfg(account: dict) -> dict:
    """单个账号的百应设置（accounts.json 里的 buyin 字段），缺省补默认值"""
    raw = (account or {}).get("buyin") or {}
    out = dict(ACCT_DEFAULTS)
    if isinstance(raw, dict):
        for k in ACCT_DEFAULTS:
            if k in raw:
                out[k] = raw[k]
    return out


def reason_for(cfg: dict, account: dict) -> str:
    r = str(acct_cfg(account).get("reason") or "").strip()
    return r or str(cfg.get("统一申诉理由") or DEFAULT_REASON).strip()


def interval_for(cfg: dict, account: dict) -> int:
    try:
        own = int(acct_cfg(account).get("interval") or 0)
    except Exception:
        own = 0
    if own > 0:
        return max(60, own)
    try:
        return max(60, int(cfg.get("检查间隔秒") or 600))
    except Exception:
        return 600


# ---------------------------------------------------------------- 违规记录
def _rec_path(name: str) -> Path:
    safe = re.sub(r"[^\w\-.]", "_", str(name or ""))
    return REC_DIR / f"{safe}.json"


def load_records(name: str) -> dict:
    p = _rec_path(name)
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8-sig"))
    except Exception:
        return {}


def save_records(name: str, recs: dict):
    p = _rec_path(name)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(recs, ensure_ascii=False, indent=2), encoding="utf-8")


def today_count(name: str) -> int:
    today = datetime.now().strftime("%Y-%m-%d")
    return sum(1 for r in load_records(name).values()
               if str(r.get("appeal_ok_at") or "").startswith(today))


def records_list(name: str, limit: int = 300) -> list[dict]:
    recs = load_records(name)
    out = []
    for oid, r in recs.items():
        out.append({
            "order_id": oid,
            "reason": r.get("reason", ""),
            "result": r.get("appeal_result", ""),
            "found_at": r.get("found_at", ""),
            "ok_at": r.get("appeal_ok_at", ""),
            "retries": r.get("retries", 0),
        })
    out.sort(key=lambda x: (x["found_at"] or ""), reverse=True)
    return out[:limit]


# ---------------------------------------------------------------- 上次检查结果
def _status_path(name: str) -> Path:
    safe = re.sub(r"[^\w\-.]", "_", str(name or ""))
    return REC_DIR / f"{safe}.status.json"


def load_status(name: str) -> dict:
    """上次检查结果（重启后账号表还能显示「登录正常·10:02」而不是「未检查」）"""
    p = _status_path(name)
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8-sig"))
    except Exception:
        return {}


def save_status(name: str, st: dict):
    p = _status_path(name)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


# ---------------------------------------------------------------- 材料
def material_root(cfg: dict | None = None) -> Path:
    """电商申诉材料根目录。

    优先级：设置页「材料根目录」> 环境变量 DS_BUYIN_MATERIAL_ROOT > 默认 data/materials。
    和作品申诉的 material_root 行为一致：显式绝对路径不存在就创建，绝不回退到 /data。
    传入 cfg 可避免每处重复 load()；不传则现场读配置（runner 里也能用）。
    """
    if cfg is None:
        try:
            cfg = load()
        except Exception:
            cfg = {}
    rel = str((cfg or {}).get("材料根目录") or "").strip()
    if not rel:
        rel = os.environ.get("DS_BUYIN_MATERIAL_ROOT", "").strip() or "materials"
    p = Path(rel)
    if not p.is_absolute():
        p = ROOT / rel
    if p.is_absolute() and p != ROOT / "materials":
        try:
            p.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass
        return p
    if not p.is_dir() and (ROOT / "materials").is_dir():
        return ROOT / "materials"
    return p


def group_dir(name: str, group: str, cfg: dict | None = None) -> Path:
    return material_root(cfg) / str(name) / group


def list_group(name: str, group: str, cfg: dict | None = None) -> list[dict]:
    d = group_dir(name, group, cfg)
    if not d.is_dir():
        return []
    return [{"name": f.name, "size_kb": round(f.stat().st_size / 1024, 1)}
            for f in sorted(d.iterdir())
            if f.is_file() and f.suffix.lower() in IMG_EXT]


def materials(name: str, cfg: dict | None = None) -> dict:
    """返回 {分组: [文件绝对路径...]}，只含非空分组；全空返回 {}（= 缺材料）"""
    out = {}
    for group in APPEAL_BOXES:
        files = [str(group_dir(name, group, cfg) / f["name"])
                 for f in list_group(name, group, cfg)]
        if files:
            out[group] = files
    return out


def mat_counts(name: str, cfg: dict | None = None) -> dict:
    return {g: len(list_group(name, g, cfg)) for g in APPEAL_BOXES}


def _norm_type(vtype: str) -> str:
    return re.sub(r"\s+", "", str(vtype or ""))


def _type_aliases(key: str) -> list[str]:
    """类型键支持别名：用 / 、 , ； 分隔，例如「仿冒名人宣传/未取得名人授权」"""
    return [x for x in (_norm_type(p) for p in re.split(r"[/、,，;；]", str(key or ""))) if x]


def type_rule(cfg: dict, vtype: str) -> dict | None:
    """按违规类型找申诉规则；找不到返回 None（= 不自动申诉）。

    匹配顺序：完全一致 → 类型互相包含（防表格里类型后面带了别的字）。
    """
    rules = cfg.get("分类申诉") or {}
    t = _norm_type(vtype)
    if not t:
        return None
    pairs = []
    for k, v in rules.items():
        if not isinstance(v, dict):
            continue
        for alias in _type_aliases(k):
            pairs.append((alias, v))
    for alias, v in pairs:
        if alias == t:
            return v
    for alias, v in pairs:
        if alias in t or t in alias:
            return v
    return None


def groups_for_rule(name: str, rule: dict, cfg: dict | None = None) -> dict:
    """按规则把材料组装成 {box1: [...], box2: [...]}（对应申诉页第 1/2 个上传框）。

    规则里的「第1框」「第2框」填的是材料分组名（box1~box4），留空 = 不填这个框。
    两框都没有可用材料时返回 {}。
    """
    out = {}
    for slot, key in (("box1", "第1框"), ("box2", "第2框")):
        group = str(rule.get(key) or "").strip()
        if not group:
            continue
        files = [str(group_dir(name, group, cfg) / f["name"])
                 for f in list_group(name, group, cfg)]
        if files:
            out[slot] = files
    return out


# ---------------------------------------------------------------- 旧模块登录态
def login_file(name: str) -> Path:
    safe = re.sub(r"[^\w\-.]", "_", str(name or ""))
    return LOGIN_DIR / f"{safe}.json"
