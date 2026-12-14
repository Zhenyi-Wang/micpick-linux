#!/usr/bin/env python3
"""应用内版本检查与一键更新。

本项目以源码形式安装（systemd 服务直接运行源码目录），所以“更新”=
`git pull --ff-only` + 重启用户服务。

- 版本来源：GitHub 仓库的 tags（发布流程打 tag 即发布）。
- 一键更新仅在：git 仓库、工作区干净、能 fast-forward 时执行。
- 任何失败都不重启服务，保持原状。
"""

import json
import os
import re
import subprocess
import urllib.request

import micpick_version

REPO_SLUG = "Zhenyi-Wang/micpick-linux"
TAGS_API = f"https://api.github.com/repos/{REPO_SLUG}/tags"
SERVICE = "micpick-receiver"
ROOT = os.path.dirname(os.path.abspath(__file__))

_SEMVER = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?$")


def parse_version(text):
    """'v1.2.3-rc.1' → (1, 2, 3, 'rc.1')；无法解析返回 None。"""
    m = _SEMVER.match((text or "").strip())
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)), m.group(4))


def compare(a, b):
    """a > b 返回 1，相等 0，a < b 返回 -1；无法解析视为相等。"""
    pa, pb = parse_version(a), parse_version(b)
    if pa is None or pb is None:
        return 0
    if pa[:3] != pb[:3]:
        return 1 if pa[:3] > pb[:3] else -1
    if pa[3] == pb[3]:
        return 0
    if pa[3] is None:      # 正式版 > 预发布版
        return 1
    if pb[3] is None:
        return -1
    return 1 if pa[3] > pb[3] else -1


def _tag_key(name):
    p = parse_version(name)
    # 正式版排在预发布版之后（reverse 排序时更高）
    return (p[0], p[1], p[2], 1 if p[3] is None else 0, p[3] or "")


def latest_tag(timeout=8):
    """返回远端最新 tag，如 'v0.2.0'；无 tag 返回 None；网络/接口错误抛异常。"""
    req = urllib.request.Request(TAGS_API, headers={
        "User-Agent": f"micpick-linux/{micpick_version.__version__}",
        "Accept": "application/vnd.github+json",
    })
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.load(resp)
    tags = [item.get("name", "") for item in (data if isinstance(data, list) else [])
            if isinstance(item, dict) and parse_version(item.get("name", ""))]
    if not tags:
        return None
    tags.sort(key=_tag_key, reverse=True)
    return tags[0]


def git_status(root=ROOT):
    """检查源码目录是否是本项目 git 仓库、工作区是否干净。"""
    try:
        top = subprocess.run(["git", "-C", root, "rev-parse", "--show-toplevel"],
                             capture_output=True, text=True, timeout=10)
        if top.returncode != 0:
            return {"is_git": False}
        repo = top.stdout.strip()
        if os.path.realpath(repo) != os.path.realpath(root):
            return {"is_git": False}
        st = subprocess.run(["git", "-C", repo, "status", "--porcelain"],
                            capture_output=True, text=True, timeout=10)
        branch = subprocess.run(
            ["git", "-C", repo, "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True, text=True, timeout=10).stdout.strip()
        return {"is_git": True, "repo": repo,
                "clean": st.returncode == 0 and not st.stdout.strip(),
                "branch": branch}
    except (OSError, subprocess.SubprocessError):
        return {"is_git": False}


def pull(root=ROOT, timeout=120):
    """fast-forward 更新。返回 (ok, code)：code 为 'not_git'/'dirty' 或错误文本。"""
    st = git_status(root)
    if not st.get("is_git"):
        return False, "not_git"
    if not st.get("clean"):
        return False, "dirty"
    try:
        r = subprocess.run(["git", "-C", st["repo"], "pull", "--ff-only"],
                           capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as e:
        return False, str(e)
    if r.returncode != 0:
        return False, (r.stderr or r.stdout).strip() or "git pull failed"
    return True, (r.stdout or "").strip()


def restart_service():
    """异步重启用户服务；返回命令是否成功拉起。"""
    try:
        subprocess.Popen(["systemctl", "--user", "restart", SERVICE],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    except OSError:
        return False