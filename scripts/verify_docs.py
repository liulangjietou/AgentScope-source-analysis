#!/usr/bin/env python3
"""对照本地固定提交源码，验证指南的基线、结构事实和引用完整性。"""

import argparse
from functools import lru_cache
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import unquote, urlsplit
import xml.etree.ElementTree as ET


def is_declaration(line, symbol):
    """核对索引和图中的声明名，只检查声明首行，不区分同名重载。"""
    line = line.lstrip()
    name = re.escape(symbol)
    if re.match(r'^(?:\w+\s+)*(?:class|interface|record|enum)\s+' + name + r'\b', line):
        return True
    # 同时支持无访问修饰符的测试方法、泛型返回值和换行的形参列表。
    return bool(re.match(
        r'^(?:public |private |protected |static |final |synchronized |abstract |default )*'
        r'(?:<[\w<>,.? ]+>\s+)?'
        r'(?!(?:return|throw|new|assert|yield)\b)[\w.]+(?:<[\w<>,.? ]+>)?(?:\[\])*\s+'
        + name + r'\s*\(',
        line,
    ))


def model_providers(ext):
    """只取模型模块生产资源注册的实现，排除测试 Provider、注释和空行。"""
    spi = '*/src/main/resources/META-INF/services/io.agentscope.core.model.spi.ModelProvider'
    names = set()
    for descriptor in (ext / 'agentscope-extensions-model').glob(spi):
        for line in descriptor.read_text().splitlines():
            name = line.partition('#')[0].strip()
            if name:
                names.add(name)
    return names


