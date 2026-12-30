#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把常用词提到首选：自动缩短到常用短码，并与占用该码的词互换。

星猫键道里，二字词通常 4 码、三字词通常 3 码。5/6 码的词在只输入短码时，
通常会排在同码短词的后面。这个脚本默认按「二字词→前 4 码、三字词→前 3 码、
四字及以上→前 4 码」缩短目标词；
如果这个短码已经被别的词占用，就把两个词的编码互换，保持码位总量不变。

用法（在仓库根目录或任意目录执行均可）：
    python scripts/promote_word.py 部署 编译器
    python scripts/promote_word.py 部署=bjej          # 手动指定目标码
    python scripts/promote_word.py 部署 --no-deploy    # 只改词库，不重新部署
    python scripts/promote_word.py 部署 --commit --push
    python scripts/promote_word.py 部署=bs --commit "调整词库：部署置顶" --push

说明：
  * 只修改 xmjd6.extended.dict.yaml 中启用、且允许编辑的普通词库
    （cizu/fjcy/wxw/danzi/chaojizici/user）。
  * 自动部署会调用 WeaselDeployer.exe /deploy（Windows 小狼毫）。
  * --push 会先提交（若未提交），再推送当前分支到 origin。
  * 想临时调频、不重新部署，可直接在打字时把目标候选高亮后按 0，
    官方 Lua 会写入 candidate_order.txt（改完即时生效）。
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
EXTENDED = ROOT / "xmjd6.extended.dict.yaml"
EDITABLE_DICTS = {
    "xmjd6.cizu",
    "xmjd6.fjcy",
    "xmjd6.wxw",
    "xmjd6.danzi",
    "xmjd6.chaojizici",
    "xmjd6.user",
}
CODE_RE = re.compile(r"^[a-z]+$")


@dataclass
class Entry:
    dict_name: str
    path: Path
    line_no: int
    text: str
    code: str


def active_dict_names() -> list[str]:
    """读取 xmjd6.extended.dict.yaml 的 import_tables（保持导入顺序）。"""
    names: list[str] = []
    in_imports = False
    text = EXTENDED.read_text(encoding="utf-8-sig")
    for raw in text.splitlines():
        stripped = raw.strip()
        if not in_imports:
            if stripped == "import_tables:":
                in_imports = True
            continue
        if not stripped or stripped.startswith("#"):
            continue
        # 遇到下一个顶层键就结束
        if not raw.startswith((" ", "\t")):
            break
        match = re.match(r"\s+-\s+([A-Za-z0-9_.]+)", raw)
        if match:
            names.append(match.group(1))
    return names


def load_lines(path: Path) -> list[str]:
    with open(path, "r", encoding="utf-8", newline="") as handle:
        return handle.readlines()


def load_entries(names: list[str]) -> tuple[list[Entry], dict[Path, list[str]]]:
    entries: list[Entry] = []
    buffers: dict[Path, list[str]] = {}
    for name in names:
        path = ROOT / f"{name}.dict.yaml"
        if not path.exists():
            continue
        lines = load_lines(path)
        buffers[path] = lines
        started = False
        for index, raw in enumerate(lines):
            line = raw.rstrip("\r\n")
            if not started:
                if line.strip() == "...":
                    started = True
                continue
            if not line or line.lstrip().startswith("#"):
                continue
            parts = line.split("\t")
            if len(parts) < 2:
                continue
            text = parts[0]
            code = parts[1].strip().split(" ", 1)[0]
            if not text or not CODE_RE.match(code):
                continue
            entries.append(Entry(name, path, index, text, code))
    return entries, buffers


def set_code(entry: Entry, new_code: str, buffers: dict[Path, list[str]]) -> None:
    lines = buffers[entry.path]
    raw = lines[entry.line_no]
    body = raw.rstrip("\r\n")
    newline = raw[len(body):]
    parts = body.split("\t")
    parts[1] = new_code
    lines[entry.line_no] = "\t".join(parts) + newline
    entry.code = new_code


def find_occupant(entries: list[Entry], target: Entry, code: str) -> Entry | None:
    matches = [e for e in entries if e.code == code and e is not target]
    if not matches:
        return None
    if len(matches) > 1:
        listing = "、".join(f"{e.dict_name}:{e.text}({e.code})" for e in matches[:5])
        raise SystemExit(f"目标码 {code} 有多个占用者：{listing}；请手动处理。")
    return matches[0]


