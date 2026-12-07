"""写总结用的模型。三种来源,在「设置」里选(存在配置文件的 provider 字段):

  claude  本机的 Claude Code(`claude -p`),用你已登录的 Claude Pro / Max 订阅,不用 API Key
  codex   本机的 Codex CLI(`codex exec`),用你已登录的 ChatGPT Plus / Pro 账号,不用 API Key
  api     任意 OpenAI 兼容接口(默认 DeepSeek deepseek-chat),要填 API Key
  harness 本机的 DeepSeek Harness 桌面版(`dsh headless`),用你在 Harness 里登录的 DeepSeek 账号,不用 API Key
  auto    默认:填了 Key 用 api;否则依次 claude、codex、harness

命令行都在一个空的临时目录里跑,只读、不让它动文件;讲义稿从标准输入传进去。
每家用自己的适配说明(workbench/skills/,见 skills.py),系统提示也按各家认的方式传:
  Claude Code  --system-prompt-file
  Codex        -c developer_instructions=…(Windows 上命令行太长时退回拼进标准输入)
  Harness      临时目录里的 AGENTS.md(Harness 当系统级说明读)
  接口          system 消息
"""
import json
import os
import shutil
import subprocess
import tempfile
import time

import httpx

from . import skills
from .config import llm_config

PROVIDERS = {
    "claude": {"name": "Claude Code(Claude Pro / Max 订阅)", "cmd": "claude"},
    "codex": {"name": "Codex(ChatGPT Plus / Pro 账号)", "cmd": "codex"},
    "api": {"name": "API Key(DeepSeek 或任意 OpenAI 兼容接口)", "cmd": None},
    "harness": {"name": "DeepSeek Harness(已登录的 DeepSeek 账号)", "cmd": None},
}

# ---------- DeepSeek Harness ----------
# Harness 的无界面模式(dsh headless)默认只认 API Key,还把账号登录用的三个插件关了。
# 这里用一个覆盖配置把它们打开、模型来源改成「已登录的 DeepSeek 账号」,不用 API Key。
# 这是 Harness 文档里没写的用法(2026-11 实测 Harness 0.2 预览版可用),升级后可能失效:失效时报错里说清楚,改用 API Key。
HARNESS_PATCH = """- id: credentials
  name: "@deepseek-ai/dsh-credentials-local"
  disabled: false
- id: authorization
  name: "@deepseek-ai/dsh-authorization"
  disabled: false
- id: deepseek-account
  name: "@deepseek-ai/dsh-deepseek-account"
  disabled: false
  config:
    desktopPlatform: {platform}
- id: agent-default-model
  name: "@deepseek-ai/dsh-agent-default-model"
  config:
    provider: deepseek-account
    model: {model}
"""
HARNESS_MODEL = "deepseek-flash"          # 写总结:能看图
HARNESS_REVIEW_MODEL = "deepseek-v4-pro"  # 审核 / 复核:推理更强(不看图)


def _dsh_home():
    return os.environ.get("DSH_HOME") or os.path.join(os.path.expanduser("~"), ".dsh")


def find_dsh():
    """Harness 自带的 dsh 命令:桌面版不把它放进 PATH,按安装位置找"""
    cands = [os.environ.get("WORKBENCH_DSH")]
    if os.name == "nt":
        la, pf = os.environ.get("LOCALAPPDATA", ""), os.environ.get("ProgramFiles", "")
        cands += [os.path.join(d, "DeepSeek Harness", "resources", "runtime", "cli", "bin", "dsh.cmd") for d in
                  (os.path.join(la, "Programs"), pf) if d]           # Windows 位置未实测
    else:
        cands += [os.path.join(d, "DeepSeek Harness.app", "Contents", "Resources", "runtime", "cli", "bin", "dsh")
                  for d in ("/Applications", os.path.expanduser("~/Applications"))]
    cands.append(shutil.which("dsh"))
    return next((c for c in cands if c and os.path.isfile(c)), None)


