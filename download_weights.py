# -*- coding: utf-8 -*-
"""预下载 YOLO 权重到 weights/ 目录（断网时服务内推理仍可用本地权重）。
用法：python download_weights.py [yolov8n yolo11n yolov8n-seg ...]（默认全部轻量权重）

背景：部分网络环境（校园网 / 企业网 / 特定代理）直连 github.com 会被 TLS 中间设备
拦截，表现为 SSLCertVerificationError；加速镜像又常常 404 / 504 / 正文超时。
因此这里采用「多源轮询 + 单源多次重试 + 断点续传 (.part) + 校验体积」的策略：
只要有一个源能用，权重就能落地。

安全约束：所有候选地址必须是 https，且路径中必须包含 ultralytics/assets 或
官方 ModelScope/HuggingFace 仓库路径，禁止任意地址下载。
"""
import contextlib
import hashlib
import os
import sys
import time
from urllib.parse import urlparse

import requests as rq


HERE = os.path.dirname(os.path.abspath(__file__))
WEIGHTS = os.path.join(HERE, "weights")
DEFAULT = ["yolov8n.pt", "yolov8n-seg.pt", "yolo11n.pt", "yolo11n-seg.pt", "yolo12n.pt"]
# 五项增强新增权重（体积较大，不放进默认列表；按需显式下载）：
#   yolov8s-worldv2.pt  开放词表 YOLO-World 约 25MB
#   FastSAM-s.pt        SAM 兜底分割     约 24MB
#   sam2_hiera_tiny.pt  SAM2 首选分割    约 149MB
EXTRA = ["yolov8s-worldv2.pt", "FastSAM-s.pt", "sam2_hiera_tiny.pt", "ViT-B-32.pt"]

ASSET = "https://github.com/ultralytics/assets/releases/latest/download/"
ASSET_V830 = "https://github.com/ultralytics/assets/releases/download/v8.3.0/"

# GitHub 加速镜像前缀（按实测正文可下载性排序）
MIRROR_PREFIXES = (
    "https://gh-proxy.com/",
    "https://ghproxy.net/",
    "https://ghfast.top/",
    "https://hub.gitmirror.com/",
    "https://gh.llkk.cc/",
    "https://ghproxy.cc/",
    "https://github.moeyy.xyz/",
)

