"""短效代理 IP 批量提取脚本。

基于 share.proxy.qg.net 的 /get 接口（短效代理按量提取）批量提取代理 IP。

功能：
  * 支持按城市名（杭州、上海、苏州等）或地区编码筛选地区；
  * 支持「不限地域（全国）」：``--area all``（或 全部 / 不限 / 全国 / *），等价于省略 --area；
  * 按批次提取，每批固定 200 个 IP，每批独立保存为一个文件；
  * 每批「一次请求拿满」（实测接口单次可返回 200 个），多批次并发提取；
  * 输出文件中每个代理地址自动加上 ``http://`` 前缀，每行一个。

仅依赖 Python 标准库，无需安装第三方包。

用法示例：
    python src/gen_batch_ip.py --batches 3 --area all              # 不限地域（全国）
    python src/gen_batch_ip.py --batches 3 --area 杭州,上海,苏州   # 多城市组合
    python src/gen_batch_ip.py --batches 1 --area 330100           # 直接用地区编码
    python src/gen_batch_ip.py --list-areas                        # 查看支持的城市
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path

# ============================== 常量配置 ==============================

API_URL = "https://share.proxy.qg.net/get"
DEFAULT_KEY = "4LI12GB5"      # 默认 Key，可通过 --key 覆盖
BATCH_SIZE = 200              # 每批提取的 IP 数量
PER_REQUEST = 200             # 单次接口请求的提取数量（实测接口可一次返回 200，默认一次拿满整批）
REQUEST_INTERVAL = 1.05       # 同一批次需要补请求时的间隔(秒)；接口限制 60次/分钟
MAX_RETRY = 6                 # 单批遇到限流/资源不足时的最大重试次数
RETRY_WAIT = 3.0              # 触发限流/资源不足后的等待时间(秒)
MAX_WORKERS = 8               # 多批次并发的最大线程数

# 表示「不限地域 / 全国」的关键字（--area 传入任一即视为不限地域）
ALL_AREA_KEYWORDS = {"all", "全部", "不限", "全国", "*"}

# 城市名 -> 地区编码 映射（市级编码）。仅列出常用城市，可按需扩展。
AREA_MAP: dict[str, str] = {
    # 直辖市
    "北京": "110100", "上海": "310100", "天津": "120100", "重庆": "500100",
    # 浙江
    "杭州": "330100", "宁波": "330200", "温州": "330300", "嘉兴": "330400",
    "湖州": "330500", "绍兴": "330600", "金华": "330700", "衢州": "330800",
    "舟山": "330900", "台州": "331000", "丽水": "331100",
    # 江苏
    "南京": "320100", "无锡": "320200", "徐州": "320300", "常州": "320400",
    "苏州": "320500", "南通": "320600", "连云港": "320700", "淮安": "320800",
    "盐城": "320900", "扬州": "321000", "镇江": "321100", "泰州": "321200",
    "宿迁": "321300",
    # 广东
    "广州": "440100", "深圳": "440300", "珠海": "440400", "佛山": "440600",
    "东莞": "441900", "中山": "442000",
    # 其他主要城市
    "成都": "510100", "武汉": "420100", "西安": "610100", "济南": "370100",
    "青岛": "370200", "郑州": "410100", "长沙": "430100", "合肥": "340100",
    "福州": "350100", "厦门": "350200", "南昌": "360100", "石家庄": "130100",
    "太原": "140100", "沈阳": "210100", "大连": "210200", "长春": "220100",
    "哈尔滨": "230100", "昆明": "530100", "贵阳": "520100", "南宁": "450100",
    "海口": "460100", "兰州": "620100",
}

# 错误码 -> 中文说明
ERROR_MSG: dict[str, str] = {
    "SUCCESS": "成功",
    "INTERNAL_ERROR": "系统内部异常",
    "INVALID_PARAMETER": "参数错误",
    "INVALID_KEY": "Key 不存在或已过期",
    "UNAVAILABLE_KEY": "Key 不可用，已过期或被封禁",
    "ACCESS_DENY": "Key 没有此接口的权限",
    "API_AUTH_DENY": "API 授权不通过",
    "KEY_BLOCK": "Key 已被封禁",
    "REQUEST_LIMIT_EXCEEDED": "请求频率超出限制",
    "BALANCE_INSUFFICIENT": "Key 余额不足",
    "NO_RESOURCE_FOUND": "资源不足",
    "FAILED_OPERATION": "提取失败",
    "EXTRACT_LIMIT_EXCEEDED": "超出提取配额",
}

# 可重试的错误码（资源不足 / 限流）：等待后继续重试
RETRYABLE_ERRORS = {"NO_RESOURCE_FOUND", "REQUEST_LIMIT_EXCEEDED", "FAILED_OPERATION"}

# 致命错误：直接判定本批失败（多为 Key 问题，所有批次都会失败）
FATAL_ERRORS = {
    "INVALID_KEY", "UNAVAILABLE_KEY", "ACCESS_DENY", "API_AUTH_DENY",
    "KEY_BLOCK", "BALANCE_INSUFFICIENT", "EXTRACT_LIMIT_EXCEEDED",
    "INVALID_PARAMETER",
}

ISP_NAMES = {0: "不限", 1: "电信", 2: "移动", 3: "联通"}


# ============================== 参数解析 ==============================

def load_env(*paths: Path) -> dict[str, str]:
    """从给定的 .env 文件加载配置（逐个查找，存在的生效），返回字典。

    仅做简单的 ``KEY=VALUE`` 解析：忽略空行和 ``#`` 注释，去掉值两端的引号。
    不依赖第三方库。
    """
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


def find_project_root() -> Path:
    """定位项目根目录（含 .git 的目录）。

    脚本位于 src/ 子目录，向上查找 .git 来定位项目根，确保输出目录和 .env
    始终指向项目根，而不依赖脚本所在层级。
    """
    here = Path(__file__).resolve()
    for candidate in [here.parent, *here.parent.parents]:
        if (candidate / ".git").exists():
            return candidate
    return here.parent


def parse_args() -> argparse.Namespace:
    """解析命令行参数。"""
    parser = argparse.ArgumentParser(
        description="短效代理 IP 批量提取工具（share.proxy.qg.net）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""\
示例:
  python src/gen_batch_ip.py --batches 3 --area all              # 不限地域（全国），最快
  python src/gen_batch_ip.py --batches 3 --area 杭州,上海,苏州   # 多城市组合
  python src/gen_batch_ip.py --batches 2 --batch-size 500        # 自定义每批数量
  python src/gen_batch_ip.py --batches 1 --area 330100           # 直接用地区编码
  python src/gen_batch_ip.py --list-areas                        # 查看支持的城市
""",
    )
    parser.add_argument(
        "--batches", "-b", type=int, default=1,
        help=f"生成批次数（默认 1；每批数量用 --batch-size 指定，默认 {BATCH_SIZE}）",
    )
    parser.add_argument(
        "--batch-size", "-s", type=int, default=BATCH_SIZE,
        help=f"每个批次的 IP 数量（默认 {BATCH_SIZE}）；大于单次请求量时"
             "会自动分多次请求凑满",
    )
    area_group = parser.add_mutually_exclusive_group()
    area_group.add_argument(
        "--area", "-a",
        help='按城市名筛选，多城市逗号分隔，如 "杭州,上海"；'
             "也可直接填地区编码如 330100；"
             "填 all/全部/不限/全国 表示不限地域（省略 --area 同效）",
    )
    area_group.add_argument(
        "--list-areas", action="store_true",
        help="列出支持的城市列表后退出",
    )
    parser.add_argument(
        "--area-ex", help='排除的城市/编码，多值逗号分隔，如 "440100,450000"',
    )
    parser.add_argument(
        "--isp", type=int, choices=[0, 1, 2, 3], default=0,
        help="运营商：0 不筛选 / 1 电信 / 2 移动 / 3 联通（默认 0）",
    )
    parser.add_argument(
        "--distinct", dest="distinct", action="store_true", default=True,
        help="去重提取，不返回已在使用的 IP（默认开启）",
    )
    parser.add_argument(
        "--no-distinct", dest="distinct", action="store_false",
        help="关闭去重提取",
    )
    parser.add_argument("--key", default=None,
                        help="产品 Key（默认从 .env 的 KEY 读取，再回退内置 Key）")
    parser.add_argument(
        "--per-request", type=int, default=PER_REQUEST,
        help=f"单次接口请求的 IP 数量（默认 {PER_REQUEST}，一次拿满整批；"
             f"调小会变慢，如无特殊需要保持默认）",
    )
    return parser.parse_args()