def harness_signed_in():
    """Harness 里登录过 DeepSeek 账号:凭证文件里有账号令牌这一条(只看有没有,不读内容)"""
    p = os.path.join(_dsh_home(), ".credentials.yaml")
    try:
        text = open(p, encoding="utf-8").read()
    except OSError:
        return False
    i = text.find("deepseek-account-platform/default:")
    return i >= 0 and "token:" in text[i:i + 400]


def harness_status():
    dsh = find_dsh()
    if not dsh:
        import glob
        if os.name != "nt" and glob.glob("/Volumes/*/DeepSeek Harness.app"):      # 常见:直接在 dmg 安装盘里打开了,没拖进「应用程序」
            return False, "DeepSeek Harness 还在安装盘(dmg)里,没装进「应用程序」:把它拖进「应用程序」文件夹,再从那里打开"
        return False, "没找到 DeepSeek Harness 桌面版"
    if not harness_signed_in():
        return False, "装了 DeepSeek Harness,但还没登录 DeepSeek 账号:打开 Harness 登录一次"
    return True, dsh


class LLMError(Exception):
    def __init__(self, msg="", transient=False):
        super().__init__(msg)
        self.transient = transient          # 连接断了这类,重试可能就好


def available():
    """各来源能不能用:{provider: (能用, 说明)}"""
    cfg = llm_config()
    out = {}
    for p, info in PROVIDERS.items():
        if p == "harness":
            out[p] = harness_status()
        elif info["cmd"]:
            path = shutil.which(info["cmd"])
            out[p] = (bool(path), path or f"没找到 {info['cmd']} 命令")
        else:
            out[p] = (bool(cfg.api_key), cfg.source if cfg.api_key else "没填 API Key")
    return out


def resolve(provider=None):
    """auto → 实际用哪个"""
    p = provider or llm_config().provider
    if p in PROVIDERS:
        return p
    av = available()
    for cand in ("api", "claude", "codex", "harness"):
        if av[cand][0]:
            return cand
    raise LLMError("没有能用的模型:装好并登录 Claude Code 或 Codex,或者装 DeepSeek Harness 并登录 DeepSeek 账号,或者在「设置」里填 API Key(见 README)")


def chat(messages, on_progress=None, max_tokens=8000, temperature=0.3, timeout=1200, provider=None, model=None,
         images_dir=None, images=()):
    """provider 不给就按设置选(见 resolve);审核时传另一家(见 review.reviewer)。model 只对 API 有效(审核用推理模型)。
    看图:Claude Code 给 images_dir(只读,用 Read 工具自己挑着看);Codex 把 images 里的图附在提示后面;API 不看图"""
    p = provider if provider in PROVIDERS else resolve()
    messages = skills.with_head(messages, p)
    if p == "api":
        return _api(messages, on_progress, max_tokens, temperature, timeout, model)
    if on_progress:
        on_progress(0)
    if p == "claude":
        return _claude(messages, timeout, images_dir)
    if p == "harness":
        for attempt in range(HARNESS_RETRIES + 1):       # 连接中途断了(长课更容易):隔几秒自动再试
            try:
                return _harness(messages, timeout, model or HARNESS_MODEL)
            except LLMError as e:
                if not getattr(e, "transient", False) or attempt == HARNESS_RETRIES:
                    if getattr(e, "transient", False):
                        raise LLMError(f"{e}。已自动重试 {HARNESS_RETRIES} 次还是断了:多半是网络不稳,过一会儿点「重跑」;"
                                       "很长的课(两小时以上)改用 API Key 会更稳") from e
                    raise
                if on_progress:
                    on_progress(0)
                time.sleep(5 * (attempt + 1))
    return _codex(messages, timeout, images)


def api_sees_images():
    """接口能不能直接收图:实测 DeepSeek 的 deepseek-flash(deepseek-chat)能读图,deepseek-v4-pro 不能;别的接口不确定,不发图"""
    cfg = llm_config()
    return "deepseek.com" in cfg.base_url and cfg.model in ("deepseek-chat", "deepseek-flash")


