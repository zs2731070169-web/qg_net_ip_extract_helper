# qg-net-extract-ip-helper

![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)

短效代理 IP 批量提取工具，基于 `share.proxy.qg.net` 的 `/get` 接口（按量提取模式）。

按批次提取代理 IP（每批数量可通过 `--batch-size` 自定义，默认 200），每批独立保存为一个文件，每个代理地址自动加上 `http://` 前缀。仅依赖 Python 标准库。

## 环境要求

- Python >= 3.13
- 使用 conda 管理环境

```bash
conda env create -f environment.yml    # 创建环境（首次）
conda activate extract-ip-helper        # 激活环境（每次新开终端）
```

## 项目结构

```
extract_ip_helper/
├── environment.yml      # conda 环境定义（Python 3.13，零第三方依赖）
├── README.md
├── .env                 # 可选：账密/Key 配置（自行创建，已被 .gitignore 忽略）
├── src/
│   ├── gen_batch_ip.py  # 代理 IP 批量提取
│   └── whitelist.py     # 白名单 IP 自动添加
└── ip_list/             # 运行 gen_batch_ip.py 后自动创建
    └── ips_*.txt        # 每批一个文件，输出到此目录
```

- `gen_batch_ip.py` / `whitelist.py` 通过项目根的 `.git` 自动定位目录，因此 txt 和 `.env` 都作用于项目根，与脚本放在 `src/` 无关。
- `.env` 非必需：白名单模式下 Key 用内置值即可；仅在需要自定义 Key 或账密时创建。

## 快速开始

```bash
# 不限地域（全国全部），最快，3 批共 600 个
python src/gen_batch_ip.py --batches 3 --area all

# 多城市组合（既要具体地区又要快）
python src/gen_batch_ip.py --batches 3 --area 杭州,上海,苏州

# 自定义每批数量：3 批 × 每批 500 个 = 1500 个（每批自动分多次凑满）
python src/gen_batch_ip.py --batches 3 --batch-size 500 --area all

# 短写法：-b 批次数  -s 每批数量  -a 地区
python src/gen_batch_ip.py -b 5 -s 100 -a all

# 仅电信 / 排除某地区
python src/gen_batch_ip.py --batches 2 --area 杭州,上海 --isp 1
python src/gen_batch_ip.py --batches 2 --area all --area-ex 广州,深圳

# 直接使用地区编码
python src/gen_batch_ip.py --batches 1 --area 330100

# 查看支持的城市列表
python src/gen_batch_ip.py --list-areas
```

生成的文件位于脚本所在目录（项目根目录），命名形如：

```
ips_all_batch01_20260622_153000.txt              # --area all（不限地域用 all）
ips_杭州_batch01_20260622_153000.txt             # --area 杭州
ips_杭州_batch02_20260622_153001.txt
ips_杭州-上海-苏州_batch01_20260622_153000.txt   # 多城市用 - 连接
```

文件内容示例（每行一个，带 `http://` 前缀）：

```
http://123.54.55.24:59419
http://118.112.33.10:22012
...
```

## 参数说明

| 参数 | 说明 | 默认值 |
| --- | --- | --- |
| `--batches, -b` | 生成批次数 | `1` |
| `--batch-size, -s` | 每个批次的 IP 数量（大于单次请求量会自动分多次凑满） | `200` |
| `--area, -a` | 筛选地区，城市名（杭州、上海等）或地区编码，多值逗号分隔 | 不筛选 |
| `--list-areas` | 列出支持的城市列表后退出 | — |
| `--area-ex` | 排除的地区（城市名或编码），多值逗号分隔 | 不排除 |
| `--isp` | 运营商：0 不筛选 / 1 电信 / 2 移动 / 3 联通 | `0` |
| `--distinct` / `--no-distinct` | 是否去重提取（不返回已在使用的 IP） | 开启去重 |
| `--key` | 产品 Key | 内置 Key |
| `--per-request` | 单次接口请求的 IP 数量（默认一次拿满整批，一般无需修改） | `200` |

> 生成的 txt **保存到项目根的 `ip_list/` 目录**（自动创建），不可更改。

## 白名单鉴权（重要）

qg.net 短效代理**只支持 IP 白名单鉴权**（不支持账密连接）。使用前必须把出口 IP 加入白名单，否则代理连接一律返回 407。

**常见坑：出口 IP 动态漂移**——如果机器出口 IP 经常变（运营商 NAT、多线路负载均衡），白名单要覆盖所有可能出现的 IP，否则又会出现「只有 1 个连通」。可用 `whitelist.py` 查看当前出口 IP。

### 一键加白名单（whitelist.py）

自动检测当前出口 IP 并加入白名单：

```bash
python src/whitelist.py                       # 自动检测当前出口 IP 并添加
python src/whitelist.py --ip 1.2.3.4          # 手动指定 IP
python src/whitelist.py --ip 1.1.1.1,2.2.2.2  # 多个 IP
```

代理突然不能用了（407），先跑一遍 `whitelist.py` 多半就好。漂移范围大时，把多个候选 IP 一起加：`--ip 1.1.1.1,2.2.2.2,3.3.3.3`。

### 完整使用流程

```bash
python src/whitelist.py                       # 1. 加白名单（首次 / IP 变化后）
python src/gen_batch_ip.py --batches 3 --area all     # 2. 提取 IP（有效期短，提取后立即用）
```

## 说明

- 接口单次请求即可返回 200 个 IP，因此每批默认**一次请求拿满**，多批次**并发**提取——3 批通常 1 秒左右完成。
- 接口频率限制 60 次/分钟。正常使用（批次数不多）不会触发；如生成大量批次遇到限流，脚本会自动等待重试。
- 默认开启去重提取（`distinct=true`），避免提取到已在使用的 IP，多批次之间也不易重复。
- 接口的业务错误（如「资源不足」）以 **HTTP 4xx** 返回，响应体仍是带 `code` 的 JSON，脚本已正确解析处理。
- `--batch-size` 大于 200 时会自动拆成多次请求凑满；单批过大（如数千）受 60 次/分钟限制可能触发限流，建议单批不超过一两千。

## 常见问题

**Q: 想要特定城市的 IP，又要快？**

单个城市 + 去重的可用 IP 往往很少（例如杭州去重后仅个位数），无法凑满 200 个，会反复触发「资源不足」。**用多城市组合扩大候选池**即可：

```bash
python src/gen_batch_ip.py --batches 3 --area 杭州,上海,苏州,南京,无锡,宁波,常州,嘉兴
```

长三角 8 城约 1.6 秒即可拿满 200 个，且 IP 都来自这些城市。

**Q: 不需要限定地区（全国全部）？**

用 `--area all`（或省略 `--area`；`全部`/`不限`/`全国` 同义）从全国池子提取，最快（200 个约 1 秒）：

```bash
python src/gen_batch_ip.py --batches 3 --area all
```

**Q: 提取很慢 / 一直报「资源不足」？**

- 检查是否只指定了**单个城市**且开了去重——池子太小，换多城市或全国。
- 检查 `--per-request` 是否被调得过小（默认 200 一次拿满，无需修改）。
- 返回结果中的 `server` 字段才是代理地址，脚本据此拼接 `http://` 前缀。
- 遇到「资源不足 / 限流」会自动等待重试；遇到「Key 失效 / 余额不足 / 配额超限」等致命错误会立即终止。

## License

本项目基于 [MIT License](LICENSE) 开源，版权所有 © 2026 zs2731070169-web。
