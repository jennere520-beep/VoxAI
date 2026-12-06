"""测试版授权守卫：离线签名密钥 + 机器码绑定 + 时钟回拨检测 + 到期自毁

只在 beta_config.BETA=True 的测试包中生效（正式构建不调用本模块）。

密钥机制（Ed25519 非对称签名，无需服务器）：
- 作者本地持有私钥（tools/keygen.py 生成并密码加密保管），公钥编译进测试包
- 密钥文本 = base32(证书JSON).base32(签名)，分组便于抄写发送
- 证书内容：{"name": 测试者, "hwid": 机器码, "nbf": 生效日, "exp": 到期日, "salt": 随机盐}
- 验证四关：签名真 → 机器码匹配 → 在有效期内 → 系统时钟未回拨

授权密钥存注册表 HKCU\\Software\\VoxAI；运行时间戳三处冗余存储
（注册表 + AppData 文件 + 安装目录文件），取最大值防"回拨时钟 + 删记录"，
缺失补写（重解压不算篡改）；到期自毁会全部清除。
"""
import base64
import ctypes
import hashlib
import json
import os
import subprocess
import sys
import winreg
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional, Tuple

REG_PATH = r"Software\VoxAI"
_GRACE_CLOCK_SKEW_S = 600  # 时钟回拨容忍秒数（正常对时误差）

REASON_TEXT = {
    "none": "尚未激活：请向作者索取测试密钥",
    "format": "密钥内容不完整或已损坏",
    "signature": "密钥无效：不是作者签发，或内容被改动",
    "hwid": "密钥不绑定本机：请核对唯一码后让作者重新签发",
    "not_yet": "密钥还未到生效日期",
    "expired": "测试授权已到期，请联系作者续期",
    "clock": "检测到系统时间异常，请校正系统时间后重试",
}


# ─── Base32 人读编码 ───────────────────────────────

def _b32e(raw: bytes) -> str:
    return base64.b32encode(raw).decode("ascii").rstrip("=")


def _b32d(text: str) -> bytes:
    t = "".join(ch for ch in text.upper() if ch.isalnum())
    return base64.b32decode(t + "=" * ((-len(t)) % 8))


def group_key(text: str) -> str:
    """连续串 → XXXX-XXXX 分组（展示/抄写用）"""
    t = "".join(ch for ch in text.upper() if ch.isalnum())
    return "-".join(t[i:i + 4] for i in range(0, len(t), 4))


# ─── 机器码 ───────────────────────────────────────

def machine_code() -> str:
    """本机唯一码：MachineGuid + 系统盘卷序列号哈希，XXXX-XXXX-XXXX 格式"""
    parts = []
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"SOFTWARE\Microsoft\Cryptography") as k:
            parts.append(str(winreg.QueryValueEx(k, "MachineGuid")[0]))
    except Exception:
        pass
    try:
        serial = ctypes.c_ulong(0)
        ctypes.windll.kernel32.GetVolumeInformationW(
            "C:\\", None, 0, ctypes.byref(serial), None, None, None, 0)
        parts.append(f"{serial.value:08X}")
    except Exception:
        pass
    digest = hashlib.sha256("|".join(parts).encode("utf-8")).digest()
    return group_key(_b32e(digest[:7]))


# ─── 密钥对 / 证书签发与验签 ────────────────────────

def generate_keypair():
    """（keygen 用）生成 Ed25519 密钥对"""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    return Ed25519PrivateKey.generate()


def public_b64(private_key) -> str:
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
    return base64.b64encode(private_key.public_key().public_bytes(
        Encoding.DER, PublicFormat.SubjectPublicKeyInfo)).decode("ascii")


def private_b64(private_key) -> str:
    from cryptography.hazmat.primitives.serialization import (
        Encoding, NoEncryption, PrivateFormat)
    return base64.b64encode(private_key.private_bytes(
        Encoding.DER, PrivateFormat.PKCS8, NoEncryption())).decode("ascii")


def load_public_key(b64: str):
    from cryptography.hazmat.primitives.serialization import load_der_public_key
    return load_der_public_key(base64.b64decode(b64))


def load_private_key(b64: str):
    from cryptography.hazmat.primitives.serialization import load_der_private_key
    return load_der_private_key(base64.b64decode(b64), password=None)


