"""白名单 IP 自动添加脚本。

检测当前出口 IP（或手动指定），调用 qg.net 白名单添加接口，免去手动登录后台。
适用于动态出口 IP 场景：出口 IP 变化后，运行本脚本即可一键加入白名单。

接口文档：https://proxy.qg.net/whitelist/add （国内代理）
频率限制：20 次/分钟/Key

用法：
    python src/whitelist.py                          # 自动检测当前出口 IP 并添加
    python src/whitelist.py --ip 1.2.3.4             # 手动指定单个 IP
    python src/whitelist.py --ip 1.1.1.1,2.2.2.2     # 手动指定多个 IP
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

# ============================== 常量配置 ==============================

API_URL = "https://proxy.qg.net/whitelist/add"
DEFAULT_KEY = "4LI12GB5"

# 接口返回码 -> 中文说明
ERROR_MSG: dict[int, str] = {
    0: "成功",
    -1: "未知错误",
    -10: "参数不合法",
    -11: "请求过于频繁",
    -100: "计划不存在或已过期",
    -202: "白名单数量超过限制",
}


# ============================== 配置读取 ==============================

def load_env(*paths: Path) -> dict[str, str]:
    """从给定的 .env 文件加载配置（逐个查找，存在的生效）。"""
    env: dict[str, str] = {}
    for path in paths:
        if not path.exists():
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            env[key.strip()] = val.strip().strip("'").strip('"')
    return env


# ============================== 出口IP检测 ==============================

def find_project_root() -> Path:
    """定位项目根目录（含 .git 的目录），不依赖脚本所在层级。"""
    here = Path(__file__).resolve()
    for candidate in [here.parent, *here.parent.parents]:
        if (candidate / ".git").exists():
            return candidate
    return here.parent


def detect_ip() -> tuple[str | None, str | None]:
    """检测当前出口 IP（访问国内站点走直连，即访问国内代理网关的出口）。

    依次尝试多个检测源，返回 (ip, 归属描述)。
    """
    # 源1：myip.ipip.net（国内站点，中文格式，走国内直连）
    try:
        with urllib.request.urlopen("https://myip.ipip.net", timeout=8) as resp:
            text = resp.read().decode("utf-8")
        m = re.search(r"(\d{1,3}(?:\.\d{1,3}){3})", text)
        if m:
            return m.group(1), text.strip()
    except (urllib.error.URLError, TimeoutError, OSError):
        pass
    # 源2：ip-api.com（JSON 格式）
    try:
        with urllib.request.urlopen(
            "http://ip-api.com/json?fields=query,country,city,isp&lang=zh-CN", timeout=8
        ) as resp:
            d = json.loads(resp.read().decode("utf-8"))
        if d.get("query"):
            info = f"{d.get('country', '')} {d.get('city', '')} {d.get('isp', '')}"
            return d["query"], info.strip()
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError):
        pass
    return None, None


# ============================== 白名单接口 ==============================

def add_whitelist(key: str, ips: str) -> dict:
    """调用白名单添加接口，返回接口响应字典。

    接口参数 Key/IP 首字母大写；错误也可能以 HTTP 错误返回，这里统一解析 body。
    """
    url = API_URL + "?" + urllib.parse.urlencode({"Key": key, "IP": ips})
    req = urllib.request.Request(url, headers={"User-Agent": "whitelist-helper/0.1"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        try:
            return json.loads(err.read().decode("utf-8"))
        except (ValueError, OSError):
            raise RuntimeError(f"白名单接口请求失败：HTTP {err.code}")


# ============================== 主流程 ==============================

def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="白名单 IP 自动添加工具（qg.net）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""\
示例:
  python src/whitelist.py                      # 自动检测当前出口 IP 并添加
  python src/whitelist.py --ip 122.224.127.30  # 手动指定 IP
  python src/whitelist.py --ip 1.1.1.1,2.2.2.2 # 多个 IP
""",
    )
    parser.add_argument(
        "--key",
        help="产品 Key（默认从 .env 的 PROXY_KEY/KEY 读取，再回退内置 Key）",
    )
    parser.add_argument(
        "--ip",
        help="手动指定 IP（多个逗号分隔）；不指定则自动检测当前出口 IP",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    env = load_env(find_project_root() / ".env", Path.cwd() / ".env")
    key = args.key or env.get("PROXY_KEY") or env.get("KEY") or DEFAULT_KEY

    # 确定 IP
    if args.ip:
        ips = args.ip
        print(f"使用指定 IP: {ips}")
    else:
        print("正在检测当前出口 IP ...")
        ip, info = detect_ip()
        if not ip:
            print("✗ 无法检测当前出口 IP，请用 --ip 手动指定", file=sys.stderr)
            sys.exit(1)
        print(f"  出口 IP: {ip}")
        if info:
            print(f"  归属信息: {info}")
        ips = ip

    # 调用接口
    print(f"调用白名单接口添加: {ips} ...")
    result = add_whitelist(key, ips)
    code = result.get("Code")
    if code == 0:
        print(f"✓ 添加成功 {result.get('Num', 0)} 个: {result.get('Data')}")
        print("\n现在可以运行提取脚本测试代理连通性了："
              "python src/gen_batch_ip.py --batches 1 --area all")
    else:
        print(f"✗ 添加失败 [Code={code}]: {ERROR_MSG.get(code, '未知错误')}")
        print(f"  完整返回: {result}")
        sys.exit(1)


if __name__ == "__main__":
    main()