def resolve_area(value: str | None) -> str | None:
    """把城市名（可多个，逗号分隔）解析为地区编码；已是编码则原样保留。

    传入 ``all`` / ``全部`` / ``不限`` / ``全国`` / ``*`` 等关键字（或任一项
    含此类关键字）时，视为不限地域，返回 None。未识别的城市名会被忽略并提示。
    """
    if not value:
        return None
    parts: list[str] = []
    for token in value.split(","):
        token = token.strip()
        if not token:
            continue
        if token.lower() in ALL_AREA_KEYWORDS:
            return None  # 不限地域（全国）
        if token in AREA_MAP:
            parts.append(AREA_MAP[token])
        elif token.isdigit():
            parts.append(token)  # 直接当作地区编码
        else:
            print(
                f"⚠️  未识别的城市「{token}」，已忽略。"
                f"使用 --list-areas 查看支持的城市。",
                file=sys.stderr,
            )
    return ",".join(parts) if parts else None


# ============================== 接口请求 ==============================

def build_params(key: str, num: int, area: str | None, area_ex: str | None,
                 isp: int, distinct: bool) -> dict[str, str]:
    """构造接口请求参数。"""
    params: dict[str, str] = {"key": key, "num": str(num)}
    if area:
        params["area"] = area
    if area_ex:
        params["area_ex"] = area_ex
    if isp:
        params["isp"] = str(isp)
    if distinct:
        params["distinct"] = "true"
    return params


