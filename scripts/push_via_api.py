"""通过 GitHub REST API 推送分支（git 协议被代理拦截时的备用通道）。

背景
----
构建机所在网络的代理对 github.com 的 git-upload-pack 端点返回
`CONNECT tunnel failed, response 502`，但 api.github.com 正常。
此时 `git push` 完全用不了，但 REST API 是通的，可以用
「blob -> tree -> commit -> ref」四步把内容推上去。

两个必须注意的坑
----------------
1. **传输层用 curl**：Python 的 urllib 走同一条代理链路会报
   `Tunnel connection failed: 502`，而 curl 稳定。
2. **行尾规范化**：仓库有 .gitattributes（*.py / *.yaml 等 text eol=lf），
   本机 core.autocrlf=true，工作区文件是 CRLF、git 存储的是 LF。
   直接比较工作区字节的 sha 会误判成「几百个文件全变了」，
   上传的内容也会混入 CRLF。这里统一用 `git hash-object -w` 与
   `git cat-file --batch` 让 git 自己做转换。

用法
----
    python scripts/push_via_api.py <token> <owner> <repo> <branch> [本地目录]
"""

import base64
import json
import os
import shutil
import subprocess
import sys

API = 'https://api.github.com'


def request(method, url, token, payload=None):
    """发起一次 GitHub API 请求（优先用 curl 作为传输层）。"""
    data = json.dumps(payload).encode('utf-8') if payload is not None else None
    headers = [
        'Authorization: Bearer ' + token,
        'Accept: application/vnd.github+json',
        'X-GitHub-Api-Version: 2022-11-28',
        'User-Agent: workbuddy-push',
    ]
    if data is not None:
        headers.append('Content-Type: application/json')

    if shutil.which('curl'):
        cmd = ['curl', '-sS', '--max-time', '120', '-X', method]
        for header in headers:
            cmd += ['-H', header]
        if data is not None:
            cmd += ['--data-binary', '@-']
        cmd.append(url)
        proc = subprocess.run(cmd, input=data, capture_output=True)
        raw = proc.stdout.decode('utf-8', 'replace')
        if proc.returncode != 0:
            raise SystemExit('curl %s %s 失败: %s'
                             % (method, url, proc.stderr.decode('utf-8', 'replace')[:300]))
        try:
            return 200, (json.loads(raw) if raw.strip() else {})
        except json.JSONDecodeError:
            raise SystemExit('API %s %s 返回非 JSON: %s' % (method, url, raw[:300]))

    import urllib.error
    import urllib.request
    req = urllib.request.Request(url, data=data, method=method)
    for header in headers:
        req.add_header(*header.split(': ', 1))
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            body = resp.read().decode('utf-8')
            return resp.status, (json.loads(body) if body.strip() else {})
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode('utf-8', 'replace')[:400]
        raise SystemExit('API %s %s 失败: HTTP %s %s' % (method, url, exc.code, detail))


SKIP_DIRS = {'.git', 'build', 'dist', '.dart_tool', '.symlinks', 'Pods',
             'node_modules', '__pycache__', 'device-logs', '.workbuddy'}


def collect_files(root):
    """收集需要参与推送的文件（排除构建产物与依赖目录）。"""
    files = {}
    for dirpath, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in names:
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, root).replace('\\', '/')
            if rel.endswith('.ipa'):
                continue
            files[rel] = full
    return files


def remote_tree_map(root, repo_api, token, commit_sha):
    """列出远端 commit 的 (path -> blob sha)。"""
    out = {}
    result = subprocess.run(['git', 'ls-tree', '-r', commit_sha],
                            capture_output=True, text=True, cwd=root)
    if result.returncode == 0 and result.stdout.strip():
        for line in result.stdout.splitlines():
            meta, path = line.split('\t', 1)
            fields = meta.split()
            if len(fields) >= 3 and fields[1] == 'blob':
                out[path] = fields[2]
        return out
    # 兜底：走 API 递归
    def walk(tree_sha, prefix=''):
        _status, data = request('GET', '%s/git/trees/%s' % (repo_api, tree_sha), token)
        for entry in data.get('tree', []):
            path = prefix + entry['path']
            if entry['type'] == 'tree':
                walk(entry['sha'], path + '/')
            elif entry['type'] == 'blob':
                out[path] = entry['sha']
    status, commit_info = request('GET', '%s/git/commits/%s' % (repo_api, commit_sha), token)
    walk(commit_info['tree']['sha'])
    return out