def _canonical(payload: dict) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")


def sign_payload(private_key, payload: dict) -> str:
    """（keygen 用）私钥签发证书 → 密钥文本（两段分组，点号分隔）"""
    sig = private_key.sign(_canonical(payload))
    return f"{group_key(_b32e(_canonical(payload)))}.{group_key(_b32e(sig))}"


def verify_token(public_key, token: str) -> Optional[dict]:
    """公钥验签密钥文本；通过返回证书 dict，否则 None"""
    try:
        parts = token.strip().split(".")
        if len(parts) != 2:
            return None
        payload = json.loads(_b32d(parts[0]).decode("utf-8"))
        public_key.verify(_b32d(parts[1]), _canonical(payload))
        if not isinstance(payload, dict) or not all(
                k in payload for k in ("name", "hwid", "nbf", "exp")):
            return None
        return payload
    except Exception:
        return None


def days_left(payload: dict) -> int:
    """剩余天数（到期日当天按 1 天计）"""
    try:
        exp = datetime.strptime(payload["exp"], "%Y-%m-%d").date()
        return max(0, (exp - datetime.now().date()).days + 1)
    except Exception:
        return 0


# ─── 授权状态（注册表）─────────────────────────────

class LicenseState:
    """授权状态读写 + 四关验证；reg_path 可注入便于测试"""

    def __init__(self, reg_path: str = REG_PATH,
                 mark_files: Optional[list] = None):
        """mark_files 可注入（测试用）；默认 = AppData 文件 + 安装目录文件"""
        self._reg_path = reg_path
        self._mark_files_override = mark_files

    def _read(self, name: str) -> str:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, self._reg_path) as k:
                return str(winreg.QueryValueEx(k, name)[0])
        except Exception:
            return ""

    def _write(self, name: str, value: str) -> None:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, self._reg_path) as k:
            winreg.SetValueEx(k, name, 0, winreg.REG_SZ, value)

    def clear(self) -> None:
        for name in ("beta_key", "t_mark", "last_seen"):
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, self._reg_path,
                                    0, winreg.KEY_SET_VALUE) as k:
                    winreg.DeleteValue(k, name)
            except Exception:
                pass
        for f in self._mark_files():
            try:
                f.unlink(missing_ok=True)
            except Exception:
                pass

    # ─── 时间戳三处冗余存储（注册表 + AppData 文件 + 安装目录文件）───
    # 解压版规则：三处取最大值为准，缺失补写（重解压不算篡改），回拨即拒。
    # base64 扰码与平凡文件名是"增加搜寻成本"的混淆，不是加密。

    def _mark_files(self) -> list:
        if self._mark_files_override is not None:
            return self._mark_files_override
        local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        if getattr(sys, "frozen", False):
            root = Path(sys.executable).resolve().parent
        else:
            root = Path(__file__).resolve().parent.parent.parent
        return [Path(local) / "VoxAI" / ".t_cache", root / ".t_cache"]

    @staticmethod
    def _encode_mark(dt: datetime) -> str:
        return base64.b64encode(dt.isoformat().encode("utf-8")).decode("ascii")

    @staticmethod
    def _decode_mark(text: str) -> Optional[datetime]:
        try:
            return datetime.fromisoformat(base64.b64decode(text.strip()).decode("utf-8"))
        except Exception:
            return None

    def _read_marks(self) -> list:
        """读取三处时间戳（存在且可解析的）"""
        marks = []
        dt = self._decode_mark(self._read("t_mark") or "")
        if dt:
            marks.append(dt)
        for f in self._mark_files():
            try:
                if f.exists():
                    dt = self._decode_mark(f.read_text(encoding="ascii"))
                    if dt:
                        marks.append(dt)
            except Exception:
                pass
        return marks

    def _write_marks(self, now: datetime) -> None:
        enc = self._encode_mark(now)
        try:
            self._write("t_mark", enc)
        except Exception:
            pass
        for f in self._mark_files():
            try:
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text(enc, encoding="ascii")
            except Exception:
                pass

    def verify(self, public_key, key_text: str) -> Tuple[Optional[dict], str]:
        """四关验证；通过返回 (payload, "ok")，否则 (None, 原因码)"""
        if not key_text.strip():
            return None, "none"
        payload = verify_token(public_key, key_text)
        if payload is None:
            return None, "signature"
        if payload["hwid"] != machine_code():
            return None, "hwid"
        today = datetime.now().date()
        try:
            nbf = datetime.strptime(payload["nbf"], "%Y-%m-%d").date()
            exp = datetime.strptime(payload["exp"], "%Y-%m-%d").date()
        except Exception:
            return None, "format"
        if today < nbf:
            return None, "not_yet"
        if today > exp:
            return None, "expired"
        # 时钟回拨：三处冗余时间戳取最大值，当前时间明显早于它 → 判异常
        now = datetime.now()
        marks = self._read_marks()
        if marks and now < max(marks) - timedelta(seconds=_GRACE_CLOCK_SKEW_S):
            return None, "clock"
        if not marks or now >= max(marks):
            self._write_marks(now)
        return payload, "ok"

    def activate(self, public_key, key_text: str) -> Tuple[Optional[dict], str]:
        """验证通过则把密钥写入注册表（激活）"""
        payload, reason = self.verify(public_key, key_text)
        if payload is not None:
            self._write("beta_key", key_text.strip())
        return payload, reason

    def current(self, public_key) -> Tuple[Optional[dict], str]:
        """校验已存授权（每次启动/定时复检用）"""
        return self.verify(public_key, self._read("beta_key"))