def can_see_images(provider):
    return provider in ("claude", "codex", "harness")


# ---------- 本机命令行 ----------
def _flatten(messages):
    """系统提示单独给;其余对话拼成一段(改一轮时要带上上一版总结和检查结果)"""
    system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
    rest = [m for m in messages if m["role"] != "system"]
    if len(rest) == 1:
        return system, rest[0]["content"]
    label = {"user": "## 用户", "assistant": "## 你上一次的回答"}
    return system, "\n\n".join(f"{label[m['role']]}\n\n{m['content']}" for m in rest)


def _run(cmd, stdin_text, timeout, cwd, check=True):
    exe = shutil.which(cmd[0])      # Windows 上 npm 装的是 claude.cmd / codex.cmd,直接用名字 subprocess 找不到
    if exe:
        cmd = [exe, *cmd[1:]]
    try:
        r = subprocess.run(cmd, input=stdin_text, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=timeout, cwd=cwd, env=dict(os.environ, NO_COLOR="1"))
    except FileNotFoundError as e:
        raise LLMError(f"找不到命令 {os.path.basename(cmd[0])}") from e
    except subprocess.TimeoutExpired as e:
        raise LLMError(f"{os.path.splitext(os.path.basename(cmd[0]))[0]} 超过 {timeout // 60} 分钟没写完") from e
    if r.returncode != 0 and not check:
        return r.stdout or r.stderr
    if r.returncode != 0:
        tail = (r.stderr or r.stdout).strip()[-400:]
        name = os.path.splitext(os.path.basename(cmd[0]))[0]
        hint = "(没登录的话先在终端运行一次 " + name + " 登录)" if any(w in tail.lower() for w in ("login", "auth", "log in", "credential")) else ""
        raise LLMError(f"{name} 出错{hint}: {tail}")
    return r.stdout


def _claude(messages, timeout, images_dir=None):
    system, prompt = _flatten(messages)
    with tempfile.TemporaryDirectory(prefix="wb-claude-") as tmp:
        sp = os.path.join(tmp, "system.md")
        open(sp, "w", encoding="utf-8").write(system)
        see = ["--add-dir", images_dir, "--allowedTools", "Read,Glob"] if images_dir and os.path.isdir(images_dir) else []
        out = _run(["claude", "-p", "--output-format", "json", "--no-session-persistence",
                    "--system-prompt-file", sp, *see, "--disallowedTools", "Bash,Edit,Write,NotebookEdit,WebFetch,WebSearch"],
                   prompt, timeout, tmp)
    try:
        j = json.loads(out)
    except ValueError:
        return out.strip(), {"model": "claude-code", "usage": None, "finish_reason": None}
    if j.get("is_error"):
        raise LLMError(f"Claude Code 出错: {str(j.get('result'))[:300]}")
    text = (j.get("result") or "").strip()
    if not text:
        raise LLMError("Claude Code 没有返回内容")
    usage = j.get("usage") or {}
    return text, {"model": "claude-code", "usage": {k: usage.get(k) for k in ("input_tokens", "output_tokens") if k in usage},
                  "finish_reason": j.get("subtype")}


CODEX_ARG_MAX = 7000      # Windows 上 codex 是 .cmd,整条命令不能超过 8191 字符;超了就把说明拼进标准输入


def codex_instructions(system):
    """系统提示 → codex 的 -c 参数(值按 TOML 字符串写;JSON 字符串的转义 TOML 都认)。太长装不进命令行时返回 None"""
    arg = "developer_instructions=" + json.dumps(system, ensure_ascii=False)
    return None if os.name == "nt" and len(arg) > CODEX_ARG_MAX else arg