def promote(
    word_arg: str,
    entries: list[Entry],
    buffers: dict[Path, list[str]],
) -> list[tuple[str, str, str, str | None]]:
    if "=" in word_arg:
        word, explicit_code = word_arg.split("=", 1)
        explicit_code = explicit_code.strip().lower()
        if not CODE_RE.match(explicit_code):
            raise SystemExit(f"非法目标码：{explicit_code}")
    else:
        word, explicit_code = word_arg, None

    matches = [e for e in entries if e.text == word and e.dict_name in EDITABLE_DICTS]
    if not matches:
        raise SystemExit(f"未在可编辑词库中找到词条：{word}")
    if len(matches) > 1:
        cizu = [e for e in matches if e.dict_name == "xmjd6.cizu"]
        if len(cizu) == 1:
            matches = cizu
        else:
            listing = "、".join(f"{e.dict_name}:{e.code}" for e in matches)
            raise SystemExit(f"词条 {word} 有多个条目：{listing}；请手动处理。")
    target = matches[0]

    old_code = target.code
    if explicit_code:
        target_code = explicit_code
    else:
        target_len = 3 if len(word) == 3 else 4
        if len(old_code) <= target_len:
            raise SystemExit(
                f"“{word}” 当前编码 {old_code} 已是短码；若要与同码候选换位或另指码位，"
                f"请用 “{word}=目标码” 指定。"
            )
        target_code = old_code[:target_len]

    if target_code == old_code:
        raise SystemExit(f"“{word}” 目标码与当前码相同：{old_code}")

    occupant = find_occupant(entries, target, target_code)
    if occupant is not None:
        if occupant.dict_name not in EDITABLE_DICTS:
            raise SystemExit(
                f"目标码 {target_code} 被不可编辑的词库占用：{occupant.dict_name}:{occupant.text}"
            )
        old_occupant = find_occupant(entries, target, old_code)
        if old_occupant is not None:
            raise SystemExit(
                f"“{word}” 的原码 {old_code} 也被占用：{old_occupant.dict_name}:{old_occupant.text}"
            )
        occupant_code = occupant.code
        set_code(target, target_code, buffers)
        set_code(occupant, old_code, buffers)
        return [(word, old_code, target_code, f"{occupant.text}：{occupant_code} → {old_code}")]
    else:
        set_code(target, target_code, buffers)
        return [(word, old_code, target_code, None)]


def find_deployer(explicit: str | None) -> Path | None:
    if explicit:
        path = Path(explicit)
        return path if path.exists() else None
    env = os.environ.get("WEASEL_DEPLOYER")
    if env and Path(env).exists():
        return Path(env)
    program_files = os.environ.get("ProgramFiles", r"C:\Program Files")
    candidates = sorted(Path(program_files).glob("Rime/weasel-*/WeaselDeployer.exe"))
    return candidates[-1] if candidates else None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="把星猫键道常用词缩短为常用短码（二字词前 4 码、三字词前 3 码），"
        "与目标码占用词互换，并自动部署。"
    )
    parser.add_argument("words", nargs="+", help="词条，或 词条=目标码，例如 部署 或 部署=bjej")
    parser.add_argument("--no-deploy", action="store_true", help="只修改词库，不重新部署")
    parser.add_argument("--dry-run", action="store_true", help="只显示将要做的修改，不写入")
    parser.add_argument("--deployer", help="WeaselDeployer.exe 路径（默认自动查找）")
    parser.add_argument(
        "--commit",
        nargs="?",
        const="",
        default=None,
        metavar="MSG",
        help="提交改动；不提供 MSG 时自动生成提交信息",
    )
    parser.add_argument("--push", action="store_true", help="推送当前分支到 origin（隐含 --commit）")
    args = parser.parse_args(argv)

    if args.push and args.commit is None:
        args.commit = ""

    names = active_dict_names()
    entries, buffers = load_entries(names)
    if not entries:
        raise SystemExit("没有加载到任何词库条目，请确认脚本位于 Rime 仓库内。")

    results: list[tuple[str, str, str, str | None]] = []
    for word_arg in args.words:
        results.extend(promote(word_arg, entries, buffers))

    print("=== 调序结果 ===")
    for word, old, new, displaced in results:
        line = f"  {word}: {old} → {new}"
        if displaced:
            line += f"（让位：{displaced}）"
        else:
            line += "（原短码位空闲）"
        print(line)

    if args.dry_run:
        print("dry-run：未写入任何文件。")
        return 0

    # 只把真正发生变化的词库文件写回磁盘。
    changed = [path for path, lines in buffers.items() if "".join(lines) != "".join(load_lines(path))]
    for path in changed:
        with open(path, "w", encoding="utf-8", newline="") as handle:
            handle.writelines(buffers[path])
        print(f"已写入：{path.relative_to(ROOT)}")

    if not args.no_deploy:
        deployer = find_deployer(args.deployer)
        if deployer is None:
            print("未找到 WeaselDeployer.exe，跳过部署；请手动重新部署。", file=sys.stderr)
        else:
            print(f"重新部署：{deployer} /deploy")
            proc = subprocess.run([str(deployer), "/deploy"], check=False)
            if proc.returncode != 0:
                print(f"部署失败，退出码 {proc.returncode}", file=sys.stderr)
                return proc.returncode or 1
            print("部署完成。")

    if args.commit is not None:
        message = args.commit.strip() or (
            "调整词库：" + "、".join(args.words[i].split("=", 1)[0] for i in range(len(args.words))) + "置顶"
        )
        if changed:
            subprocess.run(
                ["git", "-C", str(ROOT), "add", "--", *[str(p.relative_to(ROOT)) for p in changed]],
                check=True,
            )
            proc = subprocess.run(["git", "-C", str(ROOT), "commit", "-m", message], check=False)
            if proc.returncode != 0:
                print("git commit 失败（可能没有改动或没有配置 git 身份）。", file=sys.stderr)
                return proc.returncode or 1
            print(f"已提交：{message}")
        else:
            print("没有文件改动，跳过提交。")

    if args.push:
        proc = subprocess.run(["git", "-C", str(ROOT), "push", "origin", "HEAD"], check=False)
        if proc.returncode != 0:
            print("git push 失败，请检查网络和远程权限。", file=sys.stderr)
            return proc.returncode or 1
        print("已推送到 origin。")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
