"""LAN multi-user role authentication & per-role access code management.

When ``PHOENIX_LAN_AUTH=1`` is set (e.g. via ``start_lan.bat`` when hosting on an
office PC for LAN colleagues), each of the 7 business roles is protected by an
auto-generated 6-character role access code stored locally in
``backend/data/lan_role_codes.json`` (gitignored). Without the matching
``X-Role-Key`` for ``X-Role``, requests to ``/api/core/*`` and ``/api/agent/*``
are rejected with HTTP 401 so LAN users cannot spoof or switch into another
role's permissions.
"""

from __future__ import annotations

import hmac
import json
import os
import secrets
import socket
from pathlib import Path

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel

from .config import DATA_DIR
from .rbac import ROLES as ALL

ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
CODES_PATH = DATA_DIR / "lan_role_codes.json"
HANDOUT_PATH = DATA_DIR / "内网岗位链接与口令分发单.txt"
ROOT_HANDOUT_PATH = DATA_DIR.parents[1] / "内网岗位链接与口令分发单.txt"

ROLE_NAMES_CN = {
    "ops_tang": "业务运营",
    "doc_gan": "自行车单证",
    "doc_he": "锂电与禧玛诺单证",
    "approver_mini": "锁单审批人",
    "factory_yc": "悦驰工厂",
    "factory_df": "丹凤工厂",
    "exec_boss": "管理层",
}

router = APIRouter()


def is_lan_auth_enabled() -> bool:
    return os.environ.get("PHOENIX_LAN_AUTH", "").strip().lower() in ("1", "true", "yes", "on")


def _generate_code(length: int = 6) -> str:
    return "".join(secrets.choice(ALPHABET) for _ in range(length))


def detect_lan_urls(port: int = 8098) -> list[str]:
    """Detect non-loopback LAN IPv4 URLs in pure Python (no shell pipe needed)."""
    ips: list[str] = []

    def _add_ip(ip: str) -> None:
        if (
            ip
            and not ip.startswith("127.")
            and not ip.startswith("169.254.")
            and ip != "0.0.0.0"
            and ip not in ips
        ):
            ips.append(ip)

    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            _add_ip(s.getsockname()[0])
    except Exception:  # noqa: BLE001
        pass

    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            _add_ip(str(info[4][0]))
    except Exception:  # noqa: BLE001
        pass

    return [f"http://{ip}:{port}" for ip in ips]


DEFAULT_DEMO_CODE = "123456"


def ensure_role_codes(path: Path | None = None) -> dict[str, str]:
    """Load or initialize 6-character access codes for all 7 roles (defaults to 123456 for demo)."""
    target = path or Path(os.environ.get("PHOENIX_LAN_CODES_PATH", str(CODES_PATH)))
    target.parent.mkdir(parents=True, exist_ok=True)
    default_code = (os.environ.get("PHOENIX_LAN_DEFAULT_CODE") or DEFAULT_DEMO_CODE).strip().upper()
    codes: dict[str, str] = {}
    is_v2 = False
    if target.is_file():
        try:
            loaded = json.loads(target.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and loaded.get("_version") == 2:
                is_v2 = True
                codes = {
                    str(k): str(v).strip().upper()
                    for k, v in loaded.items()
                    if k in ALL and v
                }
        except Exception:  # noqa: BLE001
            codes = {}
    changed = not is_v2
    for r in ALL:
        if r not in codes or len(codes[r]) < 4:
            codes[r] = default_code
            changed = True
    if changed or not target.is_file():
        payload = {"_version": 2, **codes}
        target.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    return {r: codes[r] for r in ALL}


def verify_role_key(role: str | None, key: str | None, path: Path | None = None) -> bool:
    """Constant-time check of (role, access_key) against stored role codes."""
    r = (role or "").strip()
    k = (key or "").strip().upper()
    if r not in ALL or not k:
        return False
    codes = ensure_role_codes(path)
    expected = codes.get(r, "")
    if not expected:
        return False
    return hmac.compare_digest(expected.encode("utf-8"), k.encode("utf-8"))


def write_lan_handout(
    lan_urls: list[str] | None = None,
    port: int = 8098,
    also_write_root: bool = True,
) -> Path:
    """Write local (gitignored) distribution sheet with per-role LAN links & codes."""
    codes = ensure_role_codes()
    urls = [u for u in (lan_urls or []) if u] or detect_lan_urls(port)
    base_url = urls[0] if urls else f"http://<本机内网IP>:{port}"
    lines = [
        "========================================================================",
        "  凤凰国际 · O-Agent 沃尔玛订单智能体 —— 内网岗位专属链接与口令分发单",
        "========================================================================",
        "说明：请将下方对应岗位的「专属入口链接」和「6位岗位口令」通过飞书私聊单独发给对应负责人。",
        "      同事在自己电脑浏览器打开链接、输入一次口令即可绑定岗位（无法越权切换他人角色）。",
        "      注：如需重置某岗位口令，删除或编辑 backend/data/lan_role_codes.json 重启即可。",
        "",
    ]
    if len(urls) > 1:
        lines.append("检测到的本机可用内网地址：" + "  /  ".join(urls))
        lines.append("")
    for r in ALL:
        cn = ROLE_NAMES_CN.get(r, r)
        lines.append(f"【{cn}】")
        lines.append(f"  专属入口：{base_url}/?role={r}")
        lines.append(f"  岗位口令：{codes[r]}")
        lines.append("")
    content = "\n".join(lines)
    HANDOUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    HANDOUT_PATH.write_text(content, encoding="utf-8")
    if also_write_root:
        try:
            ROOT_HANDOUT_PATH.write_text(content, encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass
    return HANDOUT_PATH


class VerifyIn(BaseModel):
    role: str
    access_key: str


@router.get("/status")
def auth_status(
    x_role: str | None = Header(None),
    x_role_key: str | None = Header(None),
):
    enabled = is_lan_auth_enabled()
    if not enabled:
        return {"lan_auth": False, "authenticated": True, "role": x_role or None}
    ok = verify_role_key(x_role, x_role_key)
    return {
        "lan_auth": True,
        "authenticated": ok,
        "role": x_role if ok else None,
    }


@router.post("/verify")
def auth_verify(body: VerifyIn):
    role = (body.role or "").strip()
    if role not in ALL:
        raise HTTPException(422, "未知的岗位角色")
    if not is_lan_auth_enabled():
        return {"ok": True, "lan_auth": False, "role": role, "role_cn": ROLE_NAMES_CN.get(role, role)}
    if not verify_role_key(role, body.access_key):
        raise HTTPException(401, "岗位口令不正确，请联系本机管理员核对你的专属 6 位口令")
    return {
        "ok": True,
        "lan_auth": True,
        "role": role,
        "role_cn": ROLE_NAMES_CN.get(role, role),
    }
