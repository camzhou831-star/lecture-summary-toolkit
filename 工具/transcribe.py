#!/usr/bin/env python3
"""ffmpeg 抽音频 + whisper.cpp 转写(Windows 版;macOS / Linux 仍用 transcribe.sh。两份实现参数与产物一致,改一边要同步改另一边)
用法: transcribe.py <视频或音频文件> [语言码,默认 auto]
输出: 与输入文件同目录的 <文件名>.srt 和 <文件名>.txt(stdout 打印这两个路径,过程信息走 stderr)
环境变量: WHISPER_MODEL(默认 large-v3-turbo) WHISPER_MODEL_DIR  NO_VAD=1 关闭静音检测  GLOSSARY=<文件> 指定术语表  NO_GPU=1 强制 CPU
          OUT_BASE=<不带扩展名的输出路径> 让 srt/txt 用别的名字(双路录像时从另一路取声音,但产物仍归主文件名)
          WHISPER_THREADS 线程数(默认 min(8, CPU 核数))
          ASR_ENGINE=fast       快速转写:中文 / 粤语用 SenseVoice(见 sensevoice.py),英文用 Parakeet(见 parakeet.py);
                                没有程序或失败时自动用 whisper。旧值 sensevoice 等同 fast
          WHISPER_CHUNK_SEC 长课分段转写每段秒数(默认 1800)  NO_CHUNK=1 不分段  FORCE_CHUNK=1 非 Windows 也先分段(测试用)
长课分段: Windows 上超过 45 分钟的课直接每 30 分钟一段转写再拼回;其它系统整段失败后才分段(整段一次读进内存,内存小的电脑会中止)
失败回退: GPU 崩溃(如 Metal 在 agent 沙箱内、Windows GPU 版遇到驱动太旧或不支持的显卡)→ 自动用 --no-gpu 重试 → 再失败用基础参数重试 → Windows 上最后换 CPU 版 whisper.cpp
Windows: whisper.cpp 按系统代码页读文件名,所以音频和输出都放在临时目录,模型路径换成 8.3 短路径
"""
import math, os, re, shutil, subprocess, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import deps
TOOLS = os.path.dirname(os.path.abspath(__file__))

def glossary_for(name, course_root):
    """按文件名开头的课程号(如 DEMO1001)找术语表:先 <COURSE_ROOT>/glossary/,再 工具/glossary/(兼容旧布局)"""
    m = re.match(r"[A-Z]{4}[0-9]{4}", os.path.basename(name))
    if not m: return None
    for g in (os.path.join(course_root, "glossary", m[0] + ".txt"), os.path.join(TOOLS, "glossary", m[0] + ".txt")):
        if os.path.isfile(g): return g
    return None

LEAD = {"en": "Welcome back, everyone. Today we will continue with the lecture.",
        "zh": "以下是一节课程录音的转写，使用简体中文和标点符号。"}
def lead_prompt(prompt, lang):
    """提示语里没有一句带标点的话时,按语言补一句开头:whisper 照提示语的风格输出,没有标点的提示(或没有提示)时,
    偶尔会整篇不带标点和大小写(第一段没写标点,后面就一直不写;Metal / Vulkan / CPU 都遇到过)"""
    lead = LEAD.get(lang)
    if lead and not re.search(r"[.?!。？！]", prompt): prompt = f"{lead} {prompt}"
    return prompt.rstrip()

def log(msg): print(msg, file=sys.stderr, flush=True)

CHUNK_SEC = int(os.environ.get("WHISPER_CHUNK_SEC") or 1800)   # 长课分段转写每段秒数;超过 1.5 段才分

def hms(sec):
    sec = int(sec); return f"{sec // 3600:02d}:{sec // 60 % 60:02d}:{sec % 60:02d}"