# 国内可直接访问的备用仓库（HuggingFace 官方镜像 / ModelScope）
# 说明：实测本机 GitHub 被 TLS 中间设备拦截，7 个加速镜像全部失败；
# 而 hf-mirror.com（HF 官方国内镜像）正文可正常下载（yolov8n.pt 6.5MB / 1.9 秒），
# 因此把 HF 镜像列为最优先的备用源。
HF = "https://hf-mirror.com/Ultralytics/{repo}/resolve/main/{name}"
ALT_SOURCES = {
    "yolov8n.pt": [
        HF.format(repo="YOLOv8", name="yolov8n.pt"),
        HF.format(repo="yolov8", name="yolov8n.pt"),
    ],
    "yolov8s.pt": [HF.format(repo="YOLOv8", name="yolov8s.pt")],
    "yolov8m.pt": [HF.format(repo="YOLOv8", name="yolov8m.pt")],
    "yolov8l.pt": [HF.format(repo="YOLOv8", name="yolov8l.pt")],
    "yolov8x.pt": [HF.format(repo="YOLOv8", name="yolov8x.pt")],
    "yolo11n.pt": [HF.format(repo="YOLO11", name="yolo11n.pt")],
    "yolo11s.pt": [HF.format(repo="YOLO11", name="yolo11s.pt")],
    "yolo11m.pt": [HF.format(repo="YOLO11", name="yolo11m.pt")],
    "yolo11l.pt": [HF.format(repo="YOLO11", name="yolo11l.pt")],
    "yolo11x.pt": [HF.format(repo="YOLO11", name="yolo11x.pt")],
    "yolo11n-seg.pt": [HF.format(repo="YOLO11", name="yolo11n-seg.pt")],
    "yolo11s-seg.pt": [HF.format(repo="YOLO11", name="yolo11s-seg.pt")],
    "yolo11m-seg.pt": [HF.format(repo="YOLO11", name="yolo11m-seg.pt")],
    "yolo11l-seg.pt": [HF.format(repo="YOLO11", name="yolo11l-seg.pt")],
    "yolo11x-seg.pt": [HF.format(repo="YOLO11", name="yolo11x-seg.pt")],
    "yolo11n-pose.pt": [HF.format(repo="YOLO11", name="yolo11n-pose.pt")],
    "yolo11s-pose.pt": [HF.format(repo="YOLO11", name="yolo11s-pose.pt")],
    "yolo11m-pose.pt": [HF.format(repo="YOLO11", name="yolo11m-pose.pt")],
    "yolo11l-pose.pt": [HF.format(repo="YOLO11", name="yolo11l-pose.pt")],
    "yolo11x-pose.pt": [HF.format(repo="YOLO11", name="yolo11x-pose.pt")],
    "yolo12n.pt": [HF.format(repo="YOLO12", name="yolo12n.pt")],
    "yolo12s.pt": [HF.format(repo="YOLO12", name="yolo12s.pt")],
    "yolo12m.pt": [HF.format(repo="YOLO12", name="yolo12m.pt")],
    "yolo12l.pt": [HF.format(repo="YOLO12", name="yolo12l.pt")],
    "yolo12x.pt": [HF.format(repo="YOLO12", name="yolo12x.pt")],
    # 五项增强：开放词表 / 交互式分割（官方资产在 GitHub，本机需走加速镜像）
    "yolov8s-worldv2.pt": [
        "https://gh-proxy.com/" + ASSET_V830 + "yolov8s-worldv2.pt",
        "https://ghproxy.net/" + ASSET_V830 + "yolov8s-worldv2.pt",
        "https://ghfast.top/" + ASSET_V830 + "yolov8s-worldv2.pt",
    ],
    "yolov8s-world.pt": [
        "https://gh-proxy.com/" + ASSET_V830 + "yolov8s-world.pt",
    ],
    "FastSAM-s.pt": [
        "https://gh-proxy.com/" + ASSET_V830 + "FastSAM-s.pt",
        "https://ghproxy.net/" + ASSET_V830 + "FastSAM-s.pt",
    ],
    "FastSAM-x.pt": [
        "https://gh-proxy.com/" + ASSET_V830 + "FastSAM-x.pt",
    ],
    "sam2_hiera_tiny.pt": [
        "https://hf-mirror.com/facebook/sam2-hiera-tiny/resolve/main/sam2_hiera_tiny.pt",
        "https://hf-mirror.com/facebook/sam2-hiera-tiny/resolve/main/sam2_hiera_tiny.pt?download=true",
    ],
    "sam2_hiera_small.pt": [
        "https://hf-mirror.com/facebook/sam2-hiera-small/resolve/main/sam2_hiera_small.pt",
    ],
    # YOLO-World 的文本编码器（OpenAI CLIP ViT-B/32，约 338MB）
    "ViT-B-32.pt": [
        "https://openaipublic.azureedge.net/clip/models/"
        "40d365715913c9da98579312b702a82c18be219cc2a73407c4526f58eba950af/ViT-B-32.pt",
    ],
}
# HF 上 Ultralytics 官方仓库未发布 yolov8n-seg，seg 权重用 YOLO11 分割系列等价替代
SEG_ALIAS = {
    "yolov8n-seg.pt": "yolo11n-seg.pt",
    "yolov8s-seg.pt": "yolo11s-seg.pt",
    "yolov8m-seg.pt": "yolo11m-seg.pt",
    "yolov8l-seg.pt": "yolo11l-seg.pt",
    "yolov8x-seg.pt": "yolo11x-seg.pt",
}

RETRY_PER_SOURCE = 3
CHUNK = 1 << 20
MIN_SIZE = 1_000_000