# ─── 到期自毁 ─────────────────────────────────────

def self_destruct(dry_run: bool = False, state: Optional[LicenseState] = None) -> str:
    """清注册表授权 + 退出进程后自删安装目录（尽力而为）。返回自删命令（测试用）"""
    (state or LicenseState()).clear()
    if getattr(sys, "frozen", False):
        target = Path(sys.executable).resolve().parent
    else:  # 源码运行只演示，不会真删（dry_run 之外也不应走到）
        target = Path(__file__).resolve().parent.parent.parent
    cmdline = f'ping 127.0.0.1 -n 5 > nul & rmdir /s /q "{target}"'
    if dry_run:
        return cmdline
    try:
        subprocess.Popen(
            ["cmd", "/c", cmdline],
            creationflags=0x00000008 | 0x00000200,  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
            close_fds=True)
    except Exception:
        pass
    return cmdline


# ─── 签发台账（作者侧工具用：天数选项 + 每设备累计封顶）─────────
#
# 规则：每台设备（按唯一码 hwid 计）累计测试时长不得超过 MAX_TOTAL_DAYS 天，
# 达到后拒签。台账存 tools/_beta_keys/ledger.json，作者可手改补录历史；
# 台账从启用起算，此前已签发的天数不追溯。仅约束签发侧，密钥格式不变。

ALLOWED_DAYS = (7, 14, 30, 45, 60)   # 可选测试天数
MAX_TOTAL_DAYS = 60                  # 每台设备累计测试上限（天）


def load_ledger(path) -> dict:
    """读取签发台账 {hwid: {"name": 最近姓名, "total_days": 累计, "records": [...]}}"""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_ledger(path, ledger: dict) -> None:
    Path(path).write_text(json.dumps(ledger, ensure_ascii=False, indent=2),
                          encoding="utf-8")


def cumulative_days(ledger: dict, hwid: str) -> int:
    """该设备已累计签发的天数"""
    try:
        return int((ledger.get(hwid) or {}).get("total_days", 0))
    except Exception:
        return 0


def remaining_days(ledger: dict, hwid: str) -> int:
    """该设备距累计上限的剩余可签天数"""
    return max(0, MAX_TOTAL_DAYS - cumulative_days(ledger, hwid))


def record_signing(path, ledger: dict, hwid: str, name: str, days: int, exp: str) -> None:
    """签发成功后记账：原地更新 ledger 并落盘"""
    entry = ledger.setdefault(hwid, {"name": name, "total_days": 0, "records": []})
    entry["name"] = name
    entry["total_days"] = int(entry.get("total_days", 0)) + days
    entry["records"].append({
        "date": datetime.now().date().isoformat(),
        "days": int(days),
        "exp": exp,
    })
    save_ledger(path, ledger)