def _codex(messages, timeout, images=()):
    system, prompt = _flatten(messages)
    imgs = [f"--image={f}" for f in list(images)[:20] if os.path.isfile(f)]       # 附图:最多 20 张(用 = 写法,免得后面的 - 被当成图)
    arg = codex_instructions(system)
    stdin = prompt if arg else f"{system}\n\n---\n\n{prompt}"
    with tempfile.TemporaryDirectory(prefix="wb-codex-") as tmp:
        last = os.path.join(tmp, "last.md")
        _run(["codex", "exec", "--skip-git-repo-check", "--ephemeral", "-s", "read-only", "--color", "never",
              *(["-c", arg] if arg else []), "-C", tmp, "-o", last, *imgs, "-"], stdin, timeout, tmp)
        text = open(last, encoding="utf-8").read().strip() if os.path.exists(last) else ""
    if not text:
        raise LLMError("Codex 没有返回内容")
    return text, {"model": "codex", "usage": None, "finish_reason": "stop"}


def _harness(messages, timeout, model):
    """dsh headless:只读权限、在空的临时目录里跑,只取最后的回答。
    系统提示写进临时目录的 AGENTS.md(Harness 当系统级说明读,2026-12 实测),资料从标准输入进去。
    截图目录不用另外授权:只读模式下 Harness 能读本机文件(只是不能改),提示里写了路径它会自己打开"""
    dsh = find_dsh()
    if not dsh:
        raise LLMError("没找到 DeepSeek Harness:到 deepseek.com 下载桌面版装好,或者在「设置」里换一种写总结的方式")
    system, prompt = _flatten(messages)
    with tempfile.TemporaryDirectory(prefix="wb-dsh-") as tmp:
        patch = os.path.join(tmp, "account.yml")
        plat = "win32" if os.name == "nt" else "darwin"
        name, _, effort = (model or HARNESS_MODEL).partition(":")      # "deepseek-v4-pro:off" = 指定推理强度(off / low / high / max)
        text_patch = HARNESS_PATCH.format(platform=plat, model=name) + (f"    reasoningEffort: {effort}\n" if effort else "")
        open(patch, "w", encoding="utf-8").write(text_patch)
        open(os.path.join(tmp, "AGENTS.md"), "w", encoding="utf-8").write(system)
        try:
            out = _run([dsh, "headless", "--patch", patch, "--permission-mode", "read-only", "--json", "-"], prompt, timeout, tmp, check=False)
        except LLMError as e:
            raise LLMError(harness_error("", str(e))) from e
    text, usage, err = parse_harness_events(out)
    if err:
        raise LLMError(harness_error(err.get("code", ""), err.get("message", "")), transient=is_transient(err))
    if not text:
        raise LLMError("DeepSeek Harness 没有返回内容")
    return text, {"model": f"harness · {model}", "usage": usage, "finish_reason": "stop"}


def parse_harness_events(out):
    """dsh headless --json 的事件流 → (最后的回答, 用量, 出错信息或 None)。
    出错时 final.reason = {"kind": "error", "error": {"code", "message"}};不是 completed 的其他结束原因也当出错"""
    text, usage, err, final = "", {"input_tokens": 0, "output_tokens": 0}, None, None
    for line in (out or "").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if e.get("type") == "status" and isinstance(e.get("usage"), dict):
            usage["input_tokens"] += e["usage"].get("inputTokens") or 0
            usage["output_tokens"] += e["usage"].get("outputTokens") or 0
        if e.get("type") == "final":
            final = e
    if final is None:
        tail = (out or "").strip()[-300:]
        return "", usage, {"code": "NO_FINAL", "message": tail or "没有输出"}
    reason = final.get("reason") or {}
    if reason.get("kind") not in (None, "completed"):
        err = reason.get("error") or {"code": str(reason.get("kind")).upper(), "message": json.dumps(reason, ensure_ascii=False)[:300]}
    return (final.get("text") or "").strip(), usage, err


HARNESS_RETRIES = 2
TRANSIENT_CODES = ("TRANSPORT", "RATE_LIMIT", "OVERLOADED", "TIMEOUT", "SERVER", "UNAVAILABLE", "NO_FINAL")