def fetch_once(params: dict[str, str], timeout: int = 15) -> tuple[str, list, str]:
    """发起一次接口请求。

    注意：接口的业务错误（如「资源不足」）以 **HTTP 4xx** 返回，但响应体仍是
    JSON（含 ``code`` 字段）。这里会读取 HTTPError 的响应体并解析为业务三元组，
    由上层按业务码处理；只有真正的网络层异常才在内部重试。
    """
    url = API_URL + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(
        url, headers={"User-Agent": "extract-ip-helper/0.1"}
    )
    last_err: Exception | None = None
    for _ in range(MAX_RETRY):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            return body.get("code", ""), body.get("data") or [], body.get("request_id", "")
        except urllib.error.HTTPError as err:
            # HTTP 4xx/5xx：尝试解析响应体中的业务错误码（接口的资源不足等错误走这里）
            try:
                body = json.loads(err.read().decode("utf-8"))
                return body.get("code", f"HTTP_{err.code}"), body.get("data") or [], \
                    body.get("request_id", "")
            except (ValueError, OSError):
                last_err = err
                time.sleep(RETRY_WAIT)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as err:
            last_err = err
            time.sleep(RETRY_WAIT)
    print(f"  ✗ 请求异常：{last_err}", file=sys.stderr)
    return "FAILED_OPERATION", [], ""


# ============================== 批次提取 ==============================

@dataclass
class BatchContext:
    """单个批次的共享上下文（地区、输出等）。"""
    area: str | None
    area_ex: str | None
    area_tag: str
    output_dir: Path
    timestamp: str
    total: int
    batch_size: int


def save_batch(servers: list[str], ctx: BatchContext, batch_no: int) -> Path:
    """把代理地址列表保存到文件，每行一个 ``http://ip:port``。"""
    ctx.output_dir.mkdir(parents=True, exist_ok=True)
    width = max(len(str(ctx.total)), 2)
    filename = f"ips_{ctx.area_tag}_batch_{batch_no:0{width}d}_{ctx.timestamp}.txt"
    path = ctx.output_dir / filename
    with path.open("w", encoding="utf-8") as f:
        for srv in servers:
            f.write(f"http://{srv}\n")
    return path


def extract_batch(args: argparse.Namespace, ctx: BatchContext, batch_no: int) -> dict:
    """提取并保存一批 IP，返回结果 dict。

    策略：每次请求尽量拿满整批（默认 ``per_request = batch_size``），
    因此正常情况下一次请求即可完成；资源不足时等待重试补足。
    """
    servers: list[str] = []
    target = ctx.batch_size
    retries = 0
    while len(servers) < target:
        num = min(args.per_request, target - len(servers))
        params = build_params(args.key, num, ctx.area, ctx.area_ex,
                              args.isp, args.distinct)
        code, data, rid = fetch_once(params)

        if code == "SUCCESS" and data:
            for item in data:
                srv = item.get("server")
                if srv and srv not in servers:  # 批次内去重，避免重复行
                    servers.append(srv)
            if len(servers) < target:  # 仍需补请求时，按频率限制间隔
                time.sleep(REQUEST_INTERVAL)
            retries = 0
            continue

        # 成功但无数据，按资源不足处理
        if code == "SUCCESS" and not data:
            code = "NO_RESOURCE_FOUND"

        if code in RETRYABLE_ERRORS:
            retries += 1
            if retries > MAX_RETRY:
                return {"batch_no": batch_no, "ok": False, "code": code,
                        "msg": f"{ERROR_MSG.get(code, code)}（已获取 {len(servers)} 个）"}
            time.sleep(RETRY_WAIT)
            continue

        # 致命 / 未知错误：本批失败
        fatal = code in FATAL_ERRORS
        return {"batch_no": batch_no, "ok": False, "code": code, "fatal": fatal,
                "msg": f"{code}: {ERROR_MSG.get(code, code)}（request_id={rid}）"}

    path = save_batch(servers, ctx, batch_no)
    return {"batch_no": batch_no, "ok": True, "count": len(servers), "path": path}


