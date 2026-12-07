"""按模型选用的 Skill:设置里选哪家写总结,就用哪一家的适配说明。

三份适配说明在 workbench/skills/:
  claude.md    本机 Claude Code
  codex.md     本机 Codex(ChatGPT 账号)
  deepseek.md  DeepSeek Harness 和 DeepSeek 接口(API Key)——同一批模型,用同一份

每份由几段组成,用 `<!-- part: 名字 -->` 分开:
  head         放在每次调用的系统提示最前面:怎么被调用、能不能用工具、输出要求
  see          怎么看截图(含 {dir})
  tail         每次调用都接在最后一条用户消息后面的一句提醒
  tail.<用途>  某种用途接在用户消息最后的提醒(DeepSeek 写课程总结:把输出骨架放在最后,它照着填更稳)
所有模型共用的写作规则在 skills/video-summary/core.md(终端版技能也用它)。
"""
import functools
import os
import re

from . import config

DIR = os.path.join(config.WB_DIR, "skills")
CORE = config.CORE
FAMILY = {"claude": "claude", "codex": "codex", "harness": "deepseek", "api": "deepseek"}
PART = re.compile(r"^<!-- part: ([\w.]+) -->\s*$", re.M)


def family(provider):
    return FAMILY.get(provider, "deepseek")


@functools.lru_cache(maxsize=None)
def parts(fam):
    text = open(os.path.join(DIR, fam + ".md"), encoding="utf-8").read()
    bits = PART.split(text)
    return {bits[i]: bits[i + 1].strip() for i in range(1, len(bits) - 1, 2)}


def part(provider, name, **fmt):
    s = parts(family(provider)).get(name, "")
    return s.format(**fmt) if s and fmt else s


def head(provider):
    return part(provider, "head")


def see(provider, d):
    """怎么看截图目录 d 里的图(Codex 是附图,不给路径)"""
    return part(provider, "see", dir=d)


def tail(provider, name, **fmt):
    s = part(provider, "tail." + name, **fmt)
    return "\n\n" + s if s else ""


@functools.lru_cache(maxsize=None)
def core():
    """共用写作规则;开头给维护者看的引用块(说明这份文件给谁用、在哪改)不发给模型"""
    lines = open(CORE, encoding="utf-8").read().splitlines()
    head = [l for l in lines[:1]]
    body = lines[1:]
    while body and (body[0].startswith(">") or not body[0].strip()):
        body.pop(0)
    return "\n".join(head + [""] + body).strip() + "\n"


def with_head(messages, provider):
    """系统提示前面加上这一家的「运行方式」(已经加过的不重复加)"""
    h = head(provider)
    if not h:
        return messages
    out, done = [], False
    for m in messages:
        if m["role"] == "system" and not done:
            c = m["content"]
            out.append(dict(m, content=c if isinstance(c, str) and c.startswith(h) else h + "\n\n---\n\n" + c))
            done = True
        else:
            out.append(m)
    out = out if done else [{"role": "system", "content": h}] + out
    t = part(provider, "tail")          # 每次调用都接在最后一条用户消息后面的提醒(目前只有 DeepSeek)
    if t and out[-1]["role"] == "user" and isinstance(out[-1]["content"], str) and not out[-1]["content"].endswith(t):
        out[-1] = dict(out[-1], content=out[-1]["content"] + "\n\n" + t)
    return out