def is_transient(err):
    """连接断了、服务器忙这类,重试可能就好;登录、额度、参数错不重试"""
    code = str(err.get("code", "")).upper()
    status = err.get("status")
    return any(k in code for k in TRANSIENT_CODES) or (isinstance(status, int) and status >= 500) or status == 429


def harness_error(code, message):
    """把 Harness 的错误码翻成人话(原文附在后面,方便反馈)"""
    raw = f"{code}: {message}".strip(": ")[:300]
    if "ACCOUNT_SIGN_IN_REQUIRED" in raw or "ACCOUNT_TOKEN_INVALID" in raw:
        return "DeepSeek Harness 的账号登录过期了:打开 Harness 重新登录一次,再点「重跑」(" + raw + ")"
    if "QUOTA_EXCEEDED" in raw or "ACCOUNT_QUOTA" in raw or "Insufficient Balance" in raw:
        return "DeepSeek 账号余额不足:到 DeepSeek 开放平台(platform.deepseek.com)充值后点「重跑」;晚上和周末是半价时段,长课放那时跑更省(" + raw + ")"
    if "did not activate" in raw or "MISSING_CREDENTIAL" in raw:
        return ("DeepSeek Harness 的账号登录方式用不了了(可能是 Harness 升级后改了):先在「设置」里改用 API Key,"
                "并把这条报错发给工作台作者: " + raw)
    if "TRANSPORT" in raw:
        return "DeepSeek Harness 和 DeepSeek 服务器的连接中途断了(" + raw + ")"
    if any(k in raw.upper() for k in ("CONTEXT", "MAX_TOKENS", "LENGTH", "TOO LONG")):
        return "内容太长,DeepSeek Harness 一次写不完:可以改用 API Key,或者把视频分成几段(" + raw + ")"
    return "DeepSeek Harness 出错: " + raw


# ---------- OpenAI 兼容接口 ----------
def _api(messages, on_progress, max_tokens, temperature, timeout, model=None):
    cfg = llm_config()
    model = model or cfg.model
    if not cfg.api_key:
        raise LLMError("没有配置模型 Key:设环境变量 DEEPSEEK_API_KEY,或写 ~/.config/lecture-workbench/config.json(见 README)")
    body = {"model": model, "messages": messages, "max_tokens": max_tokens, "temperature": temperature, "stream": True}
    headers = {"Authorization": f"Bearer {cfg.api_key}", "Content-Type": "application/json"}
    parts, usage, finish = [], None, None
    try:
        with httpx.stream("POST", f"{cfg.base_url}/chat/completions", json=body, headers=headers,
                          timeout=httpx.Timeout(timeout, connect=20)) as r:
            if r.status_code != 200:
                body = r.read().decode("utf-8", "replace")[:300]
                if r.status_code == 402:
                    raise LLMError("API 账户余额不足:到 DeepSeek 开放平台(platform.deepseek.com)充值后,回来点「重跑」")
                if r.status_code in (401, 403):
                    raise LLMError("API Key 不对或已删除:到「设置 → 写总结的 AI」重新粘贴(怎么拿 Key 见首页的图文说明)")
                raise LLMError(f"模型接口返回 {r.status_code}: {body}")
            n = 0
            for line in r.iter_lines():
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                j = json.loads(data)
                if j.get("usage"):
                    usage = j["usage"]
                for ch in j.get("choices", []):
                    piece = (ch.get("delta") or {}).get("content") or ""
                    parts.append(piece)
                    finish = ch.get("finish_reason") or finish
                    n += len(piece)
                if on_progress and n:
                    on_progress(n)
    except httpx.HTTPError as e:
        raise LLMError(f"连不上模型接口 {cfg.base_url}: {e}") from e
    text = "".join(parts).strip()
    if not text:
        raise LLMError("模型没有返回内容")
    return text, {"model": model, "usage": usage, "finish_reason": finish}