def read(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f: return f.read()
    except OSError: return ""

def silences(ffmpeg_log):
    """silencedetect 输出 → [(静音开始秒, 静音结束秒)]"""
    st = [float(x) for x in re.findall(r"silence_start: (-?[\d.]+)", ffmpeg_log)]
    en = [float(x) for x in re.findall(r"silence_end: (-?[\d.]+)", ffmpeg_log)]
    return list(zip(st, en))

def cut_points(total, chunk, sil, window=90):
    """每段起点:目标是 chunk 的整数倍,在前后 window 秒内找最近一段静音的中点下刀;找不到就按目标切"""
    starts, target, window = [0.0], float(chunk), min(window, chunk * 0.25)
    while target < total - chunk * 0.5:                  # 最后不足半段的并进上一段
        near = [(a + b) / 2 for a, b in sil if abs((a + b) / 2 - target) <= window and (a + b) / 2 > starts[-1] + chunk * 0.5]
        cut = min(near, key=lambda x: abs(x - target)) if near else target
        starts.append(round(cut, 3))
        target = cut + chunk
    return starts

_SRT_TIME = re.compile(r"(\d+):(\d+):(\d+),(\d+)")
def merge_srt(parts):
    """[(起点秒, 这一段的 SRT 文本)] → 时间戳平移到整节课、序号重排后的一份 SRT"""
    def secs(ts):
        m = _SRT_TIME.match(ts); return ((int(m[1]) * 60 + int(m[2])) * 60 + int(m[3])) + int(m[4]) / 1000
    def shift(m, off):
        ms = ((int(m[1]) * 60 + int(m[2])) * 60 + int(m[3])) * 1000 + int(m[4]) + round(off * 1000)
        return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"
    blocks = []
    for k, (off, text) in enumerate(parts):
        limit = parts[k + 1][0] if k + 1 < len(parts) else None          # 段尾的字幕不越过下一段起点
        for b in re.split(r"\n\s*\n", text.replace("\r\n", "\n").strip()):
            lines = b.strip().split("\n")
            i = next((k for k, l in enumerate(lines) if "-->" in l), None)
            if i is None or not any(l.strip() for l in lines[i + 1:]): continue
            t = _SRT_TIME.sub(lambda m: shift(m, off), lines[i])
            if limit is not None:
                a, b = (x.strip() for x in t.split("-->"))
                if secs(b) > limit: t = f"{a} --> {shift(_SRT_TIME.match('00:00:00,000'), max(limit, secs(a)))}"
            blocks.append(t + "\n" + "\n".join(lines[i + 1:]))
    return "".join(f"{n}\n{b}\n\n" for n, b in enumerate(blocks, 1))

# Windows 进程崩溃时的退出码(NTSTATUS),日志里翻成人话
EXIT_HINTS = {0xC0000005: "(0xC0000005 访问冲突:程序读写了非法内存)",
              0xC000001D: "(0xC000001D 非法指令:CPU 不支持程序用到的加速指令)",
              0xC0000409: "(0xC0000409 程序自己中止:常见于内存不够分配失败,或 whisper 内部检查没通过)",
              0xC0000135: "(0xC0000135 缺少 DLL:安装不完整或缺 VC++ 运行库)",
              3: "(3:whisper 读不了模型文件,见上面 whisper 自己的报错)"}

def main():
    if len(sys.argv) < 2: sys.exit("用法: transcribe.py <视频或音频文件> [语言码]")
    inp, lang = sys.argv[1], (sys.argv[2] if len(sys.argv) > 2 else "auto")
    if not os.path.isfile(inp): sys.exit(f"错误: 找不到文件 {inp}")
    env = os.environ
    model_name = env.get("WHISPER_MODEL", "large-v3-turbo")
    whisper = deps.find("whisper-cli")
    if not whisper: sys.exit(f"错误: 找不到 whisper-cli;安装: {deps.how('whisper-cli')}")
    mode_cli, mode_args, mode_env = deps.mode_args() if deps.WINDOWS else (None, [], {})   # lsk setup 自检选出的 GPU 设置
    if mode_cli and os.path.isfile(mode_cli): whisper = mode_cli
    ffmpeg, ffprobe = deps.exe("ffmpeg"), deps.exe("ffprobe")
    model = deps.ensure_model(model_name)

    vad = deps.ensure_vad() if env.get("NO_VAD", "0") != "1" else None   # 静音检测(VAD):只把有人声的片段送给 whisper,静音段不再产生 "Thank you." 一类幻觉
    prompt = ""                                      # 术语表:喂给 whisper 的 --prompt 提高专有名词准确率;术语表属于课程数据,不进工具仓库
    course_root = env.get("COURSE_ROOT") or os.path.dirname(TOOLS)
    glossary = env.get("GLOSSARY") or glossary_for(env.get("OUT_BASE") or inp, course_root)
    if glossary and os.path.isfile(glossary):
        log(f"== 术语表: {glossary}")
        prompt = open(glossary, encoding="utf-8").read().replace("\n", " ")
    prompt = lead_prompt(prompt, lang)
    prompt_args = ["--prompt", prompt] if prompt else []
    ncpu = os.cpu_count() or 4                        # CI 小机器上超额分配线程会拖慢甚至卡住
    threads = env.get("WHISPER_THREADS") or str(min(8, ncpu))
    base = env.get("OUT_BASE") or os.path.splitext(inp)[0]
    no_gpu = env.get("NO_GPU", "0") == "1"

    with tempfile.TemporaryDirectory(prefix="transcribe_") as tmp:
        # whisper.cpp 在 Windows 上按系统代码页读文件名:用户名是中文(如 C:\Users\小可爱)、电脑又关了 8.3 短路径时,
        # 模型路径会变成乱码、打不开,whisper 直接中止(0xC0000409,12-01 朋友实测)。所以 whisper 一律在临时目录里跑(cwd),
        # 音频 / 输出用相对文件名,模型和 VAD 模型的路径不是纯英文时硬链接进临时目录(同盘不占空间;不同盘才复制)
        tmp_s = tmp
        wav, out = os.path.join(tmp_s, "audio.wav"), os.path.join(tmp_s, "out")
        def wref(path, name):
            s_ = deps.short_path(path)
            if s_.isascii(): return s_
            dst = os.path.join(tmp, name)
            if not os.path.exists(dst):
                try: os.link(path, dst)
                except OSError:
                    log(f"== 路径里有中文,复制 {os.path.basename(path)} 到临时目录...")
                    shutil.copy2(path, dst)
            return name
        model_arg = wref(model, "model.bin")
        vad_args = ["--vad", "-vm", wref(vad, "vad.bin"), "--vad-threshold", "0.5",
                    "--vad-min-speech-duration-ms", "250", "--vad-speech-pad-ms", "200"] if vad else []
        log("== 提取音频...")
        r = subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", inp, "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", wav])
        if r.returncode != 0: sys.exit("错误: ffmpeg 提取音频失败")
        dur = subprocess.run([ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", wav], capture_output=True, text=True).stdout.strip()
        gpu_on = not no_gpu and "--no-gpu" not in mode_args
        log(f"== 音频时长: {dur.split('.')[0]} 秒,开始转写 (模型: {model_name}, VAD: {'开' if vad_args else '关'}, 线程: {threads}, GPU: {'开' if gpu_on else '关'}"
            + (f", 设置: {deps.load_settings().get('mode')}" if deps.WINDOWS and deps.load_settings() else "") + ")...")

        gpu = ["--no-gpu"] if no_gpu else []
        if "--no-gpu" in mode_args: gpu, mode_args[:] = ["--no-gpu"], [x for x in mode_args if x != "--no-gpu"]

        def whisper_chain(wav_in, out_in):
            """一段音频跑完整的失败回退链,返回最后的退出码;产物是 out_in.srt / .txt"""
            def run_whisper(*extra, exe=whisper, quiet=True):
                cmd = [exe, "-m", model_arg, "-f", os.path.basename(wav_in), "-l", lang, "-t", threads, *mode_args, *extra,
                       "--output-srt", "--output-txt", "--output-file", os.path.basename(out_in), *(["--no-prints"] if quiet else [])]
                return subprocess.run(cmd, cwd=tmp, env=dict(os.environ, **mode_env)).returncode
            rc = run_whisper(*gpu, *vad_args, *prompt_args, "--suppress-nst")
            if rc != 0 and not gpu:
                log(f"== whisper-cli 失败(退出码 {rc}),改用 CPU(--no-gpu)重试...")   # 沙箱里 Metal 会段错误、CUDA 驱动或显卡不支持;慢很多,但能跑
                rc = run_whisper("--no-gpu", *vad_args, *prompt_args, "--suppress-nst")
            if rc != 0:
                log(f"== whisper-cli 仍失败(退出码 {rc}" + EXIT_HINTS.get(rc & 0xFFFFFFFF, "") + "),改用不带 VAD/术语表的基础参数最后重试一次...")
                rc = run_whisper(*gpu, quiet=False)       # 最后这次不加 --no-prints:模型加载、内存占用和 whisper 自己的报错都进日志,方便查原因
                if rc != 0: log(f"== 退出码 {rc}" + EXIT_HINTS.get(rc & 0xFFFFFFFF, ""))
                cpu_cli = os.path.join(deps.whisper_win_dir("cpu"), "whisper-cli.exe")
                if rc != 0 and deps.WINDOWS and os.path.isfile(cpu_cli) and os.path.normcase(cpu_cli) != os.path.normcase(whisper):
                    log(f"== GPU 版 whisper.cpp 启动不了(退出码 {rc},常见原因:显卡驱动太旧或没装),改用 CPU 版...")
                    rc = run_whisper("--no-gpu", *vad_args, *prompt_args, "--suppress-nst", exe=cpu_cli, quiet=False)   # 把 whisper 自己的报错留进日志
                safe = deps.safe_cpu_cli() if rc != 0 and deps.WINDOWS else None
                if safe and os.path.normcase(safe) != os.path.normcase(whisper):
                    log(f"== CPU 版也没跑成(退出码 {rc}),改用只带 AVX2 加速的 CPU 版再试...")
                    rc = run_whisper("--no-gpu", *vad_args, *prompt_args, "--suppress-nst", exe=safe, quiet=False)
            return rc

        def chunked():
            """长课分段转写:每段 CHUNK_SEC 秒单独跑,再按起点平移时间戳拼回一份。
            一次读进整节课(2 小时以上)时,whisper 要把全部音频和梅尔频谱放进内存,内存小的电脑会直接中止(0xC0000409,12-01 朋友 Windows 实测)"""
            r = subprocess.run([ffmpeg, "-hide_banner", "-nostats", "-i", wav, "-af", "silencedetect=noise=-35dB:d=0.4", "-f", "null", "-"],
                               capture_output=True, text=True, encoding="utf-8", errors="replace")
            starts = cut_points(total, CHUNK_SEC, silences(r.stderr))     # 切在静音处,不把一句话劈成两半
            n = len(starts)
            parts, texts = [], []
            for i, st in enumerate(starts):
                length = (starts[i + 1] if i + 1 < n else total + 1) - st
                cw, co = os.path.join(tmp_s, f"part{i}.wav"), os.path.join(tmp_s, f"part{i}")
                log(f"== 分段转写 {i + 1}/{n}({hms(st)} 起)...")
                if subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{st:.3f}", "-t", f"{length:.3f}", "-i", wav,
                                   "-c", "copy", cw]).returncode != 0: sys.exit(f"错误: ffmpeg 切第 {i + 1} 段失败")
                rc = whisper_chain(cw, co)
                if rc != 0: sys.exit(f"错误: 第 {i + 1}/{n} 段转写失败(退出码 {rc}" + EXIT_HINTS.get(rc & 0xFFFFFFFF, "") + "),放弃")
                parts.append((st, read(co + ".srt"))); texts.append(read(co + ".txt").strip())
                os.remove(cw)
            with open(out + ".srt", "w", encoding="utf-8") as f: f.write(merge_srt(parts))
            with open(out + ".txt", "w", encoding="utf-8") as f: f.write("\n".join(t for t in texts if t) + "\n")

        try: total = float(dur)
        except ValueError: total = 0.0
        engine = "whisper"
        fast = env.get("ASR_ENGINE") in ("fast", "sensevoice")             # 设置里选了「快速转写」
        if fast and lang == "en":                                           # 英文:Parakeet(见 parakeet.py)
            import parakeet
            pk = deps.parakeet_cli()
            if not pk:
                log("== 英文快速转写只在 Windows 上用(Mac 上 whisper 走 GPU 更快),用 whisper")
            else:
                pk_dir, pk_vad = deps.ensure_parakeet_model()
                pk_dir = pk_dir if deps.short_path(pk_dir).isascii() else None
                if pk_dir is None:                                       # 模型目录路径里有中文(Windows 用户名是中文):每个文件放进临时目录
                    os.makedirs(os.path.join(tmp, "pk"), exist_ok=True)
                    for n in deps.PK_FILES: wref(os.path.join(deps.MODEL_DIR, deps.PK_DIR, n), os.path.join("pk", n))
                    pk_dir = "pk"
                else:
                    pk_dir = deps.short_path(pk_dir)
                log(f"== 用 Parakeet 快速转写英文(线程: {threads})...")
                if parakeet.transcribe(pk, pk_dir, wref(pk_vad, "pkvad.onnx"), os.path.basename(wav), out, threads, tmp, log):
                    engine = "parakeet"
                else:
                    log("== Parakeet 没转出来,改用 whisper")
        if fast and lang in ("zh", "yue"):                                  # 中文 / 粤语:SenseVoice(见 sensevoice.py)
            import sensevoice
            sv = deps.sensevoice_cli()
            if not sv:
                log("== 这台电脑没有 SenseVoice 程序(只有 Windows x64 和 Apple 芯片的 Mac 有),改用 whisper")
            else:
                sv_model = wref(deps.ensure_sensevoice_model(), "sv.gguf")
                log(f"== 用 SenseVoice 快速转写(线程: {threads})...")
                if sensevoice.transcribe(sv, sv_model, os.path.basename(wav), out, lang, threads, tmp, log, gpu=not deps.WINDOWS and not no_gpu):
                    engine = "sensevoice"
                else:
                    log("== SenseVoice 没转出来,改用 whisper")
        long_win = (deps.WINDOWS or env.get("FORCE_CHUNK") == "1") and total > CHUNK_SEC * 1.5 and env.get("NO_CHUNK", "0") != "1"
        if engine in ("sensevoice", "parakeet"): pass
        elif long_win:                                   # Windows 多是 CPU 转写、内存也常常不大:长课直接分段,不先整段试一遍(CPU 上可能跑一小时才崩)
            log(f"== 音频较长,分成每段 {hms(CHUNK_SEC)} 转写")
            chunked()
        else:
            rc = whisper_chain(wav, out)
            if rc != 0 and total > CHUNK_SEC * 1.5 and env.get("NO_CHUNK", "0") != "1":
                log(f"== 整段转写失败,可能是课太长内存不够,改成每段 {hms(CHUNK_SEC)} 分段转写...")
                chunked()
            elif rc != 0: sys.exit(f"错误: whisper-cli 几种方式都失败(最后退出码 {rc}" + EXIT_HINTS.get(rc & 0xFFFFFFFF, "") + "),放弃")
        if not (os.path.isfile(out + ".srt") and os.path.getsize(out + ".srt") > 0): sys.exit(f"错误: 转写没有产出 {base}.srt")
        for ext in (".srt", ".txt"):
            if os.path.isfile(out + ext): shutil.move(out + ext, base + ext)
    log(f"== 转写引擎: {engine}")
    log("== 完成:")
    print(base + ".srt"); print(base + ".txt")

if __name__ == "__main__":
    for s in (sys.stdout, sys.stderr): s.reconfigure(encoding="utf-8", errors="replace")   # Windows 终端/管道默认 GBK 或 cp1252,打印中文和 ✅⚠️🎯 会报 UnicodeEncodeError
    main()