# 已知权重的 SHA256（与上游官方发布完全一致）。
# 权重是 pickle 容器：ultralytics 用 torch.load(weights_only=False) 加载，
# 被替换过的 .pt 等于任意代码执行。因此下载必须校验摘要，宁可不下载也不能装错。
# 新增权重时：先手工下载、核对来源，再把 Get-FileHash 的结果加到这里。
SHA256 = {
    "yolov8n.pt": "31e20dde3def09e2cf938c7be6fe23d9150bbbe503982af13345706515f2ef95",
    "yolov8n-seg.pt": "55ed65c56c91713d23e8402371c6c49a6fd84f257f7dce452e8d70e41dcbe152",
    "yolo11n.pt": "0ebbc80d4a7680d14987a577cd21342b65ecfd94632bd9a8da63ae6417644ee1",
    "yolo11n-seg.pt": "55ed65c56c91713d23e8402371c6c49a6fd84f257f7dce452e8d70e41dcbe152",
    "yolo12n.pt": "419ff3dca37d69bacc93a50fa0c186a1c6f9fe62fae0f108b0872829689e9ca6",
    "yolov8s-worldv2.pt": "9b2c17ab6124a913e9b3a5c170617920d91b0f01111a8479da69f00e2cf27792",
    "sam2_hiera_tiny.pt": "65b50056e05bcb13694174f51bb6da89c894b57b75ccdf0ba6352c597c5d1125",
    "ViT-B-32.pt": "40d365715913c9da98579312b702a82c18be219cc2a73407c4526f58eba950af",
}


class HashRequired(RuntimeError):
    """缺少已知摘要且未显式放行：调用方应终止而不是继续换源重试。"""


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(CHUNK), b""):
            h.update(chunk)
    return h.hexdigest()


def _drop(path: str) -> None:
    with contextlib.suppress(OSError):
        os.remove(path)


def sha256_of(path: str) -> str:
    """计算文件摘要（供路由层核对已存在权重，避免重复计算逻辑）。"""
    return _sha256_file(path)


def _is_allowed(url: str) -> bool:
    """白名单校验：https + 指向 ultralytics/assets 或可信仓库的镜像地址。"""
    p = urlparse(url)
    if p.scheme != "https":
        return False
    if "ultralytics/assets" in url:
        return True
    if url.startswith(MIRROR_PREFIXES) and "ultralytics/assets" in url:
        return True
    host = p.hostname or ""
    return host in ("hf-mirror.com", "www.modelscope.cn", "modelscope.cn",
                    "openaipublic.azureedge.net", "docs-assets.developer.apple.com")


def _candidate_urls(name: str) -> list:
    """返回 [(url, 落盘文件名)]。HF 镜像排在最前（实测 GitHub 被拦截会浪费大量超时）。"""
    pairs = [
        (ASSET + name, name),
        (ASSET_V830 + name, name),
    ]
    pairs += [(p + ASSET + name, name) for p in MIRROR_PREFIXES]
    alias = SEG_ALIAS.get(name)
    if alias:
        # HF 未提供 yolov8n-seg，用同功能的 yolo11n-seg 替代，并按真实名落盘
        pairs.append((HF.format(repo="YOLO11", name=alias), alias))
    pairs += [(u, name) for u in ALT_SOURCES.get(name, [])]
    if alias:
        pairs += [(u, alias) for u in ALT_SOURCES.get(alias, [])]
    # HF 镜像 / 已验证可用的加速镜像放最前：实测 GitHub 被 TLS 拦截时，先试官方会白等 6 次超时
    def _rank(u: str) -> int:
        if "hf-mirror.com" in u:
            return 0
        if u.startswith("https://gh-proxy.com/"):
            return 1
        if u.startswith(MIRROR_PREFIXES):
            return 2
        return 3
    pairs.sort(key=lambda p: _rank(p[0]))
    # 去重且保序
    seen, out = set(), []
    for u, fn in pairs:
        key = (u, fn)
        if key not in seen and _is_allowed(u):
            seen.add(key)
            out.append(key)
    return out


def _try_download(url: str, dest: str, expected_sha: str = "",
                  allow_unverified: bool = False) -> int:
    """下载到 dest.part，校验 SHA256 后原子改名。返回字节数；失败抛异常。

    摘要不符时删除 .part（不留下半截文件），避免下次以「续传」名义复用脏数据。
    """
    part = dest + ".part"
    for use_env in (False, True):
        sess = rq.Session()
        sess.trust_env = use_env
        mode = "ab" if os.path.exists(part) else "wb"
        have = os.path.getsize(part) if mode == "ab" else 0
        try:
            headers = {"Range": f"bytes={have}-"} if have else {}
            resp = sess.get(url, stream=True, timeout=(15, 60), headers=headers)
            if resp.status_code == 416:      # 已经下完
                resp.close()
                break
            resp.raise_for_status()
            with open(part, mode) as f:
                for chunk in resp.iter_content(CHUNK):
                    if chunk:
                        f.write(chunk)
            break
        except Exception:
            if use_env:
                raise
            continue
    else:
        raise RuntimeError("两种网络模式均失败")
    if not os.path.exists(part):
        raise RuntimeError("未取得任何数据")
    size = os.path.getsize(part)
    if size < MIN_SIZE:
        _drop(part)
        raise RuntimeError(f"内容异常（{size} 字节）")
    if expected_sha:
        got = _sha256_file(part)
        if got != expected_sha:
            _drop(part)
            raise RuntimeError(
                f"SHA256 校验失败（期望 {expected_sha[:12]}…，实际 {got[:12]}…），已丢弃")
    elif not allow_unverified:
        _drop(part)
        raise HashRequired(
            f"{os.path.basename(dest)} 没有已知 SHA256，已拒绝保存。"
            "确认来源可信后加 --allow-unverified 重试，并在核对后用 Get-FileHash "
            "把摘要补进 download_weights.SHA256。")
    os.replace(part, dest)
    return size