def main():
    """只读核验源码与文档；错误全部输出后以非零状态退出。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-root', type=Path, required=True)
    parser.add_argument('--customer-root', type=Path, help='Optional customer_work repository containing the historical commit')
    args = parser.parse_args()
    source = args.source_root.resolve()
    root = Path(__file__).resolve().parents[1]
    baseline = (root / 'SOURCE_BASELINE.md').read_text()
    sha = re.search(r'upstream-sha: ([0-9a-f]{40})', baseline).group(1)
    version = re.search(r'upstream-version: ([\w.-]+)', baseline).group(1)
    customer_sha = re.search(r'customer-sha: ([0-9a-f]{40})', baseline).group(1)
    errors = []
    ns = {'m': 'http://maven.apache.org/POM/4.0.0'}

    def check(condition, message):
        if not condition:
            errors.append(message)

    def pom(path):
        return ET.parse(path / 'pom.xml').getroot()

    head = subprocess.check_output(['git', '-C', str(source), 'rev-parse', 'HEAD'], text=True).strip()
    check(head == sha, f'Source HEAD mismatch: {head} != {sha}')
    dirty = subprocess.check_output(['git', '-C', str(source), 'status', '--porcelain', '--untracked-files=no'], text=True)
    check(not dirty, 'Source checkout has tracked modifications')
    check(pom(source).findtext('m:properties/m:revision', namespaces=ns) == version, 'Source POM version mismatch')

    def modules(path):
        return pom(path).findall('m:modules/m:module', ns)

    # 按 Maven 聚合关系递归，继承 deploy skip，不把目录数当作发布数。
    def walk_modules(path, inherited_skip=False):
        tree = pom(path)
        value = tree.findtext('m:properties/m:maven.deploy.skip', namespaces=ns)
        skip = inherited_skip if value is None else value.strip() == 'true'
        packaging = tree.findtext('m:packaging', default='jar', namespaces=ns)
        rows = [(packaging, skip)]
        for module in tree.findall('m:modules/m:module', ns):
            rows.extend(walk_modules(path / module.text.strip(), skip))
        return rows

    core = source / 'agentscope-core/src/main/java/io/agentscope/core'
    ext = source / 'agentscope-extensions'
    rows = walk_modules(ext)
    blocks = (core / 'message/ContentBlock.java').read_text()
    permits = re.search(r'\bpermits\s+([\w,\s]+)\s*\{', blocks)
    reasons = (core / 'message/GenerateReason.java').read_text()
    middleware = (core / 'middleware/MiddlewareBase.java').read_text()
    facts = {
        'ContentBlock 直接子类': len(permits[1].split(',')) if permits else 0,
        'GenerateReason 枚举值': len(re.findall(r'^    [A-Z_]+[,;]?$', reasons, re.M)),
        'MiddlewareBase 扩展点': len(re.findall(r'^\s+ON_[A-Z_]+\("', middleware, re.M)),
        'ModelProvider SPI 实现': len(model_providers(ext)),
        'durable 默认 jar': sum(kind == 'jar' for kind, _ in walk_modules(source / 'agentscope-durable')),
        'examples 一级模块': len(modules(source / 'agentscope-examples')),
        '根聚合模块': len(modules(source)),
        'core 直接子包': sum(p.is_dir() for p in core.iterdir()),
        'AgentEventType 枚举值': len(re.findall(r'^\s+[A-Z_]+\("[A-Z_]+"\)', (core / 'event/AgentEventType.java').read_text(), re.M)),
        'extensions 一级模块': len(modules(ext)),
        'extensions 聚合 POM': sum(kind == 'pom' for kind, _ in rows),
        'extensions jar 模块': sum(kind == 'jar' for kind, _ in rows),
        'extensions 可发布 jar': sum(kind == 'jar' and not skip for kind, skip in rows),
        'starters jar': sum(kind == 'jar' for kind, _ in walk_modules(ext / 'agentscope-spring-boot-starters')),
        'documentation2 子包': sum(p.is_dir() for p in (source / 'agentscope-examples/documentation/src/main/java/io/agentscope/examples/documentation2').iterdir()),
    }
    for name, count in facts.items():
        check(bool(re.search(r'\| ' + re.escape(name) + r' \| ' + str(count) + r' \|', baseline)), f'Baseline count mismatch: {name} = {count}')

    prefix = 'https://github.com/agentscope-ai/agentscope-java/blob/'
    customer_prefix = 'https://github.com/liulangjietou/customer_work/blob/'
    source_links = set()
    customer_links = set()
    declarations = {}
    readme = (root / 'README.md').read_text()
    for chapter in root.glob('[0-9][0-9]-*.md'):
        check(f']({chapter.name})' in readme, f'Chapter missing from README: {chapter.name}')
    for file in sorted(root.glob('*.md')):
        text = file.read_text()
        if file.name != 'SOURCE_BASELINE.md':
            check(sha in '\n'.join(text.splitlines()[:18]), f'{file.name}: missing current baseline near title')
        check(len(re.findall(r'^```', text, re.M)) % 2 == 0, f'{file.name}: unpaired code fences')
        for label, url in re.findall(r'\[([^\]\n]+)\]\(([^\s)]+)\)', text):
            if url.startswith(prefix):
                source_links.add(url)
                check(url.startswith(prefix + sha + '/'), f'{file.name}: non-baseline source link: {url}')
                if file.name == 'SOURCE_BASELINE.md' and urlsplit(url).path.endswith('.java'):
                    owner, _, symbol = label.strip('`').rpartition('#')
                    if owner:
                        filename = Path(urlsplit(url).path).stem
                        check(owner.split('.')[0] == filename, f'Owner mismatch: {label} at {url}')
                    declarations.setdefault(url, set()).add(symbol)
            elif url.startswith(customer_prefix):
                customer_links.add(url)
                check(url.startswith(customer_prefix + customer_sha + '/'), f'{file.name}: unexpected customer revision: {url}')
            elif not urlsplit(url).scheme and not url.startswith('#'):
                path = file.parent / unquote(url.split('#', 1)[0])
                check(path.exists(), f'{file.name}: missing local target: {url}')

    svg_files = sorted((root / 'images').glob('*.svg'))
    check(bool(svg_files), 'No SVG diagrams found under images/')
    for svg_path in svg_files:
        svg = ET.parse(svg_path)
        check(sha in svg_path.read_text(), f'{svg_path.name}: SVG missing current full SHA')
        links = svg.findall('.//{http://www.w3.org/2000/svg}a')
        check(bool(links), f'{svg_path.name}: missing source links')
        for link in links:
            url = link.get('{http://www.w3.org/1999/xlink}href') or link.get('href', '')
            symbol = link.get('data-symbol')
            check(bool(symbol), f'{svg_path.name}: missing data-symbol: {url}')
            check(url.startswith(prefix + sha + '/'), f'{svg_path.name}: non-baseline source link: {url}')
            if symbol and url.startswith(prefix + sha + '/'):
                source_links.add(url)
                declarations.setdefault(url, set()).add(symbol)

    # 历史应用只读 Git 对象，不要求工作树切换分支或覆盖本地修改。
    @lru_cache(maxsize=None)
    def read_lines(filename, historical):
        if historical:
            result = subprocess.run(
                ['git', '-C', str(args.customer_root), 'show', f'{customer_sha}:{filename}'],
                capture_output=True, text=True,
            )
            if result.returncode:
                errors.append(f'Cannot read historical source: {result.stderr.strip()}')
                return []
            return result.stdout.splitlines()
        path = source / filename
        if not path.is_file() or source not in path.resolve().parents:
            errors.append(f'Missing source: {filename}')
            return []
        return path.read_text().splitlines()

    targets = source_links | customer_links if args.customer_root else source_links
    for url in sorted(targets):
        historical = url in customer_links
        expected = customer_prefix + customer_sha + '/' if historical else prefix + sha + '/'
        if not url.startswith(expected):
            continue  # 上面已记录错误版本。
        parsed = urlsplit(url[len(expected):])
        lines = read_lines(unquote(parsed.path), historical)
        anchor = re.fullmatch(r'L(\d+)(?:-L(\d+))?', parsed.fragment)
        if not anchor:
            errors.append(f'Invalid source anchor: {url}')
            continue
        start = int(anchor[1])
        end = int(anchor[2] or start)
        if not 1 <= start <= end <= len(lines):
            errors.append(f'Out-of-range source anchor: {url}')
            continue
        for symbol in declarations.get(url, ()):
            check(is_declaration(lines[start - 1], symbol), f'Declaration mismatch: {symbol} at {url}')
    if errors:
        for error in errors:
            print('ERROR:', error, file=sys.stderr)
        return 1
    mode = 'verified' if args.customer_root else 'revision only'
    print(f'PASS: {sha[:8]} / {version}; {len(facts)} counts; {len(source_links)} unique source links; '
          f'{len(svg_files)} SVGs; {len(customer_links)} historical links ({mode})')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
