#!/usr/bin/env python3
"""SenseVoice.cpp 转写(可选的「中文快速转写」,transcribe.py 在 ASR_ENGINE=sensevoice 且语言是中文 / 粤语时调用)。

为什么有它:没有独立显卡的电脑(多数 Windows 笔记本)上,whisper large-v3-turbo 用 CPU 转写很慢;
SenseVoice-Small 在 CPU 上快 5–16 倍(2026-12 实测:4 核 Windows 11 分钟中文 101 秒 vs 1655 秒;Mac CPU 16 分钟中文 39 秒 vs 193 秒),口语中文准确率和 whisper 相当。
代价:夹在中文里的英文词更容易写错(Gemini → 煎面蛋),不支持术语表提示。所以只做可选项,默认仍是 whisper。

程序:lovemefan/SenseVoice.cpp(MIT),本仓库 CI 用固定提交静态编译成单个可执行文件
(ci/sensevoice-build 分支的 .github/workflows/sensevoice-build.yml),放在 工具/sensevoice-bin/<平台>/,随代码一起更新(不放 vendor/:工作台自动更新不动 vendor/)。
模型:sense-voice-small-q8_0.gguf(约 280 MB,首次使用时下载,连不上 huggingface.co 时换国内镜像)。

sense-voice-main 只在标准输出逐段打印 `[开始秒-结束秒] 文字`(-osrt 参数能解析但没实现),这里自己拼成 SRT / TXT。
它自带 VAD,切出来的段很碎(常见 1–2 秒),相邻的短段按停顿合并成一句。
"""
import os, re, subprocess

LINE = re.compile(r"^\[(\d+(?:\.\d+)?)-(\d+(?:\.\d+)?)\]\s*(.*)$")
TAG = re.compile(r"<\|[^|]*\|>")
MERGE_GAP = 0.5        # 两段之间停顿不到这么多秒就并成一句
MERGE_MAX = 12.0       # 并完一句最长这么多秒


def parse(stdout):
    """标准输出 → [(开始秒, 结束秒, 文字)];空段、只有标点的段丢掉"""
    segs = []
    for line in stdout.splitlines():
        m = LINE.match(line.strip())
        if not m: continue
        text = TAG.sub("", m[3]).strip()
        if not re.sub(r"[\s。，、！？.,!?]", "", text): continue
        segs.append((float(m[1]), float(m[2]), text))
    return segs


def merge(segs, gap=MERGE_GAP, max_len=MERGE_MAX):
    out = []
    for s, e, t in segs:
        if out and s - out[-1][1] < gap and e - out[-1][0] <= max_len:
            ps, _, pt = out[-1]
            if pt.endswith("。"):          # 它给每个碎段都加句号;停顿这么短多半是一句话没说完
                pt = pt[:-1] + "，"
            out[-1] = (ps, e, pt + ("" if pt.endswith(("，", "？", "！", ",")) else "，") + t)
        else:
            out.append((s, e, t))
    return out


def ts(sec):
    ms = round(sec * 1000)
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def to_srt(segs):
    return "".join(f"{i}\n{ts(s)} --> {ts(e)}\n{t}\n\n" for i, (s, e, t) in enumerate(segs, 1))


def transcribe(cli, model_arg, wav_name, out, lang, threads, cwd, log, gpu=True):
    """在 cwd 里转写 wav_name(相对文件名,Windows 中文路径的问题见 transcribe.py),写 out.srt / out.txt。
    成功返回 True;程序崩溃、没有输出时返回 False(调用方改用 whisper)"""
    def run(*extra):
        cmd = [cli, "-m", model_arg, "-f", wav_name, "-l", "yue" if lang == "yue" else "zh", "-itn", "-t", threads, "-np", *extra]
        try:
            r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        except OSError as e:
            log(f"== SenseVoice 启动不了({e})")
            return None
        if r.returncode != 0:
            tail = (r.stderr or "").strip().splitlines()[-3:]
            log(f"== SenseVoice 退出码 {r.returncode}" + (": " + " / ".join(tail) if tail else ""))
            return None
        return parse(r.stdout)
    segs = run() if gpu else None
    if not segs:
        if gpu: log("== SenseVoice 用 GPU 没转出来,改用 CPU(-ng)再试...")
        segs = run("-ng")
    if not segs:
        return False
    segs = merge(segs)
    with open(out + ".srt", "w", encoding="utf-8") as f: f.write(to_srt(segs))
    with open(out + ".txt", "w", encoding="utf-8") as f: f.write("\n".join(t for _, _, t in segs) + "\n")
    log(f"== SenseVoice 转写 {len(segs)} 句")
    return True
