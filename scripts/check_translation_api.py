"""校验 ContentTranslation 的 API 契约：static / 实例成员必须与调用方式匹配。

背景：Dart 不允许通过实例访问 static 成员（`contentTranslation.supported` 会报
"The getter 'supported' isn't defined for the type 'ContentTranslation'"），
而纯语法检查抓不到这类错误，必须做成员可见性的精确比对。
"""
import glob
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SOURCE = os.path.join(ROOT, 'lib', 'content_translation.dart')

text = open(SOURCE, encoding='utf-8').read()

# 去掉注释，避免误判
text = re.sub(r'//.*', '', text)

static_members = set()
instance_members = set()

# static const / static final 字段
for m in re.finditer(r'\bstatic\s+(?:const|final)\s+[\w<>?,\s]*?\b(\w+)\s*=', text):
    static_members.add(m.group(1))

# static getter
for m in re.finditer(r'\bstatic\s+bool\s+get\s+(\w+)', text):
    static_members.add(m.group(1))

# static 方法
for m in re.finditer(r'\bstatic\s+[\w<>?,\s]*?\b(\w+)\s*\(', text):
    static_members.add(m.group(1))

# 实例 getter（带 get）
for m in re.finditer(r'^\s*(?!static)\w[\w<>?,\s]*?\bget\s+(\w+)', text, re.M):
    instance_members.add(m.group(1))

# 实例字段
for m in re.finditer(r'^\s*(?!static)(?:final|const)\s+[\w<>?,\s]*?\b(\w+)\s*=', text, re.M):
    instance_members.add(m.group(1))

# 实例方法
for m in re.finditer(r'^\s*(?!static)[\w<>?,\s]*?\b(\w+)\s*\(', text, re.M):
    instance_members.add(m.group(1))

problems = []

for path in glob.glob(os.path.join(ROOT, 'lib', '**', '*.dart'), recursive=True):
    if path.endswith('content_translation.dart'):
        continue
    body = open(path, encoding='utf-8').read()
    rel = os.path.relpath(path, ROOT)
    for m in re.finditer(r'\bcontentTranslation\.(\w+)', body):
        name = m.group(1)
        if name in static_members and name not in instance_members:
            problems.append(f'{rel}: contentTranslation.{name} —— static 成员不能用实例访问')
        elif name not in instance_members and name not in static_members:
            problems.append(f'{rel}: contentTranslation.{name} —— 成员不存在')
    for m in re.finditer(r'\bContentTranslation\.(\w+)', body):
        name = m.group(1)
        if name in instance_members and name not in static_members:
            problems.append(f'{rel}: ContentTranslation.{name} —— 实例成员不能用类名访问')

print('static 成员:', sorted(static_members))
print('实例成员  :', sorted(instance_members))
print()
if problems:
    print('❌ 发现问题:')
    for p in sorted(set(problems)):
        print('   ', p)
    sys.exit(1)
print('✅ ContentTranslation API 契约校验通过：无 static/实例混用，无缺失成员')
