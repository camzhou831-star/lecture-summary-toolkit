#!/usr/bin/env python3
"""Parakeet 转写(可选的「英文快速转写」,transcribe.py 在 ASR_ENGINE=fast 且语言是英文时调用)。

为什么有它:没有独立显卡的电脑上,whisper large-v3-turbo 用 CPU 转写英文很慢;
NVIDIA parakeet-tdt-0.6b-v2(int8)在 CPU 上快很多(2026-12 实测:4 核 Windows 10 分钟英文 80 秒 vs whisper 954 秒;Mac CPU 22 秒 vs 126 秒),
英文讲课的准确率和 whisper 相当,自带标点和大小写。代价:只认英文,不支持术语表提示。所以只做可选项,默认仍是 whisper。
只给 Windows 用:Apple 芯片的 Mac 上 whisper 走 GPU,10 分钟英文 10 秒,比 Parakeet 用 CPU 还快。

程序:k2-fsa/sherpa-onnx(Apache-2.0)官方发布的静态版 sherpa-onnx-vad-with-offline-asr.exe,放在 工具/parakeet-bin/windows-x64/,
随代码一起更新(不放 vendor/:工作台自动更新不动 vendor/)。
模型:sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8(约 630 MB,CC-BY-4.0,首次使用时下载)和 silero_vad.onnx(切静音)。

程序在标准输出逐段打印 `开始秒 -- 结束秒: 文字`。VAD 切出来的段有时很长(讲师一口气讲 40 多秒),
这里按句末标点把长段拆成句子,时间按字数比例分,再写成 SRT / TXT。
"""
import os, re, subprocess

LINE = re.compile(r"^(\d+(?:\.\d+)?)\s*--\s*(\d+(?:\.\d+)?):\s*(.*)$")
SENT = re.compile(r"(?<=[.?!])\s+")
SPLIT_OVER = 12.0      # 超过这么多秒的段按句子拆
MAX_PIECE = 12.0       # 拆完一句最长这么多秒(句子太长时再按逗号拆)


def parse(stdout):
    """标准输出 → [(开始秒, 结束秒, 文字)];空段丢掉"""
    segs = []
    for line in stdout.splitlines():
        m = LINE.match(line.strip())
        if not m: continue
        text = m[3].strip()
        if not re.sub(r"[\s.,!?]", "", text): continue
        segs.append((float(m[1]), float(m[2]), text))
    return segs


def _pieces(text):
    out = []
    for s in SENT.split(text):
        s = s.strip()
        if s: out.append(s)
    return out


def split_long(segs, over=SPLIT_OVER, max_piece=MAX_PIECE):
    """长段按句子拆,时间按字数比例分;拆完还太长的句子按逗号再拆"""
    out = []
    for s, e, t in segs:
        if e - s <= over:
            out.append((s, e, t)); continue
        parts = _pieces(t)
        per = (e - s) / max(1, len(t))
        fine = []
        for p in parts:
            if len(p) * per > max_piece and ", " in p:
                bits = p.split(", ")
                fine += [b + "," for b in bits[:-1]] + [bits[-1]]
            else:
                fine.append(p)
        total = sum(len(p) for p in fine) or 1
        cur = s
        for p in fine:
            end = cur + (e - s) * len(p) / total
            out.append((round(cur, 3), round(end, 3), p))
            cur = end
    return out


def ts(sec):
    ms = round(sec * 1000)
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def to_srt(segs):
    return "".join(f"{i}\n{ts(s)} --> {ts(e)}\n{t}\n\n" for i, (s, e, t) in enumerate(segs, 1))


def transcribe(cli, model_dir, vad, wav_name, out, threads, cwd, log):
    """在 cwd 里转写 wav_name(相对文件名),写 out.srt / out.txt。
    model_dir、vad 是相对 cwd 的路径或绝对路径(Windows 中文路径的问题见 transcribe.py)。
    成功返回 True;程序崩溃、没有输出时返回 False(调用方改用 whisper)"""
    m = lambda f: os.path.join(model_dir, f)
    cmd = [cli, f"--silero-vad-model={vad}", f"--encoder={m('encoder.int8.onnx')}", f"--decoder={m('decoder.int8.onnx')}",
           f"--joiner={m('joiner.int8.onnx')}", f"--tokens={m('tokens.txt')}", "--model-type=nemo_transducer",
           f"--num-threads={threads}", wav_name]
    try:
        r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    except OSError as e:
        log(f"== Parakeet 启动不了({e})")
        return False
    if r.returncode != 0:
        tail = (r.stderr or "").strip().splitlines()[-3:]
        log(f"== Parakeet 退出码 {r.returncode}" + (": " + " / ".join(tail) if tail else ""))
        return False
    segs = split_long(parse(r.stdout))
    if not segs:
        log("== Parakeet 没转出文字")
        return False
    with open(out + ".srt", "w", encoding="utf-8") as f: f.write(to_srt(segs))
    with open(out + ".txt", "w", encoding="utf-8") as f: f.write("\n".join(t for _, _, t in segs) + "\n")
    log(f"== Parakeet 转写 {len(segs)} 句")
    return True