def batch_hash(root, rel_paths):
    """一次命令算出所有文件的 blob sha（已按 .gitattributes 规范化行尾）。"""
    if not rel_paths:
        return {}
    proc = subprocess.run(
        ['git', 'hash-object', '-w', '--stdin-paths'],
        input='\n'.join(rel_paths).encode('utf-8'),
        capture_output=True, cwd=root)
    if proc.returncode != 0:
        return {}
    shas = proc.stdout.decode('utf-8').split()
    return dict(zip(rel_paths, shas))


def batch_read(root, shas):
    """一次命令读出多个 blob 的内容。"""
    result = {}
    if not shas:
        return result
    proc = subprocess.run(
        ['git', 'cat-file', '--batch'],
        input=('\n'.join(shas) + '\n').encode('utf-8'),
        capture_output=True, cwd=root)
    data = proc.stdout
    pos = 0
    for sha in shas:
        nl = data.find(b'\n', pos)
        if nl < 0:
            break
        header = data[pos:nl].decode('utf-8', 'replace').split()
        if len(header) < 3:
            pos = nl + 1
            continue
        size = int(header[2])
        result[sha] = data[nl + 1:nl + 1 + size]
        pos = nl + 1 + size + 1
    return result


def main():
    if len(sys.argv) < 5:
        print('用法: push_via_api.py <token> <owner> <repo> <branch> [本地目录]',
              file=sys.stderr)
        return 2
    token, owner, repo, branch = sys.argv[1:5]
    root = os.path.abspath(sys.argv[5] if len(sys.argv) > 5 else '.')
    repo_api = '%s/repos/%s/%s' % (API, owner, repo)

    # 1) 找到远端分支当前的 commit
    status, info = request('GET', '%s/git/ref/heads/%s' % (repo_api, branch), token)
    base_commit = info['object']['sha']
    print('远端基线 commit: %s' % base_commit[:10])

    files = collect_files(root)
    remote_map = remote_tree_map(root, repo_api, token, base_commit)
    print('远端文件数: %d，本地文件数: %d' % (len(remote_map), len(files)))

    local_shas = batch_hash(root, sorted(files.keys()))
    changed = {}
    for rel, full in files.items():
        sha = local_shas.get(rel)
        if sha and remote_map.get(rel) != sha:
            changed[rel] = full
    removed = [p for p in remote_map if p not in files]
    print('内容变化: %d 个，删除: %d 个' % (len(changed), len(removed)))
    if len(changed) > 80:
        print('!! 变化文件过多，可能是行尾转换导致的误判，中止')
        for rel in sorted(changed)[:20]:
            print('   ', rel)
        return 1

    # 2) 上传变更的 blob
    contents = batch_read(root, [local_shas[r] for r in sorted(changed)])
    tree_entries = []
    for rel in sorted(changed):
        raw = contents.get(local_shas[rel], b'')
        raw = raw.replace(b'\r\n', b'\n')
        payload = base64.b64encode(raw).decode('ascii')
        status, blob = request('POST', '%s/git/blobs' % repo_api, token, {
            'content': payload, 'encoding': 'base64'})
        tree_entries.append({
            'path': rel, 'mode': '100644', 'type': 'blob', 'sha': blob['sha']})
        print('  上传 %s' % rel)
    for rel in removed:
        tree_entries.append({'path': rel, 'mode': '100644', 'type': 'blob', 'sha': None})
    print('已处理 %d 个 blob' % len(tree_entries))

    # 3) 建新 tree / commit
    if not tree_entries:
        print('远端内容已是最新，无需推送')
        return 0
    status, commit_info = request('GET', '%s/git/commits/%s' % (repo_api, base_commit), token)
    base_tree = commit_info['tree']['sha']
    status, tree = request('POST', '%s/git/trees' % repo_api, token, {
        'base_tree': base_tree, 'tree': tree_entries})
    print('新 tree: %s' % tree['sha'][:10])

    status, new_commit = request('POST', '%s/git/commits' % repo_api, token, {
        'message': '修复 iOS 14.8 秒退根因：iOS 15+ 类的强符号引用',
        'tree': tree['sha'], 'parents': [base_commit]})
    print('新 commit: %s' % new_commit['sha'][:10])

    # 4) 更新 ref
    status, ref = request('PATCH', '%s/git/refs/heads/%s' % (repo_api, branch), token,
                          {'sha': new_commit['sha'], 'force': True})
    print('✅ 分支 %s 已更新到 %s' % (branch, ref['object']['sha'][:10]))
    return 0


if __name__ == '__main__':
    sys.exit(main())
