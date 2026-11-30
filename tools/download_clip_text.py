# -*- coding: utf-8 -*-
"""下载 YOLO-World 的文本编码器权重（OpenAI CLIP ViT-B/32，约 338MB）到 weights/。

为什么单独写：ultralytics 调 clip.load() 默认下载到 ~/.cache/clip，且不支持断点续传；
这里改成「多源 + Range 断点续传 + 体积校验」，落盘位置与其它模型一致（WEIGHTS_ROOT）。
用法：python tools/download_clip_text.py
"""
import os
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEIGHTS = os.path.join(HERE, "weights")
NAME = "ViT-B-32.pt"
URLS = [
    "https://openaipublic.azureedge.net/clip/models/"
    "40d365715913c9da98579312b702a82c18be219cc2a73407c4526f58eba950af/ViT-B-32.pt",
]
EXPECT = 353976522
CHUNK = 1 << 20


def _say(msg):
    try:
        print(msg, flush=True)
    except UnicodeEncodeError:
        print(msg.encode("ascii", "replace").decode("ascii"), flush=True)


def download_once(url, dest):
    part = dest + ".part"
    for attempt in range(1, 21):
        have = os.path.getsize(part) if os.path.exists(part) else 0
        if have >= EXPECT:
            break
        headers = {"User-Agent": "Mozilla/5.0"}
        if have:
            headers["Range"] = f"bytes={have}-"
        try:
            req = urllib.request.Request(url, headers=headers)
            t0 = time.time()
            with urllib.request.urlopen(req, timeout=60) as r:
                mode = "ab" if have and r.status == 206 else "wb"
                if mode == "wb":
                    have = 0
                with open(part, mode) as f:
                    while True:
                        buf = r.read(CHUNK)
                        if not buf:
                            break
                        f.write(buf)
                        have += len(buf)
                        if have % (16 * CHUNK) < CHUNK:
                            _say(f"  {have / 1048576:.1f} MB / {EXPECT / 1048576:.1f} MB"
                                 f"  ({have / max(0.001, time.time() - t0) / 1048576:.2f} MB/s)")
            if os.path.getsize(part) >= EXPECT:
                break
        except Exception as e:  # noqa: BLE001
            _say(f"  第 {attempt} 次中断：{type(e).__name__} {str(e)[:80]}")
            time.sleep(2)
    if not os.path.exists(part) or os.path.getsize(part) < EXPECT:
        raise RuntimeError("下载未完成：%s" % (os.path.getsize(part) if os.path.exists(part) else 0))
    os.replace(part, dest)


def main():
    os.makedirs(WEIGHTS, exist_ok=True)
    dest = os.path.join(WEIGHTS, NAME)
    if os.path.isfile(dest) and os.path.getsize(dest) >= EXPECT:
        _say(f"[OK] 已存在：{dest}")
        return 0
    for url in URLS:
        try:
            _say(f"[..] 下载 {url}")
            download_once(url, dest)
            _say(f"[OK] {dest} ({os.path.getsize(dest) / 1048576:.1f} MB)")
            return 0
        except Exception as e:  # noqa: BLE001
            _say(f"[X] 源失败：{e}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