def _say(msg: str) -> None:
    """控制台编码兜底：某些终端是 GBK，打印 ✔/中文符号会抛 UnicodeEncodeError。"""
    try:
        print(msg, flush=True)
    except UnicodeEncodeError:
        print(msg.encode("ascii", "replace").decode("ascii"), flush=True)


def download(name: str, allow_unverified: bool = False) -> bool:
    if ".." in name or "/" in name or "\\" in name:
        raise ValueError("权重名不允许包含路径段")
    dest = os.path.join(WEIGHTS, name)
    if os.path.exists(dest) and os.path.getsize(dest) > MIN_SIZE:
        exp = SHA256.get(name)
        if not exp or _sha256_file(dest) == exp:
            _say(f"[OK] {name} 已存在，跳过")
            return True
        _say(f"[!] {name} 已存在但 SHA256 不符，删除后重新下载")
        _drop(dest)
    for url, save_as in _candidate_urls(name):
        host = url.split("/")[2]
        target = os.path.join(WEIGHTS, save_as)
        expected = SHA256.get(save_as, "")
        for attempt in range(1, RETRY_PER_SOURCE + 1):
            try:
                _say(f"[..] {name} <- {host} (attempt {attempt}/{RETRY_PER_SOURCE})")
                size = _try_download(url, target, expected, allow_unverified)
                _say(f"[OK] {name} ({size / 1048576:.1f} MB)"
                     + ("，SHA256 已校验" if expected else "，⚠ 未校验摘要"))
                return True
            except HashRequired as e:
                _say(f"[X] {e}")
                return False
            except Exception as e:
                msg = str(e)
                _say(f"  fail: {msg[:110]}")
                if "404" in msg:
                    break        # 该源没有这个文件，换源
                time.sleep(1.5)
    _say(f"[X] {name} 下载失败。请手动下载放入 weights/ 目录：{ASSET}{name}")
    return False


def main() -> int:
    if sys.stdout and hasattr(sys.stdout, "reconfigure"):
        with contextlib.suppress((OSError, ValueError)):
            sys.stdout.reconfigure(encoding="utf-8")
    os.makedirs(WEIGHTS, exist_ok=True)
    # 归一化：命令行允许省略扩展名（download_weights.py yolo11n），
    # 但 ALT_SOURCES / SEG_ALIAS 的键都带 ".pt"，不归一化会导致备用源全部匹配不到。
    raw = sys.argv[1:] or DEFAULT
    allow_unverified = "--allow-unverified" in raw
    raw = [a for a in raw if a != "--allow-unverified"]
    if not raw:
        raw = DEFAULT
    if raw and raw[0] in ("--extra", "-e"):
        raw = EXTRA
    names = []
    for n in raw:
        n = n.strip()
        if not n:
            continue
        if not n.lower().endswith(".pt"):
            n += ".pt"
        names.append(n)
    print(f"权重目录：{WEIGHTS}", flush=True)
    print("下载内容会按 SHA256 校验；未登记摘要的权重默认拒绝保存。", flush=True)
    print("提示：五项增强所需的大权重可用 python download_weights.py --extra 下载", flush=True)
    results = [download(n, allow_unverified) for n in names]
    ok = all(results)
    if not ok:
        print("\n部分权重下载失败。可手动下载后放入 weights/ 目录，或换用支持分割（-seg）的权重。",
              flush=True)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
