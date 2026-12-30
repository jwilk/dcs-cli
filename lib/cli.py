# Copyright © 2015-2026 Jakub Wilk <jwilk@jwilk.net>
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the “Software”), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED “AS IS”, WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

'''
command-line interface
'''

import argparse
import html
import json
import os
import re
import signal
import sys
import textwrap
import time
import urllib.parse
import urllib.request
import webbrowser

from lib import colors
from lib import pager
from lib import somber

host = 'codesearch.debian.net'
user_agent = 'dcs-cli (https://github.com/jwilk/dcs-cli)'

keyword_types = {
    'filetype',
    'package',
    'pkg',
    'path',
}

is_keyword = re.compile(
    '^-?(?:{0}):'.format(str.join('|', keyword_types))
).match

def lsplit(pred, lst):
    lyes = []
    lno = []
    for item in lst:
        if pred(item):
            lyes += [item]
        else:
            lno += [item]
    return (lyes, lno)

def auto_colors():
    if os.environ.get('NO_COLOR'):
        return somber
    if sys.stdout.isatty():
        return colors
    return somber

def xmain():
    ap = argparse.ArgumentParser(formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.color = False
    ap.add_argument('--ignore-case', '-i', action='store_true', help='ignore case distinctions')
    ap.add_argument('--word-regexp', '-w', action='store_true', help='match only whole words')
    ap.add_argument('--fixed-string', '-F', '-Q', action='store_true', help='interpret pattern as fixed string')
    ap.add_argument('--context', '-C', metavar='N', default=2, type=int, choices=range(3), help='print N lines of output context (default: 2)')
    ap.add_argument('--color', choices=('never', 'always', 'auto'), default='auto', help='when to use colors (default: auto)')
    ap.add_argument('--web-browser', '-W', action='store_true', help='spawn a web browser')
    ap.add_argument('--print-url', '-p', action='store_true', help='print URL and exit')
    ap.add_argument('--delay', default=200, type=int, help='minimum time between requests, in ms (default: 200)')
    ap.add_argument('--extravagant', action='store_true', help='proceed even with expensive query[3]')
    ap.add_argument('query', metavar='QUERY', help='regexp[1], optionally followed by KEY:VALUE filters[2]')
    ap.add_argument('query_tail', metavar='QUERY-TAIL', nargs='*', help=argparse.SUPPRESS)
    ap.epilog = textwrap.dedent('''
        [1] https://github.com/google/re2/raw/main/doc/syntax.txt
        [2] * package:REGEXP, pkg:REGEXP - limit search to source packages matching REGEXP
            * path:REGEXP - limit search to paths matching REGEXP
            * filetype:LANGUAGE - limit search to files with extensions used by LANGUAGE:
              c, c++, objc, objc++, perl, python, go, java, ruby, shell, vala, javascript, json
        [3] https://codesearch.debian.net/faq#speedbump
    ''')
    options = ap.parse_args()
    if options.color == 'auto':
        options.output = auto_colors()
    elif options.color == 'always':
        options.output = colors
    else:
        options.output = somber
    options.delay /= 1000
    query = [options.query, *options.query_tail]
    [keywords, query] = lsplit(is_keyword, query)
    query = str.join(' ', query)
    if options.fixed_string:
        query = re.escape(query)
    if options.word_regexp:
        if '|' in query:
            query = f'(?:{query})'
        query = fr'\b{query}\b'
    if options.ignore_case:
        query = '(?i)' + query
    options.query_regexp = query
    query = str.join(' ', [query, *keywords])
    options.query = query
    if options.print_url:
        os.environ['BROWSER'] = 'echo'
        options.web_browser = True
    if options.web_browser:
        send_web_query(options)
        return
    with pager.autopager():
        send_query(options)

def main():
    try:
        xmain()
    except BrokenPipeError:
        signal.signal(signal.SIGPIPE, signal.SIG_DFL)
        os.kill(os.getpid(), signal.SIGPIPE)
        raise

def send_web_query(options):
    url = (
        f'https://{host}/search?q=' +
        urllib.parse.quote_plus(options.query)
    )
    if os.environ.get('BROWSER') == 'echo':
        print(url)
        return
    webbrowser.open(url)

url_opener = urllib.request.build_opener()
url_opener.addheaders[:] = [
    ('User-Agent', user_agent),
]

def wget_json(query_id, s):
    url = f'https://{host}/results/{query_id}/{s}.json'
    request = urllib.request.Request(url)
    try:
        with url_opener.open(request) as fp:
            data = fp.read()
    except urllib.error.HTTPError as exc:
        exc.msg += f' <{exc.url}>'
        raise
    data = data.decode('UTF-8')
    data = json.loads(data)
    return data

def wget_events(url):
    url = urllib.parse.urljoin(f'https://{host}', url)
    request = urllib.request.Request(url, headers=dict(Accept='text/event-stream'))
    data = ''
    try:
        with url_opener.open(request) as fp:
            for line in fp:
                line = line.decode('UTF-8')
                if line == '\n':
                    yield data
                    data = ''
                match = re.match('data: ?(.*\n)', line)
                if match:
                    data += match.group(1)
    except urllib.error.HTTPError as exc:
        exc.msg += f' <{exc.url}>'
        raise

def evade_speedbump(*, query, token):
    url = f'https://{host}/speedbump'
    form = dict(q=query, continuation_token=token)
    form = urllib.parse.urlencode(form).encode()
    request = urllib.request.Request(url, data=form)
    try:
        with url_opener.open(request):
            return
    except urllib.error.HTTPError as exc:
        exc.msg += f' <{exc.url}>'
        raise

def dcs_error(msg):
    print('DCS error:', msg, file=sys.stderr)
    sys.exit(1)

def send_query(options):
    query = options.query
    output = options.output
    output.print('Query: {t.bold}{q}{t.off}', q=query)
    sys.stdout.flush()
    url = '/events/?q=' + urllib.parse.quote_plus(query)
    n_pages = None
    for msg in wget_events(url):
        msg = json.loads(msg)
        tp = msg.get('Type', 'default')
        if tp == 'progress':
            if msg['FilesProcessed'] != msg['FilesTotal']:
                continue
            query_id = msg['QueryId']
            n_results = msg['Results']
            output.print('Results: {n}', n=n_results)
            sys.stdout.flush()
            if n_results == 0:
                break
            packages = wget_json(query_id, 'packages')['Packages']
            ts = time.time()
            output.print('Packages: {n} ({pkgs})',
                n=len(packages),
                pkgs=str.join(' ', packages),
            )
            print()
            sys.stdout.flush()
            for n in range(n_pages):
                new_ts = time.time()
                td = new_ts - ts
                if td < options.delay:
                    time.sleep(options.delay - td)
                ts = new_ts
                data = wget_json(query_id, f'page_{n}')
                print_results(options, data)
            break
        elif tp == 'pagination':
            n_pages = msg['ResultPages']
        elif tp == 'error':
            if msg['ErrorType'] == 'invalidquery':
                dcs_error('invalid query')
            elif msg['ErrorType'] == 'backendunavailable':
                dcs_error('backend server is not available')
            raise NotImplementedError(msg)
        elif tp == 'speedbump':
            if options.extravagant:
                evade_speedbump(query=msg['Query'], token=msg['ContinuationToken'])
            else:
                dcs_error('expensive query was stopped; see https://codesearch.debian.net/faq#speedbump')
        elif tp == 'default':
            continue
        else:
            raise NotImplementedError(msg)

def xsplit(regexp, string):
    prev_end = 0
    if isinstance(regexp, str):
        regexp = re.compile(regexp)
    for match in regexp.finditer(string):
        start, end = match.span()
        if start > prev_end:
            yield string[prev_end:start], False
        yield string[start:end], True
        prev_end = end
    if prev_end < len(string):
        yield string[prev_end:], False

def compile_query_regexp(query_regexp):
    def repl(match):
        (flags, main) = match.groups()
        return f'{flags or ""}({main})'
    regexp = re.sub(r'\A([(][?][^)]+[)])?(.*)\Z', repl, query_regexp, flags=re.DOTALL)
    try:
        return re.compile(regexp)
    except re.error:
        return re.compile(r'\Zx')  # never match anything

def print_results(options, items):
    output = options.output
    query_regexp = compile_query_regexp(options.query_regexp)
    for item in items:
        path = item['path']
        lineno = int(item['line'])
        output.print('{path}:{line}:', pkg=item['package'], path=path, line=lineno)
        context = [item['ctxp2'], item['ctxp1']]
        context = context[(2 - options.context):]
        for line in context:
            line = html.unescape(line)
            output.print('{t.dim}|{t.off} {line}', line=line)
        line = html.unescape(item['context'])
        template = '{t.dim}>{t.off} '
        chunkdict = {}
        for i, (chunk, matched) in enumerate(xsplit(query_regexp, line)):
            chunkdict[f'l{i}'] = chunk
            template += '{t.bold}'
            if matched:
                template += '{t.yellow}'
            template += '{l' + str(i) + '}{t.off}'
        output.print(template, **chunkdict)
        context = item['ctxn1'], item['ctxn2']
        context = context[:options.context]
        for line in context:
            line = html.unescape(line)
            output.print('{t.dim}|{t.off} {line}', line=line)
        qpath = urllib.parse.quote_plus(path)
        url = f'https://{host}/show?file={qpath}&line={lineno}#L{lineno}'
        output.print('{t.blue}{url}{t.off}', url=url)
        print()
        sys.stdout.flush()

__all__ = ['main']

# vim:ts=4 sts=4 sw=4 et