# ============================== 主流程 ==============================

def main() -> None:
    args = parse_args()

    # 仅列出支持的城市
    if args.list_areas:
        print("支持的城市列表（城市名 -> 地区编码）：")
        for name, code in AREA_MAP.items():
            print(f"  {name:<6} {code}")
        print("\n提示：")
        print("  · 不限地域（全国）：--area all（或省略 --area）")
        print("  · 多城市组合：--area 杭州,上海,苏州（推荐，池子大、速度快）")
        print("  · 也可直接使用任意 6 位地区编码作为 --area 参数。")
        return

    if args.batches < 1:
        print("错误：批次数必须 >= 1", file=sys.stderr)
        sys.exit(1)
    if args.batch_size < 1:
        print("错误：每批 IP 数量必须 >= 1", file=sys.stderr)
        sys.exit(1)

    # 加载 .env 配置（脚本目录优先，其次当前目录）；Key：命令行 > .env > 内置
    env = load_env(find_project_root() / ".env", Path.cwd() / ".env")
    args.key = args.key or env.get("PROXY_KEY") or env.get("KEY") or DEFAULT_KEY

    area = resolve_area(args.area)
    area_ex = resolve_area(args.area_ex)
    area_tag = (args.area or "all").replace(",", "-").replace(" ", "") or "all"
    if area is None:
        area_tag = "all"  # 不限地域时文件名统一用 all
    output_dir = find_project_root() / "ip_list"  # 输出到项目根下的 ip_list 目录
    timestamp = time.strftime("%Y%m%d")
    ctx = BatchContext(area, area_ex, area_tag, output_dir,
                       timestamp, args.batches, args.batch_size)

    workers = min(args.batches, MAX_WORKERS)
    area_display = "不限地域（全国）" if area is None else args.area
    print("=" * 56)
    print(f"  提取计划：{args.batches} 批 × {args.batch_size} 个/批"
          f"（{workers} 个批次并发）")
    effective = min(args.per_request, args.batch_size)
    req_count = (args.batch_size + effective - 1) // effective
    print(f"  单次请求量：{effective}"
          f"（每批约 {req_count} 次请求凑满 {args.batch_size} 个）")
    print(f"  筛选地区：{area_display}  （编码：{area or '不限'}）")
    if area_ex:
        print(f"  排除地区：{args.area_ex}  （编码：{area_ex}）")
    print(f"  运营商　：{ISP_NAMES[args.isp]}    去重：{'是' if args.distinct else '否'}")
    print(f"  输出目录：{output_dir.resolve()}")
    print("=" * 56)
    print("\n开始提取...\n")

    results: list[dict] = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        future_map = {
            pool.submit(extract_batch, args, ctx, b): b
            for b in range(1, args.batches + 1)
        }
        for fut in as_completed(future_map):
            result = fut.result()
            results.append(result)
            b = result["batch_no"]
            if result["ok"]:
                print(f"  ✓ 第 {b}/{args.batches} 批："
                      f"{result['count']} 个 IP -> {result['path'].name}")
            else:
                tag = "（致命错误，请检查 Key/余额）" if result.get("fatal") else ""
                print(f"  ✗ 第 {b}/{args.batches} 批失败：{result['msg']} {tag}",
                      file=sys.stderr)

    results.sort(key=lambda r: r["batch_no"])
    ok_count = sum(1 for r in results if r["ok"])
    has_fatal = any(r.get("fatal") for r in results)

    print("\n" + "=" * 56)
    print(f"完成：{ok_count}/{args.batches} 批成功，"
          f"位于 {output_dir.resolve()}")
    print("=" * 56)
    if has_fatal:
        print("\n检测到致命错误（Key 失效 / 余额不足 / 配额超限 等），"
              "请检查后重试。", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
